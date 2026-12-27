"""DEFS r18f: the fixes asked by the two r18e reviews (review V18E M1, L2; review V18E F1, F3, F4).

Every test here is written to FAIL on the r18e tree (the docstring says on which line and why). They were written
without a run (the fix round had no way to run anything): the first run, the must-fail run on the r18e tree and the
x3 run come after it. The helpers come from tests/test_defs_j1_j7.py (the held-lock worlds of r16 to r18d).

    1  the Council signer is in the network file, and the marketplace takes no other address
    2  no recovery runs on a named network before the activation is checked
    3  the 72-hour rule is asked with the time of the ledger close itself (one clock reading)
    4  a restart checks the expired decision that was replaced, and every close against its kept decision
    5  an ELIGIBILITY decision that expired unused is replaced once, and the money moves on the fresh one only
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from _eco_util import NETUID, make_world
from roa.common.errors import ConfigError
from roa.common.keys import is_valid_ss58
from roa.common.testing import throwaway_keypair
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import networks as NW
from roa.economy import signed as S
from test_defs_j1_j7 import (
    _cold_restart_council,
    _desk,
    _disk_world,
    _expired_then_replaced,
    _held_decision,
    _held_lock,
    _lock_record,
    _migrated_held_lock,
    _plus_seconds,
    _refunds,
    _write_desk,
)

NETWORK_FILES = Path(__file__).resolve().parents[1] / "config" / "networks"
SEVENTY_TWO_HOURS = M.HELD_DECISION_MAX_AGE_HOURS * 3600


def _raw(name: str) -> dict:
    return json.loads((NETWORK_FILES / name).read_text(encoding="utf-8"))


def _bytes(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def _file_market(world, config, signer, **over):
    """A marketplace built FROM a network file, with the held-lock signer the caller hands in. defs r18k (owner ruling
    an owner ruling): the file is written out and the marketplace reads it itself through the trusted loader
    (network_file); a test that gives network_config itself (None: the r18e way) gets no file."""
    from test_defs_j1_j7 import _as_network_file  # defs r18k: imported here, so this module still loads on r18j

    settings = dict(netuid=NETUID, params=world.params, members=world.members, ledger=world.ledger, oracle=world.oracle,
                    desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32, network=config.network,
                    held_lock_signer=signer)
    if "network_config" not in over:
        settings["network_file"] = _as_network_file(config)
    settings.update(over)
    return M.Marketplace(**settings)


def _filled_testnet_file(signer: str):
    """The testnet file as it will read once the public address is filled in (here: a throwaway test address, and the
    subnet of the test world)."""
    return replace(NW.load_config(NETWORK_FILES / "test-615.json"), netuid=NETUID, held_lock_signer=signer,
                   held_lock_signer_placeholder=None)


# ------------------------------------------------------------------ 1: the Council signer of the network file

def test_fix18f_1_the_network_files_carry_the_council_signer_field_and_the_testnet_one_is_a_placeholder():
    """MUST-FAIL (review V18E M1; an owner ruling). r18e: no network file and no NetworkConfig had a
    signer field (the loader refuses the two new names as unknown). r18f: the testnet 615 file carries the field as
    a clearly marked placeholder (no signer: start refused), the local file names a local test address, and the
    mainnet file and the plain testnet file carry neither name (the mainnet signer is written only on the owner's
    exact word for that step)."""
    # defs r18h (an owner ruling): the testnet 615 file now names the PUBLIC address of the testnet-only Council key,
    # and the placeholder note is gone (both in one edit); test_defs_r18h checks the address itself
    testnet = NW.load_config(NETWORK_FILES / "test-615.json")
    assert testnet.held_lock_signer is not None and is_valid_ss58(testnet.held_lock_signer)
    assert testnet.held_lock_signer_placeholder is None and "held_lock_signer_placeholder" not in _raw("test-615.json")
    assert testnet.held_lock_signer_problems() == []
    local = NW.load_config(NETWORK_FILES / "local.json")
    assert local.held_lock_signer is not None and is_valid_ss58(local.held_lock_signer)
    assert local.held_lock_signer_problems() == []
    # FIX-N (an owner ruling): the mainnet file names NO signer and no placeholder (fail closed); the address is
    # written at deployment on the owner's exact word after the coldkey swap. The plain testnet file names none and
    # carries the placeholder note (start refused)
    raw = _raw("finney.json")
    assert "held_lock_signer" not in raw and "held_lock_signer_key_type" not in raw
    assert "held_lock_signer_placeholder" not in raw and "council_signer" not in raw
    config = NW.load_config(NETWORK_FILES / "finney.json")
    assert config.held_lock_signer is None and config.held_lock_signer_problems() != []
    raw = _raw("test.json")
    assert "held_lock_signer" not in raw and "TO FILL" in raw["held_lock_signer_placeholder"]
    config = NW.load_config(NETWORK_FILES / "test.json")
    assert config.held_lock_signer is None and config.held_lock_signer_problems() != []
    # the two names go out again only when they are set (older files read and write as before)
    assert testnet.to_dict() == _raw("test-615.json") and local.to_dict() == _raw("local.json")
    assert NW.load_config(NETWORK_FILES / "finney.json").to_dict() == _raw("finney.json")  # FIX-M: round-trips
    assert "held_lock_signer" not in NW.load_config(NETWORK_FILES / "finney.json").to_dict()  # FIX-N an owner ruling


def test_fix18f_1_the_loader_refuses_a_bad_signer_a_mainnet_placeholder_and_a_placeholder_beside_a_signer():
    """MUST-FAIL (r18e refuses every one of these files too, but as "unknown names": the texts below are r18f's). The
    signer is a real address or null; the placeholder is a note, never in the mainnet file, never beside a signer."""
    address = throwaway_keypair().ss58_address
    with pytest.raises(ConfigError, match="held_lock_signer is not a valid address"):
        NW.parse_config(dict(_raw("test-615.json"), held_lock_signer="not-an-address", held_lock_signer_placeholder=None))
    with pytest.raises(ConfigError, match="a placeholder is for testnet/local only"):
        NW.parse_config(dict(_raw("finney.json"), held_lock_signer_placeholder="to be filled in"))
    with pytest.raises(ConfigError, match="stands only while held_lock_signer is null"):
        NW.parse_config(dict(_raw("test-615.json"), held_lock_signer=address,
                             held_lock_signer_placeholder="to be filled in"))  # defs r18h: the file has no note now
    with pytest.raises(ConfigError, match="a note"):
        NW.parse_config(dict(_raw("test-615.json"), held_lock_signer_placeholder=7))
    filled = NW.parse_config(dict(_raw("test-615.json"), held_lock_signer=address, held_lock_signer_placeholder=None))
    assert filled.held_lock_signer == address and filled.held_lock_signer_problems() == []
    assert filled.to_dict()["held_lock_signer"] == address and "held_lock_signer_placeholder" not in filled.to_dict()


def test_fix18f_1_a_start_from_the_testnet_file_is_refused_while_its_signer_is_a_placeholder():
    """MUST-FAIL (review V18E M1, review V18E F1: "start-up REFUSED if missing"). r18e: the marketplace has no network_config
    (TypeError), and with a signer typed by the caller a testnet marketplace started although its network file
    named none. r18f: built from the testnet 615 file as it is (placeholder), nothing starts, whatever valid
    address the caller hands in."""
    # defs r18h: the shipped file now names its signer; the placeholder form is rebuilt here (signer null + the note)
    world = make_world()
    testnet = replace(NW.load_config(NETWORK_FILES / "test-615.json"), held_lock_signer=None,
                      held_lock_signer_key_type=None,  # FIX-M (an owner ruling one field): no signer = no key type either (the loader refuses a key type alone)
                      held_lock_signer_placeholder="PLACEHOLDER - NOT A SIGNER")
    old = world.ledger.gate.__self__
    with pytest.raises(M.MarketError, match="names no Council signer"):
        _file_market(world, testnet, throwaway_keypair().ss58_address, netuid=testnet.netuid)
    assert world.ledger.gate.__self__ is old  # nothing was handed over


def test_fix18f_1_only_the_signer_of_the_network_file_starts_a_marketplace_on_its_network_and_subnet():
    """MUST-FAIL (review V18E F1: the constructor "takes an arbitrary valid address from the caller, not an address bound to
    the loaded network file"; cross-wiring). r18e has no network_config. r18f: another valid address, the file of
    another network and the file of another subnet are each refused; the address the file names starts; and the
    funded gate (require_funded_start) refuses a marketplace that was built without its network file."""
    council = throwaway_keypair()
    filled = _filled_testnet_file(council.ss58_address)
    with pytest.raises(M.MarketError, match="is not the Council signer of the network file"):
        _file_market(make_world(), filled, throwaway_keypair().ss58_address)
    with pytest.raises(M.MarketError, match="for another network"):
        _file_market(make_world(), NW.load_config(NETWORK_FILES / "local.json"), council.ss58_address, network="test")
    with pytest.raises(M.MarketError, match="another subnet"):
        _file_market(make_world(), replace(filled, netuid=NETUID + 1), council.ss58_address)
    with pytest.raises(M.MarketError, match="another subnet"):
        _file_market(make_world(), replace(filled, netuid=None), council.ss58_address)  # a named network names its subnet
    started = _file_market(make_world(), filled, council.ss58_address)
    with pytest.raises(M.MarketError, match="not activated"):
        started.require_funded_start()  # bound to its file; the activation gate is the next thing asked
    typed = _file_market(make_world(), filled, council.ss58_address, network_config=None)  # the r18e way
    with pytest.raises(M.MarketError, match="not built from its network file"):
        typed.require_funded_start()


def test_fix18f_1_the_local_file_starts_with_its_own_signer_or_with_none_and_never_with_another():
    """MUST-FAIL (an owner ruling: only local testing starts without a signer). r18e has no network_config. r18f:
    the local file starts with the address it names; a local file that names none starts without one (the local
    exception); a local file that names one refuses every other address, and "none" as well."""
    local = NW.load_config(NETWORK_FILES / "local.json")
    assert _file_market(make_world(), local, local.held_lock_signer)._held_lock_signer == local.held_lock_signer
    for other in (throwaway_keypair().ss58_address, None):
        with pytest.raises(M.MarketError, match="is not the Council signer of the network file"):
            _file_market(make_world(), local, other)
    unnamed = replace(local, held_lock_signer=None, held_lock_signer_key_type=None)  # FIX-M (an owner ruling one field): no signer = no key type either (the loader refuses a key type alone)
    assert _file_market(make_world(), unnamed, None)._held_lock_signer is None


# ------------------------------------------------------------------ 2: no recovery before the activation is checked

def test_fix18f_2_no_recovery_runs_on_a_named_network_before_the_activation_is_checked(tmp_path):
    """MUST-FAIL (review V18E F1: "a named market with a durable ledger, tracked due lock and missing migration mark can
    sweep it even though require_activation() refuses"). A testnet marketplace starts on a durable ledger and a Desk
    file that was never migrated or attested; a tracked lock is due (never delivered, deadline + 24 h passed).
    r18e: the first tick refunds it. r18f: the first tick recovers nothing and leaves both files byte for byte, the
    reason is listed; once the Desk file is attested the same tick makes the refund."""
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    data = _desk(desk)
    data.pop(M.DESK_SCHEMA_KEY, None)  # a Desk file with no migration mark, whatever the helper wrote
    _write_desk(desk, data)
    # defs r18h (review V18G H1): the recovery on a named network asks for the network file itself: it is given here, so
    # that the one thing missing is the migration this test is about
    world = _cold_restart_council(world, desk, ledger, council, network="test",
                                  config=_filled_testnet_file(council.ss58_address))
    assert any("not migrated" in text for text in world.market.activation_problems())
    with pytest.raises(M.MarketError, match="not activated"):
        world.market.require_activation()
    world.clock.now = M.add_hours(deadline, 25)
    entries, book, desk_bytes = len(world.ledger.entries), _bytes(ledger), _bytes(desk)
    for _ in range(2):
        assert world.market.tick()["recovered"] == []  # r18e: ["job-o"], the refund is made before any activation
        assert world.ledger.job_locked("job-o") is not None and _refunds(world) == 0
        assert len(world.ledger.entries) == entries and _bytes(ledger) == book and _bytes(desk) == desk_bytes
        assert any(job == "_activation" and "not migrated" in error for job, _utc, error in world.market.overdue_errors())
    world.market.migrate_legacy_desk()
    assert world.market.activation_problems() == []
    assert world.market.tick()["recovered"] == ["job-o"] and _refunds(world) == 1
    assert not any(job == "_activation" for job, _utc, _error in world.market.overdue_errors())


# ------------------------------------------------------------------ 3: one clock reading for the 72 h rule and the close

def _one_second_passes_after_the_check(patch, world):
    """The market's own check of the decision passes; THEN one second passes, before the ledger writes its entry."""
    real = M.Marketplace._held_proof_kept

    def checked_then_a_second_passes(self, job_id, decision, decision_sha256):
        real(self, job_id, decision, decision_sha256)
        world.clock.now = _plus_seconds(world.clock.now, 1)
    patch.setattr(M.Marketplace, "_held_proof_kept", checked_then_a_second_passes)


def test_fix18f_3_a_never_delivered_refund_is_refused_when_the_clock_reaches_72_hours_before_the_entry(tmp_path, monkeypatch):
    """MUST-FAIL (review V18E F3; an owner ruling: exactly 72:00:00 is too old). The decision is 71:59:59 old when the
    marketplace checks it; the clock reaches 72:00:00 before the ledger writes the refund. r18e: the ledger reads
    its clock on its own and enters the refund at 72:00:00. r18f: the ledger asks the 72 h rule with the ONE time
    it would write: no entry, the lock stays open and held, the job is listed with the reason."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    row = world.market.resolve_held_lock(
        "job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o"))
    decided = world.clock.now
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = _plus_seconds(decided, SEVENTY_TWO_HOURS - 1)
    assert world.clock.now > M.add_hours(deadline, 24)  # the refund is due: only the age of the decision can stop it
    entries, book = len(world.ledger.entries), _bytes(ledger)
    with monkeypatch.context() as patch:
        _one_second_passes_after_the_check(patch, world)
        swept = world.market.tick()
    assert world.clock.now == _plus_seconds(decided, SEVENTY_TWO_HOURS)  # the clock did cross during the preparation
    assert swept["recovered"] == []  # r18e: ["job-o"], a refund dated exactly 72 hours after the decision
    assert len(world.ledger.entries) == entries and _bytes(ledger) == book and _refunds(world) == 0
    assert world.ledger.job_locked("job-o") is not None
    assert _lock_record(desk, "job-o")["life"]["decision"]["decision_sha256"] == row["decision_sha256"]
    assert any(job == "job-o" and "72 hours" in error and "ledger close" in error
               for job, _utc, error in world.market.overdue_errors())
    assert world.market.held_decisions_lapsed()["job-o"]["replaceable"] is True  # expired unused: an owner ruling is open


def test_fix18f_3_an_eligible_settle_is_refused_when_the_clock_reaches_72_hours_before_the_entry(tmp_path, monkeypatch):
    """MUST-FAIL (review V18E F3, the other close: "cover both never-delivered refund and eligible settle/split"). The same
    crossing for the close that follows a person's "requester-eligible" (the settle of the saved plan). r18e pays
    the supplier at 72:00:00. r18f: no ledger entry, nothing published, no settlement, the lock stays open."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_ELIGIBLE, lock))
    decided = world.clock.now
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = _plus_seconds(decided, SEVENTY_TWO_HOURS - 1)
    entries, book = len(world.ledger.entries), _bytes(ledger)
    with monkeypatch.context() as patch:
        _one_second_passes_after_the_check(patch, world)
        swept = world.market.tick()
    assert world.clock.now == _plus_seconds(decided, SEVENTY_TWO_HOURS)
    assert swept["recovered"] == []  # r18e: ["seed-1"], settled at exactly 72 hours
    assert len(world.ledger.entries) == entries and _bytes(ledger) == book
    assert world.market.settled_jobs() == [] and world.market.outbox() == [] and _refunds(world) == 0
    assert world.ledger.job_locked("seed-1") is not None and "seed-1" not in world.market._review_due
    assert any(job == "seed-1" and "72 hours" in error for job, _utc, error in world.market.overdue_errors())


# ------------------------------------------------------------------ 4: restart validation (replacements, historical closes)

@pytest.mark.parametrize("fault", ["another-network", "not-an-authority", "too-old-when-recorded"])
def test_fix18f_4_a_restart_checks_the_expired_decision_that_was_replaced_and_moves_nothing_on_a_bad_one(tmp_path, fault):
    """MUST-FAIL (review V18E F4: the reload "does not recheck the superseded record's network, configured former
    authority/tenure, or original admissibility (including age when first recorded)"). After a real replacement
    (an owner ruling) the EXPIRED row in the Desk file is exchanged for another validly signed record of the same hold:
    signed for another network, or by an address that was never an authority here, or already too old when it was
    recorded. The link (hash, hold, order of the times) still fits. r18e: the file loads, nothing is listed and the
    sweep refunds on the fresh decision. r18f: listed (activation refused), held with its reason, nothing moves."""
    world, desk, ledger, council, held, first, second = _expired_then_replaced(tmp_path)
    data = _desk(desk)
    old = data[M.HELD_REPLACED_KEY]["job-o"]
    key, over, decided = council, {}, old["decided_utc"]
    if fault == "another-network":
        over["network"] = "elsewhere"
    elif fault == "not-an-authority":
        key = throwaway_keypair()
    else:
        decided = M.add_hours(old["recorded_utc"], -(M.HELD_DECISION_MAX_AGE_HOURS + 1))
    forged = _held_decision(world, key, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o", decided_utc=decided, **over)
    digest = S.parse(forged).payload_sha256
    data[M.HELD_REPLACED_KEY]["job-o"] = dict(old, envelope=forged, decision_sha256=digest, signer=key.ss58_address,
                                              decided_utc=decided)
    data[M.HELD_PROOFS_KEY]["job-o"]["replaces"]["decision_sha256"] = digest
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)  # the two rows are linked: the file loads
    problems = world.market.held_proof_problems()
    assert len(problems) == 1 and "job-o" in problems[0] and "replaced" in problems[0]  # r18e: []
    assert problems[0] in world.market.activation_problems()
    entries = len(world.ledger.entries)
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 0  # r18e: refunds on the fresh decision
    assert len(world.ledger.entries) == entries and world.ledger.job_locked("job-o") is not None
    assert "replaced" in world.market.held_reasons()["job-o"]


@pytest.mark.parametrize("fault", ["dated-after-the-close", "72-hours-old-at-the-close", "mark-names-another-close"])
def test_fix18f_4_a_restart_checks_every_close_against_the_kept_decision_behind_it(tmp_path, fault):
    """MUST-FAIL (review V18E F4: closed replay "does not recheck ... payer, deadline+24 h, and decision age/direction at
    close", and "the archival mark's close hash is reported alongside the actual close, not compared"; F3: "validate
    the close's stored timestamp on replay"). An r17 refund (its note names no record) stands in the ledger. A kept
    row for it is then found in the Desk file that the reconciliation itself would have refused: a decision dated
    AFTER the close, or exactly 72 hours old at the close (both written as an unmarked row, the form of an r18c
    file); or a properly reconciled row whose mark was changed to name another close. r18e: the problem is cleared
    (job, word, signer and network fit). r18f: the close is listed, the activation is refused, and the daily list of
    rows linked after the fact says "not cleared"."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    world.clock.now = M.add_hours(deadline, 25)
    world.ledger.refund("job-o", note=M.HELD_REFUND_NOTE_R17)  # what the r17 sweep entered
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    close = [entry for entry in world.ledger.entries if entry.kind == E.KIND_REFUND][0]
    assert len(world.market.held_refund_problems()) == 1  # no kept record yet
    world.clock.now = M.add_hours(deadline, 30)
    if fault == "mark-names-another-close":
        signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o",
                                decided_utc=M.add_hours(deadline, 24))
        world.market.reconcile_held_proof("job-o", signed, held)
        assert world.market.held_refund_problems() == []
        data = _desk(desk)
        data[M.HELD_PROOFS_KEY]["job-o"]["reconciled"]["close_sha256"] = "00" * 32
        needle = "another ledger close"
    else:
        after = fault == "dated-after-the-close"
        decided = M.add_hours(close.time, 1) if after else M.add_hours(close.time, -M.HELD_DECISION_MAX_AGE_HOURS)
        needle = "dated after the ledger close" if after else "hours old or more"
        signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o", decided_utc=decided)
        data = _desk(desk)
        data.setdefault(M.HELD_PROOFS_KEY, {})["job-o"] = {
            "job_id": "job-o", "decision": M.HELD_NEVER_DELIVERED, "decision_sha256": S.parse(signed).payload_sha256,
            "signer": council.ss58_address, "decided_utc": decided, "recorded_utc": world.clock.now,
            "lock_sha256": held["sha256"], "envelope": signed, "held_record": held}
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)
    problems = world.market.held_refund_problems()
    assert len(problems) == 1 and "job-o" in problems[0] and needle in problems[0]  # r18e: [] (cleared)
    assert problems[0] in world.market.activation_problems()
    listed = world.market.held_proof_reconciled_after_the_fact()
    assert [item["job_id"] for item in listed] == ["job-o"]
    assert listed[0]["activation"] == "not cleared: " + problems[0]
    assert listed[0]["ledger_entry_sha256"] == close.hash and len(world.ledger.entries) == close.seq  # nothing was entered


# ------------------------------------------------------------------ 5: an eligibility decision is replaced once (review V18E L2)

def test_fix18f_5_an_expired_eligibility_decision_is_replaced_once_and_the_money_moves_on_the_fresh_one_only(tmp_path, monkeypatch):
    """review V18E L2: every an owner ruling test replaced a payer's never-delivered decision; none replaced an ELIGIBILITY
    decision. A seeded task WITH a passing result is held for its requester's eligibility; "requester-eligible" is
    signed and expires unused; no money moves on it; ONE fresh decision on the same hold replaces it; the settle is
    made on the fresh row only (its note names the fresh hash) and is replayed at the next start.
    MUST-FAIL on r18e on ONE line, said plainly: the line that asks that the settle was ADMITTED by the ledger with
    the time of its own entry (r18e hands the ledger no such check). The behaviour before that line is new coverage
    of the r18d follow-up: by reading it should already hold on r18e, and it has never been run for this decision."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    first = world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_ELIGIBLE, lock))
    decided = world.clock.now
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = _plus_seconds(decided, SEVENTY_TWO_HOURS)
    entries = len(world.ledger.entries)
    assert world.market.tick()["recovered"] == [] and len(world.ledger.entries) == entries  # expired: nothing moves
    assert world.market.settled_jobs() == [] and _refunds(world) == 0
    lapsed = world.market.held_decisions_lapsed()
    assert lapsed["seed-1"]["replaceable"] is True and lapsed["seed-1"]["lock_sha256"] == lock
    assert lapsed["seed-1"]["decision"] == M.HELD_ELIGIBLE
    second = world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_ELIGIBLE, lock))
    assert second["replaces"] == {"decision_sha256": first["decision_sha256"], "utc": world.clock.now}
    assert second["lock_sha256"] == first["lock_sha256"] == lock and len(world.ledger.entries) == entries
    data = _desk(desk)
    assert data[M.HELD_REPLACED_KEY]["seed-1"]["decision_sha256"] == first["decision_sha256"]
    assert data[M.HELD_PROOFS_KEY]["seed-1"]["decision_sha256"] == second["decision_sha256"]
    admitted = []
    real = E.EscrowLedger._post

    def post(self, kind, *args, **kwargs):
        if kind == E.KIND_SETTLE:
            admitted.append(kwargs.get("admit") is not None)
        return real(self, kind, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "_post", post)
        assert world.market.tick()["recovered"] == ["seed-1"]
    assert admitted == [True]  # r18e: [False], the close is not checked with the time of its own entry
    closes = [entry for entry in world.ledger.entries if entry.kind == E.KIND_SETTLE]
    assert len(closes) == 1 and closes[0].note.startswith(M.HELD_ELIGIBLE_CLOSE_NOTE + second["decision_sha256"] + ": ")
    assert first["decision_sha256"] not in closes[0].note
    assert len(world.market.settled_jobs()) == 1 and _refunds(world) == 0
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_refund_problems() == [] and world.market.held_proof_problems() == []
    assert len(world.market.daily_report()["held_decisions_replaced"]) == 1
    money = len(world.ledger.entries)
    assert world.market.tick()["recovered"] == [] and len(world.ledger.entries) == money  # once only
