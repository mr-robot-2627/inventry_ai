"""Clean database initialization and default store settings (zero demo data)."""

from __future__ import annotations

from pathlib import Path

from config import DEFAULT_GROQ_MODELS, get_db_path
from db.database import db_session, init_db

DEFAULT_STORE_SETTINGS = {
    "active_model": DEFAULT_GROQ_MODELS[0],
    "fallback_models": ",".join(DEFAULT_GROQ_MODELS),
    "language_mode": "auto_per_user",
    "store_name": "Kirana Mart",
    "store_address": "Neighbourhood Store",
    "store_phone": "",
    "store_gstin": "",
}


def seed_database(db_path: Path | None = None, *, reset: bool = False) -> None:
    """Initialize schema and default store settings without inserting any demo data."""
    target = db_path or get_db_path()
    if reset and target.exists():
        target.unlink()

    init_db(target)

    with db_session(target) as conn:
        for key, value in DEFAULT_STORE_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO store_settings (key, value) VALUES (?, ?)",
                (key, value),
            )
        conn.execute(
            """
            UPDATE store_settings
            SET value = 'auto_per_user', updated_at = datetime('now')
            WHERE key = 'language_mode' AND value IN ('hinglish_always', 'hinglish_or_english')
            """
        )


if __name__ == "__main__":
    seed_database()
    print("Clean database initialized with default settings (no demo data).")
