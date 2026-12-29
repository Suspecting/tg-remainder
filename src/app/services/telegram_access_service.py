"""DB-backed Telegram admin allowlist & notification recipient management (no restart needed)."""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting
from app.domain.enums import ActorType
from app.domain.errors import ConflictError, ValidationDomainError
from app.services.audit_service import record_audit

KEY_EXTRA_ADMINS = "extra_admin_telegram_ids"
KEY_EXTRA_NOTIFY = "extra_notify_telegram_ids"
KEY_NOTIFY_ROOT = "notify_root_admins"


@dataclass(frozen=True, slots=True)
class TelegramEntry:
    id: int
    label: str
    is_active: bool = True

    def to_dict(self) -> dict[str, object]:
        return {"id": self.id, "label": self.label, "is_active": self.is_active}


def _parse_entries(raw: str | None) -> list[TelegramEntry]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    entries: list[TelegramEntry] = []
    seen: set[int] = set()
    for item in data:
        if isinstance(item, int):
            eid, label, active = item, "", True
        elif isinstance(item, dict) and "id" in item:
            try:
                eid = int(item["id"])
            except (ValueError, TypeError):
                continue
            label = str(item.get("label") or "").strip()[:80]
            active = bool(item.get("is_active", True))
        else:
            continue
        if eid == 0 or eid in seen:
            continue
        seen.add(eid)
        entries.append(TelegramEntry(id=eid, label=label, is_active=active))
    return entries


async def _load_entries(session: AsyncSession, key: str) -> list[TelegramEntry]:
    row = await session.get(AppSetting, key)
    return _parse_entries(row.value if row else None)


async def _save_entries(session: AsyncSession, key: str, entries: list[TelegramEntry]) -> None:
    payload = json.dumps([e.to_dict() for e in entries], ensure_ascii=False)
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=payload, value_type="json"))
    else:
        row.value = payload
        row.value_type = "json"
    await session.flush()


async def list_extra_admins(session: AsyncSession) -> list[TelegramEntry]:
    return await _load_entries(session, KEY_EXTRA_ADMINS)


async def list_extra_notify_chats(session: AsyncSession) -> list[TelegramEntry]:
    return await _load_entries(session, KEY_EXTRA_NOTIFY)


async def is_notify_root_enabled(session: AsyncSession) -> bool:
    row = await session.get(AppSetting, KEY_NOTIFY_ROOT)
    if row is None:
        return True
    return row.value.strip().lower() in {"true", "1", "yes", "on"}


async def get_effective_admin_ids(
    session: AsyncSession, env_admin_ids: frozenset[int]
) -> frozenset[int]:
    """Union of permanent .env root admins and active DB-managed admins."""
    extra = await list_extra_admins(session)
    ids = set(env_admin_ids) | {e.id for e in extra if e.is_active and e.id > 0}
    return frozenset(ids)


async def get_effective_notify_ids(
    session: AsyncSession, env_notify_ids: frozenset[int]
) -> frozenset[int]:
    """Union of optional .env root chat(s) and active DB-managed user/group chat IDs."""
    ids: set[int] = set()
    if await is_notify_root_enabled(session):
        ids.update(env_notify_ids)
    extra = await list_extra_notify_chats(session)
    ids.update(e.id for e in extra if e.is_active and e.id != 0)
    return frozenset(ids)


def _parse_id_input(raw_id: str, *, allow_negative: bool) -> int:
    cleaned = raw_id.strip()
    try:
        val = int(cleaned)
    except ValueError as exc:
        raise ValidationDomainError("Telegram ID must be a numeric integer.") from exc
    if val == 0:
        raise ValidationDomainError("Telegram ID cannot be 0.")
    if not allow_negative and val < 0:
        raise ValidationDomainError(
            "Bot admin must be a personal positive User ID (groups go under Notifications)."
        )
    return val


async def add_extra_admin(
    session: AsyncSession,
    *,
    raw_id: str,
    label: str = "",
    also_notify: bool = False,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> TelegramEntry:
    user_id = _parse_id_input(raw_id, allow_negative=False)
    clean_label = label.strip()[:80]
    entries = await _load_entries(session, KEY_EXTRA_ADMINS)
    if any(e.id == user_id for e in entries):
        raise ConflictError(f"Telegram User ID {user_id} is already in the admin list.")
    entry = TelegramEntry(id=user_id, label=clean_label, is_active=True)
    entries.append(entry)
    await _save_entries(session, KEY_EXTRA_ADMINS, entries)
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="telegram.admin_add",
        metadata={"user_id": user_id, "label": clean_label, "also_notify": also_notify},
    )
    if also_notify:
        notify_entries = await _load_entries(session, KEY_EXTRA_NOTIFY)
        if not any(e.id == user_id for e in notify_entries):
            notify_entries.append(TelegramEntry(id=user_id, label=clean_label, is_active=True))
            await _save_entries(session, KEY_EXTRA_NOTIFY, notify_entries)
    return entry


