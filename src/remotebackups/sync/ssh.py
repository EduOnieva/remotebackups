"""SSH credentials and options for the remote host.

Everything rsync's ssh needs is written to one ssh_config under the runtime directory,
so the same file can be used by hand for debugging: `ssh -F /run/remotebackups/ssh/config host`.
"""

import asyncio
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from remotebackups.config.schema import RemoteConfig
from remotebackups.paths import ConfigPaths

logger = logging.getLogger(__name__)

HOST_KEY_CHANGED = re.compile(
    r"REMOTE HOST IDENTIFICATION HAS CHANGED|Host key verification failed"
)
# What rrsync before 3.4.1 answers to the probe's `true`, in its Python and its older Perl form
RRSYNC_REFUSAL = "SSH_ORIGINAL_COMMAND"
# What rrsync of any version answers while another transfer holds the lock on the key's folder
RRSYNC_BUSY = "already accessing this directory"
# ssh's own failures (network, host key, login) end with 255; any other code is the remote's
SSH_FAILURE = 255


class SshSetupError(Exception):
    """A credential problem a human must fix; the message says how."""


@dataclass(frozen=True)
class SshRuntime:
    """What a run needs: the generated config and the secret, if any, for sshpass."""

    config_path: Path
    password: str | None

    @property
    def command(self) -> list[str]:
        return ["ssh", "-F", str(self.config_path)]


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    message: str


