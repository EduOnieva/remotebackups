import logging

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from starlette.types import Message, Receive, Scope, Send

from remotebackups.config import ConfigError, FolderConfig
from remotebackups.config.schema import NotifyConfig, Ownership, RsyncConfig
from remotebackups.notify import NotifyError
from remotebackups.sync import FolderStatus, RunOutcome
from remotebackups.truenas.models import AlertInfo, PoolInfo
from remotebackups.truenas.service import TrueNASDetails
from remotebackups.web import create_app
from tests.fakes.web import Harness, make_services


async def test_status_when_idle_with_no_history(client: AsyncClient, harness: Harness) -> None:
    harness.remote.ok = None
    harness.remote.message = "not checked yet"
    harness.remote.checked_at = None
    response = await client.get("/api/status")

    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "idle"
    assert body["current_run"] is None
    assert body["last_run"] is None
    assert body["next_run_at"] is None
    assert body["schedule"] == "30 2 * * 1"
    assert body["remote"] == {
        "host": "10.0.0.9",
        "user": "backup",
        "port": 22,
        "auth": "key",
        "host_key_policy": "tofu",
        "ok": None,
        "message": "not checked yet",
        "checked_at": None,
    }
    assert body["truenas_enabled"] is False
    assert body["dark_theme"] is True
    assert body["locale"] is None
    assert body["clock"] == "24h"
    assert body["version"] == "2.0.0-test"


async def test_status_during_a_run(client: AsyncClient, harness: Harness) -> None:
    harness.finished_run(RunOutcome.COMPLETED_WITH_ERRORS, failed=1)
    started = (await client.post("/api/runs", json={"delete": True})).json()

    body = (await client.get("/api/status")).json()
    assert body["state"] == "running"
    assert body["current_run"]["id"] == started["run_id"]
    assert body["current_run"]["delete"] is True
    assert body["current_run"]["current_folder"] == "docs"
    assert body["current_run"]["folders_total"] == 2
    assert body["last_run"]["outcome"] == "completed_with_errors"
    assert body["last_run"]["folders_failed"] == 1


async def test_check_remote_probes_now_and_returns_the_result(
    client: AsyncClient, harness: Harness
) -> None:
    harness.remote.ok = False
    harness.remote.message = "Connection refused"
    harness.remote.next_ok = True

    response = await client.post("/api/remote/check")

    assert response.status_code == 200
    assert harness.remote.probes == 1
    assert response.json()["ok"] is True
    assert (await client.get("/api/status")).json()["remote"]["ok"] is True


async def test_check_now_during_a_run_answers_with_a_sentence_and_checks_nothing(
    client: AsyncClient, harness: Harness
) -> None:
    await client.post("/api/runs")

    response = await client.post("/api/remote/check")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "no check while a run is going: the run itself shows whether the destination answers"
    )
    assert harness.remote.probes == 0


async def test_folders(client: AsyncClient) -> None:
    body = (await client.get("/api/folders")).json()
    assert [f["name"] for f in body] == ["docs", "photos"]
    assert body[0]["source_exists"] is True
    assert body[0]["allow_delete"] is True


async def test_pause_and_resume_a_folder(client: AsyncClient, harness: Harness) -> None:
    paused = await client.put("/api/folders/photos", json={"paused": True})
    assert paused.status_code == 200
    assert paused.json()["paused"] is True
    listed = (await client.get("/api/folders")).json()
    assert [(f["name"], f["paused"]) for f in listed] == [("docs", False), ("photos", True)]
    assert harness.paths.pauses_file.exists()

    resumed = await client.put("/api/folders/photos", json={"paused": False})
    assert resumed.json()["paused"] is False
    assert not harness.paths.pauses_file.exists()


