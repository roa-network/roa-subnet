#!/usr/bin/env python3
"""ROA dry run, Ring 3: read-only checks against a live chain. It cannot write.

    python scripts/dryrun_mainnet_readonly.py --network finney
    python scripts/dryrun_mainnet_readonly.py --network finney --expect-spec 490 \\
        --netuid 64 --address 5F...   --out ring3-report.json

What it reads (plan v2, section 10.4.3)

    M1  runtime spec version, current block, and the chain's genesis hash
    M2  subnet lock price now, the last lock paid, the registration rate limit
    M3  subnet slots: the limit and how many exist
    M4  values the plan relies on (immunity period, stake threshold, TAO weight,
        the transaction-shield key, commitment space) and, with --netuid, that
        subnet's hyperparameters
    M6  balances of the PUBLIC addresses given with --address
    M7  the chain's own TAO/USD oracle price
    D1  the newest drand round stored on the chain (shape check for the judge draw)
    P1  optional: a PLAN of the miner's "publish address" write (nothing is sent)

Not covered here, on purpose: M5 (the registration dry run, the owner's own step),
the two market prices of M7 (read by a person), and M8 (the review gate: v3.1
engages no lawyer; the owner's written go after the reviews is a person's step).

Why it cannot write
- It never loads a wallet, a key file or a seed. The only "signer" it ever builds
  holds a public address and raises if asked to sign.
- Every call goes through read_only_client(), which lets a short list of read
  methods through and raises PermissionError for anything else (execute,
  submit_call, ...). This second point guards against mistakes; the first one is
  the hard guarantee.
- A test (tests/test_scripts_ops.py) checks both points.

Every SDK name used here was checked in the installed package (bittensor 11.3.2):
namespaces.pyi and _generated/storage.py. A read that fails is reported as failed;
the script goes on with the next one and exits with code 3.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

#: The only attributes of the SDK client this script may touch. All of them read.
ALLOWED = frozenset(
    {
        "block",
        "finalized_block",
        "spec_version",
        "block_info",
        "query",
        "constant",
        "plan",
        "close",
        "subnets",
        "balances",
        "chain",
        "gamma",
    }
)
MAINNET_NAME = "finney"


def read_only_client(client: Any) -> Any:
    """Wrap an SDK client so that only the reads in ALLOWED can be reached.

    The wrapper has no attribute that leads back to the real client: the client lives
    in this function's scope only. So a slip in this script (or a later edit) that
    asks for execute, submit_call or anything else gets PermissionError.

    This is a guard against mistakes, not a wall against hostile code. The hard
    guarantee is the first one in the module text: this script never holds a key,
    and without a key nothing can be signed.
    """

    class ReadOnlyClient:
        __slots__ = ()

        def __getattr__(self, name: str) -> Any:
            if name not in ALLOWED:
                raise PermissionError(f"read-only script: '{name}' is not on the list of allowed reads")
            return getattr(client, name)

        def __setattr__(self, name: str, value: Any) -> None:
            raise PermissionError("read-only script: the client cannot be changed")

    return ReadOnlyClient()


def plain(value: Any, depth: int = 0) -> Any:
    """Turn an SDK value into plain JSON (numbers stay exact; unknown objects become text)."""
    if depth > 6:
        return str(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (bytes, bytearray)):
        return "0x" + bytes(value).hex()
    if isinstance(value, dict):
        return {str(k): plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v, depth + 1) for v in value[:200]]
    if hasattr(value, "rao"):
        return {"rao": int(value.rao), "text": str(value)}
    if hasattr(value, "value") and not callable(value.value):
        return plain(value.value, depth + 1)
    fields = getattr(value, "__dict__", None)
    if isinstance(fields, dict) and fields:
        return {str(k): plain(v, depth + 1) for k, v in fields.items() if not str(k).startswith("_")}
    return str(value)


def run_checks(client: Any, *, network: str, netuid: int | None, addresses: list[str], expect_spec: int | None, mainnet_genesis: str) -> list[dict[str, Any]]:
    """Run every read. Each result: id, what, ok, value or error."""
    results: list[dict[str, Any]] = []

    def check(check_id: str, what: str, read: Callable[[], Any], verdict: Callable[[Any], str | None] | None = None) -> Any:
        entry: dict[str, Any] = {"id": check_id, "what": what}
        try:
            raw = read()
            entry["ok"] = True
            entry["value"] = plain(raw)
            if verdict is not None:
                problem = verdict(raw)
                if problem:
                    entry["ok"] = False
                    entry["problem"] = problem
        except PermissionError:
            raise
        except Exception as exc:  # one failed read must not hide the others
            raw = None
            entry["ok"] = False
            entry["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        results.append(entry)
        return raw

    def storage(pallet: str, item: str, params: list[Any] | None = None) -> Callable[[], Any]:
        return lambda: client.query((pallet, item), params) if params is not None else client.query((pallet, item))

    def spec_verdict(value: Any) -> str | None:
        if expect_spec is not None and value != expect_spec:
            return f"expected spec version {expect_spec}; run Ring 1 again on the new runtime first"
        return None

    def genesis_verdict(value: Any) -> str | None:
        found = str(getattr(value, "hash", value) or "").lower()
        if network == MAINNET_NAME and found != mainnet_genesis.lower():
            return "the network was named finney but the genesis hash is not mainnet's"
        if network != MAINNET_NAME and found == mainnet_genesis.lower():
            return "this endpoint IS mainnet although another network was named"
        return None

    check("M1.spec", "runtime spec version", lambda: client.spec_version, spec_verdict)
    check("M1.block", "current block", lambda: client.block)
    check("M1.genesis", "genesis block (hash identifies the chain)", lambda: client.block_info(0), genesis_verdict)

    check("M2.lock-now", "subnet lock price now", lambda: client.subnets.subnet_registration_cost())
    check("M2.lock-last", "last lock paid (rao)", storage("SubtensorModule", "NetworkLastLockCost"))
    check("M2.lock-min", "minimum lock (rao)", storage("SubtensorModule", "NetworkMinLockCost"))
    check("M2.rate-limit", "blocks that must pass between two subnet registrations", storage("SubtensorModule", "NetworkRateLimit"))
    check("M2.reduction-interval", "lock price halving interval (blocks)", storage("SubtensorModule", "NetworkLockReductionInterval"))

    check("M3.limit", "subnet slot limit", storage("SubtensorModule", "SubnetLimit"))
    check("M3.total", "subnets that exist (chain counter)", storage("SubtensorModule", "TotalNetworks"))
    check("M3.listed", "subnets listed by the SDK", lambda: len(client.subnets.all()))

    check("M4.immunity", "network immunity period (blocks)", storage("SubtensorModule", "NetworkImmunityPeriod"))
    check("M4.stake-threshold", "stake threshold", storage("SubtensorModule", "StakeThreshold"))
    check("M4.tao-weight", "TAO weight", storage("SubtensorModule", "TaoWeight"))
    check("M4.shield-key", "next transaction-shield key (public)", lambda: client.chain.mev_shield_next_key())
    check("M4.commit-space", "commitment space per hotkey and interval (bytes)", storage("Commitments", "MaxSpace"))
    check("M4.commit-fields", "commitment fields per call", lambda: client.constant(("Commitments", "MaxFields")))
    check("M4.fast-blocks", "fast blocks (must be false on mainnet)", lambda: client.chain.is_fast_blocks())
    if netuid is not None:
        check(f"M4.hyper.{netuid}", f"hyperparameters of subnet {netuid}", lambda: client.subnets.subnet_hyperparameters(netuid))
        check(f"M4.commit-reveal.{netuid}", f"commit-reveal on subnet {netuid}", lambda: client.subnets.commit_reveal_enabled(netuid))

    for index, address in enumerate(addresses, start=1):
        check(f"M6.balance.{index}", f"free balance of {address}", lambda address=address: client.balances.balance(address))

    check("M7.oracle", "TAO/USD price from the chain's own oracle", lambda: client.gamma.tao_usd_price())

    last_round = check("D1.last-round", "newest drand round stored on the chain", storage("Drand", "LastStoredRound"))
    last_round = getattr(last_round, "value", last_round)
    if isinstance(last_round, int) and not isinstance(last_round, bool):
        check("D1.pulse", "that round as stored (the judge draw needs its signature)", storage("Drand", "Pulses", [last_round]))
    return results


def plan_serve(client: Any, *, netuid: int, hotkey: str, ip: str, port: int) -> dict[str, Any]:
    """P1: plan the miner's "publish address" write. Uses an address that cannot sign."""
    from roa.miner.chainops import plan_serve_endpoint

    entry: dict[str, Any] = {"id": "P1.plan-serve", "what": "PLAN of ServeAxon (nothing is signed or sent)"}
    try:
        entry["value"] = plain(plan_serve_endpoint(client, netuid=netuid, ip=ip, port=port, hotkey_ss58=hotkey))
        entry["ok"] = True
    except PermissionError:
        raise
    except Exception as exc:
        entry["ok"] = False
        entry["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    return entry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ROA Ring 3: read-only checks against a live chain. Cannot write.")
    parser.add_argument("--network", required=True, help="finney, test, local, or a ws:// or wss:// address. Always named, never guessed.")
    parser.add_argument("--netuid", type=int, default=None, help="also read this subnet's hyperparameters")
    parser.add_argument("--address", action="append", default=[], help="a PUBLIC address whose balance to read (repeatable)")
    parser.add_argument("--expect-spec", type=int, default=None, help="the runtime spec version Ring 1 and Ring 2 passed on")
    parser.add_argument("--plan-serve-hotkey", default=None, help="P1: public address of a miner hotkey (with --netuid, --plan-serve-ip, --plan-serve-port)")
    parser.add_argument("--plan-serve-ip", default=None)
    parser.add_argument("--plan-serve-port", type=int, default=None)
    parser.add_argument("--out", default=None, help="also write the report to this file")
    return parser


