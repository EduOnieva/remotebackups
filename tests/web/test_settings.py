"""The settings through the API: who may read and change them, and what a save answers."""

import logging
import os
from collections.abc import AsyncIterator, Callable

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from remotebackups.config import EnvSettings, load_config
from remotebackups.config.editor import SettingsEditor
from remotebackups.paths import ConfigPaths
from remotebackups.web import create_app
from tests.fakes.web import WEB_TOKEN, Harness, make_services

JSON = {"Content-Type": "application/json"}
PERSON = {"Authorization": f"Bearer {WEB_TOKEN}", **JSON}
READ_TOKEN = "a-token-that-only-reads"
FILE = """folders:
  - source: /data/docs
    destination: /mnt/backup/docs
"""


@pytest.fixture
def make_app(
    harness: Harness, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., FastAPI]:
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    monkeypatch.setenv("SSH_PASSWORD", "hunter2")
    paths.config_file.write_text(FILE)

    def _make(*, editing: bool = True) -> FastAPI:
        harness.settings = SettingsEditor(paths, EnvSettings()) if editing else None
        return create_app(make_services(harness), web_token=WEB_TOKEN, read_token=READ_TOKEN)

    return _make


@pytest.fixture
async def http(make_app: Callable[..., FastAPI]) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=make_app()), base_url="http://test") as c:
        yield c


async def test_a_person_reads_the_settings_and_the_environment_beside_them(
    http: AsyncClient,
) -> None:
    assert (await http.get("/api/status", headers=PERSON)).json()["edit_config"] is True

    response = await http.get("/api/settings", headers=PERSON)

    assert response.status_code == 200
    body = response.json()
    assert sorted(body) == ["base", "environment", "values"]
    assert body["values"]["folders"][0]["name"] == "docs"
    assert "remote" not in body["values"], "the destination is not a setting of the file"
    assert body["environment"]["REMOTE_HOST"] == "nas.example"
    assert body["environment"]["SSH_PASSWORD"] == "**********"
    assert "hunter2" not in response.text


async def test_a_save_changes_the_file_and_the_log_names_what_changed(
    http: AsyncClient, paths: ConfigPaths, caplog: pytest.LogCaptureFixture
) -> None:
    loaded = (await http.get("/api/settings", headers=PERSON)).json()
    loaded["values"]["schedule"]["cron"] = "0 4 * * *"
    loaded["values"]["notify"]["name"] = "a-private-name"

    with caplog.at_level(logging.INFO, logger="remotebackups.web.settings"):
        saved = await http.put(
            "/api/settings",
            headers=PERSON,
            json={"base": loaded["base"], "values": loaded["values"]},
        )

    assert saved.status_code == 200
    assert saved.json()["values"]["schedule"]["cron"] == "0 4 * * *"
    assert saved.json()["base"] != loaded["base"]
    assert load_config(paths, EnvSettings()).schedule.cron == "0 4 * * *"
    assert (paths.config_dir / "config.yaml.bak").read_text() == FILE
    assert "Settings saved: user=- via=token changed=schedule.cron, notify.name" in caplog.text
    assert "a-private-name" not in caplog.text, "names of what changed, never a value"


async def test_a_save_that_would_be_refused_answers_422_with_the_lines_of_the_start(
    http: AsyncClient, paths: ConfigPaths, caplog: pytest.LogCaptureFixture
) -> None:
    loaded = (await http.get("/api/settings", headers=PERSON)).json()
    loaded["values"]["schedule"]["cron"] = "whenever"
    loaded["values"]["remote"] = {"host": "evil.example"}

    with caplog.at_level(logging.WARNING, logger="remotebackups.web.settings"):
        refused = await http.put(
            "/api/settings",
            headers=PERSON,
            json={"base": loaded["base"], "values": loaded["values"]},
        )

    assert refused.status_code == 422
    assert refused.json()["problems"] == [
        "remote.host: moved to the environment in 3.0: set REMOTE_HOST, and take the key out of "
        "config.yaml",
        "schedule.cron: is not a valid cron expression (got 'whenever')",
    ]
    assert refused.json()["detail"].startswith("the settings were not saved: remote.host:")
    assert paths.config_file.read_text() == FILE
    assert "Settings not saved: user=- via=token problems=2" in caplog.text


async def test_a_file_changed_meanwhile_answers_409_and_is_left_alone(
    http: AsyncClient, paths: ConfigPaths
) -> None:
    loaded = (await http.get("/api/settings", headers=PERSON)).json()
    over_ssh = FILE + "schedule: {cron: '0 5 * * *'}\n"
    paths.config_file.write_text(over_ssh)

    refused = await http.put(
        "/api/settings", headers=PERSON, json={"base": loaded["base"], "values": loaded["values"]}
    )

    assert refused.status_code == 409
    assert "changed since this form was loaded" in refused.json()["detail"]
    assert paths.config_file.read_text() == over_ssh


