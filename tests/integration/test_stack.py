"""End-to-end checks against the compose stack in compose/docker-compose.test.yml.

Runs inside the `tests` container: the app is reachable at APP_URL, the app's /config volume
is mounted at /appconfig, the source folders at /data and the sshd destination at /dest.
"""

import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

APP_URL = os.environ.get("APP_URL", "http://app:8080")
APP_PASSWORD_URL = os.environ.get("APP_PASSWORD_URL", "http://app-password:8080")
APP_CONFIG = Path("/appconfig")
APP_PASSWORD_CONFIG = Path("/appconfig-password")
# The second instance is behind a login; its token is in the stack's compose file
PASSWORD_INSTANCE_TOKEN = "a-token-of-the-integration-stack"
SOURCE = Path("/data")
DEST = Path("/dest")

pytestmark = pytest.mark.integration


def wait_until(condition: Callable[[], bool], timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.25)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def wait_for_app(url: str, token: str | None = None) -> httpx.Client:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    client = httpx.Client(base_url=url, timeout=10, headers=headers)

    def healthy() -> bool:
        try:
            return client.get("/healthz").status_code == 200
        except httpx.HTTPError:
            return False

    wait_until(healthy, 60, f"{url} to become healthy")
    return client


@dataclass
class Folder:
    name: str
    source: str
    destination: str
    extra_options: list[str] = field(default_factory=list)
    ownership: str | None = None
    mirror: bool = False

    def as_yaml(self) -> str:
        text = f"  - name: {self.name}\n    source: {self.source}\n"
        text += f"    destination: {self.destination}\n"
        if self.mirror:
            text += "    mirror: true\n"
        if self.ownership:
            text += f"    ownership: {self.ownership}\n"
        if self.extra_options:
            quoted = ", ".join(f"'{option}'" for option in self.extra_options)
            text += f"    extra_options: [{quoted}]\n"
        return text


# No scheduled run may start in the middle of a test: the schedule is a key of the file
NO_SCHEDULE = 'schedule:\n  cron: ""\n'


def write_config(*folders: Folder) -> None:
    (APP_CONFIG / "config.yaml").write_text(
        NO_SCHEDULE + "folders:\n" + "".join(f.as_yaml() for f in folders)
    )


def run_record(client: httpx.Client, run_id: str) -> dict[str, object]:
    record: dict[str, object] = client.get(f"/api/runs/{run_id}").json()
    return record


def outcome(client: httpx.Client, run_id: str) -> str:
    return str(run_record(client, run_id)["outcome"])


def run_and_wait(client: httpx.Client, body: dict[str, object] | None = None) -> dict[str, object]:
    response = client.post("/api/runs", json=body or {})
    assert response.status_code == 202, response.text
    run_id = str(response.json()["run_id"])
    wait_until(lambda: outcome(client, run_id) != "running", 120, f"run {run_id} to finish")
    return run_record(client, run_id)


@pytest.fixture(scope="module")
def app() -> Iterator[httpx.Client]:
    client = wait_for_app(APP_URL)
    yield client
    client.close()


@pytest.fixture(scope="module", autouse=True)
def seed_data() -> None:
    docs = SOURCE / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "hello.txt").write_text("hello\n")
    (docs / "nested").mkdir(exist_ok=True)
    (docs / "nested" / "deep.txt").write_text("deep\n")
    big = SOURCE / "big"
    big.mkdir(parents=True, exist_ok=True)
    with (big / "blob.bin").open("wb") as handle:
        # Fresh random bytes per MiB: a repeated block would compress away under rsync's zstd
        # and the bandwidth limit would then have almost nothing to slow down
        for _ in range(30):
            handle.write(os.urandom(1024 * 1024))


