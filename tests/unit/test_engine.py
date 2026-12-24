import asyncio
import errno
import fcntl
import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from remotebackups.config import EnvSettings, load_config
from remotebackups.config.editor import SettingsEditor
from remotebackups.config.schema import Config
from remotebackups.paths import ConfigPaths
from remotebackups.sync import (
    DeleteNotAllowedError,
    FolderStatus,
    RunAlreadyActiveError,
    RunHistory,
    RunOptions,
    RunOutcome,
    RunRecord,
    RunState,
    RunTrigger,
    SyncEngine,
    UnknownFolderError,
    try_run_lock,
)
from remotebackups.sync.command import RsyncCommand
from remotebackups.sync.log import RunLog
from remotebackups.sync.models import RsyncStats
from remotebackups.sync.ssh import SshRuntime, SshSetup
from tests.fakes.clock import FakeClock
from tests.fakes.control import FakeBinaries

pytestmark = pytest.mark.usefixtures("fake_bin", "ssh_key")


@pytest.fixture
def history(paths: ConfigPaths, clock: FakeClock) -> RunHistory:
    return RunHistory(paths.runs_dir, clock)


@pytest.fixture
def engine(
    paths: ConfigPaths, history: RunHistory, clock: FakeClock, make_config: Callable[..., Config]
) -> SyncEngine:
    config = make_config()
    return SyncEngine(lambda: config, paths, history, clock, grace_seconds=2)


async def test_successful_run(
    engine: SyncEngine,
    history: RunHistory,
    paths: ConfigPaths,
    fake_bin: FakeBinaries,
    tmp_path: Path,
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))

    started = await engine.start(RunTrigger.MANUAL, RunOptions())
    assert state_of(engine) is RunState.RUNNING
    assert engine.current is started
    record = await engine.wait()

    assert record is not None
    assert record.outcome is RunOutcome.COMPLETED
    assert [f.status for f in record.folders] == [FolderStatus.OK, FolderStatus.OK]
    assert record.files_transferred == 6
    assert record.bytes_sent == 25_000
    assert record.duration_s == 0
    assert state_of(engine) is RunState.IDLE
    assert history.get(record.id) == record

    log = history.log_path(record.id).read_text()
    assert "[INFO] Folder docs:" in log
    assert "sending incremental file list" in log
    assert "outcome=completed ok=2 failed=0" in log
    # Every line of a folder starts with its name; the run's own lines carry none
    lines = log.splitlines()
    assert "docs | sending incremental file list" in lines
    assert "photos | file0.bin" in lines
    named = [line.split(" | ", 1)[0] for line in lines if " | " in line]
    assert named[: len(named) // 2] == ["docs"] * (len(named) // 2)
    assert named[len(named) // 2 :] == ["photos"] * (len(named) // 2)
    assert " [INFO] Run " in lines[0] and not lines[0].startswith(("docs", "photos"))
    assert " [INFO] Run " in lines[-1] and not lines[-1].startswith(("docs", "photos"))

    calls = [json.loads(line) for line in args_file.read_text().splitlines()]
    assert len(calls) == 2
    assert calls[0][-1] == "backup@10.0.0.9:/mnt/backup/docs/"
    assert "--no-owner" in calls[0]
    assert "--delete" not in calls[0]
    assert not any(a.startswith("--timeout") for a in calls[0])


async def test_scheduled_run_passes_delete_and_timeout(
    engine: SyncEngine, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))
    fill_sources(tmp_path)

    await engine.start(RunTrigger.SCHEDULED, RunOptions(delete=True, rsync_timeout=3600))
    record = await engine.wait()

    assert record is not None and record.trigger is RunTrigger.SCHEDULED and record.delete
    argv = json.loads(args_file.read_text().splitlines()[0])
    assert "--delete" in argv
    assert "--timeout=3600" in argv


def fill_sources(tmp_path: Path) -> None:
    """make_config's sources start empty; a real one holds files."""
    for source in (tmp_path / "data").iterdir():
        (source / "file.txt").write_text("content\n")


async def test_delete_run_refuses_a_folder_whose_source_is_empty(
    engine: SyncEngine, history: RunHistory, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))
    (tmp_path / "data" / "photos" / "img.jpg").write_text("jpeg\n")  # docs stays empty

    await engine.start(RunTrigger.MANUAL, RunOptions(delete=True))
    record = await engine.wait()

    assert record is not None
    assert record.outcome is RunOutcome.COMPLETED_WITH_ERRORS
    docs, photos = record.folders
    assert docs.status is FolderStatus.FAILED
    assert docs.message is not None and docs.message.startswith("source directory is empty")
    assert photos.status is FolderStatus.OK
    calls = [json.loads(line) for line in args_file.read_text().splitlines()]
    assert [c[-1] for c in calls] == ["backup@10.0.0.9:/mnt/backup/photos/"]
    assert (
        "[ERROR] Folder docs: source directory is empty" in history.log_path(record.id).read_text()
    )


