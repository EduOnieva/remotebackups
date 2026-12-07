# Destinations

Anything with `sshd` and `rsync` can receive the backups. The destination user needs the
public key in its `authorized_keys` and write permission on every destination folder; it
does not need to be root, and it is better when it is not.

## Why the user is not root, and what that means

A user that is not root cannot change the owner or group of the files it writes. With
rsync's plain `-a` every run would end in "partial transfer due to error" (exit 23) after
copying everything, because the ownership step fails. That is why `rsync.preserve_ownership`
defaults to `false`, which adds `--no-owner --no-group`: files on the destination belong to
the backup user, permissions and timestamps are kept. Set `preserve_ownership: true` only
when the destination user is root and you want the original owners on the copy.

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
   ones), and pass it as `FILE__TRUENAS_API_KEY` as shown in [[Installation]]. The card then
   shows each pool's usage, health and last scrub plus the current alerts, and
   `/api/pool_status` carries the space left per pool for dashboards: the root dataset's
   `available`, in decimal TB (ZFS's own `T` is TiB, so `zfs list` shows smaller numbers). The NAS is asked at
   most every `truenas.cache_seconds`.

   The certificate of a home NAS is usually self-signed, so `TRUENAS_VERIFY_TLS` defaults to
   `false`. If you have a real certificate, set it to `true`.

   `TRUENAS_POOL_ALIASES=tank:disk-0,vault:disk-1` renames pools in the card and the API, so
   dashboards keep their keys when a pool is rebuilt under another name.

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
  instead of deleting; without it, `-wo` still lets `--delete` remove files.
- **What `destination:` means:** a leading slash is the limited folder's top, so
  `destination: /config` lands in `/srv/backup/machine-a/config`. Paths with `..` are
  refused.
- **Several machines, one account:** give each sending machine its own key line, each with
  its own folder, so none can write into another's backup.

**Check now** logs in and runs `true`. `rrsync` older than 3.4.1 refuses that command after
the login; the Remote card then says "login works; the key is limited to rsync by rrsync"
instead of a failure.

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
