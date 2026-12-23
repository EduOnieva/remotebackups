# Destinations

Anything with `sshd` and `rsync` can receive the backups. The destination user needs the
public key in its `authorized_keys` and write permission on every destination folder; it
does not need to be root, and it is better when it is not.

## A place of its own for every folder and every machine

Two folders whose backups lie in the same place, or one inside the other, delete each
other's files as soon as one of them runs with `--delete` or is a mirror. Within one
`config.yaml` such a pair is refused. The tool cannot see what other machines do, so with
several of them give each its own top folder on the destination:

```
/mnt/tank/backup/machine-a/documents
/mnt/tank/backup/machine-a/photos
/mnt/tank/backup/machine-b/documents
```

A key that is limited to its machine's folder makes sure of it: see *Limiting the key with
rrsync* below.

## Why the user is not root, and what that means

A user that is not root cannot give the files it writes another owner: rsync's manual says
it then leaves them owned by that user, and keeps only the groups that user belongs to. So
`rsync.ownership` defaults to `off`, which adds `--no-owner --no-group`: files on the
destination belong to the backup user, permissions and timestamps are kept. `preserve` keeps
owners when the destination user is root.

## Keeping owners with a destination user that is not root

A folder that holds files of several owners, such as one folder per service, comes back
from a plain backup owned by whoever restores it. `ownership: fake-super` keeps the owners
without root on the destination: rsync there stores each file's owner, group and full mode
in an extended attribute, `user.rsync.%stat`, and hands them back to a restore that asks for
it (see [[Operations]]). It adds `--numeric-ids -M--fake-super`: numeric ids because the
user names inside the container are Alpine's, not your server's, and `-M` because only the
destination's rsync stores the attribute.

- **What it needs:** a destination file system where the backup user may write user extended
  attributes. ext4 and ZFS do; a share mounted from elsewhere may not.
- **What you see:** on the destination every file still belongs to the backup user; only
  rsync with `--fake-super` reads the stored owners. `getfattr -d -m - file` shows the
  attribute, for example `user.rsync.%stat="100600 0,0 2010:2010"`: mode, device, uid:gid.
- **Switching it on** for a backup that already exists sends attributes, not data: the
  first run lists every file as changed in its attributes only.
- **The careful way in:** set `ownership: fake-super` on one small folder first, run it,
  look at the attribute on the destination, then set it under `rsync:` for all.

```yaml
rsync:
  ownership: fake-super      # every folder
folders:
  - source: /data/config
    destination: /mnt/tank/backup/config
    ownership: fake-super    # or one folder only, while the rest stays off
```

## TrueNAS SCALE

1. **SSH service.** *System → Services*, enable *SSH* and set it to start automatically.
   Leave password login off; the key is enough.
2. **User.** *Credentials → Users → Add*. Give the user a home directory on a dataset (for
   example `/mnt/tank/home/backup`), tick *SSH password login enabled* only if you intend to
   use `SSH_PASSWORD`, and paste the public key (`~/.ssh/remotebackups.pub`) into *Authorized
   Keys*. The user needs a real shell, not `nologin`: rsync runs through it.
3. **Destination dataset.** Create a dataset for the backups, for example `tank/backup`,
   and give the user write permission on it: *Datasets → Edit permissions*, owner or an ACL
   entry with *Modify*. Each `destination:` in `config.yaml` is a path under it,
   `/mnt/tank/backup/documents`; rsync creates the last directory itself.
4. **Try it** from the server that will run the container:

   ```bash
   ssh -i ~/.ssh/remotebackups backup@192.168.1.20 'mkdir -p /mnt/tank/backup/test && ls -ld /mnt/tank/backup/test'
   ```