@pytest.mark.parametrize(
    "options", [RunOptions(), RunOptions(delete=True, dry_run=True)], ids=["no-delete", "dry-run"]
)
async def test_an_empty_source_is_copied_when_nothing_can_be_deleted(
    engine: SyncEngine, fake_bin: FakeBinaries, tmp_path: Path, options: RunOptions
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))

    await engine.start(RunTrigger.MANUAL, options)
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED
    assert len(args_file.read_text().splitlines()) == 2


async def test_dry_run_is_passed_to_rsync_and_recorded(
    engine: SyncEngine, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))

    await engine.start(RunTrigger.MANUAL, RunOptions(dry_run=True, folders=["docs"]))
    record = await engine.wait()

    assert record is not None and record.dry_run
    assert "--dry-run" in json.loads(args_file.read_text().splitlines()[0])


async def test_a_dry_run_ends_with_a_count_per_folder_and_a_total(
    engine: SyncEngine, history: RunHistory, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_deleted="4")

    await engine.start(RunTrigger.MANUAL, RunOptions(dry_run=True, delete=True))
    record = await engine.wait()

    assert record is not None and record.files_deleted == 8
    lines = history.log_path(record.id).read_text().splitlines()
    # After the last folder and before the run's last line, as lines of the run itself
    assert [line.split("] ", 1)[1] for line in lines[-4:-1]] == [
        "Dry run: docs: 3 files would be sent, 4 deleted",
        "Dry run: photos: 3 files would be sent, 4 deleted",
        "Dry run total: 6 files would be sent, 8 deleted",
    ]
    assert not any(line.startswith(("docs |", "photos |")) for line in lines[-4:])
    assert "outcome=completed" in lines[-1]


async def test_a_real_run_has_no_dry_run_lines(engine: SyncEngine, history: RunHistory) -> None:
    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()
    assert record is not None
    assert "Dry run" not in history.log_path(record.id).read_text()


async def test_partial_failure_is_completed_with_errors(
    engine: SyncEngine, history: RunHistory, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_mode="exit:23")
    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"]))
    record = await engine.wait()

    assert record is not None
    assert record.outcome is RunOutcome.FAILED, "every selected folder failed"
    docs = record.folders[0]
    assert docs.status is FolderStatus.FAILED
    assert docs.exit_code == 23
    assert (
        docs.message
        == "rsync exit 23: partial transfer due to error (see rsync's messages in the run's log)"
    )
    assert docs.stats is not None and docs.stats.files_transferred == 3
    assert "[ERROR] Folder docs: rsync exit 23" in history.log_path(record.id).read_text()


async def test_one_failed_folder_out_of_two(
    paths: ConfigPaths, history: RunHistory, clock: FakeClock, make_config: Callable[..., Config]
) -> None:
    config = make_config()
    Path(config.folders[1].source).rmdir()  # photos no longer exists inside the "container"
    engine = SyncEngine(lambda: config, paths, history, clock)

    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()

    assert record is not None
    assert record.outcome is RunOutcome.COMPLETED_WITH_ERRORS
    assert record.folders[1].status is FolderStatus.FAILED
    assert record.folders[1].message == "source directory not found inside the container"
    assert record.folders_failed == 1


async def test_cancel_stops_the_current_folder_and_skips_the_rest(
    engine: SyncEngine, history: RunHistory, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_mode="hang")
    await engine.start(RunTrigger.MANUAL, RunOptions())
    await _wait_for(
        lambda: engine.current is not None and engine.current.current_folder is not None
    )
    await asyncio.sleep(0.3)  # let the fake print something

    record = await engine.cancel("user")
    assert state_of(engine) is RunState.IDLE, "cancel returns once the run has been closed"

    assert record is not None
    assert record.outcome is RunOutcome.CANCELLED
    assert record.reason == "user"
    assert record.folders[0].status is FolderStatus.CANCELLED
    assert record.folders[0].exit_code == 20
    assert record.folders[0].message == "interrupted by stop (user); rsync exit 20"
    assert record.folders[1].status is FolderStatus.SKIPPED
    assert record.folders[1].message == "run cancelled (user)"
    assert record.folders_failed == 0, "a stopped transfer is not an error"
    assert engine.state is RunState.IDLE
    log = history.log_path(record.id).read_text()
    assert "[WARN] Folder docs: interrupted by stop" in log


