import os
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from remotebackups.config.env import (
    REMOVED_VARIABLES,
    SECRET_FIELDS,
    EnvSettings,
    left_over_variables,
)
from remotebackups.config.loader import ConfigError, config_from_text, format_validation_errors
from remotebackups.config.schema import HostKeyPolicy


def test_defaults_when_nothing_is_set() -> None:
    env = EnvSettings()
    assert env.config_dir == Path("/config")
    assert env.web_host == "0.0.0.0"
    assert env.web_port == 8080
    assert env.log_level == "INFO"
    assert env.tz == "Etc/UTC"
    assert (env.remote_host, env.remote_user, env.remote_port) == (None, None, None)
    assert env.truenas_api_key is None and env.notify_url is None


def test_the_destination_and_its_keys_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    monkeypatch.setenv("REMOTE_PORT", "2222")
    monkeypatch.setenv("SSH_KEY", "backup_key")
    monkeypatch.setenv("SSH_HOST_KEY_POLICY", "strict")
    monkeypatch.setenv("SSH_HOST_KEY", "ssh-ed25519 AAAAC3 nas")

    env = EnvSettings()
    assert (env.remote_host, env.remote_user, env.remote_port) == ("nas.example", "backup", 2222)
    assert env.ssh_key == "backup_key"
    assert env.ssh_host_key_policy is HostKeyPolicy.STRICT
    assert env.ssh_host_key == "ssh-ed25519 AAAAC3 nas"


def test_a_port_out_of_range_is_refused_where_it_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REMOTE_PORT", "70000")
    with pytest.raises(ValidationError, match="remote_port"):
        EnvSettings()


def test_truenas_and_webhook_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUENAS_API_KEY", "1-secret")
    monkeypatch.setenv("TRUENAS_HOST", "nas.example:8443")
    monkeypatch.setenv("TRUENAS_VERIFY_TLS", "true")
    monkeypatch.setenv("TRUENAS_USERNAME", "backup")
    monkeypatch.setenv("NOTIFY_URL", "https://ntfy.example/backups")

    env = EnvSettings()
    assert env.truenas_username == "backup"
    assert env.truenas_api_key == SecretStr("1-secret")
    assert env.truenas_host == "nas.example:8443"
    assert env.truenas_verify_tls is True
    assert env.notify_url == SecretStr("https://ntfy.example/backups")
    assert "1-secret" not in repr(env) and "ntfy.example" not in repr(env)


def test_the_webhook_must_be_a_web_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFY_URL", "ntfy.example/backups")
    with pytest.raises(ValidationError, match="must start with http:// or https://"):
        EnvSettings()


@pytest.mark.parametrize("name", sorted(REMOVED_VARIABLES))
def test_a_variable_that_moved_to_the_file_is_refused_not_ignored(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # Even empty: an empty CRON_SCHEDULE used to switch the schedule off
    monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError, match=f"{name} is no longer read: "):
        EnvSettings()


def test_every_left_over_variable_gets_its_own_line_also_as_a_file_or_in_lower_case() -> None:
    lines = left_over_variables(
        {"FILE__CRON_SCHEDULE": "/run/secrets/cron", "ui_locale": "es-ES", "REMOTE_HOST": "nas"}
    )
    assert lines == [
        "CRON_SCHEDULE is no longer read: set schedule.cron in config.yaml; take the variable out",
        "UI_LOCALE is no longer read: set ui.locale in config.yaml; take the variable out",
    ]
    assert left_over_variables({"REMOTE_HOST": "nas", "TZ": "Europe/Madrid"}) == []


def test_the_tests_run_without_left_over_variables() -> None:
    assert left_over_variables(os.environ) == []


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


def test_the_lock_on_deleting_is_open_unless_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert EnvSettings().allow_delete is True
    monkeypatch.setenv("ALLOW_DELETE", "false")
    assert EnvSettings().allow_delete is False


def test_editing_without_a_login_takes_a_second_switch_and_no_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WEB_EDIT_WITHOUT_LOGIN", "true")
    with pytest.raises(ValidationError, match="does nothing without WEB_EDIT_CONFIG"):
        EnvSettings()

    monkeypatch.setenv("WEB_EDIT_CONFIG", "true")
    assert EnvSettings().web_edit_without_login is True

    monkeypatch.setenv("WEB_TOKEN", "correct-horse-battery-staple")
    with pytest.raises(ValidationError, match="and so is a login"):
        EnvSettings()

    monkeypatch.delenv("WEB_TOKEN")
    for name, value in SIGN_IN.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError, match="and so is a login"):
        EnvSettings()


