"""Custom extension ConversationHandler entered from inline button cm:<sub_id>:<ver>."""

from __future__ import annotations

import html
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from app.bot.auth import verify_admin
from app.bot.callbacks import cb_home, cb_undo_prompt, cb_view, parse_callback
from app.bot.handlers.commands import cmd_cancel
from app.domain.dates import format_date_display
from app.domain.enums import ActorType, ExtendBaseMode, PaymentSource
from app.domain.errors import ConflictError, NotFoundError, ValidationDomainError
from app.domain.money import parse_amount_to_minor
from app.services.settings_service import load_settings
from app.services.subscription_service import (
    extend_subscription,
    get_subscription_detail,
    preview_extension,
)

CE_DUR, CE_AMOUNT, CE_BASE, CE_CONFIRM = range(4)

_MONTHS_RE = re.compile(r"(\d+)\s*m", re.IGNORECASE)
_DAYS_RE = re.compile(r"(\d+)\s*d", re.IGNORECASE)


def parse_custom_duration(raw: str) -> tuple[int, int]:
    """Parse strings like '2m', '15d', '1m 10d', or bare integer '2' (months)."""
    text = raw.strip()
    if text.isdigit():
        months = int(text)
        if months <= 0:
            raise ValueError("Duration must be positive.")
        return months, 0
    m_match = _MONTHS_RE.search(text)
    d_match = _DAYS_RE.search(text)
    months = int(m_match.group(1)) if m_match else 0
    days = int(d_match.group(1)) if d_match else 0
    if months <= 0 and days <= 0:
        raise ValueError("Use formats like '2m', '15d', or '1m 10d'.")
    return months, days


async def ce_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, f"cb:{query.data}")
    if runtime is None:
        return ConversationHandler.END
    parsed = parse_callback(query.data)
    if parsed.action != "cm":
        await query.answer("Invalid button.", show_alert=True)
        return ConversationHandler.END

    sub_id, ver = int(parsed.args[0]), int(parsed.args[1])
    context.user_data["custom_ext"] = {"sub_id": sub_id, "version": ver}
    await query.answer()
    await query.message.reply_text(
        f"🛠 <b>Custom Extend — Subscription #{sub_id}</b>\n\n"
        "Enter duration (e.g. <code>2m</code>, <code>15d</code>, <code>1m 10d</code>) or /cancel:",
        parse_mode=ParseMode.HTML,
    )
    return CE_DUR


async def ce_duration(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "ce:duration")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    try:
        months, days = parse_custom_duration(update.message.text or "")
    except ValueError as exc:
        await update.message.reply_text(f"{exc} Try again (or /cancel):")
        return CE_DUR
    flow = context.user_data["custom_ext"]
    flow["months"] = months
    flow["days"] = days
    flow["amount_minor"] = None
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        try:
            sub = await get_subscription_detail(session, flow["sub_id"])
        except NotFoundError:
            await update.message.reply_text("Subscription not found. Cancelled.")
            return ConversationHandler.END

    flow["currency"] = sub.currency
    if sub.expiry_date < today:
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("From Today", callback_data="cebase:today")],
                [InlineKeyboardButton("From Old Expiry", callback_data="cebase:old_expiry")],
            ]
        )
        await update.message.reply_text(
            "Subscription is expired. Choose renewal start date:", reply_markup=kb
        )
        return CE_BASE

    flow["base_mode"] = None
    return await _send_confirm(runtime, update, flow)


async def ce_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "ce:amount")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    try:
        amount_minor = parse_amount_to_minor(update.message.text or "")
    except ValueError as exc:
        await update.message.reply_text(f"{exc} Try again (or /cancel):")
        return CE_AMOUNT

    flow = context.user_data["custom_ext"]
    flow["amount_minor"] = amount_minor
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        try:
            sub = await get_subscription_detail(session, flow["sub_id"])
        except NotFoundError:
            await update.message.reply_text("Subscription not found. Cancelled.")
            return ConversationHandler.END

    flow["currency"] = sub.currency
    if sub.expiry_date < today:
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("From Today", callback_data="cebase:today")],
                [InlineKeyboardButton("From Old Expiry", callback_data="cebase:old_expiry")],
            ]
        )
        await update.message.reply_text(
            "Subscription is expired. Choose renewal start date:", reply_markup=kb
        )
        return CE_BASE

    flow["base_mode"] = None
    return await _send_confirm(runtime, update, flow)