async def test_second_start_is_refused_while_running(
    engine: SyncEngine, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_mode="hang")
    first = await engine.start(RunTrigger.MANUAL, RunOptions())
    with pytest.raises(RunAlreadyActiveError) as exc:
        await engine.start(RunTrigger.SCHEDULED, RunOptions())
    assert exc.value.run_id == first.id
    await engine.cancel("test")
    await engine.wait()


async def test_paused_folder_is_skipped_and_cannot_be_named(
    paths: ConfigPaths, history: RunHistory, clock: FakeClock, make_config: Callable[..., Config]
) -> None:
    config = make_config()
    config.set_paused(["photos"])
    engine = SyncEngine(lambda: config, paths, history, clock)

    with pytest.raises(UnknownFolderError):
        await engine.start(RunTrigger.MANUAL, RunOptions(folders=["photos"]))
    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()

    assert record is not None and [f.name for f in record.folders] == ["docs"]
    assert "folders=1 paused=photos" in history.log_path(record.id).read_text()


async def test_unknown_folder_names_are_rejected_before_anything_starts(engine: SyncEngine) -> None:
    with pytest.raises(UnknownFolderError, match="unknown or disabled folder\\(s\\): nope"):
        await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs", "nope"]))
    assert engine.state is RunState.IDLE


async def test_folder_subset_runs_in_the_requested_order(
    engine: SyncEngine, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))
    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["photos"]))
    record = await engine.wait()
    assert record is not None and [f.name for f in record.folders] == ["photos"]
    assert len(args_file.read_text().splitlines()) == 1


async def test_ssh_problem_fails_the_run_before_any_folder(
    engine: SyncEngine, history: RunHistory, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(ssh_keygen_mode="passphrase")
    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()

    assert record is not None
    assert record.outcome is RunOutcome.FAILED
    assert record.reason is not None and "passphrase-protected" in record.reason
    assert all(f.status is FolderStatus.SKIPPED for f in record.folders)
    assert "[ERROR] SSH key" in history.log_path(record.id).read_text()


async def test_lock_held_by_another_process_fails_the_run(
    engine: SyncEngine, paths: ConfigPaths
) -> None:
    other = (paths.runs_dir / ".lock").open("a")
    fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        await engine.start(RunTrigger.MANUAL, RunOptions())
        record = await engine.wait()
    finally:
        other.close()

    assert record is not None
    assert record.outcome is RunOutcome.FAILED
    assert record.reason == "another process holds the run lock; is run-once active?"


async def test_retention_follows_the_configuration_of_each_run(
    paths: ConfigPaths, history: RunHistory, clock: FakeClock, make_config: Callable[..., Config]
) -> None:
    configs = [make_config(history={"keep_days": 40})]
    engine = SyncEngine(lambda: configs[-1], paths, history, clock)
    ten_days_old = RunRecord(
        id=history.new_run_id(),
        trigger=RunTrigger.SCHEDULED,
        delete=False,
        started_at=clock.now() - timedelta(days=10),
        outcome=RunOutcome.COMPLETED,
    )
    history.save(ten_days_old)
    history.log_path(ten_days_old.id).write_text("log\n")

    clock.advance(60)
    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"]))
    await engine.wait()
    assert history.get(ten_days_old.id) is not None, "inside the 40 days this run was given"

    # config.yaml now says 7 days: the next run applies it, no restart in between
    configs.append(make_config(history={"keep_days": 7}))
    clock.advance(60)
    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"]))
    await engine.wait()
    assert history.get(ten_days_old.id) is None
    assert not history.log_path(ten_days_old.id).exists()


async def test_a_stop_in_the_moment_a_folders_rsync_is_started_is_not_lost(
    engine: SyncEngine, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_mode="hang")
    going = await engine.start(RunTrigger.MANUAL, RunOptions())
    # The first turn of the loop in which the folder is marked as running: its rsync is being
    # started, and the engine has no handle on the process yet
    while going.current_folder is None:
        await asyncio.sleep(0)

    async with asyncio.timeout(10):
        finished = await engine.cancel("test")

    assert finished is not None and finished.outcome is RunOutcome.CANCELLED
    assert [f.status for f in finished.folders] == [FolderStatus.CANCELLED, FolderStatus.SKIPPED]
    assert engine.state is RunState.IDLE


async def test_wait_and_cancel_when_idle(engine: SyncEngine) -> None:
    assert await engine.wait() is None
    assert await engine.cancel() is None
    assert engine.last is None

    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"]))
    finished = await engine.wait()
    assert finished is not None
    assert await engine.wait() is finished, "after the run, wait() reports the last result"
    assert engine.last is finished


async def _wait_for(condition: Callable[[], bool], timeout: float = 5) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.02)