def test_first_start_wrote_a_config(app: httpx.Client) -> None:
    assert (APP_CONFIG / "config.yaml").exists()
    assert not (APP_CONFIG / "config.example.yaml").exists()
    status = app.get("/api/status").json()
    assert status["state"] == "idle"
    assert status["schedule"] == "30 2 * * 1", "the default of the file written at first start"
    # What the stack's compose file sets is the whole destination: nothing of it is in the file
    assert status["remote"]["host"] == "sshd" and status["remote"]["user"] == "backup"
    written = (APP_CONFIG / "config.yaml").read_text().splitlines()
    assert not any(line.startswith("remote:") for line in written)
    # The first SSH probe runs in the background after the web server is up, so it may still
    # be in flight when the stack reports healthy
    wait_until(lambda: app.get("/api/status").json()["remote"]["ok"] is not None, 30, "the probe")
    assert app.get("/api/status").json()["remote"]["ok"] is True


def test_manual_run_copies_the_folder(app: httpx.Client) -> None:
    write_config(Folder("docs", "/data/docs", "/mnt/backup/key/docs"))

    record = run_and_wait(app)

    assert record["outcome"] == "completed", record
    assert (DEST / "key" / "docs" / "hello.txt").read_text() == "hello\n"
    assert (DEST / "key" / "docs" / "nested" / "deep.txt").read_text() == "deep\n"
    folder = record["folders"][0]  # type: ignore[index]
    assert folder["stats"]["files_transferred"] == 2
    log = app.get(f"/api/runs/{record['id']}/log").text
    assert "--no-owner" in log and "--delete" not in log
    assert "docs | nested/deep.txt" in log.splitlines(), "rsync's lines carry the folder's name"
    # Trust-on-first-use happened during the startup probe; the pin must be there
    assert "sshd" in (APP_CONFIG / "ssh" / "known_hosts").read_text()


def test_delete_run_removes_files_gone_from_the_source(app: httpx.Client) -> None:
    (SOURCE / "docs" / "nested" / "deep.txt").unlink()

    kept = run_and_wait(app)
    assert kept["outcome"] == "completed"
    assert (DEST / "key" / "docs" / "nested" / "deep.txt").exists(), "no --delete, file stays"

    deleted = run_and_wait(app, {"delete": True})
    assert deleted["outcome"] == "completed"
    assert deleted["delete"] is True
    assert not (DEST / "key" / "docs" / "nested" / "deep.txt").exists()


def test_delete_run_leaves_the_backup_of_an_empty_source_alone(app: httpx.Client) -> None:
    # A bind mount whose host path is gone looks like this: the directory exists, empty
    (SOURCE / "emptied").mkdir(exist_ok=True)
    write_config(Folder("docs", "/data/emptied", "/mnt/backup/key/docs"))

    record = run_and_wait(app, {"delete": True})

    assert record["outcome"] == "failed", record
    folder = record["folders"][0]  # type: ignore[index]
    assert str(folder["message"]).startswith("source directory is empty"), folder
    assert (DEST / "key" / "docs" / "hello.txt").read_text() == "hello\n"


def test_a_mirror_folder_deletes_on_a_run_without_the_toggle(app: httpx.Client) -> None:
    mirrored = SOURCE / "mirrored"
    mirrored.mkdir(exist_ok=True)
    (mirrored / "stays.txt").write_text("stays\n")
    (mirrored / "goes.txt").write_text("goes\n")
    arrived = DEST / "key" / "mirrored"
    write_config(Folder("mirrored", "/data/mirrored", "/mnt/backup/key/mirrored", mirror=True))
    assert run_and_wait(app)["outcome"] == "completed"
    assert (arrived / "goes.txt").exists()

    (mirrored / "goes.txt").unlink()
    dry = run_and_wait(app, {"dry_run": True})
    assert dry["outcome"] == "completed", dry
    dry_log = app.get(f"/api/runs/{dry['id']}/log").text
    assert "deleting goes.txt" in dry_log
    # The counts are read from the summary of a real rsync
    assert "Dry run: mirrored: 0 files would be sent, 1 deleted" in dry_log
    assert "Dry run total: 0 files would be sent, 1 deleted" in dry_log
    assert (arrived / "goes.txt").exists(), "a dry run deletes nothing"

    record = run_and_wait(app)
    assert record["outcome"] == "completed", record
    assert record["delete"] is False, "nobody asked this run to delete"
    assert not (arrived / "goes.txt").exists()
    assert (arrived / "stays.txt").read_text() == "stays\n"


