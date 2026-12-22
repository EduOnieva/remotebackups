import pytest
import yaml
from pydantic import SecretStr, ValidationError

from remotebackups.config.schema import (
    Config,
    FolderConfig,
    HostKeyPolicy,
    Ownership,
    RemoteConfig,
    RsyncConfig,
    ScheduleConfig,
    TrueNASConfig,
)


def folder(**overrides: object) -> dict[str, object]:
    return {"source": "/data/docs", "destination": "/mnt/backup/docs", **overrides}


def remote() -> dict[str, str]:
    return {"host": "100.64.0.9", "user": "backup"}


class TestFolder:
    def test_name_defaults_to_last_path_segment(self) -> None:
        assert FolderConfig(**folder()).name == "docs"

    def test_explicit_name_wins(self) -> None:
        assert FolderConfig(**folder(name="documents")).name == "documents"

    def test_trailing_slash_is_normalised(self) -> None:
        parsed = FolderConfig(**folder(source="/data/docs/", destination="/mnt/backup/docs//"))
        assert (parsed.source, parsed.destination) == ("/data/docs", "/mnt/backup/docs")

    @pytest.mark.parametrize("bad", ["data/docs", "./docs", ""])
    def test_relative_source_is_rejected(self, bad: str) -> None:
        with pytest.raises(ValidationError, match="source must be an absolute path"):
            FolderConfig(**folder(source=bad))

    def test_parent_segments_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match=r"destination must not contain '\.\.'"):
            FolderConfig(**folder(destination="/mnt/../etc"))

    def test_root_source_needs_an_explicit_name(self) -> None:
        with pytest.raises(ValidationError, match="name is required when source is '/'"):
            FolderConfig(**folder(source="/"))

    def test_name_with_slash_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="must not contain '/'"):
            FolderConfig(**folder(name="a/b"))

    def test_per_run_options_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="'--delete' is decided per run"):
            FolderConfig(**folder(extra_options=["--delete"]))

    def test_unknown_key_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            FolderConfig(**folder(sources="/typo"))

    def test_mirror_is_off_unless_asked(self) -> None:
        assert FolderConfig(**folder()).mirror is False
        assert FolderConfig(**folder(mirror=True)).mirror is True

    def test_mirror_with_allow_delete_false_is_rejected(self) -> None:
        with pytest.raises(
            ValidationError, match="mirror: true and allow_delete: false contradict each other"
        ):
            FolderConfig(**folder(mirror=True, allow_delete=False))

    def test_a_mirror_folder_still_may_not_carry_delete_in_its_options(self) -> None:
        with pytest.raises(ValidationError, match="'--delete' is decided per run"):
            FolderConfig(**folder(mirror=True, extra_options=["--delete"]))


class TestRsync:
    def test_defaults(self) -> None:
        parsed = RsyncConfig()
        assert parsed.options == ["-a", "-v", "-z", "--partial", "--stats"]
        assert parsed.ownership is Ownership.OFF
        assert parsed.preserve_ownership is None
        assert "lost+found" in parsed.excludes

    @pytest.mark.parametrize(
        "option",
        ["--delete", "--delete-after", "--timeout=60", "--dry-run", "--del", "-n", "-avn"],
    )
    def test_run_level_options_are_rejected_in_base_options(self, option: str) -> None:
        with pytest.raises(ValidationError, match="decided per run"):
            RsyncConfig(options=["-a", option])

    @pytest.mark.parametrize(
        "option",
        [
            "-M--delete",
            "-vM--delete-after",
            "-M-n",
            "--remote-option=--dry-run",
            "--rsync-path=rsync --delete",
            "--rsync-path=sudo rsync --timeout=5",
        ],
    )
    def test_run_level_options_for_the_destination_are_rejected(self, option: str) -> None:
        with pytest.raises(ValidationError, match="to the destination's rsync, and is decided"):
            RsyncConfig(extra_options=[option])

    @pytest.mark.parametrize("option", ["--remove-source-files", "-M--remove-source-files"])
    def test_removing_source_files_is_rejected(self, option: str) -> None:
        with pytest.raises(ValidationError, match="deletes files from the source"):
            FolderConfig(source="/data/x", destination="/mnt/x", extra_options=[option])

    @pytest.mark.parametrize("word", ["X", "data", "/", "-", "--"])
    def test_a_word_rsync_would_copy_as_a_path_is_rejected(self, word: str) -> None:
        with pytest.raises(ValidationError, match="is not an option and rsync would copy it"):
            RsyncConfig(extra_options=["-X", word])

    def test_a_value_in_its_own_entry_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="'cache/' is not an option"):
            RsyncConfig(extra_options=["--exclude", "cache/"])

    @pytest.mark.parametrize(
        "option",
        [
            "-avz",
            "--exclude=cache/",
            "--delay-updates",
            "-T/tmp/n",
            "--info=progress2",
            "-M--fake-super",
            "--remote-option=--fake-super",
            "--rsync-path=sudo rsync",
            "-e/usr/bin/ssh -n",
        ],
    )
    def test_ordinary_options_pass(self, option: str) -> None:
        assert RsyncConfig(extra_options=[option]).extra_options == [option]


