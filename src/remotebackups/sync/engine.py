"""The run lifecycle: one run at a time, folder by folder, stoppable at any point."""

import asyncio
import errno
import fcntl
import logging
from collections.abc import Callable
from pathlib import Path
from typing import IO

from remotebackups.clock import Clock
from remotebackups.config.schema import Config, FolderConfig
from remotebackups.paths import ConfigPaths
from remotebackups.sync.command import RsyncCommand, RsyncCommandBuilder, deletes
from remotebackups.sync.executor import ProcessRunner
from remotebackups.sync.exit_codes import PARTIAL_TRANSFER_CODES, VANISHED_FILES, describe_exit
from remotebackups.sync.history import RunHistory
from remotebackups.sync.log import RunLog
from remotebackups.sync.models import (
    FolderResult,
    FolderStatus,
    RsyncStats,
    RunOptions,
    RunOutcome,
    RunRecord,
    RunState,
    RunTrigger,
)
from remotebackups.sync.ssh import SshSetup, SshSetupError, minimal_env
from remotebackups.sync.stats import add_tries, dry_run_counts, parse_stats

logger = logging.getLogger(__name__)

# Lines rsync prints before each --stats block; everything after belongs to the stats
STATS_HEADER = "Number of files:"
RUN_LOCK_NAME = ".lock"


class RunAlreadyActiveError(Exception):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"run {run_id} is already active")
        self.run_id = run_id


class UnknownFolderError(ValueError):
    def __init__(self, names: list[str]) -> None:
        super().__init__("unknown or disabled folder(s): " + ", ".join(names))
        self.names = names


class DeleteNotAllowedError(ValueError):
    """A run was asked to delete on an instance that is locked against it."""

    def __init__(self) -> None:
        super().__init__(
            "this instance never deletes (ALLOW_DELETE=false); start the run without --delete"
        )


