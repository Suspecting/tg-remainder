# System Architecture — TG Reminder (Subscription & Bot Renewal Manager)

> **संक्षिप्त सारांश (Summary):** यह सिस्टम एक ही Python/FastAPI एप्लिकेशन के अंदर **Web Dashboard**, **Telegram Admin Bot**, **Automated Reminder Scheduler**, और **Database** को जोड़ता है। डेटाबेस सिंगल सोर्स ऑफ ट्रुथ (Single Source of Truth) है — मतलब Telegram में `+1 Month` बटन दबाते ही वेब डैशबोर्ड तुरंत अपडेट होगा, और वेब में यूज़र जोड़ते ही Telegram रिमाइंडर उसे ऑटोमैटिकली ट्रैक करेगा।

---

## 1. Architectural Principles

1. **Single Source of Truth:** All state lives in one relational database (SQLite by default, PostgreSQL-ready via SQLAlchemy 2.0 async ORM + Alembic migrations).
2. **Shared Domain Service Layer:** FastAPI web routes, Telegram bot handlers, and the APScheduler job runner contain **zero duplicated business logic** — all three call `src/app/services/`.
3. **Pure Calendar Date Math:** Subscriptions are tracked as local calendar `DATE` values in the configured timezone (`Asia/Kolkata` default), computed with `dateutil.relativedelta` (never `timedelta(days=30)`).
4. **Derived Expiration Status:** Only administrative lifecycle states (`active`, `paused`, `cancelled`) are stored. `expiring_soon`, `due_today`, and `expired` are **computed dynamically** from `expiry_date - today_ist`, so statuses never go stale.
5. **Idempotent & Auditable Mutations:** Every renewal uses optimistic locking (`version`), an idempotency key, and an immutable `payments` ledger entry (reversals mark `status = 'reversed'` rather than deleting rows).
6. **At-Most-Once Reminder Per Cycle (with Retry on Failure):** Automated reminders are gated by a database claim row with a partial unique index on `(subscription_id, target_expiry_date, reminder_type, recipient_chat_id)`. Restarts never duplicate alerts, and outages trigger safe catch-up + retry.
7. **Integer Minor Units for Money:** Amounts are stored in minor units (`amount_minor`, e.g., `49900` = ₹499.00) to avoid floating-point rounding bugs.
8. **Fail-Closed Security:** Web routes require authenticated server-side sessions (+ CSRF protection). Telegram handlers strictly allowlist `ADMIN_TELEGRAM_IDS` on every command and callback button.

---

## 2. Technology Stack

| Layer | Technology | Rationale |
|---|---|---|
| **Language / Runtime** | Python 3.12+ | Mature Telegram + scheduling ecosystem, strict typing, low memory footprint |
| **Package Management** | `pyproject.toml` (`uv` recommended, `pip` compatible) | Reproducible locked installs |
| **Web Server / API** | FastAPI + Uvicorn (ASGI) | Async-native, automatic Pydantic validation, clean routing |
| **Web UI** | Jinja2 + HTMX + Alpine.js + Tailwind CSS (compiled local CSS) | Modern reactive dashboard without a separate Node runtime/build server |
| **Telegram Bot** | `python-telegram-bot` v21+ (async `Application`) | Battle-tested inline keyboards, callbacks, conversation flows; supports both polling and webhook |
| **Scheduler** | `APScheduler` 3.10+ (`AsyncIOScheduler`) | Timezone-aware IST cron + startup catch-up + periodic sweep in-process |
| **ORM & Migrations** | SQLAlchemy 2.0 (async) + Alembic | Clean SQLite-to-PostgreSQL portability |
| **Database** | SQLite 3 (WAL mode + FK + busy timeout) / PostgreSQL 16 (optional) | Zero-ops single-file backups initially; seamless scale-up option |
| **Date Math** | `python-dateutil` (`relativedelta`) + `zoneinfo` | Accurate calendar month and leap-year handling |
| **Auth / Crypto** | `argon2-cffi` (Argon2id) + `secrets` opaque session tokens | Strong password hashing, immediate server-side session revocation |
| **Config** | `pydantic-settings` | Typed `.env` loading with fail-fast startup validation |
| **Testing** | `pytest`, `pytest-asyncio`, `httpx`, injectable `Clock` | Deterministic time-travel testing without flaky wall-clock waits |
| **Packaging** | Docker + Docker Compose (+ optional Caddy reverse proxy) | Reproducible single-container 24×7 deployment |

---

## 3. High-Level Component Architecture