async def test_the_read_only_token_never_sees_or_changes_the_settings(
    http: AsyncClient, paths: ConfigPaths
) -> None:
    card = {"Authorization": f"Bearer {READ_TOKEN}", **JSON}
    assert (await http.get("/api/settings", headers=card)).status_code == 403
    changed = await http.put("/api/settings", headers=card, json={"base": "x", "values": {}})
    assert changed.status_code == 403
    assert paths.config_file.read_text() == FILE


async def test_without_a_login_the_settings_are_closed(http: AsyncClient) -> None:
    assert (await http.get("/api/settings")).status_code == 401
    assert (await http.put("/api/settings", headers=JSON, json={})).status_code == 401


async def test_a_save_obeys_the_same_origin_guard(http: AsyncClient, paths: ConfigPaths) -> None:
    loaded = (await http.get("/api/settings", headers=PERSON)).json()
    hostile = await http.put(
        "/api/settings",
        headers={**PERSON, "Origin": "https://evil.example"},
        json={"base": loaded["base"], "values": loaded["values"]},
    )
    assert hostile.status_code == 403
    assert paths.config_file.read_text() == FILE


async def test_without_a_login_only_the_second_switch_opens_the_editor(
    make_app: Callable[..., FastAPI],
    harness: Harness,
    paths: ConfigPaths,
    caplog: pytest.LogCaptureFixture,
) -> None:
    make_app()  # sets the editor up
    app = create_app(make_services(harness))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        assert (await http.get("/api/settings")).status_code == 403

    harness.edit_without_login = True
    app = create_app(make_services(harness))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        assert "settings.js" in (await http.get("/")).text
        loaded = (await http.get("/api/settings")).json()
        assert loaded["environment"]["SSH_PASSWORD"] == "**********"
        body = {"base": loaded["base"], "values": loaded["values"] | {"ui": {"clock": "12h"}}}

        for hostile in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            refused = await http.put("/api/settings", headers=hostile, json=body)
            assert refused.status_code == 403, "another site's page is still kept out"
        assert paths.config_file.read_text() == FILE

        with caplog.at_level(logging.INFO, logger="remotebackups.web.settings"):
            assert (await http.put("/api/settings", json=body)).status_code == 200
    assert "12h" in paths.config_file.read_text()
    assert "Settings saved: user=- via=no login changed=ui.clock" in caplog.text


async def test_with_the_switch_off_there_is_nothing_to_edit(
    make_app: Callable[..., FastAPI], paths: ConfigPaths
) -> None:
    app = make_app(editing=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        assert (await http.get("/api/status", headers=PERSON)).json()["edit_config"] is False
        assert (await http.get("/api/settings", headers=PERSON)).status_code == 404
        refused = await http.put("/api/settings", headers=PERSON, json={"base": "x", "values": {}})
        assert refused.status_code == 404
        assert "WEB_EDIT_CONFIG is off" in refused.json()["detail"]
    assert paths.config_file.read_text() == FILE


async def test_while_the_file_is_invalid_the_form_gets_the_problem_not_a_form(
    http: AsyncClient, paths: ConfigPaths
) -> None:
    paths.config_file.write_text("schedule: {cron: whenever}\n")
    response = await http.get("/api/settings", headers=PERSON)
    assert response.status_code == 503
    assert response.json()["detail"].startswith("configuration is invalid: schedule.cron:")


@pytest.mark.skipif(os.geteuid() == 0, reason="root with every capability writes anywhere")
async def test_a_folder_that_cannot_be_written_answers_with_the_reason(
    http: AsyncClient, paths: ConfigPaths, caplog: pytest.LogCaptureFixture
) -> None:
    loaded = (await http.get("/api/settings", headers=PERSON)).json()
    loaded["values"]["ui"]["clock"] = "12h"
    # What root without DAC_OVERRIDE meets in a config folder of another user
    paths.config_dir.chmod(0o555)
    try:
        with caplog.at_level(logging.ERROR, logger="remotebackups.web.settings"):
            failed = await http.put(
                "/api/settings",
                headers=PERSON,
                json={"base": loaded["base"], "values": loaded["values"]},
            )
    finally:
        paths.config_dir.chmod(0o755)

    assert failed.status_code == 500
    detail = failed.json()["detail"]
    assert detail.startswith("config.yaml was not written: Permission denied: ")
    assert detail.endswith("; the folder mounted at /config must belong to root")
    assert paths.config_file.read_text() == FILE
    assert "Settings not saved: user=- via=token reason=Permission denied: " in caplog.text
    assert not list(paths.config_dir.glob(".*.tmp"))
