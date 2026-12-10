"""Voice/text Hinglish & Hindi Khata command parser and Groq Whisper transcription."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from agent.hinglish_guard import contains_devanagari, transliterate_devanagari_to_roman
from utils.voice import GROQ_TRANSCRIBE_URL, WHISPER_MODELS, transcribe_voice_audio

_DEVANAGARI_KEYWORDS: dict[str, str] = {
    "ने": "ne",
    "जी": "ji",
    "का": "ka",
    "की": "ka",
    "के": "ka",
    "को": "ko",
    "सामान": "saman",
    "लिया": "liya",
    "दिए": "diye",
    "दिये": "diye",
    "दिया": "diye",
    "दी": "diye",
    "बाकी": "baaki",
    "उधार": "udhaar",
    "उधारी": "udhaar",
    "कितना": "kitna",
    "कितनी": "kitni",
    "आज": "aaj",
    "बिक्री": "bikri",
    "याद": "yaad",
    "दिला": "dila",
    "दिलाओ": "dila",
    "हां": "haan",
    "हाँ": "haan",
    "नहीं": "nahi",
    "सही": "sahi",
    "है": "hai",
    "सौ": "sau",
    "हजार": "hazaar",
    "हज़ार": "hazaar",
    "रुपये": "",
    "रुपए": "",
    "जमा": "jama",
}

_SPOKEN_NUMBERS: dict[str, float] = {
    "ek": 1,
    "do": 2,
    "teen": 3,
    "char": 4,
    "chaar": 4,
    "paanch": 5,
    "panch": 5,
    "chhe": 6,
    "saat": 7,
    "aath": 8,
    "nau": 9,
    "das": 10,
    "dhai": 2.5,
    "dedh": 1.5,
    "sawa": 1.25,
}

_COMPOUND_NUM_RE = re.compile(
    r"\b(dhai|dedh|sawa|ek|do|teen|chaar|char|paanch|panch|chhe|saat|aath|nau|das)\s*(sau|hazaar|hajar)\b",
    re.IGNORECASE,
)


def normalize_khata_text(raw: str) -> str:
    """Normalize Devanagari & Hinglish spoken phrases and Hindi number words."""
    tokens_out: list[str] = []
    for tok in (raw or "").strip().split():
        stripped = tok.strip(",।?!.")
        if stripped in _DEVANAGARI_KEYWORDS:
            mapped = _DEVANAGARI_KEYWORDS[stripped]
            if mapped:
                tokens_out.append(mapped)
        elif contains_devanagari(tok):
            tokens_out.append(transliterate_devanagari_to_roman(tok))
        else:
            tokens_out.append(tok)

    text = " ".join(tokens_out).lower()
    text = re.sub(r"[,।?!]", " ", text)
    text = re.sub(r"₹|\brs\.?|\brupaye\b|\brupay\b|\brupees\b", " ", text)

    def _compound_repl(match: re.Match[str]) -> str:
        mult = _SPOKEN_NUMBERS[match.group(1).lower()]
        unit = 100 if match.group(2).lower() == "sau" else 1000
        val = mult * unit
        return str(int(val) if val == int(val) else val)

    text = _COMPOUND_NUM_RE.sub(_compound_repl, text)
    text = re.sub(r"\bsau\b", "100", text)
    text = re.sub(r"\b(?:hazaar|hajar)\b", "1000", text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_numbers(normalized: str) -> list[float]:
    return [float(m.group(0)) for m in re.finditer(r"\d+(?:\.\d+)?", normalized)]


def _extract_customer_name(normalized: str) -> str | None:
    m = re.match(r"^(.+?)\s+(?:ji\s+)?(?:ne|ka|ko|ki|ke)\b", normalized)
    if m:
        candidate = m.group(1).strip()
        if candidate and not candidate.isdigit():
            return candidate.title()
    # English patterns like "Ramesh paid 200" or "balance for Ramesh" or "remind Ramesh"
    m_for = re.search(r"\b(?:for|of|remind)\s+([a-z][a-z\s]{1,35})$", normalized)
    if m_for:
        return m_for.group(1).strip().title()
    m_paid = re.match(r"^([a-z][a-z\s]{1,30}?)\s+(?:paid|bought|took|due|balance)\b", normalized)
    if m_paid:
        return m_paid.group(1).strip().title()
    return None


@dataclass
class ParsedKhataIntent:
    intent: str | None  # credit, payment, query, remind, summary, confirm, cancel
    customer_name: str | None = None
    total_amount: float = 0.0
    paid_amount: float = 0.0
    amount: float = 0.0
    normalized_text: str = ""
    error: str | None = None


def parse_khata_command(raw_text: str) -> ParsedKhataIntent:
    """Parse a Hindi/Hinglish/English khata utterance into a structured action."""
    norm = normalize_khata_text(raw_text)
    if not norm:
        return ParsedKhataIntent(intent=None, normalized_text="", error="Empty input.")

    if re.fullmatch(r"(?:haan|ha|yes|sahi|theek|ok|confirm)(?:\s+.*)?", norm) and len(norm.split()) <= 3:
        return ParsedKhataIntent(intent="confirm", normalized_text=norm)
    if re.fullmatch(r"(?:nahi|no|galat|cancel)(?:\s+.*)?", norm) and len(norm.split()) <= 3:
        return ParsedKhataIntent(intent="cancel", normalized_text=norm)

    if re.search(r"\b(?:yaad\s+dila|reminder?|remind)\b", norm):
        name = _extract_customer_name(norm)
        return ParsedKhataIntent(intent="remind", customer_name=name, normalized_text=norm)

    if re.search(r"\b(?:aaj|today)\b.*(?:bikri|sale|hisab|summary)", norm):
        return ParsedKhataIntent(intent="summary", normalized_text=norm)

    if re.search(r"(?:kitn[aei].*(?:baaki|baki|udhaar|due)|(?:baaki|baki|balance|due)\s*(?:kitn[aei]|for|of))", norm):
        name = _extract_customer_name(norm)
        return ParsedKhataIntent(intent="query", customer_name=name, normalized_text=norm)

    nums = _extract_numbers(norm)
    name = _extract_customer_name(norm)

    if re.search(r"\b(?:saman|liya|udhaar|udhar|baaki|bought|took|credit)\b", norm):
        if not name:
            return ParsedKhataIntent(
                intent="credit",
                normalized_text=norm,
                error='Customer ka naam batayein (e.g., "Ramesh ji ne 450 ka saman liya, 200 diye").',
            )
        if not nums:
            return ParsedKhataIntent(
                intent="credit",
                customer_name=name,
                normalized_text=norm,
                error="Total amount kitna tha? Dobara batayein.",
            )
        total = round(nums[0], 2)
        paid = round(nums[1], 2) if len(nums) > 1 else 0.0
        if paid > total:
            return ParsedKhataIntent(
                intent="credit",
                customer_name=name,
                normalized_text=norm,
                error=f"Diye hue paise (₹{paid:.0f}) total (₹{total:.0f}) se zyada hain.",
            )
        return ParsedKhataIntent(
            intent="credit",
            customer_name=name,
            total_amount=total,
            paid_amount=paid,
            normalized_text=norm,
        )

    if re.search(r"\b(?:diye|diya|di|jama|paid|received|gave)\b", norm) and nums:
        if not name:
            return ParsedKhataIntent(
                intent="payment",
                normalized_text=norm,
                error='Customer ka naam batayein (e.g., "Ramesh ne 200 diye").',
            )
        return ParsedKhataIntent(
            intent="payment",
            customer_name=name,
            amount=round(nums[0], 2),
            normalized_text=norm,
        )

    return ParsedKhataIntent(
        intent=None,
        normalized_text=norm,
        error='Samajh nahi aaya. Try: "Ramesh ji ne 450 ka saman liya, 200 diye, baaki udhaar".',
    )


def transcribe_khata_audio(audio_bytes: bytes, filename: str = "khata_voice.wav") -> dict[str, Any]:
    """Transcribe Hindi/Hinglish Khata voice audio using the shared Groq Whisper engine."""
    return transcribe_voice_audio(audio_bytes, filename=filename, mode="khata")
