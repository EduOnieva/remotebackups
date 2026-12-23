"""Pydantic model of the configuration: `/config/config.yaml` and what the environment adds.

Every model forbids unknown keys so a typo fails loudly instead of being ignored.
Structural rules live here; anything that needs the filesystem or the network
(key files, reachability) is checked by the module that uses the value.

A setting has one home. `remote`, the TrueNAS connection and `notify.url` come from the
environment only; the loader refuses them in the file and fills them in from there.
"""

import shlex
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from itertools import combinations
from pathlib import PurePosixPath
from typing import Any, Literal, Self

from croniter import CroniterBadDateError, croniter
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    field_validator,
    model_validator,
)

DEFAULT_RSYNC_OPTIONS = ["-a", "-v", "-z", "--partial", "--stats"]
DEFAULT_EXCLUDES = [
    "*.Trash*",
    "lost+found",
    "System Volume Information",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    ".venv",
]
# Decided per run (manual delete, scheduled timeout, dry run); never part of the options.
# Matched as prefixes, so --delete-after and --timeout=60 are caught too
RUN_LEVEL_OPTIONS = ("--delete", "--timeout", "--dry-run")
# rsync's other spellings of them: --del is --delete-during, -n is --dry-run
RUN_LEVEL_ALIASES = frozenset({"--del"})
RUN_LEVEL_SHORT = frozenset("n")
# Short options whose value is the rest of the word (-T/tmp), so the letters after them are no flags
SHORT_WITH_VALUE = frozenset("B@efMT")
# Deletes from the source: never wanted from a backup tool, whatever the run
NEVER_OPTIONS = ("--remove-source-files", "--remove-sent-files")
MIB = 1024 * 1024
# Where the search for a cron expression's first date begins; any day does
ANY_DAY = datetime(2000, 1, 1, tzinfo=UTC)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HostKeyPolicy(StrEnum):
    TOFU = "tofu"
    STRICT = "strict"
    INSECURE = "insecure"

    @property
    def ssh_value(self) -> str:
        """The matching `StrictHostKeyChecking` value."""
        return {"tofu": "accept-new", "strict": "yes", "insecure": "no"}[self.value]


def _absolute_path(value: str, what: str) -> str:
    """Normalise a path from the config and reject anything relative or escaping."""
    path = PurePosixPath(value)
    if not path.is_absolute():
        raise ValueError(f"{what} must be an absolute path")
    if ".." in path.parts:
        raise ValueError(f"{what} must not contain '..'")
    return str(path)


class RemoteConfig(StrictModel):
    """The destination. From the environment only: REMOTE_* and SSH_*."""

    host: str | None = None
    user: str | None = None
    port: int = Field(22, ge=1, le=65535)
    ssh_key: str | None = None
    password: SecretStr | None = None
    host_key_policy: HostKeyPolicy = HostKeyPolicy.TOFU
    host_key: str | None = None

    @model_validator(mode="after")
    def pinned_key_implies_strict(self) -> Self:
        if self.host_key:
            self.host_key_policy = HostKeyPolicy.STRICT
        return self

    @property
    def url_host(self) -> str:
        """The host as rsync and a URL take it: an IPv6 address stands in brackets."""
        host = self.host or ""
        return f"[{host}]" if ":" in host else host


