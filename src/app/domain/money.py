"""Integer minor-unit money parsing and formatting (zero floating-point bugs)."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

CURRENCY_SYMBOLS: dict[str, str] = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
}

_STRIP_RE = re.compile(r"[,\s₹$€£]")


def parse_amount_to_minor(raw: str | int | float | Decimal) -> int:
    """Parse user-entered currency string into integer minor units (e.g. '499.50' -> 49950)."""
    if isinstance(raw, bool):
        raise ValueError("Invalid monetary amount.")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError("Amount cannot be negative.")
        return raw * 100

    cleaned = _STRIP_RE.sub("", str(raw).strip())
    if not cleaned:
        raise ValueError("Amount is required.")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid amount '{raw}'.") from exc

    if not dec.is_finite():
        raise ValueError(f"Invalid amount '{raw}'.")
    if dec < 0:
        raise ValueError("Amount cannot be negative.")

    # Reject more than 2 decimal places so rounding never silently changes billing.
    quantized = dec * Decimal("100")
    if quantized != quantized.to_integral_value():
        raise ValueError(f"Amount '{raw}' cannot have more than 2 decimal places.")
    return int(quantized)


def _group_indian_digits(integer_part: str) -> str:
    if len(integer_part) <= 3:
        return integer_part
    last_three = integer_part[-3:]
    rest = integer_part[:-3]
    chunks: list[str] = []
    while len(rest) > 2:
        chunks.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        chunks.append(rest)
    chunks.reverse()
    return ",".join(chunks) + "," + last_three


def _group_international_digits(integer_part: str) -> str:
    return f"{int(integer_part):,}"


def format_minor_amount(
    amount_minor: int,
    currency: str = "INR",
    *,
    include_symbol: bool = True,
) -> str:
    """Format minor units nicely (e.g. 49900 INR -> '₹499', 129950 -> '₹1,299.50')."""
    if amount_minor < 0:
        sign = "-"
        value = abs(amount_minor)
    else:
        sign = ""
        value = amount_minor

    whole, frac = divmod(value, 100)
    curr = currency.upper()
    grouped = (
        _group_indian_digits(str(whole))
        if curr == "INR"
        else _group_international_digits(str(whole))
    )
    number = f"{grouped}.{frac:02d}" if frac else grouped
    if not include_symbol:
        return f"{sign}{number}"
    symbol = CURRENCY_SYMBOLS.get(curr, f"{curr} ")
    return f"{sign}{symbol}{number}"


def minor_to_input_str(amount_minor: int) -> str:
    """Convert minor units to plain form input value (e.g. 49900 -> '499', 49950 -> '499.50')."""
    whole, frac = divmod(amount_minor, 100)
    if frac:
        return f"{whole}.{frac:02d}"
    return str(whole)
