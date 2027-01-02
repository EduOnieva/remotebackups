# Troubleshooting

By message, as the UI, the log or the CLI shows it. The rsync exit codes are at the end.

## Starting

**`No SSH key at /run/secrets/ssh_key and no SSH_PASSWORD set`**
The key file is not where the container looks. Usually the bind mount's host path does not
exist, so Docker created an empty directory: `docker exec remotebackups ls -la /run/secrets`
shows a directory where a file should be. Write the host path in full (`~` is root's home
under `sudo` or Portainer) and recreate the container. `SSH_KEY` points at another path.

**`SSH key not found: ...`**
`SSH_KEY` names a file that does not exist; a relative path is looked
up under `/run/secrets`. Fix the path or the mount, or unset `SSH_KEY` to use
`/run/secrets/ssh_key`.

**`SSH key ... cannot be used non-interactively (passphrase-protected or invalid)`**
The key has a passphrase, or the file is not a private key (a public key, a certificate, an
empty file from a bad mount). Generate one without a passphrase for these backups:
`ssh-keygen -t ed25519 -N "" -f ~/.ssh/remotebackups`.

**`Configuration problems:` and the container exits with code 2**
`config.yaml` or the environment is invalid; each line names the key and the problem, for
example `folders[0].destination: destination must be an absolute path`. Unknown keys are refused too, so
check for typos. `remotebackups check-config` reproduces the check without starting anything.

**`config: REMOTE_HOST and REMOTE_USER are required to back up folders`**
There is an enabled folder but no destination. Set `REMOTE_HOST` and `REMOTE_USER` in the
compose file; when only one is missing, the line names only that one.

**`remote.host: moved to the environment in 3.0: set REMOTE_HOST, and take the key out of config.yaml`**
Since 3.0 a setting has one home, and the destination, the TrueNAS connection and the
webhook's address live in the environment only. `config.yaml` still holds a key from before:
each such key gets its own line with its variable. Set the variable in the compose file, a
secret as `FILE__<VAR>`, and delete the key from the file; for `remote.port: 22` and
`remote.host_key_policy: tofu`, which are the defaults, deleting the line is all. A bare
`remote:` with nothing under it must go too; a bare `truenas:` or `notify:` may stay. `truenas.enabled` and
`rsync.preserve_ownership` are gone altogether, and their lines say what to do instead.

**`environment: CRON_SCHEDULE is no longer read: set schedule.cron in config.yaml; take the variable out`**
The other half of the same rule: the schedule, the rsync options, the pool names, the
instance's name, the look of the page and how long runs are kept live in `config.yaml`
only. A variable of 2.x that is still in the compose file is refused rather than ignored,
because ignoring it would quietly change what the container does: without `CRON_SCHEDULE`
the schedule would fall back to the weekly default. Write the value into `config.yaml`
under the key the line names, and take the variable out of the compose file. An empty
`CRON_SCHEDULE=` meant "no scheduled runs": that is `cron: ""` under the `schedule:` of the
file.
`TRUENAS_ENABLED` stops the start the same way, though it has no key to move to: the card
is on when `TRUENAS_API_KEY` is set, so only take the variable out.

**`config: folder 'photos' goes to /mnt/backup/photos, inside /mnt/backup, the destination of folder 'all': give each folder a destination of its own, ...`**
Two folders would share a place at the destination, or one would lie inside the other
(`folders ... both go to ...` is the same). A run of the outer one that deletes would take
the inner backup away. Give one of them another `destination`. To keep what is there from
being copied again, move it on the destination first, then change the file. A disabled
folder counts too; take its entry out if its backup is no longer wanted.

**`schedule.cron: names a date that never comes`** or **`must have five fields: minute, hour, day, month and weekday`**
`0 0 30 2 *` waits for 30 February. An expression with seconds in front, as some other
programs write them, has six fields: leave the first one out.

**`config.yaml: invalid YAML: 'folders' is written twice, in line 3 and in line 21, and only the second would count`**
The same key stands twice in one place, so everything under the first one would be ignored.
Put the two together, or take away the one that is not meant.

**`/config/config.yaml: cannot be read (Is a directory)`**
A mount names a `config.yaml` that did not exist on the host, so Docker made a folder with
that name. Remove the empty folder and mount the config folder instead of the file. Another
reason in the brackets, such as `Input/output error`, is the system's own word.