class ScheduleConfig(StrictModel):
    cron: str | None = "30 2 * * 1"
    rsync_timeout: int = Field(3600, ge=0)
    # When /healthz says the copies have stopped: None follows the schedule, a number is that
    # many hours since the last good run ended, 0 never (scheduler.py)
    unhealthy_after_hours: int | None = Field(None, ge=0)

    @field_validator("cron", mode="before")
    @classmethod
    def empty_disables(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("cron")
    @classmethod
    def must_be_valid_cron(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not croniter.is_valid(value):
            raise ValueError("is not a valid cron expression")
        if len(value.split()) not in (1, 5):  # one: an alias such as @daily
            # croniter also takes seconds and years; "0 0 2 * * *" then means the 2nd of a month
            raise ValueError("must have five fields: minute, hour, day, month and weekday")
        try:
            croniter(value, ANY_DAY).get_next()
        except CroniterBadDateError as exc:
            raise ValueError("names a date that never comes") from exc
        return value


def _check_options(options: list[str]) -> list[str]:
    """Each entry must be one whole option, and per-run options are refused in every spelling.

    rsync reads a word without a leading dash as one more source to copy into the folder's
    destination, so a value belongs in its option's entry: --exclude=*.tmp, not two entries.
    """
    for option in options:
        if not option.startswith("-") or option in ("-", "--"):
            raise ValueError(
                f"'{option}' is not an option and rsync would copy it as a path; "
                "give a value in the same entry as its option, as in --bwlimit=20m"
            )
        problem = _refusal(option)
        if problem is None:
            # -M, --remote-option and --rsync-path hand options to the destination's rsync
            for hidden in _remote_words(option):
                inner = _refusal(hidden)
                if inner is not None:
                    problem = f"passes '{hidden}' to the destination's rsync, and {inner}"
                    break
        if problem is not None:
            raise ValueError(f"'{option}' {problem}")
    return options


def _refusal(option: str) -> str | None:
    """Why this one option may not be configured, or None."""
    if option.startswith(NEVER_OPTIONS):
        return "deletes files from the source and is never allowed"
    if (
        option.startswith(RUN_LEVEL_OPTIONS)
        or option.split("=", 1)[0] in RUN_LEVEL_ALIASES
        or _short_flags(option) & RUN_LEVEL_SHORT
    ):
        return "is decided per run and cannot be set here"
    return None


def _remote_words(option: str) -> list[str]:
    """The options this entry makes the destination's rsync run with, if any."""
    if option.startswith("--remote-option="):
        return [option.split("=", 1)[1]]
    if option.startswith("--rsync-path="):
        try:
            return [w for w in shlex.split(option.split("=", 1)[1]) if w.startswith("-")]
        except ValueError:
            return []
    if not option.startswith("--"):
        for index, letter in enumerate(option[1:], start=1):
            if letter in SHORT_WITH_VALUE:
                return [option[index + 1 :]] if letter == "M" else []
    return []


def _short_flags(option: str) -> set[str]:
    """The letters of a bundle such as -avz, up to one whose value fills the rest of the word."""
    if option.startswith("--"):
        return set()
    flags: set[str] = set()
    for letter in option[1:]:
        flags.add(letter)
        if letter in SHORT_WITH_VALUE:
            break
    return flags


class Ownership(StrEnum):
    """How owners and groups reach the destination."""

    OFF = "off"  # --no-owner --no-group: every file belongs to the destination user
    PRESERVE = "preserve"  # rsync's -a as is: kept only when the destination user is root
    FAKE_SUPER = "fake-super"  # stored in an extended attribute, for a destination user not root


def _ownership_off(value: Any) -> Any:
    """YAML reads a bare `off` as false; that is what the person wrote."""
    return Ownership.OFF if value is False else value


class RsyncConfig(StrictModel):
    options: list[str] = Field(default_factory=lambda: list(DEFAULT_RSYNC_OPTIONS))
    ownership: Ownership = Ownership.OFF
    extra_options: list[str] = Field(default_factory=list)
    excludes: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDES))

    @field_validator("options", "extra_options")
    @classmethod
    def valid_options(cls, value: list[str]) -> list[str]:
        return _check_options(value)

    @field_validator("ownership", mode="before")
    @classmethod
    def bare_off(cls, value: Any) -> Any:
        return _ownership_off(value)


class FolderConfig(StrictModel):
    source: str
    destination: str
    name: str = ""
    excludes: list[str] = Field(default_factory=list)
    extra_options: list[str] = Field(default_factory=list)
    # None follows rsync.ownership; a value tries another mode on one folder first
    ownership: Ownership | None = None
    allow_delete: bool = True
    # --delete on every run of this folder, the scheduled ones too
    mirror: bool = False
    enabled: bool = True

    @field_validator("source")
    @classmethod
    def source_is_absolute(cls, value: str) -> str:
        return _absolute_path(value, "source")

    @field_validator("destination")
    @classmethod
    def destination_is_absolute(cls, value: str) -> str:
        return _absolute_path(value, "destination")

    @field_validator("extra_options")
    @classmethod
    def valid_options(cls, value: list[str]) -> list[str]:
        return _check_options(value)

    @field_validator("ownership", mode="before")
    @classmethod
    def bare_off(cls, value: Any) -> Any:
        return _ownership_off(value)

    @model_validator(mode="after")
    def default_name_from_source(self) -> Self:
        if not self.name:
            self.name = PurePosixPath(self.source).name
        if not self.name:
            raise ValueError("name is required when source is '/'")
        if "/" in self.name or self.name.strip() != self.name:
            raise ValueError("name must not contain '/' or surrounding whitespace")
        return self

    @model_validator(mode="after")
    def mirror_needs_delete(self) -> Self:
        if self.mirror and not self.allow_delete:
            raise ValueError("mirror: true and allow_delete: false contradict each other")
        return self


