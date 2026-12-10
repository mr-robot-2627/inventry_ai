"""Script guard and pure-Python Devanagari-to-Roman Hinglish transliterator."""

from __future__ import annotations

import re

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

_INDEPENDENT_VOWELS: dict[str, str] = {
    "अ": "a",
    "आ": "aa",
    "इ": "i",
    "ई": "ee",
    "उ": "u",
    "ऊ": "oo",
    "ऋ": "ri",
    "ए": "e",
    "ऐ": "ai",
    "ओ": "o",
    "औ": "au",
    "ऑ": "o",
    "ऍ": "e",
}

_CONSONANTS: dict[str, str] = {
    "क": "k",
    "ख": "kh",
    "ग": "g",
    "घ": "gh",
    "ङ": "ng",
    "च": "ch",
    "छ": "chh",
    "ज": "j",
    "झ": "jh",
    "ञ": "ny",
    "ट": "t",
    "ठ": "th",
    "ड": "d",
    "ढ": "dh",
    "ण": "n",
    "त": "t",
    "थ": "th",
    "द": "d",
    "ध": "dh",
    "न": "n",
    "प": "p",
    "फ": "ph",
    "ब": "b",
    "भ": "bh",
    "म": "m",
    "य": "y",
    "र": "r",
    "ल": "l",
    "व": "v",
    "श": "sh",
    "ष": "sh",
    "स": "s",
    "ह": "h",
    "ळ": "l",
}

_NUKTA_CONSONANTS: dict[str, str] = {
    "क़": "q",
    "ख़": "kh",
    "ग़": "gh",
    "ज़": "z",
    "ड़": "r",
    "ढ़": "rh",
    "फ़": "f",
    "य़": "y",
}

_MATRAS: dict[str, str] = {
    "ा": "a",
    "ि": "i",
    "ी": "ee",
    "ु": "u",
    "ू": "oo",
    "ृ": "ri",
    "े": "e",
    "ै": "ai",
    "ो": "o",
    "ौ": "au",
    "ॉ": "o",
    "ॅ": "e",
}

_DIGITS: dict[str, str] = {
    "०": "0",
    "१": "1",
    "२": "2",
    "३": "3",
    "४": "4",
    "५": "5",
    "६": "6",
    "७": "7",
    "८": "8",
    "९": "9",
}

_VIRAMA = "\u094d"
_NUKTA = "\u093c"
_ANUSVARA = "\u0902"
_CHANDRABINDU = "\u0901"
_VISARGA = "\u0903"


def contains_devanagari(text: str | None) -> bool:
    """Return True if text contains any Devanagari Unicode character."""
    return bool(text and _DEVANAGARI_RE.search(text))


def _is_devanagari_letter(ch: str) -> bool:
    return ch in _CONSONANTS or ch in _INDEPENDENT_VOWELS


def transliterate_devanagari_to_roman(text: str) -> str:
    """Deterministically transliterate Devanagari spans into readable Roman Hinglish."""
    if not contains_devanagari(text):
        return text

    out: list[str] = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]

        if ch in _DIGITS:
            out.append(_DIGITS[ch])
            i += 1
            continue

        if ch in ("।", "॥"):
            out.append(".")
            i += 1
            continue

        if ch in _INDEPENDENT_VOWELS:
            out.append(_INDEPENDENT_VOWELS[ch])
            i += 1
            continue

        # Check consonant + optional nukta
        base: str | None = None
        step = 1
        if i + 1 < n and text[i + 1] == _NUKTA and (ch + _NUKTA) in _NUKTA_CONSONANTS:
            base = _NUKTA_CONSONANTS[ch + _NUKTA]
            step = 2
        elif ch in _CONSONANTS:
            base = _CONSONANTS[ch]

        if base is not None:
            i += step
            if i < n and text[i] == _VIRAMA:
                # Halant suppresses inherent vowel
                out.append(base)
                i += 1
            elif i < n and text[i] in _MATRAS:
                out.append(base + _MATRAS[text[i]])
                i += 1
            else:
                # Schwa deletion at word end (when next char is non-letter or EOF)
                at_word_end = i >= n or not (
                    _is_devanagari_letter(text[i])
                    or text[i] in (_ANUSVARA, _CHANDRABINDU, _VISARGA, _VIRAMA)
                    or text[i] in _MATRAS
                )
                out.append(base if at_word_end else base + "a")
            continue

        if ch in (_ANUSVARA, _CHANDRABINDU):
            out.append("n")
            i += 1
            continue

        if ch == _VISARGA:
            out.append("h")
            i += 1
            continue

        if ch in _MATRAS:
            out.append(_MATRAS[ch])
            i += 1
            continue

        # Strip stray Devanagari combining marks or keep punctuation/ASCII untouched
        if not ("\u0900" <= ch <= "\u097F"):
            out.append(ch)
        i += 1

    return "".join(out)


