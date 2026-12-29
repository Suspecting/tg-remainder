"""Settings & live reminder message template editor routes."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.config import Settings
from app.db.models import AdminUser
from app.defaults import DEFAULT_TEMPLATE_ENGLISH, DEFAULT_TEMPLATE_HINGLISH
from app.domain.enums import ActorType
from app.domain.errors import ValidationDomainError
from app.services.auth_service import update_admin_credentials
from app.services.settings_service import load_settings, update_settings
from app.services.template_service import (
    ALLOWED_PLACEHOLDERS,
    build_template_context,
    render_copyable_message,
)
from app.web.deps import (
    get_clock_dep,
    get_db,
    get_settings_dep,
    redirect_with_flash,
    render_page,
    require_admin,
    verify_csrf,
)

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("")
async def settings_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    return await render_page(
        request,
        "settings/index.html",
        db=db,
        admin=admin,
        active_nav="settings",
        context={
            "placeholders": sorted(f"{{{p}}}" for p in ALLOWED_PLACEHOLDERS),
            "preset_hinglish": DEFAULT_TEMPLATE_HINGLISH,
            "preset_english": DEFAULT_TEMPLATE_ENGLISH,
        },
    )


@router.post("")
async def settings_save(
    request: Request,
    timezone: str = Form("Asia/Kolkata"),
    reminder_hour: str = Form("9"),
    reminder_minute: str = Form("0"),
    expiring_window_days: str = Form("3"),
    remind_3d_enabled: str = Form(""),
    remind_1d_enabled: str = Form(""),
    remind_0d_enabled: str = Form(""),
    remind_overdue_enabled: str = Form(""),
    default_currency: str = Form("INR"),
    default_country_code: str = Form("91"),
    payment_info: str = Form(""),
    reminder_template: str = Form(""),
    digest_threshold: str = Form("10"),
    preserve_billing_day: str = Form(""),
    backup_retention_days: str = Form("30"),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    updates = {
        "timezone": timezone,
        "reminder_hour": reminder_hour,
        "reminder_minute": reminder_minute,
        "expiring_window_days": expiring_window_days,
        "remind_3d_enabled": "true" if remind_3d_enabled else "false",
        "remind_1d_enabled": "true" if remind_1d_enabled else "false",
        "remind_0d_enabled": "true" if remind_0d_enabled else "false",
        "remind_overdue_enabled": "true" if remind_overdue_enabled else "false",
        "default_currency": default_currency,
        "default_country_code": default_country_code,
        "payment_info": payment_info,
        "reminder_template": reminder_template,
        "digest_threshold": digest_threshold,
        "preserve_billing_day": "true" if preserve_billing_day else "false",
        "backup_retention_days": backup_retention_days,
    }
    try:
        await update_settings(
            db, updates, actor_type=ActorType.WEB_ADMIN, actor_id=admin.username
        )
        await db.commit()
    except ValidationDomainError as exc:
        await db.rollback()
        return redirect_with_flash("/settings", exc.message, "error")

    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is not None:
        await scheduler.reschedule()

    return redirect_with_flash("/settings", "Settings saved and scheduler updated.")


@router.post("/template-preview")
async def settings_template_preview(
    reminder_template: str = Form(""),
    payment_info: str = Form(""),
    db: AsyncSession = Depends(get_db),
    _admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    ctx = build_template_context(
        customer_name="Rahul Sharma",
        service_name="Trading Signal Bot",
        plan_name="1 Month",
        amount_minor=49900,
        currency=app_settings.default_currency,
        expiry_date=today + timedelta(days=3),
        days_left=3,
        payment_info=payment_info or app_settings.payment_info,
        phone_display="+91 98765 43210",
        telegram_username="rahulsharma",
    )
    try:
        rendered = render_copyable_message(reminder_template, ctx)
    except ValidationDomainError as exc:
        return JSONResponse({"ok": False, "error": exc.message}, status_code=400)
    return JSONResponse({"ok": True, "rendered": rendered})


@router.post("/account")
async def settings_update_account(
    request: Request,
    current_password: str = Form(""),
    new_username: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    _csrf: None = Depends(verify_csrf),
):
    raw_token = request.cookies.get(settings.cookie_name)
    try:
        user_changed, pw_changed = await update_admin_credentials(
            db,
            admin_user=admin,
            current_password=current_password,
            new_username=new_username,
            new_password=new_password,
            confirm_password=confirm_password,
            current_raw_token=raw_token,
        )
        await db.commit()
    except ValidationDomainError as exc:
        await db.rollback()
        return redirect_with_flash("/settings", exc.message, "error")

    if user_changed and pw_changed:
        msg = f"Login updated: username is now '{admin.username}' and password was changed."
    elif user_changed:
        msg = f"Username updated to '{admin.username}'."
    else:
        msg = "Password updated. Other sessions have been signed out."
    return redirect_with_flash("/settings", msg)
