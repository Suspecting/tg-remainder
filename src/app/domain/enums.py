"""Domain enumerations shared across ORM models, services, bot, and web."""

from __future__ import annotations

from enum import StrEnum


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class DerivedState(StrEnum):
    ACTIVE = "active"
    EXPIRING_SOON = "expiring_soon"
    DUE_TODAY = "due_today"
    EXPIRED = "expired"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class PaymentStatus(StrEnum):
    COMPLETED = "completed"
    REVERSED = "reversed"


class PaymentSource(StrEnum):
    TELEGRAM_BOT = "telegram_bot"
    WEB_PANEL = "web_panel"
    API = "api"
    IMPORT = "import"


class PaymentMethod(StrEnum):
    UPI = "upi"
    CASH = "cash"
    BANK = "bank"
    TELEGRAM = "telegram"
    OTHER = "other"


class ExtendBaseMode(StrEnum):
    CURRENT_EXPIRY = "current_expiry"
    TODAY = "today"
    OLD_EXPIRY = "old_expiry"
    MANUAL_START = "manual_start"


class ReminderType(StrEnum):
    PRE_3D = "pre_3d"
    PRE_1D = "pre_1d"
    DUE_0D = "due_0d"
    OVERDUE_1D = "overdue_1d"
    MANUAL = "manual"


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


class ActorType(StrEnum):
    WEB_ADMIN = "web_admin"
    TELEGRAM_ADMIN = "telegram_admin"
    SCHEDULER = "scheduler"
    SYSTEM = "system"


class SettingValueType(StrEnum):
    STRING = "string"
    INT = "int"
    BOOL = "bool"
    JSON = "json"