def main(argv: list[str] | None = None, client_factory: Callable[[str], Any] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from roa.common.config import MAINNET_GENESIS_HASH
    from roa.common.keys import is_valid_ss58

    for address in args.address + ([args.plan_serve_hotkey] if args.plan_serve_hotkey else []):
        if not is_valid_ss58(address):
            sys.stderr.write("error: an address given on the command line is not a valid public address\n")
            return 2
    plan_parts = (args.plan_serve_hotkey, args.plan_serve_ip, args.plan_serve_port)
    if any(part is not None for part in plan_parts) and (None in plan_parts or args.netuid is None):
        sys.stderr.write("error: P1 needs --plan-serve-hotkey, --plan-serve-ip, --plan-serve-port and --netuid together\n")
        return 2

    def default_factory(network: str) -> Any:
        import bittensor as bt

        return bt.Subtensor(network)  # the target is always named by the operator

    raw_client = (client_factory or default_factory)(args.network)
    client = read_only_client(raw_client)
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        results = run_checks(
            client,
            network=args.network,
            netuid=args.netuid,
            addresses=list(args.address),
            expect_spec=args.expect_spec,
            mainnet_genesis=MAINNET_GENESIS_HASH,
        )
        if args.plan_serve_hotkey:
            results.append(plan_serve(client, netuid=args.netuid, hotkey=args.plan_serve_hotkey, ip=args.plan_serve_ip, port=args.plan_serve_port))
    finally:
        close = getattr(raw_client, "close", None)
        if callable(close):
            close()
    failed = [entry["id"] for entry in results if not entry["ok"]]
    report = {
        "schema": "roa.ring3-report/1",
        "network": args.network,
        "started_utc": started,
        "finished_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "wrote_to_chain": False,
        "checks": results,
        "failed": failed,
        "not_covered": ["M5 registration dry run (the owner's own step)", "M7 two market prices (read by a person)", "M8 review gate (the owner's written go; no lawyer in v3.1)"],
    }
    text = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False)
    sys.stdout.write(text + "\n")
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 3 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
