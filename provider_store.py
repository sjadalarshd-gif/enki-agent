import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from typing import Any

import httpx

from memory_db import db, now_iso

# Curated catalog of supported providers with direct API key signup links and verified working models
PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "gemini": {
        "id": "gemini",
        "name": "Google Gemini",
        "name_ar": "جوجل جيميني (Gemini)",
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "key_url": "https://aistudio.google.com/apikey",
        "free_tier": True,
        "supports_multimodal": True,
        "supports_custom_url": False,
        "env_keys": ["GEMINI_API_KEYS", "GEMINI_API_KEY"],
        "default_models": [
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-carbon",
            "gemini-4-argon",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3.1-pro-preview",
            "gemma-4-31b-it",
        ],
        "description_ar": "ممتاز للوسائط (صوت عراقي، صور، PDF) والأدوات الذكية. مجاني بسقف يومي ممتاز.",
    },
    "groq": {
        "id": "groq",
        "name": "Groq Cloud",
        "name_ar": "جروك السريع (Groq)",
        "kind": "openai_compat",
        "base_url": "https://api.groq.com/openai/v1",
        "key_url": "https://console.groq.com/keys",
        "free_tier": True,
        "supports_multimodal": False,
        "supports_whisper": True,
        "supports_custom_url": False,
        "env_keys": ["GROQ_API_KEYS", "GROQ_API_KEY"],
        "default_models": [
            "openai/gpt-oss-120b",
            "qwen/qwen3.8-27b",
            "openai/gpt-oss-20b",
            "llama-3.3-70b-versatile",
        ],
        "description_ar": "سرعة استجابة خرافية ومجاني يومياً — مثالي كاحتياطي سريع أو أساسي مع Whisper للصوت.",
    },
    "openrouter": {
        "id": "openrouter",
        "name": "OpenRouter",
        "name_ar": "أوبن راوتر (OpenRouter)",
        "kind": "openai_compat",
        "base_url": "https://openrouter.ai/api/v1",
        "key_url": "https://openrouter.ai/keys",
        "free_tier": True,
        "supports_multimodal": True,
        "supports_custom_url": False,
        "env_keys": ["OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"],
        "default_models": [
            "openrouter/free",
            "qwen/qwen3-235b-a22b:free",
            "deepseek/deepseek-r1:free",
            "meta-llama/llama-3.3-70b-instruct:free",
            "google/gemma-4-31b-it:free",
        ],
        "description_ar": "بوابة تضم عشرات النماذج المجانية (:free) والمدفوعة بمفتاح واحد.",
    },
    "cerebras": {
        "id": "cerebras",
        "name": "Cerebras",
        "name_ar": "سيليبراس (Cerebras)",
        "kind": "openai_compat",
        "base_url": "https://api.cerebras.ai/v1",
        "key_url": "https://cloud.cerebras.ai/",
        "free_tier": True,
        "supports_multimodal": False,
        "supports_custom_url": False,
        "env_keys": ["CEREBRAS_API_KEYS", "CEREBRAS_API_KEY"],
        "default_models": [
            "llama-3.3-70b",
            "qwen-3-32b",
            "llama3.1-8b",
        ],
        "description_ar": "أسرع استدلال نصي مجاني في العالم — ممتاز كاحتياطي ضد حدود الاستخدام.",
    },
    "openai": {
        "id": "openai",
        "name": "OpenAI / Custom API",
        "name_ar": "OpenAI أو مزوّد مخصص (DeepSeek / xAI / Ollama)",
        "kind": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "key_url": "https://platform.openai.com/api-keys",
        "free_tier": False,
        "supports_multimodal": True,
        "supports_custom_url": True,
        "env_keys": ["OPENAI_API_KEYS", "OPENAI_API_KEY"],
        "default_models": [
            "gpt-4.1-mini",
            "gpt-4.1",
            "gpt-4o-mini",
            "deepseek-chat",
            "deepseek-reasoner",
        ],
        "description_ar": "يدعم OpenAI أو أي مزوّد متوافق مثل DeepSeek و xAI و Together بتغيير رابط الـ Base URL.",
    },
}

