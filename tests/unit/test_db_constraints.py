"""Integration tests verifying SQLite WAL, foreign keys, and partial unique indexes."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.models import Customer, NotificationLog, Plan, Subscription
from app.db.session import create_engine_and_factory


async def test_sqlite_pragmas_and_constraints(tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    engine, factory = create_engine_and_factory(f"sqlite+aiosqlite:///{db_file}")
    try:
        async with engine.begin() as conn:
            from app.db.base import Base

            await conn.run_sync(Base.metadata.create_all)

        async with factory() as session:
            fk = await session.scalar(text("PRAGMA foreign_keys;"))
            jm = await session.scalar(text("PRAGMA journal_mode;"))
            assert fk == 1
            assert str(jm).lower() == "wal"

            customer = Customer(full_name="Rahul", phone="919876543210")
            plan = Plan(code="1m", name="1 Month", duration_months=1, default_amount_minor=49900)
            session.add_all([customer, plan])
            await session.flush()

            sub = Subscription(
                customer_id=customer.id,
                plan_id=plan.id,
                service_name="Signal Bot",
                start_date=date(2026, 12, 1),
                expiry_date=date(2027, 1, 1),
                amount_minor=49900,
            )
            session.add(sub)
            await session.commit()
            sub_id = sub.id
            customer_id = customer.id
            plan_id = plan.id

            # Duplicate automated notification for same recipient+cycle MUST fail.
            session.add(
                NotificationLog(
                    subscription_id=sub_id,
                    target_expiry_date=date(2027, 1, 1),
                    reminder_type="pre_3d",
                    recipient_chat_id=111111,
                    status="pending",
                )
            )
            await session.commit()

            session.add(
                NotificationLog(
                    subscription_id=sub_id,
                    target_expiry_date=date(2027, 1, 1),
                    reminder_type="pre_3d",
                    recipient_chat_id=111111,
                    status="pending",
                )
            )
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            # Same cycle for a DIFFERENT admin recipient MUST succeed.
            session.add(
                NotificationLog(
                    subscription_id=sub_id,
                    target_expiry_date=date(2027, 1, 1),
                    reminder_type="pre_3d",
                    recipient_chat_id=222222,
                    status="pending",
                )
            )
            # Multiple MANUAL reminders for same recipient MUST succeed.
            session.add(
                NotificationLog(
                    subscription_id=sub_id,
                    target_expiry_date=date(2027, 1, 1),
                    reminder_type="manual",
                    recipient_chat_id=111111,
                    status="sent",
                )
            )
            session.add(
                NotificationLog(
                    subscription_id=sub_id,
                    target_expiry_date=date(2027, 1, 1),
                    reminder_type="manual",
                    recipient_chat_id=111111,
                    status="sent",
                )
            )
            await session.commit()

            # Check negative amount rejected by DB CHECK constraint.
            sub_bad = Subscription(
                customer_id=customer_id,
                plan_id=plan_id,
                service_name="Bad",
                start_date=date(2026, 12, 1),
                expiry_date=date(2027, 1, 1),
                amount_minor=-100,
            )
            session.add(sub_bad)
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()
    finally:
        await engine.dispose()
