"""Customer CRUD, profile, and archive/restore routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminUser
from app.domain.enums import ActorType
from app.domain.errors import NotFoundError, ValidationDomainError
from app.services.customer_service import (
    create_customer,
    get_customer,
    list_customers,
    set_customer_archived,
    update_customer,
)
from app.services.plan_service import list_plans
from app.services.settings_service import load_settings
from app.web.deps import (
    get_db,
    redirect_with_flash,
    render_page,
    require_admin,
    verify_csrf,
)

router = APIRouter(prefix="/customers", tags=["customers"])


@router.get("")
async def customers_list(
    request: Request,
    q: str = Query(default=""),
    archived: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    customers = await list_customers(db, query=q or None, include_archived=archived)
    return await render_page(
        request,
        "customers/list.html",
        db=db,
        admin=admin,
        active_nav="customers",
        context={"customers": customers, "q": q, "show_archived": archived},
    )


@router.get("/new")
async def customer_new_form(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    return await render_page(
        request,
        "customers/form.html",
        db=db,
        admin=admin,
        active_nav="customers",
        context={"customer": None, "error": None, "form_data": {}},
    )


@router.post("/new")
async def customer_create(
    request: Request,
    full_name: str = Form(""),
    phone: str = Form(""),
    whatsapp_number: str = Form(""),
    telegram_username: str = Form(""),
    telegram_user_id: str = Form(""),
    email: str = Form(""),
    notes: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    tg_id_val: int | None = None
    form_data = {
        "full_name": full_name,
        "phone": phone,
        "whatsapp_number": whatsapp_number,
        "telegram_username": telegram_username,
        "telegram_user_id": telegram_user_id,
        "email": email,
        "notes": notes,
    }
    try:
        if telegram_user_id.strip():
            tg_id_val = int(telegram_user_id.strip())
        customer = await create_customer(
            db,
            full_name=full_name,
            phone=phone or None,
            whatsapp_number=whatsapp_number or None,
            telegram_username=telegram_username or None,
            telegram_user_id=tg_id_val,
            email=email or None,
            notes=notes or None,
            default_country_code=app_settings.default_country_code,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValueError, ValidationDomainError) as exc:
        await db.rollback()
        return await render_page(
            request,
            "customers/form.html",
            db=db,
            admin=admin,
            active_nav="customers",
            status_code=400,
            context={"customer": None, "error": str(exc), "form_data": form_data},
        )
    return redirect_with_flash(
        f"/customers/{customer.id}", f"Customer '{customer.full_name}' added."
    )


@router.get("/{customer_id}")
async def customer_detail(
    customer_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    try:
        customer = await get_customer(db, customer_id, load_subscriptions=True)
    except NotFoundError:
        return redirect_with_flash("/customers", "Customer not found.", "error")
    plans = await list_plans(db, active_only=True)
    return await render_page(
        request,
        "customers/detail.html",
        db=db,
        admin=admin,
        active_nav="customers",
        context={"customer": customer, "plans": plans},
    )


@router.get("/{customer_id}/edit")
async def customer_edit_form(
    customer_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    try:
        customer = await get_customer(db, customer_id)
    except NotFoundError:
        return redirect_with_flash("/customers", "Customer not found.", "error")
    return await render_page(
        request,
        "customers/form.html",
        db=db,
        admin=admin,
        active_nav="customers",
        context={"customer": customer, "error": None, "form_data": {}},
    )


@router.post("/{customer_id}/edit")
async def customer_update_submit(
    customer_id: int,
    request: Request,
    full_name: str = Form(""),
    phone: str = Form(""),
    whatsapp_number: str = Form(""),
    telegram_username: str = Form(""),
    telegram_user_id: str = Form(""),
    email: str = Form(""),
    notes: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    app_settings = await load_settings(db)
    form_data = {
        "full_name": full_name,
        "phone": phone,
        "whatsapp_number": whatsapp_number,
        "telegram_username": telegram_username,
        "telegram_user_id": telegram_user_id,
        "email": email,
        "notes": notes,
    }
    try:
        tg_id_val = int(telegram_user_id.strip()) if telegram_user_id.strip() else None
        customer = await update_customer(
            db,
            customer_id,
            full_name=full_name,
            phone=phone or None,
            whatsapp_number=whatsapp_number or None,
            telegram_username=telegram_username or None,
            telegram_user_id=tg_id_val,
            email=email or None,
            notes=notes or None,
            default_country_code=app_settings.default_country_code,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except NotFoundError:
        return redirect_with_flash("/customers", "Customer not found.", "error")
    except (ValueError, ValidationDomainError) as exc:
        await db.rollback()
        customer = await get_customer(db, customer_id)
        return await render_page(
            request,
            "customers/form.html",
            db=db,
            admin=admin,
            active_nav="customers",
            status_code=400,
            context={"customer": customer, "error": str(exc), "form_data": form_data},
        )
    return redirect_with_flash(f"/customers/{customer.id}", "Customer updated.")


@router.post("/{customer_id}/archive")
async def customer_archive_toggle(
    customer_id: int,
    archived: str = Form("true"),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    should_archive = archived.lower() in {"true", "1", "yes"}
    try:
        await set_customer_archived(
            db,
            customer_id,
            archived=should_archive,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except NotFoundError:
        return redirect_with_flash("/customers", "Customer not found.", "error")
    msg = "Customer archived." if should_archive else "Customer restored."
    return redirect_with_flash(f"/customers/{customer_id}", msg)