```mermaid
flowchart TB
    AdminWeb["Admin Browser (Web Dashboard)"]
    AdminTG["Admin Telegram App (Bot Commands & Buttons)"]
    Customer["End Customer (Manual Forward / WhatsApp / TG Link)"]

    subgraph App["TG Reminder Single Process (FastAPI Lifespan)"]
        subgraph Presentation["Presentation Layer"]
            WebRoutes["FastAPI Web Routes (Jinja2 + HTMX + CSRF)"]
            ApiRoutes["JSON API Routes (Optional / AJAX)"]
            BotHandlers["Telegram Bot Handlers (Allowlist Guard)"]
            Scheduler["APScheduler (IST Daily + Catch-up + Retry)"]
        end

        subgraph Services["Shared Domain Service Layer"]
            CustomerSvc["customer_service"]
            PlanSvc["plan_service"]
            SubSvc["subscription_service"]
            PaySvc["payment_service"]
            NotifSvc["notification_service"]
            TplSvc["template_service"]
            SettingsSvc["settings_service"]
            ExportSvc["export_service"]
            AuthSvc["auth_service"]
            AuditSvc["audit_service"]
        end

        Clock["Clock Abstraction (IST Date / UTC Now)"]
        Repo["SQLAlchemy 2.0 Async Repositories"]
    end

    DB[("SQLite (WAL) / PostgreSQL")]
    TGAPI["Telegram Bot API (Polling or Webhook)"]

    AdminWeb -->|"HTTPS / Session Cookie"| WebRoutes
    AdminWeb -->|"HTMX / JSON"| ApiRoutes
    AdminTG <--> TGAPI
    TGAPI <-->|"getUpdates or /telegram/webhook"| BotHandlers
    AdminTG -.->|"One-tap copy or wa.me / t.me link"| Customer

    WebRoutes --> AuthSvc
    WebRoutes --> CustomerSvc
    WebRoutes --> PlanSvc
    WebRoutes --> SubSvc
    WebRoutes --> PaySvc
    WebRoutes --> NotifSvc
    WebRoutes --> SettingsSvc
    WebRoutes --> ExportSvc
    ApiRoutes --> SubSvc
    BotHandlers --> SubSvc
    BotHandlers --> CustomerSvc
    BotHandlers --> NotifSvc
    BotHandlers --> PlanSvc
    Scheduler --> NotifSvc

    Services --> Clock
    Services --> AuditSvc
    Services --> Repo
    NotifSvc --> TplSvc
    NotifSvc -->|"Send / Edit Message"| TGAPI
    Repo --> DB
```

### Runtime Process Model

- **Default Mode (Single Container — Recommended):** Uvicorn runs with `--workers 1`. FastAPI's `lifespan` context starts and cleanly shuts down:
  1. Database engine + PRAGMA setup (and migration check).
  2. Settings cache load.
  3. Telegram bot `Application` (`polling` for local/VPS without domain, or `webhook` registered at `/telegram/webhook/{secret}`).
  4. `APScheduler` (`AsyncIOScheduler`).
  - **Why `--workers 1` is mandatory in embedded mode:** Multiple workers would launch duplicate Telegram polling loops (causing Telegram `Conflict` errors) and duplicate scheduler sweeps.
- **Scale-Out Mode (Optional Future Upgrade):** Split into `web` (N workers, `TELEGRAM_MODE=webhook`, `SCHEDULER_ENABLED=false`) and `worker` (1 replica, `SCHEDULER_ENABLED=true`) sharing PostgreSQL.

---

## 4. Directory Layout

