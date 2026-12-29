"""Reminder message template validation, rendering, and direct-chat link builders."""

from __future__ import annotations

import html
import string
from urllib.parse import quote

from app.domain.dates import format_date_display, format_days_label
from app.domain.enums import ReminderType
from app.domain.errors import ValidationDomainError
from app.domain.money import format_minor_amount

ALLOWED_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "name",
        "service_name",
        "plan_name",
        "amount",
        "amount_plain",
        "currency",
        "expiry_date",
        "days_left",
        "days_label",
        "payment_info",
        "phone",
        "telegram_username",
    }
)

_FORMATTER = string.Formatter()


def validate_template(template_text: str) -> str:
    """Validate that a reminder template uses balanced braces and known placeholders."""
    cleaned = template_text.strip()
    if not cleaned:
        raise ValidationDomainError("Reminder template cannot be empty.")
    if len(cleaned) > 1500:
        raise ValidationDomainError("Reminder template must be 1500 characters or fewer.")

    try:
        parsed = list(_FORMATTER.parse(cleaned))
    except ValueError as exc:
        raise ValidationDomainError(f"Invalid template syntax (check braces): {exc}") from exc

    unknown: set[str] = set()
    for _literal, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if format_spec or conversion:
            raise ValidationDomainError(
                f"Format specifiers are not allowed in placeholder '{{{field_name}}}'."
            )
        if field_name not in ALLOWED_PLACEHOLDERS:
            unknown.add(field_name)

    if unknown:
        allowed_list = ", ".join(sorted(f"{{{k}}}" for k in ALLOWED_PLACEHOLDERS))
        bad_list = ", ".join(sorted(f"{{{k}}}" for k in unknown))
        raise ValidationDomainError(
            f"Unknown placeholder(s): {bad_list}. Allowed: {allowed_list}"
        )
    return cleaned


def build_template_context(
    *,
    customer_name: str,
    service_name: str,
    plan_name: str,
    amount_minor: int,
    currency: str,
    expiry_date,
    days_left: int,
    payment_info: str,
    phone_display: str = "",
    telegram_username: str | None = None,
) -> dict[str, str]:
    """Assemble safe plain-text substitution context with exact remaining days."""
    return {
        "name": customer_name.strip(),
        "service_name": service_name.strip(),
        "plan_name": plan_name.strip() or "Custom Plan",
        "amount": format_minor_amount(amount_minor, currency),
        "amount_plain": format_minor_amount(amount_minor, currency, include_symbol=False),
        "currency": currency.upper(),
        "expiry_date": format_date_display(expiry_date),
        "days_left": str(abs(days_left)) if days_left < 0 else str(days_left),
        "days_label": format_days_label(days_left),
        "payment_info": payment_info.strip() or "our payment link",
        "phone": phone_display.strip(),
        "telegram_username": f"@{telegram_username}" if telegram_username else "",
    }


def render_copyable_message(template_text: str, context: dict[str, str]) -> str:
    """Render clean plain-text message ready for 1-tap copy to send to customer."""
    validate_template(template_text)
    return template_text.format_map(context).strip()


