"""
Optional Gmail & Google Calendar integration module for Enki (Phase 3).
Activates automatically once Google OAuth credentials (`data/google_credentials.json`)
and token (`data/google_token.json`) are connected.
"""

from pathlib import Path
from typing import Any

from config import DATA_DIR

CREDS_FILE = DATA_DIR / "google_credentials.json"
TOKEN_FILE = DATA_DIR / "google_token.json"


def is_google_connected() -> bool:
    return TOKEN_FILE.exists()


def google_status_message() -> str:
    if is_google_connected():
        return "✅ حساب Google (Gmail + Calendar) مربوط وشغال."
    return (
        "📌 ربط Gmail وGoogle Calendar جاهز للتفعيل في أي وقت!\n"
        "لتفعيله بأمان (OAuth رسمي بدون كلمة سر):\n"
        "1. افتح Google Cloud Console وأنشئ OAuth Desktop Client لـ Gmail API + Calendar API.\n"
        "2. حمّل ملف `credentials.json` وأرسله هنا داخل الدردشة، وسأربط لك البريد والتقويم فوراً."
    )


def check_gmail_or_calendar_ready() -> dict[str, Any]:
    if not is_google_connected():
        return {
            "ok": False,
            "connected": False,
            "message": "Gmail/Calendar not connected yet. Guide the user to run /connect_google or send google_credentials.json.",
        }
    return {"ok": True, "connected": True}
