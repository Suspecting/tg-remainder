"""Admin login and logout routes with rate limiting and CSRF validation."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.config import Settings
from app.services.auth_service import (
    LoginRateLimiter,
    authenticate_admin,
    create_session,
    revoke_session,
)
from app.web.deps import (
    get_clock_dep,
    get_db,
    get_settings_dep,
    render_page,
    require_admin_optional,
    safe_redirect_path,
    verify_csrf,
)

router = APIRouter(tags=["auth"])


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


@router.get("/login")
async def login_page(
    request: Request,
    next: str = "/",
    db: AsyncSession = Depends(get_db),
):
    existing = await require_admin_optional(request, db)
    if existing is not None:
        return RedirectResponse(url=safe_redirect_path(next), status_code=303)
    return await render_page(
        request,
        "auth/login.html",
        db=db,
        context={"next_url": safe_redirect_path(next), "error": None, "username": ""},
    )


@router.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form("/"),
    csrf_token: str = Form(""),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    _ = csrf_token
    limiter: LoginRateLimiter = request.app.state.login_limiter
    ip = _client_ip(request)
    rate_key = f"{ip}:{username.strip().lower()}"
    target = safe_redirect_path(next)

    if limiter.is_blocked(rate_key):
        return await render_page(
            request,
            "auth/login.html",
            db=db,
            status_code=429,
            context={
                "next_url": target,
                "error": "Too many failed attempts. Please wait a few minutes and try again.",
                "username": username,
            },
        )

    user = await authenticate_admin(
        db, username=username, password=password, clock=clock, ip_address=ip
    )
    if user is None:
        limiter.record_failure(rate_key)
        await db.commit()
        return await render_page(
            request,
            "auth/login.html",
            db=db,
            status_code=401,
            context={
                "next_url": target,
                "error": "Invalid username or password.",
                "username": username,
            },
        )

    limiter.reset(rate_key)
    raw_token = await create_session(
        db,
        admin_user=user,
        clock=clock,
        ttl_hours=settings.session_ttl_hours,
        ip_address=ip,
        user_agent=request.headers.get("user-agent"),
    )
    await db.commit()

    resp = RedirectResponse(url=target, status_code=303)
    resp.set_cookie(
        key=settings.cookie_name,
        value=raw_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        path="/",
    )
    return resp


@router.post("/logout")
async def logout(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    _csrf: None = Depends(verify_csrf),
):
    raw_token = request.cookies.get(settings.cookie_name)
    await revoke_session(db, raw_token)
    await db.commit()
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(settings.cookie_name, path="/")
    return resp


def login_redirect_url(next_url: str) -> str:
    clean = safe_redirect_path(next_url)
    if clean == "/":
        return "/login"
    return f"/login?next={quote(clean, safe='/')}"
