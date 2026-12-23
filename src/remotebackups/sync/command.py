"""Turn a folder plus the run's choices into the exact rsync argv."""

import shlex
from dataclasses import dataclass, field

from remotebackups.config.schema import FolderConfig, Ownership, RemoteConfig, RsyncConfig
from remotebackups.sync.models import RunOptions

OWNERSHIP_FLAGS = {
    Ownership.OFF: ("--no-owner", "--no-group"),
    Ownership.PRESERVE: (),
    # The destination's rsync stores owner, group and mode in user.rsync.%stat; numeric ids
    # because the names inside the container are Alpine's, not the server's
    Ownership.FAKE_SUPER: ("--numeric-ids", "-M--fake-super"),
}


def deletes(folder: FolderConfig, options: RunOptions, allowed: bool = True) -> bool:
    """Whether this folder's rsync gets --delete in this run.

    The command and the empty-source guard both ask here, so the guard covers every run
    that can delete. `allowed` is the instance's lock (ALLOW_DELETE): false, and nothing ever
    deletes, whatever the folder or the run says.
    """
    return allowed and (folder.mirror or (options.delete and folder.allow_delete))


@dataclass(frozen=True)
class RsyncCommand:
    argv: list[str]
    # Added to a minimal environment; sshpass reads the password from SSHPASS
    env: dict[str, str] = field(default_factory=dict)

    def display(self) -> str:
        """The command as a shell line for the run log, never including the environment."""
        return shlex.join(self.argv)


class RsyncCommandBuilder:
    def __init__(
        self,
        rsync: RsyncConfig,
        remote: RemoteConfig,
        ssh_command: list[str],
        password: str | None = None,
        allow_delete: bool = True,
    ) -> None:
        self._rsync = rsync
        self._remote = remote
        self._ssh_command = ssh_command
        self._password = password
        self._allow_delete = allow_delete

    def build(self, folder: FolderConfig, options: RunOptions) -> RsyncCommand:
        argv: list[str] = []
        env: dict[str, str] = {}
        if self._password is not None:
            argv += ["sshpass", "-e"]
            env["SSHPASS"] = self._password

        argv.append("rsync")
        argv += self._rsync.options
        argv += OWNERSHIP_FLAGS[folder.ownership or self._rsync.ownership]
        if deletes(folder, options, self._allow_delete):
            argv.append("--delete")
        if options.dry_run:
            argv.append("--dry-run")
        if options.rsync_timeout:
            argv.append(f"--timeout={options.rsync_timeout}")
        argv += [f"--exclude={pattern}" for pattern in (*self._rsync.excludes, *folder.excludes)]
        argv += self._rsync.extra_options
        argv += folder.extra_options
        # rsync splits -e on whitespace itself, so the ssh command must not contain quoted spaces
        argv += ["-e", " ".join(self._ssh_command)]
        # Trailing slashes: copy the folder's contents into the destination, not the folder itself
        argv.append(f"{folder.source}/")
        argv.append(f"{self._remote.user}@{self._remote.url_host}:{folder.destination}/")
        return RsyncCommand(argv=argv, env=env)