def state_of(engine: SyncEngine) -> RunState:
    return engine.state


async def test_every_finished_run_is_handed_to_the_hook(
    paths: ConfigPaths, history: RunHistory, clock: FakeClock, make_config: Callable[..., Config]
) -> None:
    finished: list[RunRecord] = []
    config = make_config()
    engine = SyncEngine(lambda: config, paths, history, clock, on_finished=finished.append)

    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()

    assert finished == [record]
    assert engine.current is None, "the hook sees a closed run"


async def test_a_crashing_hook_does_not_break_the_run(
    paths: ConfigPaths,
    history: RunHistory,
    clock: FakeClock,
    make_config: Callable[..., Config],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def boom(record: RunRecord) -> None:
        raise RuntimeError("boom")

    config = make_config()
    engine = SyncEngine(lambda: config, paths, history, clock, on_finished=boom)
    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED
    assert "the finished-run hook crashed" in caplog.text


def mirror_docs(config: Config) -> Config:
    """The same configuration with `docs` as a mirror folder; `photos` stays as it is."""
    docs, photos = config.folders
    return config.model_copy(update={"folders": [docs.model_copy(update={"mirror": True}), photos]})


async def test_a_scheduled_run_deletes_in_the_mirror_folder_only(
    paths: ConfigPaths,
    history: RunHistory,
    clock: FakeClock,
    make_config: Callable[..., Config],
    fake_bin: FakeBinaries,
    tmp_path: Path,
) -> None:
    config = mirror_docs(make_config())
    engine = SyncEngine(lambda: config, paths, history, clock)
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))
    fill_sources(tmp_path)

    await engine.start(RunTrigger.SCHEDULED, RunOptions(rsync_timeout=3600))
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED
    assert record.delete is False, "the record says what the run was asked, not what a folder does"
    docs, photos = (json.loads(line) for line in args_file.read_text().splitlines())
    assert "--delete" in docs
    assert "--delete" not in photos
    log = history.log_path(record.id).read_text()
    assert "/mnt/backup/docs (mirror)" in log
    assert "/mnt/backup/photos (mirror)" not in log


async def test_an_empty_mirror_source_fails_that_folder_on_a_scheduled_run(
    paths: ConfigPaths,
    history: RunHistory,
    clock: FakeClock,
    make_config: Callable[..., Config],
    fake_bin: FakeBinaries,
    tmp_path: Path,
) -> None:
    config = mirror_docs(make_config())
    engine = SyncEngine(lambda: config, paths, history, clock)
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))
    (tmp_path / "data" / "photos" / "img.jpg").write_text("jpeg\n")  # docs stays empty

    await engine.start(RunTrigger.SCHEDULED, RunOptions(rsync_timeout=3600))
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED_WITH_ERRORS
    docs, photos = record.folders
    assert docs.status is FolderStatus.FAILED
    assert docs.message is not None and docs.message.startswith("source directory is empty")
    assert photos.status is FolderStatus.OK
    calls = [json.loads(line) for line in args_file.read_text().splitlines()]
    assert [c[-1] for c in calls] == ["backup@10.0.0.9:/mnt/backup/photos/"]


async def test_a_dry_run_of_an_empty_mirror_source_still_starts_rsync(
    paths: ConfigPaths,
    history: RunHistory,
    clock: FakeClock,
    make_config: Callable[..., Config],
    fake_bin: FakeBinaries,
    tmp_path: Path,
) -> None:
    config = mirror_docs(make_config())
    engine = SyncEngine(lambda: config, paths, history, clock)
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))

    await engine.start(RunTrigger.MANUAL, RunOptions(dry_run=True, folders=["docs"]))
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED
    argv = json.loads(args_file.read_text().splitlines()[0])
    assert "--delete" in argv and "--dry-run" in argv


