"""Error types shared by every ROA package."""

from __future__ import annotations


class RoaError(Exception):
    """Base class of every error raised by ROA code."""


class ConfigError(RoaError):
    """A setting is missing or not allowed."""


class GuardError(RoaError):
    """A write was refused by the write guard. Nothing was signed or sent."""


class DryRunOnly(GuardError):
    """The program runs in dry-run mode (the default). Only plans are produced."""


class KeyPathMissing(GuardError):
    """A live write needs a key path given by the operator on the command line."""


class MainnetNotAcknowledged(GuardError):
    """A write to mainnet needs --network finney and --i-understand-mainnet."""


class KeyFileRefused(GuardError):
    """The key file is not safe to read from: a link, another owner, open to others,
    or password-protected (a service has no one to ask)."""


class UnknownChain(GuardError):
    """The genesis hash of the connected chain is unknown or does not match the network name."""


class ChainUnavailable(RoaError):
    """The chain could not be read."""
