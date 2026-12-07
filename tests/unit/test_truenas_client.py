import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

from remotebackups.truenas.client import TrueNASClient

TIB = 1024**4
# ZFS keeps this much of the pool back (slop space), so `available` is below `free`
SLOP = 128 * 1024**3

Scripted = str | Callable[["FakeWebSocket"], str]


class FakeWebSocket:
    """Scripted DDP server side: records what was sent and replays queued messages on recv()."""

    def __init__(self, scripted: list[Scripted]) -> None:
        self.sent: list[dict[str, Any]] = []
        self.incoming = list(scripted)
        self.closed = False

    def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def recv(self) -> str:
        item = self.incoming.pop(0)
        return item(self) if callable(item) else item

    def close(self) -> None:
        self.closed = True


def result_for_last_request(result: Any) -> Callable[[FakeWebSocket], str]:
    return lambda ws: json.dumps({"msg": "result", "id": ws.sent[-1]["id"], "result": result})


CONNECTED = json.dumps({"msg": "connected", "session": "abc123"})
POOLS = [
    {
        "id": 1,
        "name": "backup-disk-0",
        "status": "ONLINE",
        "healthy": True,
        "size": 7 * TIB,
        "allocated": int(3.58 * TIB),
        "free": int(3.42 * TIB),
        "scan": {"state": "FINISHED", "end_time": {"$date": 1793145600000}, "errors": 0},
    },
    {
        "id": 3,
        "name": "backup-disk-1",
        "status": "DEGRADED",
        "healthy": False,
        "size": 4 * TIB,
        "allocated": int(3.5 * TIB),
        "free": int(0.5 * TIB),
        "scan": None,
    },
]


def root_dataset(pool: dict[str, Any]) -> dict[str, Any]:
    available = pool["free"] - SLOP
    return {
        "id": pool["name"],
        "type": "FILESYSTEM",
        "name": pool["name"],
        "pool": pool["name"],
        "available": {
            "parsed": available,
            "rawvalue": str(available),
            "value": f"{available / TIB:.2f} TiB",
            "source": "NONE",
            "source_info": None,
        },
    }


DATASETS = [root_dataset(p) for p in POOLS]
ALERTS = [
    {
        "id": "f1e2",
        "level": "WARNING",
        "formatted": "Pool backup-disk-1 state is DEGRADED",
        "datetime": {"$date": 1793232000000},
        "dismissed": False,
    }
]


def client(**kwargs: Any) -> TrueNASClient:
    return TrueNASClient("100.64.0.9", "1-testtoken", **kwargs)


def test_pool_status_keys_pools_by_name() -> None:
    ws = FakeWebSocket(
        [
            CONNECTED,
            result_for_last_request(True),
            result_for_last_request(ALERTS),
            result_for_last_request(POOLS),
            result_for_last_request(DATASETS),
        ]
    )
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        full = client().query()
    status = full.result

    assert status == {"alerts": 1, "backup-disk-0": "3.62 TB", "backup-disk-1": "0.41 TB"}
    assert full.alert_texts == ("Pool backup-disk-1 state is DEGRADED",)

    first, second = full.pools
    assert (first.alias, first.status, first.healthy, first.used_pct) == (
        "backup-disk-0",
        "ONLINE",
        True,
        51.1,
    )
    assert first.available == int(3.42 * TIB) - SLOP
    assert first.scrub_state == "FINISHED"
    assert first.scrub_errors == 0
    assert first.scrub_ended_at == datetime(2026, 10, 28, 0, 0, tzinfo=UTC)
    assert (second.healthy, second.scrub_ended_at, second.used_pct) == (False, None, 87.5)
    alert = full.alerts[0]
    assert (alert.level, alert.rank, alert.dismissed) == ("WARNING", 3, False)
    assert alert.since == datetime(2026, 10, 29, 0, 0, tzinfo=UTC)
    methods = [m["method"] for m in ws.sent if m["msg"] == "method"]
    assert methods == ["auth.login_with_api_key", "alert.list", "pool.query", "pool.dataset.query"]
    assert ws.sent[1]["params"] == ["1-testtoken"]
    filters, options = ws.sent[-1]["params"]
    assert filters == [["id", "in", ["backup-disk-0", "backup-disk-1"]]]
    assert options["extra"]["retrieve_children"] is False
    assert len({m["id"] for m in ws.sent if m["msg"] == "method"}) == 4, "one id per call"
    assert ws.closed


