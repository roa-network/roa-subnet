#!/usr/bin/env python3
"""emission-reads.py - READ-ONLY emission-enable rows for one network + netuid (emission-enable rows).

Reads every EMISSIONS-CHECKLIST emission-enable row that wintools night-read (v3.1 2a845cba) does NOT read
(final-0719/TESTNET-GAP-LIST-V2.md section X), plus NetworkRegistrationAllowed and NetworksAdded as anchors.
No key path, no wallet, no signing, no extrinsic: storage reads at ONE pinned block only.

Rules: async_substrate_interface may return a 1-tuple (value,) -> unwrapped; any read error,
unknown storage name or unexpected value shape prints a STOP line and exits 2 - a default is never invented.
A ValueQuery row whose key is absent shows the CHAIN default and is labelled stored=no (raw state_getStorage).

Usage (python3 with bittensor 11.1.0):
  python3 emission-reads.py --network finney --netuid N [--expect-state any|registered|started] [--json]
  python3 emission-reads.py --network test --netuid 628
Exit: 0 all rows read (and expectations PASS), 2 STOP (read error / not an added network / genesis mismatch),
      5 FAIL (an --expect-state check failed), 6 refused arguments.
Sources: subtensor v491 be3a11b1 pallets/subtensor/src/lib.rs (unchanged in v492 541a50d3, tree-compared 2026-11-19).
"""
import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

VERSION = "emission-reads 1.0 (2026-11-19)"
EXIT_OK, EXIT_STOP, EXIT_FAIL, EXIT_REFUSED = 0, 2, 5, 6
ENDPOINTS = {"finney": "wss://entrypoint-finney.opentensor.ai:443", "test": "wss://test.finney.opentensor.ai:443"}
FINNEY_GENESIS = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"
U64_MAX = (1 << 64) - 1

# (storage, per_netuid, kind, v491 lib.rs line, checklist ref)
ROWS: Tuple[Tuple[str, bool, str, int, str], ...] = (
    ("NetworksAdded", True, "bool", 2667, "anchor: netuid exists"),
    ("SubnetState", True, "option_enum", 2675, "Registered/Started lifecycle"),
    ("SubnetEmissionEnabled", True, "bool", 2078, "F4/F14.3 root off switch (default true)"),
    ("FirstEmissionBlockNumber", True, "option_u64", 2653, "F1/F6 set by start call"),
    ("SubtokenEnabled", True, "bool", 3032, "F1/F6 set by start call"),
    ("NetworkRegistrationAllowed", True, "bool", 2693, "EC-1/B27 (night-read: INFO unless expect key)"),
    ("NetworkPowRegistrationAllowed", True, "bool", 2698, "B27/P4 PoW door"),
    ("MinerBurned", True, "fixed_u96f32", 2765, "F9/P6.2"),
    ("SubnetEmissionWeights", True, "vec_u64", 2551, "launch vector P4.8/P5.6 (u64::MAX parts)"),
    ("ValidatorPermit", True, "vec_bool", 3201, "F14.5 permit holder(s)"),
    ("EMAPriceHalvingBlocks", True, "u64", 2974, "F7/F8"),
    ("SubnetMovingPrice", True, "fixed_i96f32", 2034, "F7/F8"),
    ("StartCallDelay", False, "u64", 2503, "F1 P1.16/P3.14"),
    ("EmissionBarRank", False, "u16", 2444, "EC-1 gate"),
    ("EmissionBarQuantile", False, "fixed_u64f64", 2429, "EC-1 gate"),
    ("EmissionGateExponent", False, "fixed_u64f64", 2454, "EC-1 gate"),
    ("EmissionGateBar", False, "fixed_u64f64", 2462, "EC-1 gate (0 = not yet computed)"),
    ("SubnetMovingAlpha", False, "fixed_i96f32", 2030, "F7/F8"),
    ("NetTaoFlowEnabled", False, "bool", 2388, "info"),
)
FRAC_BITS = {"fixed_u96f32": 32, "fixed_i96f32": 32, "fixed_u64f64": 64}
SIGNED = {"fixed_i96f32": 128}
LIFECYCLE = ("Registered", "Started", "PendingDissolution", "Dissolving")


