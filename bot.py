import asyncio
import logging
import os
import threading
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from agent_brain import brain
from browser_engine import browser_engine
from config import (
    DATA_DIR,
    MODEL_ALIASES,
    TELEGRAM_BOT_TOKEN,
    WORKSPACE_DIR,
    get_allowed_user_id,
    get_panel_port,
    get_public_panel_url,
    set_allowed_user_id,
)
from gmail_calendar import google_status_message
from memory_db import db
from provider_store import provider_store
from scheduler_service import run_due_monitors
from tools_core import list_workspace_files
from web_panel import set_bot_event_loop, start_web_panel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("enki.bot")


def _check_and_bind_owner(update: Update) -> bool:
    user = update.effective_user
    if not user:
        return False
    allowed = get_allowed_user_id()
    if allowed is None:
        set_allowed_user_id(user.id)
        logger.info("Locked Enki bot exclusively to owner user_id=%s (%s)", user.id, user.username)
        return True
    return user.id == allowed


async def _send_long_text(update: Update, text: str) -> None:
    chunk_size = 3900
    for i in range(0, len(text), chunk_size):
        chunk = text[i : i + chunk_size]
        try:
            await update.effective_message.reply_text(chunk, parse_mode="Markdown")
        except Exception:
            await update.effective_message.reply_text(chunk)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        await update.effective_message.reply_text("🔒 هذا الوكيل الشخصي خاص بصاحبه فقط.")
        return

    await update.effective_message.reply_text(
        "👋 أهلاً بك! أنا **إنكي (Enki)** — وكيلك الشخصي المستقل.\n"
        "🔒 تم قفل البوت على حسابك فقط لحماية خصوصيتك.\n\n"
        "⚡ **ماذا أستطيع أن أفعل لك الآن؟**\n"
        "• 🌐 تصفح المواقع الحقيقي بالمتصفح السحابي + لقطات شاشة حيّة\n"
        "• 🐍 كتابة وتشغيل الأكواد وتحليل الملفات وبناء تقارير/PDF/صور وإرسالها لك\n"
        "• 👁️ مراقبة الأسعار والمواقع والأخبار وإرسال تنبيهات تلقائية\n"
        "• ⏰ تذكيرات ذكية ومهام دورية يومية\n"
        "• 🎙️ فهم الرسائل الصوتية والصور والملفات بالعربي والعراقي\n"
        "• 🧠 ذاكرة دائمة تتذكر تفضيلاتك ومشاريعك\n"
        "• 🎛️ لوحة تحكم ويب كاملة عبر `/panel` لاختيار المزوّدين والنموذج الأساسي والاحتياطي\n\n"
        "جرّب الآن! اكتب لي أو أرسل فويس نوت بأي مهمة تريدها 🚀",
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    await update.effective_message.reply_text(
        "📖 **أوامر إنكي السريعة:**\n"
        "• `/panel` — فتح لوحة التحكم الويب (إدارة المزوّدين، المفاتيح، الأساسي والاحتياطي)\n"
        "• `/model` — عرض أو تبديل النموذج الأساسي سريعاً (`flash` / `lite` / `groq` / `openrouter` / `cerebras`)\n"
        "• `/think` — مستوى التفكير (`low` / `medium` / `high`)\n"
        "• `/status` — حالة الوكيل والمزوّدين المتصلين وسلسلة الاحتياط\n"
        "• `/memory` — عرض الذكريات الدائمة المحفوظة عنك\n"
        "• `/monitors` — عرض التذكيرات ومراقبات الأسعار النشطة\n"
        "• `/files` — عرض الملفات الموجودة في مساحة عمل إنكي\n"
        "• `/screenshot` — أخذ لقطة شاشة فورية للمتصفح السحابي\n"
        "• `/connect_google` — طريقة ربط Gmail وGoogle Calendar\n"
        "• `/clear` — مسح سجل المحادثة الحالية (مع بقاء الذاكرة الدائمة)",
        parse_mode="Markdown",
    )


async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    base_url = get_public_panel_url().rstrip("/")
    token = provider_store.issue_session_token(ttl_seconds=86400)
    magic_url = f"{base_url}/?token={token}"
    pwd = provider_store.get_panel_password()
    routing = provider_store.get_routing()
    chain = provider_store.get_effective_chain()

    text = (
        "🎛️ **لوحة تحكم إنكي (Enki Control Center)**\n\n"
        f"• الرابط المباشر: {base_url}\n"
        f"• كلمة المرور: `{pwd}`\n"
        f"• رابط الفحص 24/7 (`cron-job.org`): `{base_url}/health`\n\n"
        f"⚡ الأساسي الحالي: `{routing['primary']['provider']}/{routing['primary']['model']}`\n"
        f"🛡️ المسارات الجاهزة: `{len(chain)}` مسار نشط\n\n"
        "_اضغط الزر بالأسفل للدخول التلقائي بضغطة واحدة (صالح لمدة 24 ساعة)._"
    )
    if base_url.startswith("https://"):
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🌐 فتح لوحة التحكم (دخول تلقائي)", url=magic_url)]])
        await update.effective_message.reply_text(text, parse_mode="Markdown", reply_markup=kb)
    else:
        await update.effective_message.reply_text(
            text + f"\n\n🔗 رابط الدخول التلقائي المحلي:\n`{magic_url}`",
            parse_mode="Markdown",
        )


async def cmd_model(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    args = context.args or []
    routing = provider_store.get_routing()
    if not args:
        chain = provider_store.get_effective_chain()
        chain_lines = "\n".join(
            f"  {i + 1}. `{c['provider']}/{c['model']}`" for i, c in enumerate(chain[:6])
        ) or "  _(لا يوجد مزوّد مربوط بعد — افتح /panel)_"
        await update.effective_message.reply_text(
            f"🧠 **النموذج الأساسي:** `{routing['primary']['provider']}/{routing['primary']['model']}`\n"
            f"💭 **مستوى التفكير:** `{routing['thinking_level']}`\n\n"
            f"🛡️ **سلسلة التوجيه والاحتياط النشطة:**\n{chain_lines}\n\n"
            "للتبديل السريع:\n"
            "• `/model neon` — Gemini 4 Neon\n"
            "• `/model hydrogen` — Gemini 4 Hydrogen\n"
            "• `/model carbon` — Gemini 4 Carbon\n"
            "• `/model argon` — Gemini 4 Argon\n"
            "• `/model flash38` — Gemini 3.8 Flash\n"
            "• `/model flash` — Gemini 3.5 Flash\n"
            "• `/model groq` — Groq GPT-OSS 120B\n"
            "• `/model openrouter` — OpenRouter Free\n"
            "• `/model cerebras` — Cerebras Llama 3.3 70B\n"
            "• أو اكتب `/model provider/model-id`\n"
            "• وللتحكم الكامل بالأساسي والاحتياطي: `/panel`",
            parse_mode="Markdown",
        )
        return

    raw_choice = args[0].strip()
    choice_low = raw_choice.lower()
    if choice_low in MODEL_ALIASES:
        prov, mod = MODEL_ALIASES[choice_low]
    elif "/" in raw_choice and raw_choice.split("/", 1)[0].lower() in ("gemini", "groq", "openrouter", "cerebras", "openai"):
        prov, mod = raw_choice.split("/", 1)
        prov = prov.lower()
    else:
        await update.effective_message.reply_text(
            "خيار غير معروف. استخدم `flash` أو `lite` أو `groq` أو `openrouter` أو `cerebras` أو الصيغة `provider/model` أو افتح `/panel`.",
            parse_mode="Markdown",
        )
        return

    old_primary = routing["primary"]
    new_fallbacks = [old_primary] + [
        f for f in routing["fallbacks"] if not (f["provider"] == prov and f["model"] == mod)
    ]
    provider_store.save_routing({"provider": prov, "model": mod}, new_fallbacks)
    await update.effective_message.reply_text(
        f"✅ تم ضبط النموذج الأساسي إلى: `{prov}/{mod}`\n"
        "*(مع الاحتفاظ بالبقية كسلسلة احتياط تلقائية عند الضغط أو انتهاء الحصة)*",
        parse_mode="Markdown",
    )


async def cmd_think(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    args = context.args or []
    routing = provider_store.get_routing()
    if not args or args[0].strip().upper() not in ("LOW", "MEDIUM", "HIGH"):
        await update.effective_message.reply_text(
            f"💭 مستوى التفكير الحالي: `{routing['thinking_level']}`\n"
            "استخدم: `/think low` (أسرع) أو `/think medium` أو `/think high` (أعمق).",
            parse_mode="Markdown",
        )
        return
    lvl = args[0].strip().upper()
    provider_store.save_routing(routing["primary"], routing["fallbacks"], thinking_level=lvl)
    await update.effective_message.reply_text(f"✅ تم ضبط مستوى التفكير إلى: `{lvl}`", parse_mode="Markdown")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    mems = len(db.list_memories())
    mons = len(db.list_monitors(chat_id=update.effective_chat.id, active_only=True))
    files = len(list_workspace_files().get("files", []))
    routing = provider_store.get_routing()
    provs = provider_store.get_public_providers()
    connected = [f"{p['name']} ({p['keys_count']})" for p in provs.values() if p["connected"]]
    tel = provider_store.telemetry
    last_used = f"{tel['last_used_provider']}/{tel['last_used_model']}" if tel.get("last_used_model") else "—"
    await update.effective_message.reply_text(
        f"🟢 **حالة إنكي (Enki Agent)**\n"
        f"• النموذج الأساسي: `{routing['primary']['provider']}/{routing['primary']['model']}`\n"
        f"• المزوّدون المتصلون: {', '.join(connected) if connected else '❌ لا يوجد — افتح /panel'}\n"
        f"• آخر نموذج استجاب: `{last_used}` (تحويلات احتياطية: {tel.get('fallback_switches', 0)})\n"
        f"• الذكريات الدائمة: {mems}\n"
        f"• التذكيرات والمراقبات النشطة: {mons}\n"
        f"• ملفات مساحة العمل: {files}\n"
        f"• لوحة التحكم: `/panel`\n"
        f"• {google_status_message().splitlines()[0]}",
        parse_mode="Markdown",
    )


async def cmd_memory(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    mems = db.list_memories()
    if not mems:
        await update.effective_message.reply_text("🧠 الذاكرة الدائمة فارغة حالياً. أخبرني بأي شيء تريدني أن أتذكره وسأحفظه تلقائياً!")
        return
    lines = ["🧠 **ذكريات إنكي الدائمة:**"]
    for m in mems[:30]:
        lines.append(f"• `[{m['category']}]` **{m['key']}**: {m['value']}")
    await _send_long_text(update, "\n".join(lines))


async def cmd_monitors(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    mons = db.list_monitors(chat_id=update.effective_chat.id, active_only=True)
    if not mons:
        await update.effective_message.reply_text("👁️ لا توجد تذكيرات أو مراقبات نشطة حالياً.")
        return
    lines = ["👁️ **التذكيرات والمراقبات النشطة:**"]
    for m in mons:
        lines.append(
            f"• **#{m['id']}** ({m['kind']}) — **{m['name']}**\n"
            f"  الموعد القادم: `{m['next_run_at']}` | آخر قيمة: `{m['last_value'] or '-'}`"
        )
    await _send_long_text(update, "\n".join(lines))


async def cmd_files(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    files = list_workspace_files().get("files", [])
    if not files:
        await update.effective_message.reply_text("📁 مساحة العمل فارغة حالياً.")
        return
    lines = ["📁 **ملفات مساحة عمل إنكي:**"]
    for f in files[:40]:
        lines.append(f"• `{f['name']}` ({f['bytes']} bytes)")
    await _send_long_text(update, "\n".join(lines))


async def cmd_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    res = await browser_engine.screenshot(full_page=False)
    if res.get("ok") and res.get("screenshot_path"):
        with open(res["screenshot_path"], "rb") as f:
            await update.effective_message.reply_photo(photo=f, caption=f"📸 {res.get('title', '')}\n{res.get('url', '')}")
    else:
        await update.effective_message.reply_text("لم أفتح أي موقع في المتصفح بعد.")


async def cmd_connect_google(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    await update.effective_message.reply_text(google_status_message())


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    db.clear_messages(update.effective_chat.id)
    await update.effective_message.reply_text("🧹 تم مسح سجل المحادثة الحالية (ذكرياتك الدائمة ومراقباتك ما زالت محفوظة).")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        await update.effective_message.reply_text("🔒 هذا الوكيل الشخصي خاص بصاحبه فقط.")
        return

    msg = update.effective_message
    chat_id = update.effective_chat.id
    user_text = (msg.text or msg.caption or "").strip()
    media_parts: list[tuple[bytes, str]] = []

    # Handle voice notes (Telegram sends OGG/Opus -> Gemini understands Iraqi Arabic natively!)
    if msg.voice:
        tg_file = await msg.voice.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        media_parts.append((raw, "audio/ogg"))
    elif msg.audio:
        tg_file = await msg.audio.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        media_parts.append((raw, msg.audio.mime_type or "audio/mpeg"))

    # Handle photos
    if msg.photo:
        tg_file = await msg.photo[-1].get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        media_parts.append((raw, "image/jpeg"))

    # Handle documents (PDFs, code, CSV, credentials.json, etc.)
    if msg.document:
        doc = msg.document
        fname = doc.file_name or "uploaded_file"
        tg_file = await doc.get_file()
        raw = bytes(await tg_file.download_as_bytearray())

        if fname == "credentials.json" or fname == "google_credentials.json":
            (DATA_DIR / "google_credentials.json").write_bytes(raw)
            await msg.reply_text("✅ تم حفظ ملف Google OAuth `google_credentials.json` بنجاح! أخبرني لنكمل الربط.")
            return

        save_path = WORKSPACE_DIR / Path(fname).name
        save_path.write_bytes(raw)
        mime = doc.mime_type or "application/octet-stream"
        if mime in ("application/pdf", "image/png", "image/jpeg", "image/webp") or mime.startswith("text/"):
            media_parts.append((raw, mime))
        user_text = f"{user_text}\n[أرسل المستخدم ملفاً محفوظاً في workspace باسم: {save_path.name}]".strip()

    if not user_text and not media_parts:
        return

    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    status_msg = await msg.reply_text("⏳ جاري التفكير والتنفيذ...")

    async def progress_cb(status_text: str) -> None:
        try:
            await status_msg.edit_text(status_text)
        except Exception:
            pass

    try:
        res = await brain.handle_user_turn(
            chat_id=chat_id,
            user_text=user_text,
            media_parts=media_parts or None,
            progress_cb=progress_cb,
        )
        try:
            await status_msg.delete()
        except Exception:
            pass

        reply_text = res.get("text", "").strip()
        used_model = res.get("model", "")
        if reply_text:
            footer = f"\n\n_⚡ {used_model}_" if used_model else ""
            await _send_long_text(update, reply_text + footer)

        for att in res.get("attachments", []):
            p = Path(att["path"])
            if not p.exists():
                continue
            with open(p, "rb") as f:
                if att["type"] == "photo":
                    await msg.reply_photo(photo=f, caption=att.get("caption", "")[:1000])
                else:
                    await msg.reply_document(document=f, caption=att.get("caption", "")[:1000])

    except Exception as exc:
        logger.exception("Error handling message: %s", exc)
        try:
            await status_msg.edit_text(f"⚠️ حدث خطأ أثناء التنفيذ:\n`{str(exc)[:600]}`", parse_mode="Markdown")
        except Exception:
            await msg.reply_text(f"⚠️ حدث خطأ أثناء التنفيذ: {str(exc)[:600]}")


async def _scheduler_tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    await run_due_monitors(context.bot)


async def _on_startup(app: Application) -> None:
    set_bot_event_loop(asyncio.get_running_loop())


async def _on_shutdown(app: Application) -> None:
    await browser_engine.close()


def main() -> None:
    # Always start the Enki Web Control Center + /health server (default port 7860 for Hugging Face Spaces)
    start_web_panel(port=get_panel_port())

    if not TELEGRAM_BOT_TOKEN:
        logger.warning("TELEGRAM_BOT_TOKEN not set — running Web Control Center only until token is configured.")
        threading.Event().wait()
        return

    app = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_init(_on_startup)
        .post_shutdown(_on_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("panel", cmd_panel))
    app.add_handler(CommandHandler("model", cmd_model))
    app.add_handler(CommandHandler("think", cmd_think))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("memory", cmd_memory))
    app.add_handler(CommandHandler("monitors", cmd_monitors))
    app.add_handler(CommandHandler("files", cmd_files))
    app.add_handler(CommandHandler("screenshot", cmd_screenshot))
    app.add_handler(CommandHandler("connect_google", cmd_connect_google))
    app.add_handler(CommandHandler("clear", cmd_clear))
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.VOICE | filters.AUDIO | filters.PHOTO | filters.Document.ALL)
            & ~filters.COMMAND,
            handle_message,
        )
    )

    if app.job_queue:
        app.job_queue.run_repeating(_scheduler_tick, interval=60, first=20)

    logger.info("🚀 Enki Personal Super-Agent is starting...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
