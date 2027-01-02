"""Subscription lifecycle, optimistic-locked extension, snooze, pause, and query service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import asc, desc, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.clock import Clock
from app.db.models import Customer, Payment, Plan, Subscription
from app.domain.dates import add_subscription_duration, compute_days_left, derive_display_state
from app.domain.enums import (
    ActorType,
    DerivedState,
    ExtendBaseMode,
    PaymentMethod,
    PaymentSource,
    PaymentStatus,
    SubscriptionStatus,
)
from app.domain.errors import ConflictError, NotFoundError, ValidationDomainError
from app.services.audit_service import record_audit


@dataclass(frozen=True, slots=True)
class ExtensionPreview:
    subscription_id: int
    current_expiry_date: date
    today: date
    is_expired: bool
    requires_base_choice: bool
    base_date: date
    base_mode: ExtendBaseMode
    new_expiry_date: date
    extension_months: int
    extension_days: int
    plan_id: int | None
    plan_name: str
    applied_amount_minor: int
    currency: str


@dataclass(frozen=True, slots=True)
class ExtendResult:
    subscription: Subscription
    payment: Payment
    already_applied: bool = False


async def get_subscription_detail(session: AsyncSession, subscription_id: int) -> Subscription:
    stmt = (
        select(Subscription)
        .where(Subscription.id == subscription_id)
        .options(
            selectinload(Subscription.customer),
            selectinload(Subscription.plan),
            selectinload(Subscription.payments),
            selectinload(Subscription.notifications),
        )
    )
    sub = await session.scalar(stmt)
    if sub is None:
        raise NotFoundError(f"Subscription #{subscription_id} not found.")
    return sub


async def list_subscriptions(
    session: AsyncSession,
    *,
    today: date,
    state_filter: str = "all",
    query: str | None = None,
    expiring_window_days: int = 3,
    limit: int = 200,
    offset: int = 0,
) -> list[Subscription]:
    stmt = (
        select(Subscription)
        .join(Customer, Customer.id == Subscription.customer_id)
        .options(selectinload(Subscription.customer), selectinload(Subscription.plan))
        .order_by(asc(Subscription.expiry_date), asc(Subscription.id))
    )

    fltr = (state_filter or "all").lower()
    if fltr == "expiring":
        stmt = stmt.where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expiry_date > today,
            Subscription.expiry_date <= today + timedelta(days=expiring_window_days),
        )
    elif fltr == "expiring_incl_today":
        stmt = stmt.where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expiry_date >= today,
            Subscription.expiry_date <= today + timedelta(days=expiring_window_days),
        )
    elif fltr == "due_today":
        stmt = stmt.where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expiry_date == today,
        )
    elif fltr == "expired":
        stmt = stmt.where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expiry_date < today,
        )
    elif fltr == "active":
        stmt = stmt.where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expiry_date >= today,
        )
    elif fltr == "paused":
        stmt = stmt.where(Subscription.status == SubscriptionStatus.PAUSED)
    elif fltr == "cancelled":
        stmt = stmt.where(Subscription.status == SubscriptionStatus.CANCELLED)
    elif fltr == "urgent":
        stmt = stmt.where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expiry_date <= today + timedelta(days=expiring_window_days),
        )
    elif fltr == "all":
        pass
    elif fltr.isdigit():
        days = max(1, min(365, int(fltr)))
        stmt = stmt.where(
            Subscription.status == SubscriptionStatus.ACTIVE,
            Subscription.expiry_date >= today,
            Subscription.expiry_date <= today + timedelta(days=days),
        )

    if query and query.strip():
        q = query.strip()
        like = f"%{q}%"
        conditions = [
            Customer.full_name.ilike(like),
            Customer.phone.ilike(like),
            Customer.whatsapp_number.ilike(like),
            Customer.telegram_username.ilike(f"%{q.lstrip('@')}%"),
            Subscription.service_name.ilike(like),
            Subscription.bot_tag.ilike(like),
            Subscription.main_heading.ilike(like),
            Subscription.account_name.ilike(like),
        ]
        if q.lstrip("#").isdigit():
            conditions.append(Subscription.id == int(q.lstrip("#")))
            conditions.append(Customer.id == int(q.lstrip("#")))
        stmt = stmt.where(or_(*conditions))

    stmt = stmt.limit(limit).offset(offset)
    rows = await session.scalars(stmt)
    return list(rows.all())


async def create_subscription(
    session: AsyncSession,
    *,
    customer_id: int,
    service_name: str,
    plan_id: int | None,
    start_date: date,
    expiry_date: date | None = None,
    amount_minor: int | None = None,
    price_usd_minor: int | None = None,
    currency: str | None = None,
    contact_app: str | None = None,
    bot_tag: str | None = None,
    account_name: str | None = None,
    main_heading: str | None = None,
    preserve_billing_day: bool = False,
    suppress_reminders: bool = False,
    notes: str | None = None,
    record_initial_payment: bool = False,
    payment_method: str = PaymentMethod.UPI,
    source: PaymentSource = PaymentSource.WEB_PANEL,
    clock: Clock | None = None,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Subscription:
    customer = await session.get(Customer, customer_id)
    if customer is None:
        raise NotFoundError(f"Customer #{customer_id} not found.")

    clean_service = service_name.strip()
    if not clean_service:
        raise ValidationDomainError("Service / Bot name is required.")

    plan: Plan | None = None
    if plan_id is not None:
        plan = await session.get(Plan, plan_id)
        if plan is None:
            raise NotFoundError(f"Plan #{plan_id} not found.")

    if expiry_date is None:
        if plan is None:
            raise ValidationDomainError("Select a plan or provide an explicit expiry date.")
        computed_expiry = add_subscription_duration(
            start_date,
            months=plan.duration_months,
            days=plan.duration_days,
            preserve_anchor_day=preserve_billing_day,
            anchor_day=start_date.day,
        )
    else:
        computed_expiry = expiry_date

    if computed_expiry < start_date:
        raise ValidationDomainError("Expiry date cannot be earlier than start date.")

    resolved_amount = (
        amount_minor
        if amount_minor is not None
        else (plan.default_amount_minor if plan is not None else 0)
    )
    if resolved_amount < 0:
        raise ValidationDomainError("Subscription amount cannot be negative.")
    if price_usd_minor is not None and price_usd_minor < 0:
        raise ValidationDomainError("USD price cannot be negative.")
    resolved_currency = (currency or (plan.currency if plan else "INR")).strip().upper()

    sub = Subscription(
        customer_id=customer_id,
        plan_id=plan.id if plan else None,
        service_name=clean_service,
        status=SubscriptionStatus.ACTIVE,
        start_date=start_date,
        expiry_date=computed_expiry,
        amount_minor=resolved_amount,
        price_usd_minor=price_usd_minor,
        currency=resolved_currency,
        contact_app=contact_app.strip()[:40] if contact_app and contact_app.strip() else None,
        bot_tag=bot_tag.strip()[:120] if bot_tag and bot_tag.strip() else None,
        account_name=account_name.strip()[:120] if account_name and account_name.strip() else None,
        main_heading=main_heading.strip()[:120] if main_heading and main_heading.strip() else None,
        billing_anchor_day=start_date.day,
        version=1,
        suppress_reminders=suppress_reminders,
        notes=notes.strip() if notes and notes.strip() else None,
    )
    session.add(sub)
    await session.flush()

    if record_initial_payment:
        session.add(
            Payment(
                subscription_id=sub.id,
                customer_id=customer_id,
                plan_id=plan.id if plan else None,
                amount_minor=resolved_amount,
                currency=resolved_currency,
                payment_method=payment_method,
                reference_note="Initial subscription payment",
                source=str(source),
                previous_expiry_date=start_date,
                new_expiry_date=computed_expiry,
                extension_months=plan.duration_months if plan else 0,
                extension_days=plan.duration_days if plan else 0,
                extend_base_mode=ExtendBaseMode.MANUAL_START,
                status=PaymentStatus.COMPLETED,
                recorded_by_admin=actor_id,
                paid_at=clock.now_utc() if clock else sub.created_at,
            )
        )

    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="subscription.create",
        entity_type="subscription",
        entity_id=sub.id,
        metadata={
            "customer_id": customer_id,
            "service_name": clean_service,
            "expiry_date": computed_expiry.isoformat(),
            "amount_minor": resolved_amount,
        },
    )
    await session.flush()
    return await get_subscription_detail(session, sub.id)


async def update_subscription(
    session: AsyncSession,
    subscription_id: int,
    *,
    service_name: str,
    plan_id: int | None,
    start_date: date,
    expiry_date: date,
    amount_minor: int,
    price_usd_minor: int | None = None,
    currency: str,
    contact_app: str | None = None,
    bot_tag: str | None = None,
    account_name: str | None = None,
    main_heading: str | None = None,
    suppress_reminders: bool,
    notes: str | None,
    expected_version: int | None = None,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Subscription:
    sub = await session.get(Subscription, subscription_id)
    if sub is None:
        raise NotFoundError(f"Subscription #{subscription_id} not found.")
    if expected_version is not None and sub.version != expected_version:
        raise ConflictError("Subscription was updated elsewhere. Refresh and try again.")
    if not service_name.strip():
        raise ValidationDomainError("Service / Bot name is required.")
    if expiry_date < start_date:
        raise ValidationDomainError("Expiry date cannot be earlier than start date.")
    if amount_minor < 0:
        raise ValidationDomainError("Amount cannot be negative.")
    if price_usd_minor is not None and price_usd_minor < 0:
        raise ValidationDomainError("USD price cannot be negative.")
    if plan_id is not None and await session.get(Plan, plan_id) is None:
        raise NotFoundError(f"Plan #{plan_id} not found.")

    old_expiry = sub.expiry_date
    sub.service_name = service_name.strip()
    sub.plan_id = plan_id
    sub.start_date = start_date
    sub.expiry_date = expiry_date
    sub.amount_minor = amount_minor
    sub.price_usd_minor = price_usd_minor
    sub.currency = currency.strip().upper() or "INR"
    sub.contact_app = contact_app.strip()[:40] if contact_app and contact_app.strip() else None
    sub.bot_tag = bot_tag.strip()[:120] if bot_tag and bot_tag.strip() else None
    sub.account_name = (
        account_name.strip()[:120] if account_name and account_name.strip() else None
    )
    sub.main_heading = (
        main_heading.strip()[:120] if main_heading and main_heading.strip() else None
    )
    sub.suppress_reminders = suppress_reminders
    sub.notes = notes.strip() if notes and notes.strip() else None
    sub.version += 1

    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="subscription.update",
        entity_type="subscription",
        entity_id=sub.id,
        metadata={
            "old_expiry": old_expiry.isoformat(),
            "new_expiry": expiry_date.isoformat(),
            "amount_minor": amount_minor,
        },
    )
    await session.flush()
    return await get_subscription_detail(session, sub.id)


def _resolve_amount(
    sub: Subscription,
    plan: Plan | None,
    explicit_amount_minor: int | None,
) -> int:
    if explicit_amount_minor is not None:
        if explicit_amount_minor < 0:
            raise ValidationDomainError("Payment amount cannot be negative.")
        return explicit_amount_minor
    if plan is not None:
        if sub.plan_id == plan.id and sub.amount_minor > 0:
            return sub.amount_minor
        if plan.default_amount_minor > 0:
            return plan.default_amount_minor
    return sub.amount_minor


async def preview_extension(
    session: AsyncSession,
    *,
    subscription_id: int,
    today: date,
    plan_id: int | None = None,
    custom_months: int = 0,
    custom_days: int = 0,
    amount_minor: int | None = None,
    base_mode: ExtendBaseMode | str | None = None,
    preserve_billing_day: bool = False,
) -> ExtensionPreview:
    """Compute exact extension preview without mutating database state."""
    sub = await get_subscription_detail(session, subscription_id)
    plan: Plan | None = None
    if plan_id is not None:
        plan = await session.get(Plan, plan_id)
        if plan is None:
            raise NotFoundError(f"Plan #{plan_id} not found.")
        ext_months = plan.duration_months
        ext_days = plan.duration_days
        plan_name = plan.name
    else:
        ext_months = custom_months
        ext_days = custom_days
        if ext_months <= 0 and ext_days <= 0:
            raise ValidationDomainError("Choose a plan or enter positive months/days.")
        parts = []
        if ext_months:
            parts.append(f"{ext_months} mo")
        if ext_days:
            parts.append(f"{ext_days} d")
        plan_name = f"Custom ({' + '.join(parts)})"

    is_expired = sub.expiry_date < today
    if not is_expired:
        resolved_mode = ExtendBaseMode.CURRENT_EXPIRY
        base_date = sub.expiry_date
        requires_choice = False
    else:
        requires_choice = True
        mode_str = str(base_mode) if base_mode is not None else ExtendBaseMode.TODAY
        if mode_str == ExtendBaseMode.OLD_EXPIRY:
            resolved_mode = ExtendBaseMode.OLD_EXPIRY
            base_date = sub.expiry_date
        else:
            resolved_mode = ExtendBaseMode.TODAY
            base_date = today

    anchor = sub.billing_anchor_day or sub.start_date.day
    if resolved_mode == ExtendBaseMode.TODAY:
        anchor = today.day

    new_expiry = add_subscription_duration(
        base_date,
        months=ext_months,
        days=ext_days,
        preserve_anchor_day=preserve_billing_day,
        anchor_day=anchor,
    )
    applied_amount = _resolve_amount(sub, plan, amount_minor)
    return ExtensionPreview(
        subscription_id=sub.id,
        current_expiry_date=sub.expiry_date,
        today=today,
        is_expired=is_expired,
        requires_base_choice=requires_choice,
        base_date=base_date,
        base_mode=resolved_mode,
        new_expiry_date=new_expiry,
        extension_months=ext_months,
        extension_days=ext_days,
        plan_id=plan.id if plan else None,
        plan_name=plan_name,
        applied_amount_minor=applied_amount,
        currency=sub.currency,
    )


async def extend_subscription(
    session: AsyncSession,
    *,
    subscription_id: int,
    expected_version: int,
    clock: Clock,
    timezone: str,
    plan_id: int | None = None,
    custom_months: int = 0,
    custom_days: int = 0,
    amount_minor: int | None = None,
    base_mode: ExtendBaseMode | str | None = None,
    preserve_billing_day: bool = False,
    payment_method: str = PaymentMethod.UPI,
    reference_note: str | None = None,
    source: PaymentSource = PaymentSource.WEB_PANEL,
    idempotency_key: str | None = None,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> ExtendResult:
    """Atomically extend a subscription with optimistic locking and payment ledger write."""
    if idempotency_key:
        existing_pay = await session.scalar(
            select(Payment).where(Payment.idempotency_key == idempotency_key)
        )
        if existing_pay is not None:
            existing_sub = await get_subscription_detail(session, existing_pay.subscription_id)
            return ExtendResult(
                subscription=existing_sub,
                payment=existing_pay,
                already_applied=True,
            )

    sub = await session.get(Subscription, subscription_id)
    if sub is None:
        raise NotFoundError(f"Subscription #{subscription_id} not found.")
    if sub.status == SubscriptionStatus.CANCELLED:
        raise ConflictError("Cannot extend a cancelled subscription. Reactivate it first.")
    if sub.version != expected_version:
        raise ConflictError("Subscription was already updated. Refresh and try again.")

    today = clock.today(timezone)
    if sub.expiry_date < today and base_mode not in {
        ExtendBaseMode.TODAY,
        ExtendBaseMode.OLD_EXPIRY,
        "today",
        "old_expiry",
    }:
        raise ValidationDomainError(
            "Subscription is expired — choose base date ('today' or 'old_expiry')."
        )

    preview = await preview_extension(
        session,
        subscription_id=subscription_id,
        today=today,
        plan_id=plan_id,
        custom_months=custom_months,
        custom_days=custom_days,
        amount_minor=amount_minor,
        base_mode=base_mode,
        preserve_billing_day=preserve_billing_day,
    )

    new_plan_id = preview.plan_id if preview.plan_id is not None else sub.plan_id
    new_anchor = (
        today.day
        if preview.base_mode == ExtendBaseMode.TODAY
        else (sub.billing_anchor_day or sub.start_date.day)
    )
    previous_expiry = sub.expiry_date

    # Conditional atomic UPDATE prevents concurrent double-extensions.
    update_values: dict[str, object] = {
        "expiry_date": preview.new_expiry_date,
        "plan_id": new_plan_id,
        "status": SubscriptionStatus.ACTIVE,
        "snoozed_until": None,
        "billing_anchor_day": new_anchor,
        "version": expected_version + 1,
        "updated_at": clock.now_utc(),
    }
    if amount_minor is not None or preview.plan_id is not None:
        update_values["amount_minor"] = preview.applied_amount_minor

    res = await session.execute(
        update(Subscription)
        .where(Subscription.id == sub.id, Subscription.version == expected_version)
        .values(**update_values)
    )
    if res.rowcount != 1:
        raise ConflictError("Subscription was updated concurrently. Please refresh.")

    payment = Payment(
        subscription_id=sub.id,
        customer_id=sub.customer_id,
        plan_id=preview.plan_id,
        amount_minor=preview.applied_amount_minor,
        currency=sub.currency,
        payment_method=str(payment_method),
        reference_note=(
            reference_note.strip() if reference_note and reference_note.strip() else None
        ),
        source=str(source),
        previous_expiry_date=previous_expiry,
        new_expiry_date=preview.new_expiry_date,
        extension_months=preview.extension_months,
        extension_days=preview.extension_days,
        extend_base_mode=str(preview.base_mode),
        status=PaymentStatus.COMPLETED,
        idempotency_key=idempotency_key,
        recorded_by_admin=actor_id,
        paid_at=clock.now_utc(),
    )
    session.add(payment)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        if idempotency_key:
            existing_pay = await session.scalar(
                select(Payment).where(Payment.idempotency_key == idempotency_key)
            )
            if existing_pay is not None:
                existing_sub = await get_subscription_detail(session, existing_pay.subscription_id)
                return ExtendResult(
                    subscription=existing_sub,
                    payment=existing_pay,
                    already_applied=True,
                )
        raise ConflictError("Duplicate extension detected.") from exc

    sub_id = sub.id
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="subscription.extend",
        entity_type="subscription",
        entity_id=sub_id,
        metadata={
            "payment_id": payment.id,
            "previous_expiry": previous_expiry.isoformat(),
            "new_expiry": preview.new_expiry_date.isoformat(),
            "amount_minor": preview.applied_amount_minor,
            "base_mode": str(preview.base_mode),
            "source": str(source),
        },
    )
    await session.flush()
    await session.refresh(sub)
    refreshed = await get_subscription_detail(session, sub_id)
    return ExtendResult(subscription=refreshed, payment=payment, already_applied=False)


async def snooze_subscription(
    session: AsyncSession,
    *,
    subscription_id: int,
    days: int,
    today: date,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Subscription:
    if not (1 <= days <= 30):
        raise ValidationDomainError("Snooze days must be between 1 and 30.")
    sub = await session.get(Subscription, subscription_id)
    if sub is None:
        raise NotFoundError(f"Subscription #{subscription_id} not found.")
    until = today + timedelta(days=days)
    sub.snoozed_until = until
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="subscription.snooze",
        entity_type="subscription",
        entity_id=sub.id,
        metadata={"days": days, "snoozed_until": until.isoformat()},
    )
    await session.flush()
    return await get_subscription_detail(session, sub.id)


async def change_subscription_status(
    session: AsyncSession,
    *,
    subscription_id: int,
    new_status: SubscriptionStatus,
    expected_version: int | None = None,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Subscription:
    sub = await session.get(Subscription, subscription_id)
    if sub is None:
        raise NotFoundError(f"Subscription #{subscription_id} not found.")
    if expected_version is not None and sub.version != expected_version:
        raise ConflictError("Subscription was updated elsewhere. Refresh and try again.")
    old_status = sub.status
    sub.status = str(new_status)
    if new_status == SubscriptionStatus.ACTIVE:
        sub.snoozed_until = None
    sub.version += 1
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action=f"subscription.status_{new_status}",
        entity_type="subscription",
        entity_id=sub.id,
        metadata={"old_status": old_status, "new_status": str(new_status)},
    )
    await session.flush()
    return await get_subscription_detail(session, sub.id)


async def get_latest_reversible_payment(
    session: AsyncSession, subscription_id: int
) -> Payment | None:
    sub = await session.get(Subscription, subscription_id)
    if sub is None:
        return None
    stmt = (
        select(Payment)
        .where(
            Payment.subscription_id == subscription_id,
            Payment.status == PaymentStatus.COMPLETED,
            Payment.extend_base_mode != ExtendBaseMode.MANUAL_START,
        )
        .order_by(desc(Payment.id))
        .limit(1)
    )
    payment = await session.scalar(stmt)
    if payment and payment.new_expiry_date == sub.expiry_date:
        return payment
    return None


async def list_distinct_headings(session: AsyncSession) -> list[str]:
    """Return sorted distinct non-empty main_heading values for form suggestions."""
    rows = await session.scalars(
        select(Subscription.main_heading)
        .where(Subscription.main_heading.is_not(None))
        .distinct()
        .order_by(asc(Subscription.main_heading))
    )
    return [val.strip() for val in rows.all() if val and val.strip()]


def describe_subscription_state(
    sub: Subscription, today: date, expiring_window_days: int = 3
) -> tuple[DerivedState, int]:
    return (
        derive_display_state(
            sub.status, sub.expiry_date, today, expiring_window_days=expiring_window_days
        ),
        compute_days_left(sub.expiry_date, today),
    )