class SyncEngine:
    """Starts runs in the background and reports on the active one.

    `config_provider` is called at the start of every run so folder edits need no restart.
    """

    def __init__(
        self,
        config_provider: Callable[[], Config],
        paths: ConfigPaths,
        history: RunHistory,
        clock: Clock,
        grace_seconds: float = 10.0,
        on_finished: Callable[[RunRecord], None] | None = None,
    ) -> None:
        self._config_provider = config_provider
        self._on_finished = on_finished
        self._paths = paths
        self._history = history
        self._clock = clock
        self._grace = grace_seconds
        self._active: asyncio.Task[RunRecord] | None = None
        self._current: RunRecord | None = None
        self._last: RunRecord | None = None
        self._runner: ProcessRunner | None = None
        self._cancel_reason: str | None = None

    @property
    def state(self) -> RunState:
        if self._current is None:
            return RunState.IDLE
        return RunState.CANCELLING if self._cancel_reason else RunState.RUNNING

    @property
    def current(self) -> RunRecord | None:
        return self._current

    async def start(self, trigger: RunTrigger, options: RunOptions) -> RunRecord:
        """Begin a run and return its record immediately; the run proceeds in the background."""
        if self._current is not None:
            raise RunAlreadyActiveError(self._current.id)
        config = self._config_provider()
        if options.delete and not config.allow_delete:
            raise DeleteNotAllowedError
        folders = self._select_folders(config, options)
        record = RunRecord(
            id=self._history.new_run_id(),
            trigger=trigger,
            delete=options.delete,
            dry_run=options.dry_run,
            started_at=self._clock.now(),
            folders=[
                FolderResult(name=f.name, source=f.source, destination=f.destination)
                for f in folders
            ],
        )
        self._history.save(record)
        # Busy only from here: a failure above must leave the engine free
        self._current = record
        self._cancel_reason = None
        self._active = asyncio.create_task(self._run(record, config, folders, options))
        return record

    async def wait(self) -> RunRecord | None:
        """Block until the active run finishes and return it, else the last finished run."""
        task = self._active
        if task is None:
            return self._last
        return await task

    @property
    def last(self) -> RunRecord | None:
        """The most recently finished run of this process, if any."""
        return self._last

    async def cancel(self, reason: str = "user") -> RunRecord | None:
        """Stop the active run: the current rsync gets SIGTERM, the rest is skipped."""
        if self._current is None:
            return None
        task = self._active
        if self._cancel_reason is None:
            self._cancel_reason = reason
            logger.warning("Run %s cancelled: reason=%s", self._current.id, reason)
        if self._runner is not None:
            await self._runner.cancel()
        # The run task still has to mark the remaining folders and persist the record
        return await task if task is not None else self._current

    async def _run(
        self, record: RunRecord, config: Config, folders: list[FolderConfig], options: RunOptions
    ) -> RunRecord:
        log = RunLog(
            self._history.log_path(record.id), config.history.max_log_bytes, self._clock.now
        )
        lock: IO[str] | None = None
        try:
            paused = ", ".join(sorted(config.paused_folders))
            log.event(
                "INFO",
                f"Run {record.id} started: trigger={record.trigger.value} "
                f"delete={options.delete} dry_run={options.dry_run} folders={len(folders)}"
                + (f" paused={paused}" if paused else ""),
            )
            lock = try_run_lock(self._paths.runs_dir)
            if lock is None:
                raise SshSetupError("another process holds the run lock; is run-once active?")
            ssh = await asyncio.to_thread(SshSetup(self._paths, config.remote).prepare)
            builder = RsyncCommandBuilder(
                config.rsync, config.remote, ssh.command, ssh.password, config.allow_delete
            )
            for folder, result in zip(folders, record.folders, strict=True):
                if self._cancel_reason:
                    result.status = FolderStatus.SKIPPED
                    result.message = f"run cancelled ({self._cancel_reason})"
                    continue
                log.folder = folder.name
                try:
                    command = builder.build(folder, options)
                    guarded = deletes(folder, options, config.allow_delete) and not options.dry_run
                    await self._sync_folder(folder, result, command, guarded, log, record)
                except Exception as exc:
                    # A bug, or a source that cannot be read: it ends this folder and not the
                    # run, so the folders after it are still copied
                    logger.exception("Run %s crashed: folder_name=%s", record.id, folder.name)
                    result.status = FolderStatus.FAILED
                    result.message = f"internal error: {exc}"
                    result.finished_at = self._clock.now()
                    log.event("ERROR", f"Folder {folder.name}: {result.message}")
                finally:
                    log.folder = None
                self._history.save(record)
            if options.dry_run:
                # Counted by hand from thousands of lines, they come out wrong
                for line in dry_run_counts(record):
                    log.event("INFO", line)
            record.outcome = self._outcome(record)
        except SshSetupError as exc:
            _give_up(record, str(exc), log)
        except Exception as exc:  # a bug; keep the record coherent and let the log explain
            logger.exception("Run %s crashed", record.id)
            _give_up(record, f"internal error: {exc}", log)
        finally:
            try:
                record.finished_at = self._clock.now()
                # Before the rest: old runs may hold the room that the end of this one needs
                self._history.prune(config.history.keep_days)
                log.event(
                    "INFO" if record.outcome is RunOutcome.COMPLETED else "WARN",
                    f"Run {record.id} finished: outcome={record.outcome.value} "
                    f"ok={record.folders_ok} failed={record.folders_failed}"
                    + (f" warned={record.folders_warned}" if record.folders_warned else ""),
                )
                record.log_lines_dropped = log.lines_dropped
                self._history.save(record)
            except Exception:
                # Whatever went wrong here, the engine must be free again for the next run
                logger.exception("Run %s: its end could not be written", record.id)
            log.close()
            if lock is not None:
                lock.close()
            self._last = record
            self._current = None
            self._runner = None
            self._active = None
            self._cancel_reason = None
            if self._on_finished is not None:
                try:
                    self._on_finished(record)
                except Exception:
                    logger.exception("Run %s: the finished-run hook crashed", record.id)
        return record

    async def _sync_folder(
        self,
        folder: FolderConfig,
        result: FolderResult,
        command: RsyncCommand,
        deleting: bool,
        log: RunLog,
        record: RunRecord,
    ) -> None:
        """Copy one folder. `deleting` says that this rsync will really delete: the command
        carries --delete and the run is not a dry run."""
        result.started_at = self._clock.now()
        result.status = FolderStatus.RUNNING
        self._history.save(record)
        log.event(
            "INFO",
            f"Folder {folder.name}: {folder.source} -> {folder.destination}"
            + (" (mirror)" if folder.mirror else ""),
        )
        unfit = _unfit(folder, deleting)
        if unfit:
            result.status = FolderStatus.FAILED
            result.message = unfit
            result.finished_at = self._clock.now()
            log.event("ERROR", f"Folder {folder.name}: {result.message}")
            return
        log.event("INFO", command.display())

        exit_code, stats = await self._attempt(command, log)
        retried = False
        if exit_code == VANISHED_FILES and not self._cancel_reason:
            # The source is looked at again: what made files vanish may have emptied it, and
            # a second rsync with --delete would then empty the backup
            unfit = _unfit(folder, deleting)
            if unfit:
                result.exit_code = exit_code
                result.stats = stats
                result.status = FolderStatus.FAILED
                result.message = f"files vanished while they were copied, and then: {unfit}"
                result.finished_at = self._clock.now()
                log.event("ERROR", f"Folder {folder.name}: {result.message}")
                return
            # A folder that changed while rsync read it. A second pass usually finds it at
            # rest, and what the first pass copied is not copied again
            retried = True
            log.event(
                "WARN",
                f"Folder {folder.name}: files vanished while they were copied (rsync exit "
                f"{VANISHED_FILES}); trying this folder once more",
            )
            exit_code, again = await self._attempt(command, log)
            # A dry run moves nothing, so its two tries list the same files: the second counts
            stats = (again or stats) if record.dry_run else add_tries(stats, again)

        result.exit_code = exit_code
        result.stats = stats
        result.finished_at = self._clock.now()
        if exit_code == 0:
            result.status = FolderStatus.OK
            if retried:
                result.message = "files vanished during the first try; the second try was clean"
            log.event("INFO", f"Folder {folder.name}: done")
        elif self._cancel_reason:
            result.status = FolderStatus.CANCELLED
            result.message = f"interrupted by stop ({self._cancel_reason}); rsync exit {exit_code}"
            log.event("WARN", f"Folder {folder.name}: {result.message}")
        elif exit_code == VANISHED_FILES:
            # Only reached after the retry: still a folder in use. Everything that was there
            # to copy was copied, so this does not fail the folder
            result.status = FolderStatus.WARNING
            result.message = (
                "files vanished while they were copied, in both tries (rsync exit "
                f"{VANISHED_FILES}); everything else was copied, so this is a warning and not "
                "a failure"
            )
            log.event("WARN", f"Folder {folder.name}: {result.message}")
        else:
            result.status = FolderStatus.FAILED
            meaning = describe_exit(exit_code)
            if exit_code in PARTIAL_TRANSFER_CODES:
                meaning += " (see rsync's messages in the run's log)"
            result.message = f"rsync exit {exit_code}: {meaning}"
            log.event("ERROR", f"Folder {folder.name}: {result.message}")

    async def _attempt(self, command: RsyncCommand, log: RunLog) -> tuple[int, RsyncStats | None]:
        """Run the folder's rsync once: its exit code, and what its summary said."""
        tail: list[str] = []
        in_stats = False

        def on_line(line: str) -> None:
            nonlocal in_stats
            log.output(line)
            if line.startswith(STATS_HEADER):
                in_stats = True
            if in_stats:
                tail.append(line)

        self._runner = ProcessRunner(on_line, self._grace)
        env = {**minimal_env(), **command.env}
        try:
            exit_code = await self._runner.run(command.argv, env)
        finally:
            self._runner = None
        return exit_code, parse_stats(tail)

    def _outcome(self, record: RunRecord) -> RunOutcome:
        if self._cancel_reason:
            record.reason = self._cancel_reason
            return RunOutcome.CANCELLED
        if record.folders and record.folders_failed == len(record.folders):
            return RunOutcome.FAILED
        if record.folders_failed:
            return RunOutcome.COMPLETED_WITH_ERRORS
        return RunOutcome.COMPLETED

    @staticmethod
    def _select_folders(config: Config, options: RunOptions) -> list[FolderConfig]:
        enabled = config.enabled_folders
        if options.folders is None:
            return enabled
        by_name = {folder.name: folder for folder in enabled}
        unknown = [name for name in options.folders if name not in by_name]
        if unknown:
            raise UnknownFolderError(unknown)
        return [by_name[name] for name in options.folders]


