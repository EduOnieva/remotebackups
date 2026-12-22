import os
from pathlib import Path

import pytest

from remotebackups import __version__
from remotebackups.cli import local_address, main
from remotebackups.config.loader import EXAMPLE_TEXT
from remotebackups.config.paused import Pauses
from remotebackups.paths import ConfigPaths


def test_version_flag_prints_version_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])

    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"remotebackups {__version__}"


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "check-config" in capsys.readouterr().out


def test_print_example_config_needs_no_config_dir(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["print-example-config"]) == 0
    assert capsys.readouterr().out == EXAMPLE_TEXT


def test_check_config_on_a_fresh_dir_creates_the_file_and_passes(
    paths: ConfigPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check-config"]) == 0
    assert paths.config_file.exists()
    assert capsys.readouterr().out.strip() == (
        "OK: 0 enabled folder(s) of 0, schedule 30 2 * * 1, TrueNAS off"
    )


def test_check_config_counts_paused_folders(
    paths: ConfigPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    paths.config_file.write_text(
        "remote: {host: 10.0.0.9, user: backup}\n"
        "folders:\n"
        "  - {source: /data/docs, destination: /mnt/docs}\n"
        "  - {source: /data/music, destination: /mnt/music}\n"
    )
    store = Pauses(paths.pauses_file)
    store.set_folder("music", paused=True)
    store.set_schedule(paused=True)

    assert main(["check-config"]) == 0
    assert capsys.readouterr().out.strip() == (
        "OK: 1 enabled folder(s) of 2, 1 paused from the UI, "
        "schedule 30 2 * * 1 (paused from the UI), TrueNAS off"
    )


def test_check_config_reports_problems_on_stderr_with_exit_2(
    paths: ConfigPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    paths.config_file.write_text("folders:\n  - source: /data/x\n    destination: /mnt/x\n")

    assert main(["check-config"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Configuration problems:" in captured.err
    assert "remote.host and remote.user are required" in captured.err


def test_bad_environment_is_reported_the_same_way(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WEB_PORT", "99999")

    assert main(["check-config"]) == 2
    assert "environment: web_port:" in capsys.readouterr().err


def test_unreadable_file_variable_is_reported(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FILE__TRUENAS_API_KEY", "/nonexistent/key")

    assert main(["check-config"]) == 2
    assert (
        "environment: FILE__TRUENAS_API_KEY points to an unreadable file" in capsys.readouterr().err
    )


def test_print_config_redacts(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("REMOTE_HOST", "nas")
    monkeypatch.setenv("REMOTE_USER", "backup")
    monkeypatch.setenv("SSH_PASSWORD", "hunter2")

    assert main(["print-config", "--redact"]) == 0
    out = capsys.readouterr().out
    assert "host: nas" in out
    assert "hunter2" not in out


def test_run_reports_an_invalid_config_and_exits_2(
    paths: ConfigPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    paths.config_file.write_text("schedule: {cron: whenever}\n")

    assert main(["run"]) == 2
    assert "schedule.cron: is not a valid cron expression" in capsys.readouterr().err


def test_unwritable_config_dir_is_one_sentence_and_exit_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A regular file where the parent should be: creating the directory fails for any user
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    monkeypatch.setenv("CONFIG_DIR", str(blocker / "config"))
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "run"))

    assert main(["run"]) == 3
    assert capsys.readouterr().err == (
        f"Cannot start: cannot write {blocker / 'config'} (Not a directory); "
        f"{blocker / 'config'} needs a mounted folder, and {tmp_path / 'run'} a tmpfs in a "
        "read-only container\n"
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root with every capability writes anywhere")
@pytest.mark.parametrize(
    ("existing", "fix"),
    [
        ((), "sudo chown root: <config>"),
        (
            ("runs", "ssh"),
            "sudo chown root: <config> && sudo chown -R root: <config>/runs <config>/ssh",
        ),
    ],
    ids=["first-start", "after-earlier-starts"],
)
def test_a_config_dir_of_another_user_names_the_fix_and_exits_3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    existing: tuple[str, ...],
    fix: str,
) -> None:
    # What root without DAC_OVERRIDE meets in a folder of another user: no write permission
    config = tmp_path / "config"
    config.mkdir()
    for name in existing:
        (config / name).mkdir()
        (config / name).chmod(0o555)
    config.chmod(0o555)
    monkeypatch.setenv("CONFIG_DIR", str(config))
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "run"))
    try:
        assert main(["run"]) == 3
    finally:
        config.chmod(0o755)

    err = capsys.readouterr().err
    assert err.startswith(f"Cannot start: cannot write {config}")
    assert "(Permission denied)" in err
    assert f"{config} and its runs/ and ssh/ must belong to root" in err
    assert err.endswith(f"\n  {fix}\n")


@pytest.mark.parametrize(
    ("listen", "asked"),
    [
        ("0.0.0.0", "127.0.0.1"),
        ("100.64.0.9", "100.64.0.9"),
        ("::", "[::1]"),
        ("fd7a::9", "[fd7a::9]"),
    ],
)
def test_the_health_check_asks_where_the_server_listens(listen: str, asked: str) -> None:
    assert local_address(listen) == asked
