"""Command line of the reference miner.

    python -m roa.miner info
        show the settings read from the environment (no secret exists in them)

    python -m roa.miner verify --file ENVELOPE.json --key-type sr25519 --domain ROA-WORK/1
        check a signed envelope offline. For anyone: it needs no key and no network.

    python -m roa.miner step --hotkey-path PATH [--send]
        one round of the agent. Without --send nothing is claimed and nothing is sent.

    python -m roa.miner serve --hotkey-path PATH
        run the citizen's HTTP service (liveness and task intake)

    python -m roa.miner add-receipt --task-id ID --asset TAO --amount 12.5 ...
        note a Treasury receipt to be claimed with that task's work record

    python -m roa.miner publish-endpoint --ip A.B.C.D --port N --hotkey ADDRESS
        PLAN the chain write that publishes the miner's address. Sends nothing.
        To really send it: add --live --key-path PATH, and for mainnet also
        --network finney --i-understand-mainnet (the shared write guard decides).

Keys: --hotkey-path and --key-path name a key FILE that the operator already has. This
program never creates a key, never prints one, and never looks in a default folder.
A password-protected file is refused, because a service cannot ask for a password.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Callable, Sequence

from roa.common.config import add_cli_arguments, settings_from_args
from roa.common.errors import ConfigError, GuardError, KeyPathMissing, RoaError
from roa.common.guard import WriteGuard, load_operator_key
from roa.common.keys import ALLOWED_KEY_TYPES, is_valid_ss58
from roa.miner import evidence as ev
from roa.miner.chainops import ACTION_SERVE_AXON, plan_serve_endpoint, serve_endpoint
from roa.miner.config import MinerConfig
from roa.miner.records import DOMAINS, RecordError, parse_envelope, verify_envelope


def _print(data: object) -> None:
    json.dump(data, sys.stdout, indent=2, sort_keys=True, ensure_ascii=False)
    sys.stdout.write("\n")


def load_hotkey(path: str | None, loader: Callable[[str], Any] | None = None) -> Any:
    """Load the citizen's hotkey from the file the operator named. Never from a default place."""
    if not path:
        raise KeyPathMissing("give --hotkey-path: the path of the hotkey file, chosen by the operator")
    if loader is not None:
        return loader(path)
    if not os.path.isfile(path) or not os.access(path, os.R_OK):
        raise ConfigError("no readable key file at the given path")
    from roa.common.guard import load_key_file

    return load_key_file(path)  # refuses a link, another owner, a mode wider than 0600, a password


def cmd_info(args: argparse.Namespace) -> int:
    config = MinerConfig.from_env(os.environ)
    _print(
        {
            "netuid": config.netuid,
            "validator_url": config.validator_url,
            "validator_hotkey": config.validator_hotkey,
            "validator_key_type": config.validator_key_type,
            "bind": config.bind,
            "port": config.port,
            "db_path": config.db_path,
            "min_value_cents": config.min_value_cents,
            "max_open_tasks": config.max_open_tasks,
        }
    )
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    with open(args.file, "rb") as handle:
        envelope = parse_envelope(handle.read())
    record = verify_envelope(envelope, domain=args.domain, key_type=args.key_type, signer=args.signer)
    _print({"valid": True, "signer": envelope.signer, "domain": envelope.domain, "payload_sha256": envelope.payload_sha256, "record": record})
    return 0


def _agent(args: argparse.Namespace, with_board: bool):
    import httpx

    from roa.miner.agent import MinerAgent
    from roa.miner.client import BoardClient
    from roa.miner.store import MinerStore
    from roa.miner.worker import DigestWorker

    config = MinerConfig.from_env(os.environ)
    signer = load_hotkey(args.hotkey_path)
    store = MinerStore(config.db_path)
    board = BoardClient(config, signer, httpx.Client(timeout=30.0, follow_redirects=False)) if with_board else None
    return MinerAgent(config, signer, store, DigestWorker(), board)


def cmd_step(args: argparse.Namespace) -> int:
    agent = _agent(args, with_board=True)
    _print(agent.step(send=bool(args.send)))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from roa.miner.server import create_app

    agent = _agent(args, with_board=False)
    uvicorn.run(create_app(agent), host=agent.config.bind, port=agent.config.port, log_level="info", access_log=False)
    return 0


