#!/bin/sh
set -eu

# Run Alembic schema migrations and seed missing default plans/settings idempotently.
alembic upgrade head
if [ -n "${DEFAULT_ADMIN_PASSWORD:-}" ]; then
  python scripts/seed_admin.py --if-missing
else
  python scripts/seed_admin.py --defaults-only
fi

# Embedded Telegram updates + APScheduler MUST run with --workers 1.
exec uvicorn app.main:get_app --factory --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