class TestOwnership:
    @pytest.mark.parametrize(("old", "mode"), [(True, Ownership.PRESERVE), (False, Ownership.OFF)])
    def test_preserve_ownership_still_works(self, old: bool, mode: Ownership) -> None:
        assert RsyncConfig(preserve_ownership=old).ownership is mode

    def test_both_switches_must_agree(self) -> None:
        assert (
            RsyncConfig(ownership="preserve", preserve_ownership=True).ownership
            is Ownership.PRESERVE
        )
        with pytest.raises(ValidationError, match="set ownership or the older preserve_ownership"):
            RsyncConfig(ownership="fake-super", preserve_ownership=True)

    def test_a_folder_may_set_its_own(self) -> None:
        folder = FolderConfig(source="/data/x", destination="/mnt/x", ownership="fake-super")
        assert folder.ownership is Ownership.FAKE_SUPER
        assert FolderConfig(source="/data/x", destination="/mnt/x").ownership is None

    def test_a_bare_off_in_yaml_means_off(self) -> None:
        loaded = yaml.safe_load("rsync: {ownership: off}\nfolders: []")
        assert loaded["rsync"]["ownership"] is False, "YAML 1.1 reads off as a boolean"
        assert Config.model_validate(loaded).rsync.ownership is Ownership.OFF
        assert (
            FolderConfig(source="/x", destination="/y", ownership=False).ownership is Ownership.OFF
        )

    def test_unknown_mode_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RsyncConfig(ownership="root")


class TestSchedule:
    def test_default_is_weekly(self) -> None:
        assert ScheduleConfig().cron == "30 2 * * 1"

    @pytest.mark.parametrize("empty", ["", "   ", None])
    def test_empty_disables(self, empty: str | None) -> None:
        assert ScheduleConfig(cron=empty).cron is None

    def test_invalid_cron_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="not a valid cron expression"):
            ScheduleConfig(cron="every monday")

    def test_negative_timeout_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ScheduleConfig(rsync_timeout=-1)


class TestRemote:
    def test_pinned_host_key_forces_strict(self) -> None:
        parsed = RemoteConfig(host_key="ssh-ed25519 AAAAC3 test", host_key_policy="tofu")
        assert parsed.host_key_policy is HostKeyPolicy.STRICT

    @pytest.mark.parametrize(
        ("policy", "ssh_value"),
        [("tofu", "accept-new"), ("strict", "yes"), ("insecure", "no")],
    )
    def test_policy_maps_to_ssh_option(self, policy: str, ssh_value: str) -> None:
        assert HostKeyPolicy(policy).ssh_value == ssh_value

    def test_password_is_a_secret(self) -> None:
        parsed = RemoteConfig(password="hunter2")
        assert isinstance(parsed.password, SecretStr)
        assert "hunter2" not in repr(parsed)


class TestTrueNAS:
    def test_auto_is_off_without_key(self) -> None:
        assert TrueNASConfig().is_enabled is False

    def test_auto_is_on_with_key(self) -> None:
        assert TrueNASConfig(api_key="1-abc").is_enabled is True

    @pytest.mark.parametrize("raw", ["false", "0", "no", "off"])
    def test_explicit_off_beats_key(self, raw: str) -> None:
        assert TrueNASConfig(enabled=raw, api_key="1-abc").is_enabled is False

    def test_explicit_on_without_key_is_an_error(self) -> None:
        with pytest.raises(ValidationError, match="no API key is configured"):
            TrueNASConfig(enabled="true")

    def test_garbage_tristate_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="must be auto, true or false"):
            TrueNASConfig(enabled="maybe")


class TestConfig:
    def test_empty_config_is_valid_and_has_no_folders(self) -> None:
        parsed = Config()
        assert parsed.folders == []
        assert parsed.ui.dark_theme is True
        assert parsed.ui.locale is None
        assert parsed.ui.clock == "24h"
        assert parsed.history.keep_days == 40

    def test_ui_locale_and_clock(self) -> None:
        parsed = Config(ui={"locale": "es-ES", "clock": "12h"})
        assert (parsed.ui.locale, parsed.ui.clock) == ("es-ES", "12h")
        assert Config(ui={"locale": ""}).ui.locale is None
        with pytest.raises(ValidationError, match="clock"):
            Config(ui={"clock": "24"})

    def test_folders_require_remote_host_and_user(self) -> None:
        with pytest.raises(ValidationError, match=r"remote\.host and remote\.user are required"):
            Config(folders=[folder()])

    def test_only_enabled_folders_require_a_remote(self) -> None:
        parsed = Config(folders=[folder(enabled=False)])
        assert parsed.enabled_folders == []

    def test_duplicate_names_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="'docs' is used more than once"):
            Config(remote=remote(), folders=[folder(), folder(destination="/mnt/other")])

    def test_complete_config(self) -> None:
        parsed = Config(
            remote=remote(),
            folders=[folder(), folder(source="/data/photos", destination="/mnt/backup/photos")],
        )
        assert [f.name for f in parsed.enabled_folders] == ["docs", "photos"]
