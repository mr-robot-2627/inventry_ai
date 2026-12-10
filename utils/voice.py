"""Shared Groq Whisper voice-to-text transcription for Telegram, Khata, Dashboard, and CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from agent.hinglish_guard import contains_devanagari, transliterate_devanagari_to_roman
from config import get_groq_api_key
from db.database import db_session

GROQ_TRANSCRIBE_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
WHISPER_MODELS = ("whisper-large-v3-turbo", "whisper-large-v3")
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # Groq Whisper max upload size

_MIME_BY_EXT: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".mpeg": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
}


def detect_audio_mime(filename: str) -> str:
    """Return the appropriate audio MIME type from a filename suffix."""
    ext = Path(filename or "").suffix.lower()
    return _MIME_BY_EXT.get(ext, "audio/ogg")


def list_active_catalog_names(db_path: Path | None = None, limit: int = 25) -> list[str]:
    """Return active item names (no stock/pricing/supplier info) to bias Whisper vocabulary."""
    try:
        with db_session(db_path) as conn:
            rows = conn.execute(
                """
                SELECT name FROM inventory
                WHERE is_active = 1
                ORDER BY name ASC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [str(r["name"]) for r in rows if r["name"]]
    except Exception:
        return []


def build_whisper_prompt(mode: str = "store", item_names: list[str] | None = None) -> str:
    """Build a short Hinglish/English vocabulary hint for Groq Whisper."""
    if mode == "khata":
        return "Ramesh ji ne 450 ka saman liya, 200 diye, baaki udhaar. Kitna baaki hai? Aaj ki bikri."

    base = (
        "Kirana Uncle AI grocery order and store chat. "
        "Bhaiya 2 Maggi, 1L Amul milk, Parle-G biscuit, atta, sugar, delivery address, khata, baaki, invoice."
    )
    if item_names:
        catalog = ", ".join(name.strip() for name in item_names[:25] if name.strip())
        if catalog:
            return f"{base} Catalog items: {catalog}."
    return base


def transcribe_voice_audio(
    audio_bytes: bytes,
    *,
    filename: str = "voice.ogg",
    mode: str = "store",
    item_names: list[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Transcribe English/Hindi/Hinglish voice audio using Groq Whisper with model fallback."""
    api_key = get_groq_api_key()
    if not api_key:
        return {"success": False, "error": "GROQ_API_KEY is missing in .env."}
    if not audio_bytes or len(audio_bytes) < 64:
        return {"success": False, "error": "Voice recording is empty or too short."}
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        return {"success": False, "error": "Audio file exceeds Groq's 25 MB upload limit."}

    vocab = item_names if item_names is not None else (list_active_catalog_names(db_path=db_path) if mode == "store" else [])
    prompt = build_whisper_prompt(mode=mode, item_names=vocab)
    mime = detect_audio_mime(filename)
    headers = {"Authorization": f"Bearer {api_key}"}

    errors: list[str] = []
    for model in WHISPER_MODELS:
        for attempt in range(2):
            try:
                resp = httpx.post(
                    GROQ_TRANSCRIBE_URL,
                    headers=headers,
                    data={
                        "model": model,
                        "prompt": prompt,
                        "response_format": "json",
                    },
                    files={"file": (filename or "voice.ogg", audio_bytes, mime)},
                    timeout=30.0,
                )
                if resp.status_code == 200:
                    raw_text = (resp.json().get("text") or "").strip()
                    if raw_text:
                        has_dev = contains_devanagari(raw_text)
                        romanized = transliterate_devanagari_to_roman(raw_text) if has_dev else raw_text
                        agent_text = (
                            f"{raw_text} ({romanized})"
                            if has_dev and romanized and romanized.lower() != raw_text.lower()
                            else raw_text
                        )
                        return {
                            "success": True,
                            "text": raw_text,
                            "romanized_text": romanized,
                            "agent_text": agent_text,
                            "has_devanagari": has_dev,
                            "model_used": model,
                        }
                    errors.append(f"{model}: empty transcript")
                    break
                if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    continue
                errors.append(f"{model}: HTTP {resp.status_code} {resp.text[:160]}")
                break
            except Exception as err:
                if attempt == 0:
                    continue
                errors.append(f"{model}: {err}")

    return {"success": False, "error": " | ".join(errors)}