```text
/home/tg-remainder/
├── PLAN.md
├── ARCHITECTURE.md
├── pyproject.toml
├── alembic.ini
├── .env.example
├── .gitignore
├── Dockerfile
├── docker-compose.yml
├── scripts/
│   ├── backup_db.sh              # Safe SQLite online backup (WAL-compatible) + retention prune
│   ├── restore_db.sh             # Verified restore procedure
│   └── seed_admin.py             # CLI helper to create/reset admin password safely
├── alembic/
│   ├── env.py
│   └── versions/                 # Auto-generated schema migrations
├── src/
│   └── app/
│       ├── __init__.py
│       ├── main.py               # FastAPI app factory, lifespan, middleware, error handlers
│       ├── config.py             # pydantic-settings typed configuration
│       ├── clock.py              # Clock protocol (SystemClock + FakeClock for tests)
│       ├── db/
│       │   ├── session.py        # Async engine, sessionmaker, SQLite WAL/FK pragmas
│       │   ├── base.py           # DeclarativeBase + shared timestamp mixins
│       │   └── models.py         # All ORM models and constraints
│       ├── domain/
│       │   ├── enums.py          # SubscriptionStatus, PaymentStatus, ReminderType, etc.
│       │   ├── dates.py          # relativedelta month math, days_left, derived state badge
│       │   ├── money.py          # Minor-unit parse/format helpers (₹499.00 <-> 49900)
│       │   └── phone.py          # Phone/WhatsApp E.164 normalization & TG username cleaner
│       ├── services/
│       │   ├── auth_service.py
│       │   ├── audit_service.py
│       │   ├── customer_service.py
│       │   ├── plan_service.py
│       │   ├── subscription_service.py
│       │   ├── payment_service.py
│       │   ├── template_service.py
│       │   ├── notification_service.py
│       │   ├── settings_service.py
│       │   ├── dashboard_service.py
│       │   └── export_service.py
│       ├── bot/
│       │   ├── app.py            # Build PTB Application, polling/webhook lifecycle
│       │   ├── auth.py           # ADMIN_TELEGRAM_IDS allowlist guard
│       │   ├── callbacks.py      # Strictly <=64-byte callback encode/decode & validation
│       │   ├── formatters.py     # HTML-escaped cards + <pre> copyable blocks + keyboards
│       │   └── handlers/
│       │       ├── commands.py   # /start /help /stats /expiring /expired /search /check /today
│       │       ├── actions.py    # Extend, expired-base-choice, undo, snooze, pause, resend
│       │       ├── add_flow.py   # /add multi-step ConversationHandler
│       │       └── custom_ext.py # Custom duration/amount ConversationHandler
│       ├── scheduler/
│       │   └── jobs.py           # Daily reminder job, hourly catch-up/retry, session cleanup
│       ├── web/
│       │   ├── deps.py           # DB session, current_admin, CSRF check, flash messages
│       │   ├── routes/
│       │   │   ├── auth.py
│       │   │   ├── dashboard.py
│       │   │   ├── customers.py
│       │   │   ├── subscriptions.py
│       │   │   ├── plans.py
│       │   │   ├── payments.py
│       │   │   ├── notifications.py
│       │   │   ├── settings.py
│       │   │   ├── imports.py
│       │   │   └── audit.py
│       │   ├── templates/        # Jinja2 layouts, pages, HTMX partials
│       │   └── static/
│       │       ├── css/app.css   # Compiled Tailwind CSS (no runtime CDN dependency)
│       │       └── js/           # HTMX + Alpine.js (vendored locally)
│       └── api/
│           └── health.py         # /healthz, /readyz (+ /telegram/webhook/{secret})
├── data/                         # Runtime SQLite DB & backups (gitignored)
└── tests/
    ├── conftest.py               # In-memory/temp SQLite, FakeClock, FakeTelegramSender
    ├── unit/
    │   ├── test_dates.py
    │   ├── test_money.py
    │   ├── test_phone.py
    │   ├── test_callbacks.py
    │   └── test_templates.py
    ├── services/
    │   ├── test_subscriptions.py
    │   ├── test_payments.py
    │   ├── test_notifications.py
    │   └── test_export_import.py
    ├── bot/
    │   ├── test_auth_guard.py
    │   └── test_handlers.py
    └── web/
        ├── test_auth_csrf.py
        └── test_routes.py
```

---

## 5. Database Schema (ERD & Details)

```mermaid
erDiagram
    ADMIN_USERS ||--o{ ADMIN_SESSIONS : has
    CUSTOMERS ||--o{ SUBSCRIPTIONS : owns
    PLANS ||--o{ SUBSCRIPTIONS : template_for
    SUBSCRIPTIONS ||--o{ PAYMENTS : records
    CUSTOMERS ||--o{ PAYMENTS : pays
    PLANS ||--o{ PAYMENTS : billed_as
    SUBSCRIPTIONS ||--o{ NOTIFICATION_LOGS : triggers

    ADMIN_USERS {
        int id PK
        str username UK
        str password_hash
        str display_name
        bool is_active
        datetime last_login_at
        datetime created_at
    }

    ADMIN_SESSIONS {
        int id PK
        str token_hash UK
        int admin_user_id FK
        datetime expires_at
        datetime last_seen_at
        str ip_address
        str user_agent
        datetime created_at
    }

    PLANS {
        int id PK
        str code UK
        str name
        int duration_months
        int duration_days
        int default_amount_minor
        str currency
        bool is_active
        bool show_in_tg_buttons
        int sort_order
        datetime created_at
        datetime updated_at
    }

    CUSTOMERS {
        int id PK
        str full_name
        str phone
        str whatsapp_number
        str telegram_username
        bigint telegram_user_id
        str email
        text notes
        bool is_archived
        datetime created_at
        datetime updated_at
    }

    SUBSCRIPTIONS {
        int id PK
        int customer_id FK
        int plan_id FK
        str service_name
        str status
        date start_date
        date expiry_date
        int amount_minor
        str currency
        int billing_anchor_day
        int version
        date snoozed_until
        bool suppress_reminders
        text notes
        datetime created_at
        datetime updated_at
    }

    PAYMENTS {
        int id PK
        int subscription_id FK
        int customer_id FK
        int plan_id FK
        int amount_minor
        str currency
        str payment_method
        str reference_note
        str source
        date previous_expiry_date
        date new_expiry_date
        int extension_months
        int extension_days
        str extend_base_mode
        str status
        str idempotency_key UK
        str recorded_by_admin
        datetime paid_at
        datetime reversed_at
        str reversed_by
        str reversal_reason
        datetime created_at
    }

    NOTIFICATION_LOGS {
        int id PK
        int subscription_id FK
        date target_expiry_date
        str reminder_type
        str channel
        bigint recipient_chat_id
        bigint telegram_message_id
        str status
        int attempts
        datetime next_retry_at
        text last_error
        text rendered_message
        datetime sent_at
        datetime created_at
    }

    AUDIT_LOGS {
        int id PK
        str actor_type
        str actor_id
        str action
        str entity_type
        int entity_id
        text metadata_json
        datetime created_at
    }

    APP_SETTINGS {
        str key PK
        text value
        str value_type
        datetime updated_at
    }
```

