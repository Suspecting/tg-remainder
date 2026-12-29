# Implementation Plan — TG Reminder

> **संक्षिप्त सारांश (Summary):** यह `PLAN.md` प्रोजेक्ट को स्टेप-बाय-स्टेप (Phase 0 से Phase 7 तक) सुरक्षित और सटीक तरीके से बनाने का पूरा रोडमैप है। हर लॉजिक को पहले यूनिट/इंटीग्रेशन टेस्ट से वेरिफाई किया जाएगा, फिर आगे के स्टेप पर बढ़ेंगे। सिस्टम का पूरा तकनीकी डिज़ाइन [ARCHITECTURE.md](./ARCHITECTURE.md) में है।

---

## Working Rules & Engineering Discipline

1. **Workspace Boundary:** All project files, scripts, tests, and runtime data live strictly inside `/home/tg-remainder/`.
2. **Design & Verify Before Proceeding:** Before implementing any phase, verify edge cases against [ARCHITECTURE.md](./ARCHITECTURE.md). No silent assumptions on date math, payment handling, or Telegram limits.
3. **No Duplicated Business Logic:** Web routes, Telegram bot handlers, and scheduler jobs must all delegate to `src/app/services/`.
4. **Test-Gated Phases:** A phase is complete only when its automated tests pass (`pytest`), linting is clean (`ruff`), and its manual/smoke verification criteria are met.
5. **Safe Secrets & Data:** Never hardcode bot tokens, passwords, or real customer data in code or git history. Store runtime SQLite files inside `data/` (gitignored).
6. **Incremental & Reversible:** Schema changes happen solely through Alembic migrations. Financial records (`payments`) are never hard-deleted — only reversed with audit logs.

---

## Phase Overview

| Phase | Goal | Key Deliverable | Primary Verification Gate |
|---|---|---|---|
| **Phase 0** | Project bootstrap & tooling | `pyproject.toml`, `.env.example`, `.gitignore`, skeleton | Clean venv install + `ruff` + `pytest` runs |
| **Phase 1** | DB models, migrations & pure domain math | `models.py`, Alembic initial migration, `dates.py`, `money.py`, `phone.py` | 100% unit pass on month-end, leap year, money, phone |
| **Phase 2** | Shared service layer & optimistic locking | All `src/app/services/*` modules + seed script | Service tests cover double-tap, expired base choice, undo |
| **Phase 3** | Reminder template engine & scheduler | `template_service.py`, `notification_service.py`, `scheduler/jobs.py` | FakeClock tests prove zero duplicates, catch-up & retry |
| **Phase 4** | Telegram admin bot | Commands, inline buttons, `<=64B` callbacks, ConversationHandlers | Allowlist + callback byte-length + handler flow tests |
| **Phase 5** | Web dashboard (HTMX + Tailwind) | Full authenticated CRUD, live preview, ledger, settings, CSV import/export | Auth/CSRF + route integration tests + visual check |
| **Phase 6** | Security hardening, Docker & backups | `Dockerfile`, `docker-compose.yml`, backup/restore scripts, CSP/headers | Clean container build + backup/restore drill |
| **Phase 7** | End-to-end verification & launch checklist | Verified live smoke test (Web + Telegram + Scheduler together) | All checklist items green |

---

## Phase 0 — Workspace Bootstrap & Configuration

