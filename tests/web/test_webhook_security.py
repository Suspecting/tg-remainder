"""Security tests for Telegram webhook dual-secret verification."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

import app.main as main_mod
from app.config import Settings


def test_webhook_rejects_invalid_secrets_and_accepts_valid(tmp_path: Path, monkeypatch) -> None:
    secret = "webhook-secret-token-1234567890"
    fake_bot_app = SimpleNamespace(bot=SimpleNamespace(), process_update=AsyncMock())

    monkeypatch.setattr(main_mod, "build_bot_application", lambda **_kw: fake_bot_app)
    monkeypatch.setattr(main_mod, "start_bot", AsyncMock())
    monkeypatch.setattr(main_mod, "stop_bot", AsyncMock())
    monkeypatch.setattr(main_mod, "PTBTelegramSender", lambda _bot: SimpleNamespace())

    settings = Settings(
        app_env="test",
        secret_key="test-secret-key-at-least-32-chars-long!",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'wh.db'}",
        telegram_enabled=True,
        telegram_bot_token="123456:fake-token",
        telegram_mode="webhook",
        telegram_webhook_url="https://example.com",
        telegram_webhook_secret=secret,
        admin_telegram_ids="1001",
        scheduler_enabled=False,
    )
    app = main_mod.create_app(settings=settings, auto_create_tables=True)

    with TestClient(app) as client:
        # Invalid path secret
        assert (
            client.post(
                "/telegram/webhook/wrong-path",
                headers={"X-Telegram-Bot-Api-Secret-Token": secret},
                json={"update_id": 1},
            ).status_code
            == 403
        )
        # Invalid header secret
        assert (
            client.post(
                f"/telegram/webhook/{secret}",
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-header"},
                json={"update_id": 1},
            ).status_code
            == 403
        )
        # Missing header secret
        assert (
            client.post(
                f"/telegram/webhook/{secret}",
                json={"update_id": 1},
            ).status_code
            == 403
        )
        fake_bot_app.process_update.assert_not_awaited()

        # Valid path + header secrets -> 200 OK and dispatches update
        import app.api.webhook as wh_mod

        monkeypatch.setattr(wh_mod.Update, "de_json", lambda data, _bot: data)
        resp = client.post(
            f"/telegram/webhook/{secret}",
            headers={"X-Telegram-Bot-Api-Secret-Token": secret},
            json={"update_id": 42},
        )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True}
        fake_bot_app.process_update.assert_awaited_once_with({"update_id": 42})
