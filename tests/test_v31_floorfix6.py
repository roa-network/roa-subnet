"""FIX ROUND 6 (owner GO an owner ruling): G1, G2 and G3, without the command line.

G1  A live run passes every check the send itself makes (the row is due, the mode, the write guard,
    the operator key and its proxy rule, the chain's own plan of the row) BEFORE it writes the day's
    evidence or its sent record. A run that is refused there, or whose row is not due, writes nothing
    into the evidence folder, so the day stays open and a corrected run is accepted. A day that WAS
    written stays locked exactly as before (R5).
G2  An evidence file is checked with a network file only when both name the same netuid.
G3  The stand-alone month-cap helper never skips its label check (tests/test_v31_floorfix2.py and
    tests/test_v31_floorfix5.py hold the cases; one more here).

The sender here is the real one (roa.economy.nullweights.NullWeightSender) on the in-memory chain. The
"key" is a plain object with an address: no key file, no key code, no network. The same rules are
tested through the command line in tests/test_v31_floorfix6_cli.py (real SDK).
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from _month_util import burn_all_day, earned_day
from roa.common.config import NETWORK_LOCAL, Mode, Settings
from roa.common.errors import ConfigError, GuardError
from roa.economy import dayfiles as DF
from roa.economy import networks as NW
from roa.economy import nullweights as N
from roa.economy import pipeline as PL
from roa.economy import welfare as WF
from roa.economy.params import launch_params
from roa.validator.ranking import WeightVector
from roa.validator.weights import SendRules
from dataclasses import replace

P = launch_params()
LOW = replace(P, emission_tax_bp=500)
DAY = "2026-12-03"
NETUID = 77
VALIDATOR, OPERATOR = "validator-hotkey", "operator-key"
ROW = WeightVector(netuid=NETUID, day=DAY, version_key=0, uids=(9, 50), units=(65535, 65535))


class World:
    """One network day on the in-memory chain: UID 0 holds the sole permit; the operator signs by proxy."""

    def __init__(self, tmp_path, *, proxy: bool = True, key_path: str | None = "memory://throwaway-test-key",
                 mode: Mode = Mode.LIVE, signer_address: str = OPERATOR) -> None:  # fmt: skip
        self.config = SimpleNamespace(data_dir=str(tmp_path / "data"))
        self.folder, self.scratch = tmp_path / "data" / "evidence", tmp_path / "data" / "dry-run"
        self.chain = N.FakeNullChain(netuid=NETUID, commit_reveal=False)
        self.chain.register(0, VALIDATOR)
        self.chain.register(9, "treasury-hotkey")
        self.chain.register(50, "burn-hotkey")
        self.chain.stake = {0: 1000}
        if proxy:
            self.chain.grant_weights_proxy(VALIDATOR, OPERATOR)
        self.settings = Settings(network=NETWORK_LOCAL, netuid=NETUID, mode=mode, key_path=key_path, validator_hotkey_ss58=VALIDATOR)
        self.signer = SimpleNamespace(ss58_address=signer_address, sign=lambda message: b"not a signature (test)")
        self.on_disk_at_send: list[str] | None = None
        real_send = self.chain.send_raw_weights

        def recording_send(**kwargs):
            self.on_disk_at_send = self.files()
            return real_send(**kwargs)

        self.chain.send_raw_weights = recording_send  # what is on disk at the moment the row reaches the chain

    def sender(self) -> N.NullWeightSender:
        return N.NullWeightSender(self.settings, self.chain, rules=SendRules(expect_commit_reveal=False), key_loader=lambda path: self.signer)

    def run(self, evidence, *, live: bool = True, burn_all: bool = False, carried=None):
        out = io.StringIO()
        with DF._day_lock(DF._lock_folder(self.config, self.folder, live), DAY):
            outcome = DF._finish_day(
                out, day=DAY, live=live, burn_all=burn_all, folder=self.folder, scratch=None if live else DF._dry_run_folder(self.config),
                evidence=evidence, carried=carried, notes=(), vector=ROW, burn_failures=[], make_sender=self.sender,
            )  # fmt: skip
        return outcome, out.getvalue()

    def files(self) -> list[str]:
        return sorted(path.name for path in self.folder.iterdir()) if self.folder.exists() else []

    def into_the_quiet_window(self) -> None:
        self.chain.block = self.chain.tempo * 5 - 3  # 3 blocks before the epoch (the rules keep 10 quiet)

    def out_of_the_quiet_window(self) -> None:
        self.chain.block = self.chain.tempo * 5 + 100


def _sent_day_stays_locked(world: World, written: dict, other: dict) -> None:
    """R5, unchanged: once the day is written and its row sent, other inputs are refused, live or dry."""
    stored = (world.folder / f"evidence-{DAY}.json").read_bytes()
    assert json.loads(stored) == written
    calls = len(world.chain.weight_calls)
    for live in (True, False):
        outcome, text = world.run(other, live=live)
        assert outcome == DF.DAY_REFUSED and "A published day is never replaced" in text
        assert (world.folder / f"evidence-{DAY}.json").read_bytes() == stored and len(world.chain.weight_calls) == calls
    assert not (world.scratch / f"evidence-{DAY}.json").exists()


# ---------------------------------------------------------------- G1: the send's own checks come before the record


def test_g1_the_public_plan_passes_where_the_send_itself_refuses(tmp_path) -> None:
    """The gap of round 5: plan()["ok"] says nothing about the proxy, the key or the chain's own plan."""
    world = World(tmp_path, proxy=False)
    plan = world.sender().plan(ROW)
    assert plan["ok"] is True and plan["failures"] == [] and plan["due"] is True
    with pytest.raises(N.NullRefused, match="NotProxy"):
        world.sender().prepare(ROW)
    with pytest.raises(N.NullRefused, match="NotProxy"):
        world.sender().send(ROW)  # send refuses at the same place, as before
    assert world.chain.weight_calls == []


