from remotebackups.config.schema import FolderConfig, Ownership, RemoteConfig, RsyncConfig
from remotebackups.sync.command import RsyncCommandBuilder, deletes
from remotebackups.sync.models import RunOptions

SSH = ["ssh", "-F", "/run/remotebackups/ssh/config"]
REMOTE = RemoteConfig(host="10.0.0.9", user="backup")
FOLDER = FolderConfig(source="/data/docs/", destination="/mnt/backup/docs")


def build(options: RunOptions | None = None, **kwargs: object) -> list[str]:
    rsync = RsyncConfig(**{k: v for k, v in kwargs.items() if k in RsyncConfig.model_fields})
    folder = kwargs.get("folder", FOLDER)
    assert isinstance(folder, FolderConfig)
    password = kwargs.get("password")
    assert password is None or isinstance(password, str)
    return (
        RsyncCommandBuilder(rsync, REMOTE, SSH, password)
        .build(folder, options or RunOptions())
        .argv
    )


def test_default_manual_run() -> None:
    argv = build(excludes=["*.tmp"])
    assert argv == [
        "rsync",
        "-a", "-v", "-z", "--partial", "--stats",
        "--no-owner", "--no-group",
        "--exclude=*.tmp",
        "-e", "ssh -F /run/remotebackups/ssh/config",
        "/data/docs/",
        "backup@10.0.0.9:/mnt/backup/docs/",
    ]  # fmt: skip


def test_preserve_ownership_drops_the_no_owner_flags() -> None:
    argv = build(ownership=Ownership.PRESERVE, excludes=[])
    assert "--no-owner" not in argv
    assert "--no-group" not in argv


def test_fake_super_keeps_owners_in_an_attribute_on_the_destination() -> None:
    argv = build(ownership=Ownership.FAKE_SUPER, excludes=[])
    assert argv == [
        "rsync",
        "-a", "-v", "-z", "--partial", "--stats",
        "--numeric-ids", "-M--fake-super",
        "-e", "ssh -F /run/remotebackups/ssh/config",
        "/data/docs/",
        "backup@10.0.0.9:/mnt/backup/docs/",
    ]  # fmt: skip


def test_a_folders_own_mode_wins_over_the_global_one() -> None:
    folder = FolderConfig(source="/data/x", destination="/mnt/x", ownership=Ownership.FAKE_SUPER)
    argv = build(excludes=[], folder=folder)
    assert "--no-owner" not in argv
    assert argv[6:8] == ["--numeric-ids", "-M--fake-super"]


def test_delete_is_added_only_when_asked_and_allowed() -> None:
    assert "--delete" not in build(RunOptions(delete=False), excludes=[])
    assert "--delete" in build(RunOptions(delete=True), excludes=[])
    guarded = FolderConfig(source="/data/x", destination="/mnt/x", allow_delete=False)
    assert "--delete" not in build(RunOptions(delete=True), excludes=[], folder=guarded)


MIRROR = FolderConfig(source="/data/snaps", destination="/mnt/snaps", mirror=True)


def test_a_mirror_folder_gets_delete_without_the_toggle() -> None:
    argv = build(RunOptions(), excludes=["*.tmp"], folder=MIRROR)
    assert argv == [
        "rsync",
        "-a", "-v", "-z", "--partial", "--stats",
        "--no-owner", "--no-group",
        "--delete",
        "--exclude=*.tmp",
        "-e", "ssh -F /run/remotebackups/ssh/config",
        "/data/snaps/",
        "backup@10.0.0.9:/mnt/snaps/",
    ]  # fmt: skip
    assert "--delete" not in build(RunOptions(), excludes=[]), "the folder beside it is untouched"


def test_a_mirror_folder_in_a_scheduled_run_and_in_a_dry_run() -> None:
    scheduled = build(RunOptions(rsync_timeout=3600), excludes=[], folder=MIRROR)
    assert scheduled[8:10] == ["--delete", "--timeout=3600"]
    dry = build(RunOptions(dry_run=True), excludes=[], folder=MIRROR)
    assert dry[8:10] == ["--delete", "--dry-run"]
    assert build(RunOptions(delete=True), excludes=[], folder=MIRROR).count("--delete") == 1