async def test_pause_and_resume_the_schedule(client: AsyncClient, harness: Harness) -> None:
    harness.next_run_at = harness.clock.now()
    assert (await client.get("/api/status")).json()["schedule_paused"] is False

    paused = await client.put("/api/schedule", json={"paused": True})
    assert paused.status_code == 200
    assert paused.json()["paused"] is True
    assert paused.json()["cron"] == harness.config.schedule.cron
    assert (await client.get("/api/status")).json()["schedule_paused"] is True
    assert harness.paths.pauses_file.exists()

    resumed = await client.put("/api/schedule", json={"paused": False})
    assert resumed.json()["paused"] is False
    assert not harness.paths.pauses_file.exists()


async def test_pausing_a_disabled_schedule_is_refused(
    client: AsyncClient, harness: Harness
) -> None:
    harness.config = harness.config.model_copy(
        update={"schedule": harness.config.schedule.model_copy(update={"cron": None})}
    )
    response = await client.put("/api/schedule", json={"paused": True})
    assert response.status_code == 400
    assert "no schedule to pause" in response.json()["detail"]


async def test_pause_is_refused_while_a_run_is_active(
    client: AsyncClient, harness: Harness
) -> None:
    await client.post("/api/runs")
    response = await client.put("/api/folders/docs", json={"paused": True})
    assert response.status_code == 409
    assert "while a run is active" in response.json()["detail"]
    assert harness.engine.current is not None


async def test_pause_needs_a_known_folder_that_the_file_enables(
    client: AsyncClient, harness: Harness
) -> None:
    assert (await client.put("/api/folders/nope", json={"paused": True})).status_code == 404

    disabled = FolderConfig(name="old", source="/data/old", destination="/mnt/old", enabled=False)
    harness.config = harness.config.model_copy(
        update={"folders": [*harness.config.folders, disabled]}
    )
    response = await client.put("/api/folders/old", json={"paused": True})
    assert response.status_code == 400
    assert "disabled in config.yaml" in response.json()["detail"]
    assert (await client.get("/api/folders")).json()[2] == {
        "name": "old",
        "source": "/data/old",
        "destination": "/mnt/old",
        "enabled": False,
        "paused": False,
        "allow_delete": True,
        "mirror": False,
        "source_exists": False,
        "ownership": "off",
        "ownership_differs": False,
    }


async def test_start_run_accepted_then_conflict(client: AsyncClient, harness: Harness) -> None:
    first = await client.post("/api/runs", json={"delete": False, "folders": ["docs"]})
    assert first.status_code == 202
    assert first.json()["state"] == "running"
    assert harness.engine.starts[0].folders == ["docs"]

    second = await client.post("/api/runs")
    assert second.status_code == 409
    assert first.json()["run_id"] in second.json()["detail"]


async def test_a_run_started_from_the_page_is_one_line_in_the_containers_log(
    client: AsyncClient, harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="remotebackups.web.api"):
        whole = (await client.post("/api/runs")).json()["run_id"]
        harness.engine.current = None
        body = {"dry_run": True, "folders": ["docs"]}
        one = (await client.post("/api/runs", json=body)).json()["run_id"]
        assert (await client.post("/api/runs")).status_code == 409

    ours = [e.getMessage() for e in caplog.records if e.name == "remotebackups.web.api"]
    assert ours == [
        f"Manual run {whole} started from the UI: delete=False dry_run=False folders=all",
        f"Manual run {one} started from the UI: delete=False dry_run=True folders=docs",
    ]


async def test_start_run_without_body_uses_defaults(client: AsyncClient, harness: Harness) -> None:
    assert (await client.post("/api/runs")).status_code == 202
    assert harness.engine.starts[0].delete is False
    assert harness.engine.starts[0].dry_run is False
    assert harness.engine.starts[0].folders is None


async def test_dry_run_is_passed_on_and_shown(client: AsyncClient, harness: Harness) -> None:
    assert (await client.post("/api/runs", json={"dry_run": True})).status_code == 202
    assert harness.engine.starts[0].dry_run is True
    status = (await client.get("/api/status")).json()
    assert status["current_run"]["dry_run"] is True


