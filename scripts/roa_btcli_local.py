#!/usr/bin/env python3
"""roa-btcli-local: btcli for the ROA private local chain only (owner decision #6039 c, 2026-11-13).

Twin of scripts/roa_btcli_test.py (the testnet-only wrapper). It runs the btcli of /root/roa-btcli-venv
against the local chain of the unit roa-localchain@ (roa/cli/localchain.py) and nothing else:

- the network is always ws://127.0.0.1:19944; any other value of --network, --subtensor.network, --chain
  or --subtensor.chain_endpoint is refused, and so is any websocket endpoint given anywhere else;
- wallets live only under /root/roa-localchain/wallets (local dev keys); a wallet path elsewhere is refused;
- netuid 117 (another team's subnet on the main network) is refused even here, so that a pasted command
  can never carry it;
- btcli config and ledger commands are refused (they write global files or touch devices);
- HOME is /root/roa-localchain/btcli-home, so btcli reads and writes no global configuration.

The check is a pure function (check_args), so the tests run without btcli.
"""

from __future__ import annotations

import os
import sys
from pathlib import PurePosixPath

ENDPOINT = "ws://127.0.0.1:19944"
WALLETS = "/root/roa-localchain/wallets"
HOME = "/root/roa-localchain/btcli-home"
BTCLI = "/root/roa-btcli-venv/bin/btcli"
NETWORK_FLAGS = ("--network", "--subtensor.network", "--chain", "--subtensor.chain_endpoint")
WALLET_PATH_FLAGS = ("--wallet-path", "--wallet.path", "--wallet_path")
NETUID_FLAGS = ("--netuid", "--netuids", "--subtensor.netuid")
REFUSED_COMMANDS = ("config", "conf", "c", "ledger")
REFUSED_NETUIDS = frozenset({117})
DROPPED_ENV = ("HOME", "BT_SUBTENSOR_NETWORK", "BT_SUBTENSOR_CHAIN_ENDPOINT", "BT_NETWORK", "BT_CHAIN_ENDPOINT")


class Refused(ValueError):
    """A command the local-only wrapper does not run."""


def _split(argv: list[str]) -> list[tuple[str, str | None]]:
    """Pairs of (flag or word, value or None); '--flag=value' and '--flag value' read the same."""
    out: list[tuple[str, str | None]] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("--") and "=" in token:
            flag, value = token.split("=", 1)
            out.append((flag, value))
        elif token in NETWORK_FLAGS + WALLET_PATH_FLAGS + NETUID_FLAGS:
            if i + 1 >= len(argv):
                raise Refused(f"{token} needs a value")
            out.append((token, argv[i + 1]))
            i += 1
        else:
            out.append((token, None))
        i += 1
    return out


def _inside(path: str, root: str) -> bool:
    parts = PurePosixPath(os.path.normpath(path)).parts
    base = PurePosixPath(root).parts
    return path.startswith("/") and parts[: len(base)] == base


def check_args(argv: list[str]) -> list[str]:
    """Return the arguments btcli gets, or raise Refused. Adds --network ws://127.0.0.1:19944 if absent."""
    args = [str(a) for a in argv]
    if not args or args[0].startswith("-"):
        raise Refused("name a btcli command first, for example: subnets list")
    if args[0].lower() in REFUSED_COMMANDS:
        raise Refused(f"btcli {args[0]} is not run by the local-only wrapper")
    has_network = False
    for flag, value in _split(args):
        if value is None:
            if flag.startswith(("ws://", "wss://")) and flag != ENDPOINT:
                raise Refused("only the local chain endpoint " + ENDPOINT + " is allowed")
            if flag.lower() in ("finney", "test", "archive", "mainnet", "testnet"):
                raise Refused(f"network name {flag!r}: this wrapper talks to the local chain only")
            continue
        if flag in NETWORK_FLAGS:
            if value != ENDPOINT:
                raise Refused(f"{flag} {value}: this wrapper talks to {ENDPOINT} only")
            has_network = True
        elif flag in WALLET_PATH_FLAGS:
            if not _inside(value, WALLETS):
                raise Refused(f"wallets live under {WALLETS} only")
        elif flag in NETUID_FLAGS:
            for part in value.replace(" ", "").split(","):
                if part and part.lstrip("-").isdigit() and int(part) in REFUSED_NETUIDS:
                    raise Refused("netuid 117 is never used by ROA tools")
        elif value.startswith(("ws://", "wss://")) and value != ENDPOINT:
            raise Refused("only the local chain endpoint " + ENDPOINT + " is allowed")
    if not has_network:
        args += ["--network", ENDPOINT]
    return args


def main(argv: list[str] | None = None) -> int:
    try:
        final = check_args(list(sys.argv[1:] if argv is None else argv))
    except Refused as exc:
        print(f"roa-btcli-local: refused: {exc}", file=sys.stderr)
        return 2
    if not os.path.exists(BTCLI):
        print(f"roa-btcli-local: {BTCLI} is missing", file=sys.stderr)
        return 3
    env = {k: v for k, v in os.environ.items() if k not in DROPPED_ENV}
    env["HOME"] = HOME
    os.execve(BTCLI, [BTCLI, *final], env)
    return 0  # not reached


if __name__ == "__main__":
    raise SystemExit(main())
