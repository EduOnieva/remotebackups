# Configuration

Three layers, each overriding the one before: built-in defaults, then `/config/config.yaml`,
then environment variables. The recommended split is connection and secrets in the
environment, folders and rsync options in the file.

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
docker exec remotebackups remotebackups print-config --redact  # the effective result as YAML
```

## Environment variables

| Variable | Default | Detail |
|---|---|---|
| `REMOTE_HOST` | required | Destination host: IP, DNS or MagicDNS name |
| `REMOTE_USER` | required | SSH user on the destination |
| `REMOTE_PORT` | `22` | SSH port |
| `SSH_KEY` | `/run/secrets/ssh_key` | Path of the private key inside the container. A bare name is looked up under `/run/secrets` |
| `SSH_PASSWORD` | | Password authentication through `sshpass` instead of a key. Works; a key is the recommendation |
| `SSH_HOST_KEY_POLICY` | `tofu` | `tofu` pins the host key on first use and refuses changes; `strict` requires an already known key; `insecure` ignores host keys |
| `CRON_SCHEDULE` | `30 2 * * 1` | Five-field cron expression in `TZ`. Empty disables scheduled runs |
| `SCHEDULED_RSYNC_TIMEOUT` | `3600` | Seconds of rsync inactivity before a *scheduled* run gives up on a folder (`--timeout`). `0` disables. Manual runs never time out |
| `RSYNC_EXTRA_OPTIONS` | | Extra rsync flags for every folder, split like a shell line: `--bwlimit=20m --chmod=D755,F644`. Added after `rsync.extra_options` from the file rather than replacing them, the one variable that adds instead of overriding |
| `TRUENAS_API_KEY` | | Enables the TrueNAS card and the pool details in `/api/pool_status` |
| `TRUENAS_HOST` | `REMOTE_HOST` | TrueNAS address when the API is not on the SSH host; may carry a port, `nas:8443` |
| `TRUENAS_USERNAME` | | The API key's user. Set it on TrueNAS 25.04 and later: the card then logs in with `auth.login_ex`; without it, with the older method that TrueNAS removes in release 28 |
| `TRUENAS_POOL_ALIASES` | | Rename pools in the UI and the API: `tank:disk-0,vault:disk-1` |
| `TRUENAS_VERIFY_TLS` | `false` | Verify the TrueNAS certificate; home NAS boxes usually have a self-signed one |
| `TRUENAS_ENABLED` | `auto` | `auto` means on when an API key is set; `true` without a key is an error |
| `HISTORY_KEEP_DAYS` | `40` | Run records and logs older than this are deleted at startup and after every run |
| `UI_DARK_THEME` | `true` | Dark or light theme |
| `UI_LOCALE` | browser's | Date format in the UI as a BCP 47 tag, `es-ES`, `en-GB`, `de` |
| `UI_CLOCK` | `24h` | `24h` or `12h` |
| `NOTIFY_URL` | | The webhook that gets a message when a backup needs attention; pass it as `FILE__NOTIFY_URL` when it carries a token. See [[Operations]] |
| `NOTIFY_NAME` | `remotebackups` | This instance's name at the start of each message |
| `WEB_TOKEN` | | When set, the page and the API want this token; 16 characters or more. Prefer `FILE__WEB_TOKEN`. See [[Networking]] |
| `WEB_READ_TOKEN` | | A token for a dashboard card: as a Bearer token it reads `GET /api/status` and `GET /api/pool_status` and nothing else. 16 characters or more, different from `WEB_TOKEN`, and only beside `WEB_TOKEN` or the sign-in. See [[Networking]] |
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

Every variable except `WEB_TOKEN`, `WEB_READ_TOKEN`, the `OIDC_` ones, `WEB_PUBLIC_URL`,
`WEB_SESSION_SECRET`, `WEB_HOST`, `WEB_PORT`, `TZ`, `LOG_LEVEL`, `CONFIG_DIR`, `RUNTIME_DIR` and
`SECRETS_DIR` has a matching key in `config.yaml`; the table below says which.

## config.yaml

Every key is optional. The file written on first start lists them all with comments;
`remotebackups print-example-config` prints the current template after an upgrade. Unknown
keys are an error, so a typo cannot be silently ignored.

```yaml
remote:
  host: 192.168.1.20          # REMOTE_HOST
  user: backup                # REMOTE_USER
  port: 22                    # REMOTE_PORT
  ssh_key: null               # SSH_KEY
  password: null              # SSH_PASSWORD; prefer FILE__SSH_PASSWORD in the environment
  host_key_policy: tofu       # SSH_HOST_KEY_POLICY
  host_key: null              # a pinned "ssh-ed25519 AAAA..." line; implies strict

schedule:
  cron: "30 2 * * 1"          # CRON_SCHEDULE; empty or null disables scheduled runs
  rsync_timeout: 3600         # SCHEDULED_RSYNC_TIMEOUT