async def toggle_extra_admin(
    session: AsyncSession,
    *,
    user_id: int,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> TelegramEntry:
    entries = await _load_entries(session, KEY_EXTRA_ADMINS)
    updated: TelegramEntry | None = None
    new_list: list[TelegramEntry] = []
    for e in entries:
        if e.id == user_id:
            updated = TelegramEntry(id=e.id, label=e.label, is_active=not e.is_active)
            new_list.append(updated)
        else:
            new_list.append(e)
    if updated is None:
        raise ValidationDomainError(f"Admin ID {user_id} not found.")
    await _save_entries(session, KEY_EXTRA_ADMINS, new_list)
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="telegram.admin_toggle",
        metadata={"user_id": user_id, "is_active": updated.is_active},
    )
    return updated


async def remove_extra_admin(
    session: AsyncSession,
    *,
    user_id: int,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> None:
    entries = await _load_entries(session, KEY_EXTRA_ADMINS)
    new_list = [e for e in entries if e.id != user_id]
    if len(new_list) == len(entries):
        raise ValidationDomainError(f"Admin ID {user_id} not found.")
    await _save_entries(session, KEY_EXTRA_ADMINS, new_list)
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="telegram.admin_remove",
        metadata={"user_id": user_id},
    )


async def add_extra_notify_chat(
    session: AsyncSession,
    *,
    raw_id: str,
    label: str = "",
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> TelegramEntry:
    chat_id = _parse_id_input(raw_id, allow_negative=True)
    clean_label = label.strip()[:80]
    entries = await _load_entries(session, KEY_EXTRA_NOTIFY)
    if any(e.id == chat_id for e in entries):
        raise ConflictError(f"Chat ID {chat_id} is already in the notification list.")
    entry = TelegramEntry(id=chat_id, label=clean_label, is_active=True)
    entries.append(entry)
    await _save_entries(session, KEY_EXTRA_NOTIFY, entries)
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="telegram.notify_add",
        metadata={"chat_id": chat_id, "label": clean_label},
    )
    return entry


async def toggle_extra_notify_chat(
    session: AsyncSession,
    *,
    chat_id: int,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> TelegramEntry:
    entries = await _load_entries(session, KEY_EXTRA_NOTIFY)
    updated: TelegramEntry | None = None
    new_list: list[TelegramEntry] = []
    for e in entries:
        if e.id == chat_id:
            updated = TelegramEntry(id=e.id, label=e.label, is_active=not e.is_active)
            new_list.append(updated)
        else:
            new_list.append(e)
    if updated is None:
        raise ValidationDomainError(f"Chat ID {chat_id} not found.")
    await _save_entries(session, KEY_EXTRA_NOTIFY, new_list)
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="telegram.notify_toggle",
        metadata={"chat_id": chat_id, "is_active": updated.is_active},
    )
    return updated


async def remove_extra_notify_chat(
    session: AsyncSession,
    *,
    chat_id: int,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> None:
    entries = await _load_entries(session, KEY_EXTRA_NOTIFY)
    new_list = [e for e in entries if e.id != chat_id]
    if len(new_list) == len(entries):
        raise ValidationDomainError(f"Chat ID {chat_id} not found.")
    await _save_entries(session, KEY_EXTRA_NOTIFY, new_list)
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="telegram.notify_remove",
        metadata={"chat_id": chat_id},
    )


async def set_notify_root_enabled(
    session: AsyncSession,
    *,
    enabled: bool,
    actor_type: ActorType = ActorType.WEB_ADMIN,
    actor_id: str = "admin",
) -> None:
    row = await session.get(AppSetting, KEY_NOTIFY_ROOT)
    val = "true" if enabled else "false"
    if row is None:
        session.add(AppSetting(key=KEY_NOTIFY_ROOT, value=val, value_type="bool"))
    else:
        row.value = val
        row.value_type = "bool"
    await record_audit(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="telegram.notify_root_toggle",
        metadata={"enabled": enabled},
    )
    await session.flush()
