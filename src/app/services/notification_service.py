"""Reminder sweep, idempotent DB claim, retry backoff, and Telegram dispatch service."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

from sqlalchemy import desc, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.bot.callbacks import (
    cb_custom_extend,
    cb_extend,
    cb_extend_base_prompt,
    cb_home,
    cb_snooze,
    cb_view,
)
from app.clock import Clock
from app.db.models import Customer, NotificationLog, Plan, Subscription
from app.domain.dates import compute_days_left
from app.domain.enums import (
    ActorType,
    NotificationStatus,
    ReminderType,
    SubscriptionStatus,
)
from app.domain.money import format_minor_amount
from app.domain.phone import format_phone_display
from app.services.audit_service import record_audit
from app.services.plan_service import list_plans
from app.services.settings_service import AppSettingsSnapshot, load_settings
from app.services.template_service import (
    build_admin_card_html,
    build_telegram_url,
    build_template_context,
    build_whatsapp_url,
    render_copyable_message,
)

logger = logging.getLogger(__name__)

MAX_RETRY_ATTEMPTS = 5
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (300, 900, 2700, 7200, 21600)


@dataclass(frozen=True, slots=True)
class ButtonSpec:
    text: str
    callback_data: str | None = None
    url: str | None = None


class TelegramSendError(Exception):
    """Raised by TelegramSender implementations on API/network failures."""

    def __init__(self, message: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after_seconds = retry_after_seconds


class TelegramSender(Protocol):
    async def send_card(
        self,
        *,
        chat_id: int,
        html_text: str,
        buttons: list[list[ButtonSpec]],
    ) -> int:
        """Send HTML message with inline buttons and return Telegram message_id."""
        ...

    async def send_notice(self, *, chat_id: int, html_text: str) -> int:
        """Send a plain informational HTML notice (e.g. digest header or test message)."""
        ...


@dataclass(slots=True)
class SweepSummary:
    checked: int = 0
    sent: int = 0
    skipped_duplicate: int = 0
    failed: int = 0
    retried_sent: int = 0


def build_subscription_card_payload(
    *,
    sub: Subscription,
    plans: list[Plan],
    settings: AppSettingsSnapshot,
    today: date,
    reminder_type: str,
) -> tuple[str, str, list[list[ButtonSpec]]]:
    """Return (admin_card_html, copyable_plain_text, inline_button_rows)."""
    days_left = compute_days_left(sub.expiry_date, today)
    customer = sub.customer
    plan_name = sub.plan.name if sub.plan else "Custom"
    bot_tag = sub.bot_tag or sub.service_name
    phone_display = format_phone_display(customer.whatsapp_number or customer.phone)
    curr = (sub.currency or "INR").upper()
    if curr == "USD":
        price_inr = ""
        price_usd = format_minor_amount(sub.amount_minor, "USD") if sub.amount_minor > 0 else ""
    else:
        price_inr = format_minor_amount(sub.amount_minor, curr) if sub.amount_minor > 0 else ""
        price_usd = (
            format_minor_amount(sub.price_usd_minor, "USD")
            if sub.price_usd_minor is not None and sub.price_usd_minor > 0
            else ""
        )

    contact_app = sub.contact_app
    if not contact_app:
        if customer.telegram_username and (customer.whatsapp_number or customer.phone):
            contact_app = "Telegram / WhatsApp"
        elif customer.telegram_username:
            contact_app = "Telegram"
        elif customer.whatsapp_number:
            contact_app = "WhatsApp"
        elif customer.phone:
            contact_app = "Phone"
        elif customer.email:
            contact_app = "Email"

    context = build_template_context(
        customer_name=customer.full_name,
        service_name=bot_tag,
        plan_name=sub.plan.name if sub.plan else "Custom Plan",
        amount_minor=sub.amount_minor,
        currency=sub.currency,
        expiry_date=sub.expiry_date,
        days_left=days_left,
        payment_info=settings.payment_info,
        phone_display=phone_display,
        telegram_username=customer.telegram_username,
    )
    copy_msg = render_copyable_message(settings.reminder_template, context)
    card_html = build_admin_card_html(
        reminder_type=reminder_type,
        customer_name=customer.full_name,
        service_name=bot_tag,
        plan_name=plan_name,
        amount_minor=sub.amount_minor,
        currency=sub.currency,
        expiry_date=sub.expiry_date,
        days_left=days_left,
        phone_display=phone_display,
        telegram_username=customer.telegram_username,
        notes=sub.notes,
        copyable_message=copy_msg,
        main_heading=sub.main_heading,
        contact_app=contact_app,
        account_name=sub.account_name,
        price_inr=price_inr,
        price_usd=price_usd,
    )

    is_expired = days_left < 0
    rows: list[list[ButtonSpec]] = []

    if sub.status != SubscriptionStatus.CANCELLED:
        plan_buttons: list[ButtonSpec] = []
        for plan in plans[:6]:
            price_minor = (
                sub.amount_minor
                if (sub.plan_id == plan.id and sub.amount_minor > 0)
                else plan.default_amount_minor
            )
            label = f"+{plan.name}"
            if price_minor > 0:
                label = f"+{plan.name} {format_minor_amount(price_minor, sub.currency)}"
            cb = (
                cb_extend_base_prompt(sub.id, plan.id, sub.version)
                if is_expired
                else cb_extend(sub.id, plan.id, sub.version, "c")
            )
            plan_buttons.append(ButtonSpec(text=label, callback_data=cb))
        for i in range(0, len(plan_buttons), 2):
            rows.append(plan_buttons[i : i + 2])

        rows.append(
            [
                ButtonSpec(
                    text="Custom Extend",
                    callback_data=cb_custom_extend(sub.id, sub.version),
                ),
                ButtonSpec(text="Snooze 1d", callback_data=cb_snooze(sub.id, 1)),
            ]
        )

    link_row: list[ButtonSpec] = []
    tg_url = build_telegram_url(customer.telegram_username)
    if tg_url:
        link_row.append(ButtonSpec(text="💬 Telegram", url=tg_url))
    wa_url = build_whatsapp_url(customer.whatsapp_number or customer.phone, copy_msg)
    if wa_url:
        link_row.append(ButtonSpec(text="📱 WhatsApp", url=wa_url))
    link_row.append(ButtonSpec(text="View / Manage", callback_data=cb_view(sub.id)))
    rows.append(link_row)
    rows.append([ButtonSpec(text="⬅ Back to Menu", callback_data=cb_home())])

    return card_html, copy_msg, rows


def _determine_reminder_type(
    days_left: int, settings: AppSettingsSnapshot
) -> ReminderType | None:
    """Select the single most specific enabled reminder stage for today."""
    if days_left < 0:
        return ReminderType.OVERDUE_1D if settings.remind_overdue_enabled else None
    if days_left == 0:
        return ReminderType.DUE_0D if settings.remind_0d_enabled else None
    if days_left == 1 and settings.remind_1d_enabled:
        return ReminderType.PRE_1D
    if 1 <= days_left <= settings.expiring_window_days and settings.remind_3d_enabled:
        return ReminderType.PRE_3D
    return None


def _compute_backoff_seconds(attempts: int, retry_after: int | None = None) -> int:
    idx = max(0, min(attempts - 1, len(RETRY_BACKOFF_SECONDS) - 1))
    base = RETRY_BACKOFF_SECONDS[idx]
    if retry_after is not None and retry_after > 0:
        return max(base, retry_after)
    return base


async def run_reminder_sweep(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    sender: TelegramSender,
    recipient_chat_ids: frozenset[int],
    clock: Clock,
    send_delay_seconds: float = 0.08,
) -> SweepSummary:
    """Scan due subscriptions, claim notification rows idempotently, and dispatch alerts."""
    summary = SweepSummary()
    if not recipient_chat_ids:
        return summary

    async with session_factory() as session:
        settings = await load_settings(session)
        today = clock.today(settings.timezone)
        plans = await list_plans(session, tg_buttons_only=True)

        stmt = (
            select(Subscription)
            .join(Customer, Customer.id == Subscription.customer_id)
            .options(selectinload(Subscription.customer), selectinload(Subscription.plan))
            .where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.suppress_reminders.is_(False),
                Customer.is_archived.is_(False),
                or_(Subscription.snoozed_until.is_(None), Subscription.snoozed_until <= today),
                Subscription.expiry_date <= today + timedelta(days=settings.expiring_window_days),
            )
            .order_by(Subscription.expiry_date, Subscription.id)
        )
        candidates = list((await session.scalars(stmt)).all())

    due_items: list[tuple[Subscription, ReminderType, int]] = []
    for sub in candidates:
        days_left = compute_days_left(sub.expiry_date, today)
        stage = _determine_reminder_type(days_left, settings)
        if stage is not None:
            due_items.append((sub, stage, days_left))

    summary.checked = len(candidates)

    # First claim unique rows so digest count reflects only genuinely NEW reminders.
    claimed: list[tuple[int, int, Subscription, str, str, list[list[ButtonSpec]]]] = []
    for sub, stage, _days_left in due_items:
        card_html, copy_msg, buttons = build_subscription_card_payload(
            sub=sub,
            plans=plans,
            settings=settings,
            today=today,
            reminder_type=stage,
        )
        for chat_id in sorted(recipient_chat_ids):
            async with session_factory() as session:
                log = NotificationLog(
                    subscription_id=sub.id,
                    target_expiry_date=sub.expiry_date,
                    reminder_type=str(stage),
                    channel="telegram",
                    recipient_chat_id=chat_id,
                    status=NotificationStatus.PENDING,
                    attempts=0,
                    rendered_message=copy_msg,
                )
                session.add(log)
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    summary.skipped_duplicate += 1
                    continue
                claimed.append((log.id, chat_id, sub, copy_msg, card_html, buttons))

    if len(claimed) > settings.digest_threshold:
        unique_subs = len({item[2].id for item in claimed})
        for chat_id in sorted(recipient_chat_ids):
            try:
                await sender.send_notice(
                    chat_id=chat_id,
                    html_text=(
                        f"📋 <b>Renewal Summary</b>\n"
                        f"{unique_subs} subscription(s) need attention today. "
                        f"Sending individual cards below..."
                    ),
                )
            except TelegramSendError as exc:
                logger.warning("Failed sending digest header to %s: %s", chat_id, exc.message)

    for idx, (log_id, chat_id, _sub, _copy_msg, card_html, buttons) in enumerate(claimed):
        if idx > 0 and send_delay_seconds > 0:
            await asyncio.sleep(send_delay_seconds)
        try:
            msg_id = await sender.send_card(
                chat_id=chat_id, html_text=card_html, buttons=buttons
            )
        except TelegramSendError as exc:
            async with session_factory() as session:
                row = await session.get(NotificationLog, log_id)
                if row is not None:
                    row.attempts += 1
                    row.status = NotificationStatus.FAILED
                    row.last_error = exc.message[:1000]
                    if row.attempts < MAX_RETRY_ATTEMPTS:
                        delay = _compute_backoff_seconds(row.attempts, exc.retry_after_seconds)
                        row.next_retry_at = clock.now_utc() + timedelta(seconds=delay)
                    else:
                        row.next_retry_at = None
                    await session.commit()
            summary.failed += 1
            logger.warning("Reminder send failed (log=%s): %s", log_id, exc.message)
        else:
            async with session_factory() as session:
                row = await session.get(NotificationLog, log_id)
                if row is not None:
                    row.attempts += 1
                    row.status = NotificationStatus.SENT
                    row.telegram_message_id = msg_id
                    row.sent_at = clock.now_utc()
                    row.next_retry_at = None
                    row.last_error = None
                    await session.commit()
            summary.sent += 1

    return summary


async def retry_failed_notifications(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    sender: TelegramSender,
    clock: Clock,
    send_delay_seconds: float = 0.08,
) -> int:
    """Retry transient failed notification rows whose next_retry_at has arrived."""
    now = clock.now_utc()
    async with session_factory() as session:
        settings = await load_settings(session)
        today = clock.today(settings.timezone)
        plans = await list_plans(session, tg_buttons_only=True)
        failed_rows = list(
            (
                await session.scalars(
                    select(NotificationLog)
                    .options(
                        selectinload(NotificationLog.subscription).selectinload(
                            Subscription.customer
                        ),
                        selectinload(NotificationLog.subscription).selectinload(
                            Subscription.plan
                        ),
                    )
                    .where(
                        NotificationLog.status == NotificationStatus.FAILED,
                        NotificationLog.attempts < MAX_RETRY_ATTEMPTS,
                        NotificationLog.next_retry_at.is_not(None),
                        NotificationLog.next_retry_at <= now,
                    )
                    .order_by(NotificationLog.id)
                    .limit(50)
                )
            ).all()
        )

    sent_count = 0
    for idx, log in enumerate(failed_rows):
        sub = log.subscription
        # Skip stale retries if the customer already renewed, paused, or cancelled.
        if (
            sub.status != SubscriptionStatus.ACTIVE
            or sub.expiry_date != log.target_expiry_date
            or sub.suppress_reminders
            or sub.customer.is_archived
        ):
            async with session_factory() as session:
                row = await session.get(NotificationLog, log.id)
                if row is not None:
                    row.status = NotificationStatus.SKIPPED
                    row.next_retry_at = None
                    row.last_error = "Skipped: subscription changed before retry."
                    await session.commit()
            continue

        if idx > 0 and send_delay_seconds > 0:
            await asyncio.sleep(send_delay_seconds)

        card_html, copy_msg, buttons = build_subscription_card_payload(
            sub=sub,
            plans=plans,
            settings=settings,
            today=today,
            reminder_type=log.reminder_type,
        )
        try:
            msg_id = await sender.send_card(
                chat_id=log.recipient_chat_id, html_text=card_html, buttons=buttons
            )
        except TelegramSendError as exc:
            async with session_factory() as session:
                row = await session.get(NotificationLog, log.id)
                if row is not None:
                    row.attempts += 1
                    row.last_error = exc.message[:1000]
                    if row.attempts < MAX_RETRY_ATTEMPTS:
                        delay = _compute_backoff_seconds(row.attempts, exc.retry_after_seconds)
                        row.next_retry_at = clock.now_utc() + timedelta(seconds=delay)
                    else:
                        row.next_retry_at = None
                    await session.commit()
        else:
            async with session_factory() as session:
                row = await session.get(NotificationLog, log.id)
                if row is not None:
                    row.attempts += 1
                    row.status = NotificationStatus.SENT
                    row.telegram_message_id = msg_id
                    row.sent_at = clock.now_utc()
                    row.next_retry_at = None
                    row.last_error = None
                    row.rendered_message = copy_msg
                    await session.commit()
            sent_count += 1
    return sent_count


async def send_manual_reminder(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    sender: TelegramSender,
    subscription_id: int,
    recipient_chat_ids: frozenset[int],
    clock: Clock,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> tuple[int, int]:
    """Send a manual renewal card immediately (always permitted by partial unique index)."""
    async with session_factory() as session:
        settings = await load_settings(session)
        today = clock.today(settings.timezone)
        plans = await list_plans(session, tg_buttons_only=True)
        sub = await session.scalar(
            select(Subscription)
            .where(Subscription.id == subscription_id)
            .options(selectinload(Subscription.customer), selectinload(Subscription.plan))
        )
        if sub is None:
            raise ValueError(f"Subscription #{subscription_id} not found.")
        card_html, copy_msg, buttons = build_subscription_card_payload(
            sub=sub,
            plans=plans,
            settings=settings,
            today=today,
            reminder_type=ReminderType.MANUAL,
        )

    sent = 0
    failed = 0
    for chat_id in sorted(recipient_chat_ids):
        try:
            msg_id = await sender.send_card(
                chat_id=chat_id, html_text=card_html, buttons=buttons
            )
            status = NotificationStatus.SENT
            err = None
            sent += 1
        except TelegramSendError as exc:
            msg_id = None
            status = NotificationStatus.FAILED
            err = exc.message[:1000]
            failed += 1

        async with session_factory() as session:
            session.add(
                NotificationLog(
                    subscription_id=sub.id,
                    target_expiry_date=sub.expiry_date,
                    reminder_type=ReminderType.MANUAL,
                    channel="telegram",
                    recipient_chat_id=chat_id,
                    telegram_message_id=msg_id,
                    status=status,
                    attempts=1,
                    last_error=err,
                    rendered_message=copy_msg,
                    sent_at=clock.now_utc() if status == NotificationStatus.SENT else None,
                )
            )
            await record_audit(
                session,
                actor_type=actor_type,
                actor_id=actor_id,
                action="notification.manual_send",
                entity_type="subscription",
                entity_id=sub.id,
                metadata={"chat_id": chat_id, "status": str(status)},
            )
            await session.commit()
    return sent, failed


async def list_notifications(
    session: AsyncSession,
    *,
    status_filter: str | None = None,
    limit: int = 150,
    offset: int = 0,
) -> list[NotificationLog]:
    stmt = (
        select(NotificationLog)
        .options(
            selectinload(NotificationLog.subscription).selectinload(Subscription.customer),
        )
        .order_by(desc(NotificationLog.created_at), desc(NotificationLog.id))
    )
    if status_filter and status_filter != "all":
        stmt = stmt.where(NotificationLog.status == status_filter)
    stmt = stmt.limit(limit).offset(offset)
    rows = await session.scalars(stmt)
    return list(rows.all())