def test_g1_a_live_run_the_chain_plan_refuses_writes_nothing_and_the_corrected_run_is_accepted(tmp_path) -> None:
    world = World(tmp_path, proxy=False)
    wrong, right = earned_day(DAY, LOW), earned_day(DAY, P)
    with pytest.raises(N.NullRefused, match="NotProxy"):  # the command prints REFUSED (EXIT_REFUSED)
        world.run(wrong)
    assert world.files() == [] and world.chain.weight_calls == []  # no evidence, no sent record, no carried file; the lock is released
    # the same refusal with a carried-activities file to write: not written either
    with pytest.raises(N.NullRefused):
        world.run(wrong, carried={"hotkey-1": {"bond_filled_units": 5}})
    assert world.files() == []
    # the refused run did not lock the day: the CORRECTED inputs are accepted, written and sent
    world.chain.grant_weights_proxy(VALIDATOR, OPERATOR)
    outcome, text = world.run(right)
    assert outcome == DF.DAY_OK and "evidence written:" in text and "sent:" in text and len(world.chain.weight_calls) == 1
    # the evidence and the sent record were on disk before the row reached the chain, under the day's lock
    assert world.on_disk_at_send == [f"day-{DAY}.lock", f"evidence-{DAY}.json", f"sent-{DAY}.json"]
    assert json.loads((world.folder / f"sent-{DAY}.json").read_text()) == {
        "schema": DF.SENT_SCHEMA, "day": DAY, "evidence_sha256": PL.hash_canonical(right)}  # fmt: skip
    _sent_day_stays_locked(world, right, wrong)


def test_g1_a_live_run_that_is_not_due_writes_nothing_and_the_corrected_run_is_accepted(tmp_path) -> None:
    world = World(tmp_path)
    wrong, right = earned_day(DAY, LOW), earned_day(DAY, P)
    world.into_the_quiet_window()
    plan = world.sender().plan(ROW)
    assert plan["ok"] is True and plan["due"] is False  # "ok" alone does not say that the row is due
    outcome, text = world.run(wrong)
    assert outcome == DF.DAY_ERROR and "not sent:" in text and "inside the quiet window" in text
    assert "nothing is written to" in text and "evidence written:" not in text
    assert world.files() == [] and world.chain.weight_calls == []
    world.out_of_the_quiet_window()
    outcome, text = world.run(right)  # corrected inputs, now due: accepted
    assert outcome == DF.DAY_OK and "evidence written:" in text and len(world.chain.weight_calls) == 1
    _sent_day_stays_locked(world, right, wrong)
    # the day is written: a later run of the SAME inputs that is not due keeps the file and sends nothing
    world.into_the_quiet_window()
    outcome, text = world.run(right)
    assert outcome == DF.DAY_ERROR and "evidence kept" in text and "not sent:" in text and len(world.chain.weight_calls) == 1
    assert world.files() == [f"evidence-{DAY}.json", f"sent-{DAY}.json"]


