"""A message to a webhook when a backup needs attention, and one when it is fine again.

One JSON POST per event, from the standard library. The body fills the fields the common
receivers read: `title`, `message` (Gotify, ntfy through a template) and `body` (Apprise API),
plus the facts as their own keys for anything that parses them. No paths, no host names:
the receiver may be a public service.
"""

import asyncio
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from remotebackups import __version__
from remotebackups.config import Config, ConfigError
from remotebackups.sync import RunOutcome, RunRecord

logger = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 10
PROBLEM_OUTCOMES = (RunOutcome.FAILED, RunOutcome.COMPLETED_WITH_ERRORS)

Sender = Callable[[str, dict[str, Any]], None]


class NotifyError(Exception):
    """The test message could not be sent; the text says why, without the URL."""


def post_json(url: str, body: dict[str, Any]) -> None:
    """POST the body; any answer below 400 counts as delivered."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": f"remotebackups/{__version__}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=SEND_TIMEOUT_SECONDS) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        # The error carries the open response; left to the garbage collector it leaks a socket
        exc.close()
        raise


class Notifier:
    """Decides which runs and checks deserve a message, and sends it without blocking anyone.

    Problems are reported once, and the first good run or check after them is reported too,
    so a quiet phone means things are fine. The state lives in memory: a restart forgets it.
    """

    def __init__(
        self,
        config_provider: Callable[[], Config],
        probe_interval_seconds: float,
        sender: Sender = post_json,
    ) -> None:
        self._config_provider = config_provider
        self._probe_interval = probe_interval_seconds
        self._sender = sender
        self._run_problem = False
        self._failed_checks = 0
        self._unreachable_reported = False
        self._tasks: set[asyncio.Task[None]] = set()

    def run_finished(self, record: RunRecord) -> None:
        """Called by the engine for every finished run."""
        if record.outcome in PROBLEM_OUTCOMES:
            self._run_problem = True
            word = "failed" if record.outcome is RunOutcome.FAILED else "ended with errors"
            kind = "Dry run" if record.dry_run else "Backup"
            self._spawn(
                "run_problem",
                f"{kind} {word}",
                f"{kind} {record.id} {word}: {_counts(record)}.",
                _run_facts(record),
            )
        elif record.outcome is RunOutcome.COMPLETED and not record.dry_run and self._run_problem:
            self._run_problem = False
            self._spawn(
                "run_recovered",
                "Backup completed again",
                f"Backup {record.id} completed: {_counts(record)}.",
                _run_facts(record),
            )

    def remote_checked(self, ok: bool) -> None:
        """Called after every check of the SSH login, periodic or from the page."""
        if ok:
            self._failed_checks = 0
            if self._unreachable_reported:
                self._unreachable_reported = False
                self._spawn("remote_recovered", "Destination reachable again", "Login works.", {})
            return
        self._failed_checks += 1
        try:
            needed = self._config_provider().notify.unreachable_after
        except ConfigError:
            return
        if self._failed_checks >= needed and not self._unreachable_reported:
            self._unreachable_reported = True
            minutes = round((self._failed_checks - 1) * self._probe_interval / 60)
            self._spawn(
                "remote_unreachable",
                "Destination unreachable",
                f"The login failed {self._failed_checks} checks in a row, over about "
                f"{minutes} minutes. The page says why.",
                {"failed_checks": self._failed_checks},
            )

    async def send_test(self) -> None:
        """Send a test message now and report failure to the caller instead of the log."""
        config = self._config_provider()
        if config.notify.url is None:
            raise NotifyError("NOTIFY_URL is not set")
        body = _body(config, "test", "Test message", "Messages from this instance arrive.", {})
        try:
            await asyncio.to_thread(self._sender, config.notify.url.get_secret_value(), body)
        except Exception as exc:
            raise NotifyError(f"the message was not delivered: {_why(exc)}") from exc

    async def drain(self) -> None:
        """Wait for messages still on their way; used at shutdown."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def _spawn(self, event: str, title: str, message: str, facts: dict[str, Any]) -> None:
        task = asyncio.get_running_loop().create_task(self._send(event, title, message, facts))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, event: str, title: str, message: str, facts: dict[str, Any]) -> None:
        try:
            config = self._config_provider()
        except ConfigError:
            logger.warning("Notification not sent, the configuration is invalid: event=%s", event)
            return
        if config.notify.url is None:
            return
        body = _body(config, event, title, message, facts)
        try:
            await asyncio.to_thread(self._sender, config.notify.url.get_secret_value(), body)
        except Exception as exc:
            logger.warning("Notification not sent: event=%s error=%s", event, _why(exc))
        else:
            logger.info("Notification sent: event=%s", event)


def _why(exc: Exception) -> str:
    """Why a message did not go out, without the address, which often carries a token. The
    network's own errors do not quote it; others, such as http.client's InvalidURL, do."""
    return str(exc) if isinstance(exc, OSError) else type(exc).__name__


def _body(
    config: Config, event: str, title: str, message: str, facts: dict[str, Any]
) -> dict[str, Any]:
    name = config.notify.name
    full_title = f"{name}: {title}"
    return {
        "title": full_title,
        "message": message,
        "body": message,
        "event": event,
        "instance": name,
        **facts,
    }


def _counts(record: RunRecord) -> str:
    total = len(record.folders)
    warned = f", {record.folders_warned} with a warning" if record.folders_warned else ""
    return f"{record.folders_ok} of {total} folders ok, {record.folders_failed} failed{warned}"


def _run_facts(record: RunRecord) -> dict[str, Any]:
    return {
        "run_id": record.id,
        "outcome": record.outcome.value,
        "trigger": record.trigger.value,
        "dry_run": record.dry_run,
        "folders_total": len(record.folders),
        "folders_ok": record.folders_ok,
        "folders_warned": record.folders_warned,
        "folders_failed": record.folders_failed,
    }
