"""Telegram Application factory supporting both polling and webhook lifecycles."""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telegram import BotCommand, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler

from app.bot.context import BotRuntime, attach_runtime
from app.bot.handlers.actions import handle_callback_action
from app.bot.handlers.add_flow import build_add_conversation
from app.bot.handlers.commands import (
    cmd_cancel,
    cmd_chatid,
    cmd_check,
    cmd_expired,
    cmd_expiring,
    cmd_help,
    cmd_search,
    cmd_start,
    cmd_stats,
    cmd_today,
)
from app.bot.handlers.custom_ext import build_custom_extend_conversation
from app.bot.handlers.settings_flow import (
    build_settings_conversation,
    cmd_settings,
    settings_open_cb,
    settings_template_cb,
)
from app.clock import Clock
from app.config import Settings

logger = logging.getLogger(__name__)


def build_bot_application(
    *,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    clock: Clock,
) -> Application:
    """Construct python-telegram-bot Application with all admin handlers registered."""
    app = Application.builder().token(settings.telegram_bot_token).build()
    attach_runtime(
        app,
        BotRuntime(
            session_factory=session_factory,
            admin_ids=settings.admin_id_set,
            notify_ids=settings.notify_id_set,
            clock=clock,
        ),
    )

    # Register ConversationHandlers before generic CallbackQueryHandler.
    app.add_handler(build_add_conversation())
    app.add_handler(build_custom_extend_conversation())
    app.add_handler(build_settings_conversation())

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("expiring", cmd_expiring))
    app.add_handler(CommandHandler("expired", cmd_expired))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("chatid", cmd_chatid))
    app.add_handler(CommandHandler("cancel", cmd_cancel))

    app.add_handler(CallbackQueryHandler(settings_open_cb, pattern=r"^st:view$"))
    app.add_handler(CallbackQueryHandler(settings_template_cb, pattern=r"^st:(en|hi)$"))
    app.add_handler(CallbackQueryHandler(handle_callback_action))
    return app


async def start_bot(app: Application, settings: Settings) -> None:
    await app.initialize()
    await app.bot.set_my_commands(
        [
            BotCommand("start", "Dashboard overview & menu"),
            BotCommand("expiring", "Subscriptions expiring soon"),
            BotCommand("today", "Expiring today"),
            BotCommand("expired", "Expired subscriptions"),
            BotCommand("search", "Search customer or bot"),
            BotCommand("check", "Open subscription card by ID"),
            BotCommand("add", "Add customer & subscription"),
            BotCommand("settings", "Payment info, language & reminder time"),
            BotCommand("chatid", "Show this chat ID and your user ID"),
            BotCommand("stats", "Active, expiring & expired counts"),
            BotCommand("help", "Show all commands"),
        ]
    )
    await app.start()
    if settings.telegram_mode == "polling":
        await app.bot.delete_webhook(drop_pending_updates=False)
        await app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
        logger.info("Telegram bot started in polling mode.")
    else:
        webhook_url = (
            settings.telegram_webhook_url.rstrip("/")
            + f"/telegram/webhook/{settings.telegram_webhook_secret}"
        )
        await app.bot.set_webhook(
            url=webhook_url,
            secret_token=settings.telegram_webhook_secret,
            allowed_updates=Update.ALL_TYPES,
        )
        logger.info("Telegram bot webhook configured.")


async def stop_bot(app: Application) -> None:
    if app.updater is not None and app.updater.running:
        await app.updater.stop()
    if app.running:
        await app.stop()
    await app.shutdown()
    logger.info("Telegram bot stopped.")
