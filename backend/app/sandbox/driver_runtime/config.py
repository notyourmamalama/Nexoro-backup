# ruff: noqa: E501 - prose docstrings
"""The environment's own configuration: what the backend wrote at provision (``E2BBackend._bootstrap``).

The paths and users here are the template contract the E2B backend depends on; a test asserts they are
identical to the backend's constants. The file holds the per-environment verification key and the
identities and policy every credential is checked against. It is readable by the driver user only, and
the daemon deletes it as soon as it is loaded."""

import json
from dataclasses import dataclass, field
from uuid import UUID

from app.sandbox.egress import EgressPolicy, EgressPolicyError, parse_hosts

CONFIG_PATH = "/etc/nexoro/env.json"
RUN_DIR = "/run/nexoro"
SOCKET_PATH = f"{RUN_DIR}/act.sock"
STATUS_PATH = f"{RUN_DIR}/status"
DRIVER_USER = "nexoro-driver"
BROWSER_USER = "nexoro-browser"
START_COMMAND = "/opt/nexoro/bin/start"
ACT_COMMAND = "/opt/nexoro/bin/act"
BROWSERS_PATH = "/opt/nexoro/browsers"
CDP_HOST, CDP_PORT = "127.0.0.1", 9222
MAX_REQUEST = 65_536
MAX_LIFETIME_SECONDS = (
    3600  # the daemon exits on its own: a backstop behind the provider's sandbox timeout
)
_FIELDS = {"key", "handle", "tenant", "agent", "task", "attempt", "policy", "hosts"}
DISPLAY = ":99"  # the virtual screen of a desktop
DISPLAY_SOCKET = "/tmp/.X11-unix/X99"  # noqa: S108 - where every X server puts it
SCREEN_WIDTH, SCREEN_HEIGHT = 1024, 768  # inside the computer connector's limits


class ConfigError(Exception):
    """The configuration is unusable. ``code`` is fixed; no value is ever echoed."""

    code = "config_invalid"


@dataclass(frozen=True)
class DriverConfig:
    key: bytes = field(repr=False)
    handle: str
    tenant: UUID
    agent: UUID
    task: UUID
    attempt: int
    policy: EgressPolicy
    desktop: bool = False


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ConfigError
    return value


def parse_config(raw: str) -> DriverConfig:
    """Strict: exactly the expected fields, a 32-byte hex key, real UUIDs, hosts that are valid egress
    entries, and a policy digest that matches those hosts. Anything else is ``ConfigError``."""
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) - {"desktop"} != _FIELDS:
            raise ConfigError
        key = bytes.fromhex(data["key"])
        handle, hosts = data["handle"], data["hosts"]
        if len(key) != 32 or not isinstance(handle, str) or not 1 <= len(handle) <= 100:
            raise ConfigError
        if (
            not isinstance(data["attempt"], int)
            or isinstance(data["attempt"], bool)
            or data["attempt"] < 1
        ):
            raise ConfigError
        if not isinstance(hosts, list):
            raise ConfigError
        policy = EgressPolicy(tuple(sorted(parse_hosts(hosts))))
        if data["policy"] != policy.digest or list(policy.hosts) != hosts:
            raise ConfigError  # the hosts must be canonical and match the digest the credentials carry
        return DriverConfig(
            key, handle, UUID(data["tenant"]), UUID(data["agent"]), UUID(data["task"]),
            data["attempt"], policy, _flag(data.get("desktop", False)),
        )  # fmt: skip
    except ConfigError:
        raise
    except (ValueError, TypeError, KeyError, EgressPolicyError):
        raise ConfigError from None
