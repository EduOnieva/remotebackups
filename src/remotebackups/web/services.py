"""What the web layer needs from the rest of the application, as narrow protocols.

Tests hand in fakes; `Application` hands in the real engine, history and services.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from remotebackups.config import Config
from remotebackups.config.editor import SettingsState
from remotebackups.config.paused import Pauses
from remotebackups.sync import RunHistory, RunOptions, RunRecord, RunState, RunTrigger
from remotebackups.truenas.service import TrueNASDetails


class EngineLike(Protocol):
    @property
    def state(self) -> RunState: ...

    @property
    def current(self) -> RunRecord | None: ...

    async def start(self, trigger: RunTrigger, options: RunOptions) -> RunRecord: ...

    async def cancel(self, reason: str = "user") -> RunRecord | None: ...


class TrueNASLike(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def pool_status(self) -> dict[str, int | str]: ...

    async def details(self) -> TrueNASDetails: ...


class SettingsLike(Protocol):
    def read(self) -> SettingsState: ...

    def save(self, base: str, values: dict[str, Any]) -> tuple[SettingsState, list[str]]: ...


class RemoteStatusLike(Protocol):
    @property
    def ok(self) -> bool | None: ...

    @property
    def message(self) -> str: ...

    @property
    def checked_at(self) -> datetime | None: ...


@dataclass
class Services:
    engine: EngineLike
    history: RunHistory
    truenas: TrueNASLike
    config_provider: Callable[[], Config]
    next_run_at: Callable[[], datetime | None]
    scheduler_alive: Callable[[], bool]
    # Why the copies count as stopped, or None; the scheduler owns the rule
    copies_stopped: Callable[[], str | None]
    remote_status: Callable[[], RemoteStatusLike]
    probe_remote: Callable[[], Awaitable[RemoteStatusLike]]
    # Raises NotifyError with a sentence when the message does not go out
    send_test_notification: Callable[[], Awaitable[None]]
    pauses: Pauses
    # Where custom.css and custom.js are looked up on every page load
    config_dir: Path
    version: str
    started_at: datetime
    # The editor of config.yaml; None unless WEB_EDIT_CONFIG is on
    settings: SettingsLike | None = None
    # WEB_EDIT_WITHOUT_LOGIN: the editor serves whoever reaches the page
    edit_without_login: bool = False
