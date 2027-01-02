# Changelog

## Unreleased

### Added
- A security fix for a Python package reaches the published images without waiting for a person. Dependabot opens such a fix against `main` at once; the new workflow *Security updates* merges it when CI is green on it, it is Dependabot's one commit, it changes nothing but `pyproject.toml` and `uv.lock`, and every update in it is a patch (1.2.3 to 1.2.4). It then publishes `latest`, `X.Y` and `X` from `main` and brings `develop` up to it. Anything bigger, or unclear, stays open for a person. So the release tags can now carry a newer patch of a library between two releases, as they already carry newer Alpine packages after a Tuesday rebuild.
- The settings can be changed from the browser. With `WEB_EDIT_CONFIG=true`, and only behind `WEB_TOKEN` or the sign-in, a **Settings** card holds the general settings of `config.yaml`, and the Folders card gets **Add folder**, and **Edit** and **Remove** on every row; the read-only token never edits. A save is checked by the very function that reads the file at start, on the text that is about to be written, so a file that would be refused is not written, and the page shows the same lines. The write is a temporary file and a rename, and the file before it is kept as `config.yaml.bak`. The file stays the one source: it can still be edited by hand, a save over a file that changed meanwhile is refused, and the page writes only the fields that were touched. A save rewrites the file, so comments written into it by hand are lost; it writes only the keys that differ from their defaults, and a save that changes nothing writes nothing. The rsync options are among what the page changes, and an option can make rsync read and write other files or run a command on the destination: a login that may edit is worth as much as a shell in the container, and the Networking page says so. What lives in the environment is shown, secrets as stars, and cannot be changed from the page. A run that is going keeps its settings; removing a folder entry removes the entry and not the copy on the destination, and the page says so first. The log names every save and what it changed, never a value. `GET` and `PUT /api/settings`; `GET /api/status` has `edit_config`.
- `ALLOW_DELETE=false`, a lock for the whole instance: it never deletes at the destination. The page has no `--delete` toggle, `run-once --delete` and `POST /api/runs` with `"delete": true` are refused with a sentence instead of being started without it, and a folder with `mirror: true` is refused when the configuration is read. A folder that says `allow_delete: true` is only overruled. It is the folder's word `allow_delete`, one level up, and a variable only: the page can change `config.yaml`, and a lock belongs out of its reach. `GET /api/status` has `allow_delete`, and `check-config` says when the instance is locked.
- A dry run's log ends with a count for each folder and a total: the files rsync would send, and the files and directories it would delete. `run-once --dry-run` prints the same lines. The Folders Details table under the log has a "Deleted" column for every run, and run summaries in the API carry `files_deleted`. The numbers are rsync's own, from its `--stats` summary.
- The container's log says when a run was started from the page, and how every run of the service ended: the outcome, the counts, and each folder that failed with the reason. Until now it had one line for the start of a scheduled run and nothing about its end, so `docker logs` could not say whether a night went well. The end of a run that did not complete is a warning. A `run-once` reports on its own terminal, as before.
- `WEB_EDIT_WITHOUT_LOGIN=true`, beside `WEB_EDIT_CONFIG=true`, lets the page change `config.yaml` with no login at all, for a page that only its owner can reach. It is a switch of its own, refused when a login is set, so that a token's line that goes missing does not open the editor. The container logs a warning at every start while it is on. The Networking page says what it gives away.

