"""Run records on disk: one `<id>.json` and one `<id>.log` per run under /config/runs."""

import logging
import secrets
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from remotebackups.clock import Clock
from remotebackups.sync.models import FolderStatus, RunOutcome, RunRecord

logger = logging.getLogger(__name__)

ABORTED_LINE = "[ERROR] Run aborted: the application stopped while this run was in progress"


class RunHistory:
    def __init__(self, runs_dir: Path, clock: Clock) -> None:
        self._dir = runs_dir
        self._clock = clock
        # Records the disk did not take, by id: read from here, and written with the next save
        self._unwritten: dict[str, RunRecord] = {}

    def new_run_id(self) -> str:
        """Sortable by time, unique within a second."""
        return f"{self._clock.now():%Y%m%dT%H%M%SZ}-{secrets.token_hex(2)}"

    def record_path(self, run_id: str) -> Path:
        return self._dir / f"{run_id}.json"

    def log_path(self, run_id: str) -> Path:
        return self._dir / f"{run_id}.log"

    def save(self, record: RunRecord) -> None:
        """Write the record, and those that are still waiting. Never raises for the disk: a
        full one costs the history until there is room again, not the run it is about."""
        had_trouble = bool(self._unwritten)
        self._unwritten[record.id] = record
        problem: OSError | None = None
        for waiting in list(self._unwritten.values()):
            try:
                self._write(waiting)
            except OSError as exc:
                problem = exc
            else:
                del self._unwritten[waiting.id]
        if problem is not None and not had_trouble:
            logger.error("The run history cannot be written and is kept in memory: %s", problem)
        elif problem is None and had_trouble:
            logger.info("The run history can be written again")

    def get(self, run_id: str) -> RunRecord | None:
        if run_id in self._unwritten:
            return self._unwritten[run_id]
        path = self.record_path(run_id)
        if not path.is_file():
            return None
        return RunRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def count(self) -> int:
        """How many runs the history holds."""
        return len(self._ids())

    def list_runs(self, limit: int | None = None, offset: int = 0) -> list[RunRecord]:
        """Newest first; `offset` skips that many of the newest, for the page after the first."""
        ids = self._ids()[offset:]
        if limit is not None:
            ids = ids[:limit]
        records = []
        for run_id in ids:
            record = self._read(run_id)
            if record is None:
                logger.warning("Ignoring unreadable run record %s", self.record_path(run_id))
            else:
                records.append(record)
        return records

    def last(self) -> RunRecord | None:
        records = self.list_runs(limit=1)
        return records[0] if records else None

    def newest(self, wanted: Callable[[RunRecord], bool]) -> RunRecord | None:
        """The newest run that `wanted` accepts. Read newest first and stopped at the first
        hit, since the page and the health check ask every few seconds."""
        for run_id in self._ids():
            record = self._read(run_id)
            if record is not None and wanted(record):
                return record
        return None

    def last_good(self) -> RunRecord | None:
        """The newest run that really copied and ended with no failed folder.

        A dry run copies nothing, and neither does a run without a folder, as when all of them
        are paused. A stopped or aborted run did not finish. Warnings do not count against one.
        """
        return self.newest(
            lambda run: (
                run.outcome is RunOutcome.COMPLETED and not run.dry_run and bool(run.folders)
            )
        )

    def prune(self, keep_days: int) -> int:
        """Delete runs older than `keep_days`. Returns how many were removed.

        The caller passes the value its configuration has now, so a changed
        history.keep_days applies at the next run instead of at the next restart.
        """
        cutoff = self._clock.now() - timedelta(days=keep_days)
        removed = 0
        try:
            for record in self.list_runs():
                if record.started_at < cutoff:
                    self._unwritten.pop(record.id, None)
                    self.record_path(record.id).unlink(missing_ok=True)
                    self.log_path(record.id).unlink(missing_ok=True)
                    removed += 1
        except OSError as exc:
            logger.warning("Old runs cannot be deleted: %s", exc)
        if removed:
            logger.info("Pruned %d run(s) older than %d days", removed, keep_days)
        return removed

    def clear(self) -> int:
        self._unwritten.clear()
        removed = 0
        for path in list(self._dir.glob("*.json")) + list(self._dir.glob("*.log")):
            path.unlink(missing_ok=True)
            removed += 1
        return removed

    def reconcile_unfinished(self) -> list[RunRecord]:
        """Runs still marked running were cut short by a crash; close them as aborted."""
        now = self._clock.now()
        aborted = []
        for record in self.list_runs():
            if record.outcome is not RunOutcome.RUNNING:
                continue
            record.outcome = RunOutcome.ABORTED
            record.finished_at = now
            record.reason = "application stopped mid-run"
            for folder in record.folders:
                if folder.status in (FolderStatus.RUNNING, FolderStatus.PENDING):
                    folder.status = FolderStatus.SKIPPED
                    folder.message = "application stopped before this folder finished"
                    folder.finished_at = folder.finished_at or now
            self.save(record)
            try:
                with self.log_path(record.id).open("a", encoding="utf-8") as log:
                    log.write(f"{now.astimezone():%Y-%m-%d %H:%M:%S} {ABORTED_LINE}\n")
            except OSError as exc:
                # The start goes on without this line: the record says the same
                logger.warning("The log of run %s cannot be closed: %s", record.id, exc)
            logger.error("Run %s was aborted by an application stop", record.id)
            aborted.append(record)
        return aborted

    def _ids(self) -> list[str]:
        """The id of every run, newest first."""
        on_disk = {path.stem for path in self._dir.glob("*.json")}
        return sorted(on_disk | self._unwritten.keys(), reverse=True)

    def _read(self, run_id: str) -> RunRecord | None:
        """The record, or None when its file holds none."""
        if run_id in self._unwritten:
            return self._unwritten[run_id]
        try:
            text = self.record_path(run_id).read_text(encoding="utf-8")
            return RunRecord.model_validate_json(text)
        except ValueError:
            return None

    def _write(self, record: RunRecord) -> None:
        target = self.record_path(record.id)
        tmp = target.with_suffix(".json.tmp")
        try:
            tmp.write_text(record.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(target)
        except OSError:
            # Half a record would only take the room that is missing
            tmp.unlink(missing_ok=True)
            raise
