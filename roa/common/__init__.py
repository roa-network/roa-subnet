"""Shared parts of the ROA code: settings, the write guard, hashing, signatures, the chain."""

from .config import Mode, Settings, add_cli_arguments, settings_from_args
from .errors import (
    ChainUnavailable,
    ConfigError,
    DryRunOnly,
    GuardError,
    KeyPathMissing,
    MainnetNotAcknowledged,
    RoaError,
    UnknownChain,
)
from .guard import WriteGuard, WritePermit, load_operator_key, require_permit

__all__ = [
    "ChainUnavailable",
    "ConfigError",
    "DryRunOnly",
    "GuardError",
    "KeyPathMissing",
    "MainnetNotAcknowledged",
    "Mode",
    "RoaError",
    "Settings",
    "UnknownChain",
    "WriteGuard",
    "WritePermit",
    "add_cli_arguments",
    "load_operator_key",
    "require_permit",
    "settings_from_args",
]