### Critical Constraints & Indexes

| Table | Constraint / Index | Purpose |
|---|---|---|
| `notification_logs` | Partial UNIQUE `(subscription_id, target_expiry_date, reminder_type, recipient_chat_id) WHERE reminder_type != 'manual'` | Prevents duplicate automated alerts per recipient across restarts while permitting unlimited manual resends |
| `notification_logs` | INDEX `(status, next_retry_at)` | Fast retry polling for transient Telegram failures |
| `subscriptions` | INDEX `(status, expiry_date)` | Instant `/expiring`, `/expired`, and daily reminder sweep queries |
| `subscriptions` | INDEX `(customer_id)` | Fast multi-subscription lookup per customer |
| `subscriptions` | CHECK `version >= 1`, `amount_minor >= 0`, `expiry_date >= start_date` | Data integrity guardrails |
| `payments` | UNIQUE `(idempotency_key)` (nullable) | Mathematically prevents duplicate extension from retried requests or double taps |
| `payments` | INDEX `(paid_at)`, `(subscription_id, created_at)` | Revenue reports and subscription payment history |
| `customers` | INDEX `(full_name)`, `(phone)`, `(telegram_username)` | Fast search across web and Telegram `/search` |
| `admin_sessions` | UNIQUE `(token_hash)` | Only SHA-256 hash of session token stored; DB leak cannot hijack live sessions |
| `plans` | CHECK `duration_months > 0 OR duration_days > 0` | Supports monthly/yearly plans and optional day-based trials |

### SQLite Connection Pragmas

Set automatically via SQLAlchemy `connect` event when `DATABASE_URL` starts with `sqlite`:
- `PRAGMA journal_mode = WAL;` (concurrent reads while writing)
- `PRAGMA foreign_keys = ON;` (strict referential integrity)
- `PRAGMA busy_timeout = 5000;` (avoids transient lock errors under brief write contention)
- `PRAGMA synchronous = NORMAL;` (safe + fast with WAL)

### Seed Data (Default Plans)

| `code` | `name` | `duration_months` | `show_in_tg_buttons` | `sort_order` | Note |
|---|---|---:|---:|---:|---|
| `1m` | 1 Month | 1 | `true` | 10 | Price editable from Web Dashboard |
| `3m` | 3 Months | 3 | `true` | 20 | Price editable from Web Dashboard |
| `6m` | 6 Months | 6 | `true` | 30 | Price editable from Web Dashboard |
| `12m` | 1 Year | 12 | `true` | 40 | Price editable from Web Dashboard |

*(Zero hardcoded prices in code — default seed uses `0` or user-configured values during setup so the admin explicitly sets real prices.)*

---

## 6. Core Domain Logic & State Rules

### 6.1 Expiry Semantics & Derived State

All date comparisons use `today = clock.today(settings.timezone)` (default `Asia/Kolkata`):

- `expiry_date` is the **inclusive last active day** of the subscription.
- `days_left = (expiry_date - today).days`.

| Stored `status` | `days_left` Condition | Derived UI / Bot Badge | Eligible for `pre_3d`? |
|---|---|---|---|
| `paused` | any | **Paused** | No |
| `cancelled` | any | **Cancelled** | No |
| `active` | `> 3` | **Active** | No |
| `active` | `1 .. 3` | **Expiring Soon** | Yes (if not snoozed / suppressed / already sent) |
| `active` | `0` | **Expires Today** | Only if `due_0d` enabled (not `pre_3d`) |
| `active` | `< 0` | **Expired** (`abs(days_left)` days ago) | Only if `overdue_1d` enabled |

```mermaid
stateDiagram-v2
    [*] --> Active : Created (expiry > today + 3)
    [*] --> ExpiringSoon : Created (1 <= days_left <= 3)
    Active --> ExpiringSoon : days_left enters 1..3
    ExpiringSoon --> DueToday : days_left == 0
    DueToday --> Expired : days_left < 0
    ExpiringSoon --> Active : Renewed (+1m/+3m/+6m/+1y)
    DueToday --> Active : Renewed (from expiry or today)
    Expired --> Active : Renewed (admin chooses base date)
    Active --> Paused : Admin pauses
    ExpiringSoon --> Paused : Admin pauses
    Paused --> Active : Admin resumes
    Active --> Cancelled : Admin cancels
    Expired --> Cancelled : Admin cancels
```

### 6.2 Calendar Month Math (`src/app/domain/dates.py`)

