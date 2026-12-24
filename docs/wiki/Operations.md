# Operations

## What a run does

For each enabled folder, in order, one `rsync` is started over SSH:

```
rsync -a -v -z --partial --stats --no-owner --no-group [--delete] [--dry-run] [--timeout=N] --exclude=... \
  -e "ssh -F /run/remotebackups/ssh/config" /data/documents/ backup@host:/mnt/backup/documents/
```

Before the first folder the run takes a lock in `/config/runs`, copies the key into the
runtime directory and writes the ssh config. Each folder's rsync output goes to the run's
log as it arrives, and its `--stats` block is parsed into the files and bytes the UI shows.
A folder whose source directory is missing inside the container fails without starting
rsync. A bind mount whose host path is gone can also show up as an empty directory: a run
without `--delete` then copies nothing, and a run with `--delete` fails that folder without
starting rsync, since it would empty the folder's backup. A folder with `mirror: true` has
`--delete` on every run, so there this holds on every run. A dry run still lists what it would
delete.

Only one run at a time. Starting a second one answers 409, and a scheduled run that finds
another run active is skipped with a warning, never queued.

Outcomes: **completed**, **completed with errors** (some folders failed, the rest ran),
**failed** (every folder failed, or the run could not start: no key, lock held),
**cancelled** (Stop, or the container was stopped) and **aborted** (the application was
killed mid-run; marked at the next start). An error in one folder, one the tool did not
expect included, fails that folder alone: the ones after it are still copied.

A folder can also end as a **warning**. That is rsync's exit 24: files that were listed and
gone when rsync came to read them, which is what a folder in use looks like. Such a folder is
tried once more at once, and a clean second try is *ok*. If files vanish again it is a
warning and not a failure, because everything that was there was copied. A run with warnings
and no failed folder is **completed**: `run-once` exits 0, no message is sent, and
`sync_errors` in `/api/pool_status` stays 0. The page shows the folder in amber, with what
happened in its note.

## Scheduled and manual

| | Scheduled | Manual |
|---|---|---|
| Started by | `schedule.cron` | the Run buttons, `POST /api/runs`, `run-once` |
| `--delete` | only for folders with `mirror: true` | for folders with `mirror: true`; for the others with the `--delete` toggle, where `allow_delete: true` |
| `--dry-run` | never | with the `--dry-run` toggle |
| `--timeout` | `schedule.rsync_timeout` | never |
| Folders | every enabled, unpaused folder | the same, or the one named |

The toggles beside Run apply to the next run and are consumed by it: while the run is active
they show its flags and are locked, afterwards they are off. `--delete` with `--dry-run`
previews a deletion: rsync lists what it would delete and touches nothing. The page asks
before a run with the `--delete` toggle; it does not ask for a folder with `mirror: true`,
whose every run deletes because `config.yaml` says so.

With `ALLOW_DELETE=false` in the environment the instance is locked against deleting: the
`--delete` row of the table is "never" in both columns, the page shows no `--delete` toggle,
and a run that asks for it is refused instead of being started without it.

A dry run's log ends with a count for each folder and a total, so nobody has to count
lines:

```
[INFO] Dry run: documents: 12 files would be sent, 3 deleted
[INFO] Dry run: photos: 0 files would be sent, 0 deleted
[INFO] Dry run total: 12 files would be sent, 3 deleted
```

"Sent" is rsync's own count of regular files it would transfer. "Deleted" counts files and
directories together, and is 0 for a folder the run would not delete in. A folder whose
rsync did not reach its summary has no count, and its line says so. The numbers come from
rsync's `--stats`, which is among the default `rsync.options`. `run-once --dry-run` prints
the same lines, and the Folders Details table under the log has a Deleted column for every
run, real ones too.

## Pausing

**Pause schedule** in the Status card makes the scheduler skip due runs; they are never
deferred, so resuming starts nothing by itself. **Pause** on a folder row makes runs skip
that folder; the button then reads **Resume**. Both last until the container restarts, which
forgets every pause; the permanent switches are `schedule.cron` and the folder's
`enabled: false` in `config.yaml`. A folder cannot be paused or resumed while a run is
active, since the toggle could only apply to the next one.

## Stopping

**Stop** sends SIGTERM to the running rsync's process group, which includes its ssh, and
skips the remaining folders. After ten seconds without exit it sends SIGKILL. `--partial`
keeps the partially transferred file on the destination, so the next run resumes it.

