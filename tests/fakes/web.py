"""The fakes behind the web layer: the API tests and the browser tests share them."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from remotebackups.config import Config, ConfigError
from remotebackups.config.paused import Pauses
from remotebackups.notify import NotifyError
from remotebackups.paths import ConfigPaths
from remotebackups.sync import (
    DeleteNotAllowedError,
    FolderResult,
    FolderStatus,
    RunAlreadyActiveError,
    RunHistory,
    RunOptions,
    RunOutcome,
    RunRecord,
    RunState,
    RunTrigger,
    UnknownFolderError,
)
from remotebackups.truenas.service import TrueNASDetails
from remotebackups.web import Services
from remotebackups.web.services import SettingsLike
from tests.fakes.clock import FakeClock

# A WEB_TOKEN for the tests of the lock: long enough for the setting, obviously not real
WEB_TOKEN = "correct-horse-battery-staple"


@dataclass
class FakeRemote:
    ok: bool | None = True
    message: str = "ok"
    checked_at: datetime | None = None
    probes: int = 0
    # What the next probe will report, so a test can watch "no" turn into "yes"
    next_ok: bool = True
    next_message: str = "ok"

    async def probe(self) -> "FakeRemote":
        self.probes += 1
        self.ok, self.message = self.next_ok, self.next_message
        return self


class FakeEngine:
    """Records starts and cancels; `current` is whatever the test sets."""

    def __init__(self, history: RunHistory, config: Config, clock: FakeClock) -> None:
        self._history = history
        self._config = config
        self._clock = clock
        self.current: RunRecord | None = None
        self.cancelled: list[str] = []
        self.starts: list[RunOptions] = []
        self.starts_ids: list[str] = []

    @property
    def state(self) -> RunState:
        return RunState.IDLE if self.current is None else RunState.RUNNING

    async def start(self, trigger: RunTrigger, options: RunOptions) -> RunRecord:
        if self.current is not None:
            raise RunAlreadyActiveError(self.current.id)
        if options.delete and not self._config.allow_delete:
            raise DeleteNotAllowedError
        names = {f.name for f in self._config.enabled_folders}
        unknown = [n for n in options.folders or [] if n not in names]
        if unknown:
            raise UnknownFolderError(unknown)
        self.starts.append(options)
        record = RunRecord(
            id=self._history.new_run_id(),
            trigger=trigger,
            delete=options.delete,
            dry_run=options.dry_run,
            started_at=self._clock.now(),
            folders=[
                FolderResult(
                    name=f.name,
                    source=f.source,
                    destination=f.destination,
                    status=FolderStatus.RUNNING,
                )
                for f in self._config.enabled_folders
            ],
        )
        self._history.save(record)
        self._history.log_path(record.id).write_text("started\n")
        self.current = record
        self.starts_ids.append(record.id)
        return record

    async def cancel(self, reason: str = "user") -> RunRecord | None:
        if self.current is None:
            return None
        self.cancelled.append(reason)
        return self.current


class FakeTrueNAS:
    def __init__(self) -> None:
        self.enabled = False
        self.answer: dict[str, int | str] = {"truenas": "disabled"}
        self.detail = TrueNASDetails(enabled=False)

    async def pool_status(self) -> dict[str, int | str]:
        return dict(self.answer)

    async def details(self) -> TrueNASDetails:
        return self.detail


@dataclass
class Harness:
    paths: ConfigPaths
    config: Config
    history: RunHistory
    engine: FakeEngine
    truenas: FakeTrueNAS
    remote: FakeRemote
    clock: FakeClock
    next_run_at: datetime | None = None
    scheduler_alive: bool = True
    # What the scheduler's rule says about stopped copies; None is "all is well"
    copies_stopped: str | None = None
    # The editor of config.yaml; None is WEB_EDIT_CONFIG off
    settings: SettingsLike | None = None
    edit_without_login: bool = False
    # Set to read the configuration from the file on every call, as the service does, so
    # what the editor writes is what the page then shows
    load: Callable[[], Config] | None = None
    finished: list[RunRecord] = field(default_factory=list)
    # Set to make every read of the configuration fail, as an invalid config.yaml does
    config_error: ConfigError | None = None
    # Test messages asked for, and what the next one does: None delivers it
    notifications: int = 0
    notify_error: NotifyError | None = None

    async def send_test_notification(self) -> None:
        self.notifications += 1
        if self.notify_error is not None:
            raise self.notify_error

    def read_config(self) -> Config:
        if self.config_error is not None:
            raise self.config_error
        return self.load() if self.load is not None else self.config

    def finished_run(
        self, outcome: RunOutcome = RunOutcome.COMPLETED, failed: int = 0, warned: int = 0
    ) -> RunRecord:
        """A completed run in history, newest by construction: the first `failed` folders
        failed, the next `warned` ones ended with vanished files."""
        self.clock.advance(60)
        ended = [(FolderStatus.FAILED, 23)] * failed + [(FolderStatus.WARNING, 24)] * warned
        folders = [
            FolderResult(
                name=f.name,
                source=f.source,
                destination=f.destination,
                status=ended[i][0] if i < len(ended) else FolderStatus.OK,
                exit_code=ended[i][1] if i < len(ended) else 0,
            )
            for i, f in enumerate(self.config.enabled_folders)
        ]
        record = RunRecord(
            id=self.history.new_run_id(),
            trigger=RunTrigger.SCHEDULED,
            delete=False,
            started_at=self.clock.now(),
            finished_at=self.clock.now(),
            outcome=outcome,
            folders=folders,
        )
        self.history.save(record)
        self.history.log_path(record.id).write_text("line one\nline two\n")
        self.finished.append(record)
        return record


def make_services(harness: Harness) -> Services:
    """The bundle create_app() takes, reading every value from the harness at call time."""
    return Services(
        engine=harness.engine,
        history=harness.history,
        truenas=harness.truenas,
        config_provider=harness.read_config,
        next_run_at=lambda: harness.next_run_at,
        scheduler_alive=lambda: harness.scheduler_alive,
        copies_stopped=lambda: harness.copies_stopped,
        remote_status=lambda: harness.remote,
        probe_remote=harness.remote.probe,
        send_test_notification=harness.send_test_notification,
        pauses=Pauses(harness.paths.pauses_file),
        config_dir=harness.paths.config_dir,
        version="2.0.0-test",
        started_at=harness.clock.now(),
        settings=harness.settings,
        edit_without_login=harness.edit_without_login,
    )


def new_harness(paths: ConfigPaths, clock: FakeClock, config: Config) -> Harness:
    history = RunHistory(paths.runs_dir, clock)
    return Harness(
        paths=paths,
        config=config,
        history=history,
        engine=FakeEngine(history, config, clock),
        truenas=FakeTrueNAS(),
        remote=FakeRemote(checked_at=clock.now()),
        clock=clock,
    )


def wait_until(condition: Callable[[], bool], what: str, timeout: float = 5) -> None:
    """Poll state the server changes from another thread, as the browser tests need."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")
