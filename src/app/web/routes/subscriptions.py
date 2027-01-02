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
from app.domain.phone import (
    clean_telegram_username,
    format_phone_display,
    normalize_phone_digits,
)
from app.services.customer_service import (
    find_customer_by_name,
    find_or_create_customer,
    get_customer,
    list_customers,
)
from app.services.notification_service import send_manual_reminder
from app.services.payment_service import reverse_payment
from app.services.plan_service import list_plans
from app.services.settings_service import load_settings
from app.services.subscription_service import (
    change_subscription_status,
    create_subscription,
    extend_subscription,
    get_latest_reversible_payment,
    get_subscription_detail,
    list_distinct_headings,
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


def _infer_contact_from_account(
    account_name: str, contact_app: str, default_country_code: str
) -> tuple[str | None, str | None, str | None]:
    """Best-effort extract of phone / WhatsApp / TG username from Account Name."""
    raw = account_name.strip()
    if not raw:
        return None, None, None
    app_l = contact_app.strip().lower()
    phone = None
    wa = None
    tg = None
    if raw.startswith("@") or ("telegram" in app_l and " " not in raw):
        try:
            tg = clean_telegram_username(raw)
        except ValueError:
            tg = None
    if tg is None:
        try:
            digits = normalize_phone_digits(raw, default_country_code)
            phone = digits
            if "whatsapp" in app_l or app_l == "wa" or not app_l:
                wa = digits
        except ValueError:
            pass
    return phone, wa, tg


def _resolve_form_prices(
    amount_raw: str, price_usd_raw: str
) -> tuple[int | None, int | None, str]:
    """Map Price ₹ and Price $ fields cleanly to (amount_minor, price_usd_minor, currency)."""
    inr_minor = parse_amount_to_minor(amount_raw) if amount_raw.strip() else None
    usd_minor = parse_amount_to_minor(price_usd_raw) if price_usd_raw.strip() else None
    if inr_minor is None and usd_minor is not None:
        return usd_minor, usd_minor, "USD"
    return inr_minor, usd_minor, "INR"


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
    headings = await list_distinct_headings(db)
    prefill: dict[str, object] = {}
    if customer_id is not None:
        try:
            c = await get_customer(db, customer_id)
            raw_num = c.whatsapp_number or c.phone
            default_account = (
                f"@{c.telegram_username}"
                if c.telegram_username
                else (format_phone_display(raw_num) if raw_num else "")
            )
            default_app = (
                "Telegram"
                if c.telegram_username
                else ("WhatsApp" if c.whatsapp_number else ("Phone" if c.phone else ""))
            )
            prefill = {
                "full_name": c.full_name,
                "contact_app": default_app,
                "account_name": default_account,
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
            "headings": headings,
            "selected_customer_id": customer_id,
            "default_start_date": today.isoformat(),
            "error": None,
            "form_data": prefill,
        },
    )