### Changed
- The Runs card shows ten runs a page, newest first, with **Newer** and **Older** under the table, instead of the newest 50 and nothing older. `GET /api/runs` takes `offset` and answers the total in the header `X-Total-Count`; the answer itself stays a list. Runs are kept as before: `history.keep_days`, 40 by default.
- The Folders card says once, above the table, that owners are kept, when `rsync.ownership` says so for all folders. A row has a badge, *owners kept* or *owners not kept*, only when its folder differs; until now every row had one, with the setting's own word. Every badge in the Notes column has a help text on hover, which only *mirror* had. `GET /api/folders` has the new field `ownership_differs`.
- **The container turns unhealthy when the copies stop.** Until now `/healthz` only said whether the scheduler loop was alive, so a week of failed nights looked healthy. It now answers 503, with the reason, when a scheduled run did not end well in time. By default the time follows the schedule: two hours after a scheduled run was due, unless a good run has ended since then, which is about 26 hours for a nightly schedule and a week and two hours for the weekly default. The time counts from the end of a run, so a copy that takes days is not held against the container. `schedule.unhealthy_after_hours` sets a fixed number of hours instead, and `0` switches the check off. A good run is a real run that completed with no failed folder; warnings do not count against it. Not judged: an instance without a schedule, one that has no folder and never copied one, a container that has not reached its first scheduled run since it started or since the schedule was changed, and one that is copying right now. A paused schedule, every folder paused, an invalid `config.yaml` and one that lost its folders count as stopped copies, and the reason says so. A destination that does not answer right now is still not a health failure.
- **Every setting has one home, and a 2.x set-up must be changed by hand before 3.0 starts.** The environment says whom the container talks to, with which keys, and what locks the page. `config.yaml` says what is copied, when and how, and how the page looks. Nothing can be set in both places, so nothing overrides anything.
  - These keys left `config.yaml` and are variables only: `remote.host` (`REMOTE_HOST`), `remote.user` (`REMOTE_USER`), `remote.port` (`REMOTE_PORT`), `remote.ssh_key` (`SSH_KEY`), `remote.password` (`SSH_PASSWORD`), `remote.host_key_policy` (`SSH_HOST_KEY_POLICY`), `remote.host_key` (the new variable `SSH_HOST_KEY`), `truenas.host` (`TRUENAS_HOST`), `truenas.api_key` (`TRUENAS_API_KEY`), `truenas.username` (`TRUENAS_USERNAME`), `truenas.verify_tls` (`TRUENAS_VERIFY_TLS`) and `notify.url` (`NOTIFY_URL`). A file that still holds one is refused, with one line per key that names its variable. The file that 2.x wrote at its first start holds `remote.port`, `remote.host_key_policy`, `truenas.enabled` and `truenas.verify_tls`, so every 2.x file needs this change.
  - These variables are gone, and their settings are keys of the file only: `CRON_SCHEDULE` (`schedule.cron`), `SCHEDULED_RSYNC_TIMEOUT` (`schedule.rsync_timeout`), `RSYNC_EXTRA_OPTIONS` (`rsync.extra_options`), `TRUENAS_POOL_ALIASES` (`truenas.pool_aliases`), `NOTIFY_NAME` (`notify.name`), `UI_DARK_THEME`, `UI_LOCALE` and `UI_CLOCK` (`ui.dark_theme`, `ui.locale`, `ui.clock`), and `HISTORY_KEEP_DAYS` (`history.keep_days`). One that is still set, even empty, stops the start with a line that names its key: ignoring it would quietly put the schedule back to its weekly default, or drop a bandwidth limit.
  - `print-config` prints the file's part as YAML, which can be written back as a `config.yaml`, and then the environment's part as comment lines in the variables' names.
  - Messages name a setting by its one home: "REMOTE_HOST and REMOTE_USER are required to back up folders", "NOTIFY_URL is not set".
