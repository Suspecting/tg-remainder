"""Runtime dependency container stored in python-telegram-bot application.bot_data."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telegram.ext import Application

from app.clock import Clock

BOT_RUNTIME_KEY = "tg_remainder_runtime"


@dataclass(slots=True)
class BotRuntime:
    session_factory: async_sessionmaker[AsyncSession]
    admin_ids: frozenset[int]
    notify_ids: frozenset[int]
    clock: Clock
    on_schedule_change: Callable[[], Awaitable[None]] | None = None


def get_runtime(app_or_context) -> BotRuntime:
    bot_data = getattr(app_or_context, "bot_data", None)
    if bot_data is None:
        raise RuntimeError("Missing bot_data context.")
    runtime = bot_data.get(BOT_RUNTIME_KEY)
    if not isinstance(runtime, BotRuntime):
        raise RuntimeError("BotRuntime not initialized in bot_data.")
    return runtime


def attach_runtime(application: Application, runtime: BotRuntime) -> None:
    application.bot_data[BOT_RUNTIME_KEY] = runtime
