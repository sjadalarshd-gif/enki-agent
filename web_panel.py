import asyncio
import json
import logging
import os
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from agent_brain import brain
from config import BASE_DIR, get_allowed_user_id, get_panel_port, get_public_panel_url
from memory_db import db
from provider_store import provider_store

logger = logging.getLogger("enki.panel")

STATIC_DIR = BASE_DIR / "static"
PANEL_HTML_PATH = STATIC_DIR / "panel.html"
COOKIE_NAME = "enki_session"

_bot_loop: asyncio.AbstractEventLoop | None = None


def set_bot_event_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _bot_loop
    _bot_loop = loop


def _run_async(coro):
    """Run an async coroutine from the HTTP worker thread safely."""
    if _bot_loop is not None and _bot_loop.is_running():
        fut = asyncio.run_coroutine_threadsafe(coro, _bot_loop)
        return fut.result(timeout=120)
    return asyncio.run(coro)


class EnkiPanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    # --- Helpers ---
    def _send_json(
        self,
        data: Any,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(
        self,
        html_bytes: bytes,
        status: int = 200,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(html_bytes)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("Payload too large")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _get_session_token(self) -> str | None:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        cookie_hdr = self.headers.get("Cookie", "")
        if cookie_hdr:
            c = SimpleCookie()
            try:
                c.load(cookie_hdr)
                if COOKIE_NAME in c:
                    return c[COOKIE_NAME].value
            except Exception:
                pass
        return None

    def _is_authenticated(self) -> bool:
        return provider_store.verify_session_token(self._get_session_token())

    def _require_auth(self) -> bool:
        if not self._is_authenticated():
            self._send_json({"ok": False, "error": "unauthorized"}, status=401)
            return False
        return True

    def _cookie_header(self, token: str, max_age: int = 7 * 86400) -> str:
        return f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"

    # --- HTTP Methods ---
    def do_HEAD(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/health", "/ping", "/"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        # Public health endpoint for Hugging Face Spaces, Render, Railway & cron-job.org 24/7 keep-alive
        if path in ("/health", "/ping"):
            chain = provider_store.get_effective_chain()
            self._send_json(
                {
                    "status": "ok",
                    "service": "enki-agent",
                    "active_routes": len(chain),
                    "primary": provider_store.get_routing()["primary"],
                    "last_used_model": provider_store.telemetry.get("last_used_model"),
                }
            )
            return

        # Root dashboard + one-tap Telegram /panel token auto-login
        if path in ("/", "/index.html", "/panel"):
            tok_list = qs.get("token")
            if tok_list and provider_store.verify_session_token(tok_list[0]):
                self.send_response(302)
                self.send_header("Set-Cookie", self._cookie_header(tok_list[0]))
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if PANEL_HTML_PATH.exists():
                self._send_html(PANEL_HTML_PATH.read_bytes())
            else:
                self._send_html(b"<h1>Enki Panel Missing</h1>", status=500)
            return

        if path == "/api/me":
            self._send_json({"authenticated": self._is_authenticated()})
            return

        if path == "/api/state":
            if not self._require_auth():
                return
            routing = provider_store.get_routing()
            effective_chain = provider_store.get_effective_chain()
            memories = db.list_memories()
            monitors = db.list_monitors(active_only=True)
            self._send_json(
                {
                    "ok": True,
                    "providers": provider_store.get_public_providers(),
                    "routing": routing,
                    "effective_chain": effective_chain,
                    "telemetry": provider_store.telemetry,
                    "memories": memories[:50],
                    "monitors": monitors[:30],
                    "panel_info": {
                        "public_url": get_public_panel_url(),
                        "health_url": f"{get_public_panel_url().rstrip('/')}/health",
                        "password_from_env": bool(os.environ.get("PANEL_PASSWORD", "").strip()),
                    },
                }
            )
            return

        self._send_json({"ok": False, "error": "not_found"}, status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json({"ok": False, "error": f"JSON غير صالح: {exc}"}, status=400)
            return

        if path == "/api/login":
            password = str(body.get("password", ""))
            if not provider_store.verify_password(password):
                self._send_json({"ok": False, "error": "كلمة المرور غير صحيحة."}, status=401)
                return
            token = provider_store.issue_session_token()
            self._send_json(
                {"ok": True, "message": "تم تسجيل الدخول بنجاح."},
                extra_headers={"Set-Cookie": self._cookie_header(token)},
            )
            return

        if path == "/api/logout":
            self._send_json(
                {"ok": True},
                extra_headers={"Set-Cookie": self._cookie_header("", max_age=0)},
            )
            return

        if not self._require_auth():
            return

        if path == "/api/providers":
            pid = str(body.get("provider_id", "")).strip()
            api_keys = body.get("api_keys")
            base_url = body.get("base_url")
            enabled = body.get("enabled")
            keep_existing = bool(body.get("keep_existing_if_empty", False))
            try:
                updated = provider_store.save_provider(
                    provider_id=pid,
                    api_keys_input=api_keys,
                    base_url=base_url,
                    enabled=enabled,
                    keep_existing_if_empty=keep_existing,
                )
                brain.reset_client()
                self._send_json(
                    {
                        "ok": True,
                        "provider": updated,
                        "effective_chain": provider_store.get_effective_chain(),
                        "message": f"تم حفظ إعدادات {updated['name']} وتفعيلها فوراً.",
                    }
                )
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        if path == "/api/providers/test":
            pid = str(body.get("provider_id", "")).strip()
            api_key_override = str(body.get("api_keys", "") or "").strip() or None
            base_url_override = str(body.get("base_url", "") or "").strip() or None
            res = provider_store.test_provider_sync(
                provider_id=pid,
                api_key_override=api_key_override,
                base_url_override=base_url_override,
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
            return

        if path == "/api/providers/models":
            pid = str(body.get("provider_id", "")).strip()
            api_key_override = str(body.get("api_keys", "") or "").strip() or None
            base_url_override = str(body.get("base_url", "") or "").strip() or None
            res = provider_store.fetch_models_sync(
                provider_id=pid,
                api_key_override=api_key_override,
                base_url_override=base_url_override,
            )
            self._send_json(res)
            return

        if path == "/api/routing":
            primary = body.get("primary") or {}
            fallbacks = body.get("fallbacks") or []
            thinking_level = body.get("thinking_level")
            try:
                saved = provider_store.save_routing(primary, fallbacks, thinking_level)
                self._send_json(
                    {
                        "ok": True,
                        "routing": saved,
                        "effective_chain": provider_store.get_effective_chain(),
                        "message": "تم تحديث النموذج الأساسي وسلسلة الاحتياط بنجاح وتفعيلها فوراً!",
                    }
                )
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        if path == "/api/password":
            if os.environ.get("PANEL_PASSWORD", "").strip():
                self._send_json(
                    {
                        "ok": False,
                        "error": "كلمة المرور مضبوطة حالياً من متغير البيئة PANEL_PASSWORD في الاستضافة.",
                    },
                    status=400,
                )
                return
            new_pwd = str(body.get("new_password", ""))
            try:
                provider_store.set_panel_password(new_pwd)
                self._send_json({"ok": True, "message": "تم تحديث كلمة مرور لوحة التحكم بنجاح."})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        if path == "/api/chat":
            prompt = str(body.get("message", "")).strip()
            if not prompt:
                self._send_json({"ok": False, "error": "الرسالة فارغة."}, status=400)
                return
            chat_id = get_allowed_user_id() or 0
            try:
                res = _run_async(
                    brain.handle_user_turn(
                        chat_id=chat_id,
                        user_text=prompt,
                        save_history=True,
                        max_steps=8,
                    )
                )
                self._send_json(
                    {
                        "ok": True,
                        "reply": res.get("text", ""),
                        "model": res.get("model", ""),
                        "provider": res.get("provider", ""),
                    }
                )
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return

        self._send_json({"ok": False, "error": "not_found"}, status=404)

    def do_DELETE(self) -> None:
        if not self._require_auth():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/memories":
            key = (qs.get("key") or [""])[0]
            ok = db.delete_memory(key) if key else False
            self._send_json({"ok": ok})
            return

        if path == "/api/monitors":
            raw_id = (qs.get("id") or [""])[0]
            ok = db.remove_monitor(int(raw_id)) if raw_id.isdigit() else False
            self._send_json({"ok": ok})
            return

        self._send_json({"ok": False, "error": "not_found"}, status=404)


def start_web_panel(host: str = "0.0.0.0", port: int | None = None) -> ThreadingHTTPServer:
    listen_port = port if port is not None else get_panel_port()
    server = ThreadingHTTPServer((host, listen_port), EnkiPanelHandler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True, name="enki-web-panel")
    t.start()
    logger.info("🌐 Enki Web Control Center listening on http://%s:%s", host, listen_port)
    return server