**`environment: oidc_group: is empty: give it a value, or take the variable out`**
A variable that locks something is there without a value, often because the compose file
passes on one that is not set. Ignored, it would leave the lock open. [[Configuration]] says
which empty variables simply count as not set.

**`environment: FILE__NOTIFY_URL points to an empty file: ...`**
The file of a secret is there and holds nothing. Write the secret into it, or take the
variable out.

**`environment: notify_url: must not have a space in it; write %20 instead`**
A web address cannot hold a space. In a template such as `{{ .title }}`, write
`{{.title}}`.

**`rsync.options: '--delete' is decided per run and cannot be set here`**
`--delete`, `--dry-run` and `--timeout` (and any flag starting with them) are chosen per run,
so `rsync.options`, `rsync.extra_options` and a folder's `extra_options` refuse them, as do their other spellings `--del` and `-n` (also inside a
bundle such as `-avn`). Remove the flag; use the toggles, `run-once --delete` or
`schedule.rsync_timeout` instead, and a folder's `mirror: true` for `--delete` on every run.

**`this instance never deletes (ALLOW_DELETE=false); start the run without --delete`** (400, or exit 2 from `run-once`)
The instance is locked against deleting in its environment. A run that asks for `--delete`
is refused rather than started without it, so nobody believes a deletion happened. Start
the run without `--delete`, or take `ALLOW_DELETE=false` out of the compose file.

**`config: folder 'documents' has mirror: true, but this instance never deletes (ALLOW_DELETE=false)`**
`mirror: true` demands a deletion on every run, and the lock forbids every deletion. Take
one of the two away. A folder's `allow_delete: true` is fine under the lock: it only permits.

**`allow_delete: lives in the environment only: set ALLOW_DELETE, and take the key out of config.yaml`**
`allow_delete` at the top of `config.yaml`, outside a folder entry. The instance's lock is
the variable; in the file the word belongs to a folder entry only.

**`folders[0]: mirror: true and allow_delete: false contradict each other`**
One says every run of the folder deletes, the other that none may. Remove one of the two.

**`folders[0].extra_options: 'X' is not an option and rsync would copy it as a path`**
An entry in an options list does not start with `-`. rsync would take it as one more source
and copy it into the folder's destination. Usually a typo (`X` for `-X`) or a value written
as its own entry: write `--exclude=cache/` rather than `["--exclude", "cache/"]`.

**`Cannot start: the web UI cannot listen on 0.0.0.0 port 8080`** (exit 3)
Something else in the container's network namespace already uses the port, typically with
the Tailscale sidecar. `WEB_PORT` selects another one; the healthcheck follows it. With
"Address not available", the address in `WEB_HOST` is not one the container has: with the
Tailscale sidecar, use its tailnet IP, and check that the sidecar was up first.

**`Cannot start: cannot write /config (Read-only file system)`** (exit 3)
The container is read-only (`read_only: true` in the compose files) and `/config` is not a
mounted folder. When the message names `/run/remotebackups` instead, the runtime tmpfs is
missing. Add the `volumes:` or the `tmpfs:` line from the compose files.

**`Cannot start: cannot write /config/runs (Permission denied). /config and its runs/ and ssh/ must belong to root`** (exit 3)
The host folder mounted at `/config`, or `runs/` or `ssh/` inside it, belongs to another
user (the message may name `/config`, `/config/ssh` or `/config/config.yaml` and say
"Operation not permitted"). Since 2.11 the compose files no longer give the container
`DAC_OVERRIDE`, so root inside writes only what is root's. The message ends with the line
that fixes it; on the host, beside the compose file:
`sudo chown root: config && sudo chown -R root: config/runs config/ssh`.

**`/config is not a mounted volume; configuration and history will be lost with the container`**
A warning at startup: `/config` is in the container's own filesystem. Add the volume. Up to
2.6 the image declared `/config` as a volume, so Docker put a forgotten mount in an anonymous
volume and this warning could not appear; `docker cp remotebackups:/config ./config` on the
old container copies that configuration out.

**`No config.yaml found; wrote a commented example`**
Normal on the first start. Put your folders in place of the file's line `folders: []`; no
restart needed.

