"""Dynamic subscription plans management routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminUser
from app.domain.enums import ActorType
from app.domain.errors import ConflictError, NotFoundError, ValidationDomainError
from app.domain.money import parse_amount_to_minor
from app.services.plan_service import create_plan, get_plan, list_plans, update_plan
from app.services.settings_service import load_settings
from app.web.deps import get_db, redirect_with_flash, render_page, require_admin, verify_csrf

router = APIRouter(prefix="/plans", tags=["plans"])


@router.get("")
async def plans_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    plans = await list_plans(db, active_only=False)
    return await render_page(
        request,
        "plans/list.html",
        db=db,
        admin=admin,
        active_nav="plans",
        context={"plans": plans},
    )


@router.post("/new")
async def plan_create_submit(
    code: str = Form(""),
    name: str = Form(""),
    duration_months: int = Form(0),
    duration_days: int = Form(0),
    default_amount: str = Form("0"),
    currency: str = Form(""),
    show_in_tg_buttons: str = Form(""),
    sort_order: int = Form(100),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    resolved_currency = currency.strip().upper() or app_settings.default_currency
    try:
        amt = parse_amount_to_minor(default_amount or "0")
        await create_plan(
            db,
            code=code,
            name=name,
            duration_months=duration_months,
            duration_days=duration_days,
            default_amount_minor=amt,
            currency=resolved_currency,
            show_in_tg_buttons=show_in_tg_buttons.lower() in {"on", "true", "1", "yes"},
            sort_order=sort_order,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValueError, ConflictError, ValidationDomainError) as exc:
        await db.rollback()
        return redirect_with_flash("/plans", str(exc), "error")
    return redirect_with_flash("/plans", f"Plan '{name}' created.")


@router.post("/{plan_id}/edit")
async def plan_edit_submit(
    plan_id: int,
    code: str = Form(""),
    name: str = Form(""),
    duration_months: int = Form(0),
    duration_days: int = Form(0),
    default_amount: str = Form("0"),
    currency: str = Form("INR"),
    is_active: str = Form(""),
    show_in_tg_buttons: str = Form(""),
    sort_order: int = Form(100),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        await get_plan(db, plan_id)
        amt = parse_amount_to_minor(default_amount or "0")
        await update_plan(
            db,
            plan_id,
            code=code,
            name=name,
            duration_months=duration_months,
            duration_days=duration_days,
            default_amount_minor=amt,
            currency=currency,
            is_active=is_active.lower() in {"on", "true", "1", "yes"},
            show_in_tg_buttons=show_in_tg_buttons.lower() in {"on", "true", "1", "yes"},
            sort_order=sort_order,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValueError, NotFoundError, ConflictError, ValidationDomainError) as exc:
        await db.rollback()
        return redirect_with_flash("/plans", str(exc), "error")
    return redirect_with_flash("/plans", f"Plan '{name}' updated.")
