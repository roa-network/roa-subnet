"""Settings of the reference miner. Harmless values only; nothing here arms a write.

Read from the environment (names below) or given in code. The key path, the live
mode and the mainnet acknowledgement are command-line flags of the shared
settings (roa.common.config) and are never read from the environment.

    ROA_NETUID                  the Republic's subnet number
    ROA_VALIDATOR_URL           address of the validator's task board (https, or loopback)
    ROA_VALIDATOR_HOTKEY        public address of the validator hotkey (requests are signed FOR it)
    ROA_VALIDATOR_KEY_TYPE      sr25519 (default) or ed25519
    ROA_MINER_BIND              address to listen on (default 127.0.0.1)
    ROA_MINER_PORT              port to listen on (default 8091)
    ROA_MINER_DB                path of the miner's SQLite file
    ROA_MINER_MIN_VALUE_CENTS   smallest posted value the miner takes (default 0)
    ROA_MINER_MAX_OPEN_TASKS    how many tasks it holds at once (default 5)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from roa.common.errors import ConfigError
from roa.common.keys import ALLOWED_KEY_TYPES, SR25519, is_valid_ss58

ENV_VALIDATOR_URL = "ROA_VALIDATOR_URL"
ENV_VALIDATOR_HOTKEY = "ROA_VALIDATOR_HOTKEY"
ENV_VALIDATOR_KEY_TYPE = "ROA_VALIDATOR_KEY_TYPE"
ENV_NETUID = "ROA_NETUID"
ENV_BIND = "ROA_MINER_BIND"
ENV_PORT = "ROA_MINER_PORT"
ENV_DB = "ROA_MINER_DB"
ENV_MIN_VALUE = "ROA_MINER_MIN_VALUE_CENTS"
ENV_MAX_OPEN = "ROA_MINER_MAX_OPEN_TASKS"

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def check_service_url(url: str, what: str) -> str:
    """An https address, or plain http on the loopback interface only.

    Parsed with the standard library, so that the miner's settings need no HTTP
    client library (changed at integration; the rule itself is unchanged).
    """
    from urllib.parse import urlsplit

    if not isinstance(url, str) or not url or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise ConfigError(f"{what} is not a valid address")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        parsed.port  # raises ValueError for a port that is not a number in range
    except ValueError:
        raise ConfigError(f"{what} is not a valid address") from None
    if parsed.scheme == "https" and host:
        return url.rstrip("/")
    if parsed.scheme == "http" and host in LOOPBACK_HOSTS:
        return url.rstrip("/")
    raise ConfigError(f"{what} must be an https address (plain http is allowed on the loopback interface only)")


@dataclass(frozen=True)
class MinerConfig:
    netuid: int
    validator_url: str
    validator_hotkey: str
    validator_key_type: str = SR25519
    #: Other hotkeys allowed to push tasks to this miner: address -> key type.
    extra_trusted: Mapping[str, str] = field(default_factory=dict)
    bind: str = "127.0.0.1"
    port: int = 8091
    db_path: str = ":memory:"
    min_value_cents: int = 0
    max_open_tasks: int = 5
    #: Task kinds this miner accepts. Empty means "whatever the worker can do".
    kinds: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.netuid, bool) or not isinstance(self.netuid, int) or not 0 <= self.netuid <= 65535:
            raise ConfigError("netuid must be between 0 and 65535")
        object.__setattr__(self, "validator_url", check_service_url(self.validator_url, "the validator address"))
        if not is_valid_ss58(self.validator_hotkey):
            raise ConfigError("the validator hotkey is not a valid address")
        if self.validator_key_type not in ALLOWED_KEY_TYPES:
            raise ConfigError("the validator key type must be sr25519 or ed25519")
        for address, key_type in self.extra_trusted.items():
            if not is_valid_ss58(address) or key_type not in ALLOWED_KEY_TYPES:
                raise ConfigError("extra_trusted maps a valid address to sr25519 or ed25519")
        if not 1 <= int(self.port) <= 65535:
            raise ConfigError("the port must be between 1 and 65535")
        if self.min_value_cents < 0 or self.max_open_tasks < 1:
            raise ConfigError("min_value_cents must be 0 or more and max_open_tasks 1 or more")

    @property
    def trusted(self) -> dict[str, str]:
        """Every hotkey this miner takes signed requests and task offers from."""
        return {self.validator_hotkey: self.validator_key_type, **dict(self.extra_trusted)}

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "MinerConfig":
        def number(name: str, default: int) -> int:
            raw = environ.get(name)
            if raw in (None, ""):
                return default
            try:
                return int(raw)
            except ValueError:
                raise ConfigError(f"{name} is not a number") from None

        for name in (ENV_NETUID, ENV_VALIDATOR_URL, ENV_VALIDATOR_HOTKEY):
            if not environ.get(name):
                raise ConfigError(f"{name} is not set")
        return cls(
            netuid=number(ENV_NETUID, -1),
            validator_url=environ[ENV_VALIDATOR_URL],
            validator_hotkey=environ[ENV_VALIDATOR_HOTKEY],
            validator_key_type=environ.get(ENV_VALIDATOR_KEY_TYPE) or SR25519,
            bind=environ.get(ENV_BIND) or "127.0.0.1",
            port=number(ENV_PORT, 8091),
            db_path=environ.get(ENV_DB) or ":memory:",
            min_value_cents=number(ENV_MIN_VALUE, 0),
            max_open_tasks=number(ENV_MAX_OPEN, 5),
        )