class Stop(Exception):
    """A read failed or returned a shape this tool does not understand: print STOP, never a default."""


# ---------------------------------------------------------------------------------------------- unwrapping
def unwrap(v: Any) -> Any:
    """ScaleObj/ScaleType -> .value; then peel (value,) 1-tuples. Lists are data, never peeled."""
    for _ in range(8):
        if hasattr(v, "value") and not isinstance(v, (dict, list, tuple, str, bytes, int, float, bool)):
            v = v.value
            continue
        if isinstance(v, tuple) and len(v) == 1:
            v = v[0]
            continue
        break
    return v


def unwrap_seq(v: Any) -> Any:
    """For Vec rows: peel .value and a 1-tuple wrapper only when its single element is itself a sequence."""
    for _ in range(8):
        if hasattr(v, "value") and not isinstance(v, (dict, list, tuple, str, bytes, int, float, bool)):
            v = v.value
            continue
        if isinstance(v, tuple) and len(v) == 1 and isinstance(v[0], (list, tuple)):
            v = v[0]
            continue
        break
    return v


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def decode(kind: str, name: str, raw: Any) -> Dict[str, Any]:
    """Normalise one row. Returns {'value': display, 'raw': json-safe}. Raises Stop on any unexpected shape."""
    if kind.startswith("vec_"):
        v = unwrap_seq(raw)
        if v is None or not isinstance(v, (list, tuple)):
            raise Stop("%s: expected a Vec, got %s" % (name, type(v).__name__))
        items = [unwrap(x) for x in v]
        if kind == "vec_bool":
            if not all(isinstance(x, bool) for x in items):
                raise Stop("%s: Vec<bool> holds a non-bool" % name)
            true_uids = [i for i, x in enumerate(items) if x]
            return {"value": {"len": len(items), "true_uids": true_uids}, "raw": items}
        if not all(_is_int(x) and x >= 0 for x in items):
            raise Stop("%s: Vec<u64> holds a non-integer" % name)
        total = sum(items)
        return {"value": {"slots": items, "sum": total, "sum_is_u64_max": total == U64_MAX}, "raw": items}
    v = unwrap(raw)
    if kind == "bool":
        if not isinstance(v, bool):
            raise Stop("%s: expected bool, got %s" % (name, type(v).__name__))
        return {"value": v, "raw": v}
    if kind in ("u16", "u64"):
        if not _is_int(v) or v < 0:
            raise Stop("%s: expected unsigned int, got %s" % (name, type(v).__name__))
        return {"value": v, "raw": v}
    if kind == "option_u64":
        if v is None:
            return {"value": None, "raw": None}
        if isinstance(v, dict) and set(v) == {"Some"}:
            v = unwrap(v["Some"])
        if not _is_int(v) or v < 0:
            raise Stop("%s: expected Option<u64>, got %s" % (name, type(v).__name__))
        return {"value": v, "raw": v}
    if kind == "option_enum":
        if v is None:
            return {"value": None, "raw": None}
        if isinstance(v, dict) and len(v) == 1:
            v = next(iter(v))
        if _is_int(v) and 0 <= v < len(LIFECYCLE):
            v = LIFECYCLE[v]
        if not isinstance(v, str) or not v:
            raise Stop("%s: expected an enum variant, got %s" % (name, type(v).__name__))
        return {"value": v, "raw": v}
    if kind in FRAC_BITS:
        bits = v
        if isinstance(v, dict) and set(v) == {"bits"}:
            bits = unwrap(v["bits"])
        if not _is_int(bits):
            raise Stop("%s: expected fixed-point bits, got %s" % (name, type(v).__name__))
        if kind in SIGNED and bits >= (1 << (SIGNED[kind] - 1)):
            bits -= 1 << SIGNED[kind]  # two's complement if the library hands back the unsigned word
        if bits < 0 and kind not in SIGNED:
            raise Stop("%s: negative bits for an unsigned fixed type" % name)
        dec = bits / float(1 << FRAC_BITS[kind])
        return {"value": {"bits": bits, "decimal": dec}, "raw": {"bits": bits}}
    raise Stop("%s: unknown kind %s" % (name, kind))


