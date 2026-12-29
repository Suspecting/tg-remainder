"""Contact detail normalization for Telegram usernames and WhatsApp/phone numbers."""

from __future__ import annotations

import re

_TG_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{5,32}$")
_DIGITS_RE = re.compile(r"\D+")


def clean_telegram_username(raw: str | None) -> str | None:
    """Strip leading @ and validate Telegram username format. Returns None if empty."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.startswith(("https://t.me/", "http://t.me/", "t.me/")):
        cleaned = cleaned.split("t.me/", 1)[1].split("?", 1)[0].strip("/")
    cleaned = cleaned.lstrip("@").strip()
    if not cleaned:
        return None
    if not _TG_USERNAME_RE.match(cleaned):
        raise ValueError(
            f"Invalid Telegram username '@{cleaned}'. Use 5-32 letters, numbers, or underscores."
        )
    return cleaned


def normalize_phone_digits(raw: str | None, default_country_code: str = "91") -> str | None:
    """Normalize phone/WhatsApp number to digits suitable for wa.me links (E.164 without '+').

    - '+91 98765 43210' -> '919876543210'
    - '9876543210' (10 digits) -> '919876543210' (using default_country_code)
    - '09876543210' (11 digits starting with 0) -> '919876543210'
    - '+1 415 555 0100' -> '14155550100'
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None

    has_plus = text.startswith("+")
    digits = _DIGITS_RE.sub("", text)
    if not digits:
        return None

    if has_plus:
        if not (7 <= len(digits) <= 15):
            raise ValueError(f"Invalid international phone number '{raw}'.")
        return digits

    if len(digits) == 10:
        return f"{default_country_code}{digits}"
    if len(digits) == 11 and digits.startswith("0"):
        return f"{default_country_code}{digits[1:]}"
    if 11 <= len(digits) <= 15:
        return digits

    raise ValueError(f"Invalid phone number '{raw}'. Enter 10 digits or +countrycode number.")


def format_phone_display(digits: str | None) -> str:
    """Display normalized digits cleanly (e.g. '919876543210' -> '+91 98765 43210')."""
    if not digits:
        return ""
    if digits.startswith("91") and len(digits) == 12:
        return f"+91 {digits[2:7]} {digits[7:]}"
    return f"+{digits}"
