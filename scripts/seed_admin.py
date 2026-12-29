"""Idempotent CLI seed script for default plans, settings, and admin user.

Usage:
    python scripts/seed_admin.py
    python scripts/seed_admin.py --username admin --password "strong-password"
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path

from argon2 import PasswordHasher
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from app.config import get_settings  # noqa: E402
from app.db.models import AdminSession, AdminUser, AppSetting, Plan  # noqa: E402
from app.db.session import create_engine_and_factory  # noqa: E402
from app.defaults import DEFAULT_PLANS, DEFAULT_SETTINGS  # noqa: E402

_hasher = PasswordHasher()


async def seed_defaults(session: AsyncSession) -> tuple[int, int]:
    """Insert missing default plans and settings without overwriting admin edits."""
    plans_added = 0
    for spec in DEFAULT_PLANS:
        existing = await session.scalar(select(Plan).where(Plan.code == str(spec["code"])))
        if existing is None:
            session.add(Plan(**spec))
            plans_added += 1

    settings_added = 0
    for key, (value, value_type) in DEFAULT_SETTINGS.items():
        existing_setting = await session.get(AppSetting, key)
        if existing_setting is None:
            session.add(AppSetting(key=key, value=value, value_type=value_type))
            settings_added += 1

    await session.flush()
    return plans_added, settings_added


async def upsert_admin(
    session: AsyncSession,
    username: str,
    password: str,
    display_name: str = "Admin",
    *,
    rename_primary: bool = False,
) -> str:
    """Create admin account, rename primary admin, or update password if it exists."""
    clean_user = username.strip()
    if len(clean_user) < 3:
        raise ValueError("Admin username must be at least 3 characters.")
    if any(ch.isspace() for ch in clean_user):
        raise ValueError("Admin username cannot contain spaces.")
    if len(password) < 8:
        raise ValueError("Admin password must be at least 8 characters.")

    pw_hash = _hasher.hash(password)
    if rename_primary:
        primary = await session.scalar(select(AdminUser).order_by(AdminUser.id).limit(1))
        if primary is not None:
            primary.username = clean_user
            primary.password_hash = pw_hash
            primary.is_active = True
            await session.execute(
                delete(AdminSession).where(AdminSession.admin_user_id == primary.id)
            )
            return f"updated:{clean_user}"

    existing = await session.scalar(select(AdminUser).where(AdminUser.username == clean_user))
    if existing is None:
        session.add(
            AdminUser(
                username=clean_user,
                password_hash=pw_hash,
                display_name=display_name,
                is_active=True,
            )
        )
        return "created"

    existing.password_hash = pw_hash
    existing.is_active = True
    await session.execute(delete(AdminSession).where(AdminSession.admin_user_id == existing.id))
    return "updated"


async def main() -> None:
    parser = argparse.ArgumentParser(description="Seed default plans, settings, and admin user.")
    parser.add_argument("--username", default=None, help="Admin username")
    parser.add_argument("--password", default=None, help="Admin password (min 8 chars)")
    parser.add_argument("--display-name", default="Admin", help="Admin display name")
    parser.add_argument("--defaults-only", action="store_true", help="Only seed plans & settings")
    parser.add_argument(
        "--if-missing",
        action="store_true",
        help="Only create admin if no admin user exists yet (safe for container boot)",
    )
    parser.add_argument(
        "--rename-primary",
        action="store_true",
        help="Rename and reset the existing primary admin instead of creating a duplicate",
    )
    args = parser.parse_args()

    settings = get_settings()
    engine, factory = create_engine_and_factory(settings.database_url)
    try:
        async with factory() as session:
            plans_added, settings_added = await seed_defaults(session)
            admin_status = "skipped"
            if not args.defaults_only:
                should_create = True
                if args.if_missing:
                    any_admin = await session.scalar(select(AdminUser.id).limit(1))
                    should_create = any_admin is None
                if should_create:
                    username = (
                        args.username
                        or os.environ.get("RESET_ADMIN_USERNAME")
                        or settings.default_admin_username
                        or "admin"
                    )
                    password = (
                        args.password
                        or os.environ.get("RESET_ADMIN_PASSWORD")
                        or settings.default_admin_password
                    )
                    if not password:
                        prompt = f"Enter password for admin '{username}' (min 8 chars): "
                        password = getpass.getpass(prompt)
                    admin_status = await upsert_admin(
                        session,
                        username,
                        password,
                        args.display_name,
                        rename_primary=args.rename_primary,
                    )
                else:
                    admin_status = "exists"
            await session.commit()
            print(
                f"Seed complete: plans_added={plans_added}, "
                f"settings_added={settings_added}, admin={admin_status}"
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