async def test_mutating_routes_refuse_what_a_cross_site_form_can_send(
    client: AsyncClient, harness: Harness
) -> None:
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert (await client.post("/api/runs", headers=form)).status_code == 403
    assert (await client.post("/api/runs/current/cancel", headers=form)).status_code == 403
    assert (await client.post("/api/remote/check", headers=form)).status_code == 403
    assert (await client.delete("/api/runs", headers=form)).status_code == 403
    # Same-origin JSON, as the page sends it, and a cross-site request with the right type
    assert (
        await client.post("/api/runs", headers={"Sec-Fetch-Site": "same-origin"})
    ).status_code == 202
    assert (
        await client.post("/api/runs/current/cancel", headers={"Sec-Fetch-Site": "cross-site"})
    ).status_code == 403
    # A browser without Sec-Fetch-Site still names the origin; only ours may pass, where
    # "ours" behind a reverse proxy is what X-Forwarded-Host says
    cancel = "/api/runs/current/cancel"
    assert (await client.post(cancel, headers={"Origin": "http://evil.example"})).status_code == 403
    assert (await client.post(cancel, headers={"Origin": "null"})).status_code == 403
    assert (await client.post(cancel, headers={"Origin": "http://test"})).status_code == 202
    proxied = {"Origin": "https://backups.example.net", "X-Forwarded-Host": "backups.example.net"}
    assert (await client.post(cancel, headers=proxied)).status_code == 202
    assert harness.engine.starts and harness.engine.cancelled == ["user", "user"]


async def test_start_run_with_unknown_folder_is_400(client: AsyncClient) -> None:
    response = await client.post("/api/runs", json={"folders": ["nope"]})
    assert response.status_code == 400
    assert "nope" in response.json()["detail"]


async def test_cancel(client: AsyncClient, harness: Harness) -> None:
    assert (await client.post("/api/runs/current/cancel")).status_code == 404
    run_id = (await client.post("/api/runs")).json()["run_id"]

    response = await client.post("/api/runs/current/cancel")
    assert response.status_code == 202
    assert response.json() == {"run_id": run_id, "state": "cancelling"}
    assert harness.engine.cancelled == ["user"]


async def test_list_and_get_runs(client: AsyncClient, harness: Harness) -> None:
    older = harness.finished_run()
    newer = harness.finished_run(RunOutcome.FAILED, failed=2)

    listed = (await client.get("/api/runs?limit=1")).json()
    assert [r["id"] for r in listed] == [newer.id]
    assert listed[0]["folders_failed"] == 2
    assert listed[0]["files_deleted"] == 0
    assert listed[0]["duration_s"] == 0

    detail = (await client.get(f"/api/runs/{older.id}")).json()
    assert detail["id"] == older.id
    assert [f["status"] for f in detail["folders"]] == ["ok", "ok"]
    assert detail["log_lines_dropped"] == 0

    assert (await client.get("/api/runs/missing")).status_code == 404
    assert (await client.get("/api/runs?limit=0")).status_code == 422


async def test_log_chunks_with_offsets(client: AsyncClient, harness: Harness) -> None:
    run = harness.finished_run()

    first = await client.get(f"/api/runs/{run.id}/log?max_bytes=9")
    assert first.status_code == 200
    assert first.text == "line one\n"
    assert first.headers["X-Log-Offset"] == "9"
    assert first.headers["X-Log-Complete"] == "false"

    rest = await client.get(f"/api/runs/{run.id}/log?offset=9")
    assert rest.text == "line two\n"
    assert rest.headers["X-Log-Complete"] == "true"

    assert (await client.get("/api/runs/missing/log")).status_code == 404


async def test_run_ids_outside_the_generated_format_are_not_found(client: AsyncClient) -> None:
    for odd in ("missing", "20261030T083932Z-65d0.json", "..", "%2e%2e%2fconfig"):
        assert (await client.get(f"/api/runs/{odd}/log")).status_code == 404
        assert (await client.get(f"/api/runs/{odd}/log/download")).status_code == 404


