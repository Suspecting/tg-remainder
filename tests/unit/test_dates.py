"""Unit tests for calendar-month math and derived subscription state."""

from __future__ import annotations

from datetime import date

import pytest

from app.domain.dates import (
    add_subscription_duration,
    compute_days_left,
    derive_display_state,
    format_date_display,
    format_days_label,
    parse_iso_date,
)
from app.domain.enums import DerivedState, SubscriptionStatus


def test_standard_month_additions() -> None:
    assert add_subscription_duration(date(2026, 12, 29), months=1) == date(2027, 1, 29)
    assert add_subscription_duration(date(2026, 12, 15), months=3) == date(2027, 3, 15)
    assert add_subscription_duration(date(2026, 6, 10), months=6) == date(2026, 12, 10)
    assert add_subscription_duration(date(2026, 12, 29), months=12) == date(2027, 12, 29)


def test_month_end_and_leap_year_math() -> None:
    # Non-leap year
    assert add_subscription_duration(date(2026, 1, 31), months=1) == date(2026, 2, 28)
    # Leap year
    assert add_subscription_duration(date(2028, 1, 31), months=1) == date(2028, 2, 29)
    assert add_subscription_duration(date(2028, 2, 29), months=12) == date(2029, 2, 28)
    # Anchor drift vs preservation
    assert add_subscription_duration(
        date(2026, 2, 28), months=1, preserve_anchor_day=False, anchor_day=31
    ) == date(2026, 3, 28)
    assert add_subscription_duration(
        date(2026, 2, 28), months=1, preserve_anchor_day=True, anchor_day=31
    ) == date(2026, 3, 31)
    # 30-day month clamping with anchor_day=31
    assert add_subscription_duration(
        date(2026, 3, 31), months=1, preserve_anchor_day=True, anchor_day=31
    ) == date(2026, 4, 30)


def test_day_duration_and_invalid_inputs() -> None:
    assert add_subscription_duration(date(2026, 12, 29), days=7) == date(2027, 1, 5)
    with pytest.raises(ValueError):
        add_subscription_duration(date(2026, 12, 29), months=0, days=0)
    with pytest.raises(ValueError):
        add_subscription_duration(date(2026, 12, 29), months=-1)


def test_derive_display_state() -> None:
    today = date(2026, 12, 29)
    st = SubscriptionStatus
    assert compute_days_left(date(2027, 1, 1), today) == 3
    assert derive_display_state(st.ACTIVE, date(2027, 1, 2), today) == DerivedState.ACTIVE
    assert derive_display_state(st.ACTIVE, date(2027, 1, 1), today) == DerivedState.EXPIRING_SOON
    assert derive_display_state(st.ACTIVE, date(2026, 12, 30), today) == DerivedState.EXPIRING_SOON
    assert derive_display_state(st.ACTIVE, date(2026, 12, 29), today) == DerivedState.DUE_TODAY
    assert derive_display_state(st.ACTIVE, date(2026, 12, 28), today) == DerivedState.EXPIRED
    assert derive_display_state(st.PAUSED, date(2026, 12, 20), today) == DerivedState.PAUSED
    assert derive_display_state(st.CANCELLED, date(2027, 5, 1), today) == DerivedState.CANCELLED


def test_formatting_and_iso_parse() -> None:
    assert format_date_display(date(2027, 1, 1)) == "01 Jan 2027"
    assert format_days_label(3) == "in 3 days"
    assert format_days_label(1) == "in 1 day"
    assert format_days_label(0) == "today"
    assert format_days_label(-1) == "1 day ago"
    assert format_days_label(-5) == "5 days ago"
    assert parse_iso_date("2027-01-15") == date(2027, 1, 15)
    with pytest.raises(ValueError):
        parse_iso_date("15-01-2027")
