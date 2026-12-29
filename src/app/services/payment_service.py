"""Payment ledger queries, revenue aggregations, and safe audited reversals."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta
from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.clock import Clock
from app.db.models import Payment, Subscription
from app.domain.enums import ActorType, ExtendBaseMode, PaymentStatus
from app.domain.errors import NotFoundError, ReversalNotAllowedError
from app.services.audit_service import record_audit


def _month_bounds_utc(year: int, month: int, tz_name: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    start_local = datetime(year, month, 1, 0, 0, 0, tzinfo=tz)
    end_local = start_local + relativedelta(months=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


async def list_payments(
    session: AsyncSession,
    *,
    source_filter: str | None = None,
    status_filter: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tz_name: str = "Asia/Kolkata",
    limit: int = 200,
    offset: int = 0,
) -> list[Payment]:
    stmt = (
        select(Payment)
        .options(
            selectinload(Payment.customer),
            selectinload(Payment.subscription),
            selectinload(Payment.plan),
        )
        .order_by(desc(Payment.paid_at), desc(Payment.id))
    )
    if source_filter and source_filter != "all":
        stmt = stmt.where(Payment.source == source_filter)
    if status_filter and status_filter != "all":
        stmt = stmt.where(Payment.status == status_filter)
    tz = ZoneInfo(tz_name)
    if date_from is not None:
        start_utc = datetime(date_from.year, date_from.month, date_from.day, tzinfo=tz).astimezone(
            UTC
        )
        stmt = stmt.where(Payment.paid_at >= start_utc)
    if date_to is not None:
        end_local = datetime(date_to.year, date_to.month, date_to.day, tzinfo=tz) + relativedelta(
            days=1
        )
        stmt = stmt.where(Payment.paid_at < end_local.astimezone(UTC))
    stmt = stmt.limit(limit).offset(offset)
    rows = await session.scalars(stmt)
    return list(rows.all())


async def monthly_revenue_minor(
    session: AsyncSession,
    *,
    year: int,
    month: int,
    tz_name: str = "Asia/Kolkata",
) -> int:
    """Sum completed (non-reversed) payments within the calendar month in tz_name."""
    start_utc, end_utc = _month_bounds_utc(year, month, tz_name)
    total = await session.scalar(
        select(func.coalesce(func.sum(Payment.amount_minor), 0)).where(
            Payment.status == PaymentStatus.COMPLETED,
            Payment.paid_at >= start_utc,
            Payment.paid_at < end_utc,
        )
    )
    return int(total or 0)


async def revenue_last_n_months(
    session: AsyncSession,
    *,
    today: date,
    months: int = 6,
    tz_name: str = "Asia/Kolkata",
) -> list[dict[str, object]]:
    anchor = date(today.year, today.month, 1)
    series: list[dict[str, object]] = []
    for offset in range(months - 1, -1, -1):
        month_date = anchor - relativedelta(months=offset)
        amount_minor = await monthly_revenue_minor(
            session, year=month_date.year, month=month_date.month, tz_name=tz_name
        )
        series.append(
            {
                "label": month_date.strftime("%b %y"),
                "year": month_date.year,
                "month": month_date.month,
                "amount_minor": amount_minor,
            }
        )
    return series


async def reverse_payment(
    session: AsyncSession,
    *,
    payment_id: int,
    clock: Clock,
    reason: str = "Reversed by admin",
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Payment:
    """Safely reverse a completed extension and restore previous_expiry_date."""
    stmt = (
        select(Payment)
        .where(Payment.id == payment_id)
        .options(selectinload(Payment.subscription), selectinload(Payment.customer))
    )
    payment = await session.scalar(stmt)
    if payment is None:
        raise NotFoundError(f"Payment #{payment_id} not found.")
    if payment.status == PaymentStatus.REVERSED:
        raise ReversalNotAllowedError("This payment has already been reversed.")
    if payment.extend_base_mode == ExtendBaseMode.MANUAL_START:
        raise ReversalNotAllowedError(
            "Initial subscription payments cannot be undone via expiry rollback; "
            "edit the subscription directly if needed."
        )

    sub = payment.subscription
    if sub.expiry_date != payment.new_expiry_date:
        raise ReversalNotAllowedError(
            "Cannot reverse: subscription expiry has changed since this payment was recorded."
        )

    expected_version = sub.version
    restored_start = min(sub.start_date, payment.previous_expiry_date)
    res = await session.execute(
        update(Subscription)
        .where(Subscription.id == sub.id, Subscription.version == expected_version)
        .values(
            expiry_date=payment.previous_expiry_date,
            start_date=restored_start,
            version=expected_version + 1,
            updated_at=clock.now_utc(),
        )
    )
    if res.rowcount != 1:
        raise ReversalNotAllowedError("Subscription was modified concurrently. Please refresh.")

    payment.status = PaymentStatus.REVERSED
    payment.reversed_at = clock.now_utc()
    payment.reversed_by = actor_id
    payment.reversal_reason = reason.strip()[:255] if reason and reason.strip() else None

    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="payment.reverse",
        entity_type="payment",
        entity_id=payment.id,
        metadata={
            "subscription_id": sub.id,
            "restored_expiry": payment.previous_expiry_date.isoformat(),
            "undone_expiry": payment.new_expiry_date.isoformat(),
            "amount_minor": payment.amount_minor,
            "reason": payment.reversal_reason,
        },
    )
    await session.flush()
    await session.refresh(sub)
    return payment