## The Remote card says no

**`the remote host key changed or is unknown under the current policy`**
With `tofu`, the destination's host key differs from the one pinned in
`/config/ssh/known_hosts`; with `strict`, the host is not in that file yet. If the
destination was reinstalled, delete its line from the file. If it was not, find out why
before trusting the new key.

**`REMOTE_HOST is required to pin a host key (SSH_HOST_KEY)`**
`SSH_HOST_KEY` is set but the host is not. Set `REMOTE_HOST`, or drop `SSH_HOST_KEY`.

**`ssh: connect to host ... port 22: Connection refused`** or **`No route to host`**
The address or port is wrong, SSH is not enabled on the destination, or a firewall is in
the way. With Tailscale, check that both nodes are online in the admin console and that an
ACL allows port 22.

**`no answer from ... within 20s`**
The host does not answer at all: asleep, off, or the name does not resolve from inside the
container. A sleeping NAS is normal; the card comes back when it does.

**`Permission denied (publickey)`**
The destination refused the key. Check that the public half is in the right user's
`authorized_keys`, that `REMOTE_USER` is that user, and that the user may log in over SSH at
all (Synology allows only administrators by default; TrueNAS needs *SSH* allowed for the
user). The exact login can be tried by hand with the generated configuration:
`docker exec -it remotebackups ssh -F /run/remotebackups/ssh/config user@host 'echo ok'`.

## Runs

**`rsync exit 23: partial transfer due to error`**
Some files were not transferred; the lines above it in the log say which and why. The usual
causes: files the container cannot read, and attributes the destination refuses to set, such
as permissions on a share whose ACLs forbid it, or the extended attribute of `ownership:
fake-super` on a file system without user extended attributes. The run is marked
*completed with errors*, or *failed* when every folder failed; everything else was copied.

**`files vanished while they were copied, in both tries (rsync exit 24)`** (a warning)
The folder changes while it is read: a download folder, a mail store, a database. rsync
lists each file as `file has vanished`. The folder was already tried a second time, and
everything that was there was copied, so it is a warning and the run still counts as
completed; the next run takes what is there then. If it is the same files every night,
leave them out with `excludes:`, or copy a snapshot of the folder instead of the live one.

**Runs through `rrsync` fail for files that already exist at the destination**
Check the destination's rsync version: 3.5.0 and 3.5.1 have this bug in `rrsync`, and 3.5.2
fixes it. See [[Destinations]].

**`rrsync error: Another instance of rrsync is already accessing this directory.`** in a run's log
Another transfer is using the folder of the key's line at that moment: a second machine that
sends into the same folder, or another program. Give each sending machine its own folder and
its own key line, or add `-no-lock` to the line; see [[Destinations]].

**`rsync exit 255: ssh could not connect or authenticate`**
The same causes as a red Remote card; the ssh message is in the log just above. The Remote
card and **Check now** show it in one line.

**`rsync exit 11: error in file I/O`**
Usually the destination directory cannot be created or written: the parent does not exist,
or the backup user has no write permission there. Check the path and the dataset or folder
permissions on the destination.

**`rsync exit 30: timeout in data send/receive`**
A scheduled run's `--timeout` (`schedule.rsync_timeout`) fired: no data moved for that long.
The destination went to sleep mid-run or the link dropped. The next run resumes.

**`rsync exit 12: error in rsync protocol data stream`**
Often the destination ran out of space, or the remote rsync died. The lines above say which.

**`internal error: ...`** as a folder's note or a run's reason
Something the tool did not expect. In one folder it fails that folder, and the others are
still copied. With an `[Errno ...]` in it, the system refused something, such as reading a
source on a network mount that is gone: look at that mount first. Otherwise it is a bug. The
container's log has the whole error, from a line that starts with `Run ... crashed`: that is
what a report needs.

**`source directory not found inside the container`**
The folder's `source:` does not exist in the container: the bind mount is missing or its
host path is wrong. The Folders card shows a *source missing* chip for it.

**`source directory is empty inside the container; --delete would empty the backup, so rsync was not started`**
A run that would really delete, which is one with `--delete` or any run of a folder with
`mirror: true`, but not a dry run, found the folder's source empty. Usually the bind mount's host path is
wrong or the disk behind it is not mounted, so Docker created an empty directory; fix the
mount. If the folder really is empty and its backup should be emptied too, delete the
files on the destination by hand. The same check is made again before the second try of a
folder whose files vanished; the message then starts with "files vanished while they were
copied, and then:".