async def test_vanished_files_get_one_retry_and_a_clean_retry_is_ok(
    engine: SyncEngine, history: RunHistory, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_mode="exit-seq:24", rsync_args_file=str(args_file))

    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"]))
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED
    docs = record.folders[0]
    assert docs.status is FolderStatus.OK
    assert docs.exit_code == 0
    assert docs.message == "files vanished during the first try; the second try was clean"
    # What both tries moved is added up
    assert docs.stats is not None
    assert (docs.stats.files_transferred, docs.stats.bytes_sent) == (6, 25_000)
    assert docs.stats.files_total == 1234
    calls = [json.loads(line) for line in args_file.read_text().splitlines()]
    assert len(calls) == 2 and calls[0] == calls[1], "the same command, once more"
    log = history.log_path(record.id).read_text()
    assert 'docs | file has vanished: "/data/docs/upload.part"' in log
    assert (
        "[WARN] Folder docs: files vanished while they were copied (rsync exit 24); trying" in log
    )
    assert "[ERROR]" not in log
    assert (record.folders_ok, record.folders_warned, record.folders_failed) == (1, 0, 0)


async def test_files_that_vanish_in_both_tries_are_a_warning_not_a_failure(
    engine: SyncEngine, history: RunHistory, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_mode="exit:24", rsync_args_file=str(args_file))

    await engine.start(RunTrigger.SCHEDULED, RunOptions(rsync_timeout=3600))
    record = await engine.wait()

    assert record is not None
    assert record.outcome is RunOutcome.COMPLETED, "warnings do not make a run one with errors"
    assert [f.status for f in record.folders] == [FolderStatus.WARNING, FolderStatus.WARNING]
    assert (record.folders_ok, record.folders_warned, record.folders_failed) == (0, 2, 0)
    docs = record.folders[0]
    assert docs.exit_code == 24
    assert docs.message is not None
    assert docs.message.startswith("files vanished while they were copied, in both tries")
    assert docs.message.endswith("so this is a warning and not a failure")
    assert len(args_file.read_text().splitlines()) == 4, "two folders, each tried twice and no more"
    log = history.log_path(record.id).read_text()
    assert "[WARN] Folder docs: files vanished while they were copied, in both tries" in log
    assert "[ERROR]" not in log
    assert "outcome=completed ok=0 failed=0 warned=2" in log


async def test_another_error_in_the_retry_fails_the_folder(
    engine: SyncEngine, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_mode="exit-seq:24,23")

    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"]))
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.FAILED
    docs = record.folders[0]
    assert docs.status is FolderStatus.FAILED
    assert docs.exit_code == 23
    assert docs.message is not None and docs.message.startswith("rsync exit 23")


async def test_any_other_error_is_not_retried(
    engine: SyncEngine, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_mode="exit:23", rsync_args_file=str(args_file))

    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"]))
    await engine.wait()

    assert len(args_file.read_text().splitlines()) == 1


async def test_a_locked_instance_refuses_a_run_that_asks_to_delete(
    paths: ConfigPaths,
    history: RunHistory,
    clock: FakeClock,
    make_config: Callable[..., Config],
    fake_bin: FakeBinaries,
    tmp_path: Path,
) -> None:
    config = make_config(allow_delete=False)
    engine = SyncEngine(lambda: config, paths, history, clock)
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))
    fill_sources(tmp_path)

    with pytest.raises(DeleteNotAllowedError, match="this instance never deletes"):
        await engine.start(RunTrigger.MANUAL, RunOptions(delete=True))
    assert engine.state is RunState.IDLE and history.list_runs() == [], "nothing was started"

    # Asked to delete only as a preview: refused all the same, the answer would be a lie
    with pytest.raises(DeleteNotAllowedError):
        await engine.start(RunTrigger.MANUAL, RunOptions(delete=True, dry_run=True))

    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()
    assert record is not None and record.outcome is RunOutcome.COMPLETED
    assert all("--delete" not in json.loads(line) for line in args_file.read_text().splitlines())


