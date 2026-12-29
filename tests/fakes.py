"""Deterministic test doubles (FakeClock and FakeTelegramSender)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.notification_service import ButtonSpec, TelegramSendError


class FakeClock:
    """Mutable clock for time-travel testing of reminders, renewals, and sessions."""

    def __init__(self, current_utc: datetime) -> None:
        self._now = (
            current_utc.replace(tzinfo=UTC)
            if current_utc.tzinfo is None
            else current_utc.astimezone(UTC)
        )

    @classmethod
    def at_local(
        cls,
        year: int,
        month: int,
        day: int,
        hour: int = 9,
        minute: int = 0,
        tz_name: str = "Asia/Kolkata",
    ) -> FakeClock:
        dt = datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz_name))
        return cls(dt.astimezone(UTC))

    def advance(self, *, days: int = 0, hours: int = 0, minutes: int = 0, seconds: int = 0) -> None:
        self._now += timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)

    def now_utc(self) -> datetime:
        return self._now

    def now_local(self, tz_name: str) -> datetime:
        return self._now.astimezone(ZoneInfo(tz_name))

    def today(self, tz_name: str) -> date:
        return self.now_local(tz_name).date()


@dataclass
class RecordedMessage:
    message_id: int
    chat_id: int
    html_text: str
    buttons: list[list[ButtonSpec]]
    kind: str


class FakeTelegramSender:
    """Captures outgoing Telegram messages and can simulate transient failures."""

    def __init__(self) -> None:
        self.messages: list[RecordedMessage] = []
        self._next_id = 1
        self.fail_next_error: TelegramSendError | None = None

    async def send_card(
        self,
        *,
        chat_id: int,
        html_text: str,
        buttons: list[list[ButtonSpec]],
    ) -> int:
        if self.fail_next_error is not None:
            err = self.fail_next_error
            self.fail_next_error = None
            raise err
        msg_id = self._next_id
        self._next_id += 1
        self.messages.append(
            RecordedMessage(
                message_id=msg_id,
                chat_id=chat_id,
                html_text=html_text,
                buttons=buttons,
                kind="card",
            )
        )
        return msg_id

    async def send_notice(self, *, chat_id: int, html_text: str) -> int:
        if self.fail_next_error is not None:
            err = self.fail_next_error
            self.fail_next_error = None
            raise err
        msg_id = self._next_id
        self._next_id += 1
        self.messages.append(
            RecordedMessage(
                message_id=msg_id,
                chat_id=chat_id,
                html_text=html_text,
                buttons=[],
                kind="notice",
            )
        )
        return msg_id