```python
def add_subscription_duration(
    base_date: date,
    months: int = 0,
    days: int = 0,
    *,
    preserve_anchor_day: bool = False,
    anchor_day: int | None = None,
) -> date:
    result = base_date + relativedelta(months=months, days=days)
    if preserve_anchor_day and anchor_day is not None and months > 0 and days == 0:
        last_day = calendar.monthrange(result.year, result.month)[1]
        result = result.replace(day=min(anchor_day, last_day))
    return result
```

- **Default:** `preserve_billing_day = false` (transparent and predictable: `new = base + relativedelta(months=N)`).
- **Example (default):** `2026-01-31 + 1m → 2026-02-28`, `2028-01-31 + 1m → 2028-02-29`.
- **Optional Setting:** `preserve_billing_day = true` uses stored `billing_anchor_day` so `2026-01-31 → 2026-02-28 → 2026-03-31`.

### 6.3 Smart Extension Base Date Rules

| Scenario | Condition | Base Date Rule |
|---|---|---|
| Active / Expiring Soon / Due Today | `expiry_date >= today_ist` | Always extend from `current expiry_date` (customer never loses remaining days) |
| Already Expired | `expiry_date < today_ist` | **Prompt admin explicitly** in Telegram & Web: choose **From Today** (`today_ist`, recommended) OR **From Old Expiry** (`expiry_date`) |
| Paused | `status == 'paused'` | Confirm resume + choose base date (`today_ist` default) |
| Cancelled | `status == 'cancelled'` | Explicitly reactivate first (prevents accidental extension of cancelled customers) |

### 6.4 Atomic Extension & Double-Click Guard

Inside a **single DB transaction**:
1. Lock/read `subscription` row and verify `subscription.version == expected_version` (if mismatch → raise `ConflictError`, no write).
2. If `idempotency_key` already exists in `payments` → return existing payment record as idempotent no-op.
3. Compute `base_date` and `new_expiry_date`.
4. Update `subscriptions`:
   - `expiry_date = new_expiry_date`
   - `plan_id = selected_plan.id` (when extending via a standard plan; optional toggle to keep current custom price or adopt plan default)
   - `amount_minor = applied_amount_minor` (if explicitly updated)
   - `snoozed_until = NULL`
   - `status = 'active'` (if reactivating paused)
   - `version = version + 1`
   - Conditional SQL: `UPDATE subscriptions SET ... WHERE id = :id AND version = :expected_version` — check `rowcount == 1`.
5. Insert `payments` row (`previous_expiry_date`, `new_expiry_date`, `extension_months`, `amount_minor`, `extend_base_mode`, `source`, `idempotency_key`, `recorded_by_admin`).
6. Insert `audit_logs` row (`subscription.extend`).
7. Commit. Return updated snapshot to caller (which updates UI / edits Telegram card with confirmation + `Undo` button).

**Payment Reversal (`Undo`):**
- Only allowed if `payment.status == 'completed'` and `subscription.expiry_date == payment.new_expiry_date` (prevents corrupting subsequent renewals!).
- Atomically restores `subscription.expiry_date = payment.previous_expiry_date`, increments `version`, marks `payment.status = 'reversed'` with `reversed_at`, `reversed_by`, `reversal_reason`, and writes `audit_logs` entry.

---

## 7. Automated Reminder Pipeline & Message Design

```mermaid
sequenceDiagram
    participant Sched as APScheduler (09:00 IST / Catch-up / Retry)
    participant Svc as notification_service
    participant DB as Database (notification_logs)
    participant Tpl as template_service
    participant TG as Telegram Bot API
    participant Admin as Admin Telegram

    Sched->>Svc: run_reminder_sweep(today_ist)
    Svc->>DB: Query active, non-snoozed, non-suppressed subs matching enabled stages
    loop For each due subscription
        Svc->>DB: INSERT notification_logs (status='pending') [Unique Constraint Claim]
        alt Duplicate (IntegrityError)
            Svc-->>Svc: Skip silently (already sent or claimed)
        else Claimed successfully
            Svc->>Tpl: render_card_and_copy_message(sub, days_left, settings)
            Tpl-->>Svc: HTML-escaped admin header + <pre> copy-ready text + inline keyboard
            Svc->>TG: sendMessage(admin_chat_id, text, parse_mode=HTML, reply_markup=kb)
            alt Send OK
                TG-->>Svc: message_id
                Svc->>DB: UPDATE status='sent', telegram_message_id, sent_at
                TG->>Admin: Alert card with One-Tap Copy & Extend Buttons
            else 429 RateLimit / Network Error
                TG-->>Svc: error (retry_after?)
                Svc->>DB: UPDATE status='failed', attempts+=1, next_retry_at, last_error
            end
        end
    end
```

### Notification Timing & Catch-Up Policy

