"""Customer CRUD, normalization, search, and archive service."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Customer, Subscription
from app.domain.enums import ActorType
from app.domain.errors import NotFoundError, ValidationDomainError
from app.domain.phone import clean_telegram_username, normalize_phone_digits
from app.services.audit_service import record_audit


def _normalize_contacts(
    *,
    full_name: str,
    phone: str | None,
    whatsapp_number: str | None,
    telegram_username: str | None,
    telegram_user_id: int | None,
    email: str | None,
    default_country_code: str,
) -> dict[str, object]:
    clean_name = full_name.strip()
    if not clean_name:
        raise ValidationDomainError("Customer name is required.")
    if len(clean_name) > 150:
        raise ValidationDomainError("Customer name must be 150 characters or fewer.")

    try:
        norm_phone = normalize_phone_digits(phone, default_country_code)
        norm_wa = normalize_phone_digits(whatsapp_number, default_country_code) or norm_phone
        norm_tg = clean_telegram_username(telegram_username)
    except ValueError as exc:
        raise ValidationDomainError(str(exc)) from exc

    clean_email = email.strip() if email and email.strip() else None
    if clean_email and ("@" not in clean_email or len(clean_email) > 180):
        raise ValidationDomainError(f"Invalid email address '{clean_email}'.")

    if telegram_user_id is not None and telegram_user_id <= 0:
        raise ValidationDomainError("Telegram user ID must be a positive integer.")

    return {
        "full_name": clean_name,
        "phone": norm_phone,
        "whatsapp_number": norm_wa,
        "telegram_username": norm_tg,
        "telegram_user_id": telegram_user_id,
        "email": clean_email,
    }


async def list_customers(
    session: AsyncSession,
    *,
    query: str | None = None,
    include_archived: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[Customer]:
    stmt = (
        select(Customer)
        .options(selectinload(Customer.subscriptions))
        .order_by(func.lower(Customer.full_name), Customer.id)
    )
    if not include_archived:
        stmt = stmt.where(Customer.is_archived.is_(False))
    if query and query.strip():
        q = query.strip()
        like = f"%{q}%"
        digits = "".join(ch for ch in q if ch.isdigit())
        conditions = [
            Customer.full_name.ilike(like),
            Customer.email.ilike(like),
            Customer.telegram_username.ilike(f"%{q.lstrip('@')}%"),
            Customer.phone.ilike(like),
            Customer.whatsapp_number.ilike(like),
        ]
        if digits:
            conditions.append(Customer.phone.ilike(f"%{digits}%"))
            conditions.append(Customer.whatsapp_number.ilike(f"%{digits}%"))
        if q.lstrip("#").isdigit():
            conditions.append(Customer.id == int(q.lstrip("#")))
        stmt = stmt.where(or_(*conditions))
    stmt = stmt.limit(limit).offset(offset)
    rows = await session.scalars(stmt)
    return list(rows.all())


async def get_customer(
    session: AsyncSession,
    customer_id: int,
    *,
    load_subscriptions: bool = False,
) -> Customer:
    stmt = select(Customer).where(Customer.id == customer_id)
    if load_subscriptions:
        stmt = stmt.options(
            selectinload(Customer.subscriptions).selectinload(Subscription.plan)
        )
    customer = await session.scalar(stmt)
    if customer is None:
        raise NotFoundError(f"Customer #{customer_id} not found.")
    return customer


async def create_customer(
    session: AsyncSession,
    *,
    full_name: str,
    phone: str | None = None,
    whatsapp_number: str | None = None,
    telegram_username: str | None = None,
    telegram_user_id: int | None = None,
    email: str | None = None,
    notes: str | None = None,
    default_country_code: str = "91",
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Customer:
    cleaned = _normalize_contacts(
        full_name=full_name,
        phone=phone,
        whatsapp_number=whatsapp_number,
        telegram_username=telegram_username,
        telegram_user_id=telegram_user_id,
        email=email,
        default_country_code=default_country_code,
    )
    customer = Customer(
        **cleaned,
        notes=notes.strip() if notes and notes.strip() else None,
        is_archived=False,
    )
    session.add(customer)
    await session.flush()
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="customer.create",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"name": customer.full_name},
    )
    return customer


async def find_customer_by_name(session: AsyncSession, full_name: str) -> Customer | None:
    """Case-insensitive, whitespace-trimmed lookup for an existing active customer."""
    clean = full_name.strip().lower()
    if not clean:
        return None
    return await session.scalar(
        select(Customer)
        .where(
            Customer.is_archived.is_(False),
            func.lower(func.trim(Customer.full_name)) == clean,
        )
        .order_by(Customer.id)
        .limit(1)
    )


async def find_or_create_customer(
    session: AsyncSession,
    *,
    full_name: str,
    phone: str | None = None,
    whatsapp_number: str | None = None,
    telegram_username: str | None = None,
    telegram_user_id: int | None = None,
    email: str | None = None,
    notes: str | None = None,
    default_country_code: str = "91",
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> tuple[Customer, bool]:
    """Return (customer, created). Reuses an existing customer matched by name.

    When reusing, only blank contact fields are filled in so existing details are never clobbered.
    """
    existing = await find_customer_by_name(session, full_name)
    if existing is None:
        customer = await create_customer(
            session,
            full_name=full_name,
            phone=phone,
            whatsapp_number=whatsapp_number,
            telegram_username=telegram_username,
            telegram_user_id=telegram_user_id,
            email=email,
            notes=notes,
            default_country_code=default_country_code,
            actor_type=actor_type,
            actor_id=actor_id,
        )
        return customer, True

    cleaned = _normalize_contacts(
        full_name=full_name,
        phone=phone,
        whatsapp_number=whatsapp_number,
        telegram_username=telegram_username,
        telegram_user_id=telegram_user_id,
        email=email,
        default_country_code=default_country_code,
    )
    updated_fields: list[str] = []
    for field in ("phone", "whatsapp_number", "telegram_username", "telegram_user_id", "email"):
        new_val = cleaned[field]
        if getattr(existing, field) is None and new_val is not None:
            setattr(existing, field, new_val)
            updated_fields.append(field)
    if updated_fields:
        await session.flush()
        await record_audit(
            session,
            actor_type=actor_type,
            actor_id=actor_id,
            action="customer.enrich",
            entity_type="customer",
            entity_id=existing.id,
            metadata={"fields": updated_fields},
        )
    return existing, False


async def update_customer(
    session: AsyncSession,
    customer_id: int,
    *,
    full_name: str,
    phone: str | None = None,
    whatsapp_number: str | None = None,
    telegram_username: str | None = None,
    telegram_user_id: int | None = None,
    email: str | None = None,
    notes: str | None = None,
    default_country_code: str = "91",
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Customer:
    customer = await get_customer(session, customer_id)
    cleaned = _normalize_contacts(
        full_name=full_name,
        phone=phone,
        whatsapp_number=whatsapp_number,
        telegram_username=telegram_username,
        telegram_user_id=telegram_user_id,
        email=email,
        default_country_code=default_country_code,
    )
    for key, val in cleaned.items():
        setattr(customer, key, val)
    customer.notes = notes.strip() if notes and notes.strip() else None
    await session.flush()
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="customer.update",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"name": customer.full_name},
    )
    return customer


async def set_customer_archived(
    session: AsyncSession,
    customer_id: int,
    *,
    archived: bool,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> Customer:
    customer = await get_customer(session, customer_id)
    customer.is_archived = archived
    await session.flush()
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="customer.archive" if archived else "customer.restore",
        entity_type="customer",
        entity_id=customer.id,
    )
    return customer
