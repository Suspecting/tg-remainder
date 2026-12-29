"""Strict Telegram admin allowlist guard (fail-closed on commands and callbacks)."""

from __future__ import annotations

import contextlib
import logging

from telegram import Update
from telegram.ext import ContextTypes

from app.bot.context import BotRuntime, get_runtime
from app.domain.enums import ActorType
from app.services.audit_service import record_audit

logger = logging.getLogger(__name__)


async def _log_unauthorized(
    runtime: BotRuntime,
    *,
    user_id: int | None,
    username: str | None,
    context_label: str,
) -> None:
    logger.warning(
        "Blocked unauthorized Telegram access: user_id=%s username=%s action=%s",
        user_id,
        username,
        context_label,
    )
    try:
        async with runtime.session_factory() as session:
            await record_audit(
                session,
                actor_type=ActorType.TELEGRAM_ADMIN,
                actor_id=f"unauthorized:{user_id}",
                action="bot.unauthorized",
                metadata={"username": username or "", "context": context_label[:80]},
            )
            await session.commit()
    except Exception:
        logger.exception("Failed recording unauthorized audit log.")


async def verify_admin(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    action_label: str,
) -> BotRuntime | None:
    """Return BotRuntime if caller is allowlisted, else silently drop & log."""
    runtime = get_runtime(context)
    user = update.effective_user
    if user is None or user.id not in runtime.admin_ids:
        await _log_unauthorized(
            runtime,
            user_id=user.id if user else None,
            username=user.username if user else None,
            context_label=action_label,
        )
        if update.callback_query is not None:
            # Answer quietly without leaking any app state or data.
            with contextlib.suppress(Exception):
                await update.callback_query.answer()
        return None
    return runtime
