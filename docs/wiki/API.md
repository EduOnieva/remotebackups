# API

Everything the page shows comes from a JSON API under `/api`, documented live at `/docs`
(Swagger UI). No authentication unless `WEB_TOKEN` or a sign-in provider is set: then every
call needs `Authorization: Bearer <token>` with `WEB_TOKEN`, or the cookie of a person signed
in on the page. `WEB_READ_TOKEN` is a second Bearer token that opens only `GET /api/status`
and `GET /api/pool_status`; any other call with it answers 403 (see [[Networking]]):

```bash
curl -H "Authorization: Bearer $(cat /run/secrets/web_token)" http://remotebackups:8080/api/status
```

State-changing calls (`POST`, `PUT`, `DELETE`) must carry `Content-Type: application/json`,
and from a browser must come from the page's own origin. From a script:

```bash
curl -X POST -H 'Content-Type: application/json' http://remotebackups:8080/api/runs -d '{"dry_run": true}'
```

## Endpoints

| Endpoint | What it does |
|---|---|
| `GET /healthz` | `{"status": "ok", "version", "reasons": [], "next_run_at"}`; 503 with `"degraded"` and the reason when the scheduler loop is not running or the copies have stopped ([[Operations]]). Open whatever login is set |
| `GET /api/status` | State, current and last run, next scheduled run, remote reachability, UI settings, who is signed in |
| `POST /login` | Body `{"token": "..."}`: trade `WEB_TOKEN` for this browser's session cookie. 204, 401 for a wrong token, 404 when no `WEB_TOKEN` is set |
| `POST /logout` | End the login of this browser. 204 |
| `GET /api/folders` | The configured folders: enabled, paused, `allow_delete`, `mirror`, `ownership`, `ownership_differs` (true when that is not the mode of `rsync.ownership`), whether the source exists |
| `PUT /api/folders/{name}` | Body `{"paused": true}` or `false`; answers the folder as `GET /api/folders` lists it. 409 while a run is active, 400 for a folder disabled in the file, 404 for an unknown one |
| `PUT /api/schedule` | Body `{"paused": true}` or `false`: skip scheduled runs until the container restarts. Answers `{"cron": "30 2 * * 1", "paused": true, "next_run_at": "..."}`. 400 when there is no schedule |
| `POST /api/runs` | Start a run; body `{"delete": false, "dry_run": false, "folders": ["documents"]}`, all optional. 202 with the run id, 409 while a run is active, 400 for an unknown folder, an invalid configuration, or `"delete": true` on an instance locked with `ALLOW_DELETE=false` |
| `POST /api/runs/current/cancel` | Stop the active run. 202, or 404 when none is active |
| `POST /api/notify/test` | Send a test message to the webhook (`NOTIFY_URL`). 204, 400 when none is set, 502 with the reason when it was not delivered |
| `POST /api/remote/check` | Probe the SSH login now; answers like the `remote` object of the status. 409 while a run is active |
| `GET /api/runs?limit=20&offset=0` | Run summaries, newest first, up to 500 a call. `offset` skips that many of the newest, and the header `X-Total-Count` says how many runs there are, so a caller can page; the answer stays a list |
| `GET /api/runs/{id}` | One run with its per-folder results and rsync statistics |
| `GET /api/runs/{id}/log` | The log as text. `offset` and `max_bytes` (up to 1 MiB) read a chunk; `tail` reads the last N bytes from a line start |
| `GET /api/runs/{id}/log/download` | The whole log file as a download, during a run what it holds by then; 404 when the run has no log |
| `GET /api/runs/{id}/log/stream` | The log as Server-Sent Events from byte `start`, live while the run is going |
| `DELETE /api/runs` | Delete all history. 204, or 409 while a run is active |
| `GET /api/settings` | With `WEB_EDIT_CONFIG=true`: `{"base", "values", "environment"}`. `values` holds every key of `config.yaml` with defaults filled in, `environment` the other home with secrets masked, `base` a fingerprint of the file. 404 with the switch off, 403 for the read-only token, 503 while the file is invalid |
| `PUT /api/settings` | Body `{"base": "...", "values": {...}}`: write `values` as the new `config.yaml`. Answers like the `GET`. 409 when the file changed since `base` was read, 422 with `"problems"` (the lines of the start) when the result would be refused, 500 with the reason when the file cannot be written; nothing is written in any of them |
| `GET /api/config` | The effective configuration, secrets masked: the keys of `config.yaml`, and `remote`, the TrueNAS connection and `notify.url` as the environment gives them |
| `GET /api/truenas` | Pools (usage, health, scrub) and alerts as the TrueNAS card shows them, below |
| `GET /api/pool_status` | The v1 shape for dashboards, below |

