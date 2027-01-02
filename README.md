# remotebackups

Scheduled rsync backups of your home-server folders to another host, with a web UI.
Source, releases and changelog: https://github.com/EduOnieva/remotebackups.
The [wiki](https://github.com/EduOnieva/remotebackups/wiki) has the longer guides: destinations,
reverse proxies, troubleshooting, the API and restoring.

One container. Mount the folders, point it at a host you can SSH into, and it keeps a copy
there: on a schedule, or when you press **Run**. The destination can be anything with `sshd`
and `rsync`: a NAS (TrueNAS gets extra status), a second server at a friend's place reached
through Tailscale, or a machine on your LAN.

- **Scheduled and manual runs.** A cron expression for the schedule, a Run button for now,
  and two toggles beside it: `--delete` when you want the backup to drop files you deleted
  locally, `--dry-run` to report what a run would do without doing it, both together to
  preview a deletion. The schedule, or a single folder, can be paused from the UI until the
  container restarts.
- **Stop.** A running backup can be stopped from the UI; rsync keeps partial files and the
  next run continues where it stopped.
- **Live log and history.** Every run has its own log, streamed live while it runs and kept
  for 40 days with what happened to each folder: files, bytes, exit codes explained.
- **Honest status.** `/healthz` for Docker, which turns unhealthy when the scheduled copies
  stop, `/api/status` for your dashboards, and the SSH
  login is probed every five minutes so you see a sleeping NAS before a run fails.
- **A message when it matters.** Optional: a webhook (ntfy, Gotify, Apprise API, Home
  Assistant) gets a message when a run fails or the destination stays unreachable, and again
  when things are fine.
- **Sign in with your own provider.** Optional: with an OpenID Connect provider such as
  Authentik set, the page sends you there to sign in and shows who is in. A read-only token
  lets a dashboard card read the status and nothing else.
- **Settings from the browser.** Optional, and behind a login unless you say otherwise: the page changes
  `config.yaml`, the schedule, the rsync options and the folder entries, with the same check
  as at start. The file stays the one source, so it can still be edited by hand.
- **Safe defaults.** Key authentication, host keys pinned on first use, rsync and ssh never
  see the application's secrets, and `--delete` is never part of a scheduled run unless a
  folder asks for it with `mirror: true`. The compose
  files run the container read-only with every capability dropped but the one root needs to
  read your folders.
- **TrueNAS SCALE aware.** Optional card with each pool's usage, health and last scrub plus the
  current alerts, from the TrueNAS API; `/api/pool_status` keeps the v1 shape for dashboards.

![The dashboard](https://raw.githubusercontent.com/EduOnieva/remotebackups/main/docs/screenshots/overview.png)

*The dashboard after a week of runs: Status, Remote and TrueNAS cards, the last run's log, the run history and the folders with their Run and Pause buttons.*

## Quick start

1. Create a folder for the container's state, as root: the folder belongs to root, because
   the container keeps no capability to write another user's files. Your SSH private key
   stays where it is: the compose file below mounts that one file read-only at
   `/run/secrets/ssh_key`, the place the container looks by default.

   ```bash
   mkdir -p remotebackups && cd remotebackups
   sudo mkdir -p config
   ```

   A `config` folder that already exists and belongs to you: `sudo chown root: config`, and
   `sudo chown -R root: config/runs config/ssh` when those two are there.

   The matching public key goes into the destination user's `authorized_keys` (on TrueNAS:
   the user's *Public SSH Key* field). The key must have no passphrase, since nobody is there
   to type it. A key used only for these backups is the safer choice:
   `ssh-keygen -t ed25519 -N "" -f ~/.ssh/remotebackups`, then mount that file instead.
   Compose's own `secrets:` feature also lands files in `/run/secrets`, so
   `secrets: {ssh_key: {file: /home/you/.ssh/id_ed25519}}` works without any other setting.

   Write the host path of the key in full. Compose expands `~` to the home of whoever runs the
   deploy, which is root under `sudo` or Portainer, and Docker turns a bind mount whose source
   does not exist into an empty directory. The UI then reports
   `No SSH key at /run/secrets/ssh_key`; `docker exec remotebackups ls -la /run/secrets` shows
   the directory.

2. Save a compose file next to it. For a destination you can reach directly:

   ```yaml
   services:
     remotebackups:
       image: eduonieva/remotebackups:latest
       container_name: remotebackups
       restart: unless-stopped
       stop_grace_period: 30s
       security_opt:
         - no-new-privileges:true
       cap_drop: [ALL]
       cap_add: [DAC_READ_SEARCH]
       read_only: true
       tmpfs:
         - /run/remotebackups
       ports:
         - "8080:8080"
       volumes:
         - ./config:/config
         - /home/you/.ssh/id_ed25519:/run/secrets/ssh_key:ro
         - /srv/documents:/data/documents:ro
         - /srv/photos:/data/photos:ro
       environment:
         - REMOTE_HOST=192.168.1.20
         - REMOTE_USER=backup
         - TZ=Europe/Madrid
   ```

   For a destination reached through Tailscale, use
   [`docker-compose.tailscale.yaml`](https://github.com/EduOnieva/remotebackups/blob/main/docker-compose.tailscale.yaml): the app runs behind the
   official Tailscale sidecar, and the UI is then reachable only from your tailnet.

3. `docker compose up -d`. The first start writes a commented `config/config.yaml`. Put the
   folders to back up in place of its line `folders: []`. They are picked up before the next
   run, no restart needed:

   ```yaml
   folders:
     - source: /data/documents
       destination: /mnt/backup/documents
     - source: /data/photos
       destination: /mnt/backup/photos
   ```

4. Open `http://<host>:8080`, press **Run**, watch the log.

## The web UI

The page shows the current state with progress during a run, the last and next run, whether
the destination is reachable (with a **Check now** button), the TrueNAS card when enabled, the
log of the selected run with a folded table of what happened to each of its folders, and the history
of runs, ten a page, and the configured folders in two cards that fold. The log follows new lines while you
are at the bottom and offers a "jump to bottom" pill when you scroll up; the file name in its
title downloads the whole file. A run you selected stays on screen when a scheduled run
starts; click the new run to follow it. Buttons: **Run**, with the `--delete` and
`--dry-run` toggles beside it that apply to the next run, **Stop**, **Clear history**, and
**Send test message** in the Remote card once a webhook is set. While `config.yaml` is
invalid, a red bar at the top says what is wrong. The layout works on a phone.

The Status card has a **Pause schedule** button. While the schedule is paused, due runs are
skipped, never deferred, so resuming starts nothing by itself; manual runs still work. Like a
folder pause, it lasts until the container restarts, and the card says which run will be
skipped.

Each row of the Folders card has two buttons. **Run** backs up that folder alone, as a
manual run with the toggles as they are set; the Runs table names the folder. **Pause** makes runs skip the folder
until the container restarts, which forgets every pause, and the card says so while any
folder is paused; the button then reads **Resume**. The permanent switch stays in
`config.yaml` (`enabled: false`); a folder disabled there has no Run or Pause button, since
a pause is not what turned it off. Pausing is refused while a run is active, since it could only apply
to the next one.

With `WEB_EDIT_CONFIG=true` and a login set (or `WEB_EDIT_WITHOUT_LOGIN=true`), the page also changes `config.yaml`. A
**Settings** card holds the schedule, the rsync options, the pool names, the instance's name,
the look of the page and the history; the Folders card gets **Add folder**, and **Edit** and
**Remove** on every row. A save is checked exactly like the file at start, and a file that
would be refused is not written; the file before a save is kept as `config.yaml.bak`. A save
rewrites the file, so comments written into it by hand are lost. What lives in the
environment, the destination among it, is shown and cannot be changed from the page. Whoever
may edit can do with the container what its rsync can: treat that login like a shell on it
(the wiki's Networking page says why).

![The settings in the browser](https://raw.githubusercontent.com/EduOnieva/remotebackups/main/docs/screenshots/settings.png)

*With `WEB_EDIT_CONFIG=true`: the Folders card with Add folder, Edit and Remove, and the Settings card with the environment's side below the form.*

A `custom.css` or `custom.js` file in the config folder is loaded after the page's own
stylesheet and script, on every page load, so the look can be adjusted without rebuilding the
image: override the colour variables (`--bg`, `--card`, `--accent`, `--ok`, `--warn`,
`--danger`, `--log-bg`...), hide a card, or add a script. Edit the file and reload; no restart.

![A run in progress](https://raw.githubusercontent.com/EduOnieva/remotebackups/main/docs/screenshots/running.png)

*A run in progress: the Status card shows the folder being copied and the elapsed time, the log streams live. The schedule is paused here, so the card says which run will be skipped.*

<img src="https://raw.githubusercontent.com/EduOnieva/remotebackups/main/docs/screenshots/phone.png" width="360" alt="The page on a phone">

*On a phone: the same page, one column, with the paths folded away so the Run and Pause buttons stay in reach.*

## Configuration

A setting has one home. The environment, which is the compose file, says whom the container
talks to, with which keys, and what locks the page. `/config/config.yaml` says what is copied,
when and how, and how the page looks. Nothing can be set in both places, so nothing overrides
anything: a key of one home written in the other is refused with a line that says where it
belongs. `remotebackups print-config --redact` shows both. Every setting is described in the
wiki's [Configuration](https://github.com/EduOnieva/remotebackups/wiki/Configuration) page.

A value in `environment:` is readable by anyone who can run `docker inspect`. For the TrueNAS
key, an SSH password, a webhook URL with a token and `WEB_TOKEN`, put the value in a file and
name the file instead:
`FILE__TRUENAS_API_KEY=/run/secrets/truenas_key`, with the file mounted read-only or declared
under Compose's `secrets:`.

### Environment variables

| Variable | Default | Detail |
|---|---|---|
| `REMOTE_HOST` | required | Destination host: IP, DNS or MagicDNS name |
| `REMOTE_USER` | required | SSH user on the destination |
| `REMOTE_PORT` | `22` | SSH port |
| `SSH_KEY` | `/run/secrets/ssh_key` | Path of the private key inside the container; a bare name is looked up under `/run/secrets` |
| `SSH_PASSWORD` | | Password authentication instead of a key. Works, but a key is the recommendation |
| `SSH_HOST_KEY_POLICY` | `tofu` | `tofu` \| `strict` \| `insecure`: pin the host key on first use and refuse changes, require an already known key, or ignore host keys |
| `SSH_HOST_KEY` | | A pinned host key line, `ssh-ed25519 AAAA...` as `ssh-keyscan` prints it without the host; with it the policy is `strict` |
| `TRUENAS_API_KEY` | | The TrueNAS status card and the pool details of `/api/pool_status` are on when this is set |
| `TRUENAS_HOST` | `REMOTE_HOST` | TrueNAS address when it differs from the SSH host |
| `TRUENAS_USERNAME` | | The API key's user; on TrueNAS 25.04 and later it selects the current login method |
| `TRUENAS_VERIFY_TLS` | `false` | `true` \| `false`: verify the TrueNAS certificate (home NAS boxes usually use a self-signed one) |
| `NOTIFY_URL` | | A webhook that gets a message when a backup fails, when the destination stays unreachable, and when either is fine again; ntfy, Gotify, Apprise API, Home Assistant (wiki: Operations) |
| `ALLOW_DELETE` | `true` | `false` locks the instance: it never deletes. The page has no `--delete` toggle, `run-once --delete` and a run with `"delete": true` are refused, and a folder with `mirror: true` is refused when the configuration is read |
| `WEB_TOKEN` | | A second lock: when set, the page and every `/api` call want this token (16 characters or more); `/healthz` stays open. Prefer `FILE__WEB_TOKEN` |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `WEB_PUBLIC_URL` | | Sign in with an OpenID Connect provider such as Authentik: all four together. The issuer's address, the client's id and secret (prefer `FILE__OIDC_CLIENT_SECRET`), and the page's own address, such as `https://backups.example.net` (wiki: Networking) |
| `OIDC_SESSION_HOURS` | `12` | How long a sign-in lasts |
| `OIDC_GROUP` | | Only members of this group of the provider may enter |
| `WEB_SESSION_SECRET` | | The key that signs the sign-in's cookie, 32 characters or more. Unset, a restart signs everyone out |
| `WEB_READ_TOKEN` | | A second token for a dashboard card: it reads `/api/status` and `/api/pool_status` and nothing else |
| `WEB_EDIT_CONFIG` | `false` | `true`: the page may change `config.yaml`, the general settings and the folder entries. It needs a login, `WEB_TOKEN` or the sign-in, or the next switch; the read-only token never edits. A save rewrites the file without its comments and keeps the file before it as `config.yaml.bak` |
| `WEB_EDIT_WITHOUT_LOGIN` | `false` | `true`, beside `WEB_EDIT_CONFIG=true`: the page may change `config.yaml` with no login at all. A second switch on purpose, as an explicit safety check: editing is never open by accident. Refused when a login is set. Whoever reaches the page then has as much as a shell in the container (the wiki's Networking page) |
| `WEB_HOST` | every address | Only needed in a shared network namespace (the Tailscale sidecar, `network_mode: host`): the one address the UI listens on |
| `WEB_PORT` | `8080` | Only needed when another service in the same network namespace uses 8080 |
| `TZ` | `Etc/UTC` | Schedule and log timestamps |
| `LOG_LEVEL` | `INFO` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR`: how much the application logs to stderr |
| `CONFIG_DIR`, `RUNTIME_DIR`, `SECRETS_DIR` | `/config`, `/run/remotebackups`, `/run/secrets` | Where the state, the runtime files and the key live; only for unusual layouts |
| `FILE__<VAR>` | | Read `<VAR>` from a file instead of the environment; the recommended way to pass `TRUENAS_API_KEY`, `SSH_PASSWORD`, `NOTIFY_URL`, `WEB_TOKEN`, `WEB_READ_TOKEN` and `OIDC_CLIENT_SECRET` |

### config.yaml

Every key is optional; the file written on first start lists them all with comments.

```yaml
schedule:
  cron: "30 2 * * 1"               # empty or null: no scheduled runs
  unhealthy_after_hours: null      # when the container turns unhealthy; null follows the schedule
  rsync_timeout: 3600              # seconds without data before a scheduled run gives up on a folder; 0: never
rsync:
  options: ["-a", "-v", "-z", "--partial", "--stats"]
  ownership: "off"            # off | preserve (root destination user) | fake-super; see below
  extra_options: []                # added for every folder, e.g. ["--bwlimit=20m"]
  excludes: ["*.Trash*", "lost+found", "System Volume Information", ".DS_Store", "Thumbs.db", "desktop.ini", ".venv"]
folders:
  - source: /data/documents          # path inside the container
    destination: /mnt/backup/documents  # its own place, not inside another folder's
    name: documents                  # optional; defaults to the last part of source
    excludes: ["*.tmp"]              # added to rsync.excludes
    extra_options: []
    ownership: null                  # null follows rsync.ownership
    allow_delete: true               # false: the --delete toggle skips this folder
    mirror: false                    # true: --delete on every run of this folder
    enabled: true
truenas:
  pool_aliases: {tank: disk-0}     # rename pools in the card and in /api/pool_status
  cache_seconds: 30
notify:
  name: server-a                   # this instance's name in the messages; the address is NOTIFY_URL
  unreachable_after: 3             # failed login checks in a row before a message
ui:
  dark_theme: true
  locale: es-ES                    # dates in the UI; default: the browser's locale
  clock: 24h                       # 24h | 12h
history:
  keep_days: 40                    # run records and logs older than this are deleted
  max_log_bytes: 52428800
```

The destination, the TrueNAS connection and the webhook's address are not keys of this file:
they are the variables above.

Mistakes are reported with their path, for example
`folders[1].source: source must be an absolute path (got 'data/photos')`. At startup the
container exits so you notice; an edit that breaks the file while it runs is shown in the
page and the log, and scheduled runs are skipped until it is fixed. `remotebackups check-config` validates
without starting anything.

### How a run works

For each enabled folder, in order, one `rsync` is started over SSH:

```
rsync -a -v -z --partial --stats --no-owner --no-group [--delete] [--dry-run] [--timeout=N] --exclude=... \
  -e "ssh -F /run/remotebackups/ssh/config" /data/documents/ backup@host:/mnt/backup/documents/
```

- `--delete` is added only to a manual run with the `--delete` toggle on, and only for
  folders with `allow_delete: true`. Scheduled runs never delete, with one exception: a
  folder with `mirror: true` gets `--delete` on every run, the scheduled ones too. With
  `ALLOW_DELETE=false` in the environment the whole instance is locked: no run ever deletes.
- `--timeout` is added only to scheduled runs, so a NAS that fell asleep cannot hold a
  scheduled run forever, while a manual run you are watching is left alone.
- `--dry-run` is added by the `--dry-run` toggle (or `dry_run` in the API body); with
  `--delete` on as well it previews a deletion. rsync reports what it would transfer and
  touches nothing. The run is recorded like any other, marked as a dry run, and its log
  ends with a count per folder and a total: files that would be sent, and deleted.
- Editing `schedule.cron` in `config.yaml` moves the next scheduled run within a minute.
  **Pause schedule** in the UI skips due runs until the container restarts.
- **Stop** sends SIGTERM to the running rsync and skips the remaining folders. `--partial`
  keeps what was transferred; the next run resumes.
- Only one run at a time. A second start is refused, and a scheduled run that finds another
  run active is skipped with a warning.
- The destination user is usually not root and cannot set owners, so `rsync.ownership`
  defaults to `off` and every run passes `--no-owner --no-group`. `preserve` keeps owners for a
  root user; `fake-super` keeps them for any user, in an extended attribute on each file
  (the wiki's Destinations page has the recipe).

## API

Everything the page shows comes from a JSON API, documented live at `/docs` and in the wiki's
[API](https://github.com/EduOnieva/remotebackups/wiki/API) page with examples for dashboards.
The endpoints most people use:

| Endpoint | What it does |
|---|---|
| `GET /healthz` | 200 while the service does its job; 503 when the scheduler loop has died or the copies have stopped (Docker's HEALTHCHECK) |
| `GET /api/status` | State, current and last run, next scheduled run, remote reachability |
| `POST /api/runs` | Start a run; body `{"delete": false, "dry_run": false, "folders": ["documents"]}` is optional |
| `POST /api/runs/current/cancel` | Stop the active run |
| `GET /api/pool_status` | `{"sync_errors": N, "alerts": M, "<pool>": "X TB"}` for dashboards, the v1 shape |

The UI keeps no accounts of its own. Keep it where only you can reach it: on your tailnet
(the Tailscale compose file does exactly that), on your LAN, or behind your reverse proxy.
Three optional locks go on top. `WEB_TOKEN`: the page asks for it once per browser session,
and scripts send it as `Authorization: Bearer <token>`. A sign-in with an OpenID Connect
provider such as Authentik (`OIDC_ISSUER` and its three companions): the page sends you to
the provider and back. `WEB_READ_TOKEN`, beside one of those two: a Bearer token for a
dashboard card that reads `/api/status` and `/api/pool_status` and nothing else. The wiki's
[Networking](https://github.com/EduOnieva/remotebackups/wiki/Networking) page has the
Authentik example.
`POST`, `PUT` and `DELETE` calls must carry `Content-Type: application/json` and come from the
page's own origin, so a page on another site cannot start or stop a run through your browser;
from a script, add the header: `curl -X POST -H 'Content-Type: application/json' host:8080/api/runs`.

## Networking

- **Tailscale sidecar** ([`docker-compose.tailscale.yaml`](https://github.com/EduOnieva/remotebackups/blob/main/docker-compose.tailscale.yaml)):
  the official `tailscale/tailscale` container joins your tailnet, and remotebackups shares
  its network namespace. Set `REMOTE_HOST` to the destination's tailnet IP or MagicDNS name.
  The UI is at `http://<node-name>:8080` from any device on the tailnet and is not published
  on the LAN. Tailscale Serve can put HTTPS in front of it if you want.
- **Host already on the tailnet or a VPN**: use the plain compose file; the container reaches
  whatever the host can reach.
- **LAN**: the plain compose file with the destination's LAN address.
- **Behind a reverse proxy**: Caddy, Traefik and nginx snippets, and the one header a proxy
  that rewrites `Host` must add, are in the wiki's
  [Networking](https://github.com/EduOnieva/remotebackups/wiki/Networking) page.

## Destinations

Anything with `sshd` and `rsync` works. The destination user needs a key in its
`authorized_keys` and write permission on the destination folders; the wiki's
[Destinations](https://github.com/EduOnieva/remotebackups/wiki/Destinations) page walks
through TrueNAS SCALE (user, dataset permissions, API key for the card), Synology and a plain
Linux host.

## Operations

- **Logs.** The application logs to stderr (`docker logs remotebackups`), with a line for the
  start and the end of a run; the compose files rotate them through Docker. Run logs are files
  under `config/runs/`, one per run, deleted after `history.keep_days`.
- **State.** Everything is under `/config`: `config.yaml` (and `config.yaml.bak` once the
  page has saved the settings), `ssh/` (the pinned `known_hosts`), `runs/`, and the optional
  `custom.css` and `custom.js`. Back that folder up
  and the container is disposable.
- **Changed destination host key.** With the default `tofu` policy a changed key fails the
  connection and the status says so. If the server was reinstalled, delete its line from
  `config/ssh/known_hosts`.
- **Updating.** `docker compose pull && docker compose up -d`; it cancels a run in progress,
  so an automatic updater should wait until `/api/status` says `idle` (the wiki's Operations
  page has the line). Moving from 2.x to 3.0 is not a plain update: settings moved between
  the compose file and `config.yaml`, and the container refuses to start until they are in
  place; a few mistakes that 2.x let pass are refused as well, such as two folders with the
  same destination. The [changelog](https://github.com/EduOnieva/remotebackups/blob/main/CHANGELOG.md)'s
  3.0 section lists every one, and each refusal line names its fix. After a `pull`,
  `docker compose run --rm --no-deps remotebackups check-config` asks the new image about
  your files while the old container goes on working. Image tags follow the
  branches: `latest` is `main`, which moves at releases; `2.11` pins a release and `2` its
  newest; `develop` is the `develop` branch, where changes land first. On Docker Hub
  (`eduonieva/remotebackups`) and GHCR (`ghcr.io/eduonieva/remotebackups`), for amd64 and arm64.
  The release tags are rebuilt every Tuesday from the same code, so Alpine's fixes for the
  image's system packages arrive with a `pull`; a newer Python or library arrives with a
  release, except a security fix of a library that is a patch update, which is published by
  itself once the tests pass on it. The image carries no pip, so the only Python packages in it are the application's
  own.
- **CLI.** `docker exec remotebackups remotebackups check-config | print-config --redact |
  print-example-config | run-once [--delete] [--dry-run] [--folder NAME] | healthcheck |
  --version`. Without `--redact`, `print-config` prints the secrets in clear. After an upgrade,
  `print-example-config` shows the current template with any new keys; nothing in `/config`
  is rewritten behind your back.
- **Something wrong.** The wiki's
  [Troubleshooting](https://github.com/EduOnieva/remotebackups/wiki/Troubleshooting) page
  goes message by message, and [Operations](https://github.com/EduOnieva/remotebackups/wiki/Operations)
  covers restoring from the backup.

## Development

```bash
make install           # uv sync --frozen
make check             # lock check, ruff, workflow linters, mypy --strict, unit and web tests (coverage gate 85 %)
make build             # docker build -t remotebackups:dev .
make test-integration  # real sshd + the image under test, then a docker stop mid-run
make test-page         # the page in headless Chromium, against the app with a fake engine
```

Work happens on the `develop` branch, which publishes the `develop` image on every push; a
release merges into `main` and tags `vX.Y`. The code layout, the test strategy, CI and the
release steps are in the wiki's
[Development](https://github.com/EduOnieva/remotebackups/wiki/Development) page.
Security reports go through [`SECURITY.md`](https://github.com/EduOnieva/remotebackups/blob/main/SECURITY.md).

## AI assistance

Version 2 was written with an AI coding assistant (Claude Code). We write the code together:
I designed the application and wrote the backend, the scheduler, the sync engine and the
configuration; the assistant wrote the web UI, the tests and the documentation, and I
consulted it on the security measures. I decide what the tool does and refuses to do and
what is safe, and I read every change before it lands. Nothing is merged on the assistant's
word: the test suite, the integration stack against a real sshd and the image scan run on
every push, and the deployment this repository backs up is my own.

## Acknowledgements

This project started as a fork of [insrch/rsync](https://hub.docker.com/r/insrch/rsync).
Version 2 shares no code with it but owes it the idea.

## License

[MIT](https://github.com/EduOnieva/remotebackups/blob/main/LICENSE)