- **Primary Daily Run:** `REMINDER_HOUR:REMINDER_MINUTE` in `Asia/Kolkata` (default `09:00 IST`).
- **Startup Catch-Up:** 15 seconds after app startup, run `run_reminder_sweep()` so downtime at 09:00 never drops that day's reminders.
- **Hourly Sweep + Retry Job:** Every hour (and retry sweep every 10 minutes for `status='failed'` rows where `next_retry_at <= now_utc` and `attempts < 5` with backoff `5m → 15m → 45m → 2h → 6h`).
- **Exact `days_left` Rule for `pre_3d`:** Triggers once per `(subscription_id, target_expiry_date)` when `1 <= days_left <= 3`. If the server was offline on day 3 and catches up on day 2, the message dynamically reads **"2 days remaining"** (never a stale "3 days").
- **Burst Protection:** Throttle sends (~80ms gap) when sending many alerts at once; if `count > digest_threshold` (default `10`), send a concise summary header message first (e.g., `"14 subscriptions expiring soon — sending cards below"`).
- **Multi-Admin Recipients:** Primary recipient is `NOTIFY_TELEGRAM_IDS` (defaults to `ADMIN_TELEGRAM_IDS`). Per-recipient uniqueness is enforced via `(subscription_id, target_expiry_date, reminder_type, recipient_chat_id)` in the partial unique index so each admin receives at most one automated alert per cycle.

### Telegram Notification Card Layout (One-Tap Copy UX)

```text
🔔 Renewal Reminder — 3 Days Left

👤 Customer: Rahul Sharma
🤖 Service: Trading Signal Bot
📦 Current Plan: 1 Month (₹499)
📅 Expiry Date: 01 Jan 2027 (3 days left)
📞 Contact: +91 98765 43210 | @rahulsharma
📝 Note: Prefers UPI payment

📋 Tap message below to copy & send:
┌─────────────────────────────────────────┐
│ Hi Rahul Sharma,                        │
│ Your Trading Signal Bot subscription    │
│ (1 Month) expires in 3 days on          │
│ 01 Jan 2027.                            │
│ Renewal Amount: ₹499                    │
│ Please pay via UPI: yourname@upi and    │
│ send confirmation to continue smoothly. │
└─────────────────────────────────────────┘

[+1 Month ₹499] [+3 Months ₹1,399]
[+6 Months ₹2,599] [+1 Year ₹4,999]
[Custom Extend] [Snooze 1d]
[💬 Telegram] [📱 WhatsApp] [View / Manage]
```

- The copyable section uses HTML `<pre>...</pre>` so tapping it once in Telegram mobile/desktop copies **only the customer message**, with zero admin metadata or emojis cluttering it.
- All dynamic values pass through `html.escape()` before embedding in Telegram HTML mode.
- Telegram `url` buttons (`💬 Telegram`, `📱 WhatsApp`) appear **only** when valid sanitized username/phone exists; WhatsApp pre-fills `?text=<url_encoded_message>`.

### Supported Template Placeholders (Validated at Save Time)

`{name}`, `{service_name}`, `{plan_name}`, `{amount}`, `{amount_plain}`, `{currency}`, `{expiry_date}`, `{days_left}`, `{days_label}`, `{payment_info}`, `{phone}`, `{telegram_username}`

- Unknown `{placeholder}` keys are rejected on save with a clear error message.
- Missing optional fields (e.g., empty `payment_info`) render cleanly without leaving raw `{...}` braces.

---

## 8. Telegram Bot Interface Specification

### 8.1 Commands (Admin Allowlist Only)

| Command | Behavior |
|---|---|
| `/start` | Verify admin access, show welcome + quick status summary + main menu buttons |
| `/help` | List all available commands |
| `/stats` | Active, Expiring (≤3d), Due Today, Expired, Paused counts + This Month Revenue |
| `/expiring` | Paginated list of subscriptions expiring in next 3 days (configurable arg e.g. `/expiring 7`) |
| `/expired` | Paginated list of already-expired active subscriptions |
| `/today` | Subscriptions expiring today (`days_left == 0`) |
| `/search <query>` | Search by name, phone, `@username`, service name, or `#id` |
| `/check <id>` | Open full subscription card + copyable message + extend buttons |
| `/add` | Guided ConversationHandler to add customer + subscription right from Telegram |
| `/cancel` | Cancel any active conversation flow |

### 8.2 Inline Callback Protocol (Strictly ≤ 64 Bytes UTF-8)

Every `callback_data` string is ASCII-only, colon-delimited, parsed and bounds-checked in `src/app/bot/callbacks.py`:

