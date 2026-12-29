"""Unit tests for reminder template validation, HTML escaping, and chat link builders."""

from __future__ import annotations

from datetime import date

import pytest

from app.defaults import DEFAULT_TEMPLATE_ENGLISH, DEFAULT_TEMPLATE_HINGLISH
from app.domain.errors import ValidationDomainError
from app.services.template_service import (
    build_admin_card_html,
    build_telegram_url,
    build_template_context,
    build_whatsapp_url,
    render_copyable_message,
    validate_template,
)


def test_default_templates_validate_and_render() -> None:
    ctx = build_template_context(
        customer_name="Rahul <Boss> & Co",
        service_name="Trading Bot",
        plan_name="1 Month",
        amount_minor=49900,
        currency="INR",
        expiry_date=date(2027, 1, 1),
        days_left=3,
        payment_info="UPI: owner@upi",
        phone_display="+91 98765 43210",
        telegram_username="rahul_bot",
    )
    msg_en = render_copyable_message(DEFAULT_TEMPLATE_ENGLISH, ctx)
    msg_hi = render_copyable_message(DEFAULT_TEMPLATE_HINGLISH, ctx)
    assert "3 days" in msg_en
    assert "₹499" in msg_en
    assert "01 Jan 2027" in msg_hi
    assert "owner@upi" in msg_hi

    card = build_admin_card_html(
        reminder_type="pre_3d",
        customer_name="Rahul <Boss> & Co",
        service_name="Trading Bot",
        plan_name="1 Month",
        amount_minor=49900,
        currency="INR",
        expiry_date=date(2027, 1, 1),
        days_left=3,
        phone_display="+91 98765 43210",
        telegram_username="rahul_bot",
        notes="VIP <script>x</script>",
        copyable_message=msg_hi,
        main_heading="Rein Bot & <Test>",
        contact_app="Telegram",
        account_name="@rahul_bot",
        price_inr="₹499",
        price_usd="$6",
    )
    assert card.startswith("<b>REIN BOT &amp; &lt;TEST&gt;</b>\n")
    assert "<b>Plan:</b> 1 MONTH BOTS" in card
    assert "<b>Customer Name:</b> Rahul &lt;Boss&gt; &amp; Co" in card
    assert "<b>Contact App:</b> Telegram" in card
    assert "<b>Bot Tag:</b> Trading Bot" in card
    assert "<b>Account Name:</b> @rahul_bot" in card
    assert "<b>Renew Date:</b> 01 Jan 2027 (in 3 days)" in card
    assert "<b>Price ₹:</b> ₹499" in card
    assert "<b>Price $:</b> $6" in card
    assert "<b>Service:</b>" not in card
    assert "<b>Contact:</b>" not in card
    assert "<b>Note:</b>" not in card
    assert "<script>" not in card
    assert "&lt;Boss&gt; &amp; Co" in card
    assert "<pre>" in card and "</pre>" in card


def test_invalid_templates_rejected() -> None:
    with pytest.raises(ValidationDomainError, match="empty"):
        validate_template("   ")
    with pytest.raises(ValidationDomainError, match="Unknown placeholder"):
        validate_template("Hi {unknown_var}")
    with pytest.raises(ValidationDomainError, match="brace"):
        validate_template("Hi {name")
    with pytest.raises(ValidationDomainError, match="Format specifiers"):
        validate_template("Hi {name:>10}")


def test_url_builders() -> None:
    assert build_telegram_url("rahul_bot") == "https://t.me/rahul_bot"
    assert build_telegram_url(None) is None
    wa = build_whatsapp_url("919876543210", "Hi Rahul, ₹499 due!")
    assert wa is not None and wa.startswith("https://wa.me/919876543210?text=")
    assert build_whatsapp_url("123", "hi") is None
