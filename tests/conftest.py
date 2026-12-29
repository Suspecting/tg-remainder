"""Shared pytest fixtures providing isolated SQLite DB, seeded plans, and FakeClock."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fakes import FakeClock

from app.db.base import Base
from app.db.session import create_engine_and_factory
from app.services.plan_service import ensure_default_plans
from app.services.settings_service import ensure_default_settings


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock.at_local(2026, 12, 29, 9, 0)


@pytest.fixture
async def db_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    db_file = tmp_path / "app_test.db"
    engine, factory = create_engine_and_factory(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as session:
        await ensure_default_plans(session)
        await ensure_default_settings(session)
        await session.commit()
    try:
        yield factory
    finally:
        await engine.dispose()
