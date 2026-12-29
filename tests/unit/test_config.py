"""Phase 0 tests: fail-fast settings validation and clock abstraction."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from app.clock import SystemClock
from app.config import Settings, parse_id_set


def test_parse_id_set_variants() -> None:
    assert parse_id_set("") == frozenset()
    assert parse_id_set(None) == frozenset()
    assert parse_id_set("12345, 67890 ,-100123") == frozenset({12345, 67890, -100123})
    with pytest.raises(ValueError, match="numeric"):
        parse_id_set("12345,abc")
    with pytest.raises(ValueError, match="cannot be 0"):
        parse_id_set("0")


def test_production_rejects_weak_secret() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(
            app_env="production",
            secret_key="too-short",
            telegram_enabled=False,
        )


def test_telegram_enabled_requires_token_and_admins() -> None:
    with pytest.raises(ValidationError, match="TELEGRAM_BOT_TOKEN"):
        Settings(
            app_env="development",
            telegram_enabled=True,
            telegram_bot_token="",
            admin_telegram_ids="123456",
        )
    with pytest.raises(ValidationError, match="ADMIN_TELEGRAM_IDS"):
        Settings(
            app_env="development",
            telegram_enabled=True,
            telegram_bot_token="123:abc",
            admin_telegram_ids="",
        )
    with pytest.raises(ValidationError, match="positive personal"):
        Settings(
            app_env="development",
            telegram_enabled=True,
            telegram_bot_token="123:abc",
            admin_telegram_ids="-100123",
        )


def test_webhook_mode_requires_https_and_secret() -> None:
    with pytest.raises(ValidationError, match="https://"):
        Settings(
            app_env="development",
            telegram_enabled=True,
            telegram_bot_token="123:abc",
            admin_telegram_ids="123456",
            telegram_mode="webhook",
            telegram_webhook_url="http://example.com",
            telegram_webhook_secret="s" * 20,
        )
    with pytest.raises(ValidationError, match="TELEGRAM_WEBHOOK_SECRET"):
        Settings(
            app_env="development",
            telegram_enabled=True,
            telegram_bot_token="123:abc",
            admin_telegram_ids="123456",
            telegram_mode="webhook",
            telegram_webhook_url="https://example.com",
            telegram_webhook_secret="short",
        )


def test_invalid_timezone_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        Settings(app_env="test", app_timezone="Mars/Olympus")


def test_notify_ids_defaults_to_admin_ids() -> None:
    s = Settings(
        app_env="development",
        telegram_enabled=True,
        telegram_bot_token="123:abc",
        admin_telegram_ids="111,222",
    )
    assert s.notify_id_set == frozenset({111, 222})
    s2 = Settings(
        app_env="development",
        telegram_enabled=True,
        telegram_bot_token="123:abc",
        admin_telegram_ids="111,222",
        notify_telegram_ids="-100999",
    )
    assert s2.notify_id_set == frozenset({-100999})


def test_database_url_normalizes_postgres_schemes() -> None:
    s1 = Settings(app_env="test", database_url="postgres://u:p@host:5432/db")
    s2 = Settings(app_env="test", database_url="postgresql://u:p@host:5432/db")
    s3 = Settings(app_env="test", database_url="postgresql+asyncpg://u:p@host:5432/db")
    assert s1.database_url == "postgresql+asyncpg://u:p@host:5432/db"
    assert s2.database_url == "postgresql+asyncpg://u:p@host:5432/db"
    assert s3.database_url == "postgresql+asyncpg://u:p@host:5432/db"


def test_system_clock_returns_aware_utc_and_ist_date() -> None:
    clock = SystemClock()
    now = clock.now_utc()
    assert now.tzinfo == UTC
    assert isinstance(clock.today("Asia/Kolkata"), date)
    assert isinstance(clock.now_local("Asia/Kolkata"), datetime)
