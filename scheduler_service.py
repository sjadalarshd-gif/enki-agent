import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from agent_brain import brain
from config import TIMEZONE
from memory_db import db
from tools_core import fetch_url

logger = logging.getLogger("enki.scheduler")
TZ = ZoneInfo(TIMEZONE)


async def run_due_monitors(bot) -> None:
    """Periodic job (runs every 60s) to execute due reminders, price monitors, and recurring AI tasks."""
    now = datetime.now(TZ)
    due = db.get_due_monitors(now.isoformat(timespec="seconds"))
    if not due:
        return

    for mon in due:
        mid = mon["id"]
        chat_id = mon["chat_id"]
        kind = mon["kind"]
        try:
            if kind == "reminder":
                await bot.send_message(
                    chat_id=chat_id,
                    text=f"⏰ **تذكير من إنكي — {mon['name']}**\n\n{mon['target']}",
                    parse_mode="Markdown",
                )
                db.update_monitor_after_run(mid, deactivate=True)

            elif kind == "web_watch":
                fetched = await fetch_url(mon["target"])
                next_run = (now + timedelta(minutes=max(5, int(mon["interval_minutes"] or 30)))).isoformat(timespec="seconds")
                if fetched.get("ok"):
                    verdict = await brain.evaluate_web_watch(mon, fetched.get("text", ""))
                    extracted = str(verdict.get("extracted_value", ""))[:300]
                    is_first = not bool(mon.get("last_value"))
                    if verdict.get("should_notify") or (is_first and extracted):
                        prefix = "🔔 **تنبيه مراقبة من إنكي**" if verdict.get("should_notify") else "👁️ **تم تفعيل المراقبة — أول قراءة**"
                        msg = (
                            f"{prefix}\n"
                            f"📌 **{mon['name']}**\n"
                            f"📊 القيمة الحالية: `{extracted}`\n"
                            f"📝 {verdict.get('alert_message') or 'تم تسجيل القراءة الأولى وسأبلغك فور تغيرها.'}\n"
                            f"🔗 {mon['target']}"
                        )
                        await bot.send_message(chat_id=chat_id, text=msg, parse_mode="Markdown")
                    db.update_monitor_after_run(mid, next_run_at=next_run, last_value=extracted)
                else:
                    db.update_monitor_after_run(mid, next_run_at=next_run)

            elif kind == "recurring_task":
                next_run = (now + timedelta(minutes=max(15, int(mon["interval_minutes"] or 1440)))).isoformat(timespec="seconds")
                db.update_monitor_after_run(mid, next_run_at=next_run)
                res = await brain.handle_user_turn(
                    chat_id=chat_id,
                    user_text=f"[مهمة مجدولة تلقائية: {mon['name']}]\n{mon['target']}",
                    save_history=False,
                    max_steps=8,
                )
                text = res.get("text", "").strip()
                if text:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=f"🤖 **تقرير دوري — {mon['name']}**\n\n{text[:3800]}",
                    )
                for att in res.get("attachments", []):
                    try:
                        with open(att["path"], "rb") as f:
                            if att["type"] == "photo":
                                await bot.send_photo(chat_id=chat_id, photo=f, caption=att.get("caption", "")[:1000])
                            else:
                                await bot.send_document(chat_id=chat_id, document=f, caption=att.get("caption", "")[:1000])
                    except Exception as send_err:
                        logger.warning("Failed sending scheduled attachment: %s", send_err)

        except Exception as exc:
            logger.exception("Error executing monitor #%s: %s", mid, exc)
            if kind != "reminder":
                fallback_next = (now + timedelta(minutes=max(10, int(mon["interval_minutes"] or 30)))).isoformat(timespec="seconds")
                db.update_monitor_after_run(mid, next_run_at=fallback_next)
