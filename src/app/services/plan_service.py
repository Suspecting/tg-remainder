"""Plan CRUD service (1m, 3m, 6m, 12m, and custom admin-defined plans)."""

from __future__ import annotations

import re

from sqlalchemy import asc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan
from app.defaults import DEFAULT_PLANS
from app.domain.enums import ActorType
from app.domain.errors import ConflictError, NotFoundError, ValidationDomainError
from app.services.audit_service import record_audit

_CODE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")


async def ensure_default_plans(session: AsyncSession) -> None:
    """Seed canonical 1m/3m/6m/12m plans only when absent."""
    for spec in DEFAULT_PLANS:
        existing = await session.scalar(select(Plan).where(Plan.code == str(spec["code"])))
        if existing is None:
            session.add(Plan(**spec))
    await session.flush()


async def list_plans(
    session: AsyncSession,
    *,
    active_only: bool = False,
    tg_buttons_only: bool = False,
) -> list[Plan]:
    stmt = select(Plan).order_by(asc(Plan.sort_order), asc(Plan.id))
    if active_only:
        stmt = stmt.where(Plan.is_active.is_(True))
    if tg_buttons_only:
        stmt = stmt.where(Plan.is_active.is_(True), Plan.show_in_tg_buttons.is_(True))
    rows = await session.scalars(stmt)
    return list(rows.all())


async def get_plan(session: AsyncSession, plan_id: int) -> Plan:
    plan = await session.get(Plan, plan_id)
    if plan is None:
        raise NotFoundError(f"Plan #{plan_id} not found.")
    return plan


async def get_plan_by_code(session: AsyncSession, code: str) -> Plan | None:
    return await session.scalar(select(Plan).where(Plan.code == code.strip().lower()))


def _validate_plan_fields(
    *,
    code: str,
    name: str,
    duration_months: int,
    duration_days: int,
    default_amount_minor: int,
    currency: str,
) -> tuple[str, str, str]:
    clean_code = code.strip().lower()
    if not _CODE_RE.match(clean_code):
        raise ValidationDomainError(
            "Plan code must be 1-32 lowercase letters, numbers, '-' or '_'."
        )
    clean_name = name.strip()
    if not clean_name:
        raise ValidationDomainError("Plan name is required.")
    if duration_months < 0 or duration_days < 0:
        raise ValidationDomainError("Plan duration cannot be negative.")
    if duration_months == 0 and duration_days == 0:
        raise ValidationDomainError("Plan must have duration_months > 0 or duration_days > 0.")
    if default_amount_minor < 0:
        raise ValidationDomainError("Plan default amount cannot be negative.")
    clean_curr = currency.strip().upper() or "INR"
    return clean_code, clean_name, clean_curr


async def create_plan(
    session: AsyncSession,
    *,
    code: str,
    name: str,
    duration_months: int,
    duration_days: int = 0,
    default_amount_minor: int = 0,
    currency: str = "INR",
    show_in_tg_buttons: bool = True,
    sort_order: int = 100,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Plan:
    clean_code, clean_name, clean_curr = _validate_plan_fields(
        code=code,
        name=name,
        duration_months=duration_months,
        duration_days=duration_days,
        default_amount_minor=default_amount_minor,
        currency=currency,
    )
    plan = Plan(
        code=clean_code,
        name=clean_name,
        duration_months=duration_months,
        duration_days=duration_days,
        default_amount_minor=default_amount_minor,
        currency=clean_curr,
        is_active=True,
        show_in_tg_buttons=show_in_tg_buttons,
        sort_order=sort_order,
    )
    session.add(plan)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ConflictError(f"Plan code '{clean_code}' already exists.") from exc

    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="plan.create",
        entity_type="plan",
        entity_id=plan.id,
        metadata={"code": plan.code, "name": plan.name},
    )
    return plan


async def update_plan(
    session: AsyncSession,
    plan_id: int,
    *,
    code: str | None = None,
    name: str,
    duration_months: int,
    duration_days: int = 0,
    default_amount_minor: int,
    currency: str = "INR",
    is_active: bool = True,
    show_in_tg_buttons: bool = True,
    sort_order: int = 100,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Plan:
    plan = await get_plan(session, plan_id)
    clean_code, clean_name, clean_curr = _validate_plan_fields(
        code=code if code is not None else plan.code,
        name=name,
        duration_months=duration_months,
        duration_days=duration_days,
        default_amount_minor=default_amount_minor,
        currency=currency,
    )
    plan.code = clean_code
    plan.name = clean_name
    plan.duration_months = duration_months
    plan.duration_days = duration_days
    plan.default_amount_minor = default_amount_minor
    plan.currency = clean_curr
    plan.is_active = is_active
    plan.show_in_tg_buttons = show_in_tg_buttons
    plan.sort_order = sort_order

    try:
        await session.flush()
    except IntegrityError as exc:
        raise ConflictError(f"Plan code '{clean_code}' already exists.") from exc

    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="plan.update",
        entity_type="plan",
        entity_id=plan.id,
        metadata={"code": plan.code, "amount_minor": plan.default_amount_minor},
    )
    return plan
