"""Web panel routes to manage Telegram bot admins & reminder recipient users/groups live."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import AdminUser
from app.domain.enums import ActorType
from app.domain.errors import ConflictError, ValidationDomainError
from app.services.notification_service import TelegramSendError
from app.services.telegram_access_service import (
    add_extra_admin,
    add_extra_notify_chat,
    is_notify_root_enabled,
    list_extra_admins,
    list_extra_notify_chats,
    remove_extra_admin,
    remove_extra_notify_chat,
    set_notify_root_enabled,
    toggle_extra_admin,
    toggle_extra_notify_chat,
)
from app.web.deps import (
    get_db,
    get_settings_dep,
    redirect_with_flash,
    render_page,
    require_admin,
    verify_csrf,
)

router = APIRouter(prefix="/telegram", tags=["telegram-access"])


@router.get("")
async def telegram_access_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    settings: Settings = Depends(get_settings_dep),
):
    extra_admins = await list_extra_admins(db)
    extra_notify = await list_extra_notify_chats(db)
    notify_root = await is_notify_root_enabled(db)
    return await render_page(
        request,
        "telegram/index.html",
        db=db,
        admin=admin,
        active_nav="telegram",
        context={
            "root_admin_ids": sorted(settings.admin_id_set),
            "root_notify_ids": sorted(settings.notify_id_set),
            "extra_admins": extra_admins,
            "extra_notify": extra_notify,
            "notify_root": notify_root,
        },
    )


@router.post("/admins/add")
async def telegram_admin_add(
    telegram_id: str = Form(""),
    label: str = Form(""),
    also_notify: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        entry = await add_extra_admin(
            db,
            raw_id=telegram_id,
            label=label,
            also_notify=also_notify.lower() in {"on", "true", "1", "yes"},
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValidationDomainError, ConflictError) as exc:
        await db.rollback()
        return redirect_with_flash("/telegram", exc.message, "error")
    return redirect_with_flash(
        "/telegram", f"Added Telegram Admin ID {entry.id}. Takes effect immediately."
    )


@router.post("/admins/{user_id}/toggle")
async def telegram_admin_toggle(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        entry = await toggle_extra_admin(
            db, user_id=user_id, actor_type=ActorType.WEB_ADMIN, actor_id=admin.username
        )
        await db.commit()
    except ValidationDomainError as exc:
        await db.rollback()
        return redirect_with_flash("/telegram", exc.message, "error")
    state = "enabled" if entry.is_active else "paused"
    return redirect_with_flash("/telegram", f"Admin ID {user_id} {state}.")


@router.post("/admins/{user_id}/remove")
async def telegram_admin_remove(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        await remove_extra_admin(
            db, user_id=user_id, actor_type=ActorType.WEB_ADMIN, actor_id=admin.username
        )
        await db.commit()
    except ValidationDomainError as exc:
        await db.rollback()
        return redirect_with_flash("/telegram", exc.message, "error")
    return redirect_with_flash("/telegram", f"Removed Admin ID {user_id}.")


@router.post("/notify/root")
async def telegram_notify_root_save(
    notify_root_admins: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    enabled = notify_root_admins.lower() in {"on", "true", "1", "yes"}
    await set_notify_root_enabled(
        db, enabled=enabled, actor_type=ActorType.WEB_ADMIN, actor_id=admin.username
    )
    await db.commit()
    msg = "Root admin DM reminders enabled." if enabled else "Root admin DM reminders paused."
    return redirect_with_flash("/telegram", msg)


@router.post("/notify/add")
async def telegram_notify_add(
    chat_id: str = Form(""),
    label: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        entry = await add_extra_notify_chat(
            db,
            raw_id=chat_id,
            label=label,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except (ValidationDomainError, ConflictError) as exc:
        await db.rollback()
        return redirect_with_flash("/telegram", exc.message, "error")
    return redirect_with_flash(
        "/telegram", f"Added notification chat ID {entry.id}. Takes effect immediately."
    )


@router.post("/notify/{chat_id}/toggle")
async def telegram_notify_toggle(
    chat_id: int,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        entry = await toggle_extra_notify_chat(
            db, chat_id=chat_id, actor_type=ActorType.WEB_ADMIN, actor_id=admin.username
        )
        await db.commit()
    except ValidationDomainError as exc:
        await db.rollback()
        return redirect_with_flash("/telegram", exc.message, "error")
    state = "enabled" if entry.is_active else "paused"
    return redirect_with_flash("/telegram", f"Chat ID {chat_id} {state}.")


@router.post("/notify/{chat_id}/remove")
async def telegram_notify_remove(
    chat_id: int,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    try:
        await remove_extra_notify_chat(
            db, chat_id=chat_id, actor_type=ActorType.WEB_ADMIN, actor_id=admin.username
        )
        await db.commit()
    except ValidationDomainError as exc:
        await db.rollback()
        return redirect_with_flash("/telegram", exc.message, "error")
    return redirect_with_flash("/telegram", f"Removed Chat ID {chat_id}.")


@router.post("/notify/{chat_id}/test")
async def telegram_notify_test_one(
    chat_id: int,
    request: Request,
    _admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    sender = getattr(request.app.state, "telegram_sender", None)
    if sender is None:
        return redirect_with_flash("/telegram", "Telegram bot is not connected.", "error")
    try:
        await sender.send_notice(
            chat_id=chat_id,
            html_text=(
                "<b>TG Reminder — Connection Test</b>\n\n"
                f"Chat ID <code>{chat_id}</code> is connected and will receive renewal alerts."
            ),
        )
    except TelegramSendError as exc:
        return redirect_with_flash(
            "/telegram", f"Failed sending to {chat_id}: {exc.message[:180]}", "error"
        )
    return redirect_with_flash("/telegram", f"Test message delivered to Chat ID {chat_id}.")
