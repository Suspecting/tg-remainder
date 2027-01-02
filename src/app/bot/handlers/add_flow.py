"""Guided /add ConversationHandler to create a customer & subscription inside Telegram."""

from __future__ import annotations

import html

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
from app.bot.callbacks import cb_home, cb_view
from app.bot.handlers.commands import cmd_cancel
from app.domain.dates import format_date_display, parse_iso_date
from app.domain.enums import ActorType, PaymentSource
from app.domain.errors import ValidationDomainError
from app.domain.money import format_minor_amount, parse_amount_to_minor
from app.services.customer_service import find_or_create_customer
from app.services.plan_service import list_plans
from app.services.settings_service import load_settings
from app.services.subscription_service import create_subscription

ST_NAME, ST_SERVICE, ST_CONTACT, ST_PLAN, ST_AMOUNT, ST_START, ST_CONFIRM = range(7)


async def add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "/add")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    context.user_data["add_flow"] = {}
    await update.message.reply_text(
        "➕ <b>New Customer &amp; Subscription</b>\n\n"
        "Step 1/6 — Enter <b>customer full name</b> (or /cancel):",
        parse_mode=ParseMode.HTML,
    )
    return ST_NAME


async def add_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "/add:name")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    name = (update.message.text or "").strip()
    if not name or len(name) > 150:
        await update.message.reply_text("Please enter a valid name (1-150 chars):")
        return ST_NAME
    context.user_data["add_flow"]["full_name"] = name
    await update.message.reply_text(
        "Step 2/6 — Enter <b>Bot / Service name</b>:", parse_mode=ParseMode.HTML
    )
    return ST_SERVICE


async def add_service(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "/add:service")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    service = (update.message.text or "").strip()
    if not service:
        await update.message.reply_text("Service name cannot be empty. Enter Bot / Service name:")
        return ST_SERVICE
    context.user_data["add_flow"]["service_name"] = service
    await update.message.reply_text(
        "Step 3/6 — Enter <b>phone number</b> or <b>@username</b> (or type <code>skip</code>):",
        parse_mode=ParseMode.HTML,
    )
    return ST_CONTACT


async def add_contact(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "/add:contact")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    raw = (update.message.text or "").strip()
    flow = context.user_data["add_flow"]
    flow["phone"] = None
    flow["telegram_username"] = None
    if raw.lower() != "skip":
        if raw.startswith("@") or "t.me/" in raw or any(ch.isalpha() for ch in raw):
            flow["telegram_username"] = raw
        else:
            flow["phone"] = raw

    async with runtime.session_factory() as session:
        plans = await list_plans(session, active_only=True)
    if not plans:
        await update.message.reply_text(
            "No active plans found. Create a plan in Web Dashboard first."
        )
        return ConversationHandler.END

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"{p.name} ({format_minor_amount(p.default_amount_minor, p.currency)})",
                    callback_data=f"addplan:{p.id}",
                )
            ]
            for p in plans
        ]
    )
    await update.message.reply_text("Step 4/6 — Choose <b>Subscription Plan</b>:",
                                    parse_mode=ParseMode.HTML, reply_markup=kb)
    return ST_PLAN


async def add_plan_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, "/add:plan")
    if runtime is None:
        return ConversationHandler.END
    await query.answer()
    plan_id = int((query.data or "addplan:0").split(":")[1])
    async with runtime.session_factory() as session:
        plans = await list_plans(session, active_only=True)
        plan = next((p for p in plans if p.id == plan_id), None)
    if plan is None:
        await query.edit_message_text("Invalid plan. Cancelled.")
        return ConversationHandler.END
    flow = context.user_data["add_flow"]
    flow["plan_id"] = plan.id
    flow["plan_name"] = plan.name
    flow["default_amount_minor"] = plan.default_amount_minor
    flow["currency"] = plan.currency
    default_str = format_minor_amount(plan.default_amount_minor, plan.currency)
    await query.edit_message_text(
        f"Plan: <b>{html.escape(plan.name)}</b>\n\n"
        f"Step 5/6 — Enter <b>amount</b> (e.g. <code>499</code>) or type "
        f"<code>default</code> ({html.escape(default_str)}):",
        parse_mode=ParseMode.HTML,
    )
    return ST_AMOUNT


