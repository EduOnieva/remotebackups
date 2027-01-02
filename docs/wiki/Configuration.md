# Configuration

A setting has one home, and nothing overrides anything.

- **The environment**, which is the compose file: whom the container talks to (the
  destination, a TrueNAS, the webhook, the sign-in provider), with which keys, and what
  locks the page.
- **`/config/config.yaml`**: what is copied, when and how, and how the page looks.

No setting can be given in both places. A key of the environment written into the file is
refused with a line that names its variable, such as `remote.host: moved to the environment
in 3.0: set REMOTE_HOST`. A variable whose setting lives in the file stops the start with a
line that names its key, such as `CRON_SCHEDULE is no longer read: set schedule.cron in
config.yaml`: it is refused rather than ignored, because ignoring it would quietly put the
schedule back to its default.

`config.yaml` is read at startup and again before every run and every minute by the
scheduler, so editing folders or the cron expression never needs a restart. A file that does
not parse or fails validation is reported once in the log with the path of the mistake, for
example `folders[1].source: source must be an absolute path (got 'data/photos')`. While the
file is broken the scheduler skips its runs and a manual run answers 400 with the same
message; the page stays up and shows the message in a red bar, and the log says when the
file is readable again. At startup a broken file stops the
container with exit code 2 so you notice.

Two commands help:

```bash
docker exec remotebackups remotebackups check-config          # validate and summarise
docker exec remotebackups remotebackups print-config --redact  # the file's part as YAML, then the environment's
```

## Environment variables

