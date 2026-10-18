# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Layered, validated settings.

Precedence, lowest to highest::

    config/base.yaml → config/profiles/<mode>.yaml → override files (ablations)
    → .env file → process environment → explicit arguments

``base.yaml`` holds every default, so it is the one place a tunable is defined. Any value can
be overridden with ``NUTRICART_<SECTION>__<FIELD>`` without a code change. Secrets are read
only from the environment, as ``SecretStr``, and are rejected if they appear in a YAML file.
"""

import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    SettingsConfigDict,
)

from nutricart.domain.errors import ConfigError
from nutricart.domain.models import CachePolicy, Mode, ServiceName

ENV_PREFIX: Final = "NUTRICART_"
ENV_NESTED_DELIMITER: Final = "__"
ROOT_ENV_VAR: Final = "NUTRICART_ROOT"
SecretName = Literal["GROQ_API_KEY", "FDC_API_KEY", "KROGER_CLIENT_ID", "KROGER_CLIENT_SECRET"]
_SECRET_FIELDS: Final[Mapping[SecretName, str]] = {
    "GROQ_API_KEY": "groq_api_key",
    "FDC_API_KEY": "fdc_api_key",
    "KROGER_CLIENT_ID": "kroger_client_id",
    "KROGER_CLIENT_SECRET": "kroger_client_secret",
}
# Values people paste from examples; treating them as missing stops a boot with a fake key.
_INVALID: Final = "The configuration is invalid. Each entry in errors names a field or file."
_PLACEHOLDER_SECRETS: Final = frozenset(
    {"", "changeme", "change-me", "replace-me", "your-key-here", "xxx", "todo"}
)

Probability = Annotated[float, Field(ge=0.0, le=1.0)]
PositiveFloat = Annotated[float, Field(gt=0.0, allow_inf_nan=False)]
NonNegativeFloat = Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
PositiveInt = Annotated[int, Field(ge=1)]


class Section(BaseModel):
    """Base for settings sections: unknown keys are typos, so they fail at startup."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class PathSettings(Section):
    """Locations relative to the project root unless absolute."""

    data_dir: Path
    kg_dir: Path
    cache_db: Path
    traces_dir: Path


class CacheSettings(Section):
    """Response cache behaviour; offline mode is read-only by definition."""

    policy: CachePolicy
    busy_timeout_s: PositiveFloat


class RetryPolicy(Section):
    """Bounded exponential backoff with full jitter, applied to idempotent calls only."""

    max_attempts: Annotated[int, Field(ge=1, le=10)]
    base_delay_s: PositiveFloat
    max_delay_s: PositiveFloat

    @model_validator(mode="after")
    def _ceiling_above_base(self) -> Self:
        if self.max_delay_s < self.base_delay_s:
            raise ValueError("max_delay_s must be at least base_delay_s")
        return self


class RateLimitPolicy(Section):
    """A token bucket for one outbound port."""

    rate_per_s: PositiveFloat
    burst: PositiveInt
    max_wait_s: NonNegativeFloat


class RateLimits(Section):
    """Outbound rate limits, one bucket per port."""

    llm: RateLimitPolicy
    nutrients: RateLimitPolicy
    commerce: RateLimitPolicy

    def for_service(self, service: ServiceName) -> RateLimitPolicy:
        """Return the policy for one port."""
        policies: Mapping[ServiceName, RateLimitPolicy] = {
            "llm": self.llm,
            "nutrients": self.nutrients,
            "commerce": self.commerce,
        }
        return policies[service]


class FaultPolicy(Section):
    """Fault injection for evaluation and the demo's fault toggle."""

    enabled: bool
    services: frozenset[ServiceName]
    p_timeout: Probability
    p_rate_limit: Probability
    p_server_error: Probability
    p_malformed: Probability
    retry_after_s: NonNegativeFloat

    @model_validator(mode="after")
    def _probabilities_fit(self) -> Self:
        total = self.p_timeout + self.p_rate_limit + self.p_server_error + self.p_malformed
        if total > 1.0 and not math.isclose(total, 1.0):
            raise ValueError("fault probabilities must sum to at most 1")
        return self


class TracingSettings(Section):
    """OpenTelemetry spans exported as JSONL under ``paths.traces_dir``."""

    enabled: bool


class LoggingSettings(Section):
    """Structured JSON logging."""

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class ApiSettings(Section):
    """HTTP interface. Binds to loopback unless explicitly overridden (e.g. in a container)."""

    host: Annotated[str, Field(min_length=1)]
    port: Annotated[int, Field(ge=1, le=65535)]
    cors_origins: tuple[str, ...]
    rate_limit_per_minute: PositiveInt
    rate_limit_burst: PositiveInt
    rate_limit_max_clients: PositiveInt
    max_body_bytes: PositiveInt
    docs_enabled: bool
    healthcheck_timeout_s: PositiveFloat


