"""Renewal reversal service (safe Undo for accidental extensions — no revenue tracking)."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.clock import Clock
from app.db.models import Payment, Subscription
from app.domain.enums import ActorType, ExtendBaseMode, PaymentStatus
from app.domain.errors import NotFoundError, ReversalNotAllowedError
from app.services.audit_service import record_audit


async def reverse_payment(
    session: AsyncSession,
    *,
    payment_id: int,
    clock: Clock,
    reason: str = "Undone by admin",
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Payment:
    """Safely undo the latest extension and restore previous_expiry_date."""
    stmt = (
        select(Payment)
        .where(Payment.id == payment_id)
        .options(selectinload(Payment.subscription), selectinload(Payment.customer))
    )
    payment = await session.scalar(stmt)
    if payment is None:
        raise NotFoundError(f"Renewal record #{payment_id} not found.")
    if payment.status == PaymentStatus.REVERSED:
        raise ReversalNotAllowedError("This extension has already been undone.")
    if payment.extend_base_mode == ExtendBaseMode.MANUAL_START:
        raise ReversalNotAllowedError(
            "Initial subscription records cannot be undone via expiry rollback; "
            "edit the subscription directly if needed."
        )

    sub = payment.subscription
    if sub.expiry_date != payment.new_expiry_date:
        raise ReversalNotAllowedError(
            "Cannot undo: subscription expiry has changed since this extension was applied."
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
        action="subscription.undo_extend",
        entity_type="subscription",
        entity_id=sub.id,
        metadata={
            "record_id": payment.id,
            "restored_expiry": payment.previous_expiry_date.isoformat(),
            "undone_expiry": payment.new_expiry_date.isoformat(),
            "reason": payment.reversal_reason,
        },
    )
    await session.flush()
    await session.refresh(sub)
    return payment
