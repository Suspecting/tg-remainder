"""Telegram keyboard adapters, HTML formatters, and PTBTelegramSender implementation."""

from __future__ import annotations

import html
from datetime import date

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError

from app.bot.callbacks import cb_home, cb_list, cb_noop, cb_view
from app.db.models import Subscription
from app.domain.dates import compute_days_left, format_date_display, format_days_label
from app.domain.money import format_minor_amount
from app.services.dashboard_service import DashboardStats
from app.services.notification_service import ButtonSpec, TelegramSendError

PAGE_SIZE = 6


def to_inline_keyboard(rows: list[list[ButtonSpec]]) -> InlineKeyboardMarkup:
    """Convert transport-agnostic ButtonSpec rows into Telegram InlineKeyboardMarkup."""
    markup_rows: list[list[InlineKeyboardButton]] = []
    for row in rows:
        btns: list[InlineKeyboardButton] = []
        for spec in row:
            if spec.url:
                btns.append(InlineKeyboardButton(text=spec.text, url=spec.url))
            elif spec.callback_data:
                btns.append(InlineKeyboardButton(text=spec.text, callback_data=spec.callback_data))
        if btns:
            markup_rows.append(btns)
    return InlineKeyboardMarkup(markup_rows)


def format_stats_html(stats: DashboardStats, today: date) -> str:
    return "\n".join(
        [
            f"📊 <b>Subscription Overview</b> ({html.escape(format_date_display(today))})",
            "",
            f"👥 <b>Customers:</b> {stats.total_customers}",
            f"🟢 <b>Active:</b> {stats.active_count}",
            f"🟡 <b>Expiring Soon:</b> {stats.expiring_soon_count}",
            f"🟠 <b>Due Today:</b> {stats.due_today_count}",
            f"🔴 <b>Expired:</b> {stats.expired_count}",
            f"⏸ <b>Paused:</b> {stats.paused_count}",
            f"⛔ <b>Cancelled:</b> {stats.cancelled_count}",
        ]
    )


def format_subscription_list_page(
    *,
    title: str,
    filter_key: str,
    subs: list[Subscription],
    today: date,
    page: int,
) -> tuple[str, InlineKeyboardMarkup]:
    total = len(subs)
    if total == 0:
        return (
            f"<b>{html.escape(title)}</b>\n\nNo matching subscriptions found.",
            InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅ Back to Menu", callback_data=cb_home())]]
            ),
        )

    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    current_page = max(1, min(page, total_pages))
    start_idx = (current_page - 1) * PAGE_SIZE
    slice_subs = subs[start_idx : start_idx + PAGE_SIZE]

    lines = [f"<b>{html.escape(title)}</b> ({total} total)", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for sub in slice_subs:
        days_left = compute_days_left(sub.expiry_date, today)
        if days_left < 0:
            icon = "🔴"
        elif days_left == 0:
            icon = "🟠"
        elif days_left <= 3:
            icon = "🟡"
        else:
            icon = "🟢"
        amt = format_minor_amount(sub.amount_minor, sub.currency)
        heading_tag = (
            f"[{html.escape(sub.main_heading.strip().upper())}] "
            if sub.main_heading and sub.main_heading.strip()
            else ""
        )
        lines.append(
            f"{icon} <b>{heading_tag}#{sub.id} {html.escape(sub.customer.full_name)}</b> — "
            f"{html.escape(sub.bot_tag or sub.service_name)}\n"
            f"    {html.escape(format_date_display(sub.expiry_date))} "
            f"({html.escape(format_days_label(days_left))}) • {html.escape(amt)}"
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"Open #{sub.id} {sub.customer.full_name[:22]}",
                    callback_data=cb_view(sub.id),
                )
            ]
        )

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if current_page > 1:
            nav.append(
                InlineKeyboardButton("⬅ Prev", callback_data=cb_list(filter_key, current_page - 1))
            )
        nav.append(InlineKeyboardButton(f"{current_page}/{total_pages}", callback_data=cb_noop()))
        if current_page < total_pages:
            nav.append(
                InlineKeyboardButton("Next ➡", callback_data=cb_list(filter_key, current_page + 1))
            )
        rows.append(nav)

    rows.append([InlineKeyboardButton("⬅ Back to Menu", callback_data=cb_home())])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


class PTBTelegramSender:
    """Adapter implementing TelegramSender protocol over python-telegram-bot Bot."""

    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_card(
        self,
        *,
        chat_id: int,
        html_text: str,
        buttons: list[list[ButtonSpec]],
    ) -> int:
        try:
            msg = await self._bot.send_message(
                chat_id=chat_id,
                text=html_text,
                parse_mode=ParseMode.HTML,
                reply_markup=to_inline_keyboard(buttons),
                disable_web_page_preview=True,
            )
            return int(msg.message_id)
        except RetryAfter as exc:
            raise TelegramSendError(
                f"Rate limited by Telegram: {exc}",
                retry_after_seconds=int(exc.retry_after) + 1,
            ) from exc
        except TelegramError as exc:
            raise TelegramSendError(str(exc)) from exc

    async def send_notice(self, *, chat_id: int, html_text: str) -> int:
        try:
            msg = await self._bot.send_message(
                chat_id=chat_id,
                text=html_text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return int(msg.message_id)
        except RetryAfter as exc:
            raise TelegramSendError(
                f"Rate limited by Telegram: {exc}",
                retry_after_seconds=int(exc.retry_after) + 1,
            ) from exc
        except TelegramError as exc:
            raise TelegramSendError(str(exc)) from exc
