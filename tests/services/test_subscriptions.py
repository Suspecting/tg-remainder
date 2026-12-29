"""Service tests: smart renew, month-end, double-tap idempotency, and safe reversals."""

from __future__ import annotations

from datetime import date

import pytest
from tests.fakes import FakeClock

from app.domain.enums import (
    ActorType,
    ExtendBaseMode,
    PaymentSource,
    PaymentStatus,
    SubscriptionStatus,
)
from app.domain.errors import ConflictError, ReversalNotAllowedError, ValidationDomainError
from app.services.customer_service import create_customer
from app.services.payment_service import monthly_revenue_minor, reverse_payment
from app.services.plan_service import get_plan_by_code, update_plan
from app.services.subscription_service import (
    change_subscription_status,
    create_subscription,
    extend_subscription,
    preview_extension,
)


async def _seed_customer_and_1m_plan(session, price_minor: int = 49900):
    plan = await get_plan_by_code(session, "1m")
    assert plan is not None
    await update_plan(
        session,
        plan.id,
        name=plan.name,
        duration_months=1,
        duration_days=0,
        default_amount_minor=price_minor,
    )
    customer = await create_customer(
        session,
        full_name="Rahul Sharma",
        phone="9876543210",
        telegram_username="@rahul_sharma",
    )
    return customer, plan


async def test_active_renewal_preserves_remaining_days(db_factory, fake_clock: FakeClock) -> None:
    async with db_factory() as session:
        customer, plan = await _seed_customer_and_1m_plan(session)
        sub = await create_subscription(
            session,
            customer_id=customer.id,
            service_name="Signal Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2027, 1, 1),  # 3 days left from 2026-12-29
            amount_minor=49900,
        )
        await session.commit()

        # Renewing early on Dec 29 must extend from Jan 1 -> Feb 1 (not Jan 29).
        res = await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=sub.version,
            clock=fake_clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
            source=PaymentSource.TELEGRAM_BOT,
            actor_type=ActorType.TELEGRAM_ADMIN,
            actor_id="tg:1001",
        )
        await session.commit()
        assert res.subscription.expiry_date == date(2027, 2, 1)
        assert res.subscription.version == 2
        assert res.payment.previous_expiry_date == date(2027, 1, 1)
        assert res.payment.extend_base_mode == ExtendBaseMode.CURRENT_EXPIRY
        assert res.already_applied is False


async def test_month_end_and_leap_year_extension(db_factory) -> None:
    clock = FakeClock.at_local(2028, 1, 31, 10, 0)
    async with db_factory() as session:
        customer, plan = await _seed_customer_and_1m_plan(session)
        sub = await create_subscription(
            session,
            customer_id=customer.id,
            service_name="Bot A",
            plan_id=plan.id,
            start_date=date(2028, 1, 31),
        )
        await session.commit()
        assert sub.expiry_date == date(2028, 2, 29)  # leap year

        res = await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=sub.version,
            clock=clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
            preserve_billing_day=True,
        )
        await session.commit()
        assert res.subscription.expiry_date == date(2028, 3, 31)


async def test_expired_subscription_requires_explicit_base_choice(
    db_factory, fake_clock: FakeClock
) -> None:
    async with db_factory() as session:
        customer, plan = await _seed_customer_and_1m_plan(session)
        sub = await create_subscription(
            session,
            customer_id=customer.id,
            service_name="Signal Bot",
            plan_id=plan.id,
            start_date=date(2026, 11, 10),
            expiry_date=date(2026, 12, 10),  # 19 days expired on 2026-12-29
        )
        await session.commit()

        with pytest.raises(ValidationDomainError, match="expired"):
            await extend_subscription(
                session,
                subscription_id=sub.id,
                expected_version=sub.version,
                clock=fake_clock,
                timezone="Asia/Kolkata",
                plan_id=plan.id,
            )

        p_today = await preview_extension(
            session,
            subscription_id=sub.id,
            today=fake_clock.today("Asia/Kolkata"),
            plan_id=plan.id,
            base_mode=ExtendBaseMode.TODAY,
        )
        p_old = await preview_extension(
            session,
            subscription_id=sub.id,
            today=fake_clock.today("Asia/Kolkata"),
            plan_id=plan.id,
            base_mode=ExtendBaseMode.OLD_EXPIRY,
        )
        assert p_today.requires_base_choice is True
        assert p_today.new_expiry_date == date(2027, 1, 29)
        assert p_old.new_expiry_date == date(2027, 1, 10)

        res = await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=sub.version,
            clock=fake_clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
            base_mode=ExtendBaseMode.TODAY,
        )
        await session.commit()
        assert res.subscription.expiry_date == date(2027, 1, 29)


async def test_double_tap_optimistic_lock_and_idempotency(
    db_factory, fake_clock: FakeClock
) -> None:
    async with db_factory() as session:
        customer, plan = await _seed_customer_and_1m_plan(session)
        sub = await create_subscription(
            session,
            customer_id=customer.id,
            service_name="Signal Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2027, 1, 1),
        )
        await session.commit()

        # First tap succeeds.
        res1 = await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=1,
            clock=fake_clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
            idempotency_key="tg_cb_123",
        )
        await session.commit()
        assert res1.subscription.expiry_date == date(2027, 2, 1)

        # Duplicate with same idempotency_key returns existing payment (no second write).
        res_idem = await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=1,
            clock=fake_clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
            idempotency_key="tg_cb_123",
        )
        assert res_idem.already_applied is True
        assert res_idem.payment.id == res1.payment.id

        # Second tap with stale version and different key raises ConflictError.
        with pytest.raises(ConflictError):
            await extend_subscription(
                session,
                subscription_id=sub.id,
                expected_version=1,
                clock=fake_clock,
                timezone="Asia/Kolkata",
                plan_id=plan.id,
                idempotency_key="tg_cb_456",
            )


async def test_payment_reversal_and_revenue_exclusion(
    db_factory, fake_clock: FakeClock
) -> None:
    async with db_factory() as session:
        customer, plan = await _seed_customer_and_1m_plan(session, price_minor=50000)
        sub = await create_subscription(
            session,
            customer_id=customer.id,
            service_name="Bot X",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2027, 1, 1),
        )
        await session.commit()

        r1 = await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=1,
            clock=fake_clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
        )
        r2 = await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=2,
            clock=fake_clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
        )
        await session.commit()
        assert await monthly_revenue_minor(session, year=2026, month=12) == 100000

        # Cannot reverse superseded payment r1.
        with pytest.raises(ReversalNotAllowedError):
            await reverse_payment(session, payment_id=r1.payment.id, clock=fake_clock)

        # Reversing latest payment r2 restores expiry to Feb 1 and reduces revenue.
        rev = await reverse_payment(
            session, payment_id=r2.payment.id, clock=fake_clock, reason="Wrong tap"
        )
        await session.commit()
        assert rev.status == PaymentStatus.REVERSED
        assert await monthly_revenue_minor(session, year=2026, month=12) == 50000

        # Cancelled subscriptions cannot be extended until reactivated.
        await change_subscription_status(
            session,
            subscription_id=sub.id,
            new_status=SubscriptionStatus.CANCELLED,
        )
        await session.commit()
        with pytest.raises(ConflictError, match="cancelled"):
            await extend_subscription(
                session,
                subscription_id=sub.id,
                expected_version=4,
                clock=fake_clock,
                timezone="Asia/Kolkata",
                plan_id=plan.id,
            )
