#!/usr/bin/env python3
"""roa-btcli-test: btcli for the Bittensor TESTNET and ROA test wallets only.

v3.1 fix pass (audits PK-2, PK-3, S2, S5). On the build host btcli is reached only through
this wrapper (installed as /root/roa-btcli-venv/bin/roa-btcli-test, a copy of this file;
standard library only). It checks the whole command line first and refuses, with exit
code 2 and the reason, anything that could touch the main network, a wallet that is not
an ROA test wallet, or the other subnet that shares the host. It signs nothing itself:
btcli still asks for the wallet password on the operator's own terminal.

Rules
  N1 The network is always the testnet. If no network option is given the wrapper adds
     "--network test" (except for the local wallet commands in LOCAL_ONLY). A network
     option must name the testnet ("test" or the testnet endpoint); any other value is
     refused: "finney", "archive", "local", any other endpoint.
  N2 A word that names the main network is refused anywhere in the line ("finney",
     "entrypoint-finney", the archive endpoint), except inside the testnet endpoint.
  N3 Hardware-key (ledger) options are refused: the testnet never uses a mainnet device.
  W1 A wallet name must be an ROA test wallet: roa-testnet, roa-<name>-test or
     roa-entrant-<n>. A hotkey option without a wallet name is refused (btcli would use a
     default coldkey from a config file).
  W2 A wallet path must be one of WALLET_PATHS.
  S1 The number 117 is refused anywhere in the line: netuid 117 is the other subnet on
     this host. (Write another number differently if it is not a netuid.)
  S2 "btcli config ..." is refused: it would change the host-wide btcli settings.
  E1 btcli runs with HOME set to ROA_BTCLI_HOME (default /root/roa-btcli-home), so the
     host-wide ~/.bittensor/config.yml is never read or written; every BT_* variable is
     removed; no graphics device is visible.

[A] Option names follow the SDK 11.3.2 btcli read on 2026-11-13 (--network/-n,
--wallet/-w/--wallet-name, --wallet-hotkey/-H, --wallet-path/-p). Stage T step T2 runs
"--help" on the installed version; any option this wrapper does not know is passed through
unchanged, and N2, N3 and S1 still scan every word of the line.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Callable, Mapping, Sequence

EXIT_REFUSED = 2
BTCLI_DEFAULT = "/root/roa-btcli-venv/bin/btcli"
HOME_DEFAULT = "/root/roa-btcli-home"
TESTNET_ENDPOINTS = ("wss://test.finney.opentensor.ai:443", "wss://test.finney.opentensor.ai")
TESTNET_VALUES = ("test",) + TESTNET_ENDPOINTS
WALLET_PATHS = ("/root/.bittensor/wallets", "/root/roa-testnet-wallets")
WALLET_NAME = re.compile(r"^roa-(?:testnet|[a-z0-9]+(?:-[a-z0-9]+)*-test|entrant-[0-9]{1,3})$")
FORBIDDEN_NETUIDS = ("117",)
MAINNET_WORDS = ("finney", "archive.chain.opentensor.ai", "entrypoint-finney")

# Normalised option names (long options: lower case, "_" and "." read as "-").
NETWORK_OPTIONS = {"--network", "--subtensor-network", "--chain", "--subtensor-chain-endpoint", "-n"}
WALLET_NAME_OPTIONS = {"--wallet", "--wallet-name", "--name", "-w"}
WALLET_PATH_OPTIONS = {"--wallet-path", "-p"}
HOTKEY_OPTIONS = {"--wallet-hotkey", "--hotkey", "--wallet-hotkey-name", "-H"}
VALUE_OPTIONS = NETWORK_OPTIONS | WALLET_NAME_OPTIONS | WALLET_PATH_OPTIONS | HOTKEY_OPTIONS
HELP_WORDS = {"--help", "-h", "--version"}
#: Local wallet commands that take no network option [A: confirmed in T2 with --help].
LOCAL_ONLY = {
    ("wallet", "create"), ("wallet", "new-coldkey"), ("wallet", "new-hotkey"), ("wallet", "list"),
    ("wallet", "regen-coldkey"), ("wallet", "regen-coldkeypub"), ("wallet", "regen-hotkey"),
    ("wallet", "sign"), ("wallet", "verify"),
}
GROUP_ALIASES = {"w": "wallet", "wallets": "wallet", "c": "config", "conf": "config"}


class Refused(Exception):
    """The command line breaks a rule of this wrapper."""


def _norm(option: str) -> str:
    if option.startswith("--"):
        return "--" + option[2:].lower().replace("_", "-").replace(".", "-")
    return option  # short options keep their case (-H is not -h)


def _split(argv: Sequence[str]) -> list[tuple[str | None, str | None]]:
    """(option, value) pairs; positional words come as (None, word); options this wrapper
    does not know come as (option, None) and their values as positional words."""
    pairs: list[tuple[str | None, str | None]] = []
    index = 0
    words = list(argv)
    while index < len(words):
        word = words[index]
        if word.startswith("-") and word not in ("-", "--"):
            name, eq, value = word.partition("=")
            name = _norm(name)
            if name in VALUE_OPTIONS:
                if not eq:
                    if index + 1 >= len(words):
                        raise Refused(f"{name} needs a value")
                    value = words[index + 1]
                    index += 1
                pairs.append((name, value))
            else:
                pairs.append((name, value if eq else None))
        else:
            pairs.append((None, word))
        index += 1
    return pairs


def _command_words(pairs: Sequence[tuple[str | None, str | None]]) -> tuple[str, str]:
    positional = [value for option, value in pairs if option is None and value is not None]
    group = GROUP_ALIASES.get(positional[0], positional[0]) if positional else ""
    command = positional[1] if len(positional) > 1 else ""
    return group, command


def check(argv: Sequence[str]) -> list[str]:
    """The checked argument list for btcli (with --network test added when needed).
    Raises Refused with the reason."""
    words = [str(word) for word in argv]
    for word in words:
        low = word.lower()
        if any(mark in low for mark in MAINNET_WORDS) and not any(end in low for end in TESTNET_ENDPOINTS):
            raise Refused(f"'{word}' names the main network: this wrapper runs on the testnet only (N2)")
        if "ledger" in low:
            raise Refused("hardware-key (ledger) options are refused on the testnet (N3)")
        tail = word.split("=", 1)[1] if word.startswith("-") and "=" in word else word
        if any(piece.strip() in FORBIDDEN_NETUIDS for piece in re.split(r"[,\s]+", tail)):
            raise Refused("117 appears in the line: netuid 117 is the other subnet on this host (S1)")
    pairs = _split(words)
    if any(option in HELP_WORDS for option, _ in pairs):
        return words
    group, command = _command_words(pairs)
    if group == "config":
        raise Refused("'btcli config' is refused: it changes the host-wide btcli settings (S2)")
    networks = [value for option, value in pairs if option in NETWORK_OPTIONS]
    for value in networks:
        if value not in TESTNET_VALUES:
            raise Refused(f"network '{value}' is not the testnet (N1)")
    names = [value for option, value in pairs if option in WALLET_NAME_OPTIONS]
    for value in names:
        if not WALLET_NAME.match(value or ""):
            raise Refused(f"wallet '{value}' is not an ROA test wallet (roa-testnet, roa-<name>-test, roa-entrant-<n>) (W1)")
    if any(option in HOTKEY_OPTIONS for option, _ in pairs) and not names:
        raise Refused("a hotkey is named without its wallet: name the ROA test wallet with --wallet-name (W1)")
    for value in (value for option, value in pairs if option in WALLET_PATH_OPTIONS):
        path = os.path.normpath(os.path.expanduser(value or ""))
        if path not in WALLET_PATHS:
            raise Refused(f"wallet path '{value}' is not an ROA test wallet folder {WALLET_PATHS} (W2)")
    if not networks and (group, command) not in LOCAL_ONLY:
        words = words + ["--network", "test"]
    return words


def child_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """btcli's environment (E1): no BT_* variable, a dedicated HOME, no graphics device."""
    source = dict(os.environ if base is None else base)
    env = {key: value for key, value in source.items() if not key.upper().startswith("BT_")}
    env["HOME"] = source.get("ROA_BTCLI_HOME", HOME_DEFAULT)
    env.update({"CUDA_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "", "ROCR_VISIBLE_DEVICES": ""})
    return env


Exec = Callable[[str, list, dict], int]


def _exec(path: str, argv: list, env: dict) -> int:  # pragma: no cover - replaces this process
    os.execve(path, argv, env)
    return 0


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None,
         exec_fn: Exec | None = None, err=None) -> int:
    err = err or sys.stderr
    args = list(sys.argv[1:] if argv is None else argv)
    source = dict(os.environ if env is None else env)
    try:
        checked = check(args)
    except Refused as exc:
        print(f"roa-btcli-test: REFUSED: {exc}", file=err)
        return EXIT_REFUSED
    btcli = source.get("ROA_BTCLI", BTCLI_DEFAULT)
    return (exec_fn or _exec)(btcli, [btcli] + checked, child_env(source))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