- **Every folder needs a destination of its own.** Two folders with the same `destination`, or one whose destination lies inside another's, are refused at start and when the page saves, with a line that names both. Until now nothing said so, and a run of the outer folder that deletes, by `mirror: true` or by the `--delete` toggle, took the inner backup away. Disabled folders count as well. A file that holds such a pair must be changed before 3.0 starts.
- Other mistakes that passed the check are refused as well: a `schedule.cron` that names a date that never comes (`0 0 30 2 *`), or that has more than five fields (`0 0 2 * * *` ran on the 2nd of every month, not every night at two); a key written twice in one place, where YAML dropped the first without a word (an empty list above, as `folders: []`, may stay); a `NOTIFY_URL` with a space in it; an empty `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_GROUP` or `SSH_HOST_KEY`; and a `FILE__<VAR>` whose file is empty. A heading with nothing under it, such as a bare `notify:`, is no longer a mistake, except for `folders:` and `remote:`.
- A scheduled run with nothing to copy, because every folder is paused or none is enabled, is skipped with a warning instead of being recorded as a completed run of 0 folders.
- `sync_errors` in `/api/pool_status` counts the folders that the last run should have copied and did not. A run that failed before its first folder, as without the SSH key, showed 0. A dry run no longer changes the number.
- Files that vanish while they are copied (rsync's exit 24) no longer fail a folder. The folder is tried once more at once; a clean second try is `ok`. If files vanish again, the folder ends with the new status `warning`, its line in the log is a warning, and the run still counts as completed: `run-once` exits 0, `sync_errors` stays 0, and no message is sent for a run whose only blemish is a warning. Run summaries in the API carry `folders_warned`, and the page shows such a folder in amber. Before, a download folder or a mail store that changed during the copy made the run end "with errors" every night.
- Every line of a run's log that belongs to a folder starts with the folder's name and ` | `, the tool's own lines and rsync's alike, so a line says which folder it is about and `grep '^documents | '` picks one folder out. The lines of the run itself, its start and its end, carry no name. The name's bytes count toward `history.max_log_bytes`.
- Dependabot sends a major update as a pull request of its own, so a breaking update is never one line among five; minor and patch updates of one kind still come together.
- Dependabot's updates: fastapi 0.166.0 and uvicorn 0.56.0 in the image, uv 0.13.13 in the build, and newer type stubs for the tests.
- The integration stack runs the container as the example compose files do: read-only, the runtime folder in memory, and `DAC_READ_SEARCH` as its one capability. A change that writes outside `/config`, or needs another capability, now fails in the tests instead of on a server.

### Removed
- `TRUENAS_ENABLED` and `truenas.enabled`. The TrueNAS card is on when `TRUENAS_API_KEY` is set; to switch it off, take the key away. A `TRUENAS_ENABLED` that is still in the compose file stops the start, like the variables that moved.
- `rsync.preserve_ownership`, the older word for `rsync.ownership`: write `ownership: preserve`, or `off`.
- The wiki page and the README's section about migrating from version 1.

### Fixed
- The Remote card said "Reachable: no" in the middle of a working run when the destination's key is limited with `rrsync`. `rrsync` holds a lock on the key's folder during a transfer and refuses everything else meanwhile, the check command included, in every version from 3.2.7 to 3.5.2. The check every five minutes is now left out while the tool's own run is going, **Check now** is greyed then (`POST /api/remote/check` answers 409), and the card says "not during a run". A refusal by that lock at any other time, such as another machine's transfer into the same folder, counts as reachable: "login works; rrsync is busy with another transfer". The Destinations page explains the lock and names `-no-lock`.
- A refused `WEB_TOKEN`, `WEB_READ_TOKEN` or `WEB_SESSION_SECRET` that was too short was printed in the start's error line, and so reached the container's log. A refused secret is no longer shown.
- **A full disk stopped the backups without a word.** When `/config` filled up during a run, or became read-only, the tool stayed "Running" for good and refused every later run, also after there was room again; only a restart helped. The copies now go on, also when the service starts on a disk that is read-only: the log misses the lines the disk did not take, and the run's record is kept in memory until a later run can write it, or lost at a restart before that.
- An error nobody expected no longer ends more than it touches. In one folder, it fails that folder, and the ones after it are still copied. In the scheduler, which once died of it until the next restart, it is logged and tried again a minute later. When rsync's output cannot be read, rsync is stopped instead of running on beside the next run; a line of output may now be of any length, which hours of `--progress` were not.
- An empty variable, as a compose file gives it for one that is not set, counted as set: an empty `REMOTE_HOST=` passed the check and failed every run at ssh, `TRUENAS_API_KEY=` turned the card on without a key, and `NOTIFY_URL=` stopped the start. These, the other `REMOTE_` and TrueNAS ones, `SSH_KEY` and `SSH_PASSWORD` now count as not set when they are empty.
- A `config.yaml` that is not UTF-8 text, that cannot be read, or that holds an impossible date stopped the scheduler for good instead of being reported as an invalid file.
- With an IPv6 address in `REMOTE_HOST` the login check said yes and every copy failed, since rsync took the address apart at its first colon.
- A webhook's address with a space in it was printed in the container's log, with its token, at every message. An error is now shown only when it does not quote the address.
- A run could fail when the login check wrote the key and the ssh configuration in the same instant.
- In the night the clock goes back, a run at a fixed hour started twice.
- With `-h` among the rsync options, the page and the API showed a few bytes where megabytes were sent.
- Two quick clicks in the Runs table could mix the log of the first run into the second's.
- The sign-in refused a provider that offers HS256 beside a real key's algorithms, as an old Keycloak does, although Authlib takes a token from the provider's keys alone. The login page says so when a token is signed with the client secret all the same. And a `groups` claim that is one text instead of a list let in whoever's group has the asked name as a part of its own.
- A stop that arrived in the instant a folder's rsync was being started was lost: rsync copied that folder to its end, the stop call waited for it, and the page showed "Stopping…" with no way to stop it again. On `docker stop` the container was then killed when the grace period ended. The fault was in every 2.x release. The stop now reaches the process as soon as it exists.
- Downloading the full log of a run that was still going broke off now and then, and left a long error in the container's log (`Too much data for declared Content-Length`): the log had grown past the length announced at the start of the download. The download now holds what the log held when it began. The backup itself was never touched by this.

## 2.11 - 2026-12-22

### Added
- `mirror: true` on a folder entry: that folder's rsync gets `--delete` on every run, the scheduled ones too, so its backup follows the source each night. Every other folder stays as it was: a scheduled run deletes nothing there. The guard against an empty source holds for a mirror folder on every run, a dry run lists what would be deleted and deletes nothing, and `mirror: true` with `allow_delete: false` is refused when the configuration is read. The Folders card marks the folder with a *mirror* chip, `GET /api/folders` has a `mirror` field, and the folder's line in the run log ends with `(mirror)`. `--delete` stays refused in `extra_options`.

- Sign in with an OpenID Connect provider, by the tool itself: with `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` (or `FILE__OIDC_CLIENT_SECRET`) and `WEB_PUBLIC_URL` set, a person who opens the page is sent to the provider, signs in there and comes back; everything else is read from the provider's discovery document. The Authlib library does the checks: state, nonce, PKCE, and the ID token's signature, issuer and audience. The session is a signed cookie in the browser (`HttpOnly`, `Secure`, `SameSite=Lax`), so a read-only container needs nothing more; a login lasts `OIDC_SESSION_HOURS` (12). Without `WEB_SESSION_SECRET` a restart signs everyone out. `OIDC_GROUP` lets only one group in. The header shows who is signed in, with a **Sign out**. `WEB_TOKEN` works as before and is the way in when the provider is down: `/login` shows both. A provider that signs with the client secret (HS256) is refused. The Networking page has the Authentik example, tried with Authentik 2026.11.1. With none of this set, nothing changes.
- `WEB_READ_TOKEN`, a second token for a dashboard card: as a Bearer token it reads `GET /api/status` and `GET /api/pool_status` and nothing else, so it can never start a run, delete or change anything, nor read the logs or the configuration.
- The container log has one line for each sign-in and each refusal, with who and by which way (provider, token, read token); a token's first use after a start is logged once. `GET /api/status` has a `signed_in` field, and `POST /logout` ends a browser's login.
- The image has new packages for the sign-in: Authlib with joserfc and cryptography, httpx2 as its HTTP client, and itsdangerous for the signed cookie.

### Changed
- The image is built on Alpine 3.25 instead of 3.24, which brings OpenSSH 10.6. A Trivy scan of the same build listed 15 findings in busybox on 3.24 and none on 3.25. The test stack's images moved with it.
- Dependabot's updates of December: fastapi 0.165.1, pydantic-settings 2.16.4, pyyaml 6.0.4 and uvicorn 0.55.0 in the image, uv 0.13.12 in the build, and newer test tools and workflow actions.
- An API call without a login answers 401 with "login required: sign in on the page, or send a token as a Bearer token".
- The compose files no longer give the container `DAC_OVERRIDE`; `DAC_READ_SEARCH`, which reads your folders whatever their owner, is the one capability left. Only writing a `/config` folder of another user needed the other. **Before you take this change into your compose file, look at who owns the config folder on the host and `runs/` and `ssh/` inside it (`ls -ld config config/runs config/ssh`), and make them root's: `sudo chown root: config && sudo chown -R root: config/runs config/ssh`.** A folder made with a plain `mkdir`, or one that was once chowned with `-R`, is not root's, and the container then does not start. `config.yaml` may stay yours. An image update alone changes nothing: the capability goes when you remove it from your own compose file. The quick start now makes the folder with `sudo mkdir -p config`.
- When the container cannot write `/config`, `/config/runs` or `/config/ssh` because they belong to another user, the start message in the log names the folder, says it must belong to root and gives the `chown` line that fixes it.

## 2.10 - 2026-12-07

### Added
- `WEB_HOST` chooses the one address the web UI listens on, IPv4 or IPv6; the default is still every address. With the Tailscale sidecar or `network_mode: host` there is no `ports:` line to narrow who reaches the page, and every address of the namespace answered. Docker's health check and `remotebackups healthcheck` ask that address. An address the container does not have stops the start with one sentence that names it.
- `WEB_TOKEN`, a second lock on the web UI: when it is set, the page and every API call want it, `/healthz`, the static files and the login page excepted. Scripts send `Authorization: Bearer <token>`; the page asks once and keeps an `HttpOnly`, `SameSite=Strict` session cookie, since its live log and log download cannot send a header. Compared in constant time; 16 characters or more. Unset, nothing changes.
- Messages when a backup needs attention: with `notify.url` (`NOTIFY_URL`, or `FILE__NOTIFY_URL`), the service posts one JSON message when a run fails or ends with errors, when the destination's login fails three checks in a row, and when either is fine again. The body fills the fields ntfy (through a URL template), Gotify, Apprise API and Home Assistant read, and holds no paths or host names. **Send test message** in the Remote card tries it. The standard library sends it; nothing new is in the image.
- `truenas.username` (`TRUENAS_USERNAME`): the API key's user. When it is set, the TrueNAS card logs in with `auth.login_ex`, available since TrueNAS 25.04; without it, with `auth.login_with_api_key` as before, which TrueNAS marks for removal in release 28.
- `rsync.ownership: off | preserve | fake-super`, and the same key per folder. `fake-super` keeps owners, groups and full modes with a destination user that is not root: the destination's rsync stores them in an extended attribute (`--numeric-ids -M--fake-super`), and a restore with `--fake-super` hands them back. The Folders card shows a folder's mode when it is not `off`. `preserve_ownership: true` and `false` still work and mean `preserve` and `off`. The Destinations page has the recipe, and an integration test checks the stored owners.
- Browser tests of the page: `make test-page` drives it in headless Chromium through Playwright against the web app with a fake engine, and CI runs them in a job of their own. Playwright is a test-only dependency group; the image build now skips every group instead of only `dev`.

### Changed
- The release tags are rebuilt every Tuesday instead of every Monday, so an automatic updater that takes the new image does not meet the default schedule's Monday-night run. GitHub runs scheduled workflows from `main`, so the change applies from the next release.
- The Operations page shows how to restore a folder backed up with `ownership: fake-super` so its owners come back, and why a write-only key cannot restore.
- The guides no longer say that keeping owners with a destination user that is not root ends every run with exit 23. rsync's manual says such a user simply leaves the owners out, which is what a test shows; the Troubleshooting entry for exit 23 names the causes that remain.
- The Installation page says to keep the SSH key outside the folders you back up, or to exclude it, since a key inside a source folder is copied to the destination by every run. The Operations page adds that the Tailscale compose file keeps the sidecar's tailnet login under `config/`, so a copy of that folder needs the same care.
- The Operations page explains that updating the container cancels a run in progress, which an automatic updater does about once a week since the release tags are rebuilt weekly, and gives a line that waits until no run is active. The Installation page and the README point to it.
- The option check also looks inside `-M`, `--remote-option=` and `--rsync-path=`, which hand options to the destination's rsync: `-M--delete`, `-M--dry-run` and the like are refused with the same message as `--delete`. Before, they passed the check and rsync then failed with exit 22 (`buffer overflow: recv_rules`) or hung, without deleting anything. `--remove-source-files` is refused too, in any list: check your file after upgrading.
- The Destinations page has a section on limiting the key with `rrsync`: write-only keys, `-no-del`, what `destination:` means under it, one folder per sending machine, and the rsync versions whose `rrsync` breaks runs over existing files; Troubleshooting points to it.
- The Configuration page has a section on sources that hold snapshots, such as rsnapshot's: the newest snapshot alone, or every day with `-H` so the hard links arrive as links instead of one full copy per day. An integration test checks that they do.

### Fixed
- **Check now**, and the check every five minutes, said "not reachable" for a key limited by `rrsync` older than 3.4.1, which refuses the check's `true` command although runs work. Such a refusal after a good login now counts as reachable, and the Remote card says "login works; the key is limited to rsync by rrsync". The card also shows a message on success when there is one.
- While `config.yaml` was invalid, the page itself and `/api/status`, `/api/folders`, `/api/config`, `/api/truenas` and `/api/pool_status` answered 500, so the page could not say what was wrong. The page now loads and shows the problem in a red bar until the file is fixed; those routes answer 503 with "configuration is invalid: …". The run history, the logs and `/healthz` were never affected.
- With a key mounted but no `remote.host` or `remote.user`, the check ran ssh against `None@None`. It now says which of the two is not set.
- `run-once` started beside an active run marked that run *aborted* on disk and wrote "Run aborted" into its log while it went on. Runs still marked running are now closed as aborted only by a process that holds the run lock, at the service's start and in `run-once`; a `run-once` that finds the lock taken exits 1 without recording anything.
- A run with `--delete` emptied the backup of a folder whose source directory was empty, which is what a bind mount whose host path is gone looks like. Such a folder now fails with "source directory is empty" before rsync starts. Runs without `--delete` and dry runs are unchanged. The Operations page said this case was caught; it was not.

## 2.9 - 2026-11-14

### Changed
- Dependabot's first round of version updates: pydantic 2.14.2 in the image, and newer artifact and Docker Hub description actions in the workflows.
- Dependabot proposes only patch releases of the image's Python: a new minor is adopted by hand, once every dependency ships a wheel for it on Alpine.
- The build takes uv from Docker Hub instead of ghcr.io. It is the same image, but Dependabot's 14-day cooldown finds no publication date on ghcr.io and skipped the wait there, offering a release two days old.

## 2.8 - 2026-11-14

### Changed
- `history.keep_days` is taken from the configuration of each run, like the folders: a new value in `config.yaml` applies at the next run's cleanup instead of at the next restart.
- The workflows pass zizmor's strictest audit: a checkout no longer leaves the job's token in the working copy, the release job holds its own permissions instead of the whole workflow, a newer CI run on the same branch replaces the one in progress, and the Docker Hub credentials belong to a GitHub environment that only `main`, `develop` and `v*` tags may use. `make lint` now runs zizmor and actionlint over the workflows, so `make check` needs Docker.
- Dependabot also reads the compose files of the test and demo stacks, whose `alpine` image the `docker` ecosystem did not see.
- `main` cannot be force-pushed or deleted and a `v*` tag cannot be moved or deleted (repository rulesets); a workflow that states no permissions gets a read-only token; CodeQL scans the code and the workflows.

### Fixed
- The Troubleshooting page said a folder interrupted by Stop ends with rsync exit `-15`. It ends with 255 or 20; a negative code only appears when the process itself is killed, such as `-9` after the grace period.

## 2.7 - 2026-11-14

### Changed
- `RSYNC_EXTRA_OPTIONS` is added after `rsync.extra_options` from `config.yaml` instead of replacing them, so a flag set in the environment no longer drops the file's own. On the command line the file's flags come first, so a value flag such as `--bwlimit` given in both places takes the environment's value.
- Every entry of `rsync.options`, `rsync.extra_options`, `RSYNC_EXTRA_OPTIONS` and a folder's `extra_options` must be one whole option starting with `-`. A value goes in the same entry as its option (`--exclude=cache/`); a list with `["--exclude", "cache/"]` is now refused, so check your file after upgrading.
- The image no longer declares `/config` as a volume. Docker used to back a forgotten mount with an anonymous volume, so the startup warning about `/config` not being mounted could never appear; now it does. If you never mounted `/config`, your configuration and history are in that anonymous volume: before upgrading, copy them out with `docker cp remotebackups:/config ./config` and add the mount. A read-only container without the mount, or without the runtime tmpfs, stops with one sentence and exit code 3 instead of a traceback.
- The image build upgrades the Alpine packages the Python base image ships, and every published image is built without the layer cache, so Alpine's security fixes (such as zlib's) arrive with the next build, the weekly one included, instead of waiting for the base image to be republished.
- SQLite and Python's `sqlite3` module are removed from the image. Nothing used them, and they were one more package for scanners to flag.
- The image is a single layer and about a fifth smaller: what the build removes or upgrades (pip, SQLite, replaced Alpine packages) is no longer shipped in the base image's layers underneath. The C headers and CPython's own test modules are gone too.
- The Python base image and uv are pinned by digest as well as by tag; Dependabot moves both.
- Nothing is published before it is tested: the Release workflow builds the amd64 image, runs the integration stack against it and only then pushes, so the weekly rebuild cannot publish an image that a newer Alpine rsync or openssh broke. The weekly run then scans what it published with Trivy and fails when a vulnerability has a fix the image lacks, so a failed Monday run means there is something to ship.
- Docker's health check asks `/healthz` with busybox `wget` instead of starting `remotebackups healthcheck` every 30 seconds. That command imports the whole application for one request, most of a second of CPU per check on a fast machine and more on a small one; it remains for use by hand.

