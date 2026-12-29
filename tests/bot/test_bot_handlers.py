"""Bot handler security & action tests (allowlist, double-tap, expired prompt, undo)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

from tests.fakes import FakeClock

from app.bot.callbacks import cb_extend, cb_extend_base_prompt, cb_undo_confirm
from app.bot.context import BOT_RUNTIME_KEY, BotRuntime
from app.bot.handlers.actions import handle_callback_action
from app.bot.handlers.commands import cmd_stats
from app.bot.handlers.custom_ext import parse_custom_duration
from app.services.customer_service import create_customer
from app.services.plan_service import get_plan_by_code, update_plan
from app.services.subscription_service import create_subscription, get_subscription_detail


def _make_update(*, user_id: int, data: str | None = None, query_id: str = "q1"):
    query = None
    message = SimpleNamespace(reply_text=AsyncMock())
    if data is not None:
        query = SimpleNamespace(
            id=query_id,
            data=data,
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
            message=message,
        )
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, username=f"user{user_id}"),
        callback_query=query,
        message=message,
    )


def _make_context(runtime: BotRuntime):
    return SimpleNamespace(bot_data={BOT_RUNTIME_KEY: runtime}, user_data={}, args=[])


async def test_unauthorized_user_blocked_on_command_and_callback(
    db_factory, fake_clock: FakeClock
) -> None:
    runtime = BotRuntime(
        session_factory=db_factory,
        admin_ids=frozenset({999}),
        notify_ids=frozenset({999}),
        clock=fake_clock,
    )
    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        cust = await create_customer(session, full_name="Secret User")
        sub = await create_subscription(
            session,
            customer_id=cust.id,
            service_name="Private Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2027, 1, 1),
        )
        await session.commit()

    ctx = _make_context(runtime)
    upd_cmd = _make_update(user_id=123)
    await cmd_stats(upd_cmd, ctx)
    upd_cmd.message.reply_text.assert_not_awaited()

    upd_cb = _make_update(user_id=123, data=cb_extend(sub.id, plan.id, 1, "c"))
    await handle_callback_action(upd_cb, ctx)
    upd_cb.callback_query.edit_message_text.assert_not_awaited()

    async with db_factory() as session:
        fresh = await get_subscription_detail(session, sub.id)
        assert fresh.expiry_date == date(2027, 1, 1)
        assert fresh.version == 1


async def test_authorized_extend_double_tap_and_undo(db_factory, fake_clock: FakeClock) -> None:
    runtime = BotRuntime(
        session_factory=db_factory,
        admin_ids=frozenset({999}),
        notify_ids=frozenset({999}),
        clock=fake_clock,
    )
    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        await update_plan(
            session,
            plan.id,
            name=plan.name,
            duration_months=1,
            duration_days=0,
            default_amount_minor=49900,
        )
        cust = await create_customer(session, full_name="Rahul")
        sub = await create_subscription(
            session,
            customer_id=cust.id,
            service_name="Signal Bot",
            plan_id=plan.id,
            start_date=date(2026, 12, 1),
            expiry_date=date(2027, 1, 1),
            amount_minor=49900,
        )
        await session.commit()

    ctx = _make_context(runtime)
    # Tap 1 extends 2027-01-01 -> 2027-02-01
    u1 = _make_update(user_id=999, data=cb_extend(sub.id, plan.id, 1, "c"), query_id="q1")
    await handle_callback_action(u1, ctx)
    assert "Subscription Extended!" in u1.callback_query.edit_message_text.call_args.kwargs["text"]

    # Tap 2 with stale version=1 MUST NOT double-extend
    u2 = _make_update(user_id=999, data=cb_extend(sub.id, plan.id, 1, "c"), query_id="q2")
    await handle_callback_action(u2, ctx)
    async with db_factory() as session:
        fresh = await get_subscription_detail(session, sub.id)
        assert fresh.expiry_date == date(2027, 2, 1)
        assert len(fresh.payments) == 1
        pay_id = fresh.payments[0].id

    # Undo reverses payment & restores 2027-01-01
    u3 = _make_update(user_id=999, data=cb_undo_confirm(pay_id), query_id="q3")
    await handle_callback_action(u3, ctx)
    async with db_factory() as session:
        fresh = await get_subscription_detail(session, sub.id)
        assert fresh.expiry_date == date(2027, 1, 1)


async def test_expired_base_date_prompt_and_custom_duration(
    db_factory, fake_clock: FakeClock
) -> None:
    assert parse_custom_duration("2m") == (2, 0)
    assert parse_custom_duration("15d") == (0, 15)
    assert parse_custom_duration("1m 10d") == (1, 10)
    assert parse_custom_duration("3") == (3, 0)

    runtime = BotRuntime(
        session_factory=db_factory,
        admin_ids=frozenset({999}),
        notify_ids=frozenset({999}),
        clock=fake_clock,
    )
    async with db_factory() as session:
        plan = await get_plan_by_code(session, "1m")
        assert plan is not None
        cust = await create_customer(session, full_name="Expired User")
        sub = await create_subscription(
            session,
            customer_id=cust.id,
            service_name="Old Bot",
            plan_id=plan.id,
            start_date=date(2026, 11, 1),
            expiry_date=date(2026, 12, 1),
        )
        await session.commit()

    ctx = _make_context(runtime)
    upd = _make_update(user_id=999, data=cb_extend_base_prompt(sub.id, plan.id, 1))
    await handle_callback_action(upd, ctx)
    rendered = upd.callback_query.edit_message_text.call_args.kwargs["text"]
    assert "From Today" in rendered and "From Old Expiry" in rendered
    assert "29 Jan 2027" in rendered
    assert "01 Jan 2027" in rendered


async def test_settings_command_and_template_switch(db_factory, fake_clock: FakeClock) -> None:
    from app.bot.handlers.settings_flow import cmd_settings, settings_template_cb, st_pay_save
    from app.defaults import DEFAULT_TEMPLATE_HINGLISH
    from app.services.settings_service import load_settings

    runtime = BotRuntime(
        session_factory=db_factory,
        admin_ids=frozenset({999}),
        notify_ids=frozenset({999}),
        clock=fake_clock,
    )
    ctx = _make_context(runtime)

    upd_view = _make_update(user_id=999)
    await cmd_settings(upd_view, ctx)
    assert "Bot &amp; Reminder Settings" in upd_view.message.reply_text.call_args.args[0]

    upd_hi = _make_update(user_id=999, data="st:hi")
    await settings_template_cb(upd_hi, ctx)
    async with db_factory() as session:
        assert (await load_settings(session)).reminder_template == DEFAULT_TEMPLATE_HINGLISH

    upd_pay = _make_update(user_id=999)
    upd_pay.message.text = "UPI: myshop@upi"
    await st_pay_save(upd_pay, ctx)
    async with db_factory() as session:
        assert (await load_settings(session)).payment_info == "UPI: myshop@upi"


async def test_chatid_returns_only_caller_and_chat_ids(db_factory, fake_clock: FakeClock) -> None:
    from app.bot.handlers.commands import cmd_chatid

    upd = _make_update(user_id=777)
    upd.effective_chat = SimpleNamespace(id=-1001234567890, type="supergroup")
    ctx = _make_context(
        BotRuntime(
            session_factory=db_factory,
            admin_ids=frozenset({999}),
            notify_ids=frozenset({999}),
            clock=fake_clock,
        )
    )
    await cmd_chatid(upd, ctx)
    text = upd.message.reply_text.call_args.args[0]
    assert "-1001234567890" in text
    assert "777" in text


async def test_home_back_button_renders_main_menu_and_undo_has_back(
    db_factory, fake_clock: FakeClock
) -> None:
    runtime = BotRuntime(
        session_factory=db_factory,
        admin_ids=frozenset({999}),
        notify_ids=frozenset({999}),
        clock=fake_clock,
    )
    ctx = _make_context(runtime)

    upd_home = _make_update(user_id=999, data="home")
    await handle_callback_action(upd_home, ctx)
    text = upd_home.callback_query.edit_message_text.call_args.kwargs["text"]
    assert "Subscription Overview" in text
    kb = upd_home.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
    all_cb = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "ls:ex3:1" in all_cb and "st:view" in all_cb

    upd_undo = _make_update(user_id=999, data="un:1")
    await handle_callback_action(upd_undo, ctx)
    ukb = upd_undo.callback_query.edit_message_text.call_args.kwargs["reply_markup"]
    undo_cbs = [b.callback_data for row in ukb.inline_keyboard for b in row]
    assert "uc:1" in undo_cbs and "home" in undo_cbs