class SshSetup:
    def __init__(self, paths: ConfigPaths, remote: RemoteConfig) -> None:
        self._paths = paths
        self._remote = remote

    @property
    def password(self) -> str | None:
        return self._remote.password.get_secret_value() if self._remote.password else None

    def resolve_key(self) -> Path | None:
        """The private key to use, or None when password auth is configured instead.

        Without SSH_KEY the key is expected at the secrets mount point, which is outside
        /config so that mounting it never leaves a placeholder file on the host.
        """
        if self._remote.ssh_key:
            candidate = Path(self._remote.ssh_key)
            if not candidate.is_absolute():
                candidate = self._paths.secrets_dir / candidate
            if not candidate.is_file():
                raise SshSetupError(f"SSH key not found: {candidate}")
            return candidate
        default = self._paths.default_ssh_key
        if default.is_file():
            return default
        if self.password is not None:
            return None
        raise SshSetupError(
            f"No SSH key at {default} and no SSH_PASSWORD set; mount your private key there "
            "read-only or point SSH_KEY at it"
        )

    def check_key(self, key: Path) -> None:
        """Fail early on a passphrase-protected or malformed key, before any run tries it."""
        result = subprocess.run(
            ["ssh-keygen", "-y", "-P", "", "-f", str(key)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise SshSetupError(
                f"SSH key {key} cannot be used non-interactively "
                f"(passphrase-protected or invalid): {detail}"
            )

    def prepare(self) -> SshRuntime:
        """Copy the key with safe permissions and write the ssh_config for this configuration."""
        key = self.resolve_key()
        runtime_key: Path | None = None
        if key is not None:
            runtime_key = self._paths.runtime_ssh_dir / "key"
            # Bind-mounted keys often arrive world-readable or with another owner; ssh refuses
            # them, so every check and every run uses this private copy instead
            _replace_private(runtime_key, key.read_bytes())
            self.check_key(runtime_key)
        if not self._paths.known_hosts.exists():
            self._paths.known_hosts.touch(mode=0o600)
        if self._remote.host_key:
            self._pin_host_key(self._remote.host_key)

        config_path = self._paths.runtime_ssh_dir / "config"
        _replace_private(config_path, self._render_config(runtime_key).encode("utf-8"))
        return SshRuntime(config_path=config_path, password=self.password)

    async def probe(self, runtime: SshRuntime, timeout_seconds: float = 20) -> ProbeResult:
        """Can we log in right now? Used at startup and shown in the UI, never fatal.

        A key limited by rrsync older than 3.4.1 refuses `true` after a good login, and one of
        any version refuses it while another transfer holds its lock; both count as reachable,
        with a message that says so.
        """
        missing = [
            variable
            for key, variable in (("host", "REMOTE_HOST"), ("user", "REMOTE_USER"))
            if getattr(self._remote, key) is None
        ]
        if missing:
            return ProbeResult(False, " and ".join(missing) + " not set")
        argv = [*runtime.command, f"{self._remote.user}@{self._remote.host}", "true"]
        env = minimal_env()
        if runtime.password is not None:
            argv = ["sshpass", "-e", *argv]
            env["SSHPASS"] = runtime.password
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            return ProbeResult(False, f"could not start ssh: {exc}")
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout_seconds)
        except TimeoutError:
            await _kill(process)
            return ProbeResult(
                False, f"no answer from {self._remote.host} within {timeout_seconds:.0f}s"
            )
        except asyncio.CancelledError:
            # Shutdown while probing: do not leave an ssh child behind
            await _kill(process)
            raise
        if process.returncode == 0:
            return ProbeResult(True, "ok")
        detail = stderr.decode("utf-8", "replace").strip().splitlines()
        if process.returncode != SSH_FAILURE:
            if any(RRSYNC_REFUSAL in line for line in detail):
                return ProbeResult(True, "login works; the key is limited to rsync by rrsync")
            if any(RRSYNC_BUSY in line for line in detail):
                return ProbeResult(True, "login works; rrsync is busy with another transfer")
        return ProbeResult(False, explain_ssh_failure(detail, self._paths.known_hosts))

    def _render_config(self, key: Path | None) -> str:
        lines = [
            "# Generated by remotebackups at startup; edit config.yaml or the environment instead",
            "Host *",
            f"  Port {self._remote.port}",
            f"  User {self._remote.user}",
            f"  StrictHostKeyChecking {self._remote.host_key_policy.ssh_value}",
            f"  UserKnownHostsFile {self._paths.known_hosts}",
            "  HashKnownHosts no",
            "  ConnectTimeout 10",
            "  ServerAliveInterval 30",
            "  ServerAliveCountMax 3",
            "  LogLevel ERROR",
        ]
        if key is not None:
            lines += [
                f"  IdentityFile {key}",
                "  IdentitiesOnly yes",
                "  PasswordAuthentication no",
                "  BatchMode yes",
            ]
        else:
            # sshpass answers the prompt, so BatchMode stays off and keys are not tried first
            lines += [
                "  PubkeyAuthentication no",
                "  PasswordAuthentication yes",
                "  NumberOfPasswordPrompts 1",
            ]
        return "\n".join(lines) + "\n"

    def _pin_host_key(self, host_key: str) -> None:
        host = self._remote.host
        if host is None:
            raise SshSetupError("REMOTE_HOST is required to pin a host key (SSH_HOST_KEY)")
        marker = f"[{host}]:{self._remote.port}" if self._remote.port != 22 else host
        line = f"{marker} {host_key.strip()}\n"
        existing = self._paths.known_hosts.read_text(encoding="utf-8")
        if line not in existing:
            kept = [entry for entry in existing.splitlines() if not entry.startswith(marker + " ")]
            content = "\n".join([*kept, line.rstrip("\n")]) + "\n"
            _replace_private(self._paths.known_hosts, content.encode("utf-8"))


def explain_ssh_failure(stderr_lines: list[str], known_hosts: Path) -> str:
    """One sentence for a human, with the fix when the cause is a changed host key."""
    text = "\n".join(stderr_lines)
    if HOST_KEY_CHANGED.search(text):
        return (
            "the remote host key changed or is unknown under the current policy; "
            f"if the server was reinstalled, delete its line from {known_hosts}"
        )
    meaningful = [line for line in stderr_lines if line.strip()]
    return meaningful[-1] if meaningful else "ssh exited with an error and no message"


def _replace_private(path: Path, content: bytes) -> None:
    """Swap the file in atomically with mode 0600.

    The probe rewrites these files every few minutes while a run may be spawning an ssh per
    folder; a truncate-then-write could hand that ssh a half-written key or config. The
    temporary name is a new one each time, since the probe and a run may meet right here.
    """
    handle, name = tempfile.mkstemp(prefix=f"{path.name}.", dir=path.parent)  # created 0600
    tmp = Path(name)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
        tmp.replace(path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


async def _kill(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.kill()
        await process.wait()


def minimal_env() -> dict[str, str]:
    """Children get only what ssh and rsync need, not the application's secrets."""
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
    for name in ("HOME", "TZ", "LANG", "LC_ALL"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env
