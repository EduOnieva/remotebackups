"""Fire scheduled runs from the cron expression in the configuration.

The expression is re-read every minute while waiting, so editing it in config.yaml moves
the next run without a restart. Sleeping happens in short chunks: if the host suspends past
a due time, the run fires once on wake instead of being lost or repeated.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from croniter import croniter

from remotebackups.clock import Clock
from remotebackups.config import Config, ConfigError
from remotebackups.config.schema import ScheduleConfig
from remotebackups.sync import RunAlreadyActiveError, RunOptions, RunRecord, RunTrigger

logger = logging.getLogger(__name__)

CHUNK_SECONDS = 60.0
IDLE_POLL_SECONDS = 60.0
# How long after a scheduled run was due it may still end well before the copies count as
# stopped, when schedule.unhealthy_after_hours follows the schedule
OVERDUE_GRACE = timedelta(hours=2)


class RunStarter(Protocol):
    async def start(self, trigger: RunTrigger, options: RunOptions) -> RunRecord: ...


class CronScheduler:
    def __init__(
        self,
        config_provider: Callable[[], Config],
        tz: ZoneInfo,
        engine: RunStarter,
        clock: Clock,
    ) -> None:
        self._config_provider = config_provider
        self._tz = tz
        self._engine = engine
        self._clock = clock
        self._next: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        # The last configuration problem logged, so a broken file is reported once, not every minute
        self._config_problem: str | None = None
        # For the health check: the last schedule that could be read, so a broken config.yaml
        # does not hide a stop, since when its expression holds, and whether there was a folder
        self._schedule: ScheduleConfig | None = None
        self._in_force_since: datetime = clock.now()
        self._has_folders = False
        # Why the last run that came due did not start, and what would hold one back right now
        self._not_started: str | None = None
        self._held_back: str | None = None

    @property
    def next_run_at(self) -> datetime | None:
        """When the next scheduled run fires, in the configured timezone; None when disabled."""
        return self._next

    @property
    def alive(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        self._task = asyncio.create_task(self.run(), name="scheduler")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def run(self) -> None:
        pending: tuple[str, datetime] | None = None  # the cron expression and the due time it gave
        trouble: str | None = None
        while True:
            try:
                pending = await self._step(pending)
                trouble = None
            except Exception as exc:
                # One bad minute must not end the schedule for good. A run that was due stays
                # pending, so it is tried again
                if repr(exc) != trouble:
                    logger.exception("The scheduler hit an unexpected error; trying every minute")
                trouble = repr(exc)
                await self._clock.sleep(IDLE_POLL_SECONDS)

    async def _step(self, pending: tuple[str, datetime] | None) -> tuple[str, datetime] | None:
        """Wait up to a minute for the next run, or start it when it is due. Returns what is
        still to come."""
        cron = self._read_cron()
        if cron is None:
            self._next = None
            await self._clock.sleep(IDLE_POLL_SECONDS)
            return None
        # Recomputed only when the expression changes: croniter looks strictly after "now",
        # so recomputing at the due instant itself would skip that run
        if pending is None or pending[0] != cron:
            pending = (cron, self._next_after(cron, self._clock.now()))
        due = self._next = pending[1]
        remaining = (due - self._clock.now()).total_seconds()
        if remaining > 0:
            await self._clock.sleep(min(remaining, CHUNK_SECONDS))
            return pending
        await self._fire()
        return None

    def _read_cron(self) -> str | None:
        """The current expression, or None when scheduling is off or the file is broken."""
        try:
            config = self._config_provider()
        except ConfigError as exc:
            if str(exc) != self._config_problem:
                logger.error(
                    "Scheduler cannot read the configuration, retrying every minute: %s", exc
                )
                self._config_problem = str(exc)
            return None
        if self._config_problem is not None:
            logger.info("Scheduler can read the configuration again")
            self._config_problem = None
        if self._schedule is None or self._schedule.cron != config.schedule.cron:
            self._in_force_since = self._clock.now()
        self._schedule = config.schedule
        self._has_folders = any(folder.enabled for folder in config.folders)
        self._held_back = held_back(config)
        return config.schedule.cron

    def _next_after(self, cron: str, now: datetime) -> datetime:
        times = croniter(cron, now.astimezone(self._tz))
        due: datetime = times.get_next(datetime)
        # In autumn one hour happens twice. A run at a fixed hour belongs to the first of the
        # two; an expression for every hour keeps both
        while due.fold and not _every_hour(cron):
            due = times.get_next(datetime)
        return due

    async def _fire(self) -> None:
        self._not_started = None
        try:
            config = self._config_provider()
        except ConfigError as exc:
            logger.error("Scheduled run skipped, the configuration is invalid: %s", exc)
            return
        reason = held_back(config)
        if reason is not None:
            # Skipped, not deferred: resuming must never start a backup on the spot
            logger.warning("Scheduled run skipped: %s", reason)
            self._not_started = reason
            return
        try:
            timeout = config.schedule.rsync_timeout or None
            record = await self._engine.start(
                RunTrigger.SCHEDULED, RunOptions(rsync_timeout=timeout)
            )
        except RunAlreadyActiveError as exc:
            logger.warning("Scheduled run skipped: run %s is still active", exc.run_id)
        except ConfigError as exc:
            logger.error("Scheduled run skipped, the configuration is invalid: %s", exc)
        else:
            logger.info("Scheduled run %s started", record.id)

    def copies_stopped(
        self, *, started_at: datetime, run_active: bool, last_good: datetime | None
    ) -> str | None:
        """Why the copies count as stopped, for /healthz; None while they do not.

        `last_good` is when the newest good run ended, `started_at` when this service started.
        Not judged: an instance without a schedule, one that never had a folder to copy, one
        that has not reached the first run of its schedule, and one that is copying right now.
        """
        schedule = self._schedule
        if schedule is None or schedule.cron is None or schedule.unhealthy_after_hours == 0:
            return None
        if last_good is None and not self._has_folders:
            return None
        now = self._clock.now()
        # A run that was due before the service started, or before somebody wrote this
        # expression, is none that was missed. Worked out from the schedule, not from a run
        # that fired: with a broken config.yaml nothing fires, and that is a stop like any other
        begun = max(started_at, self._in_force_since)
        if run_active or now < self._next_after(schedule.cron, begun):
            return None
        since = last_good or begun
        if schedule.unhealthy_after_hours is None:
            # Follow the schedule: the run that was due after `since` had its time to end well
            deadline = self._next_after(schedule.cron, since) + OVERDUE_GRACE
        else:
            deadline = since + timedelta(hours=schedule.unhealthy_after_hours)
        if now <= deadline:
            return None
        when = f"{since.astimezone(self._tz):%Y-%m-%d %H:%M}"
        what = f"the last good run ended {when}" if last_good else f"no good run since {when}"
        if self._config_problem is not None:
            what += "; config.yaml is invalid, so no scheduled run starts"
        elif self._not_started is not None and self._not_started == self._held_back:
            # Only while it lasts: after a resume the pause is no longer why
            what += f"; {self._not_started}"
        return f"the copies have stopped: {what}"


def held_back(config: Config) -> str | None:
    """Why a scheduled run would copy nothing, so that none is started; None when one would.
    A run without a folder would only look like a good one."""
    if config.schedule_paused:
        return "the schedule is paused from the UI"
    if config.enabled_folders:
        return None
    if config.paused_folders:
        return "every folder is paused from the UI"
    return "no folder is enabled in config.yaml"


def _every_hour(cron: str) -> bool:
    return cron == "@hourly" or cron.split()[1:2] == ["*"]