def cmd_add_receipt(args: argparse.Namespace) -> int:
    from roa.miner.store import MinerStore

    config = MinerConfig.from_env(os.environ)
    item = ev.treasury_receipt(
        asset=args.asset,
        amount=args.amount,
        claimed_usd_cents=args.claimed_usd_cents,
        reference=args.reference,
        received_utc=args.received_utc,
        network=args.network,
        block_number=args.block_number,
        tx_hash=args.tx_hash,
        payer_ref=args.payer_ref,
        alpha_netuid=args.alpha_netuid,
    )
    store = MinerStore(config.db_path)
    try:
        if store.get(args.task_id) is None:
            raise ConfigError("this task is not on file")
        store.add_claimed_receipt(args.task_id, json.dumps(item, sort_keys=True))
    finally:
        store.close()
    _print({"noted": True, "task_id": args.task_id, "evidence": item})
    return 0


def cmd_publish_endpoint(args: argparse.Namespace, client_factory: Callable[[Any], Any] | None = None) -> int:
    settings = settings_from_args(args, os.environ)
    netuid = settings.require_netuid()
    if not is_valid_ss58(args.hotkey):
        raise ConfigError("--hotkey must be the miner's public address")

    def default_factory(run_settings: Any) -> Any:
        import bittensor as bt

        # An explicit target every time: the SDK's own default is mainnet.
        return bt.Subtensor(run_settings.endpoint or run_settings.network)

    client = (client_factory or default_factory)(settings)
    try:
        plan = plan_serve_endpoint(client, netuid=netuid, ip=args.ip, port=args.port, hotkey_ss58=args.hotkey)
        if settings.is_dry_run:
            _print({"mode": "dry-run", "plan": plan, "note": "nothing was signed or sent"})
            return 0
        genesis = str(getattr(client.block_info(0), "hash", "") or "").lower()
        permit = WriteGuard(settings).check_write(action=ACTION_SERVE_AXON, chain_genesis_hash=genesis)
        if not plan.get("ok"):
            raise GuardError("the plan is not ok; nothing was sent")
        signer = load_operator_key(permit, action=ACTION_SERVE_AXON)
        if str(signer.ss58_address) != args.hotkey:
            raise GuardError("the key file holds another address than --hotkey; nothing was sent")
        _print({"mode": "live", "plan": plan, "result": serve_endpoint(client, permit, signer, netuid=netuid, ip=args.ip, port=args.port)})
        return 0
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roa.miner", description="ROA reference miner")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("info", help="show the settings read from the environment")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("verify", help="check a signed envelope offline")
    p.add_argument("--file", required=True, help="a JSON file with one signed envelope")
    p.add_argument("--key-type", required=True, choices=sorted(ALLOWED_KEY_TYPES), help="the signer's key type, from the Citizen Registry")
    p.add_argument("--domain", required=True, choices=DOMAINS, help="what the envelope should be")
    p.add_argument("--signer", default=None, help="the address that must have signed it (optional)")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("step", help="one round of the agent (default: nothing is sent)")
    p.add_argument("--hotkey-path", default=None, help="path of the citizen's hotkey file")
    p.add_argument("--send", action="store_true", default=False, help="claim tasks and send signed records to the validator")
    p.set_defaults(func=cmd_step)

    p = sub.add_parser("serve", help="run the citizen's HTTP service")
    p.add_argument("--hotkey-path", default=None, help="path of the citizen's hotkey file")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("add-receipt", help="note a Treasury receipt to claim with a task's work record")
    p.add_argument("--task-id", required=True)
    p.add_argument("--asset", required=True, choices=ev.ASSETS)
    p.add_argument("--alpha-netuid", type=int, default=None, help="the subnet of the alpha, for --asset ALPHA")
    p.add_argument("--amount", required=True, help="amount in the asset's own unit, as decimal text")
    p.add_argument("--claimed-usd-cents", required=True, type=int, help="the US-dollar value expected, in whole cents")
    p.add_argument("--reference", required=True, help="the payment reference that names the citizen")
    p.add_argument("--received-utc", required=True, help="UTC time like 2026-11-12T17:00:00Z")
    p.add_argument("--network", required=True, choices=ev.NETWORKS)
    p.add_argument("--block-number", type=int, default=None)
    p.add_argument("--tx-hash", default=None)
    p.add_argument("--payer-ref", required=True, help="the payer's public reference or pseudonym")
    p.set_defaults(func=cmd_add_receipt)

    p = sub.add_parser("publish-endpoint", help="plan (default) or send the chain write that publishes the miner's address")
    add_cli_arguments(p)
    p.add_argument("--ip", required=True, help="the public IP address validators should use")
    p.add_argument("--port", required=True, type=int)
    p.add_argument("--hotkey", required=True, help="the miner's public address")
    p.set_defaults(func=cmd_publish_endpoint)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (RoaError, RecordError, ValueError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
