"""Overview dashboard route."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db.models import AdminUser
from app.domain.dates import compute_days_left
from app.domain.phone import format_phone_display
from app.services.dashboard_service import get_dashboard_context
from app.services.export_service import subscription_export_sheet_row
from app.services.plan_service import list_plans
from app.services.settings_service import load_settings
from app.services.template_service import build_template_context, render_copyable_message
from app.web.deps import get_clock_dep, get_db, render_page, require_admin

router = APIRouter(tags=["dashboard"])


@router.get("/")
async def dashboard_home(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    dash = await get_dashboard_context(
        db,
        today=today,
        tz_name=app_settings.timezone,
        expiring_window_days=app_settings.expiring_window_days,
        currency=app_settings.default_currency,
    )
    plans = await list_plans(db, active_only=True)

    # Pre-render copyable reminder messages for urgent cards for 1-click browser copy.
    copy_messages: dict[int, str] = {}
    for sub in dash["urgent_subs"]:
        ctx = build_template_context(
            customer_name=sub.customer.full_name,
            service_name=sub.bot_tag or sub.service_name,
            plan_name=sub.plan.name if sub.plan else "Custom Plan",
            amount_minor=sub.amount_minor,
            currency=sub.currency,
            expiry_date=sub.expiry_date,
            days_left=compute_days_left(sub.expiry_date, today),
            payment_info=app_settings.payment_info,
            phone_display=format_phone_display(sub.customer.whatsapp_number or sub.customer.phone),
            telegram_username=sub.customer.telegram_username,
        )
        copy_messages[sub.id] = render_copyable_message(app_settings.reminder_template, ctx)

    dash["copy_messages"] = copy_messages
    dash["plans"] = plans

    # Pre-format spreadsheet-aligned rows for each collapsible plan section.
    for group in dash["plan_groups"]:
        formatted_rows = []
        for idx, sub in enumerate(group["subs"], start=1):
            row = subscription_export_sheet_row(
                sub,
                row_no=idx,
                today=today,
                expiring_window_days=app_settings.expiring_window_days,
            )
            row["sub"] = sub
            formatted_rows.append(row)
        group["rows"] = formatted_rows

    return await render_page(
        request,
        "dashboard/index.html",
        db=db,
        admin=admin,
        active_nav="dashboard",
        context=dash,
    )