def try_run_lock(runs_dir: Path) -> IO[str] | None:
    """The lock every run holds, shared by the service and `run-once`; None when it is taken.

    Closing the returned file releases it. Records still marked running may only be closed as
    aborted while holding it: without it they can belong to a run that is alive elsewhere.
    """
    path = runs_dir / RUN_LOCK_NAME
    try:
        handle = path.open("a")
    except OSError as exc:
        if exc.errno != errno.EROFS:
            raise
        # The disk became read-only, which is when a backup is wanted most: holding the lock
        # needs no writing
        handle = path.open()
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def _give_up(record: RunRecord, reason: str, log: RunLog) -> None:
    """End the run as failed; the folders it did not reach are skipped, not left waiting."""
    record.outcome = RunOutcome.FAILED
    record.reason = reason
    log.event("ERROR", reason)
    for result in record.folders:
        if result.status is FolderStatus.PENDING:
            result.status = FolderStatus.SKIPPED
            result.message = "run failed before this folder started"


def _unfit(folder: FolderConfig, deleting: bool) -> str | None:
    """Why this folder's rsync must not be started; None when it may."""
    if not _source_exists(folder):
        return "source directory not found inside the container"
    # A bind mount whose host path vanished shows up as an empty directory, and --delete
    # would then make the backup match it: empty
    if deleting and _is_empty(folder):
        return (
            "source directory is empty inside the container; --delete would empty the "
            "backup, so rsync was not started"
        )
    return None


def _source_exists(folder: FolderConfig) -> bool:
    return Path(folder.source).is_dir()


def _is_empty(folder: FolderConfig) -> bool:
    return next(Path(folder.source).iterdir(), None) is None
