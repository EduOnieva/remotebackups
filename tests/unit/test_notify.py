import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from http.client import InvalidURL
from typing import Any

import pytest

from remotebackups.config import Config, ConfigError
from remotebackups.notify import Notifier, NotifyError, post_json
from remotebackups.sync import FolderResult, FolderStatus, RunOutcome, RunRecord, RunTrigger
from tests.fakes.webhook import Receiver

URL = "https://ntfy.example/backups?tpl=yes&t={{.title}}&m={{.message}}"


class Recorder:
    """Stands in for post_json: keeps what would have been sent, or fails like it."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.error: Exception | None = None

    def __call__(self, url: str, body: dict[str, Any]) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append((url, body))


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def notified(make_config: Callable[..., Config]) -> Config:
    return make_config(notify={"url": URL, "name": "server-a"})


def notifier(config: Config, recorder: Recorder) -> Notifier:
    return Notifier(lambda: config, 300.0, recorder)


def run(outcome: RunOutcome, failed: int = 0, dry_run: bool = False, warned: int = 0) -> RunRecord:
    """Three folders: the first `failed` ones failed, the next `warned` ones have a warning."""
    statuses = [FolderStatus.FAILED] * failed + [FolderStatus.WARNING] * warned
    folders = [
        FolderResult(
            name=f"folder-{i}",
            source=f"/data/secret-{i}",
            destination=f"/mnt/tank/backup/secret-{i}",
            status=statuses[i] if i < len(statuses) else FolderStatus.OK,
        )
        for i in range(3)
    ]
    return RunRecord(
        id="20261207T023000Z-ab12",
        trigger=RunTrigger.SCHEDULED,
        delete=False,
        dry_run=dry_run,
        started_at=datetime(2026, 12, 7, 2, 30, tzinfo=UTC),
        outcome=outcome,
        folders=folders,
    )


async def settle(n: Notifier) -> None:
    await n.drain()


async def test_a_failed_run_sends_one_message_without_paths(
    notified: Config, recorder: Recorder
) -> None:
    n = notifier(notified, recorder)
    n.run_finished(run(RunOutcome.COMPLETED_WITH_ERRORS, failed=1))
    await settle(n)

    [(url, body)] = recorder.sent
    assert url == URL
    assert body["title"] == "server-a: Backup ended with errors"
    assert body["message"] == body["body"]
    assert body["message"] == (
        "Backup 20261207T023000Z-ab12 ended with errors: 2 of 3 folders ok, 1 failed."
    )
    assert body["event"] == "run_problem"
    assert (body["outcome"], body["folders_ok"], body["folders_failed"]) == (
        "completed_with_errors",
        2,
        1,
    )
    assert "secret" not in json.dumps(body), "no source or destination path leaves"


async def test_the_first_good_run_after_a_problem_says_so_once(
    notified: Config, recorder: Recorder
) -> None:
    n = notifier(notified, recorder)
    n.run_finished(run(RunOutcome.COMPLETED))  # nothing was wrong: silence
    n.run_finished(run(RunOutcome.FAILED, failed=3))
    n.run_finished(run(RunOutcome.COMPLETED, dry_run=True))  # a dry run copies nothing
    n.run_finished(run(RunOutcome.COMPLETED))
    n.run_finished(run(RunOutcome.COMPLETED))
    await settle(n)

    assert [body["event"] for _, body in recorder.sent] == ["run_problem", "run_recovered"]
    assert recorder.sent[0][1]["title"] == "server-a: Backup failed"


@pytest.mark.parametrize("outcome", [RunOutcome.CANCELLED, RunOutcome.ABORTED])
async def test_a_stopped_run_sends_nothing(
    notified: Config, recorder: Recorder, outcome: RunOutcome
) -> None:
    n = notifier(notified, recorder)
    n.run_finished(run(outcome))
    await settle(n)
    assert recorder.sent == []


async def test_unreachable_after_n_checks_then_reachable_again(
    notified: Config, recorder: Recorder
) -> None:
    n = notifier(notified, recorder)
    for _ in range(5):
        n.remote_checked(False)
    n.remote_checked(True)
    n.remote_checked(True)
    await settle(n)

    events = [body["event"] for _, body in recorder.sent]
    assert events == ["remote_unreachable", "remote_recovered"]
    assert recorder.sent[0][1]["message"] == (
        "The login failed 3 checks in a row, over about 10 minutes. The page says why."
    )


async def test_a_short_outage_sends_nothing(notified: Config, recorder: Recorder) -> None:
    n = notifier(notified, recorder)
    n.remote_checked(False)
    n.remote_checked(False)
    n.remote_checked(True)
    await settle(n)
    assert recorder.sent == []


async def test_without_a_url_nothing_is_sent(
    make_config: Callable[..., Config], recorder: Recorder
) -> None:
    n = notifier(make_config(), recorder)
    n.run_finished(run(RunOutcome.FAILED, failed=3))
    await settle(n)
    assert recorder.sent == []
    with pytest.raises(NotifyError, match="NOTIFY_URL is not set"):
        await n.send_test()


async def test_a_failed_delivery_is_a_warning_without_the_url(
    notified: Config, recorder: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    recorder.error = OSError("Connection refused")
    n = notifier(notified, recorder)
    n.run_finished(run(RunOutcome.FAILED, failed=3))
    await settle(n)

    [entry] = [r for r in caplog.records if r.name == "remotebackups.notify"]
    assert entry.levelno == logging.WARNING
    assert entry.getMessage() == "Notification not sent: event=run_problem error=Connection refused"
    assert "ntfy.example" not in caplog.text


async def test_a_broken_config_skips_the_message(
    notified: Config, recorder: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> Config:
        raise ConfigError(["notify.url: must start with http:// or https://"])

    n = Notifier(broken, 300.0, recorder)
    n.run_finished(run(RunOutcome.FAILED, failed=3))
    n.remote_checked(False)
    await settle(n)
    assert recorder.sent == []
    assert "Notification not sent, the configuration is invalid" in caplog.text


async def test_the_test_message_reports_a_failure_to_the_caller(
    notified: Config, recorder: Recorder
) -> None:
    n = notifier(notified, recorder)
    await n.send_test()
    assert recorder.sent[0][1]["title"] == "server-a: Test message"

    recorder.error = OSError("Name or service not known")
    with pytest.raises(NotifyError, match="not delivered: Name or service not known"):
        await n.send_test()


async def test_post_json_delivers_a_json_body(receiver: str) -> None:
    await asyncio.to_thread(post_json, f"{receiver}/notify/key", {"title": "t", "body": "b"})

    [(path, content_type, raw)] = Receiver.received
    assert path == "/notify/key"
    assert content_type == "application/json"
    assert json.loads(raw) == {"title": "t", "body": "b"}


async def test_post_json_fails_on_an_error_status(receiver: str) -> None:
    Receiver.status = 404
    with pytest.raises(OSError, match="HTTP Error 404"):
        await asyncio.to_thread(post_json, f"{receiver}/wrong", {"title": "t"})


async def test_a_run_whose_only_blemish_is_a_warning_sends_nothing(
    notified: Config, recorder: Recorder
) -> None:
    n = notifier(notified, recorder)
    n.run_finished(run(RunOutcome.COMPLETED, warned=2))
    await settle(n)
    assert recorder.sent == [], "a quiet phone means the copies are fine"


async def test_the_counts_of_a_message_name_the_warnings(
    notified: Config, recorder: Recorder
) -> None:
    n = notifier(notified, recorder)
    n.run_finished(run(RunOutcome.COMPLETED_WITH_ERRORS, failed=1, warned=1))
    n.run_finished(run(RunOutcome.COMPLETED, warned=1))
    await settle(n)

    problem, recovered = (body for _, body in recorder.sent)
    assert problem["message"].endswith("1 of 3 folders ok, 1 failed, 1 with a warning.")
    assert (problem["folders_ok"], problem["folders_warned"], problem["folders_failed"]) == (
        1,
        1,
        1,
    )
    # The first good run after a problem is told, warning or not
    assert recovered["event"] == "run_recovered"
    assert recovered["message"].endswith("2 of 3 folders ok, 0 failed, 1 with a warning.")


async def test_an_error_that_quotes_the_address_is_named_and_not_shown(
    notified: Config, recorder: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    # What http.client raises for an address with a space: it holds the path and the query
    recorder.error = InvalidURL("URL can't contain control characters. '/topic?token=SECRET x'")
    n = notifier(notified, recorder)
    n.run_finished(run(RunOutcome.FAILED, failed=3))
    await settle(n)
    assert "Notification not sent: event=run_problem error=InvalidURL" in caplog.text
    assert "SECRET" not in caplog.text

    with pytest.raises(NotifyError, match=r"^the message was not delivered: InvalidURL$"):
        await n.send_test()