# ---------------------------------------------------------------------------------------------- chain adapter
class Chain:
    """Thin read-only wrapper over async_substrate_interface (sync) or py-substrate-interface."""

    def __init__(self, substrate: Any) -> None:
        self.s = substrate

    @classmethod
    def connect(cls, url: str) -> "Chain":
        try:
            from async_substrate_interface.sync_substrate import SubstrateInterface  # bittensor >= 9
            return cls(SubstrateInterface(url))
        except ImportError:
            pass
        try:
            from substrateinterface import SubstrateInterface  # py-substrate-interface
        except ImportError:
            raise Stop("no substrate library: neither async_substrate_interface nor substrateinterface importable")
        return cls(SubstrateInterface(url=url))

    def rpc(self, method: str, params: List[Any]) -> Any:
        res = self.s.rpc_request(method, params)
        res = unwrap(res)
        if isinstance(res, dict) and "error" in res and res.get("error"):
            raise Stop("rpc %s error: %s" % (method, str(res.get("error"))[:200]))
        if isinstance(res, dict) and "result" in res:
            return res["result"]
        raise Stop("rpc %s: unexpected reply shape %s" % (method, type(res).__name__))

    def pin(self) -> Dict[str, Any]:
        head = self.rpc("chain_getHeader", [])
        if not isinstance(head, dict) or "number" not in head:
            raise Stop("chain_getHeader: no number")
        number = int(head["number"], 16) if isinstance(head["number"], str) else int(head["number"])
        block_hash = self.rpc("chain_getBlockHash", [number])
        ver = self.rpc("state_getRuntimeVersion", [block_hash])
        genesis = self.rpc("chain_getBlockHash", [0])
        if not isinstance(block_hash, str) or not isinstance(genesis, str) or not isinstance(ver, dict):
            raise Stop("pin: unexpected block hash / runtime version shape")
        return {"block": number, "block_hash": block_hash, "spec_version": ver.get("specVersion"),
                "transaction_version": ver.get("transactionVersion"), "genesis": genesis}

    def query(self, storage: str, params: List[Any], block_hash: str) -> Any:
        return self.s.query("SubtensorModule", storage, params, block_hash=block_hash)

    def stored(self, storage: str, params: List[Any], block_hash: str) -> bool:
        key = self.s.create_storage_key("SubtensorModule", storage, params)
        key_hex = key.to_hex() if hasattr(key, "to_hex") else str(key)
        if not (isinstance(key_hex, str) and key_hex.startswith("0x")):
            raise Stop("%s: storage key not hex" % storage)
        return self.rpc("state_getStorage", [key_hex, block_hash]) is not None


# ---------------------------------------------------------------------------------------------- checks
def expectations(state: str, vals: Dict[str, Any]) -> List[Tuple[str, Any, Any, bool]]:
    """(item, value, expected, ok). 'any' = no checks. Both other states require the emission + registration doors open."""
    if state == "any":
        return []
    out = [("SubnetEmissionEnabled", vals["SubnetEmissionEnabled"], True, vals["SubnetEmissionEnabled"] is True),
           ("NetworkRegistrationAllowed", vals["NetworkRegistrationAllowed"], True,
            vals["NetworkRegistrationAllowed"] is True)]
    if state == "registered":
        out.append(("SubnetState", vals["SubnetState"], "Registered", vals["SubnetState"] == "Registered"))
        out.append(("FirstEmissionBlockNumber", vals["FirstEmissionBlockNumber"], None,
                    vals["FirstEmissionBlockNumber"] is None))
    elif state == "started":
        out.append(("SubnetState", vals["SubnetState"], "Started", vals["SubnetState"] == "Started"))
        out.append(("FirstEmissionBlockNumber", vals["FirstEmissionBlockNumber"], "set",
                    _is_int(vals["FirstEmissionBlockNumber"])))
        out.append(("SubtokenEnabled", vals["SubtokenEnabled"], True, vals["SubtokenEnabled"] is True))
    return out


