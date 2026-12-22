"""The per-run log file: rsync output plus the engine's own tagged lines.

Every line written while a folder is copied starts with that folder's name, so a line can be
told apart, and one folder picked out with `grep '^documents | '`.
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

CAP_MESSAGE = "Log cap reached; further rsync output is counted but not stored"


class RunLog:
    """Append-only, line-buffered writer with a byte cap on rsync output."""

    def __init__(self, path: Path, max_bytes: int, now: Callable[[], datetime]) -> None:
        self.path = path
        self._max_bytes = max_bytes
        self._now = now
        self._size = 0
        self._capped = False
        self.lines_dropped = 0
        # The folder being copied, set by the engine; None for the lines of the run itself
        self.folder: str | None = None
        self._file = path.open("a", encoding="utf-8", buffering=1)

    def event(self, level: str, message: str) -> None:
        """An engine line: `2026-10-29 14:00:00 [INFO] message`. Never dropped by the cap."""
        stamp = self._now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self._write(f"{stamp} [{level}] {message}\n", bypass_cap=True)

    def output(self, line: str) -> None:
        """A raw rsync line. Subject to the cap."""
        self._write(line.rstrip("\n") + "\n", bypass_cap=False)

    def close(self) -> None:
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
        self._file.write(text)
        self._size += len(encoded)
