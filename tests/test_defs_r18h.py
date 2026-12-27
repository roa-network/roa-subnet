"""DEFS r18h: an owner ruling (split activation gate + r18h items), an owner ruling and the six r18g audits.

Each MUST-FAIL test is written to fail on the r18g tree (tree-r18g-bak); the docstring says why. COVERAGE tests pin
branches r18f already wired (review V18G L2) and are expected to pass on r18g too. Written without a local run (this
host has no pytest and no network SDK); the test server runs compile, the must-fail run on r18g and the x3 run.

    1  an owner ruling: a problem of ONE held job freezes that job only; a structural problem freezes every money move
    2  an owner ruling, review H1: every live marketplace is built from its network file; the recovery asks for it itself;
       the local file is never funded
    3  the testnet 615 signer, signer equality, the address format, sr25519 only, the time form of a kept row
    4  review M1: an ordinary signed close was recorded between its signing and the close
    5  the daily report: activation problems read directly, rows of the marketplace never dropped, one key per list,
       window-end refunds that are really owed
    6  review L2 fault tests: split race, J2 race, payer kind, never-delivered close too early, unreadable close time
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from _eco_util import NETUID, make_world
from roa.common.errors import ConfigError
from roa.common.keys import ED25519, is_valid_ss58, ss58_prefix
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import networks as NW
from roa.economy import signed as S
from test_defs_j1_j7 import (
    _cold_restart_council,
    _decision,
    _desk,
    _disk_world,
    _held_decision,
    _held_lock,
    _ledger,
    _lock_record,
    _migrated_held_lock,
    _network_file,
    _plus_seconds,
    _refunds,
    _write_desk,
)
from test_defs_r18f import _one_second_passes_after_the_check

NETWORK_FILES = Path(__file__).resolve().parents[1] / "config" / "networks"
SEVENTY_TWO_HOURS = M.HELD_DECISION_MAX_AGE_HOURS * 3600
TESTNET_COUNCIL = "5FvgaWuZpjwRthXCAxVNKCTMzUyonaNczB9NU2VwDT1DhyNx"  # PUBLIC address of the testnet-only key (an owner ruling)
OTHER_FORMAT = "15oF4uVJwmo4TdGW7VfQxNLavjCXviqxT9S1MgbjMNHr6Sp5"  # a well-formed address of SS58 format 0, not 42


def _raw(name):
    return json.loads((NETWORK_FILES / name).read_text(encoding="utf-8"))


def _bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def _testnet(council):
    return _network_file(netuid=NETUID, held_lock_signer=council.ss58_address)


def _two_jobs_one_held(tmp_path):
    """Two open locks on one Desk: job-o, a payer's migrated held lock decided never-delivered by the Council key (on
    no network name), and job-p, an ordinary payer job that was never delivered. Both are due once the clock passes
    the later deadline + 24 h."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    world.fund("bob", 10)
    other = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("bob", "job-p", 1, deadline_utc=other))
    held = _lock_record(desk, "job-o")
    world.market.resolve_held_lock(
        "job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o"))
    return world, desk, ledger, council, max(deadline, other)


# ------------------------------------------------------------------ 1: the split gate (an owner ruling)

def test_r18h_1_one_held_job_with_a_mismatched_decision_is_frozen_alone_and_the_other_job_is_refunded_on_time(tmp_path):
    """MUST-FAIL (an owner ruling; review V18G M1). The marketplace restarts on testnet (its network file given):
    the kept decision of job-o was signed for another network (a per-job problem). r18g: activation_problems() is not
    empty, so recover_deadlines() returns before ANY job: job-p's refund is not made (recovered == []). r18h: job-p is
    refunded on time; job-o stays locked, held for a person, listed under its own id and in the daily report."""
    world, desk, ledger, council, due = _two_jobs_one_held(tmp_path)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    assert any("job-o" in text for text in world.market.activation_problems())
    world.clock.now = M.add_hours(due, 25)
    # defs r18j (review V18I M1): the behaviour first, so that r18g fails HERE and not on an r18h-only method
    assert world.market.tick()["recovered"] == ["job-p"]  # r18g: [] (every job frozen with job-o)
    assert world.ledger.job_locked("job-p") is None and _refunds(world) == 1
    assert world.market._structural_problems() == []
    frozen = world.market.held_job_problems()
    assert list(frozen) == ["job-o"] and "another network" in frozen["job-o"][0]
    assert world.ledger.job_locked("job-o") is not None
    assert any(job == "job-o" and "#11028" in error for job, _utc, error in world.market.overdue_errors())
    assert not any(job == "_activation" for job, _utc, _error in world.market.overdue_errors())
    report = world.market.daily_report()
    assert list(report["held_jobs_frozen"]) == ["job-o"] and report["structural_problems"] == []
    assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("job-o") is not None  # still held