async def test_log_tail_starts_at_a_line_boundary(client: AsyncClient, harness: Harness) -> None:
    run = harness.finished_run()  # log is "line one\nline two\n", 18 bytes

    response = await client.get(f"/api/runs/{run.id}/log?tail=12")
    assert response.text == "line two\n", "the cut inside 'line one' moves to the next line"
    assert response.headers["X-Log-Start"] == "9"
    assert response.headers["X-Log-Offset"] == "18"
    assert response.headers["X-Log-Complete"] == "true"

    whole = await client.get(f"/api/runs/{run.id}/log?tail=1000")
    assert whole.text == "line one\nline two\n"
    assert whole.headers["X-Log-Start"] == "0"


async def test_log_tail_of_a_running_log_leaves_the_half_written_line_out(
    client: AsyncClient, harness: Harness
) -> None:
    run_id = (await client.post("/api/runs")).json()["run_id"]
    harness.history.log_path(run_id).write_text("started\ncopying a\npart")

    response = await client.get(f"/api/runs/{run_id}/log?tail=1000")
    assert response.text == "started\ncopying a\n"
    assert response.headers["X-Log-Offset"] == "18", "where a stream picks the line up whole"
    assert response.headers["X-Log-Complete"] == "false"

    # No newline in the whole chunk: the cut is shown rather than nothing at all
    harness.history.log_path(run_id).write_text("x" * 30)
    assert (await client.get(f"/api/runs/{run_id}/log?tail=10")).text == "x" * 10


