"""Admin Telegram commands: /start, /help, /stats, /expiring, /expired, /today, /search, /check."""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app.bot.auth import verify_admin
from app.bot.callbacks import cb_home, cb_list
from app.bot.formatters import (
    format_stats_html,
    format_subscription_list_page,
    to_inline_keyboard,
)
from app.domain.enums import ReminderType
from app.domain.errors import NotFoundError
from app.services.dashboard_service import get_dashboard_stats
from app.services.notification_service import build_subscription_card_payload
from app.services.plan_service import list_plans
from app.services.settings_service import load_settings
from app.services.subscription_service import get_subscription_detail, list_subscriptions

HELP_TEXT = (
    "<b>TG Reminder — Admin Commands</b>\n\n"
    "/stats — Active, expiring, expired &amp; monthly revenue\n"
    "/expiring — Subscriptions expiring in next 3 days (or <code>/expiring 7</code>)\n"
    "/today — Subscriptions expiring today\n"
    "/expired — Already-expired active subscriptions\n"
    "/search &lt;query&gt; — Find by name, phone, @username, bot, or #ID\n"
    "/check &lt;id&gt; — Open subscription card with copy message &amp; buttons\n"
    "/add — Add new customer &amp; subscription step-by-step\n"
    "/settings — Update UPI/payment info, English/Hinglish msg &amp; time\n"
    "/chatid — Show current Chat ID and your User ID (no data exposed)\n"
    "/cancel — Cancel current interactive flow"
)


async def build_start_menu(runtime) -> tuple[str, InlineKeyboardMarkup]:
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        stats = await get_dashboard_stats(
            session,
            today=today,
            tz_name=settings.timezone,
            expiring_window_days=settings.expiring_window_days,
            currency=settings.default_currency,
        )
    text = format_stats_html(stats, today) + "\n\nUse /help for all commands."
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔔 Expiring Soon", callback_data=cb_list("ex3", 1)),
                InlineKeyboardButton("⚠️ Due Today", callback_data=cb_list("tod", 1)),
            ],
            [
                InlineKeyboardButton("🚨 Expired", callback_data=cb_list("exp", 1)),
                InlineKeyboardButton("📋 All Subs", callback_data=cb_list("all", 1)),
            ],
            [
                InlineKeyboardButton("⚙ Settings", callback_data="st:view"),
            ],
        ]
    )
    return text, kb


def _back_to_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅ Back to Menu", callback_data=cb_home())]])


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/start")
    if runtime is None or update.message is None:
        return
    text, kb = await build_start_menu(runtime)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/help")
    if runtime is None or update.message is None:
        return
    await update.message.reply_text(
        HELP_TEXT, parse_mode=ParseMode.HTML, reply_markup=_back_to_menu_kb()
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/stats")
    if runtime is None or update.message is None:
        return
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        stats = await get_dashboard_stats(
            session,
            today=today,
            tz_name=settings.timezone,
            expiring_window_days=settings.expiring_window_days,
            currency=settings.default_currency,
        )
    await update.message.reply_text(
        format_stats_html(stats, today),
        parse_mode=ParseMode.HTML,
        reply_markup=_back_to_menu_kb(),
    )


async def cmd_expiring(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/expiring")
    if runtime is None or update.message is None:
        return
    days_arg: int | None = None
    if context.args and context.args[0].isdigit():
        days_arg = max(1, min(365, int(context.args[0])))

    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        window = days_arg if days_arg is not None else settings.expiring_window_days
        subs = await list_subscriptions(
            session,
            today=today,
            state_filter=str(window) if days_arg is not None else "expiring_incl_today",
            expiring_window_days=window,
        )
    text, kb = format_subscription_list_page(
        title=f"Expiring within {window} day(s)",
        filter_key="ex3",
        subs=subs,
        today=today,
        page=1,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/today")
    if runtime is None or update.message is None:
        return
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        subs = await list_subscriptions(session, today=today, state_filter="due_today")
    text, kb = format_subscription_list_page(
        title="Expiring Today",
        filter_key="tod",
        subs=subs,
        today=today,
        page=1,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_expired(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/expired")
    if runtime is None or update.message is None:
        return
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        subs = await list_subscriptions(session, today=today, state_filter="expired")
    text, kb = format_subscription_list_page(
        title="Expired Subscriptions",
        filter_key="exp",
        subs=subs,
        today=today,
        page=1,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/search")
    if runtime is None or update.message is None:
        return
    query = " ".join(context.args or []).strip()
    if not query:
        await update.message.reply_text("Usage: /search &lt;name / phone / @username / #id&gt;",
                                        parse_mode=ParseMode.HTML)
        return
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        subs = await list_subscriptions(
            session, today=today, state_filter="all", query=query, limit=25
        )
    text, kb = format_subscription_list_page(
        title=f"Search: {query}",
        filter_key="all",
        subs=subs,
        today=today,
        page=1,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/check")
    if runtime is None or update.message is None:
        return
    raw_id = (context.args[0].lstrip("#") if context.args else "").strip()
    if not raw_id.isdigit():
        await update.message.reply_text("Usage: /check &lt;subscription_id&gt;",
                                        parse_mode=ParseMode.HTML)
        return
    sub_id = int(raw_id)
    async with runtime.session_factory() as session:
        settings = await load_settings(session)
        today = runtime.clock.today(settings.timezone)
        plans = await list_plans(session, tg_buttons_only=True)
        try:
            sub = await get_subscription_detail(session, sub_id)
        except NotFoundError:
            await update.message.reply_text(f"Subscription #{sub_id} not found.")
            return
        card_html, _copy_msg, buttons = build_subscription_card_payload(
            sub=sub,
            plans=plans,
            settings=settings,
            today=today,
            reminder_type=ReminderType.MANUAL,
        )
    await update.message.reply_text(
        card_html,
        parse_mode=ParseMode.HTML,
        reply_markup=to_inline_keyboard(buttons),
        disable_web_page_preview=True,
    )


async def cmd_chatid(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply with caller's own chat_id & user_id only (safe helper for group onboarding)."""
    if update.message is None or update.effective_chat is None or update.effective_user is None:
        return
    chat = update.effective_chat
    user = update.effective_user
    await update.message.reply_text(
        f"Chat ID: <code>{chat.id}</code> ({chat.type})\n"
        f"Your User ID: <code>{user.id}</code>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    runtime = await verify_admin(update, context, "/cancel")
    if runtime is None or update.message is None:
        return
    context.user_data.pop("add_flow", None)
    context.user_data.pop("custom_ext", None)
    await update.message.reply_text("Cancelled.")