| Variable | Default | Detail |
|---|---|---|
| `REMOTE_HOST` | required | Destination host: IP, DNS or MagicDNS name. An IPv6 address with or without brackets |
| `REMOTE_USER` | required | SSH user on the destination |
| `REMOTE_PORT` | `22` | SSH port |
| `SSH_KEY` | `/run/secrets/ssh_key` | Path of the private key inside the container. A bare name is looked up under `/run/secrets` |
| `SSH_PASSWORD` | | Password authentication through `sshpass` instead of a key. Works; a key is the recommendation |
| `SSH_HOST_KEY_POLICY` | `tofu` | `tofu` pins the host key on first use and refuses changes; `strict` requires an already known key; `insecure` ignores host keys |
| `SSH_HOST_KEY` | | A pinned host key: the line `ssh-keyscan` prints, without the host name in front, such as `ssh-ed25519 AAAA...`. With it the policy is `strict` |
| `TRUENAS_API_KEY` | | The TrueNAS card and the pool details in `/api/pool_status` are on when this is set; there is no other switch |
| `TRUENAS_HOST` | `REMOTE_HOST` | TrueNAS address when the API is not on the SSH host; may carry a port, `nas:8443`. An IPv6 address needs brackets here |
| `TRUENAS_USERNAME` | | The API key's user. Set it on TrueNAS 25.04 and later: the card then logs in with `auth.login_ex`; without it, with the older method that TrueNAS removes in release 28 |
| `TRUENAS_VERIFY_TLS` | `false` | Verify the TrueNAS certificate; home NAS boxes usually have a self-signed one |
| `NOTIFY_URL` | | The webhook that gets a message when a backup needs attention; pass it as `FILE__NOTIFY_URL` when it carries a token. See [[Operations]] |
| `ALLOW_DELETE` | `true` | `false` locks the instance: it never deletes. The page has no `--delete` toggle, `run-once --delete` and a run with `"delete": true` are refused, and a folder with `mirror: true` is refused when the configuration is read |
| `WEB_TOKEN` | | When set, the page and the API want this token; 16 characters or more. Prefer `FILE__WEB_TOKEN`. See [[Networking]] |
| `WEB_READ_TOKEN` | | A token for a dashboard card: as a Bearer token it reads `GET /api/status` and `GET /api/pool_status` and nothing else. 16 characters or more, different from `WEB_TOKEN`, and only beside `WEB_TOKEN` or the sign-in. See [[Networking]] |
| `WEB_EDIT_CONFIG` | `false` | `true`: the page may change `config.yaml`, the general settings and the folder entries. It needs a login, `WEB_TOKEN` or the sign-in, or the next switch; the read-only token never edits. A save rewrites the file without its comments and keeps the file before it as `config.yaml.bak` |
| `WEB_EDIT_WITHOUT_LOGIN` | `false` | `true`, beside `WEB_EDIT_CONFIG=true`: the page may change `config.yaml` with no login at all. A second switch on purpose, as an explicit safety check: editing is never open by accident. Refused when a login is set. Whoever reaches the page then has as much as a shell in the container ([[Networking]]) |
| `OIDC_ISSUER` | | The sign-in provider's issuer address, exactly as its discovery document names it; for Authentik `https://<authentik>/application/o/<application slug>/`, with the slash at the end. Everything else is read from `<issuer>.well-known/openid-configuration`. See [[Networking]] |
| `OIDC_CLIENT_ID` | | The client id the provider gave this application |
| `OIDC_CLIENT_SECRET` | | Its client secret; pass it as `FILE__OIDC_CLIENT_SECRET` |
| `WEB_PUBLIC_URL` | | The page's own address as your browser knows it, such as `https://backups.example.net`. The way back from the provider is `<this>/login/callback`, and the session cookie is `Secure` when it starts with `https` |
| `OIDC_SESSION_HOURS` | `12` | How long a sign-in lasts, counted from the sign-in; then the provider is asked again |
| `OIDC_GROUP` | | Only members of this group may enter, read from the `groups` claim. Leave it unset when the provider itself limits who may use the application |
| `WEB_SESSION_SECRET` | | The key that signs the sign-in's cookie; 32 characters or more, as `FILE__WEB_SESSION_SECRET`. Unset, a new key is made at every start, so a restart signs everyone out |
| `WEB_HOST` | every address | The one address the UI listens on, such as a tailnet IP or `127.0.0.1`; for a shared network namespace, see [[Networking]] |
| `WEB_PORT` | `8080` | Only needed when another service in the same network namespace uses 8080, as with a Tailscale sidecar and Serve |
| `TZ` | `Etc/UTC` | The schedule and every timestamp in logs |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` for the application log on stderr |
| `CONFIG_DIR` | `/config` | Where `config.yaml`, `ssh/` and `runs/` live; only for unusual layouts |
| `RUNTIME_DIR` | `/run/remotebackups` | The generated ssh config, the key copy and the pause file; the compose files put it on a tmpfs |
| `SECRETS_DIR` | `/run/secrets` | Where the key is expected (`ssh_key`) and where a relative `SSH_KEY` is looked up |
| `FILE__<VAR>` | | Read `<VAR>` from the named file; wins over a plain `<VAR>`. The way to pass `TRUENAS_API_KEY`, `SSH_PASSWORD`, `OIDC_CLIENT_SECRET` and the tokens |

None of these has a key in `config.yaml`.

A variable that is there but empty, as `X=${X}` in a compose file gives it when `X` is not
set, counts as not set: the `REMOTE_` ones, `SSH_KEY`, `SSH_PASSWORD`, `TRUENAS_API_KEY`,
`TRUENAS_HOST`, `TRUENAS_USERNAME` and `NOTIFY_URL`. What locks or verifies something, such
as a token, `OIDC_GROUP`, `SSH_HOST_KEY` or `ALLOW_DELETE`, is refused when it is empty:
ignoring it would quietly take that away. A `FILE__<VAR>` whose file is empty is always
refused, since that is a secret somebody forgot to write.

### The destination

`REMOTE_HOST` and `REMOTE_USER` are required as soon as there is an enabled folder. With
`SSH_HOST_KEY_POLICY=tofu` the destination's host key is written to
`/config/ssh/known_hosts` on the first connection and any later change fails the connection
with a message that says what to do. `strict` refuses a host that is not already in that
file. `insecure` accepts anything and is for a throwaway test, not a backup. `SSH_HOST_KEY`
pins the key from the compose file itself and switches the policy to `strict`; the value is
the public key as `ssh-keyscan` prints it, without the host prefix.

### The lock on deleting

`ALLOW_DELETE=false` says that this instance never deletes anything at the destination,
whatever a folder or a run asks for:

- the page has no `--delete` toggle;
- `run-once --delete` and `POST /api/runs` with `"delete": true` are refused with a sentence;
- a folder with `mirror: true` is refused when the configuration is read, since it demands
  what the lock forbids;
- a folder that says `allow_delete: true` is not refused, only overruled.

It is the same word as the folder's `allow_delete`, one level up: the folder's switch can
only take away, and `false` on a folder still protects that folder on an instance that may
delete. The lock is a variable and not a key of the file on purpose: the page can change
the file ([[Networking]]), and a lock belongs where the page cannot reach.

## config.yaml

Every key is optional. The file written on first start lists them all with comments;
`remotebackups print-example-config` prints the current template after an upgrade. Unknown
keys are an error, so a typo cannot be silently ignored, and so is a key written twice in
one place: YAML would keep the second and drop the first without a word. Only an
empty list may stay above the real one, such as the `folders: []` of the file from the first
start. A
heading with nothing under it, such as a bare `notify:`, is as if it was not there. Two are
mistakes all the same: a bare `folders:`, since losing every folder may be an accident
(`folders: []` says that there is none), and `remote:`, which is gone from this file. None
of these keys has a variable.

```yaml
schedule:
  cron: "30 2 * * 1"          # empty or null disables scheduled runs
  rsync_timeout: 3600         # seconds of rsync inactivity before a scheduled run gives up on a folder
  unhealthy_after_hours: null # null follows the schedule; a number of hours; 0 never