async def ce_base_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, "ce:base")
    if runtime is None:
        return ConversationHandler.END
    await query.answer()
    mode = (query.data or "").split(":")[1]
    flow = context.user_data["custom_ext"]
    flow["base_mode"] = mode
    return await _send_confirm(runtime, update, flow, edit_query=query)


async def _send_confirm(runtime, update: Update, flow: dict, edit_query=None) -> int:
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        preview = await preview_extension(
            session,
            subscription_id=flow["sub_id"],
            today=today,
            custom_months=flow["months"],
            custom_days=flow["days"],
            amount_minor=flow["amount_minor"],
            base_mode=flow.get("base_mode"),
            preserve_billing_day=settings.preserve_billing_day,
        )
    text = (
        f"<b>Confirm Custom Extension</b>\n\n"
        f"Duration: <b>{html.escape(preview.plan_name)}</b>\n"
        f"Renew Date: {html.escape(format_date_display(preview.current_expiry_date))} → "
        f"<b>{html.escape(format_date_display(preview.new_expiry_date))}</b>"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Apply", callback_data="ceconf:yes"),
                InlineKeyboardButton("Cancel", callback_data="ceconf:no"),
            ]
        ]
    )
    if edit_query is not None:
        await edit_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    elif update.message is not None:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return CE_CONFIRM


async def ce_confirm_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, "ce:confirm")
    if runtime is None:
        return ConversationHandler.END
    await query.answer()
    choice = (query.data or "").split(":")[1]
    flow = context.user_data.pop("custom_ext", None)
    if choice != "yes" or not flow:
        nav: list[InlineKeyboardButton] = []
        if flow and flow.get("sub_id"):
            nav.append(
                InlineKeyboardButton("⬅ Back to Card", callback_data=cb_view(flow["sub_id"]))
            )
        nav.append(InlineKeyboardButton("🏠 Menu", callback_data=cb_home()))
        await query.edit_message_text("Cancelled.", reply_markup=InlineKeyboardMarkup([nav]))
        return ConversationHandler.END

    base_mode = ExtendBaseMode(flow["base_mode"]) if flow.get("base_mode") else None
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        try:
            result = await extend_subscription(
                session,
                subscription_id=flow["sub_id"],
                expected_version=flow["version"],
                clock=runtime.clock,
                timezone=settings.timezone,
                custom_months=flow["months"],
                custom_days=flow["days"],
                amount_minor=flow["amount_minor"],
                base_mode=base_mode,
                preserve_billing_day=settings.preserve_billing_day,
                source=PaymentSource.TELEGRAM_BOT,
                idempotency_key=f"tg_cb:{query.id}",
                actor_type=ActorType.TELEGRAM_ADMIN,
                actor_id=f"tg:{update.effective_user.id}",
            )
            await session.commit()
        except (ConflictError, ValidationDomainError, NotFoundError) as exc:
            await session.rollback()
            await query.edit_message_text(
                f"Error: {html.escape(exc.message)}", parse_mode=ParseMode.HTML
            )
            return ConversationHandler.END

    pay = result.payment
    await query.edit_message_text(
        f"✅ <b>Custom Extension Applied!</b>\n"
        f"New Renew Date: <b>{html.escape(format_date_display(pay.new_expiry_date))}</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("↩️ Undo", callback_data=cb_undo_prompt(pay.id)),
                    InlineKeyboardButton("View Card", callback_data=cb_view(pay.subscription_id)),
                ],
                [InlineKeyboardButton("⬅ Back to Menu", callback_data=cb_home())],
            ]
        ),
    )
    return ConversationHandler.END


def build_custom_extend_conversation() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[CallbackQueryHandler(ce_entry, pattern=r"^cm:\d+:\d+$")],
        states={
            CE_DUR: [MessageHandler(filters.TEXT & ~filters.COMMAND, ce_duration)],
            CE_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, ce_amount)],
            CE_BASE: [CallbackQueryHandler(ce_base_cb, pattern=r"^cebase:(today|old_expiry)$")],
            CE_CONFIRM: [CallbackQueryHandler(ce_confirm_cb, pattern=r"^ceconf:(yes|no)$")],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )
