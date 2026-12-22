from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from remotebackups.config.env import EnvSettings, parse_pool_aliases


def test_defaults_when_nothing_is_set() -> None:
    env = EnvSettings()
    assert env.config_dir == Path("/config")
    assert env.web_host == "0.0.0.0"
    assert env.web_port == 8080
    assert env.log_level == "INFO"
    assert env.tz == "Etc/UTC"
    assert env.config_overrides() == {}


def test_overrides_only_contain_set_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REMOTE_HOST", "nas.tailnet.ts.net")
    monkeypatch.setenv("REMOTE_USER", "backup")
    monkeypatch.setenv("SCHEDULED_RSYNC_TIMEOUT", "0")
    monkeypatch.setenv("HISTORY_KEEP_DAYS", "7")
    monkeypatch.setenv("UI_DARK_THEME", "false")
    monkeypatch.setenv("UI_LOCALE", "es-ES")

    assert EnvSettings().config_overrides() == {
        "remote": {"host": "nas.tailnet.ts.net", "user": "backup"},
        "schedule": {"rsync_timeout": 0},
        "history": {"keep_days": 7},
        "ui": {"dark_theme": False, "locale": "es-ES"},
    }


def test_empty_cron_is_passed_through_so_it_disables_the_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CRON_SCHEDULE", "")
    assert EnvSettings().config_overrides() == {"schedule": {"cron": ""}}


def test_extra_options_are_shell_split(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RSYNC_EXTRA_OPTIONS", "--bwlimit=20m --exclude 'a b'")
    assert EnvSettings().config_overrides()["rsync"] == {
        "extra_options": ["--bwlimit=20m", "--exclude", "a b"]
    }


def test_truenas_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUENAS_API_KEY", "1-secret")
    monkeypatch.setenv("TRUENAS_POOL_ALIASES", "backup-disk-0:disk-0, backup-disk-1:disk-1")
    monkeypatch.setenv("TRUENAS_VERIFY_TLS", "true")
    monkeypatch.setenv("TRUENAS_USERNAME", "backup")

    truenas = EnvSettings().config_overrides()["truenas"]
    assert truenas["username"] == "backup"
    assert truenas["api_key"] == SecretStr("1-secret")
    assert truenas["pool_aliases"] == {"backup-disk-0": "disk-0", "backup-disk-1": "disk-1"}
    assert truenas["verify_tls"] is True


def test_file_variable_reads_the_secret_from_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "truenas_key"
    secret.write_text("1-from-file\n")
    monkeypatch.setenv("FILE__TRUENAS_API_KEY", str(secret))
    monkeypatch.setenv("TRUENAS_API_KEY", "1-from-env")

    assert EnvSettings().truenas_api_key == SecretStr("1-from-file")


def test_file_variable_pointing_nowhere_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FILE__SSH_PASSWORD", "/nonexistent/secret")
    # Raised by the settings source itself, so it is a bare ValueError rather than a ValidationError
    with pytest.raises(ValueError, match="FILE__SSH_PASSWORD points to an unreadable file"):
        EnvSettings()


def test_invalid_timezone_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Mars/Olympus")
    with pytest.raises(ValidationError, match="not a known IANA timezone"):
        EnvSettings()


def test_log_level_is_normalised_and_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")
    assert EnvSettings().log_level == "DEBUG"
    monkeypatch.setenv("LOG_LEVEL", "loud")
    with pytest.raises(ValidationError, match="must be one of"):
        EnvSettings()


@pytest.mark.parametrize("raw", ["no-colon", ":alias", "pool:"])
def test_malformed_pool_alias_is_an_error(raw: str) -> None:
    with pytest.raises(ValueError, match="is not 'pool:alias'"):
        parse_pool_aliases(raw)


def test_pool_aliases_tolerate_spaces_and_trailing_commas() -> None:
    assert parse_pool_aliases(" tank : disk-0 ,") == {"tank": "disk-0"}


@pytest.mark.parametrize(
    ("raw", "kept"), [("127.0.0.1", "127.0.0.1"), (" 100.64.0.9 ", "100.64.0.9"), ("::", "::")]
)
def test_web_host_takes_an_address(monkeypatch: pytest.MonkeyPatch, raw: str, kept: str) -> None:
    monkeypatch.setenv("WEB_HOST", raw)
    assert EnvSettings().web_host == kept


@pytest.mark.parametrize("raw", ["localhost", "0.0.0.0:8080", ""])
def test_web_host_refuses_anything_but_an_address(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("WEB_HOST", raw)
    with pytest.raises(ValidationError, match="must be an IPv4 or IPv6 address"):
        EnvSettings()


SIGN_IN = {
    "OIDC_ISSUER": "https://auth.example/application/o/remotebackups/",
    "OIDC_CLIENT_ID": "remotebackups",
    "OIDC_CLIENT_SECRET": "a-client-secret",
    "WEB_PUBLIC_URL": "https://backups.example",
}


def test_the_sign_in_is_off_with_nothing_set_and_on_with_all_four(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert EnvSettings().sign_in_enabled is False
    for name, value in SIGN_IN.items():
        monkeypatch.setenv(name, value)
    env = EnvSettings()
    assert env.sign_in_enabled is True
    assert env.oidc_session_hours == 12
    assert env.oidc_group is None and env.web_session_secret is None


def test_a_sign_in_set_by_half_is_refused_and_names_what_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OIDC_ISSUER", SIGN_IN["OIDC_ISSUER"])
    monkeypatch.setenv("OIDC_CLIENT_ID", SIGN_IN["OIDC_CLIENT_ID"])
    with pytest.raises(ValidationError, match="not set: OIDC_CLIENT_SECRET, WEB_PUBLIC_URL"):
        EnvSettings()


def test_the_client_secret_comes_from_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "oidc_secret"
    secret.write_text("from-a-file\n")
    for name, value in SIGN_IN.items():
        if name != "OIDC_CLIENT_SECRET":
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("FILE__OIDC_CLIENT_SECRET", str(secret))
    env = EnvSettings()
    assert env.oidc_client_secret == SecretStr("from-a-file")
    assert "from-a-file" not in repr(env)


def test_the_public_address_must_be_a_url(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in SIGN_IN.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("WEB_PUBLIC_URL", "backups.example")
    with pytest.raises(ValidationError, match="must start with http:// or https://"):
        EnvSettings()


def test_the_read_token_needs_a_lock_to_stand_beside(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_READ_TOKEN", "a-token-that-only-reads")
    with pytest.raises(ValidationError, match="nothing is locked"):
        EnvSettings()

    monkeypatch.setenv("WEB_TOKEN", "a-token-that-only-reads")
    with pytest.raises(ValidationError, match="WEB_READ_TOKEN must differ from WEB_TOKEN"):
        EnvSettings()

    monkeypatch.setenv("WEB_TOKEN", "correct-horse-battery-staple")
    assert EnvSettings().web_read_token == SecretStr("a-token-that-only-reads")


def test_short_secrets_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_TOKEN", "correct-horse-battery-staple")
    monkeypatch.setenv("WEB_READ_TOKEN", "short")
    with pytest.raises(ValidationError, match="at least 16 characters"):
        EnvSettings()
    monkeypatch.setenv("WEB_READ_TOKEN", "a-token-that-only-reads")
    monkeypatch.setenv("WEB_SESSION_SECRET", "too-short")
    with pytest.raises(ValidationError, match="at least 32 characters"):
        EnvSettings()
