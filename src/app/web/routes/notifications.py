"""Notification logs viewer, manual retry sweep, and Telegram test alert."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.config import Settings
from app.db.models import AdminUser
from app.services.notification_service import (
    TelegramSendError,
    list_notifications,
    retry_failed_notifications,
    run_reminder_sweep,
)
from app.services.telegram_access_service import get_effective_notify_ids
from app.web.deps import (
    get_clock_dep,
    get_db,
    get_settings_dep,
    redirect_with_flash,
    render_page,
    require_admin,
    verify_csrf,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
async def notifications_page(
    request: Request,
    status: str = Query(default="all"),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    logs = await list_notifications(db, status_filter=status, limit=200)
    return await render_page(
        request,
        "notifications/list.html",
        db=db,
        admin=admin,
        active_nav="notifications",
        context={"logs": logs, "status_filter": status},
    )


@router.post("/test")
async def notifications_send_test(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _admin: AdminUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    _csrf: None = Depends(verify_csrf),
):
    sender = getattr(request.app.state, "telegram_sender", None)
    recipients = await get_effective_notify_ids(db, settings.notify_id_set)
    if sender is None or not recipients:
        return redirect_with_flash(
            "/notifications",
            "Telegram bot has no active recipients. Add one under Telegram Access.",
            "error",
        )
    sent = 0
    errors: list[str] = []
    for chat_id in sorted(recipients):
        try:
            await sender.send_notice(
                chat_id=chat_id,
                html_text=(
                    "✅ <b>TG Reminder Test Alert</b>\n\n"
                    "Your Web Dashboard, Database, and Telegram Bot are connected properly."
                ),
            )
            sent += 1
        except TelegramSendError as exc:
            errors.append(exc.message)
    if sent and not errors:
        return redirect_with_flash("/notifications", f"Test alert sent to {sent} Telegram chat(s).")
    return redirect_with_flash(
        "/notifications",
        f"Test alert sent={sent}, errors={'; '.join(errors)[:160]}",
        "error" if sent == 0 else "info",
    )


@router.post("/run-sweep")
async def notifications_run_sweep(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _admin: AdminUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    sender = getattr(request.app.state, "telegram_sender", None)
    recipients = await get_effective_notify_ids(db, settings.notify_id_set)
    if sender is None or not recipients:
        return redirect_with_flash(
            "/notifications",
            "Telegram bot has no active recipients.",
            "error",
        )
    summary = await run_reminder_sweep(
        session_factory=request.app.state.session_factory,
        sender=sender,
        recipient_chat_ids=recipients,
        clock=clock,
    )
    retried = await retry_failed_notifications(
        session_factory=request.app.state.session_factory,
        sender=sender,
        clock=clock,
    )
    return redirect_with_flash(
        "/notifications",
        f"Sweep complete: checked={summary.checked}, sent={summary.sent}, "
        f"skipped_dup={summary.skipped_duplicate}, failed={summary.failed}, retried={retried}.",
    )
