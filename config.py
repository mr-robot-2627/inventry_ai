"""Configuration and environment helpers for Kirana Uncle AI."""

from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
DEFAULT_ENV_PATH = ROOT_DIR / ".env"
DEFAULT_DB_PATH = ROOT_DIR / "kirana.db"

DEFAULT_GROQ_MODELS = [
    "openai/gpt-oss-20b",
    "openai/gpt-oss-safeguard-20b",
    "qwen/qwen3.8-27b",
]


def load_env(env_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Load key=value pairs from .env into os.environ (without clobbering explicit env vars)."""
    loaded: dict[str, str] = {}
    if not env_path.exists():
        return loaded

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            loaded[key] = value
            os.environ.setdefault(key, value)
    return loaded


def get_groq_api_key() -> str:
    load_env()
    return os.environ.get("GROQ_API_KEY", "").strip()


def get_groq_models() -> list[str]:
    load_env()
    raw = os.environ.get("GROQ_MODELS", "").strip()
    if not raw:
        return list(DEFAULT_GROQ_MODELS)
    models = [m.strip() for m in raw.split(",") if m.strip()]
    return models or list(DEFAULT_GROQ_MODELS)


def get_telegram_bot_token() -> str:
    load_env()
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def get_admin_telegram_ids() -> set[str]:
    load_env()
    raw = os.environ.get("ADMIN_TELEGRAM_IDS", "").strip()
    return {item.strip() for item in raw.split(",") if item.strip()}


def get_admin_master_key() -> str:
    load_env()
    return os.environ.get("ADMIN_MASTER_KEY", "").strip()


def get_supplier_telegram_id() -> str:
    load_env()
    return os.environ.get("SUPPLIER_TELEGRAM_ID", "").strip()


def get_db_path() -> Path:
    load_env()
    raw = os.environ.get("KIRANA_DB_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_DB_PATH


def get_whatsapp_access_token() -> str:
    load_env()
    return os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()


def get_whatsapp_phone_number_id() -> str:
    load_env()
    return os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()


def get_whatsapp_verify_token() -> str:
    load_env()
    return os.environ.get("WHATSAPP_VERIFY_TOKEN", "").strip()


def get_whatsapp_app_secret() -> str:
    load_env()
    return os.environ.get("WHATSAPP_APP_SECRET", "").strip()


def get_whatsapp_graph_version() -> str:
    load_env()
    return os.environ.get("WHATSAPP_GRAPH_VERSION", "v25.0").strip() or "v25.0"


def get_admin_whatsapp_numbers() -> set[str]:
    load_env()
    raw = os.environ.get("ADMIN_WHATSAPP_NUMBERS", "").strip()
    out: set[str] = set()
    for item in raw.split(","):
        digits = "".join(ch for ch in item if ch.isdigit())
        if len(digits) == 10:
            digits = "91" + digits
        if digits:
            out.add(f"wa:{digits}")
    return out


def get_whatsapp_webhook_host() -> str:
    load_env()
    return os.environ.get("WHATSAPP_WEBHOOK_HOST", "0.0.0.0").strip() or "0.0.0.0"


def get_whatsapp_webhook_port() -> int:
    load_env()
    raw = os.environ.get("WHATSAPP_WEBHOOK_PORT", "8000").strip()
    try:
        return int(raw)
    except ValueError:
        return 8000


def get_auto_send_admin_invoice_pdf() -> bool:
    """Return True only if admins want automatic PDF attachments on every new-order alert."""
    load_env()
    raw = os.environ.get("AUTO_SEND_ADMIN_INVOICE_PDF", "false").strip().lower()
    return raw in ("1", "true", "yes", "on")


def get_admin_api_host() -> str:
    load_env()
    return os.environ.get("ADMIN_API_HOST", "0.0.0.0").strip() or "0.0.0.0"


def get_admin_api_port() -> int:
    load_env()
    raw = os.environ.get("ADMIN_API_PORT", "8001").strip()
    try:
        return int(raw)
    except ValueError:
        return 8001
