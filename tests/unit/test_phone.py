"""Unit tests for Telegram username and phone/WhatsApp normalization."""

from __future__ import annotations

import pytest

from app.domain.phone import (
    clean_telegram_username,
    format_phone_display,
    normalize_phone_digits,
)


def test_clean_telegram_username() -> None:
    assert clean_telegram_username(None) is None
    assert clean_telegram_username("   ") is None
    assert clean_telegram_username("@rahul_bot1") == "rahul_bot1"
    assert clean_telegram_username("https://t.me/rahul_bot1?start=abc") == "rahul_bot1"
    assert clean_telegram_username("t.me/rahul_bot1") == "rahul_bot1"
    with pytest.raises(ValueError, match="Invalid Telegram username"):
        clean_telegram_username("@ab")
    with pytest.raises(ValueError):
        clean_telegram_username("bad name!")


def test_normalize_phone_digits() -> None:
    assert normalize_phone_digits(None) is None
    assert normalize_phone_digits("") is None
    assert normalize_phone_digits("9876543210") == "919876543210"
    assert normalize_phone_digits("09876543210") == "919876543210"
    assert normalize_phone_digits("+91 98765-43210") == "919876543210"
    assert normalize_phone_digits("+1 (415) 555-0100") == "14155550100"
    assert format_phone_display("919876543210") == "+91 98765 43210"
    assert format_phone_display("14155550100") == "+14155550100"
    with pytest.raises(ValueError):
        normalize_phone_digits("12345")
