import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
DATA_DIR = BASE_DIR / "data"
WORKSPACE_DIR = BASE_DIR / "workspace"
BROWSER_PROFILE_DIR = BASE_DIR / "browser_profile"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
DB_PATH = DATA_DIR / "enki.db"

for d in (DATA_DIR, WORKSPACE_DIR, BROWSER_PROFILE_DIR, SCREENSHOTS_DIR):
    d.mkdir(parents=True, exist_ok=True)


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
            os.environ.setdefault(k.strip(), env[k.strip()])
    return env


def set_env_value(key: str, value: str) -> None:
    os.environ[key] = value
    lines = []
    found = False
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"{key}="):
                lines.append(f"{key}={value}")
                found = True
            else:
                lines.append(line)
    if not found:
        lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass


load_env()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Baghdad")

# Ordered fallback chain for Gemini Developer API — starts with Gemini 4 Hydrogen!
GEMINI_MODELS = [
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]

MODEL_ALIASES = {
    "hydrogen": "gemini-4-hydrogen",
    "neon": "gemini-4-neon",
    "flash": "gemini-3.5-flash",
    "lite": "gemini-3.5-flash-lite",
    "auto": "auto",
}


def get_preferred_model() -> str:
    return os.environ.get("PREFERRED_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"


def set_preferred_model(model_name: str) -> None:
    set_env_value("PREFERRED_MODEL", model_name)


def get_thinking_level() -> str:
    return os.environ.get("THINKING_LEVEL", "LOW").strip().upper() or "LOW"


def set_thinking_level(level: str) -> None:
    set_env_value("THINKING_LEVEL", level.upper())


def get_allowed_user_id() -> int | None:
    raw = os.environ.get("ALLOWED_USER_ID", "").strip()
    if raw.isdigit():
        return int(raw)
    return None


def set_allowed_user_id(user_id: int) -> None:
    set_env_value("ALLOWED_USER_ID", str(user_id))
