"""Typed application settings loaded from environment / .env file."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def parse_id_set(raw: str | list[int] | set[int] | None) -> frozenset[int]:
    """Parse a comma-separated string of Telegram numeric IDs into a frozenset."""
    if raw is None:
        return frozenset()
    if isinstance(raw, (list, set, frozenset)):
        ids = {int(v) for v in raw}
    else:
        text = str(raw).strip()
        if not text:
            return frozenset()
        ids = set()
        for part in text.split(","):
            piece = part.strip()
            if not piece:
                continue
            try:
                value = int(piece)
            except ValueError as exc:
                raise ValueError(f"Invalid Telegram ID '{piece}' — must be numeric.") from exc
            ids.add(value)
    for value in ids:
        if value == 0:
            raise ValueError("Telegram ID cannot be 0.")
    return frozenset(ids)


class Settings(BaseSettings):
    """Fail-fast configuration for web, bot, scheduler, and DB."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "production", "test"] = "development"
    secret_key: str = Field(default="dev-only-insecure-change-me-32-chars!!")
    database_url: str = "sqlite+aiosqlite:///./data/tg_remainder.db"
    app_timezone: str = "Asia/Kolkata"

    telegram_enabled: bool = True
    telegram_bot_token: str = ""
    telegram_mode: Literal["polling", "webhook"] = "polling"
    telegram_webhook_url: str = ""
    telegram_webhook_secret: str = ""

    admin_telegram_ids: str = ""
    notify_telegram_ids: str = ""

    scheduler_enabled: bool = True
    log_level: str = "INFO"

    session_ttl_hours: int = 24 * 7  # 7 days
    cookie_name: str = "tg_rem_session"
    csrf_cookie_name: str = "tg_rem_csrf"

    # Optional seed defaults (read by scripts/seed_admin.py only)
    default_admin_username: str = "admin"
    default_admin_password: str = ""

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        # Render / Heroku supply postgres:// or postgresql://; SQLAlchemy async needs +asyncpg.
        if value.startswith("postgres://"):
            return "postgresql+asyncpg://" + value[len("postgres://") :]
        if value.startswith("postgresql://") and not value.startswith("postgresql+"):
            return "postgresql+asyncpg://" + value[len("postgresql://") :]
        return value

    @field_validator("app_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: '{value}'") from exc
        return value

    @field_validator("admin_telegram_ids", "notify_telegram_ids")
    @classmethod
    def validate_id_lists(cls, value: str) -> str:
        # Validate format early while keeping raw string env-friendly.
        parse_id_set(value)
        return value

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        upper = value.upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if upper not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return upper

    @property
    def admin_id_set(self) -> frozenset[int]:
        return parse_id_set(self.admin_telegram_ids)

    @property
    def notify_id_set(self) -> frozenset[int]:
        parsed = parse_id_set(self.notify_telegram_ids)
        return parsed if parsed else self.admin_id_set

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)

    @model_validator(mode="after")
    def validate_cross_field_rules(self) -> Settings:
        if self.is_production and (
            len(self.secret_key) < 32
            or self.secret_key.startswith("dev-only-")
            or self.secret_key.startswith("replace-with-")
        ):
            raise ValueError(
                "SECRET_KEY must be a random string of at least 32 characters in production."
            )

        if self.telegram_enabled and self.app_env != "test":
            if not self.telegram_bot_token.strip():
                raise ValueError(
                    "TELEGRAM_BOT_TOKEN is required when TELEGRAM_ENABLED=true."
                )
            if not self.admin_id_set:
                raise ValueError(
                    "ADMIN_TELEGRAM_IDS must contain at least one numeric Telegram user ID "
                    "when TELEGRAM_ENABLED=true."
                )
            # Admin user IDs must be strictly positive (negative IDs are groups/channels).
            if any(uid <= 0 for uid in self.admin_id_set):
                raise ValueError("ADMIN_TELEGRAM_IDS must be positive personal Telegram user IDs.")

        if self.telegram_mode == "webhook" and self.telegram_enabled:
            if not self.telegram_webhook_url.startswith("https://"):
                raise ValueError(
                    "TELEGRAM_WEBHOOK_URL must start with https:// when TELEGRAM_MODE=webhook."
                )
            if len(self.telegram_webhook_secret) < 16:
                raise ValueError(
                    "TELEGRAM_WEBHOOK_SECRET must be at least 16 characters when "
                    "TELEGRAM_MODE=webhook."
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process-wide settings instance."""
    return Settings()
