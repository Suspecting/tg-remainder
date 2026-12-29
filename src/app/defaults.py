"""Canonical default plans, reminder templates, and application settings."""

from __future__ import annotations

DEFAULT_PLANS: tuple[dict[str, object], ...] = (
    {
        "code": "1m",
        "name": "1 Month",
        "duration_months": 1,
        "duration_days": 0,
        "default_amount_minor": 0,
        "currency": "INR",
        "is_active": True,
        "show_in_tg_buttons": True,
        "sort_order": 10,
    },
    {
        "code": "3m",
        "name": "3 Months",
        "duration_months": 3,
        "duration_days": 0,
        "default_amount_minor": 0,
        "currency": "INR",
        "is_active": True,
        "show_in_tg_buttons": True,
        "sort_order": 20,
    },
    {
        "code": "6m",
        "name": "6 Months",
        "duration_months": 6,
        "duration_days": 0,
        "default_amount_minor": 0,
        "currency": "INR",
        "is_active": True,
        "show_in_tg_buttons": True,
        "sort_order": 30,
    },
    {
        "code": "12m",
        "name": "1 Year",
        "duration_months": 12,
        "duration_days": 0,
        "default_amount_minor": 0,
        "currency": "INR",
        "is_active": True,
        "show_in_tg_buttons": True,
        "sort_order": 40,
    },
)

DEFAULT_TEMPLATE_ENGLISH = (
    "Hi {name},\n"
    "Your {service_name} subscription ({plan_name}) is expiring {days_label} "
    "on {expiry_date}.\n"
    "Renewal Amount: {amount}\n"
    "To continue without interruption, please pay via {payment_info} "
    "and share confirmation. Thank you!"
)

DEFAULT_TEMPLATE_HINGLISH = (
    "Namaste {name},\n"
    "Aapka {service_name} ({plan_name}) subscription {days_label} "
    "({expiry_date}) expire hone wala hai.\n"
    "Renewal Amount: {amount}\n"
    "Service continue rakhne ke liye please {payment_info} par payment "
    "karke screenshot share kar dein. Shukriya!"
)

DEFAULT_SETTINGS: dict[str, tuple[str, str]] = {
    "timezone": ("Asia/Kolkata", "string"),
    "reminder_hour": ("9", "int"),
    "reminder_minute": ("0", "int"),
    "remind_3d_enabled": ("true", "bool"),
    "remind_1d_enabled": ("false", "bool"),
    "remind_0d_enabled": ("false", "bool"),
    "remind_overdue_enabled": ("false", "bool"),
    "default_currency": ("INR", "string"),
    "default_country_code": ("91", "string"),
    "payment_info": ("UPI (set your UPI ID in Settings)", "string"),
    "reminder_template": (DEFAULT_TEMPLATE_ENGLISH, "string"),
    "digest_threshold": ("10", "int"),
    "preserve_billing_day": ("false", "bool"),
    "backup_retention_days": ("30", "int"),
    "expiring_window_days": ("3", "int"),
    "extra_admin_telegram_ids": ("[]", "json"),
    "extra_notify_telegram_ids": ("[]", "json"),
    "notify_root_admins": ("true", "bool"),
}