def test_aliases_rename_pools_and_unlisted_pools_keep_their_name() -> None:
    ws = FakeWebSocket(
        [
            CONNECTED,
            result_for_last_request(True),
            result_for_last_request([]),
            result_for_last_request(POOLS),
            result_for_last_request(DATASETS),
        ]
    )
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        status = client(pool_aliases={"backup-disk-0": "disk-0"}).get_pool_status()
    assert status == {"alerts": 0, "disk-0": "3.62 TB", "backup-disk-1": "0.41 TB"}


def test_unrelated_messages_are_skipped() -> None:
    ws = FakeWebSocket(
        [
            CONNECTED,
            "",
            json.dumps({"msg": "pong"}),
            result_for_last_request(True),
            json.dumps({"msg": "changed", "collection": "alert.list"}),
            json.dumps({"msg": "result", "id": "someone-elses-call", "result": "ignored"}),
            result_for_last_request([]),
            result_for_last_request(POOLS[:1]),
            result_for_last_request(DATASETS[:1]),
        ]
    )
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        status = client().get_pool_status()
    assert status == {"alerts": 0, "backup-disk-0": "3.62 TB"}


def test_pool_without_its_root_dataset_reports_unknown() -> None:
    ws = FakeWebSocket(
        [
            CONNECTED,
            result_for_last_request(True),
            result_for_last_request([]),
            result_for_last_request(POOLS),
            result_for_last_request(DATASETS[:1]),
        ]
    )
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        full = client().query()
    assert full.result == {"alerts": 0, "backup-disk-0": "3.62 TB", "backup-disk-1": "unknown"}
    assert full.pools[1].available is None


def test_ddp_error_is_reported() -> None:
    ws = FakeWebSocket(
        [
            CONNECTED,
            lambda s: json.dumps(
                {"msg": "result", "id": s.sent[-1]["id"], "error": {"reason": "Invalid API key"}}
            ),
        ]
    )
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        status = client().get_pool_status()
    assert set(status) == {"error"}
    assert "Invalid API key" in str(status["error"])
    assert ws.closed


def test_connection_failure_is_reported() -> None:
    with patch(
        "remotebackups.truenas.client.create_connection",
        side_effect=OSError(113, "Host is unreachable"),
    ):
        status = client().get_pool_status()
    assert set(status) == {"error"}
    assert "Host is unreachable" in str(status["error"])


def test_tls_verification_is_passed_through() -> None:
    ws = FakeWebSocket([CONNECTED, result_for_last_request(False)])
    with patch("remotebackups.truenas.client.create_connection", return_value=ws) as connect:
        status = client(verify_tls=True).get_pool_status()
    assert "API key rejected" in str(status["error"])
    assert connect.call_args.kwargs["sslopt"]["cert_reqs"] == 2, "ssl.CERT_REQUIRED"


def test_alerts_are_sorted_most_urgent_first() -> None:
    alerts = [
        {"level": "INFO", "formatted": "Updates are available"},
        {"level": "CRITICAL", "formatted": "Pool faulted"},
        {"level": "WARNING", "formatted": "Scrub overdue", "datetime": "2026-10-29T10:00:00Z"},
    ]
    ws = FakeWebSocket(
        [
            CONNECTED,
            result_for_last_request(True),
            result_for_last_request(alerts),
            result_for_last_request([]),
        ]
    )
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        full = client().query()
    assert [a.level for a in full.alerts] == ["CRITICAL", "WARNING", "INFO"]
    assert full.alerts[1].since == datetime(2026, 10, 29, 10, 0, tzinfo=UTC)
    assert full.result == {"alerts": 3}


def test_with_a_username_the_current_login_is_used() -> None:
    ws = FakeWebSocket(
        [
            CONNECTED,
            result_for_last_request({"response_type": "SUCCESS", "authenticator": "LEVEL_1"}),
            result_for_last_request([]),
            result_for_last_request([]),
        ]
    )
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        status = client(username="backup").get_pool_status()

    assert status == {"alerts": 0}
    login = ws.sent[1]
    assert login["method"] == "auth.login_ex"
    assert login["params"] == [
        {"mechanism": "API_KEY_PLAIN", "username": "backup", "api_key": "1-testtoken"}
    ]


def test_a_refused_current_login_names_the_user_and_the_answer() -> None:
    ws = FakeWebSocket([CONNECTED, result_for_last_request({"response_type": "AUTH_ERR"})])
    with patch("remotebackups.truenas.client.create_connection", return_value=ws):
        status = client(username="backup").get_pool_status()

    assert status == {
        "error": "Failed to connect to TrueNAS: API key rejected for user backup (AUTH_ERR)"
    }
    assert [m["method"] for m in ws.sent if m["msg"] == "method"] == ["auth.login_ex"]
