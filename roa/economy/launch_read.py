"""The start-call gate fed by LIVE chain reads, without the 615 shim.

READ-ONLY. No key path, no signer, no signing, no extrinsic. One pinned block.

Read path (no hand-made SCALE decoders): the SDK's own substrate interface
(async_substrate_interface.sync_substrate.SubstrateInterface, the same library the SDK and
BittensorBackend.block_source()/fee_source() use) decodes every value against live metadata.
This module only normalises SDK shapes. Pin/query/stored and the decoders of known kinds
come from the TESTED read tool emission-reads.py (frozen, sha256 checked before use).
Before any read each storage item is looked up in live metadata at the pinned block; a missing
item is a STOP, never a default.

Reads (subtensor v493 8b407e40 pallets/subtensor/src/lib.rs):
  NetworksAdded[N] l.2669  SubnetState[N] l.2677  FirstEmissionBlockNumber[N] l.2655
  NetworkRegisteredAt[N] l.2711  StartCallDelay l.2505  SubnetOwner[N] l.2794
  SubnetOwnerHotkey[N] l.2799  RecycleOrBurn[N] l.2804  Uids[N,hk] l.3146  Keys[N,uid] l.3151
  ValidatorPermit[N] l.3208  Weights[N(mech 0 index = netuid),uid] l.3213
Start-call readiness (subnet.rs do_start_call l.630-650): FirstEmissionBlockNumber is None and
  current_block >= NetworkRegisteredAt + StartCallDelay. The chain checks the block the call
  lands in; this reader checks the pinned block (read again just before S).

Then roa.economy.launch.start_call_gate (unchanged) runs on these reads + the gate file; the
chain-state lines (registered, not started, delay met, owner hotkey holds a UID, config
read-back) are added to its problems. Exit 0 = gate ok, 3 = gate shut, 2 = STOP, 6 = refused.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import importlib.util
import json
import re
import sys
from typing import Any, Mapping, TextIO

from roa.economy import launch as LG

READER_VERSION = "roa launch_read 1.0 (2026-11-22)"
BASE_SHA256 = "648ab9c2caa3a9926384794c8fe24c0d3d612c2d3c5a36fbcf6bd85025788952"
EXIT_OK, EXIT_STOP, EXIT_SHUT, EXIT_REFUSED = 0, 2, 3, 6
# FIX 1: the testnet genesis is pinned too (a wss://test.* name alone proves nothing)
TEST_GENESIS = "0x8f9cf856bf558a14440e75569c9e58594757048d7b3a84b5d25f6bd978263105"
VH_NOT_SET = "validator_hotkey not set: owner hotkey not checked"
ENDPOINTS = {"finney": "wss://entrypoint-finney.opentensor.ai:443", "test": "wss://test.finney.opentensor.ai:443"}
SRC = "RaoFoundation/subtensor v493 8b407e40 pallets/subtensor/src/lib.rs"
ITEMS = {
    "NetworksAdded": 2669, "SubnetState": 2677, "FirstEmissionBlockNumber": 2655, "NetworkRegisteredAt": 2711,
    "StartCallDelay": 2505, "SubnetOwner": 2794, "SubnetOwnerHotkey": 2799, "RecycleOrBurn": 2804,
    "Uids": 3146, "Keys": 3151, "ValidatorPermit": 3208, "Weights": 3213,
}
RECYCLE_OR_BURN = ("Burn", "Recycle")  # RecycleOrBurnEnum lib.rs l.604-609 (index order)
_SS58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{46,48}$")


class Stop(Exception):
    """A read failed or gave a shape this reader does not understand: STOP, never a default."""


def load_base(path: str) -> Any:
    data = open(path, "rb").read()
    got = hashlib.sha256(data).hexdigest()
    if got != BASE_SHA256:
        raise Stop("base emission-reads.py sha256 %s != %s" % (got, BASE_SHA256))
    spec = importlib.util.spec_from_file_location("emission_reads_base", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- SDK shape normalisers (no SCALE decoding)
def _account(base: Any, name: str, raw: Any) -> str:
    v = base.unwrap(raw)
    if not (isinstance(v, str) and _SS58.match(v)):
        raise Stop("%s: expected an SS58 account, got %s" % (name, type(v).__name__))
    return v


def _option_u16(base: Any, name: str, raw: Any) -> int | None:
    v = base.unwrap(raw)
    if v is None:
        return None
    if isinstance(v, dict) and set(v) == {"Some"}:
        v = base.unwrap(v["Some"])
    if not (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 0xFFFF):
        raise Stop("%s: expected Option<u16>, got %s" % (name, type(v).__name__))
    return v


def _enum(base: Any, name: str, raw: Any, variants: tuple[str, ...]) -> str:
    v = base.unwrap(raw)
    if isinstance(v, dict) and len(v) == 1:
        key, inner = next(iter(v.items()))
        if inner not in (None, (), []):
            raise Stop("%s: enum variant %r carries data" % (name, key))
        v = key
    if not (isinstance(v, str) and v in variants):
        raise Stop("%s: expected one of %s, got %r" % (name, variants, v if isinstance(v, str) else type(v).__name__))
    return v


def _row(base: Any, name: str, raw: Any) -> dict[int, int]:
    """Vec<(u16, u16)>: a list of 2-sequences of u16. Empty = no row stored."""
    v = base.unwrap_seq(raw)
    if not isinstance(v, (list, tuple)):
        raise Stop("%s: expected a Vec of pairs, got %s" % (name, type(v).__name__))
    out: dict[int, int] = {}
    for pair in v:
        p = pair.value if hasattr(pair, "value") and not isinstance(pair, (list, tuple, dict)) else pair
        if isinstance(p, dict) and set(p) == {"0", "1"}:
            p = (p["0"], p["1"])
        if not (isinstance(p, (list, tuple)) and len(p) == 2):
            raise Stop("%s: a row entry is not a (uid, weight) pair" % name)
        uid, w = (base.unwrap(x) for x in p)
        for x in (uid, w):
            if not (isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 0xFFFF):
                raise Stop("%s: a row entry is not u16" % name)
        if uid in out:
            raise Stop("%s: UID %d appears twice in the row" % (name, uid))
        out[uid] = w
    return out


# ---------------------------------------------------------------- reads
def read_start_state(chain: Any, base: Any, substrate: Any, netuid: int, network: str) -> dict[str, Any]:
    """All chain reads the start-call gate needs, at ONE pinned block. Raises Stop."""
    pin = chain.pin()
    if network == "finney" and pin["genesis"] != base.FINNEY_GENESIS:
        raise Stop("genesis %s is not finney" % pin["genesis"])
    if network == "test" and pin["genesis"] != TEST_GENESIS:
        raise Stop("genesis %s is not the testnet" % pin["genesis"])
    if network not in ("finney", "test"):
        raise Stop("network %r has no pinned genesis" % (network,))
    bh = pin["block_hash"]
    meta = getattr(substrate, "get_metadata_storage_function", None)
    if not callable(meta):
        raise Stop("the substrate interface has no get_metadata_storage_function: not the SDK library")
    for item in ITEMS:
        if meta("SubtensorModule", item, block_hash=bh) is None:
            raise Stop("metadata: SubtensorModule.%s not in live metadata at block %d" % (item, pin["block"]))

    def q(name: str, params: list) -> Any:
        return chain.query(name, params, bh)

    r: dict[str, Any] = {"pin": pin}
    r["NetworksAdded"] = base.decode("bool", "NetworksAdded", q("NetworksAdded", [netuid]))["value"]
    if r["NetworksAdded"] is not True:
        raise Stop("netuid %d is not an added network at block %d" % (netuid, pin["block"]))
    r["SubnetState"] = base.decode("option_enum", "SubnetState", q("SubnetState", [netuid]))["value"]
    r["FirstEmissionBlockNumber"] = base.decode("option_u64", "FirstEmissionBlockNumber", q("FirstEmissionBlockNumber", [netuid]))["value"]
    r["NetworkRegisteredAt"] = base.decode("u64", "NetworkRegisteredAt", q("NetworkRegisteredAt", [netuid]))["value"]
    r["StartCallDelay"] = base.decode("u64", "StartCallDelay", q("StartCallDelay", []))["value"]
    r["SubnetOwner"] = _account(base, "SubnetOwner", q("SubnetOwner", [netuid]))
    hk = _account(base, "SubnetOwnerHotkey", q("SubnetOwnerHotkey", [netuid]))
    r["SubnetOwnerHotkey"] = hk
    r["RecycleOrBurn"] = _enum(base, "RecycleOrBurn", q("RecycleOrBurn", [netuid]), RECYCLE_OR_BURN)
    owner_uid = _option_u16(base, "Uids", q("Uids", [netuid, hk]))
    r["owner_uid"] = owner_uid
    if owner_uid is not None:
        back = _account(base, "Keys", q("Keys", [netuid, owner_uid]))
        if back != hk:
            raise Stop("Keys[%d,%d] = %s is not the owner hotkey (Uids/Keys disagree)" % (netuid, owner_uid, back))
    r["ValidatorPermit"] = base.decode("vec_bool", "ValidatorPermit", q("ValidatorPermit", [netuid]))["value"]
    permits = r["ValidatorPermit"]["true_uids"]
    seat = permits[0] if len(permits) == 1 else owner_uid  # same choice as cmd_launch_gate
    r["seat_uid"] = seat
    # Weights key 1 = NetUidStorageIndex; mechanism 0 index == netuid (MechanismCountCurrent 1)
    r["stored_row"] = _row(base, "Weights", q("Weights", [netuid, seat])) if seat is not None else None
    r["stored_row_present"] = chain.stored("Weights", [netuid, seat], bh) if seat is not None else False
    due = r["NetworkRegisteredAt"] + r["StartCallDelay"]
    r["start_call_ready_at"] = due
    r["start_call_delay_met"] = pin["block"] >= due
    return r


def state_problems(reads: Mapping[str, Any], config: Any) -> list[str]:
    p: list[str] = []
    if reads["SubnetState"] != "Registered":
        p.append("SubnetState reads %r, not 'Registered'" % (reads["SubnetState"],))
    if reads["FirstEmissionBlockNumber"] is not None:
        p.append("FirstEmissionBlockNumber is already set (%s): the start call was made" % reads["FirstEmissionBlockNumber"])
    if not reads["start_call_delay_met"]:
        p.append("StartCallDelay not met: block %d < NetworkRegisteredAt %d + StartCallDelay %d"
                 % (reads["pin"]["block"], reads["NetworkRegisteredAt"], reads["StartCallDelay"]))
    if reads["owner_uid"] is None:
        p.append("the owner hotkey %s holds no UID on the subnet" % reads["SubnetOwnerHotkey"])
    vh = getattr(config, "validator_hotkey", None)
    if not vh and getattr(config, "network", None) == "finney":
        p.append(VH_NOT_SET)  # FIX 1: never an ok gate on mainnet without the check (main refuses earlier)
    if vh and vh != reads["SubnetOwnerHotkey"]:
        p.append("config validator_hotkey %s is not the chain's SubnetOwnerHotkey %s" % (vh, reads["SubnetOwnerHotkey"]))
    return p


def gate(reads: Mapping[str, Any], config: Any, gates: Mapping[str, Any], *, fallback_burn_uid_checked: bool,
         today: str) -> dict[str, Any]:
    # FIX 1: a row that decodes non-empty but is not present in raw storage is two answers: STOP
    if reads["stored_row"] and not reads["stored_row_present"]:
        raise Stop("Weights row decodes non-empty but raw storage holds none: the reads disagree")
    report = LG.start_call_gate(
        netuid=config.netuid, burn_uid=config.burn_uid, owner_uid=reads["owner_uid"],
        permit_uids=reads["ValidatorPermit"]["true_uids"], stored_row=(reads["stored_row"] or None) if reads["stored_row_present"] else None,
        recycle_or_burn=reads["RecycleOrBurn"], gates=gates,
        fallback_burn_uid_checked=fallback_burn_uid_checked, today=today)
    extra = state_problems(reads, config)
    if extra:
        report["problems"] = extra + list(report["problems"])
        report["ok"] = False
        report["owner_command"] = None
    return report


def _json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)


def main(argv: list[str] | None = None, *, substrate_factory: Any = None, out: TextIO | None = None,
         today: str | None = None, config_loader: Any = None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description="READ-ONLY start-call gate on live chain reads (no key, no send)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--gates", required=True)
    ap.add_argument("--base", required=True, help="the tested emission-reads.py (sha256 checked)")
    ap.add_argument("--url", default=None, help="endpoint (default: config endpoint, else the public one)")
    ap.add_argument("--fallback-burn-uid-checked", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return EXIT_REFUSED
    if config_loader is None:
        from roa.economy import networks as NW

        config_loader = NW.load_config
    try:
        config = config_loader(a.config)
        gates = json.loads(open(a.gates, encoding="utf-8").read())
        base = load_base(a.base)
    except Exception as exc:  # noqa: BLE001
        out.write(_json({"line": "REFUSED", "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}) + "\n")
        return EXIT_REFUSED
    if config.netuid is None or config.network not in ENDPOINTS:
        out.write(_json({"line": "REFUSED", "error": "config needs netuid and network test|finney"}) + "\n")
        return EXIT_REFUSED
    if config.network == "finney" and not getattr(config, "validator_hotkey", None):
        out.write(_json({"line": "REFUSED", "error": VH_NOT_SET, "problems": [VH_NOT_SET]}) + "\n")
        return EXIT_REFUSED
    url = a.url or config.endpoint or ENDPOINTS[config.network]
    if config.network == "test" and not url.startswith("wss://test."):
        out.write(_json({"line": "REFUSED", "error": "a test config must use a wss://test.* endpoint"}) + "\n")
        return EXIT_REFUSED
    try:
        if substrate_factory is None:
            from async_substrate_interface.sync_substrate import SubstrateInterface

            substrate = SubstrateInterface(url)
        else:
            substrate = substrate_factory(url)
        chain = base.Chain(substrate)
        reads = read_start_state(chain, base, substrate, int(config.netuid), config.network)
    except Stop as exc:
        out.write(_json({"line": "STOP", "error": str(exc)}) + "\n")
        return EXIT_STOP
    except base.Stop as exc:
        out.write(_json({"line": "STOP", "error": str(exc)}) + "\n")
        return EXIT_STOP
    except Exception as exc:  # noqa: BLE001 - any library error is a STOP
        out.write(_json({"line": "STOP", "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}) + "\n")
        return EXIT_STOP
    finally:
        close = getattr(locals().get("substrate"), "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    today = today or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    try:
        report = gate(reads, config, gates, fallback_burn_uid_checked=a.fallback_burn_uid_checked, today=today)
    except Stop as exc:
        out.write(_json({"line": "STOP", "error": str(exc)}) + "\n")
        return EXIT_STOP
    vh_set = bool(getattr(config, "validator_hotkey", None))
    out.write(_json({"line": "READS", "tool": READER_VERSION, "src": SRC, "url": url, "network": config.network,
                     "settings": {"netuid": config.netuid, "burn_uid": config.burn_uid,
                                  "validator_hotkey": getattr(config, "validator_hotkey", None)},
                     "validator_hotkey_check": "checked" if vh_set else "NOT CHECKED",
                     **reads}) + "\n")
    out.write(_json(dict(line="GATE", **report)) + "\n")
    return EXIT_OK if report["ok"] else EXIT_SHUT


if __name__ == "__main__":
    sys.exit(main())
