"""Every number of the no-money Introduction layer, with its own schema and hash."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Mapping

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import ConfigError

from .envelope import INTRO_DOMAINS
from .errors import IntroError
from .texts import DISCLOSURE_TEXT, NO_LINK_TEXT

INTRO_PARAMS_SCHEMA = "roa.intro-params-l0/3"
RULES_SCHEMA = "roa.intro-rules-l0/1"
BLOCKS_PER_DAY = 7200  # 12 s blocks
TESTNET_NETUID = 615


class RateNotZero(IntroError, ConfigError):
    """The no-money layer was started with a share rate other than 0."""

    def __init__(self, value: Any) -> None:
        IntroError.__init__(self, "rate-not-zero", f"share_rate_bp is {value!r}; only 0 is allowed")


def _whole(name: str, value: Any, low: int, high: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be a whole number")
    if not low <= value <= high:
        raise ConfigError(f"{name} must be from {low} to {high}")


@dataclass(frozen=True)
class IntroParams:
    # The chain the records are bound to (genesis hash, 64 hex). Required; all zeros refused.
    network_genesis: str
    # The Clerk's public address and key type. Every chained entry carries the Clerk's
    # signed attestation (ROA-INTRO-CLERK/1) over its block, day, place and all its fields,
    # so replay never trusts an unsigned field. Required; pinned into the rules hash.
    clerk: str
    clerk_key_type: str
    netuid: int = TESTNET_NETUID
    # Paid share. The no-money layer refuses any value but 0 (owner decision).
    share_rate_bp: int = 0
    max_pending_per_controller: int = 5  # per controller cluster (same coldkey OR same operator group)
    card_max_blocks: int = 30 * BLOCKS_PER_DAY
    accept_deadline_blocks: int = 7 * BLOCKS_PER_DAY

    def __post_init__(self) -> None:
        if isinstance(self.share_rate_bp, bool) or not isinstance(self.share_rate_bp, int):
            raise ConfigError("share_rate_bp must be a whole number")
        if self.share_rate_bp != 0:
            raise RateNotZero(self.share_rate_bp)
        _whole("netuid", self.netuid, 0, 65535)
        if not is_sha256_hex(self.network_genesis):
            raise ConfigError("network_genesis must be 64 lower-case hex characters")
        if self.network_genesis == "0" * 64:
            raise ConfigError("network_genesis must be the real genesis hash, not all zeros")
        for name in ("clerk", "clerk_key_type"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value or len(value) > 128:
                raise ConfigError(f"{name} must be non-empty text (the Clerk's address and key type)")
        _whole("max_pending_per_controller", self.max_pending_per_controller, 1, 100)
        _whole("card_max_blocks", self.card_max_blocks, 1, 90 * BLOCKS_PER_DAY)
        _whole("accept_deadline_blocks", self.accept_deadline_blocks, 1, 30 * BLOCKS_PER_DAY)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"schema": INTRO_PARAMS_SCHEMA}
        for item in fields(self):
            out[item.name] = getattr(self, item.name)
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IntroParams":
        wanted = {"schema"} | {item.name for item in fields(cls)}
        if not isinstance(data, Mapping) or set(data) != wanted:
            raise ConfigError("introduction params hold exactly: " + ", ".join(sorted(wanted)))
        if data["schema"] != INTRO_PARAMS_SCHEMA:
            raise ConfigError(f"schema must be {INTRO_PARAMS_SCHEMA}")
        return cls(**{name: data[name] for name in wanted if name != "schema"})

    @property
    def sha256(self) -> str:
        return hash_canonical(self.to_dict())

    @property
    def rules_sha256(self) -> str:
        """The rules a card is signed under: the params, both fixed texts and the domains."""
        return hash_canonical({"schema": RULES_SCHEMA, "params": self.to_dict(), "disclosure": DISCLOSURE_TEXT,
                               "no_link": NO_LINK_TEXT, "domains": list(INTRO_DOMAINS)})
