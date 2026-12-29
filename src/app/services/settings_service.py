"""Typed runtime settings stored in app_settings table."""

from __future__ import annotations

from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting
from app.defaults import DEFAULT_SETTINGS
from app.domain.enums import ActorType
from app.domain.errors import ValidationDomainError
from app.services.audit_service import record_audit
from app.services.template_service import validate_template


@dataclass(frozen=True, slots=True)
class AppSettingsSnapshot:
    timezone: str
    reminder_hour: int
    reminder_minute: int
    remind_3d_enabled: bool
    remind_1d_enabled: bool
    remind_0d_enabled: bool
    remind_overdue_enabled: bool
    default_currency: str
    default_country_code: str
    payment_info: str
    reminder_template: str
    digest_threshold: int
    preserve_billing_day: bool
    backup_retention_days: int
    expiring_window_days: int
    notify_root_admins: bool


def _parse_bool(raw: str, default: bool = False) -> bool:
    lowered = raw.strip().lower()
    if lowered in {"true", "1", "yes", "on"}:
        return True
    if lowered in {"false", "0", "no", "off"}:
        return False
    return default


def _parse_int(raw: str, default: int) -> int:
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _build_snapshot(raw_map: dict[str, str]) -> AppSettingsSnapshot:
    def val(key: str) -> str:
        return raw_map.get(key, DEFAULT_SETTINGS[key][0])

    return AppSettingsSnapshot(
        timezone=val("timezone"),
        reminder_hour=_parse_int(val("reminder_hour"), 9),
        reminder_minute=_parse_int(val("reminder_minute"), 0),
        remind_3d_enabled=_parse_bool(val("remind_3d_enabled"), True),
        remind_1d_enabled=_parse_bool(val("remind_1d_enabled"), False),
        remind_0d_enabled=_parse_bool(val("remind_0d_enabled"), False),
        remind_overdue_enabled=_parse_bool(val("remind_overdue_enabled"), False),
        default_currency=val("default_currency").upper(),
        default_country_code=val("default_country_code").lstrip("+") or "91",
        payment_info=val("payment_info"),
        reminder_template=val("reminder_template"),
        digest_threshold=max(1, _parse_int(val("digest_threshold"), 10)),
        preserve_billing_day=_parse_bool(val("preserve_billing_day"), False),
        backup_retention_days=max(1, _parse_int(val("backup_retention_days"), 30)),
        expiring_window_days=max(1, _parse_int(val("expiring_window_days"), 3)),
        notify_root_admins=_parse_bool(val("notify_root_admins"), True),
    )


async def load_settings(session: AsyncSession) -> AppSettingsSnapshot:
    """Load current runtime settings merged cleanly with canonical defaults."""
    rows = await session.scalars(select(AppSetting))
    raw_map = {row.key: row.value for row in rows.all()}
    return _build_snapshot(raw_map)


async def ensure_default_settings(session: AsyncSession) -> None:
    """Insert missing default keys without overwriting existing values."""
    existing = set((await session.scalars(select(AppSetting.key))).all())
    for key, (value, value_type) in DEFAULT_SETTINGS.items():
        if key not in existing:
            session.add(AppSetting(key=key, value=value, value_type=value_type))
    await session.flush()


def _validate_updates(updates: dict[str, str]) -> dict[str, tuple[str, str]]:
    validated: dict[str, tuple[str, str]] = {}
    for key, raw_value in updates.items():
        if key not in DEFAULT_SETTINGS:
            raise ValidationDomainError(f"Unknown setting key: '{key}'.")
        _, value_type = DEFAULT_SETTINGS[key]
        val = str(raw_value).strip()

        if key == "timezone":
            try:
                ZoneInfo(val)
            except ZoneInfoNotFoundError as exc:
                raise ValidationDomainError(f"Invalid timezone '{val}'.") from exc
        elif key == "reminder_hour":
            num = _parse_int(val, -1)
            if not (0 <= num <= 23):
                raise ValidationDomainError("Reminder hour must be between 0 and 23.")
            val = str(num)
        elif key == "reminder_minute":
            num = _parse_int(val, -1)
            if not (0 <= num <= 59):
                raise ValidationDomainError("Reminder minute must be between 0 and 59.")
            val = str(num)
        elif key == "digest_threshold":
            num = _parse_int(val, -1)
            if not (1 <= num <= 200):
                raise ValidationDomainError("Digest threshold must be between 1 and 200.")
            val = str(num)
        elif key == "backup_retention_days":
            num = _parse_int(val, -1)
            if not (1 <= num <= 3650):
                raise ValidationDomainError("Backup retention days must be between 1 and 3650.")
            val = str(num)
        elif key == "expiring_window_days":
            num = _parse_int(val, -1)
            if not (1 <= num <= 30):
                raise ValidationDomainError("Expiring window must be between 1 and 30 days.")
            val = str(num)
        elif key == "default_currency":
            val = val.upper()
            if not (2 <= len(val) <= 8) or not val.isalpha():
                raise ValidationDomainError("Currency code must be 2-8 letters (e.g. INR, USD).")
        elif key == "default_country_code":
            digits = "".join(ch for ch in val if ch.isdigit())
            if not (1 <= len(digits) <= 4):
                raise ValidationDomainError("Default country code must be 1-4 digits (e.g. 91).")
            val = digits
        elif key == "reminder_template":
            val = validate_template(val)
        elif key == "payment_info" and len(val) > 300:
            raise ValidationDomainError("Payment info must be 300 characters or fewer.")
        elif value_type == "bool":
            val = "true" if _parse_bool(val, False) else "false"

        validated[key] = (val, value_type)
    return validated


async def update_settings(
    session: AsyncSession,
    updates: dict[str, str],
    *,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> AppSettingsSnapshot:
    """Validate and atomically persist updated app settings."""
    validated = _validate_updates(updates)
    for key, (val, value_type) in validated.items():
        row = await session.get(AppSetting, key)
        if row is None:
            session.add(AppSetting(key=key, value=val, value_type=value_type))
        else:
            row.value = val
            row.value_type = value_type

    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="settings.update",
        entity_type="app_settings",
        metadata={"keys": sorted(validated.keys())},
    )
    await session.flush()
    return await load_settings(session)
