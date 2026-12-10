"""Meta WhatsApp Cloud API client, webhook signature verification, and media helpers."""

from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path
from typing import Any

import httpx

from config import (
    get_whatsapp_access_token,
    get_whatsapp_graph_version,
    get_whatsapp_phone_number_id,
)

_EXT_BY_MIME: dict[str, str] = {
    "audio/ogg": ".ogg",
    "audio/opus": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/amr": ".amr",
    "audio/wav": ".wav",
    "audio/webm": ".webm",
}


def is_whatsapp_id(user_id: str | None) -> bool:
    """Return True when the channel identifier represents a WhatsApp user (`wa:<digits>`)."""
    return str(user_id or "").strip().lower().startswith("wa:")


def normalize_whatsapp_digits(raw: str | None) -> str:
    """Normalize a phone string or `wa:<digits>` ID to clean international digits (default +91 for 10-digit)."""
    digits = re.sub(r"\D+", "", str(raw or ""))
    if len(digits) == 10:
        return f"91{digits}"
    return digits


def whatsapp_id_from_phone(phone: str | None) -> str:
    """Convert raw phone digits to canonical internal WhatsApp channel ID (`wa:<digits>`)."""
    digits = normalize_whatsapp_digits(phone)
    return f"wa:{digits}" if digits else ""


def is_whatsapp_configured() -> bool:
    """Return True if both WhatsApp Cloud API access token and phone number ID are configured."""
    return bool(get_whatsapp_access_token() and get_whatsapp_phone_number_id())


def verify_webhook_signature(raw_body: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Verify Meta `X-Hub-Signature-256: sha256=<hmac>` header using constant-time comparison."""
    secret = (app_secret or "").strip()
    if not secret:
        return True
    sig = (signature_header or "").strip()
    if not sig.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig[7:].lower(), expected.lower())


def send_whatsapp_text(recipient: str, text: str) -> tuple[bool, str]:
    """Send a text message (auto-chunked to <=4000 chars) via Meta WhatsApp Cloud API."""
    token = get_whatsapp_access_token()
    phone_id = get_whatsapp_phone_number_id()
    digits = normalize_whatsapp_digits(recipient)
    if not token or not phone_id or not digits:
        return False, "whatsapp_unconfigured"

    version = get_whatsapp_graph_version()
    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    chunks = [text[i : i + 4000] for i in range(0, len(text), 4000)] or [""]
    try:
        for chunk in chunks:
            payload: dict[str, Any] = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": digits,
                "type": "text",
                "text": {"preview_url": False, "body": chunk},
            }
            resp = httpx.post(url, headers=headers, json=payload, timeout=15.0)
            if resp.status_code not in (200, 201):
                return False, f"whatsapp_error_{resp.status_code}"
        return True, "delivered_whatsapp"
    except Exception as err:
        return False, f"whatsapp_exception:{err}"


def send_whatsapp_document(recipient: str, file_path: Path, caption: str = "") -> tuple[bool, str]:
    """Upload a PDF invoice to Meta Media API and send it as a WhatsApp document message."""
    token = get_whatsapp_access_token()
    phone_id = get_whatsapp_phone_number_id()
    digits = normalize_whatsapp_digits(recipient)
    if not token or not phone_id or not digits:
        return False, "whatsapp_unconfigured"
    if not file_path.exists():
        return False, "file_not_found"

    version = get_whatsapp_graph_version()
    media_url = f"https://graph.facebook.com/{version}/{phone_id}/media"
    msg_url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
    auth_headers = {"Authorization": f"Bearer {token}"}

    try:
        with file_path.open("rb") as fh:
            up_resp = httpx.post(
                media_url,
                headers=auth_headers,
                data={"messaging_product": "whatsapp", "type": "application/pdf"},
                files={"file": (file_path.name, fh, "application/pdf")},
                timeout=25.0,
            )
        if up_resp.status_code not in (200, 201):
            return False, f"whatsapp_media_error_{up_resp.status_code}"
        media_id = up_resp.json().get("id")
        if not media_id:
            return False, "whatsapp_missing_media_id"

        doc_payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": digits,
            "type": "document",
            "document": {
                "id": media_id,
                "filename": file_path.name,
                **({"caption": caption[:1024]} if caption.strip() else {}),
            },
        }
        send_resp = httpx.post(
            msg_url,
            headers={**auth_headers, "Content-Type": "application/json"},
            json=doc_payload,
            timeout=15.0,
        )
        if send_resp.status_code in (200, 201):
            return True, "delivered_whatsapp"
        return False, f"whatsapp_doc_error_{send_resp.status_code}"
    except Exception as err:
        return False, f"whatsapp_exception:{err}"


def download_whatsapp_media(media_id: str) -> tuple[bytes | None, str, str | None]:
    """Download incoming WhatsApp voice/audio media bytes from Meta Graph API."""
    token = get_whatsapp_access_token()
    if not token or not media_id:
        return None, "whatsapp_voice.ogg", "WhatsApp access token is missing."

    version = get_whatsapp_graph_version()
    meta_url = f"https://graph.facebook.com/{version}/{media_id}"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        meta_resp = httpx.get(meta_url, headers=headers, timeout=15.0)
        if meta_resp.status_code != 200:
            return None, "whatsapp_voice.ogg", f"Media lookup failed: HTTP {meta_resp.status_code}"
        info = meta_resp.json()
        dl_url = info.get("url")
        if not dl_url:
            return None, "whatsapp_voice.ogg", "Media download URL missing."
        mime = str(info.get("mime_type") or "audio/ogg").split(";")[0].strip().lower()
        ext = _EXT_BY_MIME.get(mime, ".ogg")
        file_resp = httpx.get(dl_url, headers=headers, timeout=30.0)
        if file_resp.status_code != 200:
            return None, f"whatsapp_voice{ext}", f"Media download failed: HTTP {file_resp.status_code}"
        return file_resp.content, f"whatsapp_voice{ext}", None
    except Exception as err:
        return None, "whatsapp_voice.ogg", str(err)


def mark_whatsapp_message_read(message_id: str) -> None:
    """Best-effort mark incoming message as read on WhatsApp Cloud API."""
    token = get_whatsapp_access_token()
    phone_id = get_whatsapp_phone_number_id()
    if not token or not phone_id or not message_id:
        return
    version = get_whatsapp_graph_version()
    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
    try:
        httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"messaging_product": "whatsapp", "status": "read", "message_id": message_id},
            timeout=5.0,
        )
    except Exception:
        pass
