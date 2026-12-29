"""Telegram webhook receiver with dual path + header constant-time secret verification."""

from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, Header, HTTPException, Request, status
from telegram import Update

logger = logging.getLogger(__name__)
router = APIRouter(tags=["telegram-webhook"])


@router.post("/telegram/webhook/{path_secret}")
async def telegram_webhook(
    path_secret: str,
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, bool]:
    settings = request.app.state.settings
    bot_app = getattr(request.app.state, "bot_app", None)
    if not settings.telegram_enabled or settings.telegram_mode != "webhook" or bot_app is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook disabled.")

    expected = settings.telegram_webhook_secret
    header_val = x_telegram_bot_api_secret_token or ""
    if not (
        hmac.compare_digest(path_secret, expected)
        and hmac.compare_digest(header_val, expected)
    ):
        logger.warning("Rejected Telegram webhook with invalid secret token.")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden.")

    payload = await request.json()
    update = Update.de_json(payload, bot_app.bot)
    await bot_app.process_update(update)
    return {"ok": True}