def test_r18h_1_a_structural_problem_still_freezes_every_money_move(tmp_path):
    """CONTROL (an owner ruling: structural problems keep freezing ALL money moves). The same two locks; the Desk
    file lost its migration mark. Nothing is recovered, neither book changes, the reason is listed under
    _activation, and both jobs are still open."""
    world, desk, ledger, council, due = _two_jobs_one_held(tmp_path)
    data = _desk(desk)
    data.pop(M.DESK_SCHEMA_KEY, None)
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    # defs r18j (review V18I M1 step 5): activation_problems() exists and names the reason on r18g and r18h alike
    assert any("not migrated" in text for text in world.market.activation_problems())
    world.clock.now = M.add_hours(due, 25)
    book, desk_bytes = _bytes(ledger), _bytes(desk)
    assert world.market.tick()["recovered"] == []
    assert _bytes(ledger) == book and _bytes(desk) == desk_bytes and _refunds(world) == 0
    assert world.ledger.job_locked("job-p") is not None and world.ledger.job_locked("job-o") is not None
    assert any(job == "_activation" and "not migrated" in error for job, _utc, error in world.market.overdue_errors())


# ------------------------------------------------------------------ 2: the network file (an owner ruling, review V18G H1)

def _live_kw(world, tmp_path, **over):
    kw = dict(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
              oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
              seed_at_close=lambda job_id, utc: b"\x07" * 32, funding_edges_of=lambda utc: [],
              judge_ledger=_ledger(), seeded_avg_judge_cost_microusd=1000, category_decision=_decision(world, DEF.CATEGORIES),
              category_signer=world.addr("registry"), desk_counter_path=str(tmp_path / "desk.json"), live=True,
              outbox_sink=lambda item: True, network="test", held_lock_signer=throwaway_keypair().ss58_address,
              # FIX-F (release merge 27 Nov): the merged live start also needs the judges' journal and escrow ledger
              # files (v15 S1c), as FIX-A gave test_fix9_m1; each caller passes its own tmp_path, so every live start
              # here has its own set of files (one process per set of files). The gate each test proves is unchanged
              journal_path=str(tmp_path / "journal.jsonl"), ledger_path=str(tmp_path / "ledger-file.json"))
    kw.update(over)
    return kw


def test_r18h_2_a_live_marketplace_without_its_network_file_does_not_start(tmp_path):
    """MUST-FAIL (an owner ruling; review V18G M1). r18g: a live marketplace with a typed signer and no file
    started (only require_funded_start() refused it, if called). r18h: the constructor refuses it; with its file it
    starts."""
    world = make_world()
    # defs r18l (an owner ruling): a live start takes only the repo's own file (test-615.json, unchanged): subnet
    # 615 and the Council address it names; the category decision is written for that subnet
    kw = _live_kw(world, tmp_path, netuid=615, held_lock_signer=TESTNET_COUNCIL,
                  category_decision=_decision(world, DEF.CATEGORIES, netuid=615))
    with pytest.raises(M.MarketError, match="live start without its network file"):
        M.Marketplace(**kw)
    # defs r18k (an owner ruling): the file is read by the marketplace itself (network_file)
    started = M.Marketplace(**dict(kw, network_file=str(NETWORK_FILES / "test-615.json")))
    assert started.funded_problems() == []


def test_r18h_2_the_recovery_itself_refuses_a_named_marketplace_without_its_network_file(tmp_path):
    """MUST-FAIL (review V18G H1: "tests that call recovery directly, without require_funded_start()"). A testnet
    marketplace, migrated, durable ledger, a due never-delivered lock, but built WITHOUT its network file.
    r18g: recover_deadlines() refunds. r18h: nothing moves, both files byte for byte, the reason is listed; with the
    file the same direct call refunds."""
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    world = _cold_restart_council(world, desk, ledger, council, network="test")
    if world.market._desk_schema is None:
        world.market.migrate_legacy_desk()
    world.clock.now = M.add_hours(deadline, 25)
    book, desk_bytes = _bytes(ledger), _bytes(desk)
    assert world.market.recover_deadlines() == []  # r18g: ["job-o"] (asked before any r18h-only method, review V18I M1)
    assert _bytes(ledger) == book and _bytes(desk) == desk_bytes and world.ledger.job_locked("job-o") is not None
    assert world.market.funded_problems() and "network file" in world.market.funded_problems()[0]
    assert any(job == "_activation" and "network file" in error for job, _utc, error in world.market.overdue_errors())
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    assert world.market.recover_deadlines() == ["job-o"] and _refunds(world) == 1