**`run ... is already active`** (409) and **`Scheduled run skipped: run ... is still active`**
One run at a time. Wait for it or press Stop.

**`another process holds the run lock; is run-once active?`**
A `run-once` from the CLI is in progress. The lock is a file lock, so a finished or killed
process always releases it.

**`Not started: another run is active (the service's or another run-once)`**
`run-once` found a run in progress and did nothing; wait for that run, or stop it.

**`Scheduler cannot read the configuration, retrying every minute: ...`** and **`Scheduled run skipped, the configuration is invalid: ...`**
`config.yaml` was edited into an invalid state while the container runs. The page shows the
same message in a red bar at the top until the file is fixed. The rest of the line
names the problem, as in `Configuration problems:` above; fix the file and the log says
`Scheduler can read the configuration again`. A manual run meanwhile answers 400 with
`configuration is invalid: ...`.

**`Scheduled run skipped: the schedule is paused from the UI`** or **`every folder is paused from the UI`**
Expected while the pause lasts. Resume the schedule or the folders, or restart the
container, which forgets every pause. If it goes on past the next runs, the container turns
unhealthy.

**`Scheduled run skipped: no folder is enabled in config.yaml`**
There is a schedule and nothing to copy. Normal on a new container; on one that has copied
before, look at `config.yaml`: its folders are gone or all have `enabled: false`.

**`The scheduler hit an unexpected error; trying every minute`**
A bug, or something in the system that failed; the lines under it say what. The schedule
goes on, and a run that was due is tried again every minute.

**`The run goes on, but its log cannot be written: ...`** and **`The run history cannot be written and is kept in memory: ...`**
The disk under `/config` is full or read-only. The copies go on; the log misses lines, and
the run's record waits in memory. Make room, or lower `history.keep_days`, then start a run,
a dry run will do: it writes the waiting records too (`The run history can be written
again`). A restart before that loses them. `Old runs cannot be deleted: ...` and `The log of
run ... cannot be closed: ...` have the same cause.

**`unknown or disabled folder(s)`** (400)
A `folders` name in `POST /api/runs` or `run-once --folder` does not match an enabled,
unpaused folder. Names are the `name:` in `config.yaml`, which defaults to the last part of
`source`.

**The run says *aborted*, `Run aborted: the application stopped while this run was in progress`**
The container was killed without the chance to cancel the run (SIGKILL, a host crash). The
record is closed at the next start. `--partial` kept what was transferred; the next run
resumes. After a night with a full disk it can also be a run that ended well and whose record
could not be written before the restart.

**`Log cap reached; further rsync output is counted but not stored`**
A single run produced more than `history.max_log_bytes` of rsync output, typically `-v`
listing millions of files. Raise the cap, or drop `-v` from `rsync.options` and read the
`--stats` summary instead.

## Signing in

The login page says in one sentence why a sign-in failed; the container log has the detail
in a line that starts with `Sign-in refused: via=provider`.

**`environment: the sign-in needs OIDC_ISSUER, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, WEB_PUBLIC_URL together`** (exit 2)
Only some of the four are set; the line names the missing ones. Set all, or none.

**`reason=invalid_request: The request is otherwise malformed`**
The provider refused the request. With Authentik, its own log says why; the usual cause is
a provider without the *Authorization Code* grant type, as one created through its API has.

**`reason=mismatching_issuer`**, or the login page says the provider did not answer as expected
`OIDC_ISSUER` is not the `issuer` of the provider's discovery document. Open
`<OIDC_ISSUER>.well-known/openid-configuration` and copy `issuer` exactly; Authentik's ends
with a slash. `ConnectError` or `HTTPStatusError` in the log line instead means the
container cannot reach that address: it must resolve and answer from inside the container.

**`reason=the provider signs ID tokens with the client secret (HS256)`** or **`reason=invalid_key_type: Algorithm 'HS256' requires 'oct' key`**
The provider has no signing key. In Authentik, select a certificate as the provider's
*Signing Key*, then restart this container.

