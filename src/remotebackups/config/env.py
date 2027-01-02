"""Environment variables: where the container is, whom it talks to, with which keys, its locks.

Since 3.0 no setting lives here and in `config.yaml` too: the file says what is copied, when
and how, and nothing here overrides it. `FILE__<VAR>` (a path whose contents become the value,
the linuxserver convention for Docker secrets) beats a plain `<VAR>`.
"""

import ipaddress
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Self, get_args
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
# Variables of 2.x whose setting lives in config.yaml only since 3.0, and what to do instead.
# One that is still set is refused, not ignored: ignoring CRON_SCHEDULE would quietly put the
# schedule back to its default, and ignoring RSYNC_EXTRA_OPTIONS would drop a bandwidth limit
REMOVED_VARIABLES = {
    "CRON_SCHEDULE": "set schedule.cron in config.yaml",
    "SCHEDULED_RSYNC_TIMEOUT": "set schedule.rsync_timeout in config.yaml",
    "RSYNC_EXTRA_OPTIONS": "set rsync.extra_options in config.yaml",
    "TRUENAS_POOL_ALIASES": "set truenas.pool_aliases in config.yaml",
    "TRUENAS_ENABLED": "the TrueNAS card is on when TRUENAS_API_KEY is set",
    "NOTIFY_NAME": "set notify.name in config.yaml",
    "UI_DARK_THEME": "set ui.dark_theme in config.yaml",
    "UI_LOCALE": "set ui.locale in config.yaml",
    "UI_CLOCK": "set ui.clock in config.yaml",
    "HISTORY_KEEP_DAYS": "set history.keep_days in config.yaml",
}


def left_over_variables(environ: Mapping[str, str]) -> list[str]:
    """One line for each variable that 3.0 no longer reads and that is still set, even empty:
    an empty CRON_SCHEDULE used to switch the schedule off."""
    names = {name.upper() for name in environ}
    return [
        f"{name} is no longer read: {instead}; take the variable out"
        for name, instead in REMOVED_VARIABLES.items()
        if name in names or FILE_PREFIX + name in names
    ]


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
        if not value.strip():
            # Not a placeholder, as an empty variable may be: a secret that was never written
            raise ValueError(f"{FILE_PREFIX}{field_name.upper()} points to an empty file: {path}")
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
    # The page may change config.yaml (config/editor.py). Off unless asked for, and only
    # behind a login, unless the second switch says in so many words that none is wanted: a
    # token's line that went missing must not open the editor
    web_edit_config: bool = False
    web_edit_without_login: bool = False
    # The instance's lock on deleting: false means no run ever passes --delete. It lives here,
    # out of the page's reach, since the page may edit all of config.yaml (web/settings.py)
    allow_delete: bool = True
    log_level: str = "INFO"
    tz: str = "Etc/UTC"

    # The destination, the TrueNAS that may stand behind it, and the webhook: other hosts
    # and the keys to them. The loader puts them into the configuration (config/loader.py)
    remote_host: str | None = None
    remote_user: str | None = None
    remote_port: int | None = Field(None, ge=1, le=65535)
    ssh_key: str | None = None
    ssh_password: SecretStr | None = None
    ssh_host_key_policy: HostKeyPolicy | None = None
    # A pinned "ssh-ed25519 AAAA..." line; implies the strict policy
    ssh_host_key: str | None = None
    truenas_api_key: SecretStr | None = None
    truenas_host: str | None = None
    truenas_username: str | None = None
    truenas_verify_tls: bool | None = None
    notify_url: SecretStr | None = None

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

    @field_validator(
        "remote_host",
        "remote_user",
        "remote_port",
        "ssh_key",
        "ssh_password",
        "truenas_api_key",
        "truenas_host",
        "truenas_username",
        "notify_url",
        mode="before",
    )
    @classmethod
    def blank_is_unset(cls, value: Any) -> Any:
        # `REMOTE_HOST=${REMOTE_HOST}` in a compose file gives an empty value, not none
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator(
        "ssh_host_key", "oidc_client_id", "oidc_client_secret", "oidc_group", mode="before"
    )
    @classmethod
    def a_lock_is_never_blank(cls, value: Any) -> Any:
        # Taken as unset, an empty OIDC_GROUP would let everybody in. The other locks refuse an
        # empty value by their own rule: too short, no address, no choice
        if isinstance(value, str) and not value.strip():
            raise ValueError("is empty: give it a value, or take the variable out")
        return value

    @field_validator("remote_host", "remote_user")
    @classmethod
    def trimmed(cls, value: str | None) -> str | None:
        # An IPv6 address may come in brackets, which ssh does not take (schema.py has url_host)
        return value.strip().removeprefix("[").removesuffix("]") if value is not None else None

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

    @field_validator("notify_url")
    @classmethod
    def a_web_address(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        url = value.get_secret_value().strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        if any(sign.isspace() for sign in url):
            raise ValueError("must not have a space in it; write %20 instead")
        return SecretStr(url)

    @model_validator(mode="after")
    def nothing_left_from_2x(self) -> Self:
        problems = left_over_variables(os.environ)
        if problems:
            raise ValueError("\n".join(problems))
        return self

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
        locked = self.web_token is not None or bool(given)
        if self.web_edit_without_login and not self.web_edit_config:
            raise ValueError("WEB_EDIT_WITHOUT_LOGIN does nothing without WEB_EDIT_CONFIG=true")
        if self.web_edit_without_login and locked:
            raise ValueError(
                "WEB_EDIT_WITHOUT_LOGIN is set, and so is a login: take one of them out"
            )
        if self.web_edit_config and not locked and not self.web_edit_without_login:
            raise ValueError(
                "WEB_EDIT_CONFIG needs a login: set WEB_TOKEN or the sign-in first. Without "
                "one, whoever reaches the page could change what is copied, and where to. If "
                "that is what you want, set WEB_EDIT_WITHOUT_LOGIN=true"
            )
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


def _is_secret(annotation: object) -> bool:
    return annotation is SecretStr or SecretStr in get_args(annotation)


# A refused value of one of these is never shown: the message goes to the container's log
SECRET_FIELDS = frozenset(
    name for name, field in EnvSettings.model_fields.items() if _is_secret(field.annotation)
)