def test_r18h_2_the_local_file_is_never_used_for_funded_work(tmp_path):
    """MUST-FAIL (review V18G H1: "reject local configs for funded use"; an owner ruling). r18g has no
    funded_problems(); its require_funded_start() passed for a marketplace built from the local file once activated.
    r18h: a marketplace built from the local file lists the refusal; live, it is an activation problem too."""
    local = NW.load_config(NETWORK_FILES / "local.json")
    world = make_world()
    plain = M.Marketplace(netuid=NETUID, params=world.params, members=world.members, ledger=world.ledger,
                          oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                          network="local", held_lock_signer=local.held_lock_signer, network_config=local)
    # defs r18j (review V18I M1 step 3): the refusal is asked first (r18g has require_funded_start(), not
    # funded_problems()): on r18g it does not raise with this reason
    with pytest.raises(M.MarketError, match="local test file"):
        plain.require_funded_start()
    assert any("local test file" in text for text in plain.funded_problems())
    live_world = make_world()
    from test_defs_j1_j7 import _as_network_file  # defs r18k: imported here, so this module still loads on r18j

    # defs r18k (an owner ruling): a live start takes only a file it reads itself (network_file)
    # defs r18l (an owner ruling): and only one from the repo's own config/networks folder. A local file with a
    # subnet, written elsewhere, is refused at the start (r18k started it and listed "local test file"); the repo's own
    # local.json names no subnet and is refused live too. Live, the local file never starts at all
    kw = _live_kw(live_world, tmp_path, network="local", held_lock_signer=local.held_lock_signer,
                  network_file=_as_network_file(replace(local, netuid=NETUID)))
    with pytest.raises(M.MarketError, match="outside the repo's own config/networks folder"):
        M.Marketplace(**kw)
    with pytest.raises(M.MarketError, match="another subnet"):
        M.Marketplace(**dict(kw, network_file=str(NETWORK_FILES / "local.json")))


# ------------------------------------------------------------------ 3: the signer of the network file

def test_r18h_3_the_testnet_615_file_names_the_testnet_council_address_and_no_placeholder():
    """MUST-FAIL (an owner ruling; review V18G L3). r18g: the file held a placeholder note and no signer. r18h: the
    PUBLIC address of the testnet-only Council key, written in format 42, and no note; the mainnet file names no
    signer (fail closed)."""
    raw = _raw("test-615.json")
    assert raw.get("held_lock_signer") == TESTNET_COUNCIL and "held_lock_signer_placeholder" not in raw
    testnet = NW.load_config(NETWORK_FILES / "test-615.json")
    assert testnet.netuid == 615 and testnet.held_lock_signer_problems() == []
    assert ss58_prefix(TESTNET_COUNCIL) == 42
    # FIX-N (an owner ruling): the mainnet file names no signer (written at deployment on the owner's word)
    finney = _raw("finney.json")
    assert "held_lock_signer" not in finney and "held_lock_signer_placeholder" not in finney
    assert NW.load_config(NETWORK_FILES / "finney.json").held_lock_signer_problems() != []


def test_r18h_3_a_signer_in_another_address_format_is_refused_by_the_loader_and_the_marketplace():
    """MUST-FAIL (review V18G L3). r18g accepted any valid address of any SS58 format. r18h: the loader and the
    constructor ask for the format of the network (42)."""
    assert is_valid_ss58(OTHER_FORMAT) and ss58_prefix(OTHER_FORMAT) == 0
    with pytest.raises(ConfigError, match="address format"):
        # defs r18j (review V18I M1 step 4): no placeholder note beside the signer, so r18g's file refuses nothing else
        NW.parse_config(dict(_raw("test-615.json"), held_lock_signer=OTHER_FORMAT, held_lock_signer_placeholder=None))
    bad = replace(NW.load_config(NETWORK_FILES / "test-615.json"), netuid=NETUID, held_lock_signer=OTHER_FORMAT)
    assert bad.held_lock_signer_problems() != []
    world = make_world()
    with pytest.raises(M.MarketError, match="address format"):
        M.Marketplace(netuid=NETUID, params=world.params, members=world.members, ledger=world.ledger,
                      oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                      network="test", held_lock_signer=OTHER_FORMAT, network_config=bad)


