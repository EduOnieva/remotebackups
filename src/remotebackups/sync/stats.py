"""Parse the `--stats` block rsync prints at the end of a transfer."""

import re
from collections.abc import Iterable

from remotebackups.sync.models import FolderStatus, RsyncStats, RunRecord

# rsync localises nothing but does insert thousands separators ("1,234,567")
_NUMBER = r"([\d,]+)"
_PATTERNS: dict[str, re.Pattern[str]] = {
    "files_total": re.compile(rf"^Number of files: {_NUMBER}"),
    "files_created": re.compile(rf"^Number of created files: {_NUMBER}"),
    "files_deleted": re.compile(rf"^Number of deleted files: {_NUMBER}"),
    # 3.1+ says "regular files transferred", older versions "files transferred"
    "files_transferred": re.compile(rf"^Number of (?:regular )?files transferred: {_NUMBER}"),
    "total_size": re.compile(rf"^Total file size: {_NUMBER} bytes"),
    "bytes_sent": re.compile(rf"^Total bytes sent: {_NUMBER}"),
    "bytes_received": re.compile(rf"^Total bytes received: {_NUMBER}"),
}
_SPEEDUP = re.compile(r"speedup is ([\d.,]+)")


def parse_stats(lines: Iterable[str]) -> RsyncStats | None:
    """The stats found in `lines`, or None when rsync never printed a stats block."""
    values: dict[str, int] = {}
    speedup: float | None = None
    for raw in lines:
        line = raw.strip()
        for field, pattern in _PATTERNS.items():
            match = pattern.match(line)
            if match:
                values[field] = int(match.group(1).replace(",", ""))
                break
        else:
            match = _SPEEDUP.search(line)
            if match:
                speedup = float(match.group(1).replace(",", ""))
    if not values:
        return None
    return RsyncStats(**values, speedup=speedup)


def dry_run_counts(record: RunRecord) -> list[str]:
    """What a dry run would do: one line per folder that rsync looked at, then the total.

    "Sent" is rsync's count of regular files it would transfer; "deleted" counts files and
    directories together. A folder whose rsync never printed its summary has no count.
    """
    lines: list[str] = []
    sent = deleted = 0
    for folder in record.folders:
        if folder.status in (FolderStatus.PENDING, FolderStatus.SKIPPED):
            continue
        if folder.stats is None:
            lines.append(f"Dry run: {folder.name}: no count, rsync did not reach its summary")
            continue
        sent += folder.stats.files_transferred
        deleted += folder.stats.files_deleted
        counts = _would(folder.stats.files_transferred, folder.stats.files_deleted)
        lines.append(f"Dry run: {folder.name}: {counts}")
    lines.append(f"Dry run total: {_would(sent, deleted)}")
    return lines


def _would(sent: int, deleted: int) -> str:
    return f"{sent} file{'' if sent == 1 else 's'} would be sent, {deleted} deleted"


def add_tries(first: RsyncStats | None, second: RsyncStats | None) -> RsyncStats | None:
    """The stats of a folder that was tried twice: what both tries moved, the second's totals."""
    if first is None or second is None:
        return second or first
    moved = ("files_transferred", "files_created", "files_deleted", "bytes_sent", "bytes_received")
    return second.model_copy(
        update={name: getattr(first, name) + getattr(second, name) for name in moved}
    )
