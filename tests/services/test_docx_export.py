"""Service tests for formatted .docx table exports."""

from __future__ import annotations

import io
from datetime import date

from docx import Document
from tests.fakes import FakeClock

from app.services.customer_service import create_customer
from app.services.docx_export_service import (
    export_customers_docx,
    export_full_report_docx,
    export_payments_docx,
    export_subscriptions_docx,
)
from app.services.plan_service import get_plan_by_code
from app.services.subscription_service import create_subscription, extend_subscription


async def test_docx_exports_produce_valid_tables(db_factory, fake_clock: FakeClock) -> None:
    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        cust = await create_customer(
            session,
            full_name="Alone24",
            phone="9675893215",
            telegram_username="@alone24_test",
            notes="Control\x00char safe",
        )
        sub = await create_subscription(
            session,
            customer_id=cust.id,
            service_name="Bank Bot",
            plan_id=plan.id,
            start_date=date(2026, 11, 30),
            expiry_date=date(2026, 12, 30),
            amount_minor=30000,
        )
        await extend_subscription(
            session,
            subscription_id=sub.id,
            expected_version=1,
            clock=fake_clock,
            timezone="Asia/Kolkata",
            plan_id=plan.id,
            amount_minor=30000,
        )
        await session.commit()

        today = fake_clock.today("Asia/Kolkata")
        subs_bytes = await export_subscriptions_docx(session, today=today)
        cust_bytes = await export_customers_docx(session)
        pay_bytes = await export_payments_docx(session)
        full_bytes = await export_full_report_docx(session, today=today)

    subs_doc = Document(io.BytesIO(subs_bytes))
    assert len(subs_doc.tables) == 1
    row_text = " | ".join(cell.text for cell in subs_doc.tables[0].rows[1].cells)
    assert "Alone24" in row_text
    assert "Bank Bot" in row_text
    assert "30 Jan 2027" in row_text
    assert "₹300" in row_text

    cust_doc = Document(io.BytesIO(cust_bytes))
    assert len(cust_doc.tables) == 1
    assert "Controlchar safe" in cust_doc.tables[0].rows[1].cells[7].text

    pay_doc = Document(io.BytesIO(pay_bytes))
    assert len(pay_doc.tables) == 1
    assert "30 Dec 2026 -> 30 Jan 2027" in pay_doc.tables[0].rows[1].cells[7].text

    full_doc = Document(io.BytesIO(full_bytes))
    assert len(full_doc.tables) == 3