def test_r18h_3_a_local_file_with_no_signer_starts_with_none_only():
    """MUST-FAIL (review V18G L1). r18g: a local file naming no signer started with ANY signer the caller handed in.
    r18h: equality without exception; held_lock_signer_problems() says the same as the constructor (review L4)."""
    unnamed = replace(NW.load_config(NETWORK_FILES / "local.json"), held_lock_signer=None,
                      held_lock_signer_key_type=None)  # FIX-M (an owner ruling one field): no signer = no key type either (the loader refuses a key type alone)
    world = make_world()

    def build(signer):
        return M.Marketplace(netuid=NETUID, params=world.params, members=world.members, ledger=world.ledger,
                             oracle=world.oracle, desk=world.desk, clock=world.clock,
                             seed_of=lambda job_id: b"\x07" * 32, network="local", held_lock_signer=signer,
                             network_config=unnamed)
    with pytest.raises(M.MarketError, match="is not the Council signer of the network file"):
        build(throwaway_keypair().ss58_address)
    assert build(None)._held_lock_signer is None
    assert unnamed.held_lock_signer_problems() == [] and unnamed.held_lock_signer_problems(live=True) != []


def test_r18h_3_an_ed25519_held_lock_decision_is_refused_at_intake(tmp_path):
    """MUST-FAIL (an owner ruling; review V18G L1). The Council address configured is an ed25519 key's. r18g: its
    signed decision was taken (the envelope's own key type was used). r18h: refused, nothing written."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    edkey = throwaway_keypair(ED25519)
    world = _cold_restart_council(world, desk, ledger, edkey)
    held = _lock_record(desk, "job-o")
    with pytest.raises(M.MarketError, match="sr25519"):
        world.market.resolve_held_lock("job-o", _held_decision(world, edkey, M.HELD_NEVER_DELIVERED, held["sha256"],
                                                               job_id="job-o"))
    assert _lock_record(desk, "job-o") == held and not _desk(desk).get(M.HELD_PROOFS_KEY)


def _kept_row(world, key, held, decided, recorded):
    signed = _held_decision(world, key, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o", decided_utc=decided)
    return {"job_id": "job-o", "decision": M.HELD_NEVER_DELIVERED, "decision_sha256": S.parse(signed).payload_sha256,
            "signer": key.ss58_address, "decided_utc": decided, "recorded_utc": recorded,
            "lock_sha256": held["sha256"], "envelope": signed, "held_record": held}


def test_r18h_3_a_kept_row_signed_with_an_ed25519_key_is_refused_when_the_desk_file_is_read(tmp_path):
    """MUST-FAIL (an owner ruling). r18g read the row (signature good for its declared key type). r18h: the Desk
    file is refused as malformed."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    edkey = throwaway_keypair(ED25519)
    held = _lock_record(desk, "job-o")
    data = _desk(desk)
    data.setdefault(M.HELD_PROOFS_KEY, {})["job-o"] = _kept_row(world, edkey, held, world.clock.now, world.clock.now)
    _write_desk(desk, data)
    with pytest.raises(M.MarketError, match="sr25519"):
        _cold_restart_council(world, desk, ledger, edkey)