5. **The TrueNAS card** needs an API key. Create one for the same or any user (*Credentials →
   Users → the user → API Keys* on current releases, the user menu's *API Keys* on older
   ones), and pass it as `FILE__TRUENAS_API_KEY` as shown in [[Installation]]. On TrueNAS
   25.04 and later also set `TRUENAS_USERNAME` to the user that owns the key: the card then
   logs in with `auth.login_ex`, the method TrueNAS keeps, instead of
   `auth.login_with_api_key`, which it plans to remove in release 28. The card then
   shows each pool's usage, health and last scrub plus the current alerts, and
   `/api/pool_status` carries the space left per pool for dashboards: the root dataset's
   `available`, in decimal TB (ZFS's own `T` is TiB, so `zfs list` shows smaller numbers). The NAS is asked at
   most every `truenas.cache_seconds`.

   The certificate of a home NAS is usually self-signed, so `TRUENAS_VERIFY_TLS` defaults to
   `false`. If you have a real certificate, set it to `true`.

   `truenas.pool_aliases` in `config.yaml`, such as `{tank: disk-0, vault: disk-1}`,
   renames pools in the card and the API, so dashboards keep their keys when a pool is
   rebuilt under another name. It is the one TrueNAS setting of the file; the connection is
   in the environment.

A sleeping or rebooting NAS is normal. The Remote card says "no" with the ssh message, the
TrueNAS card says it could not connect, and both come back on their own; nothing is logged
as an error.

## Synology DSM

1. *Control Panel → Terminal & SNMP*: enable SSH.
2. *Control Panel → File Services → rsync*: enable the rsync service.
3. *Control Panel → User & Group*: create the user. DSM only lets members of the
   `administrators` group log in over SSH, so either add the user to that group or back up
   as an administrator you create for this purpose.
4. *Control Panel → User & Group → Advanced*: enable the user home service, then put the
   public key in `/volume1/homes/<user>/.ssh/authorized_keys` with the home directory at
   mode 755, `.ssh` at 700 and the file at 600. DSM ignores the key when these are looser.
5. Give the user write permission on the shared folder that receives the backups and use
   `/volume1/<shared folder>/<name>` as `destination:`.

## A plain Linux host

```bash
sudo adduser --disabled-password backup
sudo apt install rsync openssh-server          # or the distribution's equivalent
sudo install -d -m 700 -o backup -g backup /home/backup/.ssh
echo 'ssh-ed25519 AAAA... remotebackups' | sudo tee /home/backup/.ssh/authorized_keys
sudo chown backup:backup /home/backup/.ssh/authorized_keys && sudo chmod 600 /home/backup/.ssh/authorized_keys
sudo install -d -o backup -g backup /srv/backup
```

`destination: /srv/backup/documents` and so on. To limit what the key can do, see the next
section.

## Limiting the key with rrsync

`rrsync`, which ships with rsync, makes a key good for rsync into one folder and nothing
else: no shell, no other path. Put it in front of the key's line in `authorized_keys`:

```
command="rrsync -wo /srv/backup/machine-a",restrict ssh-ed25519 AAAA... machine-a
```

- **`-wo`, write only:** the key can send but never read back, so a stolen key cannot copy
  the backup out. A restore then needs another key or login; see [[Operations]].
- **`-no-del`:** add it when the destination must never lose a file. A run with the
  `--delete` toggle then fails with "option --delete has been disabled on this server"
  instead of deleting; without it, `-wo` still lets `--delete` remove files. Do not combine
  it with a folder that has `mirror: true`: every run of that folder would fail the same way.
- **`-no-lock`:** `rrsync` lets one transfer at a time into the key's folder. It takes a
  lock on that folder, and whatever else comes in through the same line meanwhile is
  refused with "Another instance of rrsync is already accessing this directory". For one
  machine that sends one folder at a time, which is what this tool does, the lock is never
  in the way. Add `-no-lock` when several machines send into the same folder, or when
  another program checks the login during a transfer. (rsync's manual calls the lock
  "per-user"; its script locks the folder named in the key's line.)
- **What `destination:` means:** a leading slash is the limited folder's top, so
  `destination: /config` lands in `/srv/backup/machine-a/config`. Paths with `..` are
  refused.
- **Several machines, one account:** give each sending machine its own key line, each with
  its own folder, so none can write into another's backup.

**Check now** logs in and runs `true`. `rrsync` older than 3.4.1 refuses that command after
the login; the Remote card then says "login works; the key is limited to rsync by rrsync"
instead of a failure. While another transfer holds the lock, `rrsync` of any version refuses
it; the card then says "login works; rrsync is busy with another transfer". During the
tool's own run there is no check at all, so its own transfer never meets its own check.

Mind the destination's rsync version. rsync 3.5.0 (August 2026) hardened `rrsync` after
CVE-2026-53783, and 3.5.2 (November 2026) fixed "uploads through `rrsync` when the
destination file already exists": with 3.5.0 or 3.5.1 on the destination, a run can fail for
every file that is already there, that is, on every run after the first.

## A second server at a friend's place

The same as a plain Linux host, reached through Tailscale: see [[Networking]]. Set
`REMOTE_HOST` to the machine's MagicDNS name or tailnet IP, and consider `--bwlimit` in
`rsync.extra_options` so the first full copy does not saturate either uplink.

## Checking the login from inside the container

The ssh configuration the runs use is generated under `/run/remotebackups/ssh/config`, so
the exact same login can be tried by hand:

```bash
docker exec -it remotebackups ssh -F /run/remotebackups/ssh/config backup@192.168.1.20 'echo ok'
```

The UI's **Check now** button does the same and shows the last line of ssh's error output.