async def add_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "/add:amount")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    raw = (update.message.text or "").strip()
    flow = context.user_data["add_flow"]
    if raw.lower() == "default":
        amount_minor = int(flow["default_amount_minor"])
    else:
        try:
            amount_minor = parse_amount_to_minor(raw)
        except ValueError as exc:
            await update.message.reply_text(f"{exc}\nEnter a valid amount or 'default':")
            return ST_AMOUNT
    flow["amount_minor"] = amount_minor
    await update.message.reply_text(
        "Step 6/6 — Enter <b>start date</b> (<code>YYYY-MM-DD</code>) or type <code>today</code>:",
        parse_mode=ParseMode.HTML,
    )
    return ST_START


async def add_start_date(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    runtime = await verify_admin(update, context, "/add:start")
    if runtime is None or update.message is None:
        return ConversationHandler.END
    raw = (update.message.text or "").strip()
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
    if raw.lower() == "today":
        start_dt = runtime.clock.today(settings.timezone)
    else:
        try:
            start_dt = parse_iso_date(raw)
        except ValueError as exc:
            await update.message.reply_text(f"{exc}\nTry YYYY-MM-DD or 'today':")
            return ST_START

    flow = context.user_data["add_flow"]
    flow["start_date"] = start_dt.isoformat()
    amt = format_minor_amount(int(flow["amount_minor"]), flow["currency"])
    text = (
        f"<b>Confirm New Subscription</b>\n\n"
        f"👤 {html.escape(flow['full_name'])}\n"
        f"🤖 {html.escape(flow['service_name'])}\n"
        f"📦 {html.escape(flow['plan_name'])} — {html.escape(amt)}\n"
        f"📅 Start: {html.escape(format_date_display(start_dt))}"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Save", callback_data="addconf:yes"),
                InlineKeyboardButton("Cancel", callback_data="addconf:no"),
            ]
        ]
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return ST_CONFIRM


async def add_confirm_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    runtime = await verify_admin(update, context, "/add:confirm")
    if runtime is None:
        return ConversationHandler.END
    await query.answer()
    choice = (query.data or "").split(":")[1]
    flow = context.user_data.pop("add_flow", None)
    if choice != "yes" or not flow:
        await query.edit_message_text(
            "Cancelled.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅ Back to Menu", callback_data=cb_home())]]
            ),
        )
        return ConversationHandler.END

    actor_id = f"tg:{update.effective_user.id}"
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        try:
            customer, _created = await find_or_create_customer(
                session,
                full_name=flow["full_name"],
                phone=flow.get("phone"),
                telegram_username=flow.get("telegram_username"),
                default_country_code=settings.default_country_code,
                actor_type=ActorType.TELEGRAM_ADMIN,
                actor_id=actor_id,
            )
            sub = await create_subscription(
                session,
                customer_id=customer.id,
                service_name=flow["service_name"],
                plan_id=flow["plan_id"],
                start_date=parse_iso_date(flow["start_date"]),
                amount_minor=flow["amount_minor"],
                currency=flow["currency"],
                preserve_billing_day=settings.preserve_billing_day,
                source=PaymentSource.TELEGRAM_BOT,
                clock=runtime.clock,
                actor_type=ActorType.TELEGRAM_ADMIN,
                actor_id=actor_id,
            )
            await session.commit()
        except ValidationDomainError as exc:
            await session.rollback()
            await query.edit_message_text(
                f"Error: {html.escape(exc.message)}", parse_mode=ParseMode.HTML
            )
            return ConversationHandler.END

    await query.edit_message_text(
        f"✅ <b>Saved!</b> #{sub.id} {html.escape(sub.customer.full_name)}\n"
        f"Expiry: <b>{html.escape(format_date_display(sub.expiry_date))}</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Open Card", callback_data=cb_view(sub.id)),
                    InlineKeyboardButton("🏠 Menu", callback_data=cb_home()),
                ]
            ]
        ),
    )
    return ConversationHandler.END


def build_add_conversation() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[CommandHandler("add", add_start)],
        states={
            ST_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_name)],
            ST_SERVICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_service)],
            ST_CONTACT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_contact)],
            ST_PLAN: [CallbackQueryHandler(add_plan_cb, pattern=r"^addplan:\d+$")],
            ST_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_amount)],
            ST_START: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_start_date)],
            ST_CONFIRM: [CallbackQueryHandler(add_confirm_cb, pattern=r"^addconf:(yes|no)$")],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
    )
