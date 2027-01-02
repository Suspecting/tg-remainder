"""Admin /settings command and inline flows (UPI/payment info, template preset, reminder time)."""

from __future__ import annotations

import html
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from app.bot.auth import verify_admin
from app.bot.callbacks import cb_home
from app.bot.handlers.commands import cmd_cancel
from app.defaults import DEFAULT_TEMPLATE_ENGLISH, DEFAULT_TEMPLATE_HINGLISH
from app.domain.enums import ActorType
from app.domain.errors import ValidationDomainError
from app.services.settings_service import AppSettingsSnapshot, load_settings, update_settings

ST_SET_PAYMENT, ST_SET_TIME = range(2)
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _format_settings_view(s: AppSettingsSnapshot) -> tuple[str, InlineKeyboardMarkup]:
    tpl_mode = (
        "English (preset)"
        if s.reminder_template.strip() == DEFAULT_TEMPLATE_ENGLISH.strip()
        else (
            "Hinglish (preset)"
            if s.reminder_template.strip() == DEFAULT_TEMPLATE_HINGLISH.strip()
            else "Custom"
        )
    )
    stages: list[str] = []
    if s.remind_3d_enabled:
        stages.append(f"{s.expiring_window_days}d before")
    if s.remind_1d_enabled:
        stages.append("1d before")
    if s.remind_0d_enabled:
        stages.append("expiry day")
    if s.remind_overdue_enabled:
        stages.append("overdue")
    stages_str = ", ".join(stages) if stages else "None (all disabled)"

    text = (
        "⚙ <b>Bot &amp; Reminder Settings</b>\n\n"
        f"💳 <b>Payment Info:</b> {html.escape(s.payment_info)}\n"
        f"🌐 <b>Message Template:</b> {html.escape(tpl_mode)}\n"
        f"🕘 <b>Daily Reminder:</b> {s.reminder_hour:02d}:{s.reminder_minute:02d} "
        f"({html.escape(s.timezone)})\n"
        f"📅 <b>Alert Window:</b> {s.expiring_window_days} day(s) before expiry\n"
        f"🔔 <b>Active Alerts:</b> {html.escape(stages_str)}\n"
        f"💰 <b>Currency:</b> {html.escape(s.default_currency)}"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💳 Edit Payment / UPI Info", callback_data="st:pay")],
            [
                InlineKeyboardButton("🇬🇧 English Msg", callback_data="st:en"),
                InlineKeyboardButton("🇮🇳 Hinglish Msg", callback_data="st:hi"),
            ],
            [InlineKeyboardButton("🕘 Set Daily Time (HH:MM)", callback_data="st:time")],
            [InlineKeyboardButton("⬅ Back to Menu", callback_data=cb_home())],
        ]
    )
    return text, kb


async def _safe_edit(query, text: str, kb: InlineKeyboardMarkup) -> None:
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/settings")
    if runtime is None or update.message is None:
        return
    async with runtime.session_factory() as session:
        snap = await load_settings(session)
    text, kb = _format_settings_view(snap)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def settings_open_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    runtime = await verify_admin(update, context, f"cb:{query.data}")
    if runtime is None:
        return
    await query.answer()
    async with runtime.session_factory() as session:
        snap = await load_settings(session)
    text, kb = _format_settings_view(snap)
    await _safe_edit(query, text, kb)


async def settings_template_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    runtime = await verify_admin(update, context, f"cb:{query.data}")
    if runtime is None:
        return
    preset = DEFAULT_TEMPLATE_ENGLISH if query.data == "st:en" else DEFAULT_TEMPLATE_HINGLISH
    label = "English" if query.data == "st:en" else "Hinglish"
    async with runtime.session_factory() as session:
        snap = await update_settings(
            session,
            {"reminder_template": preset},
            actor_type=ActorType.TELEGRAM_ADMIN,
            actor_id=f"tg:{update.effective_user.id}",
        )
        await session.commit()
    await query.answer(f"Switched message template to {label}!")
    text, kb = _format_settings_view(snap)
    await _safe_edit(query, text, kb)


async def st_pay_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, "cb:st:pay")
    if runtime is None:
        return ConversationHandler.END
    await query.answer()
    await query.message.reply_text(
        "💳 Send your new <b>Payment / UPI Info</b> "
        "(e.g. <code>UPI: yourname@upi</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("Cancel", callback_data="st:cancel")]]
        ),
    )
    return ST_SET_PAYMENT


async def st_pay_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "st:pay:save")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    val = (update.message.text or "").strip()
    async with runtime.session_factory() as session:
        try:
            snap = await update_settings(
                session,
                {"payment_info": val},
                actor_type=ActorType.TELEGRAM_ADMIN,
                actor_id=f"tg:{update.effective_user.id}",
            )
            await session.commit()
        except ValidationDomainError as exc:
            await session.rollback()
            await update.message.reply_text(f"{exc.message} Try again (or /cancel):")
            return ST_SET_PAYMENT
    text, kb = _format_settings_view(snap)
    await update.message.reply_text(
        "✅ <b>Payment info updated!</b>\n\n" + text,
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return ConversationHandler.END


async def st_time_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, "cb:st:time")
    if runtime is None:
        return ConversationHandler.END
    await query.answer()
    await query.message.reply_text(
        "🕘 Send daily reminder time in 24-hour <b>HH:MM</b> format "
        "(e.g. <code>09:00</code> or <code>13:00</code>):",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("Cancel", callback_data="st:cancel")]]
        ),
    )
    return ST_SET_TIME


async def st_time_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "st:time:save")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    raw = (update.message.text or "").strip()
    match = _TIME_RE.match(raw)
    if not match:
        await update.message.reply_text(
            "Invalid time. Use 24-hour HH:MM like 09:00 or 20:30 (or /cancel):"
        )
        return ST_SET_TIME
    hour, minute = int(match.group(1)), int(match.group(2))
    async with runtime.session_factory() as session:
        snap = await update_settings(
            session,
            {"reminder_hour": str(hour), "reminder_minute": str(minute)},
            actor_type=ActorType.TELEGRAM_ADMIN,
            actor_id=f"tg:{update.effective_user.id}",
        )
        await session.commit()
    if runtime.on_schedule_change is not None:
        await runtime.on_schedule_change()
    text, kb = _format_settings_view(snap)
    await update.message.reply_text(
        f"✅ <b>Daily reminder rescheduled to {hour:02d}:{minute:02d} "
        f"({html.escape(snap.timezone)})!</b>\n\n" + text,
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return ConversationHandler.END


async def st_cancel_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, "cb:st:cancel")
    if runtime is None:
        return ConversationHandler.END
    await query.answer("Cancelled.")
    async with runtime.session_factory() as session:
        snap = await load_settings(session)
    text, kb = _format_settings_view(snap)
    await _safe_edit(query, text, kb)
    return ConversationHandler.END


def build_settings_conversation() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(st_pay_entry, pattern=r"^st:pay$"),
            CallbackQueryHandler(st_time_entry, pattern=r"^st:time$"),
        ],
        states={
            ST_SET_PAYMENT: [MessageHandler(filters.TEXT & ~filters.COMMAND, st_pay_save)],
            ST_SET_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, st_time_save)],
        },
        fallbacks=[
            CommandHandler("cancel", cmd_cancel),
            CallbackQueryHandler(st_cancel_cb, pattern=r"^st:cancel$"),
        ],
        per_message=False,
    )
