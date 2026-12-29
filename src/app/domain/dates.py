"""Accurate calendar-month date math and derived subscription state helpers."""

from __future__ import annotations

import calendar
from datetime import date

from dateutil.relativedelta import relativedelta

from app.domain.enums import DerivedState, SubscriptionStatus


def add_subscription_duration(
    base_date: date,
    months: int = 0,
    days: int = 0,
    *,
    preserve_anchor_day: bool = False,
    anchor_day: int | None = None,
) -> date:
    """Add calendar months and/or days to base_date using relativedelta.

    Never uses fixed 30-day approximations.
    Examples (preserve_anchor_day=False):
      - 2026-01-31 + 1 month -> 2026-02-28
      - 2028-01-31 + 1 month -> 2028-02-29
      - 2026-02-28 + 1 month -> 2026-03-28
    Examples (preserve_anchor_day=True, anchor_day=31):
      - 2026-02-28 + 1 month -> 2026-03-31
    """
    if months < 0 or days < 0:
        raise ValueError("Subscription duration cannot be negative.")
    if months == 0 and days == 0:
        raise ValueError("Subscription duration must be greater than zero.")

    result = base_date + relativedelta(months=months, days=days)
    if preserve_anchor_day and anchor_day is not None and months > 0 and days == 0:
        clamped_anchor = max(1, min(31, anchor_day))
        last_day = calendar.monthrange(result.year, result.month)[1]
        result = result.replace(day=min(clamped_anchor, last_day))
    return result


def compute_days_left(expiry_date: date, today: date) -> int:
    """Return signed day difference (expiry_date - today)."""
    return (expiry_date - today).days


def derive_display_state(
    status: str | SubscriptionStatus,
    expiry_date: date,
    today: date,
    *,
    expiring_window_days: int = 3,
) -> DerivedState:
    """Compute effective UI/bot state without storing stale expiry flags."""
    status_val = str(status)
    if status_val == SubscriptionStatus.PAUSED:
        return DerivedState.PAUSED
    if status_val == SubscriptionStatus.CANCELLED:
        return DerivedState.CANCELLED

    days_left = compute_days_left(expiry_date, today)
    if days_left < 0:
        return DerivedState.EXPIRED
    if days_left == 0:
        return DerivedState.DUE_TODAY
    if days_left <= expiring_window_days:
        return DerivedState.EXPIRING_SOON
    return DerivedState.ACTIVE


def format_date_display(value: date) -> str:
    """Human-friendly date string e.g. '01 Jan 2027'."""
    return value.strftime("%d %b %Y")


def format_days_label(days_left: int) -> str:
    """Clear natural-language label for exact remaining/overdue days."""
    if days_left == 0:
        return "today"
    if days_left == 1:
        return "in 1 day"
    if days_left > 1:
        return f"in {days_left} days"
    overdue = abs(days_left)
    if overdue == 1:
        return "1 day ago"
    return f"{overdue} days ago"


def parse_iso_date(raw: str) -> date:
    """Parse strict YYYY-MM-DD calendar date string."""
    cleaned = raw.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid date '{raw}'. Use YYYY-MM-DD format.") from exc
