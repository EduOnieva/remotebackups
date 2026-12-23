"""Read `config.yaml`, add what the environment holds, and validate, or explain what is wrong.

Since 3.0 every setting has one home. The file says what is copied, when and how, and how the
page looks. The environment says whom the container talks to and with which keys. Nothing can
be set in both places, so nothing overrides anything.
"""

import logging
from collections.abc import Hashable
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml
from pydantic import SecretStr, ValidationError

from remotebackups.config.env import EnvSettings
from remotebackups.config.paused import Pauses
from remotebackups.config.schema import Config
from remotebackups.paths import ConfigPaths

logger = logging.getLogger(__name__)

EXAMPLE_TEXT = (files("remotebackups.config") / "config.example.yaml").read_text(encoding="utf-8")

# The settings that live in the environment only, and the variable that holds each. The file
# may not hold them; the loader fills them into the configuration from there, so the rest of
# the code reads `config.remote.host` as before
ENVIRONMENT_KEYS: dict[tuple[str, str], str] = {
    ("remote", "host"): "REMOTE_HOST",
    ("remote", "user"): "REMOTE_USER",
    ("remote", "port"): "REMOTE_PORT",
    ("remote", "ssh_key"): "SSH_KEY",
    ("remote", "password"): "SSH_PASSWORD",
    ("remote", "host_key_policy"): "SSH_HOST_KEY_POLICY",
    ("remote", "host_key"): "SSH_HOST_KEY",
    ("truenas", "host"): "TRUENAS_HOST",
    ("truenas", "api_key"): "TRUENAS_API_KEY",
    ("truenas", "username"): "TRUENAS_USERNAME",
    ("truenas", "verify_tls"): "TRUENAS_VERIFY_TLS",
    ("notify", "url"): "NOTIFY_URL",
}
# The same for a setting that stands outside every section
ENVIRONMENT_TOP_LEVEL: dict[str, str] = {"allow_delete": "ALLOW_DELETE"}
SECRET_VARIABLES = frozenset({"SSH_PASSWORD", "TRUENAS_API_KEY", "NOTIFY_URL"})
# Keys of 2.x that are gone altogether, and what to do instead
REMOVED_KEYS: dict[tuple[str, str], str] = {
    ("truenas", "enabled"): "the TrueNAS card is on when TRUENAS_API_KEY is set",
    ("rsync", "preserve_ownership"): "write rsync.ownership: preserve, or off",
}
# A section the file may not hold at all, not even empty
ENVIRONMENT_SECTIONS = frozenset({"remote"})
# Sections that are a group of keys, so a bare heading says nothing. `folders` is not one: a
# list of folders that ended up empty is worth an error
KEY_SECTIONS = frozenset(Config.model_fields) - {"folders"}


class ConfigError(Exception):
    """One or more problems with the configuration, each already phrased for a human."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def load_config(paths: ConfigPaths, env: EnvSettings) -> Config:
    """The effective configuration: the file's settings and the environment's, each from its
    one home, plus what the UI paused."""
    content = file_content(paths.config_file)
    config = config_from_text(decoded(content, str(paths.config_file)), env, str(paths.config_file))
    pauses = Pauses(paths.pauses_file).read()
    config.set_paused(pauses.folders)
    config.set_schedule_paused(pauses.schedule)
    return config


def file_content(path: Path) -> bytes:
    """What config.yaml holds; nothing when there is none. A file that cannot be read is a
    problem of the configuration too, so whoever asks every minute goes on asking."""
    try:
        return path.read_bytes() if path.exists() else b""
    except OSError as exc:
        raise ConfigError([f"{path}: cannot be read ({exc.strerror})"]) from exc


def decoded(content: bytes, where: str) -> str:
    """The file's bytes as text. A file that is not UTF-8 is a problem of the configuration
    like any other, not a crash of whoever reads it."""
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(
            [f"{where}: is not UTF-8 text ({exc.reason} at byte {exc.start})"]
        ) from exc


def config_from_text(text: str, env: EnvSettings, where: str = "config.yaml") -> Config:
    """What a config.yaml with this text gives, together with the environment.

    The one check of the file: at start, before every run, and for whoever wants to know
    whether a text would be accepted before it is written.
    """
    problems, kept = _only_file_keys(_parse(text, where))
    try:
        config = Config.model_validate(_with_environment(kept, env))
    except ValidationError as exc:
        raise ConfigError(problems + format_validation_errors(exc)) from exc
    if problems:
        raise ConfigError(problems)
    return config


def ensure_config_files(paths: ConfigPaths) -> bool:
    """Create config.yaml from the commented example when missing.

    Returns True when it was created, so the caller can tell the user. The example itself
    is not written to /config: `print-example-config` prints the current one on demand.
    """
    if paths.config_file.exists():
        return False
    paths.config_file.write_text(EXAMPLE_TEXT, encoding="utf-8")
    logger.warning(
        "No config.yaml found; wrote a commented example to %s. Add your folders and rerun",
        paths.config_file,
    )
    return True


def split_homes(
    config: Config, *, redact: bool, minimal: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The configuration as its two homes: what config.yaml may hold, and the environment's
    settings under their variables' names.

    `minimal` leaves out of the file's part every key that has its default value, which is
    how the page writes the file. Secrets are masked unless asked otherwise.
    """
    data = _reveal_secrets(
        config.model_dump(mode="json" if redact else "python", exclude_defaults=minimal)
    )
    environment: dict[str, Any] = {}
    for (section, key), variable in ENVIRONMENT_KEYS.items():
        value = data.get(section, {}).pop(key, None)
        if value is not None:
            environment[variable] = value
    for key, variable in ENVIRONMENT_TOP_LEVEL.items():
        value = data.pop(key, None)
        if value is not None:
            environment[variable] = value
    for section in ENVIRONMENT_SECTIONS:
        data.pop(section, None)
    if minimal:
        data = {section: values for section, values in data.items() if values not in ({}, [])}
    return data, environment