async def test_a_save_from_the_page_never_changes_a_run_that_is_going(
    paths: ConfigPaths,
    history: RunHistory,
    clock: FakeClock,
    fake_bin: FakeBinaries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    for name in ("docs", "photos"):
        (tmp_path / "data" / name).mkdir(parents=True)
    paths.config_file.write_text(
        f"folders:\n  - source: {tmp_path}/data/docs\n    destination: /mnt/backup/docs\n"
    )
    env = EnvSettings()
    # The engine reads the file at the start of every run, as the service does
    engine = SyncEngine(lambda: load_config(paths, env), paths, history, clock, grace_seconds=2)
    fake_bin.configure(rsync_mode="hang")
    going = await engine.start(RunTrigger.MANUAL, RunOptions())
    # The save has to meet a run that is really copying, so wait for rsync's own output
    log = history.log_path(going.id)
    await _wait_for(lambda: log.exists() and "still copying" in log.read_text())

    editor = SettingsEditor(paths, env)
    state = editor.read()
    state.values["folders"].append(
        {"source": f"{tmp_path}/data/photos", "destination": "/mnt/backup/photos"}
    )
    state.values["rsync"]["excludes"] = ["*.part"]
    editor.save(state.base, state.values)

    assert [f.name for f in going.folders] == ["docs"], "the run keeps the folders it started with"
    finished = await engine.cancel("test")
    assert finished is not None and [f.name for f in finished.folders] == ["docs"]

    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_mode="ok", rsync_args_file=str(args_file))
    await engine.start(RunTrigger.MANUAL, RunOptions())
    following = await engine.wait()
    assert following is not None and [f.name for f in following.folders] == ["docs", "photos"]
    assert all(
        "--exclude=*.part" in json.loads(line) for line in args_file.read_text().splitlines()
    )