def _shared_place(one: FolderConfig, other: FolderConfig) -> str | None:
    """How two folders reach into each other's backup, or None when they do not."""
    a, b = (PurePosixPath(folder.destination).parts[1:] for folder in (one, other))
    if a == b:
        return f"folders '{one.name}' and '{other.name}' both go to {one.destination}"
    inner, outer = (one, other) if len(a) > len(b) else (other, one)
    shorter = min(len(a), len(b))
    if a[:shorter] != b[:shorter]:
        return None
    return (
        f"folder '{inner.name}' goes to {inner.destination}, inside {outer.destination}, the "
        f"destination of folder '{outer.name}'"
    )


class TrueNASConfig(StrictModel):
    # The connection, from the environment only: TRUENAS_HOST, _API_KEY, _USERNAME, _VERIFY_TLS
    host: str | None = None
    api_key: SecretStr | None = None
    # The API key's user: with it the card logs in the current way, without it the older one
    username: str | None = None
    verify_tls: bool = False
    # How the card and /api/pool_status show it, from the file
    pool_aliases: dict[str, str] = Field(default_factory=dict)
    cache_seconds: int = Field(30, ge=0)

    @property
    def is_enabled(self) -> bool:
        """The card is on when there is a key to ask the NAS with."""
        return self.api_key is not None


class NotifyConfig(StrictModel):
    # The webhook, from the environment only (NOTIFY_URL); often carries the receiver's
    # token, so a secret like the API key
    url: SecretStr | None = None
    name: str = "remotebackups"
    unreachable_after: int = Field(3, ge=1)

    @field_validator("url")
    @classmethod
    def http_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return value


class UIConfig(StrictModel):
    dark_theme: bool = True
    # BCP 47 tag such as "es-ES" for dates in the UI; None uses the browser's own locale
    locale: str | None = None
    clock: Literal["24h", "12h"] = "24h"

    @field_validator("locale", mode="before")
    @classmethod
    def empty_means_browser_default(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value


class HistoryConfig(StrictModel):
    keep_days: int = Field(40, ge=1)
    max_log_bytes: int = Field(50 * MIB, ge=MIB)


class Config(StrictModel):
    # The instance's lock, from the environment only (ALLOW_DELETE): false means it never deletes
    allow_delete: bool = True
    remote: RemoteConfig = Field(default_factory=RemoteConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    rsync: RsyncConfig = Field(default_factory=RsyncConfig)
    folders: list[FolderConfig] = Field(default_factory=list)
    truenas: TrueNASConfig = Field(default_factory=TrueNASConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    history: HistoryConfig = Field(default_factory=HistoryConfig)
    # Paused from the UI until restart: not file keys, so private attributes set by the loader
    _paused: frozenset[str] = PrivateAttr(default=frozenset())
    _schedule_paused: bool = PrivateAttr(default=False)

    @model_validator(mode="after")
    def cross_checks(self) -> Self:
        seen: set[str] = set()
        for folder in self.folders:
            if folder.name in seen:
                raise ValueError(f"folder name '{folder.name}' is used more than once")
            seen.add(folder.name)
            # A folder's own allow_delete: true is only overruled by the lock; mirror demands
            # what the lock forbids, so the two cannot stand together
            if folder.mirror and not self.allow_delete:
                raise ValueError(
                    f"folder '{folder.name}' has mirror: true, but this instance never deletes "
                    "(ALLOW_DELETE=false)"
                )
        # Disabled folders too: their backup is still there to lose
        for one, other in combinations(self.folders, 2):
            clash = _shared_place(one, other)
            if clash is not None:
                raise ValueError(
                    f"{clash}: give each folder a destination of its own, or deleting for one "
                    "would delete the backup of the other"
                )
        if self.enabled_folders:
            missing = [
                variable
                for key, variable in (("host", "REMOTE_HOST"), ("user", "REMOTE_USER"))
                if getattr(self.remote, key) is None
            ]
            if missing:
                needed = "are" if len(missing) > 1 else "is"
                raise ValueError(f"{' and '.join(missing)} {needed} required to back up folders")
        return self

    @property
    def enabled_folders(self) -> list[FolderConfig]:
        """The folders a run covers: enabled in the file and not paused from the UI."""
        return [f for f in self.folders if f.enabled and f.name not in self._paused]

    @property
    def paused_folders(self) -> frozenset[str]:
        return self._paused

    def set_paused(self, names: Iterable[str]) -> None:
        """Remember which folders the UI paused; names the file no longer has are dropped."""
        known = {folder.name for folder in self.folders}
        self._paused = frozenset(name for name in names if name in known)

    @property
    def schedule_paused(self) -> bool:
        """True while scheduled runs are skipped because the UI paused the schedule."""
        return self._schedule_paused

    def set_schedule_paused(self, paused: bool) -> None:
        self._schedule_paused = paused
