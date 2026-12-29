"""Payment ledger and safe audited reversal routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db.models import AdminUser
from app.domain.dates import parse_iso_date
from app.domain.enums import ActorType, PaymentStatus
from app.domain.errors import NotFoundError, ReversalNotAllowedError
from app.services.payment_service import list_payments, reverse_payment
from app.services.settings_service import load_settings
from app.web.deps import (
    get_clock_dep,
    get_db,
    redirect_with_flash,
    render_page,
    require_admin,
    safe_redirect_path,
    verify_csrf,
)

router = APIRouter(prefix="/payments", tags=["payments"])


@router.get("")
async def payments_page(
    request: Request,
    source: str = Query(default="all"),
    status: str = Query(default="all"),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    app_settings = await load_settings(db)
    dt_from = None
    dt_to = None
    try:
        if date_from.strip():
            dt_from = parse_iso_date(date_from)
        if date_to.strip():
            dt_to = parse_iso_date(date_to)
    except ValueError:
        dt_from = None
        dt_to = None

    payments = await list_payments(
        db,
        source_filter=source,
        status_filter=status,
        date_from=dt_from,
        date_to=dt_to,
        tz_name=app_settings.timezone,
        limit=300,
    )
    completed_total_minor = sum(
        p.amount_minor for p in payments if p.status == PaymentStatus.COMPLETED
    )
    return await render_page(
        request,
        "payments/list.html",
        db=db,
        admin=admin,
        active_nav="payments",
        context={
            "payments": payments,
            "source_filter": source,
            "status_filter": status,
            "date_from": date_from,
            "date_to": date_to,
            "completed_total_minor": completed_total_minor,
        },
    )


@router.post("/{payment_id}/reverse")
async def payment_reverse_submit(
    payment_id: int,
    reason: str = Form("Reversed by admin"),
    redirect_to: str = Form("/payments"),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    target = safe_redirect_path(redirect_to, "/payments")
    try:
        await reverse_payment(
            db,
            payment_id=payment_id,
            clock=clock,
            reason=reason,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (NotFoundError, ReversalNotAllowedError) as exc:
        await db.rollback()
        return redirect_with_flash(target, str(exc), "error")
    return redirect_with_flash(target, f"Payment #{payment_id} reversed and expiry restored.")
