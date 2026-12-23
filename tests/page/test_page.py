"""What a person sees and does on the page: buttons, dialogs, the live log, the cards."""

import re
from collections.abc import Callable

import pytest
from playwright.sync_api import Dialog, Page, Route, expect
from pydantic import SecretStr

from remotebackups.config import Config, ConfigError, EnvSettings, load_config
from remotebackups.config.paused import Pauses
from remotebackups.config.schema import FolderConfig, NotifyConfig, Ownership
from remotebackups.paths import ConfigPaths
from remotebackups.sync import RunOptions
from remotebackups.sync.models import RsyncStats
from remotebackups.truenas.service import TrueNASDetails
from tests.fakes.oidc import FakeProvider
from tests.fakes.web import WEB_TOKEN, Harness, wait_until

pytestmark = pytest.mark.page

# The en dash the page shows where there is no value
NO_VALUE = "\u2013"


def start_run(page: Page, server: str) -> None:
    """A run in progress before the page opens, started the way a script would start it."""
    response = page.request.post(
        f"{server}/api/runs", data="{}", headers={"Content-Type": "application/json"}
    )
    assert response.status == 202, response.text()


def accept(dialog: Dialog) -> None:
    dialog.accept()


def test_the_page_shows_status_remote_and_folders(page: Page, server: str) -> None:
    page.goto(server)

    expect(page.locator("h1")).to_contain_text("v2.0.0-test")
    expect(page.locator("#state")).to_have_text("No run yet")
    expect(page.locator("#remote-host")).to_have_text("backup@10.0.0.9")
    expect(page.locator("#remote-ok")).to_have_text("yes")
    expect(page.locator("#folders tbody tr")).to_have_count(2)
    expect(page.locator("#folders tbody tr").first).to_contain_text("docs")


def test_number_and_duration_formats(page: Page, server: str) -> None:
    page.goto(server)
    shown = page.evaluate(
        "[fmtBytes(0), fmtBytes(999), fmtBytes(1234567), fmtBytes(2.5e12),"
        " fmtDuration(5), fmtDuration(65), fmtDuration(3725), fmtDuration(null)]"
    )
    assert shown == ["0 B", "999 B", "1.2 MB", "2.5 TB", "5s", "1m 5s", "1h 2m", NO_VALUE]


def test_run_starts_a_run_and_follows_its_log(page: Page, server: str, harness: Harness) -> None:
    page.goto(server)
    page.locator("#run").click()

    expect(page.locator("#toast")).to_contain_text("started")
    wait_until(lambda: len(harness.engine.starts) == 1, "the run to start")
    assert harness.engine.starts[0] == RunOptions()
    expect(page.locator("#state")).to_have_text("Running")
    expect(page.locator("#log-title")).to_contain_text("(live)")
    expect(page.locator("#log")).to_contain_text("started")
    expect(page.locator("#stop")).to_be_visible()
    expect(page.locator("#run")).to_be_disabled()