### Fixed
- `remotebackups healthcheck` sent its request through `http_proxy` when the container had one (Docker passes the host's proxy settings to containers), so the container was reported unhealthy. Neither it nor the image's health check uses a proxy now.
- A word without a dash in the options, such as `X` typed for `-X`, was passed to rsync, which read it as one more source and would copy whatever that path held into the folder's destination. Such an entry is now a configuration error.
- `--del` (rsync's alias for `--delete-during`) and `-n` (`--dry-run`, also inside a bundle such as `-avn`) got past the check on per-run options, so a scheduled run could delete or a run could quietly do nothing. They are refused like `--delete` and `--dry-run`.
- opentelemetry-api, which FastAPI brings in, is updated to 1.45.2: the earlier version could be made to spend quadratic time parsing a `traceparent` header (CVE-2026-126360).

## 2.6 - 2026-11-03

### Changed
- The README and the wiki caught up with the code: the application logs to stderr, `RUNTIME_DIR` and `SECRETS_DIR`, the `GET /api/truenas` shape, the API's status codes, the configuration limits, more messages in Troubleshooting, and every Make target and CLI command. `print-config` without `--redact` prints secrets in clear, and the docs now say so. Screenshots retaken.

### Fixed
- Sizes were divided by 1024 but labelled in decimal units, so a pool with 3.97 TB free showed `3.61 TB` and never matched `df -H` or the disk's label. Sizes in the UI and in `/api/pool_status` are decimal now (1 TB = 10¹² bytes).
- The TrueNAS card and `/api/pool_status` showed the pool's `FREE`, which includes the space ZFS keeps back and cannot be written. They show the root dataset's `available` now, read with `pool.dataset.query`; a pool whose root dataset is missing shows `unknown`.
- `make run` started the published `latest` image instead of the one it had just built; it now layers `compose/docker-compose.dev.yml` to run the local image.

## 2.5 - 2026-11-02

### Changed
- The Folders column of the Runs table shows a run with failures as a red `15/16` instead of `15/16 (1 failed)`.

### Fixed
- Opening the page while a run was going replayed the whole log through the browser, which froze the page on a phone once the log had hundreds of thousands of lines. The page now loads the tail and streams from there; `GET /api/runs/{id}/log/stream` takes a `start` byte offset.
- A long value in the Status or Remote card, such as the paused schedule line, ran past the card's edge on wide screens; values wrap now.

## 2.4 - 2026-11-01

### Added
- `custom.css` and `custom.js` in the config folder are loaded after the page's own files, on every page load, so the look can be adjusted without rebuilding the image.
- The release images are rebuilt every Monday from the same code, so base image and Alpine package fixes reach `latest`, `X.Y` and `X` without a code change.
- A `SECURITY.md` with the private reporting channel and what is supported.
- The wiki, kept in `docs/wiki/`: installation, every configuration key, destinations (TrueNAS SCALE, Synology, a Linux host), networking and reverse proxies, operations and restoring, troubleshooting by message, the API with dashboard examples, customising the UI, development, migrating from v1.

### Changed
- The README is the front page again: quick start, the UI, the configuration tables, and links into the wiki for the rest. Screenshots retaken from a demo deployment, so they show no real host or folder names. `FILE__TRUENAS_API_KEY` with a secret file is the documented way to pass the TrueNAS key.
- pip, ensurepip, idle and pydoc are removed from the runtime image: nothing ran them, and pip's vendored urllib3, msgpack and setuptools were everything image scanners reported.
- The compose files run the container read-only, with every capability dropped except `DAC_READ_SEARCH` and `DAC_OVERRIDE`, and the runtime directory on a tmpfs.
- State-changing API calls are also refused when the browser's `Origin` is not the page's own host (or `X-Forwarded-Host` behind a proxy), for browsers that do not send `Sec-Fetch-Site`.
- The *Run with delete* and *Dry run* buttons are now `--delete` and `--dry-run` toggles beside **Run**. They apply to the next run, from the header or from a folder's row, and together they preview a deletion. The Runs table and the Trigger row name the flags the same way. A run consumes the toggles: while it is active they show its flags and are locked, and afterwards they are off. On a phone the row stays on one line with **Stop** showing.
- A paused schedule reads "paused · will skip <date> (in N hours)" instead of three fragments.
- The browser chrome on phones takes the page's background colour (`theme-color`).
- No more `sha-<commit>` image tags: the version tags already pin a release, and the weekly rebuild moves both alike.
- The CI checks run on pushes to `wip` as well; only `main` and `develop` publish images.
- The README links its files and screenshots by absolute URL, so they work on the Docker Hub overview too.
- The Tailscale sidecar in the example compose file follows `tailscale/tailscale:stable` instead of a pinned version that nothing updated; Tailscale keeps its development track under `unstable`, so `stable` is the newest release.

### Fixed
- Log lines and paths broke words in the middle even when a space was available; they now wrap at spaces and split only a word longer than the line.
- On a phone the log title wrapped its file name mid-id; the download link reads "download" there.
- Pool usage showed "66%" next to "70.7%"; both are whole percentages now.

## 2.3 - 2026-10-30

### Added
- A **Pause schedule** button in the Status card (`PUT /api/schedule`): due runs are skipped until the container restarts, never deferred, so resuming starts nothing by itself. Manual runs are not affected. `check-config` and `print-config` say when the schedule is paused.

### Changed
- The folder pauses and the schedule pause share one file in the runtime directory, forgotten at every start.
- README screenshots retaken at 1920px wide.

## 2.2 - 2026-10-30

### Changed
- Denser cards, and the Status, Note and Notes columns of the folder tables are centred.
- The toast is centred at the top of the page instead of covering the Run buttons.
- The README reads top-down for a newcomer, links the GitHub repository and captions its screenshots.

### Fixed
- The fold triangle of an open card sat higher than its title.

## 2.1 - 2026-10-30

### Added
- Dry run: a button in the UI, `dry_run` in `POST /api/runs` and `run-once --dry-run` pass `--dry-run` to rsync so a run can be previewed; the API accepts it together with `delete`.
- The selected run's folders under the log, folded under **Folders Details**, closed on every load: status, duration, files, bytes and the reason for a failure.
- A **Run** button per folder backs up that folder alone; the Runs table names the folder of a one-folder run.
- A **Pause** button per folder pauses it from the UI (`PUT /api/folders/{name}`); runs skip paused folders until the container restarts, which forgets every pause. `check-config` and `print-config` mention paused folders; `enabled: false` in `config.yaml` remains the permanent switch.

### Changed
- The TrueNAS card shows nothing where it used to say "No alerts"; only alerts earn a line.
- Editing `schedule.cron` moves the next scheduled run within a minute; before, the change waited until the already-computed run had fired.
- A run that starts while you are reading an older log no longer replaces what you are looking at; the page follows new runs only while it shows the latest one or a run started from it.
- A web port already in use is reported in one sentence with exit code 3 instead of two tracebacks.
- Tighter cards and tables; Duration, Folders, Files and Sent are right-aligned with tabular digits. On phones the Folders card hides the paths so the buttons stay on screen.

### Fixed
- The ssh config and key copy under `/run/remotebackups/ssh` are swapped in atomically; the periodic probe used to truncate and rewrite them while a run could be starting an ssh.
- An unexpected error in the remote probe is reported as a failed check instead of silently ending the periodic loop.
- A broken `config.yaml` was logged by the scheduler every minute; it is now logged once, with a line when it is readable again.
- The per-run log cap compared characters with bytes.
- An error page from a reverse proxy in front of the UI was shown as raw HTML in the toast; non-JSON errors now show their status instead.
- The log file name in the log title was uppercased by the heading's style.
- With `ui.locale` set, the Runs table and the log title could show the browser's date format until the next refresh.

## 2.0.0 - 2026-10-30

A rewrite of rsync-tailscale-docker as **remotebackups**: one Python application replaces
the bash sync script, busybox cron and the stdlib web server.

### Added
- Stop button: a running backup can be cancelled; rsync keeps partial files and resumes next time.
- Per-run history with a log per run, kept for 40 days, and per-folder results with rsync statistics.
- Live log streaming (Server-Sent Events) in the web UI.
- `config.yaml` with validated folders and options, re-read before every run; a commented one is written on first start and nothing else in `/config` is ever rewritten (`print-example-config` prints the current template).
- `/healthz` for Docker, `/api/runs` history and detail endpoints, `/api/config` (secrets masked), `/docs`.
- The private key is mounted read-only at `/run/secrets/ssh_key` (or `SSH_KEY`), never copied into `/config`.
- Host keys pinned on first use (`SSH_HOST_KEY_POLICY=tofu`), optional password authentication (`SSH_PASSWORD`), `FILE__<VAR>` secrets.
- Remote reachability probe every five minutes, shown in the UI.
- UI date format follows `ui.locale` and `ui.clock` (24h by default); the latest run's log opens on page load.
- TrueNAS card with each pool's usage, health and last scrub plus the current alerts; `/api/truenas` behind it.
- Status card with progress, trigger and current folder during a run; Remote card with port, auth method, host key policy and a **Check now** button (`POST /api/remote/check`).
- Log view that follows while at the bottom and offers a "jump to bottom" pill when scrolled up; the file name in the title downloads the full log; only the tail of a big log is loaded.
- Runs and Folders cards fold (the browser remembers which), folder notes shown as chips, a phone layout and a favicon.
- Mutating API routes require `Content-Type: application/json` from the same origin, so a page on another site cannot start or stop a run; run ids are validated against the generated format.
- Dependabot waits 14 days before proposing a release; the compose examples set `no-new-privileges`.
- A Tailscale sidecar compose file with a health-checked dependency, and a plain compose file for direct destinations.
- Multi-arch images (amd64, arm64) on Docker Hub and GHCR, built by GitHub Actions; integration tests against a real sshd.

### Changed
- Image, package and repository renamed to `remotebackups`.
- The UI listens on port 8080 inside the container (was 80).
- rsync runs with `--no-owner --no-group` by default (`rsync.preserve_ownership: false`), the right choice for non-root destination users such as on TrueNAS.
- `REMOTE_API_TOKEN` is now `TRUENAS_API_KEY`; TrueNAS status is on whenever a key is set.
- `sync_errors` in `/api/pool_status` counts the folders that failed in the last run.
- Application logs go to stdout only; Docker rotates them.

### Removed
- `ROUTES_FILE` and the flat routes JSON, `SSH_KEY_FILE` and `/mnt/ssh_keys`, `TRUENAS_DISABLED`, `sync.log`.

## 1.2.0

Hardened TrueNAS client with pool aliases and an opt-out switch, pinned base image and test
dependencies, supervised cron and web server processes, tracked `.dockerignore`, pytest
configuration fixes, README cleanup.

## 1.1.0

Fixes to the v1 image: startup no longer aborts on a missing API token or an unreachable
remote, log lines are no longer duplicated, aborted runs are reported, `sync.log` rotates per
run, and scheduled runs get an rsync inactivity timeout.

## 1.0.0

The original rsync-over-Tailscale image: bash sync script driven by cron, a small web UI and
TrueNAS pool status.
