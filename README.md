# TG Reminder — Subscription & Bot Renewal Manager

Single-process **Web Dashboard + Telegram Admin Bot + Automated IST Scheduler** for tracking bot subscriptions (`1 Month`, `3 Months`, `6 Months`, `1 Year`, or custom plans), receiving **3-day advance copy-ready Telegram reminders**, and renewing with **one click directly from Telegram or Web**.

- Architecture & data model: [ARCHITECTURE.md](./ARCHITECTURE.md)
- Implementation roadmap & checklists: [PLAN.md](./PLAN.md)

---

## Quick Start (Local Setup)

1. **Create `.env` from example:**
   ```bash
   cp .env.example .env
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"  # paste into SECRET_KEY
   ```
   Fill in:
   - `TELEGRAM_BOT_TOKEN` (from `@BotFather`)
   - `ADMIN_TELEGRAM_IDS` (your numeric Telegram user ID from `@userinfobot`)
   - `DEFAULT_ADMIN_PASSWORD` (optional, or enter interactively when seeding)

2. **Install dependencies (already done if `.venv/` exists):**
   ```bash
   uv venv .venv
   uv pip install --python .venv/bin/python -e ".[dev]"
   ```

3. **Run migrations & seed default plans, settings, and admin user:**
   ```bash
   .venv/bin/alembic upgrade head
   .venv/bin/python scripts/seed_admin.py --username admin
   ```

4. **Start the server (single worker required for embedded polling + scheduler):**
   ```bash
   .venv/bin/uvicorn app.main:get_app --factory --host 127.0.0.1 --port 8000 --workers 1
   ```
   Open `http://127.0.0.1:8000` and sign in.

---

## First-Time Configuration Inside Web Dashboard

1. **Plans (`/plans`):** Set real prices for `1 Month`, `3 Months`, `6 Months`, `1 Year` (or add custom plans) and choose which appear as Telegram inline buttons.
2. **Settings (`/settings`):** Set your UPI ID / payment details, pick the **Hinglish** or **English** copyable message preset (with live preview), confirm timezone (`Asia/Kolkata`) and daily reminder time (`09:00`).
3. **Notifications (`/notifications`):** Click **Send Test Alert** to verify your Telegram connection.
4. **Import / Export (`/imports`):** Upload existing users via CSV dry-run preview before committing.

---

## Docker Production Deployment

```bash
cp .env.example .env
# Set APP_ENV=production, strong SECRET_KEY, TELEGRAM_BOT_TOKEN, ADMIN_TELEGRAM_IDS
docker compose build
docker compose up -d
# Create your web admin login once:
docker compose exec tg-remainder python scripts/seed_admin.py --username admin
```

For HTTPS with Caddy: copy `Caddyfile.example` to `Caddyfile`, update your domain, and run:
```bash
docker compose --profile https up -d
```

---

## Nightly Backups & Restore

```bash
# Manual backup (WAL-safe online snapshot + gzip + SHA-256 checksum)
./scripts/backup_db.sh ./data/tg_remainder.db ./data/backups 30

# Restore (stop container first!)
./scripts/restore_db.sh ./data/backups/tg_remainder_YYYYMMDDTHHMMSSZ.db.gz ./data/tg_remainder.db
```

Suggested host crontab (runs daily at 03:00):
```cron
0 3 * * * cd /home/tg-remainder && ./scripts/backup_db.sh >> /var/log/tg_remainder_backup.log 2>&1
```

---

## Running Tests & Lint

```bash
.venv/bin/ruff check .
.venv/bin/pytest -v
```

---

## Telegram Commands (Admin Only)

- `/start` — Quick overview & filter buttons
- `/expiring` (or `/expiring 7`) — Subscriptions expiring soon
- `/today` — Expiring today
- `/expired` — Expired active subscriptions
- `/search <query>` — Search by name, phone, `@username`, bot, or `#id`
- `/check <id>` — Open subscription card with copyable `<pre>` message & extend buttons
- `/add` — Add customer & subscription step-by-step
- `/stats` — Counts & current month revenue
- `/cancel` — Cancel active flow