def test_a_mirror_folder_leaves_the_backup_of_an_empty_source_alone(app: httpx.Client) -> None:
    (SOURCE / "emptied").mkdir(exist_ok=True)
    write_config(Folder("mirrored", "/data/emptied", "/mnt/backup/key/mirrored", mirror=True))

    record = run_and_wait(app)

    assert record["outcome"] == "failed", record
    folder = record["folders"][0]  # type: ignore[index]
    assert str(folder["message"]).startswith("source directory is empty"), folder
    assert (DEST / "key" / "mirrored" / "stays.txt").read_text() == "stays\n"


def test_fake_super_keeps_owners_for_a_destination_user_that_is_not_root(
    app: httpx.Client,
) -> None:
    owners = SOURCE / "owners"
    owners.mkdir(exist_ok=True)
    for name, uid, mode in (("service-a.conf", 3000, 0o644), ("service-b.key", 2010, 0o600)):
        path = owners / name
        path.write_text(f"{name}\n")
        os.chown(path, uid, uid)
        path.chmod(mode)
    write_config(Folder("owners", "/data/owners", "/mnt/backup/key/owners", ownership="fake-super"))

    record = run_and_wait(app)

    assert record["outcome"] == "completed", record
    log = app.get(f"/api/runs/{record['id']}/log").text
    assert "--numeric-ids -M--fake-super" in log
    arrived = DEST / "key" / "owners"
    # On disk the files belong to the backup user; the real owner and mode are in the attribute
    assert (arrived / "service-a.conf").stat().st_uid == 1000
    assert os.getxattr(arrived / "service-a.conf", "user.rsync.%stat") == b"100644 0,0 3000:3000"
    assert os.getxattr(arrived / "service-b.key", "user.rsync.%stat") == b"100600 0,0 2010:2010"


def test_hard_linked_snapshots_arrive_linked_with_h(app: httpx.Client) -> None:
    snaps = SOURCE / "snaps"
    for day in ("daily.0", "daily.1"):
        (snaps / day).mkdir(parents=True, exist_ok=True)
    unchanged = snaps / "daily.1" / "unchanged.txt"
    unchanged.write_text("the same every day\n")
    (snaps / "daily.0" / "unchanged.txt").unlink(missing_ok=True)
    os.link(unchanged, snaps / "daily.0" / "unchanged.txt")
    write_config(Folder("snaps", "/data/snaps", "/mnt/backup/key/snaps", ["-H"]))

    record = run_and_wait(app)

    assert record["outcome"] == "completed", record
    arrived = DEST / "key" / "snaps"
    assert (arrived / "daily.0" / "unchanged.txt").stat().st_nlink == 2
    assert (arrived / "daily.0" / "unchanged.txt").samefile(arrived / "daily.1" / "unchanged.txt")


def test_stop_cancels_the_run_and_a_rerun_finishes(app: httpx.Client) -> None:
    # --bwlimit is in KB/s, so 30 MiB takes about a minute: plenty of time to stop it
    write_config(Folder("big", "/data/big", "/mnt/backup/key/big", ["--bwlimit=500"]))
    run_id = str(app.post("/api/runs", json={}).json()["run_id"])
    wait_until(
        lambda: (
            app.get("/api/status").json()["current_run"] is not None
            and "big" in app.get(f"/api/runs/{run_id}/log").text
        ),
        30,
        "the big folder to start copying",
    )
    time.sleep(2)

    cancelled_at = time.monotonic()
    response = app.post("/api/runs/current/cancel", json={})
    assert response.status_code == 202
    wait_until(lambda: outcome(app, run_id) != "running", 15, "the cancelled run to close")
    record = run_record(app, run_id)
    assert record["outcome"] == "cancelled", record
    assert record["reason"] == "user"
    assert time.monotonic() - cancelled_at < 12, "rsync should go within the grace period"
    assert app.get("/api/status").json()["state"] == "idle"

    write_config(Folder("big", "/data/big", "/mnt/backup/key/big"))
    rerun = run_and_wait(app)
    assert rerun["outcome"] == "completed", rerun
    assert (DEST / "key" / "big" / "blob.bin").stat().st_size == 30 * 1024 * 1024


