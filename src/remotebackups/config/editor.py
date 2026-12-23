"""Change `config.yaml` from the page: read it as a form, check a save, write it in one piece.

The file stays the one source: this module reads and writes that file and keeps nothing else.
A save is checked by the very function that reads the file at start (`config_from_text`), on
the exact text that is about to be written, so a file that would be refused is never written.
The write is a temporary file, a sync and a rename, and the file before it is kept as
`config.yaml.bak`. A save rewrites the whole file: comments a person wrote into it are lost.

The rsync options are the one part of the file a save may not change. An option can make
rsync read or write any file the container reaches, or run a command on the destination,
which is more than a login to the page should be worth; they are changed in the file by hand.
"""

import hashlib
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from remotebackups.config.env import EnvSettings
from remotebackups.config.loader import ConfigError, config_from_text, decoded, split_homes
from remotebackups.config.schema import Config
from remotebackups.paths import ConfigPaths

FILE_MODE = 0o644
BACKUP_SUFFIX = ".bak"
NOT_FROM_THE_PAGE = (
    "rsync options are not changed from the page, since an option can read and write other "
    "files; edit config.yaml by hand"
)
HEADER = (
    "# Written by the page of remotebackups on {when}. The file as it was before this save\n"
    "# is beside it, as config.yaml.bak. Keys left out have their default:\n"
    "# `remotebackups print-example-config` shows every key.\n"
)


class SettingsConflictError(Exception):
    """config.yaml is no longer the file the form was loaded from."""

    def __init__(self) -> None:
        super().__init__(
            "config.yaml changed since this form was loaded, so nothing was saved; load the "
            "settings again and repeat your change"
        )


@dataclass(frozen=True)
class SettingsState:
    # A fingerprint of the file the values were read from; a save must name it
    base: str
    # Every key the file may hold, with its default where the file says nothing
    values: dict[str, Any]
    # The other home, shown and never changed here: variable -> value, secrets masked
    environment: dict[str, Any]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SettingsEditor:
    def __init__(
        self, paths: ConfigPaths, env: EnvSettings, now: Callable[[], datetime] = _utc_now
    ) -> None:
        self._file = paths.config_file
        self._env = env
        self._now = now

    def read(self) -> SettingsState:
        """The file as the form shows it. Raises ConfigError while the file is invalid: it
        must be mended by hand before the page can change it."""
        content = self._content()
        return self._state(content, self._check(decoded(content, str(self._file))))

    def save(self, base: str, values: dict[str, Any]) -> tuple[SettingsState, list[str]]:
        """Write `values` as the new config.yaml; returns the new state and the names of what
        changed, for the log. Raises SettingsConflictError when the file is not the one the
        form was loaded from, and ConfigError, with nothing written, when the result would be
        refused at start or would change an rsync option. A save that changes nothing writes
        nothing, so the file and the copy kept beside it stay as they are."""
        content = self._content()
        if fingerprint(content) != base:
            raise SettingsConflictError
        before = self._check(decoded(content, str(self._file)))
        asked = config_from_text(yaml.safe_dump(values), self._env, "the settings")
        locked = changed_options(before, asked)
        if locked:
            raise ConfigError([f"{name}: {NOT_FROM_THE_PAGE}" for name in locked])
        in_file, _ = split_homes(asked, redact=True, minimal=True)
        text = HEADER.format(when=f"{self._now():%Y-%m-%d %H:%M} UTC") + yaml.safe_dump(
            in_file, sort_keys=False, allow_unicode=True
        )
        # The text itself is checked, not only the values it was made from
        after = self._check(text)
        changed = changed_names(before, after)
        if not changed:
            return self._state(content, before), []
        mode = stat.S_IMODE(self._file.stat().st_mode) if self._file.exists() else FILE_MODE
        # Looked at once more, right before it is replaced: an edit by hand that came in
        # while this save was being checked must not be written over
        if self._content() != content:
            raise SettingsConflictError
        if content:
            _replace(self._file.with_name(self._file.name + BACKUP_SUFFIX), content, mode)
        new_content = text.encode("utf-8")
        _replace(self._file, new_content, mode)
        return self._state(new_content, after), changed

    def _content(self) -> bytes:
        return self._file.read_bytes() if self._file.exists() else b""

    def _check(self, text: str) -> Config:
        return config_from_text(text, self._env, str(self._file))

    @staticmethod
    def _state(content: bytes, config: Config) -> SettingsState:
        in_file, environment = split_homes(config, redact=True)
        return SettingsState(base=fingerprint(content), values=in_file, environment=environment)


def fingerprint(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def changed_options(before: Config, after: Config) -> list[str]:
    """The rsync options a save would change, by name. A folder is known by its name, so a
    new or renamed folder may only come without options of its own."""
    names = [
        f"rsync.{key}"
        for key in ("options", "extra_options")
        if getattr(before.rsync, key) != getattr(after.rsync, key)
    ]
    was = {folder.name: folder.extra_options for folder in before.folders}
    names += [
        f"folders[{folder.name}].extra_options"
        for folder in after.folders
        if folder.extra_options != was.get(folder.name, [])
    ]
    return names


def changed_names(before: Config, after: Config) -> list[str]:
    """Which settings a save changed: names only, never values, as the log wants them."""
    old, _ = split_homes(before, redact=True)
    new, _ = split_homes(after, redact=True)
    names: list[str] = []
    for section in new:
        if section == "folders":
            continue
        names += [
            f"{section}.{key}" for key, value in new[section].items() if old[section][key] != value
        ]
    was = {folder["name"]: folder for folder in old["folders"]}
    now = {folder["name"]: folder for folder in new["folders"]}
    names += [f"folders[-{name}]" for name in was if name not in now]
    for name, folder in now.items():
        if name not in was:
            names.append(f"folders[+{name}]")
        else:
            names += [f"folders[{name}].{key}" for key in folder if was[name][key] != folder[key]]
    if not names and [f["name"] for f in old["folders"]] != [f["name"] for f in new["folders"]]:
        names.append("folders (their order)")
    return names


def _replace(path: Path, content: bytes, mode: int) -> None:
    """Swap the file in whole: a reader sees the old file or the new one, never half of one,
    also when the machine loses power in the middle."""
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.chmod(mode)
        tmp.replace(path)
    except OSError:
        # A full disk leaves half a file here: take it away, the real file was not touched
        tmp.unlink(missing_ok=True)
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
