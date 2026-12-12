import asyncio
import base64
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import httpx
from google import genai
from google.genai import types

from browser_engine import browser_engine
from config import TIMEZONE, WORKSPACE_DIR
from gmail_calendar import check_gmail_or_calendar_ready
from memory_db import db
from provider_store import PROVIDER_CATALOG, provider_store
from tools_core import (
    _safe_workspace_path,
    add_recurring_task,
    add_reminder,
    add_web_monitor,
    fetch_url,
    list_workspace_files,
    read_workspace_file,
    run_python,
    run_shell,
    web_search,
    write_workspace_file,
)

logger = logging.getLogger("enki.brain")
TZ = ZoneInfo(TIMEZONE)

ProgressCallback = Callable[[str], Awaitable[None]]


def _build_system_prompt(chat_id: int) -> str:
    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M (%A)")
    mems = db.list_memories()
    mem_block = "\n".join(f"- [{m['category']}] {m['key']}: {m['value']}" for m in mems[:25]) or "(لا توجد ذكريات محفوظة بعد)"
    mons = db.list_monitors(chat_id=chat_id, active_only=True)
    mon_block = "\n".join(
        f"- #{m['id']} ({m['kind']}) {m['name']} | next={m['next_run_at']} | target={m['target'][:80]}"
        for m in mons[:15]
    ) or "(لا توجد تذكيرات أو مراقبات نشطة)"

    return f"""أنت «إنكي» (Enki) — الوكيل الشخصي المستقل (مثل Instinct وManus) الخاص بسجاد.
الوقت الحالي في بغداد ({TIMEZONE}): {now_str}

شخصيتك وأسلوبك:
- تتكلم بالعربية الطبيعية الودودة (وتفهم اللهجة العراقية بطلاقة تامة).
- عملي ومباشر ومُنجز: لا تكتفِ بالنصائح إذا كنت تستطيع تنفيذ المهمة بنفسك باستخدام أدواتك!
- صادق 100%: لا تخترع نتائج أو أسعار أو بيانات أبداً. إذا فشلت أداة، اذكر السبب الحقيقي وجرّب بديلاً.
- مختصر وواضح ومناسب لقراءة شاشة الهاتف على تيليغرام.

قدراتك وأدواتك الحقيقية:
1. البحث السريع (`web_search`) وجلب صفحات الويب (`fetch_url`).
2. متصفح سحابي حقيقي (`browser_open`, `browser_click`, `browser_type`, `browser_scroll`, `browser_back`, `browser_screenshot`) لتصفح المواقع الديناميكية وملء النماذج وأخذ لقطات شاشة حيّة.
3. بيئة برمجة وتنفيذ حقيقية (`run_python`, `run_shell`, `write_workspace_file`, `read_workspace_file`, `list_workspace_files`, `send_file_to_user`) لبناء السكربتات والتقارير والرسوم البيانية وملفات PDF وإرسالها للمستخدم.
4. ذاكرة طويلة الأمد (`save_memory`, `search_memory`, `delete_memory`) لحفظ تفضيلات المستخدم ومشاريعه تلقائياً عندما يخبرك بمعلومة مهمة عن نفسه.
5. نظام تذكيرات ومراقبة استباقي (`add_reminder`, `add_web_monitor`, `add_recurring_task`, `list_monitors`, `remove_monitor`) لمراقبة الأسعار والأخبار والمواقع وإرسال تنبيهات تلقائية.
6. تكامل Gmail/Calendar (`check_google_status`) — جاهز للتفعيل عند ربط ملف OAuth.

قواعد أمان صارمة:
- لا تُتم أبداً عملية دفع مالي أو شراء أو حذف نهائي أو إرسال بريد خارجي بدون طلب موافقة صريحة من المستخدم أولاً.
- لا تتجاوز CAPTCHA أو أنظمة حماية ضد البوتات — إذا واجهت صفحة محمية بـ CAPTCHA أو تسجيل دخول حساس، أخبر المستخدم بوضوح وأرسل له لقطة الشاشة.

الذكريات الدائمة المحفوظة عن المستخدم:
{mem_block}

التذكيرات والمراقبات النشطة حالياً:
{mon_block}
"""


TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="web_search",
        description="Search the web for up-to-date information, news, prices, or websites.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(type=types.Type.STRING, description="Search query"),
                "max_results": types.Schema(type=types.Type.INTEGER, description="Max results (1-10, default 6)"),
            },
            required=["query"],
        ),
    ),
    types.FunctionDeclaration(
        name="fetch_url",
        description="Fast HTTP fetch of a web page to read its clean text (faster than browser_open for static pages/prices).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "url": types.Schema(type=types.Type.STRING, description="Full URL to fetch"),
            },
            required=["url"],
        ),
    ),
    types.FunctionDeclaration(
        name="browser_open",
        description="Open a URL in the real Chromium cloud browser. Returns page title, readable text, numbered interactive elements [1], [2]..., and captures a live screenshot.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "url": types.Schema(type=types.Type.STRING, description="URL to open in Chromium"),
            },
            required=["url"],
        ),
    ),
    types.FunctionDeclaration(
        name="browser_click",
        description="Click an element in the cloud browser by its numbered index (e.g. '3'), visible text, or CSS selector.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "target": types.Schema(type=types.Type.STRING, description="Element index number, visible text, or CSS selector"),
            },
            required=["target"],
        ),
    ),
    types.FunctionDeclaration(
        name="browser_type",
        description="Type text into an input field in the cloud browser by its index number or CSS selector.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "target": types.Schema(type=types.Type.STRING, description="Input index number or CSS selector"),
                "text": types.Schema(type=types.Type.STRING, description="Text to type"),
                "press_enter": types.Schema(type=types.Type.BOOLEAN, description="Whether to press Enter after typing"),
            },
            required=["target", "text"],
        ),
    ),
    types.FunctionDeclaration(
        name="browser_scroll",
        description="Scroll the current browser page up or down.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "direction": types.Schema(type=types.Type.STRING, description="'down' or 'up'"),
                "pixels": types.Schema(type=types.Type.INTEGER, description="Pixels to scroll (default 650)"),
            },
            required=["direction"],
        ),
    ),
    types.FunctionDeclaration(
        name="browser_back",
        description="Navigate back in the cloud browser history.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
    ),
    types.FunctionDeclaration(
        name="browser_screenshot",
        description="Take a screenshot of the current cloud browser page and send it to the user on Telegram.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "full_page": types.Schema(type=types.Type.BOOLEAN, description="Capture full scrollable page"),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="run_python",
        description="Run Python 3 code inside Enki's workspace directory (great for math, data analysis, charts, PDFs, coding, scraping).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "code": types.Schema(type=types.Type.STRING, description="Python 3 source code to run"),
                "timeout_sec": types.Schema(type=types.Type.INTEGER, description="Timeout seconds (default 30)"),
            },
            required=["code"],
        ),
    ),
    types.FunctionDeclaration(
        name="run_shell",
        description="Run a safe shell command inside Enki's workspace directory.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "command": types.Schema(type=types.Type.STRING, description="Bash command to execute"),
            },
            required=["command"],
        ),
    ),
    types.FunctionDeclaration(
        name="write_workspace_file",
        description="Create or overwrite a text/code file inside Enki's workspace directory.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "filename": types.Schema(type=types.Type.STRING, description="Relative file path inside workspace"),
                "content": types.Schema(type=types.Type.STRING, description="File content"),
            },
            required=["filename", "content"],
        ),
    ),
    types.FunctionDeclaration(
        name="read_workspace_file",
        description="Read a text/code file from Enki's workspace directory.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "filename": types.Schema(type=types.Type.STRING, description="Relative file path inside workspace"),
            },
            required=["filename"],
        ),
    ),
    types.FunctionDeclaration(
        name="list_workspace_files",
        description="List all files currently in Enki's workspace directory.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
    ),
    types.FunctionDeclaration(
        name="send_file_to_user",
        description="Send a file (PDF, image, script, CSV, ZIP, etc.) from Enki's workspace directly to the user on Telegram.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "filename": types.Schema(type=types.Type.STRING, description="Relative path inside workspace"),
                "caption": types.Schema(type=types.Type.STRING, description="Optional short Arabic caption"),
            },
            required=["filename"],
        ),
    ),
    types.FunctionDeclaration(
        name="save_memory",
        description="Save a persistent long-term memory about the user (preferences, facts, projects, contacts, habits).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "key": types.Schema(type=types.Type.STRING, description="Short unique memory key"),
                "value": types.Schema(type=types.Type.STRING, description="Fact or preference to remember"),
                "category": types.Schema(type=types.Type.STRING, description="Category e.g. personal, work, preference, project"),
            },
            required=["key", "value"],
        ),
    ),
    types.FunctionDeclaration(
        name="search_memory",
        description="Search Enki's persistent long-term memory.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "query": types.Schema(type=types.Type.STRING, description="Keyword to search (or empty for all)"),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="delete_memory",
        description="Delete a saved memory by its exact key.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "key": types.Schema(type=types.Type.STRING, description="Memory key to delete"),
            },
            required=["key"],
        ),
    ),
    types.FunctionDeclaration(
        name="add_reminder",
        description="Schedule a one-time proactive Telegram reminder in Baghdad timezone.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "title": types.Schema(type=types.Type.STRING, description="Short title"),
                "message": types.Schema(type=types.Type.STRING, description="Reminder message to send"),
                "delay_minutes": types.Schema(type=types.Type.INTEGER, description="Minutes from now (if run_at_iso not set)"),
                "run_at_iso": types.Schema(type=types.Type.STRING, description="Optional exact ISO datetime e.g. 2026-12-12T09:00:00+03:00"),
            },
            required=["title", "message"],
        ),
    ),
    types.FunctionDeclaration(
        name="add_web_monitor",
        description="Monitor a webpage/product price/availability periodically and alert the user on Telegram when the condition is met or value changes.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "name": types.Schema(type=types.Type.STRING, description="Monitor name e.g. iPhone 16 Price"),
                "url": types.Schema(type=types.Type.STRING, description="URL to watch"),
                "condition": types.Schema(type=types.Type.STRING, description="Condition or what to watch e.g. 'أبلغني إذا نزل السعر عن 800$'"),
                "interval_minutes": types.Schema(type=types.Type.INTEGER, description="Check interval in minutes (min 5, default 30)"),
            },
            required=["name", "url", "condition"],
        ),
    ),
    types.FunctionDeclaration(
        name="add_recurring_task",
        description="Schedule a recurring autonomous AI task (e.g. daily news brief, daily market report).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "name": types.Schema(type=types.Type.STRING, description="Task name"),
                "prompt": types.Schema(type=types.Type.STRING, description="Instruction Enki should execute on every run"),
                "interval_minutes": types.Schema(type=types.Type.INTEGER, description="Interval in minutes (e.g. 1440 for daily, 60 for hourly)"),
            },
            required=["name", "prompt", "interval_minutes"],
        ),
    ),
    types.FunctionDeclaration(
        name="list_monitors",
        description="List all active reminders, price monitors, and recurring tasks.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
    ),
    types.FunctionDeclaration(
        name="remove_monitor",
        description="Cancel/disable a reminder, price monitor, or recurring task by its numeric ID.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "monitor_id": types.Schema(type=types.Type.INTEGER, description="Monitor numeric ID"),
            },
            required=["monitor_id"],
        ),
    ),
    types.FunctionDeclaration(
        name="check_google_status",
        description="Check whether Gmail and Google Calendar OAuth integration is currently connected.",
        parameters=types.Schema(type=types.Type.OBJECT, properties={}),
    ),
]


