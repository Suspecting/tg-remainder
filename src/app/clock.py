"""Injectable clock abstraction for deterministic date/time logic and tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo


class Clock(Protocol):
    """Provides UTC timestamps and local calendar dates."""

    def now_utc(self) -> datetime:
        """Return current timezone-aware UTC datetime."""
        ...

    def today(self, tz_name: str) -> date:
        """Return current calendar date in the specified IANA timezone."""
        ...

    def now_local(self, tz_name: str) -> datetime:
        """Return current timezone-aware datetime in the specified IANA timezone."""
        ...


class SystemClock:
    """Production clock backed by system UTC time."""

    def now_utc(self) -> datetime:
        return datetime.now(tz=UTC)

    def now_local(self, tz_name: str) -> datetime:
        return self.now_utc().astimezone(ZoneInfo(tz_name))

    def today(self, tz_name: str) -> date:
        return self.now_local(tz_name).date()
