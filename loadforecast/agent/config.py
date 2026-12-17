"""Agent settings, read from environment variables (or CLI flags).

Nothing here is secret except the Identity client secret, which is only read
from a file (AGENT_SECRET_FILE) when a JWT is needed and is never logged.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

DEFAULT_AGENT_ID = "team_14_load_forecast"
DEFAULT_BROKER_URL = "http://103.81.84.102:8080"          # Team 2; plain HTTP, no auth yet
DEFAULT_IDENTITY_URL = "https://identity.truongson.dev"
DEFAULT_REGISTRY_URL = "https://103-180-134-53.sslip.io"  # Team 1
BROKER_RESOURCE = "urn:mi4304:staging:broker"
BROKER_SCOPES = ("broker:send", "broker:receive", "broker:ack")
AUTH_MODES = ("auto", "jwt", "off")

# Registry v1.7: 1-64 chars, starts with a letter or digit, ASCII letters / digits / _ / -
AGENT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class ConfigError(ValueError):
    pass


def default_secret_file(agent_id: str) -> Path:
    return PROJECT_ROOT / "secrets" / f"agent-{agent_id}.identity-secret"


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class AgentConfig:
    agent_id: str = DEFAULT_AGENT_ID
    broker_url: str = DEFAULT_BROKER_URL
    identity_url: str = DEFAULT_IDENTITY_URL
    registry_url: str = DEFAULT_REGISTRY_URL
    secret_file: Path | None = None       # None -> secrets/agent-<id>.identity-secret
    auth_mode: str = "auto"               # auto: JWT only over HTTPS when the secret file exists
    allow_insecure: bool = False          # allow sending a JWT over plain HTTP (testing only)
    health_host: str = "127.0.0.1"
    health_port: int = 8010
    wait: int = 20                        # GET /receive long-poll seconds (broker max 30)
    limit: int = 10                       # messages per poll (broker range 1-100)

    def __post_init__(self):
        object.__setattr__(self, "broker_url", self.broker_url.rstrip("/"))
        object.__setattr__(self, "identity_url", self.identity_url.rstrip("/"))
        object.__setattr__(self, "registry_url", self.registry_url.rstrip("/"))
        if self.secret_file is None:
            object.__setattr__(self, "secret_file", default_secret_file(self.agent_id))
        else:
            object.__setattr__(self, "secret_file", Path(self.secret_file))
        self.validate()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **overrides) -> "AgentConfig":
        """Build from environment variables; keyword overrides (e.g. CLI flags) win unless None."""
        env = os.environ if env is None else env
        values: dict = {}
        mapping = {
            "agent_id": "AGENT_ID", "broker_url": "BROKER_URL", "identity_url": "IDENTITY_URL",
            "registry_url": "REGISTRY_URL", "secret_file": "AGENT_SECRET_FILE",
            "auth_mode": "BROKER_AUTH", "health_host": "HEALTH_HOST",
        }
        for field, var in mapping.items():
            if env.get(var):
                values[field] = env[var].strip()
        for field, var in (("health_port", "HEALTH_PORT"), ("wait", "POLL_WAIT"), ("limit", "POLL_LIMIT")):
            if env.get(var):
                try:
                    values[field] = int(env[var])
                except ValueError:
                    raise ConfigError(f"{var} must be an integer, got {env[var]!r}") from None
        if env.get("ALLOW_INSECURE_BROKER"):
            values["allow_insecure"] = _flag(env["ALLOW_INSECURE_BROKER"])
        values.update({k: v for k, v in overrides.items() if v is not None})
        if "auth_mode" in values:
            values["auth_mode"] = str(values["auth_mode"]).lower()
        return cls(**values)

    def validate(self) -> None:
        if not AGENT_ID_RE.fullmatch(self.agent_id):
            raise ConfigError(f"invalid agent_id {self.agent_id!r}: 1-64 chars, letters/digits/_/-, "
                              "starting with a letter or digit")
        if self.auth_mode not in AUTH_MODES:
            raise ConfigError(f"BROKER_AUTH must be one of {AUTH_MODES}, got {self.auth_mode!r}")
        for name in ("broker_url", "identity_url", "registry_url"):
            if urlsplit(getattr(self, name)).scheme not in ("http", "https"):
                raise ConfigError(f"{name} must be an http(s) URL, got {getattr(self, name)!r}")
        if not 0 <= self.wait <= 30:
            raise ConfigError("POLL_WAIT must be between 0 and 30 seconds")
        if not 1 <= self.limit <= 100:
            raise ConfigError("POLL_LIMIT must be between 1 and 100")
        if not 1 <= self.health_port <= 65535:
            raise ConfigError("HEALTH_PORT must be a valid port number")

    @property
    def broker_is_https(self) -> bool:
        return urlsplit(self.broker_url).scheme == "https"

    @property
    def health_url(self) -> str:
        return f"http://{self.health_host}:{self.health_port}/health"

    def use_jwt(self) -> bool:
        """Whether Broker calls carry a JWT. `auto`: only over HTTPS and when the secret file exists."""
        if self.auth_mode == "off":
            return False
        if self.auth_mode == "jwt":
            return True
        return self.broker_is_https and self.secret_file.is_file()

    def read_client_secret(self) -> str:
        try:
            value = self.secret_file.read_text(encoding="utf-8-sig").strip()
        except FileNotFoundError:
            raise ConfigError(f"Identity secret file not found: {self.secret_file} "
                              "(set AGENT_SECRET_FILE)") from None
        if not value:
            raise ConfigError(f"Identity secret file is empty: {self.secret_file}")
        return value

    def describe(self) -> dict:
        """Settings safe to print: no secret values."""
        return {
            "agent_id": self.agent_id,
            "broker_url": self.broker_url,
            "identity_url": self.identity_url,
            "registry_url": self.registry_url,
            "secret_file": str(self.secret_file),
            "secret_file_exists": self.secret_file.is_file(),
            "auth_mode": self.auth_mode,
            "jwt": self.use_jwt(),
            "health_url": self.health_url,
            "poll": {"wait": self.wait, "limit": self.limit},
        }