async def test_log_download_serves_the_whole_file(
    client: AsyncClient, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = harness.finished_run()
    monkeypatch.setattr("remotebackups.web.api.MAX_LOG_CHUNK", 7)  # a log of several pieces

    response = await client.get(f"/api/runs/{run.id}/log/download")
    assert response.status_code == 200
    assert response.text == "line one\nline two\n"
    assert response.headers["content-length"] == "18"
    assert response.headers["content-type"].startswith("text/plain")
    assert f'filename="{run.id}.log"' in response.headers["content-disposition"]

    assert (await client.get("/api/runs/missing/log/download")).status_code == 404


async def test_a_running_log_downloads_as_it_was_when_the_download_began(
    client: AsyncClient, harness: Harness
) -> None:
    run_id = (await client.post("/api/runs")).json()["run_id"]
    path = harness.history.log_path(run_id)
    path.write_text("started\ncopying a\n")
    app = create_app(make_services(harness))

    async def while_rsync_writes(scope: Scope, receive: Receive, send: Send) -> None:
        async def send_then_grow(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.start":  # the length is announced
                with path.open("a") as log:
                    log.write("copying b\n")

        await app(scope, receive, send_then_grow)

    transport = ASGITransport(app=while_rsync_writes)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get(f"/api/runs/{run_id}/log/download")

    assert response.headers["content-length"] == "18"
    assert response.text == "started\ncopying a\n", "one byte more and a real server breaks off"


async def test_clear_history(client: AsyncClient, harness: Harness) -> None:
    harness.finished_run()
    assert (await client.delete("/api/runs")).status_code == 204
    assert (await client.get("/api/runs")).json() == []

    await client.post("/api/runs")
    assert (await client.delete("/api/runs")).status_code == 409


async def test_config_is_redacted(client: AsyncClient, harness: Harness) -> None:
    harness.config.truenas.api_key = SecretStr("1-secret")
    body = (await client.get("/api/config")).json()
    assert body["folders"][0]["name"] == "docs"
    assert body["truenas"]["api_key"] == "**********"


async def test_pool_status_compat_shapes(client: AsyncClient, harness: Harness) -> None:
    assert (await client.get("/api/pool_status")).json() == {
        "sync_errors": 0,
        "truenas": "disabled",
    }

    harness.finished_run(RunOutcome.COMPLETED_WITH_ERRORS, failed=1)
    harness.truenas.enabled = True
    harness.truenas.answer = {"alerts": 2, "disk-0": "3.42 TB", "disk-1": "0.5 TB"}
    assert (await client.get("/api/pool_status")).json() == {
        "sync_errors": 1,
        "alerts": 2,
        "disk-0": "3.42 TB",
        "disk-1": "0.5 TB",
    }

    harness.truenas.answer = {"error": "Failed to connect to TrueNAS: unreachable"}
    body = (await client.get("/api/pool_status")).json()
    assert body["sync_errors"] == 1
    assert body["error"].startswith("Failed to connect")


async def test_truenas_details_endpoint(client: AsyncClient, harness: Harness) -> None:
    assert (await client.get("/api/truenas")).json()["enabled"] is False

    harness.truenas.enabled = True
    harness.truenas.detail = TrueNASDetails(
        enabled=True,
        fetched_at=harness.clock.now(),
        pools=[
            PoolInfo(
                name="backup-disk-0",
                alias="disk-0",
                status="ONLINE",
                healthy=True,
                size=1000,
                allocated=850,
                free=150,
            )
        ],
        alerts=[AlertInfo(level="CRITICAL", text="Pool faulted")],
    )
    body = (await client.get("/api/truenas")).json()
    assert body["enabled"] is True
    assert body["pools"][0]["alias"] == "disk-0"
    assert body["pools"][0]["used_pct"] == 85.0
    assert body["alerts"][0]["rank"] == 5
    assert body["fetched_at"] is not None


async def test_healthz(client: AsyncClient, harness: Harness) -> None:
    ok = await client.get("/healthz")
    assert ok.status_code == 200
    assert ok.json()["status"] == "ok"

    harness.scheduler_alive = False
    degraded = await client.get("/healthz")
    assert degraded.status_code == 503
    assert degraded.json() == {
        "status": "degraded",
        "version": "2.0.0-test",
        "reasons": ["scheduler is not running"],
        "next_run_at": None,
    }


async def test_healthz_turns_503_when_the_copies_have_stopped(
    client: AsyncClient, harness: Harness
) -> None:
    harness.copies_stopped = "the copies have stopped: the last good run ended 2026-12-20 02:30"

    stopped = await client.get("/healthz")

    assert stopped.status_code == 503
    assert stopped.json()["status"] == "degraded"
    assert stopped.json()["reasons"] == [
        "the copies have stopped: the last good run ended 2026-12-20 02:30"
    ]
    # The page and the API stay up: the reason is for whoever watches the container
    assert (await client.get("/api/status")).status_code == 200


async def test_index_page_carries_the_theme(client: AsyncClient, harness: Harness) -> None:
    page = await client.get("/")
    assert page.status_code == 200
    assert 'data-theme="dark"' in page.text
    assert "backup@10.0.0.9" in page.text

    harness.config.ui.dark_theme = False
    assert 'data-theme="light"' in (await client.get("/")).text


BROKEN = ConfigError(["folders[0].source: source must be an absolute path (got 'relative')"])


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/status"),
        ("GET", "/api/folders"),
        ("GET", "/api/config"),
        ("PUT", "/api/schedule"),
        ("PUT", "/api/folders/docs"),
        ("POST", "/api/remote/check"),
    ],
)
async def test_a_broken_config_answers_503_with_the_problem(
    client: AsyncClient, harness: Harness, method: str, path: str
) -> None:
    harness.config_error = BROKEN
    response = await client.request(method, path, json={"paused": True})

    assert response.status_code == 503
    assert response.json() == {
        "detail": "configuration is invalid: folders[0].source: source must be an absolute "
        "path (got 'relative')"
    }


async def test_a_broken_config_leaves_the_page_health_and_history_up(
    client: AsyncClient, harness: Harness
) -> None:
    harness.finished_run()
    harness.config_error = BROKEN

    page = await client.get("/")
    assert page.status_code == 200
    assert "configuration is invalid" in page.text
    assert (await client.get("/healthz")).status_code == 200
    assert len((await client.get("/api/runs")).json()) == 1