_HINGLISH_MARKERS = frozenset(
    {
        "bhaiya", "bhai", "didi", "ji", "haan", "hanji", "nahi", "nhi", "aur",
        "doodh", "dudh", "cheeni", "chini", "namak", "atta", "chawal", "tel",
        "makhan", "dahi", "chahiye", "chahie", "dena", "dedo", "bhej", "bhejo",
        "bhejna", "khatam", "kitna", "kitne", "kitni", "pichli", "pichle",
        "baar", "wala", "wali", "wale", "mera", "meri", "mere", "aapka",
        "apka", "apna", "naam", "pata", "batao", "bataiye", "kardo", "karo",
        "theek", "thik", "achha", "accha", "acha", "jaldi", "abhi", "milega",
        "jayega", "kya", "kaise", "hai", "hain", "rupaye", "sabzi", "sabji",
        "parle", "shukriya", "dhanyavaad", "namaste",
    }
)

_ENGLISH_STRONG_WORDS = frozenset(
    {
        "please", "want", "need", "would", "could", "can", "what", "which",
        "where", "how", "much", "price", "check", "deliver", "delivery",
        "address", "phone", "number", "name", "order", "place", "confirm",
        "bill", "receipt", "items", "milk", "sugar", "bread", "stock",
        "available", "instead", "send", "hello", "morning", "evening",
        "thanks", "thank", "change", "update", "cancel", "status",
    }
)

_NEUTRAL_SHORT = frozenset(
    {
        "hi", "hey", "hello", "ok", "okay", "yes", "no", "yup", "nope",
        "confirm", "done", "cancel", "thanks", "ty", "start",
    }
)


def detect_message_language(text: str, current_preference: str = "english") -> str:
    """Detect whether to use 'english' or 'hinglish' based on user input, keeping neutral inputs stable."""
    cleaned = (text or "").strip()
    if not cleaned:
        return current_preference if current_preference in ("english", "hinglish") else "english"

    lowered = cleaned.lower()

    # Explicit user preference switches
    if any(
        phrase in lowered
        for phrase in ("in english", "speak english", "english please", "talk in english", "reply in english")
    ):
        return "english"
    if any(
        phrase in lowered
        for phrase in ("in hindi", "in hinglish", "hinglish please", "hindi mein", "hindi me", "hinglish mein")
    ):
        return "hinglish"

    if contains_devanagari(cleaned):
        return "hinglish"

    tokens = re.findall(r"[a-z]+", lowered)
    if not tokens:
        return current_preference

    token_set = set(tokens)
    if token_set & _HINGLISH_MARKERS:
        return "hinglish"

    # Neutral short acknowledgements or address/contact lines shouldn't flip preference
    if len(tokens) <= 2 and token_set.issubset(_NEUTRAL_SHORT):
        return current_preference
    if any(ch.isdigit() for ch in cleaned) and not (token_set & _ENGLISH_STRONG_WORDS):
        return current_preference

    if len(tokens) >= 3 and (token_set & _ENGLISH_STRONG_WORDS):
        return "english"

    return current_preference if current_preference in ("english", "hinglish") else "english"