def test_delete_asks_first_and_a_refusal_starts_nothing(
    page: Page, server: str, harness: Harness
) -> None:
    page.goto(server)
    page.locator("#opt-delete").click()
    expect(page.locator("#opt-delete")).to_have_attribute("aria-pressed", "true")

    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#run").click()
    page.wait_for_timeout(300)
    assert harness.engine.starts == []

    page.once("dialog", accept)
    page.locator("#run").click()
    wait_until(lambda: len(harness.engine.starts) == 1, "the run to start")
    assert harness.engine.starts[0].delete is True
    # Consumed by the run: shown and locked while it is active
    expect(page.locator("#opt-delete")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#opt-delete")).to_be_disabled()


def test_a_locked_instance_has_no_delete_toggle_and_says_so_once(
    page: Page, server: str, harness: Harness
) -> None:
    docs, photos = harness.config.folders
    harness.config = harness.config.model_copy(
        update={
            "allow_delete": False,
            "folders": [docs.model_copy(update={"allow_delete": False}), photos],
        }
    )
    page.goto(server)

    expect(page.locator("#state")).to_have_text("No run yet")
    expect(page.locator("#opt-delete")).to_be_hidden()
    expect(page.locator("#opt-dry-run")).to_be_visible()
    page.locator("#folders-card summary").click()
    expect(page.locator("#folders-locked")).to_contain_text("This instance never deletes")
    # One line for the instance instead of a chip on every row
    expect(page.locator("#folders .badge", has_text="no delete")).to_have_count(0)


def test_an_instance_that_may_delete_shows_the_toggle_and_no_notice(
    page: Page, server: str
) -> None:
    page.goto(server)
    expect(page.locator("#state")).to_have_text("No run yet")
    expect(page.locator("#opt-delete")).to_be_visible()
    page.locator("#folders-card summary").click()
    expect(page.locator("#folders-locked")).to_be_hidden()


def test_a_dry_run_with_delete_does_not_ask(page: Page, server: str, harness: Harness) -> None:
    page.goto(server)
    page.locator("#opt-delete").click()
    page.locator("#opt-dry-run").click()
    # No dialog handler: Playwright would dismiss a confirm, and nothing would start
    page.locator("#run").click()

    wait_until(lambda: len(harness.engine.starts) == 1, "the dry run to start")
    assert harness.engine.starts[0] == RunOptions(delete=True, dry_run=True)


def test_stop_cancels_after_confirming(page: Page, server: str, harness: Harness) -> None:
    start_run(page, server)
    page.goto(server)
    expect(page.locator("#stop")).to_be_visible()

    page.once("dialog", accept)
    page.locator("#stop").click()

    wait_until(lambda: harness.engine.cancelled == ["user"], "the cancel")
    expect(page.locator("#toast")).to_have_text("Stopping…")


def test_the_newest_run_is_shown_and_another_one_on_click(
    page: Page, server: str, harness: Harness
) -> None:
    older = harness.finished_run()
    newest = harness.finished_run(failed=1)
    harness.history.log_path(newest.id).write_text("the newest log\n")
    page.goto(server)
    page.locator("#runs-card summary").click()

    expect(page.locator("#log")).to_have_text("the newest log\n")
    expect(page.locator("#runs tbody tr")).to_have_count(2)
    page.locator(f"#runs tr[data-id='{older.id}']").click()

    expect(page.locator("#log")).to_have_text("line one\nline two\n")
    link = page.locator("#log-title a")
    expect(link).to_have_attribute("href", f"/api/runs/{older.id}/log/download")


def test_the_folders_of_a_run_say_how_many_files_were_deleted(
    page: Page, server: str, harness: Harness
) -> None:
    run = harness.finished_run()
    run.folders[0].stats = RsyncStats(files_transferred=12, files_deleted=3, bytes_sent=4000)
    harness.history.save(run)
    page.goto(server)
    page.locator("#run-folders-wrap summary").click()

    expect(page.locator("#run-folders th").nth(4)).to_have_text("Deleted")
    docs = page.locator("#run-folders tbody tr").filter(has_text="docs").locator("td")
    expect(docs.nth(3)).to_have_text("12")
    expect(docs.nth(4)).to_have_text("3")
    # A folder whose rsync printed no summary has no number
    photos = page.locator("#run-folders tbody tr").filter(has_text="photos").locator("td")
    expect(photos.nth(4)).to_have_text(NO_VALUE)


def test_a_run_with_a_warning_is_amber_and_counts_the_folder_as_done(
    page: Page, server: str, harness: Harness
) -> None:
    run = harness.finished_run(warned=1)
    page.goto(server)

    expect(page.locator("#state")).to_have_text("Completed")
    expect(page.locator("#last-run")).to_contain_text("1 with a warning")
    page.locator("#runs-card summary").click()
    folders = page.locator(f"#runs tr[data-id='{run.id}'] td").nth(4)
    expect(folders).to_have_text("2/2")
    expect(folders).to_have_class(re.compile("warn-text"))
    page.locator("#run-folders-wrap summary").click()
    status = page.locator("#run-folders tbody tr").filter(has_text="docs").locator("td").nth(1)
    expect(status).to_have_text("warning")
    expect(status).to_have_class(re.compile("warn-text"))


def test_a_folder_paused_from_its_row(page: Page, server: str, harness: Harness) -> None:
    page.goto(server)
    page.locator("#folders-card summary").click()
    row = page.locator("#folders tbody tr").filter(has_text="docs")
    row.get_by_role("button", name="Pause").click()

    expect(row).to_contain_text("paused")
    expect(row.get_by_role("button", name="Resume")).to_be_visible()
    expect(page.locator("#folders-notice")).to_contain_text("1 folder paused from here")
    assert Pauses(harness.paths.pauses_file).read().folders == frozenset({"docs"})


@pytest.mark.parametrize(
    ("for_all", "own", "above", "in_the_row"),
    [
        (Ownership.OFF, None, None, None),
        (Ownership.OFF, Ownership.FAKE_SUPER, None, "owners kept"),
        (Ownership.FAKE_SUPER, None, "Owners are kept, using rsync's --fake-super option.", None),
        (Ownership.PRESERVE, Ownership.OFF, "Owners are kept.", "owners not kept"),
    ],
)
def test_owners_that_are_kept_are_said_once_and_a_row_marks_only_a_difference(
    page: Page,
    server: str,
    harness: Harness,
    for_all: Ownership,
    own: Ownership | None,
    above: str | None,
    in_the_row: str | None,
) -> None:
    docs, photos = harness.config.folders
    harness.config = harness.config.model_copy(
        update={
            "rsync": harness.config.rsync.model_copy(update={"ownership": for_all}),
            "folders": [docs.model_copy(update={"ownership": own}), photos],
        }
    )
    page.goto(server)
    page.locator("#folders-card summary").click()

    rows = page.locator("#folders tbody tr")
    expect(rows).to_have_count(2)
    expect(page.locator("#folders-owners")).to_be_visible(visible=above is not None)
    if above is not None:
        expect(page.locator("#folders-owners")).to_have_text(above)
    badges = rows.locator(".badge", has_text="owners")
    expect(badges).to_have_text([in_the_row] if in_the_row else [])
    if in_the_row:
        expect(rows.filter(has_text="docs")).to_contain_text(in_the_row)
        expect(badges).to_have_attribute("title", re.compile("^This folder's own setting: "))


def test_every_note_of_a_folder_has_a_help_text(page: Page, server: str, harness: Harness) -> None:
    docs, photos = harness.config.folders
    gone = FolderConfig(source="/data/gone", destination="/mnt/backup/gone", enabled=False)
    harness.config = harness.config.model_copy(
        update={
            "folders": [
                docs.model_copy(update={"mirror": True, "ownership": Ownership.PRESERVE}),
                photos.model_copy(update={"allow_delete": False}),
                gone,
            ]
        }
    )
    Pauses(harness.paths.pauses_file).set_folder("photos", paused=True)
    page.goto(server)
    page.locator("#folders-card summary").click()

    notes = page.locator("#folders td.chips .badge")
    expect(notes).to_have_text(
        ["mirror", "owners kept", "paused", "no delete", "disabled", "source missing"]
    )
    for note in notes.all():
        expect(note).to_have_attribute("title", re.compile(r"\w+ \w+ \w+"))


def test_a_folder_that_mirrors_says_so(page: Page, server: str, harness: Harness) -> None:
    docs, photos = harness.config.folders
    harness.config = harness.config.model_copy(
        update={"folders": [docs.model_copy(update={"mirror": True}), photos]}
    )
    page.goto(server)
    page.locator("#folders-card summary").click()

    rows = page.locator("#folders tbody tr")
    expect(rows.filter(has_text="docs").locator(".badge", has_text="mirror")).to_be_visible()
    expect(rows.filter(has_text="photos").locator(".badge", has_text="mirror")).to_have_count(0)
    expect(rows.filter(has_text="docs").get_by_role("button", name="Run")).to_have_attribute(
        "title", re.compile("delete from the backup")
    )


def test_the_schedule_can_be_paused_and_resumed(page: Page, server: str) -> None:
    page.goto(server)
    button = page.locator("#schedule-pause")
    expect(button).to_have_text("Pause schedule")

    button.click()
    expect(button).to_have_text("Resume schedule")
    expect(page.locator("#next-run")).to_contain_text("paused")

    button.click()
    expect(button).to_have_text("Pause schedule")


def test_check_now_shows_a_failed_login(page: Page, server: str, harness: Harness) -> None:
    harness.remote.next_ok = False
    harness.remote.next_message = "ssh: connect to host 10.0.0.9 port 22: Connection refused"
    page.goto(server)
    page.locator("#check-remote").click()

    expect(page.locator("#remote-ok")).to_have_text("no")
    expect(page.locator("#remote-message")).to_have_text(re.compile("Connection refused"))
    assert harness.remote.probes == 1


def test_during_a_run_the_remote_card_offers_no_check(
    page: Page, server: str, harness: Harness
) -> None:
    page.goto(server)
    expect(page.locator("#check-remote")).to_be_enabled()
    expect(page.locator("#remote-checked")).not_to_have_text("not during a run")

    page.locator("#run").click()
    expect(page.locator("#state")).to_have_text("Running")
    expect(page.locator("#check-remote")).to_be_disabled()
    expect(page.locator("#remote-checked")).to_have_text("not during a run")
    expect(page.locator("#remote-ok")).to_have_text("yes")
    assert harness.remote.probes == 0


def test_a_reachable_remote_with_a_note_shows_it(page: Page, server: str, harness: Harness) -> None:
    harness.remote.next_message = "login works; the key is limited to rsync by rrsync"
    page.goto(server)
    expect(page.locator("#remote-message")).to_have_text("")
    page.locator("#check-remote").click()

    expect(page.locator("#remote-ok")).to_have_text("yes")
    expect(page.locator("#remote-message")).to_have_text(
        "login works; the key is limited to rsync by rrsync"
    )


def test_a_test_message_from_the_remote_card(page: Page, server: str, harness: Harness) -> None:
    page.goto(server)
    expect(page.locator("#notify-test")).to_be_hidden()

    harness.config = harness.config.model_copy(
        update={"notify": NotifyConfig(url=SecretStr("https://ntfy.example/backups"))}
    )
    page.reload()
    page.locator("#notify-test").click()

    expect(page.locator("#toast")).to_have_text("Test message sent")
    assert harness.notifications == 1


def test_the_truenas_card_appears_with_its_error(page: Page, server: str, harness: Harness) -> None:
    harness.truenas.enabled = True
    harness.truenas.detail = TrueNASDetails(
        enabled=True, error="Failed to connect to TrueNAS: connection refused"
    )
    page.goto(server)

    expect(page.locator("#truenas-card")).to_be_visible()
    expect(page.locator("#truenas-error")).to_have_text(
        "Failed to connect to TrueNAS: connection refused"
    )


def test_an_api_error_is_shown_in_a_red_toast(page: Page, server: str, harness: Harness) -> None:
    start_run(page, server)
    page.goto(server)
    page.once("dialog", accept)
    page.locator("#clear").click()

    expect(page.locator("#toast")).to_have_text("cannot clear history while a run is active")
    expect(page.locator("#toast")).to_have_class("bad")


def test_a_broken_config_shows_a_banner_until_it_is_fixed(
    page: Page, server: str, harness: Harness
) -> None:
    harness.config_error = ConfigError(["schedule.cron: is not a valid cron expression"])
    page.goto(server)

    banner = page.locator("#config-error")
    expect(banner).to_contain_text(
        "configuration is invalid: schedule.cron: is not a valid cron expression"
    )
    expect(page.locator("#toast")).to_be_hidden()

    harness.config_error = None
    # The status is asked again every five seconds
    expect(banner).to_be_hidden(timeout=8000)
    expect(page.locator("#state")).to_have_text("No run yet")


def test_values_from_the_configuration_are_shown_as_text(
    page: Page, server: str, harness: Harness, make_config: Callable[..., Config]
) -> None:
    name = "<img src=x onerror=alert(1)>"
    harness.config = make_config((name,))
    page.goto(server)
    page.locator("#folders-card summary").click()

    expect(page.locator("#folders tbody td").first).to_have_text(name)
    expect(page.locator("#folders img")).to_have_count(0)


def test_a_phone_hides_the_wide_columns(page: Page, server: str) -> None:
    page.set_viewport_size({"width": 400, "height": 800})
    page.goto(server)
    page.locator("#folders-card summary").click()
    expect(page.locator("#folders th", has_text="Source")).to_be_hidden()

    page.set_viewport_size({"width": 1280, "height": 800})
    expect(page.locator("#folders th", has_text="Source")).to_be_visible()


def test_with_a_token_the_page_asks_once_and_then_streams_the_log(
    page: Page, locked_server: str, harness: Harness
) -> None:
    page.goto(locked_server)
    expect(page).to_have_url(f"{locked_server}/login")

    page.locator("#token").fill("a wrong guess of a token")
    page.get_by_role("button", name="Log in").click()
    expect(page.locator("#login-error")).to_have_text("wrong token")

    page.locator("#token").fill(WEB_TOKEN)
    page.get_by_role("button", name="Log in").click()
    expect(page).to_have_url(f"{locked_server}/")
    expect(page.locator("#state")).to_have_text("No run yet")

    # The live log is an EventSource, which cannot send a header: the cookie must carry it
    page.locator("#run").click()
    wait_until(lambda: len(harness.engine.starts) == 1, "the run to start")
    expect(page.locator("#log")).to_contain_text("started")
    with harness.history.log_path(harness.engine.starts_ids[0]).open("a") as log:
        log.write("a line written while the page watches\n")
    expect(page.locator("#log")).to_contain_text("a line written while the page watches")

    page.reload()
    expect(page.locator("#state")).to_have_text("Running")


def test_a_visitor_signs_in_at_the_provider_and_signs_out(
    page: Page, signed_server: str, provider: FakeProvider
) -> None:
    # Straight to the provider and back, without a stop at the login page
    page.goto(signed_server)
    expect(page).to_have_url(f"{signed_server}/")
    expect(page.locator("#state")).to_have_text("No run yet")
    expect(page.locator("#who")).to_have_text("alex")

    page.locator("#sign-out").click()
    expect(page).to_have_url(f"{signed_server}/login")
    expect(page.locator("#sign-in")).to_be_visible()
    expect(page.locator("#token")).to_be_visible()
    assert page.request.get(f"{signed_server}/api/status").status == 401

    page.locator("#sign-in").click()
    expect(page).to_have_url(f"{signed_server}/")
    expect(page.locator("#who")).to_have_text("alex")


def test_with_the_provider_down_the_token_is_the_way_in(
    page: Page, signed_server: str, provider: FakeProvider
) -> None:
    provider.down = True
    page.goto(signed_server)

    expect(page).to_have_url(f"{signed_server}/login?problem=provider")
    expect(page.locator("#sign-in-problem")).to_contain_text("did not answer as expected")
    page.locator("#token").fill(WEB_TOKEN)
    page.get_by_role("button", name="Log in").click()

    expect(page).to_have_url(f"{signed_server}/")
    expect(page.locator("#who")).to_have_text("token")
    expect(page.locator("#sign-out")).to_be_visible()


def test_without_a_login_there_is_no_name_and_no_sign_out(page: Page, server: str) -> None:
    page.goto(server)
    expect(page.locator("#state")).to_have_text("No run yet")
    expect(page.locator("#who")).to_be_hidden()
    expect(page.locator("#sign-out")).to_be_hidden()


def test_the_runs_table_shows_ten_runs_a_page(page: Page, server: str, harness: Harness) -> None:
    ids = [harness.finished_run().id for _ in range(23)][::-1]  # newest first
    page.goto(server)
    page.locator("#runs-card summary").click()
    rows = page.locator("#runs tbody tr")

    expect(rows).to_have_count(10)
    expect(page.locator("#runs-range")).to_have_text("1\u201310 of 23")
    expect(page.locator("#runs-newer")).to_be_disabled()
    assert rows.first.get_attribute("data-id") == ids[0]

    page.locator("#runs-older").click()
    expect(page.locator("#runs-range")).to_have_text("11\u201320 of 23")
    expect(rows.first).to_have_attribute("data-id", ids[10])

    page.locator("#runs-older").click()
    expect(rows).to_have_count(3)
    expect(page.locator("#runs-range")).to_have_text("21\u201323 of 23")
    expect(page.locator("#runs-older")).to_be_disabled()
    # An old run opens like any other
    rows.last.click()
    expect(page.locator("#log-title a")).to_have_attribute(
        "href", f"/api/runs/{ids[22]}/log/download"
    )

    page.locator("#runs-newer").click()
    expect(page.locator("#runs-range")).to_have_text("11\u201320 of 23")


def test_a_short_history_has_no_pager(page: Page, server: str, harness: Harness) -> None:
    for _ in range(10):
        harness.finished_run()
    page.goto(server)
    page.locator("#runs-card summary").click()

    expect(page.locator("#runs tbody tr")).to_have_count(10)
    expect(page.locator("#runs-pager")).to_be_hidden()


def test_a_run_that_starts_does_not_pull_a_reader_off_an_old_page(
    page: Page, server: str, harness: Harness
) -> None:
    ids = [harness.finished_run().id for _ in range(15)][::-1]
    page.goto(server)
    page.locator("#runs-card summary").click()
    page.locator("#runs-older").click()
    rows = page.locator("#runs tbody tr")
    expect(rows).to_have_count(5)
    rows.first.click()  # reading an old run: the page is pinned to it

    start_run(page, server)

    # The page learns of the run at its next look at the status, every five seconds
    expect(page.locator("#toast")).to_contain_text("started", timeout=8000)
    expect(page.locator("#runs-range")).to_have_text("11\u201316 of 16", timeout=8000)
    expect(page.locator("#log-title a")).to_have_attribute(
        "href", f"/api/runs/{ids[10]}/log/download"
    )


def log_in_to(page: Page, server: str) -> None:
    page.goto(f"{server}/login")
    page.locator("#token").fill(WEB_TOKEN)
    page.get_by_role("button", name="Log in").click()
    expect(page).to_have_url(f"{server}/")


def log_in(page: Page, server: str) -> None:
    log_in_to(page, server)
    expect(page.locator("#state")).to_have_text("No run yet")


def test_the_settings_card_changes_the_file_and_keeps_the_one_before(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    by_hand = paths.config_file.read_text()
    log_in(page, editing_server)
    page.locator("#settings-card summary").click()

    expect(page.locator("#set-cron")).to_have_value("30 2 * * 1")
    expect(page.locator("#set-excludes")).to_have_value(re.compile(r"lost\+found"))
    page.locator("#set-cron").fill("0 4 * * *")
    page.locator("#set-unhealthy").fill("26")
    page.locator("#set-extra").fill("--bwlimit=20m\n--info=progress2")
    page.locator("#set-aliases").fill("tank = disk-0")
    page.locator("#set-dark").uncheck()
    page.locator("#settings-save").click()

    expect(page.locator("#toast")).to_have_text("Settings saved. It counts from the next run.")
    config = load_config(paths, EnvSettings())
    assert config.schedule.cron == "0 4 * * *"
    assert config.schedule.unhealthy_after_hours == 26
    assert config.rsync.extra_options == ["--bwlimit=20m", "--info=progress2"]
    assert config.truenas.pool_aliases == {"tank": "disk-0"}
    assert config.ui.dark_theme is False
    assert [f.name for f in config.folders] == ["docs", "photos"], "the folders were not touched"
    assert (paths.config_dir / "config.yaml.bak").read_text() == by_hand
    # The form holds what the file holds now
    expect(page.locator("#set-cron")).to_have_value("0 4 * * *")
    page.reload()
    expect(page.locator("#set-cron")).to_have_value("0 4 * * *")
    expect(page.locator("#next-run")).to_have_attribute("title", "cron: 0 4 * * *")


def test_a_save_that_would_be_refused_lists_the_problems_and_writes_nothing(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    by_hand = paths.config_file.read_text()
    log_in(page, editing_server)
    page.locator("#settings-card summary").click()
    expect(page.locator("#set-cron")).to_have_value("30 2 * * 1")

    page.locator("#set-cron").fill("whenever")
    page.locator("#set-keep").fill("0")
    page.locator("#set-aliases").fill("tank")  # no "=", so no name to show the pool as
    page.locator("#settings-save").click()

    problems = page.locator("#settings-problems li")
    expect(problems).to_have_count(3)
    expect(problems.first).to_have_text(
        "schedule.cron: is not a valid cron expression (got 'whenever')"
    )
    expect(problems.filter(has_text="truenas.pool_aliases.tank:")).to_have_count(1)
    expect(problems.filter(has_text="history.keep_days:")).to_have_count(1)
    assert paths.config_file.read_text() == by_hand
    assert not (paths.config_dir / "config.yaml.bak").exists()
    # What was typed is still there to be corrected
    expect(page.locator("#set-cron")).to_have_value("whenever")


def test_a_folder_is_added_changed_and_removed_from_the_folders_card(
    page: Page, editing_server: str, paths: ConfigPaths, tmp_path_factory: pytest.TempPathFactory
) -> None:
    music = tmp_path_factory.mktemp("music")
    log_in(page, editing_server)
    page.locator("#folders-card summary").click()
    rows = page.locator("#folders tbody tr")
    expect(rows).to_have_count(2)

    page.locator("#folder-add").click()
    expect(page.locator("#folder-dialog")).to_be_visible()
    expect(page.locator("#folders-card")).to_have_attribute("open", "")
    page.locator("#fol-source").fill(str(music))
    page.locator("#fol-destination").fill("/mnt/backup/music")
    page.locator("#fol-name").fill("music")
    page.locator("#folder-save").click()

    expect(page.locator("#folder-dialog")).to_be_hidden()
    expect(page.locator("#toast")).to_have_text("Folder saved. It counts from the next run.")
    expect(rows).to_have_count(3)
    row = rows.filter(has_text="music")
    expect(row).to_contain_text("/mnt/backup/music")

    row.get_by_role("button", name="Edit").click()
    expect(page.locator("#folder-dialog-title")).to_have_text("Folder music")
    expect(page.locator("#fol-source")).to_have_value(str(music))
    page.locator("#fol-mirror").check()
    page.locator("#fol-excludes").fill("*.part\ncache/")
    page.locator("#folder-save").click()
    expect(row.locator(".badge", has_text="mirror")).to_be_visible()
    saved = load_config(paths, EnvSettings()).folders[2]
    assert (saved.name, saved.mirror, saved.excludes) == ("music", True, ["*.part", "cache/"])

    # Removing says first what it does and what it leaves alone
    asked: list[str] = []

    def answer(dialog: Dialog) -> None:
        asked.append(dialog.message)
        dialog.accept()

    page.once("dialog", answer)
    row.get_by_role("button", name="Remove").click()
    expect(rows).to_have_count(2)
    assert 'Remove the entry "music" from config.yaml?' in asked[0]
    assert "The copy on the destination stays as it is; nothing is deleted there." in asked[0]
    assert [f.name for f in load_config(paths, EnvSettings()).folders] == ["docs", "photos"]


def test_a_folder_that_would_be_refused_stays_in_its_dialog_with_the_reason(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    by_hand = paths.config_file.read_text()
    log_in(page, editing_server)
    page.locator("#folders-card summary").click()
    page.locator("#folders tbody tr").filter(has_text="docs").get_by_role(
        "button", name="Edit"
    ).click()

    page.locator("#fol-mirror").check()
    page.locator("#fol-allow-delete").uncheck()
    page.locator("#folder-save").click()

    problems = page.locator("#folder-problems li")
    expect(problems.first).to_contain_text(
        "mirror: true and allow_delete: false contradict each other"
    )
    expect(page.locator("#folder-dialog")).to_be_visible()
    assert paths.config_file.read_text() == by_hand
    page.locator("#folder-cancel").click()
    expect(page.locator("#folder-dialog")).to_be_hidden()


def test_a_removal_that_is_not_confirmed_removes_nothing(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    by_hand = paths.config_file.read_text()
    log_in(page, editing_server)
    page.locator("#folders-card summary").click()

    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator("#folders tbody tr").filter(has_text="photos").get_by_role(
        "button", name="Remove"
    ).click()
    page.wait_for_timeout(300)

    expect(page.locator("#folders tbody tr")).to_have_count(2)
    assert paths.config_file.read_text() == by_hand


def test_the_environments_side_is_shown_and_has_no_field(page: Page, editing_server: str) -> None:
    log_in(page, editing_server)
    page.locator("#settings-card summary").click()

    environment = page.locator("#settings-environment")
    expect(environment).to_contain_text("REMOTE_HOST")
    expect(environment).to_contain_text("nas.example")
    expect(environment).to_contain_text("ALLOW_DELETE")
    expect(environment).to_contain_text("**********")
    expect(environment).not_to_contain_text("hunter2")
    expect(page.locator("#settings-card [data-key^='remote']")).to_have_count(0)
    expect(page.locator("#settings-environment input")).to_have_count(0)


def test_a_file_changed_over_ssh_is_not_written_over(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    log_in(page, editing_server)
    page.locator("#settings-card summary").click()
    expect(page.locator("#set-cron")).to_have_value("30 2 * * 1")

    # Somebody edits the file by hand while the form is open
    over_ssh = paths.config_file.read_text() + "schedule: {cron: '0 5 * * *'}\n"
    paths.config_file.write_text(over_ssh)
    page.locator("#set-name").fill("server-a")
    page.locator("#settings-save").click()

    expect(page.locator("#settings-problems")).to_contain_text(
        "config.yaml changed since this was loaded, so nothing was saved."
    )
    assert paths.config_file.read_text() == over_ssh
    # What was typed is kept; a field nobody touched now shows the file as it is
    expect(page.locator("#set-name")).to_have_value("server-a")
    expect(page.locator("#set-cron")).to_have_value("0 5 * * *")

    page.locator("#settings-save").click()

    expect(page.locator("#toast")).to_have_text("Settings saved. It counts from the next run.")
    expect(page.locator("#settings-problems")).to_be_hidden()
    config = load_config(paths, EnvSettings())
    assert config.notify.name == "server-a"
    assert config.schedule.cron == "0 5 * * *", "the edit made by hand was not put back"


def test_without_the_switch_the_page_offers_nothing_to_edit(page: Page, server: str) -> None:
    page.goto(server)
    expect(page.locator("#state")).to_have_text("No run yet")
    expect(page.locator("#settings-card")).to_have_count(0)
    expect(page.locator("#folder-add")).to_have_count(0)
    page.locator("#folders-card summary").click()
    row = page.locator("#folders tbody tr").first
    expect(row.get_by_role("button", name="Edit")).to_have_count(0)
    expect(row.get_by_role("button", name="Remove")).to_have_count(0)


def test_a_save_writes_only_the_fields_that_were_touched(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    log_in(page, editing_server)
    page.locator("#settings-card summary").click()
    expect(page.locator("#set-cron")).to_have_value("30 2 * * 1")

    # A folder is added while the general settings hold a change that is not saved yet
    page.locator("#set-name").fill("server-a")
    page.locator("#folders-card summary").click()
    page.locator("#folders tbody tr").filter(has_text="photos").get_by_role(
        "button", name="Edit"
    ).click()
    page.locator("#fol-excludes").fill("*.raw")
    page.locator("#folder-save").click()
    expect(page.locator("#folder-dialog")).to_be_hidden()

    config = load_config(paths, EnvSettings())
    assert config.folders[1].excludes == ["*.raw"]
    assert config.notify.name == "remotebackups", "the folder's save took nothing from the form"
    expect(page.locator("#set-name")).to_have_value("server-a")

    page.locator("#settings-save").click()
    expect(page.locator("#toast")).to_have_text("Settings saved. It counts from the next run.")
    config = load_config(paths, EnvSettings())
    assert (config.notify.name, config.folders[1].excludes) == ("server-a", ["*.raw"])


def test_a_folder_changed_by_hand_while_its_dialog_is_open_keeps_both_changes(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    log_in(page, editing_server)
    page.locator("#folders-card summary").click()
    page.locator("#folders tbody tr").filter(has_text="docs").get_by_role(
        "button", name="Edit"
    ).click()
    expect(page.locator("#fol-destination")).to_have_value("/mnt/backup/docs")

    by_hand = paths.config_file.read_text().replace(
        "destination: /mnt/backup/docs\n",
        "destination: /mnt/backup/docs\n    excludes: ['*.tmp']\n",
    )
    assert by_hand != paths.config_file.read_text()
    paths.config_file.write_text(by_hand)
    page.locator("#fol-mirror").check()
    page.locator("#folder-save").click()

    expect(page.locator("#folder-problems")).to_contain_text("nothing was saved")
    assert paths.config_file.read_text() == by_hand
    expect(page.locator("#fol-excludes")).to_have_value("*.tmp")
    expect(page.locator("#fol-mirror")).to_be_checked()

    page.locator("#folder-save").click()

    expect(page.locator("#folder-dialog")).to_be_hidden()
    docs = load_config(paths, EnvSettings()).folders[0]
    assert (docs.mirror, docs.excludes) == (True, ["*.tmp"])


def test_a_folder_removed_by_hand_while_its_dialog_is_open_is_not_brought_back(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    log_in(page, editing_server)
    page.locator("#folders-card summary").click()
    page.locator("#folders tbody tr").filter(has_text="docs").get_by_role(
        "button", name="Edit"
    ).click()
    expect(page.locator("#fol-destination")).to_have_value("/mnt/backup/docs")

    photos = load_config(paths, EnvSettings()).folders[1]
    by_hand = f"folders:\n  - source: {photos.source}\n    destination: /mnt/backup/photos\n"
    paths.config_file.write_text(by_hand)
    page.locator("#fol-mirror").check()
    page.locator("#folder-save").click()

    expect(page.locator("#folder-dialog")).to_be_hidden()
    expect(page.locator("#toast")).to_have_text(
        "Folder docs is no longer in config.yaml, so nothing was saved"
    )
    assert paths.config_file.read_text() == by_hand
    expect(page.locator("#folders tbody tr")).to_have_count(1)


def test_while_the_file_is_invalid_the_form_is_greyed_and_says_why(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    valid = paths.config_file.read_text()
    broken = valid + "schedule: {cron: whenever}\n"
    paths.config_file.write_text(broken)
    log_in_to(page, editing_server)
    # The red bar comes in after the page's first call and moves everything below it: wait
    # for it, or the click on the card lands where the card was
    expect(page.locator("#config-error")).to_be_visible()
    page.locator("#settings-card summary").click()

    problems = page.locator("#settings-problems li")
    expect(problems.first).to_contain_text("schedule.cron: is not a valid cron expression")
    expect(problems.last).to_contain_text("nothing can be changed from here")
    expect(page.locator("#settings-save")).to_be_disabled()
    expect(page.locator("#set-cron")).to_be_disabled()
    page.locator("#folder-add").click()
    # The answer to the click, awaited before the file is mended below
    expect(page.locator("#toast")).to_contain_text("schedule.cron: is not a valid cron expression")
    expect(page.locator("#folder-dialog")).to_be_hidden()
    assert paths.config_file.read_text() == broken

    # Mended by hand: the card reads the file again when it is opened
    paths.config_file.write_text(valid)
    page.locator("#settings-card summary h2").click()
    page.locator("#settings-card summary h2").click()
    expect(page.locator("#set-cron")).to_be_enabled()
    expect(page.locator("#set-cron")).to_have_value("30 2 * * 1")
    expect(page.locator("#settings-problems")).to_be_hidden()


@pytest.mark.parametrize("width", [320, 360, 400])
def test_on_a_narrow_phone_the_settings_and_the_folder_dialog_fit_the_screen(
    page: Page, editing_server: str, width: int
) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    log_in(page, editing_server)
    page.locator("#settings-card summary h2").click()
    expect(page.locator("#set-cron")).to_have_value("30 2 * * 1")

    def overflow(selector: str) -> int:
        """How many pixels the widest thing inside stands out to the right of the screen."""
        return int(
            page.evaluate(
                """(selector) => Math.round(Math.max(...[...document.querySelectorAll(selector)]
                    .map((el) => el.getBoundingClientRect().right)) - window.innerWidth)""",
                selector,
            )
        )

    assert overflow("#settings-card, #settings-card *") <= 0
    page.locator("#folder-add").click()
    expect(page.locator("#folder-dialog")).to_be_visible()
    assert overflow("#folder-dialog, #folder-dialog *") <= 0


def test_the_log_of_a_run_picked_first_does_not_end_up_in_the_next_ones(
    page: Page, server: str, harness: Harness
) -> None:
    first, second, latest = (harness.finished_run() for _ in range(3))
    for run in (first, second, latest):
        harness.history.log_path(run.id).write_text(f"a line of {run.id}\n")
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    page.route(f"**/api/runs/{first.id}/log?**", hold)
    page.goto(server)
    page.locator("#runs-card summary").click()

    page.locator(f'#runs tr[data-id="{first.id}"]').click()
    page.locator(f'#runs tr[data-id="{second.id}"]').click()
    expect(page.locator("#log")).to_have_text(f"a line of {second.id}\n")
    # The first answer comes in late, as over a slow line
    with page.expect_response(f"**/api/runs/{first.id}/log?**"):
        held[0].continue_()
    page.wait_for_timeout(300)

    expect(page.locator("#log")).to_have_text(f"a line of {second.id}\n")


def test_a_mistyped_number_is_a_problem_and_not_an_empty_field(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    by_hand = paths.config_file.read_text()
    log_in(page, editing_server)
    page.locator("#settings-card summary").click()
    expect(page.locator("#set-cron")).to_have_value("30 2 * * 1")

    page.locator("#set-unhealthy").press_sequentially("2-6")
    page.locator("#settings-save").click()

    expect(page.locator("#settings-problems li")).to_have_text(
        ["schedule.unhealthy_after_hours: is not a number"]
    )
    assert paths.config_file.read_text() == by_hand
    page.locator("#set-unhealthy").fill("26")
    page.locator("#settings-save").click()
    expect(page.locator("#toast")).to_have_text("Settings saved. It counts from the next run.")
    assert load_config(paths, EnvSettings()).schedule.unhealthy_after_hours == 26


def test_a_destination_inside_another_folders_is_refused_in_the_dialog(
    page: Page, editing_server: str, paths: ConfigPaths
) -> None:
    by_hand = paths.config_file.read_text()
    log_in(page, editing_server)
    page.locator("#folders-card summary").click()
    page.locator("#folder-add").click()
    page.locator("#fol-source").fill("/data/scans")
    page.locator("#fol-destination").fill("/mnt/backup/docs/scans")
    page.locator("#folder-save").click()

    expect(page.locator("#folder-problems li")).to_contain_text(
        "folder 'scans' goes to /mnt/backup/docs/scans, inside /mnt/backup/docs, the destination "
        "of folder 'docs'"
    )
    assert paths.config_file.read_text() == by_hand