async def test_static_assets_are_served(client: AsyncClient) -> None:
    assert (await client.get("/static/app.js")).status_code == 200
    assert (await client.get("/static/app.css")).status_code == 200
    assert (await client.get("/static/favicon.svg")).status_code == 200


async def test_custom_css_and_js_are_loaded_only_when_present(
    client: AsyncClient, harness: Harness
) -> None:
    page = (await client.get("/")).text
    assert "/custom.css" not in page
    assert "/custom.js" not in page
    assert (await client.get("/custom.css")).status_code == 404
    assert (await client.get("/custom.js")).status_code == 404

    (harness.paths.config_dir / "custom.css").write_text(":root { --accent: hotpink; }\n")
    (harness.paths.config_dir / "custom.js").write_text("console.log('hi');\n")
    page = (await client.get("/")).text
    # After the page's own files, so the user's rules win on equal specificity
    assert page.index('href="/static/app.css"') < page.index('href="/custom.css"')
    assert page.index('src="/static/app.js"') < page.index('src="/custom.js"')

    css = await client.get("/custom.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert css.headers["cache-control"] == "no-cache"
    assert "hotpink" in css.text
    js = await client.get("/custom.js")
    assert js.headers["content-type"].startswith("text/javascript")
    assert "console.log" in js.text


async def test_each_folder_reports_its_ownership_mode_and_whether_it_differs(
    client: AsyncClient, harness: Harness
) -> None:
    docs, photos = harness.config.folders
    music = FolderConfig(source="/data/music", destination="/mnt/backup/music")
    harness.config = harness.config.model_copy(
        update={
            "rsync": RsyncConfig(ownership=Ownership.PRESERVE),
            "folders": [
                docs.model_copy(update={"ownership": Ownership.FAKE_SUPER}),
                photos.model_copy(update={"ownership": Ownership.PRESERVE}),
                music,
            ],
        }
    )
    folders = (await client.get("/api/folders")).json()
    assert [(f["ownership"], f["ownership_differs"]) for f in folders] == [
        ("fake-super", True),
        ("preserve", False),  # its own, and the same as for all
        ("preserve", False),
    ]


async def test_a_test_message_is_sent_on_request(client: AsyncClient, harness: Harness) -> None:
    response = await client.post("/api/notify/test")
    assert response.status_code == 204
    assert harness.notifications == 1


async def test_a_test_message_that_fails_says_why(client: AsyncClient, harness: Harness) -> None:
    harness.config = harness.config.model_copy(
        update={"notify": NotifyConfig(url=SecretStr("https://ntfy.example/backups"))}
    )
    harness.notify_error = NotifyError("the message was not delivered: HTTP Error 404: Not Found")
    response = await client.post("/api/notify/test")
    assert response.status_code == 502
    assert response.json()["detail"] == "the message was not delivered: HTTP Error 404: Not Found"

    harness.config = harness.config.model_copy(update={"notify": NotifyConfig()})
    harness.notify_error = NotifyError("NOTIFY_URL is not set")
    assert (await client.post("/api/notify/test")).status_code == 400


async def test_the_status_says_whether_messages_are_set_up(
    client: AsyncClient, harness: Harness
) -> None:
    assert (await client.get("/api/status")).json()["notify"] is False
    harness.config = harness.config.model_copy(
        update={"notify": NotifyConfig(url=SecretStr("https://ntfy.example/backups"))}
    )
    assert (await client.get("/api/status")).json()["notify"] is True


async def test_each_folder_says_whether_it_mirrors(client: AsyncClient, harness: Harness) -> None:
    docs, photos = harness.config.folders
    harness.config = harness.config.model_copy(
        update={"folders": [docs.model_copy(update={"mirror": True}), photos]}
    )
    folders = (await client.get("/api/folders")).json()
    assert [(f["name"], f["mirror"]) for f in folders] == [("docs", True), ("photos", False)]


async def test_a_folder_with_a_warning_is_counted_on_its_own(
    client: AsyncClient, harness: Harness
) -> None:
    run = harness.finished_run(warned=1)

    summary = (await client.get("/api/runs?limit=1")).json()[0]
    assert (summary["folders_ok"], summary["folders_warned"], summary["folders_failed"]) == (
        1,
        1,
        0,
    )
    assert summary["outcome"] == "completed"
    detail = (await client.get(f"/api/runs/{run.id}")).json()
    assert [f["status"] for f in detail["folders"]] == ["warning", "ok"]
    # A dashboard that counts errors sees none
    assert (await client.get("/api/pool_status")).json()["sync_errors"] == 0
    assert (await client.get("/api/status")).json()["last_run"]["folders_warned"] == 1


async def test_a_locked_instance_says_so_and_refuses_a_run_with_delete(
    client: AsyncClient, harness: Harness
) -> None:
    assert (await client.get("/api/status")).json()["allow_delete"] is True
    assert (await client.get("/api/folders")).json()[0]["allow_delete"] is True

    harness.config.allow_delete = False

    assert (await client.get("/api/status")).json()["allow_delete"] is False
    # What holds in the end for each folder: its own switch under the lock
    assert [f["allow_delete"] for f in (await client.get("/api/folders")).json()] == [False, False]
    refused = await client.post("/api/runs", json={"delete": True})
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        "this instance never deletes (ALLOW_DELETE=false); start the run without --delete"
    )
    assert harness.engine.starts == []
    assert (await client.post("/api/runs", json={})).status_code == 202