class Settings(BaseSettings):
    """The validated configuration of one process. Build it with :func:`load_settings`."""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=ENV_NESTED_DELIMITER,
        extra="forbid",
        frozen=True,
        case_sensitive=False,
    )

    mode: Mode
    seed: Annotated[int, Field(ge=0)]
    required_secrets: frozenset[SecretName] = frozenset()
    paths: PathSettings
    cache: CacheSettings
    retry: RetryPolicy
    rate_limits: RateLimits
    faults: FaultPolicy
    tracing: TracingSettings
    logging: LoggingSettings
    api: ApiSettings
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")
    fdc_api_key: SecretStr | None = Field(default=None, validation_alias="FDC_API_KEY")
    kroger_client_id: SecretStr | None = Field(default=None, validation_alias="KROGER_CLIENT_ID")
    kroger_client_secret: SecretStr | None = Field(
        default=None, validation_alias="KROGER_CLIENT_SECRET"
    )

    _root: Path = PrivateAttr(default_factory=Path.cwd)

    @model_validator(mode="after")
    def _mode_rules(self) -> Self:
        if self.mode == "offline" and self.cache.policy != "read_only":
            raise ValueError(
                "offline mode reads only committed fixtures, so cache.policy must be read_only"
            )
        missing = sorted(name for name in self.required_secrets if self.secret(name) is None)
        if missing:
            raise ValueError(
                f"{self.mode} mode needs these environment variables: {', '.join(missing)}"
            )
        return self

    @property
    def root(self) -> Path:
        """The project root that relative paths resolve against."""
        return self._root

    def resolve(self, path: Path) -> Path:
        """Resolve a configured path against the project root."""
        return path if path.is_absolute() else self._root / path

    def secret(self, name: SecretName) -> SecretStr | None:
        """Return a secret, treating empty and placeholder values as absent."""
        value: SecretStr | None = getattr(self, _SECRET_FIELDS[name])
        if value is None or value.get_secret_value().strip().lower() in _PLACEHOLDER_SECRETS:
            return None
        return value

    def secret_values(self) -> tuple[str, ...]:
        """Every configured secret value, for the log and trace redactor only."""
        return tuple(
            secret.get_secret_value()
            for name in _SECRET_FIELDS
            if (secret := self.secret(name)) is not None
        )


def env_var_names() -> tuple[str, ...]:
    """Every environment variable the configuration reads, for docs and drift tests."""
    names: list[str] = [ROOT_ENV_VAR]

    def walk(model: type[BaseModel], prefix: str) -> None:
        for field_name, field in model.model_fields.items():
            annotation = field.annotation
            if isinstance(field.validation_alias, str):
                names.append(field.validation_alias)
            elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
                walk(annotation, f"{prefix}{field_name.upper()}{ENV_NESTED_DELIMITER}")
            else:
                names.append(f"{prefix}{field_name.upper()}")

    walk(Settings, ENV_PREFIX)
    return tuple(names)


def load_settings(
    *,
    root: Path | None = None,
    mode: Mode | None = None,
    overrides: Sequence[Path] = (),
    use_env_file: bool = True,
) -> Settings:
    """Load, merge and validate configuration, failing fast with a safe message.

    Args:
        root: Project root. Defaults to ``$NUTRICART_ROOT``, then the working directory.
        mode: Forces a mode, overriding ``NUTRICART_MODE`` and ``base.yaml``.
        overrides: Extra YAML files merged after the profile, such as an ablation config.
        use_env_file: Whether to read ``<root>/.env``. Tests turn this off.

    Returns:
        The validated settings.

    Raises:
        ConfigError: A file is missing or malformed, a value is invalid, a secret appears in
            YAML, or a secret the mode requires is absent. The message names fields and
            variables, never values.
    """
    project_root = (root or Path(os.environ.get(ROOT_ENV_VAR) or Path.cwd())).resolve()
    config_dir = project_root / "config"
    base = _read_yaml(config_dir / "base.yaml", project_root)
    env_layer = EnvSettingsSource(Settings)()
    env_file = project_root / ".env"
    dotenv_layer: dict[str, Any] = (
        DotEnvSettingsSource(Settings, env_file=env_file)()
        if use_env_file and env_file.is_file()
        else {}
    )

    selected = mode or env_layer.get("mode") or dotenv_layer.get("mode") or base.get("mode")
    if selected not in get_args(Mode):
        raise ConfigError(
            _INVALID,
            errors={"mode": [f"Must be one of: {', '.join(get_args(Mode))}."]},
        )
    profile = _read_yaml(config_dir / "profiles" / f"{selected}.yaml", project_root)
    yaml_layers = [base, profile, *(_read_yaml(path, project_root) for path in overrides)]
    for layer in yaml_layers:
        _reject_secrets(layer)

    merged = _deep_merge(*yaml_layers, dotenv_layer, env_layer, {"mode": selected})
    try:
        settings = Settings.model_validate(merged)
    except ValidationError as exc:
        # Built from loc and msg only: the original error embeds input values, which can
        # include secrets, so it is deliberately not chained.
        raise ConfigError(_INVALID, errors=_field_errors(exc)) from None
    settings._root = project_root
    return settings


def _read_yaml(path: Path, root: Path) -> dict[str, Any]:
    shown = path.relative_to(root) if path.is_relative_to(root) else path.name
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(_INVALID, errors={str(shown): ["The file does not exist."]}) from None
    except yaml.YAMLError:
        raise ConfigError(_INVALID, errors={str(shown): ["The file is not valid YAML."]}) from None
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigError(_INVALID, errors={str(shown): ["The top level must be a mapping."]})
    return loaded


def _reject_secrets(layer: Mapping[str, Any]) -> None:
    forbidden = {name.lower() for name in _SECRET_FIELDS} | set(_SECRET_FIELDS.values())
    found = sorted(key for key in layer if key.lower() in forbidden)
    if found:
        raise ConfigError(
            _INVALID,
            errors={key: ["Secrets must come from the environment, never YAML."] for key in found},
        )


def _deep_merge(*layers: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for layer in layers:
        for key, value in layer.items():
            current = merged.get(key)
            if isinstance(current, dict) and isinstance(value, Mapping):
                merged[key] = _deep_merge(current, value)
            else:
                merged[key] = value
    return merged


def _field_errors(exc: ValidationError) -> dict[str, list[str]]:
    errors: dict[str, list[str]] = {}
    for error in exc.errors(include_input=False, include_url=False):
        key = ".".join(str(part) for part in error["loc"]) or "settings"
        errors.setdefault(key, []).append(error["msg"])
    return errors