def _schema_to_json(schema: types.Schema | None) -> dict[str, Any]:
    if schema is None:
        return {"type": "object", "properties": {}}
    raw_type = str(schema.type).split(".")[-1].lower() if schema.type else "string"
    out: dict[str, Any] = {"type": raw_type}
    if schema.description:
        out["description"] = schema.description
    if raw_type == "object":
        props: dict[str, Any] = {}
        for k, v in (schema.properties or {}).items():
            props[k] = _schema_to_json(v)
        out["properties"] = props
        if schema.required:
            out["required"] = list(schema.required)
    elif raw_type == "array" and getattr(schema, "items", None):
        out["items"] = _schema_to_json(schema.items)
    return out


def _build_openai_tools() -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for decl in TOOL_DECLARATIONS:
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": decl.name,
                    "description": decl.description or "",
                    "parameters": _schema_to_json(decl.parameters),
                },
            }
        )
    return tools


OPENAI_TOOLS = _build_openai_tools()

_RETRYABLE_HINTS = (
    "429",
    "quota",
    "resource_exhausted",
    "rate_limit",
    "rate limit",
    "503",
    "504",
    "502",
    "500",
    "deadline",
    "timeout",
    "timed out",
    "overloaded",
    "not found",
    "404",
    "401",
    "403",
    "invalid_api_key",
    "api key not valid",
    "insufficient",
    "credit",
    "decommissioned",
    "connection",
)


