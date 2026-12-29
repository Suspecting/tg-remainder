"""Formatted Microsoft Word (.docx) table export service."""

from __future__ import annotations

import io
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.dates import derive_display_state, format_date_display
from app.domain.enums import DerivedState, PaymentStatus
from app.domain.money import format_minor_amount
from app.domain.phone import format_phone_display
from app.services.customer_service import list_customers
from app.services.export_service import resolve_plan_group_label, subscription_export_sheet_row
from app.services.payment_service import list_payments
from app.services.subscription_service import list_subscriptions

_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

_HEADER_BG = "18181B"
_ZEBRA_BG = "F4F4F5"
_BORDER_HEX = "D4D4D8"


def _safe_text(value: object) -> str:
    if value is None:
        return ""
    return _XML_CTRL_RE.sub("", str(value))


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def _set_cell_margins(cell, *, top: int = 80, bottom: int = 80, left: int = 100, right: int = 100):
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table, color_hex: str = _BORDER_HEX) -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _mark_header_row(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))
    tr_pr.append(OxmlElement("w:cantSplit"))


def _prevent_row_split(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))


def _new_landscape_doc(title: str, subtitle: str) -> Document:
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width = Inches(11.69)  # A4 landscape
    section.page_height = Inches(8.27)
    section.top_margin = Inches(0.55)
    section.bottom_margin = Inches(0.55)
    section.left_margin = Inches(0.5)
    section.right_margin = Inches(0.5)

    heading = doc.add_paragraph()
    heading.paragraph_format.space_after = Pt(2)
    run = heading.add_run(_safe_text(title))
    run.bold = True
    run.font.size = Pt(16)
    run.font.color.rgb = RGBColor(0x18, 0x18, 0x1B)

    meta = doc.add_paragraph()
    meta.paragraph_format.space_after = Pt(10)
    mrun = meta.add_run(_safe_text(subtitle))
    mrun.font.size = Pt(9.5)
    mrun.font.color.rgb = RGBColor(0x52, 0x52, 0x5B)
    return doc


def _add_styled_table(
    doc: Document,
    headers: list[str],
    rows: list[list[str]],
    col_widths_inches: list[float] | None = None,
) -> None:
    if not rows:
        p = doc.add_paragraph("No records found.")
        p.runs[0].font.size = Pt(10)
        p.runs[0].font.color.rgb = RGBColor(0x71, 0x71, 0x7A)
        return

    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_borders(table)

    hdr_row = table.rows[0]
    _mark_header_row(hdr_row)
    for col_idx, label in enumerate(headers):
        cell = hdr_row.cells[col_idx]
        if col_widths_inches:
            cell.width = Inches(col_widths_inches[col_idx])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(cell, _HEADER_BG)
        _set_cell_margins(cell, top=90, bottom=90, left=90, right=90)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(_safe_text(label))
        r.bold = True
        r.font.size = Pt(8.5)
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    for row_idx, values in enumerate(rows):
        row = table.rows[row_idx + 1]
        _prevent_row_split(row)
        shade = _ZEBRA_BG if row_idx % 2 == 1 else None
        for col_idx, val in enumerate(values):
            cell = row.cells[col_idx]
            if col_widths_inches:
                cell.width = Inches(col_widths_inches[col_idx])
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if shade:
                _set_cell_shading(cell, shade)
            _set_cell_margins(cell, top=65, bottom=65, left=90, right=90)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            r = p.add_run(_safe_text(val))
            r.font.size = Pt(8.5)
            r.font.color.rgb = RGBColor(0x18, 0x18, 0x1B)


def _add_section_title(doc: Document, title: str, summary: str | None = None) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12)
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run(_safe_text(title))
    r.bold = True
    r.font.size = Pt(12)
    r.font.color.rgb = RGBColor(0x18, 0x18, 0x1B)
    if summary:
        s = doc.add_paragraph()
        s.paragraph_format.space_after = Pt(6)
        sr = s.add_run(_safe_text(summary))
        sr.font.size = Pt(9)
        sr.font.color.rgb = RGBColor(0x52, 0x52, 0x5B)