### Tasks
- [ ] Create directory layout matching [ARCHITECTURE.md Section 4](./ARCHITECTURE.md#4-directory-layout).
- [ ] Create `pyproject.toml` with pinned compatible versions:
  - Runtime: `fastapi`, `uvicorn[standard]`, `sqlalchemy[asyncio]`, `aiosqlite`, `alembic`, `pydantic`, `pydantic-settings`, `python-telegram-bot>=21`, `apscheduler>=3.10,<4`, `python-dateutil`, `jinja2`, `python-multipart`, `argon2-cffi`, `tzdata`.
  - Optional Postgres driver group: `asyncpg`.
  - Dev/Test: `pytest`, `pytest-asyncio`, `httpx`, `ruff`.
- [ ] Create `.gitignore` (`data/`, `.env`, `.venv/`, `__pycache__/`, `*.db*`, `*.pyc`, `.pytest_cache/`).
- [ ] Create `.env.example` documenting every variable from [ARCHITECTURE.md Section 11](./ARCHITECTURE.md#11-configuration-reference-env).
- [ ] Implement `src/app/config.py` (`pydantic-settings`) with fail-fast validation:
  - Reject empty/short `SECRET_KEY` (`len >= 32` in production).
  - Validate `ADMIN_TELEGRAM_IDS` parses to non-empty set of positive integers.
  - Validate `TELEGRAM_WEBHOOK_URL` and `TELEGRAM_WEBHOOK_SECRET` are required when `TELEGRAM_MODE=webhook`.
- [ ] Implement `src/app/clock.py` (`Clock` protocol, `SystemClock`, and `FakeClock` in `tests/conftest.py`).
- [ ] Create `GET /healthz` skeleton in `src/app/api/health.py` and `src/app/main.py`.

### Verification Gate
- Virtual environment installs cleanly.
- `ruff check .` passes.
- `pytest` runs cleanly and verifies config validation error paths (missing token, bad `TELEGRAM_MODE=webhook` without secret, invalid `ADMIN_TELEGRAM_IDS`).

---

## Phase 1 — Database Schema, Migrations & Pure Domain Logic

### Tasks
- [ ] Implement `src/app/domain/enums.py` (`SubscriptionStatus`, `DerivedState`, `PaymentStatus`, `PaymentSource`, `ExtendBaseMode`, `ReminderType`, `NotificationStatus`, `ActorType`).
- [ ] Implement `src/app/domain/dates.py`:
  - `add_subscription_duration(base_date, months, days, preserve_anchor_day, anchor_day)` using `relativedelta`.
  - `compute_days_left(expiry_date, today)` and `derive_display_state(status, expiry_date, today)`.
  - Edge cases covered: `Jan 31 + 1m → Feb 28 / Feb 29`, `Dec 15 + 3m → Mar 15`, `Feb 29 2028 + 12m → Feb 28 2029`.
- [ ] Implement `src/app/domain/money.py`:
  - Parse user input strings (`"499"`, `"499.50"`, `"₹1,299"`) strictly into integer `amount_minor` (`49900`, `49950`, `129900`).
  - Format minor units cleanly for INR (`₹499`, `₹1,299.50`) and other currencies.
  - Reject negative values, NaN, inf, or >2 decimal places.
- [ ] Implement `src/app/domain/phone.py`:
  - Clean `telegram_username` (strip leading `@`, validate Telegram username regex `^[A-Za-z0-9_]{5,32}$`).
  - Normalize phone/WhatsApp numbers to E.164 digits (default country code `+91` when 10-digit Indian mobile entered, preserving explicit `+` country codes).
- [ ] Implement `src/app/db/base.py`, `src/app/db/session.py` (with SQLite `WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `synchronous=NORMAL` pragmas), and `src/app/db/models.py` matching [ARCHITECTURE.md Section 5](./ARCHITECTURE.md#5-database-schema-erd--details).
  - Include partial unique index on `notification_logs(subscription_id, target_expiry_date, reminder_type, recipient_chat_id) WHERE reminder_type != 'manual'`.
  - Check constraints on `plans`, `subscriptions`, `payments`.
- [ ] Initialize Alembic (`alembic.ini`, `alembic/env.py` async support) with `render_as_batch=True` for SQLite compatibility, and generate initial migration.
- [ ] Create `scripts/seed_admin.py` (idempotent: seeds default `1m`, `3m`, `6m`, `12m` plans, default `app_settings` including editable reminder template, and creates/updates admin user with Argon2id hash).

### Verification Gate
- Migration applies cleanly on a fresh SQLite DB, downgrades cleanly, and re-applies cleanly.
- `PRAGMA foreign_keys` and `PRAGMA journal_mode` confirmed active.
- Unit tests pass 100% for `dates.py`, `money.py`, `phone.py`, and DB constraint tests confirm duplicate automated notification rows and invalid amounts are rejected by SQLite itself.

---

## Phase 2 — Shared Business Service Layer

### Tasks
- [ ] `audit_service.py`: Append-only structured audit writer (`metadata_json`).
- [ ] `auth_service.py`: Argon2id hash/verify, opaque session create/lookup/revoke, expired-session cleanup, login failure rate-limit/backoff helper.
- [ ] `settings_service.py`: Typed getters/setters over `app_settings` with safe defaults + cache refresh on update.
- [ ] `plan_service.py`: CRUD plans, soft-disable (`is_active=False`), never break historical subscriptions/payments when a plan is edited or disabled.
- [ ] `customer_service.py`: CRUD + archive customer, normalized contact persistence, search across name/phone/username/email/service_name.
- [ ] `subscription_service.py`:
  - `create_subscription()` (computes initial `expiry_date` from `start_date` + plan or explicit override, stores `billing_anchor_day`, logs audit event).
  - `preview_extension()` (returns exact `base_date`, `new_expiry_date`, `requires_base_choice`, `applied_amount_minor`).
  - `extend_subscription()` (atomic optimistic lock `WHERE id = :id AND version = :expected_version`, idempotency key check, smart base date enforcement, clears `snoozed_until`, records `payments` + `audit_logs`).
  - `snooze_subscription()`, `pause_subscription()`, `resume_subscription()`, `cancel_subscription()`, `update_subscription()`.
- [ ] `payment_service.py`:
  - Paginated ledger queries + revenue aggregation by month/plan/source (excluding `reversed` payments!).
  - `reverse_payment()` (checks payment is `completed` and matches latest `expiry_date`, atomically restores `previous_expiry_date`, increments `version`, marks `reversed`, logs audit).
- [ ] `dashboard_service.py`: KPI summary counters + urgent list + recent activity.
- [ ] `export_service.py`:
  - Formula-injection-safe CSV export for Customers, Subscriptions, and Payments.
  - CSV import parser returning **dry-run preview** (valid rows vs row-level validation errors) and transactional commit on confirm.

### Verification Gate
- Service tests (using `FakeClock` + isolated SQLite DB) pass for:
  - Active renewal (`Dec 29`, expiry `Jan 1`, `+1m` → `Feb 1`, not `Jan 29`).
  - Month-end renewal (`Jan 31 + 1m → Feb 28`, leap year `2028-01-31 + 1m → 2028-02-29`, optional anchor preservation).
  - Expired renewal (`base_mode='today'` vs `base_mode='old_expiry'`).
  - Concurrent/double-tap extension with same `expected_version` or `idempotency_key` (only 1 payment created!).
  - Undo/reverse restores exact `previous_expiry_date`; reversing an older non-latest payment is safely blocked.
  - Reversed payments excluded from monthly revenue totals.
  - CSV export neutralizes `=1+1` cells; CSV import catches bad dates/amounts without partial DB corruption.

---

## Phase 3 — Reminder Template Engine & Scheduler

### Tasks
- [ ] `template_service.py`:
  - Allowed placeholder registry matching [ARCHITECTURE.md Section 7](./ARCHITECTURE.md#supported-template-placeholders-validated-at-save-time).
  - `validate_template()` rejects unknown placeholders or unbalanced braces on save.
  - `render_copyable_message()` formats clean plain-text renewal message with exact `days_left` wording (`"1 day"` vs `"3 days"`, `"today"` when 0, `"overdue by X days"` when negative).
  - `build_whatsapp_url()` and `build_telegram_url()` helpers (safe URL encoding & length guard).
  - Default ready-to-use templates (English + Hinglish preset options admin can choose in Settings).
- [ ] `notification_service.py`:
  - Define `TelegramSender` protocol (clean DI so tests run without hitting real Telegram servers!).
  - `run_reminder_sweep()`:
    - Computes `today_ist` via injected `Clock`.
    - Finds active, non-paused, non-cancelled, non-suppressed, non-snoozed subscriptions matching enabled stages (`pre_3d`: `1 <= days_left <= 3`, optional `pre_1d`, `due_0d`, `overdue_1d`).
    - Claims row atomically (`status='pending'`) respecting partial unique index per recipient.
    - Handles burst protection (`digest_threshold` summary header + ~80ms throttle).
    - Sends message; updates `status='sent'`, `telegram_message_id`, `sent_at` on success.
    - On `RetryAfter` (429) or network error: updates `status='failed'`, increments `attempts`, schedules `next_retry_at` with backoff (`5m, 15m, 45m, 2h, 6h`, max 5 attempts).
  - `retry_failed_notifications()`: picks eligible `failed` rows and retries cleanly.
  - `send_manual_reminder()`: inserts `reminder_type='manual'` (exempt from unique constraint) and sends immediately.
- [ ] `scheduler/jobs.py`:
  - Register `AsyncIOScheduler` with `app_settings` timezone (`Asia/Kolkata`).
  - Jobs:
    1. Daily main sweep (`REMINDER_HOUR:REMINDER_MINUTE`).
    2. Startup catch-up sweep (15 seconds post-boot).
    3. Hourly catch-up sweep (catches newly added urgent subs or recovered downtime).
    4. Retry sweep every 10 minutes for transient failures.
    5. Daily expired-session cleanup (`admin_sessions`).
  - Dynamic reschedule hook when admin changes reminder time or timezone in Web Settings.

### Verification Gate
- Unit/service tests with `FakeClock` + `FakeTelegramSender`:
  - Day `-4` → no alert.
  - Day `-3` → sends 1 alert with `"3 days"`.
  - Restart/re-run sweep same day → **0 duplicate alerts**.
  - Outage simulation (skip day `-3`, run on day `-2`) → sends 1 catch-up alert accurately reading `"2 days"`, NOT `"3 days"`.
  - Renew subscription (`expiry` moves +1 month) → new cycle triggers fresh alert 3 days before new expiry.
  - Snoozed subscription skipped until `snoozed_until <= today`.
  - Paused/cancelled/suppressed subscriptions skipped.
  - Transient send failure transitions `failed → retry → sent` without duplicate rows.
  - Customer name containing `<script>&"` renders safely inside HTML `<pre>` without parse errors.

---

## Phase 4 — Telegram Admin Bot Implementation

### Tasks
- [ ] `bot/callbacks.py`: Encode/decode functions enforcing strict ASCII + `<= 64` UTF-8 bytes for every pattern in [ARCHITECTURE.md Section 8.2](./ARCHITECTURE.md#82-inline-callback-protocol-strictly--64-bytes-utf-8).
- [ ] `bot/auth.py`: Allowlist guard checking `ADMIN_TELEGRAM_IDS`; unauthorized messages/callbacks dropped silently + logged to `audit_logs`.
- [ ] `bot/formatters.py`:
  - Build admin card HTML (header + `<pre>` copyable customer message) with strict `html.escape()` and Telegram 4096-char safety truncation if notes are huge.
  - Build dynamic inline keyboards from active `plans` where `show_in_tg_buttons=True`.
  - Include `💬 Telegram` / `📱 WhatsApp` URL buttons only when valid sanitized contact exists.
- [ ] `bot/handlers/commands.py`: `/start`, `/help`, `/stats`, `/expiring`, `/expired`, `/today`, `/search`, `/check`, `/cancel`.
- [ ] `bot/handlers/actions.py`:
  - Standard extend (`ex:`): edits card into confirmation summary + `Undo` button + updated expiry date.
  - Expired extend (`eb:`): presents `[From Today]` vs `[From Old Expiry]` preview buttons before committing.
  - Undo (`un:` → `uc:`): confirms then reverses payment and restores card.
  - Snooze (`sn:`), Pause (`pa:` → `pc:`), Resume (`rs:`), Resend copyable message (`cp:`), View card (`vw:`), Pagination (`ls:`).
  - Stale `version` click → friendly toast + auto-refresh card (zero double-extension).
- [ ] `bot/handlers/add_flow.py`: Clean `/add` ConversationHandler (Name → Service/Bot → Contact → Plan → Start Date/Amount → Confirm) with `/cancel` escape at every step.
- [ ] `bot/handlers/custom_ext.py`: Custom extend ConversationHandler (months/days → amount → optional payment note → confirm).
- [ ] `bot/app.py`: Lifecycle supporting `TELEGRAM_MODE=polling` and `TELEGRAM_MODE=webhook` (with secret token validation route `/telegram/webhook/{secret}` in FastAPI).
- [ ] Wire `main.py` lifespan to boot DB check → settings → bot → scheduler cleanly and shut them all down gracefully on `SIGTERM`.

### Verification Gate
- Callback encoder/decoder round-trip + max-ID byte-length tests (`<= 64` bytes asserted for 10-digit IDs).
- Unauthorized user test: `/stats`, `/expiring`, and forged `ex:1:1:1:c` callback produce zero data leak and zero DB mutation.
- Simulated double-tap test: two identical callback queries extend the DB only once.
- Expired-user button test: clicking Extend shows base-date choice instead of blindly mutating.
- Full Telegram formatter test: `<pre>` copy block contains zero admin metadata and escapes HTML special chars.

---

## Phase 5 — Web Dashboard (FastAPI + Jinja2 + HTMX + Tailwind)

### Design & UX Standards
- Clean, calm, high-contrast admin UI (light/dark readable, responsive on both desktop and mobile browser!).
- Color-coded status badges: Active (emerald), Expiring ≤3d (amber), Due Today (orange), Expired (rose), Paused (slate), Cancelled (zinc).
- Zero fragile external CDN reliance: vendor HTMX & Alpine.js locally and compile Tailwind CSS to `src/app/web/static/css/app.css`.
- Every form/button gives clear feedback (toast banner, disabled submit during HTMX request, inline validation errors).

### Tasks
- [ ] `web/deps.py`: `get_current_admin`, CSRF double-submit token generation & verification, security headers middleware (`CSP`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`).
- [ ] Auth views (`/login`, `/logout`) with brute-force backoff and redirect handling.
- [ ] Base layout (`base.html`): sidebar navigation, mobile drawer, top bar showing current IST date + Bot/Scheduler health pill + flash toasts.
- [ ] `/` Dashboard: KPI cards, Urgent Renewals list (≤3d + due today + overdue) with 1-click Extend / Copy / Send TG Card, Recent Payments, optional lightweight monthly revenue bar chart (pure CSS/SVG — zero heavy chart dependency!).
- [ ] `/customers` & `/customers/{id}`: full CRUD, archive/restore, contact validation, multi-subscription overview.
- [ ] `/subscriptions` & `/subscriptions/{id}`: HTMX live search + state filter tabs, Add/Edit Subscription form, **Extend Modal with live HTMX `new_expiry_date` preview** and base-date radio toggle if expired, 1-click Copy Reminder Message button (Clipboard API), Send Telegram Alert Now, Snooze/Pause/Resume/Cancel, Payment history with audited Undo, Notification log.
- [ ] `/plans`: dynamic plan CRUD, toggle Telegram quick-button visibility, reorder.
- [ ] `/payments`: ledger with date/source filters, monthly summary total, CSV export, Undo button.
- [ ] `/notifications`: alert history table, error details, Retry button, **"Send Test Alert to Telegram"** button.
- [ ] `/settings`: timezone, reminder time (`HH:MM`) with live scheduler reload, stage toggles (`3d`, `1d`, `0d`, `overdue`), UPI/payment info, digest threshold, `preserve_billing_day`, template editor with Hinglish/English presets + **live preview panel**.
- [ ] `/imports`: CSV template download, upload → dry-run preview table showing valid vs errored rows → Confirm Import button.
- [ ] `/audit`: paginated filterable audit log table.

### Verification Gate
- `pytest` web route tests verify:
  - All private routes redirect/401 when logged out.
  - State-changing `POST` without valid CSRF token returns `403`.
  - Stored XSS payload (`<script>alert(1)</script>`) in customer name/notes is HTML-escaped everywhere.
  - Full web lifecycle: login → create plan price → create customer → create sub → preview extend → extend → verify payment → undo payment → export CSV → logout.
- Visual/responsive inspection of desktop and mobile layouts before sign-off.

---

## Phase 6 — Packaging, Backups & Production Hardening

### Tasks
- [ ] Multi-stage `Dockerfile` (non-root user, slim Python 3.12 image, pinned dependencies, `/healthz` `HEALTHCHECK`).
- [ ] `docker-compose.yml` with persistent `./data:/app/data` volume, `restart: unless-stopped`, single Uvicorn worker (`--workers 1`), optional `caddy` profile for automatic HTTPS.
- [ ] `scripts/backup_db.sh`: safe WAL-aware online backup (via Python `sqlite3.Connection.backup()` so it works even on slim images without the `sqlite3` CLI, or `sqlite3 .backup` when present), gzip compression, SHA-256 checksum, retention pruning (`30` days default).
- [ ] `scripts/restore_db.sh`: safe stop-verify-swap restore helper with rollback copy.
- [ ] Run security checklist:
  - Verify `.env` and `data/` excluded from Docker build context (`.dockerignore`) and git (`.gitignore`).
  - Confirm `APP_ENV=production` enables `Secure` session cookies and hides debug tracebacks.
  - Test webhook secret header rejection (`403` on wrong/missing `X-Telegram-Bot-Api-Secret-Token`).
  - Verify structured logs never print `TELEGRAM_BOT_TOKEN`, `SECRET_KEY`, passwords, or session tokens.

### Verification Gate
- `docker compose build` succeeds cleanly.
- Container boots with `--workers 1`, runs Alembic migrations, passes `/healthz` and `/readyz`.
- Full backup + restore drill on populated test DB recovers exact row counts and payment history.

---

## Phase 7 — End-to-End Dry Run & Go-Live Checklist

- [ ] Configure real `.env` (token from `@BotFather`, admin Telegram ID, strong `SECRET_KEY`, admin password via `scripts/seed_admin.py`).
- [ ] Set real plan prices (1m / 3m / 6m / 1y) and UPI/payment info in Web Settings.
- [ ] Customize and preview the copyable reminder template (test English or Hinglish wording).
- [ ] Click **"Send Test Alert to Telegram"** from Web Settings and confirm receipt.
- [ ] Run real end-to-end smoke scenario with a dummy customer expiring in 3 days:
  - [ ] Confirm automated reminder arrives on Telegram with clean `<pre>` one-tap copy block.
  - [ ] Confirm copy-paste works cleanly on mobile/desktop Telegram.
  - [ ] Confirm WhatsApp/Telegram contact buttons open cleanly (if data provided).
  - [ ] Tap `[+1 Month]` button twice quickly → confirm **only 1** extension happens, DB + Web Dashboard update instantly, and payment appears in `/payments`.
  - [ ] Test `[Undo]` → confirm expiry reverts accurately and payment marks `reversed`.
  - [ ] Test already-expired dummy customer → confirm Telegram prompts `[From Today]` vs `[From Old Expiry]`.
  - [ ] Restart container → confirm **no duplicate** 3-day notification is sent.
- [ ] Delete/archive dummy test customer before importing real customers via CSV dry-run.
- [ ] Enable nightly `scripts/backup_db.sh` cron on host server.

---

## Open Decisions to Confirm Before Phase 0

The plan uses sensible defaults so development can start immediately; confirm or adjust any of these:

1. **Hosting Target:** Local PC / VPS with Docker (`polling` or Caddy `webhook`) / Railway / Render? *(Default: Docker on VPS with polling initially, easy switch to webhook once domain is ready.)*
2. **Database:** Start with **SQLite (WAL)** and keep PostgreSQL-ready ORM? *(Default: Yes.)*
3. **Default Copyable Message Language:** Hinglish, English, or Hindi (Devanagari)? *(Default: clean Hinglish + English presets editable in Settings.)*
4. **Additional Reminder Stages:** Only **3 days before** ON by default, with `1 day before`, `due today`, and `overdue` toggleable in Settings? *(Default: Yes.)*
5. **Currency & Payment Info:** INR (`₹`) + UPI ID in reminder template? *(Default: Yes, editable in Settings.)*
6. **Admin Accounts:** Single admin login initially (with multi-admin Telegram ID list supported in `.env`)? *(Default: Yes.)*
