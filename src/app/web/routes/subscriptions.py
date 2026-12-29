"""Subscriptions list, detail, live extend preview, atomic extend, snooze, status, reminder."""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.config import Settings
from app.db.models import AdminUser
from app.domain.dates import compute_days_left, format_date_display, parse_iso_date
from app.domain.enums import (
    ActorType,
    ExtendBaseMode,
    PaymentMethod,
    PaymentSource,
    SubscriptionStatus,
)
from app.domain.errors import ConflictError, NotFoundError, ValidationDomainError
from app.domain.money import format_minor_amount, parse_amount_to_minor
from app.domain.phone import format_phone_display
from app.services.customer_service import (
    find_customer_by_name,
    find_or_create_customer,
    get_customer,
    list_customers,
)
from app.services.notification_service import send_manual_reminder
from app.services.plan_service import list_plans
from app.services.settings_service import load_settings
from app.services.subscription_service import (
    change_subscription_status,
    create_subscription,
    extend_subscription,
    get_latest_reversible_payment,
    get_subscription_detail,
    list_subscriptions,
    preview_extension,
    snooze_subscription,
    update_subscription,
)
from app.services.template_service import (
    build_telegram_url,
    build_template_context,
    build_whatsapp_url,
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

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])


@router.get("")
async def subscriptions_list(
    request: Request,
    state: str = Query(default="all"),
    q: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    subs = await list_subscriptions(
        db,
        today=today,
        state_filter=state,
        query=q or None,
        expiring_window_days=app_settings.expiring_window_days,
    )
    plans = await list_plans(db, active_only=True)
    return await render_page(
        request,
        "subscriptions/list.html",
        db=db,
        admin=admin,
        active_nav="subscriptions",
        context={"subs": subs, "state_filter": state, "q": q, "plans": plans},
    )


@router.get("/preview-extend")
async def subscription_preview_extend(
    sub_id: int = Query(...),
    plan_id: str = Query(default=""),
    custom_months: int = Query(default=0),
    custom_days: int = Query(default=0),
    amount: str = Query(default=""),
    base_mode: str = Query(default="today"),
    db: AsyncSession = Depends(get_db),
    _admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    parsed_plan_id = int(plan_id) if plan_id.strip().isdigit() else None
    parsed_amount: int | None = None
    try:
        if amount.strip():
            parsed_amount = parse_amount_to_minor(amount)
        preview = await preview_extension(
            db,
            subscription_id=sub_id,
            today=today,
            plan_id=parsed_plan_id,
            custom_months=custom_months,
            custom_days=custom_days,
            amount_minor=parsed_amount,
            base_mode=base_mode if base_mode in {"today", "old_expiry"} else "today",
            preserve_billing_day=app_settings.preserve_billing_day,
        )
    except (ValueError, NotFoundError, ValidationDomainError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    return JSONResponse(
        {
            "ok": True,
            "current_expiry": format_date_display(preview.current_expiry_date),
            "base_date": format_date_display(preview.base_date),
            "new_expiry": format_date_display(preview.new_expiry_date),
            "new_expiry_iso": preview.new_expiry_date.isoformat(),
            "is_expired": preview.is_expired,
            "requires_base_choice": preview.requires_base_choice,
            "amount_formatted": format_minor_amount(preview.applied_amount_minor, preview.currency),
            "amount_minor": preview.applied_amount_minor,
            "plan_name": preview.plan_name,
        }
    )


@router.get("/lookup-customer")
async def subscription_lookup_customer(
    name: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    _admin: AdminUser = Depends(require_admin),
):
    customer = await find_customer_by_name(db, name)
    if customer is None:
        return JSONResponse({"found": False})
    contact_parts = []
    if customer.whatsapp_number or customer.phone:
        contact_parts.append(format_phone_display(customer.whatsapp_number or customer.phone))
    if customer.telegram_username:
        contact_parts.append(f"@{customer.telegram_username}")
    return JSONResponse(
        {
            "found": True,
            "id": customer.id,
            "full_name": customer.full_name,
            "contact": " | ".join(contact_parts) or "No contact saved",
        }
    )


@router.get("/new")
async def subscription_new_form(
    request: Request,
    customer_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    customers = await list_customers(db, include_archived=False, limit=1000)
    plans = await list_plans(db, active_only=True)
    prefill: dict[str, object] = {}
    if customer_id is not None:
        try:
            c = await get_customer(db, customer_id)
            prefill = {
                "full_name": c.full_name,
                "phone": format_phone_display(c.phone) if c.phone else "",
                "whatsapp_number": (
                    format_phone_display(c.whatsapp_number) if c.whatsapp_number else ""
                ),
                "telegram_username": f"@{c.telegram_username}" if c.telegram_username else "",
                "telegram_user_id": str(c.telegram_user_id or ""),
                "email": c.email or "",
            }
        except NotFoundError:
            prefill = {}
    return await render_page(
        request,
        "subscriptions/form.html",
        db=db,
        admin=admin,
        active_nav="subscriptions",
        context={
            "sub": None,
            "customers": customers,
            "plans": plans,
            "selected_customer_id": customer_id,
            "default_start_date": today.isoformat(),
            "error": None,
            "form_data": prefill,
        },
    )


@router.post("/new")
async def subscription_create_submit(
    request: Request,
    full_name: str = Form(""),
    phone: str = Form(""),
    whatsapp_number: str = Form(""),
    telegram_username: str = Form(""),
    telegram_user_id: str = Form(""),
    email: str = Form(""),
    service_name: str = Form(""),
    plan_id: str = Form(""),
    start_date: str = Form(""),
    expiry_date: str = Form(""),
    amount: str = Form(""),
    price_usd: str = Form(""),
    currency: str = Form(""),
    contact_app: str = Form(""),
    bot_tag: str = Form(""),
    account_name: str = Form(""),
    notes: str = Form(""),
    suppress_reminders: str = Form(""),
    record_initial_payment: str = Form(""),
    payment_method: str = Form("upi"),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    form_data = {
        "full_name": full_name,
        "phone": phone,
        "whatsapp_number": whatsapp_number,
        "telegram_username": telegram_username,
        "telegram_user_id": telegram_user_id,
        "email": email,
        "service_name": service_name,
        "plan_id": plan_id,
        "start_date": start_date,
        "expiry_date": expiry_date,
        "amount": amount,
        "price_usd": price_usd,
        "currency": currency,
        "contact_app": contact_app,
        "bot_tag": bot_tag,
        "account_name": account_name,
        "notes": notes,
        "suppress_reminders": bool(suppress_reminders),
        "record_initial_payment": bool(record_initial_payment),
    }
    try:
        tg_id_val = int(telegram_user_id.strip()) if telegram_user_id.strip() else None
        customer, created_customer = await find_or_create_customer(
            db,
            full_name=full_name,
            phone=phone or None,
            whatsapp_number=whatsapp_number or None,
            telegram_username=telegram_username or None,
            telegram_user_id=tg_id_val,
            email=email or None,
            notes=None,
            default_country_code=app_settings.default_country_code,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        pid = int(plan_id) if plan_id.strip().isdigit() else None
        start_dt = parse_iso_date(start_date) if start_date.strip() else today
        expiry_dt = parse_iso_date(expiry_date) if expiry_date.strip() else None
        amt_minor = parse_amount_to_minor(amount) if amount.strip() else None
        usd_minor = parse_amount_to_minor(price_usd) if price_usd.strip() else None
        sub = await create_subscription(
            db,
            customer_id=customer.id,
            service_name=service_name,
            plan_id=pid,
            start_date=start_dt,
            expiry_date=expiry_dt,
            amount_minor=amt_minor,
            price_usd_minor=usd_minor,
            currency=currency.strip() or app_settings.default_currency,
            contact_app=contact_app or None,
            bot_tag=bot_tag or None,
            account_name=account_name or None,
            preserve_billing_day=app_settings.preserve_billing_day,
            suppress_reminders=suppress_reminders.lower() in {"on", "true", "1", "yes"},
            notes=notes or None,
            record_initial_payment=record_initial_payment.lower() in {"on", "true", "1", "yes"},
            payment_method=payment_method or PaymentMethod.UPI,
            source=PaymentSource.WEB_PANEL,
            clock=clock,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValueError, NotFoundError, ValidationDomainError) as exc:
        await db.rollback()
        customers = await list_customers(db, include_archived=False, limit=1000)
        plans = await list_plans(db, active_only=True)
        return await render_page(
            request,
            "subscriptions/form.html",
            db=db,
            admin=admin,
            active_nav="subscriptions",
            status_code=400,
            context={
                "sub": None,
                "customers": customers,
                "plans": plans,
                "selected_customer_id": None,
                "default_start_date": start_date or today.isoformat(),
                "error": str(exc),
                "form_data": form_data,
            },
        )
    if created_customer:
        msg = f"Created customer '{customer.full_name}' and added subscription."
    else:
        msg = f"Added subscription under existing customer '{customer.full_name}'."
    return redirect_with_flash(f"/subscriptions/{sub.id}", msg)


@router.get("/{subscription_id}")
async def subscription_detail(
    subscription_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    try:
        sub = await get_subscription_detail(db, subscription_id)
    except NotFoundError:
        return redirect_with_flash("/subscriptions", "Subscription not found.", "error")

    plans = await list_plans(db, active_only=True)
    days_left = compute_days_left(sub.expiry_date, today)
    phone_display = format_phone_display(sub.customer.whatsapp_number or sub.customer.phone)
    ctx = build_template_context(
        customer_name=sub.customer.full_name,
        service_name=sub.service_name,
        plan_name=sub.plan.name if sub.plan else "Custom Plan",
        amount_minor=sub.amount_minor,
        currency=sub.currency,
        expiry_date=sub.expiry_date,
        days_left=days_left,
        payment_info=app_settings.payment_info,
        phone_display=phone_display,
        telegram_username=sub.customer.telegram_username,
    )
    copy_msg = render_copyable_message(app_settings.reminder_template, ctx)
    reversible_payment = await get_latest_reversible_payment(db, sub.id)

    sorted_payments = sorted(sub.payments, key=lambda p: (p.paid_at, p.id), reverse=True)
    sorted_notifs = sorted(sub.notifications, key=lambda n: (n.created_at, n.id), reverse=True)

    return await render_page(
        request,
        "subscriptions/detail.html",
        db=db,
        admin=admin,
        active_nav="subscriptions",
        context={
            "sub": sub,
            "plans": plans,
            "copy_message": copy_msg,
            "whatsapp_url": build_whatsapp_url(
                sub.customer.whatsapp_number or sub.customer.phone, copy_msg
            ),
            "telegram_url": build_telegram_url(sub.customer.telegram_username),
            "payments": sorted_payments,
            "notifications": sorted_notifs[:30],
            "reversible_payment_id": reversible_payment.id if reversible_payment else None,
            "is_expired": days_left < 0,
            "idempotency_key": f"web_{secrets.token_urlsafe(16)}",
        },
    )


@router.get("/{subscription_id}/edit")
async def subscription_edit_form(
    subscription_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    try:
        sub = await get_subscription_detail(db, subscription_id)
    except NotFoundError:
        return redirect_with_flash("/subscriptions", "Subscription not found.", "error")
    plans = await list_plans(db, active_only=False)
    return await render_page(
        request,
        "subscriptions/form.html",
        db=db,
        admin=admin,
        active_nav="subscriptions",
        context={
            "sub": sub,
            "customers": [sub.customer],
            "plans": plans,
            "selected_customer_id": sub.customer_id,
            "default_start_date": sub.start_date.isoformat(),
            "error": None,
            "form_data": {},
        },
    )


@router.post("/{subscription_id}/edit")
async def subscription_edit_submit(
    subscription_id: int,
    request: Request,
    service_name: str = Form(""),
    plan_id: str = Form(""),
    start_date: str = Form(""),
    expiry_date: str = Form(""),
    amount: str = Form("0"),
    price_usd: str = Form(""),
    currency: str = Form("INR"),
    contact_app: str = Form(""),
    bot_tag: str = Form(""),
    account_name: str = Form(""),
    notes: str = Form(""),
    suppress_reminders: str = Form(""),
    expected_version: int = Form(0),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        pid = int(plan_id) if plan_id.strip().isdigit() else None
        usd_minor = parse_amount_to_minor(price_usd) if price_usd.strip() else None
        sub = await update_subscription(
            db,
            subscription_id,
            service_name=service_name,
            plan_id=pid,
            start_date=parse_iso_date(start_date),
            expiry_date=parse_iso_date(expiry_date),
            amount_minor=parse_amount_to_minor(amount),
            price_usd_minor=usd_minor,
            currency=currency,
            contact_app=contact_app or None,
            bot_tag=bot_tag or None,
            account_name=account_name or None,
            suppress_reminders=suppress_reminders.lower() in {"on", "true", "1", "yes"},
            notes=notes or None,
            expected_version=expected_version if expected_version > 0 else None,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except NotFoundError:
        return redirect_with_flash("/subscriptions", "Subscription not found.", "error")
    except (ValueError, ConflictError, ValidationDomainError) as exc:
        await db.rollback()
        sub = await get_subscription_detail(db, subscription_id)
        plans = await list_plans(db, active_only=False)
        return await render_page(
            request,
            "subscriptions/form.html",
            db=db,
            admin=admin,
            active_nav="subscriptions",
            status_code=400,
            context={
                "sub": sub,
                "customers": [sub.customer],
                "plans": plans,
                "selected_customer_id": sub.customer_id,
                "default_start_date": sub.start_date.isoformat(),
                "error": str(exc),
                "form_data": {},
            },
        )
    return redirect_with_flash(f"/subscriptions/{sub.id}", "Subscription updated.")


@router.post("/{subscription_id}/extend")
async def subscription_extend_submit(
    subscription_id: int,
    expected_version: int = Form(...),
    plan_id: str = Form(""),
    custom_months: int = Form(0),
    custom_days: int = Form(0),
    amount: str = Form(""),
    base_mode: str = Form(""),
    payment_method: str = Form("upi"),
    reference_note: str = Form(""),
    idempotency_key: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    pid = int(plan_id) if plan_id.strip().isdigit() else None
    resolved_base: ExtendBaseMode | None = None
    if base_mode in {"today", "old_expiry"}:
        resolved_base = ExtendBaseMode(base_mode)

    try:
        amt_minor = parse_amount_to_minor(amount) if amount.strip() else None
        result = await extend_subscription(
            db,
            subscription_id=subscription_id,
            expected_version=expected_version,
            clock=clock,
            timezone=app_settings.timezone,
            plan_id=pid,
            custom_months=custom_months,
            custom_days=custom_days,
            amount_minor=amt_minor,
            base_mode=resolved_base,
            preserve_billing_day=app_settings.preserve_billing_day,
            payment_method=payment_method or PaymentMethod.UPI,
            reference_note=reference_note or None,
            source=PaymentSource.WEB_PANEL,
            idempotency_key=idempotency_key.strip() or None,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValueError, ConflictError, NotFoundError, ValidationDomainError) as exc:
        await db.rollback()
        return redirect_with_flash(f"/subscriptions/{subscription_id}", str(exc), "error")

    new_exp = format_date_display(result.payment.new_expiry_date)
    if result.already_applied:
        return redirect_with_flash(
            f"/subscriptions/{subscription_id}",
            f"Extension already applied (expiry: {new_exp}).",
            "info",
        )
    return redirect_with_flash(
        f"/subscriptions/{subscription_id}",
        f"Extended successfully! New expiry: {new_exp}.",
    )


@router.post("/{subscription_id}/snooze")
async def subscription_snooze_submit(
    subscription_id: int,
    days: int = Form(1),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    try:
        sub = await snooze_subscription(
            db,
            subscription_id=subscription_id,
            days=days,
            today=today,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (NotFoundError, ValidationDomainError) as exc:
        await db.rollback()
        return redirect_with_flash(f"/subscriptions/{subscription_id}", str(exc), "error")
    return redirect_with_flash(
        f"/subscriptions/{subscription_id}",
        f"Reminder snoozed until {format_date_display(sub.snoozed_until)}.",
    )


@router.post("/{subscription_id}/status")
async def subscription_status_submit(
    subscription_id: int,
    new_status: str = Form(...),
    expected_version: int = Form(0),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        target = SubscriptionStatus(new_status)
        await change_subscription_status(
            db,
            subscription_id=subscription_id,
            new_status=target,
            expected_version=expected_version if expected_version > 0 else None,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValueError, ConflictError, NotFoundError) as exc:
        await db.rollback()
        return redirect_with_flash(f"/subscriptions/{subscription_id}", str(exc), "error")
    return redirect_with_flash(
        f"/subscriptions/{subscription_id}",
        f"Subscription status changed to {new_status}.",
    )


@router.post("/{subscription_id}/send-reminder")
async def subscription_send_reminder(
    subscription_id: int,
    request: Request,
    admin: AdminUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    sender = getattr(request.app.state, "telegram_sender", None)
    if sender is None or not settings.notify_id_set:
        return redirect_with_flash(
            f"/subscriptions/{subscription_id}",
            "Telegram bot is not connected. Set TELEGRAM_BOT_TOKEN and ADMIN_TELEGRAM_IDS.",
            "error",
        )
    sent, failed = await send_manual_reminder(
        session_factory=request.app.state.session_factory,
        sender=sender,
        subscription_id=subscription_id,
        recipient_chat_ids=settings.notify_id_set,
        clock=clock,
        actor_type=ActorType.WEB_ADMIN,
        actor_id=admin.username,
    )
    if sent > 0 and failed == 0:
        return redirect_with_flash(
            f"/subscriptions/{subscription_id}",
            f"Renewal card sent to Telegram ({sent} recipient(s)).",
        )
    if sent > 0:
        return redirect_with_flash(
            f"/subscriptions/{subscription_id}",
            f"Sent to {sent}, failed {failed}. Check Notifications log.",
            "info",
        )
    return redirect_with_flash(
        f"/subscriptions/{subscription_id}",
        "Failed to send Telegram card. Check Notifications log for error details.",
        "error",
    )
