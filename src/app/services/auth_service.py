"""Authentication, Argon2id password verification, server sessions, and rate limiting."""

from __future__ import annotations

import hashlib
import secrets
import time
from collections import defaultdict
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db.models import AdminSession, AdminUser
from app.domain.enums import ActorType
from app.domain.errors import ValidationDomainError
from app.services.audit_service import record_audit

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class LoginRateLimiter:
    """Simple per-key sliding-window brute-force limiter (in-memory for single process)."""

    def __init__(self, max_attempts: int = 8, window_seconds: int = 300) -> None:
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _prune(self, key: str, now_ts: float) -> None:
        cutoff = now_ts - self._window
        self._failures[key] = [ts for ts in self._failures[key] if ts > cutoff]

    def is_blocked(self, key: str) -> bool:
        now_ts = time.monotonic()
        self._prune(key, now_ts)
        return len(self._failures[key]) >= self._max_attempts

    def record_failure(self, key: str) -> None:
        now_ts = time.monotonic()
        self._prune(key, now_ts)
        self._failures[key].append(now_ts)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


async def authenticate_admin(
    session: AsyncSession,
    *,
    username: str,
    password: str,
    clock: Clock,
    ip_address: str | None = None,
) -> AdminUser | None:
    clean_user = username.strip()
    user = await session.scalar(select(AdminUser).where(AdminUser.username == clean_user))
    if user is None or not user.is_active or not verify_password(user.password_hash, password):
        await record_audit(
            session,
            actor_type=ActorType.WEB_ADMIN,
            actor_id=clean_user or "unknown",
            action="auth.login_failed",
            entity_type="admin_user",
            entity_id=user.id if user else None,
            metadata={"ip": ip_address or ""},
        )
        return None

    user.last_login_at = clock.now_utc()
    if _hasher.check_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    await record_audit(
        session,
        actor_type=ActorType.WEB_ADMIN,
        actor_id=user.username,
        action="auth.login",
        entity_type="admin_user",
        entity_id=user.id,
        metadata={"ip": ip_address or ""},
    )
    await session.flush()
    return user


async def create_session(
    session: AsyncSession,
    *,
    admin_user: AdminUser,
    clock: Clock,
    ttl_hours: int,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> str:
    """Create a server-side session and return the opaque raw cookie token."""
    raw_token = secrets.token_urlsafe(32)
    now = clock.now_utc()
    session.add(
        AdminSession(
            token_hash=hash_session_token(raw_token),
            admin_user_id=admin_user.id,
            expires_at=now + timedelta(hours=ttl_hours),
            last_seen_at=now,
            ip_address=ip_address[:64] if ip_address else None,
            user_agent=user_agent[:255] if user_agent else None,
        )
    )
    await session.flush()
    return raw_token


async def get_admin_for_session_token(
    session: AsyncSession,
    *,
    raw_token: str | None,
    clock: Clock,
) -> AdminUser | None:
    if not raw_token:
        return None
    token_hash = hash_session_token(raw_token)
    now = clock.now_utc()
    row = await session.scalar(select(AdminSession).where(AdminSession.token_hash == token_hash))
    if row is None:
        return None
    if row.expires_at <= now:
        await session.delete(row)
        await session.flush()
        return None
    user = await session.get(AdminUser, row.admin_user_id)
    if user is None or not user.is_active:
        return None
    # Avoid excessive write churn; refresh last_seen_at when >5 min stale.
    if (now - row.last_seen_at).total_seconds() > 300:
        row.last_seen_at = now
        await session.flush()
    return user


async def revoke_session(session: AsyncSession, raw_token: str | None) -> None:
    if not raw_token:
        return
    token_hash = hash_session_token(raw_token)
    await session.execute(delete(AdminSession).where(AdminSession.token_hash == token_hash))
    await session.flush()


async def cleanup_expired_sessions(session: AsyncSession, clock: Clock) -> int:
    """Delete expired admin sessions; returns number of rows removed."""
    now = clock.now_utc()
    result = await session.execute(delete(AdminSession).where(AdminSession.expires_at <= now))
    await session.flush()
    return int(result.rowcount or 0)


async def update_admin_credentials(
    session: AsyncSession,
    *,
    admin_user: AdminUser,
    current_password: str,
    new_username: str,
    new_password: str,
    confirm_password: str,
    current_raw_token: str | None = None,
) -> tuple[bool, bool]:
    """Update an admin's username and/or password after verifying the current password.

    Returns (username_changed, password_changed).
    """
    if not verify_password(admin_user.password_hash, current_password):
        raise ValidationDomainError("Current password is incorrect.")

    clean_username = new_username.strip()
    if len(clean_username) < 3 or len(clean_username) > 100:
        raise ValidationDomainError("Username must be between 3 and 100 characters.")
    if any(ch.isspace() for ch in clean_username):
        raise ValidationDomainError("Username cannot contain spaces.")

    username_changed = clean_username != admin_user.username
    if username_changed:
        existing = await session.scalar(
            select(AdminUser).where(
                AdminUser.username == clean_username,
                AdminUser.id != admin_user.id,
            )
        )
        if existing is not None:
            raise ValidationDomainError(f"Username '{clean_username}' is already taken.")

    password_changed = bool(new_password or confirm_password)
    if password_changed:
        if len(new_password) < 8:
            raise ValidationDomainError("New password must be at least 8 characters.")
        if new_password != confirm_password:
            raise ValidationDomainError("New password and confirmation do not match.")

    if not username_changed and not password_changed:
        raise ValidationDomainError("Enter a new username or a new password to update.")

    old_username = admin_user.username
    if username_changed:
        admin_user.username = clean_username
    if password_changed:
        admin_user.password_hash = hash_password(new_password)

        # Revoke all other sessions for this admin while keeping the current session signed in.
        stmt = delete(AdminSession).where(AdminSession.admin_user_id == admin_user.id)
        if current_raw_token:
            stmt = stmt.where(AdminSession.token_hash != hash_session_token(current_raw_token))
        await session.execute(stmt)

    await record_audit(
        session,
        actor_type=ActorType.WEB_ADMIN,
        actor_id=admin_user.username,
        action="auth.credentials_updated",
        entity_type="admin_user",
        entity_id=admin_user.id,
        metadata={
            "username_changed": username_changed,
            "old_username": old_username if username_changed else None,
            "password_changed": password_changed,
        },
    )
    await session.flush()
    return username_changed, password_changed
