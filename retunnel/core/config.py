"""Configuration management for ReTunnel client."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import conf_store
from .conf_store import ConfigUnreadable
from .exceptions import ConfigurationError

_REFERENCE = re.compile(r"\$\{([^}]*)\}")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def get_config_dir() -> Path:
    """Get the configuration directory path."""
    config_dir = os.environ.get("RETUNNEL_CONFIG_DIR")
    if config_dir:
        return Path(config_dir)
    return Path.home() / ".retunnel"


def _from_environment(match: re.Match[str]) -> str:
    name = match.group(1)
    if not _NAME.fullmatch(name):
        start = _NAME.match(name)
        raise ConfigurationError(
            f"${{{start.group() if start else ''}...}} is not supported: "
            "write ${NAME} with the name of one environment variable"
        )
    value = os.environ.get(name)
    if value is None:
        raise ConfigurationError(f"environment variable {name} is not set")
    return value


def _describe(exc: ValidationError, data: dict[str, Any]) -> str:
    """The first problem and where it is, without the value it holds."""
    first = exc.errors(include_input=False, include_url=False)[0]
    where = list(first["loc"])
    message = first["msg"].removeprefix("Value error, ")
    if first["type"] == "extra_forbidden":
        message = "unknown key"
    if len(where) > 1 and where[0] == "tunnels":
        tunnels = data["tunnels"]
        entry = tunnels[where[1]] if isinstance(where[1], int) else None
        name = entry.get("name") if isinstance(entry, dict) else None
        label = f"tunnel {name or where[1]}"
        where = [label, *where[2:]]
    return ": ".join([*(str(part) for part in where), message])


class TunnelDefinition(BaseModel):
    """Configuration for a single tunnel."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Tunnel name")
    protocol: str = Field(description="Protocol (http/tcp)")
    local_port: int = Field(ge=1, le=65535, description="Local port to expose")
    subdomain: str | None = Field(default=None)
    hostname: str | None = Field(default=None)
    auth: str | None = Field(default=None)
    inspect: bool = Field(default=True)

    @field_validator("protocol")
    def validate_protocol(cls, v: str) -> str:
        """Validate protocol is supported."""
        if v not in ("http", "tcp"):
            raise ValueError(f"Unsupported protocol: {v}")
        return v

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        """Refuse a password without a user name, and two names at once."""
        if self.auth is not None and ":" not in self.auth:
            raise ValueError("'auth' must be user:password")
        if self.hostname and self.subdomain:
            raise ValueError(
                "'hostname' and 'subdomain' are mutually exclusive"
            )
        return self


class ClientConfig(BaseSettings):
    """ReTunnel client configuration."""

    model_config = SettingsConfigDict(
        env_prefix="RETUNNEL_",
        env_file=".env",
        extra="ignore",
    )

    server_addr: str | None = Field(
        default=None,
        description="ReTunnel server address, wss://retunnel.net if unset",
    )
    auth_token: str | None = Field(
        default=None,
        description="Authentication token",
    )
    region: str | None = Field(
        default=None,
        description="Preferred region",
    )
    log_level: str = Field(
        default="INFO",
        description="Logging level",
    )
    tunnels: list[TunnelDefinition] = Field(
        default_factory=list,
        description="Tunnel definitions",
    )

    @field_validator("log_level")
    def validate_log_level(cls, v: str) -> str:
        """Accept the levels of the --log-level option, in any case."""
        if v.upper() not in LOG_LEVELS:
            raise ValueError("must be " + ", ".join(LOG_LEVELS))
        return v.upper()

    @classmethod
    def from_yaml(cls, path: Path) -> ClientConfig:
        """Load configuration from YAML file."""
        with open(path) as f:
            data = yaml.safe_load(f)
        data = {} if data is None else cls._substitute_env_vars(data)
        if not isinstance(data, dict):
            raise ConfigurationError(f"{path} must hold a mapping")
        unknown = [str(k) for k in data if k not in cls.model_fields]
        if unknown:
            raise ConfigurationError(f"{path}: unknown key {unknown[0]!r}")
        if data.get("tunnels") is None:
            data.pop("tunnels", None)
        try:
            return cls(**data)
        except ValidationError as exc:
            raise ConfigurationError(
                f"{path}: {_describe(exc, data)}"
            ) from None

    @staticmethod
    def _substitute_env_vars(data: Any) -> Any:
        """Replace every ${NAME} in the strings of a loaded document."""
        if isinstance(data, str):
            return _REFERENCE.sub(_from_environment, data)
        if isinstance(data, dict):
            return {
                k: ClientConfig._substitute_env_vars(v)
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [ClientConfig._substitute_env_vars(item) for item in data]
        return data

    def save(self, path: Path | None = None) -> None:
        """Save configuration to file."""
        if path is None:
            path = self.get_default_config_file()

        # Ensure parent directory exists
        path.parent.mkdir(parents=True, exist_ok=True)

        # Save as JSON
        with open(path, "w") as f:
            json.dump(self.model_dump(exclude_none=True), f, indent=2)

    @classmethod
    def load(cls, path: Path | None = None) -> ClientConfig:
        """Load configuration from file."""
        if path is None:
            path = cls().get_default_config_file()

        if not path.exists():
            # Return defaults if file doesn't exist
            return cls()

        with open(path) as f:
            data = json.load(f)

        return cls(**data)

    def get_default_config_file(self) -> Path:
        """Get the default configuration file path."""
        return get_config_dir() / "config.json"


class AuthConfig:
    """Authentication configuration stored in user home."""

    CONFIG_PATH = Path.home() / ".retunnel.conf"

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self.unreadable: ConfigUnreadable | None = None
        self.load()

    def load(self) -> None:
        """Load configuration; an unreadable file is recorded, not erased."""
        try:
            self._data = conf_store.read(self.CONFIG_PATH) or {}
            self.unreadable = None
        except ConfigUnreadable as exc:
            self._data = {}
            self.unreadable = exc

    def _set(
        self, key: str, value: str | None, *, recover: bool = False
    ) -> None:
        def change(d: dict[str, Any]) -> None:
            if value:
                d[key] = value
            else:
                d.pop(key, None)

        self._data = conf_store.update(
            self.CONFIG_PATH, change, replace_unreadable=recover
        )
        self.unreadable = None

    @property
    def auth_token(self) -> str | None:
        """Get stored authentication token."""
        return self._data.get("auth_token")

    @auth_token.setter
    def auth_token(self, value: str | None) -> None:
        """Set authentication token (explicit recovery: may replace a corrupt file)."""
        self._set("auth_token", value, recover=True)

    @property
    def api_key(self) -> str | None:
        """Get API key (legacy support)."""
        return self._data.get("api_key")

    @api_key.setter
    def api_key(self, value: str | None) -> None:
        """Set API key (legacy support)."""
        self._set("api_key", value)

    def clear(self) -> None:
        """Clear all configuration."""
        self._data = conf_store.update(
            self.CONFIG_PATH, lambda d: d.clear(), replace_unreadable=True
        )
        self.unreadable = None
