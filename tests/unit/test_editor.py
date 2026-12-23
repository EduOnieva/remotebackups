"""The editor of config.yaml: what the page reads, and what a save may write."""

import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from remotebackups.config import ConfigError, EnvSettings, load_config
from remotebackups.config.editor import (
    SettingsConflictError,
    SettingsEditor,
    changed_names,
    fingerprint,
)
from remotebackups.config.loader import config_from_text
from remotebackups.config.schema import Config
from remotebackups.paths import ConfigPaths

BY_HAND = """# My notes: the NAS sleeps on Sundays
schedule:
  cron: "0 3 * * *"   # after the snapshots
folders:
  - source: /data/docs
    destination: /mnt/backup/docs
  - source: /data/photos
    destination: /mnt/backup/photos
    mirror: true
"""
WHEN = datetime(2026, 12, 22, 18, 30, tzinfo=UTC)


@pytest.fixture
def editor(paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch) -> SettingsEditor:
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    monkeypatch.setenv("SSH_PASSWORD", "hunter2")
    monkeypatch.setenv("TRUENAS_API_KEY", "1-topsecret")
    paths.config_file.write_text(BY_HAND)
    return SettingsEditor(paths, EnvSettings(), now=lambda: WHEN)


def test_the_form_gets_every_key_of_the_file_and_no_key_of_the_environment(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    state = editor.read()

    assert state.base == fingerprint(paths.config_file.read_bytes())
    assert sorted(state.values) == [
        "folders", "history", "notify", "rsync", "schedule", "truenas", "ui",
    ]  # fmt: skip
    assert state.values["schedule"] == {
        "cron": "0 3 * * *",
        "rsync_timeout": 3600,
        "unhealthy_after_hours": None,
    }
    assert state.values["folders"][1] == {
        "source": "/data/photos",
        "destination": "/mnt/backup/photos",
        "name": "photos",
        "excludes": [],
        "extra_options": [],
        "ownership": None,
        "allow_delete": True,
        "mirror": True,
        "enabled": True,
    }
    assert state.values["truenas"] == {"pool_aliases": {}, "cache_seconds": 30}
    assert state.values["notify"] == {"name": "remotebackups", "unreachable_after": 3}


def test_the_environment_is_shown_with_its_secrets_masked(editor: SettingsEditor) -> None:
    environment = editor.read().environment

    assert environment["REMOTE_HOST"] == "nas.example"
    assert environment["ALLOW_DELETE"] is True
    assert environment["SSH_PASSWORD"] == "**********"
    assert environment["TRUENAS_API_KEY"] == "**********"
    assert "hunter2" not in str(environment) and "1-topsecret" not in str(environment)


def test_a_save_writes_a_small_valid_file_and_keeps_the_one_before(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    paths.config_file.chmod(0o640)
    state = editor.read()
    state.values["schedule"]["cron"] = "30 4 * * *"
    state.values["folders"][0]["excludes"] = ["*.tmp"]
    state.values["ui"]["locale"] = "es-ES"

    after, changed = editor.save(state.base, state.values)

    assert changed == ["schedule.cron", "ui.locale", "folders[docs].excludes"]
    text = paths.config_file.read_text()
    assert text.startswith("# Written by the page of remotebackups on 2026-12-22 18:30 UTC.")
    # Only what differs from the defaults, so the file stays short and a later default applies
    assert yaml.safe_load(text) == {
        "schedule": {"cron": "30 4 * * *"},
        "folders": [
            {
                "source": "/data/docs",
                "destination": "/mnt/backup/docs",
                "name": "docs",
                "excludes": ["*.tmp"],
            },
            {
                "source": "/data/photos",
                "destination": "/mnt/backup/photos",
                "name": "photos",
                "mirror": True,
            },
        ],
        "ui": {"locale": "es-ES"},
    }
    assert load_config(paths, EnvSettings()).schedule.cron == "30 4 * * *"
    assert after.base == fingerprint(paths.config_file.read_bytes())
    assert after.values["schedule"]["cron"] == "30 4 * * *"
    # The file before the save, to the byte, with its comments
    backup = paths.config_dir / "config.yaml.bak"
    assert backup.read_text() == BY_HAND
    # Both keep the mode the file had, and no temporary file is left
    assert stat.S_IMODE(paths.config_file.stat().st_mode) == 0o640
    assert stat.S_IMODE(backup.stat().st_mode) == 0o640
    assert sorted(p.name for p in paths.config_dir.iterdir() if p.is_file()) == [
        "config.yaml",
        "config.yaml.bak",
    ]


def test_a_save_that_changes_nothing_writes_nothing(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    """Else a second click on Save would replace the kept copy, the one with the comments."""
    state = editor.read()

    after, changed = editor.save(state.base, state.values)

    assert changed == [] and after.base == state.base
    assert paths.config_file.read_text() == BY_HAND
    assert not (paths.config_dir / "config.yaml.bak").exists()


def test_a_save_that_would_be_refused_at_start_writes_nothing(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    state = editor.read()
    state.values["schedule"]["cron"] = "whenever"
    state.values["folders"][0]["source"] = "data/relative"
    state.values["folders"][1]["allow_delete"] = False  # with mirror: true

    with pytest.raises(ConfigError) as exc:
        editor.save(state.base, state.values)

    assert exc.value.problems == [
        "schedule.cron: is not a valid cron expression (got 'whenever')",
        "folders[0].source: source must be an absolute path (got 'data/relative')",
        "folders[1]: mirror: true and allow_delete: false contradict each other",
    ]
    assert paths.config_file.read_text() == BY_HAND
    assert not (paths.config_dir / "config.yaml.bak").exists()


@pytest.mark.parametrize(
    ("section", "key", "value", "problem"),
    [
        ("remote", "host", "evil.example", "remote.host: moved to the environment in 3.0"),
        ("notify", "url", "https://evil.example/hook", "notify.url: moved to the environment"),
        ("truenas", "api_key", "1-other", "truenas.api_key: moved to the environment in 3.0"),
    ],
)
def test_the_page_cannot_write_a_key_of_the_environment(
    editor: SettingsEditor, paths: ConfigPaths, section: str, key: str, value: str, problem: str
) -> None:
    state = editor.read()
    state.values.setdefault(section, {})[key] = value

    with pytest.raises(ConfigError, match=problem):
        editor.save(state.base, state.values)
    assert paths.config_file.read_text() == BY_HAND


def test_the_lock_on_deleting_cannot_be_written_into_the_file(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    state = editor.read()
    state.values["allow_delete"] = True
    with pytest.raises(ConfigError, match="allow_delete: lives in the environment only"):
        editor.save(state.base, state.values)
    assert paths.config_file.read_text() == BY_HAND


def test_a_file_that_changed_since_the_form_was_loaded_is_not_overwritten(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    state = editor.read()
    over_ssh = BY_HAND.replace("0 3 * * *", "0 5 * * *")
    paths.config_file.write_text(over_ssh)
    state.values["ui"]["locale"] = "es-ES"

    with pytest.raises(SettingsConflictError, match="changed since this form was loaded"):
        editor.save(state.base, state.values)
    assert paths.config_file.read_text() == over_ssh

    # Loaded again, the same change goes through, on top of the edit made by hand
    fresh = editor.read()
    fresh.values["ui"]["locale"] = "es-ES"
    editor.save(fresh.base, fresh.values)
    assert load_config(paths, EnvSettings()).schedule.cron == "0 5 * * *"


def test_an_invalid_file_cannot_be_read_as_a_form(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    paths.config_file.write_text("schedule: {cron: whenever}\n")
    with pytest.raises(ConfigError, match="not a valid cron expression"):
        editor.read()


def test_folders_can_be_added_removed_renamed_and_put_in_another_order(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    state = editor.read()
    photos = state.values["folders"][1]
    music = {"source": "/data/music", "destination": "/mnt/backup/music"}
    _, changed = editor.save(state.base, {**state.values, "folders": [photos, music]})
    assert changed == ["folders[-docs]", "folders[+music]"]
    assert [f.name for f in load_config(paths, EnvSettings()).folders] == ["photos", "music"]

    state = editor.read()
    photos, music = state.values["folders"]
    _, changed = editor.save(state.base, {**state.values, "folders": [music, photos]})
    assert changed == ["folders (their order)"]

    state = editor.read()
    state.values["folders"][0]["name"] = "songs"
    _, changed = editor.save(state.base, state.values)
    assert changed == ["folders[-music]", "folders[+songs]"]


def test_what_changed_is_named_without_its_value(monkeypatch: pytest.MonkeyPatch) -> None:
    env = EnvSettings()
    before = config_from_text("notify: {name: server-a}\n", env)
    after = config_from_text("notify: {name: a-very-private-name}\n", env)
    assert changed_names(before, after) == ["notify.name"]


def test_a_file_that_does_not_exist_yet_is_written_without_a_backup(paths: ConfigPaths) -> None:
    editor = SettingsEditor(paths, EnvSettings(), now=lambda: WHEN)
    state = editor.read()
    assert state.base == fingerprint(b"") and state.values["folders"] == []
    state.values["ui"]["clock"] = "12h"

    editor.save(state.base, state.values)

    assert load_config(paths, EnvSettings()).ui.clock == "12h"
    assert stat.S_IMODE(paths.config_file.stat().st_mode) == 0o644
    assert not Path(str(paths.config_file) + ".bak").exists()


def test_a_write_that_cannot_finish_leaves_the_file_and_nothing_half_written(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    # Something stands where the kept copy goes, so the save stops half way
    (paths.config_dir / "config.yaml.bak").mkdir()
    state = editor.read()
    state.values["ui"]["clock"] = "12h"

    with pytest.raises(IsADirectoryError):
        editor.save(state.base, state.values)

    assert paths.config_file.read_text() == BY_HAND
    assert sorted(p.name for p in paths.config_dir.iterdir() if p.name.startswith(".")) == []


WITH_OPTIONS = BY_HAND.replace(
    "    mirror: true\n", "    mirror: true\n    extra_options: ['--bwlimit=4000']\n"
)


def test_the_page_cannot_change_an_rsync_option(editor: SettingsEditor, paths: ConfigPaths) -> None:
    """An option can make rsync print or write any file the container reaches, and run a
    command on the destination: that is more than the page's login is worth."""
    paths.config_file.write_text(WITH_OPTIONS)
    state = editor.read()
    state.values["rsync"]["options"] = ["-a"]
    state.values["rsync"]["extra_options"] = ["--files-from=/run/secrets/ssh_key"]
    state.values["folders"][0]["extra_options"] = ["--rsync-path=sh -c id;rsync"]
    state.values["folders"][1]["extra_options"] = []
    state.values["folders"].append(
        {"source": "/data/music", "destination": "/mnt/backup/music", "extra_options": ["-H"]}
    )

    with pytest.raises(ConfigError) as refused:
        editor.save(state.base, state.values)

    why = "rsync options are not changed from the page, since an option can read and write other"
    assert [problem.split(": ")[0] for problem in refused.value.problems] == [
        "rsync.options",
        "rsync.extra_options",
        "folders[docs].extra_options",
        "folders[photos].extra_options",
        "folders[music].extra_options",
    ]
    assert all(why in problem for problem in refused.value.problems)
    assert paths.config_file.read_text() == WITH_OPTIONS


def test_options_written_by_hand_stay_through_a_save_of_something_else(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    paths.config_file.write_text(WITH_OPTIONS)
    state = editor.read()
    state.values["folders"][1]["excludes"] = ["*.raw"]
    state.values["ui"]["clock"] = "12h"

    _, changed = editor.save(state.base, state.values)

    assert changed == ["ui.clock", "folders[photos].excludes"]
    photos = load_config(paths, EnvSettings()).folders[1]
    assert (photos.extra_options, photos.excludes) == (["--bwlimit=4000"], ["*.raw"])


def test_a_folder_with_options_cannot_be_renamed_from_the_page(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    """A folder is known by its name, so under a new name the options would count as new."""
    paths.config_file.write_text(WITH_OPTIONS)
    state = editor.read()
    state.values["folders"][1]["name"] = "pictures"

    with pytest.raises(ConfigError, match=r"folders\[pictures\]\.extra_options: rsync options"):
        editor.save(state.base, state.values)


def test_an_edit_by_hand_that_lands_during_a_save_is_not_written_over(
    editor: SettingsEditor, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = editor.read()
    state.values["ui"]["clock"] = "12h"
    by_hand_meanwhile = BY_HAND + "history: {keep_days: 7}\n"
    checked = editor._check

    def check_while_somebody_edits(text: str) -> Config:
        config = checked(text)
        paths.config_file.write_text(by_hand_meanwhile)
        return config

    monkeypatch.setattr(editor, "_check", check_while_somebody_edits)

    with pytest.raises(SettingsConflictError):
        editor.save(state.base, state.values)

    assert paths.config_file.read_text() == by_hand_meanwhile
    assert not (paths.config_dir / "config.yaml.bak").exists()


def test_a_file_that_is_not_text_is_a_problem_not_a_crash(
    editor: SettingsEditor, paths: ConfigPaths
) -> None:
    paths.config_file.write_bytes(b"schedule:\n  cron: \xff\xfe\n")

    with pytest.raises(ConfigError, match="is not UTF-8 text"):
        editor.read()
    with pytest.raises(ConfigError, match=r"config\.yaml: is not UTF-8 text"):
        load_config(paths, EnvSettings())
