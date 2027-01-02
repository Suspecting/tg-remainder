"""End-to-end Web Dashboard integration tests: auth, CSRF, XSS, CRUD, extend, undo, webhook."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.fakes import FakeClock, FakeTelegramSender

from app.config import Settings
from app.db.base import Base
from app.db.models import Customer, Payment, Subscription
from app.db.session import create_engine_and_factory
from app.main import create_app
from app.services.auth_service import hash_password
from app.services.plan_service import ensure_default_plans
from app.services.settings_service import ensure_default_settings


def _extract_csrf(html_text: str) -> str:
    match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html_text)
    assert match is not None, "Missing CSRF meta tag"
    return match.group(1)


async def _seed_admin_sync(db_url: str) -> None:
    from app.db.models import AdminUser

    engine, factory = create_engine_and_factory(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as session:
        await ensure_default_plans(session)
        await ensure_default_settings(session)
        session.add(
            AdminUser(
                username="owner",
                password_hash=hash_password("SuperSecret123!"),
                display_name="Owner Admin",
                is_active=True,
            )
        )
        await session.commit()
    await engine.dispose()


async def test_web_full_authenticated_lifecycle_and_security(tmp_path: Path) -> None:
    db_file = tmp_path / "web_test.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    await _seed_admin_sync(db_url)

    settings = Settings(
        app_env="test",
        secret_key="test-secret-key-at-least-32-chars-long!",
        database_url=db_url,
        telegram_enabled=False,
        scheduler_enabled=False,
        admin_telegram_ids="1001",
    )
    sender = FakeTelegramSender()
    clock = FakeClock.at_local(2026, 12, 29, 9, 0)
    app = create_app(
        settings=settings,
        clock=clock,
        telegram_sender=sender,
        auto_create_tables=False,
    )

    with TestClient(app, follow_redirects=False) as client:
        # 1. Health check
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/readyz").status_code == 200

        # 2. Protected route redirects to /login when unauthenticated
        r_unauth = client.get("/")
        assert r_unauth.status_code == 303
        assert r_unauth.headers["location"].startswith("/login")

        # 3. Webhook returns 404 when disabled
        assert client.post("/telegram/webhook/anything", json={}).status_code == 404

        # 4. Login page sets CSRF cookie + rejects missing CSRF on POST
        r_login = client.get("/login")
        assert r_login.status_code == 200
        assert "Content-Security-Policy" in r_login.headers
        csrf = _extract_csrf(r_login.text)
        assert (
            client.post("/login", data={"username": "owner", "password": "wrong"}).status_code
            == 403
        )

        # 5. Wrong password returns 401
        r_bad = client.post(
            "/login",
            data={"username": "owner", "password": "wrong", "csrf_token": csrf},
        )
        assert r_bad.status_code == 401

        # 6. Correct login redirects to /
        r_ok = client.post(
            "/login",
            data={"username": "owner", "password": "SuperSecret123!", "csrf_token": csrf},
        )
        assert r_ok.status_code == 303
        assert r_ok.headers["location"] == "/"

        # 7. Dashboard loads cleanly with collapsible plan sections & NO revenue system
        r_dash = client.get("/")
        assert r_dash.status_code == 200
        assert "Overview" in r_dash.text
        assert "Revenue" not in r_dash.text
        assert "Recent Payments" not in r_dash.text
        for plan_label in ("1 MONTH BOTS", "3 MONTHS BOTS", "6 MONTHS BOTS", "1 YEAR BOTS"):
            assert plan_label in r_dash.text

        # 8. Minimal unified form creates customer + subscription #1 (XSS MUST be escaped)
        assert client.get("/customers/new").status_code == 303
        r_form = client.get("/subscriptions/new")
        assert r_form.status_code == 200
        # Ensure extra fields removed from form
        for removed in ("telegram_user_id", "record_initial_payment", "suppress_reminders"):
            assert f'name="{removed}"' not in r_form.text

        r_sub1 = client.post(
            "/subscriptions/new",
            data={
                "csrf_token": csrf,
                "main_heading": "Rein Bot",
                "plan_id": "1",
                "full_name": "Rahul <script>alert(1)</script>",
                "contact_app": "Telegram",
                "bot_tag": "@tradingbot",
                "account_name": "@rahul_web",
                "expiry_date": "2027-01-01",
                "amount": "499",
                "price_usd": "6",
            },
        )
        assert r_sub1.status_code == 303
        sub_url = r_sub1.headers["location"]
        sub_id = int(sub_url.rsplit("/", 1)[1])

        r_sub_page = client.get(sub_url)
        assert r_sub_page.status_code == 200
        assert "<script>alert(1)</script>" not in r_sub_page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r_sub_page.text

        # 9. Lookup endpoint finds existing customer case-insensitively
        r_lookup = client.get(
            "/subscriptions/lookup-customer",
            params={"name": "  rahul <script>alert(1)</script>  "},
        )
        assert r_lookup.status_code == 200 and r_lookup.json()["found"] is True

        # 9b. Submitting SAME customer name again reuses customer (adds 2nd subscription)
        r_sub2 = client.post(
            "/subscriptions/new",
            data={
                "csrf_token": csrf,
                "plan_id": "1",
                "full_name": "  rahul <script>alert(1)</script>  ",
                "contact_app": "WhatsApp",
                "bot_tag": "@bankbot",
                "account_name": "9876543210",  # infers phone/WA into previously blank fields
                "expiry_date": "2026-12-20",  # already expired date allowed cleanly
                "amount": "300",
            },
        )
        assert r_sub2.status_code == 303

        # 9c. Search matches main_heading, bot_tag, and account_name
        assert "@tradingbot" in client.get("/subscriptions?q=Rein+Bot").text
        assert "@tradingbot" in client.get("/subscriptions?q=rahul_web").text
        assert "@bankbot" in client.get("/subscriptions?q=bankbot").text

        # 9d. Edit validation error preserves typed form values (no 500 MissingGreenlet)
        r_bad_create = client.post(
            "/subscriptions/new",
            data={
                "csrf_token": csrf,
                "main_heading": "Keep Create",
                "plan_id": "1",
                "full_name": "Bad Date User",
                "bot_tag": "@badbot",
                "expiry_date": "not-a-date",
            },
        )
        assert r_bad_create.status_code == 400
        assert "Keep Create" in r_bad_create.text

        r_bad_edit = client.post(
            f"/subscriptions/{sub_id}/edit",
            data={
                "csrf_token": csrf,
                "expected_version": "1",
                "main_heading": "Keep This Heading",
                "plan_id": "1",
                "contact_app": "Telegram",
                "bot_tag": "@keepthisbot",
                "account_name": "@keepacct",
                "expiry_date": "not-a-date",
                "amount": "499",
            },
        )
        assert r_bad_edit.status_code == 400
        assert "Keep This Heading" in r_bad_edit.text
        assert "@keepthisbot" in r_bad_edit.text

        # 10. Live extend preview endpoint
        r_prev = client.get(f"/subscriptions/preview-extend?sub_id={sub_id}&plan_id=1")
        assert r_prev.status_code == 200
        assert r_prev.json()["new_expiry"] == "01 Feb 2027"

        # 11. Extend subscription via Web + verify double-submit idempotency
        r_ext = client.post(
            f"/subscriptions/{sub_id}/extend",
            data={
                "csrf_token": csrf,
                "expected_version": "1",
                "plan_id": "1",
                "amount": "499",
                "idempotency_key": "web_once_1",
            },
        )
        assert r_ext.status_code == 303
        # Replay exact same idempotency_key -> does NOT create a second payment
        r_ext_dup = client.post(
            f"/subscriptions/{sub_id}/extend",
            data={
                "csrf_token": csrf,
                "expected_version": "1",
                "plan_id": "1",
                "amount": "499",
                "idempotency_key": "web_once_1",
            },
        )
        assert r_ext_dup.status_code == 303

        # 12. Send manual Telegram card through injected FakeTelegramSender
        r_send = client.post(
            f"/subscriptions/{sub_id}/send-reminder",
            data={"csrf_token": csrf},
        )
        assert r_send.status_code == 303
        assert len(sender.messages) == 1
        card_html = sender.messages[0].html_text
        assert card_html.startswith("<b>REIN BOT</b>\n")
        assert "<b>Plan:</b> 1 MONTH BOTS" in card_html
        assert "<b>Customer Name:</b>" in card_html
        assert "<b>Contact App:</b> Telegram" in card_html
        assert "<b>Bot Tag:</b> @tradingbot" in card_html
        assert "<b>Account Name:</b> @rahul_web" in card_html
        assert "<b>Renew Date:</b>" in card_html
        assert "<b>Price ₹:</b> ₹499" in card_html
        assert "<b>Price $:</b> $6" in card_html
        assert "<pre>" in card_html

        # 13. All main pages render 200 OK (and /payments returns 404)
        assert client.get("/payments").status_code == 404
        for path in [
            "/customers",
            "/subscriptions",
            "/plans",
            "/notifications",
            "/settings",
            "/imports",
            "/audit",
            "/export/customers",
            "/export/subscriptions",
            "/export/customers.docx",
            "/export/subscriptions.docx",
            "/export/report.docx",
            "/imports/template",
        ]:
            resp = client.get(path)
            assert resp.status_code == 200, f"{path} returned {resp.status_code}"

        # 14. Template preview endpoint validates unknown placeholders
        r_bad_tpl = client.post(
            "/settings/template-preview",
            data={"csrf_token": csrf, "reminder_template": "Bad {nope}"},
        )
        assert r_bad_tpl.status_code == 400

        # 14a. Settings saves expiring_window_days & reflects dynamically on Settings page
        r_set_save = client.post(
            "/settings",
            data={
                "csrf_token": csrf,
                "timezone": "Asia/Kolkata",
                "reminder_hour": "13",
                "reminder_minute": "0",
                "expiring_window_days": "5",
                "remind_3d_enabled": "true",
                "default_currency": "USD",
                "default_country_code": "91",
                "payment_info": "UPI: test@upi",
                "reminder_template": "Hi {name}, {service_name} due {expiry_date}",
                "digest_threshold": "10",
                "backup_retention_days": "30",
            },
        )
        assert r_set_save.status_code == 303
        r_set_page = client.get("/settings")
        assert "Send reminder 5 day(s) before expiry (Primary)" in r_set_page.text
        assert 'id="timezone-options"' in r_set_page.text
        assert 'value="USD"' in client.get("/plans").text

        # 14b. Change admin username & password via /settings/account
        assert 'action="/settings/account"' in client.get("/settings").text
        r_bad_pw = client.post(
            "/settings/account",
            data={
                "csrf_token": csrf,
                "new_username": "owner2",
                "current_password": "wrong-password",
                "new_password": "NewStrongPass99",
                "confirm_password": "NewStrongPass99",
            },
        )
        assert r_bad_pw.status_code == 303
        assert "incorrect" in r_bad_pw.headers.get("set-cookie", "").lower()

        r_acct = client.post(
            "/settings/account",
            data={
                "csrf_token": csrf,
                "new_username": "owner2",
                "current_password": "SuperSecret123!",
                "new_password": "NewStrongPass99",
                "confirm_password": "NewStrongPass99",
            },
        )
        assert r_acct.status_code == 303
        assert "owner2" in r_acct.headers.get("set-cookie", "")

        # 15. Logout destroys session; old login fails and new login works
        assert client.post("/logout", data={"csrf_token": csrf}).status_code == 303
        assert client.get("/").status_code == 303

        r_old = client.post(
            "/login",
            data={"csrf_token": csrf, "username": "owner", "password": "SuperSecret123!"},
        )
        assert r_old.status_code == 401
        r_new = client.post(
            "/login",
            data={"csrf_token": csrf, "username": "owner2", "password": "NewStrongPass99"},
        )
        assert r_new.status_code == 303 and r_new.headers["location"] == "/"

    # Verify final DB state: 1 reused customer, TG inferred on #1, phone inferred on #2
    engine, factory = create_engine_and_factory(db_url)
    async with factory() as session:
        custs = list((await session.scalars(select(Customer))).all())
        assert len(custs) == 1
        assert custs[0].telegram_username == "rahul_web"
        assert custs[0].phone == "919876543210"
        assert len((await session.scalars(select(Subscription))).all()) == 2
        assert len((await session.scalars(select(Payment))).all()) == 1
    await engine.dispose()