async def test_the_second_try_is_not_started_on_a_source_that_emptied_meanwhile(
    engine: SyncEngine,
    history: RunHistory,
    fake_bin: FakeBinaries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Files that vanish may be a whole mount going away. With --delete a second rsync on
    the empty folder would empty the backup, so the guard of the first try holds again."""
    source = tmp_path / "data" / "docs"
    (source / "notes.txt").write_text("notes\n")
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_mode="exit-seq:24", rsync_args_file=str(args_file))
    first_try = engine._attempt

    async def and_then_the_folder_is_empty(*args: object) -> object:
        result = await first_try(*args)  # type: ignore[arg-type]
        for path in source.iterdir():
            path.unlink()
        return result

    monkeypatch.setattr(engine, "_attempt", and_then_the_folder_is_empty)

    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"], delete=True))
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.FAILED
    docs = record.folders[0]
    assert docs.status is FolderStatus.FAILED and docs.exit_code == 24
    assert docs.message == (
        "files vanished while they were copied, and then: source directory is empty inside "
        "the container; --delete would empty the backup, so rsync was not started"
    )
    assert len(args_file.read_text().splitlines()) == 1, "rsync ran once, not twice"
    assert f"[ERROR] Folder docs: {docs.message}" in history.log_path(record.id).read_text()


async def test_a_dry_run_that_is_tried_twice_counts_its_files_once(
    engine: SyncEngine, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_mode="exit-seq:24")

    await engine.start(RunTrigger.MANUAL, RunOptions(folders=["docs"], dry_run=True))
    record = await engine.wait()

    assert record is not None and record.folders[0].status is FolderStatus.OK
    stats = record.folders[0].stats
    # Both tries list the same files, since a dry run moves none: half of what a real run adds up
    assert stats is not None and (stats.files_transferred, stats.bytes_sent) == (3, 12_500)


async def test_a_full_disk_costs_the_log_and_never_the_copy(
    engine: SyncEngine,
    history: RunHistory,
    paths: ConfigPaths,
    clock: FakeClock,
    fake_bin: FakeBinaries,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The engine once stayed "running" for good and refused every later run, and the health
    check took that for a copy in progress."""
    args_file = tmp_path / "rsync-args"
    fake_bin.configure(rsync_args_file=str(args_file))
    writing, log_path = history._write, history.log_path

    def no_room(record: RunRecord) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(history, "_write", no_room)
    monkeypatch.setattr(history, "log_path", lambda run_id: Path("/dev/full"))
    await engine.start(RunTrigger.SCHEDULED, RunOptions())
    first = await engine.wait()

    assert first is not None and first.outcome is RunOutcome.COMPLETED
    assert len(args_file.read_text().splitlines()) == 2, "both folders were copied"
    assert first.log_lines_dropped > 0
    assert engine.state is RunState.IDLE
    assert history.last_good() is first, "the page and the health check know of it"

    # Room again: the next run starts as ever, and both records reach the disk
    monkeypatch.setattr(history, "_write", writing)
    monkeypatch.setattr(history, "log_path", log_path)
    clock.advance(60)
    await engine.start(RunTrigger.SCHEDULED, RunOptions())
    second = await engine.wait()
    assert second is not None and second.outcome is RunOutcome.COMPLETED
    assert sorted(p.stem for p in paths.runs_dir.glob("*.json")) == [first.id, second.id]


async def test_an_unexpected_error_in_one_folder_leaves_the_others_their_copy(
    engine: SyncEngine, history: RunHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = engine._attempt

    async def fails_on_docs(command: RsyncCommand, log: RunLog) -> tuple[int, RsyncStats | None]:
        if log.folder == "docs":
            raise RuntimeError("a bug")
        return await attempt(command, log)

    monkeypatch.setattr(engine, "_attempt", fails_on_docs)
    await engine.start(RunTrigger.SCHEDULED, RunOptions())
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED_WITH_ERRORS
    docs, photos = record.folders
    assert (docs.status, docs.message) == (FolderStatus.FAILED, "internal error: a bug")
    assert docs.finished_at is not None
    assert photos.status is FolderStatus.OK
    assert "[ERROR] Folder docs: internal error: a bug" in history.log_path(record.id).read_text()


async def test_an_unexpected_error_before_the_folders_leaves_none_of_them_waiting(
    engine: SyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(self: SshSetup) -> SshRuntime:
        raise RuntimeError("a bug")

    monkeypatch.setattr(SshSetup, "prepare", fails)
    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.FAILED
    assert record.reason == "internal error: a bug"
    assert [f.status for f in record.folders] == [FolderStatus.SKIPPED, FolderStatus.SKIPPED]
    assert engine.state is RunState.IDLE


async def test_the_engine_is_free_again_whatever_goes_wrong_around_a_run(
    engine: SyncEngine, history: RunHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*args: object) -> None:
        raise RuntimeError("a bug")

    with monkeypatch.context() as broken:
        broken.setattr(history, "save", fails)
        with pytest.raises(RuntimeError, match="a bug"):
            await engine.start(RunTrigger.MANUAL, RunOptions())
    assert engine.state is RunState.IDLE, "a start that failed is no run"

    with monkeypatch.context() as broken:
        broken.setattr(history, "prune", fails)
        await engine.start(RunTrigger.MANUAL, RunOptions())
        await engine.wait()
    assert engine.state is RunState.IDLE

    await engine.start(RunTrigger.MANUAL, RunOptions())
    record = await engine.wait()
    assert record is not None and record.outcome is RunOutcome.COMPLETED


async def test_a_run_still_starts_when_the_disk_has_become_read_only(
    engine: SyncEngine, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dying disk is often remounted read-only: that is when its last backup matters."""
    await engine.start(RunTrigger.MANUAL, RunOptions())
    await engine.wait()
    real_open, real_chmod = Path.open, Path.chmod

    def read_only(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if self.is_relative_to(paths.config_dir) and mode != "r":
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        return real_open(self, mode, *args, **kwargs)

    def no_chmod(self: Path, mode: int) -> None:
        if self.is_relative_to(paths.config_dir):
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        real_chmod(self, mode)

    monkeypatch.setattr(Path, "open", read_only)
    monkeypatch.setattr(Path, "chmod", no_chmod)
    paths.ensure()  # a restart in between: the service still comes up
    await engine.start(RunTrigger.SCHEDULED, RunOptions())
    record = await engine.wait()

    assert record is not None and record.outcome is RunOutcome.COMPLETED
    lock = try_run_lock(paths.runs_dir)
    assert lock is not None, "the run gave it back"
    lock.close()


def test_only_a_read_only_disk_is_forgiven_not_a_folder_of_somebody_else(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """That one has to stop the start, with the line that says how to mend it (cli.py)."""

    def not_ours(self: Path, *args: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted", str(self))

    monkeypatch.setattr(Path, "chmod", not_ours)
    with pytest.raises(PermissionError):
        paths.ensure()
    monkeypatch.setattr(Path, "open", not_ours)
    with pytest.raises(PermissionError):
        try_run_lock(paths.runs_dir)
