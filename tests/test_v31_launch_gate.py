"""v3.1 fix pass (audits C4, C6, X1, X2, K3): the start call and the PoW door open only
after the burn row reads back from the chain and the hard chain tests G1.19/G1.22 pass."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from roa.economy import launch as LG
from roa.economy import validation_start as VS
from roa.economy.__main__ import EXIT_OK, EXIT_REFUSED, main
from roa.economy.nullweights import NullView

ROOT = Path(__file__).resolve().parents[1]
H = "ab" * 32
PASS = {"G1.19": {"result": "PASS", "evidence_sha256": H}, "G1.22": {"result": "PASS", "evidence_sha256": "cd" * 32}}
# G1 (an owner ruling, N21): the start gate also needs the tax-finding and signed-acceptance hashes
START = {**PASS, "tax-finding": {"sha256": "ef" * 32}, "acceptance": {"sha256": "12" * 32, "yearly_amount_alpha": 394_000, "yearly_amount_usd_micro": 1_970_000 * 10**6, "usd_value_on": "2026-11-01"}}


def test_the_start_gate_needs_the_stored_burn_row_and_both_hard_tests() -> None:
    good = dict(netuid=301, burn_uid=0, owner_uid=0, permit_uids=(0,), stored_row={0: 65535}, recycle_or_burn="Burn", gates=START, today="2026-11-02")  # today is required by the start record check
    report = LG.start_call_gate(**good)
    assert report["ok"] and "start-call --netuid 301" in report["owner_command"] and report["signed"] is False
    for change, words in (
        ({"stored_row": None}, "no row of the Seat"),
        ({"stored_row": {}}, "no row of the Seat"),
        ({"stored_row": {0: 65535, 7: 1}}, "names UIDs"),
        ({"stored_row": {0: 0}}, "zero"),
        ({"permit_uids": ()}, "permit holder"),
        ({"permit_uids": (5,)}, "permit holder"),
        ({"owner_uid": None}, "owner hotkey's UID"),
        ({"recycle_or_burn": "Recycle"}, "RecycleOrBurn"),
        ({"gates": {}}, "G1.19"),
        ({"gates": {**START, "G1.22": {"result": "FAIL", "evidence_sha256": H}}}, "G1.22"),
        ({"gates": {**START, "G1.19": {"result": "PASS", "evidence_sha256": "short"}}}, "G1.19"),
        ({"gates": PASS}, "tax finding"),
        ({"burn_uid": 3, "stored_row": {3: 65535}}, "fallback Burn UID"),
    ):
        report = LG.start_call_gate(**{**good, **change})
        assert not report["ok"] and report["owner_command"] is None
        assert any(words in problem for problem in report["problems"]), (change, report["problems"])
    fallback = LG.start_call_gate(**{**good, "burn_uid": 3, "stored_row": {3: 65535}, "fallback_burn_uid_checked": True})
    assert fallback["ok"]


def test_the_pow_door_stays_shut_until_the_row_reads_back() -> None:
    good = dict(netuid=301, burn_uid=0, stored_row={0: 65535}, expected_row={0: 65535}, gates=PASS)
    assert LG.pow_open_gate(**good)["ok"]
    assert "network_pow_registration_allowed --value true" in LG.pow_open_gate(**good)["owner_command"]
    after_start = dict(good, stored_row={0: 50000, 12: 4000, 40: 11535}, expected_row={"0": 50000, "12": 4000, "40": 11535})
    assert LG.pow_open_gate(**after_start)["ok"]
    for change, words in (
        ({"stored_row": None}, "stays shut"),
        ({"stored_row": {12: 65535}}, "no weight"),
        ({"stored_row": {0: 65535, 12: 3}}, "not the expected row"),
        ({"expected_row": None}, "no expected row"),
        ({"gates": {"G1.19": PASS["G1.19"]}}, "G1.22"),
        ({"pow_floor": 1000, "min_difficulty": 10}, "below the published floor"),
        ({"pow_floor": 1000, "min_difficulty": None}, "below the published floor"),
    ):
        report = LG.pow_open_gate(**{**good, **change})
        assert not report["ok"] and report["owner_command"] is None
        assert any(words in problem for problem in report["problems"]), (change, report["problems"])
    assert LG.pow_open_gate(**{**good, "pow_floor": 1000, "min_difficulty": 1000})["ok"]


def test_the_start_record_needs_every_g_v_item_and_the_owner_go() -> None:
    for name in ("judge-families-3-live-incl-local", "verifier-bench-5-or-standby-rule", "wave-l1-documents-final",
                 "chain-tests-g1-19-g1-22", "owner-go", "l1-stack-ready"):
        assert name in VS.REQUIRED_GATES
    gates = {name: H for name in VS.REQUIRED_GATES if name != "owner-go"}
    with pytest.raises(VS.ValidationStartError, match="owner-go"):
        VS.build_start_record(netuid=301, network="test", start_day="2026-12-20", params_sha256=H, burn_uid=0,
                              gates=gates, made_utc="2026-12-19T12:00:00Z")


@dataclass
class FakeLaunchChain:
    owner: int | None = 0
    permits: tuple = (0,)
    rows: dict = field(default_factory=lambda: {0: {0: 65535}})
    rob: str = "Burn"

    def null_view(self, netuid):
        return NullView("Null", 1, 2500, self.permits, {0: "owner-hot"})

    def owner_uid(self, netuid):
        return self.owner

    def stored_row(self, netuid, uid):
        return self.rows.get(uid)

    def recycle_or_burn(self, netuid):
        return self.rob


def _config(tmp_path, burn_uid=0) -> Path:
    raw = json.loads((ROOT / "config" / "networks" / "test.json").read_text())
    raw["netuid"] = 301
    raw["burn_uid"] = burn_uid
    target = tmp_path / "test.json"
    target.write_text(json.dumps(raw))
    return target


def _gates(tmp_path, gates) -> Path:
    target = tmp_path / "gates.json"
    target.write_text(json.dumps(gates))
    return target


def _cli(argv, chain):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, stdout=out, stderr=err, chain_factory=lambda settings: chain)
    return code, out.getvalue(), err.getvalue()


def test_cli_launch_gate_refuses_then_prints_the_owner_call(tmp_path) -> None:
    config, gates = _config(tmp_path), _gates(tmp_path, START)  # G1 (an owner ruling, N21): start needs the two hashes
    code, out, _ = _cli(["launch-gate", "--config", str(config), "--stage", "start-call", "--gates", str(gates)], FakeLaunchChain())
    assert code == EXIT_OK and "start-call --netuid 301" in out
    code, out, _ = _cli(["launch-gate", "--config", str(config), "--stage", "start-call", "--gates", str(gates)], FakeLaunchChain(rows={}))
    assert code == EXIT_REFUSED and "REFUSED" in out and "no row of the Seat" in out
    code, out, _ = _cli(["launch-gate", "--config", str(config), "--stage", "pow-open", "--gates", str(gates)], FakeLaunchChain())
    assert code == EXIT_OK and "network_pow_registration_allowed" in out
    no_tests = _gates(tmp_path, {})
    code, out, _ = _cli(["launch-gate", "--config", str(config), "--stage", "pow-open", "--gates", str(no_tests)], FakeLaunchChain())
    assert code == EXIT_REFUSED and "G1.19" in out and "G1.22" in out