async def test_runs_can_be_asked_for_in_pages_with_the_total_in_a_header(
    client: AsyncClient, harness: Harness
) -> None:
    ids = [harness.finished_run().id for _ in range(5)][::-1]  # newest first

    first = await client.get("/api/runs?limit=2")
    assert [r["id"] for r in first.json()] == ids[:2]
    assert first.headers["X-Total-Count"] == "5"
    assert isinstance(first.json(), list), "the answer stays a plain list"

    second = await client.get("/api/runs?limit=2&offset=2")
    assert [r["id"] for r in second.json()] == ids[2:4]
    assert second.headers["X-Total-Count"] == "5"

    assert (await client.get("/api/runs?limit=2&offset=4")).json()[0]["id"] == ids[4]
    assert (await client.get("/api/runs?offset=99")).json() == []
    assert (await client.get("/api/runs?offset=-1")).status_code == 422


@pytest.mark.parametrize("outcome", [RunOutcome.FAILED, RunOutcome.ABORTED])
async def test_sync_errors_counts_the_folders_a_run_never_reached(
    client: AsyncClient, harness: Harness, outcome: RunOutcome
) -> None:
    """A night without the SSH key once showed 0 errors on the dashboard: its folders were
    skipped, not failed."""
    run = harness.finished_run(outcome)
    for folder in run.folders:
        folder.status = FolderStatus.SKIPPED
    harness.history.save(run)
    assert (await client.get("/api/pool_status")).json()["sync_errors"] == len(run.folders)

    # Trying it out with a dry run copies nothing, so the number stays
    rehearsal = harness.finished_run()
    rehearsal.dry_run = True
    harness.history.save(rehearsal)
    assert (await client.get("/api/pool_status")).json()["sync_errors"] == len(run.folders)

    harness.finished_run()
    assert (await client.get("/api/pool_status")).json()["sync_errors"] == 0


async def test_a_run_somebody_stopped_is_no_error(client: AsyncClient, harness: Harness) -> None:
    run = harness.finished_run(RunOutcome.CANCELLED)
    run.folders[-1].status = FolderStatus.SKIPPED
    harness.history.save(run)
    assert (await client.get("/api/pool_status")).json()["sync_errors"] == 0
