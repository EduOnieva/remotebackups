import asyncio
import json
import logging
import os
import signal
import socket
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient

from remotebackups.app import Application, WebStartError, sign_in_settings
from remotebackups.cli import main
from remotebackups.config import ConfigError, EnvSettings
from remotebackups.config.paused import Pauses
from remotebackups.paths import ConfigPaths
from remotebackups.scheduler import CronScheduler
from remotebackups.sync import (
    FolderResult,
    RunOptions,
    RunOutcome,
    RunRecord,
    RunTrigger,
    try_run_lock,
)
from tests.fakes.clock import FakeClock
from tests.fakes.control import FakeBinaries
from tests.fakes.webhook import Receiver

pytestmark = pytest.mark.usefixtures("fake_bin", "ssh_key")


@pytest.fixture
def configured(paths: ConfigPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    source = tmp_path / "data" / "docs"
    source.mkdir(parents=True)
    monkeypatch.setenv("REMOTE_HOST", "10.0.0.9")
    monkeypatch.setenv("REMOTE_USER", "backup")
    paths.config_file.write_text(
        "schedule: {cron: null}\n"
        f"folders:\n  - source: {source}\n    destination: /mnt/backup/docs\n"
    )
    return source


def alive(scheduler: CronScheduler) -> bool:
    """Read through a call so mypy does not carry an earlier narrowing of the property."""
    return scheduler.alive


@pytest.fixture(autouse=True)
def a_free_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests start the whole service, and something else may listen on its usual port."""
    monkeypatch.setenv("WEB_PORT", "0")


async def wait_for(condition: Callable[[], bool], timeout: float = 5) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


async def test_sigterm_stops_the_active_run_and_exits_zero(
    configured: Path, paths: ConfigPaths, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(rsync_mode="hang")
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.engine is not None and app.remote_status.ok is True)
    assert app.engine is not None and app.scheduler is not None
    assert alive(app.scheduler)
    assert app.scheduler.next_run_at is None, "cron is null in this config"

    await app.engine.start(RunTrigger.MANUAL, RunOptions())
    await wait_for(
        lambda: (
            app.engine is not None
            and app.engine.current is not None
            and app.engine.current.current_folder is not None
        )
    )
    await asyncio.sleep(0.3)
    os.kill(os.getpid(), signal.SIGTERM)

    assert await task == 0
    record = app.engine.last
    assert record is not None
    assert record.outcome is RunOutcome.CANCELLED
    assert record.reason == "shutdown"
    assert not alive(app.scheduler)
    assert app.engine.current is None


async def test_web_server_answers_health_and_status(
    configured: Path, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.web_port is not None and app.remote_status.ok is not None)

    async with AsyncClient(base_url=f"http://127.0.0.1:{app.web_port}") as http:
        health = await http.get("/healthz")
        status = await http.get("/api/status")
    assert health.status_code == 200
    assert status.json()["remote"]["ok"] is True
    assert status.json()["schedule"] is None

    monkeypatch.setenv("WEB_PORT", str(app.web_port))
    assert await asyncio.to_thread(main, ["healthcheck"]) == 0
    # Docker hands the host's proxy settings to containers; the check must not leave through
    # one. A real check is a new process, so no opener cached by the call above may answer
    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    assert await asyncio.to_thread(main, ["healthcheck"]) == 0
    monkeypatch.setenv("WEB_PORT", "1")  # nothing listens there
    assert await asyncio.to_thread(main, ["healthcheck"]) == 1

    app.request_shutdown("test")
    assert await task == 0


async def test_health_asks_the_scheduler_whether_the_copies_have_stopped(
    paths: ConfigPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "data" / "docs"
    source.mkdir(parents=True)
    monkeypatch.setenv("REMOTE_HOST", "10.0.0.9")
    monkeypatch.setenv("REMOTE_USER", "backup")
    # A run every minute, judged after zero... one hour without a good one
    paths.config_file.write_text(
        "schedule: {cron: '* * * * *', unhealthy_after_hours: 1}\n"
        f"folders:\n  - source: {source}\n    destination: /mnt/backup/docs\n"
    )
    clock = FakeClock()
    clock.limit = clock.now()
    app = Application(EnvSettings(), paths, clock)
    assert app.copies_stopped() is None, "nothing is wired before the service runs"
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.scheduler is not None and app.scheduler.next_run_at is not None)

    assert app.copies_stopped() is None, "the first scheduled run has not come due"
    assert app.services().copies_stopped() is None
    # Two hours on, with no run in the history: the first run came due long ago
    clock.advance(2 * 3600)
    reason = app.copies_stopped()
    assert reason is not None and reason.startswith("the copies have stopped: no good run since")

    # A good run makes it healthy, and it stays so when its record is cleared from the history
    assert app.history is not None
    good = RunRecord(
        id=app.history.new_run_id(),
        trigger=RunTrigger.MANUAL,
        delete=False,
        dry_run=False,
        # A long one: it began before the judging did, and what counts is that it ended now
        started_at=clock.now() - timedelta(days=3),
        finished_at=clock.now(),
        outcome=RunOutcome.COMPLETED,
        folders=[FolderResult(name="docs", source=str(source), destination="/mnt/backup/docs")],
    )
    app.history.save(good)
    assert app.copies_stopped() is None
    app.history.clear()
    assert app.history.last_good() is None
    assert app.copies_stopped() is None, "the last good run is remembered beyond its record"
    app.request_shutdown("test")
    assert await task == 0


async def test_remote_problems_are_reported_not_fatal(
    configured: Path, paths: ConfigPaths, fake_bin: FakeBinaries
) -> None:
    fake_bin.configure(ssh_mode="refused")
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.remote_status.ok is not None)

    assert app.remote_status.ok is False
    assert "Connection refused" in app.remote_status.message
    assert app.remote_status.checked_at is not None
    app.request_shutdown("test")
    assert await task == 0


async def test_missing_credentials_show_up_in_the_remote_status(
    configured: Path, paths: ConfigPaths, ssh_key: Path
) -> None:
    ssh_key.unlink()
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.remote_status.ok is not None)

    assert app.remote_status.ok is False
    assert "No SSH key" in app.remote_status.message
    app.request_shutdown("test")
    assert await task == 0


async def test_invalid_config_raises_before_serving(paths: ConfigPaths) -> None:
    paths.config_file.write_text("folders:\n  - source: relative\n    destination: /x\n")
    with pytest.raises(ConfigError, match="source must be an absolute path"):
        await Application(EnvSettings(), paths).run()


async def test_crashed_run_is_closed_at_startup(
    configured: Path, paths: ConfigPaths, fake_bin: FakeBinaries
) -> None:
    # Started an hour ago, so it is well inside the retention window and survives prune()
    started = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (paths.runs_dir / "20260101T000000Z-dead.json").write_text(
        '{"id": "20260101T000000Z-dead", "trigger": "manual", "delete": false, '
        f'"started_at": "{started}", "outcome": "running", "folders": []}}'
    )
    (paths.runs_dir / "20260101T000000Z-dead.log").write_text("started\n")
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.history is not None)
    app.request_shutdown("test")
    await task

    assert app.history is not None
    record = app.history.get("20260101T000000Z-dead")
    assert record is not None and record.outcome is RunOutcome.ABORTED


async def test_a_run_of_a_live_run_once_is_not_closed_at_startup(
    configured: Path, paths: ConfigPaths, fake_bin: FakeBinaries
) -> None:
    started = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (paths.runs_dir / "20260101T000000Z-live.json").write_text(
        '{"id": "20260101T000000Z-live", "trigger": "manual", "delete": false, '
        f'"started_at": "{started}", "outcome": "running", "folders": []}}'
    )
    lock = try_run_lock(paths.runs_dir)
    assert lock is not None
    try:
        app = Application(EnvSettings(), paths)
        task = asyncio.create_task(app.run())
        await wait_for(lambda: app.history is not None)
        app.request_shutdown("test")
        await task
    finally:
        lock.close()

    assert app.history is not None
    record = app.history.get("20260101T000000Z-live")
    assert record is not None and record.outcome is RunOutcome.RUNNING


async def test_a_failed_run_of_the_service_reaches_the_webhook(
    configured: Path,
    paths: ConfigPaths,
    fake_bin: FakeBinaries,
    receiver: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_bin.configure(rsync_mode="exit:23")
    # The address from the environment, the instance's name from the file
    monkeypatch.setenv("NOTIFY_URL", f"{receiver}/hook")
    config = paths.config_file.read_text()
    paths.config_file.write_text(config + "notify:\n  name: server-a\n")
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.engine is not None)
    assert app.engine is not None

    await app.engine.start(RunTrigger.MANUAL, RunOptions())
    await app.engine.wait()
    await wait_for(lambda: len(Receiver.received) == 1)
    app.request_shutdown("test")
    await task

    path, _, raw = Receiver.received[0]
    body = json.loads(raw)
    assert path == "/hook"
    assert (body["title"], body["event"], body["outcome"]) == (
        "server-a: Backup failed",
        "run_problem",
        "failed",
    )


async def test_the_containers_log_says_how_each_run_ended_and_why(
    configured: Path,
    paths: ConfigPaths,
    fake_bin: FakeBinaries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.engine is not None)
    engine = app.engine
    assert engine is not None

    async def run(trigger: RunTrigger, rsync_mode: str, dry_run: bool = False) -> str:
        fake_bin.configure(rsync_mode=rsync_mode)
        record = await engine.start(trigger, RunOptions(dry_run=dry_run))
        await engine.wait()
        return record.id

    with caplog.at_level(logging.INFO, logger="remotebackups.app"):
        good = await run(RunTrigger.SCHEDULED, "ok")
        vanished = await run(RunTrigger.SCHEDULED, "exit:24")
        broken = await run(RunTrigger.MANUAL, "exit:12", dry_run=True)
        lock = try_run_lock(paths.runs_dir)
        assert lock is not None
        with lock:
            never_began = await run(RunTrigger.SCHEDULED, "ok")
    app.request_shutdown("test")
    await task

    ends = [(e.levelname, e.getMessage()) for e in caplog.records if " finished: " in e.message]
    assert ends == [
        (
            "INFO",
            f"Run {good} finished: trigger=scheduled dry_run=False outcome=completed "
            "ok=1 warned=0 failed=0",
        ),
        (
            "INFO",
            f"Run {vanished} finished: trigger=scheduled dry_run=False outcome=completed "
            "ok=0 warned=1 failed=0",
        ),
        (
            "WARNING",
            f"Run {broken} finished: trigger=manual dry_run=True outcome=failed "
            "ok=0 warned=0 failed=1 reason=docs: rsync exit 12: error in rsync protocol data "
            "stream",
        ),
        (
            "WARNING",
            f"Run {never_began} finished: trigger=scheduled dry_run=False outcome=failed "
            "ok=0 warned=0 failed=0 reason=another process holds the run lock; is run-once "
            "active?",
        ),
    ]


async def test_no_check_while_the_tools_own_run_is_going(
    configured: Path, paths: ConfigPaths, fake_bin: FakeBinaries, tmp_path: Path
) -> None:
    ssh_calls = tmp_path / "ssh-args"
    fake_bin.configure(rsync_mode="hang", ssh_args_file=str(ssh_calls))
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.remote_status.ok is True)
    assert app.engine is not None
    at_start = app.remote_status
    assert len(ssh_calls.read_text().splitlines()) == 1, "the check at the start"

    await app.engine.start(RunTrigger.MANUAL, RunOptions())
    await app.probe_when_idle()  # what the loop does every five minutes
    assert len(ssh_calls.read_text().splitlines()) == 1, "no ssh was started"
    assert app.remote_status is at_start, "the card keeps what it knew"

    await app.engine.cancel("test")
    await app.probe_when_idle()
    assert len(ssh_calls.read_text().splitlines()) == 2
    app.request_shutdown("test")
    assert await task == 0


async def test_probe_crash_is_a_failed_check_not_a_dead_loop(
    configured: Path, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.remote_status.ok is True)

    def boom() -> None:
        raise RuntimeError("boom")

    with monkeypatch.context() as patched:
        patched.setattr(app, "load_config", boom)
        crashed = await app.probe_remote()
    assert crashed.ok is False
    assert crashed.message == "internal error: boom"

    recovered = await app.probe_remote()
    assert recovered.ok is True
    app.request_shutdown("test")
    assert await task == 0


async def test_web_host_narrows_the_listening_address(
    configured: Path, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_HOST", "127.0.0.1")
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.web_port is not None)

    assert app._server is not None
    assert app._server.servers[0].sockets[0].getsockname()[0] == "127.0.0.1"
    monkeypatch.setenv("WEB_PORT", str(app.web_port))
    assert await asyncio.to_thread(main, ["healthcheck"]) == 0

    app.request_shutdown("test")
    assert await task == 0


async def test_an_address_the_container_does_not_have_is_one_sentence(
    configured: Path, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_HOST", "192.0.2.1")  # TEST-NET-1: never an address of this machine
    with pytest.raises(WebStartError, match=r"or is 192\.0\.2\.1 not an address of this"):
        await Application(EnvSettings(), paths).run()


async def test_editing_without_a_login_works_and_is_a_warning_at_every_start(
    configured: Path,
    paths: ConfigPaths,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("WEB_EDIT_CONFIG", "true")
    monkeypatch.setenv("WEB_EDIT_WITHOUT_LOGIN", "true")
    app = Application(EnvSettings(), paths)
    task = asyncio.create_task(app.run())
    await wait_for(lambda: app.web_port is not None)
    async with AsyncClient(base_url=f"http://127.0.0.1:{app.web_port}") as http:
        assert (await http.get("/api/settings")).status_code == 200
    app.request_shutdown("test")
    await task
    [line] = [e for e in caplog.records if "WEB_EDIT_WITHOUT_LOGIN is on" in e.getMessage()]
    assert line.levelname == "WARNING"


async def test_busy_web_port_is_one_sentence_and_a_clean_exit(
    configured: Path,
    paths: ConfigPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    taken = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # A listener on loopback is enough to make the port unavailable to the application
    taken.bind(("127.0.0.1", 0))
    taken.listen(1)
    monkeypatch.setenv("WEB_PORT", str(taken.getsockname()[1]))
    try:
        app = Application(EnvSettings(), paths)
        with pytest.raises(WebStartError, match="is another service using the port"):
            await app.run()
        assert app.scheduler is not None and not alive(app.scheduler), "nothing left running"

        assert await asyncio.to_thread(main, ["run"]) == 3
    finally:
        taken.close()
    err = capsys.readouterr().err
    assert "Cannot start: the web UI cannot listen on 0.0.0.0 port" in err
    assert "Traceback" not in err


async def test_startup_forgets_folders_paused_before_the_restart(
    configured: Path, paths: ConfigPaths, caplog: pytest.LogCaptureFixture
) -> None:
    store = Pauses(paths.pauses_file)
    store.set_folder("docs", paused=True)
    store.set_schedule(paused=True)
    app = Application(EnvSettings(), paths)
    with caplog.at_level(logging.INFO, logger="remotebackups.app"):
        task = asyncio.create_task(app.run())
        await wait_for(lambda: app.history is not None)
        app.request_shutdown("test")
        assert await task == 0

    assert not paths.pauses_file.exists()
    assert "Folders paused before the restart run again: docs" in caplog.text
    assert "The schedule paused before the restart is active again" in caplog.text


def test_the_sign_in_settings_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert sign_in_settings(EnvSettings()) is None

    secret = tmp_path / "oidc_client_secret"
    secret.write_text("a-client-secret\n")
    monkeypatch.setenv("OIDC_ISSUER", "https://auth.example/application/o/remotebackups/")
    monkeypatch.setenv("OIDC_CLIENT_ID", "remotebackups")
    monkeypatch.setenv("FILE__OIDC_CLIENT_SECRET", str(secret))
    monkeypatch.setenv("WEB_PUBLIC_URL", "https://backups.example/")
    monkeypatch.setenv("OIDC_SESSION_HOURS", "2")
    monkeypatch.setenv("OIDC_GROUP", "backup-admins")
    settings = sign_in_settings(EnvSettings())

    assert settings is not None
    assert settings.client_secret == "a-client-secret"
    assert settings.redirect_uri == "https://backups.example/login/callback"
    assert settings.https is True
    assert (settings.session_hours, settings.group) == (2, "backup-admins")
