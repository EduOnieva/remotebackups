import pytest
import yaml

from remotebackups.config import ConfigError, EnvSettings, dump_config, load_config
from remotebackups.config.loader import (
    ENVIRONMENT_KEYS,
    EXAMPLE_TEXT,
    config_from_text,
    ensure_config_files,
)
from remotebackups.config.paused import Pauses
from remotebackups.config.schema import HostKeyPolicy
from remotebackups.paths import ConfigPaths

MINIMAL = """
folders:
  - source: /data/docs
    destination: /mnt/backup/docs
"""


@pytest.fixture
def destination(monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the folders go: in the environment, the only place for it."""
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")


def test_example_is_valid_yaml_that_loads_as_an_empty_config(paths: ConfigPaths) -> None:
    assert ensure_config_files(paths) is True
    assert paths.config_file.read_text() == EXAMPLE_TEXT
    assert sorted(p.name for p in paths.config_dir.iterdir() if p.is_file()) == ["config.yaml"]

    config = load_config(paths, EnvSettings())
    assert config.folders == []
    assert config.schedule.cron == "30 2 * * 1"


def test_the_example_holds_no_key_of_the_environment() -> None:
    example = yaml.safe_load(EXAMPLE_TEXT)
    assert "remote" not in example
    for section, key in ENVIRONMENT_KEYS:
        assert key not in example.get(section, {}), f"{section}.{key} lives in the environment"


def test_existing_config_is_kept(paths: ConfigPaths) -> None:
    paths.config_file.write_text(MINIMAL)

    assert ensure_config_files(paths) is False
    assert paths.config_file.read_text() == MINIMAL


@pytest.mark.usefixtures("destination")
def test_paused_folders_are_skipped_and_unknown_names_dropped(paths: ConfigPaths) -> None:
    paths.config_file.write_text(
        MINIMAL + "  - source: /data/photos\n    destination: /mnt/backup/photos\n"
    )
    store = Pauses(paths.pauses_file)
    store.set_folder("photos", paused=True)
    store.set_folder("renamed-away", paused=True)
    store.set_schedule(paused=True)

    config = load_config(paths, EnvSettings())

    assert config.paused_folders == {"photos"}
    assert config.schedule_paused is True
    assert [f.name for f in config.enabled_folders] == ["docs"]
    assert [f.name for f in config.folders] == ["docs", "photos"], "still listed"
    assert dump_config(config, redact=True).endswith(
        "# folders paused from the UI until the container restarts: photos\n"
        "# schedule paused from the UI until the container restarts\n"
    )
    assert "paused" not in config.model_dump(mode="json"), "not a key anyone can write"


def test_missing_file_means_defaults(paths: ConfigPaths) -> None:
    assert load_config(paths, EnvSettings()).folders == []


def test_the_file_and_the_environment_each_give_their_part(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths.config_file.write_text(
        MINIMAL
        + "schedule: {cron: '0 3 * * *'}\n"
        + "truenas: {pool_aliases: {tank: disk-0}}\n"
        + "notify: {name: server-a}\n"
    )
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    monkeypatch.setenv("REMOTE_PORT", "2222")
    monkeypatch.setenv("SSH_HOST_KEY", "ssh-ed25519 AAAAC3 nas")
    monkeypatch.setenv("TRUENAS_API_KEY", "1-secret")
    monkeypatch.setenv("TRUENAS_USERNAME", "backup")
    monkeypatch.setenv("NOTIFY_URL", "https://ntfy.example/backups")

    config = load_config(paths, EnvSettings())

    assert (config.remote.host, config.remote.user, config.remote.port) == (
        "nas.example",
        "backup",
        2222,
    )
    assert config.remote.host_key == "ssh-ed25519 AAAAC3 nas"
    assert config.remote.host_key_policy is HostKeyPolicy.STRICT, "a pinned key implies strict"
    assert [f.name for f in config.folders] == ["docs"]
    assert config.schedule.cron == "0 3 * * *"
    # One section, two homes: the connection from the environment, the look from the file
    assert config.truenas.is_enabled and config.truenas.username == "backup"
    assert config.truenas.pool_aliases == {"tank": "disk-0"}
    assert config.notify.name == "server-a"
    assert config.notify.url is not None
    assert config.notify.url.get_secret_value() == "https://ntfy.example/backups"


def test_without_a_key_the_truenas_card_is_off(paths: ConfigPaths) -> None:
    assert load_config(paths, EnvSettings()).truenas.is_enabled is False


def test_folders_need_a_destination_in_the_environment(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths.config_file.write_text(MINIMAL)
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [
        "config: REMOTE_HOST and REMOTE_USER are required to back up folders"
    ]

    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == ["config: REMOTE_USER is required to back up folders"]


@pytest.mark.usefixtures("destination")
def test_a_key_that_moved_to_the_environment_is_refused_with_its_variable(
    paths: ConfigPaths,
) -> None:
    paths.config_file.write_text(
        MINIMAL
        + "remote: {host: nas.example, port: 22, password: hunter2}\n"
        + "truenas: {host: nas.example, verify_tls: false, cache_seconds: 10}\n"
        + "notify: {url: 'https://ntfy.example/backups', name: server-a}\n"
    )
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())

    moved = "moved to the environment in 3.0"
    out = "and take the key out of config.yaml"
    assert exc.value.problems == [
        f"remote.host: {moved}: set REMOTE_HOST, {out}",
        f"remote.port: {moved}: set REMOTE_PORT, {out}",
        f"remote.password: {moved}: set SSH_PASSWORD, best as FILE__SSH_PASSWORD, {out}",
        f"truenas.host: {moved}: set TRUENAS_HOST, {out}",
        f"truenas.verify_tls: {moved}: set TRUENAS_VERIFY_TLS, {out}",
        f"notify.url: {moved}: set NOTIFY_URL, best as FILE__NOTIFY_URL, {out}",
    ]
    assert "hunter2" not in str(exc.value), "the value of a secret is not repeated"


@pytest.mark.usefixtures("destination")
def test_a_value_in_the_file_never_stands_in_for_the_environment(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not even when the environment says nothing: there is one home, not a fallback
    monkeypatch.delenv("REMOTE_HOST")
    paths.config_file.write_text("remote: {host: other.example}\n")
    with pytest.raises(ConfigError, match=r"remote\.host: moved to the environment"):
        load_config(paths, EnvSettings())


def test_keys_that_are_gone_say_what_to_do_instead(paths: ConfigPaths) -> None:
    paths.config_file.write_text(
        "truenas: {enabled: auto}\nrsync: {preserve_ownership: true, ownership: preserve}\n"
    )
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [
        "truenas.enabled: removed in 3.0: the TrueNAS card is on when TRUENAS_API_KEY is set",
        "rsync.preserve_ownership: removed in 3.0: write rsync.ownership: preserve, or off",
    ]


def test_a_bare_remote_section_and_an_unknown_key_in_it_are_refused(paths: ConfigPaths) -> None:
    # What is left when every line under `remote:` was commented out
    paths.config_file.write_text("remote:\nfolders: []\n")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [
        "remote: this section moved to the environment in 3.0; take it out of config.yaml"
    ]

    paths.config_file.write_text("remote: {hots: nas.example}\n")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == ["remote.hots: unknown key"]


def test_moved_keys_and_other_mistakes_are_reported_together(paths: ConfigPaths) -> None:
    paths.config_file.write_text("remote: {user: backup}\nschedule: {cron: whenever}\n")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [
        "remote.user: moved to the environment in 3.0: set REMOTE_USER, and take the key out of "
        "config.yaml",
        "schedule.cron: is not a valid cron expression (got 'whenever')",
    ]


def test_a_text_is_checked_like_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    config = config_from_text(MINIMAL, EnvSettings())
    assert config.remote.host == "nas.example" and [f.name for f in config.folders] == ["docs"]

    with pytest.raises(ConfigError, match=r"remote\.host: moved to the environment"):
        config_from_text(MINIMAL + "remote: {host: nas.example}\n", EnvSettings())
    assert config_from_text("", EnvSettings()).folders == [], "an empty file is all defaults"


def test_invalid_yaml_is_reported_with_the_file_name(paths: ConfigPaths) -> None:
    paths.config_file.write_text("folders: [unclosed")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems[0].startswith(f"{paths.config_file}: invalid YAML")


def test_non_mapping_top_level_is_reported(paths: ConfigPaths) -> None:
    paths.config_file.write_text("- just\n- a list\n")
    with pytest.raises(ConfigError, match="top level must be a mapping"):
        load_config(paths, EnvSettings())


@pytest.mark.usefixtures("destination")
def test_validation_problems_name_the_dotted_path(paths: ConfigPaths) -> None:
    paths.config_file.write_text(
        """
schedule: {cron: whenever}
folders:
  - source: /data/ok
    destination: /mnt/ok
  - source: data/relative
    destination: /mnt/x
    colour: blue
"""
    )
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())

    assert exc.value.problems == [
        "schedule.cron: is not a valid cron expression (got 'whenever')",
        "folders[1].source: source must be an absolute path (got 'data/relative')",
        "folders[1].colour: unknown key",
    ]


@pytest.mark.usefixtures("destination")
def test_a_stray_word_in_a_folders_extra_options_is_reported(paths: ConfigPaths) -> None:
    paths.config_file.write_text(MINIMAL + "    extra_options: [X]\n")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [
        "folders[0].extra_options: 'X' is not an option and rsync would copy it as a path; "
        "give a value in the same entry as its option, as in --bwlimit=20m"
    ]


def test_missing_required_field_is_reported(paths: ConfigPaths) -> None:
    paths.config_file.write_text("folders:\n  - source: /data/x\n")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert "folders[0].destination: is required" in exc.value.problems


@pytest.mark.usefixtures("destination")
def test_the_dump_is_a_valid_file_followed_by_the_environment_as_comments(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths.config_file.write_text(MINIMAL)
    monkeypatch.setenv("TRUENAS_API_KEY", "1-topsecret")
    monkeypatch.setenv("SSH_HOST_KEY_POLICY", "strict")
    config = load_config(paths, EnvSettings())

    redacted = dump_config(config, redact=True)
    assert "1-topsecret" not in redacted
    lines = redacted.splitlines()
    start = lines.index("# from the environment, not part of config.yaml:")
    assert lines[start + 1 :] == [
        "#   REMOTE_HOST=nas.example",
        "#   REMOTE_USER=backup",
        "#   REMOTE_PORT=22",
        "#   SSH_HOST_KEY_POLICY=strict",
        "#   TRUENAS_API_KEY=**********",
        "#   TRUENAS_VERIFY_TLS=false",
        "#   ALLOW_DELETE=true",
    ]
    # The YAML part can be written back as a config.yaml: nothing in it is refused
    as_file = yaml.safe_load(redacted)
    assert "remote" not in as_file and "api_key" not in as_file["truenas"]
    assert "allow_delete" not in as_file, "the lock is not a key of the file"
    assert as_file["folders"][0]["name"] == "docs"
    paths.config_file.write_text(redacted)
    assert load_config(paths, EnvSettings()).folders[0].name == "docs"

    assert "#   TRUENAS_API_KEY=1-topsecret" in dump_config(config, redact=False).splitlines()


@pytest.mark.usefixtures("destination")
def test_the_lock_on_deleting_comes_from_the_environment_only(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths.config_file.write_text(MINIMAL)
    assert load_config(paths, EnvSettings()).allow_delete is True

    monkeypatch.setenv("ALLOW_DELETE", "false")
    config = load_config(paths, EnvSettings())
    assert config.allow_delete is False
    assert "#   ALLOW_DELETE=false" in dump_config(config, redact=True).splitlines()

    # The page may write the whole file, so the file may not hold the lock, open or closed
    paths.config_file.write_text("allow_delete: true\n" + MINIMAL)
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [
        "allow_delete: lives in the environment only: set ALLOW_DELETE, and take the key out of "
        "config.yaml"
    ]


@pytest.mark.usefixtures("destination")
def test_under_the_lock_a_mirror_folder_is_refused_and_allow_delete_is_only_overruled(
    paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLOW_DELETE", "false")
    # allow_delete: true is in the example of the guides; a locked instance must still start
    paths.config_file.write_text(MINIMAL + "    allow_delete: true\n")
    assert load_config(paths, EnvSettings()).folders[0].allow_delete is True

    paths.config_file.write_text(MINIMAL + "    mirror: true\n")
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [
        "config: folder 'docs' has mirror: true, but this instance never deletes "
        "(ALLOW_DELETE=false)"
    ]


def test_a_heading_left_without_a_key_is_as_if_it_was_not_there(paths: ConfigPaths) -> None:
    """What stays when the only key of a section moved to the environment, as 3.0 asks."""
    paths.config_file.write_text("notify:\ntruenas:\nschedule:\n  # cron: '0 3 * * *'\n")
    config = load_config(paths, EnvSettings())
    assert config.notify.name == "remotebackups" and config.truenas.pool_aliases == {}
    assert config.schedule.cron == "30 2 * * 1"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        # Every folder commented out may be an accident, so this one is still a mistake
        ("folders:\n", "folders: Input should be a valid list"),
        ("notifiy:\n", "notifiy: unknown key"),
    ],
)
def test_a_bare_folders_and_an_unknown_heading_are_still_mistakes(
    paths: ConfigPaths, text: str, problem: str
) -> None:
    paths.config_file.write_text(text)
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems == [problem]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("ui: {clock: 12h}\nui:\n", "'ui' is written twice, in line 1 and in line 2"),
        (
            "schedule:\n  cron:\n  cron: 30 2 * * *\n",
            "'cron' is written twice, in line 2 and in line 3",
        ),
        (
            "folders:\n  - {source: /data/a, destination: /b/a}\nui: {clock: 24h}\nfolders: []\n",
            "'folders' is written twice, in line 1 and in line 4, and only the second would count",
        ),
        (
            "folders:\n  - source: /data/a\n    destination: /b/a\n    destination: /b/c\n",
            "'destination' is written twice, in line 3 and in line 4",
        ),
    ],
)
def test_a_key_written_twice_is_refused_and_not_halved(
    paths: ConfigPaths, text: str, said: str
) -> None:
    paths.config_file.write_text(text)
    with pytest.raises(ConfigError) as exc:
        load_config(paths, EnvSettings())
    assert exc.value.problems[0].startswith(f"{paths.config_file}: invalid YAML: {said}")


@pytest.mark.usefixtures("destination")
def test_folders_can_be_added_below_the_file_of_the_first_start(paths: ConfigPaths) -> None:
    """The quick start says to add them, and that file holds `folders: []`: nothing is lost."""
    ensure_config_files(paths)
    with paths.config_file.open("a") as file:
        file.write("folders:\n  - {source: /data/a, destination: /b/a}\nschedule:\n  cron: null\n")
    with pytest.raises(ConfigError, match="'schedule' is written twice"):
        load_config(paths, EnvSettings())

    text = paths.config_file.read_text().replace("schedule:\n  cron: null\n", "")
    paths.config_file.write_text(text)
    assert [f.name for f in load_config(paths, EnvSettings()).folders] == ["a"]


@pytest.mark.usefixtures("destination")
def test_the_same_key_in_two_folders_and_a_merged_one_are_no_repetition(
    paths: ConfigPaths,
) -> None:
    paths.config_file.write_text(
        "folders:\n"
        "  - &first {source: /data/a, destination: /b/a, mirror: true}\n"
        "  - &second {source: /data/b, destination: /b/b, enabled: false}\n"
        "  - {<<: *first, <<: *second, source: /data/c, destination: /b/c}\n"
    )
    third = load_config(paths, EnvSettings()).folders[2]
    assert (third.name, third.mirror, third.enabled) == ("c", True, False)


def test_a_file_that_cannot_be_read_and_an_impossible_date_are_problems_not_crashes(
    paths: ConfigPaths,
) -> None:
    """Both once ended the scheduler, which only expects a problem of the configuration."""
    paths.config_file.write_text("notify: {name: 2026-02-30}\n")
    with pytest.raises(ConfigError, match="invalid YAML: day is out of range for month"):
        load_config(paths, EnvSettings())

    paths.config_file.unlink()
    paths.config_file.mkdir()  # as Docker leaves it when a file that is not there is mounted
    with pytest.raises(ConfigError, match=r"config\.yaml: cannot be read \(Is a directory\)"):
        load_config(paths, EnvSettings())
