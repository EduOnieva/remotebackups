"""Environment variables: process settings plus overrides for `config.yaml`.

Precedence inside the environment: `FILE__<VAR>` (a path whose contents become the
value, the linuxserver convention for Docker secrets) beats a plain `<VAR>`.
"""

import ipaddress
import os
import shlex
from pathlib import Path
from typing import Any, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from remotebackups.config.schema import HostKeyPolicy

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
FILE_PREFIX = "FILE__"
# The page's lock against guessing: anything shorter is a password, not a token
MIN_TOKEN_LENGTH = 16
# The key that signs the session cookie of a sign-in
MIN_SESSION_SECRET_LENGTH = 32
# The sign-in with an OpenID Connect provider is on when all of these are set, off with none
OIDC_REQUIRED = ("oidc_issuer", "oidc_client_id", "oidc_client_secret", "web_public_url")


class FileEnvSource(PydanticBaseSettingsSource):
    """Reads `FILE__<FIELD>` variables and substitutes the named file's contents."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        path = os.environ.get(FILE_PREFIX + field_name.upper())
        if path is None:
            return None, field_name, False
        try:
            value = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as exc:
            raise ValueError(
                f"{FILE_PREFIX}{field_name.upper()} points to an unreadable file: {exc}"
            ) from exc
        return value, field_name, False

    def __call__(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for field_name, field in self.settings_cls.model_fields.items():
            value, key, _ = self.get_field_value(field, field_name)
            if value is not None:
                values[key] = value
        return values


class EnvSettings(BaseSettings):
    """Everything the container reads from its environment. Unset means "not given"."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Process-level settings that are not part of config.yaml
    config_dir: Path = Path("/config")
    runtime_dir: Path = Path("/run/remotebackups")
    secrets_dir: Path = Path("/run/secrets")
    # Every address by default, so a published port works; one address narrows who can reach it
    web_host: str = "0.0.0.0"
    web_port: int = Field(8080, ge=0, le=65535)  # 0 lets the OS pick a port
    # Unset: no login, as before. Set: the page and the API want it (web/auth.py)
    web_token: SecretStr | None = None
    # A second token for dashboards: it reads the status and nothing else (web/auth.py)
    web_read_token: SecretStr | None = None
    # Sign-in with an OpenID Connect provider (web/oidc.py); the rest comes from its discovery
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    # The page's address as the browser knows it: behind a proxy the tool cannot see it
    web_public_url: str | None = None
    oidc_session_hours: int = Field(12, ge=1)
    oidc_group: str | None = None
    # Unset: a new key at every start, so a restart signs everyone out
    web_session_secret: SecretStr | None = None
    log_level: str = "INFO"
    tz: str = "Etc/UTC"

    # Overrides for config.yaml
    remote_host: str | None = None
    remote_user: str | None = None
    remote_port: int | None = None
    ssh_key: str | None = None
    ssh_password: SecretStr | None = None
    ssh_host_key_policy: HostKeyPolicy | None = None
    cron_schedule: str | None = None
    scheduled_rsync_timeout: int | None = None
    rsync_extra_options: str | None = None
    truenas_enabled: str | None = None
    truenas_api_key: SecretStr | None = None
    truenas_host: str | None = None
    truenas_username: str | None = None
    truenas_verify_tls: bool | None = None
    truenas_pool_aliases: str | None = None
    history_keep_days: int | None = None
    notify_url: SecretStr | None = None
    notify_name: str | None = None
    ui_dark_theme: bool | None = None
    ui_locale: str | None = None
    ui_clock: str | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, FileEnvSource(settings_cls), env_settings)

    @field_validator("web_host")
    @classmethod
    def an_ip_address(cls, value: str) -> str:
        # An address, not a name: the health checks must know where to ask without a lookup
        try:
            return str(ipaddress.ip_address(value.strip()))
        except ValueError as exc:
            raise ValueError("must be an IPv4 or IPv6 address, such as 127.0.0.1 or ::") from exc

    @field_validator("web_token", "web_read_token")
    @classmethod
    def long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().strip()) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"must be at least {MIN_TOKEN_LENGTH} characters, such as the output of "
                "`openssl rand -hex 24`"
            )
        return value

    @field_validator("web_session_secret")
    @classmethod
    def a_real_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().strip()) < MIN_SESSION_SECRET_LENGTH:
            raise ValueError(
                f"must be at least {MIN_SESSION_SECRET_LENGTH} characters, such as the output "
                "of `openssl rand -hex 32`"
            )
        return value

    @field_validator("oidc_issuer", "web_public_url")
    @classmethod
    def http_url(cls, value: str | None) -> str | None:
        if value is not None and not value.strip().startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def sign_in_is_whole(self) -> Self:
        given = [name for name in OIDC_REQUIRED if getattr(self, name) is not None]
        if given and len(given) < len(OIDC_REQUIRED):
            missing = ", ".join(n.upper() for n in OIDC_REQUIRED if n not in given)
            raise ValueError(
                f"the sign-in needs {', '.join(n.upper() for n in OIDC_REQUIRED)} together; "
                f"not set: {missing}"
            )
        if self.web_read_token is not None:
            if self.web_token is None and not given:
                raise ValueError(
                    "WEB_READ_TOKEN is set but neither WEB_TOKEN nor the sign-in is: nothing "
                    "is locked, so the token would mean nothing"
                )
            if self.web_token is not None and (
                self.web_read_token.get_secret_value() == self.web_token.get_secret_value()
            ):
                raise ValueError("WEB_READ_TOKEN must differ from WEB_TOKEN")
        return self

    @property
    def sign_in_enabled(self) -> bool:
        return self.oidc_issuer is not None

    @field_validator("log_level")
    @classmethod
    def known_log_level(cls, value: str) -> str:
        upper = value.strip().upper()
        if upper not in LOG_LEVELS:
            raise ValueError(f"must be one of {', '.join(LOG_LEVELS)}")
        return upper

    @field_validator("tz")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("is not a known IANA timezone") from exc
        return value

    def config_overrides(self) -> dict[str, Any]:
        """The config.yaml fragment expressed by the environment, containing only set values."""
        sections: dict[str, dict[str, Any]] = {
            "remote": {
                "host": self.remote_host,
                "user": self.remote_user,
                "port": self.remote_port,
                "ssh_key": self.ssh_key,
                "password": self.ssh_password,
                "host_key_policy": self.ssh_host_key_policy,
            },
            "schedule": {
                "cron": self.cron_schedule,
                "rsync_timeout": self.scheduled_rsync_timeout,
            },
            "rsync": {
                "extra_options": (
                    shlex.split(self.rsync_extra_options)
                    if self.rsync_extra_options is not None
                    else None
                ),
            },
            "truenas": {
                "enabled": self.truenas_enabled,
                "api_key": self.truenas_api_key,
                "host": self.truenas_host,
                "username": self.truenas_username,
                "verify_tls": self.truenas_verify_tls,
                "pool_aliases": (
                    parse_pool_aliases(self.truenas_pool_aliases)
                    if self.truenas_pool_aliases is not None
                    else None
                ),
            },
            "history": {"keep_days": self.history_keep_days},
            "notify": {"url": self.notify_url, "name": self.notify_name},
            "ui": {
                "dark_theme": self.ui_dark_theme,
                "locale": self.ui_locale,
                "clock": self.ui_clock,
            },
        }
        return {
            section: {key: value for key, value in values.items() if value is not None}
            for section, values in sections.items()
            if any(value is not None for value in values.values())
        }


def parse_pool_aliases(raw: str) -> dict[str, str]:
    """`pool:alias,pool:alias` → mapping. Malformed entries are an error, not a warning."""
    aliases: dict[str, str] = {}
    for entry in raw.split(","):
        if not entry.strip():
            continue
        pool_name, sep, alias = entry.partition(":")
        if not sep or not pool_name.strip() or not alias.strip():
            raise ValueError(f"TRUENAS_POOL_ALIASES entry '{entry.strip()}' is not 'pool:alias'")
        aliases[pool_name.strip()] = alias.strip()
    return aliases
