"""FastAPI application factory unifying Web Dashboard, Telegram Bot, and Scheduler."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.health import router as health_router
from app.api.webhook import router as webhook_router
from app.bot.app import build_bot_application, start_bot, stop_bot
from app.bot.context import get_runtime
from app.bot.formatters import PTBTelegramSender
from app.clock import Clock, SystemClock
from app.config import Settings, get_settings
from app.db.base import Base
from app.db.session import create_engine_and_factory
from app.scheduler.jobs import ReminderScheduler
from app.services.auth_service import LoginRateLimiter
from app.services.plan_service import ensure_default_plans
from app.services.settings_service import ensure_default_settings
from app.web.deps import STATIC_DIR, LoginRequiredRedirect
from app.web.routes.audit import router as audit_router
from app.web.routes.auth import login_redirect_url
from app.web.routes.auth import router as auth_router
from app.web.routes.customers import router as customers_router
from app.web.routes.dashboard import router as dashboard_router
from app.web.routes.imports import router as imports_router
from app.web.routes.notifications import router as notifications_router
from app.web.routes.payments import router as payments_router
from app.web.routes.plans import router as plans_router
from app.web.routes.settings import router as settings_router
from app.web.routes.subscriptions import router as subscriptions_router
from app.web.routes.telegram_access import router as telegram_access_router

logger = logging.getLogger(__name__)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    # Prevent verbose HTTP client logs from accidentally exposing bot token in URLs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def create_app(
    *,
    settings: Settings | None = None,
    clock: Clock | None = None,
    telegram_sender=None,
    auto_create_tables: bool = False,
) -> FastAPI:
    cfg = settings or get_settings()
    _configure_logging(cfg.log_level)
    app_clock = clock or SystemClock()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine, session_factory = create_engine_and_factory(cfg.database_url)
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.settings = cfg
        app.state.clock = app_clock
        app.state.login_limiter = LoginRateLimiter()
        app.state.bot_app = None
        app.state.bot_running = False
        app.state.telegram_sender = telegram_sender
        app.state.scheduler = None

        if auto_create_tables:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

        # Ensure default plans and settings exist (never overwrites admin edits).
        try:
            async with session_factory() as session:
                await ensure_default_plans(session)
                await ensure_default_settings(session)
                await session.commit()
        except Exception:
            logger.exception(
                "Could not seed defaults at startup — run 'alembic upgrade head' first."
            )

        if cfg.telegram_enabled:
            try:
                bot_app = build_bot_application(
                    settings=cfg, session_factory=session_factory, clock=app_clock
                )
                await start_bot(bot_app, cfg)
                app.state.bot_app = bot_app
                app.state.bot_running = True
                app.state.telegram_sender = PTBTelegramSender(bot_app.bot)
            except Exception:
                logger.exception("Failed starting Telegram bot; web dashboard remains available.")

        if cfg.scheduler_enabled:
            scheduler = ReminderScheduler(
                session_factory=session_factory,
                sender=app.state.telegram_sender,
                recipient_chat_ids=cfg.notify_id_set,
                clock=app_clock,
            )
            await scheduler.start()
            app.state.scheduler = scheduler
            if app.state.bot_app is not None:
                get_runtime(app.state.bot_app).on_schedule_change = scheduler.reschedule

        try:
            yield
        finally:
            if app.state.scheduler is not None:
                app.state.scheduler.shutdown()
            if app.state.bot_app is not None:
                await stop_bot(app.state.bot_app)
                app.state.bot_running = False
            await engine.dispose()

    app = FastAPI(
        title="TG Reminder",
        version=__version__,
        docs_url=None if cfg.is_production else "/docs",
        redoc_url=None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "script-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'",
        )
        return response

    @app.exception_handler(LoginRequiredRedirect)
    async def handle_login_redirect(_request: Request, exc: LoginRequiredRedirect):
        return RedirectResponse(url=login_redirect_url(exc.next_url), status_code=303)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    app.include_router(health_router)
    app.include_router(webhook_router)
    app.include_router(auth_router)
    app.include_router(dashboard_router)
    app.include_router(customers_router)
    app.include_router(subscriptions_router)
    app.include_router(plans_router)
    app.include_router(payments_router)
    app.include_router(notifications_router)
    app.include_router(telegram_access_router)
    app.include_router(settings_router)
    app.include_router(imports_router)
    app.include_router(audit_router)
    return app


def get_app() -> FastAPI:
    return create_app()