def test_r18h_3_a_kept_row_whose_time_is_not_a_real_time_is_refused_when_the_desk_file_is_read(tmp_path):
    """MUST-FAIL (review V18G L4). The times of a kept row are compared as text; r18g checked their form with a
    prefix match only, so a signed "2026-11-31T10:00:00Z" (no such day) loaded. r18h: refused as malformed."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    data = _desk(desk)
    data.setdefault(M.HELD_PROOFS_KEY, {})["job-o"] = _kept_row(world, council, held, "2026-11-31T10:00:00Z",
                                                                 "2026-11-31T11:00:00Z")
    _write_desk(desk, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _cold_restart_council(world, desk, ledger, council)


# ------------------------------------------------------------------ 4: an ordinary close was recorded before it (review V18G M1)

def _refunded_on_a_decision(tmp_path):
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    world.market.resolve_held_lock(
        "job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o"))
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-o"] and _refunds(world) == 1
    world.market._save_desk_counts()
    close = [entry for entry in world.ledger.entries if entry.kind == E.KIND_REFUND][0]
    return world, desk, ledger, council, close


def test_r18h_4_an_ordinary_close_whose_decision_says_it_was_recorded_after_the_close_is_listed(tmp_path):
    """MUST-FAIL (review V18G M1; an owner ruling). The refund was made on a kept decision; the Desk row is then
    changed to say the decision was recorded one hour AFTER the close (still valid at the close by its signed
    time). r18g compared the decided time with the close only: nothing listed. r18h: listed in the whole diagnostic
    list and as a problem of that job only (held_job_problems; an owner ruling: the start is not refused)."""
    world, desk, ledger, council, close = _refunded_on_a_decision(tmp_path)
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_refund_problems() == []  # the untouched row fits
    data = _desk(desk)
    data[M.HELD_PROOFS_KEY]["job-o"]["recorded_utc"] = M.add_hours(close.time, 1)
    _write_desk(desk, data)
    world.clock.now = M.add_hours(close.time, 2)
    world = _cold_restart_council(world, desk, ledger, council)
    problems = world.market.held_refund_problems()
    assert len(problems) == 1 and "job-o" in problems[0] and "not recorded between" in problems[0]  # r18g: []
    assert problems[0] in world.market.activation_problems()
    assert list(world.market.held_job_problems()) == ["job-o"]  # an owner ruling: a problem of that job only


# ------------------------------------------------------------------ 5: the daily report

def test_r18h_5_the_daily_report_reads_the_activation_problems_directly_and_has_one_key_per_list(tmp_path):
    """MUST-FAIL (review V18G M2, L1). r18g: no activation_problems key (the reason could only be read in the bounded
    overdue_errors), two keys for the reconciled rows, schema /1. r18h: the keys, one list, schema /2."""
    world, desk, ledger, council, due = _two_jobs_one_held(tmp_path)
    world = _cold_restart_council(world, desk, ledger, council, network="test", config=_testnet(council))
    report = world.market.daily_report()
    assert report["schema"] == "roa.market-report/2" == M.MARKET_REPORT_SCHEMA
    assert report["activation_problems"] == world.market.activation_problems() != []
    assert report["structural_problems"] == [] and list(report["held_jobs_frozen"]) == ["job-o"]
    assert "held_proofs_reconciled" not in report and "held_proof_reconciled_after_the_fact" in report


def test_r18h_5_a_row_of_the_marketplace_itself_is_never_dropped_from_the_sweep_errors():
    """MUST-FAIL (review V18G M2). r18g: once OVERDUE_ERRORS_MAX job rows were listed, the "_activation" row (why the
    whole sweep stands still) was dropped and only counted. r18h: never dropped; a job row still is."""
    world = make_world()
    market = world.market
    for n in range(M.OVERDUE_ERRORS_MAX):
        market._sweep_error(f"job-{n}", world.clock.now, M.MarketError("x"))
    market._sweep_error("_activation", world.clock.now, M.MarketError("no lock is recovered"))
    assert any(job == "_activation" for job, _utc, _error in market.overdue_errors())  # r18g: dropped
    dropped = market._overdue_errors_dropped
    market._sweep_error("job-extra", world.clock.now, M.MarketError("x"))
    assert market._overdue_errors_dropped == dropped + 1


def test_r18h_5_window_end_refunds_owed_lists_only_refunds_that_are_owed(tmp_path):
    """MUST-FAIL (review V18G L2 = review M3 = review L2). A person's "requester-ineligible" decision: listed while it
    may be used; r18g still listed it once it was 72 hours old (no refund can follow it) and when the configured
    signer is another one (its decision may not move money). r18h: not listed then; held_reasons() says why."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    decided = world.clock.now
    assert world.market.window_end_refunds_owed() == ["seed-1"]
    world.clock.now = _plus_seconds(decided, SEVENTY_TWO_HOURS)
    assert world.market.window_end_refunds_owed() == []  # r18g: ["seed-1"]
    assert "seed-1" in world.market.held_reasons()
    world.clock.now = decided
    world = _cold_restart_council(world, desk, ledger, throwaway_keypair())  # another Council signer
    assert world.market.window_end_refunds_owed() == []  # r18g: ["seed-1"]


# ------------------------------------------------------------------ 6: fault tests (review V18G L2)