def build_admin_card_html(
    *,
    reminder_type: str,
    customer_name: str,
    service_name: str,
    plan_name: str,
    amount_minor: int,
    currency: str,
    expiry_date,
    days_left: int,
    phone_display: str,
    telegram_username: str | None,
    notes: str | None = None,
    copyable_message: str,
    main_heading: str | None = None,
    contact_app: str | None = None,
    account_name: str | None = None,
    price_inr: str | None = None,
    price_usd: str | None = None,
) -> str:
    """Format Telegram HTML card mirroring the web form fields and a <pre> copy block."""
    del notes  # Intentionally omitted so card matches the web subscription form fields.
    if reminder_type == ReminderType.MANUAL:
        header = "📨 <b>Renewal Card (Manual)</b>"
    elif days_left < 0:
        header = f"🚨 <b>Subscription Expired ({abs(days_left)}d ago)</b>"
    elif days_left == 0:
        header = "⚠️ <b>Expires Today!</b>"
    elif days_left == 1:
        header = "🔔 <b>Renewal Reminder — 1 Day Left</b>"
    else:
        header = f"🔔 <b>Renewal Reminder — {days_left} Days Left</b>"

    resolved_contact_app = (contact_app or "").strip()
    if not resolved_contact_app:
        if telegram_username and phone_display:
            resolved_contact_app = "Telegram / WhatsApp"
        elif telegram_username:
            resolved_contact_app = "Telegram"
        elif phone_display:
            resolved_contact_app = "WhatsApp"
        else:
            resolved_contact_app = "—"

    resolved_account = (account_name or "").strip()
    if not resolved_account:
        fallback_parts: list[str] = []
        if phone_display:
            fallback_parts.append(phone_display)
        if telegram_username:
            fallback_parts.append(f"@{telegram_username.lstrip('@')}")
        resolved_account = " | ".join(fallback_parts) if fallback_parts else "—"

    raw_plan = (plan_name or "Custom").strip().upper()
    plan_label = raw_plan if raw_plan.endswith("BOTS") else f"{raw_plan} BOTS"

    curr = (currency or "INR").upper()
    if price_inr is None:
        resolved_inr = (
            format_minor_amount(amount_minor, curr)
            if curr != "USD" and amount_minor > 0
            else "—"
        )
    else:
        resolved_inr = price_inr.strip() or "—"

    if price_usd is None:
        resolved_usd = (
            format_minor_amount(amount_minor, "USD")
            if curr == "USD" and amount_minor > 0
            else "—"
        )
    else:
        resolved_usd = price_usd.strip() or "—"

    lines: list[str] = []
    if main_heading and main_heading.strip():
        lines.append(f"<b>{html.escape(main_heading.strip().upper())}</b>")
    lines.extend(
        [
            header,
            "",
            f"📦 <b>Plan:</b> {html.escape(plan_label)}",
            f"👤 <b>Customer Name:</b> {html.escape(customer_name)}",
            f"📱 <b>Contact App:</b> {html.escape(resolved_contact_app)}",
            f"🤖 <b>Bot Tag:</b> {html.escape(service_name)}",
            f"🧾 <b>Account Name:</b> {html.escape(resolved_account)}",
            f"📅 <b>Renew Date:</b> {html.escape(format_date_display(expiry_date))} "
            f"({html.escape(format_days_label(days_left))})",
            f"💵 <b>Price ₹:</b> {html.escape(resolved_inr)}",
            f"💲 <b>Price $:</b> {html.escape(resolved_usd)}",
        ]
    )

    escaped_copy = html.escape(copyable_message)
    # Telegram hard limit is 4096 chars per text message.
    prefix = "\n".join(lines) + "\n\n📋 <b>Tap message below to copy &amp; send:</b>\n"
    max_copy_len = max(200, 4050 - len(prefix) - len("<pre></pre>"))
    if len(escaped_copy) > max_copy_len:
        escaped_copy = escaped_copy[: max_copy_len - 3] + "..."
    return f"{prefix}<pre>{escaped_copy}</pre>"


def build_whatsapp_url(phone_digits: str | None, message: str) -> str | None:
    """Build pre-filled WhatsApp wa.me URL when valid digits exist."""
    if not phone_digits:
        return None
    digits = "".join(ch for ch in phone_digits if ch.isdigit())
    if not (7 <= len(digits) <= 15):
        return None
    capped = message[:1000]
    return f"https://wa.me/{digits}?text={quote(capped, safe='')}"


def build_telegram_url(telegram_username: str | None) -> str | None:
    """Build direct t.me profile URL when valid username exists."""
    if not telegram_username:
        return None
    return f"https://t.me/{telegram_username.lstrip('@')}"