`GET /login` is the login page, and the sign-in with a provider goes through
`GET /login/oidc` and `GET /login/callback`; those three are for a browser, not for a script.

Run ids look like `20261101T114449Z-d781`: the UTC start time and four hex characters. Every
`/api/runs/{id}` path answers 404 for an id that is not a run. A body or query parameter of
the wrong shape (`"folders": []`, `limit=0`, a missing `paused`) answers 422 with FastAPI's
own description of the problem. While `config.yaml` is invalid, every route that needs it
answers 503 with `{"detail": "configuration is invalid: ..."}`, except `POST /api/runs`,
which answers 400 with the same text, and `PUT /api/settings`, which answers 422 with the
file's problems; `/healthz`, the run history and the logs keep working.

## The status

```json
{
  "state": "idle",
  "current_run": null,
  "last_run": {
    "id": "20261101T114449Z-d781", "trigger": "manual", "delete": false, "dry_run": false,
    "outcome": "completed", "started_at": "2026-11-01T11:44:49.312000Z",
    "finished_at": "2026-11-01T11:45:52.104000Z", "duration_s": 62.79,
    "folders_total": 8, "folder_names": ["documents", "photos", "..."],
    "folders_ok": 8, "folders_warned": 0, "folders_failed": 0,
    "files_transferred": 1, "files_deleted": 0,
    "bytes_sent": 250060676,
    "reason": null, "current_folder": null
  },
  "next_run_at": "2026-11-02T02:30:00+01:00",
  "schedule": "30 2 * * *",
  "schedule_paused": false,
  "remote": {
    "host": "nas.lan", "user": "backup", "port": 22, "auth": "key", "host_key_policy": "tofu",
    "ok": true, "message": "ok", "checked_at": "2026-11-01T11:44:30Z"
  },
  "truenas_enabled": true,
  "notify": true,
  "allow_delete": true,
  "edit_config": false,
  "dark_theme": true, "locale": "en-GB", "clock": "24h",
  "version": "2.11", "started_at": "2026-11-01T11:38:02Z",
  "signed_in": {"name": "alex", "via": "provider"}
}
```

`allow_delete` is false when the instance is locked against deleting with
`ALLOW_DELETE=false`; `POST /api/runs` with `"delete": true` then answers 400, and
`allow_delete` of every folder in `GET /api/folders` is false too.

`edit_config` is true when the page may change `config.yaml` (`WEB_EDIT_CONFIG`).

`signed_in` is null when no login is set up. `via` is `provider`, `token` or `read token`;
`name` is the person's name from the provider and null for a token.

`state` is `idle`, `running` or `cancelling`. `current_run` has the same shape as
`last_run` while a run is active, with `current_folder` set. `outcome` is one of
`running`, `completed`, `completed_with_errors`, `cancelled`, `failed`, `aborted`.
Timestamps are UTC, except `next_run_at`, which is in `TZ`.

## A run's detail

`GET /api/runs/{id}` adds `folders` and `log_lines_dropped` to the summary. Each folder:

```json
{
  "name": "videos", "source": "/data/videos", "destination": "/mnt/vault/backup/videos",
  "status": "ok", "exit_code": 0, "message": null,
  "started_at": "...", "finished_at": "...", "duration_s": 61.6,
  "stats": {
    "files_total": 7, "files_transferred": 1, "files_created": 1, "files_deleted": 0,
    "total_size": 795000000, "bytes_sent": 250060676, "bytes_received": 39, "speedup": 3.18
  }
}
```

`status` is `pending`, `running`, `ok`, `warning`, `failed`, `cancelled` or `skipped`;
`message` explains a failure, a warning or a skip in words, including the rsync exit code's
meaning. `warning` is a folder whose files vanished while they were copied, also in a second
try; a summary counts it in `folders_warned`, not in `folders_ok` or `folders_failed`. `stats` is
null when rsync printed no `--stats` block (it did not start, or was stopped early).
`log_lines_dropped` is how many lines the log misses, past its cap or on a full disk.

## The log

Each line of a folder starts with the folder's name and ` | `; [[Operations]] shows the
shape.

`GET /api/runs/{id}/log?tail=65536` returns text with three headers: `X-Log-Start` and
`X-Log-Offset` are the byte range returned, `X-Log-Complete` says whether the run is over
and the range reaches the end. To follow a running log, call again with `offset` set to the
last `X-Log-Offset`.

