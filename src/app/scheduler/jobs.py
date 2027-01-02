"""In-process AsyncIOScheduler wired to app_settings timezone & reminder time."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clock import Clock
from app.services.auth_service import cleanup_expired_sessions
from app.services.notification_service import (
    TelegramSender,
    retry_failed_notifications,
    run_reminder_sweep,
)
from app.services.settings_service import load_settings

logger = logging.getLogger(__name__)

JOB_DAILY_SWEEP = "daily_reminder_sweep"
JOB_STARTUP_CATCHUP = "startup_catchup_sweep"
JOB_HOURLY_SWEEP = "hourly_catchup_sweep"
JOB_RETRY_FAILED = "retry_failed_notifications"
JOB_SESSION_CLEANUP = "daily_session_cleanup"


class ReminderScheduler:
    """Manages timezone-aware reminder jobs with live reschedule support."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        sender: TelegramSender | None,
        recipient_chat_ids: frozenset[int],
        clock: Clock,
    ) -> None:
        self._session_factory = session_factory
        self._sender = sender
        self._recipient_chat_ids = recipient_chat_ids
        self._clock = clock
        self._scheduler = AsyncIOScheduler(timezone=UTC)

    @property
    def running(self) -> bool:
        return bool(self._scheduler.running)

    async def _run_sweep(
        self,
        *,
        enforce_schedule_window: bool = False,
        trigger_name: str = "daily",
    ) -> None:
        if self._sender is None or not self._recipient_chat_ids:
            return
        try:
            if enforce_schedule_window:
                async with self._session_factory() as session:
                    settings = await load_settings(session)
                now_local = self._clock.now_local(settings.timezone)
                current_minutes = now_local.hour * 60 + now_local.minute
                scheduled_minutes = settings.reminder_hour * 60 + settings.reminder_minute
                if current_minutes < scheduled_minutes:
                    logger.info(
                        "Skipping %s sweep: local time %02d:%02d is before scheduled "
                        "%02d:%02d %s.",
                        trigger_name,
                        now_local.hour,
                        now_local.minute,
                        settings.reminder_hour,
                        settings.reminder_minute,
                        settings.timezone,
                    )
                    return

            summary = await run_reminder_sweep(
                session_factory=self._session_factory,
                sender=self._sender,
                recipient_chat_ids=self._recipient_chat_ids,
                clock=self._clock,
            )
            logger.info(
                "Reminder sweep (%s) finished: checked=%s sent=%s dup=%s failed=%s",
                trigger_name,
                summary.checked,
                summary.sent,
                summary.skipped_duplicate,
                summary.failed,
            )
        except Exception:
            logger.exception("Unhandled error in reminder sweep (%s).", trigger_name)

    async def _run_daily_sweep(self) -> None:
        await self._run_sweep(enforce_schedule_window=False, trigger_name="daily")

    async def _run_startup_catchup_sweep(self) -> None:
        await self._run_sweep(enforce_schedule_window=True, trigger_name="startup_catchup")

    async def _run_hourly_catchup_sweep(self) -> None:
        await self._run_sweep(enforce_schedule_window=True, trigger_name="hourly_catchup")

    async def _run_retries(self) -> None:
        if self._sender is None or not self._recipient_chat_ids:
            return
        try:
            retried = await retry_failed_notifications(
                session_factory=self._session_factory,
                sender=self._sender,
                clock=self._clock,
            )
            if retried:
                logger.info("Retried notifications sent=%s", retried)
        except Exception:
            logger.exception("Unhandled error in retry sweep.")

    async def _run_session_cleanup(self) -> None:
        try:
            async with self._session_factory() as session:
                removed = await cleanup_expired_sessions(session, self._clock)
                await session.commit()
            if removed:
                logger.info("Cleaned up %s expired admin sessions.", removed)
        except Exception:
            logger.exception("Unhandled error in session cleanup.")

    async def start(self) -> None:
        async with self._session_factory() as session:
            settings = await load_settings(session)
        self._configure_jobs(settings.timezone, settings.reminder_hour, settings.reminder_minute)
        self._scheduler.start()
        tz = ZoneInfo(settings.timezone)
        daily_job = self._scheduler.get_job(JOB_DAILY_SWEEP)
        next_run = (
            daily_job.next_run_time.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
            if daily_job and daily_job.next_run_time
            else "unknown"
        )
        logger.info(
            "Scheduler started (daily sweep %02d:%02d %s, next run: %s).",
            settings.reminder_hour,
            settings.reminder_minute,
            settings.timezone,
            next_run,
        )

    def _configure_jobs(self, tz_name: str, hour: int, minute: int) -> None:
        tz = ZoneInfo(tz_name)
        self._scheduler.add_job(
            self._run_daily_sweep,
            trigger=CronTrigger(hour=hour, minute=minute, timezone=tz),
            id=JOB_DAILY_SWEEP,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        self._scheduler.add_job(
            self._run_startup_catchup_sweep,
            trigger=DateTrigger(run_date=datetime.now(tz=UTC) + timedelta(seconds=15)),
            id=JOB_STARTUP_CATCHUP,
            replace_existing=True,
            max_instances=1,
        )
        self._scheduler.add_job(
            self._run_hourly_catchup_sweep,
            trigger=IntervalTrigger(hours=1),
            id=JOB_HOURLY_SWEEP,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        self._scheduler.add_job(
            self._run_retries,
            trigger=IntervalTrigger(minutes=10),
            id=JOB_RETRY_FAILED,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        self._scheduler.add_job(
            self._run_session_cleanup,
            trigger=CronTrigger(hour=3, minute=30, timezone=tz),
            id=JOB_SESSION_CLEANUP,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    async def reschedule(self) -> None:
        """Reload timezone and daily reminder time live after Settings update."""
        if not self._scheduler.running:
            return
        async with self._session_factory() as session:
            settings = await load_settings(session)
        tz = ZoneInfo(settings.timezone)
        daily_job = self._scheduler.reschedule_job(
            JOB_DAILY_SWEEP,
            trigger=CronTrigger(
                hour=settings.reminder_hour,
                minute=settings.reminder_minute,
                timezone=tz,
            ),
        )
        self._scheduler.reschedule_job(
            JOB_SESSION_CLEANUP,
            trigger=CronTrigger(hour=3, minute=30, timezone=tz),
        )
        next_run = (
            daily_job.next_run_time.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
            if daily_job and daily_job.next_run_time
            else "unknown"
        )
        logger.info(
            "Scheduler rescheduled daily sweep to %02d:%02d %s (next run: %s).",
            settings.reminder_hour,
            settings.reminder_minute,
            settings.timezone,
            next_run,
        )

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