def _to_bytes(doc: Document) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _generated_stamp(tz_name: str) -> str:
    now_local = datetime.now(tz=ZoneInfo(tz_name))
    return f"Generated {now_local.strftime('%d %b %Y, %H:%M')} ({tz_name})"


async def _append_subscriptions_section(
    doc: Document,
    session: AsyncSession,
    *,
    today: date,
    expiring_window_days: int,
    with_heading: bool = False,
) -> None:
    subs = await list_subscriptions(
        session,
        today=today,
        state_filter="all",
        expiring_window_days=expiring_window_days,
        limit=10000,
    )
    active_c = expiring_c = due_c = expired_c = 0
    grouped: dict[str, list] = {}
    subs_sorted = sorted(
        subs,
        key=lambda s: (s.plan.sort_order if s.plan else 999, s.expiry_date, s.id),
    )
    for s in subs_sorted:
        derived = derive_display_state(
            s.status, s.expiry_date, today, expiring_window_days=expiring_window_days
        )
        if derived == DerivedState.ACTIVE:
            active_c += 1
        elif derived == DerivedState.EXPIRING_SOON:
            expiring_c += 1
        elif derived == DerivedState.DUE_TODAY:
            due_c += 1
        elif derived == DerivedState.EXPIRED:
            expired_c += 1
        grp = resolve_plan_group_label(s.plan.name if s.plan else None)
        grouped.setdefault(grp, []).append(s)

    summary = (
        f"Total: {len(subs)}  |  Active: {active_c}  |  Expiring Soon: {expiring_c}  |  "
        f"Due Today: {due_c}  |  Expired: {expired_c}"
    )
    if with_heading:
        _add_section_title(doc, "Subscriptions & Renew Dates", summary)
    else:
        p = doc.add_paragraph(summary)
        p.paragraph_format.space_after = Pt(6)
        p.runs[0].font.size = Pt(9.5)
        p.runs[0].font.color.rgb = RGBColor(0x52, 0x52, 0x5B)

    if not grouped:
        _add_styled_table(doc, ["NO."], [])
        return

    # One neat table per plan group matching spreadsheet layout (e.g. 1 MONTH BOTS, 3 MONTHS BOTS).
    for group_label, group_subs in grouped.items():
        rows: list[list[str]] = []
        for idx, s in enumerate(group_subs, start=1):
            data = subscription_export_sheet_row(
                s,
                row_no=idx,
                today=today,
                expiring_window_days=expiring_window_days,
            )
            rows.append(
                [
                    "",
                    data["no"],
                    data["customer_name"],
                    data["contact_app"],
                    data["bot_tag"],
                    data["account_name"],
                    data["renew_date"],
                    data["price_inr"],
                    data["price_usd"],
                    data["status"],
                ]
            )
        _add_styled_table(
            doc,
            [
                group_label,
                "NO.",
                "CUSTOMER NAME",
                "CONTACT APP",
                "BOT TAG",
                "ACCOUNT NAME",
                "RENEW DATE",
                "PRICE ₹",
                "PRICE $",
                "STATUS",
            ],
            rows,
            col_widths_inches=[1.25, 0.45, 1.45, 1.25, 1.35, 1.35, 1.0, 0.85, 0.85, 0.88],
        )
        spacer = doc.add_paragraph()
        spacer.paragraph_format.space_after = Pt(6)


async def _append_customers_section(
    doc: Document,
    session: AsyncSession,
    *,
    with_heading: bool = False,
) -> None:
    customers = await list_customers(session, include_archived=True, limit=10000)
    rows = [
        [
            str(c.id),
            c.full_name,
            format_phone_display(c.whatsapp_number or c.phone) or "—",
            f"@{c.telegram_username}" if c.telegram_username else "—",
            c.email or "—",
            str(len(c.subscriptions)),
            "Archived" if c.is_archived else "Active",
            c.notes or "",
        ]
        for c in customers
    ]
    if with_heading:
        _add_section_title(doc, "Customers Directory", f"Total customers: {len(customers)}")
    _add_styled_table(
        doc,
        ["ID", "Name", "Phone / WhatsApp", "Telegram", "Email", "Subs", "Status", "Notes"],
        rows,
        col_widths_inches=[0.45, 1.55, 1.55, 1.25, 1.75, 0.55, 0.85, 2.35],
    )