def test_g1_a_live_run_the_write_guard_or_the_key_rule_refuses_writes_nothing(tmp_path) -> None:
    evidence = earned_day(DAY, P)
    for world in (World(tmp_path / "no-key-path", key_path=None),  # live with no --key-path
                  World(tmp_path / "direct", signer_address=VALIDATOR)):  # the key is the validator hotkey itself
        assert world.sender().plan(ROW)["ok"] is True
        with pytest.raises(GuardError):
            world.run(evidence)
        assert world.files() == [] and world.chain.weight_calls == []
    # a sender whose mode is not live: nothing is signed, and nothing is written
    world = World(tmp_path / "not-live", mode=Mode.DRY_RUN)
    outcome, text = world.run(evidence)
    assert outcome == DF.DAY_ERROR and "dry run: nothing is signed" in text and world.files() == [] and world.chain.weight_calls == []


def test_g1_a_live_burn_all_day_goes_the_same_way_and_is_sent_as_before(tmp_path) -> None:
    world = World(tmp_path)
    burn, other = burn_all_day(DAY), burn_all_day(DAY, LOW)
    world.into_the_quiet_window()
    outcome, text = world.run(other, burn_all=True)
    assert outcome == DF.DAY_ERROR and "not sent:" in text and world.files() == []
    world.out_of_the_quiet_window()
    outcome, text = world.run(burn, burn_all=True)
    assert outcome == DF.DAY_OK and "evidence written:" in text and len(world.chain.weight_calls) == 1
    assert world.on_disk_at_send == [f"day-{DAY}.lock", f"evidence-{DAY}.json"]  # burn-all: no sent record, as before
    assert world.files() == [f"evidence-{DAY}.json"]
    stored = (world.folder / f"evidence-{DAY}.json").read_bytes()
    for live in (True, False):  # the written burn-all day is never replaced (R5, unchanged)
        outcome, text = world.run(other, live=live, burn_all=True)
        assert outcome == DF.DAY_REFUSED and "never replaced" in text
        assert (world.folder / f"evidence-{DAY}.json").read_bytes() == stored and len(world.chain.weight_calls) == 1


def test_g1_a_submission_the_chain_does_not_take_still_freezes_the_day(tmp_path) -> None:
    """After every check passed the row is handed to the chain. Whatever the chain then answers, the day
    is written and locked (the sent record is written before the submission, as in round 3)."""
    world = World(tmp_path)
    evidence, other = earned_day(DAY, P), earned_day(DAY, LOW)
    world.chain.send_raw_weights = lambda **kwargs: {"success": False, "error": "the chain did not take it (test)"}
    outcome, text = world.run(evidence)
    assert outcome == DF.DAY_ERROR and "evidence written:" in text and "not sent:" in text
    assert world.files() == [f"evidence-{DAY}.json", f"sent-{DAY}.json"]
    outcome, text = world.run(other)
    assert outcome == DF.DAY_REFUSED and "A published day is never replaced" in text


def test_g1_a_dry_run_makes_no_send_check_and_writes_nothing_canonical(tmp_path) -> None:
    world = World(tmp_path, proxy=False, key_path=None)  # a live run here would be refused twice over
    outcome, text = world.run(earned_day(DAY, P), live=False)
    assert outcome == DF.DAY_OK and "dry run: the row would be sent now" in text
    assert not world.folder.exists() and (world.scratch / f"evidence-{DAY}.json").exists()


