import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remotebackups.cli import main
from remotebackups.paths import ConfigPaths
from remotebackups.sync import RunHistory, RunOutcome, RunRecord, RunTrigger, try_run_lock
from tests.fakes.clock import FakeClock
from tests.fakes.control import FakeBinaries

pytestmark = pytest.mark.usefixtures("fake_bin", "ssh_key")


@pytest.fixture
def configured(paths: ConfigPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    source = tmp_path / "data" / "docs"
    source.mkdir(parents=True)
    (source / "notes.txt").write_text("notes\n")
    monkeypatch.setenv("REMOTE_HOST", "10.0.0.9")
    monkeypatch.setenv("REMOTE_USER", "backup")
    paths.config_file.write_text(
        f"folders:\n  - source: {source}\n    destination: /mnt/backup/docs\n"
    )
    return source


def test_run_once_completes_and_prints_a_summary(
    configured: Path, paths: ConfigPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run-once"]) == 0

    out = capsys.readouterr().out
    assert "started; log:" in out
    assert "  docs: ok" in out
    assert out.rstrip().endswith("Outcome: completed")
    assert len(list(paths.runs_dir.glob("*.json"))) == 1


def test_run_once_exit_code_reflects_a_failed_folder(
    configured: Path, fake_bin: FakeBinaries, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_bin.configure(rsync_mode="exit:23")
    assert main(["run-once", "--delete"]) == 1
    assert "docs: failed (rsync exit 23" in capsys.readouterr().out


def test_run_once_dry_run(
    configured: Path, fake_bin: FakeBinaries, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file), rsync_deleted="2")
    assert main(["run-once", "--dry-run"]) == 0
    assert "--dry-run" in json.loads(args_file.read_text().splitlines()[0])
    out = capsys.readouterr().out.splitlines()
    assert out[-3:] == [
        "Dry run: docs: 3 files would be sent, 2 deleted",
        "Dry run total: 3 files would be sent, 2 deleted",
        "Outcome: completed",
    ]


def test_run_once_without_dry_run_prints_no_counts(
    configured: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run-once"]) == 0
    assert "Dry run" not in capsys.readouterr().out


def test_run_once_unknown_folder(configured: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run-once", "--folder", "nope"]) == 2
    assert "unknown or disabled folder(s): nope" in capsys.readouterr().err


def test_run_once_beside_an_active_run_is_refused_and_leaves_that_run_alone(
    configured: Path, paths: ConfigPaths, clock: FakeClock, capsys: pytest.CaptureFixture[str]
) -> None:
    # The service's run in progress: its record says running and it holds the lock
    history = RunHistory(paths.runs_dir, clock)
    live = RunRecord(
        id=history.new_run_id(),
        trigger=RunTrigger.SCHEDULED,
        delete=False,
        started_at=datetime.now(UTC),
    )
    history.save(live)
    history.log_path(live.id).write_text("started\n")
    lock = try_run_lock(paths.runs_dir)
    assert lock is not None
    try:
        assert main(["run-once"]) == 1
    finally:
        lock.close()

    assert "Not started: another run is active" in capsys.readouterr().err
    still = history.get(live.id)
    assert still is not None and still.outcome is RunOutcome.RUNNING
    assert history.log_path(live.id).read_text() == "started\n"
    assert [r.id for r in history.list_runs()] == [live.id], "nothing new was recorded"


def test_run_once_with_vanished_files_ends_clean_and_says_warning(
    configured: Path, fake_bin: FakeBinaries, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_bin.configure(rsync_mode="exit:24")
    assert main(["run-once"]) == 0, "a warning is not a failed run"
    out = capsys.readouterr().out
    assert "  docs: warning (files vanished while they were copied, in both tries" in out
    assert out.rstrip().endswith("Outcome: completed")


def test_run_once_with_delete_is_refused_on_a_locked_instance(
    configured: Path,
    paths: ConfigPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ALLOW_DELETE", "false")

    assert main(["run-once", "--delete"]) == 2
    err = capsys.readouterr().err
    assert "this instance never deletes (ALLOW_DELETE=false); start the run without --delete" in err
    assert list(paths.runs_dir.glob("*.json")) == [], "no run was recorded"

    assert main(["run-once"]) == 0
    assert main(["check-config"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("never deletes (ALLOW_DELETE=false)")


def test_a_dry_run_that_never_started_prints_no_total(
    configured: Path, paths: ConfigPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    """ "0 files would be sent" after a run that could not start would read as "all is copied"."""
    paths.default_ssh_key.unlink()

    assert main(["run-once", "--dry-run"]) == 1

    out = capsys.readouterr().out
    assert "Outcome: failed" in out
    assert "Dry run" not in out