def test_second_start_during_a_run_is_refused(app: httpx.Client) -> None:
    write_config(Folder("big", "/data/big", "/mnt/backup/key/big-again", ["--bwlimit=500"]))
    first = app.post("/api/runs", json={})
    assert first.status_code == 202
    second = app.post("/api/runs", json={})
    assert second.status_code == 409
    app.post("/api/runs/current/cancel", json={})
    wait_until(lambda: app.get("/api/status").json()["state"] == "idle", 15, "idle")


def test_pool_status_keeps_the_v1_shape_with_truenas_off(app: httpx.Client) -> None:
    body = app.get("/api/pool_status").json()
    assert body == {"sync_errors": 0, "truenas": "disabled"}


def test_history_and_logs_are_served(app: httpx.Client) -> None:
    runs = app.get("/api/runs").json()
    assert len(runs) >= 4
    outcomes = {r["outcome"] for r in runs}
    assert {"completed", "cancelled"} <= outcomes
    log = app.get(f"/api/runs/{runs[0]['id']}/log")
    assert log.status_code == 200
    assert log.headers["X-Log-Complete"] == "true"


def test_password_authentication_works_too() -> None:
    client = wait_for_app(APP_PASSWORD_URL, PASSWORD_INSTANCE_TOKEN)
    try:
        _check_password_instance(client)
    finally:
        client.close()


def test_the_page_saves_the_settings_in_a_read_only_container() -> None:
    """Root with DAC_READ_SEARCH alone, a read-only file system, and /config its own: the save
    is a temporary file and a rename inside /config, and nothing else is written."""
    client = wait_for_app(APP_PASSWORD_URL, PASSWORD_INSTANCE_TOKEN)
    try:
        before = (APP_PASSWORD_CONFIG / "config.yaml").read_text()
        assert httpx.get(f"{APP_PASSWORD_URL}/api/settings").status_code == 401, "no login, no form"
        loaded = client.get("/api/settings").json()
        assert loaded["environment"]["REMOTE_USER"] == "pwuser"
        assert loaded["environment"]["SSH_PASSWORD"] == "**********"

        loaded["values"]["folders"].append(
            {"source": "/data/big", "destination": "/mnt/backup/password/big", "enabled": False}
        )
        loaded["values"]["notify"]["name"] = "stack"
        saved = client.put(
            "/api/settings", json={"base": loaded["base"], "values": loaded["values"]}
        )

        assert saved.status_code == 200, saved.text
        text = (APP_PASSWORD_CONFIG / "config.yaml").read_text()
        assert text.startswith("# Written by the page of remotebackups")
        assert "/mnt/backup/password/big" in text and "name: stack" in text
        assert (APP_PASSWORD_CONFIG / "config.yaml.bak").read_text() == before
        names = [f["name"] for f in client.get("/api/folders").json()]
        assert names == ["docs", "big"], "the service reads the new file at once"

        # A save that the start would refuse leaves the file as it is
        loaded = client.get("/api/settings").json()
        loaded["values"]["remote"] = {"host": "elsewhere.example"}
        refused = client.put(
            "/api/settings", json={"base": loaded["base"], "values": loaded["values"]}
        )
        assert refused.status_code == 422
        assert "remote.host: moved to the environment" in refused.json()["problems"][0]
        assert (APP_PASSWORD_CONFIG / "config.yaml").read_text() == text
    finally:
        client.close()


def _check_password_instance(client: httpx.Client) -> None:
    # This instance has its own /config volume: write the config through the API's view of it
    status = client.get("/api/status").json()
    assert status["remote"]["ok"] is True, status["remote"]
    (APP_PASSWORD_CONFIG / "config.yaml").write_text(
        NO_SCHEDULE
        + "folders:\n  - source: /data/docs\n    destination: /mnt/backup/password/docs\n"
    )
    record = run_and_wait(client)
    assert record["outcome"] == "completed", record
    assert (DEST / "password" / "docs" / "hello.txt").read_text() == "hello\n"
