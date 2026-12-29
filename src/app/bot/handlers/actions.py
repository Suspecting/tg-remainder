"""Inline button callback handlers (extend, base-choice, undo, snooze, pause, paginate)."""

from __future__ import annotations

import html

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from app.bot.auth import verify_admin
from app.bot.callbacks import (
    cb_extend,
    cb_home,
    cb_pause_confirm,
    cb_undo_confirm,
    cb_undo_prompt,
    cb_view,
    parse_callback,
)
from app.bot.formatters import format_subscription_list_page, to_inline_keyboard
from app.bot.handlers.commands import build_start_menu
from app.db.models import Payment
from app.domain.dates import format_date_display
from app.domain.enums import (
    ActorType,
    ExtendBaseMode,
    PaymentSource,
    ReminderType,
    SubscriptionStatus,
)
from app.domain.errors import (
    ConflictError,
    NotFoundError,
    ReversalNotAllowedError,
    ValidationDomainError,
)
from app.domain.money import format_minor_amount
from app.services.notification_service import build_subscription_card_payload
from app.services.payment_service import reverse_payment
from app.services.plan_service import list_plans
from app.services.settings_service import load_settings
from app.services.subscription_service import (
    change_subscription_status,
    extend_subscription,
    get_subscription_detail,
    list_subscriptions,
    preview_extension,
    snooze_subscription,
)