DEFAULT_ROUTING = {
    "primary": {"provider": "gemini", "model": "gemini-4-neon"},
    "fallbacks": [
        {"provider": "gemini", "model": "gemini-4-hydrogen"},
        {"provider": "gemini", "model": "gemini-3.8-flash"},
        {"provider": "groq", "model": "openai/gpt-oss-120b"},
        {"provider": "openrouter", "model": "openrouter/free"},
        {"provider": "cerebras", "model": "llama-3.3-70b"},
    ],
    "thinking_level": "LOW",
}


def parse_api_keys(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        items = raw.replace("\r", "\n").replace(",", "\n").split("\n")
    seen: set[str] = set()
    out: list[str] = []
    for k in items:
        clean = str(k).strip().strip('"').strip("'")
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def mask_key(key: str) -> str:
    k = key.strip()
    if len(k) <= 10:
        return "***"
    return f"{k[:6]}...{k[-4:]}"


class ProviderStore:
    """Thread-safe persistent store for AI providers, API key rotation, routing chain, auth, and telemetry."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rr_index: dict[str, int] = {}
        self._key_cooldowns: dict[str, float] = {}
        self._models_cache: dict[str, list[str]] = {}
        self.telemetry: dict[str, Any] = {
            "started_at": now_iso(),
            "last_used_provider": None,
            "last_used_model": None,
            "last_used_at": None,
            "last_error": None,
            "total_requests": 0,
            "fallback_switches": 0,
            "recent_events": [],
        }
        self._bootstrap_from_env()

    def _bootstrap_from_env(self) -> None:
        """Seed SQLite settings from environment variables on first launch (without overwriting user Web UI edits)."""
        with self._lock:
            saved_providers = db.get_json_setting("providers_config")
            if saved_providers is None:
                saved_providers = {}
                for pid, meta in PROVIDER_CATALOG.items():
                    keys: list[str] = []
                    for env_var in meta["env_keys"]:
                        keys.extend(parse_api_keys(os.environ.get(env_var, "")))
                    # deduplicate preserving order
                    keys = parse_api_keys(keys)
                    base_url = meta["base_url"]
                    if pid == "openai" and os.environ.get("OPENAI_BASE_URL", "").strip():
                        base_url = os.environ["OPENAI_BASE_URL"].strip().rstrip("/")
                    saved_providers[pid] = {
                        "api_keys": keys,
                        "base_url": base_url,
                        "enabled": True,
                    }
                db.set_json_setting("providers_config", saved_providers)
            else:
                # If a provider has 0 keys in DB but has an env var set (e.g. newly added Space Secret), seed it
                changed = False
                for pid, meta in PROVIDER_CATALOG.items():
                    entry = saved_providers.setdefault(
                        pid, {"api_keys": [], "base_url": meta["base_url"], "enabled": True}
                    )
                    if not entry.get("api_keys"):
                        env_keys: list[str] = []
                        for env_var in meta["env_keys"]:
                            env_keys.extend(parse_api_keys(os.environ.get(env_var, "")))
                        env_keys = parse_api_keys(env_keys)
                        if env_keys:
                            entry["api_keys"] = env_keys
                            changed = True
                if changed:
                    db.set_json_setting("providers_config", saved_providers)

            saved_routing = db.get_json_setting("routing_config")
            if saved_routing is None:
                routing = json.loads(json.dumps(DEFAULT_ROUTING))
                env_pref = os.environ.get("PREFERRED_MODEL", "").strip()
                if env_pref and env_pref != "auto":
                    routing["primary"] = {"provider": "gemini", "model": env_pref}
                env_think = os.environ.get("THINKING_LEVEL", "").strip().upper()
                if env_think in ("LOW", "MEDIUM", "HIGH"):
                    routing["thinking_level"] = env_think
                db.set_json_setting("routing_config", routing)

            # Ensure signing secret exists
            if not db.get_setting("panel_secret"):
                db.set_setting("panel_secret", secrets.token_hex(32))

            # Ensure panel password exists (env overrides auto-generated)
            if not db.get_setting("panel_password"):
                auto_pwd = os.environ.get("PANEL_PASSWORD", "").strip() or f"enki-{secrets.token_hex(4)}"
                db.set_setting("panel_password", auto_pwd)

    # --- Panel Auth ---
    def get_panel_password(self) -> str:
        env_pwd = os.environ.get("PANEL_PASSWORD", "").strip()
        if env_pwd:
            return env_pwd
        return db.get_setting("panel_password") or "enki-admin"

    def set_panel_password(self, new_password: str) -> None:
        clean = new_password.strip()
        if len(clean) < 4:
            raise ValueError("كلمة المرور يجب أن تكون 4 أحرف على الأقل.")
        db.set_setting("panel_password", clean)

    def verify_password(self, candidate: str) -> bool:
        expected = self.get_panel_password()
        return hmac.compare_digest(candidate.strip(), expected)

    def _signing_secret(self) -> bytes:
        s = db.get_setting("panel_secret") or "fallback-enki-secret"
        return s.encode("utf-8")

    def issue_session_token(self, ttl_seconds: int = 7 * 86400) -> str:
        exp = int(time.time()) + ttl_seconds
        nonce = secrets.token_hex(8)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(self._signing_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        return f"{payload}.{sig}"

    def verify_session_token(self, token: str | None) -> bool:
        if not token or token.count(".") != 2:
            return False
        try:
            exp_s, nonce, sig = token.split(".", 2)
            if int(exp_s) < int(time.time()):
                return False
            payload = f"{exp_s}.{nonce}"
            expected = hmac.new(self._signing_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
            return hmac.compare_digest(sig, expected)
        except Exception:
            return False

    # --- Provider Config CRUD ---
    def _load_providers_raw(self) -> dict[str, dict[str, Any]]:
        data = db.get_json_setting("providers_config") or {}
        for pid, meta in PROVIDER_CATALOG.items():
            if pid not in data:
                data[pid] = {"api_keys": [], "base_url": meta["base_url"], "enabled": True}
            elif not data[pid].get("base_url"):
                data[pid]["base_url"] = meta["base_url"]
        return data

    def get_provider_keys(self, provider_id: str) -> list[str]:
        with self._lock:
            raw = self._load_providers_raw()
            entry = raw.get(provider_id, {})
            if not entry.get("enabled", True):
                return []
            return list(entry.get("api_keys") or [])

    def get_provider_base_url(self, provider_id: str) -> str:
        with self._lock:
            raw = self._load_providers_raw()
            entry = raw.get(provider_id, {})
            default_url = PROVIDER_CATALOG.get(provider_id, {}).get("base_url", "")
            return (entry.get("base_url") or default_url).strip().rstrip("/")

    def get_ordered_keys_for_provider(self, provider_id: str) -> list[str]:
        """Return provider API keys rotated round-robin, placing cooled-down keys at the end."""
        with self._lock:
            keys = self.get_provider_keys(provider_id)
            if not keys:
                return []
            now = time.time()
            idx = self._rr_index.get(provider_id, 0) % len(keys)
            self._rr_index[provider_id] = (idx + 1) % len(keys)
            rotated = keys[idx:] + keys[:idx]
            healthy = [k for k in rotated if self._key_cooldowns.get(f"{provider_id}:{k}", 0) <= now]
            cooling = [k for k in rotated if self._key_cooldowns.get(f"{provider_id}:{k}", 0) > now]
            return healthy + cooling

    def mark_key_cooldown(self, provider_id: str, api_key: str, seconds: int = 60) -> None:
        with self._lock:
            self._key_cooldowns[f"{provider_id}:{api_key}"] = time.time() + seconds

    def save_provider(
        self,
        provider_id: str,
        api_keys_input: str | list[str] | None = None,
        base_url: str | None = None,
        enabled: bool | None = None,
        keep_existing_if_empty: bool = False,
    ) -> dict[str, Any]:
        if provider_id not in PROVIDER_CATALOG:
            raise ValueError(f"مزوّد غير معروف: {provider_id}")
        with self._lock:
            raw = self._load_providers_raw()
            entry = raw[provider_id]
            if api_keys_input is not None:
                parsed = parse_api_keys(api_keys_input)
                if parsed or not keep_existing_if_empty:
                    entry["api_keys"] = parsed
            if base_url is not None and PROVIDER_CATALOG[provider_id].get("supports_custom_url"):
                clean_url = base_url.strip().rstrip("/")
                entry["base_url"] = clean_url or PROVIDER_CATALOG[provider_id]["base_url"]
            if enabled is not None:
                entry["enabled"] = bool(enabled)
            raw[provider_id] = entry
            db.set_json_setting("providers_config", raw)
            # Clear cached models for this provider so fresh list can be fetched
            self._models_cache.pop(provider_id, None)
            return self.get_public_providers()[provider_id]

    def get_public_providers(self) -> dict[str, dict[str, Any]]:
        """Safe UI view of all providers (masks secret API keys, never exposes raw secrets)."""
        with self._lock:
            raw = self._load_providers_raw()
            out: dict[str, dict[str, Any]] = {}
            for pid, meta in PROVIDER_CATALOG.items():
                entry = raw.get(pid, {})
                keys = list(entry.get("api_keys") or [])
                cached_models = self._models_cache.get(pid) or meta["default_models"]
                out[pid] = {
                    "id": pid,
                    "name": meta["name"],
                    "name_ar": meta["name_ar"],
                    "description_ar": meta["description_ar"],
                    "kind": meta["kind"],
                    "key_url": meta["key_url"],
                    "free_tier": meta["free_tier"],
                    "supports_multimodal": meta["supports_multimodal"],
                    "supports_custom_url": meta["supports_custom_url"],
                    "base_url": entry.get("base_url") or meta["base_url"],
                    "enabled": bool(entry.get("enabled", True)),
                    "connected": len(keys) > 0 and bool(entry.get("enabled", True)),
                    "keys_count": len(keys),
                    "masked_keys": [mask_key(k) for k in keys],
                    "default_models": meta["default_models"],
                    "models": cached_models,
                }
            return out

    # --- Routing (Primary + Ordered Fallbacks) ---
    def get_routing(self) -> dict[str, Any]:
        with self._lock:
            cfg = db.get_json_setting("routing_config") or json.loads(json.dumps(DEFAULT_ROUTING))
            primary = cfg.get("primary") or DEFAULT_ROUTING["primary"]
            fallbacks = cfg.get("fallbacks") if isinstance(cfg.get("fallbacks"), list) else DEFAULT_ROUTING["fallbacks"]
            thinking = str(cfg.get("thinking_level", "LOW")).upper()
            if thinking not in ("LOW", "MEDIUM", "HIGH"):
                thinking = "LOW"
            return {
                "primary": {
                    "provider": str(primary.get("provider", "gemini")),
                    "model": str(primary.get("model", "gemini-3.5-flash")),
                },
                "fallbacks": [
                    {"provider": str(f.get("provider", "")), "model": str(f.get("model", ""))}
                    for f in fallbacks
                    if isinstance(f, dict) and f.get("provider") and f.get("model")
                ],
                "thinking_level": thinking,
            }

    def save_routing(
        self,
        primary: dict[str, str],
        fallbacks: list[dict[str, str]],
        thinking_level: str | None = None,
    ) -> dict[str, Any]:
        p_prov = str(primary.get("provider", "")).strip()
        p_mod = str(primary.get("model", "")).strip()
        if p_prov not in PROVIDER_CATALOG or not p_mod:
            raise ValueError("يجب اختيار مزوّد ونموذج أساسي صالحين.")
        clean_fb: list[dict[str, str]] = []
        seen = {(p_prov, p_mod)}
        for item in fallbacks:
            fp = str(item.get("provider", "")).strip()
            fm = str(item.get("model", "")).strip()
            if fp in PROVIDER_CATALOG and fm and (fp, fm) not in seen:
                seen.add((fp, fm))
                clean_fb.append({"provider": fp, "model": fm})
        cur = self.get_routing()
        think = (thinking_level or cur["thinking_level"]).strip().upper()
        if think not in ("LOW", "MEDIUM", "HIGH"):
            think = "LOW"
        new_cfg = {
            "primary": {"provider": p_prov, "model": p_mod},
            "fallbacks": clean_fb,
            "thinking_level": think,
        }
        with self._lock:
            db.set_json_setting("routing_config", new_cfg)
        return new_cfg

    def get_effective_chain(self, prefer_multimodal: bool = False) -> list[dict[str, str]]:
        """Build the live ordered chain of (provider, model) pairs that actually have active API keys."""
        routing = self.get_routing()
        candidates: list[dict[str, str]] = [routing["primary"]] + list(routing["fallbacks"])

        # Add auto-discovered safety net from any configured provider not already in the chain
        for pid, meta in PROVIDER_CATALOG.items():
            if self.get_provider_keys(pid):
                candidates.append({"provider": pid, "model": meta["default_models"][0]})

        chain: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for item in candidates:
            pid = item["provider"]
            mod = item["model"]
            if (pid, mod) in seen:
                continue
            if not self.get_provider_keys(pid):
                continue
            seen.add((pid, mod))
            chain.append({"provider": pid, "model": mod})

        # For audio/PDF multimodal turns, prioritize Gemini (native audio/PDF support) first if configured
        if prefer_multimodal and chain:
            gemini_items = [c for c in chain if c["provider"] == "gemini"]
            other_items = [c for c in chain if c["provider"] != "gemini"]
            if gemini_items:
                chain = gemini_items + other_items
        return chain

    # --- Telemetry ---
    def record_success(self, provider_id: str, model: str, was_fallback: bool = False) -> None:
        with self._lock:
            self.telemetry["last_used_provider"] = provider_id
            self.telemetry["last_used_model"] = model
            self.telemetry["last_used_at"] = now_iso()
            self.telemetry["total_requests"] += 1
            if was_fallback:
                self.telemetry["fallback_switches"] += 1
            self._push_event(
                f"{'🔄 احتياطي' if was_fallback else '⚡ أساسي'} • {provider_id}/{model}"
            )

    def record_error(self, provider_id: str, model: str, err: str) -> None:
        with self._lock:
            short = f"{provider_id}/{model}: {err[:140]}"
            self.telemetry["last_error"] = short
            self._push_event(f"⚠️ فشل {short}")

    def _push_event(self, text: str) -> None:
        events = self.telemetry["recent_events"]
        events.insert(0, {"at": now_iso(), "text": text})
        del events[15:]

    # --- Live Connection Test & Model Discovery ---
    def test_provider_sync(
        self,
        provider_id: str,
        api_key_override: str | None = None,
        base_url_override: str | None = None,
    ) -> dict[str, Any]:
        if provider_id not in PROVIDER_CATALOG:
            return {"ok": False, "message": f"مزوّد غير معروف: {provider_id}"}
        meta = PROVIDER_CATALOG[provider_id]
        keys = parse_api_keys(api_key_override) if api_key_override else self.get_provider_keys(provider_id)
        if not keys:
            return {"ok": False, "message": "لا يوجد مفتاح API محفوظ أو مُدخل للاختبار."}
        key = keys[0]
        base_url = (base_url_override or self.get_provider_base_url(provider_id)).strip().rstrip("/")
        t0 = time.perf_counter()
        try:
            models = self._fetch_models_http(provider_id, key, base_url)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if models:
                with self._lock:
                    merged = _merge_models(meta["default_models"], models)
                    self._models_cache[provider_id] = merged
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "models_count": len(models),
                "models": self._models_cache.get(provider_id, meta["default_models"]),
                "message": f"الاتصال ناجح خلال {latency_ms}ms — تم اكتشاف {len(models)} نموذج متاح.",
            }
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": False,
                "latency_ms": latency_ms,
                "message": f"فشل الاتصال: {str(exc)[:220]}",
            }

    def fetch_models_sync(
        self,
        provider_id: str,
        api_key_override: str | None = None,
        base_url_override: str | None = None,
    ) -> dict[str, Any]:
        if provider_id not in PROVIDER_CATALOG:
            return {"ok": False, "models": [], "message": "مزوّد غير معروف"}
        meta = PROVIDER_CATALOG[provider_id]
        keys = parse_api_keys(api_key_override) if api_key_override else self.get_provider_keys(provider_id)
        if not keys:
            return {
                "ok": True,
                "live": False,
                "models": meta["default_models"],
                "message": "تم عرض القائمة الافتراضية (أضف مفتاح API لجلب النماذج الحية).",
            }
        base_url = (base_url_override or self.get_provider_base_url(provider_id)).strip().rstrip("/")
        try:
            fetched = self._fetch_models_http(provider_id, keys[0], base_url)
            merged = _merge_models(meta["default_models"], fetched)
            with self._lock:
                self._models_cache[provider_id] = merged
            return {
                "ok": True,
                "live": True,
                "models": merged,
                "message": f"تم جلب {len(fetched)} نموذج حي بنجاح.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "live": False,
                "models": self._models_cache.get(provider_id, meta["default_models"]),
                "message": f"تعذر الجلب الحي ({str(exc)[:140]}) — تم إبقاء القائمة الافتراضية.",
            }

    def _fetch_models_http(self, provider_id: str, api_key: str, base_url: str) -> list[str]:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            if provider_id == "gemini":
                r = client.get(
                    f"{base_url}/models",
                    params={"key": api_key, "pageSize": 100},
                )
                r.raise_for_status()
                data = r.json()
                models: list[str] = []
                for item in data.get("models", []):
                    methods = item.get("supportedGenerationMethods") or []
                    if "generateContent" not in methods:
                        continue
                    name = str(item.get("name", "")).replace("models/", "")
                    if not name or any(
                        skip in name
                        for skip in ("embedding", "aqa", "imagen", "veo", "-tts", "-image", "nano-banana", "transcribe", "robotics", "computer-use")
                    ):
                        continue
                    models.append(name)
                return models
            else:
                headers = {"Authorization": f"Bearer {api_key}"}
                if provider_id == "openrouter":
                    headers["HTTP-Referer"] = "https://github.com/sjadalarshd-gif/enki-agent"
                    headers["X-Title"] = "Enki Agent"
                r = client.get(f"{base_url}/models", headers=headers)
                r.raise_for_status()
                data = r.json()
                items = data.get("data") or []
                models = []
                for item in items:
                    mid = str(item.get("id", "")).strip()
                    if not mid:
                        continue
                    low = mid.lower()
                    if any(skip in low for skip in ("whisper", "tts", "embedding", "moderation", "guard", "dall-e", "audio")):
                        continue
                    if provider_id == "openrouter":
                        # Prioritize :free models first, plus popular flagship models
                        if ":free" in low or any(p in low for p in ("qwen", "deepseek", "gemini", "claude", "gpt-4", "llama-3.3")):
                            models.append(mid)
                    else:
                        models.append(mid)
                if provider_id == "openrouter":
                    # Put :free models at the top
                    free_m = [m for m in models if m.endswith(":free")]
                    paid_m = [m for m in models if not m.endswith(":free")]
                    models = free_m[:40] + paid_m[:30]
                return models[:80]


def _merge_models(curated: list[str], live: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    # Put curated models first if live is empty, or put curated intersection + live
    for m in curated + live:
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    return out[:90]


provider_store = ProviderStore()