async def _append_payments_section(
    doc: Document,
    session: AsyncSession,
    *,
    tz_name: str,
    default_currency: str,
    with_heading: bool = False,
) -> None:
    payments = await list_payments(session, tz_name=tz_name, limit=10000)
    completed_total = sum(p.amount_minor for p in payments if p.status == PaymentStatus.COMPLETED)
    tz = ZoneInfo(tz_name)
    rows = [
        [
            str(p.id),
            p.paid_at.astimezone(tz).strftime("%d %b %Y %H:%M"),
            p.customer.full_name,
            p.subscription.service_name,
            p.plan.name if p.plan else "Custom",
            format_minor_amount(p.amount_minor, p.currency),
            p.source,
            f"{format_date_display(p.previous_expiry_date)} -> "
            f"{format_date_display(p.new_expiry_date)}",
            "Reversed" if p.status == PaymentStatus.REVERSED else "Completed",
        ]
        for p in payments
    ]
    summary = (
        f"Records: {len(payments)}  |  Completed Total: "
        f"{format_minor_amount(completed_total, default_currency)}"
    )
    if with_heading:
        _add_section_title(doc, "Payments Ledger", summary)
    else:
        p = doc.add_paragraph(summary)
        p.paragraph_format.space_after = Pt(6)
        p.runs[0].font.size = Pt(9.5)
        p.runs[0].font.color.rgb = RGBColor(0x52, 0x52, 0x5B)

    _add_styled_table(
        doc,
        [
            "ID",
            f"Paid ({tz_name})",
            "Customer",
            "Service / Bot",
            "Plan",
            "Amount",
            "Source",
            "Period Extended",
            "Status",
        ],
        rows,
        col_widths_inches=[0.45, 1.35, 1.35, 1.25, 0.85, 0.85, 1.0, 2.15, 0.95],
    )


async def export_subscriptions_docx(
    session: AsyncSession,
    *,
    today: date,
    tz_name: str = "Asia/Kolkata",
    expiring_window_days: int = 3,
) -> bytes:
    doc = _new_landscape_doc(
        "TG Reminder — Subscriptions & Expiry Report",
        _generated_stamp(tz_name),
    )
    await _append_subscriptions_section(
        doc, session, today=today, expiring_window_days=expiring_window_days, with_heading=False
    )
    return _to_bytes(doc)


async def export_customers_docx(
    session: AsyncSession,
    *,
    tz_name: str = "Asia/Kolkata",
) -> bytes:
    doc = _new_landscape_doc(
        "TG Reminder — Customers Directory",
        _generated_stamp(tz_name),
    )
    await _append_customers_section(doc, session, with_heading=False)
    return _to_bytes(doc)


async def export_payments_docx(
    session: AsyncSession,
    *,
    tz_name: str = "Asia/Kolkata",
    default_currency: str = "INR",
) -> bytes:
    doc = _new_landscape_doc(
        "TG Reminder — Payments Ledger",
        _generated_stamp(tz_name),
    )
    await _append_payments_section(
        doc, session, tz_name=tz_name, default_currency=default_currency, with_heading=False
    )
    return _to_bytes(doc)


async def export_full_report_docx(
    session: AsyncSession,
    *,
    today: date,
    tz_name: str = "Asia/Kolkata",
    expiring_window_days: int = 3,
    default_currency: str = "INR",
) -> bytes:
    doc = _new_landscape_doc(
        "TG Reminder — Complete Subscription Report",
        _generated_stamp(tz_name),
    )
    await _append_subscriptions_section(
        doc, session, today=today, expiring_window_days=expiring_window_days, with_heading=True
    )
    await _append_customers_section(doc, session, with_heading=True)
    await _append_payments_section(
        doc, session, tz_name=tz_name, default_currency=default_currency, with_heading=True
    )
    return _to_bytes(doc)