rsync:
  options: ["-a", "-v", "-z", "--partial", "--stats"]
  ownership: "off"            # off adds --no-owner --no-group; preserve adds nothing;
                              # fake-super adds --numeric-ids -M--fake-super
  extra_options: []           # appended to every folder
  excludes: ["*.Trash*", "lost+found", "System Volume Information", ".DS_Store", "Thumbs.db", "desktop.ini", ".venv"]

folders:
  - source: /data/documents          # path inside the container, absolute
    destination: /mnt/backup/documents  # path on the destination, absolute
    name: documents                  # optional; defaults to the last part of source; unique
    excludes: ["*.tmp"]              # added to rsync.excludes for this folder
    extra_options: []                # added after rsync.extra_options for this folder
    ownership: null                  # null follows rsync.ownership; or off, preserve, fake-super
    allow_delete: true               # false: the --delete toggle never deletes here
    mirror: false                    # true: --delete on every run of this folder, scheduled too
    enabled: true                    # false keeps it listed but skipped

truenas:
  pool_aliases: {}            # rename pools in the card and the API, e.g. {tank: disk-0}
  cache_seconds: 30           # how long an answer from the NAS is reused

notify:
  name: remotebackups         # the instance's name in the messages
  unreachable_after: 3        # failed checks in a row, five minutes apart, before a message

ui:
  dark_theme: true
  locale: null                # a BCP 47 tag such as es-ES, en-GB, de; null: the browser's
  clock: 24h                  # 24h or 12h

history:
  keep_days: 40               # run records and logs older than this are deleted
  max_log_bytes: 52428800     # per-run log cap, 50 MiB; beyond it rsync lines are counted, not stored