`GET /api/runs/{id}/log/stream?start=0` is an SSE stream from byte `start`: `line` events
carry one log line each, with the byte offset after it as the event id, so a client
reconnecting with `Last-Event-ID` continues where it stopped (the header beats `start`); a `state` event carries the outcome when it changes; `end`
closes the stream when the run is over and everything was sent. A comment line keeps the
connection alive every 15 seconds of silence.

## TrueNAS

`GET /api/truenas` is what the TrueNAS card draws, from the same cached query as
`/api/pool_status`:

```json
{
  "enabled": true, "fetched_at": "2026-11-03T10:48:12.520000Z", "error": null,
  "pools": [
    {
      "name": "tank", "alias": "disk-0", "status": "ONLINE", "healthy": true,
      "size": 15942918602752, "allocated": 9724180348928,
      "free": 6218738253824, "available": 6081299300352,
      "scrub_state": "FINISHED", "scrub_ended_at": "2026-10-25T10:48:12.520000Z", "scrub_errors": 0,
      "used_pct": 61.0
    }
  ],
  "alerts": [
    {
      "level": "WARNING", "text": "SMART: Device /dev/sdd, 2 Currently unreadable (pending) sectors.",
      "since": "2026-11-01T10:48:12.520000Z", "dismissed": false, "rank": 3
    }
  ]
}
```

Sizes are bytes. `free` is the pool's `FREE` from `pool.query`, which includes the space ZFS
keeps back; `available` is the root dataset's `available` from `pool.dataset.query`, what can
still be written, and is what the card and `/api/pool_status` show (`null` when TrueNAS did
not return the root dataset). `used_pct` is `allocated` over `size`. `alias` follows
`truenas.pool_aliases` and is the pool's name without one. `rank` orders the alerts, higher
is more urgent: `INFO` 0, `NOTICE` 1, `WARNING` 3, `ERROR` 4, `CRITICAL` 5, `ALERT` 6,
`EMERGENCY` 7, any other level 2. When the NAS cannot be reached, `error` carries the message
and the lists are empty; without TrueNAS the answer is `{"enabled": false, ...}` with no pools.

## pool_status, the v1 shape

```json
{"sync_errors": 0, "alerts": 1, "disk-0": "6.08 TB", "disk-1": "3.21 TB"}
```

`sync_errors` is the number of folders that the last run should have copied and did not. A
run that failed before its first folder, as without the SSH key, or that was cut short by a
crash, counts every folder it had not copied. A run that somebody stopped counts only the folders that failed, and
a dry run changes nothing here. `alerts` and
one key per pool come from TrueNAS. A pool's value is the space left to write, its root
dataset's `available` in decimal TB (`zpool list` shows `FREE` in TiB, before ZFS's slop
space), or `"unknown"` when the root dataset is missing; the pool keys follow
`truenas.pool_aliases`. Without TrueNAS the answer is `{"sync_errors": 0, "truenas": "disabled"}`,
and when the NAS cannot be reached `{"sync_errors": 0, "error": "Failed to connect to TrueNAS: ..."}`.

## Dashboards

**Homepage** (gethomepage.dev), a `customapi` widget on the status. With a login set up,
give it the read-only token in its `headers` option; `/api/pool_status` takes the same:

```yaml
- Backups:
    icon: mdi-backup-restore
    href: http://remotebackups:8080
    widget:
      type: customapi
      url: http://remotebackups:8080/api/status
      headers:
        Authorization: Bearer <WEB_READ_TOKEN>
      mappings:
        - field: state
          label: State
        - field:
            last_run: outcome
          label: Last run
        - field:
            last_run: finished_at
          label: Finished
          format: relativeDate
        - field: next_run_at
          label: Next
          format: relativeDate
```

**Home Assistant**, a REST sensor pair:

```yaml
rest:
  - resource: http://remotebackups:8080/api/status
    scan_interval: 300
    sensor:
      - name: Backup state
        value_template: "{{ value_json.state }}"
      - name: Backup last outcome
        value_template: "{{ value_json.last_run.outcome if value_json.last_run else 'none' }}"
      - name: Backup next run
        value_template: "{{ value_json.next_run_at }}"
        device_class: timestamp
```

**Uptime Kuma** or any HTTP monitor: watch `/healthz` for a 200, and a keyword monitor on
`/api/status` for `"outcome":"completed"` if you want to be told about a bad night.

**A script that starts a run and waits for it**:

```bash
id=$(curl -s -X POST -H 'Content-Type: application/json' http://remotebackups:8080/api/runs | jq -r .run_id)
until [ "$(curl -s http://remotebackups:8080/api/status | jq -r .state)" = idle ]; do sleep 10; done
curl -s http://remotebackups:8080/api/runs/$id | jq '{outcome, folders_ok, folders_failed, bytes_sent}'
```