**`reason=invalid_grant`** or **`invalid_client`**
The provider refused the code or the client: a wrong `OIDC_CLIENT_SECRET` (a
`FILE__OIDC_CLIENT_SECRET` whose file holds more than the secret), or a redirect URI that is
not exactly `<WEB_PUBLIC_URL>/login/callback` on the provider's side.

**`reason=mismatching_state`**
The way back arrived in a browser that did not start the sign-in, or more than an hour
later, or cookies are blocked for the page. Start again from the page.

**`reason=invalid_claim` or `bad_signature` or `expired_token`**
The ID token failed a check. `iss`: see the issuer above. `expired_token` with a healthy
provider: the clock of one of the two machines is off by more than two minutes.

**`reason=not a member of group ...`**
`OIDC_GROUP` names a group the person is not in, or the provider sends no `groups` claim:
with Authentik it comes with the `profile` scope.

**`the read-only token only opens GET /api/status and /api/pool_status`** (403)
`WEB_READ_TOKEN` was sent to another call. Use `WEB_TOKEN` for a script that needs more.

**Everyone is signed out after a restart**
Expected without `WEB_SESSION_SECRET`; see [[Networking]].

## Changing the settings from the page

**`environment: WEB_EDIT_CONFIG needs a login: set WEB_TOKEN or the sign-in first`** (exit 2)
The page may not change `config.yaml` for whoever reaches it. Set `WEB_TOKEN`, or the four
variables of the sign-in, or take `WEB_EDIT_CONFIG` out. To edit with no login at all, set
`WEB_EDIT_WITHOUT_LOGIN=true`, and read [[Networking]] about who can reach the page then.

**`environment: WEB_EDIT_WITHOUT_LOGIN is set, and so is a login: take one of them out`** (exit 2)
The two contradict each other. It is refused so that a login whose line goes missing one day
does not leave the editor open.

**`the settings were not saved: ...`** (422)
The file the save would write is one the start would refuse. Each line names its key, as at
start; `config.yaml` is as it was. Correct the field and save again.

**`schedule.unhealthy_after_hours: is not a number`**
A number field holds something else, such as `2-6`. Nothing was sent; correct the field.

**`config.yaml changed since this was loaded, so nothing was saved`** (409)
Somebody changed the file while the form was open, by hand or from another browser. The page
has read the file again: the fields you had changed are kept as you typed them, and all the
others now show the file as it is. Look at them and save again. A save writes only the
fields you touched, so what the other person changed stays. A script that calls
`PUT /api/settings` reads the same refusal as `config.yaml changed since this form was
loaded, so nothing was saved; load the settings again and repeat your change`.

**`config.yaml was not written: Permission denied: ...; the folder mounted at /config must belong to root`** (500)
The folder mounted at `/config` does not belong to root, so root in the container, which has
no capability to write another user's files, cannot write into it. The line of the start
that fixes it is in [[Installation]]: `sudo chown root: config`. With another reason after
the colon, such as `No space left on device`, the message is the system's own word for why
the write failed. `config.yaml` is as it was in every case.

**My comments in `config.yaml` are gone**
A save from the page rewrites the file. The file as it was before the last save is beside
it, `config.yaml.bak`; before the first save from the page, that is your own file with its
comments. Copy it somewhere if you want to keep it: the next save replaces it.

## Health

**The container is unhealthy; `/healthz` says `the copies have stopped: the last good run ended ...`**
A scheduled run did not end well in time: it failed, it ended with errors, or it never
started. The Runs card says which; the rest of the reason names what keeps runs from
starting: a paused schedule, every folder paused, no enabled folder, or an invalid
`config.yaml`. The container is healthy again after the next good run, one started
by hand included. `schedule.unhealthy_after_hours` sets the time, and `0` switches the
check off; [[Operations]] has the rule.

**`no good run since ...`**
The same, when the history holds no good run at all: the time then counts from the start of
the container, or from the last change of `schedule.cron`.

## The UI

**`cross-site request refused`** or **`state changes need Content-Type: application/json`**
The page's own buttons never hit this. Behind a reverse proxy that rewrites `Host`, the
proxy must add `X-Forwarded-Host`; see [[Networking]]. From a script, send
`Content-Type: application/json`.

