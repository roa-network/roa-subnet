"""Settings.

The defaults are the safe ones:

- network "local" (a chain on this machine), never mainnet;
- mode "dry-run": the program plans and prints, it does not sign or send;
- no key path.

Three values can only be given on the command line, by the operator, for one run:
the live mode (--live), the mainnet acknowledgement (--i-understand-mainnet) and
the key path (--key-path). They are never read from the environment or from a file,
so that a stray variable cannot arm a write. A network name read from the
environment is used for reading only: it does not count as "given explicitly".
"""

from __future__ import annotations

import argparse
import enum
from dataclasses import dataclass, replace
from typing import Mapping, Optional

from bittensor.settings import FINNEY_GENESIS_HASH

from .errors import ConfigError

NETWORK_LOCAL = "local"
NETWORK_TEST = "test"
NETWORK_FINNEY = "finney"

#: Networks the ROA programs accept. "finney" is mainnet.
KNOWN_NETWORKS = (NETWORK_LOCAL, NETWORK_TEST, NETWORK_FINNEY)

#: Genesis hash of mainnet, as the installed SDK states it (bittensor.settings).
MAINNET_GENESIS_HASH = FINNEY_GENESIS_HASH.lower()

#: The only proxy type the operator's key is given (Incentive Mechanism 11.2).
WEIGHTS_PROXY_TYPE = "Weights"

ENV_NETWORK = "ROA_NETWORK"
ENV_ENDPOINT = "ROA_ENDPOINT"
ENV_NETUID = "ROA_NETUID"
ENV_VALIDATOR_HOTKEY = "ROA_VALIDATOR_HOTKEY"
ENV_DATA_DIR = "ROA_DATA_DIR"


class Mode(str, enum.Enum):
    DRY_RUN = "dry-run"
    LIVE = "live"


@dataclass(frozen=True)
class Settings:
    """Run settings. Frozen: a running program cannot switch itself to live mode."""

    network: str = NETWORK_LOCAL
    #: True only when the network name was typed on the command line for this run.
    network_explicit: bool = False
    #: Optional node address for the local or test network. Never used for finney.
    endpoint: Optional[str] = None
    netuid: Optional[int] = None
    mode: Mode = Mode.DRY_RUN
    i_understand_mainnet: bool = False
    key_path: Optional[str] = None
    #: Address of the Republic's validator hotkey (the "real" account behind the proxy).
    validator_hotkey_ss58: Optional[str] = None
    proxy_type: str = WEIGHTS_PROXY_TYPE
    data_dir: str = "./roa-data"

    def __post_init__(self) -> None:
        if self.network not in KNOWN_NETWORKS:
            raise ConfigError(
                f"unknown network {self.network!r}: use one of {', '.join(KNOWN_NETWORKS)}"
            )
        if self.netuid is not None and not 0 <= int(self.netuid) <= 65535:
            raise ConfigError("netuid must be between 0 and 65535")
        if self.endpoint is not None and self.network == NETWORK_FINNEY:
            raise ConfigError(
                "a custom endpoint cannot be combined with network finney: "
                "mainnet is reached through the SDK's own endpoints"
            )
        if self.proxy_type != WEIGHTS_PROXY_TYPE:
            raise ConfigError("the operator's proxy type is fixed to 'Weights'")
        if not isinstance(self.mode, Mode):
            raise ConfigError("mode must be a Mode value")

    @property
    def is_dry_run(self) -> bool:
        return self.mode is Mode.DRY_RUN

    @property
    def names_mainnet(self) -> bool:
        return self.network == NETWORK_FINNEY

    def require_netuid(self) -> int:
        if self.netuid is None:
            raise ConfigError("no netuid set: give --netuid (the Republic's subnet number)")
        return int(self.netuid)

    def public_summary(self) -> dict:
        """Settings for logs and reports. The key path itself is not shown."""
        return {
            "network": self.network,
            "network_explicit": self.network_explicit,
            "endpoint": self.endpoint,
            "netuid": self.netuid,
            "mode": self.mode.value,
            "i_understand_mainnet": self.i_understand_mainnet,
            "key_path_given": self.key_path is not None,
            "validator_hotkey_ss58": self.validator_hotkey_ss58,
            "proxy_type": self.proxy_type,
        }

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Settings":
        """Read the harmless settings from the environment.

        Mode, the mainnet acknowledgement and the key path are never read here.
        """
        netuid_text = environ.get(ENV_NETUID)
        try:
            netuid = int(netuid_text) if netuid_text not in (None, "") else None
        except ValueError:
            raise ConfigError(f"{ENV_NETUID} is not a number") from None
        return cls(
            network=environ.get(ENV_NETWORK, NETWORK_LOCAL) or NETWORK_LOCAL,
            network_explicit=False,
            endpoint=environ.get(ENV_ENDPOINT) or None,
            netuid=netuid,
            validator_hotkey_ss58=environ.get(ENV_VALIDATOR_HOTKEY) or None,
            data_dir=environ.get(ENV_DATA_DIR) or "./roa-data",
        )


def add_cli_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the flags every ROA program shares. All defaults are the safe ones."""
    parser.add_argument(
        "--network",
        choices=KNOWN_NETWORKS,
        default=None,
        help="chain to use: local (default), test or finney (mainnet)",
    )
    parser.add_argument("--endpoint", default=None, help="node address for local or test")
    parser.add_argument("--netuid", type=int, default=None, help="the Republic's subnet number")
    parser.add_argument(
        "--validator-hotkey",
        default=None,
        help="address of the Republic's validator hotkey (public address, never a key)",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        default=False,
        help="really sign and send. Without this flag the program only plans (dry run)",
    )
    parser.add_argument(
        "--i-understand-mainnet",
        action="store_true",
        default=False,
        help="needed with --network finney and --live for any write to mainnet",
    )
    parser.add_argument(
        "--key-path",
        default=None,
        help="path of the key file to sign with, given by the operator for this run",
    )
    parser.add_argument("--data-dir", default=None, help="folder for ROA records")


def settings_from_args(
    args: argparse.Namespace, environ: Optional[Mapping[str, str]] = None
) -> Settings:
    """Build settings from parsed flags, on top of the environment's harmless values."""
    base = Settings.from_env(environ or {})
    changes: dict = {}
    if getattr(args, "network", None) is not None:
        changes["network"] = args.network
        changes["network_explicit"] = True
    if getattr(args, "endpoint", None) is not None:
        changes["endpoint"] = args.endpoint
    if getattr(args, "netuid", None) is not None:
        changes["netuid"] = args.netuid
    if getattr(args, "validator_hotkey", None) is not None:
        changes["validator_hotkey_ss58"] = args.validator_hotkey
    if getattr(args, "data_dir", None) is not None:
        changes["data_dir"] = args.data_dir
    if getattr(args, "live", False):
        changes["mode"] = Mode.LIVE
    if getattr(args, "i_understand_mainnet", False):
        changes["i_understand_mainnet"] = True
    if getattr(args, "key_path", None) is not None:
        changes["key_path"] = args.key_path
    return replace(base, **changes)