async def _safe_edit(query, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await query.edit_message_text(
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def _render_fresh_card(runtime, sub_id: int) -> tuple[str, InlineKeyboardMarkup]:
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        plans = await list_plans(session, tg_buttons_only=True)
        sub = await get_subscription_detail(session, sub_id)
        card_html, _copy_msg, buttons = build_subscription_card_payload(
            sub=sub,
            plans=plans,
            settings=settings,
            today=today,
            reminder_type=ReminderType.MANUAL,
        )
        return card_html, to_inline_keyboard(buttons)


async def handle_callback_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    runtime = await verify_admin(update, context, f"cb:{query.data}")
    if runtime is None:
        return

    parsed = parse_callback(query.data)
    if parsed.action == "noop":
        await query.answer()
        return
    if parsed.action == "invalid":
        await query.answer("Invalid or expired button.", show_alert=True)
        return

    if parsed.action == "home":
        text, kb = await build_start_menu(runtime)
        await query.answer()
        await _safe_edit(query, text, kb)
        return

    admin_actor = f"tg:{update.effective_user.id}"

    # --- Pagination list callbacks ---
    if parsed.action == "ls":
        filter_key, page_str = parsed.args
        filter_map = {
            "ex3": ("expiring_incl_today", "Expiring Soon"),
            "exp": ("expired", "Expired Subscriptions"),
            "tod": ("due_today", "Expiring Today"),
            "all": ("all", "All Subscriptions"),
        }
        state_filter, title = filter_map[filter_key]
        async with runtime.session_factory() as session:
            settings = await load_settings(session)
            today = runtime.clock.today(settings.timezone)
            subs = await list_subscriptions(
                session,
                today=today,
                state_filter=state_filter,
                expiring_window_days=settings.expiring_window_days,
            )
        text, kb = format_subscription_list_page(
            title=title,
            filter_key=filter_key,
            subs=subs,
            today=today,
            page=int(page_str),
        )
        await query.answer()
        await _safe_edit(query, text, kb)
        return

    # --- View / refresh card ---
    if parsed.action == "vw":
        sub_id = int(parsed.args[0])
        try:
            card_html, kb = await _render_fresh_card(runtime, sub_id)
        except NotFoundError:
            await query.answer("Subscription not found.", show_alert=True)
            return
        await query.answer()
        await _safe_edit(query, card_html, kb)
        return

    # --- Resend copyable message ---
    if parsed.action == "cp":
        sub_id = int(parsed.args[0])
        try:
            card_html, kb = await _render_fresh_card(runtime, sub_id)
        except NotFoundError:
            await query.answer("Subscription not found.", show_alert=True)
            return
        await query.answer("Copyable message ready!")
        await query.message.reply_text(
            card_html,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
            disable_web_page_preview=True,
        )
        return

    # --- Expired base-date prompt ---
    if parsed.action == "eb":
        sub_id, plan_id, ver = (int(a) for a in parsed.args)
        async with runtime.session_factory() as session:
            settings = await load_settings(session)
            today = runtime.clock.today(settings.timezone)
            try:
                p_today = await preview_extension(
                    session,
                    subscription_id=sub_id,
                    today=today,
                    plan_id=plan_id,
                    base_mode=ExtendBaseMode.TODAY,
                    preserve_billing_day=settings.preserve_billing_day,
                )
                p_old = await preview_extension(
                    session,
                    subscription_id=sub_id,
                    today=today,
                    plan_id=plan_id,
                    base_mode=ExtendBaseMode.OLD_EXPIRY,
                    preserve_billing_day=settings.preserve_billing_day,
                )
            except NotFoundError:
                await query.answer("Subscription or plan not found.", show_alert=True)
                return

        amt = format_minor_amount(p_today.applied_amount_minor, p_today.currency)
        text = (
            f"📅 <b>Expired Subscription — Choose Renewal Start</b>\n\n"
            f"Plan: <b>{html.escape(p_today.plan_name)}</b> ({html.escape(amt)})\n"
            f"Old Expiry: <b>{html.escape(format_date_display(p_today.current_expiry_date))}</b>\n"
            f"Today: <b>{html.escape(format_date_display(today))}</b>\n\n"
            f"• <b>From Today:</b> → {html.escape(format_date_display(p_today.new_expiry_date))}\n"
            f"• <b>From Old Expiry:</b> → {html.escape(format_date_display(p_old.new_expiry_date))}"
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        f"From Today (→ {format_date_display(p_today.new_expiry_date)})",
                        callback_data=cb_extend(sub_id, plan_id, ver, "t"),
                    )
                ],
                [
                    InlineKeyboardButton(
                        f"From Old Expiry (→ {format_date_display(p_old.new_expiry_date)})",
                        callback_data=cb_extend(sub_id, plan_id, ver, "o"),
                    )
                ],
                [
                    InlineKeyboardButton("⬅ Back to Card", callback_data=cb_view(sub_id)),
                    InlineKeyboardButton("🏠 Menu", callback_data=cb_home()),
                ],
            ]
        )
        await query.answer()
        await _safe_edit(query, text, kb)
        return

    # --- Execute standard extension ---
    if parsed.action == "ex":
        sub_id, plan_id, expected_ver = (int(a) for a in parsed.args[:3])
        mode_code = parsed.args[3]
        base_mode_map = {
            "c": None,
            "t": ExtendBaseMode.TODAY,
            "o": ExtendBaseMode.OLD_EXPIRY,
        }
        idem_key = f"tg_cb:{query.id}"
        async with runtime.session_factory() as session:
            settings = await load_settings(session)
            try:
                result = await extend_subscription(
                    session,
                    subscription_id=sub_id,
                    expected_version=expected_ver,
                    clock=runtime.clock,
                    timezone=settings.timezone,
                    plan_id=plan_id,
                    base_mode=base_mode_map[mode_code],
                    preserve_billing_day=settings.preserve_billing_day,
                    source=PaymentSource.TELEGRAM_BOT,
                    idempotency_key=idem_key,
                    actor_type=ActorType.TELEGRAM_ADMIN,
                    actor_id=admin_actor,
                )
                await session.commit()
            except ConflictError:
                await session.rollback()
                await query.answer("Already updated — refreshing card.", show_alert=True)
                try:
                    card_html, kb = await _render_fresh_card(runtime, sub_id)
                    await _safe_edit(query, card_html, kb)
                except NotFoundError:
                    pass
                return
            except ValidationDomainError as exc:
                await session.rollback()
                await query.answer(exc.message[:190], show_alert=True)
                return
            except NotFoundError as exc:
                await session.rollback()
                await query.answer(exc.message[:190], show_alert=True)
                return

        sub = result.subscription
        pay = result.payment
        heading = (
            "Already Extended (no duplicate)"
            if result.already_applied
            else "Subscription Extended!"
        )
        heading_line = (
            f"<b>{html.escape(sub.main_heading.strip().upper())}</b>\n"
            if sub.main_heading and sub.main_heading.strip()
            else ""
        )
        text = (
            f"{heading_line}"
            f"✅ <b>{heading}</b>\n\n"
            f"👤 <b>Customer Name:</b> {html.escape(sub.customer.full_name)}\n"
            f"🤖 <b>Bot Tag:</b> {html.escape(sub.bot_tag or sub.service_name)}\n"
            f"📅 <b>Renew Date:</b> {html.escape(format_date_display(pay.previous_expiry_date))} "
            f"→ <b>{html.escape(format_date_display(pay.new_expiry_date))}</b>\n"
            f"🗄 Synced to Database &amp; Web Dashboard."
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("↩️ Undo", callback_data=cb_undo_prompt(pay.id)),
                    InlineKeyboardButton("View Card", callback_data=cb_view(sub.id)),
                ],
                [InlineKeyboardButton("⬅ Back to Menu", callback_data=cb_home())],
            ]
        )
        await query.answer("Extended!" if not result.already_applied else "Already extended.")
        await _safe_edit(query, text, kb)
        return

    # --- Undo confirmation prompt & execution ---
    if parsed.action == "un":
        pay_id = int(parsed.args[0])
        sub_id_for_back: int | None = None
        async with runtime.session_factory() as session:
            pay_row = await session.get(Payment, pay_id)
            if pay_row is not None:
                sub_id_for_back = pay_row.subscription_id
        text = (
            "↩️ <b>Undo Last Extension?</b>\n\n"
            "This will restore the previous renew date."
        )
        nav_row: list[InlineKeyboardButton] = []
        if sub_id_for_back is not None:
            nav_row.append(
                InlineKeyboardButton("⬅ Back to Card", callback_data=cb_view(sub_id_for_back))
            )
        nav_row.append(InlineKeyboardButton("🏠 Menu", callback_data=cb_home()))
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("Confirm Undo", callback_data=cb_undo_confirm(pay_id))],
                nav_row,
            ]
        )
        await query.answer()
        await _safe_edit(query, text, kb)
        return

    if parsed.action == "uc":
        pay_id = int(parsed.args[0])
        async with runtime.session_factory() as session:
            try:
                pay = await reverse_payment(
                    session,
                    payment_id=pay_id,
                    clock=runtime.clock,
                    reason="Undone via Telegram bot",
                    actor_type=ActorType.TELEGRAM_ADMIN,
                    actor_id=admin_actor,
                )
                await session.commit()
            except (ReversalNotAllowedError, NotFoundError) as exc:
                await session.rollback()
                await query.answer(exc.message[:190], show_alert=True)
                return

        restored_str = html.escape(format_date_display(pay.previous_expiry_date))
        text = (
            f"↩️ <b>Extension Undone</b>\n\n"
            f"Renew date restored to <b>{restored_str}</b>."
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "⬅ Back to Card", callback_data=cb_view(pay.subscription_id)
                    ),
                    InlineKeyboardButton("🏠 Menu", callback_data=cb_home()),
                ]
            ]
        )
        await query.answer("Reversed & restored!")
        await _safe_edit(query, text, kb)
        return

    # --- Snooze ---
    if parsed.action == "sn":
        sub_id, days = int(parsed.args[0]), int(parsed.args[1])
        async with runtime.session_factory() as session:
            settings = await load_settings(session)
            today = runtime.clock.today(settings.timezone)
            try:
                sub = await snooze_subscription(
                    session,
                    subscription_id=sub_id,
                    days=days,
                    today=today,
                    actor_type=ActorType.TELEGRAM_ADMIN,
                    actor_id=admin_actor,
                )
                await session.commit()
            except (NotFoundError, ValidationDomainError) as exc:
                await session.rollback()
                await query.answer(exc.message[:190], show_alert=True)
                return
        until = format_date_display(sub.snoozed_until) if sub.snoozed_until else "tomorrow"
        await query.answer(f"Snoozed until {until}")
        await _safe_edit(
            query,
            f"😴 <b>Reminder Snoozed</b>\n\n"
            f"<b>{html.escape(sub.customer.full_name)}</b> — {html.escape(sub.service_name)}\n"
            f"Next reminder check allowed on: <b>{html.escape(until)}</b>.",
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("⬅ Back to Card", callback_data=cb_view(sub.id)),
                        InlineKeyboardButton("🏠 Menu", callback_data=cb_home()),
                    ]
                ]
            ),
        )
        return

    # --- Pause / Resume ---
    if parsed.action == "pa":
        sub_id, ver = int(parsed.args[0]), int(parsed.args[1])
        await query.answer()
        await _safe_edit(
            query,
            f"⏸ <b>Pause subscription #{sub_id}?</b>\nReminders will stop until resumed.",
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "Confirm Pause", callback_data=cb_pause_confirm(sub_id, ver)
                        )
                    ],
                    [
                        InlineKeyboardButton("⬅ Back to Card", callback_data=cb_view(sub_id)),
                        InlineKeyboardButton("🏠 Menu", callback_data=cb_home()),
                    ],
                ]
            ),
        )
        return

    if parsed.action in {"pc", "rs"}:
        sub_id, ver = int(parsed.args[0]), int(parsed.args[1])
        target_status = (
            SubscriptionStatus.PAUSED if parsed.action == "pc" else SubscriptionStatus.ACTIVE
        )
        async with runtime.session_factory() as session:
            try:
                await change_subscription_status(
                    session,
                    subscription_id=sub_id,
                    new_status=target_status,
                    expected_version=ver,
                    actor_type=ActorType.TELEGRAM_ADMIN,
                    actor_id=admin_actor,
                )
                await session.commit()
            except (ConflictError, NotFoundError) as exc:
                await session.rollback()
                await query.answer(exc.message[:190], show_alert=True)
                return
        await query.answer("Updated!")
        card_html, kb = await _render_fresh_card(runtime, sub_id)
        await _safe_edit(query, card_html, kb)
