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

# Ordered fallback chain for Gemini Developer API
GEMINI_MODELS = [
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "gemini-4-argon",
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
]

MODEL_ALIASES = {
    "neon": ("gemini", "gemini-4-neon"),
    "hydrogen": ("gemini", "gemini-4-hydrogen"),
    "carbon": ("gemini", "gemini-4-carbon"),
    "argon": ("gemini", "gemini-4-argon"),
    "flash38": ("gemini", "gemini-3.8-flash"),
    "flash": ("gemini", "gemini-3.5-flash"),
    "lite": ("gemini", "gemini-flash-lite-latest"),
    "pro": ("gemini", "gemini-3.1-pro-preview"),
    "groq": ("groq", "openai/gpt-oss-120b"),
    "qwen": ("groq", "qwen/qwen3.8-27b"),
    "openrouter": ("openrouter", "openrouter/free"),
    "deepseek": ("openrouter", "deepseek/deepseek-r1:free"),
    "cerebras": ("cerebras", "llama-3.3-70b"),
}


def get_panel_port() -> int:
    raw = os.environ.get("PORT", "7860").strip()
    return int(raw) if raw.isdigit() else 7860


def get_public_panel_url() -> str:
    """Auto-detect the public HTTPS URL on Hugging Face Spaces, Render, Railway, or custom PUBLIC_URL."""
    for env_name in ("PUBLIC_URL", "RENDER_EXTERNAL_URL"):
        val = os.environ.get(env_name, "").strip().rstrip("/")
        if val:
            return val
    space_host = os.environ.get("SPACE_HOST", "").strip()
    if space_host:
        return f"https://{space_host}"
    space_id = os.environ.get("SPACE_ID", "").strip()
    if space_id and "/" in space_id:
        user, name = space_id.split("/", 1)
        slug = f"{user}-{name}".lower().replace("_", "-")
        return f"https://{slug}.hf.space"
    railway = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if railway:
        return f"https://{railway}"
    return f"http://127.0.0.1:{get_panel_port()}"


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
