"""Audit log viewer route."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminUser
from app.services.audit_service import list_audit_logs
from app.web.deps import get_db, render_page, require_admin

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("")
async def audit_page(
    request: Request,
    action: str = Query(default=""),
    actor_type: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    logs = await list_audit_logs(
        db,
        action_filter=action or None,
        actor_type=actor_type or None,
        limit=200,
    )
    return await render_page(
        request,
        "audit/list.html",
        db=db,
        admin=admin,
        active_nav="audit",
        context={"logs": logs, "action_filter": action, "actor_type_filter": actor_type},
    )
