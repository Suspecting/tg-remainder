"""Tests for dynamic DB-backed Telegram admin & notification recipient management."""

from __future__ import annotations

import pytest

from app.domain.errors import ConflictError, ValidationDomainError
from app.services.telegram_access_service import (
    add_extra_admin,
    add_extra_notify_chat,
    get_effective_admin_ids,
    get_effective_notify_ids,
    remove_extra_admin,
    remove_extra_notify_chat,
    set_notify_root_enabled,
    toggle_extra_admin,
    toggle_extra_notify_chat,
)


async def test_dynamic_admins_and_notify_groups(db_factory) -> None:
    env_admins = frozenset({100})
    env_notify = frozenset({100})

    async with db_factory() as session:
        # Initially equals env IDs
        assert await get_effective_admin_ids(session, env_admins) == frozenset({100})
        assert await get_effective_notify_ids(session, env_notify) == frozenset({100})

        # Negative group ID rejected for bot admin
        with pytest.raises(ValidationDomainError, match="personal positive"):
            await add_extra_admin(session, raw_id="-100123", label="Group")

        # Add tester admin with also_notify=True
        await add_extra_admin(session, raw_id="222", label="Tester", also_notify=True)
        await session.commit()
        assert await get_effective_admin_ids(session, env_admins) == frozenset({100, 222})
        assert await get_effective_notify_ids(session, env_notify) == frozenset({100, 222})

        # Duplicate admin blocked
        with pytest.raises(ConflictError):
            await add_extra_admin(session, raw_id="222", label="Dup")

        # Pause tester admin -> removed from effective admins immediately
        await toggle_extra_admin(session, user_id=222)
        await session.commit()
        assert await get_effective_admin_ids(session, env_admins) == frozenset({100})

        # Add negative group chat ID for notifications and disable root DM
        await add_extra_notify_chat(session, raw_id="-100999", label="Testing Group")
        await set_notify_root_enabled(session, enabled=False)
        await session.commit()
        assert await get_effective_notify_ids(session, env_notify) == frozenset({222, -100999})

        # Pause group chat & remove both cleanly
        await toggle_extra_notify_chat(session, chat_id=-100999)
        await session.commit()
        assert await get_effective_notify_ids(session, env_notify) == frozenset({222})

        await remove_extra_notify_chat(session, chat_id=-100999)
        await remove_extra_notify_chat(session, chat_id=222)
        await remove_extra_admin(session, user_id=222)
        await set_notify_root_enabled(session, enabled=True)
        await session.commit()
        assert await get_effective_notify_ids(session, env_notify) == frozenset({100})
