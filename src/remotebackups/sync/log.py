"""The per-run log file: rsync output plus the engine's own tagged lines.

Every line written while a folder is copied starts with that folder's name, so a line can be
told apart, and one folder picked out with `grep '^documents | '`.
"""

import contextlib
import errno
import logging
import os
from collections.abc import Callable
from datetime import datetime
from io import FileIO
from pathlib import Path

logger = logging.getLogger(__name__)

CAP_MESSAGE = "Log cap reached; further rsync output is counted but not stored"


class RunLog:
    """Append-only writer with a byte cap on rsync output.

    A line the disk does not take is counted and left out: a full disk costs the log, never
    the copy it is about.
    """

    def __init__(self, path: Path, max_bytes: int, now: Callable[[], datetime]) -> None:
        self.path = path
        self._max_bytes = max_bytes
        self._now = now
        self._size = 0
        self._capped = False
        self._failing = False
        self.lines_dropped = 0
        # The folder being copied, set by the engine; None for the lines of the run itself
        self.folder: str | None = None
        self._file: FileIO | None = None

    def event(self, level: str, message: str) -> None:
        """An engine line: `2026-10-29 14:00:00 [INFO] message`. Never dropped by the cap."""
        stamp = self._now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self._write(f"{stamp} [{level}] {message}\n", bypass_cap=True)

    def output(self, line: str) -> None:
        """A raw rsync line. Subject to the cap."""
        self._write(line.rstrip("\n") + "\n", bypass_cap=False)

    def close(self) -> None:
        if self._file is not None:
            with contextlib.suppress(OSError):
                self._file.close()

    def _write(self, text: str, *, bypass_cap: bool) -> None:
        if self.folder is not None:
            text = f"{self.folder} | {text}"
        encoded = text.encode("utf-8")
        if not bypass_cap and self._size + len(encoded) > self._max_bytes:
            self.lines_dropped += 1
            if not self._capped:
                self._capped = True
                self.event("WARN", CAP_MESSAGE)
            return
        if not self._append(encoded):
            self.lines_dropped += 1

    def _append(self, line: bytes) -> bool:
        """Put one line on the disk, whole or not at all."""
        try:
            # Unbuffered: a line the disk refused must not come back with a later one
            file = self._file = self._file or self.path.open("ab", buffering=0)
            if file.write(line) < len(line):
                file.truncate(self._size)
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        except OSError as exc:
            if not self._failing:
                self._failing = True
                logger.error("The run goes on, but its log cannot be written: %s", exc)
            return False
        self._size += len(line)
        return True
