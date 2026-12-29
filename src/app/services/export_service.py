"""Formula-injection-safe CSV export and validated dry-run CSV import service."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db.models import Customer, Plan
from app.domain.dates import (
    compute_days_left,
    derive_display_state,
    format_date_display,
    parse_iso_date,
)
from app.domain.enums import ActorType, DerivedState, PaymentSource
from app.domain.errors import ValidationDomainError
from app.domain.money import format_minor_amount, minor_to_input_str, parse_amount_to_minor
from app.domain.phone import clean_telegram_username, format_phone_display, normalize_phone_digits
from app.services.customer_service import create_customer, list_customers
from app.services.payment_service import list_payments
from app.services.subscription_service import create_subscription, list_subscriptions

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

CSV_IMPORT_COLUMNS = (
    "full_name",
    "phone",
    "whatsapp_number",
    "telegram_username",
    "email",
    "service_name",
    "plan_code",
    "start_date",
    "expiry_date",
    "amount",
    "notes",
)


def sanitize_csv_cell(value: object) -> str:
    """Neutralize spreadsheet formula injection on untrusted text cells."""
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _write_csv(headers: list[str], rows: list[list[object]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buf.getvalue()


def generate_import_template_csv() -> str:
    headers = list(CSV_IMPORT_COLUMNS)
    sample = [
        [
            "Rahul Sharma",
            "9876543210",
            "",
            "@rahulsharma",
            "rahul@example.com",
            "Trading Signal Bot",
            "1m",
            "2026-12-01",
            "2027-01-01",
            "499",
            "Prefers UPI",
        ]
    ]
    return _write_csv(headers, sample)


async def export_customers_csv(session: AsyncSession) -> str:
    customers = await list_customers(session, include_archived=True, limit=10000)
    rows = [
        [
            c.id,
            c.full_name,
            c.phone or "",
            c.whatsapp_number or "",
            f"@{c.telegram_username}" if c.telegram_username else "",
            c.telegram_user_id or "",
            c.email or "",
            c.notes or "",
            "yes" if c.is_archived else "no",
        ]
        for c in customers
    ]
    return _write_csv(
        [
            "id",
            "full_name",
            "phone",
            "whatsapp_number",
            "telegram_username",
            "telegram_user_id",
            "email",
            "notes",
            "archived",
        ],
        rows,
    )


_STATE_LABELS: dict[str, str] = {
    DerivedState.ACTIVE: "Active",
    DerivedState.EXPIRING_SOON: "Expiring Soon",
    DerivedState.DUE_TODAY: "Due Today",
    DerivedState.EXPIRED: "Expired",
    DerivedState.PAUSED: "Paused",
    DerivedState.CANCELLED: "Cancelled",
}


def resolve_plan_group_label(plan_name: str | None) -> str:
    """Match spreadsheet group labels like '1 MONTH BOTS', '3 MONTHS BOTS', '1 YEAR BOTS'."""
    if not plan_name:
        return "CUSTOM BOTS"
    upper = plan_name.strip().upper()
    return upper if upper.endswith("BOTS") else f"{upper} BOTS"


def resolve_contact_app(sub) -> str:
    if sub.contact_app:
        return sub.contact_app
    c = sub.customer
    if c.telegram_username and (c.whatsapp_number or c.phone):
        return "Telegram / WhatsApp"
    if c.telegram_username:
        return "Telegram"
    if c.whatsapp_number:
        return "WhatsApp"
    if c.phone:
        return "Phone"
    if c.email:
        return "Email"
    return "—"


def resolve_account_name(sub) -> str:
    if sub.account_name:
        return sub.account_name
    c = sub.customer
    if c.telegram_username:
        return f"@{c.telegram_username}"
    if c.whatsapp_number or c.phone:
        return format_phone_display(c.whatsapp_number or c.phone)
    if c.email:
        return c.email
    return "—"


def resolve_prices(sub) -> tuple[str, str]:
    """Return (price_inr_str, price_usd_str) matching PRICE ₹ and PRICE $ columns."""
    curr = (sub.currency or "INR").upper()
    if curr == "USD":
        price_inr = ""
        price_usd = format_minor_amount(sub.amount_minor, "USD") if sub.amount_minor > 0 else ""
    else:
        price_inr = format_minor_amount(sub.amount_minor, "INR") if curr == "INR" else (
            format_minor_amount(sub.amount_minor, curr)
        )
        price_usd = (
            format_minor_amount(sub.price_usd_minor, "USD")
            if sub.price_usd_minor is not None and sub.price_usd_minor > 0
            else ""
        )
    return price_inr, price_usd


def subscription_export_sheet_row(
    sub,
    *,
    row_no: int,
    today: date,
    expiring_window_days: int = 3,
) -> dict[str, str]:
    """Shared row mapping used by both CSV and DOCX exports."""
    days_left = compute_days_left(sub.expiry_date, today)
    if days_left > 0:
        days_txt = f"{days_left}d left"
    elif days_left == 0:
        days_txt = "Today"
    else:
        days_txt = f"{abs(days_left)}d ago"

    derived = derive_display_state(
        sub.status, sub.expiry_date, today, expiring_window_days=expiring_window_days
    )
    price_inr, price_usd = resolve_prices(sub)
    return {
        "plan_group": resolve_plan_group_label(sub.plan.name if sub.plan else None),
        "no": str(row_no),
        "customer_name": sub.customer.full_name,
        "contact_app": resolve_contact_app(sub),
        "bot_tag": sub.bot_tag or sub.service_name,
        "account_name": resolve_account_name(sub),
        "renew_date": format_date_display(sub.expiry_date),
        "price_inr": price_inr,
        "price_usd": price_usd,
        "status": _STATE_LABELS.get(derived, str(derived)),
        "days_left": days_txt,
        "notes": sub.notes or "",
    }


async def export_subscriptions_csv(
    session: AsyncSession,
    *,
    today: date,
    expiring_window_days: int = 3,
) -> str:
    subs = await list_subscriptions(
        session,
        today=today,
        state_filter="all",
        expiring_window_days=expiring_window_days,
        limit=10000,
    )
    # Sort by plan order then renewal date so each plan group stays neatly together.
    subs_sorted = sorted(
        subs,
        key=lambda s: (s.plan.sort_order if s.plan else 999, s.expiry_date, s.id),
    )
    rows: list[list[object]] = []
    group_counts: dict[str, int] = {}
    for s in subs_sorted:
        grp = resolve_plan_group_label(s.plan.name if s.plan else None)
        group_counts[grp] = group_counts.get(grp, 0) + 1
        data = subscription_export_sheet_row(
            s,
            row_no=group_counts[grp],
            today=today,
            expiring_window_days=expiring_window_days,
        )
        rows.append(
            [
                data["plan_group"],
                data["no"],
                data["customer_name"],
                data["contact_app"],
                data["bot_tag"],
                data["account_name"],
                data["renew_date"],
                data["price_inr"],
                data["price_usd"],
                data["status"],
                data["days_left"],
                data["notes"],
            ]
        )
    return _write_csv(
        [
            "PLAN GROUP",
            "NO.",
            "CUSTOMER NAME",
            "CONTACT APP",
            "BOT TAG",
            "ACCOUNT NAME",
            "RENEW DATE",
            "PRICE ₹",
            "PRICE $",
            "STATUS",
            "DAYS",
            "NOTES",
        ],
        rows,
    )


async def export_payments_csv(session: AsyncSession, *, tz_name: str = "Asia/Kolkata") -> str:
    payments = await list_payments(session, tz_name=tz_name, limit=10000)
    rows = [
        [
            p.id,
            p.paid_at.isoformat(),
            p.customer.full_name,
            p.subscription.service_name,
            p.plan.code if p.plan else "",
            minor_to_input_str(p.amount_minor),
            p.currency,
            p.payment_method,
            p.source,
            p.status,
            p.previous_expiry_date.isoformat(),
            p.new_expiry_date.isoformat(),
            p.recorded_by_admin,
            p.reference_note or "",
        ]
        for p in payments
    ]
    return _write_csv(
        [
            "id",
            "paid_at_utc",
            "customer_name",
            "service_name",
            "plan_code",
            "amount",
            "currency",
            "payment_method",
            "source",
            "status",
            "previous_expiry_date",
            "new_expiry_date",
            "recorded_by",
            "reference_note",
        ],
        rows,
    )


@dataclass(slots=True)
class ParsedImportRow:
    row_number: int
    full_name: str
    phone: str | None
    whatsapp_number: str | None
    telegram_username: str | None
    email: str | None
    service_name: str
    plan_code: str | None
    plan_id: int | None
    start_date: date
    expiry_date: date | None
    amount_minor: int | None
    notes: str | None


@dataclass(slots=True)
class ImportPreview:
    valid_rows: list[ParsedImportRow] = field(default_factory=list)
    errors: list[dict[str, object]] = field(default_factory=list)


async def parse_import_csv(
    session: AsyncSession,
    csv_text: str,
    *,
    default_country_code: str = "91",
) -> ImportPreview:
    """Validate uploaded CSV rows without modifying database state."""
    cleaned = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        raise ValidationDomainError("CSV file is empty or missing header row.")

    headers = {h.strip().lower() for h in reader.fieldnames if h}
    required = {"full_name", "service_name", "start_date"}
    missing = sorted(required - headers)
    if missing:
        raise ValidationDomainError(f"CSV missing required column(s): {', '.join(missing)}")

    plans = {p.code.lower(): p for p in (await session.scalars(select(Plan))).all()}
    preview = ImportPreview()

    for idx, raw_row in enumerate(reader, start=2):
        row = {k.strip().lower(): (v or "").strip() for k, v in raw_row.items() if k}
        if not any(row.values()):
            continue
        try:
            full_name = row.get("full_name", "")
            service_name = row.get("service_name", "")
            if not full_name:
                raise ValueError("full_name is required")
            if not service_name:
                raise ValueError("service_name is required")

            phone = normalize_phone_digits(row.get("phone"), default_country_code)
            wa = normalize_phone_digits(row.get("whatsapp_number"), default_country_code) or phone
            tg = clean_telegram_username(row.get("telegram_username"))
            email = row.get("email") or None
            start_dt = parse_iso_date(row.get("start_date", ""))
            expiry_raw = row.get("expiry_date", "")
            expiry_dt = parse_iso_date(expiry_raw) if expiry_raw else None
            if expiry_dt is not None and expiry_dt < start_dt:
                raise ValueError("expiry_date cannot be earlier than start_date")

            plan_code = row.get("plan_code", "").lower() or None
            plan_id = None
            if plan_code:
                plan = plans.get(plan_code)
                if plan is None:
                    raise ValueError(f"unknown plan_code '{plan_code}'")
                plan_id = plan.id
            elif expiry_dt is None:
                raise ValueError("provide either plan_code or expiry_date")

            amount_raw = row.get("amount", "")
            amount_minor = parse_amount_to_minor(amount_raw) if amount_raw else None

            preview.valid_rows.append(
                ParsedImportRow(
                    row_number=idx,
                    full_name=full_name,
                    phone=phone,
                    whatsapp_number=wa,
                    telegram_username=tg,
                    email=email,
                    service_name=service_name,
                    plan_code=plan_code,
                    plan_id=plan_id,
                    start_date=start_dt,
                    expiry_date=expiry_dt,
                    amount_minor=amount_minor,
                    notes=row.get("notes") or None,
                )
            )
        except ValueError as exc:
            preview.errors.append(
                {
                    "row_number": idx,
                    "full_name": row.get("full_name", ""),
                    "error": str(exc),
                }
            )
    return preview


async def commit_import_rows(
    session: AsyncSession,
    rows: list[ParsedImportRow],
    *,
    default_currency: str = "INR",
    default_country_code: str = "91",
    preserve_billing_day: bool = False,
    clock: Clock | None = None,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> tuple[int, int]:
    """Commit validated import rows atomically, reusing matching customers when found."""
    customers_created = 0
    subs_created = 0

    for item in rows:
        customer: Customer | None = None
        if item.phone:
            customer = await session.scalar(
                select(Customer).where(
                    Customer.phone == item.phone, Customer.is_archived.is_(False)
                )
            )
        if customer is None and item.telegram_username:
            customer = await session.scalar(
                select(Customer).where(
                    Customer.telegram_username == item.telegram_username,
                    Customer.is_archived.is_(False),
                )
            )
        if customer is None:
            customer = await create_customer(
                session,
                full_name=item.full_name,
                phone=item.phone,
                whatsapp_number=item.whatsapp_number,
                telegram_username=item.telegram_username,
                email=item.email,
                notes=item.notes,
                default_country_code=default_country_code,
                actor_type=actor_type,
                actor_id=actor_id,
            )
            customers_created += 1

        await create_subscription(
            session,
            customer_id=customer.id,
            service_name=item.service_name,
            plan_id=item.plan_id,
            start_date=item.start_date,
            expiry_date=item.expiry_date,
            amount_minor=item.amount_minor,
            currency=default_currency,
            preserve_billing_day=preserve_billing_day,
            notes=item.notes,
            record_initial_payment=False,
            source=PaymentSource.IMPORT,
            clock=clock,
            actor_type=actor_type,
            actor_id=actor_id,
        )
        subs_created += 1

    return customers_created, subs_created
