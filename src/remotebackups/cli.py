"""Command-line entry point.

`run` is what the container executes; the other subcommands help configure and debug it.
"""

import argparse
import asyncio
import os
import signal
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence

from pydantic import ValidationError

from remotebackups import __version__
from remotebackups.app import Application, WebStartError
from remotebackups.clock import SystemClock
from remotebackups.config import ConfigError, EnvSettings, dump_config, load_config
from remotebackups.config.env import SECRET_FIELDS
from remotebackups.config.loader import EXAMPLE_TEXT, ensure_config_files, format_validation_errors
from remotebackups.logging_setup import configure_logging
from remotebackups.paths import ConfigPaths
from remotebackups.sync import (
    DeleteNotAllowedError,
    RunHistory,
    RunOptions,
    RunOutcome,
    RunTrigger,
    SyncEngine,
    UnknownFolderError,
    dry_run_counts,
    try_run_lock,
)

EXIT_RUN_NOT_CLEAN = 1
EXIT_CONFIG_ERROR = 2
EXIT_START_ERROR = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="remotebackups",
        description="Scheduled rsync backups of home-server folders to another host.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser(
        "run", help="serve: scheduler, web UI and manual runs (the container default)"
    )
    commands.add_parser("check-config", help="validate the configuration and summarise it")
    show = commands.add_parser("print-config", help="print the effective configuration as YAML")
    show.add_argument("--redact", action="store_true", help="mask secrets")
    commands.add_parser("print-example-config", help="print the commented example config.yaml")
    commands.add_parser("healthcheck", help="exit 0 when the local web server reports healthy")
    once = commands.add_parser("run-once", help="run one backup now in the foreground and exit")
    once.add_argument("--delete", action="store_true", help="pass --delete to rsync")
    once.add_argument(
        "--dry-run", action="store_true", help="pass --dry-run to rsync: report, transfer nothing"
    )
    once.add_argument(
        "--folder", action="append", dest="folders", metavar="NAME", help="only this folder"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command is None:
        build_parser().print_help()
        return 0
    if args.command == "print-example-config":
        print(EXAMPLE_TEXT, end="")
        return 0
    if args.command == "healthcheck":
        return healthcheck()

    try:
        env = EnvSettings()
    except ValueError as exc:
        # Field problems arrive wrapped; a FILE__ variable pointing nowhere is a bare ValueError
        problems = (
            format_validation_errors(exc, SECRET_FIELDS)
            if isinstance(exc, ValidationError)
            else [str(exc)]
        )
        # A rule that spans several variables has no field of its own to name, and may carry
        # one line for each variable it found
        lines = [line for p in problems for line in p.removeprefix("config: ").split("\n")]
        return _report(ConfigError([f"environment: {line}" for line in lines]))
    configure_logging(env.log_level)
    paths = ConfigPaths(
        config_dir=env.config_dir, runtime_dir=env.runtime_dir, secrets_dir=env.secrets_dir
    )
    try:
        paths.ensure()
        ensure_config_files(paths)
    except PermissionError as exc:
        print(_not_roots(paths, exc), file=sys.stderr)
        return EXIT_START_ERROR
    except OSError as exc:
        # A read-only container whose /config mount or runtime tmpfs is missing ends here
        print(
            f"Cannot start: cannot write {exc.filename} ({exc.strerror}); {paths.config_dir} "
            f"needs a mounted folder, and {paths.runtime_dir} a tmpfs in a read-only container",
            file=sys.stderr,
        )
        return EXIT_START_ERROR
    try:
        config = load_config(paths, env)
    except ConfigError as exc:
        return _report(exc)

    if args.command == "check-config":
        enabled = len(config.enabled_folders)
        paused = (
            f", {len(config.paused_folders)} paused from the UI" if config.paused_folders else ""
        )
        schedule = config.schedule.cron or "disabled"
        if config.schedule_paused:
            schedule += " (paused from the UI)"
        print(
            f"OK: {enabled} enabled folder(s) of {len(config.folders)}{paused}, "
            f"schedule {schedule}, "
            f"TrueNAS {'on' if config.truenas.is_enabled else 'off'}"
            + ("" if config.allow_delete else ", never deletes (ALLOW_DELETE=false)")
        )
        return 0
    if args.command == "print-config":
        print(dump_config(config, redact=args.redact), end="")
        return 0
    if args.command == "run":
        try:
            return asyncio.run(Application(env, paths).run())
        except ConfigError as exc:
            return _report(exc)
        except WebStartError as exc:
            print(f"Cannot start: {exc}", file=sys.stderr)
            return EXIT_START_ERROR
    options = RunOptions(delete=args.delete, dry_run=args.dry_run, folders=args.folders)
    return asyncio.run(_run_once(paths, env, options))


async def _run_once(paths: ConfigPaths, env: EnvSettings, options: RunOptions) -> int:
    clock = SystemClock()
    history = RunHistory(paths.runs_dir, clock)
    lock = try_run_lock(paths.runs_dir)
    if lock is None:
        print(
            "Not started: another run is active (the service's or another run-once); "
            "nothing was recorded",
            file=sys.stderr,
        )
        return EXIT_RUN_NOT_CLEAN
    with lock:
        history.reconcile_unfinished()
    # The engine takes the lock again for the run; losing it in between fails that run plainly
    engine = SyncEngine(lambda: load_config(paths, env), paths, history, clock)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: asyncio.ensure_future(engine.cancel("signal")))
    try:
        record = await engine.start(RunTrigger.MANUAL, options)
    except (UnknownFolderError, DeleteNotAllowedError) as exc:
        return _report(ConfigError([str(exc)]))
    print(f"Run {record.id} started; log: {history.log_path(record.id)}")
    finished = await engine.wait()
    assert finished is not None
    for folder in finished.folders:
        detail = f" ({folder.message})" if folder.message else ""
        print(f"  {folder.name}: {folder.status.value}{detail}")
    # Only when the run got as far as its folders: a total of zero after a run that never
    # started would read as "nothing would change"
    if finished.dry_run and any(folder.started_at for folder in finished.folders):
        for line in dry_run_counts(finished):
            print(line)
    print(f"Outcome: {finished.outcome.value}")
    return 0 if finished.outcome is RunOutcome.COMPLETED else EXIT_RUN_NOT_CLEAN


