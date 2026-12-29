"""Shared FastAPI web dependencies: Jinja2 env, session auth, CSRF, flash, and filters."""

from __future__ import annotations

import hmac
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.config import Settings
from app.db.models import AdminUser
from app.domain.dates import (
    compute_days_left,
    derive_display_state,
    format_date_display,
    format_days_label,
)
from app.domain.enums import DerivedState
from app.domain.money import format_minor_amount, minor_to_input_str
from app.domain.phone import format_phone_display
from app.services.auth_service import get_admin_for_session_token
from app.services.settings_service import AppSettingsSnapshot, load_settings

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"

_jinja_env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
templates = Jinja2Templates(env=_jinja_env)

# Register clean template filters.
templates.env.filters["money"] = format_minor_amount
templates.env.filters["money_input"] = minor_to_input_str
templates.env.filters["datefmt"] = lambda d: format_date_display(d) if d else "—"
templates.env.filters["days_label"] = format_days_label
templates.env.filters["phonefmt"] = lambda p: format_phone_display(p) if p else ""

STATE_LABELS: dict[str, tuple[str, str]] = {
    DerivedState.ACTIVE: ("Active", "badge-green"),
    DerivedState.EXPIRING_SOON: ("Expiring Soon", "badge-amber"),
    DerivedState.DUE_TODAY: ("Due Today", "badge-orange"),
    DerivedState.EXPIRED: ("Expired", "badge-red"),
    DerivedState.PAUSED: ("Paused", "badge-slate"),
    DerivedState.CANCELLED: ("Cancelled", "badge-zinc"),
}


def state_badge_info(status_val: str, expiry_date, today, window_days: int = 3) -> dict[str, Any]:
    derived = derive_display_state(status_val, expiry_date, today, expiring_window_days=window_days)
    label, css = STATE_LABELS[derived]
    return {
        "state": str(derived),
        "label": label,
        "css": css,
        "days_left": compute_days_left(expiry_date, today),
    }


templates.env.globals["state_badge_info"] = state_badge_info

FLASH_COOKIE = "tg_rem_flash"


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_clock_dep(request: Request) -> Clock:
    return request.app.state.clock


async def get_db(request: Request):
    async with request.app.state.session_factory() as session:
        yield session


def safe_redirect_path(raw: str | None, fallback: str = "/") -> str:
    if not raw:
        return fallback
    candidate = raw.strip()
    if candidate.startswith("/") and not candidate.startswith("//") and "\\" not in candidate:
        return candidate
    return fallback


def ensure_csrf_cookie(request: Request, response: Response, settings: Settings) -> str:
    token = request.cookies.get(settings.csrf_cookie_name)
    if not token or len(token) < 24:
        token = secrets.token_urlsafe(32)
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=token,
        httponly=False,  # readable by same-origin JS for fetch headers
        samesite="lax",
        secure=settings.is_production,
        path="/",
    )
    return token


def get_or_create_csrf_token(request: Request) -> str:
    settings: Settings = request.app.state.settings
    token = request.cookies.get(settings.csrf_cookie_name)
    if not token or len(token) < 24:
        token = getattr(request.state, "generated_csrf", None)
        if not token:
            token = secrets.token_urlsafe(32)
            request.state.generated_csrf = token
    return token


async def verify_csrf(request: Request) -> None:
    """Validate double-submit CSRF token on all state-changing form/AJAX requests."""
    settings: Settings = request.app.state.settings
    cookie_token = request.cookies.get(settings.csrf_cookie_name) or ""
    header_token = request.headers.get("X-CSRF-Token") or ""
    form_token = ""
    content_type = request.headers.get("content-type", "")
    if "form" in content_type or "multipart" in content_type:
        form = await request.form()
        val = form.get("csrf_token")
        form_token = str(val) if val is not None else ""

    submitted = header_token or form_token
    if not cookie_token or not submitted or not hmac.compare_digest(cookie_token, submitted):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token. Refresh the page and try again.",
        )


def set_flash(response: Response, message: str, kind: str = "success") -> None:
    safe_kind = kind if kind in {"success", "error", "info"} else "info"
    encoded = quote(f"{safe_kind}|{message[:280]}", safe="")
    response.set_cookie(
        key=FLASH_COOKIE,
        value=encoded,
        max_age=30,
        httponly=True,
        samesite="lax",
        path="/",
    )


def pop_flash(request: Request, response: Response) -> dict[str, str] | None:
    raw = request.cookies.get(FLASH_COOKIE)
    if not raw:
        return None
    response.delete_cookie(FLASH_COOKIE, path="/")
    decoded = unquote(raw)
    if "|" not in decoded:
        return None
    kind, msg = decoded.split("|", 1)
    return {"kind": kind, "message": msg}


def redirect_with_flash(
    url: str,
    message: str,
    kind: str = "success",
    *,
    status_code: int = 303,
) -> RedirectResponse:
    resp = RedirectResponse(url=url, status_code=status_code)
    set_flash(resp, message, kind)
    return resp


async def require_admin_optional(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> AdminUser | None:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    token = request.cookies.get(settings.cookie_name)
    user = await get_admin_for_session_token(db, raw_token=token, clock=clock)
    if user is not None:
        await db.commit()
    return user


class LoginRequiredRedirect(Exception):
    """Raised when an unauthenticated browser hits a protected page."""

    def __init__(self, next_url: str) -> None:
        self.next_url = next_url


async def require_admin(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> AdminUser:
    user = await require_admin_optional(request, db)
    if user is None:
        if request.headers.get("accept", "").startswith("application/json"):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Login required.")
        raise LoginRequiredRedirect(next_url=safe_redirect_path(request.url.path))
    return user


async def render_page(
    request: Request,
    template_name: str,
    *,
    db: AsyncSession,
    admin: AdminUser | None = None,
    active_nav: str = "",
    context: dict[str, Any] | None = None,
    status_code: int = 200,
) -> Response:
    settings: Settings = request.app.state.settings
    clock: Clock = request.app.state.clock
    app_settings: AppSettingsSnapshot = await load_settings(db)
    today = clock.today(app_settings.timezone)

    scheduler = getattr(request.app.state, "scheduler", None)
    bot_running = bool(getattr(request.app.state, "bot_running", False))
    csrf_token = get_or_create_csrf_token(request)

    full_ctx: dict[str, Any] = {
        "request": request,
        "admin": admin,
        "active_nav": active_nav,
        "app_settings": app_settings,
        "today": today,
        "csrf_token": csrf_token,
        "bot_running": bot_running,
        "scheduler_running": bool(scheduler and scheduler.running),
        "flash": None,
    }
    if context:
        full_ctx.update(context)

    response = templates.TemplateResponse(request, template_name, full_ctx, status_code=status_code)
    flash = pop_flash(request, response)
    if flash:
        full_ctx["flash"] = flash
        # Re-render once with flash banner included and clear cookie.
        response = templates.TemplateResponse(
            request, template_name, full_ctx, status_code=status_code
        )
        response.delete_cookie(FLASH_COOKIE, path="/")

    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=settings.is_production,
        path="/",
    )
    return response
