"""Append-only structured audit trail."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog
from app.domain.enums import ActorType


async def record_audit(
    session: AsyncSession,
    *,
    actor_type: ActorType | str,
    actor_id: str,
    action: str,
    entity_type: str | None = None,
    entity_id: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an audit log entry inside the caller's active transaction."""
    entry = AuditLog(
        actor_type=str(actor_type),
        actor_id=str(actor_id)[:100],
        action=action[:80],
        entity_type=entity_type[:64] if entity_type else None,
        entity_id=entity_id,
        metadata_json=json.dumps(metadata, default=str, ensure_ascii=False)
        if metadata is not None
        else None,
    )
    session.add(entry)
    await session.flush()
    return entry


async def list_audit_logs(
    session: AsyncSession,
    *,
    action_filter: str | None = None,
    actor_type: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[AuditLog]:
    stmt = select(AuditLog).order_by(desc(AuditLog.created_at), desc(AuditLog.id))
    if action_filter:
        stmt = stmt.where(AuditLog.action.ilike(f"%{action_filter.strip()}%"))
    if actor_type:
        stmt = stmt.where(AuditLog.actor_type == actor_type)
    stmt = stmt.limit(limit).offset(offset)
    rows = await session.scalars(stmt)
    return list(rows.all())