def test_editing_from_the_page_needs_a_login(monkeypatch: pytest.MonkeyPatch) -> None:
    assert EnvSettings().web_edit_config is False
    monkeypatch.setenv("WEB_EDIT_CONFIG", "true")
    with pytest.raises(ValidationError, match="WEB_EDIT_CONFIG needs a login"):
        EnvSettings()

    monkeypatch.setenv("WEB_TOKEN", "correct-horse-battery-staple")
    assert EnvSettings().web_edit_config is True

    monkeypatch.delenv("WEB_TOKEN")
    for name, value in SIGN_IN.items():
        monkeypatch.setenv(name, value)
    assert EnvSettings().web_edit_config is True


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("NOTIFY_URL", "hooks.example/abc?token=a-secret-in-the-address"),
        ("NOTIFY_URL", "https://ntfy.example/a-secret-topic?tpl=yes&t={{ .title }}"),
        ("WEB_TOKEN", "tooshort"),
        ("WEB_SESSION_SECRET", "tooshort"),
    ],
)
def test_a_refused_secret_is_never_shown(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    """The lines go to the container's log, and a webhook's address carries its token."""
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValidationError) as refused:
        EnvSettings()

    lines = format_validation_errors(refused.value, SECRET_FIELDS)
    assert len(lines) == 1 and lines[0].startswith(f"{variable.lower()}: must ")
    assert value not in lines[0] and "got" not in lines[0]


def test_a_refused_value_that_is_no_secret_is_still_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REMOTE_PORT", "70000")
    with pytest.raises(ValidationError) as refused:
        EnvSettings()
    assert "(got '70000')" in format_validation_errors(refused.value, SECRET_FIELDS)[0]


def test_an_empty_host_or_user_is_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """`REMOTE_HOST=${REMOTE_HOST}` in a compose file gives an empty value when it is unset."""
    monkeypatch.setenv("REMOTE_HOST", "")
    monkeypatch.setenv("REMOTE_USER", "  ")
    env = EnvSettings()
    assert (env.remote_host, env.remote_user) == (None, None)
    with pytest.raises(ConfigError, match="REMOTE_HOST and REMOTE_USER are required"):
        config_from_text("folders:\n  - {source: /data/docs, destination: /mnt/x}\n", env)


@pytest.mark.parametrize("blank", ["", "  "])
@pytest.mark.parametrize(
    "variable",
    [
        "REMOTE_PORT",
        "SSH_KEY",
        "SSH_PASSWORD",
        "TRUENAS_API_KEY",
        "TRUENAS_HOST",
        "TRUENAS_USERNAME",
        "NOTIFY_URL",
    ],
)
def test_an_empty_variable_is_not_set(
    monkeypatch: pytest.MonkeyPatch, variable: str, blank: str
) -> None:
    monkeypatch.setenv(variable, blank)
    assert getattr(EnvSettings(), variable.lower()) is None


@pytest.mark.parametrize(
    "variable",
    [
        "WEB_TOKEN",
        "WEB_READ_TOKEN",
        "WEB_SESSION_SECRET",
        "WEB_EDIT_CONFIG",
        "WEB_EDIT_WITHOUT_LOGIN",
        "OIDC_ISSUER",
        "OIDC_CLIENT_ID",
        "OIDC_CLIENT_SECRET",
        "OIDC_GROUP",
        "WEB_PUBLIC_URL",
        "ALLOW_DELETE",
        "SSH_HOST_KEY",
        "SSH_HOST_KEY_POLICY",
        "TRUENAS_VERIFY_TLS",
    ],
)
def test_an_empty_lock_is_refused_since_ignoring_it_would_open_it(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    for name, value in SIGN_IN.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(variable, "")
    with pytest.raises(ValidationError) as refused:
        EnvSettings()
    assert format_validation_errors(refused.value, SECRET_FIELDS)[0].startswith(variable.lower())


@pytest.mark.parametrize(
    "written", ["fd7a:115c:a1e0::1", "[fd7a:115c:a1e0::1]", " fd7a:115c:a1e0::1 "]
)
def test_an_ipv6_destination_is_kept_without_brackets(
    monkeypatch: pytest.MonkeyPatch, written: str
) -> None:
    monkeypatch.setenv("REMOTE_HOST", written)
    assert EnvSettings().remote_host == "fd7a:115c:a1e0::1"


def test_a_space_at_the_end_of_the_webhooks_address_does_no_harm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOTIFY_URL", "https://hooks.example/abc ")
    assert EnvSettings().notify_url == SecretStr("https://hooks.example/abc")


def test_a_secret_file_that_is_empty_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Taken as not set, an empty FILE__NOTIFY_URL would mean no message ever, and no word."""
    secret = tmp_path / "notify_url"
    secret.write_text("\n")
    monkeypatch.setenv("FILE__NOTIFY_URL", str(secret))
    with pytest.raises(ValueError, match=rf"FILE__NOTIFY_URL points to an empty file: {secret}"):
        EnvSettings()
