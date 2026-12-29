"""Unit tests for integer minor-unit money parsing and Indian/international formatting."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.domain.money import format_minor_amount, minor_to_input_str, parse_amount_to_minor


def test_parse_amount_to_minor() -> None:
    assert parse_amount_to_minor("499") == 49900
    assert parse_amount_to_minor("₹1,299.50") == 129950
    assert parse_amount_to_minor("0") == 0
    assert parse_amount_to_minor(499) == 49900
    assert parse_amount_to_minor(Decimal("199.9")) == 19990
    with pytest.raises(ValueError, match="negative"):
        parse_amount_to_minor("-10")
    with pytest.raises(ValueError, match="2 decimal"):
        parse_amount_to_minor("10.123")
    with pytest.raises(ValueError):
        parse_amount_to_minor("NaN")
    with pytest.raises(ValueError):
        parse_amount_to_minor("")
    with pytest.raises(ValueError):
        parse_amount_to_minor(True)


def test_format_minor_amount() -> None:
    assert format_minor_amount(49900, "INR") == "₹499"
    assert format_minor_amount(129950, "INR") == "₹1,299.50"
    assert format_minor_amount(123456700, "INR") == "₹12,34,567"
    assert format_minor_amount(123456700, "USD") == "$1,234,567"
    assert format_minor_amount(49900, "INR", include_symbol=False) == "499"
    assert minor_to_input_str(49900) == "499"
    assert minor_to_input_str(49950) == "499.50"
