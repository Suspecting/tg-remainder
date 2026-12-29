"""Health and readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness check confirming the ASGI process is responsive."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Readiness check verifying database connectivity and runtime subsystems."""
    db_ok = False
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is not None:
        try:
            async with session_factory() as session:
                await session.execute(text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False

    scheduler = getattr(request.app.state, "scheduler", None)
    scheduler_state = "running" if (scheduler is not None and scheduler.running) else "stopped"
    bot_running = bool(getattr(request.app.state, "bot_running", False))

    status_code = 200 if db_ok else 503
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if db_ok else "not_ready",
            "database": "ok" if db_ok else "error",
            "scheduler": scheduler_state,
            "telegram_bot": "running" if bot_running else "stopped",
        },
    )