`docker stop` does the same: the scheduler is stopped first so nothing new starts, then the
active run is cancelled, then the web server closes. The compose files give it 30 seconds.

An update recreates the container, which is a `docker stop`: a run in progress ends as
cancelled. The release tags are rebuilt every week, so an automatic updater recreates the
container about once a week, at whatever time it checks. Either leave this container out of
automatic updates, or update only while no run is active:

```bash
docker compose pull
until docker exec remotebackups wget -qO- http://127.0.0.1:8080/api/status | grep -q '"state":"idle"'; do sleep 60; done
docker compose up -d
```

The image is downloaded first, so only seconds pass between the check and the restart; a
scheduled run falls into them only when it is due at that very moment.

That line asks without a login, on the default address. With `WEB_TOKEN` or the sign-in set
the status answers 401 to it and the loop never ends, so send the read-only token; with
`WEB_HOST` or `WEB_PORT` set, put that address and port in place of `127.0.0.1:8080`:

```bash
docker exec remotebackups sh -c 'wget -qO- --header "Authorization: Bearer $(cat /run/secrets/web_read_token)" http://127.0.0.1:8080/api/status'
```

## Messages when something needs attention

With `NOTIFY_URL` set in the environment (as `FILE__NOTIFY_URL` when it carries a token),
the service posts one JSON message to it:

| Event | When |
|---|---|
| `run_problem` | a run failed or ended with errors; dry runs included |
| `run_recovered` | the first real run that completes after such a run |
| `remote_unreachable` | the login check failed `notify.unreachable_after` times in a row (3: about ten minutes) |
| `remote_recovered` | the first good check after that |
| `test` | **Send test message** in the Remote card, shown once a URL is set |

A stopped or cancelled run sends nothing; someone stopped it. Neither does a run whose
only blemish is a folder with a warning. Messages come from the service, not from
`run-once`, and what was reported is forgotten at a restart.

The body carries `title`, `message` and `body`, the fields the common receivers read, then
the facts as their own keys: `event`, `instance` (`notify.name`), and for runs `run_id`,
`outcome`, `trigger`, `dry_run`, `folders_total`, `folders_ok`, `folders_warned` and
`folders_failed`. It never
holds a path, a folder's source or destination, or a host name, since the receiver may be a
public service.

```json
{"title": "server-a: Backup ended with errors",
 "message": "Backup 20261207T023000Z-ab12 ended with errors: 7 of 8 folders ok, 1 failed.",
 "body": "...the same...", "event": "run_problem", "instance": "server-a",
 "run_id": "20261207T023000Z-ab12", "outcome": "completed_with_errors", "trigger": "scheduled",
 "dry_run": false, "folders_total": 8, "folders_ok": 7, "folders_warned": 0,
 "folders_failed": 1}
```

The URL for common receivers:

- **ntfy:** the topic URL with a template that takes the title and message from the JSON:
  `https://ntfy.sh/<topic>?tpl=yes&t={{.title}}&m={{.message}}`. Without spaces: an address
  with one in it is refused at start.
- **Gotify:** `https://<gotify>/message?token=<application token>`; it reads `title` and
  `message`.
- **Apprise API:** `http://<apprise>:8000/notify/<key>`; it reads `title` and `body`, and
  passes the message on to whatever that key is set up for.
- **Home Assistant:** `http://<home-assistant>:8123/api/webhook/<id>`; the automation sees
  the body as `trigger.json`.

A message that cannot be delivered is a warning in the container log; the log never shows
the URL. Press **Send test message** after any change to see the error on the page instead.

## Logs and history

The application itself logs to stderr: `docker logs remotebackups`. The compose files cap
that at three files of 10 MB through Docker. The application's own messages are at `INFO`
and above; `LOG_LEVEL=DEBUG` only adds the debug output of the libraries it uses.

It has a line when a run starts and one when it ends. The end is a warning unless the run
completed, and it names every folder that failed, with the reason:

```
2026-12-23 02:30:00,021 INFO    remotebackups.scheduler: Scheduled run 20261223T013000Z-ab12 started
2026-12-23 02:52:45,399 WARNING remotebackups.app: Run 20261223T013000Z-ab12 finished: trigger=scheduled dry_run=False outcome=completed_with_errors ok=18 warned=0 failed=1 reason=photos: rsync exit 23: partial transfer due to error (see rsync's messages in the run's log)
2026-12-23 08:14:09,870 INFO    remotebackups.web.api: Manual run 20261223T071409Z-cd34 started from the UI: delete=False dry_run=False folders=photos
```