def test_r18h_6_a_split_settle_is_refused_by_the_decision_check_at_72_hours_and_nothing_is_entered(tmp_path):
    """COVERAGE (review V18G L2: the settle_split admission race). The marketplace's own admission check of a kept
    "requester-eligible" decision is handed to the ledger's split settle. At 71:59:59 of the entry time it would
    admit; at exactly 72:00:00 the split is refused inside the ledger: no entry, the lock still open."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    row = world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_ELIGIBLE, lock))
    decided = world.clock.now
    admit = world.market._held_close_kw("seed-1", M.HELD_ELIGIBLE, row["decision_sha256"])["admit"]
    admit(_plus_seconds(decided, SEVENTY_TWO_HOURS - 1))  # admitted
    world.clock.now = _plus_seconds(decided, SEVENTY_TWO_HOURS)
    _asset, units = world.ledger.job_locked("seed-1")
    entries = len(world.ledger.entries)
    with pytest.raises(M.MarketError, match="72 hours"):
        world.ledger.settle_split("seed-1", [(world.addr("cy"), units)], note="split", admit=admit)
    assert len(world.ledger.entries) == entries and world.ledger.job_locked("seed-1") == (_asset, units)


def test_r18h_6_a_person_decided_j2_refund_is_refused_when_the_clock_reaches_72_hours_before_the_entry(tmp_path, monkeypatch):
    """COVERAGE (review V18G L2: the J2 refund admission race). The decision is 71:59:59 old at the market's check; the
    clock crosses 72:00:00 before the ledger writes: no refund, the lock stays open, the job is listed."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    decided = world.clock.now
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = _plus_seconds(decided, SEVENTY_TWO_HOURS - 1)
    entries, book = len(world.ledger.entries), _bytes(ledger)
    with monkeypatch.context() as patch:
        _one_second_passes_after_the_check(patch, world)
        swept = world.market.tick()
    assert world.clock.now == _plus_seconds(decided, SEVENTY_TWO_HOURS)
    assert swept["recovered"] == [] and _refunds(world) == 0
    assert len(world.ledger.entries) == entries and _bytes(ledger) == book
    assert world.ledger.job_locked("seed-1") is not None
    assert any(job == "seed-1" and "72 hours" in error for job, _utc, error in world.market.overdue_errors())


def test_r18h_6_a_close_whose_ledger_lock_had_another_payer_kind_is_listed(tmp_path, monkeypatch):
    """COVERAGE (review V18G L2: payer-kind mismatch at replay). The hold that was signed names a payer's lock; the
    ledger (as read at the next start) says the lock was the Treasury seed's. Listed, nothing repaired."""
    world, desk, ledger, council, close = _refunded_on_a_decision(tmp_path)
    monkeypatch.setattr(E.EscrowLedger, "job_payer", lambda self, job_id: E.TREASURY_SEED)
    world = _cold_restart_council(world, desk, ledger, council)
    problems = world.market.held_refund_problems()
    assert len(problems) == 1 and "another payer" in problems[0]


def test_r18h_6_a_never_delivered_close_not_after_deadline_plus_24_hours_is_listed(tmp_path):
    """COVERAGE (review V18G L2). A refund that names a kept never-delivered decision was entered at deadline + 23 h (by
    hand: the sweep never does). At the next start it is listed as not the close of this hold."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    row = world.market.resolve_held_lock(
        "job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o"))
    world.clock.now = M.add_hours(deadline, 23)
    world.ledger.refund("job-o", note=M.HELD_REFUND_NOTE + row["decision_sha256"])
    world = _cold_restart_council(world, desk, ledger, council)
    problems = world.market.held_refund_problems()
    assert len(problems) == 1 and "deadline + 24 h" in problems[0]
    assert list(world.market.held_job_problems()) == ["job-o"]


def test_r18h_6_a_close_with_no_readable_time_is_a_problem_not_a_crash(tmp_path):
    """COVERAGE (review V18G L2: unreadable stored close timestamp). _held_close_problem is asked with a close whose time
    cannot be read: it answers with the problem; it never raises and never infers a time."""
    world, desk, ledger, council, close = _refunded_on_a_decision(tmp_path)
    world = _cold_restart_council(world, desk, ledger, council)
    proof = world.market._held_proofs["job-o"]
    for bad in (None, "yesterday", "2026-11-25T10:00:00Z\n"):
        fake = SimpleNamespace(time=bad, hash=close.hash, note=close.note)
        assert "no readable time" in world.market._held_close_problem("job-o", proof, fake)