def run(chain: Chain, network: str, netuid: int, expect_state: str = "any", presence: bool = True,
        out: Any = None) -> int:
    out = out or sys.stdout

    def emit(obj: Dict[str, Any]) -> None:
        out.write(json.dumps(obj, sort_keys=True, default=str) + "\n")

    try:
        pin = chain.pin()
    except Stop as exc:
        emit({"line": "STOP", "what": "pin", "error": str(exc)})
        return EXIT_STOP
    except Exception as exc:  # noqa: BLE001 - any library error is a STOP, never a default
        emit({"line": "STOP", "what": "pin", "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])})
        return EXIT_STOP
    emit(dict(line="PIN", tool=VERSION, network=network, netuid=netuid, **pin))
    if network == "finney" and pin["genesis"] != FINNEY_GENESIS:
        emit({"line": "STOP", "what": "genesis", "error": "genesis %s is not finney" % pin["genesis"]})
        return EXIT_STOP
    vals: Dict[str, Any] = {}
    for name, per_net, kind, src_line, ref in ROWS:
        params = [netuid] if per_net else []
        try:
            row = decode(kind, name, chain.query(name, params, pin["block_hash"]))
            is_stored = chain.stored(name, params, pin["block_hash"]) if presence else "not-checked"
        except Stop as exc:
            emit({"line": "STOP", "what": name, "error": str(exc)})
            return EXIT_STOP
        except Exception as exc:  # noqa: BLE001
            emit({"line": "STOP", "what": name, "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])})
            return EXIT_STOP
        vals[name] = row["value"]
        emit({"line": "ROW", "item": name, "key": ("netuid %d" % netuid) if per_net else "global",
              "value": row["value"], "stored": is_stored, "src": "lib.rs:%d" % src_line, "ref": ref,
              "block": pin["block"]})
        if name == "NetworksAdded" and row["value"] is not True:
            emit({"line": "STOP", "what": "NetworksAdded",
                  "error": "netuid %d is not an added network at block %d: every other row would be a chain default"
                           % (netuid, pin["block"])})
            return EXIT_STOP
    failed = []
    for item, value, want, ok in expectations(expect_state, vals):
        emit({"line": "PASS" if ok else "FAIL", "item": item, "value": value, "expected": want})
        if not ok:
            failed.append(item)
    emit({"line": "SUMMARY", "rows": len(ROWS), "expect_state": expect_state, "failed": failed,
          "verdict": "FAIL" if failed else "OK", "block": pin["block"], "spec_version": pin["spec_version"]})
    return EXIT_FAIL if failed else EXIT_OK


def main(argv: Optional[List[str]] = None, chain_factory: Any = None) -> int:
    p = argparse.ArgumentParser(description="READ-ONLY emission-enable rows (no key path, no send)")
    p.add_argument("--network", required=True, choices=sorted(ENDPOINTS))
    p.add_argument("--netuid", required=True, type=int)
    p.add_argument("--url", default=None, help="override endpoint (genesis still checked for finney)")
    p.add_argument("--expect-state", default="any", choices=("any", "registered", "started"))
    p.add_argument("--no-presence", action="store_true", help="skip the raw stored=yes/no check per row")
    try:
        a = p.parse_args(argv)
    except SystemExit:
        return EXIT_REFUSED
    if a.netuid <= 0 or a.netuid > 65535:
        sys.stdout.write(json.dumps({"line": "REFUSED", "error": "netuid must be 1..65535 (0 = root)"}) + "\n")
        return EXIT_REFUSED
    url = a.url or ENDPOINTS[a.network]
    try:
        chain = (chain_factory or Chain.connect)(url)
    except Exception as exc:  # noqa: BLE001
        sys.stdout.write(json.dumps({"line": "STOP", "what": "connect", "error": type(exc).__name__}) + "\n")
        return EXIT_STOP
    return run(chain, a.network, a.netuid, a.expect_state, not a.no_presence)


if __name__ == "__main__":
    sys.exit(main())