def healthcheck() -> int:
    """Ask the local web server whether it is healthy; honours WEB_HOST and WEB_PORT.

    The image's HEALTHCHECK asks the same with busybox wget, which costs far less per check.
    """
    port = os.environ.get("WEB_PORT", "8080")
    host = local_address(os.environ.get("WEB_HOST", "0.0.0.0"))
    # Docker hands the host's proxy settings to containers as http_proxy; a request to
    # ourselves must not leave through it
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{host}:{port}/healthz", timeout=4) as response:
            return 0 if response.status == 200 else 1
    except (urllib.error.URLError, OSError) as exc:
        print(f"unhealthy: {exc}", file=sys.stderr)
        return 1


def local_address(listen: str) -> str:
    """Where to reach a server listening on `listen`: loopback for "every address", in URL form."""
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(listen.strip(), listen.strip())
    return f"[{host}]" if ":" in host else host


def _not_roots(paths: ConfigPaths, exc: PermissionError) -> str:
    """What to say when the config folder cannot be written: the cause and the line that fixes it.

    Without DAC_OVERRIDE, root in the container writes only what belongs to root. The log
    alone must be enough: a backup tool that does not start after an update is a silent hole.
    """
    inside = " ".join(f"<config>/{d.name}" for d in (paths.runs_dir, paths.ssh_dir) if d.is_dir())
    fix = "sudo chown root: <config>" + (f" && sudo chown -R root: {inside}" if inside else "")
    return (
        f"Cannot start: cannot write {exc.filename} ({exc.strerror}). {paths.config_dir} and its "
        "runs/ and ssh/ must belong to root: the container runs without the capability to "
        "write other users' files (DAC_OVERRIDE). Fix it on the host, where <config> is the "
        f"folder mounted at {paths.config_dir}:\n  {fix}"
    )


def _report(error: ConfigError) -> int:
    print("Configuration problems:", file=sys.stderr)
    for problem in error.problems:
        print(f"  - {problem}", file=sys.stderr)
    return EXIT_CONFIG_ERROR