| Pattern | Meaning | Example | Max Bytes (at 10-digit IDs) |
|---|---|---|---:|
| `ex:<sub_id>:<plan_id>:<ver>:<mode>` | Extend subscription (`mode`: `c`=current expiry, `t`=today, `o`=old expiry) | `ex:1042:1:5:c` | 38 B |
| `eb:<sub_id>:<plan_id>:<ver>` | Ask base-date choice when extending an expired sub | `eb:1042:1:5` | 35 B |
| `cm:<sub_id>:<ver>` | Start custom duration/amount ConversationHandler | `cm:1042:5` | 24 B |
| `un:<pay_id>` | Prompt undo/reverse confirmation for payment | `un:882` | 13 B |
| `uc:<pay_id>` | Execute undo/reverse payment | `uc:882` | 13 B |
| `sn:<sub_id>:<days>` | Snooze reminders for `<days>` (`1` or `2`) | `sn:1042:1` | 16 B |
| `cp:<sub_id>` | Resend fresh copyable reminder message | `cp:1042` | 13 B |
| `vw:<sub_id>` | Open/refresh subscription management card | `vw:1042` | 13 B |
| `pa:<sub_id>:<ver>` | Prompt pause confirmation | `pa:1042:5` | 24 B |
| `pc:<sub_id>:<ver>` | Execute pause | `pc:1042:5` | 24 B |
| `rs:<sub_id>:<ver>` | Resume paused subscription (defaults base date confirmation) | `rs:1042:5` | 24 B |
| `ls:<filter>:<page>` | Paginate list (`filter`: `ex3`, `exp`, `tod`, `all`) | `ls:ex3:2` | 13 B |
| `noop` | Non-actionable label button (e.g., `Page 1/3`) | `noop` | 4 B |

All button handlers verify:
1. `update.effective_user.id in settings.admin_telegram_ids` (unauthorized clicks receive silent drop + audit warning log).
2. `await query.answer()` is called promptly (avoids spinning button icon).
3. On stale `version` (`ConflictError`), answer with `"Updated elsewhere — refreshing card"` and edit the card with fresh DB state.

---

## 9. Web Dashboard Routes & API Surface

### Authentication & Health

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/healthz` | Public | Liveness probe (process up) |
| `GET` | `/readyz` | Public | Readiness probe (DB reachable + scheduler status) |
| `POST` | `/telegram/webhook/{secret}` | Secret Token Header | Telegram webhook receiver (only active when `TELEGRAM_MODE=webhook`) |
| `GET` / `POST` | `/login` | Public (rate-limited) | Admin login form |
| `POST` | `/logout` | Session + CSRF | Destroy DB session & clear cookie |

### Authenticated Web Pages (HTMX-Enhanced)

| Path | Features |
|---|---|
| `/` | Dashboard KPIs (Active, Expiring ≤3d, Due Today, Expired, Monthly Revenue), Urgent Renewals action table, Recent Payments, Bot & Scheduler status badge |
| `/customers` | Searchable customer directory, create/edit/archive customer, contact normalization hints |
| `/customers/{id}` | Customer profile + all their subscriptions + combined payment history + quick "Add Subscription" |
| `/subscriptions` | Filterable table (`All`, `Expiring 3d`, `Due Today`, `Expired`, `Active`, `Paused`, `Cancelled`), instant HTMX search, CSV export, quick Extend & Copy Message modal |
| `/subscriptions/{id}` | Full subscription card, live expiry preview calculator, extend (with base-date choice if expired), copyable message preview, send Telegram card now, snooze, pause/resume/cancel, payment ledger with Undo, notification log |
| `/plans` | Dynamic CRUD for plans (`1m`, `3m`, `6m`, `12m`, custom), toggle `show_in_tg_buttons`, sort order, default prices |
| `/payments` | Full immutable payment ledger, date-range & source filters (`telegram_bot` / `web_panel`), monthly totals, CSV export, audited Undo/Reverse |
| `/notifications` | History of `sent` / `failed` / `skipped` alerts, error diagnostics, manual Retry / Resend button, "Send Test Message to My Telegram" |
| `/settings` | Business timezone, reminder time (`HH:MM`), reminder stage toggles (`3d`, `1d`, `0d`, `overdue`), UPI / payment details, editable message template with live preview & validation, digest threshold, `preserve_billing_day` toggle |
| `/imports` | CSV upload → dry-run preview & row-level error report → atomic confirm import |
| `/audit` | Filterable audit trail (who did what, via Web / Telegram / Scheduler, timestamps) |

### Key HTMX / Partial Endpoints

- `GET /subscriptions/preview-extend?sub_id=...&plan_id=...&base_mode=...` → live server-computed `new_expiry_date` preview before confirming
- `POST /subscriptions/{id}/extend` → atomic extend (uses `expected_version` + `idempotency_key` hidden form token)
- `POST /subscriptions/{id}/send-reminder` → sends manual Telegram card immediately
- `POST /subscriptions/{id}/snooze` → sets `snoozed_until`
- `POST /subscriptions/{id}/status` → pause / resume / cancel
- `POST /payments/{id}/reverse` → audited payment reversal
- `POST /settings/template-preview` → live preview rendered against sample or real customer

---

## 10. Security Model

| Surface | Threat | Mitigation |
|---|---|---|
| **Telegram Bot** | Random Telegram user sends `/expiring` or clicks button | Strict `ADMIN_TELEGRAM_IDS` allowlist checked before every handler; silent ignore + audit log |
| **Telegram Webhook** | Forged HTTP POST to webhook URL | High-entropy URL secret path + `X-Telegram-Bot-Api-Secret-Token` header verification (`hmac.compare_digest`) |
| **Telegram HTML** | Customer name with `<script>` or `&` breaks message | `html.escape()` on every dynamic value inside HTML mode |
| **Web Login** | Brute-force password guessing | Argon2id hashing + per-IP/username exponential backoff + `audit_logs` on failures |
| **Web Sessions** | XSS / CSRF / DB leak stealing sessions | Random 256-bit token, SHA-256 hashed in DB, `HttpOnly; SameSite=Lax; Secure` (in HTTPS prod), CSRF token check on all `POST`/`PUT`/`PATCH`/`DELETE` |
| **Web Templates** | Stored XSS via notes/names | Jinja2 `autoescape=True`, strict CSP header (`default-src 'self'`), no inline untrusted HTML |
| **CSV Export** | Excel Formula Injection (`=CMD|...`) | Neutralize leading `=`, `+`, `-`, `@`, `\t`, `\r` in CSV text cells on export |
| **Secrets** | Token committed to git | `.env` gitignored, `.env.example` only has placeholders, startup rejects weak/empty `SECRET_KEY` |

---

## 11. Configuration Reference (`.env`)

| Variable | Required | Default | Description |
|---|---|---|---|
| `APP_ENV` | No | `development` | `development` or `production` (controls `Secure` cookies, log format) |
| `SECRET_KEY` | Yes | — | ≥32-byte random secret for CSRF & signing |
| `DATABASE_URL` | No | `sqlite+aiosqlite:///./data/tg_remainder.db` | SQLite default; swap to `postgresql+asyncpg://...` to scale |
| `APP_TIMEZONE` | No | `Asia/Kolkata` | Default business timezone (DB setting overrides after init) |
| `TELEGRAM_BOT_TOKEN` | Yes | — | Token from `@BotFather` |
| `TELEGRAM_MODE` | No | `polling` | `polling` (local/VPS) or `webhook` (public HTTPS) |
| `TELEGRAM_WEBHOOK_URL` | If webhook | — | Full HTTPS base URL |
| `TELEGRAM_WEBHOOK_SECRET` | If webhook | — | Random secret verified via Telegram header |
| `ADMIN_TELEGRAM_IDS` | Yes | — | Comma-separated numeric Telegram user IDs allowed to control bot |
| `NOTIFY_TELEGRAM_IDS` | No | same as `ADMIN_TELEGRAM_IDS` | Chat IDs that receive automated reminder alerts |
| `SCHEDULER_ENABLED` | No | `true` | Set `false` only if running a separate dedicated worker |
| `DEFAULT_ADMIN_USERNAME` | On seed | `admin` | Used by `scripts/seed_admin.py` only |
| `DEFAULT_ADMIN_PASSWORD` | On seed | — | Hashed with Argon2id on seed; never logged |
| `LOG_LEVEL` | No | `INFO` | Structured logging level |

