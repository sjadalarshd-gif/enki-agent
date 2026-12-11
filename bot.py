import asyncio
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from telegram import Update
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
    get_preferred_model,
    get_thinking_level,
    set_allowed_user_id,
    set_preferred_model,
    set_thinking_level,
)
from gmail_calendar import google_status_message
from memory_db import db
from scheduler_service import run_due_monitors
from tools_core import list_workspace_files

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
        "• 🧠 ذاكرة دائمة تتذكر تفضيلاتك ومشاريعك\n\n"
        "جرّب الآن! اكتب لي أو أرسل فويس نوت بأي مهمة تريدها 🚀",
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    await update.effective_message.reply_text(
        "📖 **أوامر إنكي السريعة:**\n"
        "• `/model` — عرض أو تبديل الموديل (`hydrogen` / `neon` / `flash` / `auto`)\n"
        "• `/think` — مستوى التفكير لـ Gemini 4 (`low` / `medium` / `high`)\n"
        "• `/status` — حالة الوكيل والموديل النشط والمهام\n"
        "• `/memory` — عرض الذكريات الدائمة المحفوظة عنك\n"
        "• `/monitors` — عرض التذكيرات ومراقبات الأسعار النشطة\n"
        "• `/files` — عرض الملفات الموجودة في مساحة عمل إنكي\n"
        "• `/screenshot` — أخذ لقطة شاشة فورية للمتصفح السحابي\n"
        "• `/connect_google` — طريقة ربط Gmail وGoogle Calendar\n"
        "• `/clear` — مسح سجل المحادثة الحالية (مع بقاء الذاكرة الدائمة)",
        parse_mode="Markdown",
    )


async def cmd_model(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    args = context.args or []
    if not args:
        await update.effective_message.reply_text(
            f"🧠 الموديل الأساسي الحالي: `{get_preferred_model()}` (التفكير: `{get_thinking_level()}`)\n\n"
            "للتبديل أرسل:\n"
            "• `/model hydrogen` — Gemini 4 Hydrogen\n"
            "• `/model neon` — Gemini 4 Neon\n"
            "• `/model flash` — Gemini 3.5 Flash\n"
            "• `/model auto` — تلقائي (يبدأ بـ Hydrogen)",
            parse_mode="Markdown",
        )
        return
    choice = args[0].strip().lower()
    if choice in MODEL_ALIASES:
        target = MODEL_ALIASES[choice]
        set_preferred_model(target)
        await update.effective_message.reply_text(
            f"✅ تم ضبط الموديل الأساسي إلى: `{target}`\n"
            "*(مع احتياط تلقائي للموديلات الأخرى في حال الضغط أو انتهاء الحصة)*",
            parse_mode="Markdown",
        )
    else:
        await update.effective_message.reply_text("خيار غير معروف. استخدم: `hydrogen` أو `neon` أو `flash` أو `auto`.", parse_mode="Markdown")


async def cmd_think(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    args = context.args or []
    if not args or args[0].strip().upper() not in ("LOW", "MEDIUM", "HIGH"):
        await update.effective_message.reply_text(
            f"💭 مستوى التفكير الحالي: `{get_thinking_level()}`\n"
            "استخدم: `/think low` (أسرع) أو `/think medium` أو `/think high` (أعمق).",
            parse_mode="Markdown",
        )
        return
    lvl = args[0].strip().upper()
    set_thinking_level(lvl)
    await update.effective_message.reply_text(f"✅ تم ضبط مستوى تفكير Gemini 4 إلى: `{lvl}`", parse_mode="Markdown")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_and_bind_owner(update):
        return
    mems = len(db.list_memories())
    mons = len(db.list_monitors(chat_id=update.effective_chat.id, active_only=True))
    files = len(list_workspace_files().get("files", []))
    key_ok = "✅ متصل" if os.environ.get("GEMINI_API_KEY", "").strip() else "❌ غير مضبوط"
    await update.effective_message.reply_text(
        f"🟢 **حالة إنكي (Enki Agent)**\n"
        f"• العقل الذكي: `{get_preferred_model()}` (تفكير: `{get_thinking_level()}`) — {key_ok}\n"
        f"• الذكريات الدائمة: {mems}\n"
        f"• التذكيرات والمراقبات النشطة: {mons}\n"
        f"• ملفات مساحة العمل: {files}\n"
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


async def _on_shutdown(app: Application) -> None:
    await browser_engine.close()


def _start_health_server_if_needed() -> None:
    port_raw = os.environ.get("PORT", "").strip()
    if not port_raw.isdigit():
        return
    port = int(port_raw)

    class _HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Enki Agent OK")

        def log_message(self, format, *args):
            return

    def _serve():
        server = HTTPServer(("0.0.0.0", port), _HealthHandler)
        server.serve_forever()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    logger.info("Health HTTP server listening on port %s", port)


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN missing in environment or .env")

    _start_health_server_if_needed()

    app = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_shutdown(_on_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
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