rsync:
  options: ["-a", "-v", "-z", "--partial", "--stats"]
  ownership: "off"            # off adds --no-owner --no-group; preserve adds nothing;
                              # fake-super adds --numeric-ids -M--fake-super
  extra_options: []           # appended to every folder; RSYNC_EXTRA_OPTIONS adds after these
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
  enabled: auto               # TRUENAS_ENABLED
  host: null                  # TRUENAS_HOST
  api_key: null               # TRUENAS_API_KEY; prefer FILE__TRUENAS_API_KEY in the environment
  username: null              # TRUENAS_USERNAME: the API key's user, for the current login
  verify_tls: false           # TRUENAS_VERIFY_TLS
  pool_aliases: {}            # TRUENAS_POOL_ALIASES
  cache_seconds: 30           # how long an answer from the NAS is reused

notify:
  url: null                   # NOTIFY_URL; prefer FILE__NOTIFY_URL in the environment
  name: remotebackups         # NOTIFY_NAME: the instance's name in the messages
  unreachable_after: 3        # failed checks in a row, five minutes apart, before a message

ui:
  dark_theme: true            # UI_DARK_THEME
  locale: null                # UI_LOCALE
  clock: 24h                  # UI_CLOCK

history:
  keep_days: 40               # HISTORY_KEEP_DAYS
  max_log_bytes: 52428800     # per-run log cap, 50 MiB; beyond it rsync lines are counted, not stored
```

### remote

`host` and `user` are required as soon as there is an enabled folder. With
`host_key_policy: tofu` the destination's host key is written to `/config/ssh/known_hosts`
on the first connection and any later change fails the connection with a message that says
what to do. `strict` refuses a host that is not already in that file. `insecure` accepts
anything and is for a throwaway test, not a backup. A `host_key` line pins the key from the
configuration itself and switches the policy to `strict`; the line is the public key as
`ssh-keyscan` prints it, without the host prefix.

### schedule

`cron` is a standard five-field expression evaluated in `TZ`. The scheduler re-reads it
every minute, so a change moves the next run within a minute. If the host sleeps past a due
time, the run fires once on wake instead of being lost or repeated; a run that was due while
the container was stopped is not made up, the next one on the schedule is simply the next.
A scheduled run that finds another run active is skipped with a warning, never queued.

`rsync_timeout` becomes `--timeout` on scheduled runs only: a NAS that went to sleep cannot
hold a run forever. Manual runs are left alone, since someone is watching them.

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
`["--exclude", "cache/"]`. The same holds for `RSYNC_EXTRA_OPTIONS`, which is split like a
shell line: `--bwlimit=20m '--exclude=a b'`.

`ownership` says what happens to owners and groups. `off`, the default, adds `--no-owner
--no-group`: a destination user that is not root cannot set owners anyway. `preserve` keeps
them for a root destination user. `fake-super` keeps them for any destination user, in an
extended attribute; see [[Destinations]]. A folder's own `ownership:` wins over this one.
The older `preserve_ownership: true` still works and means `preserve`; `false` means `off`.
`excludes` become `--exclude=` arguments; the
defaults cover trash folders, OS metadata and Python virtualenvs.

Flags go on the command line in this order: `options`, the ownership flags, the per-run
flags, the excludes (global, then the folder's), `rsync.extra_options` (the file's, then
`RSYNC_EXTRA_OPTIONS`), then the folder's
`extra_options`, so a folder can override a global flag.

### folders

`source` is the path inside the container, which is the right-hand side of your bind mount.
`destination` is the path on the destination host. Both must be absolute and may not contain
`..`. Both get a trailing slash on the command line, so the folder's contents land in the
destination, not the folder itself.

`name` defaults to the last part of `source` and must be unique, contain no `/` and have no
leading or trailing spaces; a folder whose `source` is `/` needs one. It is what the UI, the logs
and the API use, and what `run-once --folder` and the `folders` field of `POST /api/runs`
accept. `enabled: false` keeps the folder listed with no buttons. A pause from the UI is the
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
  every run, so a lost bind mount never empties the backup.
- A dry run lists what would be deleted and deletes nothing.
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

See [[Destinations]] for creating the API key. `host` defaults to `remote.host`; set it when
the web UI of the NAS is not on the SSH address, and add `:port` when it is not on 443.
`pool_aliases` renames pools in the card and in `/api/pool_status`, so a dashboard keeps a
stable key when a pool is rebuilt under another name. `cache_seconds` may be `0`, which asks
the NAS on every request.

### notify

With `url` set, the service posts a message when a backup needs attention and again when it
is fine; [[Operations]] lists the events and how common receivers take them. `url` must
start with `http://` or `https://`, and is a secret like the API key: it often carries the
receiver's token. `unreachable_after` is how many failed checks of the login in a row make a
message; the check runs every five minutes.

### ui and history

`locale` decides the date format in the page; `null` uses the browser's. Runs older than
`keep_days` are deleted, records and logs together, at startup and after every run; each
run uses the value the file has then, so a change needs no restart. A single run's log is
capped at
`max_log_bytes`; past the cap rsync lines are counted but not stored, the engine's own lines
still are, and the run's detail says how many lines were dropped.

### Limits

Values outside these ranges are refused like any other mistake:

| Key | Accepted |
|---|---|
| `remote.port` | 1 to 65535 |
| `schedule.rsync_timeout` | 0 or more; 0 disables |
| `truenas.cache_seconds` | 0 or more |
| `history.keep_days` | 1 or more |
| `history.max_log_bytes` | 1048576 (1 MiB) or more |
| `ui.clock` | `24h` or `12h` |
| `remote.host_key_policy` | `tofu`, `strict` or `insecure` |
