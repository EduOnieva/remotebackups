"""Read alerts and pool space from TrueNAS over its DDP WebSocket API (blocking)."""

import json
import logging
import ssl
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from websocket import create_connection

from remotebackups.truenas.models import AlertInfo, PoolInfo

logger = logging.getLogger(__name__)

# Decimal, like `df -H` and the disk vendors; ZFS's own "T" is TiB, 10% bigger
TB = 1000**4


def root_datasets_query(pools: list[dict[str, Any]]) -> list[Any]:
    """Filters and options for `pool.dataset.query`: each pool's root dataset, `available` only."""
    names = [str(p.get("name")) for p in pools]
    return [
        [["id", "in", names]],
        {
            "extra": {
                "retrieve_children": False,
                "properties": ["available"],
                "retrieve_user_props": False,
            }
        },
    ]


@dataclass(frozen=True)
class PoolStatus:
    """What one query produced: the v1-shaped result plus the parsed details for the UI."""

    result: dict[str, int | str]
    alert_texts: tuple[str, ...] = field(default_factory=tuple)
    pools: tuple[PoolInfo, ...] = field(default_factory=tuple)
    alerts: tuple[AlertInfo, ...] = field(default_factory=tuple)


class TrueNASClient:
    # Events and pings can arrive before our result; stop waiting after this many
    MAX_SKIPPED_MESSAGES = 50

    def __init__(
        self,
        host: str,
        api_key: str,
        *,
        verify_tls: bool = False,
        pool_aliases: Mapping[str, str] | None = None,
        timeout_seconds: float = 30,
        username: str | None = None,
    ) -> None:
        self._host = host
        self._api_key = api_key
        self._username = username
        self._verify_tls = verify_tls
        self._aliases = dict(pool_aliases or {})
        self._timeout = timeout_seconds

    def get_pool_status(self) -> dict[str, int | str]:
        """`{"alerts": n, "<alias or pool>": "X TB", ...}`, or `{"error": "..."}`.

        X is the space left to write (the root dataset's `available`) in decimal TB, or
        "unknown" when TrueNAS did not return the root dataset.
        """
        return self.query().result

    def query(self) -> PoolStatus:
        ws = None
        try:
            ws = create_connection(
                f"wss://{self._host}/websocket",
                sslopt={"cert_reqs": ssl.CERT_REQUIRED if self._verify_tls else ssl.CERT_NONE},
                timeout=self._timeout,
            )
            ws.send(json.dumps({"msg": "connect", "version": "1", "support": ["1"]}))
            handshake = json.loads(ws.recv())
            if handshake.get("msg") != "connected":
                raise RuntimeError(f"DDP handshake rejected: {handshake.get('msg')}")
            self._login(ws)
            alerts = self._call(ws, "alert.list") or []
            pools = self._call(ws, "pool.query") or []
            datasets = (
                self._call(ws, "pool.dataset.query", root_datasets_query(pools)) if pools else []
            )
        except Exception as exc:
            # A NAS that is off or asleep is expected; the caller decides how loud to be
            return PoolStatus({"error": f"Failed to connect to TrueNAS: {exc}"})
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception as exc:
                    logger.warning("Error closing TrueNAS WebSocket: %s", exc)

        result: dict[str, int | str] = {"alerts": len(alerts)}
        parsed_alerts = tuple(
            sorted((AlertInfo.from_api(a) for a in alerts), key=lambda a: -a.rank)
        )
        available = {
            str(d["id"]): int(d["available"]["parsed"])
            for d in datasets or []
            if (d.get("available") or {}).get("parsed") is not None
        }
        parsed_pools = tuple(
            PoolInfo.from_api(p, self._aliases, available.get(str(p.get("name")))) for p in pools
        )
        for pool in parsed_pools:
            # Keyed by name (or its alias): TrueNAS ids are database rows that change on recreate
            result[pool.alias] = (
                f"{round(pool.available / TB, 2)} TB" if pool.available is not None else "unknown"
            )
        return PoolStatus(result, tuple(a.text for a in parsed_alerts), parsed_pools, parsed_alerts)

    def _login(self, ws: Any) -> None:
        """auth.login_ex when the key's user is known (TrueNAS 25.04 and later), else the older
        auth.login_with_api_key, which TrueNAS marks for removal in release 28."""
        if self._username is None:
            if not self._call(ws, "auth.login_with_api_key", [self._api_key]):
                raise RuntimeError("API key rejected")
            return
        answer = self._call(
            ws,
            "auth.login_ex",
            [{"mechanism": "API_KEY_PLAIN", "username": self._username, "api_key": self._api_key}],
        )
        outcome = answer.get("response_type") if isinstance(answer, dict) else None
        if outcome != "SUCCESS":
            raise RuntimeError(f"API key rejected for user {self._username} ({outcome})")

    def _call(self, ws: Any, method: str, params: list[Any] | None = None) -> Any:
        """One DDP method call; unrelated traffic (events, pongs, other ids) is skipped."""
        request_id = str(uuid.uuid4())
        ws.send(
            json.dumps(
                {"id": request_id, "msg": "method", "method": method, "params": params or []}
            )
        )
        for _ in range(self.MAX_SKIPPED_MESSAGES):
            raw = ws.recv()
            if not raw or not raw.strip():
                continue
            response = json.loads(raw)
            if response.get("msg") != "result" or response.get("id") != request_id:
                continue
            if "error" in response:
                raise RuntimeError(f"DDP method {method} failed: {response['error']}")
            return response.get("result")
        raise RuntimeError(
            f"No result for DDP method {method} after {self.MAX_SKIPPED_MESSAGES} messages"
        )