def test_dry_run_is_added_only_when_asked() -> None:
    assert "--dry-run" not in build(excludes=[])
    argv = build(RunOptions(dry_run=True, delete=True), excludes=[])
    assert "--dry-run" in argv
    assert "--delete" in argv, "a dry run previews exactly what the real run would do"


def test_timeout_is_added_only_for_a_positive_value() -> None:
    assert "--timeout=3600" in build(RunOptions(rsync_timeout=3600), excludes=[])
    assert not any(
        a.startswith("--timeout") for a in build(RunOptions(rsync_timeout=0), excludes=[])
    )
    assert not any(a.startswith("--timeout") for a in build(RunOptions(), excludes=[]))


def test_extra_options_and_folder_excludes_follow_the_global_ones() -> None:
    folder = FolderConfig(
        source="/data/x", destination="/mnt/x", excludes=["cache/"], extra_options=["--bwlimit=1m"]
    )
    argv = build(excludes=["*.tmp"], extra_options=["--info=progress2"], folder=folder)
    excludes = [a for a in argv if a.startswith("--exclude=")]
    assert excludes == ["--exclude=*.tmp", "--exclude=cache/"]
    assert argv.index("--info=progress2") < argv.index("--bwlimit=1m") < argv.index("-e")


def test_hard_links_option_of_a_folder_follows_the_global_options() -> None:
    folder = FolderConfig(source="/data/snaps", destination="/mnt/snaps", extra_options=["-H"])
    argv = build(excludes=[], folder=folder)
    assert argv == [
        "rsync",
        "-a", "-v", "-z", "--partial", "--stats",
        "--no-owner", "--no-group",
        "-H",
        "-e", "ssh -F /run/remotebackups/ssh/config",
        "/data/snaps/",
        "backup@10.0.0.9:/mnt/snaps/",
    ]  # fmt: skip


def test_password_mode_wraps_in_sshpass_and_passes_the_secret_via_env() -> None:
    command = RsyncCommandBuilder(RsyncConfig(), REMOTE, SSH, "hunter2").build(FOLDER, RunOptions())
    assert command.argv[:3] == ["sshpass", "-e", "rsync"]
    assert command.env == {"SSHPASS": "hunter2"}
    assert "hunter2" not in command.display()


def test_display_is_a_shell_line() -> None:
    command = RsyncCommandBuilder(RsyncConfig(excludes=["a b"]), REMOTE, SSH).build(
        FOLDER, RunOptions()
    )
    assert "'--exclude=a b'" in command.display()


def test_under_the_instances_lock_no_command_carries_delete() -> None:
    asked = RunOptions(delete=True)
    assert deletes(FOLDER, asked) is True
    assert deletes(FOLDER, asked, allowed=False) is False
    # mirror cannot be configured under the lock; the rule holds all the same
    assert deletes(MIRROR, RunOptions(), allowed=False) is False

    locked = RsyncCommandBuilder(RsyncConfig(excludes=[]), REMOTE, SSH, allow_delete=False)
    assert locked.build(FOLDER, asked).argv == [
        "rsync",
        "-a", "-v", "-z", "--partial", "--stats",
        "--no-owner", "--no-group",
        "-e", "ssh -F /run/remotebackups/ssh/config",
        "/data/docs/",
        "backup@10.0.0.9:/mnt/backup/docs/",
    ]  # fmt: skip


def test_an_ipv6_destination_stands_in_brackets() -> None:
    """Without them rsync takes everything after the first colon for the path."""
    remote = RemoteConfig(host="fd7a:115c:a1e0::1", user="backup")
    folder = FolderConfig(source="/data/docs", destination="/mnt/backup/docs")
    command = RsyncCommandBuilder(RsyncConfig(), remote, ["ssh"]).build(folder, RunOptions())
    assert command.argv[-1] == "backup@[fd7a:115c:a1e0::1]:/mnt/backup/docs/"