def test_g1_send_is_prepare_then_submit_and_submit_takes_only_a_ready_row(tmp_path) -> None:
    world = World(tmp_path)
    sender = world.sender()
    world.into_the_quiet_window()
    waiting = sender.prepare(ROW)
    assert waiting.ready is False and "quiet window" in waiting.reason and waiting.signer is None and waiting.permit is None
    assert sender.send(ROW) == {"sent": False, "reason": waiting.reason, "vector_sha256": ROW.sha256}
    for not_ready in (waiting, None, {"ready": True}, replace(waiting, ready=True)):
        with pytest.raises(N.NullRefused, match="only a row that passed every check"):
            sender.submit(not_ready)
    assert world.chain.weight_calls == []
    world.out_of_the_quiet_window()
    ready = sender.prepare(ROW)
    assert ready.ready is True and ready.proxy_for == VALIDATOR and world.chain.weight_calls == []  # prepare sends nothing
    assert "signer" not in repr(ready) and "permit" not in repr(ready)  # the key object and the permit are not in the text form
    sent = sender.submit(ready)
    assert sent["sent"] is True and sent["vector_sha256"] == ROW.sha256 and len(world.chain.weight_calls) == 1
    assert sender.state.last_vector_sha256 == ROW.sha256 and sender.state.history[-1]["day"] == DAY
    # send in one step: the same answer shape as before
    other = World(tmp_path / "one-step")
    sent = other.sender().send(ROW)
    assert sent["sent"] is True and set(sent) == {"sent", "vector_sha256", "chain"} and len(other.chain.weight_calls) == 1
    quiet = World(tmp_path / "dry", mode=Mode.DRY_RUN)
    assert quiet.sender().send(ROW) == {"sent": False, "reason": "dry run: nothing is signed", "vector_sha256": ROW.sha256}


# ---------------------------------------------------------------- G2: a file is checked with its own network's file


def _network(netuid) -> SimpleNamespace:
    return SimpleNamespace(netuid=netuid, network="local")


def test_g2_an_evidence_file_of_another_netuid_is_refused() -> None:
    evidence = earned_day(DAY, P)
    assert evidence["netuid"] == NETUID
    assert NW.require_evidence_of_network(evidence, _network(NETUID)) is None
    for netuid in (NETUID + 1, 615, None, "77", 77.0, True):
        with pytest.raises(ConfigError, match="REFUSED: the evidence file .* is checked only with its own network's file"):
            NW.require_evidence_of_network(evidence, _network(netuid))
    for stated in (NETUID + 1, None, "77", 77.0, True):
        with pytest.raises(ConfigError, match="REFUSED"):
            NW.require_evidence_of_network(dict(evidence, netuid=stated), _network(NETUID))
    without = {k: v for k, v in evidence.items() if k != "netuid"}
    for not_of_the_network in (without, [], None, "evidence"):
        with pytest.raises(ConfigError, match="REFUSED"):
            NW.require_evidence_of_network(not_of_the_network, _network(NETUID))
    with pytest.raises(ConfigError, match=f"day {DAY}.*netuid {NETUID}.*netuid 615"):
        NW.require_evidence_of_network(evidence, _network(615))
    # a file of another network that DOES rebuild from its own inputs: the rebuild alone would accept it
    elsewhere = earned_day(DAY, P, netuid=NETUID + 1)
    assert elsewhere["netuid"] == NETUID + 1 and PL.rebuild(elsewhere).evidence == elsewhere
    with pytest.raises(ConfigError, match="REFUSED"):
        NW.require_evidence_of_network(elsewhere, _network(NETUID))
    assert NW.require_evidence_of_network(elsewhere, _network(NETUID + 1)) is None


# ---------------------------------------------------------------- G3: the month helper alone


def test_g3_the_month_helper_refuses_a_file_without_inputs_with_or_without_a_month() -> None:
    real = earned_day(DAY, P)
    assert WF.month_linked_max([real]) == WF.WF8_AGGREGATE_MAX
    stripped = {k: v for k, v in real.items() if k != "inputs"}
    for month_start in (None, DAY):
        with pytest.raises(WF.WelfareError, match=f"the evidence of {DAY} carries no inputs: REFUSED"):
            WF.month_linked_max([stripped], month_start=month_start)
    relabelled = json.loads(json.dumps(real))
    relabelled["outputs"]["mode"] = "pre-validation-burn-all"
    with pytest.raises(WF.WelfareError, match="its own inputs do not give"):
        WF.month_linked_max([relabelled])
