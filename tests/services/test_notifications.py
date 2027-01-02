"""Scheduler/notification tests: 3-day alert, zero duplicates, catch-up, snooze, and retry."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from tests.fakes import FakeClock, FakeTelegramSender

from app.db.models import NotificationLog
from app.domain.enums import NotificationStatus, SubscriptionStatus
from app.scheduler.jobs import ReminderScheduler
from app.services.customer_service import create_customer
from app.services.notification_service import (
    TelegramSendError,
    retry_failed_notifications,
    run_reminder_sweep,
    send_manual_reminder,
)
from app.services.plan_service import get_plan_by_code
from app.services.settings_service import update_settings
from app.services.subscription_service import (
    change_subscription_status,
    create_subscription,
    extend_subscription,
    snooze_subscription,
)


async def test_reminder_lifecycle_catchup_and_no_duplicates(db_factory) -> None:
    sender = FakeTelegramSender()
    admins = frozenset({1001, 2002})
    clock = FakeClock.at_local(2026, 12, 28, 9, 0)  # 4 days before 2027-01-01

    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        c1 = await create_customer(
            session, full_name="Rahul", phone="9876543210", telegram_username="@rahul_ok"
        )
        sub = await create_subscription(
            session,
            customer_id=c1.id,
            service_name="Signal Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2027, 1, 1),
            amount_minor=49900,
        )
        c2 = await create_customer(session, full_name="Outage User")
        sub_outage = await create_subscription(
            session,
            customer_id=c2.id,
            service_name="Copy Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2026, 12, 31),  # 3 days left on Dec 28, skipped below
            amount_minor=99900,
        )
        await session.commit()

        # Pause sub_outage initially so only test of day -4 applies to sub
        await change_subscription_status(
            session, subscription_id=sub_outage.id, new_status=SubscriptionStatus.PAUSED
        )
        await session.commit()

    # Day -4: zero alerts sent
    s1 = await run_reminder_sweep(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=admins,
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert s1.sent == 0 and len(sender.messages) == 0

    # Advance to Day -3 (2026-12-29): 1 alert per admin = 2 messages
    clock.advance(days=1)
    s2 = await run_reminder_sweep(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=admins,
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert s2.sent == 2 and s2.skipped_duplicate == 0
    assert "3 Days Left" in sender.messages[0].html_text
    assert "<pre>" in sender.messages[0].html_text

    # Re-run same day (simulate restart): 0 new sends, 2 duplicate skips!
    s3 = await run_reminder_sweep(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=admins,
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert s3.sent == 0 and s3.skipped_duplicate == 2

    # Resume sub_outage on Dec 29 (2 days left -> catch-up must read "2 Days Left", NOT "3")
    async with db_factory() as session:
        await change_subscription_status(
            session, subscription_id=sub_outage.id, new_status=SubscriptionStatus.ACTIVE
        )
        await session.commit()

    s4 = await run_reminder_sweep(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=admins,
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert s4.sent == 2
    assert "2 Days Left" in sender.messages[-1].html_text

    # Renew `sub` to 2027-02-01 -> fresh cycle triggers fresh reminder on 2027-01-29!
    async with db_factory() as session:
        await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=1,
            clock=clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
        )
        await session.commit()

    clock = FakeClock.at_local(2027, 1, 29, 9, 0)
    s5 = await run_reminder_sweep(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=frozenset({1001}),
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert s5.sent == 1
    assert "01 Feb 2027" in sender.messages[-1].html_text


async def test_snooze_retry_and_manual_send(db_factory) -> None:
    sender = FakeTelegramSender()
    clock = FakeClock.at_local(2026, 12, 29, 9, 0)
    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        c = await create_customer(session, full_name="Kiran")
        sub = await create_subscription(
            session,
            customer_id=c.id,
            service_name="Bot Z",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2027, 1, 1),
        )
        await snooze_subscription(
            session, subscription_id=sub.id, days=1, today=clock.today("Asia/Kolkata")
        )
        await session.commit()

    # Snoozed on Dec 29 -> skipped.
    s1 = await run_reminder_sweep(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=frozenset({1001}),
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert s1.sent == 0

    # Dec 30 -> snooze expired; simulate transient Telegram error -> failed then retried -> sent.
    clock.advance(days=1)
    sender.fail_next_error = TelegramSendError("Network timeout", retry_after_seconds=60)
    s2 = await run_reminder_sweep(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=frozenset({1001}),
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert s2.failed == 1 and s2.sent == 0

    # Advance past 5-minute backoff -> retry succeeds.
    clock.advance(minutes=6)
    retried = await retry_failed_notifications(
        session_factory=db_factory,
        sender=sender,
        clock=clock,
        send_delay_seconds=0.0,
    )
    assert retried == 1

    # Manual reminders allowed multiple times even after automated alert sent.
    ok1, _ = await send_manual_reminder(
        session_factory=db_factory,
        sender=sender,
        subscription_id=sub.id,
        recipient_chat_ids=frozenset({1001}),
        clock=clock,
    )
    ok2, _ = await send_manual_reminder(
        session_factory=db_factory,
        sender=sender,
        subscription_id=sub.id,
        recipient_chat_ids=frozenset({1001}),
        clock=clock,
    )
    assert ok1 == 1 and ok2 == 1

    async with db_factory() as session:
        logs = list((await session.scalars(select(NotificationLog))).all())
        assert len(logs) == 3
        assert sum(1 for row in logs if row.status == NotificationStatus.SENT) == 3


async def test_scheduler_waits_for_configured_reminder_time(db_factory) -> None:
    """Catch-up/hourly sweeps must NOT fire at midnight when reminder time is 13:00 IST."""
    sender = FakeTelegramSender()
    admins = frozenset({1001})
    clock = FakeClock.at_local(2027, 1, 2, 0, 5)  # 00:05 IST (just after midnight)

    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        await update_settings(
            session,
            {
                "timezone": "Asia/Kolkata",
                "reminder_hour": "13",
                "reminder_minute": "0",
            },
        )
        cust = await create_customer(session, full_name="Midnight Test")
        await create_subscription(
            session,
            customer_id=cust.id,
            service_name="Farm Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 5),
            expiry_date=date(2027, 1, 5),  # exactly 3 days left on 2027-01-02
            amount_minor=30000,
        )
        await session.commit()

    scheduler = ReminderScheduler(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=admins,
        clock=clock,
    )

    # 00:05 IST: startup catch-up and hourly sweep MUST skip.
    await scheduler._run_startup_catchup_sweep()
    await scheduler._run_hourly_catchup_sweep()
    assert len(sender.messages) == 0

    # 12:59 IST: still before 13:00 -> MUST skip.
    clock.advance(hours=12, minutes=54)
    await scheduler._run_hourly_catchup_sweep()
    assert len(sender.messages) == 0

    # 13:00 IST: daily sweep fires once.
    clock.advance(minutes=1)
    await scheduler._run_daily_sweep()
    assert len(sender.messages) == 1

    # 14:00 IST: hourly catch-up runs after 13:00, DB dedup ensures zero duplicates.
    clock.advance(hours=1)
    await scheduler._run_hourly_catchup_sweep()
    assert len(sender.messages) == 1


async def test_scheduler_catchup_fires_after_scheduled_time(db_factory) -> None:
    """If the VPS was down at 13:00 IST and restarts at 15:00 IST, catch-up DOES send."""
    sender = FakeTelegramSender()
    admins = frozenset({1001})
    clock = FakeClock.at_local(2027, 1, 2, 15, 0)  # 15:00 IST (after 13:00)

    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        await update_settings(
            session,
            {
                "timezone": "Asia/Kolkata",
                "reminder_hour": "13",
                "reminder_minute": "0",
            },
        )
        cust = await create_customer(session, full_name="Catchup Test")
        await create_subscription(
            session,
            customer_id=cust.id,
            service_name="Farm Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 5),
            expiry_date=date(2027, 1, 5),
            amount_minor=30000,
        )
        await session.commit()

    scheduler = ReminderScheduler(
        session_factory=db_factory,
        sender=sender,
        recipient_chat_ids=admins,
        clock=clock,
    )
    await scheduler._run_startup_catchup_sweep()
    assert len(sender.messages) == 1