**`no check while a run is going: the run itself shows whether the destination answers`** (409)
**Check now** is greyed during a run, and `POST /api/remote/check` answers this. A key limited
by `rrsync` refuses the check command while a transfer holds its lock, so a check during the
tool's own run said "no" although the run worked. The card keeps what it knew before the run.

**`cannot pause or resume folders while a run is active`** (409)
Pauses apply to the next run only, so the UI refuses them during one.

**`folder ... is disabled in config.yaml; edit the file`** (400)
A folder with `enabled: false` has no Run or Pause button. The switch is `enabled` in the
file, or the folder's **Edit** dialog when the page may change the settings.

**`there is no schedule to pause; schedule.cron is not set`** (400)
`PUT /api/schedule` with scheduled runs disabled. Set `schedule.cron` in `config.yaml`; the
UI hides **Pause schedule** while there is no schedule.

**`cannot clear history while a run is active`** (409)
**Clear history** waits for the run to end. Stop it first or try again afterwards.

**`no run is active`** (404)
`POST /api/runs/current/cancel` when nothing is running, usually a Stop that arrived just after
the run finished. Nothing to do.

**The log shows nothing until the run ends**
A reverse proxy is buffering the event stream. The application asks it not to
(`X-Accel-Buffering: no`); if the proxy ignores that, turn buffering off for the location.

**Dates look wrong**
The page follows `ui.locale` and `ui.clock`; timestamps inside the log follow the
container's `TZ`.

## The TrueNAS card

**`Failed to connect to TrueNAS: ...`**
The NAS is off, asleep, or `TRUENAS_HOST` is not where its web UI answers. The card comes
back on its own; a certificate error means `TRUENAS_VERIFY_TLS=true` with a self-signed
certificate.

**`API key rejected`** or **`API key rejected for user ... (AUTH_ERR)`**
The key is wrong or was revoked. If it came from `FILE__TRUENAS_API_KEY`, check the file
has only the key. With `TRUENAS_USERNAME` set, it must be the user that owns the key; on
TrueNAS older than 25.04, which does not know that login, leave `TRUENAS_USERNAME` unset.

**`DDP handshake rejected: ...`**
Something answered at `wss://<TRUENAS_HOST>/websocket` but not as the TrueNAS API. Point
`TRUENAS_HOST` at the NAS's web UI address, with `:port` when it is not on 443.

**`DDP method ... failed: ...`**
The NAS refused one of the calls the card makes (`alert.list`, `pool.query`,
`pool.dataset.query`); the rest of the line is TrueNAS's own error. Check the API key's user
may read pools, datasets and alerts.

## The Tailscale sidecar

**remotebackups never starts, the sidecar is unhealthy**
The sidecar did not join the tailnet: an expired or single-use `TS_AUTHKEY` on a fresh state
volume, or no `/dev/net/tun`. `docker logs remotebackups-tailscale` says which. Once the
state volume holds an identity the key is no longer needed.

## rsync exit codes

As the run's folder table explains them. A folder interrupted by Stop ends with 255 (its ssh
went first) or 20 (rsync's own code for being signalled), and is marked *cancelled*, not
failed. A negative code means the process itself was killed by that signal: `-9` is the
SIGKILL sent when rsync has not gone ten seconds after Stop.

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | syntax or usage error |
| 2 | protocol incompatibility |
| 3 | errors selecting input/output files or dirs |
| 4 | requested action not supported |
| 5 | error starting client-server protocol |
| 6 | daemon unable to append to log-file |
| 10 | error in socket I/O |
| 11 | error in file I/O |
| 12 | error in rsync protocol data stream |
| 13 | errors with program diagnostics |
| 14 | error in IPC code |
| 20 | received SIGUSR1 or SIGINT |
| 21 | some error returned by waitpid() |
| 22 | error allocating core memory buffers |
| 23 | partial transfer due to error |
| 24 | partial transfer due to vanished source files |
| 25 | the --max-delete limit stopped deletions |
| 30 | timeout in data send/receive |
| 35 | timeout waiting for daemon connection |
| 255 | ssh could not connect or authenticate |

23 means data moved and some files did not; the run is *completed with errors* (or
*failed* when every folder failed) and the log lists them. 24 means files were gone when
rsync came to read them: the folder is tried once more, and if it ends the same way it is a
*warning*, which fails neither the folder nor the run.
