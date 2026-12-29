"""CSV export and server-cached dry-run CSV import routes."""

from __future__ import annotations

import secrets
import time

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db.models import AdminUser
from app.domain.enums import ActorType
from app.domain.errors import ValidationDomainError
from app.services.audit_service import record_audit
from app.services.docx_export_service import (
    export_customers_docx,
    export_full_report_docx,
    export_payments_docx,
    export_subscriptions_docx,
)
from app.services.export_service import (
    ParsedImportRow,
    commit_import_rows,
    export_customers_csv,
    export_payments_csv,
    export_subscriptions_csv,
    generate_import_template_csv,
    parse_import_csv,
)
from app.services.settings_service import load_settings
from app.web.deps import (
    get_clock_dep,
    get_db,
    redirect_with_flash,
    render_page,
    require_admin,
    verify_csrf,
)

router = APIRouter(tags=["imports-exports"])

_PENDING_TTL_SECONDS = 900
# Token -> (admin_user_id, created_monotonic_ts, valid_rows)
_PENDING_IMPORTS: dict[str, tuple[int, float, list[ParsedImportRow]]] = {}


def _prune_pending_imports() -> None:
    now = time.monotonic()
    expired = [k for k, (_, ts, _) in _PENDING_IMPORTS.items() if now - ts > _PENDING_TTL_SECONDS]
    for key in expired:
        _PENDING_IMPORTS.pop(key, None)


@router.get("/imports")
async def imports_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
):
    return await render_page(
        request,
        "imports/index.html",
        db=db,
        admin=admin,
        active_nav="imports",
        context={"preview": None, "import_token": None, "error": None},
    )


@router.get("/imports/template")
async def imports_template(_admin: AdminUser = Depends(require_admin)):
    csv_data = generate_import_template_csv()
    return Response(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="tg_remainder_template.csv"'},
    )


@router.post("/imports/preview")
async def imports_preview(
    request: Request,
    csv_file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
):
    _prune_pending_imports()
    raw_bytes = await csv_file.read(2 * 1024 * 1024 + 1)
    if len(raw_bytes) > 2 * 1024 * 1024:
        return await render_page(
            request,
            "imports/index.html",
            db=db,
            admin=admin,
            active_nav="imports",
            status_code=400,
            context={"preview": None, "import_token": None, "error": "CSV must be under 2 MB."},
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return await render_page(
            request,
            "imports/index.html",
            db=db,
            admin=admin,
            active_nav="imports",
            status_code=400,
            context={
                "preview": None,
                "import_token": None,
                "error": "CSV file must be UTF-8 encoded.",
            },
        )

    app_settings = await load_settings(db)
    try:
        preview = await parse_import_csv(
            db, text, default_country_code=app_settings.default_country_code
        )
    except ValidationDomainError as exc:
        return await render_page(
            request,
            "imports/index.html",
            db=db,
            admin=admin,
            active_nav="imports",
            status_code=400,
            context={"preview": None, "import_token": None, "error": exc.message},
        )

    token = None
    if preview.valid_rows:
        token = secrets.token_urlsafe(24)
        _PENDING_IMPORTS[token] = (admin.id, time.monotonic(), preview.valid_rows)

    return await render_page(
        request,
        "imports/index.html",
        db=db,
        admin=admin,
        active_nav="imports",
        context={"preview": preview, "import_token": token, "error": None},
    )


@router.post("/imports/commit")
async def imports_commit(
    import_token: str = Form(""),
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
    _csrf: None = Depends(verify_csrf),
):
    _prune_pending_imports()
    entry = _PENDING_IMPORTS.pop(import_token, None)
    if entry is None or entry[0] != admin.id:
        return redirect_with_flash(
            "/imports", "Import preview expired or invalid. Upload the CSV again.", "error"
        )

    _, _, rows = entry
    app_settings = await load_settings(db)
    try:
        c_count, s_count = await commit_import_rows(
            db,
            rows,
            default_currency=app_settings.default_currency,
            default_country_code=app_settings.default_country_code,
            preserve_billing_day=app_settings.preserve_billing_day,
            clock=clock,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=admin.username,
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        return redirect_with_flash("/imports", f"Import failed (rolled back): {exc}", "error")

    return redirect_with_flash(
        "/subscriptions",
        f"Imported {s_count} subscription(s) and {c_count} new customer(s).",
    )


_DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


@router.get("/export/{entity}")
async def export_data(
    entity: str,
    db: AsyncSession = Depends(get_db),
    admin: AdminUser = Depends(require_admin),
    clock: Clock = Depends(get_clock_dep),
):
    app_settings = await load_settings(db)
    today = clock.today(app_settings.timezone)
    content: str | bytes
    media_type = "text/csv; charset=utf-8"

    if entity == "customers":
        content = await export_customers_csv(db)
        filename = f"customers_{today.isoformat()}.csv"
    elif entity == "subscriptions":
        content = await export_subscriptions_csv(
            db, today=today, expiring_window_days=app_settings.expiring_window_days
        )
        filename = f"subscriptions_{today.isoformat()}.csv"
    elif entity == "payments":
        content = await export_payments_csv(db, tz_name=app_settings.timezone)
        filename = f"payments_{today.isoformat()}.csv"
    elif entity == "customers.docx":
        content = await export_customers_docx(db, tz_name=app_settings.timezone)
        filename = f"customers_{today.isoformat()}.docx"
        media_type = _DOCX_MEDIA_TYPE
    elif entity == "subscriptions.docx":
        content = await export_subscriptions_docx(
            db,
            today=today,
            tz_name=app_settings.timezone,
            expiring_window_days=app_settings.expiring_window_days,
        )
        filename = f"subscriptions_{today.isoformat()}.docx"
        media_type = _DOCX_MEDIA_TYPE
    elif entity == "payments.docx":
        content = await export_payments_docx(
            db,
            tz_name=app_settings.timezone,
            default_currency=app_settings.default_currency,
        )
        filename = f"payments_{today.isoformat()}.docx"
        media_type = _DOCX_MEDIA_TYPE
    elif entity == "report.docx":
        content = await export_full_report_docx(
            db,
            today=today,
            tz_name=app_settings.timezone,
            expiring_window_days=app_settings.expiring_window_days,
            default_currency=app_settings.default_currency,
        )
        filename = f"tg_remainder_report_{today.isoformat()}.docx"
        media_type = _DOCX_MEDIA_TYPE
    else:
        return Response("Unknown export type", status_code=404)

    await record_audit(
        db,
        actor_type=ActorType.WEB_ADMIN,
        actor_id=admin.username,
        action="backup.export",
        metadata={"entity": entity},
    )
    await db.commit()
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