@router.post("/new")
async def subscription_create_submit(
    request: Request,
    main_heading: str = Form(""),
    full_name: str = Form(""),
    contact_app: str = Form(""),
    bot_tag: str = Form(""),
    account_name: str = Form(""),
    plan_id: str = Form(""),
    expiry_date: str = Form(""),
    amount: str = Form(""),
    price_usd: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    form_data = {
        "main_heading": main_heading,
        "full_name": full_name,
        "contact_app": contact_app,
        "bot_tag": bot_tag,
        "account_name": account_name,
        "plan_id": plan_id,
        "expiry_date": expiry_date,
        "amount": amount,
        "price_usd": price_usd,
    }
    try:
        clean_bot_tag = bot_tag.strip()
        if not clean_bot_tag:
            raise ValidationDomainError("Bot Tag is required.")
        phone, wa, tg = _infer_contact_from_account(
            account_name, contact_app, app_settings.default_country_code
        )
        customer, created_customer = await find_or_create_customer(
            db,
            full_name=full_name,
            phone=phone,
            whatsapp_number=wa,
            telegram_username=tg,
            default_country_code=app_settings.default_country_code,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        pid = int(plan_id) if plan_id.strip().isdigit() else None
        expiry_dt = parse_iso_date(expiry_date) if expiry_date.strip() else None
        start_dt = min(today, expiry_dt) if expiry_dt is not None else today
        amt_minor, usd_minor, currency = _resolve_form_prices(amount, price_usd)
        sub = await create_subscription(
            db,
            customer_id=customer.id,
            service_name=clean_bot_tag,
            plan_id=pid,
            start_date=start_dt,
            expiry_date=expiry_dt,
            amount_minor=amt_minor,
            price_usd_minor=usd_minor,
            currency=currency,
            contact_app=contact_app or None,
            bot_tag=clean_bot_tag,
            account_name=account_name or None,
            main_heading=main_heading or None,
            preserve_billing_day=app_settings.preserve_billing_day,
            source=PaymentSource.WEB_PANEL,
            clock=clock,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValueError, NotFoundError, ValidationDomainError) as exc:
        await db.rollback()
        await db.refresh(admin)
        customers = await list_customers(db, include_archived=False, limit=1000)
        plans = await list_plans(db, active_only=True)
        headings = await list_distinct_headings(db)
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
                "headings": headings,
                "selected_customer_id": None,
                "default_start_date": today.isoformat(),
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
        service_name=sub.bot_tag or sub.service_name,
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
    headings = await list_distinct_headings(db)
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
            "headings": headings,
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
    main_heading: str = Form(""),
    plan_id: str = Form(""),
    contact_app: str = Form(""),
    bot_tag: str = Form(""),
    account_name: str = Form(""),
    expiry_date: str = Form(""),
    amount: str = Form(""),
    price_usd: str = Form(""),
    expected_version: int = Form(0),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    form_data = {
        "main_heading": main_heading,
        "plan_id": plan_id,
        "contact_app": contact_app,
        "bot_tag": bot_tag,
        "account_name": account_name,
        "expiry_date": expiry_date,
        "amount": amount,
        "price_usd": price_usd,
    }
    try:
        existing = await get_subscription_detail(db, subscription_id)
        clean_bot_tag = bot_tag.strip()
        if not clean_bot_tag:
            raise ValidationDomainError("Bot Tag is required.")
        pid = int(plan_id) if plan_id.strip().isdigit() else None
        expiry_dt = parse_iso_date(expiry_date)
        start_dt = min(existing.start_date, expiry_dt)
        amt_minor, usd_minor, currency = _resolve_form_prices(amount, price_usd)
        sub = await update_subscription(
            db,
            subscription_id,
            service_name=clean_bot_tag,
            plan_id=pid,
            start_date=start_dt,
            expiry_date=expiry_dt,
            amount_minor=amt_minor if amt_minor is not None else 0,
            price_usd_minor=usd_minor,
            currency=currency,
            contact_app=contact_app or None,
            bot_tag=clean_bot_tag,
            account_name=account_name or None,
            main_heading=main_heading or None,
            suppress_reminders=existing.suppress_reminders,
            notes=existing.notes,
            expected_version=expected_version if expected_version > 0 else None,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except NotFoundError:
        return redirect_with_flash("/subscriptions", "Subscription not found.", "error")
    except (ValueError, ConflictError, ValidationDomainError) as exc:
        await db.rollback()
        await db.refresh(admin)
        sub = await get_subscription_detail(db, subscription_id)
        plans = await list_plans(db, active_only=False)
        headings = await list_distinct_headings(db)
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
                "headings": headings,
                "selected_customer_id": sub.customer_id,
                "default_start_date": sub.start_date.isoformat(),
                "error": str(exc),
                "form_data": form_data,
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


@router.post("/{subscription_id}/undo-extension/{payment_id}")
async def subscription_undo_extension(
    subscription_id: int,
    payment_id: int,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    from app.domain.errors import ReversalNotAllowedError

    try:
        await reverse_payment(
            db,
            payment_id=payment_id,
            clock=clock,
            reason="Undone via web panel",
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (NotFoundError, ReversalNotAllowedError) as exc:
        await db.rollback()
        return redirect_with_flash(f"/subscriptions/{subscription_id}", str(exc), "error")
    return redirect_with_flash(
        f"/subscriptions/{subscription_id}",
        "Last extension undone and previous expiry restored.",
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