def dump_config(config: Config, *, redact: bool) -> str:
    """The configuration as text: the file's part as YAML, then the environment's as comments.

    The YAML holds only what config.yaml may hold, so it can be written back as it is.
    Secrets are masked unless asked otherwise.
    """
    in_file, environment = split_homes(config, redact=redact)
    text = yaml.safe_dump(in_file, sort_keys=False, allow_unicode=True)
    # safe_dump cannot emit comments, and none of these is a key anyone can write in the file
    text += "# from the environment, not part of config.yaml:\n"
    for variable, value in environment.items():
        text += f"#   {variable}={str(value).lower() if isinstance(value, bool) else value}\n"
    if config.paused_folders:
        paused = ", ".join(sorted(config.paused_folders))
        text += f"# folders paused from the UI until the container restarts: {paused}\n"
    if config.schedule_paused:
        text += "# schedule paused from the UI until the container restarts\n"
    return text


def format_validation_errors(
    exc: ValidationError, secret: frozenset[str] = frozenset()
) -> list[str]:
    """One line per problem. A value is shown beside its problem, unless its field is one of
    `secret`: there the raw text reaches the check before it is wrapped as a secret."""
    problems = []
    for error in exc.errors():
        path = _dotted(error["loc"])
        if error["type"] == "extra_forbidden":
            problems.append(f"{path}: unknown key")
        elif error["type"] == "missing":
            problems.append(f"{path}: is required")
        else:
            message = error["msg"].removeprefix("Value error, ")
            shown = "" if path.partition(".")[0] in secret else _shown_input(error.get("input"))
            problems.append(f"{path}: {message}{shown}")
    return problems


class _OnceLoader(yaml.SafeLoader):
    """Refuses a key that is written twice in one place. YAML itself keeps the second, so
    another `folders:` further down would drop every folder of the first without a word. An
    empty list above is no loss: the file of the first start holds `folders: []`."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        lines: dict[str, int] = {}
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value == "<<":  # all merges count
                continue
            line = key.start_mark.line + 1
            if key.value in lines:
                raise yaml.constructor.ConstructorError(
                    problem=f"'{key.value}' is written twice, in line {lines[key.value]} and in "
                    f"line {line}, and only the second would count"
                )
            # A bare `cron:` is a value all the same: it switches the schedule off
            if value.value or not isinstance(value, yaml.CollectionNode):
                lines[key.value] = line
        return super().construct_mapping(node, deep=deep)


def _parse(text: str, where: str) -> dict[str, Any]:
    try:
        loaded = yaml.load(text, Loader=_OnceLoader)
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: a date such as 2026-02-30
        raise ConfigError([f"{where}: invalid YAML: {exc}"]) from exc
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigError([f"{where}: the top level must be a mapping of sections"])
    return loaded


def _only_file_keys(file_values: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """Take out what the file may no longer hold, with one line for each key that says where
    it lives now. What is left goes on to the ordinary validation."""
    problems: list[str] = []
    kept: dict[str, Any] = {}
    for section, values in file_values.items():
        if section in ENVIRONMENT_TOP_LEVEL:
            problems.append(
                f"{section}: lives in the environment only: set {ENVIRONMENT_TOP_LEVEL[section]}, "
                "and take the key out of config.yaml"
            )
            continue
        if not isinstance(values, dict):
            if section in ENVIRONMENT_SECTIONS:
                problems.append(
                    f"{section}: this section moved to the environment in 3.0; take it out of "
                    "config.yaml"
                )
            elif values is not None or section not in KEY_SECTIONS:
                kept[section] = values
            continue
        rest = {}
        for key, value in values.items():
            variable = ENVIRONMENT_KEYS.get((section, key))
            if variable is not None:
                how = f"set {variable}"
                if variable in SECRET_VARIABLES:
                    how += f", best as FILE__{variable}"
                problems.append(
                    f"{section}.{key}: moved to the environment in 3.0: {how}, and take the "
                    "key out of config.yaml"
                )
            elif (section, key) in REMOVED_KEYS:
                problems.append(f"{section}.{key}: removed in 3.0: {REMOVED_KEYS[section, key]}")
            else:
                rest[key] = value
        # An emptied `remote:` is left out; one with an unknown key goes on to be reported
        if rest or section not in ENVIRONMENT_SECTIONS:
            kept[section] = rest
    return problems, kept


def _with_environment(file_values: dict[str, Any], env: EnvSettings) -> dict[str, Any]:
    """The file's settings with the environment's own added: two homes, no key in both."""
    merged = dict(file_values)
    for key, variable in ENVIRONMENT_TOP_LEVEL.items():
        merged[key] = getattr(env, variable.lower())
    for (section, key), variable in ENVIRONMENT_KEYS.items():
        value = getattr(env, variable.lower())
        if value is None:
            continue
        current = merged.get(section, {})
        # A section the file wrote as something else than a mapping is the validation's to report
        if isinstance(current, dict):
            merged[section] = {**current, key: value}
    return merged


def _dotted(loc: tuple[int | str, ...]) -> str:
    text = ""
    for part in loc:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else part)
    return text or "config"


def _shown_input(value: Any) -> str:
    if value is None or isinstance(value, dict | list | SecretStr):
        return ""
    return f" (got {value!r})"


def _reveal_secrets(value: Any) -> Any:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, dict):
        return {key: _reveal_secrets(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_reveal_secrets(item) for item in value]
    if hasattr(value, "value"):  # StrEnum members dump as themselves in python mode
        return value.value
    return value