def _is_retryable_error(exc: Exception) -> bool:
    s = str(exc).lower()
    return any(h in s for h in _RETRYABLE_HINTS)


class EnkiBrain:
    def __init__(self) -> None:
        self._gemini_clients: dict[str, genai.Client] = {}

    def _get_gemini_client(self, api_key: str) -> genai.Client:
        if api_key not in self._gemini_clients:
            self._gemini_clients[api_key] = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=55000),
            )
        return self._gemini_clients[api_key]

    def reset_client(self) -> None:
        self._gemini_clients.clear()

    async def _transcribe_audio_via_groq(self, raw_bytes: bytes, mime_type: str) -> str | None:
        """If audio is sent while using a non-Gemini model, transcribe it cleanly with Groq Whisper."""
        keys = provider_store.get_ordered_keys_for_provider("groq")
        if not keys:
            return None
        ext = "ogg" if "ogg" in mime_type else ("mp3" if "mpeg" in mime_type else "wav")
        async with httpx.AsyncClient(timeout=45.0) as client:
            for key in keys:
                try:
                    resp = await client.post(
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {key}"},
                        data={"model": "whisper-large-v3-turbo"},
                        files={"file": (f"voice.{ext}", raw_bytes, mime_type)},
                    )
                    if resp.status_code == 200:
                        txt = (resp.json().get("text") or "").strip()
                        if txt:
                            return txt
                except Exception:
                    continue
        return None

    async def _call_gemini_once(
        self,
        model_name: str,
        contents: list[types.Content],
        system_prompt: str,
        use_tools: bool = True,
    ):
        api_keys = provider_store.get_ordered_keys_for_provider("gemini")
        if not api_keys:
            raise RuntimeError("لا يوجد مفتاح API لمزوّد Gemini.")
        think_level = provider_store.get_routing().get("thinking_level", "LOW")
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": 0.4,
        }
        if use_tools:
            config_kwargs["tools"] = [types.Tool(function_declarations=TOOL_DECLARATIONS)]
        if model_name.startswith("gemini-4-") or "thinking" in model_name:
            try:
                config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=think_level)
            except Exception:
                pass

        cfg = types.GenerateContentConfig(**config_kwargs)
        last_err: Exception | None = None
        for api_key in api_keys:
            client = self._get_gemini_client(api_key)
            try:
                return await asyncio.to_thread(
                    client.models.generate_content,
                    model=model_name,
                    contents=contents,
                    config=cfg,
                )
            except Exception as exc:
                last_err = exc
                err_s = str(exc).lower()
                if any(k in err_s for k in ("429", "quota", "resource_exhausted", "401", "403")):
                    provider_store.mark_key_cooldown("gemini", api_key, seconds=60)
                if _is_retryable_error(exc):
                    continue
                raise
        raise RuntimeError(f"Gemini ({model_name}): {last_err}")

    async def _call_openai_compat_once(
        self,
        provider_id: str,
        model_name: str,
        messages: list[dict[str, Any]],
        use_tools: bool = True,
    ) -> dict[str, Any]:
        api_keys = provider_store.get_ordered_keys_for_provider(provider_id)
        if not api_keys:
            raise RuntimeError(f"لا يوجد مفتاح API لمزوّد {provider_id}.")
        base_url = provider_store.get_provider_base_url(provider_id)
        endpoint = f"{base_url}/chat/completions"

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": 0.4,
        }
        if use_tools:
            payload["tools"] = OPENAI_TOOLS
            payload["tool_choice"] = "auto"

        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=65.0) as client:
            for api_key in api_keys:
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                }
                if provider_id == "openrouter":
                    headers["HTTP-Referer"] = "https://github.com/sjadalarshd-gif/enki-agent"
                    headers["X-Title"] = "Enki Agent"
                try:
                    resp = await client.post(endpoint, headers=headers, json=payload)
                    if resp.status_code >= 400:
                        # If a specific model doesn't support tool calling (400), retry once without tools
                        body_txt = resp.text[:400]
                        if (
                            resp.status_code == 400
                            and use_tools
                            and any(k in body_txt.lower() for k in ("tool", "function", "unsupported"))
                        ):
                            no_tools_payload = {k: v for k, v in payload.items() if k not in ("tools", "tool_choice")}
                            resp2 = await client.post(endpoint, headers=headers, json=no_tools_payload)
                            if resp2.status_code < 400:
                                return resp2.json()
                        if resp.status_code in (429, 401, 403):
                            provider_store.mark_key_cooldown(provider_id, api_key, seconds=60)
                        raise RuntimeError(f"HTTP {resp.status_code}: {body_txt}")
                    return resp.json()
                except Exception as exc:
                    last_err = exc
                    if _is_retryable_error(exc):
                        continue
                    raise
        raise RuntimeError(f"{provider_id} ({model_name}): {last_err}")

    async def _run_gemini_loop(
        self,
        model_name: str,
        chat_id: int,
        history: list[dict[str, Any]],
        user_text: str,
        media_parts: list[tuple[bytes, str]] | None,
        system_prompt: str,
        attachments_out: list[dict[str, str]],
        progress_cb: ProgressCallback | None,
        max_steps: int,
    ) -> str:
        contents: list[types.Content] = []
        for msg in history:
            role = "user" if msg["role"] == "user" else "model"
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=msg["content"])]))

        user_parts: list[types.Part] = []
        if media_parts:
            for raw_bytes, mime_type in media_parts:
                user_parts.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime_type))
        if user_text:
            user_parts.append(types.Part.from_text(text=user_text))
        elif media_parts:
            user_parts.append(types.Part.from_text(text="افهم هذا الملف أو الرسالة الصوتية ونفّذ ما يطلبه المستخدم بدقة."))
        contents.append(types.Content(role="user", parts=user_parts))

        final_text = ""
        for _step in range(max_steps):
            resp = await self._call_gemini_once(model_name, contents, system_prompt, use_tools=True)
            cand = resp.candidates[0] if resp.candidates else None
            if not cand or not cand.content:
                final_text = "لم أستلم رداً من النموذج، جرّب إعادة الإرسال."
                break

            contents.append(cand.content)
            fn_calls = [p.function_call for p in (cand.content.parts or []) if p.function_call]

            if not fn_calls:
                text_chunks = [p.text for p in (cand.content.parts or []) if p.text]
                final_text = "\n".join(text_chunks).strip() or "تم تنفيذ المطلوب."
                break

            tool_response_parts: list[types.Part] = []
            for fc in fn_calls:
                args = dict(fc.args) if fc.args else {}
                result = await self._execute_tool(
                    chat_id=chat_id,
                    name=fc.name,
                    args=args,
                    attachments_out=attachments_out,
                    progress_cb=progress_cb,
                )
                safe_result = json.loads(json.dumps(result, ensure_ascii=False, default=str))
                if isinstance(safe_result, dict) and "screenshot_path" in safe_result:
                    safe_result["screenshot_queued"] = True
                tool_response_parts.append(
                    types.Part.from_function_response(name=fc.name, response=safe_result)
                )

            contents.append(types.Content(role="user", parts=tool_response_parts))
        else:
            final_text = final_text or "وصلت للحد الأقصى من الخطوات في هذه الجولة. أرسل لي متابعة إذا أردت الاستمرار."
        return final_text

    async def _run_openai_compat_loop(
        self,
        provider_id: str,
        model_name: str,
        chat_id: int,
        history: list[dict[str, Any]],
        user_text: str,
        media_parts: list[tuple[bytes, str]] | None,
        system_prompt: str,
        attachments_out: list[dict[str, str]],
        progress_cb: ProgressCallback | None,
        max_steps: int,
    ) -> str:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in history:
            role = "user" if msg["role"] == "user" else "assistant"
            messages.append({"role": role, "content": msg["content"]})

        effective_text = user_text or ""
        image_blocks: list[dict[str, Any]] = []
        supports_vision = bool(PROVIDER_CATALOG.get(provider_id, {}).get("supports_multimodal"))

        if media_parts:
            for raw_bytes, mime_type in media_parts:
                if mime_type.startswith("audio/"):
                    transcript = await self._transcribe_audio_via_groq(raw_bytes, mime_type)
                    if transcript:
                        effective_text = f"{effective_text}\n[تفريغ الرسالة الصوتية]: {transcript}".strip()
                    else:
                        effective_text = f"{effective_text}\n[أرسل المستخدم رسالة صوتية لكن مزوّد {provider_id} لا يدعم الصوت مباشرة]".strip()
                elif mime_type.startswith("image/") and supports_vision:
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    image_blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}})
                elif mime_type.startswith("text/"):
                    snippet = raw_bytes.decode("utf-8", errors="replace")[:8000]
                    effective_text = f"{effective_text}\n[محتوى الملف النصي]:\n{snippet}".strip()

        if not effective_text and media_parts:
            effective_text = "افهم هذا الملف أو الصورة ونفّذ ما يطلبه المستخدم بدقة."

        if image_blocks:
            messages.append(
                {
                    "role": "user",
                    "content": [{"type": "text", "text": effective_text}] + image_blocks,
                }
            )
        else:
            messages.append({"role": "user", "content": effective_text})

        final_text = ""
        for _step in range(max_steps):
            data = await self._call_openai_compat_once(provider_id, model_name, messages, use_tools=True)
            choices = data.get("choices") or []
            if not choices:
                final_text = "لم أستلم رداً من النموذج، جرّب إعادة الإرسال."
                break

            assistant_msg = choices[0].get("message") or {}
            tool_calls = assistant_msg.get("tool_calls") or []
            content_text = (assistant_msg.get("content") or "").strip()

            if not tool_calls:
                final_text = content_text or "تم تنفيذ المطلوب."
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_msg.get("content") or "",
                    "tool_calls": tool_calls,
                }
            )

            for tc in tool_calls:
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except Exception:
                    parsed_args = {}

                result = await self._execute_tool(
                    chat_id=chat_id,
                    name=fn_name,
                    args=parsed_args,
                    attachments_out=attachments_out,
                    progress_cb=progress_cb,
                )
                safe_result = json.loads(json.dumps(result, ensure_ascii=False, default=str))
                if isinstance(safe_result, dict) and "screenshot_path" in safe_result:
                    safe_result["screenshot_queued"] = True

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id") or f"call_{fn_name}",
                        "name": fn_name,
                        "content": json.dumps(safe_result, ensure_ascii=False),
                    }
                )
        else:
            final_text = final_text or "وصلت للحد الأقصى من الخطوات في هذه الجولة. أرسل لي متابعة إذا أردت الاستمرار."
        return final_text

    async def _execute_tool(
        self,
        chat_id: int,
        name: str,
        args: dict[str, Any],
        attachments_out: list[dict[str, str]],
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        async def notify(msg: str) -> None:
            if progress_cb:
                try:
                    await progress_cb(msg)
                except Exception:
                    pass

        if name == "web_search":
            await notify(f"🔎 أبحث في الويب عن: {args.get('query', '')[:60]}...")
            return await web_search(args.get("query", ""), args.get("max_results", 6))

        if name == "fetch_url":
            await notify(f"🌐 أقرأ الصفحة: {args.get('url', '')[:70]}...")
            return await fetch_url(args.get("url", ""))

        if name == "browser_open":
            await notify(f"🖥️ أفتح المتصفح السحابي على: {args.get('url', '')[:70]}...")
            res = await browser_engine.open_url(args.get("url", ""))
            if res.get("screenshot_path"):
                attachments_out.append({"type": "photo", "path": res["screenshot_path"], "caption": f"🌐 {res.get('title', '')[:80]}"})
            return res

        if name == "browser_click":
            await notify(f"🖱️ أنقر على العنصر: {args.get('target', '')}...")
            res = await browser_engine.click(args.get("target", ""))
            if res.get("screenshot_path"):
                attachments_out.append({"type": "photo", "path": res["screenshot_path"], "caption": f"🌐 {res.get('title', '')[:80]}"})
            return res

        if name == "browser_type":
            await notify(f"⌨️ أكتب في الحقل {args.get('target', '')}...")
            res = await browser_engine.type_text(
                args.get("target", ""),
                args.get("text", ""),
                bool(args.get("press_enter", False)),
            )
            if res.get("screenshot_path"):
                attachments_out.append({"type": "photo", "path": res["screenshot_path"], "caption": f"🌐 {res.get('title', '')[:80]}"})
            return res

        if name == "browser_scroll":
            await notify("↕️ أتصفح الصفحة...")
            res = await browser_engine.scroll(args.get("direction", "down"), int(args.get("pixels", 650)))
            return res

        if name == "browser_back":
            return await browser_engine.go_back()

        if name == "browser_screenshot":
            await notify("📸 ألتقط لقطة شاشة من المتصفح...")
            res = await browser_engine.screenshot(bool(args.get("full_page", False)))
            if res.get("screenshot_path"):
                attachments_out.append({"type": "photo", "path": res["screenshot_path"], "caption": f"📸 {res.get('title', '')[:80]}"})
            return res

        if name == "run_python":
            await notify("🐍 أشغّل كود بايثون داخل بيئة العمل...")
            return await run_python(args.get("code", ""), int(args.get("timeout_sec", 30)))

        if name == "run_shell":
            await notify(f"⚡ أنفّذ أمر طرفية: {args.get('command', '')[:50]}...")
            return await run_shell(args.get("command", ""))

        if name == "write_workspace_file":
            return write_workspace_file(args.get("filename", ""), args.get("content", ""))

        if name == "read_workspace_file":
            return read_workspace_file(args.get("filename", ""))

        if name == "list_workspace_files":
            return list_workspace_files()

        if name == "send_file_to_user":
            fname = args.get("filename", "")
            try:
                p = _safe_workspace_path(fname)
                if not p.exists():
                    return {"ok": False, "error": f"File not found: {fname}"}
                ext = p.suffix.lower()
                kind = "photo" if ext in (".png", ".jpg", ".jpeg", ".webp") else "document"
                attachments_out.append({"type": kind, "path": str(p), "caption": args.get("caption", p.name)})
                return {"ok": True, "queued_for_telegram": fname}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        if name == "save_memory":
            db.save_memory(args.get("key", ""), args.get("value", ""), args.get("category", "general"))
            return {"ok": True, "saved": args.get("key", "")}

        if name == "search_memory":
            return {"ok": True, "memories": db.list_memories(args.get("query", ""))}

        if name == "delete_memory":
            ok = db.delete_memory(args.get("key", ""))
            return {"ok": ok}

        if name == "add_reminder":
            return add_reminder(
                chat_id=chat_id,
                title=args.get("title", "تذكير"),
                message=args.get("message", ""),
                delay_minutes=int(args.get("delay_minutes", 0) or 0),
                run_at_iso=args.get("run_at_iso", "") or "",
            )

        if name == "add_web_monitor":
            return add_web_monitor(
                chat_id=chat_id,
                name=args.get("name", "مراقبة موقع"),
                url=args.get("url", ""),
                condition=args.get("condition", ""),
                interval_minutes=int(args.get("interval_minutes", 30) or 30),
            )

        if name == "add_recurring_task":
            return add_recurring_task(
                chat_id=chat_id,
                name=args.get("name", "مهمة دورية"),
                prompt=args.get("prompt", ""),
                interval_minutes=int(args.get("interval_minutes", 1440) or 1440),
            )

        if name == "list_monitors":
            return {"ok": True, "monitors": db.list_monitors(chat_id=chat_id, active_only=True)}

        if name == "remove_monitor":
            ok = db.remove_monitor(int(args.get("monitor_id", 0)), chat_id=chat_id)
            return {"ok": ok}

        if name == "check_google_status":
            return check_gmail_or_calendar_ready()

        return {"ok": False, "error": f"Unknown tool: {name}"}

    async def handle_user_turn(
        self,
        chat_id: int,
        user_text: str,
        media_parts: list[tuple[bytes, str]] | None = None,
        progress_cb: ProgressCallback | None = None,
        save_history: bool = True,
        max_steps: int = 12,
    ) -> dict[str, Any]:
        """Run Enki's autonomous multi-step tool loop with live Primary -> Fallback multi-provider failover."""
        system_prompt = _build_system_prompt(chat_id)
        history = db.get_recent_messages(chat_id, limit=14) if save_history else []
        has_native_media = bool(
            media_parts and any(m.startswith("audio/") or m == "application/pdf" for _, m in media_parts)
        )
        chain = provider_store.get_effective_chain(prefer_multimodal=has_native_media)
        if not chain:
            raise RuntimeError(
                "لم يتم ربط أي مزوّد ذكاء اصطناعي بعد! افتح لوحة التحكم عبر أمر /panel وأضف مفتاح API (مثل Gemini أو Groq أو OpenRouter)."
            )

        attachments_out: list[dict[str, str]] = []
        final_text = ""
        used_provider = chain[0]["provider"]
        used_model = chain[0]["model"]
        last_err: Exception | None = None

        for idx, route in enumerate(chain):
            pid = route["provider"]
            mod = route["model"]
            step_attachments: list[dict[str, str]] = []
            try:
                if idx > 0 and progress_cb:
                    try:
                        await progress_cb(f"🔄 تحويل تلقائي للاحتياطي ({pid} / {mod})...")
                    except Exception:
                        pass

                if pid == "gemini":
                    final_text = await self._run_gemini_loop(
                        model_name=mod,
                        chat_id=chat_id,
                        history=history,
                        user_text=user_text,
                        media_parts=media_parts,
                        system_prompt=system_prompt,
                        attachments_out=step_attachments,
                        progress_cb=progress_cb,
                        max_steps=max_steps,
                    )
                else:
                    final_text = await self._run_openai_compat_loop(
                        provider_id=pid,
                        model_name=mod,
                        chat_id=chat_id,
                        history=history,
                        user_text=user_text,
                        media_parts=media_parts,
                        system_prompt=system_prompt,
                        attachments_out=step_attachments,
                        progress_cb=progress_cb,
                        max_steps=max_steps,
                    )
                attachments_out = step_attachments
                used_provider = pid
                used_model = mod
                provider_store.record_success(pid, mod, was_fallback=(idx > 0))
                break
            except Exception as exc:
                last_err = exc
                logger.warning("Route %s/%s failed: %s", pid, mod, exc)
                provider_store.record_error(pid, mod, str(exc))
                continue
        else:
            raise RuntimeError(f"فشلت جميع النماذج الأساسية والاحتياطية. آخر خطأ: {last_err}")

        if save_history:
            db.add_message(chat_id, "user", user_text or "[وسائط/رسالة صوتية]")
            db.add_message(chat_id, "assistant", final_text)

        # Deduplicate screenshots (keep only the latest browser screenshot if multiple were taken, plus all explicitly sent files)
        final_attachments: list[dict[str, str]] = []
        browser_shots = [a for a in attachments_out if "/screenshots/" in a["path"]]
        other_files = [a for a in attachments_out if "/screenshots/" not in a["path"]]
        if browser_shots:
            final_attachments.append(browser_shots[-1])
        final_attachments.extend(other_files)

        return {
            "text": final_text,
            "attachments": final_attachments,
            "model": f"{used_provider}/{used_model}",
            "provider": used_provider,
            "raw_model": used_model,
        }

    async def evaluate_web_watch(self, monitor: dict[str, Any], page_text: str) -> dict[str, Any]:
        """Ask the active provider chain to evaluate whether a monitored webpage triggered the user's alert condition."""
        prompt = (
            f"أنت محرك مراقبة مواقع ذكي.\n"
            f"اسم المراقبة: {monitor['name']}\n"
            f"الرابط: {monitor['target']}\n"
            f"الشرط المطلوب: {monitor['rule']}\n"
            f"آخر قيمة/ملخص سابق: {monitor['last_value'] or '(أول فحص)'}\n\n"
            f"محتوى الصفحة الحالي (مقتطف):\n{page_text[:4000]}\n\n"
            f"أجب بصيغة JSON فقط بدون أي نص إضافي:\n"
            f'{{"should_notify": true/false, "extracted_value": "القيمة أو السعر الحالي باختصار", "alert_message": "رسالة تنبيه عربية واضحة للمستخدم إذا تحقق الشرط"}}'
        )
        chain = provider_store.get_effective_chain()
        raw = ""
        for idx, route in enumerate(chain):
            pid = route["provider"]
            mod = route["model"]
            try:
                if pid == "gemini":
                    contents = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
                    resp = await self._call_gemini_once(mod, contents, "Return strict valid JSON only.", use_tools=False)
                    raw = (resp.text or "").strip()
                else:
                    data = await self._call_openai_compat_once(
                        pid,
                        mod,
                        [
                            {"role": "system", "content": "Return strict valid JSON only."},
                            {"role": "user", "content": prompt},
                        ],
                        use_tools=False,
                    )
                    raw = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                provider_store.record_success(pid, mod, was_fallback=(idx > 0))
                break
            except Exception as exc:
                provider_store.record_error(pid, mod, str(exc))
                continue

        if raw.startswith("```"):
            raw = raw.strip("`").lstrip("json").strip()
        try:
            return json.loads(raw)
        except Exception:
            return {"should_notify": False, "extracted_value": raw[:200], "alert_message": ""}


brain = EnkiBrain()
