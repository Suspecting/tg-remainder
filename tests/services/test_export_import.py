"""Service tests for CSV formula neutralization and validated dry-run import."""

from __future__ import annotations

from datetime import date

from tests.fakes import FakeClock

from app.services.customer_service import create_customer
from app.services.export_service import (
    commit_import_rows,
    export_customers_csv,
    parse_import_csv,
    sanitize_csv_cell,
)
from app.services.plan_service import get_plan_by_code
from app.services.subscription_service import create_subscription


def test_sanitize_csv_cell_blocks_formulas() -> None:
    assert sanitize_csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_csv_cell("+12345") == "'+12345"
    assert sanitize_csv_cell("-100") == "'-100"
    assert sanitize_csv_cell("@rahul") == "'@rahul"
    assert sanitize_csv_cell("Rahul") == "Rahul"


async def test_export_and_dry_run_import(db_factory, fake_clock: FakeClock) -> None:
    async with db_factory() as session:
        plan = await get_plan_by_code(session, "3m")
        assert plan is not None
        cust = await create_customer(session, full_name="=EVIL()", telegram_username="@evil_user")
        await create_subscription(
            session,
            customer_id=cust.id,
            service_name="Bot1",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
        )
        await session.commit()

        csv_out = await export_customers_csv(session)
        assert "'=EVIL()" in csv_out
        assert "'@evil_user" in csv_out

        sample_csv = (
            "full_name,phone,whatsapp_number,telegram_username,email,service_name,"
            "plan_code,start_date,expiry_date,amount,notes\n"
            "Amit Verma,9876543210,,@amit_v,,Alert Bot,1m,2026-12-01,,499,Good\n"
            "Bad Row,123,,@bad,,Alert Bot,99m,2026-12-01,,abc,Fail\n"
        )
        preview = await parse_import_csv(session, sample_csv)
        assert len(preview.valid_rows) == 1
        assert len(preview.errors) == 1
        assert preview.errors[0]["row_number"] == 3

        c_new, s_new = await commit_import_rows(session, preview.valid_rows, clock=fake_clock)
        await session.commit()
        assert (c_new, s_new) == (1, 1)