A run that a crash or a kill cut off is named at the next start. A `run-once` is a process of
its own: it reports on the terminal it was started from, and nothing of it is here.

Each run has a record and a log under `/config/runs/`, `<id>.json` and `<id>.log`. The log
holds the engine's own lines, timestamped and tagged `[INFO]`, `[WARN]`, `[ERROR]`, and the
raw rsync output between them. Every line written while a folder is copied starts with that
folder's name, so `grep '^documents | '` picks one folder out of a run; the lines of the run
itself, its start and its end, carry no name:

```
2026-12-23 02:30:00 [INFO] Run 20261223T013000Z-ab12 started: trigger=scheduled ...
documents | 2026-12-23 02:30:00 [INFO] Folder documents: /data/documents -> /mnt/backup/documents
documents | taxes/2026.pdf
documents | 2026-12-23 02:30:04 [INFO] Folder documents: done
```

The UI loads the last 256 KiB of a big log and keeps 2,000
lines on screen; the file name in the log title downloads the whole file, or during a run
what it holds by then. A single log is
capped at `history.max_log_bytes` (50 MiB); past it rsync lines are counted, not stored.
With `--info=progress2` or `--progress` among the rsync options, every update of the
progress is a line of its own.

When the disk under `/config` is full, or has become read-only, the copies go on. The run's
log misses the lines that the disk did not take, and its record is kept in memory, where the
page reads it as ever. The container's own log says so, as an error. Once the disk takes
writes again, the next run writes the waiting records too, a dry run will do. A restart
before that loses them: such a run is then missing, or marked *aborted* although it may have
ended well.

Records older than `history.keep_days` (40) are deleted at startup and after every run.
**Clear history** deletes everything at once, when no run is active. There is no limit by
number. The Runs card shows ten runs a page, the newest first, with **Newer** and **Older**
under the table; a run that starts brings the first page back, unless you are reading an
older run you clicked.

## The CLI

Every command runs inside the container with the same configuration as the service:

```bash
docker exec remotebackups remotebackups check-config            # validate; "OK: 8 enabled folder(s) of 8, schedule 30 2 * * *, TrueNAS on"
docker exec remotebackups remotebackups print-config --redact   # the effective configuration as YAML, secrets masked
docker exec remotebackups remotebackups print-example-config    # the commented template of this version
docker exec remotebackups remotebackups run-once                # one run in the foreground, exit 0 when clean
docker exec remotebackups remotebackups run-once --dry-run --folder documents
docker exec remotebackups remotebackups run-once --delete
docker exec remotebackups remotebackups healthcheck             # what Docker's HEALTHCHECK asks; exit 0 when /healthz answers 200
docker exec remotebackups remotebackups --version
```

`print-config` without `--redact` prints the SSH password, the TrueNAS API key and the
webhook's address in clear;
keep `--redact` unless you need to see them. `--folder` can be given more than once.

`run-once` takes the same lock as the service. Beside an active run it does not start: it
says so, exits 1 and records nothing. A run it started is recorded and shows in the UI like
any other, and the service's scheduler refuses to overlap it. Exit codes: 1 when the run did
not complete cleanly or could not start beside another, 2 for a
configuration problem, 3 when the service cannot start (the port is taken, or `/config` or
the runtime directory cannot be written).

## Backing up the backup tool

Everything the container owns is under `/config`: `config.yaml`, `ssh/known_hosts` with the
pinned host key, `runs/` with the history, the optional `custom.css` and `custom.js`, and
`config.yaml.bak` once the page has saved the settings.
Copy that directory and the container is disposable. The private key is not in it; it lives
wherever you mounted it from. With `docker-compose.tailscale.yaml`, the host's `config/` also
holds `tailscale/`, the sidecar's login to your tailnet: keep every copy of it as private as
the key.

Moving to another server: copy `/config`, mount the same key, start the same compose file.
The pinned host key is still valid because it is the destination's, not the server's.

## Restoring

The backup is a plain directory tree on the destination, owned by the backup user, with the
original permissions and timestamps. Nothing proprietary: any rsync, scp or a file manager
on the NAS can read it. To bring a folder back, run rsync the other way from the server,
with the same key:

```bash
# Preview first: what would come back, and what would be overwritten
rsync -av --dry-run -e 'ssh -i ~/.ssh/remotebackups' backup@192.168.1.20:/mnt/tank/backup/documents/ /srv/documents/

# Then for real; drop --dry-run. Without --delete nothing on the server is removed
rsync -av -e 'ssh -i ~/.ssh/remotebackups' backup@192.168.1.20:/mnt/tank/backup/documents/ /srv/documents/
```

A single file: `rsync -av -e '...' backup@host:/mnt/tank/backup/documents/taxes/2025.pdf /srv/documents/taxes/`.
With the default `ownership: off`, files come back owned by whoever runs the command.

A folder backed up with `ownership: fake-super` gives its owners and modes back. Run the
command as root on the machine that gets the files, so it may set any owner, and pass the
same two options, so the destination's rsync reads the stored attribute:

```bash
sudo rsync -av --numeric-ids -M--fake-super --dry-run -e 'ssh -i /root/.ssh/restore-key' \
  backup@192.168.1.20:/mnt/tank/backup/config/ /restore/config/
```

Drop `--dry-run` once the list looks right. The key must be one that may read: a key limited
with `rrsync -wo` cannot restore, and that is its point, so keep a second key or login for
restores, and do not leave it on the server. The container cannot restore either: it may not
change owners and its folders are mounted read-only, so a restore always runs on the host.

Restoring into a different place and comparing before overwriting is the safe order; the
backup user has no way to write to your server, so a restore is always something you do
deliberately from the server's side.

## A changed destination host key

With the default `tofu` policy the first connection pins the destination's host key in
`/config/ssh/known_hosts`, and a different key afterwards fails every connection: the Remote
card says "the remote host key changed or is unknown under the current policy". If the
destination was reinstalled or its keys regenerated, delete its line from that file and the
next connection pins the new key. If it was not, find out why the key changed before
trusting it.

## Health

`GET /healthz` answers 200 while the service does its job; Docker's `HEALTHCHECK` calls it
every 30 seconds. It answers 503, and the container turns unhealthy, in two cases: the
scheduler loop has died, or **the copies have stopped**.

The copies have stopped when a scheduled run did not end well in time. By default the time
follows the schedule: the container turns unhealthy two hours after a scheduled run was due,
unless a good run has ended since that moment. For a nightly schedule that is about 26 hours
after the last good run; for the weekly default, a week and two hours.
`schedule.unhealthy_after_hours` in `config.yaml` replaces that with a fixed number of hours
since the last good run ended, and `0` switches the check off. The time counts from the end
of a run, so a first copy that takes days and ends well is a good copy on the day it ends.

- **A good run** is a real run, not a dry run, that completed with no failed folder.
  Warnings do not count against it. A stopped or an aborted run is not a good one, and
  neither is one without any folder. A run started by hand counts like a scheduled one.
- **Not judged:** an instance without a schedule; one that has no folder to copy and never
  copied one; a container that has not reached its first scheduled run, counted from its start
  or from the last change of `schedule.cron`; and one that is copying right now, however
  long the run takes.
- **A pause counts as stopped copies,** of the schedule or of every folder. A pause that is
  forgotten is exactly a silent stop, and the reason then names it. The same holds for a
  `config.yaml` that was edited into an invalid state, or that has lost its folders: no
  scheduled run starts, and the reason says so.
- **The reason is in the answer:** `{"status": "degraded", "reasons": ["the copies have
  stopped: the last good run ended 2026-12-20 02:31"], ...}`. `/healthz` stays open
  whatever login is set.
- **Unhealthy is a mark.** Docker shows it and does nothing more; whatever restarts
  unhealthy containers on your host will restart this one. A restart forgets a pause, and it
  cancels no run, since the container is not judged while one is going.
- **Clearing the history changes nothing here.** The last good run is remembered until the
  container restarts, also when its record is cleared or older than `history.keep_days`.

A destination that does not answer right now is still not a health failure: a sleeping NAS
is normal. The Remote card shows it, with the ssh message, and the probe every five minutes
notices when it is back. **Check now** runs the probe immediately. No probe runs while the
tool's own run is going, since the run itself shows whether the destination answers; the
card then says "not during a run" and keeps what it knew.
