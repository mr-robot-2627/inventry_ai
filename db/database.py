"""Database connection, initialization, and query normalization helpers."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from config import get_db_path

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    conn = sqlite3.connect(str(path), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db(db_path: Path | None = None) -> None:
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = get_connection(db_path)
    try:
        conn.executescript(schema_sql)
        # Safe additive migrations for pre-existing kirana.db files
        _ensure_column(conn, "customers", "address", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "customers", "profile_completed", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "orders", "stock_deducted", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "orders", "stock_restored", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "orders", "customer_name_snapshot", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "orders", "customer_phone_snapshot", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "orders", "delivery_address", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "orders", "updated_at", "TEXT NOT NULL DEFAULT ''")
        conn.commit()
    finally:
        conn.close()


_QTY_UNIT_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:kg|kilo|kilos|g|gm|grams?|l|lt|ltr|litre|litres|liter|liters|ml|pack|packs|pkt|pkts|pcs|pc|piece|pieces|bottle|bottles|packet|packets)?\b",
    re.IGNORECASE,
)
_FILLER_WORDS = {
    "aur",
    "ek",
    "do",
    "teen",
    "chaar",
    "paanch",
    "bhaiya",
    "uncle",
    "please",
    "pls",
    "dena",
    "dedo",
    "de",
    "chahiye",
    "packet",
    "pack",
    "bottle",
    "wala",
    "wali",
    "ka",
    "ki",
    "ke",
}


def normalize_query(raw: str) -> str:
    """Normalize Hinglish item phrases for alias and catalog lookup."""
    text = raw.lower().strip()
    text = _QTY_UNIT_RE.sub(" ", text)
    tokens = [t for t in re.split(r"[^a-z0-9]+", text) if t and t not in _FILLER_WORDS]
    return " ".join(tokens).strip()