```

### schedule

`cron` is a standard five-field expression evaluated in `TZ`, or an alias such as
`@daily`. One with seconds or a year is refused, and so is a date that never comes, such as
30 February. The scheduler re-reads it
every minute, so a change moves the next run within a minute. If the host sleeps past a due
time, the run fires once on wake instead of being lost or repeated; a run that was due while
the container was stopped is not made up, the next one on the schedule is simply the next.
A scheduled run that finds another run active is skipped with a warning, never queued.
With nothing to copy, because every folder is paused or none is enabled, no run is started
either.

Two nights a year the clock changes. When it goes back, one hour comes twice, and a run at
a fixed hour in it starts once, in the first of the two. When it goes forward, a run that
was due in the hour that is left out starts right after the gap.

`rsync_timeout` becomes `--timeout` on scheduled runs only: a NAS that went to sleep cannot
hold a run forever. Manual runs are left alone, since someone is watching them.

`unhealthy_after_hours` decides when the container turns unhealthy because the copies have
stopped. Left out, it follows the schedule: two hours after a scheduled run was due, unless
a good run has ended since then, which is about 26 hours for a nightly schedule. A number
is that many hours since the last good run ended, whatever the schedule. `0`
switches the check off. [[Operations]] says what counts as a good run and what is not
judged.

### rsync

`options` are the base flags for every rsync. `--delete`, `--dry-run` and `--timeout` are
decided per run and are refused here, in `extra_options` and in a folder's `extra_options`;
the check matches the start of the flag, so `--delete-after` and `--timeout=60` are refused
too, and so are rsync's other spellings, `--del` and `-n` (alone or in a bundle like `-avn`).
The same goes for these options handed to the destination's rsync through `-M`,
`--remote-option=` or `--rsync-path=`, as in `-M--delete`; other remote options such as
`-M--fake-super` are fine. `--remove-source-files` is refused everywhere: a backup never
deletes from its source.

Every entry in these lists must be one whole option starting with `-`. rsync reads a word
without a dash as one more source to copy into the folder's destination, so a stray `X`
or `data` would add files you did not mean to back up; such an entry is refused. A value
goes in the same entry as its option: `--exclude=cache/`, `--bwlimit=20m`, `-T/tmp`, not
`["--exclude", "cache/"]`.

`ownership` says what happens to owners and groups. `off`, the default, adds `--no-owner
--no-group`: a destination user that is not root cannot set owners anyway. `preserve` keeps
them for a root destination user. `fake-super` keeps them for any destination user, in an
extended attribute; see [[Destinations]]. A folder's own `ownership:` wins over this one.
When owners are kept for all folders, the Folders card says so once, above the table, and
only a folder that differs has a badge, *owners kept* or *owners not kept*.

`excludes` become `--exclude=` arguments; the defaults cover trash folders, OS metadata and
Python virtualenvs.

Flags go on the command line in this order: `options`, the ownership flags, the per-run
flags, the excludes (global, then the folder's), `rsync.extra_options`, then the folder's
`extra_options`, so a folder can override a global flag.

### folders

`source` is the path inside the container, which is the right-hand side of your bind mount.
`destination` is the path on the destination host. Both must be absolute and may not contain
`..`. Both get a trailing slash on the command line, so the folder's contents land in the
destination, not the folder itself.

Every folder needs a `destination` of its own: not the same as another folder's, and not
inside it. Beside each other is fine, `/mnt/backup/documents` and `/mnt/backup/photos`. With
`/mnt/backup` and `/mnt/backup/photos`, a run of the first folder that deletes, by `mirror:
true` or by the `--delete` toggle, would find `photos` missing in its own source and delete
that backup. So such a pair is refused at start and when the page saves, also when one of
the two is disabled, since its backup is still there. Another machine that writes to the same
destination is not in this file, so nothing here can see it: [[Destinations]] says how to
keep them apart.

A space or any other sign in a `destination` is safe: rsync hands the path to the
destination as one path. Three signs are the exception, `*`, `?` and `[`: the destination's
shell reads them as wildcards, as it does for any rsync. For a folder whose path has one,
`-s` in its `extra_options` makes them plain letters; a key limited with `rrsync` refuses
that option, so there the folder needs another name.

`name` defaults to the last part of `source` and must be unique, contain no `/` and have no
leading or trailing spaces; a folder whose `source` is `/` needs one. It is what the UI, the logs
and the API use, and what `run-once --folder` and the `folders` field of `POST /api/runs`
accept. `enabled: false` keeps the folder listed without its Run and Pause buttons. A pause from the UI is the
temporary version of that, forgotten at the next restart.

Useful per-folder options:

```yaml
  - source: /data/videos
    destination: /mnt/vault/backup/videos
    extra_options: ["--bwlimit=4000"]     # KiB/s; keep the uplink usable
    allow_delete: false                   # never prune the archive
  - source: /data/photos
    destination: /mnt/tank/backup/photos
    excludes: ["*.xmp", "@eaDir"]
```

`mirror: true` makes one folder's backup follow its source: that folder's rsync gets
`--delete` on every run, the scheduled ones, the Run buttons and `run-once` alike, with or
without the `--delete` toggle. Every other folder stays as it is. The Folders card marks the
folder with a *mirror* chip.

```yaml
  - name: machine-b
    source: /data/snapshots/machine-b
    destination: /mnt/tank/backup/machine-b
    mirror: true
```

- A source that is empty inside the container fails the folder before rsync starts, on
  every run that would really delete, so a lost bind mount never empties the backup.
- A dry run lists what would be deleted and deletes nothing, also for an empty source.
- A file that matches `rsync.excludes` or the folder's `excludes` is neither copied nor
  deleted at the destination: the mirror is exact for everything that is not excluded.
- `mirror: true` together with `allow_delete: false` is refused as a mistake in the file.
- The destination must allow deleting: a key limited with `rrsync -no-del` fails every run
  of the folder. See [[Destinations]].

### A source that holds snapshots

A folder written by a snapshot tool such as rsnapshot holds one directory per day, `daily.0`
being the newest, and a file that did not change is one file on disk with a name in every
day. There are two ways to back it up:

- **The newest snapshot only.** Point `source` at it and give the entry a `name:`, or it is
  called `daily.0`. The destination holds one day, the newest. When the destination keeps
  its own snapshots, such as a ZFS dataset on TrueNAS, the history is there instead.
- **Every day.** Point `source` at the folder that holds the days and add `-H` to its
  `extra_options`. rsync keeps the hard links, so the destination takes about as much room
  as the source; without `-H` every day arrives as a full copy. All the days must be inside
  that one entry, because rsync only sees links within one run, and it keeps a table of the
  linked files in memory, which counts with millions of files.

```yaml
  - name: machine-b                           # the newest snapshot only
    source: /data/snapshots/machine-b/daily.0
    destination: /mnt/tank/backup/machine-b
  - name: machine-c                           # every day, links kept
    source: /data/snapshots/machine-c
    destination: /mnt/tank/backup/machine-c-days
    extra_options: ["-H"]
```

Either way, scheduled runs do not delete unless the entry says `mirror: true`. Without it, a
day the snapshot tool has dropped, or a file gone from the newest snapshot, stays at the
destination until a run with the `--delete` toggle. With every day, that is one more old day
at the destination each night once the snapshot tool has reached its limit.

### truenas

The connection is in the environment: the card is on when `TRUENAS_API_KEY` is set, and
[[Destinations]] shows how to create the key. `TRUENAS_HOST` defaults to `REMOTE_HOST`; set
it when the web UI of the NAS is not on the SSH address, and add `:port` when it is not on
443. The file holds how the NAS is shown. `pool_aliases` renames pools in the card and in `/api/pool_status`, so a dashboard keeps a
stable key when a pool is rebuilt under another name. `cache_seconds` may be `0`, which asks
the NAS on every request.

### notify

With `NOTIFY_URL` set in the environment, the service posts a message when a backup
needs attention and again when it is fine; [[Operations]] lists the events and how
common receivers take them. The address must start with `http://` or `https://` and have
no space in it, and is a secret like the API key, since it often carries the receiver's
token: pass it as `FILE__NOTIFY_URL`. `name` is this instance's name at the start of
each message. `unreachable_after` is how many failed checks of the login in a row make a
message; the check runs every five minutes.

### ui and history

`locale` decides the date format in the page; `null` uses the browser's. Runs older than
`keep_days` are deleted, records and logs together, at startup and after every run; each
run uses the value the file has then, so a change needs no restart. A single run's log is
capped at
`max_log_bytes`; past the cap rsync lines are counted but not stored, the engine's own lines
still are, and the run's detail says how many lines were dropped.

## Changing config.yaml from the page

Off unless `WEB_EDIT_CONFIG=true` is set, and only behind a login: without `WEB_TOKEN` or
the sign-in the container refuses to start with it. `WEB_EDIT_WITHOUT_LOGIN=true` lifts that,
for a page that only you can reach. It is a switch of its own as an explicit safety check, so
that editing is never open by accident; read [[Networking]] first. With a login, a person who is signed in, through
the provider or with the token, can change the file from the page. The read-only token
never can.

- **What can be changed:** every key of `config.yaml`. The Settings card has the general
  ones; the Folders card has **Add folder**, and **Edit** and **Remove** on every row.
- **What cannot:** anything that lives in the environment. The destination, the TrueNAS
  connection, the webhook's address and `ALLOW_DELETE` are shown in the card, secrets as
  stars, and have no field. A save that carries one of their keys is refused.
- **The check is the one of the start.** The new file's text goes through the very function
  that reads `config.yaml` when the container starts, and a text that would be refused is
  not written. The page shows the same lines, such as
  `folders[1].source: source must be an absolute path (got 'data/photos')`.
- **The file stays the one source.** The page reads and writes that file and keeps nothing
  else, so it can still be edited by hand, over SSH for one. A save names the file it was
  loaded from: if the file changed meanwhile, nothing is written and the page says so. And
  the page changes only the fields that were touched; every other key goes back as it was
  read.
- **The write is in one piece:** a temporary file inside `/config`, then a rename. The file
  as it was before the save is kept beside it as `config.yaml.bak`, one generation. A save
  that changes nothing writes nothing, so a second click does not replace that copy.
- **A save rewrites the file.** Comments a person wrote into it are lost, and so is the
  commented template of the first start; `remotebackups print-example-config` still prints
  that template. The page writes only the keys that differ from their defaults, under a
  line that says when it wrote the file.
- **A run that is going is not touched:** it keeps the settings it started with, and a save
  counts from the next run. A changed `schedule.cron` moves the next scheduled run within a
  minute.
- **Removing a folder entry** removes the entry and nothing else. The copy on the
  destination stays as it is; the page says so before it removes anything.
- **While `config.yaml` is invalid** the form is greyed and shows the problem, and nothing
  can be saved: mend the file by hand, then close the Settings card and open it again.
- **The file belongs to root after a save,** like the folder it is in ([[Installation]]).
  Editing it by hand then needs `sudo`.
- **The log names every save:** `Settings saved: user=alex via=provider
  changed=schedule.cron, folders[documents].mirror`. Names of what changed, never a value.

Whoever may edit decides which paths are copied, which folders mirror and which options
rsync gets, so this login is worth much more than the one that only starts runs: about as
much as a shell in the container. [[Networking]] says what that means.

### Limits

Values outside these ranges are refused like any other mistake:

| Setting | Accepted |
|---|---|
| `REMOTE_PORT` | 1 to 65535 |
| `schedule.cron` | five fields, or an alias such as `@daily`; a date that comes |
| `folders[].destination` | absolute; not another folder's, and not inside it |
| `schedule.rsync_timeout` | 0 or more; 0 disables |
| `schedule.unhealthy_after_hours` | 0 or more, or left out; 0 disables |
| `truenas.cache_seconds` | 0 or more |
| `notify.unreachable_after` | 1 or more |
| `history.keep_days` | 1 or more |
| `history.max_log_bytes` | 1048576 (1 MiB) or more |
| `ui.clock` | `24h` or `12h` |
| `SSH_HOST_KEY_POLICY` | `tofu`, `strict` or `insecure` |