---

## 12. Deployment & Backup Topology

### Recommended Single-Host Docker Setup

```mermaid
flowchart LR
    Internet((HTTPS)) --> Caddy["Caddy / Nginx (TLS Proxy)"]
    Caddy --> App["tg-remainder Container (Uvicorn --workers 1)"]
    App --> Vol[("/data Volume (SQLite WAL + Backups)")]
    Cron["Host Cron / Backup Sidecar"] -->|"sqlite3 .backup daily"| Vol
    App <--> TG["api.telegram.org"]
```

- **Local / PC testing:** `TELEGRAM_MODE=polling`, no domain/HTTPS needed.
- **VPS (Ubuntu + Docker Compose):** Caddy handles automatic Let's Encrypt TLS for Web Dashboard + optional Webhook mode; host cron runs `scripts/backup_db.sh` nightly using SQLite's online `.backup` command (safe even while WAL is active) and prunes backups older than `backup_retention_days` (default 30).
- **PaaS (Railway / Render):** Persistent volume mounted at `/data` (or managed PostgreSQL).
- **Serverless Note:** Vercel is **not** recommended for this single-process Python design because APScheduler and long polling require a persistent process.

---

## 13. Deliberate Design Decisions & Trade-offs

| Decision | Chosen Option | Why | Revisit Trigger |
|---|---|---|---|
| **Single process vs microservices** | Single FastAPI process (`--workers 1`) | Zero broker/Redis overhead, trivial to deploy and back up | >10,000 concurrent web users or HA multi-node requirement |
| **Frontend tech** | Jinja2 + HTMX + Alpine + Tailwind | Fast, maintainable, single language, no Node server | Complex client-side offline app needed |
| **SQLite vs PostgreSQL** | SQLite WAL default, Postgres-ready ORM | Free, zero-ops, 1-file backup handles tens of thousands of subscribers easily | Multi-replica horizontal scaling needed |
| **Billing anchor day** | Default `false` (`relativedelta` from base date) | Transparent and predictable for manual renewals; optional toggle in DB | Admin explicitly requests strict day-31 anchoring |
| **Copyable reminder UX** | `<pre>` block in Telegram + optional `wa.me`/`t.me` buttons | Instant 1-tap copy on phone without clutter | Future opt-in auto-messaging directly to customers |
