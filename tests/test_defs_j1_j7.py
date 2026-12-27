"""DEFS round 1 (an owner ruling approved as recommended; an owner ruling b two keys).

Design: memory/r99/v31/definitions/FINAL-RECOMMENDATIONS.md items 1, 4, 9, 11, 18, 25 and Part 4.
Every test names the rule it proves.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from _eco_util import APPEAL_ANSWERS, APPEAL_JUDGES, H, appeal_answer_of, make_world
from roa.common.testing import throwaway_keypair
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import selfdeal as D
from roa.economy import signed as S
from roa.economy.params import launch_params
from roa.judges.budget import LANE_ENTRANT, LANE_FEE, CapExceeded, Caps, SpendLedger

TAO = 10**9


def _network_file(name="test-615.json", **over):
    """defs r18h (an owner ruling): a network file of config/networks, loaded, with fields replaced for the test
    world (its subnet, a throwaway Council signer). Every live marketplace is built from one now."""
    from dataclasses import replace
    from pathlib import Path

    from roa.economy import networks as NW
    return replace(NW.load_config(Path(__file__).resolve().parents[1] / "config" / "networks" / name), **over)


def _as_network_file(config):
    """defs r18k (an owner ruling: "funded start loads the network file itself through the trusted loader"):
    the PATH of a network file holding `config` (a path is returned as it is). A test that needs a marketplace which
    may hold funds hands it this path (network_file): the marketplace reads it itself through the trusted loader,
    which checks every field again. A config object handed in (network_config) is an unfunded test path."""
    import atexit
    import json
    import os
    import shutil
    import tempfile

    if isinstance(config, (str, os.PathLike)):
        return config
    # defs r18l (an owner ruling: "tests keep temp files for non-live starts only"; review V18K L): a live
    # start refuses this file (it is not in config/networks); the folder is removed when the test process ends
    folder = tempfile.mkdtemp(prefix="roa-network-file-")
    atexit.register(shutil.rmtree, folder, True)
    path = os.path.join(folder, config.network + ".json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(config.to_dict(), handle)
    return path


def _network_path(name="test-615.json", **over):
    """defs r18k: _network_file(name, **over) written to a file of its own; returns the path (network_file)."""
    return _as_network_file(_network_file(name, **over))


def _shipped(name="test-615.json"):
    """defs r18l (an owner ruling: "the 615 runner passes the repo's own test-615.json (not a copy)"): the PATH of
    the repo's own network file, unchanged. The only kind of file a live start takes."""
    from pathlib import Path

    return str(Path(__file__).resolve().parents[1] / "config" / "networks" / name)


def _shipped_signer(name="test-615.json"):
    """defs r18l: the Council signer the repo's own file names (a public address), read from the file itself."""
    return _network_file(name).held_lock_signer


def _delivered(world, job_id="job-1", check=M.CHECK_JUDGES, poster="ann", supplier="bob", **over):
    # FIX-L (an owner ruling b / an owner ruling two keys, an owner ruling): these DEFS tests prove the two-key flow (the
    # customer's key, then the judges' mark). Since B2-2 that flow is the JUDGES-checked job's; on a BUYER-checked job the
    # buyer's whole acceptance (or silence) IS the mark and settles at once, and verdict() refuses it. So the default
    # job here is judges-checked (it was buyer-checked when DEFS let the judges mark any job). Pass check= for others.
    world.fund(poster, 10)
    world.market.post_job(world.job(poster, job_id, 2, check=check, **over))
    world.market.bid(world.bid(supplier, job_id))
    world.award_to(poster, job_id, supplier)
    world.market.deliver(world.delivery(supplier, job_id))


def _seed_delivered(world, job_id="seed-1", supplier="cy", **over):
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job(job_id, 1, **over))
    world.market.bid(world.bid(supplier, job_id))
    world.award_to("desk", job_id, supplier)
    world.market.deliver(world.delivery(supplier, job_id))


def _counted(world, settled):
    return D.count_jobs([settled], world.members, launch_params())[0]


# ------------------------------------------------------------------ two keys (an owner ruling)

def test_two_keys_acceptance_alone_never_sets_the_mark():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    assert world.market.status("job-1") == M.STATUS_DELIVERED
    assert world.market.key_state("job-1")["mark_bp"] is None
    with pytest.raises(M.MarketError, match="not ready to settle"):
        world.market.settle("job-1")


def test_two_keys_a_mark_alone_never_moves_money_on_a_judges_checked_payer_job():
    world = make_world()
    _delivered(world, check=M.CHECK_JUDGES)
    signed = world.market.verdict("job-1", 9500, M.METHOD_JUDGES, H)
    from roa.economy import signed as S
    verdict = S.open_signed(signed, S.DOMAIN_VERDICT, signer=world.market.desk_address)
    assert verdict["accept_bp"] is None and verdict["quality_bp"] == 9500  # a mark, not a money share
    assert world.market.status("job-1") == M.STATUS_DELIVERED
    with pytest.raises(M.MarketError, match="not ready to settle"):
        world.market.settle("job-1")
    world.market.accept(world.acceptance("ann", "job-1"))
    settled = world.market.settle("job-1")
    assert settled.quality_bp == 9500 and settled.credit_bp == M.BP


def test_two_keys_accepted_but_judged_below_the_gate_pays_money_and_no_credit():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.market.verdict("job-1", 4000, M.METHOD_JUDGES, H)
    settled = world.market.settle("job-1")
    assert settled is not None and settled.gross_units == 2 * TAO  # the customer's own key moved its money
    assert settled.credit_bp == 0  # DEFS fix2: credit is gate-aware (no credit below the gate)
    counted = _counted(world, settled)
    assert counted.supply_usd_micro == 0 and D.RULE_TWO_KEYS in counted.reasons


def test_two_keys_accepted_and_judged_at_the_gate_counts():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    counted = _counted(world, world.market.settle("job-1"))
    assert counted.supply_usd_micro > 0 and D.RULE_TWO_KEYS not in counted.reasons


def test_settlement_record_states_both_keys():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    world.market.settle("job-1")
    from roa.economy import signed as S
    record = S.open_signed(world.market.journal()[-1], S.DOMAIN_SETTLE, signer=world.market.desk_address)
    assert record["customer"] == world.addr("ann") and record["share_how"] == "signed"
    assert record["credit_award_bp"] == M.BP and record["quality_bp"] == 9000  # DEFS fix4 (review L4) name
    assert "credit_bp" not in record


# ------------------------------------------------------------------ J1

def test_j1_silence_for_72_hours_is_acceptance_on_every_check():
    world = make_world()
    _delivered(world, check=M.CHECK_JUDGES)
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    world.clock.now = "2026-11-15T23:59:59Z"
    assert world.market.auto_accept() == []
    world.clock.now = "2026-11-16T00:00:00Z"
    assert world.market.auto_accept() == ["job-1"]
    settled = world.market.settle("job-1")
    assert settled.quality_bp == 9000 and settled.credit_bp == M.BP
    assert world.market.key_state("job-1")["customer"] == DEF.HOW_SILENCE


def test_j1_refusal_then_dispute_won_by_supplier_is_money_and_no_credit():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 0))  # signed refusal
    assert world.market.status("job-1") == M.STATUS_REVIEW
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # the dispute panel rules for the supplier
    settled = world.market.settle("job-1")
    assert settled.gross_units == 2 * TAO  # money moves as the approved escrow terms say
    assert settled.credit_bp == 0 and settled.quality_bp == 0  # but no credit (J1 a)
    assert M.SettledJob.from_dict(settled.to_dict()) == settled
    counted = _counted(world, settled)
    assert counted.supply_usd_micro == 0 and counted.demand_usd_micro == 0
    assert D.RULE_TWO_KEYS in counted.reasons


def test_j1_supplier_dispute_is_money_only():
    world = make_world()
    _delivered(world)
    world.market.dispute(world.dispute_record("bob", "job-1"))
    world.market.verdict("job-1", 8000, M.METHOD_JUDGES, H)
    settled = world.market.settle("job-1")
    assert settled.credit_bp == 0 and settled.quality_bp == 0


def test_j1_part_acceptance_credits_only_the_customers_part():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 5000))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    settled = world.market.settle("job-1")
    assert settled.credit_bp == 5000 and settled.quality_bp == 9000
    part = _counted(world, settled)
    assert D.RULE_TWO_KEYS in part.reasons
    from dataclasses import replace
    whole = _counted(world, replace(settled, credit_bp=M.BP))
    assert part.supply_usd_micro * 2 == whole.supply_usd_micro and part.supply_usd_micro > 0
    assert part.demand_usd_micro * 2 == whole.demand_usd_micro


def test_j1_no_dispute_after_the_customer_accepted():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    with pytest.raises(M.MarketError, match="no delivery to dispute"):
        world.market.dispute(world.dispute_record("bob", "job-1"))
    with pytest.raises(M.MarketError, match="no delivery waiting for acceptance"):
        world.market.accept(world.acceptance("ann", "job-1"))


def test_j1_credited_share_function():
    assert DEF.credited_share_bp(None, None) == 0
    assert DEF.credited_share_bp("signed", 10000) == 10000
    assert DEF.credited_share_bp("silence", 10000) == 10000
    assert DEF.credited_share_bp("dispute", 10000, 0) == 0
    assert DEF.credited_share_bp("dispute", 10000, 3000) == 3000
    assert DEF.credited_share_bp("dispute", 0, 3000) == 0
    assert not DEF.two_keys_ok("signed", 10000, None, 5000)
    assert not DEF.two_keys_ok(None, None, 9000, 5000)
    assert DEF.two_keys_ok("silence", 10000, 5000, 5000)
    with pytest.raises(ValueError):
        DEF.credited_share_bp("judges", 10000)


# ------------------------------------------------------------------ J2

def test_j2_the_requester_must_accept_and_the_desk_key_cannot():
    world = make_world()
    _seed_delivered(world)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    with pytest.raises(M.MarketError, match="not ready to settle"):
        world.market.settle("seed-1")  # judges alone never credit a seeded task (an owner ruling)
    with pytest.raises(M.MarketError, match="only the job's customer"):
        world.market.accept(world.acceptance("desk", "seed-1"))  # the verdict key is not the requester
    world.market.accept(world.acceptance("requester", "seed-1"))
    settled = world.market.settle("seed-1")
    assert settled.quality_bp == 9000 and settled.credit_bp == M.BP


def test_j2_a_named_requester_accepts_and_nobody_else():
    world = make_world(outsiders=("req",))
    _seed_delivered(world, requester=world.addr("req"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    with pytest.raises(M.MarketError, match="only the job's customer"):
        world.market.accept(world.acceptance("desk", "seed-1"))
    world.market.accept(world.acceptance("req", "seed-1"))
    assert world.market.settle("seed-1").credit_bp == M.BP


def test_j2_requester_silence_accepts():
    world = make_world(outsiders=("req",))
    _seed_delivered(world, requester=world.addr("req"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.clock.now = M.add_hours(world.market._jobs["seed-1"].delivered_utc, 72)
    assert world.market.auto_accept() == ["seed-1"]
    assert world.market.settle("seed-1").quality_bp == 9000


def test_j2_requester_rejection_gives_no_credit():
    world = make_world(outsiders=("req",))
    _seed_delivered(world, requester=world.addr("req"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("req", "seed-1", 0, criterion=2))
    assert world.market.status("seed-1") == M.STATUS_REVIEW
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(3)))  # appeal upheld (Q2)
    settled = world.market.settle("seed-1")
    assert settled.credit_bp == 0 and settled.quality_bp == 0


def test_j2_the_supplier_cannot_be_the_requester():
    # DEFS fix2: a member (every supplier is one) is refused as requester already at posting
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    with pytest.raises(M.MarketError, match="a member cannot be a seeded task's requester"):
        world.market.post_job(world.seed_job("seed-2", 1, requester=world.addr("cy")))


def test_j2_only_seeded_tasks_name_a_requester():
    world = make_world()
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="only a seeded task names a requester"):
        world.market.post_job(world.job("ann", "job-r", 1, requester=world.addr("bob")))


def test_j2_below_gate_seeded_result_is_refunded_even_if_accepted():
    world = make_world()
    _seed_delivered(world)
    world.market.verdict("seed-1", 4000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))
    assert world.market.settle("seed-1") is None
    assert world.market.status("seed-1") == M.STATUS_REFUNDED


# ------------------------------------------------------------------ J3

def _ledger():
    clock = lambda: datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)  # noqa: E731
    return SpendLedger(caps=Caps(), clock=clock)


def _reserve(ledger, item, worst, lane=None, family="fam-a"):
    return ledger.reserve(item_id=item, family_id=family, tier="S", paid=True, worst_microusd=worst,
                          est_in_tokens=100, max_out_tokens=100, lane=lane)


def test_j3_fee_lane_needs_a_recorded_fee():
    ledger = _ledger()
    with pytest.raises(CapExceeded) as err:
        _reserve(ledger, "job-f", 100_000, lane=LANE_FEE)
    assert err.value.kind == "fee-lane-unfunded"


def test_j3_fee_funded_calls_sit_outside_the_day_cap():
    ledger = _ledger()
    caps = ledger.caps
    # fill the day cap with unfunded calls (each at the per-call cap, per-item cap respected)
    n = 0
    while True:
        try:
            for _ in range(4):
                _reserve(ledger, f"seed-{n}", caps.call_microusd)
            n += 1
        except CapExceeded as exc:
            # RELEASE MERGE 27 Nov: with the judges JG-G8 reserve an unfunded call without reserve_ok stops at the
            # general share of the day cap first ('day-general'); the fee-lane check below is unchanged
            assert exc.kind in ("day", "day-general", "family-month")
            break
    spent_before = ledger.spent_day()
    ledger.fund_item("job-f", 400_000)
    call = _reserve(ledger, "job-f", 150_000, lane=LANE_FEE)
    assert call and ledger.spent_day() == spent_before  # outside the cap
    assert ledger.spent_fee_lane_month() == 150_000
    with pytest.raises(CapExceeded):
        _reserve(ledger, "seed-x", caps.call_microusd)  # unfunded still refused


def test_j3_fee_lane_never_spends_more_than_the_fee_and_call_caps_still_bind():
    ledger = _ledger()
    ledger.fund_item("job-f", 200_000)
    _reserve(ledger, "job-f", 150_000, lane=LANE_FEE)
    with pytest.raises(CapExceeded) as err:
        _reserve(ledger, "job-f", 100_000, lane=LANE_FEE)
    assert err.value.kind == "fee-lane-item"
    with pytest.raises(CapExceeded) as err:
        _reserve(ledger, "job-g", ledger.caps.call_microusd + 1, lane=LANE_FEE)
    assert err.value.kind == "call-usd"
    with pytest.raises(ValueError):
        ledger.fund_item("job-f", 1)  # once per item
    with pytest.raises(ValueError):
        ledger.fund_item("job-z", 0)


def test_j3_paused_family_still_binds_in_the_fee_lane():
    ledger = _ledger()
    ledger.fund_item("job-f", 400_000)
    ledger.pause_family("fam-a", "test")
    with pytest.raises(CapExceeded) as err:
        _reserve(ledger, "job-f", 100_000, lane=LANE_FEE)
    assert err.value.kind == "family-paused"


def test_j3_lane_values():
    ledger = _ledger()
    with pytest.raises(ValueError):
        _reserve(ledger, "x", 1, lane="other")
    assert _reserve(ledger, "x", 1, lane=LANE_ENTRANT)
    assert DEF.fee_covers_panel(600_000, 600_000) and not DEF.fee_covers_panel(0, 0)
    assert not DEF.fee_covers_panel(100, 101)


# ------------------------------------------------------------------ J4

def test_j4_category_must_be_on_the_closed_list():
    world = make_world()
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="J4"):
        world.market.post_job(world.job("ann", "job-k", 1, kind="essay/1"))
    world.market.post_job(world.job("ann", "job-ok", 1, kind="translation.legal/1"))
    assert DEF.category_of("code.review/1") == "code/1" and DEF.category_of("data/1") == "data/1"
    assert DEF.category_of("Code/1") is None and DEF.category_of("code") is None
    assert DEF.category_problems("code/2", None)  # versions are part of the name


def test_j4_open_list_from_a_signed_decision():
    world = make_world()
    market = _market_with(world, ("text/1", "data/1"))
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="not open"):
        market.post_job(world.job("ann", "job-c", 1))  # code.review/1: code/1 not open
    market.post_job(world.job("ann", "job-t", 1, kind="text.summary/1"))
    with pytest.raises(ValueError):
        DEF.check_open_categories(("essay/1",))
    with pytest.raises(ValueError):
        DEF.check_open_categories(("text/1", "text/1"))


# ------------------------------------------------------------------ J5 (built earlier: restated)

def test_j5_rail_f_uses_the_lower_of_spot_and_7_day_average():
    from roa.economy import fee_reader as F
    assert "LOWER of the spot and the 7-day average" in F.__doc__


# ------------------------------------------------------------------ J6

def test_j6_seeded_task_needs_48_hours_to_its_deadline():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    with pytest.raises(M.MarketError, match="J6"):
        world.market.post_job(world.seed_job("seed-s", 1, deadline_utc=M.add_hours(world.clock.now, 47)))
    world.market.post_job(world.seed_job("seed-ok", 1, deadline_utc=M.add_hours(world.clock.now, 48)))


def test_j6_seeded_award_waits_24_hours_of_applications():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", 1))
    world.market.bid(world.bid("cy", "seed-1"))
    with pytest.raises(M.MarketError, match="J6"):
        world.market.award(world.award("desk", "seed-1", "cy"))
    world.award_to("desk", "seed-1", "cy")  # at post + 24 h
    assert world.market.status("seed-1") == M.STATUS_AWARDED
    assert DEF.desk_window_ok(48 * 3600) and not DEF.desk_window_ok(48 * 3600 - 1)


# ------------------------------------------------------------------ J7

def test_j7_wrong_category_is_a_flag_only_by_default():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H, wrong_category=True, category_answers=_NO_FIT)
    settled = world.market.settle("job-1")
    assert settled.category_flag == DEF.CATEGORY_FLAG_ONLY and settled.quality_bp == 9000
    assert M.SettledJob.from_dict(settled.to_dict()) == settled
    counted = _counted(world, settled)
    assert counted.supply_usd_micro > 0 and D.RULE_CATEGORY_FLAG in counted.reasons


def test_j7_enforced_category_counts_for_nobody():
    world = make_world()
    world.market = _market_with(world, DEF.CATEGORIES, enforced=("code/1",))
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H, wrong_category=True, category_answers=_NO_FIT)
    settled = world.market.settle("job-1")
    assert settled.category_flag == DEF.CATEGORY_ENFORCED and settled.quality_bp == 0
    counted = _counted(world, settled)
    assert counted.supply_usd_micro == 0 and D.RULE_CATEGORY in counted.reasons


def test_j7_the_enforcement_test_numbers():
    assert not DEF.may_enforce_category(99, 0)
    assert DEF.may_enforce_category(100, 1)
    assert not DEF.may_enforce_category(100, 2)
    assert DEF.may_enforce_category(1000, 10) and not DEF.may_enforce_category(1000, 11)
    with pytest.raises(ValueError):
        DEF.check_enforced_categories(("essay/1",))


def test_constructor_refuses_unknown_categories():
    world = make_world()
    with pytest.raises(M.MarketError, match="category decision is refused"):
        _market_with(world, ("essay/1",))


# ------------------------------------------------------------------ DEFS fix 2

_NO_FIT = [{"tier": "S", "local": False, "fits": False}, {"tier": "A", "local": False, "fits": False},
           {"tier": "A", "local": False, "fits": True}]


def _decision(world, opened, enforced=(), signer="registry", **over):
    record = DEF.category_decision_record(
        world.market._netuid, world.addr(signer), opened, enforced,
        {c: DEF.checklist_for(c, H) for c in opened}, "2026-11-01T00:00:00Z")
    record.update(over)
    return S.seal(record, S.DOMAIN_CATEGORIES, world.keys[signer]).to_dict()


def _market_with(world, opened=None, enforced=(), decision=None, signer=None):
    """A second marketplace on the world's ledger with its own category decision (None = none)."""
    if decision is None and opened is not None:
        decision = _decision(world, opened, enforced)
    if decision is not None and signer is None:
        signer = world.addr("registry")
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock,
                         seed_of=lambda job_id: b"\x07" * 32, category_decision=decision, category_signer=signer)


def test_fix2_h1_seeded_split_requester_refusal_upheld_pays_nobody():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", 1))
    for name in ("cy", "dee", "bob"):
        world.market.bid(world.bid(name, "seed-1"))
    world.award_to("desk", "seed-1", world.name_of(world.market.seed_award_choice("seed-1")))
    job = world.market._jobs["seed-1"]
    lead = world.name_of(job.supplier)
    world.market.deliver(world.delivery(lead, "seed-1"))
    others = [world.name_of(a) for a, _ in job.draw if a != job.supplier]
    for name in others:
        world.market.seed_codeliver(world.delivery(name, "seed-1"))
        world.market.seed_coverdict("seed-1", world.addr(name), 9000, H)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    seed_before = world.ledger.balance(E.TREASURY_SEED, "TAO")
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    # DEFS fix4 (review M2): the refusal is upheld by a decided appeal (0 of 5 uphold the supplier)
    world.market.verdict("seed-1", 4000, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    world.market.verdict("seed-1", 4000, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(0)))
    assert world.market.settle("seed-1") is None
    assert world.market.status("seed-1") == M.STATUS_REFUNDED
    assert world.market.settled_jobs() == []  # the judges' 90 marks alone paid nobody
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == seed_before + 1 * TAO  # the lock came back


def test_fix2_h2_requester_is_required_and_independent():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    assert DEF.SEEDED_REQUESTER_REQUIRED is True
    base = world.seed_job("seed-x", 1)
    record = S.parse(base).record()
    record.pop("requester")
    with pytest.raises(M.MarketError, match="names its requester"):
        world.market.post_job(S.seal(record, S.DOMAIN_JOB, world.desk).to_dict())
    with pytest.raises(M.MarketError, match="not the Desk key"):
        world.market.post_job(world.seed_job("seed-y", 1, requester=world.desk.ss58_address))
    with pytest.raises(M.MarketError, match="member"):
        world.market.post_job(world.seed_job("seed-z", 1, requester=world.addr("ann")))
    world.market.post_job(world.seed_job("seed-ok", 1))


def test_fix2_h3_no_decision_closes_every_category_and_tier_one_never_opens_code():  # fix4: renamed (review I1)
    # DEFS fix3 (Q1): with no signed decision NOTHING is open; the interim signer's decision opens
    # the four launch categories (never code/1 or text/1 unless signed)
    world = make_world()
    market = _market_with(world, None)
    world.fund("ann", 10)
    assert DEF.CODE_CATEGORY not in DEF.TIER1_CATEGORIES and "text/1" not in DEF.TIER1_CATEGORIES
    with pytest.raises(M.MarketError, match="code/1 is not open"):
        market.post_job(world.job("ann", "job-c", 1))  # code.review/1
    with pytest.raises(M.MarketError, match="data/1 is not open"):
        market.post_job(world.job("ann", "job-d", 1, kind="data.clean/1"))
    signed = _market_with(world, DEF.TIER1_CATEGORIES)
    with pytest.raises(M.MarketError, match="text/1 is not open"):
        signed.post_job(world.job("ann", "job-t", 1, kind="text.summary/1"))
    with pytest.raises(M.MarketError, match="code/1 is not open"):
        signed.post_job(world.job("ann", "job-c", 1))
    signed.post_job(world.job("ann", "job-d", 1, kind="data.clean/1"))


def test_fix2_h3_the_decision_must_be_signed_by_the_category_signer():
    world = make_world(outsiders=("mallory",))
    forged = _decision(world, DEF.CATEGORIES, signer="mallory")
    with pytest.raises(M.MarketError, match="category decision is refused"):
        _market_with(world, decision=forged, signer=world.addr("registry"))
    tampered = dict(_decision(world, DEF.CATEGORIES))
    tampered["payload"] = tampered["payload"].replace('"data/1",', "", 1)
    with pytest.raises(M.MarketError, match="category decision is refused"):
        _market_with(world, decision=tampered)
    with pytest.raises(M.MarketError, match="together"):
        M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                      oracle=world.oracle, desk=world.desk, clock=world.clock, category_decision=_decision(world, ()))
    no_sandbox = DEF.category_decision_record(
        world.market._netuid, world.addr("registry"), ("code/1",), (),
        {"code/1": {k: H for k in DEF.CHECKLIST_ITEMS}}, "2026-11-01T00:00:00Z")
    with pytest.raises(M.MarketError, match="sandbox_security_review"):
        _market_with(world, decision=S.seal(no_sandbox, S.DOMAIN_CATEGORIES, world.keys["registry"]).to_dict())


def test_fix2_glm_l3_an_empty_signed_list_closes_every_category():
    world = make_world()
    market = _market_with(world, ())
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="not open"):
        market.post_job(world.job("ann", "job-d", 1, kind="data.clean/1"))


def test_fix2_glm_l4_enforced_list_refuses_duplicates():
    with pytest.raises(ValueError, match="twice"):
        DEF.check_enforced_categories(("code/1", "code/1"))


def test_fix2_m1_rate_ceiling_then_credit_scaling():
    from roa.economy.params import launch_params as LP
    params = LP()
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 5000))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # the panel gives the supplier all the money
    settled = world.market.settle("job-1")
    assert settled.credit_bp == 5000
    ceiling_rate = 40_000_000 * M.BP // params.rate_ceiling_multiple_bp  # a ceiling of USD 40, below the gross
    counted = D.count_jobs([settled], world.members, params, rate_card={settled.kind: ceiling_rate})[0]
    from dataclasses import replace
    full = D.count_jobs([replace(settled, credit_bp=M.BP)], world.members, params, rate_card={settled.kind: ceiling_rate})[0]
    assert D.RULE_RATE in full.reasons
    # ceiling first, then the 50% credit: half of the full-credit count (round 1 gave both the same)
    assert abs(counted.supply_usd_micro * 2 - full.supply_usd_micro) <= 2
    assert D.RULE_RATE in counted.reasons and D.RULE_TWO_KEYS in counted.reasons


def test_fix2_m2_seeded_award_leaves_24_hours_of_delivery_and_uses_the_market_time():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    deadline = M.add_hours(world.clock.now, 50)
    world.market.post_job(world.seed_job("seed-1", 1, deadline_utc=deadline))
    world.market.bid(world.bid("cy", "seed-1"))
    world.clock.now = M.add_hours(deadline, -23)  # applications ran 27 h, but 23 h of delivery left
    with pytest.raises(M.MarketError, match="24 h for delivery"):
        world.market.award(world.award("desk", "seed-1", "cy"))
    # posted_utc typed early by the Desk does not shorten the application window
    world2 = make_world()
    world2.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world2.ref(), source=E.SOURCE_OTHER)
    world2.clock.now = "2026-11-14T00:00:00Z"
    world2.market.post_job(world2.seed_job("seed-2", 1, posted_utc="2026-11-13T00:00:00Z"))
    world2.market.bid(world2.bid("cy", "seed-2"))
    world2.clock.now = "2026-11-14T12:00:00Z"  # 36 h after posted_utc, 12 h after the market saw it
    with pytest.raises(M.MarketError, match="J6"):
        world2.market.award(world2.award("desk", "seed-2", "cy"))


def test_fix2_m3_a_late_refusal_on_escrow_is_acceptance_by_silence():
    world = make_world()
    _delivered(world)
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    world.clock.now = M.add_hours(world.market._jobs["job-1"].delivered_utc, 73)  # no tick has run
    world.market.accept(world.acceptance("ann", "job-1", 0))
    assert world.market.status("job-1") == M.STATUS_ACCEPTED
    assert world.market.key_state("job-1")["customer"] == DEF.HOW_SILENCE
    world2 = make_world()
    _delivered(world2)
    world2.clock.now = M.add_hours(world2.market._jobs["job-1"].delivered_utc, 73)
    world2.market.dispute(world2.dispute_record("bob", "job-1"))
    assert world2.market.status("job-1") == M.STATUS_DELIVERED and world2.market.key_state("job-1")["customer"] == DEF.HOW_SILENCE


def test_fix2_m5_no_verdict_after_the_due_time_settles_money_with_no_credit():
    world = make_world()
    _delivered(world, check=M.CHECK_JUDGES)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.clock.now = M.add_hours(world.clock.now, DEF.VERDICT_DUE_HOURS - 1)
    assert world.market.close_overdue_verdicts() == []
    world.clock.now = M.add_hours(world.clock.now, 1)
    world.clock.now = M.add_hours(world.clock.now, 200)  # also past the deadline: expire() closes it
    world.market.expire()
    assert world.market.status("job-1") == M.STATUS_SETTLED
    settled = world.market.settled_jobs()[0]
    assert settled.gross_units == 2 * TAO and settled.credit_bp == 0 and settled.quality_bp == 0
    record = S.parse(world.market.journal()[-1]).record()
    assert record["verdict_missing"] is True and record["quality_bp"] is None and record["credit_award_bp"] == 0
    with pytest.raises(M.MarketError):
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # a late mark never back-dates credit
    assert M.SettledJob.from_dict(settled.to_dict()) == settled


def test_fix2_m5_silence_then_no_verdict_and_seeded_refund():
    world = make_world()
    _delivered(world, check=M.CHECK_JUDGES)
    world.clock.now = M.add_hours(world.market._jobs["job-1"].delivered_utc, 72)
    assert world.market.auto_accept() == ["job-1"]
    world.clock.now = M.add_hours(world.clock.now, DEF.VERDICT_DUE_HOURS)
    assert world.market.close_overdue_verdicts() == ["job-1"]
    assert world.market.status("job-1") == M.STATUS_SETTLED
    seeded = make_world()
    _seed_delivered(seeded)
    seeded.market.accept(seeded.acceptance("requester", "seed-1"))
    seeded.clock.now = M.add_hours(seeded.clock.now, DEF.VERDICT_DUE_HOURS)
    incidents = len(seeded.market.incidents())
    assert seeded.market.close_overdue_verdicts() == ["seed-1"]
    assert seeded.market.status("seed-1") == M.STATUS_REFUNDED
    assert len(seeded.market.incidents()) == incidents  # the supplier is not blamed for a missing mark


def test_fix2_glm_l1_member_requester_refused():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    with pytest.raises(M.MarketError, match="member"):
        world.market.post_job(world.seed_job("seed-m", 1, requester=world.addr("dee")))


def test_fix2_l1_wrong_category_needs_the_panel_rule():
    assert DEF.miscategorised(_NO_FIT)
    assert not DEF.miscategorised([{"tier": "A", "local": False, "fits": False}] * 3)  # no tier S
    assert not DEF.miscategorised([{"tier": "S", "local": True, "fits": False}, {"tier": "S", "local": False, "fits": False}])
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    with pytest.raises(M.MarketError, match="fit answers"):
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H, wrong_category=True)
    with pytest.raises(M.MarketError, match="match"):
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H, wrong_category=True,
                             category_answers=[{"tier": "A", "local": False, "fits": False}] * 2)
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H, category_answers=_NO_FIT[2:])


def test_fix2_l2_fee_lane_overrun_is_recorded():
    ledger = _ledger()
    ledger.fund_item("job-f", 1000)
    call = _reserve(ledger, "job-f", 900, lane=LANE_FEE)
    ledger.settle(call, actual_microusd=1500, in_tokens=1, out_tokens=1, outcome="ok")
    kinds = [row[0] for row in ledger._db.execute("SELECT kind FROM events").fetchall()]
    assert "fee-lane-overrun" in kinds
    with pytest.raises(CapExceeded):
        _reserve(ledger, "job-f", 1, lane=LANE_FEE)


def test_fix2_l3_settled_job_keeps_credit_bp_through_the_file():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 3000))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    settled = world.market.settle("job-1")
    raw = settled.to_dict()
    assert raw["credit_bp"] == 3000 and M.SettledJob.from_dict(raw).credit_bp == 3000


def test_fix2_l4_refusal_names_a_criterion():
    world = make_world()
    _seed_delivered(world)
    with pytest.raises(M.MarketError, match="criterion"):
        world.market.accept(world.acceptance("requester", "seed-1", 0))
    with pytest.raises(M.MarketError, match="criterion"):
        world.market.accept(world.acceptance("requester", "seed-1", M.BP, criterion=1))
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=3))
    assert world.market._jobs["seed-1"].criterion == 3


def test_fix2_l5_entrant_tasks_are_seeded_class():
    from roa.economy import admission as AD
    params = launch_params()
    assert AD.is_entrant_task(M.CLASS_SEED, 1, params)
    assert not AD.is_entrant_task(M.CLASS_OPEN, 1, params) and not AD.is_entrant_task(M.CLASS_VETTED, 1, params)  # J2 / J6 reach Entrant tasks via the seed class


P500, P700, P2 = "5" * 64, "7" * 64, "2" * 64  # DEFS fix4 (review L2): recorded judge-fee payments
_PAYMENTS = {P500: {"job_id": "job-1", "fee_microusd": 500}, P700: {"job_id": "job-1", "fee_microusd": 700},
             P2: {"job_id": "job-2", "fee_microusd": 700}}


def test_fix2_glm_m2_fund_judge_fee_feeds_the_fee_lane():
    from roa.judges.budget import Caps as C, SpendLedger as L
    world = make_world()
    ledger = L(caps=C(), clock=lambda: datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc))
    market = M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                           oracle=world.oracle, desk=world.desk, clock=world.clock, judge_ledger=ledger,
                           seeded_avg_judge_cost_microusd=1000, category_decision=_decision(world, DEF.CATEGORIES),
                           category_signer=world.addr("registry"), judge_fee_payment_of=_PAYMENTS.__getitem__)
    world.fund("ann", 10)
    market.post_job(world.job("ann", "job-1", 1))
    assert market.fund_judge_fee("job-1", 500, 600, P500) is False and ledger.item_fee("job-1") == 0
    assert market.fund_judge_fee("job-1", 700, 600, P700) is True and ledger.item_fee("job-1") == 700


# ------------------------------------------------------------------ DEFS fix3 (an owner ruling + audits round 2)

AH = "a" * 64  # DEFS fix4: the appeal record's hash



def _ap(world, job_id, rows, publish=True):
    """DEFS fix5 (review H1): bind test appeal rows to the appeal_sha256 the market derives from the
    requester's signed refusal (rows naming AH get it; other values are kept), and publish each
    judge's answer so its proof_sha256 is the hash of that answer."""
    derived = world.market.appeal_record_sha256(job_id) if job_id in world.market._jobs else None
    derived = derived or AH
    for row in rows:
        if row.get("appeal_sha256") == AH:
            row["appeal_sha256"] = derived
        answer = {name: row[name] for name in DEF.APPEAL_JUDGE_ANSWER_FIELDS}
        row["proof_sha256"] = DEF.appeal_answer_sha256(answer)
        if publish:
            APPEAL_ANSWERS[(row["judge"], row["job_id"], row["appeal_sha256"])] = answer
    return {"appeal_sha256": derived, "appeal_answers": rows}

def _appeal(upheld, size=5, tier="S", local=False, job_id="seed-1", judges=None, appeal=None):
    judges = judges or [f"judge-{i}" for i in range(size)]
    return [{"judge": judges[i], "tier": tier, "local": local, "upheld": i < upheld, "job_id": job_id,
             "appeal_sha256": appeal or AH, "proof_sha256": f"{i:064x}"} for i in range(size)]


def _seed_refused(world, **over):
    _seed_delivered(world, **over)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    assert world.market.status("seed-1") == M.STATUS_REVIEW


def test_fix3_q1_no_signed_decision_closes_every_category():
    assert DEF.DEFAULT_OPEN_CATEGORIES == ()
    for category in DEF.CATEGORIES:
        assert DEF.category_problems(category.replace("/", ".x/"), None)  # closed with no decision
    assert DEF.category_problems("data.clean/1", DEF.TIER1_CATEGORIES) == []
    assert DEF.category_problems("code.review/1", DEF.TIER1_CATEGORIES)


def test_fix3_q2_seeded_refusal_is_final_without_an_upheld_appeal():
    world = make_world()
    _seed_refused(world)
    before = world.ledger.balance(E.TREASURY_SEED, "TAO")
    signed = world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # a mark alone, no appeal
    verdict = S.open_signed(signed, S.DOMAIN_VERDICT, signer=world.market.desk_address)
    assert verdict["appeal_pending"] is True and verdict["accept_bp"] is None  # fix4 (review M2): window stays open
    assert world.market.status("seed-1") == M.STATUS_REVIEW
    world.clock.now = M.add_hours(world.market._jobs["seed-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    assert world.market.close_overdue_verdicts() == ["seed-1"]  # appeal timeout: the refusal stands
    assert world.market.status("seed-1") == M.STATUS_REFUNDED and world.market.settled_jobs() == []
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before + 1 * TAO


def test_fix3_q2_appeal_not_upheld_by_two_of_five_refunds():
    world = make_world()
    _seed_refused(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(2)))
    assert world.market.settle("seed-1") is None and world.market.settled_jobs() == []


def test_fix3_q2_appeal_upheld_by_the_tier_s_panel_pays_with_no_credit():
    world = make_world()
    _seed_refused(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(3)))
    settled = world.market.settle("seed-1")
    assert settled is not None and settled.gross_units == 1 * TAO and settled.credit_bp == 0
    record = S.parse(world.market.journal()[-1]).record()
    assert record["appeal_upheld"] is True and record["customer_part_bp"] == 0 and record["share_how"] == DEF.HOW_DISPUTE


def test_fix3_q2_appeal_panel_shape_is_checked():
    world = make_world()
    _seed_refused(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    for bad in (_appeal(5, size=4), _appeal(5, tier="A"), _appeal(5, local=True)):
        with pytest.raises(M.MarketError, match="Q2"):
            world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", bad))
    payer = make_world()
    _delivered(payer)
    payer.market.accept(payer.acceptance("ann", "job-1", 0))
    with pytest.raises(M.MarketError, match="seeded task in review"):
        payer.market.verdict("job-1", 9000, M.METHOD_JUDGES, H, **_ap(payer, "job-1", _appeal(5)))


def test_fix3_q3_review_with_no_verdict_refunds_the_customer_with_no_credit():
    world = make_world()
    _delivered(world)
    before = world.ledger.balance(E.party(world.addr("ann")), "TAO")
    world.market.accept(world.acceptance("ann", "job-1", 0))
    incidents = len(world.market.incidents())
    entered = world.clock.now
    world.clock.now = M.add_hours(entered, DEF.REVIEW_DUE_HOURS - 1)
    assert world.market.close_overdue_verdicts() == []
    world.clock.now = M.add_hours(entered, DEF.REVIEW_DUE_HOURS)
    with pytest.raises(M.MarketError, match="overdue"):
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # refused even before the sweep
    assert world.market.close_overdue_verdicts() == ["job-1"]
    assert world.market.status("job-1") == M.STATUS_REFUNDED and world.market.settled_jobs() == []
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == before + 2 * TAO
    assert len(world.market.incidents()) == incidents
    assert [row["job_id"] for row in world.market.verdict_missing_jobs()] == ["job-1"]


def test_fix3_q3_disputed_seeded_task_with_no_verdict_returns_to_the_treasury():
    world = make_world()
    _seed_delivered(world)
    world.market.dispute(world.dispute_record("cy", "seed-1"))
    before = world.ledger.balance(E.TREASURY_SEED, "TAO")
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    world.market.expire()
    assert world.market.status("seed-1") == M.STATUS_REFUNDED
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before + 1 * TAO


def test_fix3_m1_verdict_due_time_is_enforced_by_the_verdict_itself():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    key = world.market._jobs["job-1"].key_utc
    world.clock.now = M.add_hours(key, DEF.VERDICT_DUE_HOURS)  # exactly due: refused (no sweep ran)
    with pytest.raises(M.MarketError, match="overdue"):
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    world2 = make_world()
    _delivered(world2)
    world2.market.accept(world2.acceptance("ann", "job-1"))
    due = M.add_hours(world2.market._jobs["job-1"].key_utc, DEF.VERDICT_DUE_HOURS)
    world2.clock.now = M.add_hours(due, -1)
    world2.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # one hour before the due time
    assert world2.market.status("job-1") == M.STATUS_ACCEPTED


def test_fix3_m2_sweep_failure_is_atomic_and_does_not_block_expiry_refunds():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.fund("dee", 10)
    world.market.post_job(world.job("dee", "job-2", 1))  # open, no bids: refunded at its deadline
    world.clock.now = M.add_hours(world.clock.now, 400)
    world.oracle.drop("TAO")  # settle of job-1 fails: no price
    world.market.expire()
    assert world.market.status("job-2") == M.STATUS_REFUNDED  # the deadline refund ran anyway
    job = world.market._jobs["job-1"]
    assert job.status == M.STATUS_DELIVERED and job.quality_bp is None and job.verdict_missing is False
    assert [row[0] for row in world.market.overdue_errors()] == ["job-1"]
    world.oracle.set("TAO", 400 * 10**6)
    assert world.market.close_overdue_verdicts() == ["job-1"]  # tried again next tick
    assert world.market.status("job-1") == M.STATUS_SETTLED and world.market.settled_jobs()[0].credit_bp == 0


def test_fix3_m3_requester_is_in_the_settled_job_and_checked_for_links():
    from dataclasses import replace
    world = make_world()
    _seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    settled = world.market.settle("seed-1")
    assert settled.requester == world.addr("requester")
    assert M.SettledJob.from_dict(settled.to_dict()) == settled
    assert _counted(world, settled).supply_usd_micro > 0
    linked = replace(settled, requester=world.members.get(world.addr("cy")).coldkey)  # supplier's own coldkey
    counted = _counted(world, linked)
    assert counted.supply_usd_micro == 0 and any(r.startswith(D.RULE_RELATED) for r in counted.reasons)
    raw = dict(_delivered_settled(world).to_dict(), requester=world.addr("requester"))
    with pytest.raises(M.MarketError, match="seeded"):
        M.SettledJob.from_dict(raw)


def _delivered_settled(world):
    _delivered(world, job_id="job-p")
    world.market.accept(world.acceptance("ann", "job-p"))
    world.market.verdict("job-p", 9000, M.METHOD_JUDGES, H)
    return world.market.settle("job-p")


def test_fix3_opus_l1_requester_who_became_a_member_cannot_accept():
    world = make_world()
    _seed_delivered(world)
    members = world.market._members

    class Joined:
        def __contains__(self, address):
            return address == world.addr("requester") or address in members

        def __getattr__(self, name):
            return getattr(members, name)

        def __iter__(self):
            return iter(members)

    world.market._members = Joined()
    with pytest.raises(M.MarketError, match="member cannot be"):
        world.market.accept(world.acceptance("requester", "seed-1"))


def test_fix3_opus_l2_sonnet_l5_signed_time_within_skew_and_used_as_the_key_time():
    world = make_world()
    _delivered(world)
    early = world.clock.now
    world.clock.now = M.add_hours(early, 1)
    with pytest.raises(M.MarketError, match="too far"):
        world.market.accept(world.acceptance("ann", "job-1", accept_utc=M.add_hours(world.clock.now, 1)))
    with pytest.raises(M.MarketError, match="too far"):
        world.market.dispute(_dispute_at(world, early))  # one hour old: outside the skew
    now = datetime.strptime(world.clock.now, "%Y-%m-%dT%H:%M:%SZ")
    signed_at = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")  # signed 5 min before processing
    world.market.accept(world.acceptance("ann", "job-1", accept_utc=signed_at))
    assert world.market._jobs["job-1"].key_utc == signed_at  # lag does not move the due time


def _dispute_at(world, utc):
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": world.market._netuid, "job_id": "job-1",
              "by": world.addr("bob"), "reason_sha256": H, "dispute_utc": utc}
    return S.seal(record, S.DOMAIN_DISPUTE, world.keys["bob"]).to_dict()


def test_fix3_opus_l3_seeded_split_never_pays_above_the_exact_total():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", 1))
    for name in ("cy", "dee", "bob"):
        world.market.bid(world.bid(name, "seed-1"))
    world.award_to("desk", "seed-1", world.name_of(world.market.seed_award_choice("seed-1")))
    job = world.market._jobs["seed-1"]
    world.market.deliver(world.delivery(world.name_of(job.supplier), "seed-1"))
    for address, _ in job.draw:
        if address != job.supplier:
            world.market.seed_codeliver(world.delivery(world.name_of(address), "seed-1"))
            world.market.seed_coverdict("seed-1", address, 9333, H)
    world.market.verdict("seed-1", 9333, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))
    world.market.settle("seed-1")
    paid = sum(s.gross_units for s in world.market.settled_jobs())
    from fractions import Fraction
    assert paid == int(Fraction(1 * TAO * 9333, M.BP))  # the floor of the exact total


def test_fix3_sonnet_l1_dispute_settlement_states_the_customer_part():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 8000))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    world.market.settle("job-1")
    record = S.parse(world.market.journal()[-1]).record()
    assert record["customer_part_bp"] == 8000 and record["credit_award_bp"] == 8000 and record["share_how"] == DEF.HOW_DISPUTE


def test_fix3_sonnet_l4_seeded_below_gate_keeps_the_signed_share():
    world = make_world()
    _seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1"))
    world.market.verdict("seed-1", 4000, M.METHOD_JUDGES, H)
    assert world.market.settle("seed-1") is None
    assert world.market._jobs["seed-1"].accept_bp == M.BP  # what the requester signed, unchanged


def test_fix3_sonnet_l6_judge_fee_once_and_only_for_a_live_job():
    from roa.judges.budget import Caps as C, SpendLedger as L
    world = make_world()
    ledger = L(caps=C(), clock=lambda: datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc))
    market = M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                           oracle=world.oracle, desk=world.desk, clock=world.clock, judge_ledger=ledger,
                           seeded_avg_judge_cost_microusd=1000, category_decision=_decision(world, DEF.CATEGORIES),
                           category_signer=world.addr("registry"), judge_fee_payment_of=_PAYMENTS.__getitem__)
    world.fund("ann", 10)
    market.post_job(world.job("ann", "job-1", 1))
    assert market.fund_judge_fee("job-1", 700, 600, P700) is True
    with pytest.raises(M.MarketError, match="already funded"):
        market.fund_judge_fee("job-1", 700, 600, P700)
    market.post_job(world.job("ann", "job-2", 1))
    world.clock.now = M.add_hours(world.clock.now, 400)
    market.expire()
    with pytest.raises(M.MarketError, match="closed job"):
        market.fund_judge_fee("job-2", 700, 600, P2)


# ------------------------------------------------------------------ DEFS fix4 (six V3 audits)

def _seed_split(world, accept=False):
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", 1))
    for name in ("cy", "dee", "bob"):
        world.market.bid(world.bid(name, "seed-1"))
    world.award_to("desk", "seed-1", world.name_of(world.market.seed_award_choice("seed-1")))
    job = world.market._jobs["seed-1"]
    world.market.deliver(world.delivery(world.name_of(job.supplier), "seed-1"))
    return job, [world.name_of(a) for a, _ in job.draw if a != job.supplier]


def test_fix4_gpt_h1_appeal_needs_five_distinct_authorised_judges_bound_to_this_job():
    world = make_world()
    _seed_refused(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    same = _appeal(5, judges=["judge-0"] * 5)
    stranger = _appeal(5, judges=["judge-0", "judge-1", "judge-2", "judge-3", "mallory"])
    other_job = _appeal(5, job_id="seed-2")
    other_appeal = _appeal(5, appeal="b" * 64)
    for bad, why in ((same, "distinct"), (stranger, "authorised"), (other_job, "another job"), (other_appeal, "another job")):
        with pytest.raises(M.MarketError, match=why):
            world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", bad))
    with pytest.raises(M.MarketError, match="appeal_sha256"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, appeal_answers=_appeal(5))
    answers = _appeal(3)
    signed = world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", answers))
    verdict = S.open_signed(signed, S.DOMAIN_VERDICT, signer=world.market.desk_address)
    assert verdict["appeal_upheld"] is True and verdict["appeal_sha256"] == world.market.appeal_record_sha256("seed-1")
    assert verdict["appeal_judges"] == [f"judge-{i}" for i in range(5)]
    assert verdict["appeal_proof_sha256"] == DEF.appeal_proof_sha256(answers)
    world.market.settle("seed-1")
    record = S.parse(world.market.journal()[-1]).record()
    assert record["appeal_proof_sha256"] == verdict["appeal_proof_sha256"] and record["appeal_upheld"] is True


def test_fix4_gpt_h1_no_authorised_judges_means_no_appeal_can_be_upheld():
    world = make_world()
    world.market._appeal_judges = frozenset()
    _seed_refused(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    with pytest.raises(M.MarketError, match="no authorised"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(5)))


def test_fix4_gpt_h2_co_result_after_the_requesters_key_is_refused():
    world = make_world()
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))  # before the key: taken
    world.market.accept(world.acceptance("requester", "seed-1"))
    with pytest.raises(M.MarketError, match="frozen"):
        world.market.seed_codeliver(world.delivery(others[1], "seed-1"))
    world2 = make_world()
    job2, others2 = _seed_split(world2)
    world2.clock.now = M.add_hours(job2.delivered_utc, 72)  # silence turned (no tick has run)
    with pytest.raises(M.MarketError, match="frozen"):
        world2.market.seed_codeliver(world2.delivery(others2[0], "seed-1"))
    assert job2.share_how == DEF.HOW_SILENCE and job2.key_utc == M.add_hours(job2.delivered_utc, 72)


def _late_world(order):
    world = make_world()
    _delivered(world)
    delivered = world.market._jobs["job-1"].delivered_utc
    world.clock.now = M.add_hours(delivered, 97)
    if order == "tick_first":
        world.market.auto_accept()
    with pytest.raises(M.MarketError, match="overdue"):
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    world.market.close_overdue_verdicts()
    return world


def test_fix4_gpt_m1_silence_outcome_does_not_depend_on_tick_order():
    a, b = _late_world("verdict_first"), _late_world("tick_first")
    for world in (a, b):
        settled = world.market.settled_jobs()[0]
        assert settled.credit_bp == 0 and world.market._jobs["job-1"].key_utc == M.add_hours(world.market._jobs["job-1"].delivered_utc, 72)
    assert a.market.settled_jobs()[0].gross_units == b.market.settled_jobs()[0].gross_units


def test_fix4_gpt_m1_late_full_acceptance_cannot_move_the_key_time():
    world = make_world()
    _delivered(world)
    delivered = world.market._jobs["job-1"].delivered_utc
    world.clock.now = M.add_hours(delivered, 73)
    world.market.accept(world.acceptance("ann", "job-1"))  # full acceptance after the window
    job = world.market._jobs["job-1"]
    assert job.share_how == DEF.HOW_SILENCE and job.key_utc == M.add_hours(delivered, 72)


def test_fix4_gpt_m2_ordinary_mark_keeps_the_appeal_window_open():
    world = make_world()
    _seed_refused(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # review panel's mark, no appeal yet
    assert world.market.status("seed-1") == M.STATUS_REVIEW
    with pytest.raises(M.MarketError, match="already has its panel mark"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    world.clock.now = M.add_hours(world.clock.now, 20)  # inside the 24 h window
    with pytest.raises(M.MarketError, match="keeps the review panel's mark"):
        world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(3)))
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(3)))
    settled = world.market.settle("seed-1")
    assert settled.gross_units == 1 * TAO and settled.credit_bp == 0


def test_fix4_gpt_m2_appeal_timeout_pays_only_the_requesters_own_part():
    world = make_world()
    _seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 4000, criterion=3))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.clock.now = M.add_hours(world.market._jobs["seed-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    assert world.market.close_overdue_verdicts() == ["seed-1"]
    settled = world.market.settled_jobs()[0]
    assert settled.gross_units == 4 * TAO // 10 and settled.credit_bp == M.BP
    record = S.parse(world.market.journal()[-1]).record()
    assert record["appeal_upheld"] is False and record["credit_award_bp"] == 4000  # one name per meaning (review L4)


def _market_at(world, path):
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         appeal_judges=APPEAL_JUDGES, desk_counter_path=path)


def test_fix4_gpt_m3_review_deadline_survives_a_restart(tmp_path):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _market_at(world, path)
    _delivered(world)
    before = world.ledger.balance(E.party(world.addr("ann")), "TAO")
    world.market.accept(world.acceptance("ann", "job-1", 0))
    saved = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]
    assert saved["job-1"]["payer"] == "escrow" and saved["job-1"]["kind"] == "review"
    world.market = _market_at(world, path)  # restart: the job is no longer in memory
    assert world.market.tick()["recovered"] == []  # not due yet
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == ["job-1"]
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == before + 2 * TAO
    report = world.market.daily_report()
    assert [row["job_id"] for row in report["recovered"]] == ["job-1"] and report["review_due"] == []
    assert M.REVIEW_DUE_KEY not in json.load(open(path, encoding="utf-8"))
    assert world.market.tick()["recovered"] == []  # closed once


def test_fix4_gpt_m4_one_failing_refund_never_blocks_the_review_sweep(monkeypatch):
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 0))  # review
    world.fund("dee", 10)
    world.market.post_job(world.job("dee", "job-2", 1))  # open: its deadline refund will fail
    real = world.ledger.refund

    def refund(job_id, **kw):
        if job_id == "job-2":
            raise E.EscrowError("ledger busy")
        return real(job_id, **kw)

    monkeypatch.setattr(world.ledger, "refund", refund)
    world.clock.now = M.add_hours(world.clock.now, 400)
    with pytest.raises(M.MarketError, match="job-2"):
        world.market.expire()  # still reports the error ...
    assert world.market.status("job-1") == M.STATUS_REFUNDED  # ... after the review sweep ran
    world.market.tick()
    world.market.tick()
    rows = world.market.overdue_error_rows()
    assert [row["job_id"] for row in rows] == ["job-2"] and rows[0]["tries"] == 3  # one row per job
    monkeypatch.setattr(world.ledger, "refund", real)
    assert world.market.tick()["expired"] == ["job-2"] and world.market.overdue_errors() == []


def test_fix4_opus_l3_overdue_errors_are_bounded(monkeypatch):
    world = make_world()
    monkeypatch.setattr(M, "OVERDUE_ERRORS_MAX", 3)
    for i in range(10):
        for _ in range(2):
            world.market._sweep_error(f"job-{i}", world.clock.now, M.MarketError("x"))
    assert len(world.market.overdue_errors()) == 3 and world.market.daily_report()["overdue_errors_dropped"] == 14


def test_fix4_gpt_m5_requester_checked_by_hotkey_and_coldkey_everywhere():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    cold = world.members.get(world.addr("ann")).coldkey
    with pytest.raises(M.MarketError, match="hotkey or coldkey"):
        world.market.post_job(world.seed_job("seed-c", 1, requester=cold))  # a member's coldkey
    _seed_delivered(world)
    members = world.market._members

    class Joined:  # the requester joins after the post
        def __contains__(self, address):
            return address == world.addr("requester") or address in members

        def __iter__(self):
            return iter(members)

        def __getattr__(self, name):
            return getattr(members, name)

    world.market._members = Joined()
    before = world.ledger.balance(E.TREASURY_SEED, "TAO")
    world.clock.now = M.add_hours(world.market._jobs["seed-1"].delivered_utc, 72)
    assert world.market.auto_accept() == ["seed-1"]  # silence cannot turn an ineligible requester's key
    assert world.market.status("seed-1") == M.STATUS_REFUNDED and world.market.settled_jobs() == []
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before + 1 * TAO
    assert world.market.daily_report()["requester_refunds"] == ["seed-1"]
    world.market.post_job  # bids on another seeded task are refused while the requester is a member
    world.market._members = members
    world.market.post_job(world.seed_job("seed-2", 1))
    world.market._members = Joined()
    with pytest.raises(M.MarketError, match="member cannot be"):
        world.market.bid(world.bid("cy", "seed-2"))


def test_fix4_gemini_m2_requester_dispute_needs_a_criterion():
    world = make_world()
    _seed_delivered(world)
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": world.market._netuid, "job_id": "seed-1",
              "by": world.addr("requester"), "reason_sha256": H, "dispute_utc": world.clock.now}
    with pytest.raises(M.MarketError, match="criterion"):
        world.market.dispute(S.seal(record, S.DOMAIN_DISPUTE, world.keys["requester"]).to_dict())
    world.market.dispute(S.seal(dict(record, criterion=4), S.DOMAIN_DISPUTE, world.keys["requester"]).to_dict())
    assert world.market.status("seed-1") == M.STATUS_REVIEW and world.market._jobs["seed-1"].criterion == 4


def test_fix4_gpt_l3_award_and_delivery_times_within_the_skew():
    world = make_world()
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2))
    world.market.bid(world.bid("bob", "job-1"))
    with pytest.raises(M.MarketError, match="award_utc is too far"):
        world.award_to("ann", "job-1", "bob", award_utc="2026-01-01T00:00:00Z")
    world.award_to("ann", "job-1", "bob")
    with pytest.raises(M.MarketError, match="delivered_utc is too far"):
        world.market.deliver(world.delivery("bob", "job-1", delivered_utc=M.add_hours(world.clock.now, 1)))


def test_fix4_gpt_l2_fee_lane_needs_a_recorded_payment():
    from roa.judges.budget import Caps as C, SpendLedger as L
    world = make_world()
    ledger = L(caps=C(), clock=lambda: datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc))
    kw = dict(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
              oracle=world.oracle, desk=world.desk, clock=world.clock, judge_ledger=ledger,
              seeded_avg_judge_cost_microusd=1000, category_decision=_decision(world, DEF.CATEGORIES),
              category_signer=world.addr("registry"))
    world.fund("ann", 10)
    shut = M.Marketplace(**kw)
    shut.post_job(world.job("ann", "job-9", 1))
    with pytest.raises(M.MarketError, match="recorded payment"):
        shut.fund_judge_fee("job-9", 700, 600, P700)
    # defs r18b (review V18 M-A): 'shut' keeps no Desk file and holds the open job-9, so it is not replaced on its ledger.
    # The second marketplace of this test gets its own world (same settings; every assertion below is unchanged)
    world = make_world()
    world.fund("ann", 10)
    kw = dict(kw, netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
              oracle=world.oracle, desk=world.desk, clock=world.clock,
              category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"))
    market = M.Marketplace(**kw, judge_fee_payment_of=_PAYMENTS.__getitem__)
    market.post_job(world.job("ann", "job-1", 1))
    market.post_job(world.job("ann", "job-2", 1))
    with pytest.raises(M.MarketError, match="payment's hash"):
        market.fund_judge_fee("job-1", 700, 600)
    with pytest.raises(M.MarketError, match="not this job's judge fee"):
        market.fund_judge_fee("job-1", 900, 600, P700)  # typed fee differs from the recorded one
    with pytest.raises(M.MarketError, match="not this job's judge fee"):
        market.fund_judge_fee("job-2", 700, 600, P700)  # another job's payment
    with pytest.raises(M.MarketError, match="cannot be read"):
        market.fund_judge_fee("job-1", 700, 600, "9" * 64)


def test_fix4_daily_report_lists_verdict_missing_and_errors_and_hashes_stably():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 0))
    report = world.market.daily_report()
    assert report["schema"] == M.MARKET_REPORT_SCHEMA and [r["job_id"] for r in report["review_due"]] == ["job-1"]
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    world.market.tick()
    report = world.market.daily_report()
    assert [r["job_id"] for r in report["verdict_missing"]] == ["job-1"] and report["review_due"] == []
    assert world.market.daily_report_sha256() == world.market.daily_report_sha256()


def test_fix4_gpt_i2_largest_remainder_with_fractional_parts():
    from fractions import Fraction
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job("seed-1", 1))
    ask = 999_999_997
    for name in ("cy", "dee", "bob"):
        world.market.bid(world.bid(name, "seed-1", ask))
    world.award_to("desk", "seed-1", world.name_of(world.market.seed_award_choice("seed-1")))
    job = world.market._jobs["seed-1"]
    world.market.deliver(world.delivery(world.name_of(job.supplier), "seed-1"))
    marks = iter((9001, 9003))
    for address, _ in job.draw:
        if address != job.supplier:
            world.market.seed_codeliver(world.delivery(world.name_of(address), "seed-1"))
            world.market.seed_coverdict("seed-1", address, next(marks), H)
    world.market.verdict("seed-1", 9333, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))
    world.market.settle("seed-1")
    shares = M.scaled_seed_shares(world.params.seed_draw_shares_bp, 3)
    exact = [Fraction(ask * q * s, M.BP * M.BP) for q, s in zip((9333, 9003, 9001), shares)]
    assert any(value.denominator != 1 for value in exact)  # really fractional
    paid = sorted(s.gross_units for s in world.market.settled_jobs())
    assert sum(paid) == int(sum(exact, Fraction(0)))
    assert all(int(v) <= p <= int(v) + 1 for v, p in zip(sorted(exact), paid))



# ------------------------------------------------------------------ DEFS fix5 (six V4 audits)

def _b58(raw):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = alphabet[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def _alias(address, prefix):
    """Another SS58 encoding (simple prefix < 64) of the same 32-byte public key (SS58 spec:
    blake2b-512 of b'SS58PRE' + body, first 2 bytes as checksum)."""
    import hashlib
    from roa.common.keys import public_key_of
    body = bytes([prefix]) + public_key_of(address)
    alias = _b58(body + hashlib.blake2b(b"SS58PRE" + body, digest_size=64).digest()[:2])
    assert alias != address
    return alias


def test_fix5_h2_keys_compare_raw_public_keys_any_prefix():
    from roa.common import keys as K
    world = make_world()
    ann = world.addr("ann")
    for prefix in (0, 2):
        alias = _alias(ann, prefix)
        assert K.account_id(alias) == K.account_id(ann) and K.same_account(alias, ann)
    assert K.account_id("not-an-address") is None and K.account_id(None) is None
    assert not K.same_account("not-an-address", ann) and not K.same_account(None, None)
    with pytest.raises(M.MarketError, match="decodable"):
        world.market._member_key("not-an-address")


def test_fix5_h2_alternate_encodings_of_member_and_desk_keys_are_refused_as_requester():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    hot = world.addr("ann")
    cold = world.members.get(hot).coldkey
    for i, (address, why) in enumerate(((_alias(hot, 0), "hotkey or coldkey"), (_alias(cold, 2), "hotkey or coldkey"),
                                        (_alias(world.market.desk_address, 0), "not the Desk key"))):
        with pytest.raises(M.MarketError, match=why):
            world.market.post_job(world.seed_job(f"seed-a{i}", 1, requester=address))
    assert world.market._member_key(_alias(cold, 0)) and world.market._member_key(_alias(hot, 2))
    assert not world.market._member_key(world.addr("requester"))


def test_fix5_h2_members_related_and_selfdeal_identities_use_raw_keys():
    world = make_world()
    hot = world.addr("ann")
    cold = world.members.get(hot).coldkey
    assert world.members.related(_alias(hot, 0), hot) == "same-hotkey"
    assert world.members.related(hot, _alias(cold, 2)) == "same-coldkey"
    assert world.members.related(_alias(cold, 0), hot) == "same-coldkey"
    assert world.members.member_of_key(_alias(cold, 0)).hotkey == hot
    assert world.members.related(world.addr("requester"), hot) is None
    assert hot in D._identities(world.members, _alias(hot, 0)) and cold in D._identities(world.members, _alias(hot, 0))


def test_fix5_h1_appeal_sha256_is_derived_from_the_signed_refusal():
    world = make_world()
    _seed_refused(world)
    derived = world.market.appeal_record_sha256("seed-1")
    job = world.market._jobs["seed-1"]
    assert derived == DEF.appeal_record_sha256({"job_id": "seed-1", "delivery_sha256": job.delivery_sha256, "accept_bp": 0,
                                                "criterion": 1, "answer_utc": job.refusal["answer_utc"], "answer": "acceptance",
                                                "netuid": world.market._netuid, "requester": world.addr("requester"),
                                                "reason_sha256": None, "signed_sha256": job.refusal["signed_sha256"]})
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    rows = _appeal(5)
    _ap(world, "seed-1", rows)
    with pytest.raises(M.MarketError, match="not the hash of the requester's signed refusal"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, appeal_sha256="c" * 64, appeal_answers=rows)
    supplier_dispute = make_world()
    _seed_delivered(supplier_dispute)
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": supplier_dispute.market._netuid, "job_id": "seed-1",
              "by": supplier_dispute.addr("cy"), "reason_sha256": H, "dispute_utc": supplier_dispute.clock.now}
    supplier_dispute.market.dispute(S.seal(record, S.DOMAIN_DISPUTE, supplier_dispute.keys["cy"]).to_dict())
    supplier_dispute.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary mark first
    with pytest.raises(M.MarketError, match="no signed refusal"):
        supplier_dispute.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(supplier_dispute, "seed-1", _appeal(5)))


def test_fix5_h1_each_appeal_proof_is_checked_against_the_judges_signed_answer():
    world = make_world()
    _seed_refused(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    unpublished = _appeal(5, judges=[f"judge-{i}" for i in (2, 3, 4, 5, 6)])
    with pytest.raises(M.MarketError, match="no signed answer"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", unpublished, publish=False))
    rows = _ap(world, "seed-1", _appeal(5))
    answer_key = (rows["appeal_answers"][0]["judge"], "seed-1", rows["appeal_sha256"])
    APPEAL_ANSWERS[answer_key] = dict(APPEAL_ANSWERS[answer_key], upheld=False)  # the judge said no
    with pytest.raises(M.MarketError, match="not the hash of its signed answer"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **rows)
    world.market._appeal_answer_of = None
    with pytest.raises(M.MarketError, match="no reader"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(5)))
    assert world.market.status("seed-1") == M.STATUS_REVIEW


def test_fix5_l_stray_appeal_sha256_without_answers_is_refused():
    world = make_world()
    _seed_refused(world)
    with pytest.raises(M.MarketError, match="belongs to an appeal verdict"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, appeal_sha256=world.market.appeal_record_sha256("seed-1"))
    assert world.market._jobs["seed-1"].review_mark_bp is None


def _coverdict_late(order):
    world = make_world()
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)  # timely lead mark
    world.clock.now = M.add_hours(job.delivered_utc, 97)
    if order == "tick_first":
        world.market.auto_accept()
    with pytest.raises(M.MarketError, match="overdue"):
        world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    return job


def test_fix5_m1_seed_coverdict_materialises_silence_first():
    a, b = _coverdict_late("coverdict_first"), _coverdict_late("tick_first")
    for job in (a, b):
        assert job.share_how == DEF.HOW_SILENCE and job.key_utc == M.add_hours(job.delivered_utc, 72)


def _restart_market(world, path):
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of, desk_counter_path=path)


def test_fix5_m2_restart_pays_the_requesters_accepted_part_of_a_marked_review(tmp_path):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _seed_delivered(world)
    cy = E.party(world.addr("cy"))
    before = world.ledger.balance(cy, "TAO")
    world.market.accept(world.acceptance("requester", "seed-1", 4000, criterion=3))
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)  # timely panel mark, appeal window open
    saved = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["seed-1"]
    assert saved["outcome"] == {"kind": "settle", "supplier": world.addr("cy"), "gross_units": 4 * TAO // 10, "tax_bp": 0}
    assert saved["decided"] is False
    world.market = _restart_market(world, path)  # restart: the job is no longer in memory
    assert world.market.tick()["recovered"] == []  # the appeal window is still open
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert world.ledger.balance(cy, "TAO") == before + 4 * TAO // 10  # paid, never refunded
    assert world.market.daily_report()["recovered"][0]["outcome"] == "settle"


def test_fix5_m2_decided_verdict_keeps_its_deadline_until_settle_commits(tmp_path):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _seed_delivered(world)
    cy = E.party(world.addr("cy"))
    before = world.ledger.balance(cy, "TAO")
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling): the ordinary review mark first
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(3)))  # upheld
    saved = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["seed-1"]
    assert saved["decided"] is True and saved["outcome"]["kind"] == "settle"
    world.market = _restart_market(world, path)  # crash before settle(): the outcome still applies
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert world.ledger.balance(cy, "TAO") == before + 1 * TAO
    other = make_world()
    other.market = _restart_market(other, str(tmp_path / "b.json"))
    _seed_delivered(other)
    other.market.accept(other.acceptance("requester", "seed-1", 0, criterion=1))
    other.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # fix7 (an owner ruling)
    other.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(other, "seed-1", _appeal(3)))
    other.market.settle("seed-1")
    assert M.REVIEW_DUE_KEY not in json.load(open(str(tmp_path / "b.json"), encoding="utf-8"))  # cleared after commit


def test_fix5_m3_provider_os_errors_never_stop_the_q3_refunds(monkeypatch):
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 0))  # review
    world.fund("dee", 10)
    world.market.post_job(world.job("dee", "job-2", 1))
    real = world.ledger.refund

    def refund(job_id, **kw):
        if job_id == "job-2":
            raise OSError("ledger disk")
        return real(job_id, **kw)

    def broken(job_id):
        raise OSError("seed provider down")

    monkeypatch.setattr(world.ledger, "refund", refund)
    monkeypatch.setattr(world.market, "open_draw", broken)
    monkeypatch.setattr(M.Marketplace, "_bid_close_due", staticmethod(lambda job, now: job.record["job_id"] == "job-2"))
    world.clock.now = M.add_hours(world.clock.now, 400)
    out = world.market.tick()
    assert out["overdue"] == ["job-1"] and world.market.status("job-1") == M.STATUS_REFUNDED  # Q3 refund ran
    assert [row["job_id"] for row in world.market.overdue_error_rows()] == ["job-2"]
    monkeypatch.setattr(world.market, "auto_accept", lambda: (_ for _ in ()).throw(OSError("boom")))
    world.market.tick()
    assert "_tick:silence" in [row["job_id"] for row in world.market.overdue_error_rows()]


def test_fix5_l2_resolved_errors_leave_the_list(monkeypatch, tmp_path):
    world = make_world()
    _delivered(world)
    real = world.market._accept_by_silence
    calls = []

    def flaky(job):
        calls.append(job)
        if len(calls) == 1:
            raise OSError("once")
        return real(job)

    monkeypatch.setattr(world.market, "_accept_by_silence", flaky)
    world.clock.now = M.add_hours(world.market._jobs["job-1"].delivered_utc, 72)
    assert world.market.auto_accept() == [] and [r[0] for r in world.market.overdue_errors()] == ["job-1"]
    assert world.market.auto_accept() == ["job-1"] and world.market.overdue_errors() == []
    world.market._desk_counter_path = str(tmp_path / "d.json")
    world.market._sweep_error("_desk_file", world.clock.now, M.MarketError("disk"))
    world.market._save_desk_counts()
    assert world.market.overdue_errors() == []


def test_fix5_l3_junk_incident_only_after_the_ledger_commit(monkeypatch):
    world = make_world()
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(others[0]), 1000, H)  # below the gate
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))
    real = world.ledger.settle_split
    tries = []

    def flaky(*a, **kw):
        tries.append(1)
        if len(tries) <= 2:
            raise E.EscrowError("price unavailable")
        return real(*a, **kw)

    monkeypatch.setattr(world.ledger, "settle_split", flaky)
    before = len(world.market.incidents())
    for _ in range(2):
        with pytest.raises(M.MarketError):
            world.market.settle("seed-1")
    assert len(world.market.incidents()) == before
    world.market.settle("seed-1")
    assert len(world.market.incidents()) == before + 1


def test_fix5_l1_daily_report_hash_is_over_the_published_snapshot():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 0))
    published = world.market.daily_report_published()
    world.clock.now = M.add_hours(world.clock.now, 1)  # a later read has another utc
    assert world.market.daily_report_sha256(published["report"]) == published["sha256"]
    assert world.market.daily_report_sha256() != published["sha256"]
    published["report"]["review_due"].clear()  # the snapshot is detached from the market
    assert world.market.daily_report()["review_due"]



# ------------------------------------------------------------------ DEFS fix6 (an owner ruling + restart records)

def _held_for_a_person(market):
    """FIX-F (release merge 27 Nov; an owner ruling QA, pattern an owner ruling): the jobs a person must decide.
    A Rail E part acceptance that no verdict of the judges decided by its decision deadline is HELD: nothing is paid or
    refunded until a SIGNED person-decision record ends it. FIX-E lists such a job in part_disputes_held() (a job in
    memory) and, every tick, as an error row naming PART_DISPUTE_HELD (live and after a restart that has only the
    kept review entry). The other public lists of held work are read too."""
    ids = {row["job_id"] for row in market.part_disputes_held()}
    ids.update(job_id for job_id, _utc, error in market.overdue_errors() if M.PART_DISPUTE_HELD in error)
    ids.update(row["job_id"] for row in market.held_for_person())
    ids.update(market.held_locks())
    return ids


def test_fix6_b3_payer_part_accept_no_verdict_pays_the_accepted_part_no_credit():
    """FIX-F (an owner ruling QA; supersedes an owner ruling on Rail E). Name kept (no test removed). A
    payer's part acceptance is a dispute: at the judges' decision deadline with no verdict NOTHING moves (no part
    payment, no refund, no incident), the lock stays, the job is held for a person, and a late verdict cannot end it."""
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    incidents = len(world.market.incidents())
    world.clock.now = M.add_hours(world.market._jobs["job-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    balances = _balances(world)
    assert world.market.close_overdue_verdicts() == []
    world.market.tick()
    assert _balances(world) == balances and world.ledger.job_locked("job-1") is not None
    assert world.market.settled_jobs() == [] and world.market.status("job-1") == M.STATUS_REVIEW
    assert "job-1" in _held_for_a_person(world.market) and len(world.market.incidents()) == incidents
    assert not [r for r in world.market.journal() if S.parse(r).record().get("schema") == M.SETTLEMENT_SCHEMA]
    # FIX-L (an owner ruling, FIX-G; an owner ruling): held, it ends ONLY by a signed person decision. A late judges'
    # verdict is kept as signed EVIDENCE (roa.part-dispute-late-verdict/1): no money, no key, the hold stays.
    late = len(world.market._jobs["job-1"].part_late_verdicts)
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    assert len(world.market._jobs["job-1"].part_late_verdicts) == late + 1
    assert "job-1" in _held_for_a_person(world.market) and world.market.settled_jobs() == []
    assert _balances(world) == balances and world.market.status("job-1") == M.STATUS_REVIEW


def test_fix6_b3_seeded_part_accept_no_mark_pays_the_requesters_part_rest_to_treasury():
    """FIX-F (an owner ruling - live sends a seeded part acceptance to the judges the same way - and an owner ruling
    QA). Name kept. At the decision deadline with no mark nothing moves; the seeded lock is held for a person."""
    world = make_world()
    _seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 4000, criterion=3))
    world.clock.now = M.add_hours(world.market._jobs["seed-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    balances = _balances(world)
    assert world.market.close_overdue_verdicts() == []
    world.market.tick()
    assert _balances(world) == balances and world.ledger.job_locked("seed-1") is not None
    assert world.market.settled_jobs() == [] and world.market.incidents() == []
    assert "seed-1" in _held_for_a_person(world.market)


def test_fix6_b3_refusal_with_no_verdict_still_refunds_everything():
    world = make_world()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 0))
    ann = world.ledger.balance(E.party(world.addr("ann")), "TAO")
    world.clock.now = M.add_hours(world.market._jobs["job-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    assert world.market.close_overdue_verdicts() == ["job-1"]
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == ann + 2 * TAO
    assert world.market.settled_jobs() == [] and world.market.status("job-1") == M.STATUS_REFUNDED


def _live_and_restart(tmp_path, steps):
    """Run the same steps in a live world (settled in memory) and a restarted one (from the Desk file)."""
    import json
    live = make_world()
    live.market = _restart_market(live, str(tmp_path / "live.json"))
    steps(live)
    rest = make_world()
    path = str(tmp_path / "rest.json")
    rest.market = _restart_market(rest, path)
    steps(rest)
    entry = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]
    rest.market = _restart_market(rest, path)  # restart: the job is no longer in memory
    return live, rest, entry


def _settle_records(world):
    out = [S.parse(r).record() for r in world.market.journal()]
    return [r for r in out if r.get("schema") == M.SETTLEMENT_SCHEMA]


def _same_shape(live, rest):
    a, b = _settle_records(live), _settle_records(rest)
    assert len(b) == len(a) >= 1
    for x, y in zip(a, b):
        assert set(x) == set(y)
        for name in ("verdict_missing", "credit_award_bp", "customer_part_bp", "gross_units", "share_how", "quality_bp",
                     "appeal_upheld", "tax_units", "refund_units", "method", "criterion"):
            assert x.get(name) == y.get(name), name
    sa = [s.to_dict() for s in live.market.settled_jobs()]
    sb = [s.to_dict() for s in rest.market.settled_jobs()]
    assert [set(s) for s in sa] == [set(s) for s in sb]
    assert [(s["gross_units"], s["quality_bp"], s.get("credit_bp")) for s in sa] == \
        [(s["gross_units"], s["quality_bp"], s.get("credit_bp")) for s in sb]


def test_fix6_restart_b3_writes_the_same_signed_settlement_as_live(tmp_path):
    """FIX-F (an owner ruling - restart == live for Rail E - and an owner ruling QA). Name kept. The undecided B3 plan is
    still written (kept as evidence, FIX-C) but never applied: live and restart alike move nothing at the deadline,
    write no settlement, and hold the job for a person."""
    def steps(world):
        _delivered(world)
        world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    live, rest, entry = _live_and_restart(tmp_path, steps)
    assert entry["job-1"]["outcome"]["kind"] == "settle" and entry["job-1"]["decided"] is False
    assert len(entry["job-1"]["plan"]["records"]) == 1
    assert rest.market.tick()["recovered"] == []  # not due yet
    for world in (live, rest):
        world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    balances = (_balances(live), _balances(rest))
    assert live.market.close_overdue_verdicts() == []
    assert rest.market.tick()["recovered"] == []
    assert (_balances(live), _balances(rest)) == balances
    assert live.ledger.job_locked("job-1") is not None and rest.ledger.job_locked("job-1") is not None
    assert _settle_records(live) == [] and _settle_records(rest) == []
    assert live.market.settled_jobs() == [] and rest.market.settled_jobs() == []
    assert "job-1" in rest.market._review_due  # the entry is kept, never dropped
    assert "job-1" in _held_for_a_person(live.market) and "job-1" in _held_for_a_person(rest.market)
    assert rest.market.tick()["recovered"] == []  # still nothing on the next tick


def test_fix6_restart_decided_verdict_keeps_the_credit(tmp_path):
    def steps(world):
        _delivered(world)
        world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # decided review verdict
    live, rest, entry = _live_and_restart(tmp_path, steps)
    assert entry["job-1"]["decided"] is True
    live.market.settle("job-1")
    assert rest.market.tick()["recovered"] == ["job-1"]  # crash before settle(): applied at once
    _same_shape(live, rest)
    assert rest.market.settled_jobs()[0].credit_bp == live.market.settled_jobs()[0].credit_bp == 4000


def test_fix6_restart_refusal_stands_writes_the_junk_incident(tmp_path):
    def steps(world):
        _seed_delivered(world)
        world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
        world.market.verdict("seed-1", 3000, M.METHOD_JUDGES, H)  # below the gate; appeal window open
    live, rest, entry = _live_and_restart(tmp_path, steps)
    assert entry["seed-1"]["plan"]["incidents"][0][0] == M.INCIDENT_JUNK
    for world in (live, rest):
        world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    live.market.close_overdue_verdicts()
    assert rest.market.tick()["recovered"] == ["seed-1"]
    li, ri = live.market.incidents(), rest.market.incidents()
    assert [(i.kind, i.member == live.addr("cy")) for i in li] == [(M.INCIDENT_JUNK, True)]
    assert [(i.kind, i.member == rest.addr("cy")) for i in ri] == [(M.INCIDENT_JUNK, True)]
    assert rest.market.settled_jobs() == []


def test_fix6_restart_never_moves_a_lock_twice(tmp_path):
    import shutil
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    shutil.copy(path, path + ".old")
    world.market.settle("job-1")  # the ledger committed ...
    shutil.copy(path + ".old", path)  # ... but the deadline clear was lost (crash)
    balances = {a: world.ledger.holdings(a) for a in world.ledger.accounts()}
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-1"]
    assert world.market.daily_report()["recovered"][0]["outcome"] == "already-closed"
    assert {a: world.ledger.holdings(a) for a in world.ledger.accounts()} == balances
    # DEFS fix7 (M3): the plan survives: the same signed settlement (credit kept) is written again from the
    # durable ledger close entry; the lock is never moved twice
    assert [(s.gross_units, s.credit_bp) for s in world.market.settled_jobs()] == [(2 * TAO, 4000)]
    assert world.market.overdue_errors() == []
    assert world.market.tick()["recovered"] == []

# ------------------------------------------------------------------ DEFS fix7 (six V6 audits + an owner ruling)

def _tiny(world, seeded=False):
    """A job awarded at 1 base unit: any part share (bp < 5000) rounds to nothing."""
    if seeded:
        world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
        world.market.post_job(world.seed_job("seed-1", 1))
        world.market.bid(world.bid("cy", "seed-1", 1))
        world.award_to("desk", "seed-1", "cy")
        world.market.deliver(world.delivery("cy", "seed-1"))
        return "seed-1"
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2))
    world.market.bid(world.bid("bob", "job-1", 1))
    world.award_to("ann", "job-1", "bob")
    world.market.deliver(world.delivery("bob", "job-1"))
    return "job-1"


def test_fix7_m1_b3_share_rounding_to_nothing_refunds_the_whole_lock():
    """FIX-F (an owner ruling QA). Name kept. A part share that would round to nothing is still a part
    acceptance, so a dispute: with no verdict by the deadline nothing moves (not even the refund) and the job is held
    for a person; no incident."""
    for seeded in (False, True):
        world = make_world()
        job_id = _tiny(world, seeded)
        who = "requester" if seeded else "ann"
        world.market.accept(world.acceptance(who, job_id, 4000, criterion=2))
        incidents = len(world.market.incidents())
        world.clock.now = M.add_hours(world.market._jobs[job_id].review_utc, DEF.REVIEW_DUE_HOURS)
        balances = _balances(world)
        assert world.market.tick()["overdue"] == []
        assert world.market.status(job_id) == M.STATUS_REVIEW and world.market.settled_jobs() == []
        assert _balances(world) == balances and world.ledger.job_locked(job_id) is not None
        assert len(world.market.incidents()) == incidents  # no incident
        assert job_id in _held_for_a_person(world.market)


def test_fix7_m1_restart_b3_share_rounding_to_nothing_refunds_the_whole_lock(tmp_path):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _tiny(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    entry = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["job-1"]
    assert entry["outcome"] == {"kind": "refund"} and entry["plan"] == {"records": [], "incidents": []}
    # FIX-F (an owner ruling QA): the restart matches live: the undecided part acceptance is kept and
    # held for a person; the written refund plan is evidence only, never applied without a decision
    balances = _balances(world)
    world.market = _restart_market(world, path)
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == []
    assert _balances(world) == balances and world.ledger.job_locked("job-1") is not None
    assert "job-1" in world.market._review_due and world.market.incidents() == []
    assert "job-1" in _held_for_a_person(world.market)


def test_fix7_m2_no_co_mark_after_a_decided_seeded_verdict(tmp_path):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # the ordinary review mark
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(3)))  # decided
    plan = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["seed-1"]["plan"]
    with pytest.raises(M.MarketError, match="decided"):
        world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    world.market.settle("seed-1")
    assert [s.job_id for s in world.market.settled_jobs()] == [r["settled"]["job_id"] for r in plan["records"]]
    assert [s.supplier for s in world.market.settled_jobs()] == [job.supplier]  # live == recovered plan


def test_fix7_m3_restart_publication_failure_is_retried_never_dropped(tmp_path, monkeypatch):
    # FIX-F (an owner ruling): an undecided part acceptance never closes (held, an owner ruling QA), so the plan this
    # test retries is now the DECIDED review verdict's plan (the money path a restart does apply). The retry rule
    # under test (ledger moved, write failed: kept, retried, never dropped, never moved twice) is unchanged
    def steps(world):
        _delivered(world)
        world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # decided review verdict
    live, rest, _entry = _live_and_restart(tmp_path, steps)
    for world in (live, rest):
        world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    live.market.settle("job-1")
    original, calls = rest.market._finish_settlement, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise M.MarketError("the signer is not reachable")
        return original(*args, **kwargs)
    monkeypatch.setattr(rest.market, "_finish_settlement", flaky)
    assert rest.market.tick()["recovered"] == []  # the ledger moved, the write failed: the plan is kept
    assert [row[0] for row in rest.market.overdue_errors()] == ["job-1"]
    balances = {a: rest.ledger.holdings(a) for a in rest.ledger.accounts()}
    assert rest.market.tick()["recovered"] == ["job-1"]  # retried: written, never dropped
    assert {a: rest.ledger.holdings(a) for a in rest.ledger.accounts()} == balances  # never moved twice
    assert rest.market.overdue_errors() == [] and rest.market.daily_report()["recovered"][0]["outcome"] == "already-closed"
    _same_shape(live, rest)


def test_fix7_m3_live_publication_failure_is_finished_by_the_retry(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # decided review verdict
    original, calls = world.market._finish_settlement, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise M.MarketError("the signer is not reachable")
        return original(*args, **kwargs)
    monkeypatch.setattr(world.market, "_finish_settlement", flaky)
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("job-1")
    assert world.ledger.job_locked("job-1") is None and "job-1" in world.market._review_due  # plan kept
    balances = {a: world.ledger.holdings(a) for a in world.ledger.accounts()}
    settled = world.market.settle("job-1")
    assert settled is not None and settled.credit_bp == 4000 and world.market.status("job-1") == M.STATUS_SETTLED
    assert {a: world.ledger.holdings(a) for a in world.ledger.accounts()} == balances
    assert "job-1" not in world.market._review_due and len(world.market.settled_jobs()) == 1


def test_fix7_l1_appeal_hash_covers_the_whole_signed_refusal():
    world = make_world()
    _seed_refused(world)
    refusal = world.market._jobs["seed-1"].refusal
    assert set(refusal) == DEF.APPEAL_RECORD_FIELDS and refusal["requester"] == world.addr("requester")
    assert refusal["netuid"] == world.market._netuid and refusal["reason_sha256"] is None
    assert len(refusal["signed_sha256"]) == 64
    for name, other in (("netuid", refusal["netuid"] + 1), ("requester", world.addr("ann")), ("signed_sha256", "d" * 64)):
        assert DEF.appeal_record_sha256(dict(refusal, **{name: other})) != world.market.appeal_record_sha256("seed-1")
    disputed = make_world()
    _seed_delivered(disputed)
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": disputed.market._netuid, "job_id": "seed-1", "by": disputed.addr("requester"),
              "reason_sha256": "e" * 64, "dispute_utc": disputed.clock.now, "criterion": 2}
    disputed.market.dispute(S.seal(record, S.DOMAIN_DISPUTE, disputed.keys["requester"]).to_dict())
    assert disputed.market._jobs["seed-1"].refusal["reason_sha256"] == "e" * 64


def test_fix7_l2_recovered_no_verdict_jobs_are_listed_and_plans_stay_internal(tmp_path):
    def steps(world):
        _delivered(world)
        world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
        _delivered(world, job_id="job-2")
        world.market.accept(world.acceptance("ann", "job-2", 0))
    _live, rest, _entry = _live_and_restart(tmp_path, steps)
    rows = rest.market.daily_report()["review_due"]
    assert [r["job_id"] for r in rows] == ["job-1", "job-2"]
    assert all(set(r) == {"job_id", "due_utc", "kind", "payer", "decided", "outcome"} for r in rows)
    rest.clock.now = M.add_hours(rest.clock.now, DEF.REVIEW_DUE_HOURS)
    # FIX-F (an owner ruling QA): the full refusal (job-2) is still refunded at its deadline; the
    # part acceptance (job-1) is a dispute: not closed, kept, held for a person, and still not shown with its plan
    assert rest.market.tick()["recovered"] == ["job-2"]
    missing = rest.market.daily_report()["verdict_missing"]
    assert [(r["job_id"], r["status"]) for r in missing] == [("job-2", "recovered-refund")]
    assert "job-1" in rest.market._review_due and rest.ledger.job_locked("job-1") is not None
    assert "job-1" in _held_for_a_person(rest.market)
    rows = rest.market.daily_report()["review_due"]
    assert all(set(r) == {"job_id", "due_utc", "kind", "payer", "decided", "outcome"} for r in rows)  # plans internal


def test_fix7_appeal_only_after_the_ordinary_review_mark():
    world = make_world()
    _seed_refused(world)
    with pytest.raises(M.MarketError, match="ordinary mark"):
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(5)))
    job = world.market._jobs["seed-1"]
    assert world.market.status("seed-1") == M.STATUS_REVIEW and job.review_mark_bp is None
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # the ordinary mark: the appeal is now possible
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(5)))
    assert world.market.status("seed-1") == M.STATUS_ACCEPTED



# ---------------------------------------------------------------- DEFS fix8


def _flaky_finish(monkeypatch, market, fail_on=(1,)):
    original, calls = market._finish_settlement, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) in fail_on:
            raise M.MarketError("the signer is not reachable")
        return original(*args, **kwargs)
    monkeypatch.setattr(market, "_finish_settlement", flaky)
    return calls


def test_fix8_m1_live_retry_after_midnight_signs_the_ledger_close_time(tmp_path, monkeypatch):
    world = make_world()
    world.market = _restart_market(world, str(tmp_path / "desk.json"))
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    _flaky_finish(monkeypatch, world.market)
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("job-1")
    close_time = world.market._ledger_close("job-1").time
    world.clock.now = M.add_hours(world.clock.now, 30)  # the retry comes the next UTC day
    settled = world.market.settle("job-1")
    assert settled.settled_utc == close_time and settled.settled_day == close_time[:10]
    assert [r["settled_utc"] for r in _settle_records(world)] == [close_time]


def test_fix8_m1_restart_replay_re_signs_the_identical_settlement(tmp_path):
    import shutil
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    shutil.copy(path, path + ".old")
    first = world.market.settle("job-1")
    shutil.copy(path + ".old", path)  # crash: the clear and the outbox write were lost (fix9)
    world.clock.now = M.add_hours(world.clock.now, 30)  # the restart comes the next UTC day
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-1"]
    again = world.market.settled_jobs()
    assert [(s.settled_utc, s.settlement_sha256) for s in again] == [(first.settled_utc, first.settlement_sha256)]


def test_fix8_m1_split_retry_across_midnight_lands_on_one_scoring_day(tmp_path, monkeypatch):
    world = make_world()
    world.market = _restart_market(world, str(tmp_path / "desk.json"))
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))
    _flaky_finish(monkeypatch, world.market, fail_on=(2,))  # the lead is written, the second row fails
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("seed-1")
    close = world.market._ledger_close("seed-1")
    world.clock.now = M.add_hours(world.clock.now, 30)
    world.market.settle("seed-1")
    rows = world.market.settled_jobs()
    assert len(rows) == 2 and {s.settled_day for s in rows} == {close.time[:10]}
    assert {r["settled_utc"] for r in _settle_records(world)} == {close.time}


# DEFS fix9 (M1): the two fix8 L1 tests that stood here expected a restart to emit NOTHING once the
# "published" marker was saved, although no sink had taken the output (the loss the V8 audits found).
# Replaced by test_fix9_m1_junk_batch_is_marked_published_only_after_its_delivery_is_confirmed and
# test_fix9_m1_restart_emits_the_undelivered_signed_settlement_again_byte_for_byte (below).


def test_fix8_l2_missing_close_or_row_mismatch_raises_and_is_kept(tmp_path, monkeypatch):
    import shutil
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    shutil.copy(path, path + ".old")
    world.market.settle("job-1")
    shutil.copy(path + ".old", path)
    world.market = _restart_market(world, path)
    monkeypatch.setattr(world.market, "_ledger_close", lambda job_id: None)
    assert world.market.tick()["recovered"] == []
    assert [row[0] for row in world.market.overdue_errors()] == ["job-1"] and "job-1" in world.market._review_due
    monkeypatch.undo()
    real = world.market._close_results
    monkeypatch.setattr(world.market, "_close_results", lambda close: ([], real(close)[1]))  # rows lost
    assert world.market.tick()["recovered"] == []
    assert "record" in world.market.overdue_errors()[0][2] and world.market.settled_jobs() == []
    monkeypatch.undo()
    assert world.market.tick()["recovered"] == ["job-1"] and len(world.market.settled_jobs()) == 1


def test_fix8_l3_plain_accepted_job_keeps_its_post_commit_plan(tmp_path, monkeypatch):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world, job_id="job-p")
    world.market.accept(world.acceptance("ann", "job-p"))
    world.market.verdict("job-p", 9000, M.METHOD_JUDGES, H)
    assert "job-p" not in world.market._review_due  # a plain (non-review) accepted job
    _flaky_finish(monkeypatch, world.market)
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("job-p")
    entry = json.load(open(path, encoding="utf-8"))[M.REVIEW_DUE_KEY]["job-p"]
    assert entry["kind"] == "settle" and entry["decided"] is True and len(entry["plan"]["records"]) == 1
    balances = {a: world.ledger.holdings(a) for a in world.ledger.accounts()}
    monkeypatch.undo()
    world.market = _restart_market(world, path)  # restart: written from the ledger close
    assert world.market.tick()["recovered"] == ["job-p"]
    assert {a: world.ledger.holdings(a) for a in world.ledger.accounts()} == balances
    assert len(world.market.settled_jobs()) == 1 and "job-p" not in world.market._review_due


def test_fix8_l3_plain_accepted_job_live_retry_finishes(tmp_path, monkeypatch):
    world = make_world()
    world.market = _restart_market(world, str(tmp_path / "desk.json"))
    _delivered(world, job_id="job-p")
    world.market.accept(world.acceptance("ann", "job-p"))
    world.market.verdict("job-p", 9000, M.METHOD_JUDGES, H)
    _flaky_finish(monkeypatch, world.market)
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("job-p")
    settled = world.market.settle("job-p")  # retried: finished from the kept plan, no "already closed"
    assert settled is not None and world.market.status("job-p") == M.STATUS_SETTLED
    assert "job-p" not in world.market._review_due and len(world.market.settled_jobs()) == 1



# ---------------------------------------------------------------- DEFS fix9 (six V8 audits: M1, L1, L2, L3)


def _desk(path):
    import json
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _write_desk(path, data):
    import json
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def _edit_plan(path, job_id, change, rehash=True):
    """Change a saved plan in the Desk file, as a damaged or hand-edited file would be (rehash: the
    unkeyed hash beside it is recomputed too)."""
    data = _desk(path)
    entry = data[M.REVIEW_DUE_KEY][job_id]
    change(entry["plan"])
    if rehash:
        entry["plan_sha256"] = M.plan_sha256(entry["plan"])
        if "decision_sha256" in entry:  # DEFS fix11 (L2): a consistent edit rehashes the whole decision too
            entry["decision_sha256"] = _dsha(job_id, entry)
    _write_desk(path, data)


def _balances(world):
    return {a: world.ledger.holdings(a) for a in world.ledger.accounts()}


def _crash_before_marker(monkeypatch, market):
    """FIX-A (release merge 27 Nov): in the merged tree a close also writes the judges' finished-job marker (v15 S1b,
    _mark_terminal), and that Desk save prunes the closed job's review entry (DEFS r13 closed_here). The defs tests
    that simulate 'a crash before the clear' therefore also stop the marker's save: the crash point is the same one
    (after the ledger and the durable outbox, before anything closes the entry). No production rule is changed."""
    monkeypatch.setattr(market, "_mark_terminal", lambda *args, **kwargs: None)


def _junk_timeout(world):
    """A refused seeded task marked below the gate: at the review due time it is refunded with JUNK."""
    _seed_delivered(world)
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    world.market.verdict("seed-1", 3000, M.METHOD_JUDGES, H)
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)


def _plain_accepted(world, job_id="job-p"):
    """A plain (non-review) accepted payer job, ready to settle."""
    _delivered(world, job_id=job_id)
    world.market.accept(world.acceptance("ann", job_id))
    world.market.verdict(job_id, 9000, M.METHOD_JUDGES, H)
    assert job_id not in world.market._review_due


def _split_review_decided(world):
    """A seeded split whose review is decided (appeal upheld): two payouts persisted, not settled yet."""
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # the ordinary review mark (an owner ruling)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(3)))  # upheld
    return job


def test_fix9_m1_junk_batch_is_marked_published_only_after_its_delivery_is_confirmed(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _junk_timeout(world)
    monkeypatch.setattr(world.market, "_clear_deadline", lambda job_id: None)  # crash before the clear
    _crash_before_marker(monkeypatch, world.market)  # FIX-A: ... and before the finished-job marker's save
    world.market.close_overdue_verdicts()
    close = world.market._ledger_close("seed-1")
    key = close.hash + ":#incidents"  # DEFS fix10 (M1): a key no job id can take
    first = world.market.incidents()
    assert [(i.kind, i.utc) for i in first] == [(M.INCIDENT_JUNK, close.time)]
    saved = _desk(path)
    assert "published" not in saved[M.REVIEW_DUE_KEY]["seed-1"]  # written but NOT delivered: no marker
    assert [item["key"] for item in saved[M.OUTBOX_KEY]] == [key]  # the batch itself is on disk
    world.market = _restart_market(world, path)  # restart before any sink took the batch
    assert world.market.incidents() == first  # emitted again from the durable outbox (v8 lost it for good)
    assert [item["key"] for item in world.market.outbox()] == [key]
    assert world.market.confirm_delivered([key]) == [key]  # the sink confirms: only now the marker
    saved = _desk(path)
    assert saved[M.REVIEW_DUE_KEY]["seed-1"]["published"] == [key] and M.OUTBOX_KEY not in saved
    world.market = _restart_market(world, path)
    assert world.market.incidents() == [] and world.market.outbox() == []  # delivered: never emitted again
    assert world.market.tick()["recovered"] == ["seed-1"]  # the plan replay respects the marker
    assert world.market.incidents() == [] and world.market.overdue_errors() == []


def test_fix9_m1_restart_emits_the_undelivered_signed_settlement_again_byte_for_byte(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    monkeypatch.setattr(world.market, "_clear_deadline", lambda job_id: None)  # crash before the clear
    _crash_before_marker(monkeypatch, world.market)  # FIX-A: ... and before the finished-job marker's save
    first = world.market.settle("job-1")
    envelope = world.market.journal()[-1]
    key = world.market._ledger_close("job-1").hash + ":job-1"
    saved = _desk(path)
    assert "published" not in saved[M.REVIEW_DUE_KEY]["job-1"] and saved[M.REVIEW_DUE_KEY]["job-1"]["phase"] == "committed"
    assert [(item["key"], item["signed"]) for item in saved[M.OUTBOX_KEY]] == [(key, envelope)]
    world.market = _restart_market(world, path)  # restart before any sink took the record
    assert world.market.journal() == [envelope]  # the stored envelope, byte for byte (v8 emitted nothing)
    assert world.market.settled_jobs() == [first]

    def signed_again(*args, **kwargs):
        pytest.fail("a record waiting in the outbox was signed again")
    monkeypatch.setattr(world.market, "_finish_settlement", signed_again)
    assert world.market.tick()["recovered"] == ["job-1"]  # the plan replay writes nothing twice
    assert world.market.journal() == [envelope] and world.market.settled_jobs() == [first]
    assert world.market.daily_report()["outbox_pending"] == 1
    assert world.market.confirm_delivered([key]) == [key] and world.market.confirm_delivered([key]) == []
    world.market = _restart_market(world, path)
    assert world.market.journal() == [] and world.market.settled_jobs() == [] and world.market.outbox() == []


def test_fix9_m1_a_failed_outbox_write_emits_nothing_and_the_retry_writes_once(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    real, calls = world.market._save_desk_counts, []

    def flaky():
        calls.append(1)
        # FIX-P (an owner ruling, judges S1b decision 10): 1 = the staged plan (before the commit), 2 = the
        # finished-job marker (saved BEFORE the closing record; it carries the committed plan), 3 = the outbox write
        if len(calls) == 3:
            raise M.MarketError("the Desk counter file cannot be written: disk full")
        return real()
    monkeypatch.setattr(world.market, "_save_desk_counts", flaky)
    kept = len(world.market.journal())
    with pytest.raises(M.MarketError, match="disk full"):
        world.market.settle("job-p")
    assert len(calls) == 3  # FIX-P: the failing write is the outbox write, not the marker's
    assert world.ledger.job_locked("job-p") is None  # the ledger committed ...
    assert len(world.market.journal()) == kept and world.market.settled_jobs() == []  # ... nothing was emitted
    assert world.market.outbox() == [] and M.OUTBOX_KEY not in _desk(path)
    # FIX-P (M-2): the plan was saved before the commit (staged) and again, committed and naming its close, with the
    # marker that came before the (failed) outbox write: the retry and a restart both finish it from that plan
    saved = _desk(path)
    assert saved[M.REVIEW_DUE_KEY]["job-p"]["phase"] == "committed"
    assert saved[M.REVIEW_DUE_KEY]["job-p"]["close"] == world.market._ledger_close("job-p").hash
    # FIX-V (FIX-T R-1, v15 S1b): the closing record is signed BEFORE the marker and the marker
    # keeps its copy until the journal holds it: ONE settlement copy of job-p, which the journal does not hold
    marker = saved[M.TERMINAL_KEY]["job-p"]
    assert marker["status"] == M.STATUS_SETTLED and len(marker["records"]) == 1
    assert marker["records"][0]["payload_sha256"] not in {item.get("payload_sha256") for item in world.market.journal()}
    assert S.parse(dict(marker["records"][0])).record()["job_id"] == "job-p"
    balances = _balances(world)
    settled = world.market.settle("job-p")  # retried from the kept plan
    assert settled is not None and _balances(world) == balances
    assert len(_settle_records(world)) == 1 and world.market.settled_jobs() == [settled]
    assert [item["key"] for item in world.market.outbox()] == [world.market._ledger_close("job-p").hash + ":job-p"]


def test_fix9_m1_confirm_is_idempotent_and_a_failed_confirm_changes_nothing(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _junk_timeout(world)
    monkeypatch.setattr(world.market, "_clear_deadline", lambda job_id: None)  # crash before the clear
    _crash_before_marker(monkeypatch, world.market)  # FIX-A: ... and before the finished-job marker's save
    world.market.close_overdue_verdicts()
    key = world.market._ledger_close("seed-1").hash + ":#incidents"  # DEFS fix10 (M1)
    monkeypatch.undo()
    world.market = _restart_market(world, path)  # the entry and the undelivered batch are both kept
    real = world.market._save_desk_counts

    def broken():
        raise M.MarketError("the Desk counter file cannot be written: disk full")
    monkeypatch.setattr(world.market, "_save_desk_counts", broken)
    with pytest.raises(M.MarketError, match="disk full"):
        world.market.confirm_delivered([key])
    assert [item["key"] for item in world.market.outbox()] == [key]  # still waiting
    assert "published" not in world.market._review_due["seed-1"]
    assert "published" not in _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    monkeypatch.setattr(world.market, "_save_desk_counts", real)
    assert world.market.confirm_delivered(["0" * 64 + ":#incidents"]) == []  # never queued: ignored
    assert world.market.confirm_delivered([key, key]) == [key]
    assert world.market.confirm_delivered([key]) == []  # confirmed before: ignored
    saved = _desk(path)
    assert saved[M.REVIEW_DUE_KEY]["seed-1"]["published"] == [key] and M.OUTBOX_KEY not in saved
    with pytest.raises(M.MarketError, match="list of outbox keys"):
        world.market.confirm_delivered(key)


def test_fix9_m1_only_confirmed_rows_are_marked_and_a_restart_never_signs_them_again(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))
    _flaky_finish(monkeypatch, world.market, fail_on=(2,))  # the lead is written, the second row fails
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("seed-1")
    close = world.market._ledger_close("seed-1")
    (lead,) = world.market.outbox()
    assert lead["key"] == close.hash + ":seed-1" and "published" not in _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    assert world.market.confirm_delivered([lead["key"]]) == [lead["key"]]  # the sink holds the lead's record
    saved = _desk(path)
    assert saved[M.REVIEW_DUE_KEY]["seed-1"]["published"] == [lead["key"]] and M.OUTBOX_KEY not in saved
    monkeypatch.undo()
    world.clock.now = M.add_hours(world.clock.now, 30)  # the restart comes the next UTC day
    world.market = _restart_market(world, path)
    assert world.market.journal() == [] and world.market.settled_jobs() == []  # delivered: not emitted again
    assert world.market.tick()["recovered"] == ["seed-1"]
    (record,) = _settle_records(world)  # only the row that was never written is signed now
    assert record["job_id"].startswith("seed-1/draw-") and record["settled_utc"] == close.time
    rows = world.market.settled_jobs()
    assert [s.job_id for s in rows] == ["seed-1", record["job_id"]] and {s.settled_day for s in rows} == {close.time[:10]}
    # the delivered row is rebuilt for scoring without the signer: the same digest the sink already holds
    assert rows[0].settlement_sha256 == lead["settled"]["settlement_sha256"]
    assert [item["key"] for item in world.market.outbox()] == [close.hash + ":" + record["job_id"]]


def test_fix9_m1_tick_drains_the_outbox_to_the_sink_and_a_repeat_delivery_is_the_same_item(tmp_path):
    import shutil
    path = str(tmp_path / "desk.json")
    sink, down = {}, [True]

    def deliver(item):
        if down and down.pop():
            raise OSError("the sink is down")
        sink.setdefault(item["key"], []).append(item)
        return True  # DEFS fix10 (M3): only True confirms the delivery

    def market_at(world):
        return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                             oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                             category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                             appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of, desk_counter_path=path,
                             outbox_sink=deliver)
    world = make_world()
    world.market = market_at(world)
    _plain_accepted(world)
    world.market.settle("job-p")
    key = world.market._ledger_close("job-p").hash + ":job-p"
    shutil.copy(path, path + ".undelivered")
    assert world.market.tick()["delivered"] == [] and sink == {}  # the sink failed: the item stays queued
    assert [row[0] for row in world.market.overdue_errors()] == ["_outbox"] and len(world.market.outbox()) == 1
    assert world.market.tick()["delivered"] == [key] and world.market.outbox() == []
    assert world.market.overdue_errors() == [] and M.OUTBOX_KEY not in _desk(path)
    shutil.copy(path + ".undelivered", path)  # crash after the sink took it, before the confirmation was saved
    world.market = market_at(world)
    assert world.market.tick()["delivered"] == [key]  # delivered again ...
    assert len(sink[key]) == 2 and sink[key][0] == sink[key][1]  # ... the identical item: the sink keeps one by key
    shutil.copy(path + ".undelivered", path)
    plain = _restart_market(world, path)
    assert "delivered" not in plain.tick()  # no sink configured: no drain step
    with pytest.raises(M.MarketError, match="no sink"):
        plain.drain_outbox()
    assert plain.drain_outbox(lambda item: False) == [] and len(plain.outbox()) == 1  # False = not taken
    assert plain.drain_outbox(lambda item: None) == [] and len(plain.outbox()) == 1  # fix10 (M3): None = not taken
    assert plain.drain_outbox(lambda item: True) == [key] and plain.outbox() == []


def test_fix9_m1_the_live_marketplace_refuses_to_start_without_an_outbox_sink(tmp_path):
    world = make_world()
    # defs r18l (an owner ruling): a live start takes only the repo's own file: test-615.json, unchanged, so the
    # subnet is 615 and the signer is the one the file names
    kw = dict(netuid=615, params=world.params, members=world.members, ledger=world.ledger,
              oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
              seed_at_close=lambda job_id, utc: b"\x07" * 32, funding_edges_of=lambda utc: [],
              judge_ledger=_ledger(), seeded_avg_judge_cost_microusd=1000,
              desk_counter_path=str(tmp_path / "desk.json"), live=True,
              # defs r18e (an owner ruling): live mode needs the Council signer too. It is given here, so that the ONE
              # thing missing is the outbox sink and the refusal below is the sink's own (not the signer's)
              held_lock_signer=_shipped_signer(),
              # FIX-A (release merge 27 Nov): the merged live start also needs the judges' journal and escrow ledger
              # files (v15 S1c); given, so the ONE thing missing is still the outbox sink
              journal_path=str(tmp_path / "journal.jsonl"), ledger_path=str(tmp_path / "ledger-file.json"))
    # defs r18h (an owner ruling): and every live marketplace is built from its network file
    # defs r18k (an owner ruling): the marketplace reads that file itself (network_file)
    kw.update(network="test", network_file=_shipped())
    with pytest.raises(M.MarketError, match="refuses to start without: outbox_sink"):
        M.Marketplace(**kw)
    assert "delivered" in M.Marketplace(**kw, outbox_sink=lambda item: True).tick()


def test_fix9_m1_a_changed_outbox_item_refuses_the_start(tmp_path):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world, job_id="job-p")
    world.market.accept(world.acceptance("ann", "job-p"))
    verdict = world.market.verdict("job-p", 9000, M.METHOD_JUDGES, H)
    world.market.settle("job-p")
    good = _desk(path)
    assert len(good[M.OUTBOX_KEY]) == 1

    def units(box):
        box[0]["settled"]["gross_units"] += 1  # the scoring row is no longer the one the record signs for

    def signature(box):
        box[0]["signed"]["signature"] = verdict["signature"]  # not the Desk's signature on this record

    def twice(box):
        box.append(dict(box[0]))

    def lost(box):
        box[0]["key"] = "f" * 64 + ":job-p"  # an output of a ledger close that the ledger does not have

    for change in (units, signature, twice, lost):
        data = json.loads(json.dumps(good))
        change(data[M.OUTBOX_KEY])
        _write_desk(path, data)
        with pytest.raises(M.MarketError, match="outbox"):
            _restart_market(world, path)
    _write_desk(path, good)
    assert len(_restart_market(world, path).outbox()) == 1


def test_fix9_l1_seeded_split_refusal_junk_has_the_refund_entry_time_and_is_never_written_twice(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.seed_coverdict("seed-1", world.addr(others[0]), 9000, H)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1", 0, criterion=1))
    world.market.verdict("seed-1", 4000, M.METHOD_JUDGES, H)  # the ordinary review mark (an owner ruling)
    world.market.verdict("seed-1", 4000, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(0)))  # appeal denied
    real = world.ledger.refund

    def later(job_id, **kw):  # the ledger clock moves while the refund commits
        world.clock.now = M.add_hours(world.clock.now, 30)
        return real(job_id, **kw)
    monkeypatch.setattr(world.ledger, "refund", later)
    monkeypatch.setattr(world.market, "_clear_deadline", lambda job_id: None)  # crash before the clear
    _crash_before_marker(monkeypatch, world.market)  # FIX-A: ... and before the finished-job marker's save
    settle_clock = world.clock.now
    assert world.market.settle("seed-1") is None
    close = world.market._ledger_close("seed-1")
    assert close.kind == E.KIND_REFUND and close.time == M.add_hours(settle_clock, 30)
    (incident,) = world.market.incidents()
    assert incident.kind == M.INCIDENT_JUNK and incident.member == job.supplier
    assert incident.utc == close.time != settle_clock  # Entry.time of the refund, not the settle clock
    assert [item["key"] for item in world.market.outbox()] == [close.hash + ":#incidents"]  # the shared publisher
    monkeypatch.undo()
    world.market = _restart_market(world, path)
    assert world.market.incidents() == [incident]
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert world.market.incidents() == [incident] and world.market.overdue_errors() == []  # same time, once


def test_fix9_l2_duplicate_settled_ids_are_refused_before_the_lock_moves(tmp_path):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _split_review_decided(world)
    assert len(_desk(path)[M.REVIEW_DUE_KEY]["seed-1"]["plan"]["records"]) == 2
    balances = _balances(world)

    def same_id(plan):  # two paid rows that would collapse into ONE scoring row
        plan["records"][1]["settled"]["job_id"] = plan["records"][0]["settled"]["job_id"]
        plan["records"][1]["record"]["job_id"] = plan["records"][0]["record"]["job_id"]
    _edit_plan(path, "seed-1", same_id)  # shape-valid, its (unkeyed) hash recomputed
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == []
    assert "twice" in world.market.overdue_errors()[0][2] and "seed-1" in world.market._review_due  # refused, kept
    assert _balances(world) == balances and world.ledger.job_locked("seed-1") is not None  # the lock did not move
    assert world.market.settled_jobs() == [] and world.market.outbox() == [] and world.market.journal() == []


def test_fix9_l2_a_plan_changed_after_the_commit_is_refused_by_its_ledger_close(tmp_path, monkeypatch):
    import shutil
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    _flaky_finish(monkeypatch, world.market)  # the ledger commits, the record is not written
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("job-1")
    close = world.market._ledger_close("job-1")
    assert close.note.endswith(" plan=" + _desk(path)[M.REVIEW_DUE_KEY]["job-1"]["plan_sha256"])  # bound at commit
    monkeypatch.undo()
    shutil.copy(path, path + ".good")

    def credit(plan):
        plan["records"][0]["settled"]["credit_bp"] = 9999

    for rehash, message in ((False, "does not match its hash"), (True, "does not name this settlement plan")):
        shutil.copy(path + ".good", path)
        _edit_plan(path, "job-1", credit, rehash=rehash)
        world.market = _restart_market(world, path)
        assert world.market.tick()["recovered"] == []
        assert message in world.market.overdue_errors()[0][2] and "job-1" in world.market._review_due  # kept
        assert world.market.settled_jobs() == [] and world.market.outbox() == []  # nothing written
    shutil.copy(path + ".good", path)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-1"]
    assert [(s.gross_units, s.credit_bp) for s in world.market.settled_jobs()] == [(2 * TAO, 4000)]


def test_fix9_l2_a_plan_without_its_hash_or_with_a_wrong_split_flag_is_never_used(tmp_path):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    # FIX-F (an owner ruling): an undecided part acceptance is never applied (held, an owner ruling QA); the plan whose
    # integrity is checked here is the decided review verdict's plan, which a restart applies at once
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # the plan is persisted
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    good = _desk(path)
    balances = _balances(world)
    data = json.loads(json.dumps(good))
    del data[M.REVIEW_DUE_KEY]["job-1"]["plan_sha256"]
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == [] and "has no hash" in world.market.overdue_errors()[0][2]
    _write_desk(path, good)
    _edit_plan(path, "job-1", lambda plan: plan["records"][0].update(split=True))
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == [] and "split flag" in world.market.overdue_errors()[0][2]
    assert _balances(world) == balances and world.ledger.job_locked("job-1") is not None  # nothing moved
    _write_desk(path, good)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-1"] and len(world.market.settled_jobs()) == 1


def test_fix9_l2_a_restart_split_commit_names_its_plan_and_matches_the_close_row_for_row(tmp_path):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _split_review_decided(world)
    entry = _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    assert entry["outcome"]["kind"] == "split" and len(entry["outcome"]["payouts"]) == 2
    world.market = _restart_market(world, path)  # crash before settle(): the decided outcome applies at once
    assert world.market.tick()["recovered"] == ["seed-1"] and world.market.overdue_errors() == []
    close = world.market._ledger_close("seed-1")
    assert "payouts" in close.ref and close.note.endswith(" plan=" + entry["plan_sha256"])  # bound at the commit
    rows = world.market.settled_jobs()
    assert [s.supplier for s in rows] == [p[0] for p in close.ref["payouts"]]  # one scoring row per paid row
    assert [s.gross_units for s in rows] == [p[1] for p in close.ref["payouts"]]
    assert len({s.job_id for s in rows}) == 2 and {s.settled_utc for s in rows} == {close.time}
    assert [item["key"] for item in world.market.outbox()] == [close.hash + ":" + s.job_id for s in rows]
    assert len(_settle_records(world)) == 2


def test_fix9_l3_the_plan_is_on_disk_before_the_ledger_commit_and_a_crash_right_after_it_recovers(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    real, seen = world.ledger.settle, []

    def settle(job_id, *args, **kw):
        staged = _desk(path)[M.REVIEW_DUE_KEY][job_id]  # what a crash at this very moment would leave
        seen.append((staged["phase"], staged["kind"], len(staged["plan"]["records"]),
                     kw["note"].endswith(" plan=" + staged["plan_sha256"])))
        return real(job_id, *args, **kw)
    monkeypatch.setattr(world.ledger, "settle", settle)

    class Crash(BaseException):
        pass

    def crash(*args, **kwargs):
        raise Crash()
    # FIX-P (an owner ruling): the first Desk save after the ledger commit is now the finished-job marker's
    # (_mark_terminal, BEFORE _publish). The process still dies right after the ledger commit, before ANY Desk save:
    # the crash point of this test is unchanged; only the name of the first step after it moved. (A crash AFTER the
    # marker save is tests/test_merge_fixN_marker_order.py.)
    monkeypatch.setattr(world.market, "_mark_terminal", crash)  # the process dies right after the ledger commit
    with pytest.raises(Crash):
        world.market.settle("job-p")
    assert seen == [("staged", "settle", 1, True)] and world.ledger.job_locked("job-p") is None
    balances = _balances(world)
    monkeypatch.undo()
    assert _desk(path)[M.REVIEW_DUE_KEY]["job-p"]["phase"] == "staged" and M.OUTBOX_KEY not in _desk(path)
    world.market = _restart_market(world, path)  # nothing was written after the commit
    assert world.market.journal() == []
    assert world.market.tick()["recovered"] == ["job-p"]  # written from the ledger close and the staged plan
    assert _balances(world) == balances  # never moved twice
    assert len(_settle_records(world)) == 1 and len(world.market.settled_jobs()) == 1
    assert world.market.daily_report()["recovered"][0]["outcome"] == "already-closed"


def test_fix9_l3_a_failed_plan_write_refuses_the_settle_and_moves_nothing(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    balances = _balances(world)
    real = world.market._save_desk_counts

    def broken():
        raise M.MarketError("the Desk counter file cannot be written: disk full")
    monkeypatch.setattr(world.market, "_save_desk_counts", broken)
    with pytest.raises(M.MarketError, match="disk full"):
        world.market.settle("job-p")
    assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None  # no commit without a plan
    assert "job-p" not in world.market._review_due and world.market.status("job-p") == M.STATUS_ACCEPTED
    assert world.market.outbox() == [] and world.market.settled_jobs() == []
    monkeypatch.setattr(world.market, "_save_desk_counts", real)
    assert world.market.settle("job-p") is not None and world.market.status("job-p") == M.STATUS_SETTLED


# DEFS fix10 (L1): the fix9 test that stood here expected a staged settle whose commit never happened to
# be reported "not-committed" and its entry DROPPED, with the lock left open (the gap the V9 audits found).
# Replaced by test_fix10_l1_a_staged_settle_whose_commit_never_happened_is_finished_after_a_restart and
# test_fix10_l1_an_entry_that_cannot_be_finished_is_kept_and_reported_never_dropped (below).


def test_fix9_l3_a_plan_marked_committed_with_the_lock_still_open_is_an_error_and_moves_nothing(tmp_path):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    # FIX-F (an owner ruling): the staged plan is the decided review verdict's (an undecided part acceptance is
    # kept and held, never applied: an owner ruling QA); the "two books disagree" refusal under test is unchanged
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # review: the plan is persisted
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    good = _desk(path)
    data = _desk(path)
    data[M.REVIEW_DUE_KEY]["job-1"].update(phase="committed", close="c" * 64)  # the two books disagree
    _write_desk(path, data)
    balances = _balances(world)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == []
    assert "lock is still open" in world.market.overdue_errors()[0][2] and "job-1" in world.market._review_due
    assert _balances(world) == balances and world.ledger.job_locked("job-1") is not None  # nothing moved
    _write_desk(path, good)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-1"]  # the staged (never committed) decided outcome applies


# ---------------------------------------------------------------- DEFS fix10 (V9 audits: M1, M2, M3, L1, L2)


def _seed_split_job(world, job_id):
    """_seed_split for any job id: a seeded task drawn to three suppliers, the lead has delivered."""
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    world.market.post_job(world.seed_job(job_id, 1))
    for name in ("cy", "dee", "bob"):
        world.market.bid(world.bid(name, job_id))
    world.award_to("desk", job_id, world.name_of(world.market.seed_award_choice(job_id)))
    job = world.market._jobs[job_id]
    world.market.deliver(world.delivery(world.name_of(job.supplier), job_id))
    return job, [world.name_of(a) for a, _ in job.draw if a != job.supplier]


def _split_accepted(world, job_id, co_mark):
    """A seeded split ready to settle: the lead at 9000, one co-result at co_mark, accepted in full."""
    job, others = _seed_split_job(world, job_id)
    world.market.seed_codeliver(world.delivery(others[0], job_id))
    world.market.seed_coverdict(job_id, world.addr(others[0]), co_mark, H)
    world.market.verdict(job_id, 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", job_id))
    return job, others


def _market_with_sink(world, path, sink):
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of, desk_counter_path=path,
                         outbox_sink=sink)


def _dir_flush_fails(monkeypatch, fail=lambda n: True):
    """Fault injection for the DIRECTORY flush only: the file is written, flushed and renamed for real;
    the n-th fsync of a directory (counted from here) raises when fail(n) is true."""
    import os
    import stat
    real, calls = os.fsync, []

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            calls.append(fd)
            if fail(len(calls)):
                raise OSError(5, "Input/output error")
        return real(fd)
    monkeypatch.setattr(M.os, "fsync", fsync)
    return calls


# FIX-A (release merge 27 Nov; an owner ruling, N3 kept by the owner): in the merged tree a Desk write
# that was renamed but whose folder could not be synced STOPS the marketplace (judges v15r3: memory and disk can no
# longer be told apart). The defs tests below expected DeskFlushError and went on with the same marketplace; they now
# expect the STOP, start a new marketplace from the files with a working disk, and check that what was renamed into
# the Desk file still stands and that nothing became silence or acceptance.
_REAL_FSYNC = __import__("os").fsync


def _disk_works_again(monkeypatch):
    """FIX-A: take away ONLY the fault (os.fsync is the real one again). monkeypatch.undo() would also take away the
    conftest seams this file runs with (the judges' 72 h hold, the derived drand round, the live Council-signer gate)."""
    monkeypatch.setattr(M.os, "fsync", _REAL_FSYNC)


def _assert_stopped(market):
    """FIX-A (N3): the marketplace is STOPPED by the failed folder sync: a call that moves money is refused before it
    reads anything (MarketStopped), until a new marketplace starts from the files."""
    assert market._write_stop is not None and M.DESK_SYNC_STOP in market._write_stop
    with pytest.raises(M.MarketStopped, match="folder could not be synced"):
        market.settle("job-none")


_STOP = "folder could not be synced"  # FIX-A: the text of the STOP (M.DESK_SYNC_STOP)


# ------------------------------------------------------------------ M1

def test_fix10_m1_reserved_job_ids_are_refused_at_post():
    world = make_world()
    world.fund("ann", 10)
    for job_id in ("incidents", "job-1/draw-2", "x/draw-10", "a/b/draw-0"):
        with pytest.raises(M.MarketError, match="this job id is reserved"):
            world.market.post_job(world.job("ann", job_id, 2))
    with pytest.raises(M.MarketError, match="this job id is reserved"):
        world.market.post_job(world.seed_job("seed-1/draw-3", 1))
    for job_id in ("incidents\n", "job-1/draw-2\n", "job-9\n"):  # the whole id is checked: no trailing newline
        with pytest.raises(M.MarketError, match="job_id has an unexpected form"):
            world.market.post_job(world.job("ann", job_id, 2))
    for job_id in ("incidents-1", "my/incidents", "draw-2", "job-1/draw-x", "job-1/draw-2/b"):  # ordinary ids
        assert world.market.post_job(world.job("ann", job_id, 1))
    assert M._ID.match(M.OUTBOX_INCIDENTS_TAIL) is None  # the incident key tail is no id at all


def test_fix10_m1_a_job_named_incidents_can_no_longer_collide_with_the_incident_batch(tmp_path, monkeypatch):
    """The V9 repro (review M1): parent id "incidents", a payable lead and a below-gate co-result. v9 raised
    KeyError('settled') after the payout committed. The reserved word is lifted here ONLY to prove that
    the two key forms are disjoint by themselves."""
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    monkeypatch.setattr(M, "RESERVED_JOB_IDS", frozenset(), raising=False)
    job, others = _split_accepted(world, "incidents", 3000)
    settled = world.market.settle("incidents")
    close = world.market._ledger_close("incidents")
    assert settled is not None and settled.job_id == "incidents" and settled.supplier == job.supplier
    assert [(item["key"], item["kind"]) for item in world.market.outbox()] == [
        (close.hash + ":#incidents", M.OUTBOX_INCIDENTS), (close.hash + ":incidents", M.OUTBOX_SETTLEMENT)]
    assert [r["job_id"] for r in _settle_records(world)] == ["incidents"]  # the lead's signed envelope exists
    assert [(i.kind, i.member) for i in world.market.incidents()] == [(M.INCIDENT_JUNK, world.addr(others[0]))]
    world.market = _restart_market(world, path)  # both items are read back, each as its own kind
    assert [item["kind"] for item in world.market.outbox()] == [M.OUTBOX_INCIDENTS, M.OUTBOX_SETTLEMENT]
    assert len(_settle_records(world)) == 1 and len(world.market.incidents()) == 1


def test_fix10_m1_a_confirmed_incident_batch_never_suppresses_the_lead_settlement(tmp_path, monkeypatch):
    """The second half of the V9 repro: the batch is confirmed while the plan is still kept. v9 took the
    batch's "published" key for the lead's and cleared the plan without ever signing the lead."""
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    monkeypatch.setattr(M, "RESERVED_JOB_IDS", frozenset(), raising=False)
    _split_accepted(world, "incidents", 3000)
    _flaky_finish(monkeypatch, world.market)  # the batch is queued; the lead's record is not written yet
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("incidents")
    close = world.market._ledger_close("incidents")
    batch_key, lead_key = close.hash + ":#incidents", close.hash + ":incidents"
    assert [item["key"] for item in world.market.outbox()] == [batch_key]
    assert world.market.confirm_delivered([batch_key]) == [batch_key]
    assert _desk(path)[M.REVIEW_DUE_KEY]["incidents"]["published"] == [batch_key]
    monkeypatch.undo()
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["incidents"] and world.market.overdue_errors() == []
    (record,) = _settle_records(world)  # signed and exported now (not suppressed by the batch's marker)
    assert record["job_id"] == "incidents" and record["settled_utc"] == close.time
    assert [item["key"] for item in world.market.outbox()] == [lead_key]
    assert world.market.incidents() == []  # the confirmed batch is never emitted again


def test_fix10_m1_an_old_form_incident_key_or_a_wrong_kind_is_refused(tmp_path, monkeypatch):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _junk_timeout(world)
    monkeypatch.setattr(world.market, "_clear_deadline", lambda job_id: None)
    world.market.close_overdue_verdicts()
    close = world.market._ledger_close("seed-1")
    good = _desk(path)
    assert [item["key"] for item in good[M.OUTBOX_KEY]] == [close.hash + ":#incidents"]
    data = json.loads(json.dumps(good))
    data[M.OUTBOX_KEY][0]["key"] = close.hash + ":incidents"  # the v9 key form (a key a job id could take)
    _write_desk(path, data)
    with pytest.raises(M.MarketError, match="outbox"):
        _restart_market(world, path)
    _write_desk(path, good)
    market = _restart_market(world, path)
    batch = close.hash + ":#incidents"
    assert market._output_known(batch, set(), M.OUTBOX_INCIDENTS) is True
    with pytest.raises(M.MarketError, match="is not of the kind settlement"):  # the kind is checked on lookup
        market._output_known(batch, set(), M.OUTBOX_SETTLEMENT)


# ------------------------------------------------------------------ M2

def test_fix10_m2_a_seeded_job_id_is_capped_so_that_every_result_id_fits():
    world = make_world()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    shares = len(world.params.seed_draw_shares_bp)
    cap = 120 - len(f"/draw-{shares}")
    assert M.MAX_ID_CHARS == 120 and cap == 113
    with pytest.raises(M.MarketError, match=f"a seeded job id is at most {cap} characters"):
        world.market.post_job(world.seed_job("s" * (cap + 1), 1))
    with pytest.raises(M.MarketError, match=f"a seeded job id is at most {cap} characters"):
        world.market.post_job(world.seed_job("s" * 120, 1))
    assert world.market.post_job(world.seed_job("s" * cap, 1))
    for n in range(1, shares + 1):
        assert M._ID.fullmatch("s" * cap + f"/draw-{n}")  # every result id of the longest job id is a valid id
    world.fund("ann", 10)
    assert world.market.post_job(world.job("ann", "j" * 120, 2))  # a job with no draw results keeps the full length


def test_fix10_m2_the_longest_seeded_id_splits_settles_and_survives_a_restart(tmp_path):
    """The V9 repro (review M2) at the new boundary: v9 committed both payouts for a long parent id and then
    refused the result row. Now the longest id that can be posted settles, queues and reads back."""
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    parent = "s" * 113
    _split_accepted(world, parent, 9000)
    settled = world.market.settle(parent)
    assert settled is not None and world.market.status(parent) == M.STATUS_SETTLED
    rows = world.market.settled_jobs()
    assert len(rows) == 2 and rows[0].job_id == parent
    assert rows[1].job_id.startswith(parent + "/draw-") and len(rows[1].job_id) == 120
    close = world.market._ledger_close(parent)
    assert [item["key"] for item in world.market.outbox()] == [close.hash + ":" + row.job_id for row in rows]
    world.market = _restart_market(world, path)  # the long result row is read back from the durable outbox
    assert world.market.settled_jobs() == rows and len(_settle_records(world)) == 2


def test_fix10_m2_a_bad_record_id_is_refused_before_the_plan_is_saved_and_the_ledger_moves(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _split_accepted(world, "seed-1", 9000)
    assert "seed-1" not in world.market._review_due
    balances = _balances(world)
    real = world.market._split_template
    for bad in ("seed-1/draw-" + "9" * 110, "seed-2", "seed-1/draw-2x", "seed-1/other"):
        def template(job, supplier, quality, proof, settled_id, bad=bad):
            return real(job, supplier, quality, proof, settled_id if settled_id == "seed-1" else bad)
        monkeypatch.setattr(world.market, "_split_template", template)
        with pytest.raises(M.MarketError, match="not this job's own or has an unexpected form"):
            world.market.settle("seed-1")
        assert _balances(world) == balances and world.ledger.job_locked("seed-1") is not None  # no payout committed
        assert "seed-1" not in world.market._review_due and M.REVIEW_DUE_KEY not in _desk(path)  # nothing saved
        assert world.market.outbox() == [] and world.market.settled_jobs() == []
    monkeypatch.undo()
    # FIX-A: undo() also took away this file's conftest seam, so the judges' 72 h appeal hold applies to the judges'
    # verdict of this job (the seeded split was marked by the judges): the settle comes after the window has closed
    world.clock.now = M.add_hours(world.clock.now, M.APPEAL_WINDOW_HOURS)
    assert world.market.settle("seed-1") is not None and len(world.market.settled_jobs()) == 2


def test_fix10_m2_a_saved_plan_with_an_overlength_result_id_moves_nothing_after_a_restart(tmp_path):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _split_review_decided(world)
    good = _desk(path)
    balances = _balances(world)

    def overlength(plan):
        for part in ("settled", "record"):
            plan["records"][1][part]["job_id"] = "seed-1/draw-" + "2" * 110
    _edit_plan(path, "seed-1", overlength)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == []
    assert "unexpected form" in world.market.overdue_errors()[0][2] and "seed-1" in world.market._review_due
    assert _balances(world) == balances and world.ledger.job_locked("seed-1") is not None
    _write_desk(path, good)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["seed-1"] and len(world.market.settled_jobs()) == 2


# ------------------------------------------------------------------ M3

def test_fix10_m3_only_a_return_of_true_is_a_confirmed_delivery(tmp_path):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    world.market.settle("job-p")
    key = world.market._ledger_close("job-p").hash + ":job-p"
    for answer in (None, False, 0, 1, "ok", "True", [True], object()):
        assert world.market.drain_outbox(lambda item, answer=answer: answer) == []  # not taken
        assert [item["key"] for item in world.market.outbox()] == [key]
        assert [item["key"] for item in _desk(path)[M.OUTBOX_KEY]] == [key]  # still durably queued
        assert "only a return of True" in world.market.overdue_errors()[0][2]
    assert world.market.drain_outbox(lambda item: True) == [key]
    assert world.market.outbox() == [] and M.OUTBOX_KEY not in _desk(path) and world.market.overdue_errors() == []


def test_fix10_m3_an_async_sink_is_refused_at_construction_and_at_the_drain(tmp_path):
    import functools
    path = str(tmp_path / "desk.json")
    world = make_world()
    ran = []

    async def asink(item):
        ran.append(item["key"])
        return True

    async def agen(item):
        ran.append(item["key"])
        yield True

    class Holder:
        async def __call__(self, item):
            ran.append(item["key"])
            return True

        async def method(self, item):
            ran.append(item["key"])
            return True

    refused = (asink, agen, Holder(), Holder().method, functools.partial(asink), functools.partial(functools.partial(Holder())))
    for sink in refused:
        with pytest.raises(M.MarketError, match="plain synchronous function"):
            _market_with_sink(world, path, sink)
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    world.market.settle("job-p")
    key = world.market._ledger_close("job-p").hash + ":job-p"
    for sink in refused:
        with pytest.raises(M.MarketError, match="plain synchronous function"):
            world.market.drain_outbox(sink)
    assert ran == [] and [item["key"] for item in world.market.outbox()] == [key]
    assert [item["key"] for item in _desk(path)[M.OUTBOX_KEY]] == [key]  # nothing was dequeued (v9: purged unrun)


def test_fix10_m3_a_returned_awaitable_is_a_failure_and_nothing_is_confirmed(tmp_path):
    import gc
    import warnings
    path = str(tmp_path / "desk.json")
    world = make_world()
    ran = []

    async def asink(item):
        ran.append(item["key"])
        return True

    class Later:  # any awaitable (a future, a task): the delivery has not happened yet
        def __await__(self):
            ran.append("later")
            yield
            return True

    world.market = _market_with_sink(world, path, lambda item: asink(item))  # cannot be seen at construction
    _plain_accepted(world)
    world.market.settle("job-p")
    key = world.market._ledger_close("job-p").hash + ":job-p"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert world.market.tick()["delivered"] == []  # v9: counted as delivered, the item was removed
        assert world.market.drain_outbox(lambda item: Later()) == []
        gc.collect()
    assert not [w for w in caught if "never awaited" in str(w.message)]  # the unrun coroutine was closed
    assert ran == [] and [item["key"] for item in world.market.outbox()] == [key]
    assert [item["key"] for item in _desk(path)[M.OUTBOX_KEY]] == [key]
    assert [row[0] for row in world.market.overdue_errors()] == ["_outbox"]
    assert "returned an awaitable" in world.market.overdue_errors()[0][2]
    assert world.market.daily_report()["outbox_pending"] == 1
    assert world.market.drain_outbox(lambda item: True) == [key] and world.market.overdue_errors() == []


# ------------------------------------------------------------------ L1

def test_fix10_l1_a_staged_settle_whose_commit_never_happened_is_finished_after_a_restart(tmp_path, monkeypatch):
    """Replaces the v9 test that expected "not-committed" and the entry dropped with the lock left open."""
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)

    def no_price(*args, **kwargs):
        raise E.EscrowError("no price, no settle")
    monkeypatch.setattr(world.ledger, "settle", no_price)
    with pytest.raises(M.MarketError, match="could not be settled"):
        world.market.settle("job-p")
    entry = _desk(path)[M.REVIEW_DUE_KEY]["job-p"]
    assert entry["kind"] == "settle" and entry["phase"] == "staged" and "close" not in entry
    assert entry["outcome"] == {"kind": "settle", "supplier": world.addr("bob"), "gross_units": 2 * TAO,
                                "tax_bp": world.params.job_tax_bp}
    monkeypatch.undo()
    assert world.ledger.job_locked("job-p") is not None
    world.market = _restart_market(world, path)  # the job is not in memory; its staged, decided plan is
    assert world.market.tick()["recovered"] == ["job-p"] and world.market.overdue_errors() == []
    assert world.market.daily_report()["recovered"][0]["outcome"] == "settle"
    close = world.market._ledger_close("job-p")
    assert world.ledger.job_locked("job-p") is None and close.kind == E.KIND_SETTLE  # the lock is closed
    assert close.ref["supplier"] == world.addr("bob") and close.ref["gross_units"] == 2 * TAO
    assert close.note == "settlement finished after a restart plan=" + entry["plan_sha256"]  # bound to the plan
    (record,) = _settle_records(world)  # the record the live settle would have signed
    template = entry["plan"]["records"][0]["record"]
    assert {k: record[k] for k in template if k not in M._LEDGER_RECORD_FIELDS} == \
        {k: v for k, v in template.items() if k not in M._LEDGER_RECORD_FIELDS}
    assert record["settled_utc"] == close.time and record["escrow_entry_hash"] == close.hash
    (row,) = world.market.settled_jobs()
    assert row.job_id == "job-p" and row.gross_units == 2 * TAO
    assert [item["key"] for item in world.market.outbox()] == [close.hash + ":job-p"]
    assert M.REVIEW_DUE_KEY not in _desk(path)  # removed only now that the lock is closed
    balances = _balances(world)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == [] and _balances(world) == balances  # never moved twice


def test_fix10_l1_a_staged_refund_is_finished_with_its_junk_incident_after_a_restart(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _seed_delivered(world)
    world.market.verdict("seed-1", 3000, M.METHOD_JUDGES, H)  # below the gate: the Treasury pays nothing
    world.market.accept(world.acceptance("requester", "seed-1"))
    assert world.market.status("seed-1") == M.STATUS_ACCEPTED and "seed-1" not in world.market._review_due

    def no_refund(*args, **kwargs):
        raise E.EscrowError("the ledger is not reachable")
    monkeypatch.setattr(world.ledger, "refund", no_refund)
    with pytest.raises(M.MarketError, match="could not be refunded"):
        world.market.settle("seed-1")
    entry = _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    assert entry["kind"] == "settle" and entry["phase"] == "staged" and entry["outcome"] == {"kind": "refund"}
    monkeypatch.undo()
    seed_before = world.ledger.holdings(E.TREASURY_SEED)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["seed-1"] and world.market.overdue_errors() == []
    assert world.market.daily_report()["recovered"][0]["outcome"] == "refund"
    close = world.market._ledger_close("seed-1")
    assert world.ledger.job_locked("seed-1") is None and close.kind == E.KIND_REFUND
    assert close.note == "settlement refund finished after a restart plan=" + entry["plan_sha256"]
    assert world.ledger.holdings(E.TREASURY_SEED) != seed_before  # the seed money is back with the Treasury
    (incident,) = world.market.incidents()
    assert (incident.kind, incident.member, incident.utc) == (M.INCIDENT_JUNK, world.addr("cy"), close.time)
    assert [item["key"] for item in world.market.outbox()] == [close.hash + ":#incidents"]
    assert world.market.settled_jobs() == [] and M.REVIEW_DUE_KEY not in _desk(path)


def test_fix10_l1_a_staged_split_is_finished_row_for_row_after_a_restart(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _split_accepted(world, "seed-1", 9000)

    def down(*args, **kwargs):
        raise E.EscrowError("the ledger is not reachable")
    monkeypatch.setattr(world.ledger, "settle_split", down)
    with pytest.raises(M.MarketError, match="could not be settled"):
        world.market.settle("seed-1")
    entry = _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    assert entry["kind"] == "settle" and entry["outcome"]["kind"] == "split" and len(entry["outcome"]["payouts"]) == 2
    monkeypatch.undo()
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["seed-1"] and world.market.overdue_errors() == []
    close = world.market._ledger_close("seed-1")
    assert close.ref["payouts"] == entry["outcome"]["payouts"] and close.note.endswith(" plan=" + entry["plan_sha256"])
    rows = world.market.settled_jobs()
    assert [[s.supplier, s.gross_units] for s in rows] == entry["outcome"]["payouts"]
    assert [s.job_id for s in rows][0] == "seed-1" and rows[1].job_id.startswith("seed-1/draw-")
    assert len(_settle_records(world)) == 2 and M.REVIEW_DUE_KEY not in _desk(path)


def test_fix10_l1_an_entry_that_cannot_be_finished_is_kept_and_reported_never_dropped(tmp_path, monkeypatch):
    import json
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)

    def no_price(*args, **kwargs):
        raise E.EscrowError("no price, no settle")
    monkeypatch.setattr(world.ledger, "settle", no_price)
    with pytest.raises(M.MarketError, match="could not be settled"):
        world.market.settle("job-p")
    monkeypatch.undo()
    good = _desk(path)
    balances = _balances(world)
    data = json.loads(json.dumps(good))
    del data[M.REVIEW_DUE_KEY]["job-p"]["outcome"]  # a staged settle with nothing to finish it from
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    for tries in (1, 2):
        assert world.market.tick()["recovered"] == []  # "not-committed": nothing is guessed (no default refund)
        (row,) = world.market.overdue_error_rows()
        assert row["job_id"] == "job-p" and row["tries"] == tries and "the lock is still open" in row["error"]
        assert "job-p" in world.market._review_due and "job-p" in _desk(path)[M.REVIEW_DUE_KEY]  # KEPT (v9: dropped)
        assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None
    assert [r["job_id"] for r in world.market.daily_report()["review_due"]] == ["job-p"]
    assert world.market.daily_report()["recovered"] == []
    _write_desk(path, good)
    _edit_plan(path, "job-p", lambda plan: plan["records"][0]["settled"].update(credit_bp=1), rehash=False)
    world.market = _restart_market(world, path)  # a changed plan: kept as well, nothing moved
    assert world.market.tick()["recovered"] == [] and "does not match its hash" in world.market.overdue_errors()[0][2]
    assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None
    _write_desk(path, good)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-p"] and world.ledger.job_locked("job-p") is None


# ------------------------------------------------------------------ L2

def test_fix10_l2_outbox_write_renamed_but_not_flushed_keeps_memory_in_line_with_the_file(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    # FIX-P (an owner ruling): 1 = the staged plan, 2 = the finished-job marker (before the closing record),
    # 3 = the outbox write
    calls = _dir_flush_fails(monkeypatch, fail=lambda n: n == 3)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.settle("job-p")
    assert len(calls) == 3 and world.ledger.job_locked("job-p") is None  # the ledger committed
    close = world.market._ledger_close("job-p")
    saved = _desk(path)  # the rename happened: the file HOLDS the queued envelope
    assert [item["key"] for item in saved[M.OUTBOX_KEY]] == [close.hash + ":job-p"]
    assert saved[M.REVIEW_DUE_KEY]["job-p"]["phase"] == "committed" and saved[M.REVIEW_DUE_KEY]["job-p"]["close"] == close.hash
    envelope = saved[M.OUTBOX_KEY][0]["signed"]
    _assert_stopped(world.market)  # nothing more is taken on a memory that may differ from the file
    _disk_works_again(monkeypatch)
    balances = _balances(world)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files

    def signed_again(*args, **kwargs):
        pytest.fail("an envelope that is already in the Desk file was signed again")
    monkeypatch.setattr(world.market, "_finish_settlement", signed_again)
    assert world.market._desk_flush_owed is False  # the start flushed the file it read
    assert [item["signed"] for item in world.market.outbox()] == [envelope]  # the renamed envelope stands
    assert world.market.tick()["recovered"] == ["job-p"]  # finished from the kept plan: nothing signed again
    assert _balances(world) == balances  # never moved twice
    assert [r for r in world.market.journal() if S.parse(r).domain == S.DOMAIN_SETTLE] == [envelope]
    restarted = _restart_market(world, path)
    assert [item["signed"] for item in restarted.outbox()] == [envelope]  # one envelope, byte for byte


def test_fix10_l2_a_confirmation_renamed_but_not_flushed_is_kept_and_the_drain_waits_for_the_flush(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _junk_timeout(world)
    monkeypatch.setattr(world.market, "_clear_deadline", lambda job_id: None)  # crash before the clear
    _crash_before_marker(monkeypatch, world.market)  # FIX-A: ... and before the finished-job marker's save
    world.market.close_overdue_verdicts()
    key = world.market._ledger_close("seed-1").hash + ":#incidents"
    monkeypatch.undo()
    world.market = _restart_market(world, path)  # the entry and the undelivered batch are both kept
    _dir_flush_fails(monkeypatch)  # every directory flush fails from here on
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.confirm_delivered([key])
    saved = _desk(path)  # the file holds the confirmation (renamed)
    assert M.OUTBOX_KEY not in saved and saved[M.REVIEW_DUE_KEY]["seed-1"]["published"] == [key]
    _assert_stopped(world.market)  # the stopped marketplace hands nothing to a sink and moves nothing
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._desk_flush_owed is False  # the start flushed the file it read
    assert world.market.outbox() == [] and world.market._review_due["seed-1"]["published"] == [key]  # it stands
    assert world.market.confirm_delivered([key]) == []  # confirmed: not waiting any more
    taken = []
    assert world.market.drain_outbox(lambda item: taken.append(item) or True) == [] and taken == []  # never again
    assert world.market.tick()["recovered"] == ["seed-1"]  # the plan replay respects the marker
    assert world.market.incidents() == [] and world.market.overdue_errors() == []


def test_fix10_l2_a_staged_plan_renamed_but_not_flushed_still_refuses_the_settle(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    balances = _balances(world)
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.settle("job-p")
    assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None  # the ledger did not move
    saved = _desk(path)
    assert saved[M.REVIEW_DUE_KEY]["job-p"]["phase"] == "staged"  # the staged plan is in the file (renamed)
    assert world.market.status("job-p") == M.STATUS_ACCEPTED and world.market.outbox() == []
    _assert_stopped(world.market)  # the settle is refused: no money moves on that memory
    assert _balances(world) == balances
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._desk_flush_owed is False and world.market._review_due["job-p"]["phase"] == "staged"
    assert world.market.tick()["recovered"] == ["job-p"]  # the staged plan is finished as decided, once
    assert world.ledger.job_locked("job-p") is None and len(world.market.settled_jobs()) == 1
    assert M.REVIEW_DUE_KEY not in _desk(path)


def test_fix10_l2_a_failure_before_the_rename_still_changes_nothing(tmp_path, monkeypatch):
    import os
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    _plain_accepted(world)
    before = _desk(path)
    balances = _balances(world)

    def full(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(M.os, "replace", full)
    with pytest.raises(M.MarketError, match="cannot be written") as refused:
        world.market.settle("job-p")
    assert not isinstance(refused.value, M.DeskFlushError)
    assert _desk(path) == before and "job-p" not in world.market._review_due  # file and memory unchanged
    assert world.market._desk_flush_owed is False and _balances(world) == balances
    monkeypatch.undo()
    # FIX-A: undo() also took away the conftest seam: the judges' verdict of job-p is held for its 72 h appeal window
    world.clock.now = M.add_hours(world.clock.now, M.APPEAL_WINDOW_HOURS)
    assert os.path.exists(path) and world.market.settle("job-p") is not None


def test_fix10_l2_the_older_desk_keys_follow_the_file_too(tmp_path, monkeypatch):
    path = str(tmp_path / "desk.json")
    world = make_world()
    world.market = _restart_market(world, path)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.post_job(world.seed_job("seed-1", 1))
    day = world.clock.now[:10]
    counted = len(world.params.seed_draw_shares_bp)
    assert _desk(path)[day]["seeded"] == counted  # the file counts the post (renamed)
    lanes = _desk(path).get(M.JOB_LANES_KEY, {})
    with pytest.raises(M.MarketError):
        world.market.status("seed-1")  # the post itself was refused: no job, no lock
    assert world.ledger.job_locked("seed-1") is None
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._desk_flush_owed is False
    assert world.market.desk_posts_today()["seeded"] == counted  # the older Desk keys follow the file
    assert set(world.market._job_lanes) == set(lanes)
    # FIX-F (release merge 27 Nov; judges v15 S1b): the refused post's id is in the file's judging record, so the same
    # id is never used again (ids are never reused); the repeat of the post goes under a fresh id
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.seed_job("seed-1", 1))
    assert world.market.post_job(world.seed_job("seed-1b", 1))  # the over-count stays: the safe direction
    assert world.market.desk_posts_today()["seeded"] == 2 * counted == _desk(path)[day]["seeded"]


# ---------------------------------------------------------------- DEFS fix11 (V10 audits: M1, M2, L1, L2, info)


def _fix11_market(tmp_path, name="desk.json"):
    path = str(tmp_path / name)
    world = make_world()
    world.market = _restart_market(world, path)
    return world, path


def _journal_hashes(world):
    return [S.parse(r).payload_sha256 for r in world.market.journal()]


def _cancel_record(world, name, job_id):
    record = {"schema": M.CANCEL_SCHEMA, "netuid": world.market._netuid, "job_id": job_id,
              "job_sha256": world.market._jobs[job_id].sha256, "poster": world.addr(name), "cancel_utc": world.clock.now}
    return S.seal(record, S.DOMAIN_CANCEL, world.keys[name]).to_dict()


def _open_job_at_bid_close(world, job_id="job-o"):
    """An open job with three bidding clusters (a drawn award), the clock at its bid close."""
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", job_id, 1))
    for name in ("bob", "cy", "dee"):
        world.market.bid(world.bid(name, job_id))
    world.clock.now = world.bid_close(job_id)
    return world.market._jobs[job_id]


def _split_two_co_results(world, job_id="seed-1"):
    """A seeded split accepted in full: the lead at 9000, co-result 1 marked at 9000, co-result 2
    delivered and NOT marked yet (its mark can still come until the verdict due time)."""
    job, others = _seed_split_job(world, job_id)
    for name in others:
        world.market.seed_codeliver(world.delivery(name, job_id))
    world.market.seed_coverdict(job_id, world.addr(others[0]), 9000, H)
    world.market.verdict(job_id, 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", job_id))
    return job, others


def _edit_outcome(path, job_id, change, rehash=False):
    """Change ONLY the saved outcome of a Desk entry: its plan and plan hash stay as they are (rehash:
    the unkeyed decision hash beside it is recomputed, as a consistent hand edit would)."""
    data = _desk(path)
    entry = data[M.REVIEW_DUE_KEY][job_id]
    change(entry["outcome"])
    if rehash:
        entry["decision_sha256"] = _dsha(job_id, entry)
    _write_desk(path, data)


# ------------------------------------------------------------------ M1: the job follows the Desk file

def test_fix11_m1_a_timely_seeded_refusal_whose_flush_is_owed_stands_and_never_becomes_silence(tmp_path, monkeypatch):
    """The V10 trace (review M1): the review entry was renamed into place, the directory flush failed, and
    v10 left the job "delivered, unanswered": the end of the window then accepted it in full by silence."""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    cy = E.party(world.addr("cy"))
    paid_before = world.ledger.balance(cy, "TAO")
    refusal = world.acceptance("requester", "seed-1", 0, criterion=1)
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.accept(refusal)
    entry = _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    assert entry["kind"] == "review" and entry["payer"] == "seed"  # the file holds the review entry (renamed)
    assert _lock_record(path, "seed-1")["life"]["state"] == M.LIFE_REVIEW  # the silence default is void in the file
    _assert_stopped(world.market)  # no acceptance, no settle on the stopped memory
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._review_due == _desk(path)[M.REVIEW_DUE_KEY] and world.market._desk_flush_owed is False
    assert world.market.tick()["silence"] == [] and world.market.tick()["recovered"] == []  # the refusal stands
    assert world.ledger.job_locked("seed-1") is not None and world.ledger.balance(cy, "TAO") == paid_before
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == ["seed-1"]  # Q3: no panel verdict: back to the Treasury
    assert world.ledger.job_locked("seed-1") is None and world.ledger.balance(cy, "TAO") == paid_before
    world.clock.now = M.add_hours(world.clock.now, world.params.accept_hours)  # far past the customer window
    assert world.market.tick()["silence"] == [] and world.market.settled_jobs() == []  # never silence (v10: paid in full)
    assert world.ledger.balance(cy, "TAO") == paid_before


def test_fix11_m1_a_part_acceptance_whose_flush_is_owed_is_in_review_and_b3_pays_the_signed_part(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    _delivered(world)
    part = world.acceptance("ann", "job-1", 4000, criterion=2)
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.accept(part)
    saved = _desk(path)[M.REVIEW_DUE_KEY]["job-1"]
    assert saved["no_verdict"] is True and saved["outcome"]["gross_units"] == 2 * TAO * 4000 // 10000  # the B3 plan is in the file
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market.tick()["silence"] == [] and world.market.tick()["recovered"] == []  # in review: no default
    # FIX-F (an owner ruling QA; supersedes B3 an owner ruling on Rail E): the review entry in the file stands
    # (never silence), and at the deadline with no verdict NOTHING moves: the job is held for a person
    balances = _balances(world)
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == [] and world.market.tick()["silence"] == []
    assert _balances(world) == balances and world.ledger.job_locked("job-1") is not None
    assert "job-1" in world.market._review_due and world.market.settled_jobs() == []
    assert "job-1" in _held_for_a_person(world.market)


def test_fix11_m1_a_dispute_and_its_decided_verdict_stand_when_the_flush_is_owed(tmp_path, monkeypatch):
    # FIX-A (N3): the dispute and the decided verdict are each followed by a STOP, so the two halves are two runs
    # (1) the dispute is renamed into the file, the folder sync fails: STOP; the dispute stands at the restart
    world, path = _fix11_market(tmp_path)
    _delivered(world, check=M.CHECK_JUDGES)
    poster = E.party(world.addr("ann"))
    ann = world.ledger.balance(poster, "TAO")
    dispute = world.dispute_record("ann", "job-1")
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):
        world.market.dispute(dispute)
    assert _desk(path)[M.REVIEW_DUE_KEY]["job-1"]["kind"] == "review"  # the file holds the review entry
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)
    assert world.market.tick()["silence"] == [] and world.market.tick()["recovered"] == []  # not accepted, not paid
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == ["job-1"]  # no panel verdict: the lock goes back to the poster
    assert world.ledger.balance(poster, "TAO") == ann + 2 * TAO and world.market.settled_jobs() == []
    # (2) the dispute is durable; the decided verdict is renamed into the file, the folder sync fails: STOP; the
    # decided verdict stands at the restart and is what is paid
    other = tmp_path / "verdict"
    other.mkdir()
    world, path = _fix11_market(other)
    _delivered(world, check=M.CHECK_JUDGES)
    world.market.dispute(world.dispute_record("ann", "job-1"))
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    saved = _desk(path)[M.REVIEW_DUE_KEY]["job-1"]
    assert saved["decided"] is True and saved["outcome"]["kind"] == "settle"  # the file holds the decided outcome
    assert saved["outcome"]["gross_units"] == 2 * TAO
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-1"]  # a decided verdict's outcome is applied at once
    close = world.market._ledger_close("job-1")
    assert close.kind == E.KIND_SETTLE and close.ref["gross_units"] == saved["outcome"]["gross_units"] == 2 * TAO
    assert len(world.market.settled_jobs()) == 1 and world.market._desk_flush_owed is False


def test_fix11_m1_a_below_gate_review_mark_whose_flush_is_owed_never_falls_into_the_b3_branch(tmp_path, monkeypatch):
    """The V10 sub-case (review M1.1): a part-accepted seeded review, the panel marks it BELOW the gate,
    the outcome (refund + junk) is renamed into the file and the flush fails. v10 left review_mark_bp
    unset, so the review due time took the B3 no-verdict branch: the requester's 50% part was paid to
    a delivery the panel had judged junk, and no junk incident was written."""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    cy = E.party(world.addr("cy"))
    paid_before = world.ledger.balance(cy, "TAO")
    seed_before = world.ledger.balance(E.TREASURY_SEED, "TAO")
    world.market.accept(world.acceptance("requester", "seed-1", 5000, criterion=2))  # part acceptance: review
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.verdict("seed-1", 2000, M.METHOD_JUDGES, H)  # the review panel's ordinary mark
    saved = _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    assert saved["outcome"] == {"kind": "refund"} and saved["no_verdict"] is False  # the file: judged junk, refund
    assert saved["plan"] == {"records": [], "incidents": [[M.INCIDENT_JUNK, world.addr("cy"), H]]}
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._review_due["seed-1"]["no_verdict"] is False  # never the B3 no-verdict branch
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == ["seed-1"] and world.market.overdue_errors() == []
    # the appeal timeout of a judged-junk delivery: everything back to the Treasury, with the JUNK incident
    (row,) = world.market.daily_report()["recovered"]
    assert row["outcome"] == "refund" and row["verdict_missing"] is False
    assert world.ledger.balance(cy, "TAO") == paid_before  # v10: + 50% of the award
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == seed_before + 1 * TAO
    assert [(i.kind, i.member) for i in world.market.incidents()] == [(M.INCIDENT_JUNK, world.addr("cy"))]  # v10: none
    assert world.market.settled_jobs() == [] and world.ledger.job_locked("seed-1") is None


def test_fix11_m1_a_co_mark_whose_flush_is_owed_stays_on_the_job_and_in_the_journal(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    job, others = _seed_split(world)
    world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
    world.market.accept(world.acceptance("requester", "seed-1", 5000, criterion=2))  # review
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)  # the ordinary mark: the appeal window is open
    co = world.addr(others[0])
    assert [p[0] for p in _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]["outcome"]["payouts"]] == [job.supplier]
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.seed_coverdict("seed-1", co, 9500, H)
    saved = _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
    assert sorted(p[0] for p in saved["outcome"]["payouts"]) == sorted([job.supplier, co])  # the file pays the co-result
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._review_due["seed-1"]["outcome"] == saved["outcome"]  # the co-mark stands with the file
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    assert world.market.tick()["recovered"] == ["seed-1"] and world.market.overdue_errors() == []
    close = world.market._ledger_close("seed-1")
    assert close.ref["payouts"] == saved["outcome"]["payouts"]  # the close pays what the file says
    assert len(world.market.settled_jobs()) == 2


def test_fix11_m1_the_bid_close_award_whose_flush_is_owed_is_held_by_the_drawn_bidder(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    job = _open_job_at_bid_close(world)
    calls = _dir_flush_fails(monkeypatch, fail=lambda n: n == 2)  # 1 = the frozen draw, 2 = the award by rule
    world.market.tick()  # FIX-A (N3): the award's failed folder sync STOPS the marketplace (the sweep lists it)
    saved = _desk(path)[M.OPEN_DRAWS_KEY]["job-o"]
    assert len(calls) == 2 and saved["direct"] is False and saved["awarded"] == saved["drawn"]  # the file holds the award
    assert any(M.DESK_SYNC_STOP in error for _job, _utc, error in world.market.overdue_errors())
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._desk_flush_owed is False
    kept = world.market._saved_draws["job-o"]  # the award by rule stands, held by the drawn bidder
    assert kept["awarded"] == kept["drawn"] == saved["drawn"] and kept["seed_hex"] == saved["seed_hex"]
    assert job.supplier is None or job.supplier == saved["drawn"]  # the stopped memory named no other supplier
    with pytest.raises(M.MarketError):
        world.market.post_job(world.job("ann", "job-o", 1))  # the id is not free: the award is in the file
    world.market._save_desk_counts()
    assert _desk(path)[M.OPEN_DRAWS_KEY]["job-o"]["awarded"] == saved["drawn"]  # and stays there


def test_fix11_m1_a_frozen_draw_whose_flush_is_owed_is_the_jobs_draw_and_is_awarded_on_the_next_tick(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    job = _open_job_at_bid_close(world)
    _dir_flush_fails(monkeypatch, fail=lambda n: n == 1)  # the write that freezes the draw
    out = world.market.tick()  # FIX-A (N3): the freeze's failed folder sync STOPS the marketplace (the sweep lists it)
    saved = _desk(path)[M.OPEN_DRAWS_KEY]["job-o"]
    assert saved["awarded"] is None and out["bid_closed"] == []  # frozen in the file, not yet awarded
    assert job.status == M.STATUS_OPEN and job.supplier is None  # no award was taken on the stopped memory
    assert any(M.DESK_SYNC_STOP in error for _job, _utc, error in world.market.overdue_errors())
    _assert_stopped(world.market)
    with pytest.raises(M.MarketError):
        world.market.bid(world.bid("ann", "job-o"))  # no bid is taken after the freeze
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    kept = world.market._saved_draws["job-o"]  # the frozen draw is the job's draw: never drawn again
    assert kept["drawn"] == saved["drawn"] and kept["seed_hex"] == saved["seed_hex"]
    assert kept["factor_bp"] == saved["factor_bp"] and kept["awarded"] is None
    world.market.tick()
    assert {k: v for k, v in _desk(path)[M.OPEN_DRAWS_KEY]["job-o"].items() if k != "awarded"} == \
        {k: v for k, v in saved.items() if k != "awarded"}  # the same frozen draw stays in the file


def test_fix11_m1_an_award_whose_flush_is_owed_stands_and_a_cancel_after_it_keeps_the_fee(tmp_path, monkeypatch):
    """The V10 sub-case (review M1.2): the saved draw said "awarded" while the short-window job stayed
    open: the winner could not deliver and the poster could still cancel with no Treasury fee."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-s", 2, deadline_utc=M.add_hours(world.clock.now, 30)))
    job = world.market._jobs["job-s"]
    assert job.short_window is True  # no 24 h bid window plus delivery time: a direct award, no draw
    world.market.bid(world.bid("bob", "job-s"))
    award = world.award("ann", "job-s", "bob")
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.award(award)
    assert _desk(path)[M.OPEN_DRAWS_KEY]["job-s"]["awarded"] == world.addr("bob")  # the file holds the award
    _assert_stopped(world.market)
    cancel = _cancel_record(world, "ann", "job-s")
    with pytest.raises(M.MarketError):
        world.market.cancel(cancel)  # (v10: a cancel with no fee) the stopped marketplace takes no cancel at all
    assert world.ledger.job_locked("job-s") is not None  # nothing was refunded
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._saved_draws["job-s"]["awarded"] == world.addr("bob")  # the award stands
    assert world.ledger.job_locked("job-s") is not None  # the lock waits for the job's own rules, never refunded fee-free


def test_fix11_m1_a_call_that_did_not_finish_is_not_marked_applied(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    _plain_accepted(world)
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP) as stopped:  # FIX-A (N3): refused before the ledger moves: STOP
        world.market.settle("job-p")
    assert getattr(stopped.value, "applied", False) is False  # not marked applied: the call did not finish
    assert world.ledger.job_locked("job-p") is not None and world.market.status("job-p") == M.STATUS_ACCEPTED
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market.tick()["recovered"] == ["job-p"]  # the staged settle is finished once, from the file
    assert world.ledger.job_locked("job-p") is None and len(world.market.settled_jobs()) == 1


# ------------------------------------------------------------------ M2: the captured outbox key

def _two_queued(world):
    """Two outputs of one close waiting in the outbox: the two settlements of a seeded split."""
    _split_accepted(world, "seed-1", 9000)
    world.market.settle("seed-1")
    keys = [item["key"] for item in world.market.outbox()]
    assert len(keys) == 2 and keys[0] != keys[1]
    return keys


def test_fix11_m2_the_confirmed_key_is_the_one_taken_before_the_sink_saw_the_item(tmp_path):
    """The V10 trace (review M2 / review M2): the sink takes A but leaves B's key in its copy, then fails on
    B. v10 read the key after the call: it confirmed B (never delivered: dropped) and kept A."""
    world, path = _fix11_market(tmp_path)
    a, b = _two_queued(world)
    seen = []

    def takes_a_and_renames_it(item):
        seen.append(item["key"])
        if item["key"] == b:
            raise OSError("the store is down")
        item["key"] = b  # the sink's own (detached) copy now carries the key of the NEXT queued item
        return True
    assert world.market.drain_outbox(takes_a_and_renames_it) == [a]  # v10: [b]
    assert seen == [a, b]
    assert [item["key"] for item in world.market.outbox()] == [b]  # B was never delivered: still queued
    assert [item["key"] for item in _desk(path)[M.OUTBOX_KEY]] == [b]
    assert [row[0] for row in world.market.overdue_errors()] == ["_outbox"]
    assert world.market.drain_outbox(lambda item: True) == [b]
    assert world.market.outbox() == [] and M.OUTBOX_KEY not in _desk(path) and world.market.overdue_errors() == []


def test_fix11_m2_a_sink_that_empties_or_renames_its_copy_changes_nothing(tmp_path):
    world, path = _fix11_market(tmp_path, "one.json")
    keys = _two_queued(world)

    def empties(item):
        item.pop("key")
        item.clear()
        return True
    assert world.market.drain_outbox(empties) == keys  # v10: KeyError out of the drain, nothing confirmed
    assert world.market.outbox() == [] and M.OUTBOX_KEY not in _desk(path) and world.market.overdue_errors() == []
    other, path2 = _fix11_market(tmp_path, "two.json")
    keys = _two_queued(other)

    def prefixes(item):
        item["key"] = "stored/" + item["key"]
        return True
    assert other.market.drain_outbox(prefixes) == keys  # v10: [] (both taken by the sink, both left queued)
    assert other.market.outbox() == [] and M.OUTBOX_KEY not in _desk(path2)


# ------------------------------------------------------------------ L1: marks frozen once a settle is staged

def test_fix11_l1_no_co_mark_once_a_split_is_staged_so_a_live_retry_and_a_restart_pay_the_same(tmp_path, monkeypatch):
    """Both orders of the V10 probe (review L-A): the split is staged, the ledger commit fails, a second
    co-result is marked. v10 took the mark: the live retry then paid three rows, a restart the staged two."""
    paid = {}
    for order in ("live retry", "restart"):
        world, path = _fix11_market(tmp_path, order.replace(" ", "-") + ".json")
        job, others = _split_two_co_results(world)

        def down(*args, **kwargs):
            raise E.EscrowError("the ledger is not reachable")
        with monkeypatch.context() as patch:
            patch.setattr(world.ledger, "settle_split", down)
            with pytest.raises(M.MarketError, match="could not be settled"):
                world.market.settle("seed-1")
        staged = _desk(path)[M.REVIEW_DUE_KEY]["seed-1"]
        assert staged["kind"] == "settle" and staged["phase"] == "staged" and len(staged["outcome"]["payouts"]) == 2
        late = world.addr(others[1])
        journal = len(world.market.journal())
        with pytest.raises(M.MarketError, match="a settlement is staged for this task"):
            world.market.seed_coverdict("seed-1", late, 9500, H)  # v10: taken, signed and journaled
        assert job.co[late]["quality_bp"] is None and len(world.market.journal()) == journal
        assert _desk(path)[M.REVIEW_DUE_KEY]["seed-1"] == staged
        if order == "live retry":
            assert world.market.settle("seed-1") is not None
        else:
            world.market = _restart_market(world, path)
            assert world.market.tick()["recovered"] == ["seed-1"] and world.market.overdue_errors() == []
        close = world.market._ledger_close("seed-1")
        assert close.ref["payouts"] == staged["outcome"]["payouts"]  # exactly the staged split, in both orders
        assert len(world.market.settled_jobs()) == 2
        paid[order] = [units for _supplier, units in close.ref["payouts"]]
    assert paid["live retry"] == paid["restart"] and len(paid["restart"]) == 2


def test_fix11_l1_no_co_mark_once_the_lock_is_closed_and_only_the_publication_is_owed(tmp_path, monkeypatch):
    """The sibling window (review L1 / review L1): the split committed, the publication failed, the job is
    not "settled" yet. v10 still signed and journaled a verdict for a result of a closed lock."""
    world, path = _fix11_market(tmp_path)
    job, others = _split_two_co_results(world)
    _flaky_finish(monkeypatch, world.market)  # the ledger commits; the first record cannot be written
    with pytest.raises(M.MarketError, match="signer"):
        world.market.settle("seed-1")
    assert world.ledger.job_locked("seed-1") is None and world.market.status("seed-1") == M.STATUS_ACCEPTED
    late = world.addr(others[1])
    journal = len(world.market.journal())
    with pytest.raises(M.MarketError, match="a co-result can no longer be marked"):
        world.market.seed_coverdict("seed-1", late, 9500, H)
    kept = world.market._review_due.pop("seed-1")  # even with no kept plan: the closed lock itself refuses the mark
    with pytest.raises(M.MarketError, match="this task's lock is closed"):
        world.market.seed_coverdict("seed-1", late, 9500, H)
    world.market._review_due["seed-1"] = kept
    assert job.co[late]["quality_bp"] is None and len(world.market.journal()) == journal
    monkeypatch.undo()
    assert world.market.settle("seed-1") is not None and world.market.status("seed-1") == M.STATUS_SETTLED
    assert len(world.market.settled_jobs()) == 2


# ------------------------------------------------------------------ L2: the whole decision is bound before the commit

def _staged_plain_settle(world, path, monkeypatch):
    """A plain payer settle that was staged (decided, plan saved) and whose ledger commit failed."""
    _plain_accepted(world)

    def no_price(*args, **kwargs):
        raise E.EscrowError("no price, no settle")
    with monkeypatch.context() as patch:
        patch.setattr(world.ledger, "settle", no_price)
        with pytest.raises(M.MarketError, match="could not be settled"):
            world.market.settle("job-p")
    return _desk(path)


def _outcome_and_movement(monkeypatch, market, change):
    """FIX-P: FIX-N made _stage_plan stage the MOVEMENT settle() is about to make (an owner ruling: a pay
    decision is paid by the rules kept with it) and refuse a job with no kept pay rules whose _outcome() differs from
    that movement ('the settlement outcome is not the movement this settle makes'). A test that changes ONLY
    _outcome() is therefore refused by that new check first and never reaches the check it is about. This helper
    changes BOTH sides the same way, so the outcome checks below (_check_plan_outcome, the staged-retry check) are
    what refuses. The new check itself is pinned by test_fix11_l2 (the first assertion after the cases)."""
    real_outcome, real_stage = market._outcome, market._stage_plan
    monkeypatch.setattr(market, "_outcome", lambda job, accept_bp, quality_bp: change(real_outcome(job, accept_bp, quality_bp)))

    def stage(job_id, job, plan, *, refund=False, movement=None):
        if movement is not None and not refund:
            movement = change(dict(movement))
        return real_stage(job_id, job, plan, refund=refund, movement=movement)
    monkeypatch.setattr(market, "_stage_plan", stage)


def test_fix11_l2_an_outcome_changed_without_its_plan_moves_nothing_after_a_restart(tmp_path, monkeypatch):
    """The V10 gap (review M3): plan_sha256 covers the record templates only, so gross units or tax_bp
    changed in the saved outcome passed every check and were applied to the open lock."""
    world, path = _fix11_market(tmp_path)
    good = _staged_plain_settle(world, path, monkeypatch)
    entry = good[M.REVIEW_DUE_KEY]["job-p"]
    balances = _balances(world)
    changes = (lambda o: o.update(gross_units=o["gross_units"] - 1), lambda o: o.update(gross_units=1),
               lambda o: o.update(tax_bp=0), lambda o: o.update(tax_bp=o["tax_bp"] + 1),
               lambda o: o.update(supplier=world.addr("cy")))
    for change in changes:
        _write_desk(path, good)
        _edit_outcome(path, "job-p", change)  # the plan and its hash are untouched
        world.market = _restart_market(world, path)
        assert world.market.tick()["recovered"] == []  # v10: finished with the changed amount or tax
        assert "does not match its decision hash" in world.market.overdue_errors()[0][2]
        assert "job-p" in world.market._review_due  # kept and reported, never dropped
        assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None
    assert entry["decision_sha256"] == _dsha("job-p", entry)
    assert entry["plan_sha256"] == M.plan_sha256(entry["plan"]) != entry["decision_sha256"]
    assert _dsha("job-q", entry) != entry["decision_sha256"]  # the job is bound too
    for change, why in ((lambda o: o.update(gross_units=2 * TAO + 1), "but the lock holds"),
                        (lambda o: o.update(tax_bp=10001), "tax_bp outside 0 to 10000")):
        _write_desk(path, good)
        _edit_outcome(path, "job-p", change, rehash=True)  # a consistent hand edit: the numbers themselves are checked
        world.market = _restart_market(world, path)
        assert world.market.tick()["recovered"] == [] and why in world.market.overdue_errors()[0][2]
        assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None
    _write_desk(path, good)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-p"] and world.market.overdue_errors() == []
    close = world.market._ledger_close("job-p")
    assert close.ref["gross_units"] == entry["outcome"]["gross_units"] and close.ref["tax_bp"] == entry["outcome"]["tax_bp"]


def test_fix11_l2_a_split_amount_changed_without_its_plan_moves_nothing_after_a_restart(tmp_path):
    world, path = _fix11_market(tmp_path)
    _split_review_decided(world)
    good = _desk(path)
    entry = good[M.REVIEW_DUE_KEY]["seed-1"]
    assert entry["kind"] == "review" and entry["decided"] is True and len(entry["outcome"]["payouts"]) == 2
    balances = _balances(world)

    def shift(outcome):  # the same total, another split
        outcome["payouts"][0][1] -= 5
        outcome["payouts"][1][1] += 5
    _edit_outcome(path, "seed-1", shift)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == []  # v10: paid the shifted split
    assert "does not match its decision hash" in world.market.overdue_errors()[0][2]
    assert _balances(world) == balances and world.ledger.job_locked("seed-1") is not None
    assert entry["decision_sha256"] == _dsha("seed-1", entry)
    _write_desk(path, good)
    _edit_outcome(path, "seed-1", lambda o: o["payouts"][1].__setitem__(1, 0), rehash=True)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == [] and "a payout is a whole number above zero" in world.market.overdue_errors()[0][2]
    assert _balances(world) == balances and world.ledger.job_locked("seed-1") is not None
    _write_desk(path, good)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["seed-1"] and len(world.market.settled_jobs()) == 2
    assert world.market._ledger_close("seed-1").ref["payouts"] == entry["outcome"]["payouts"]


def test_fix11_l2_an_entry_without_a_decision_hash_or_without_its_plan_is_never_applied(tmp_path):
    import json
    world, path = _fix11_market(tmp_path)
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    # FIX-F (an owner ruling): an undecided part acceptance is never applied (held, an owner ruling QA); the entry whose
    # binding is checked here is the decided review verdict's, which a restart applies at once
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)  # review: the plan is persisted
    world.clock.now = M.add_hours(world.clock.now, DEF.REVIEW_DUE_HOURS)
    good = _desk(path)
    balances = _balances(world)
    data = json.loads(json.dumps(good))
    del data[M.REVIEW_DUE_KEY]["job-1"]["decision_sha256"]  # the form a build before fix11 wrote
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == [] and "has no decision hash" in world.market.overdue_errors()[0][2]
    assert _balances(world) == balances and world.ledger.job_locked("job-1") is not None
    data = json.loads(json.dumps(good))
    for name in ("plan", "plan_sha256", "decision_sha256"):  # an outcome with nothing that binds it
        del data[M.REVIEW_DUE_KEY]["job-1"][name]
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == []
    assert "without its settlement plan is never applied" in world.market.overdue_errors()[0][2]
    assert _balances(world) == balances and world.ledger.job_locked("job-1") is not None
    assert "job-1" in world.market._review_due and "job-1" in _desk(path)[M.REVIEW_DUE_KEY]  # kept, reported
    data = json.loads(json.dumps(good))
    data[M.REVIEW_DUE_KEY]["job-1"]["decision_sha256"] = "not-a-hash"
    _write_desk(path, data)
    with pytest.raises(M.MarketError, match="review deadlines"):
        _restart_market(world, path)  # a decision hash, when present, is a hash
    _write_desk(path, good)
    world.market = _restart_market(world, path)
    assert world.market.tick()["recovered"] == ["job-1"] and len(world.market.settled_jobs()) == 1


def test_fix11_l2_the_outcome_numbers_are_checked_before_the_plan_is_saved_and_the_ledger_moves(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    _plain_accepted(world)
    real = world.market._outcome
    balances = _balances(world)
    cases = (({"gross_units": 0}, "a payout is a whole number above zero"), ({"gross_units": True}, "a payout is a whole number above zero"),
             ({"gross_units": 2 * TAO + 1}, "but the lock holds"), ({"tax_bp": 10001}, "tax_bp outside 0 to 10000"),
             ({"tax_bp": -1}, "tax_bp outside 0 to 10000"))
    for bad, why in cases:
        with monkeypatch.context() as patch:  # FIX-P: outcome AND movement carry the bad number (see the helper)
            _outcome_and_movement(patch, world.market, lambda o, bad=bad: {**o, **bad})
            with pytest.raises(M.MarketError, match=why):
                world.market.settle("job-p")  # v10: staged as it was and settled
        assert "job-p" not in world.market._review_due and M.REVIEW_DUE_KEY not in _desk(path)  # nothing saved
        assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None  # nothing moved
        # FIX-P (FIX-N check pinned): the bad number in the outcome ONLY (not in the movement) is refused as well
        with monkeypatch.context() as patch:
            patch.setattr(world.market, "_outcome", lambda job, accept_bp, quality_bp, bad=bad: {**real(job, accept_bp, quality_bp), **bad})
            with pytest.raises(M.MarketError, match="the settlement outcome is not the movement this settle makes"):
                world.market.settle("job-p")
        assert "job-p" not in world.market._review_due and M.REVIEW_DUE_KEY not in _desk(path)  # nothing saved
        assert _balances(world) == balances and world.ledger.job_locked("job-p") is not None  # nothing moved
    monkeypatch.undo()
    _seed_delivered(world)
    world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    world.market.accept(world.acceptance("requester", "seed-1"))
    # FIX-A: undo() above also took away the conftest seam: both jobs have a judges' verdict, so they are settled only
    # after the 72 h appeal window (the tax check below comes after that hold in settle())
    world.clock.now = M.add_hours(world.clock.now, M.APPEAL_WINDOW_HOURS)
    balances = _balances(world)
    with monkeypatch.context() as patch:  # FIX-P: outcome AND movement carry the job tax (see _outcome_and_movement)
        _outcome_and_movement(patch, world.market, lambda o: {**o, "tax_bp": 100} if o.get("kind") != "refund" else o)
        with pytest.raises(M.MarketError, match="a seeded task's settlement carries no job tax"):
            world.market.settle("seed-1")
    assert "seed-1" not in world.market._review_due and _balances(world) == balances
    assert world.market.settle("job-p") is not None and world.market.settle("seed-1") is not None
    assert world.market._ledger_close("seed-1").ref["tax_bp"] == 0


# ------------------------------------------------------------------ info

def test_fix11_info_async_generator_closed_unrun_ids_checked_whole_and_the_sink_path_documented(tmp_path):
    world, path = _fix11_market(tmp_path)
    _plain_accepted(world)
    world.market.settle("job-p")
    key = world.market._ledger_close("job-p").hash + ":job-p"
    ran, made = [], []

    async def agen(item):
        ran.append("started")
        try:
            yield True
        finally:
            ran.append("finished")

    def sink(item):  # a plain function that hands back an async generator: nothing was delivered
        made.append(agen(item))
        return made[-1]
    assert world.market.drain_outbox(sink) == []
    assert "returned an awaitable" in world.market.overdue_errors()[0][2]
    (generator,) = made
    assert generator.ag_frame is None and ran == []  # closed without ever running (v10: left open)
    assert [item["key"] for item in world.market.outbox()] == [key]
    # _ID ends with \Z: match() checks the whole id as well (v10: "$" let a trailing newline through)
    assert M._ID.match("job-9") is not None and M._ID.match("job-9\n") is None
    row = world.market.settled_jobs()[0].to_dict()
    assert M.SettledJob.from_dict(dict(row)).job_id == "job-p"
    with pytest.raises(M.MarketError, match="job_id has an unexpected form"):
        M.SettledJob.from_dict({**row, "job_id": "job-p\n"})
    # confirm_delivered is documented as the confirmation step of drain_outbox, not a production path
    assert "NOT A PRODUCTION DELIVERY PATH" in M.Marketplace.confirm_delivered.__doc__
    assert "ONLY production delivery path" in M.Marketplace.outbox.__doc__
    assert world.market.drain_outbox(lambda item: True) == [key]
# ---------------------------------------------------------------- DEFS fix12 (V11 audits: M1, L cancel, L applied, L credit_to, L decision meta)


def _dsha(job_id, entry):
    """The decision hash of a Desk entry as v12 computes it: job, outcome, plan, due time, decided flag, payer."""
    return M.decision_sha256(job_id, entry["outcome"], entry["plan"], entry["due_utc"], entry.get("decided"),
                             entry["payer"])


def _rail_market(world, path):
    """The restarted marketplace with Rail F open (a treasury fee address on the test network)."""
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of, desk_counter_path=path,
                         treasury_fee_address=world.addr("registry"))


def _rail_f_awarded(world, job_id):
    """A Rail F short-window job, bid by bob and awarded by the poster (no escrow lock: Rail F locks nothing)."""
    world.market = _rail_market(world, world.market._desk_counter_path)  # Rail F needs a treasury fee address
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", job_id, 2, rail=M.RAIL_FEE, deadline_utc=M.add_hours(world.clock.now, 30)))
    assert world.market._jobs[job_id].short_window is True
    world.market.bid(world.bid("bob", job_id))
    world.market.award(world.award("ann", job_id, "bob"))
    return world.market._jobs[job_id]


def _owed_entry(world, job_id, fee_units):
    return {"job_id": job_id, "poster": world.addr("ann"), "fee_units": fee_units, "fee_usd_micro": 0, "asset": "TAO",
            "posted_utc": world.clock.now, "treasury_fee_address": None, "treasury_holder": None,
            "cancel_utc": world.clock.now}


# ------------------------------------------------------------------ M1: an id the Desk file or the ledger knows

def test_fix12_m1_a_fee_only_post_cannot_take_an_id_whose_escrow_decision_is_still_pending_after_a_restart(tmp_path, monkeypatch):
    """The V11 trace (review M1): after a restart the live jobs are empty, the pending
    escrow decision is in the Desk file, and a Rail F post (no lock, no fee) took its id. A cancel then pruned it."""
    world, path = _fix11_market(tmp_path)
    _staged_plain_settle(world, path, monkeypatch)  # job-p: its decision is staged, its escrow lock is open
    world.market = _rail_market(world, path)
    assert "job-p" in world.market._review_due and "job-p" not in world.market._jobs
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "job-p", 1, rail=M.RAIL_FEE,
                                        deadline_utc=M.add_hours(world.clock.now, 30)))
    assert "job-p" in world.market._review_due and world.ledger.job_locked("job-p") is not None
    assert "job-p" not in world.market._jobs


def test_fix12_m1_a_fee_only_post_cannot_take_an_id_with_a_fee_owed_after_a_restart(tmp_path):
    world, path = _fix11_market(tmp_path)
    _write_desk(path, {M.FEES_OWED_KEY: {"rf-old": _owed_entry(world, "rf-old", 5)}})
    world.market = _rail_market(world, path)
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "rf-old", 1, rail=M.RAIL_FEE,
                                        deadline_utc=M.add_hours(world.clock.now, 30)))
    assert list(world.market._fees_owed) == ["rf-old"]  # the debt is still there, and still the poster's


def test_fix12_m1_the_escrow_ledger_knows_every_job_it_has_locked(tmp_path):
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-h", 1))
    assert world.ledger.has_job("job-h") is True and world.ledger.has_job("job-nope") is False


# ------------------------------------------------------------------ L: the cancel's fee debt

def test_fix12_l_a_rail_f_cancel_whose_fee_debt_cannot_be_saved_is_refused_and_owes_nothing(tmp_path, monkeypatch):
    """The V11 gap (review L1 / review L1 / review L1): the debt was recorded in memory and the save that
    persists it was swallowed: a failed write returned success and the poster owed nothing after a restart."""
    world, path = _fix11_market(tmp_path)
    _rail_f_awarded(world, "rf-s")

    def no_rename(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(M.os, "replace", no_rename)
    with pytest.raises(M.MarketError) as refused:
        world.market.cancel(_cancel_record(world, "ann", "rf-s"))
    monkeypatch.undo()
    assert not isinstance(refused.value, M.DeskFlushError)  # nothing was renamed: a plain refusal
    assert world.market.status("rf-s") == M.STATUS_AWARDED and world.market._fees_owed == {}
    out = world.market.cancel(_cancel_record(world, "ann", "rf-s"))  # the repeat: nothing was taken before
    assert out["fee_units"] == E.tax_units(2 * TAO, world.params.job_tax_bp) > 0
    assert [row["job_id"] for row in world.market.fees_owed()] == ["rf-s"]


def test_fix12_l_a_rail_f_cancel_whose_fee_debt_flush_is_owed_stands_and_answers_applied(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    _rail_f_awarded(world, "rf-s")
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): v11 returned normally; now the STOP
        world.market.cancel(_cancel_record(world, "ann", "rf-s"))
    fee = E.tax_units(2 * TAO, world.params.job_tax_bp)
    assert _desk(path)[M.FEES_OWED_KEY]["rf-s"]["fee_units"] == fee > 0  # the file holds the debt
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _rail_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert [(row["job_id"], row["fee_units"]) for row in world.market.fees_owed()] == [("rf-s", fee)]  # the debt stands
    assert world.market._desk_flush_owed is False


# ------------------------------------------------------------------ L: applied = False is not a repeat promise

def test_fix12_l_a_debt_cleared_with_its_flush_owed_never_blocks_the_read_and_is_not_raised_to_the_post(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    _write_desk(path, {M.FEES_OWED_KEY: {"rf-z": _owed_entry(world, "rf-z", 0)}})  # a debt worth nothing
    world.market = _restart_market(world, path)
    _dir_flush_fails(monkeypatch)
    # FIX-A (N3): clearing the worthless debt writes the Desk file; its failed folder sync STOPS the marketplace
    with pytest.raises(M.MarketError, match=_STOP):
        world.market.fees_owed_overdue(world.addr("ann"))
    assert _desk(path).get(M.FEES_OWED_KEY, {}) == {}  # the file holds the cleared debt (renamed)
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market.fees_owed() == [] and world.market._desk_flush_owed is False
    assert world.market.fees_owed_overdue(world.addr("ann")) == []  # the read is never blocked by the cleared debt
    world.fund("ann", 10)
    assert world.market.post_job(world.job("ann", "job-after", 1)) == "job-after"  # nor is a post


def test_fix12_l_settle_fee_owed_with_the_flush_owed_is_applied_and_its_repeat_is_read_from_the_file(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    _write_desk(path, {M.FEES_OWED_KEY: {"rf-z": _owed_entry(world, "rf-z", 0)}})
    world.market = _restart_market(world, path)
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.settle_fee_owed("rf-z", {"ok": True, "job_id": "rf-z"})
    assert "rf-z" not in _desk(path).get(M.FEES_OWED_KEY, {})  # the file holds the settled debt (renamed)
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert "rf-z" not in world.market._fees_owed
    with pytest.raises(M.MarketError, match="no fee is owed"):
        world.market.settle_fee_owed("rf-z", {"ok": True, "job_id": "rf-z"})  # the repeat finds no debt


def test_fix12_l_an_auto_award_whose_flush_is_owed_is_applied_for_the_draw_read(tmp_path, monkeypatch):
    """v11 re-raised the auto-award's flush error as applied = False although the award stands; the repeat
    of the read finds the same draw. (The poster's own award call stays applied = False: see below.)"""
    world, path = _fix11_market(tmp_path)
    job = _open_job_at_bid_close(world)
    calls = _dir_flush_fails(monkeypatch, fail=lambda n: n == 2)  # 1 = the frozen draw, 2 = the award by rule
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.open_draw("job-o")
    saved = _desk(path)[M.OPEN_DRAWS_KEY]["job-o"]
    assert len(calls) == 2 and saved["awarded"] == saved["drawn"]  # the file holds the auto-award
    assert job.supplier is None or job.supplier == saved["drawn"]
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    kept = world.market._saved_draws["job-o"]
    assert kept["awarded"] == kept["drawn"] == saved["drawn"]  # the auto-award is applied: the same draw is read


def test_fix12_l_a_poster_award_that_meets_an_owed_auto_award_is_not_taken_and_its_repeat_confirms(tmp_path, monkeypatch):
    """award(data) first freezes the draw (save 1, fine) and then auto-awards it (save 2, flush owed): the draw's
    award stands, the poster's own award is not journaled, so it is applied = False and its repeat confirms."""
    world, path = _fix11_market(tmp_path)
    job = _open_job_at_bid_close(world)
    confirm = world.award("ann", "job-o", "bob")  # open_draw runs before the record is read: its supplier is not yet checked
    _dir_flush_fails(monkeypatch, fail=lambda n: n == 2)
    with pytest.raises(M.MarketError, match=_STOP) as stopped:  # FIX-A (N3): the auto-award's sync fails: STOP
        world.market.award(confirm)
    assert getattr(stopped.value, "applied", False) is False  # this award is not taken
    assert S.parse(confirm).payload_sha256 not in _journal_hashes(world)  # the poster's award is not journaled
    saved = _desk(path)[M.OPEN_DRAWS_KEY]["job-o"]
    assert saved["awarded"] == saved["drawn"]  # the auto-award stands in the file
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market._saved_draws["job-o"]["awarded"] == saved["drawn"]  # the draw's award, not the poster's
    assert job.supplier is None or job.supplier == saved["drawn"]


def test_fix12_l_a_seeded_post_whose_quota_flush_is_owed_is_not_applied_and_its_repeat_counts_again(tmp_path, monkeypatch):
    """The documented contract (fix12): applied = False is NOT safe to retry. The day's quota count is in the file,
    the post is not made (no job, no lock); a repeat posts and counts the quota a second time (the safe direction)."""
    world, path = _fix11_market(tmp_path)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    counted = len(world.params.seed_draw_shares_bp)
    _dir_flush_fails(monkeypatch)
    with pytest.raises(M.MarketError, match=_STOP) as stopped:  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.post_job(world.seed_job("seed-q", 1))
    assert getattr(stopped.value, "applied", False) is False
    assert "seed-q" not in world.market._jobs and world.ledger.job_locked("seed-q") is None
    assert _desk(path)[world.clock.now[:10]]["seeded"] == counted
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert world.market.desk_posts_today()["seeded"] == counted  # the quota count stands with the file
    # FIX-F (release merge 27 Nov; judges v15 S1b): the refused post's id is in the file's judging record and is never
    # used again; the repeat of the post goes under a fresh id
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.seed_job("seed-q", 1))
    assert world.market.post_job(world.seed_job("seed-r", 1)) == "seed-r"  # the repeat posts ...
    assert world.market.desk_posts_today()["seeded"] == 2 * counted  # ... and counts again (the safe direction)


# ------------------------------------------------------------------ L: the live retry keeps the staged plan

def test_fix12_l3_a_live_retry_of_a_staged_settle_pays_and_names_the_staged_credit_to(tmp_path, monkeypatch):
    """The V11 gap (review L1 / review L3 / review L3): a live retry staged the plan again and re-read credit_to,
    so the retry could name another member than a restart would (the staged decision is the one that stands)."""
    world, path = _fix11_market(tmp_path)
    _plain_accepted(world)
    bob, cy = world.addr("bob"), world.addr("cy")
    seen = []

    def credit(record):
        seen.append(1)
        return bob if len(seen) == 1 else cy
    monkeypatch.setattr(world.market, "_credit_to", credit)

    def no_price(*args, **kwargs):
        raise E.EscrowError("no price, no settle")
    with monkeypatch.context() as patch:
        patch.setattr(world.ledger, "settle", no_price)
        with pytest.raises(M.MarketError, match="could not be settled"):
            world.market.settle("job-p")
    assert world.market.settle("job-p") is not None
    credits = {r["credit_to"] for r in _settle_records(world)}
    assert credits == {bob}  # v11: the retry staged a new plan and named cy


# ------------------------------------------------------------------ L: the decision binds the schedule and the payer

def test_fix12_l2_the_decision_hash_binds_the_due_time_of_a_staged_entry(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    good = _staged_plain_settle(world, path, monkeypatch)
    entry = good[M.REVIEW_DUE_KEY]["job-p"]
    assert entry["decision_sha256"] == _dsha("job-p", entry)
    balances = _balances(world)
    data = _desk(path)
    data[M.REVIEW_DUE_KEY]["job-p"]["due_utc"] = "2000-01-01T00:00:00Z"  # a hand edit of the schedule, hash kept
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    world.market.tick()
    assert "does not match its decision hash" in world.market.overdue_errors()[0][2]  # v11: the edit was not bound
    assert "job-p" in world.market._review_due and world.ledger.job_locked("job-p") is not None
    assert _balances(world) == balances


def test_fix12_l2_a_payer_none_entry_is_refused_when_the_desk_file_is_loaded(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    good = _staged_plain_settle(world, path, monkeypatch)
    good[M.REVIEW_DUE_KEY]["job-p"]["payer"] = "none"  # Rail F never keeps a review or a settlement: refused at load
    _write_desk(path, good)
    with pytest.raises(M.MarketError, match="malformed"):
        _restart_market(world, path)


# ---------------------------------------------------------------- DEFS r13 (V12 audits: M1 orphan escrow lock, M2 retired Rail F ids, safe Lows)

import json  # noqa: E402  (DEFS r13: used by the snapshot checks below)


def _restart_rail(world, path):
    """The restarted marketplace with Rail F open (same settings as _rail_market)."""
    return _rail_market(world, path)


# ------------------------------------------------------------------ M1: an escrow lock with no saved decision after a restart

def test_fix13_m1_an_open_lock_with_no_saved_decision_is_refunded_once_after_a_restart(tmp_path):
    """The V12 trace (review M1): a job posted, the process restarted before any decision
    was saved. The lock was held for ever: no sweep visited the job and its id could not be reposted. v13 refunds the
    lock once its deadline plus the grace has passed, exactly once."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    assert world.ledger.job_locked("job-o") is not None
    world.market = _restart_market(world, path)
    assert "job-o" not in world.market._jobs and "job-o" not in world.market._review_due
    world.clock.now = M.add_hours(deadline, 25)
    out = world.market.tick()
    assert "job-o" in out["recovered"]
    assert world.ledger.job_locked("job-o") is None
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO  # the payer gets the whole lock back
    assert M.LOCK_DUE_KEY not in _desk(path)  # the deadline entry is gone with the close
    assert world.market.tick()["recovered"] == []  # a second sweep moves nothing
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO


def test_fix13_m1_an_orphan_lock_is_not_refunded_before_its_grace_has_ended(tmp_path):
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    world.market = _restart_market(world, path)
    world.clock.now = M.add_hours(deadline, 23)  # one hour short of the grace (24 h)
    assert "job-o" not in world.market.tick()["recovered"]
    assert world.ledger.job_locked("job-o") is not None


def test_fix13_m1_a_settled_job_is_never_refunded_by_the_orphan_sweep(tmp_path):
    """No double pay: a job closed by its settlement keeps its money with the supplier after a restart and a sweep."""
    world, path = _fix11_market(tmp_path)
    _plain_accepted(world, "job-p")
    world.market.settle("job-p")
    assert world.ledger.job_locked("job-p") is None
    world.market = _restart_market(world, path)
    refunds = sum(1 for entry in world.ledger.entries if entry.kind == E.KIND_REFUND)
    world.clock.now = "2026-11-25T00:00:00Z"
    out = world.market.tick()
    assert "job-p" not in out["recovered"]
    assert sum(1 for entry in world.ledger.entries if entry.kind == E.KIND_REFUND) == refunds
    assert world.ledger.job_locked("job-p") is None


def test_fix13_m1_a_staged_settle_after_a_restart_is_finished_by_its_saved_decision_not_refunded(tmp_path, monkeypatch):
    """A staged settle keeps its own decision: the restart finishes it (settle), never an orphan refund."""
    world, path = _fix11_market(tmp_path)
    _staged_plain_settle(world, path, monkeypatch)
    world.market = _restart_market(world, path)
    refunds = sum(1 for entry in world.ledger.entries if entry.kind == E.KIND_REFUND)
    world.clock.now = "2026-11-25T00:00:00Z"
    out = world.market.tick()
    assert all(row["outcome"] != "orphan-refund" for row in world.market._recovered)
    assert world.ledger.job_locked("job-p") is None
    assert sum(1 for entry in world.ledger.entries if entry.kind == E.KIND_REFUND) == refunds
    assert "job-p" in out["recovered"]


# ------------------------------------------------------------------ M2: Rail F ids retired for ever

def test_fix13_m2_a_rail_f_id_is_retired_durably_and_refused_after_a_restart_on_every_rail(tmp_path):
    """The V12 trace (review M2 / review M1 / review M2 / review M2): a finished Rail F job's id was forgotten after a
    restart, and a second Rail F job under that id could claim the same fee window. v13 retires the id at its post."""
    world, path = _fix11_market(tmp_path)
    world.market = _rail_market(world, path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "rf-r", 2, rail=M.RAIL_FEE, deadline_utc=deadline))
    assert "rf-r" in _desk(path)[M.RETIRED_RAIL_F_KEY]
    world.market = _restart_rail(world, path)
    for rail in (M.RAIL_FEE, M.RAIL_ESCROW):
        with pytest.raises(M.MarketError, match="already used"):
            world.market.post_job(world.job("ann", "rf-r", 1, rail=rail, deadline_utc=deadline))
    assert world.ledger.job_locked("rf-r") is None  # the refused escrow post locked nothing
    assert world.market._retired_rail_f == {"rf-r"}


def test_fix13_m2_a_rail_f_job_cancelled_before_award_keeps_its_id_retired_across_a_restart(tmp_path):
    world, path = _fix11_market(tmp_path)
    world.market = _rail_market(world, path)
    world.market.post_job(world.job("ann", "rf-n", 2, rail=M.RAIL_FEE, deadline_utc=M.add_hours(world.clock.now, 30)))
    world.market.cancel(_cancel_record(world, "ann", "rf-n"))
    world.market = _restart_rail(world, path)
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "rf-n", 2, rail=M.RAIL_FEE, deadline_utc=M.add_hours(world.clock.now, 30)))


def test_fix13_m2_one_fee_transfer_is_claimed_by_one_job_id_only_even_after_a_restart(tmp_path):
    from roa.economy import fee_reader as FR
    path = str(tmp_path / "fee-tx.json")
    tx = "0x" + "ab" * 32
    registry = FR.FeeTxRegistry(path)
    assert registry.claim(tx, "rf-1") is None
    assert "already used for job rf-1" in registry.claim(tx, "rf-2")
    restarted = FR.FeeTxRegistry(path)
    assert "already used for job rf-1" in restarted.claim(tx, "rf-2")
    assert restarted.claim(tx, "rf-1") is None  # the owner's own repeat stands


def test_fix13_m2_a_retired_id_is_refused_before_any_quota_lane_lock_or_write(tmp_path):
    world, path = _fix11_market(tmp_path)
    world.market = _rail_market(world, path)
    world.market.post_job(world.job("ann", "rf-q", 2, rail=M.RAIL_FEE, deadline_utc=M.add_hours(world.clock.now, 30)))
    world.market = _restart_rail(world, path)
    before = (len(world.ledger.entries), dict(world.market._job_lanes), json.dumps(world.market._desk_posts, sort_keys=True),
              sorted(world.market._review_due), json.dumps(_desk(path), sort_keys=True))
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "rf-q", 2, rail=M.RAIL_FEE, deadline_utc=M.add_hours(world.clock.now, 30)))
    after = (len(world.ledger.entries), dict(world.market._job_lanes), json.dumps(world.market._desk_posts, sort_keys=True),
             sorted(world.market._review_due), json.dumps(_desk(path), sort_keys=True))
    assert before == after and "rf-q" not in world.market._jobs


# ------------------------------------------------------------------ L: safe Lows (gaps and guards)

def test_fix13_l_a_live_retry_of_a_staged_settle_whose_outcome_changed_is_refused(tmp_path, monkeypatch):
    """The gap pinned in V12 (review L3 a): the staged-retry refusal had no test."""
    world, path = _fix11_market(tmp_path)
    _staged_plain_settle(world, path, monkeypatch)
    changed = dict(_desk(path)[M.REVIEW_DUE_KEY]["job-p"]["outcome"])
    changed["gross_units"] = changed["gross_units"] + 1
    # FIX-P: the movement this retry would make changes with the outcome (see _outcome_and_movement), so the refusal is
    # the staged-retry check's (previous outcome != this one), not FIX-N's outcome-vs-movement check
    with monkeypatch.context() as patch:
        _outcome_and_movement(patch, world.market, lambda o: dict(changed))
        with pytest.raises(M.MarketError, match="no longer matches the job"):
            world.market.settle("job-p")
    assert world.ledger.job_locked("job-p") is not None


def test_fix13_l2_a_live_retry_refuses_a_separate_plan_hash_that_does_not_match_the_plan(tmp_path, monkeypatch):
    """V12 L2 (review L2 / review): the live retry checked the decision but not the separately kept plan hash, which a
    restart does check. v13 checks both on the live retry too."""
    world, path = _fix11_market(tmp_path)
    _staged_plain_settle(world, path, monkeypatch)
    world.market._review_due["job-p"]["plan_sha256"] = "00" * 32
    with pytest.raises(M.MarketError, match="does not match its hash"):
        world.market.settle("job-p")
    assert world.ledger.job_locked("job-p") is not None


def test_fix13_l2_a_saved_plan_marked_committed_while_its_lock_is_open_is_refused_not_overwritten(tmp_path, monkeypatch):
    world, path = _fix11_market(tmp_path)
    _staged_plain_settle(world, path, monkeypatch)
    world.market._review_due["job-p"]["phase"] = "committed"
    with pytest.raises(M.MarketError, match="committed settlement plan"):
        world.market.settle("job-p")
    assert world.ledger.job_locked("job-p") is not None and world.market._review_due["job-p"]["phase"] == "committed"


def test_fix13_l_an_escrow_id_closed_by_a_settlement_is_refused_after_a_restart(tmp_path):
    """Gap pinned in V12 (review L3 b): has_job for a CLOSED lock after a restart had no test."""
    world, path = _fix11_market(tmp_path)
    _plain_accepted(world, "job-p")
    world.market.settle("job-p")
    world.market = _restart_market(world, path)
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "job-p", 1))
    assert world.ledger.job_locked("job-p") is None


def test_fix13_l_an_id_refused_by_the_id_check_leaves_no_lane_quota_lock_or_write(tmp_path):
    """Gap pinned in V12 (review L3 c): the id check precedes every write; nothing pins it. Pinned here."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-h", 1))
    world.market = _restart_market(world, path)
    before = (len(world.ledger.entries), dict(world.market._job_lanes), json.dumps(world.market._desk_posts, sort_keys=True),
              json.dumps(_desk(path), sort_keys=True))
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "job-h", 1))
    after = (len(world.ledger.entries), dict(world.market._job_lanes), json.dumps(world.market._desk_posts, sort_keys=True),
             json.dumps(_desk(path), sort_keys=True))
    assert before == after


def test_fix13_l_a_lock_deadline_kept_by_a_post_that_could_not_lock_is_dropped_not_kept(tmp_path, monkeypatch):
    """A failed lock must not leave a deadline behind in memory: the next save and the sweep never see a lock that was
    never made."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)

    def no_lock(*args, **kwargs):
        raise E.EscrowError("no lock today")
    monkeypatch.setattr(world.ledger, "lock", no_lock)
    with pytest.raises(M.MarketError, match="could not be locked"):
        world.market.post_job(world.job("ann", "job-x", 1))
    monkeypatch.undo()
    assert "job-x" not in world.market._lock_due and "job-x" not in _desk(path).get(M.LOCK_DUE_KEY, {})
    world.market.post_job(world.job("ann", "job-x", 1))  # the id is free: nothing was locked or kept
    assert world.ledger.job_locked("job-x") is not None


def test_fix13_l_a_live_lock_is_never_refunded_by_the_sweep_while_its_job_is_in_memory(tmp_path):
    """A job live in memory is settled by its own paths; the orphan sweep skips it (no refund from the sweep)."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-m", 1, deadline_utc=deadline))
    world.clock.now = M.add_hours(deadline, M.ORPHAN_LOCK_GRACE_HOURS + 1)
    world.market._refund_orphan_locks(world.clock.now)
    assert all(row["job_id"] != "job-m" for row in world.market._recovered)
    assert world.ledger.job_locked("job-m") is not None


# ---------------------------------------------------------------- DEFS r14 (V13 audits: H1 durable life, M ledger durability, M legacy state, M2 horizon, Lows)
#
# The 13 regression groups of the review V13 audit (G1 .. G13) and a review's M2 overflow. A test marked MUST-FAIL fails
# on the v13 code; a test marked GUARD pins a behaviour that v13 already had and v14 must keep (evidence:
# evid-r14-mustfail-on-v13code.log: 32 of the 33 fail on v13, each group has at least one; the one that passes is G7).

import os  # noqa: E402
import shutil  # noqa: E402


def _short_job(world, job_id="job-d", poster="ann", supplier="bob", hours=30, check=M.CHECK_JUDGES):
    """An open payer job with a short window (a direct award), awarded to the supplier. Returns its deadline.
    FIX-L: judges-checked by default (the DEFS no-mark / verdict-window flow; see _delivered)."""
    world.fund(poster, 10)
    deadline = M.add_hours(world.clock.now, hours)
    world.market.post_job(world.job(poster, job_id, 2, deadline_utc=deadline, check=check))
    world.market.bid(world.bid(supplier, job_id))
    world.award_to(poster, job_id, supplier)
    return deadline


def _money(world):
    out = {name: world.ledger.balance(E.party(world.addr(name)), "TAO") for name in ("ann", "bob", "cy", "dee")}
    out.update({account: world.ledger.balance(account, "TAO") for account in (E.TREASURY_SEED, E.TREASURY_TAX)})
    return out


def _pair(tmp_path, steps):
    """The same steps in a world that keeps running (live) and in one that restarts after them (rest)."""
    live = make_world()
    live.market = _restart_market(live, str(tmp_path / "live.json"))
    steps(live)
    rest = make_world()
    path = str(tmp_path / "rest.json")
    rest.market = _restart_market(rest, path)
    steps(rest)
    rest.market = _restart_market(rest, path)  # restart: no job is in memory any more
    return live, rest, path


def _incident_kinds(world):
    return sorted((i.kind, i.job_id) for i in world.market.incidents())


def _refunds(world):
    return sum(1 for entry in world.ledger.entries if entry.kind == E.KIND_REFUND)


def _lock_record(path, job_id):
    return _desk(path)[M.LOCK_DUE_KEY][job_id]


def _disk_world(tmp_path):
    """A world whose escrow ledger is BOUND to a file (every entry is on disk before its call returns) and whose
    marketplace keeps its Desk file: both are read again independently, as after a process death."""
    world = make_world()
    ledger_path, desk_path = str(tmp_path / "ledger.json"), str(tmp_path / "desk.json")
    world.ledger.persist_to(ledger_path)
    world.market = _restart_market(world, desk_path)
    return world, desk_path, ledger_path


def _cold_restart(world, desk_path, ledger_path):
    """Process death: the ledger is read again from ITS OWN file, the marketplace from the Desk file."""
    world.ledger = E.EscrowLedger.load(ledger_path, world.oracle, world.clock, durable=True)
    world.market = _restart_market(world, desk_path)
    return world


def _disk_full(monkeypatch):
    def full(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(M.os, "replace", full)


# ------------------------------------------------------------------ the lock record carries the job's life

def test_fix14_h1_the_lock_record_carries_the_delivery_and_its_default_decision_before_any_money_step(tmp_path):
    """MUST-FAIL. deliver() writes the supplier, the delivery, its time, the end of the customer's window and the default
    decision into the lock record, bound by the record's hash (v13 wrote nothing at a delivery)."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2, check=M.CHECK_JUDGES))  # FIX-L: the judges' verdict window
    posted = _lock_record(path, "job-1")
    assert set(posted) == {"job_id", "deadline_utc", "payer", "job_sha256", "life", "sha256"} and posted["life"] is None
    assert posted["job_sha256"] == world.market._jobs["job-1"].sha256 and posted["sha256"] == M.lock_life_sha256(posted)
    world.market.bid(world.bid("bob", "job-1"))
    world.award_to("ann", "job-1", "bob")
    assert _lock_record(path, "job-1")["life"] is None  # an award is not a delivery
    world.market.deliver(world.delivery("bob", "job-1"))
    record = _lock_record(path, "job-1")
    life = record["life"]
    assert life["state"] == M.LIFE_DELIVERED and life["supplier"] == world.addr("bob")
    assert life["delivered_utc"] == world.clock.now and life["window_end_utc"] == M.add_hours(world.clock.now, 72)
    assert life["silence"] is True and life["decided"] is False and life["verdict_missing"] is True
    assert life["due_utc"] == M.add_hours(world.clock.now, 72 + DEF.VERDICT_DUE_HOURS)
    assert life["plan_entry"]["outcome"] == {"kind": "settle", "supplier": world.addr("bob"), "gross_units": 2 * TAO,
                                             "tax_bp": world.params.job_tax_bp}
    assert record["sha256"] == M.lock_life_sha256(record)
    assert len(world.ledger.entries) == 2  # the deposit and the lock: nothing has moved
    report = world.market.daily_report()  # the operator sees what the sweep would do with each open lock, and when
    assert report["lock_records"] == 1 and report["lock_life"] == [
        {"job_id": "job-1", "payer": "escrow", "deadline_utc": record["deadline_utc"], "state": M.LIFE_DELIVERED,
         "due_utc": life["due_utc"], "decided": False, "outcome": "settle"}]
    assert report["ledger_durable"] is False and report["desk_schema"] is None and report["desk_flush_owed"] is False


def test_fix14_h1_each_step_of_the_life_is_written_before_it_stands(tmp_path):
    """MUST-FAIL. The signed full acceptance, the ordinary mark and both keys reach the Desk file with the step."""
    world, path = _fix11_market(tmp_path)
    _delivered(world, check=M.CHECK_JUDGES)
    world.market.accept(world.acceptance("ann", "job-1"))
    life = _lock_record(path, "job-1")["life"]
    assert life["accept_bp"] == M.BP and life["share_how"] == DEF.HOW_SIGNED and life["key_utc"] == world.clock.now
    assert life["silence"] is False and life["decided"] is False
    assert life["due_utc"] == M.add_hours(world.clock.now, DEF.VERDICT_DUE_HOURS)
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    life = _lock_record(path, "job-1")["life"]
    assert life["quality_bp"] == 9000 and life["decided"] is True and life["verdict_missing"] is False
    assert life["plan_entry"]["decided"] is True and len(life["plan_entry"]["plan"]["records"]) == 1
    assert M.REVIEW_DUE_KEY not in _desk(path)  # no review, and nothing staged yet: the lock record alone holds it


def test_fix14_h1_a_step_whose_write_fails_is_refused_and_changes_nothing(tmp_path, monkeypatch):
    """MUST-FAIL. A delivery, a full acceptance and an ordinary mark whose Desk write fails are refused: the job, the
    journal and the file are as they were (v13 took them with nothing durable)."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 2, check=M.CHECK_JUDGES))
    world.market.bid(world.bid("bob", "job-1"))
    world.award_to("ann", "job-1", "bob")
    job = world.market._jobs["job-1"]
    steps = [
        (lambda: world.market.deliver(world.delivery("bob", "job-1")), lambda: (job.status, job.delivered_utc)),
        (lambda: world.market.accept(world.acceptance("ann", "job-1")), lambda: (job.status, job.accept_bp, job.key_utc)),
        (lambda: world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H), lambda: (job.status, job.quality_bp)),
    ]
    for step, state in steps:
        before = (state(), _desk(path), len(world.market.journal()))
        with monkeypatch.context() as patch:
            _disk_full(patch)
            with pytest.raises(M.MarketError, match="cannot be written") as refused:
                step()
        assert not isinstance(refused.value, M.DeskFlushError)
        assert (state(), _desk(path), len(world.market.journal())) == before
        step()  # the same step is taken once the file can be written
    assert world.market.status("job-1") == M.STATUS_ACCEPTED
    assert _lock_record(path, "job-1")["life"]["decided"] is True


def test_fix14_h1_a_delivery_whose_flush_is_owed_stands_and_is_in_the_file(tmp_path, monkeypatch):
    """MUST-FAIL (G8: Desk save before the directory flush). The file holds the delivery, so the delivery stands
    (applied = True) and a restart pays it by the silence rule."""
    world, path = _fix11_market(tmp_path)
    _short_job(world, "job-1")
    _dir_flush_fails(monkeypatch, fail=lambda n: n == 1)
    with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.deliver(world.delivery("bob", "job-1"))
    assert _lock_record(path, "job-1")["life"]["state"] == M.LIFE_DELIVERED  # the file holds the delivery
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    delivered = world.clock.now
    world.market = _restart_market(world, path)  # the delivery stands: the restart pays it by the silence rule
    world.clock.now = M.add_hours(delivered, 72 + DEF.VERDICT_DUE_HOURS)
    assert "job-1" in world.market.tick()["recovered"]
    assert world.ledger.balance(E.party(world.addr("bob")), "TAO") > 0


# ------------------------------------------------------------------ G1 .. G5: a delivered payer job after a restart

def test_fix14_g1_a_delivery_at_the_deadline_is_not_refunded_after_a_restart(tmp_path):
    """MUST-FAIL (review H1 / review H1 / review M1 / review M1 / review M-1). v13 refunded the payer at deadline + 24 h,
    47 h before silence even turned. The customer's window stays open for its full 72 h after the delivery."""
    world, path = _fix11_market(tmp_path)
    deadline = _short_job(world, "job-1")
    world.clock.now = deadline
    world.market.deliver(world.delivery("bob", "job-1"))
    ann = world.ledger.balance(E.party(world.addr("ann")), "TAO")
    world.market = _restart_market(world, path)
    for hours in (25, 71, 72, 95):  # past the old grace; inside the window; silence turned; the verdict window
        world.clock.now = M.add_hours(deadline, hours)
        assert world.market.tick()["recovered"] == []
        assert world.ledger.job_locked("job-1") is not None
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == ann and _refunds(world) == 0
    assert world.market.overdue_errors() == []
    world.market = _restart_market(world, path)  # a second restart inside the windows changes nothing
    world.clock.now = M.add_hours(deadline, 96)
    assert world.market.tick()["recovered"] == ["job-1"]
    assert world.ledger.balance(E.party(world.addr("bob")), "TAO") > 0 and _refunds(world) == 0
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == ann  # paid from the lock, nothing came back


def test_fix14_g2_silence_after_a_restart_pays_the_supplier_at_the_live_due_time_with_no_credit(tmp_path):
    """MUST-FAIL. Payer silence is acceptance (J1): after delivery + 72 h + the 24 h verdict window the supplier is paid
    the whole award with no credit (verdict_missing), exactly as the uninterrupted run; never an orphan refund."""
    def steps(world):
        _delivered(world)
    live, rest, path = _pair(tmp_path, steps)
    due = M.add_hours(live.clock.now, 72 + DEF.VERDICT_DUE_HOURS)
    live.clock.now = rest.clock.now = M.add_hours(due, -1)
    assert live.market.tick()["overdue"] == [] and rest.market.tick()["recovered"] == []
    live.clock.now = rest.clock.now = due
    assert live.market.tick()["overdue"] == ["job-1"]
    assert rest.market.tick()["recovered"] == ["job-1"]
    _same_shape(live, rest)
    assert _money(rest) == _money(live) and _incident_kinds(rest) == _incident_kinds(live) == []
    record = _settle_records(rest)[0]
    assert record["share_how"] == DEF.HOW_SILENCE and record["verdict_missing"] is True and record["quality_bp"] is None
    assert rest.market.settled_jobs()[0].credit_bp == 0
    row = rest.market.daily_report()["recovered"][0]
    assert row["outcome"] == "settle" and row["verdict_missing"] is True and row["supplier"] == rest.addr("bob")
    assert _refunds(rest) == 0 and M.LOCK_DUE_KEY not in _desk(path)
    assert rest.market.tick()["recovered"] == [] and _money(rest) == _money(live)  # once only


def test_fix14_g3_a_signed_full_acceptance_survives_a_restart_and_is_paid_once(tmp_path):
    """MUST-FAIL. The customer's signed key and its time are durable: the job closes at key + 24 h as live."""
    def steps(world):
        _delivered(world)
        world.clock.now = M.add_hours(world.clock.now, 5)
        world.market.accept(world.acceptance("ann", "job-1"))
    live, rest, path = _pair(tmp_path, steps)
    key = live.clock.now
    live.clock.now = rest.clock.now = M.add_hours(key, DEF.VERDICT_DUE_HOURS - 1)
    assert rest.market.tick()["recovered"] == [] and rest.ledger.job_locked("job-1") is not None
    live.clock.now = rest.clock.now = M.add_hours(key, DEF.VERDICT_DUE_HOURS)
    assert live.market.tick()["overdue"] == ["job-1"] and rest.market.tick()["recovered"] == ["job-1"]
    _same_shape(live, rest)
    assert _settle_records(rest)[0]["share_how"] == DEF.HOW_SIGNED
    assert _money(rest) == _money(live) and _refunds(rest) == 0
    rest.clock.now = "2026-12-25T00:00:00Z"
    assert rest.market.tick()["recovered"] == [] and _money(rest) == _money(live)


def test_fix14_g4_both_keys_turned_before_a_restart_settle_at_once_as_decided(tmp_path):
    """MUST-FAIL. Both keys in, settle() not yet called: v13 kept nothing and later refunded the payer. v14 finishes
    the decided settle from the lock record: the same signed record, money and credit as the live settle."""
    live, rest, path = _pair(tmp_path, _plain_accepted)
    assert live.market.settle("job-p") is not None
    assert rest.market.tick()["recovered"] == ["job-p"]
    _same_shape(live, rest)
    assert _money(rest) == _money(live) and _refunds(rest) == 0
    assert rest.market.settled_jobs()[0].credit_bp == M.BP and rest.market.settled_jobs()[0].quality_bp == 9000
    assert [item["kind"] for item in rest.market.outbox()] == [M.OUTBOX_SETTLEMENT]
    assert M.LOCK_DUE_KEY not in _desk(path) and M.REVIEW_DUE_KEY not in _desk(path)
    assert rest.market.tick()["recovered"] == [] and _money(rest) == _money(live)


def test_fix14_g5_an_ordinary_mark_before_the_customers_key_waits_for_silence_then_settles_as_live(tmp_path):
    """MUST-FAIL. The mark is durable; silence turns the key at the end of the window; no premature refund."""
    def steps(world):
        _delivered(world, check=M.CHECK_JUDGES)
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    live, rest, path = _pair(tmp_path, steps)
    window_end = M.add_hours(live.clock.now, 72)
    rest.clock.now = "2026-11-15T23:59:59Z"
    assert rest.market.tick()["recovered"] == [] and rest.ledger.job_locked("job-1") is not None
    live.clock.now = rest.clock.now = window_end
    assert live.market.auto_accept() == ["job-1"] and live.market.settle("job-1") is not None
    assert rest.market.tick()["recovered"] == ["job-1"]
    _same_shape(live, rest)
    record = _settle_records(rest)[0]
    assert record["share_how"] == DEF.HOW_SILENCE and record["quality_bp"] == 9000 and "verdict_missing" not in record
    assert _money(rest) == _money(live) and _refunds(rest) == 0


# ------------------------------------------------------------------ G6: seeded tasks, reviews, the ineligible requester

def test_fix14_g6_a_seeded_delivery_with_no_mark_goes_back_to_the_treasury_only_after_the_requesters_window(tmp_path):
    """MUST-FAIL. A seeded task pays only on a mark (live: refund at key + 24 h). After a restart the Treasury refund
    waits for 24 h after the LATER of the deadline and the end of the requester's window; v13 refunded at deadline + 24 h."""
    world, path = _fix11_market(tmp_path)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    deadline = M.add_hours(world.clock.now, 48)
    world.market.post_job(world.seed_job("seed-1", 1, deadline_utc=deadline))
    world.market.bid(world.bid("cy", "seed-1"))
    world.award_to("desk", "seed-1", "cy")
    world.clock.now = deadline
    world.market.deliver(world.delivery("cy", "seed-1"))
    assert _lock_record(path, "seed-1")["life"]["plan_entry"] is None  # no mark: nothing to pay, only the refund
    seed = world.ledger.balance(E.TREASURY_SEED, "TAO")
    world.market = _restart_market(world, path)
    for hours in (25, 72, 96):
        world.clock.now = M.add_hours(deadline, hours)
        assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("seed-1") is not None
    world.clock.now = M.add_hours(deadline, 97)
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == seed + 1 * TAO and world.market.incidents() == []
    row = world.market.daily_report()["recovered"][0]
    assert row["outcome"] == "refund" and row["verdict_missing"] is True
    assert world.ledger.balance(E.party(world.addr("cy")), "TAO") == 0


def test_fix14_g6_a_marked_seeded_split_is_paid_by_silence_after_a_restart_as_live(tmp_path):
    """MUST-FAIL. Lead and co-result marked, the requester silent: at the end of the window the seeded split is paid
    as the live settle pays it (the same payouts, marks and credit)."""
    def steps(world):
        job, others = _seed_split_job(world, "seed-1")
        world.market.seed_codeliver(world.delivery(others[0], "seed-1"))
        world.market.seed_coverdict("seed-1", world.addr(others[0]), 9500, H)
        world.market.verdict("seed-1", 9000, M.METHOD_JUDGES, H)
    live, rest, path = _pair(tmp_path, steps)
    life = _lock_record(path, "seed-1")["life"]  # the co-result and its mark were written into the record
    assert life["silence"] is True and life["plan_entry"]["outcome"]["kind"] == "split"
    assert len(life["plan_entry"]["plan"]["records"]) == 2
    window_end = M.add_hours(live.clock.now, 72)
    rest.clock.now = M.add_hours(window_end, -1)
    assert rest.market.tick()["recovered"] == []
    live.clock.now = rest.clock.now = window_end
    assert live.market.auto_accept() == ["seed-1"] and live.market.settle("seed-1") is not None
    assert rest.market.tick()["recovered"] == ["seed-1"]

    def rows(world):
        return sorted((s.gross_units, s.quality_bp, s.credit_bp) for s in world.market.settled_jobs())
    assert rows(rest) == rows(live) and len(rows(rest)) == 2
    assert rest.ledger.balance(E.TREASURY_SEED, "TAO") == live.ledger.balance(E.TREASURY_SEED, "TAO")
    assert _incident_kinds(rest) == _incident_kinds(live)


def test_fix14_g6_a_requester_who_became_a_member_is_refunded_at_the_end_of_the_window_after_a_restart(tmp_path):
    """MUST-FAIL. J2 (fix4 review M5) as live: silence cannot turn an ineligible requester's key; the Treasury's lock goes
    back at the end of the window and the task is listed in the daily report.
    DEFS r15 (an owner ruling): restated. The requester joins BEFORE the last event of the window (the mark), so the
    record's last snapshot says "member"; the recovery decides from that snapshot. (r14 let it join after the
    restart and asked the member list of the restart: an owner ruling forbids that read.)"""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    members = world.market._members

    class Joined:  # the requester joins after the delivery, before the mark
        def __contains__(self, address):
            return address == world.addr("requester") or address in members

        def __iter__(self):
            return iter(members)

        def __getattr__(self, name):
            return getattr(members, name)

    world.market._members = Joined()
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    delivered = world.market._jobs["seed-1"].delivered_utc
    seed = world.ledger.balance(E.TREASURY_SEED, "TAO")
    world.market = _restart_market(world, path)
    world.market._members = Joined()
    world.clock.now = M.add_hours(delivered, 71)
    assert world.market.tick()["recovered"] == []
    world.clock.now = M.add_hours(delivered, 72)
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == seed + 1 * TAO and world.market.settled_jobs() == []
    assert world.market.daily_report()["requester_refunds"] == ["seed-1"]


def test_fix14_g6_a_job_in_review_is_left_to_its_review_deadline_and_never_closed_by_the_delivery_default(tmp_path):
    """MUST-FAIL. A refusal or part acceptance voids the silence default in the SAME write. FIX-F (owner rulings
    an owner ruling QA; supersede B3 an owner ruling on Rail E): a part acceptance is a dispute: at its review deadline with no
    verdict nothing moves, live and after a restart alike, and it is held for a person. With the review deadline gone
    from the file the lock is HELD and reported; v13 refunded it as an orphan."""
    def steps(world):
        _delivered(world)
        world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    live, rest, path = _pair(tmp_path, steps)
    record = _lock_record(path, "job-1")
    assert record["life"]["state"] == M.LIFE_REVIEW and record["life"]["plan_entry"] is None
    assert record["sha256"] == M.lock_life_sha256(record)
    due = _desk(path)[M.REVIEW_DUE_KEY]["job-1"]["due_utc"]
    live.clock.now = rest.clock.now = due
    money = (_money(live), _money(rest))
    assert live.market.tick()["overdue"] == [] and rest.market.tick()["recovered"] == []
    assert (_money(live), _money(rest)) == money and _money(rest) == _money(live)  # nothing moved on either side
    assert live.ledger.job_locked("job-1") is not None and rest.ledger.job_locked("job-1") is not None
    assert "job-1" in _held_for_a_person(live.market) and "job-1" in _held_for_a_person(rest.market)
    # the damaged file: the review deadline is gone, the lock record still says "review"
    other = make_world()
    path2 = str(tmp_path / "other.json")
    other.market = _restart_market(other, path2)
    steps(other)
    data = _desk(path2)
    del data[M.REVIEW_DUE_KEY]
    _write_desk(path2, data)
    other.market = _restart_market(other, path2)
    other.clock.now = "2026-12-25T00:00:00Z"
    assert other.market.tick()["recovered"] == []
    assert other.ledger.job_locked("job-1") is not None and _refunds(other) == 0
    assert any("in review but no review deadline is kept" in error for _job, _utc, error in other.market.overdue_errors())


def test_fix14_g6_the_review_paths_close_after_a_restart_exactly_as_live_with_the_lock_record_in_place(tmp_path):
    """GUARD for the money (review test 6: the matrix; v13 already closed these so; only the line that reads the r14
    lock record fails on v13). A refusal with no verdict (Q3), a dispute decided by the panel, a seeded refusal
    with its ordinary review mark and no appeal (the appeal timeout), an upheld and a rejected appeal (an owner ruling: after
    the ordinary mark): the review deadline owns each of these locks. Live and restarted worlds end with the same
    money, incidents and signed settlements; the sweep's delivery default never touches one of them."""
    def refusal(world):
        _delivered(world)
        world.market.accept(world.acceptance("ann", "job-1", 0))

    def dispute_decided(world):
        _delivered(world)
        world.market.dispute(world.dispute_record("bob", "job-1"))
        world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)

    def appeal_timeout(world):
        _seed_refused(world)
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)  # the ordinary review mark (an owner ruling)

    def appeal(upheld):
        def steps(world):
            appeal_timeout(world)
            world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(world, "seed-1", _appeal(upheld)))
        return steps

    def shape(world):
        return [(r["gross_units"], r.get("quality_bp"), r["share_how"], r.get("appeal_upheld"), r.get("verdict_missing"))
                for r in _settle_records(world)]

    cases = [("refusal", refusal, "job-1", True), ("dispute", dispute_decided, "job-1", False),
             ("timeout", appeal_timeout, "seed-1", True), ("upheld", appeal(3), "seed-1", False),
             ("rejected", appeal(2), "seed-1", False)]
    for name, steps, job_id, at_due in cases:
        folder = tmp_path / name
        folder.mkdir()
        live, rest, path = _pair(folder, steps)
        assert _lock_record(path, job_id)["life"]["state"] == M.LIFE_REVIEW, name
        if at_due:
            live.clock.now = rest.clock.now = _desk(path)[M.REVIEW_DUE_KEY][job_id]["due_utc"]
            assert live.market.tick()["overdue"] == [job_id], name
        else:
            live.market.settle(job_id)
        assert rest.market.tick()["recovered"] == [job_id], name
        assert _money(rest) == _money(live), name
        assert _incident_kinds(rest) == _incident_kinds(live) and shape(rest) == shape(live), name
        assert rest.ledger.job_locked(job_id) is None and M.LOCK_DUE_KEY not in _desk(path), name
        assert all(row["outcome"] != "orphan-refund" for row in rest.market.daily_report()["recovered"]), name
        assert rest.market.tick()["recovered"] == [] and _money(rest) == _money(live), name


# ------------------------------------------------------------------ G7: the true orphans

def test_fix14_g7_an_awarded_job_that_was_never_delivered_is_refunded_once_after_its_deadline(tmp_path):
    """GUARD (v13 M1 kept): no delivery record, so the refund after deadline + 24 h is the sweep's own; once only; the
    id stays used. The record says so positively: life is None (never delivered)."""
    world, path = _fix11_market(tmp_path)
    deadline = _short_job(world, "job-1")
    world.market = _restart_market(world, path)
    world.clock.now = M.add_hours(deadline, 24)
    assert world.market.tick()["recovered"] == []
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-1"]
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO and _refunds(world) == 1
    assert world.market.daily_report()["recovered"][0]["outcome"] == "orphan-refund"
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 1
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "job-1", 1, deadline_utc=M.add_hours(world.clock.now, 30)))


# ------------------------------------------------------------------ G8 / G9: the ledger close is on disk first

def test_fix14_m_a_bound_ledger_has_every_entry_on_disk_flushed_before_its_call_returns(tmp_path, monkeypatch):
    """MUST-FAIL (review M2 / review M1 / review M3 / review M1 / review L-3). v13's ledger lived in memory and its save()
    did not flush. A bound ledger writes the entry, flushes the file and its directory, and only then returns."""
    world = make_world()
    path = str(tmp_path / "ledger.json")
    assert world.ledger.durable is False
    files, folders = [], _dir_flush_fails(monkeypatch, fail=lambda n: False)
    real = os.fsync

    def counting(fd):
        files.append(fd)
        return real(fd)
    monkeypatch.setattr(M.os, "fsync", counting)
    world.ledger.persist_to(path)
    assert world.ledger.durable is True and world.ledger.durable_path == path
    before = (len(files), len(folders))
    world.fund("ann", 10)
    entry = world.ledger.lock("job-1", E.party(world.addr("ann")), "TAO", 2 * TAO)
    assert len(files) >= before[0] + 4 and len(folders) >= before[1] + 2  # per entry: the file and its directory
    on_disk = E.EscrowLedger.load(path, world.oracle, world.clock, durable=True)
    assert on_disk.head_hash() == entry.hash and on_disk.job_locked("job-1") == ("TAO", 2 * TAO)
    assert on_disk.open_jobs() == ["job-1"] and on_disk.job_payer("job-1") == E.party(world.addr("ann"))
    on_disk.refund("job-1")
    assert E.EscrowLedger.load(path, world.oracle, world.clock).job_locked("job-1") is None  # no save() was called


def test_fix14_m_save_flushes_the_file_and_its_directory(tmp_path, monkeypatch):
    """MUST-FAIL. EscrowLedger.save() itself is durable now (v13: write + rename, no flush)."""
    world = make_world()
    world.fund("ann", 1)
    folders = _dir_flush_fails(monkeypatch, fail=lambda n: False)
    world.ledger.save(str(tmp_path / "ledger.json"))
    assert len(folders) == 1


def test_fix14_g9_a_ledger_entry_that_cannot_be_written_is_taken_back_and_refused(tmp_path, monkeypatch):
    """MUST-FAIL. No movement stands in memory that is not on disk."""
    world = make_world()
    world.fund("ann", 10)
    world.ledger.persist_to(str(tmp_path / "ledger.json"))
    head, count = world.ledger.head_hash(), len(world.ledger.entries)

    def broken(self, target):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(E.EscrowLedger, "_write", broken)
    with pytest.raises(E.EscrowError, match="could not be written durably"):
        world.ledger.lock("job-1", E.party(world.addr("ann")), "TAO", 2 * TAO)
    assert (world.ledger.head_hash(), len(world.ledger.entries)) == (head, count)
    assert world.ledger.has_job("job-1") is False and world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO
    monkeypatch.undo()
    world.ledger.lock("job-1", E.party(world.addr("ann")), "TAO", 2 * TAO)
    world.ledger.verify()


def test_fix14_g8_the_ledger_close_is_on_disk_before_the_desk_file_drops_the_lock_record(tmp_path, monkeypatch):
    """MUST-FAIL (G8). Both files are watched at every Desk write of the sweep: whenever the Desk file is written
    WITHOUT the lock record, the ledger file on disk already holds the close."""
    import json as _json
    world, desk, ledger = _disk_world(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    world = _cold_restart(world, desk, ledger)
    seen = []
    real = os.replace

    def watching(src, dst):
        if os.fspath(dst) == desk:
            with open(src, encoding="utf-8") as handle:
                kept = "job-o" in _json.load(handle).get(M.LOCK_DUE_KEY, {})
            with open(ledger, encoding="utf-8") as handle:
                closed = any(e["kind"] == E.KIND_REFUND and e["ref"].get("job_id") == "job-o"
                             for e in _json.load(handle)["entries"])
            seen.append((kept, closed))
        return real(src, dst)
    monkeypatch.setattr(M.os, "replace", watching)
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-o"]
    monkeypatch.undo()
    assert (False, True) in seen and (False, False) not in seen
    world = _cold_restart(world, desk, ledger)  # both files read again: closed once, nothing left to do
    assert world.ledger.job_locked("job-o") is None and world.market.untracked_locks() == []
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 1


def test_fix14_g8_a_crash_after_the_durable_close_and_before_the_desk_write_never_pays_twice_and_still_publishes(tmp_path):
    """MUST-FAIL (G8). The close is on disk, the Desk file is the one from before it (process death in between). After
    the restart the lock is closed: nothing moves again, and the settlement of that close is still written (from the
    close itself): the supplier's signed record and scoring row are not lost."""
    world, desk, ledger = _disk_world(tmp_path)
    _delivered(world)
    delivered = world.clock.now
    world = _cold_restart(world, desk, ledger)
    shutil.copy(desk, desk + ".before")
    world.clock.now = M.add_hours(delivered, 72 + DEF.VERDICT_DUE_HOURS)
    assert world.market.tick()["recovered"] == ["job-1"]
    entries, money = len(world.ledger.entries), _money(world)
    first = world.market.outbox()
    shutil.copy(desk + ".before", desk)  # the Desk writes of that tick never reached the disk
    world = _cold_restart(world, desk, ledger)
    assert world.ledger.job_locked("job-1") is None and len(world.ledger.entries) == entries
    assert world.market.tick()["recovered"] == ["job-1"]
    assert len(world.ledger.entries) == entries and _money(world) == money  # no second movement
    again = world.market.outbox()
    assert [item["key"] for item in again] == [item["key"] for item in first] and len(again) == 1
    assert again[0]["settled"] == first[0]["settled"]  # the same scoring row, from the same close
    assert world.market.daily_report()["recovered"][0]["outcome"] == "already-closed"
    assert M.LOCK_DUE_KEY not in _desk(desk)
    assert world.market.tick()["recovered"] == [] and len(world.market.outbox()) == 1


def test_fix14_g9_a_ledger_write_failure_keeps_the_recovery_record_and_the_next_run_closes_once(tmp_path, monkeypatch):
    """MUST-FAIL (G9). The ledger file cannot be written at the due time: nothing moves, the lock record stays in the
    Desk file, no half-made entry is left behind, and the next run closes the lock once with one output."""
    world, desk, ledger = _disk_world(tmp_path)
    _delivered(world)
    delivered = world.clock.now
    world = _cold_restart(world, desk, ledger)
    world.clock.now = M.add_hours(delivered, 72 + DEF.VERDICT_DUE_HOURS)
    entries = len(world.ledger.entries)

    def broken(self, target):
        raise OSError(5, "Input/output error")
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "_write", broken)
        assert world.market.tick()["recovered"] == []
    assert len(world.ledger.entries) == entries and world.ledger.job_locked("job-1") is not None
    assert "job-1" not in world.market._review_due and world.market.outbox() == []
    assert _lock_record(desk, "job-1")["life"]["state"] == M.LIFE_DELIVERED
    assert any(job == "job-1" and "written durably" in error for job, _utc, error in world.market.overdue_errors())
    assert world.market.tick()["recovered"] == ["job-1"]
    assert len(world.ledger.entries) == entries + 1 and len(world.market.outbox()) == 1
    assert world.market.overdue_errors() == [] and world.market.tick()["recovered"] == []


def test_fix14_m_an_open_lock_with_no_record_is_found_at_start_never_moved_and_named_by_the_migration(tmp_path):
    """MUST-FAIL (start-up reconciliation). The Desk file forgot a lock's record while the ledger still holds the
    lock (the v13 crash window). v13 never visited it again. v14 lists it at start, moves nothing on a guess, and the
    migration gives it its record: then the never-delivered rule closes it once."""
    world, desk, ledger = _disk_world(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    data = _desk(desk)
    del data[M.LOCK_DUE_KEY]
    _write_desk(desk, data)
    world = _cold_restart(world, desk, ledger)
    assert [row["job_id"] for row in world.market.untracked_locks()] == ["job-o"]
    assert world.market.daily_report()["untracked_locks"][0]["payer"] == "escrow"
    assert any("no recovery record: job-o" in text for text in world.market.activation_problems())
    world.clock.now = "2026-12-25T00:00:00Z"
    assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("job-o") is not None
    world.market.migrate_legacy_desk(open_locks={"job-o": {"deadline_utc": deadline, "never_delivered": True}})
    assert world.market.untracked_locks() == [] and world.market.activation_problems() == []
    assert world.market.tick()["recovered"] == ["job-o"]
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO and _refunds(world) == 1


def test_fix14_m_an_open_lock_found_with_no_record_after_the_migration_is_reconciled_by_the_same_checks(tmp_path):
    """MUST-FAIL. The migration is one shot; a lock that a later start finds with no record (the Desk file was put back
    from a copy) is held, and gets its record through reconcile_open_locks: the same attestation, fail closed."""
    world, desk, ledger = _disk_world(tmp_path)
    world.market.migrate_legacy_desk()  # attested: no history
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    for job_id in ("job-k", "job-o"):
        world.market.post_job(world.job("ann", job_id, 1, deadline_utc=deadline))
    data = _desk(desk)
    del data[M.LOCK_DUE_KEY]["job-o"]
    _write_desk(desk, data)
    world = _cold_restart(world, desk, ledger)
    assert [row["job_id"] for row in world.market.untracked_locks()] == ["job-o"]
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-k"] and world.ledger.job_locked("job-o") is not None
    named = {"job-o": {"deadline_utc": deadline, "never_delivered": True}}
    with pytest.raises(M.MarketError, match="one shot"):
        world.market.migrate_legacy_desk(open_locks=named)
    with pytest.raises(M.MarketError, match="does not name: job-o"):
        world.market.reconcile_open_locks({"job-zz": named["job-o"]})
    with pytest.raises(M.MarketError, match="not open locks"):
        world.market.reconcile_open_locks(dict(named, **{"job-k": named["job-o"]}))
    assert world.ledger.job_locked("job-o") is not None and "job-o" not in world.market._lock_due
    assert world.market.reconcile_open_locks(named) == ["job-o"]
    assert _lock_record(desk, "job-o")["life"] is None and world.market.untracked_locks() == []
    assert world.market.tick()["recovered"] == ["job-o"] and _refunds(world) == 2
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO


# ------------------------------------------------------------------ G10: the one-shot migration of an older Desk file

def _v12_desk(tmp_path, monkeypatch):
    """A Desk file as v12 wrote it, with a history: an open lock never delivered (job-a), a delivered job with no
    saved decision (job-1), a staged settle (job-p), a closed lock with its output still queued (job-c). The Rail F
    job rf-1 and its fee claim are history that this file never knew."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-a", 1, deadline_utc=deadline))
    _delivered(world, "job-1")
    _plain_accepted(world, "job-c")
    world.market.settle("job-c")
    _staged_plain_settle(world, path, monkeypatch)
    data = _desk(path)
    assert set(data[M.LOCK_DUE_KEY]) == {"job-a", "job-1", "job-p"} and len(data[M.OUTBOX_KEY]) == 1
    del data[M.LOCK_DUE_KEY]  # v12 kept no lock records and no retired Rail F ids
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    return world, path, deadline


def test_fix14_g10_the_migration_of_a_v12_desk_file_is_fail_closed_one_shot_and_keeps_all_history(tmp_path, monkeypatch):
    """MUST-FAIL (review M3 / review M2 / review M2 / review L-4 / review L1)."""
    world, path, deadline = _v12_desk(tmp_path, monkeypatch)
    assert [row["job_id"] for row in world.market.untracked_locks()] == ["job-1", "job-a"]  # job-p: its staged review
    assert world.market.daily_report()["desk_schema"] is None
    good = dict(retired_rail_f_ids=["rf-1"], fee_job_ids=["rf-1"],
                open_locks={"job-a": {"deadline_utc": deadline, "never_delivered": True},
                            "job-1": {"deadline_utc": "2026-11-20T00:00:00Z", "never_delivered": False}})
    before = _desk(path)
    refusals = [
        (dict(good, open_locks={"job-a": good["open_locks"]["job-a"]}), "does not name: job-1"),
        (dict(good, open_locks=dict(good["open_locks"], **{"job-c": good["open_locks"]["job-a"]})), "not open locks"),
        (dict(good, fee_job_ids=["rf-1", "rf-2"]), "not retired: rf-2"),
        (dict(good, retired_rail_f_ids=["rf-1", "job-c"]), "conflict: job-c"),
        (dict(good, retired_rail_f_ids=["rf-1", "rf-1"]), "twice"),
        (dict(good, retired_rail_f_ids=["rf 1"]), "malformed"),
        (dict(good, open_locks={"job-a": {"deadline_utc": deadline}, "job-1": good["open_locks"]["job-1"]}), "exactly"),
        (dict(retired_rail_f_ids=[], fee_job_ids=[], open_locks={}), "does not name"),  # no "virgin" claim over open locks
    ]
    for inputs, why in refusals:
        with pytest.raises(M.MarketError, match=why):
            world.market.migrate_legacy_desk(**inputs)
        assert _desk(path) == before and world.market._desk_schema is None and world.market._retired_rail_f == set()
    done = world.market.migrate_legacy_desk(**good)
    assert done["already"] is False and done["version"] == M.DESK_SCHEMA_VERSION and done["locks"] == 2
    after = _desk(path)
    assert after[M.RETIRED_RAIL_F_KEY] == ["rf-1"] and after[M.DESK_SCHEMA_KEY]["attest_sha256"] == done["attest_sha256"]
    assert after[M.OUTBOX_KEY] == before[M.OUTBOX_KEY] and after[M.REVIEW_DUE_KEY] == before[M.REVIEW_DUE_KEY]
    assert after[M.LOCK_DUE_KEY]["job-a"]["life"] is None and after[M.LOCK_DUE_KEY]["job-1"]["life"] == {"state": M.LIFE_HELD}
    # one shot: the same inputs change nothing; other inputs are refused; also after a restart
    assert world.market.migrate_legacy_desk(**good)["already"] is True and _desk(path) == after
    world.market = _restart_market(world, path)
    assert world.market.migrate_legacy_desk(**good)["already"] is True and _desk(path) == after
    with pytest.raises(M.MarketError, match="one shot"):
        world.market.migrate_legacy_desk(**dict(good, retired_rail_f_ids=["rf-1", "rf-9"]))
    assert world.market.untracked_locks() == [] and world.market.held_locks() == ["job-1"]
    # the historical Rail F id is refused on the escrow rail too (one id space)
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "rf-1", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    world.clock.now = "2026-12-25T00:00:00Z"
    out = world.market.tick()
    assert sorted(out["recovered"]) == ["job-a", "job-p"]  # never delivered: refunded; staged: finished as decided
    assert world.ledger.job_locked("job-1") is not None  # held: no sweep moves it
    assert world.market.daily_report()["held_locks"] == ["job-1"]
    outcomes = {row["job_id"]: row["outcome"] for row in world.market.daily_report()["recovered"]}
    assert outcomes == {"job-a": "orphan-refund", "job-p": "settle"}
    assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("job-1") is not None


def test_fix14_g10_a_live_marketplace_takes_no_job_until_its_history_is_attested_and_its_ledger_is_durable(tmp_path):
    """MUST-FAIL. A new or empty Desk file proves nothing: the live marketplace posts nothing until the operator has
    attested the history (also when it is empty) and the ledger is bound to a file.
    FIX-Y5 (an owner ruling: ONE book of record with ONE writer = the escrow ledger's own file): the live start
    needs ledger_path (v15 S1c) and binds the ledger to THAT file itself (EscrowLedger.persist_to: the ledger writes it,
    the marketplace never does), so the ledger is durable before any job can be posted - by the start, not by a later
    operator call. Kept: no job before the history is attested; the ledger is durable (at the file the marketplace
    names, holding its book) before the first job; a second copy of the book (another ledger_path) does not start."""
    world = make_world()
    # defs r18l (an owner ruling): a live start takes only the repo's own file, test-615.json unchanged: subnet
    # 615, its Council signer; the category decision and the jobs of the live part are written for subnet 615
    kw = dict(netuid=615, params=world.params, members=world.members, ledger=world.ledger,
              oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
              seed_at_close=lambda job_id, utc: b"\x07" * 32, funding_edges_of=lambda utc: [],
              judge_ledger=_ledger(), seeded_avg_judge_cost_microusd=1000,
              category_decision=_decision(world, DEF.CATEGORIES, netuid=615),
              category_signer=world.addr("registry"), desk_counter_path=str(tmp_path / "desk.json"), live=True,
              outbox_sink=lambda item: True,
              # defs r18e (an owner ruling): live mode and a named network do not start without the Council signer. It
              # is given (here and in named_market below), so that the start succeeds and what is refused is the
              # first job: the gate this test is about (history not attested, ledger not durable)
              held_lock_signer=_shipped_signer(),
              # FIX-A (release merge 27 Nov): the merged live start also needs the judges' journal and escrow ledger
              # files (v15 S1c). FIX-Y5 (an owner ruling): ledger_path IS the escrow ledger's own durable file (one writer):
              # the start binds the ledger to it (persist_to), so there is no second, marketplace-written copy any more
              journal_path=str(tmp_path / "journal.jsonl"), ledger_path=str(tmp_path / "ledger-file.json"))
    # defs r18h (an owner ruling): every live marketplace is built from its network file
    # defs r18k (an owner ruling): the marketplace reads that file itself (network_file)
    kw.update(network="test", network_file=_shipped())
    # defs r18l: the NAMED (not live) part below stays on the world's subnet with a temp file (an owner ruling: "tests keep temp
    # files for non-live starts only")
    named_file = _network_path(netuid=world.market._netuid, held_lock_signer=kw["held_lock_signer"])
    # defs r18j (an owner ruling, Q1): while this marketplace lists a structural problem NO entry is taken, a
    # deposit neither; the payer is funded before it is built (the test world's own marketplace is outside the gate)
    world.fund("ann", 10)
    assert world.ledger.durable_path is None  # handed in as a ledger that lives in memory only
    market = M.Marketplace(**kw)
    # FIX-Y5 (an owner ruling): the live start made the ledger durable at the file the marketplace names (the ledger wrote
    # it, holding its whole book) before anything else could happen; only the history gate is left
    ledger_file = tmp_path / "ledger-file.json"
    assert world.ledger.durable_path == str(ledger_file) and world.ledger.durable
    assert json.loads(ledger_file.read_text())["head"] == world.ledger.head_hash()
    problems = market.activation_problems()
    assert any("not migrated or attested" in text for text in problems)
    assert not any("no durable file" in text for text in problems)
    with pytest.raises(M.MarketError, match="takes no job yet"):
        market.post_job(world.job("ann", "job-1", 1, netuid=615))
    assert len(world.ledger.entries) == 1  # refused: nothing locked
    market.migrate_legacy_desk()  # the attestation of an empty history
    assert market.activation_problems() == []
    assert market.post_job(world.job("ann", "job-1", 1, netuid=615)) == "job-1"
    assert json.loads(ledger_file.read_text())["head"] == world.ledger.head_hash()  # the lock is on disk (the ledger's write)
    market.close()  # FIX-A: one marketplace per set of files (judges v15 decision 15): the lock is given back first
    # FIX-Y5 (an owner ruling): a live start naming ANOTHER file for this book (a second copy) does not start, writes nothing
    copy = tmp_path / "ledger-copy.json"
    with pytest.raises(M.MarketStopped, match="one book of record"):
        M.Marketplace(**dict(kw, ledger_path=str(copy)))
    assert not copy.exists() and world.ledger.durable_path == str(ledger_file)
    assert len(world.ledger.entries) == 2 and M.Marketplace(**kw).activation_problems() == []  # also after a restart
    # the same gate on a NAMED network that is not live (the testnet: its Desk file and Rail F runs are history)
    def named_market(w, path):
        return M.Marketplace(netuid=w.market._netuid, params=w.params, members=w.members, ledger=w.ledger,
                             oracle=w.oracle, desk=w.desk, clock=w.clock, seed_of=lambda job_id: b"\x07" * 32,
                             category_decision=_decision(w, DEF.CATEGORIES), category_signer=w.addr("registry"),
                             desk_counter_path=path, network="test", held_lock_signer=kw["held_lock_signer"],
                             # defs r18h (review V18G H1): the recovery itself asks for the network file on a named network
                             network_file=named_file)  # defs r18k: read by the marketplace itself (r18l: temp)
    test = make_world()
    test.fund("ann", 10)  # defs r18j (an owner ruling, Q1): funded before the named marketplace (structural problems) is built
    named = named_market(test, str(tmp_path / "desk-test.json"))
    with pytest.raises(M.MarketError, match="takes no job yet"):
        named.post_job(test.job("ann", "job-1", 1))
    assert len(test.ledger.entries) == 1 and named._lock_due == {}
    named.migrate_legacy_desk()
    test.ledger.persist_to(str(tmp_path / "ledger-test.json"))
    assert named.post_job(test.job("ann", "job-1", 1)) == "job-1"
    # the locks that are already there: no sweep closes one from a ledger that only lives in memory
    old = make_world()
    path = str(tmp_path / "desk-old.json")
    old.market = _restart_market(old, path)
    old.fund("ann", 10)
    deadline = M.add_hours(old.clock.now, 30)
    old.market.post_job(old.job("ann", "job-o", 1, deadline_utc=deadline))
    restarted = named_market(old, path)
    old.clock.now = M.add_hours(deadline, 25)
    assert restarted.tick()["recovered"] == [] and old.ledger.job_locked("job-o") is not None
    assert [job for job, _utc, _error in restarted.overdue_errors()] == ["_ledger"]
    assert "job-o" in _desk(path)[M.LOCK_DUE_KEY]
    old.ledger.persist_to(str(tmp_path / "ledger-old.json"))
    # defs r18f: no funded recovery before activation is clean - the restarted Desk is not yet migrated, so the
    # durable ledger alone does not release the sweep; it runs once the history is migrated (defs r18h, review V18G
    # L1, L2, review V18G L1: the reason is asserted, and the lock is read through the RESTARTED marketplace)
    assert any("not migrated" in text for text in restarted.activation_problems())
    assert restarted.tick()["recovered"] == []
    assert any(job == "_activation" and "not migrated" in error for job, _utc, error in restarted.overdue_errors())
    assert restarted._ledger.job_locked("job-o") is not None
    restarted.migrate_legacy_desk()
    assert restarted.activation_problems() == []
    assert restarted.tick()["recovered"] == ["job-o"] and restarted.overdue_errors() == []


# ------------------------------------------------------------------ G11 + review M2: hardened inputs, one record on its own

def test_fix14_m2_a_deadline_beyond_the_horizon_is_refused_at_post(tmp_path):
    """MUST-FAIL (review M2). A deadline at the end of the calendar passed every check and overflowed in the sweep."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    with pytest.raises(M.MarketError, match="days after the post"):  # a review's own trace: job "0", the last second
        world.market.post_job(world.job("ann", "0", 1, deadline_utc="9999-12-31T23:59:59Z"))
    with pytest.raises(M.MarketError, match="days after the post"):
        world.market.post_job(world.job("ann", "0", 1, deadline_utc=M.add_hours(world.clock.now, M.MAX_DEADLINE_HOURS + 1)))
    assert world.ledger.job_locked("0") is None and "0" not in world.market._lock_due
    world.market.post_job(world.job("ann", "0", 1, deadline_utc=M.add_hours(world.clock.now, M.MAX_DEADLINE_HOURS)))
    with pytest.raises(M.MarketError, match="out of range"):
        M.add_hours("9999-12-31T23:59:59Z", 24)  # a clean refusal, never a raw OverflowError


def test_fix14_g11_one_bad_lock_record_never_stops_the_others_or_the_save(tmp_path):
    """MUST-FAIL (review M2 / review L1 / review L1 / review L1). A record whose deadline cannot take the grace (the file
    was changed, or it is from before the horizon rule) is reported on its own; the next job is still recovered and
    the Desk file is still saved. In v13 it aborted the sweep for every job after it, on every tick."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "0", 1, deadline_utc=deadline))
    world.market.post_job(world.job("ann", "job-z", 1, deadline_utc=deadline))
    data = _desk(path)
    data[M.LOCK_DUE_KEY]["0"]["deadline_utc"] = "9999-12-31T23:59:59Z"
    if "sha256" in data[M.LOCK_DUE_KEY]["0"]:  # r14 form: a consistent edit (the record's own hash is recomputed)
        data[M.LOCK_DUE_KEY]["0"]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY]["0"])
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    world.clock.now = M.add_hours(deadline, 25)
    out = world.market.tick()
    assert out["recovered"] == ["job-z"] and world.ledger.job_locked("0") is not None
    assert any(job == "0" and "out of range" in error for job, _utc, error in world.market.overdue_errors())
    assert set(_desk(path)[M.LOCK_DUE_KEY]) == {"0"}  # the close of job-z was saved
    assert "_tick:recovered" not in {job for job, _utc, _error in world.market.overdue_errors()}


def test_fix14_g11_a_lock_record_under_a_malformed_id_refuses_the_start(tmp_path):
    """MUST-FAIL (review L1 / review L1). The key of a lock record is a valid job id in full (v13 only compared it with the
    job_id inside the record, so it reached the ledger's own check inside the sweep and inside every Desk save)."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-1", 1))
    for bad in ("bad id!", "job-1\n", ""):
        data = _desk(path)
        data[M.LOCK_DUE_KEY][bad] = dict(data[M.LOCK_DUE_KEY]["job-1"], job_id=bad)
        other = str(tmp_path / "bad.json")
        _write_desk(other, data)
        with pytest.raises(M.MarketError, match="malformed \\(lock deadlines\\)"):
            _restart_market(world, other)


def test_fix14_l_a_lock_record_whose_flush_is_owed_is_kept_and_no_lock_is_made(tmp_path, monkeypatch):
    """MUST-FAIL (review L2). The rename happened: the file holds the record, so memory keeps it and the error is the
    flush-owed one (v13 dropped it from memory and called it a failed lock). Nothing is locked; the record names no
    lock and the sweep drops it without any move; the id is free."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    _dir_flush_fails(monkeypatch, fail=lambda n: n == 1)
    with pytest.raises(M.MarketError, match=_STOP) as stopped:  # FIX-A (N3): the failed folder sync STOPS the marketplace
        world.market.post_job(world.job("ann", "job-x", 1))
    assert getattr(stopped.value, "applied", False) is False and "job-x" not in world.market._jobs
    assert "job-x" in _desk(path)[M.LOCK_DUE_KEY]  # the file holds the record (renamed)
    assert world.ledger.has_job("job-x") is False and len(world.ledger.entries) == 1  # no lock is made
    _assert_stopped(world.market)
    _disk_works_again(monkeypatch)
    world.market = _restart_market(world, path)  # FIX-A: the new marketplace starts from the files
    assert "job-x" in world.market._lock_due  # the record is kept
    world.clock.now = "2026-12-25T00:00:00Z"
    assert world.market.tick()["recovered"] == [] and "job-x" not in world.market._lock_due
    assert M.LOCK_DUE_KEY not in _desk(path)  # the dropped record left the file in the same pass
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO
    world.market.post_job(world.job("ann", "job-x", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    assert world.ledger.job_locked("job-x") is not None


# ------------------------------------------------------------------ G12: changed records move nothing

def test_fix14_g12_a_changed_lock_record_moves_no_money_and_is_reported(tmp_path):
    """MUST-FAIL (review L2 / review L2 / review L2). The deadline, the payer and the life of a lock record are bound by
    its hash; the saved decision inside it by its own decision hash. A record changed in the file is HELD: no refund,
    no payment, an error on every tick, and no kept review is left behind."""
    def change_deadline(record):
        record["deadline_utc"] = "2026-11-13T00:00:01Z"

    def change_units(record):
        record["life"]["plan_entry"]["outcome"]["gross_units"] -= 1

    def change_units_and_rehash(record):
        change_units(record)
        record["sha256"] = M.lock_life_sha256(record)

    def forget_delivery(record):
        record["life"] = None  # "never delivered": the payer would get the lock back

    def drop_the_decision_and_rehash(record):
        record["life"]["plan_entry"] = None  # a payer job with no saved decision would fall to a refund
        record["sha256"] = M.lock_life_sha256(record)

    cases = [(change_deadline, "does not match its hash"), (change_units, "does not match its hash"),
             (change_units_and_rehash, "does not match its decision hash"), (forget_delivery, "does not match its hash"),
             (drop_the_decision_and_rehash, "carries no saved decision")]
    for index, (change, why) in enumerate(cases):
        world, path = _fix11_market(tmp_path, f"desk-{index}.json")
        _delivered(world)
        data = _desk(path)
        change(data[M.LOCK_DUE_KEY]["job-1"])
        _write_desk(path, data)
        world.market = _restart_market(world, path)
        money = _money(world)
        world.clock.now = "2026-12-25T00:00:00Z"
        for _ in range(2):
            assert world.market.tick()["recovered"] == []
            assert world.ledger.job_locked("job-1") is not None and _money(world) == money
            assert any(job == "job-1" and why in error for job, _utc, error in world.market.overdue_errors()), why
        assert "job-1" not in world.market._review_due and world.market.outbox() == []
        assert "job-1" in _desk(path)[M.LOCK_DUE_KEY]


def test_fix14_g12_an_r13_form_lock_record_is_held_until_the_migration_names_it(tmp_path):
    """MUST-FAIL. A record of the r13 form says nothing about a delivery: v14 never guesses "never delivered" from it."""
    world, path = _fix11_market(tmp_path)
    _delivered(world)
    data = _desk(path)
    old = data[M.LOCK_DUE_KEY]["job-1"]
    data[M.LOCK_DUE_KEY]["job-1"] = {"job_id": "job-1", "deadline_utc": old["deadline_utc"], "payer": old["payer"]}
    _write_desk(path, data)
    world.market = _restart_market(world, path)
    world.clock.now = "2026-12-25T00:00:00Z"
    assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("job-1") is not None
    assert world.market.daily_report()["legacy_lock_records"] == ["job-1"]
    assert any("r13 form" in error for _job, _utc, error in world.market.overdue_errors())
    with pytest.raises(M.MarketError, match="disagrees with the kept lock record"):
        world.market.migrate_legacy_desk(open_locks={"job-1": {"deadline_utc": "2026-11-21T00:00:00Z", "never_delivered": True}})
    world.market.migrate_legacy_desk(open_locks={"job-1": {"deadline_utc": old["deadline_utc"], "never_delivered": False}})
    assert world.market.held_locks() == ["job-1"] and world.market.daily_report()["legacy_lock_records"] == []
    assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("job-1") is not None


def test_fix14_g12_a_rail_f_post_states_what_stands_after_each_kind_of_failed_write(tmp_path, monkeypatch):
    """GUARD for the write rules (review L4 / review L4, v13 M2 kept): a write that failed before the rename retires no id
    and changes nothing; a flush owed after the rename leaves the id retired (reserved) with no job, and it cannot be
    posted again. New in r14 (review L-2): the daily report counts the permanent list (the one line that fails on v13)."""
    world, path = _fix11_market(tmp_path)
    world.market = _rail_market(world, path)
    deadline = M.add_hours(world.clock.now, 30)
    with monkeypatch.context() as patch:
        _disk_full(patch)
        with pytest.raises(M.MarketError, match="cannot be written"):
            world.market.post_job(world.job("ann", "rf-1", 2, rail=M.RAIL_FEE, deadline_utc=deadline))
    assert world.market._retired_rail_f == set() and "rf-1" not in world.market._jobs and world.market._job_lanes == {}
    with monkeypatch.context() as patch:
        _dir_flush_fails(patch, fail=lambda n: n == 1)
        with pytest.raises(M.MarketError, match=_STOP) as stopped:  # FIX-A (N3): a flush owed after the rename STOPS
            world.market.post_job(world.job("ann", "rf-1", 2, rail=M.RAIL_FEE, deadline_utc=deadline))
    assert getattr(stopped.value, "applied", False) is False and "rf-1" not in world.market._jobs
    assert _desk(path)[M.RETIRED_RAIL_F_KEY] == ["rf-1"]  # the file retired the id (renamed)
    _assert_stopped(world.market)
    world.market = _rail_market(world, path)  # FIX-A: the new marketplace starts from the files (disk works again)
    assert world.market._retired_rail_f == {"rf-1"} and "rf-1" not in world.market._jobs
    assert world.market.daily_report()["retired_rail_f_count"] == 1
    with pytest.raises(M.MarketError, match="already used"):
        world.market.post_job(world.job("ann", "rf-1", 2, rail=M.RAIL_FEE, deadline_utc=deadline))


# ------------------------------------------------------------------ G13: the owner rules are as they were

def test_fix14_g13_the_owner_rules_read_the_same_after_r14(tmp_path):
    """GUARD for the owner rules (only the line that reads the r14 lock record fails on v13). Only True = delivered;
    an owner ruling (an appeal only after the ordinary mark); FIX-F: B3 on Rail E is superseded by an owner ruling QA (a part
    acceptance with no verdict by the deadline moves nothing and is held for a person). The same refusals and the
    same money, with the lock record written at every step."""
    world, path = _fix11_market(tmp_path)
    _plain_accepted(world)
    assert _lock_record(path, "job-p")["life"]["decided"] is True
    world.market.settle("job-p")
    assert M.LOCK_DUE_KEY not in _desk(path)  # the live settle closed the lock: its record is gone with the close
    key = world.market.outbox()[0]["key"]
    for answer in (None, False, 1, "yes"):
        assert world.market.drain_outbox(lambda item: answer) == [] and len(world.market.outbox()) == 1
    assert world.market.drain_outbox(lambda item: True) == [key] and world.market.outbox() == []
    seeded = make_world()
    seeded.market = _restart_market(seeded, str(tmp_path / "seeded.json"))
    _seed_refused(seeded)
    with pytest.raises(M.MarketError, match="owner ruling #10162"):
        seeded.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H, **_ap(seeded, "seed-1", _appeal(3)))
    part = make_world()
    part.market = _restart_market(part, str(tmp_path / "part.json"))
    _delivered(part)
    part.market.accept(part.acceptance("ann", "job-1", 4000, criterion=2))
    part.clock.now = M.add_hours(part.market._jobs["job-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    balances = _balances(part)
    assert part.market.close_overdue_verdicts() == []
    assert _balances(part) == balances and part.market.settled_jobs() == []
    assert part.ledger.job_locked("job-1") is not None and "job-1" in _held_for_a_person(part.market)


# ---------------------------------------------------------------- DEFS r15 (V14 audits: M1 commit certainty, M2 realized silence, L1-L4, 615 gate)
#
# Must-fail tests (MUST-FAIL) fail on the r14 code; GUARD tests pin what r14 already did and r15 must keep.
# (DEFS r16 wording: two tests of this block were labelled GUARD and are MUST-FAIL on the r14 code; relabelled.)


def _ledger_write_faults(monkeypatch, plans):
    """Fault injection for the LEDGER file only. The n-th ledger write (counted from here) runs for real, with the
    fsyncs of THAT write failing as plans[n] says: plans[n](kind, k) for kind "file" or "dir" and its k-th fsync of that
    kind within the write. The rename of the write is real. None = no fault. Desk writes are never touched."""
    import stat as _stat
    real_write, real_fsync = E.EscrowLedger._write, os.fsync
    state = {"n": 0, "plan": None, "file": 0, "dir": 0}

    def fsync(fd):
        if state["plan"] is not None:
            kind = "dir" if _stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
            state[kind] += 1
            if state["plan"](kind, state[kind]):
                raise OSError(5, "Input/output error")
        return real_fsync(fd)

    def write(self, target):
        plan = plans[state["n"]] if state["n"] < len(plans) else None
        state["n"] += 1
        state.update(plan=plan, file=0, dir=0)
        try:
            return real_write(self, target)
        finally:
            state["plan"] = None
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(E.EscrowLedger, "_write", write)
    return state


def _dir_fails(kind, k):
    return kind == "dir"


def _file_fails(kind, k):
    return kind == "file"


# ------------------------------------------------------------------ M1: a commit that cannot be proven

def test_fix15_m1_dir_flush_fails_after_rename_and_restore_fails_is_uncertain_and_the_marker_survives(tmp_path, monkeypatch):
    """MUST-FAIL (M1). The lock's entry is renamed onto the ledger file, the directory flush fails, and the restore of
    the old book fails before its own rename. r14 reported 'nothing locked', popped the Desk record and let the sweep
    run on memory one entry behind the disk. r15: CommitUncertain (not a refusal), the record and the counts stay, the
    ledger is fenced, and the sweep does nothing until a reload. A reload reads the file (the lock IS on disk)."""
    world, desk, ledger = _disk_world(tmp_path)
    world.market.migrate_legacy_desk()  # attested: an empty history (the activation gate is then about the commit only)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    _ledger_write_faults(monkeypatch, [_dir_fails, _file_fails])
    with pytest.raises(E.CommitUncertain) as info:
        world.market.post_job(world.job("ann", "job-u", 1, deadline_utc=deadline))
    monkeypatch.undo()
    assert info.value.kind == E.KIND_LOCK and info.value.job_id == "job-u" and info.value.restored is False
    assert "job-u" in _desk(desk).get(M.LOCK_DUE_KEY, {})  # the record is NOT dropped
    assert "job-u" in world.market._lock_due and "job-u" not in world.market._jobs
    assert world.ledger.commit_uncertain["kind"] == E.KIND_LOCK
    assert world.ledger.job_locked("job-u") is None  # memory: no lock (the entry was taken back in memory only)
    # fenced: no other entry and no other job, and the sweep recovers nothing from this memory
    with pytest.raises(E.CommitUncertain):
        world.ledger.lock("job-x", E.party(world.addr("ann")), "TAO", 1 * TAO)
    with pytest.raises(M.MarketError, match="takes no job"):
        world.market.post_job(world.job("ann", "job-v", 1, deadline_utc=deadline))
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == []
    assert any(job == "_ledger" and "fenced" in error for job, _utc, error in world.market.overdue_errors())
    assert world.market.daily_report()["ledger_commit_uncertain"]["kind"] == E.KIND_LOCK
    # process death and a reload: the file is the authority. The rename happened, so the lock IS on disk, and its
    # record is there: it is TRACKED (not untracked) and the never-delivered rule gives it back after deadline + 24 h
    world = _cold_restart(world, desk, ledger)
    assert world.ledger.job_locked("job-u") == ("TAO", 1 * TAO) and world.market.untracked_locks() == []
    assert world.market.activation_problems() == []
    world.clock.now = M.add_hours(deadline, 24)
    assert world.market.tick()["recovered"] == []
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-u"]
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO and _refunds(world) == 1
    world.ledger.verify()


def test_fix15_m1_dir_flush_fails_after_rename_and_restore_succeeds_leaves_the_old_book_and_no_money_moves(tmp_path, monkeypatch):
    """MUST-FAIL (M1). Same first fault; the restore of the old book succeeds (so the file is the old book). The commit
    is still reported as UNCERTAIN (a failed directory flush is not undone by a later good write), the marker stays,
    and after a reload the file has no lock: the record names no lock and is dropped by the sweep with no move."""
    world, desk, ledger = _disk_world(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    _ledger_write_faults(monkeypatch, [_dir_fails, None])
    with pytest.raises(E.CommitUncertain) as info:
        world.market.post_job(world.job("ann", "job-u", 1, deadline_utc=deadline))
    monkeypatch.undo()
    assert info.value.restored is True and "job-u" in _desk(desk)[M.LOCK_DUE_KEY]
    world = _cold_restart(world, desk, ledger)
    assert world.ledger.job_locked("job-u") is None and world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO
    assert world.market.tick()["recovered"] == [] and M.LOCK_DUE_KEY not in _desk(desk)
    assert world.market.untracked_locks() == [] and _refunds(world) == 0
    assert world.ledger.balance(E.party(world.addr("ann")), "TAO") == 10 * TAO


def test_fix15_m1_a_write_that_fails_before_the_rename_is_still_a_definite_refusal(tmp_path, monkeypatch):
    """MUST-FAIL on the r14 code (M1; DEFS r16 wording: r15 called it GUARD, but the r15 must-fail run on the r14 code
    lists it as failed). The file beside cannot be flushed: the ledger file is untouched, so the refusal is definite:
    the record is taken back (no lock, no marker) and the ledger is NOT fenced."""
    world, desk, ledger = _disk_world(tmp_path)
    world.fund("ann", 10)
    _ledger_write_faults(monkeypatch, [_file_fails])
    with pytest.raises(M.MarketError, match="could not be locked"):
        world.market.post_job(world.job("ann", "job-u", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    monkeypatch.undo()
    assert world.ledger.commit_uncertain is None and "job-u" not in _desk(desk).get(M.LOCK_DUE_KEY, {})
    assert world.market.post_job(world.job("ann", "job-u", 1, deadline_utc=M.add_hours(world.clock.now, 30))) == "job-u"


@pytest.mark.parametrize("plans, closed_on_disk", [([_dir_fails, _file_fails], True), ([_dir_fails], False)],
                         ids=["close-on-disk-restore-failed", "old-book-restored"])
def test_fix15_m1_a_settle_whose_commit_is_uncertain_keeps_its_plan_and_a_restart_finishes_or_publishes_once(
        tmp_path, monkeypatch, plans, closed_on_disk):
    """MUST-FAIL (M1, the settle side). A delivered job is accepted and its settle's ledger commit is uncertain. The
    staged plan stays in the Desk file, the in-memory retry is refused by the fence, and after a reload: if the close
    is on disk the sweep publishes its outputs once; if the file is the old book the sweep finishes the staged
    settle once. Either way: exactly one movement, and no second one on the next tick."""
    world, desk, ledger = _disk_world(tmp_path)
    world.market.migrate_legacy_desk()
    _delivered(world)
    world.market.accept(world.acceptance("ann", "job-1"))
    world.market.verdict("job-1", 9000, M.METHOD_JUDGES, H)
    _ledger_write_faults(monkeypatch, plans)
    with pytest.raises(E.CommitUncertain):
        world.market.settle("job-1")
    monkeypatch.undo()
    assert world.ledger.commit_uncertain is not None and "job-1" in _desk(desk).get(M.REVIEW_DUE_KEY, {})
    with pytest.raises(E.CommitUncertain):
        world.ledger.refund("job-1")  # fenced: no second entry
    world = _cold_restart(world, desk, ledger)
    assert (world.ledger.job_locked("job-1") is None) is closed_on_disk
    entries_before = len(world.ledger.entries)
    world.market.tick()
    assert len(world.ledger.entries) == entries_before + (0 if closed_on_disk else 1)
    assert world.ledger.job_locked("job-1") is None and len(world.market.outbox()) >= 1
    assert world.market.overdue_errors() == []
    money = _money(world)
    world.market.tick()
    assert _money(world) == money and len(world.ledger.entries) == entries_before + (0 if closed_on_disk else 1)


def test_fix15_m1_the_two_files_must_be_two_files(tmp_path):
    """MUST-FAIL on the r14 code (M1; DEFS r16 wording: r15 called it GUARD, but r14 had no such check and the r15
    must-fail run lists it as failed). A marketplace whose ledger and Desk file are one path is not activated."""
    world = make_world()
    path = str(tmp_path / "same.json")
    market = _restart_market(world, path)  # the Desk file does not exist yet: an empty desk
    # defs r18: the Desk path is reserved while its file is absent (review V17 M2): the bind at the SAME path is refused
    # now, so the one file under both names is made with a hard link (an owner decision); the assertion is kept
    with pytest.raises(E.EscrowError, match="other book"):
        world.ledger.persist_to(path)
    assert world.ledger.durable is False and not os.path.exists(path)
    ledger = str(tmp_path / "ledger.json")
    world.ledger.persist_to(ledger)
    os.link(ledger, path)  # one file under both names (a misconfiguration)
    problems = market.activation_problems()
    assert any("the same file" in text for text in problems)


# ------------------------------------------------------------------ M2: the realized silence

def _seed_mark_then_window(world, job_id="seed-1"):
    """A seeded task delivered by the lead, marked by the judges (no customer answer). Returns the window end."""
    _seed_delivered(world, job_id)
    world.market.verdict(job_id, 9500, M.METHOD_JUDGES, H)
    return M.add_hours(world.market._jobs[job_id].delivered_utc, world.params.accept_hours)


def _requester_joins(world):
    members = world.market._members

    class Joined:  # the requester becomes a member
        def __contains__(self, address):
            return address == world.addr("requester") or address in members

        def __iter__(self):
            return iter(members)

        def __getattr__(self, name):
            return getattr(members, name)
    world.market._members = Joined()


def test_fix15_m2_key_turned_by_silence_then_requester_joins_then_restart_pays_as_live(tmp_path):
    """MUST-FAIL (M2, the direction r14 got wrong). Live: the window ends, the requester is NOT a member, silence turns
    the key (recorded). Then the requester joins, and the process restarts before the settle. The restart must pay
    the marked split as the uninterrupted run does; r14 asked the member list again and refunded the Treasury."""
    def run(world, restart):
        window_end = _seed_mark_then_window(world)
        world.clock.now = window_end
        assert world.market.auto_accept() == ["seed-1"]  # the key turns now, while the requester is not a member
        if restart:
            world.market = _restart_market(world, world.market._desk_counter_path)
            _requester_joins(world)  # AFTER the key turned
            world.clock.now = M.add_hours(window_end, 1)
            assert world.market.tick()["recovered"] == ["seed-1"]
        else:
            _requester_joins(world)
            assert world.market.settle("seed-1") is not None
        return sorted((s.gross_units, s.quality_bp, s.credit_bp) for s in world.market.settled_jobs()), \
            world.ledger.balance(E.TREASURY_SEED, "TAO"), _refunds(world)
    live = make_world()
    live.market = _restart_market(live, str(tmp_path / "live.json"))
    rest = make_world()
    rest.market = _restart_market(rest, str(tmp_path / "rest.json"))
    paid_live = run(live, restart=False)
    paid_rest = run(rest, restart=True)
    assert paid_rest == paid_live and paid_rest[2] == 0 and len(paid_rest[0]) == 1
    assert _refunds(rest) == 0


def test_fix15_m2_requester_member_before_the_key_turned_is_refunded_at_the_window_end_live_and_after_a_restart(tmp_path):
    """MUST-FAIL since an owner ruling (M2, the other direction). The requester is a member BEFORE the window ends, and the last
    event of the window (the mark) recorded it: the key cannot turn; the Treasury's lock goes back at the window
    end, live (the member list at the window end) and after a restart (the snapshot: the member list of the
    restart, which does not name the requester here, is not read; r14 read it and paid)."""
    def run(world, restart):
        _seed_delivered(world)
        _requester_joins(world)
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
        window_end = M.add_hours(world.market._jobs["seed-1"].delivered_utc, world.params.accept_hours)
        if restart:
            world.market = _restart_market(world, world.market._desk_counter_path)
        world.clock.now = M.add_hours(window_end, -1)
        if restart:
            assert world.market.tick()["recovered"] == []
        else:
            assert world.market.auto_accept() == []
        world.clock.now = window_end
        if restart:
            assert world.market.tick()["recovered"] == ["seed-1"]
        else:
            world.market.auto_accept()  # the requester is a member: the task is refunded at the window end
            assert world.market.status("seed-1") == M.STATUS_REFUNDED
        return world.ledger.balance(E.TREASURY_SEED, "TAO"), world.market.daily_report()["requester_refunds"]
    live = make_world()
    live.market = _restart_market(live, str(tmp_path / "live.json"))
    rest = make_world()
    rest.market = _restart_market(rest, str(tmp_path / "rest.json"))
    got_live, got_rest = run(live, restart=False), run(rest, restart=True)
    assert got_rest == got_live and got_rest[1] == ["seed-1"]


def test_fix15_m2_the_realized_key_is_written_before_it_stands(tmp_path, monkeypatch):
    """MUST-FAIL (M2). If the realized key cannot be written, the key does NOT turn in memory either: the next sweep
    turns it from the same record and the same time."""
    world = make_world()
    world.market = _restart_market(world, str(tmp_path / "desk.json"))
    window_end = _seed_mark_then_window(world)
    world.clock.now = window_end

    def broken(self):
        raise M.MarketError("the Desk file cannot be written")
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", broken)
        assert world.market.auto_accept() == []
    job = world.market._jobs["seed-1"]
    assert job.accept_bp is None and job.key_utc is None and job.share_how is None
    assert world.market.auto_accept() == ["seed-1"] and job.key_utc == window_end
    record = _desk(str(tmp_path / "desk.json"))[M.LOCK_DUE_KEY]["seed-1"]
    assert record["life"]["silence_realized"] == {"key_utc": window_end, "requester_eligible": True}


def test_fix15_m2_a_record_of_the_r14_form_is_still_read_and_a_payer_job_of_that_form_is_paid_by_silence(tmp_path):
    """GUARD (M2). A record written by r14 (no silence_realized, no requester_seen) still passes the form check, and a
    PAYER job of that form is paid by silence as before. (A SEEDED record of that form has no requester snapshot:
    after a window end that no process observed it is HELD, an owner ruling: test_fix15_10687_no_snapshot_is_held_...)"""
    world, path = _fix11_market(tmp_path)
    _delivered(world)
    due = M.add_hours(world.clock.now, world.params.accept_hours + DEF.VERDICT_DUE_HOURS)
    data = _desk(path)
    data[M.LOCK_DUE_KEY]["job-1"]["life"].pop("silence_realized", None)  # the form r14 wrote
    data[M.LOCK_DUE_KEY]["job-1"]["life"].pop("requester_seen", None)
    data[M.LOCK_DUE_KEY]["job-1"]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY]["job-1"])
    _write_desk(path, data)
    world.market = _restart_market(world, path)  # the form is read: no refusal
    world.clock.now = due
    assert world.market.tick()["recovered"] == ["job-1"] and world.market.held_locks() == []
    assert _refunds(world) == 0 and len(world.market.settled_jobs()) == 1


# ------------------------------------------------------------------ L1 + L4: strict booleans

def test_fix15_l1_the_migration_refuses_integers_for_the_refund_attestation(tmp_path, monkeypatch):
    """MUST-FAIL (L1). JSON 1 (and 0, 1.0) is not a boolean: the attestation is refused and nothing is written."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-a", 1, deadline_utc=deadline))
    data = _desk(path)
    del data[M.LOCK_DUE_KEY]
    _write_desk(path, data)
    world = _cold_restart_plain(world, path)
    for value in (1, 0, 1.0, 0.0):
        with pytest.raises(M.MarketError, match="never_delivered"):
            world.market.migrate_legacy_desk(open_locks={"job-a": {"deadline_utc": deadline, "never_delivered": value}})
        assert _desk(path).get(M.DESK_SCHEMA_KEY) is None and world.market._desk_schema is None
    world.market.migrate_legacy_desk(open_locks={"job-a": {"deadline_utc": deadline, "never_delivered": True}})
    assert _desk(path)[M.DESK_SCHEMA_KEY]["locks"] == 1


def _cold_restart_plain(world, path):
    world.market = _restart_market(world, path)
    return world


def test_fix15_l1_the_migration_refuses_an_impossible_deadline_and_a_retired_id_the_ledger_holds(tmp_path):
    """MUST-FAIL (L1). A deadline that is not a real calendar time is refused at attestation; a kept retired Rail F id
    that the escrow side holds refuses the migration too (not only a newly named one)."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-a", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    data = _desk(path)
    del data[M.LOCK_DUE_KEY]
    data[M.RETIRED_RAIL_F_KEY] = ["job-a"]  # a kept retired id that the escrow side holds
    _write_desk(path, data)
    world = _cold_restart_plain(world, path)
    with pytest.raises(M.MarketError, match="not a real time|deadline_utc"):
        world.market.migrate_legacy_desk(open_locks={"job-a": {"deadline_utc": "2026-02-31T00:00:00Z", "never_delivered": True}})
    with pytest.raises(M.MarketError, match="escrow ledger holds"):
        world.market.migrate_legacy_desk(open_locks={"job-a": {"deadline_utc": M.add_hours(world.clock.now, 30), "never_delivered": True}})
    assert world.market._desk_schema is None


def test_fix15_l4_desk_load_refuses_integer_flags_in_a_lock_life(tmp_path):
    """MUST-FAIL (L4). A lock record whose life says silence 1 (not true) is refused when the Desk file is loaded."""
    world, path = _fix11_market(tmp_path)
    _seed_mark_then_window(world)
    data = _desk(path)
    data[M.LOCK_DUE_KEY]["seed-1"]["life"]["silence"] = 1
    data[M.LOCK_DUE_KEY]["seed-1"]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY]["seed-1"])
    _write_desk(path, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _restart_market(world, path)


def test_fix15_l4_desk_load_refuses_integer_decided_flag_of_a_review(tmp_path):
    """MUST-FAIL (L4). A review entry whose decided flag is 1 is refused when the Desk file is loaded."""
    world, path = _fix11_market(tmp_path)
    _seed_refused(world)
    data = _desk(path)
    data[M.REVIEW_DUE_KEY]["seed-1"]["decided"] = 1
    _write_desk(path, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _restart_market(world, path)


# ------------------------------------------------------------------ L2: a co-result while awarded is evidence

def test_fix15_l2_a_co_result_while_awarded_is_kept_as_evidence_through_a_restart(tmp_path):
    """MUST-FAIL (L2). A drawn supplier's own result arrives while the lead has not delivered. r14 wrote nothing (the
    record read as zero receipts). r15 keeps the co-result as evidence (state awarded) across a restart; the money rule
    is unchanged: the lock goes back after deadline + 24 h, and the report names the co-result."""
    world, path = _fix11_market(tmp_path)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    deadline = M.add_hours(world.clock.now, 48)
    world.market.post_job(world.seed_job("seed-1", 1, deadline_utc=deadline))
    for name in ("cy", "dee", "bob"):
        world.market.bid(world.bid(name, "seed-1"))
    world.award_to("desk", "seed-1", world.name_of(world.market.seed_award_choice("seed-1")))
    job = world.market._jobs["seed-1"]
    lead = world.name_of(job.supplier)
    other = [world.name_of(a) for a, _ in job.draw if a != job.supplier][0]
    world.market.seed_codeliver(world.delivery(other, "seed-1"))
    assert _lock_record(path, "seed-1")["life"]["state"] == M.LIFE_AWARDED
    world.market.seed_coverdict("seed-1", world.addr(other), 9500, H)
    world = _cold_restart_plain(world, path)
    record = _lock_record(path, "seed-1")
    assert [row["supplier"] for row in record["life"]["co_results"]] == [world.addr(other)]
    assert record["life"]["co_results"][0]["quality_bp"] == 9500 and record["sha256"] == M.lock_life_sha256(record)
    assert world.market.daily_report()["lock_life"][0]["state"] == "co-results-no-lead-delivery"
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["seed-1"]
    row = world.market.daily_report()["recovered"][0]
    assert row["co_results"][0]["supplier"] == world.addr(other) and row["outcome"] == "orphan-refund"
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == 10 * TAO and world.market.incidents() == []
    assert lead  # the lead never delivered (no fee, no incident after a restart: as before)


# ------------------------------------------------------------------ L3: the J2 recovery row names the supplier

def test_fix15_l3_the_j2_recovery_row_names_the_delivering_supplier_and_flags_it(tmp_path):
    """MUST-FAIL (L3). A delivered seeded task whose requester became a member before its key turned: the recovered row
    names the supplier (r14 left it None, which hid the case in the daily report) and is flagged for reconciliation."""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    _requester_joins(world)  # DEFS r15 (an owner ruling): before the mark, so the last snapshot of the window says "member"
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    delivered = world.market._jobs["seed-1"].delivered_utc
    world.market = _restart_market(world, path)
    world.clock.now = M.add_hours(delivered, 72)
    assert world.market.tick()["recovered"] == ["seed-1"]
    row = world.market.daily_report()["recovered"][0]
    assert row["supplier"] == world.addr("cy") and "reconcile" in row and "(marked)" in row["reconcile"]
    assert row["requester_seen_utc"] == delivered
    assert world.market.daily_report()["requester_refunds"] == ["seed-1"]


# ------------------------------------------------------------------ the 615 precondition (an owner ruling)

def test_fix15_615_harness_helper_refuses_until_the_activation_problems_are_empty(tmp_path):
    """MUST-FAIL (615 harness precondition). On a NAMED network the helper refuses while the Desk file is not
    migrated or the ledger is not bound; it passes only at activation_problems() == []. A marketplace with no network
    name and not live is refused by the helper (the gate does not apply to it: the harness must not use one)."""
    test = make_world()
    path = str(tmp_path / "desk-615.json")
    signer = throwaway_keypair().ss58_address
    named = M.Marketplace(netuid=test.market._netuid, params=test.params, members=test.members, ledger=test.ledger,
                          oracle=test.oracle, desk=test.desk, clock=test.clock, seed_of=lambda job_id: b"\x07" * 32,
                          category_decision=_decision(test, DEF.CATEGORIES), category_signer=test.addr("registry"),
                          desk_counter_path=path, network="test",
                          # defs r18d (an owner ruling): a named network does not start without its Council signer
                          held_lock_signer=signer,
                          # defs r18i (an owner ruling): and is built from its network file
                          # defs r18k (an owner ruling): the path, read by the marketplace itself through the trusted loader
                          network_file=_network_path(netuid=test.market._netuid, held_lock_signer=signer))
    with pytest.raises(M.MarketError, match="not activated"):
        named.require_activation()
    named.migrate_legacy_desk()
    with pytest.raises(M.MarketError, match="not activated"):
        named.require_activation()
    test.ledger.persist_to(str(tmp_path / "ledger-615.json"))
    assert named.activation_problems() == []
    named.require_activation()
    plain = _restart_market(make_world(), str(tmp_path / "plain.json"))
    with pytest.raises(M.MarketError, match="does not apply"):
        plain.require_activation()


# ---------------------------------------------------------------- DEFS r15 (an owner ruling): a restart across the requester's window end
#
# Ruling, word for word: "if no running process observed the payer's window end (restart across it), recovery uses
# the LAST PERSISTED requester eligibility recorded before the window end; if none exists, the job is HELD for a
# person to decide - no refund and no payment until then."

def _strip_snapshot(path, job_id="seed-1", r14_form=False):
    """The lock record without a requester snapshot: None (the r15 form), or the form r14 wrote (neither r15 key)."""
    data = _desk(path)
    life = data[M.LOCK_DUE_KEY][job_id]["life"]
    if r14_form:
        life.pop("silence_realized", None)
        life.pop("requester_seen", None)
    else:
        life["requester_seen"] = None
    data[M.LOCK_DUE_KEY][job_id]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY][job_id])
    _write_desk(path, data)


def _books(world):
    return (len(world.ledger.entries), world.ledger.balance(E.TREASURY_SEED, "TAO"),
            world.ledger.balance(E.party(world.addr("cy")), "TAO"), len(world.market.settled_jobs()), _refunds(world))


def test_fix15_10687_the_snapshot_is_written_at_each_event_while_the_window_is_open_and_never_after(tmp_path):
    """MUST-FAIL (an owner ruling). The delivery writes the requester's eligibility into the lock record; a later event in the
    window (the mark) replaces it with the value of that time; a write at the window end (silence) carries it."""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    delivered = world.clock.now
    assert _lock_record(path, "seed-1")["life"]["requester_seen"] == {"utc": delivered, "eligible": True}
    world.clock.now = marked = M.add_hours(delivered, 5)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    assert _lock_record(path, "seed-1")["life"]["requester_seen"] == {"utc": marked, "eligible": True}
    world.clock.now = window_end = M.add_hours(delivered, world.params.accept_hours)
    assert world.market.auto_accept() == ["seed-1"]
    life = _lock_record(path, "seed-1")["life"]
    assert life["requester_seen"] == {"utc": marked, "eligible": True}  # carried: nothing is recorded at the end
    assert life["silence_realized"] == {"key_utc": window_end, "requester_eligible": True}
    record = _lock_record(path, "seed-1")
    assert record["sha256"] == M.lock_life_sha256(record)


def test_fix15_10687_a_payer_job_keeps_no_requester_snapshot(tmp_path):
    """GUARD (an owner ruling). Only a seeded task names a requester: a payer job's record carries no snapshot and is paid by
    silence after a restart as before."""
    def steps(world):
        _delivered(world)
    live, rest, path = _pair(tmp_path, steps)
    assert _lock_record(path, "job-1")["life"].get("requester_seen") is None
    assert rest.market.held_locks() == []


def test_fix15_10687_restart_across_the_window_end_uses_the_last_snapshot_and_not_the_member_list(tmp_path):
    """MUST-FAIL (an owner ruling). Marked while the requester was eligible (the last record before the window end). The process
    restarts; the requester joins BEFORE the window end, with no event of the job after it. No process observed the
    window end: the recovery uses the snapshot (eligible) and pays the supplier; r14 and the first r15 draft read the
    member list of the restart and refunded the Treasury."""
    world, path = _fix11_market(tmp_path)
    window_end = _seed_mark_then_window(world)
    marked = world.clock.now
    world.market = _restart_market(world, path)
    _requester_joins(world)
    world.clock.now = M.add_hours(window_end, -1)
    assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("seed-1") is not None
    world.clock.now = window_end
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert _refunds(world) == 0 and len(world.market.settled_jobs()) == 1
    assert world.market.settled_jobs()[0].quality_bp == 9500
    row = world.market.daily_report()["recovered"][0]
    assert row["requester_seen_utc"] == marked and row["supplier"] == world.addr("cy")
    assert world.market.daily_report()["requester_refunds"] == [] and world.market.held_locks() == []
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 0  # once only


def test_fix15_10687_a_snapshot_that_says_member_is_refunded_whatever_the_member_list_says_at_the_restart(tmp_path):
    """MUST-FAIL (an owner ruling, the other value). The requester was a member at the last event before the window end (the
    mark). After the restart the member list no longer names it: the recovery still refunds the Treasury (J2), from
    the snapshot; r14 read the member list of the restart and paid."""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    delivered = world.clock.now
    _requester_joins(world)
    world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    assert _lock_record(path, "seed-1")["life"]["requester_seen"] == {"utc": delivered, "eligible": False}
    seed = world.ledger.balance(E.TREASURY_SEED, "TAO")
    world.market = _restart_market(world, path)  # world.members: the requester is not a member now
    world.clock.now = M.add_hours(delivered, world.params.accept_hours)
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == seed + 1 * TAO and world.market.settled_jobs() == []
    assert world.market.daily_report()["requester_refunds"] == ["seed-1"]


@pytest.mark.parametrize("marked", [True, False], ids=["marked", "no-mark"])
@pytest.mark.parametrize("r14_form", [False, True], ids=["snapshot-none", "r14-form-record"])
def test_fix15_10687_no_snapshot_is_held_for_a_person_and_no_money_moves(tmp_path, marked, r14_form):
    """MUST-FAIL (an owner ruling). No process observed the window end and the record holds no requester eligibility from
    before it: the lock is HELD. No refund and no payment, at the window end, at the due time, after deadline + 24 h,
    or ever; the lock is listed with the other held locks, with its reason; it is not an error of the sweep."""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    delivered = world.clock.now
    if marked:
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    _strip_snapshot(path, r14_form=r14_form)
    world.market = _restart_market(world, path)  # the form is read: no refusal
    window_end = M.add_hours(delivered, world.params.accept_hours)
    world.clock.now = M.add_hours(window_end, -1)
    assert world.market.tick()["recovered"] == [] and world.market.held_locks() == []  # the window is still open
    before = _books(world)
    for hours in (0, 1, DEF.VERDICT_DUE_HOURS, 24 * 30, 24 * 365):
        world.clock.now = M.add_hours(window_end, hours)
        assert world.market.tick()["recovered"] == []
        assert world.ledger.job_locked("seed-1") is not None and _books(world) == before
        assert world.market.held_locks() == ["seed-1"]
    report = world.market.daily_report()
    assert report["held_locks"] == ["seed-1"] and "#10687" in report["held_reasons"]["seed-1"]
    assert report["recovered"] == [] and report["requester_refunds"] == []
    assert "seed-1" in _desk(path)[M.LOCK_DUE_KEY]  # the record stays
    assert not [row for row in world.market.overdue_errors() if row[0] == "seed-1"]
    # defs r18c: a replaced marketplace refuses every public method (review V18 L-B), so the world's books are read from
    # the LIVE one: world.market is the restarted marketplace. The assertions are unchanged
    world.market = again = _restart_market(world, path)  # another restart: still held
    assert again.tick()["recovered"] == [] and again.held_locks() == ["seed-1"] and _books(world) == before


def test_fix15_10687_a_requester_who_joins_after_the_window_end_changes_nothing(tmp_path):
    """MUST-FAIL (an owner ruling). The member list of the recovery's own time is never read. With a snapshot (eligible) the
    supplier is paid whether or not the requester has joined since the window end; with no snapshot the lock is
    HELD whether or not it has joined (r14: a refund in both cases once it had joined)."""
    def run(name, joins, snapshot):
        world, path = _fix11_market(tmp_path, name)
        window_end = _seed_mark_then_window(world)
        if not snapshot:
            _strip_snapshot(path)
        world.market = _restart_market(world, path)
        world.clock.now = M.add_hours(window_end, 1)  # the window end has passed, observed by no process
        if joins:
            _requester_joins(world)
        recovered = world.market.tick()["recovered"]
        return recovered, _books(world), world.market.held_locks(), world.market.daily_report()["requester_refunds"]
    paid, paid_joined = run("a.json", False, True), run("b.json", True, True)
    assert paid == paid_joined and paid[0] == ["seed-1"] and paid[1][3] == 1 and paid[1][4] == 0 and paid[3] == []
    held, held_joined = run("c.json", False, False), run("d.json", True, False)
    assert held == held_joined and held[0] == [] and held[2] == ["seed-1"] and held[1][3] == 0 and held[1][4] == 0


def test_fix15_10687_a_window_end_that_a_running_process_observed_is_not_touched_by_the_snapshot_rule(tmp_path):
    """GUARD (an owner ruling applies only when NO process observed the window end). The live process turned the key at the
    window end (realized, on record). The record then has its snapshot removed and the process restarts: the
    realized key is paid; the lock is not held."""
    world, path = _fix11_market(tmp_path)
    window_end = _seed_mark_then_window(world)
    world.clock.now = window_end
    assert world.market.auto_accept() == ["seed-1"]
    _strip_snapshot(path)
    world.market = _restart_market(world, path)
    _requester_joins(world)
    assert world.market.held_locks() == []
    assert world.market.tick()["recovered"] == ["seed-1"] and _refunds(world) == 0
    assert len(world.market.settled_jobs()) == 1


@pytest.mark.parametrize("bad", ["eligible-1", "at-window-end", "before-delivery", "extra-key", "payer-job"])
def test_fix15_10687_desk_load_refuses_a_malformed_snapshot(tmp_path, bad):
    """MUST-FAIL (an owner ruling). The snapshot is a real boolean with a real time INSIDE the open window (from the delivery,
    before the window end), on a seeded record only; anything else refuses the Desk file at load."""
    world, path = _fix11_market(tmp_path)
    if bad == "payer-job":
        _delivered(world)
        job_id = "job-1"
    else:
        _seed_mark_then_window(world)
        job_id = "seed-1"
    data = _desk(path)
    life = data[M.LOCK_DUE_KEY][job_id]["life"]
    if bad == "eligible-1":
        life["requester_seen"]["eligible"] = 1
    elif bad == "at-window-end":
        life["requester_seen"]["utc"] = life["window_end_utc"]
    elif bad == "before-delivery":
        life["requester_seen"]["utc"] = M.add_hours(life["delivered_utc"], -1)
    elif bad == "extra-key":
        life["requester_seen"]["note"] = "x"
    else:
        life["requester_seen"] = {"utc": life["delivered_utc"], "eligible": True}  # a payer job names no requester
    data[M.LOCK_DUE_KEY][job_id]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY][job_id])
    _write_desk(path, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _restart_market(world, path)


# ---------------------------------------------------------------- DEFS r16 (V15 audits: the observed window end, the 615 file gate, resolve_held_lock)
#
# MUST-FAIL tests fail on the v15b code; GUARD tests pin a form or a rule that r16 must keep.


def _refund_refused(self, job_id, note=""):
    raise E.EscrowError("injected: the refund is refused (nothing moved)")


def _desk_write_broken(self):
    raise M.MarketError("the Desk file cannot be written")


def _observed_not_eligible(world, monkeypatch):
    """The requester joins; a running process observes the window end (the clock is AT it), finds the requester not
    eligible, and its J2 refund is refused by the ledger (a definite refusal: nothing moved). Returns the window end."""
    window_end = _seed_mark_then_window(world)
    _requester_joins(world)
    world.clock.now = window_end
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "refund", _refund_refused)
        assert world.market.auto_accept() == []
    return window_end


# ------------------------------------------------------------------ 1: a window end that a live process observed

def test_fix16_1_live_sees_ineligible_refund_fails_cold_restart_retries_the_refund_and_never_pays(tmp_path, monkeypatch):
    """MUST-FAIL (the V15 review repro, two real files). The record holds an ELIGIBLE snapshot from inside the window and a
    mark. The requester joins; the live process observes the window end, finds it not eligible, and its refund is
    refused. Cold restart of both files, with a member list that no longer names the requester. v15b: the record
    read as "no process observed the window end", the old eligible snapshot was used and the supplier was PAID with
    a credit-bearing settlement. r16: the decision "not eligible" is on record before the refund was tried, the
    record keeps no payout decision, and the restart makes the J2 refund and nothing else."""
    world, desk, ledger = _disk_world(tmp_path)
    window_end = _seed_mark_then_window(world)
    assert _lock_record(desk, "seed-1")["life"]["requester_seen"]["eligible"] is True
    assert _lock_record(desk, "seed-1")["life"]["plan_entry"] is not None  # the silence payout the record held
    before = _books(world)
    _requester_joins(world)
    world.clock.now = window_end  # the exact boundary
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "refund", _refund_refused)
        assert world.market.auto_accept() == []
    assert _books(world) == before and world.market.status("seed-1") == M.STATUS_DELIVERED  # no money moved
    record = _lock_record(desk, "seed-1")
    life = record["life"]
    assert life["boundary_decision"] == {"eligible": False, "observed_utc": window_end, "window_end_utc": window_end,
                                         "by": M.BOUNDARY_BY_PROCESS, "decision_sha256": None}
    assert life["plan_entry"] is None and life["silence_realized"] is None
    assert life["requester_seen"]["eligible"] is True  # the older positive snapshot is still there: never used again
    assert record["sha256"] == M.lock_life_sha256(record)
    assert world.market.window_end_refunds_owed() == ["seed-1"]
    world = _cold_restart(world, desk, ledger)  # world.members: the requester is not a member at the restart
    assert world.ledger.job_locked("seed-1") is not None and _books(world) == before  # nothing moved before the retry
    assert world.market.held_locks() == [] and world.market.window_end_refunds_owed() == ["seed-1"]
    world.clock.now = M.add_hours(window_end, 1)
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert _refunds(world) == 1 and world.market.settled_jobs() == []
    assert world.ledger.balance(E.party(world.addr("cy")), "TAO") == 0
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before[1] + 1 * TAO
    report = world.market.daily_report()
    row = report["recovered"][0]
    assert row["outcome"] == "refund" and row["supplier"] == world.addr("cy") and "(marked)" in row["reconcile"]
    assert row["window_end_decision"] == {"eligible": False, "by": M.BOUNDARY_BY_PROCESS, "observed_utc": window_end,
                                          "decision_sha256": None}
    assert report["requester_refunds"] == ["seed-1"] and report["window_end_refunds_owed"] == []
    money = _books(world)
    assert world.market.tick()["recovered"] == [] and _books(world) == money  # once only
    world.ledger.verify()


def test_fix16_1_a_refund_that_keeps_failing_after_the_restart_is_listed_and_never_becomes_a_payout(tmp_path, monkeypatch):
    """MUST-FAIL. After the restart the J2 refund is refused again and again: the lock stays locked, the error is
    listed, no settlement is ever made (at the window end, at the due time, a year later), and the first sweep on
    which the ledger takes the refund makes it."""
    world, desk, ledger = _disk_world(tmp_path)
    window_end = _observed_not_eligible(world, monkeypatch)
    before = _books(world)
    world = _cold_restart(world, desk, ledger)
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "refund", _refund_refused)
        for hours in (0, 1, DEF.VERDICT_DUE_HOURS, 24 * 30, 24 * 365):
            world.clock.now = M.add_hours(window_end, hours)
            assert world.market.tick()["recovered"] == []
            assert _books(world) == before and world.ledger.job_locked("seed-1") is not None
            assert world.market.window_end_refunds_owed() == ["seed-1"] and world.market.held_locks() == []
        assert [row for row in world.market.overdue_errors() if row[0] == "seed-1"]
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert _refunds(world) == 1 and world.market.settled_jobs() == []


def test_fix16_1_live_retry_after_a_recorded_not_eligible_only_refunds_even_if_the_requester_has_left(tmp_path, monkeypatch):
    """MUST-FAIL (the same hole without a restart). The refund is refused once; before the next sweep the requester
    leaves the member list. v15b decided again from the member list of the second sweep and turned the key by
    silence (the supplier paid). r16: the recorded decision is final; the second sweep only makes the J2 refund."""
    world, path = _fix11_market(tmp_path)
    members = world.market._members
    window_end = _observed_not_eligible(world, monkeypatch)
    world.market._members = members  # the requester is no member any more
    world.clock.now = M.add_hours(window_end, 1)
    assert world.market.auto_accept() == ["seed-1"]
    assert world.market.status("seed-1") == M.STATUS_REFUNDED and _refunds(world) == 1
    assert world.market.settled_jobs() == [] and world.market.daily_report()["requester_refunds"] == ["seed-1"]
    _restart_market(world, path)  # the Desk file loads


@pytest.mark.parametrize("plans, refund_on_disk", [([_dir_fails, _file_fails], True), ([_dir_fails], False)],
                         ids=["refund-on-disk-restore-failed", "old-book-restored"])
def test_fix16_1_an_uncertain_refund_then_a_cold_restart_never_pays(tmp_path, monkeypatch, plans, refund_on_disk):
    """MUST-FAIL for the old book restored (the V15 gpt "uncertain refund restores the old book" case, two real
    files); GUARD for the refund on disk. The live process finds the requester not eligible; the commit of its
    refund is uncertain. After a cold restart: if the refund is on disk the record is dropped with no second move;
    if the file is the old book the lock is open and the recorded decision makes the J2 refund. Never a payout."""
    world, desk, ledger = _disk_world(tmp_path)
    window_end = _seed_mark_then_window(world)
    before = _books(world)
    _requester_joins(world)
    world.clock.now = window_end
    _ledger_write_faults(monkeypatch, plans)
    assert world.market.auto_accept() == []
    monkeypatch.undo()
    assert world.ledger.commit_uncertain is not None
    assert _lock_record(desk, "seed-1")["life"]["boundary_decision"]["eligible"] is False
    world = _cold_restart(world, desk, ledger)
    assert (world.ledger.job_locked("seed-1") is None) is refund_on_disk
    assert world.market.tick()["recovered"] == ([] if refund_on_disk else ["seed-1"])
    assert world.ledger.job_locked("seed-1") is None and _refunds(world) == 1
    assert world.market.settled_jobs() == [] and world.ledger.balance(E.party(world.addr("cy")), "TAO") == 0
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before[1] + 1 * TAO
    money = _books(world)
    assert world.market.tick()["recovered"] == [] and _books(world) == money
    world.ledger.verify()


def test_fix16_1_a_decision_that_cannot_be_written_moves_no_money(tmp_path, monkeypatch):
    """MUST-FAIL (fail closed). The process finds the requester not eligible but the decision cannot be written to
    the Desk file: NO refund is made in that pass (v15b refunded with nothing on record), nothing is on record, and
    the next pass decides again, records the decision and then refunds."""
    world, path = _fix11_market(tmp_path)
    window_end = _seed_mark_then_window(world)
    _requester_joins(world)
    world.clock.now = window_end
    before = _books(world)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", _desk_write_broken)
        assert world.market.auto_accept() == []
    assert _books(world) == before and world.market.status("seed-1") == M.STATUS_DELIVERED
    assert "boundary_decision" not in _lock_record(path, "seed-1")["life"]
    assert world.market._boundary_kept("seed-1") is None
    assert world.market.auto_accept() == ["seed-1"]
    assert world.market.status("seed-1") == M.STATUS_REFUNDED and _refunds(world) == 1


def test_fix16_1_the_eligible_decision_is_on_record_too_and_a_restart_pays_from_it(tmp_path):
    """MUST-FAIL (both outcomes are recorded). The window end is observed two hours late; the requester is eligible:
    the record carries the decision (eligible, observed then, for that window end, by the process) with the realized
    key, and a restart after the requester joined pays the supplier as the uninterrupted run does."""
    world, path = _fix11_market(tmp_path)
    window_end = _seed_mark_then_window(world)
    world.clock.now = seen = M.add_hours(window_end, 2)
    assert world.market.auto_accept() == ["seed-1"]
    record = _lock_record(path, "seed-1")
    assert record["life"]["boundary_decision"] == {"eligible": True, "observed_utc": seen, "window_end_utc": window_end,
                                                   "by": M.BOUNDARY_BY_PROCESS, "decision_sha256": None}
    assert record["life"]["silence_realized"] == {"key_utc": window_end, "requester_eligible": True}
    assert record["sha256"] == M.lock_life_sha256(record)
    world.market = _restart_market(world, path)
    _requester_joins(world)
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert _refunds(world) == 0 and len(world.market.settled_jobs()) == 1 and world.market.held_locks() == []


def test_fix16_1_a_payer_job_and_an_undecided_record_keep_the_r15_form(tmp_path):
    """GUARD. A payer job never carries a window-end decision (payer silence is acceptance, unchanged), and a seeded
    record whose window end is not decided has no such key: both keep the exact r15 form."""
    world, path = _fix11_market(tmp_path)
    _delivered(world)
    world.clock.now = M.add_hours(world.clock.now, world.params.accept_hours)
    assert world.market.auto_accept() == ["job-1"]
    assert "boundary_decision" not in _lock_record(path, "job-1")["life"]
    other, other_path = _fix11_market(tmp_path, "other.json")
    _seed_mark_then_window(other)
    assert "boundary_decision" not in _lock_record(other_path, "seed-1")["life"]


def test_fix16_1_the_realized_key_is_bound_to_the_life_it_stands_in(tmp_path):
    """MUST-FAIL (form). A realized silence whose key time is not the life's own customer key is refused at load
    (v15b checked only that the time parses)."""
    world, path = _fix11_market(tmp_path)
    window_end = _seed_mark_then_window(world)
    world.clock.now = window_end
    assert world.market.auto_accept() == ["seed-1"]
    data = _desk(path)
    data[M.LOCK_DUE_KEY]["seed-1"]["life"]["silence_realized"]["key_utc"] = M.add_hours(window_end, 1)
    data[M.LOCK_DUE_KEY]["seed-1"]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY]["seed-1"])
    _write_desk(path, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _restart_market(world, path)


@pytest.mark.parametrize("bad", ["eligible-0", "flipped-to-eligible", "payout-put-back", "observed-before-the-window-end",
                                 "extra-key", "person-without-a-signed-hash", "null-decision"])
def test_fix16_1_desk_load_refuses_a_malformed_window_end_decision(tmp_path, monkeypatch, bad):
    """GUARD (form; it needs the r16 record, so it also fails on v15b). A recorded "not eligible" cannot be read as
    anything else: a real boolean, observed at or after its window end, by "process" with no hash or by "person"
    with one, NO payout decision beside it, and "eligible" by a process only with the realized key."""
    world, path = _fix11_market(tmp_path)
    _seed_mark_then_window(world)
    payout = _lock_record(path, "seed-1")["life"]["plan_entry"]
    world, path = _fix11_market(tmp_path, "bad.json")
    window_end = _observed_not_eligible(world, monkeypatch)
    _restart_market(world, path)  # the record as written loads
    data = _desk(path)
    life = data[M.LOCK_DUE_KEY]["seed-1"]["life"]
    decision = life["boundary_decision"]
    if bad == "eligible-0":
        decision["eligible"] = 0
    elif bad == "flipped-to-eligible":
        decision["eligible"] = True
    elif bad == "payout-put-back":
        life["plan_entry"] = payout
    elif bad == "observed-before-the-window-end":
        decision["observed_utc"] = M.add_hours(window_end, -1)
    elif bad == "extra-key":
        decision["note"] = "x"
    elif bad == "person-without-a-signed-hash":
        decision["by"] = M.BOUNDARY_BY_PERSON
    else:
        life["boundary_decision"] = None
    data[M.LOCK_DUE_KEY]["seed-1"]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY]["seed-1"])
    _write_desk(path, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _restart_market(world, path)


# ------------------------------------------------------------------ 2: the 615 gate: the two books never share a path

def _named_market(test, path, **over):
    # defs r18d (an owner ruling): a named network does not start without its Council signer. The helper
    # names one (a throwaway address) unless the test gives its own; no other setting of the helper is changed
    over.setdefault("held_lock_signer", throwaway_keypair().ss58_address)
    # defs r18i (an owner ruling): a named marketplace that may hold funds is built from its network
    # file; the helper binds the 615 file with this test's subnet and signer unless the test gives its own
    # defs r18k (an owner ruling): as a path the marketplace reads itself (network_file); a test that hands in its own
    # network_config (None or an object) gets no file from the helper
    if "network_config" not in over:
        over.setdefault("network_file", _network_path(netuid=test.market._netuid,
                                                      held_lock_signer=over["held_lock_signer"]))
    return M.Marketplace(netuid=test.market._netuid, params=test.params, members=test.members, ledger=test.ledger,
                         oracle=test.oracle, desk=test.desk, clock=test.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=_decision(test, DEF.CATEGORIES), category_signer=test.addr("registry"),
                         desk_counter_path=path, network="test", **over)


def _file_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def test_fix16_2_a_ledger_at_the_desk_write_path_refuses_the_migration_and_the_activation(tmp_path):
    """MUST-FAIL (the V15 review repro). The ledger is bound at <Desk file>.tmp. v15b: the empty migration wrote the Desk
    file through that path and moved the ledger file away, and require_activation() then PASSED. r16: the migration
    is refused before anything is written, the ledger file is untouched, no Desk file appears, and
    require_activation() refuses for the collision."""
    test = make_world()
    desk = str(tmp_path / "desk.json")
    ledger = desk + ".tmp"
    test.ledger.persist_to(ledger)
    book = _file_bytes(ledger)
    named = _named_market(test, desk)
    with pytest.raises(M.MarketError, match="file collision"):
        named.migrate_legacy_desk()
    assert os.path.isfile(ledger) and _file_bytes(ledger) == book
    assert not os.path.exists(desk) and named._desk_schema is None
    assert any("file collision" in text for text in named.activation_problems())
    with pytest.raises(M.MarketError, match="not activated.*file collision"):
        named.require_activation()
    assert _file_bytes(ledger) == book
    E.EscrowLedger.load(ledger, test.oracle, test.clock).verify()


@pytest.mark.parametrize("layout", ["ledger-at-desk-tmp", "desk-at-ledger-tmp", "desk-hard-link-of-ledger",
                                    "desk-symlink-to-ledger-tmp"])
def test_fix16_2_every_shared_path_is_refused_before_any_write(tmp_path, layout):
    """MUST-FAIL. Any path the two books share (a final file that is the other book's write path, in either
    direction; one file under two names; a link) refuses the migration, every Desk write, a new job and every
    sweep, before a byte is written: the ledger file is unchanged and still verifies."""
    world = make_world()
    world.fund("ann", 10)
    desk, ledger = str(tmp_path / "desk.json"), str(tmp_path / "ledger.json")
    if layout == "ledger-at-desk-tmp":
        ledger = desk + ".tmp"
    elif layout == "desk-at-ledger-tmp":
        desk = ledger + ".tmp"
    # defs r18: the Desk paths are reserved while the Desk file is absent (review V17 M2): with the marketplace started,
    # a bind at <Desk file>.tmp, or at a file whose write path is the Desk file, is refused. For these two layouts
    # the ledger is therefore bound BEFORE the marketplace is started; every other assertion is kept
    early = layout in ("ledger-at-desk-tmp", "desk-at-ledger-tmp")
    if early:
        world.ledger.persist_to(ledger)
    world.market = _restart_market(world, desk)  # the Desk file does not exist yet
    if not early:
        world.ledger.persist_to(ledger)
    if layout == "desk-hard-link-of-ledger":
        os.link(ledger, desk)
    elif layout == "desk-symlink-to-ledger-tmp":
        os.symlink(ledger + ".tmp", desk)
    book = _file_bytes(ledger)
    assert world.market._store_collisions() != []
    with pytest.raises(M.MarketError, match="is refused"):
        world.market.migrate_legacy_desk()
    with pytest.raises(M.MarketError, match="cannot be written"):
        world.market._save_desk_counts()
    with pytest.raises(M.MarketError, match="takes no job"):
        world.market.post_job(world.job("ann", "job-c", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    swept = world.market.tick()
    assert all(done == [] for done in swept.values())
    assert any(job == "_stores" for job, _utc, _error in world.market.overdue_errors())
    assert world.market._desk_schema is None and world.ledger.job_locked("job-c") is None
    assert _file_bytes(ledger) == book
    E.EscrowLedger.load(ledger, world.oracle, world.clock).verify()


def test_fix16_2_two_separate_files_activate_and_a_missing_ledger_file_does_not(tmp_path):
    """MUST-FAIL for the missing file; GUARD for the rest. Two separate files: migrated, bound, activated (as r15).
    If the bound ledger file is then gone, the activation gate says so and require_activation() refuses."""
    test = make_world()
    desk, ledger = str(tmp_path / "desk-615.json"), str(tmp_path / "ledger-615.json")
    named = _named_market(test, desk)
    named.migrate_legacy_desk()
    test.ledger.persist_to(ledger)
    assert named._store_collisions() == [] and named.activation_problems() == []
    named.require_activation()
    os.remove(ledger)
    assert any("does not exist" in text for text in named.activation_problems())
    with pytest.raises(M.MarketError, match="not activated"):
        named.require_activation()


# ------------------------------------------------------------------ 3: resolve_held_lock (a signed decision only)

def _council_market(world, path, council):
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of, desk_counter_path=path,
                         held_lock_signer=council.ss58_address)


def _cold_restart_council(world, desk_path, ledger_path, council, past=None, network=None, config=None):
    """defs r18b (review V18 M3): process death, both files read again, by a marketplace that KNOWS the held-lock signer
    (the address; the key stays with the test; None = no signer configured). past = the pinned earlier signers
    (addresses), network = a network name, each only when given."""
    world.ledger = E.EscrowLedger.load(ledger_path, world.oracle, world.clock, durable=True)
    more = {} if past is None else {"held_lock_past_signers": past}  # named only when used (the r18 code has no such setting)
    if network is not None:
        more["network"] = network
    if config is not None:
        # defs r18h: the network file, only when given. defs r18k (an owner ruling): written to a file and read by the
        # marketplace itself through the trusted loader (network_file), as a funded start does
        more["network_file"] = _as_network_file(config)
    world.market = M.Marketplace(
        netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
        oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
        category_decision=_decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
        appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of, desk_counter_path=desk_path,
        held_lock_signer=None if council is None else council.ss58_address, **more)
    return world


def _held_lock(tmp_path, marked=True, r14_form=False):
    """A seeded lock HELD for a person (an owner ruling): delivered, no requester snapshot, a restart across the
    window end. Two real files; the marketplace knows the Council key's address (the key itself stays with the test)."""
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    _seed_delivered(world)
    delivered = world.clock.now
    if marked:
        world.market.verdict("seed-1", 9500, M.METHOD_JUDGES, H)
    _strip_snapshot(desk, r14_form=r14_form)
    world.ledger = E.EscrowLedger.load(ledger, world.oracle, world.clock, durable=True)
    world.market = _council_market(world, desk, council)
    window_end = M.add_hours(delivered, world.params.accept_hours)
    world.clock.now = M.add_hours(window_end, 1)
    assert world.market.tick()["recovered"] == [] and world.market.held_locks() == ["seed-1"]
    return world, desk, ledger, council, window_end


def _held_decision(world, key, decision, lock_sha256, job_id="seed-1", domain=None, **over):
    record = {"schema": M.HELD_DECISION_SCHEMA, "netuid": world.market._netuid, "network": world.market._network,
              "job_id": job_id, "signer": key.ss58_address, "decision": decision, "lock_sha256": lock_sha256,
              "decided_utc": world.clock.now}
    record.update(over)
    return S.seal(record, domain or S.DOMAIN_HELD_LOCK, key).to_dict()


def test_fix16_3_a_signed_not_eligible_decision_is_recorded_first_and_the_sweep_makes_the_j2_refund(tmp_path):
    """MUST-FAIL (v15b had no way to release a held lock). The Council key signs "requester-ineligible" for the held
    record. The call writes the decision into the lock record and moves NO money; the decision survives a cold
    restart; the sweep then makes the J2 refund. A second decision is refused (the lock is no longer held)."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    row = world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    assert _books(world) == before and world.ledger.job_locked("seed-1") is not None  # the call moves no money
    assert world.market.held_locks() == [] and world.market.window_end_refunds_owed() == ["seed-1"]
    record = _lock_record(desk, "seed-1")
    assert record["life"]["boundary_decision"] == {
        "eligible": False, "observed_utc": world.clock.now, "window_end_utc": window_end, "by": M.BOUNDARY_BY_PERSON,
        "decision_sha256": row["decision_sha256"]}
    assert record["life"]["plan_entry"] is None and record["sha256"] == M.lock_life_sha256(record)
    report = world.market.daily_report()
    assert report["held_decisions"][0]["decision"] == M.HELD_INELIGIBLE and "envelope" not in report["held_decisions"][0]
    assert world.market.held_decisions()[0]["envelope"]["domain"] == S.DOMAIN_HELD_LOCK
    for again in (M.HELD_INELIGIBLE, M.HELD_ELIGIBLE):
        with pytest.raises(M.MarketError, match="not a lock held"):
            world.market.resolve_held_lock("seed-1", _held_decision(world, council, again, record["sha256"]))
    # defs r18b (review V18 M3): the recovery needs the configured signer (r16-r18: any marketplace made the refund from
    # the record alone). The restart is made WITH the Council address; the assertions are unchanged
    world = _cold_restart_council(world, desk, ledger, council)
    assert _books(world) == before
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert _refunds(world) == 1 and world.market.settled_jobs() == []
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before[1] + 1 * TAO
    done = world.market.daily_report()["recovered"][0]
    assert done["outcome"] == "refund" and done["window_end_decision"]["by"] == M.BOUNDARY_BY_PERSON
    assert done["window_end_decision"]["decision_sha256"] == row["decision_sha256"]
    world.ledger.verify()


@pytest.mark.parametrize("r14_form", [False, True], ids=["snapshot-none", "r14-form-record"])
def test_fix16_3_a_signed_eligible_decision_lets_the_saved_decision_pay_at_its_due_time(tmp_path, r14_form):
    """MUST-FAIL. "requester-eligible" supplies the missing fact only: silence was acceptance at the window end, so
    the record's own saved decision (the marked delivery's settle) is applied by the sweep, once. The call itself
    moves no money."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path, r14_form=r14_form)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_ELIGIBLE, lock))
    assert _books(world) == before and world.market.held_locks() == []
    assert world.market.window_end_refunds_owed() == []
    assert _lock_record(desk, "seed-1")["life"]["plan_entry"] is not None
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert _refunds(world) == 0 and len(world.market.settled_jobs()) == 1
    assert world.market.settled_jobs()[0].quality_bp == 9500
    done = world.market.daily_report()["recovered"][0]
    assert done["window_end_decision"]["eligible"] is True and done["window_end_decision"]["by"] == M.BOUNDARY_BY_PERSON
    money = _books(world)
    assert world.market.tick()["recovered"] == [] and _books(world) == money  # once only
    world.ledger.verify()


def test_fix16_3_eligible_with_no_mark_is_reopen_only_no_refund_and_nobody_is_paid(tmp_path):
    """MUST-FAIL on r18c (changed in defs r18d; it was test_fix16_3_eligible_with_no_mark_pays_nobody_and_goes_back_to_
    the_treasury_by_the_ordinary_rule). The decision is not an order to pay, and it is not a fresh verdict either."""
    # defs r18d - an owner ruling (2026-11-24 18:14Z; with an owner ruling): "seeded task with NO
    # passing result (drawn-and-failed OR no draws) held -> REOPEN ONLY, no refund, no Treasury money moves without a
    # fresh verdict". Up to r18c this test signed "requester-eligible" for a held seeded delivery with NO mark and
    # expected the Treasury refund 24 h after the later of the deadline and the window end (the ordinary no-verdict
    # rule). That expectation is what the ruling forbids, so it is turned round: the decision is REFUSED, the lock
    # stays held, and no refund is ever made. Nobody is paid (as before)
    world, desk, ledger, council, window_end = _held_lock(tmp_path, marked=False)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    for word in (M.HELD_ELIGIBLE, M.HELD_INELIGIBLE):
        with pytest.raises(M.MarketError, match="reopen only"):
            world.market.resolve_held_lock("seed-1", _held_decision(world, council, word, lock))
    assert world.market.held_decisions() == [] and _lock_record(desk, "seed-1")["sha256"] == lock
    assert world.market.tick()["recovered"] == [] and _books(world) == before
    for hours in (24, 24 * 30, 24 * 365):
        world.clock.now = M.add_hours(window_end, hours)
        assert world.market.tick()["recovered"] == [] and _books(world) == before
        assert world.ledger.job_locked("seed-1") is not None and world.market.held_locks() == ["seed-1"]
    assert _refunds(world) == 0 and world.market.settled_jobs() == []
    assert world.ledger.balance(E.party(world.addr("cy")), "TAO") == 0
    report = world.market.daily_report()
    assert set(report["reopen_only_locks"]) == {"seed-1"} and "#10894" in report["reopen_only_locks"]["seed-1"]


def test_fix16_3_nothing_but_the_configured_signers_decision_for_this_lock_resolves_it(tmp_path):
    """MUST-FAIL. No operator word moves money: a bare word, an unsigned record, another signer, another domain,
    another job, network, subnet or state of the record, an unknown decision, a time before the window end or after
    now, an extra field, and a marketplace with no signer configured are all refused; the lock stays held, the
    record and the books are unchanged."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    other = throwaway_keypair()
    good = _held_decision(world, council, M.HELD_ELIGIBLE, lock)
    bad = {
        "a-bare-word": M.HELD_ELIGIBLE,
        "true": True,
        "none": None,
        "an-unsigned-record": {"job_id": "seed-1", "decision": M.HELD_ELIGIBLE, "lock_sha256": lock},
        "a-broken-signature": dict(good, signature=_held_decision(world, council, M.HELD_INELIGIBLE, lock)["signature"]),
        "another-signer": _held_decision(world, other, M.HELD_ELIGIBLE, lock),
        "the-desk-key": _held_decision(world, world.desk, M.HELD_ELIGIBLE, lock),
        "a-forged-signer-field": _held_decision(world, council, M.HELD_ELIGIBLE, lock, signer=other.ss58_address),
        "another-domain": _held_decision(world, council, M.HELD_ELIGIBLE, lock, domain=S.DOMAIN_CATEGORIES),
        "another-job": _held_decision(world, council, M.HELD_ELIGIBLE, lock, job_id="seed-2"),
        "another-network": _held_decision(world, council, M.HELD_ELIGIBLE, lock, network="finney"),
        "another-subnet": _held_decision(world, council, M.HELD_ELIGIBLE, lock, netuid=world.market._netuid + 1),
        "another-state-of-the-record": _held_decision(world, council, M.HELD_ELIGIBLE, H),
        "an-unknown-decision": _held_decision(world, council, "pay", lock),
        "before-the-window-end": _held_decision(world, council, M.HELD_ELIGIBLE, lock, decided_utc=M.add_hours(window_end, -1)),
        "after-now": _held_decision(world, council, M.HELD_ELIGIBLE, lock, decided_utc=M.add_hours(world.clock.now, 2)),
        "an-extra-field": _held_decision(world, council, M.HELD_ELIGIBLE, lock, note="pay the supplier"),
    }
    for name, decision in bad.items():
        with pytest.raises(M.MarketError):
            world.market.resolve_held_lock("seed-1", decision)
        assert _books(world) == before and world.market.held_locks() == ["seed-1"], name
        assert _lock_record(desk, "seed-1")["sha256"] == lock and world.market.held_decisions() == [], name
    with pytest.raises(M.MarketError, match="not a lock held"):
        world.market.resolve_held_lock("seed-2", _held_decision(world, council, M.HELD_ELIGIBLE, lock, job_id="seed-2"))
    # defs r18c: a replaced marketplace refuses every public method (review V18 L-B), so the world's books are read from
    # the LIVE one: world.market is the restarted marketplace. The assertions are unchanged
    world.market = plain = _restart_market(world, desk)  # no signer configured: fail closed, even for the Council's own record
    with pytest.raises(M.MarketError, match="no held lock can be resolved"):
        plain.resolve_held_lock("seed-1", good)
    assert _books(world) == before and _lock_record(desk, "seed-1")["sha256"] == lock
    # defs r18: replaced instance refused (review V17 M1): the restart above replaced world.market, so 'plain' is the live one
    assert plain.tick()["recovered"] == [] and plain.held_locks() == ["seed-1"]


def test_fix16_3_a_lock_that_is_not_held_for_the_requesters_eligibility_is_not_resolved(tmp_path):
    """MUST-FAIL. Only a lock held under the ruling is resolved: a seeded lock that has its snapshot (the sweep
    decides it by rule) is refused, and nothing changes."""
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    window_end = _seed_mark_then_window(world)
    world.ledger = E.EscrowLedger.load(ledger, world.oracle, world.clock, durable=True)
    world.market = _council_market(world, desk, council)
    world.clock.now = M.add_hours(window_end, -1)
    lock = _lock_record(desk, "seed-1")["sha256"]
    with pytest.raises(M.MarketError, match="not a lock held"):
        world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock,
                                                                decided_utc=window_end))
    assert _lock_record(desk, "seed-1")["sha256"] == lock and world.market.held_decisions() == []


def test_fix16_3_the_decision_is_durable_before_any_money_follows_it(tmp_path, monkeypatch):
    """MUST-FAIL. A decision whose Desk write fails changes nothing (still held). A decision whose Desk write is
    renamed but not flushed stands, and the sweep moves NOTHING until the flush has succeeded."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    decision = _held_decision(world, council, M.HELD_INELIGIBLE, lock)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", _desk_write_broken)
        with pytest.raises(M.MarketError):
            world.market.resolve_held_lock("seed-1", decision)
    assert world.market.held_locks() == ["seed-1"] and world.market.held_decisions() == []
    assert _lock_record(desk, "seed-1")["sha256"] == lock and _books(world) == before

    def flush_owed(self):
        self._desk_flush_owed = True
        raise M.DeskFlushError("the Desk counter file was replaced but its directory could not be flushed")
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", flush_owed)
        with pytest.raises(M.DeskFlushError) as info:
            world.market.resolve_held_lock("seed-1", decision)
        assert info.value.applied is True and world.market.held_locks() == []
        assert world.market.tick()["recovered"] == [] and _books(world) == before  # not flushed: nothing moves
        assert world.ledger.job_locked("seed-1") is not None
    assert world.market.tick()["recovered"] == ["seed-1"]  # the flush succeeds first, then the J2 refund
    assert _refunds(world) == 1 and world.market.settled_jobs() == []


# ---------------------------------------------------------------- DEFS r17 (V16 audits: the owed Desk flush before any money, the held-lock decision's time, the kept "eligible", a collision on a running market, the ledger's save / bind / load, a migrated held lock)
#
# MUST-FAIL tests fail on the v16 code; GUARD tests pin what r16 already did and r17 must keep.


def _two_dir_world(tmp_path):
    """Two real files in TWO directories (a bound ledger, a Desk file), so that a fault can be injected into the Desk
    file's directory alone: the ledger's own writes and flushes stay real."""
    world = make_world()
    os.mkdir(str(tmp_path / "desk"))
    ledger_path, desk_path = str(tmp_path / "ledger" / "ledger.json"), str(tmp_path / "desk" / "desk.json")
    world.ledger.persist_to(ledger_path)
    world.market = _restart_market(world, desk_path)
    return world, desk_path, ledger_path


def _desk_dir_flush_fails(monkeypatch, desk_path):
    """Fault injection for the flush of the DESK file's directory only: every file is written, flushed and renamed
    for real, the ledger's directory is flushed for real; each fsync of the Desk file's directory raises."""
    import stat as _stat
    folder = os.stat(os.path.dirname(os.path.abspath(desk_path)))
    real, calls = os.fsync, []

    def fsync(fd):
        seen = os.fstat(fd)
        if _stat.S_ISDIR(seen.st_mode) and (seen.st_dev, seen.st_ino) == (folder.st_dev, folder.st_ino):
            calls.append(fd)
            raise OSError(5, "Input/output error")
        return real(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    return calls


def _plus_seconds(utc, seconds):
    moment = datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ") + timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ 1: the owed Desk flush comes before any money

def test_fix17_1_a_positive_window_end_decision_whose_flush_is_owed_moves_no_refund_in_the_same_tick(tmp_path, monkeypatch):
    """MUST-FAIL (the V16 review repro, two real files, a fault in the Desk directory's flush only). A delivered seeded
    task with no mark; the first tick comes at its verdict due time. The tick records the decision "eligible" at the
    window end (renamed into the Desk file; the directory flush fails: the flush is owed) and, in the same tick,
    reaches the no-mark refund. v16 committed that refund: the ledger gained an entry and the Treasury 1 TAO on the
    strength of a Desk record that was not durable. r17: no money moves while the flush is owed; the first tick
    whose flush succeeds makes the refund, once."""
    world, desk, ledger = _two_dir_world(tmp_path)
    _seed_delivered(world)
    window_end = M.add_hours(world.clock.now, world.params.accept_hours)
    before = _books(world)
    world.clock.now = M.add_hours(window_end, DEF.VERDICT_DUE_HOURS)
    calls = _desk_dir_flush_fails(monkeypatch, desk)
    out = world.market.tick()
    assert calls  # the Desk directory flush did fail
    assert _lock_record(desk, "seed-1")["life"]["boundary_decision"]["eligible"] is True  # visible in the file ...
    assert world.market._desk_flush_owed is True  # ... and not durable
    assert _books(world) == before and world.ledger.job_locked("seed-1") is not None  # no money moved
    assert out["overdue"] == [] and world.market.status("seed-1") == M.STATUS_DELIVERED
    assert E.EscrowLedger.load(ledger, world.oracle, world.clock).job_locked("seed-1") is not None  # nor on disk
    assert [row for row in world.market.overdue_errors() if row[0] == "seed-1"]  # listed, tried again
    # FIX-F (an owner ruling; FIX-C C3): the failed folder sync STOPPED the marketplace: it is not ticked again
    # (a stopped marketplace runs no sweep and makes no ledger entry) and nothing moves while it is stopped
    _assert_stopped(world.market)
    with pytest.raises(M.MarketStopped):
        world.market.tick()
    assert _books(world) == before and world.ledger.job_locked("seed-1") is not None
    _disk_works_again(monkeypatch)  # only the fault goes (undo() would also take away the conftest seams)
    world = _cold_restart(world, desk, ledger)  # the new marketplace starts from the files
    assert _lock_record(desk, "seed-1")["life"]["boundary_decision"]["eligible"] is True  # the decision stands
    world.market.tick()  # the flush is durable first
    assert world.market._desk_flush_owed is False
    # FIX-U: the new marketplace keeps no journal, so the job is not in its memory: the RECOVERY sweep closes it from
    # its lock record (_recover_lock, the decision "eligible" kept, no mark, no plan). Its rule: a seeded task with no
    # mark goes back to the Treasury only once 24 h have passed after the LATER of its deadline and its window end
    # (ORPHAN_LOCK_GRACE_HOURS), never at the instant. Before that nothing moves and the lock stays
    held = _lock_record(desk, "seed-1")
    grace_end = M.add_hours(max(held["deadline_utc"], held["life"]["window_end_utc"]), M.ORPHAN_LOCK_GRACE_HOURS)
    assert _refunds(world) == 0 and _books(world) == before and world.ledger.job_locked("seed-1") is not None
    world.clock.now = grace_end
    world.market.tick()
    assert _refunds(world) == 0 and _books(world) == before and world.ledger.job_locked("seed-1") is not None
    world.clock.now = _plus_seconds(grace_end, 1)
    world.market.tick()  # the refund, from the kept decision
    assert _refunds(world) == 1 and world.market.settled_jobs() == [] and world.ledger.job_locked("seed-1") is None
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before[1] + 1 * TAO
    money = _books(world)
    world.market.tick()
    assert _books(world) == money and _refunds(world) == 1  # once only
    world.ledger.verify()


@pytest.mark.parametrize("outcome", ["negative", "positive-marked"])
def test_fix17_1_the_sibling_decisions_move_no_money_while_the_desk_flush_is_owed(tmp_path, monkeypatch, outcome):
    """GUARD (the two controls of the repro above; r16 already held them). A marked seeded task at its window end,
    with the Desk directory's flush failing. Negative (the requester joined): the decision is in the file, the J2
    refund waits for the flush. Positive: the key turns, and the settle (a public call) is refused before the
    ledger moves. When the flush works again each one closes once, by its own rule."""
    world, desk, ledger = _two_dir_world(tmp_path)
    window_end = _seed_mark_then_window(world)
    before = _books(world)
    if outcome == "negative":
        _requester_joins(world)
    world.clock.now = window_end
    _desk_dir_flush_fails(monkeypatch, desk)
    world.market.tick()
    assert _lock_record(desk, "seed-1")["life"]["boundary_decision"]["eligible"] is (outcome != "negative")
    assert world.market._desk_flush_owed is True
    if outcome != "negative":
        with pytest.raises(M.MarketError):
            world.market.settle("seed-1")
    # FIX-A (N3): the window-end write's failed folder sync STOPPED the marketplace; the stopped one is not ticked
    # again (its memory may differ from the file) and moves no money
    _assert_stopped(world.market)
    assert _books(world) == before and world.ledger.job_locked("seed-1") is not None
    assert E.EscrowLedger.load(ledger, world.oracle, world.clock).job_locked("seed-1") is not None
    _disk_works_again(monkeypatch)
    world = _cold_restart(world, desk, ledger)  # FIX-A: the new marketplace starts from the files
    assert _lock_record(desk, "seed-1")["life"]["boundary_decision"]["eligible"] is (outcome != "negative")  # stands
    world.market.tick()  # each one closes once, by its own rule (the decision kept in the lock record)
    if outcome == "negative":
        assert _refunds(world) == 1 and world.market.settled_jobs() == []
    else:
        assert _refunds(world) == 0 and len(world.market.settled_jobs()) == 1
    assert world.ledger.job_locked("seed-1") is None and world.market._desk_flush_owed is False
    world.ledger.verify()


def test_fix17_1_a_cold_restart_does_not_take_a_visible_desk_file_for_a_durable_one(tmp_path, monkeypatch):
    """MUST-FAIL (the cold half of the V16 review finding). The decision "eligible" is renamed into the Desk file, its
    directory flush fails, and the process dies; the fault is still there at the restart. v16 forgot the owed flush
    with the process (the flag lived in memory) and the recovery made the no-mark refund from a file that only
    READ well. r17: the start flushes the file it read and its directory; while that fails the flush is owed from
    the start, the daily report says so, and the recovery moves nothing. The first good flush lets it close once."""
    world, desk, ledger = _two_dir_world(tmp_path)
    _seed_delivered(world)
    window_end = M.add_hours(world.clock.now, world.params.accept_hours)
    world.clock.now = window_end
    _desk_dir_flush_fails(monkeypatch, desk)
    # FIX-A (N3): the key's decision is renamed, not flushed: the marketplace STOPS (the sweep lists it, no key turns
    # on the stopped memory)
    assert world.market.auto_accept() == []
    assert _lock_record(desk, "seed-1")["life"]["boundary_decision"]["eligible"] is True  # visible in the file
    assert world.market._desk_flush_owed is True
    _assert_stopped(world.market)
    before = _books(world)
    world = _cold_restart(world, desk, ledger)  # the process dies; the storage fault is still there
    assert world.market._desk_flush_owed is True and world.market.daily_report()["desk_flush_owed"] is True
    world.clock.now = M.add_hours(window_end, 24 * 30)
    assert world.market.tick()["recovered"] == [] and _books(world) == before
    assert world.ledger.job_locked("seed-1") is not None
    assert [row for row in world.market.overdue_errors() if row[0] == "seed-1"]
    _disk_works_again(monkeypatch)  # FIX-A: only the fault goes (undo() would also take away the conftest seams)
    # FIX-F (an owner ruling; FIX-C C3): the tick's owed-flush retry under the fault STOPPED this marketplace
    # too, so it is started again from the files (a stopped marketplace runs no sweep); the files still hold it
    assert _books(world) == before and world.ledger.job_locked("seed-1") is not None
    world = _cold_restart(world, desk, ledger)
    assert world.market.tick()["recovered"] == ["seed-1"]
    assert world.market._desk_flush_owed is False and _refunds(world) == 1 and world.market.settled_jobs() == []
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == before[1] + 1 * TAO
    world.ledger.verify()


# ------------------------------------------------------------------ 2: the time of a signed held-lock decision

def test_fix17_2_a_held_lock_decision_dated_after_the_market_time_or_too_old_is_refused(tmp_path):
    """MUST-FAIL (V16 review L1, reproduced; review L3). "Not after now" means not one second after the market time (v16
    took up to 600 s ahead), and a decision older than HELD_DECISION_MAX_AGE_HOURS is refused (v16: any age). Each
    refusal changes nothing; a decision exactly at the age limit is taken."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.clock.now = now = M.add_hours(window_end, M.HELD_DECISION_MAX_AGE_HOURS + 2)
    # defs r18d (an owner ruling as answered by an owner ruling): "72 hours old or more" is refused: exactly 72 h is out
    # of time and 71:59:59 is taken. Up to r18c this test took a decision exactly AT the limit; that line is turned round
    bad = {"one-second-ahead": _plus_seconds(now, 1), "inside-the-old-skew": _plus_seconds(now, 600),
           "too-old": M.add_hours(window_end, 1), "exactly-72-hours": M.add_hours(now, -M.HELD_DECISION_MAX_AGE_HOURS)}
    for name, when in bad.items():
        with pytest.raises(M.MarketError, match="decided_utc"):
            world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock,
                                                                    decided_utc=when))
        assert _books(world) == before and world.market.held_locks() == ["seed-1"], name
        assert _lock_record(desk, "seed-1")["sha256"] == lock and world.market.held_decisions() == [], name
    oldest = _plus_seconds(M.add_hours(now, -M.HELD_DECISION_MAX_AGE_HOURS), 1)  # 71:59:59 old
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock, decided_utc=oldest))
    assert world.market.held_locks() == [] and _books(world) == before  # taken; the call moves no money


# ------------------------------------------------------------------ 3: a kept "eligible" is final (an owner ruling)

def test_fix17_3_an_eligible_decision_on_record_is_final_when_the_requester_joins_later(tmp_path, monkeypatch):
    """MUST-FAIL (V16 review L1). The record says the requester was eligible at the window end; the job in memory shows
    no key (a later step failed and its fields were put back); the requester then joins. v16 read the member list
    again and tried to record "not eligible" over the kept decision: refused on every pass, an endless error, the
    job never closed. r17 decides from the record: the key turns by silence, no J2 refund, no error."""
    world, path = _fix11_market(tmp_path)
    _seed_delivered(world)
    window_end = M.add_hours(world.clock.now, world.params.accept_hours)
    world.clock.now = window_end
    # defs r18 (review V17 L5): the state is made by the real code, not by resetting four job fields by hand: the step
    # stops right AFTER its Desk write (the decision "eligible" is in the file), before the key stands in memory
    real = M.Marketplace._note_silence

    def stops_after_the_write(self, job):
        real(self, job)
        raise M.MarketError("the step after the Desk write failed")
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_note_silence", stops_after_the_write)
        assert world.market.auto_accept() == []
    decision = _lock_record(path, "seed-1")["life"]["boundary_decision"]
    assert decision["eligible"] is True
    job = world.market._jobs["seed-1"]
    assert (job.accept_bp, job.share_how, job.key_utc) == (None, None, None)  # the key does not stand in memory
    assert [row for row in world.market.overdue_errors() if row[0] == "seed-1"]  # the failed step is listed
    _requester_joins(world)
    before = _books(world)
    out = world.market.tick()
    assert out["silence"] == ["seed-1"] and [row for row in world.market.overdue_errors() if row[0] == "seed-1"] == []
    assert job.accept_bp == 10000 and job.share_how == DEF.HOW_SILENCE and job.key_utc == window_end
    record = _lock_record(path, "seed-1")
    assert record["life"]["boundary_decision"] == decision and record["sha256"] == M.lock_life_sha256(record)
    assert record["life"]["silence_realized"] == {"key_utc": window_end, "requester_eligible": True}
    assert _books(world) == before and world.market.daily_report()["requester_refunds"] == []  # not a J2 refund
    assert world.market.tick()["silence"] == [] and world.market.overdue_errors() == []


# ------------------------------------------------------------------ 4: a path change on a running market

def test_fix17_4_a_collision_that_appears_on_a_running_market_refuses_every_ledger_write(tmp_path):
    """MUST-FAIL (V16 review L2). A job is posted; THEN the Desk file's write path becomes the ledger file (a hard
    link). v16 refused its Desk writes and its tick, but a public call outside tick (expire) and a direct call on
    the ledger still wrote the ledger. r17: the ledger asks the marketplace before every entry: nothing is
    written, the book on disk is unchanged; once the collision is gone the same call works."""
    world, desk, ledger = _disk_world(tmp_path)
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    os.link(ledger, desk + ".tmp")  # the Desk file's write path IS the ledger file now
    assert world.market._store_collisions() != []
    book, entries = _file_bytes(ledger), len(world.ledger.entries)
    world.clock.now = M.add_hours(deadline, 1)
    with pytest.raises(M.MarketError):
        world.market.expire()
    # defs r18 (review V17, review V17 LOW): the bare raises above takes any first error of expire(); the route is pinned by
    # the per-job row: THIS job's refund was tried and refused by the ledger gate for the collision
    rows = [error for job, _utc, error in world.market.overdue_errors() if job == "job-o"]
    assert len(rows) == 1 and "could not be refunded" in rows[0] and "share a path" in rows[0]
    with pytest.raises(E.EscrowError, match="share a path"):
        world.fund("bob", 1)
    with pytest.raises(E.EscrowError, match="share a path"):
        world.ledger.refund("job-o")
    assert len(world.ledger.entries) == entries and world.ledger.job_locked("job-o") is not None
    assert world.market.status("job-o") == M.STATUS_OPEN and _file_bytes(ledger) == book
    os.remove(desk + ".tmp")
    assert world.market.expire() == ["job-o"] and _refunds(world) == 1
    assert [job for job, _utc, _error in world.market.overdue_errors() if job == "job-o"] == []  # defs r18: the row is gone
    world.ledger.verify()


def test_fix17_4_a_ledger_is_not_bound_or_saved_over_the_desk_file_and_not_bound_twice(tmp_path):
    """MUST-FAIL. With a marketplace on it, a ledger is not bound or saved at the Desk file or at the Desk file's
    write path once the Desk file exists (v16: persist_to wrote the ledger over the Desk file), and a bound ledger
    is not bound again to another path. Nothing is written by a refusal."""
    world, path = _fix11_market(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    desk_bytes = _file_bytes(path)  # the Desk file exists
    for call in (world.ledger.persist_to, world.ledger.save):
        for target in (path, path + ".tmp"):
            with pytest.raises(E.EscrowError, match="other book"):
                call(target)
    assert _file_bytes(path) == desk_bytes and world.ledger.durable is False and not os.path.exists(path + ".tmp")
    ledger = str(tmp_path / "ledger.json")
    world.ledger.persist_to(ledger)
    world.ledger.persist_to(ledger)  # the same path again changes nothing
    with pytest.raises(E.EscrowError, match="another path"):
        world.ledger.persist_to(str(tmp_path / "elsewhere.json"))
    assert world.ledger.durable_path == ledger and not os.path.exists(str(tmp_path / "elsewhere.json"))
    world.ledger.save(str(tmp_path / "copy.json"))  # a copy elsewhere is still a plain save
    _restart_market(world, path)  # the Desk file still loads


# ------------------------------------------------------------------ 5: the ledger's save, bind and durable load

def test_fix17_5_a_fenced_ledger_is_not_saved_or_bound_anywhere(tmp_path, monkeypatch):
    """MUST-FAIL (V15 review finding 3, V16 R1). A ledger whose last commit is uncertain is fenced: v16 refused its
    entries but save() and persist_to() still wrote its memory (maybe one entry behind) over the file. r17: both go
    through the fence: CommitUncertain, and no file is written."""
    world = make_world()
    path, other = str(tmp_path / "ledger.json"), str(tmp_path / "other.json")
    world.fund("ann", 1)
    world.ledger.persist_to(path)
    _ledger_write_faults(monkeypatch, [_dir_fails, None])
    with pytest.raises(E.CommitUncertain):
        world.fund("bob", 1)
    monkeypatch.undo()
    assert world.ledger.commit_uncertain is not None
    book = _file_bytes(path)
    for call in (world.ledger.save, world.ledger.persist_to):
        for target in (path, other):
            with pytest.raises(E.CommitUncertain):
                call(target)
    assert _file_bytes(path) == book and not os.path.exists(other)
    E.EscrowLedger.load(path, world.oracle, world.clock, durable=True).verify()  # only a fresh load clears the fence


def test_fix17_5_a_durable_load_flushes_the_file_and_its_directory_or_binds_nothing(tmp_path, monkeypatch):
    """MUST-FAIL (V15 review finding 3, V16 R1). load(durable=True) makes the book it read a durable head: the file and
    its directory are flushed (v16: neither). If the flush fails no ledger is bound. A plain load flushes nothing."""
    world = make_world()
    path = str(tmp_path / "ledger.json")
    world.fund("ann", 1)
    world.ledger.persist_to(path)
    folders = _dir_flush_fails(monkeypatch, fail=lambda n: False)
    E.EscrowLedger.load(path, world.oracle, world.clock)
    assert len(folders) == 0
    loaded = E.EscrowLedger.load(path, world.oracle, world.clock, durable=True)
    assert len(folders) == 1 and loaded.durable is True
    monkeypatch.undo()
    _dir_flush_fails(monkeypatch)  # every directory flush fails
    with pytest.raises(E.EscrowError, match="durable at load"):
        E.EscrowLedger.load(path, world.oracle, world.clock, durable=True)
    assert E.EscrowLedger.load(path, world.oracle, world.clock).durable is False


# ------------------------------------------------------------------ 6: a migrated held lock, by the same signed path

def _migrated_held_lock(tmp_path):
    """An open lock of an older Desk file that the migration did NOT attest as never delivered: life "held". Two real
    files; the marketplace knows the Council key's address (the key itself stays with the test)."""
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    world.fund("ann", 10)
    deadline = M.add_hours(world.clock.now, 30)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=deadline))
    data = _desk(desk)
    del data[M.LOCK_DUE_KEY]
    _write_desk(desk, data)
    world.ledger = E.EscrowLedger.load(ledger, world.oracle, world.clock, durable=True)
    world.market = _council_market(world, desk, council)
    world.market.migrate_legacy_desk(open_locks={"job-o": {"deadline_utc": deadline, "never_delivered": False}})
    assert world.market.held_locks() == ["job-o"] and _lock_record(desk, "job-o")["life"] == {"state": M.LIFE_HELD}
    return world, desk, ledger, council, deadline


def test_fix17_6_a_migrated_held_lock_is_resolved_by_the_same_signed_path_as_never_delivered(tmp_path):
    """MUST-FAIL (V16 R2). v16 had no way to resolve a migrated held lock. r17: the configured signer's decision
    "never-delivered" for the exact held record is written into the record and moves NO money; it survives a cold
    restart; the never-delivered rule then sends the lock back to its payer after deadline + 24 h, once. Another
    signer, an eligibility decision and a second decision are refused."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    ann, entries = E.party(world.addr("ann")), len(world.ledger.entries)
    lock = _lock_record(desk, "job-o")["sha256"]
    for wrong in (M.HELD_ELIGIBLE, M.HELD_INELIGIBLE):
        with pytest.raises(M.MarketError, match="never-delivered"):
            world.market.resolve_held_lock("job-o", _held_decision(world, council, wrong, lock, job_id="job-o"))
    with pytest.raises(M.MarketError, match="refused"):
        world.market.resolve_held_lock("job-o", _held_decision(world, throwaway_keypair(), M.HELD_NEVER_DELIVERED, lock,
                                                               job_id="job-o"))
    with pytest.raises(M.MarketError, match="lock_sha256"):
        world.market.resolve_held_lock("job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, H, job_id="job-o"))
    assert world.market.held_locks() == ["job-o"] and _lock_record(desk, "job-o")["sha256"] == lock
    assert world.market.held_decisions() == []
    row = world.market.resolve_held_lock("job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, lock,
                                                                 job_id="job-o"))
    assert len(world.ledger.entries) == entries and world.ledger.job_locked("job-o") is not None  # no money moved
    record = _lock_record(desk, "job-o")
    assert record["life"] == {"state": M.LIFE_HELD, "decision": {
        "decision": M.HELD_NEVER_DELIVERED, "decided_utc": world.clock.now, "recorded_utc": world.clock.now,
        "by": M.BOUNDARY_BY_PERSON, "decision_sha256": row["decision_sha256"]}}
    assert record["sha256"] == M.lock_life_sha256(record) and world.market.held_locks() == []
    report = world.market.daily_report()
    assert report["held_decisions"][0]["decision"] == M.HELD_NEVER_DELIVERED
    assert [item["state"] for item in report["lock_life"]] == ["never-delivered-by-decision"]
    with pytest.raises(M.MarketError, match="not a lock held"):
        world.market.resolve_held_lock("job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, record["sha256"],
                                                               job_id="job-o"))
    assert world.market.tick()["recovered"] == [] and world.ledger.job_locked("job-o") is not None  # before deadline + 24 h
    # defs r18b (review V18 M3): the recovery needs the configured signer; the restart is made WITH the Council address
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_locks() == [] and world.ledger.job_locked("job-o") is not None
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-o"]
    assert _refunds(world) == 1 and world.ledger.balance(ann, "TAO") == 10 * TAO
    done = world.market.daily_report()["recovered"][0]
    assert done["outcome"] == "orphan-refund" and done["held_decision"]["decision_sha256"] == row["decision_sha256"]
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 1  # once only
    world.ledger.verify()


def test_fix17_6_never_delivered_is_not_a_decision_for_a_lock_held_for_the_requesters_eligibility(tmp_path):
    """MUST-FAIL (the new decision word exists only in r17). A lock held under the ruling (a delivered seeded task) is
    never turned into "never delivered": that decision is refused for it and nothing changes."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    with pytest.raises(M.MarketError, match="requester-eligible or requester-ineligible"):
        world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_NEVER_DELIVERED, lock))
    assert _books(world) == before and world.market.held_locks() == ["seed-1"]
    assert _lock_record(desk, "seed-1")["sha256"] == lock and world.market.held_decisions() == []


@pytest.mark.parametrize("bad", ["another-decision", "by-process", "no-hash", "recorded-before-decided", "extra-key"])
def test_fix17_6_desk_load_refuses_a_malformed_decision_on_a_migrated_held_lock(tmp_path, bad):
    """MUST-FAIL (form; it needs the r17 record). The decision kept on a migrated held lock is "never-delivered", by a
    person, with the hash of the signed record, recorded not before it was decided, and nothing else."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    lock = _lock_record(desk, "job-o")["sha256"]
    world.market.resolve_held_lock("job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, lock, job_id="job-o"))
    _restart_market(world, desk)  # the record as written loads
    data = _desk(desk)
    decision = data[M.LOCK_DUE_KEY]["job-o"]["life"]["decision"]
    if bad == "another-decision":
        decision["decision"] = "delivered"
    elif bad == "by-process":
        decision["by"] = M.BOUNDARY_BY_PROCESS
    elif bad == "no-hash":
        decision["decision_sha256"] = None
    elif bad == "recorded-before-decided":
        decision["recorded_utc"] = M.add_hours(decision["decided_utc"], -1)
    else:
        decision["note"] = "x"
    data[M.LOCK_DUE_KEY]["job-o"]["sha256"] = M.lock_life_sha256(data[M.LOCK_DUE_KEY]["job-o"])
    _write_desk(desk, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _restart_market(world, desk)


# ---------------------------------------------------------------- DEFS r18 (V17 audits: one ledger binding with an explicit handover, reserved and real Desk paths, the kept signed held-lock decision, the flush-first kinds)
#
# MUST-FAIL tests fail on the v17 code; GUARD tests pin what r17 already did and r18 must keep.


# ------------------------------------------------------------------ 3: the signed held-lock decision is kept for ever

def test_fix18_3_the_signed_decision_is_kept_for_ever_and_the_refund_names_it(tmp_path):
    """MUST-FAIL (review V17 finding 3). v17 kept the signed envelope in the memory of the process that took it; the lock
    record kept its hash and was pruned with the refund, and the refund note named nothing. r18: the whole signed
    record is in the Desk file from the write of the decision on and is never pruned; the ledger refund names it by
    its hash; a start checks every such refund against the kept records and lists one that nothing proves."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    lock = _lock_record(desk, "job-o")["sha256"]
    signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, lock, job_id="job-o")
    row = world.market.resolve_held_lock("job-o", signed)
    kept = _desk(desk)[M.HELD_PROOFS_KEY]
    assert set(kept) == {"job-o"} and set(kept["job-o"]) == set(M.HELD_PROOF_FIELDS)
    assert kept["job-o"]["envelope"] == signed and kept["job-o"]["decision_sha256"] == row["decision_sha256"]
    assert world.market.held_lock_proofs() == [kept["job-o"]]
    # another process: it took no decision itself, the file holds it (defs r18b, review V18 M3: it knows the signer)
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_lock_proofs() == [kept["job-o"]] and world.market.held_decisions() == []
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-o"]
    refund = [entry for entry in world.ledger.entries if entry.kind == E.KIND_REFUND]
    assert len(refund) == 1 and refund[0].note == M.HELD_REFUND_NOTE + row["decision_sha256"]
    world.market._save_desk_counts()
    data = _desk(desk)
    assert "job-o" not in data.get(M.LOCK_DUE_KEY, {}) and data[M.HELD_PROOFS_KEY] == kept  # the record is gone, the proof stays
    world = _cold_restart(world, desk, ledger)
    assert world.market.held_refund_problems() == [] and world.market.daily_report()["held_lock_proofs"] == 1
    assert world.market.daily_report()["held_refund_problems"] == []
    del data[M.HELD_PROOFS_KEY]  # the Desk file loses the signed record: the replay at start finds the refund
    _write_desk(desk, data)
    world = _cold_restart(world, desk, ledger)
    missing = world.market.held_refund_problems()
    assert len(missing) == 1 and "job-o" in missing[0] and "held-lock proofs" in missing[0]
    assert missing[0] in world.market.activation_problems()
    assert world.market.daily_report()["held_refund_problems"] == missing


@pytest.mark.parametrize("damage", ["proof-removed", "another-decision-word", "another-job", "a-changed-time",
                                    "a-broken-signature"])
def test_fix18_3_a_persons_decision_moves_money_only_while_its_signed_record_is_kept(tmp_path, damage):
    """MUST-FAIL (review V17 finding 3, V16 review L2). A lock record that names a person's decision carries only a hash. r18:
    without the kept signed record of that hash the recovery moves nothing (listed, tried again); and a kept record
    that does not open again in full (the word, the job, the time, the signature) refuses the start."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    data = _desk(desk)
    proof = data[M.HELD_PROOFS_KEY]["seed-1"]
    if damage == "proof-removed":
        del data[M.HELD_PROOFS_KEY]
        _write_desk(desk, data)
        world = _cold_restart(world, desk, ledger)
        assert world.market.tick()["recovered"] == [] and _books(world) == before
        assert world.ledger.job_locked("seed-1") is not None
        assert any(job == "seed-1" and "held-lock proofs" in error for job, _utc, error in world.market.overdue_errors())
        return
    if damage == "another-decision-word":
        proof["decision"] = M.HELD_ELIGIBLE
    elif damage == "another-job":
        data[M.HELD_PROOFS_KEY] = {"seed-2": dict(proof)}
    elif damage == "a-changed-time":
        proof["decided_utc"] = M.add_hours(proof["decided_utc"], -1)
    else:
        other = _held_decision(world, council, M.HELD_ELIGIBLE, lock)
        proof["envelope"] = dict(proof["envelope"], signature=other["signature"])
    _write_desk(desk, data)
    with pytest.raises(M.MarketError, match="held-lock proofs"):
        _restart_market(world, desk)
    assert _books(world) == before


# ------------------------------------------------------------------ 1: one binding, an explicit handover, no stale instance

def test_fix18_1_the_ledger_has_one_gate_and_a_replaced_marketplace_is_stale(tmp_path):
    """MUST-FAIL (review V17 M1). v17: the newest live gate was asked, any marketplace or callback could register beside
    it, and the gate went away with its marketplace. r18: one gate, held strongly; another gate only by a handover
    that names the old one; a second marketplace with another or no Desk path is refused and changes nothing; a
    restart on the same Desk path takes the binding, and the replaced marketplace then refuses every use."""
    world, desk, ledger = _disk_world(tmp_path)
    old = world.market
    assert world.ledger.gate == old._ledger_gate
    with pytest.raises(E.EscrowError, match="explicit handover"):
        world.ledger.bind_gate(lambda kind, target=None: None)
    for other in (str(tmp_path / "other-desk.json"), None):
        with pytest.raises(M.MarketError, match="different or no Desk path"):
            _restart_market(world, other)
    assert world.ledger.gate == old._ledger_gate and isinstance(old.tick(), dict)  # nothing was handed over
    new = _restart_market(world, desk)  # the same two books, started again: the one handover
    assert world.ledger.gate == new._ledger_gate and world.ledger.gate.__self__ is new
    for use in (old.tick, old._save_desk_counts, lambda: old._ledger):
        with pytest.raises(M.MarketError, match="stale"):
            use()
    assert isinstance(new.tick(), dict)


# ------------------------------------------------------------------ 2: reserved Desk paths, real paths only

def test_fix18_2_the_desk_paths_are_reserved_while_the_desk_file_is_absent(tmp_path):
    """MUST-FAIL (review V17 M2). v17 refused a ledger at the Desk file or its write path only once the Desk file existed.
    r18: both paths belong to the Desk from the start of the marketplace; a bind or a save there writes nothing."""
    world, path = _fix11_market(tmp_path)
    assert not os.path.exists(path)  # the Desk file does not exist yet
    for call in (world.ledger.persist_to, world.ledger.save):
        for target in (path, path + ".tmp"):
            with pytest.raises(E.EscrowError, match="other book"):
                call(target)
    assert world.ledger.durable is False and not os.path.exists(path) and not os.path.exists(path + ".tmp")


def test_fix18_2_a_desk_path_that_is_a_link_is_refused_at_the_start_and_at_every_write(tmp_path):
    """MUST-FAIL (review V17 M2). The Desk file is bound at its real path only: a path through a linked folder and a link
    at the file are refused before anything is read; a link put at the write path later refuses the next write,
    and nothing is written through it."""
    world = make_world()
    folder = str(tmp_path / "real")
    os.mkdir(folder)
    os.symlink(folder, str(tmp_path / "alias"))
    desk = os.path.join(folder, "desk.json")
    link = str(tmp_path / "desk-link.json")
    os.symlink(desk, link)
    for aliased in (str(tmp_path / "alias" / "desk.json"), link):
        with pytest.raises(M.MarketError, match="not bound to this path"):
            _restart_market(world, aliased)
    world.market = _restart_market(world, desk)
    world.market._save_desk_counts()
    assert os.path.isfile(desk)
    elsewhere = str(tmp_path / "elsewhere.json")
    os.symlink(elsewhere, desk + ".tmp")  # the write path becomes a link
    with pytest.raises(M.MarketError, match="cannot be written"):
        world.market._save_desk_counts()
    assert not os.path.exists(elsewhere)
    os.remove(desk + ".tmp")
    world.market._save_desk_counts()


# ------------------------------------------------------------------ 5: the flush-first kinds; the flush inside a ledger call

def test_fix18_5_an_owed_desk_flush_is_made_inside_the_ledger_call_and_bonds_wait_for_it_too(tmp_path, monkeypatch):
    """MUST-FAIL for the bond entries (review V17 L3: v17 held only lock, settle and refund); GUARD for the rest (review V17
    L4: the gate's Desk write inside a ledger call had no test). While the Desk directory's flush fails, a refund
    and both bond entries are refused with nothing written; a deposit is not held. Once the flush works, ONE Desk
    write is made inside the ledger call, before the entry: the flag is cleared, the entry is taken once."""
    world, desk, ledger = _two_dir_world(tmp_path)
    world.fund("ann", 10)
    world.market.post_job(world.job("ann", "job-o", 1, deadline_utc=M.add_hours(world.clock.now, 30)))
    ann = world.addr("ann")
    with monkeypatch.context() as patch:
        calls = _desk_dir_flush_fails(patch, desk)
        with pytest.raises(M.MarketError, match=_STOP):  # FIX-A (N3): the failed folder sync STOPS the marketplace
            world.market._save_desk_counts()
        assert calls and world.market._desk_flush_owed is True
        _assert_stopped(world.market)
        entries, book = len(world.ledger.entries), _file_bytes(ledger)
        # FIX-F (an owner ruling; FIX-C C3): the marketplace is STOPPED, so its ledger gate takes no entry of
        # any kind: the refund and both bond entries are refused with nothing written (the MUST-FAIL half: bonds wait
        # too), and a deposit as well (r18 let a deposit through an owed flush; a STOPPED marketplace moves nothing)
        for refused in (lambda: world.ledger.refund("job-o"), lambda: world.ledger.post_bond(ann, "TAO", TAO),
                        lambda: world.ledger.return_bond(ann, "TAO", TAO), lambda: world.fund("bob", 1)):
            with pytest.raises((E.EscrowError, M.MarketError), match="STOPPED|not flushed"):
                refused()
        assert len(world.ledger.entries) == entries and _file_bytes(ledger) == book
        assert world.market._desk_flush_owed is True and world.ledger.job_locked("job-o") is not None
        # FIX-A (N3): the stopped marketplace is replaced by a new one started from the files while the fault is still
        # there: the start cannot flush the Desk file it read, so the flush is owed from the start (DEFS r17)
        world = _cold_restart(world, desk, ledger)
        assert world.market._desk_flush_owed is True and world.market._write_stop is None
    seen = []
    real = M.Marketplace._save_desk_counts

    def spy(self):
        seen.append((len(world.ledger.entries), self._desk_flush_owed))
        return real(self)
    entries = len(world.ledger.entries)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", spy)
        world.ledger.post_bond(ann, "TAO", TAO)
    assert seen == [(entries, True)]  # one Desk write, inside the ledger call, before the entry was taken
    assert world.market._desk_flush_owed is False and len(world.ledger.entries) == entries + 1
    assert world.ledger.entries[-1].kind == E.KIND_BOND_POST and world.ledger.job_locked("job-o") is not None
    world.ledger.verify()
    E.EscrowLedger.load(ledger, world.oracle, world.clock).verify()
    _restart_market(world, desk)  # the Desk file that was written inside the ledger call loads


# ---------------------------------------------------------------- DEFS r18b (V18 audits: review M-A, L-B, L-D; review M1, M2, M3, L1, L2)
#
# MUST-FAIL tests fail on the r18 code, and on its BEHAVIOUR: each one reaches the line that r18 gets wrong before it
# names anything that only r18b has (review V18 L2). GUARD tests pin what r18 already did.

R17_HELD_REFUND_NOTE = "migrated held lock: never delivered by a signed decision, deadline passed (DEFS r17)"


# ------------------------------------------------------------------ review M-A: no handover from a Desk-less marketplace that holds jobs

def test_fix18b_ma_a_deskless_marketplace_with_an_open_job_is_not_replaced_on_its_ledger(tmp_path):
    """MUST-FAIL (review V18 M-A). r18: a marketplace with no Desk path could always be replaced; its open job was gone
    with it and the lock was left with no record. r18b: refused while it has an open job or the ledger an open
    lock; nothing is changed. GUARD: a Desk-less marketplace that holds nothing is replaced, as before."""
    world = make_world()
    world.fund("ann", 10)
    old = world.market
    old.post_job(world.job("ann", "job-o", 1))
    desk = str(tmp_path / "desk.json")
    for path in (desk, None):
        with pytest.raises(M.MarketError, match="open jobs or open locks"):
            _restart_market(world, path)
    assert world.ledger.gate.__self__ is old and not os.path.exists(desk)
    assert old.status("job-o") == M.STATUS_OPEN and world.ledger.job_locked("job-o") is not None
    assert isinstance(old.tick(), dict)  # it is still the one writer
    empty = make_world()
    new = _restart_market(empty, str(tmp_path / "empty.json"))
    assert empty.ledger.gate.__self__ is new


# ------------------------------------------------------------------ review L-B: a replaced marketplace refuses every public method

def test_fix18b_lb_a_replaced_marketplace_refuses_every_public_method(tmp_path):
    """MUST-FAIL (review V18 L-B). r18 refused the ledger, tick() and the Desk write of a replaced marketplace; its other
    public methods still answered from memory. r18b: every public method refuses."""
    world, desk, ledger = _disk_world(tmp_path)
    world.fund("ann", 10)
    old = world.market
    old.post_job(world.job("ann", "job-o", 1))
    new = _restart_market(world, desk)
    for use in (lambda: old.status("job-o"), lambda: old.job_record("job-o"), old.held_locks, old.held_reasons,
                old.daily_report, old.drain_outbox, old.outbox, old.journal, old.open_jobs, old.incidents,
                old.activation_problems, old.overdue_errors, old.held_decisions, old.tick):
        with pytest.raises(M.MarketError, match="stale"):
            use()
    assert isinstance(new.daily_report(), dict) and new.held_locks() == []
    public = [name for name, member in vars(M.Marketplace).items()
              if not name.startswith("_") and callable(member) and not isinstance(member, (staticmethod, classmethod))]
    assert len(public) > 40 and all(hasattr(getattr(M.Marketplace, name), "__wrapped__") for name in public)


# ------------------------------------------------------------------ review M1: the handover

def test_fix18b_m1_a_construction_that_loses_the_handover_never_makes_the_old_marketplace_a_writer_again(tmp_path):
    """MUST-FAIL (review V18 M1). Two constructions see the same old marketplace. One takes the ledger. r18: the other,
    refused by the ledger, cleared the stale mark the winner had set, and the old marketplace wrote the Desk file
    and moved money again under the winner's gate. r18b: staleness follows the ledger's gate; a loser undoes
    nothing. Made deterministic: the winner is built inside the loser's own bind call."""
    world, desk, ledger = _disk_world(tmp_path)
    old = world.market
    real, winner = world.ledger.bind_gate, []

    def racing(gate, *, replaces=None):
        if not winner:
            winner.append(None)
            winner[0] = _restart_market(world, desk)  # another construction that saw the same old marketplace: it wins
        return real(gate, replaces=replaces)
    world.ledger.bind_gate = racing
    try:
        with pytest.raises(M.MarketError, match="binding is refused"):
            _restart_market(world, desk)
    finally:
        del world.ledger.bind_gate
    assert world.ledger.gate.__self__ is winner[0]
    for use in (old.tick, old._save_desk_counts, lambda: old._ledger):
        with pytest.raises(M.MarketError, match="stale"):
            use()
    assert isinstance(winner[0].tick(), dict)


def test_fix18b_m1_a_desk_write_between_the_read_and_the_handover_refuses_the_start(tmp_path, monkeypatch):
    """MUST-FAIL (review V18 M1). The new marketplace has read the Desk file; the old one finishes one more Desk write; then
    the binding is swapped. r18: the new marketplace started on the snapshot that missed that write. r18b: the
    start fails (nothing is written by it), the old marketplace is stale, and the next start reads the file again."""
    world, desk, ledger = _disk_world(tmp_path)
    old = world.market
    old._save_desk_counts()
    real = M.Marketplace._handover_check

    def then_the_old_one_writes(self, book):
        out = real(self, book)  # the Desk file was read just before this pre-check
        if "2026-01-01" not in old._desk_posts:
            old._desk_posts["2026-01-01"] = old._blank_day()
            old._save_desk_counts()
        return out
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_handover_check", then_the_old_one_writes)
        with pytest.raises(M.MarketError, match="changed between its read and the handover"):
            _restart_market(world, desk)
    assert "2026-01-01" in _desk(desk)  # the old marketplace's write is in the file
    with pytest.raises(M.MarketError, match="stale"):
        old._save_desk_counts()
    new = _restart_market(world, desk)  # the next start reads the file again and takes the ledger over
    assert "2026-01-01" in new._desk_posts and world.ledger.gate.__self__ is new and isinstance(new.tick(), dict)


# ------------------------------------------------------------------ review M2: one file, read and bound; a fresh write path

def test_fix18b_m2_a_durable_load_binds_exactly_the_file_it_read(tmp_path, monkeypatch):
    """MUST-FAIL (review V18 M2). (1) A path spelled with ".." after a linked folder: r18 checked and bound the lexical
    reading and read the walked one (two files). r18b refuses the spelling, for the ledger's load and bind and for
    the Desk path. (2) The file at the path is replaced while the book is read: r18 bound the name; r18b binds only
    the file it read (device and inode) and refuses."""
    world = make_world()
    a, b = tmp_path / "a", tmp_path / "b"
    (b / "deep").mkdir(parents=True)
    a.mkdir()
    os.symlink(str(b / "deep"), str(a / "link"))
    lexical, walked = str(a / "ledger.json"), str(b / "ledger.json")
    world.ledger.save(lexical)
    world.fund("ann", 1)
    world.ledger.save(walked)  # another book: one entry more
    spelled = str(a / "link" / ".." / "ledger.json")
    assert os.path.abspath(spelled) == lexical and os.path.samefile(spelled, walked)
    with pytest.raises(E.EscrowError, match="no ledger is bound"):
        E.EscrowLedger.load(spelled, world.oracle, world.clock, durable=True)
    with pytest.raises(E.EscrowError, match="not bound to this path"):
        world.ledger.persist_to(str(a / "link" / ".." / "new-ledger.json"))
    assert world.ledger.durable is False and not os.path.exists(str(b / "new-ledger.json"))
    with pytest.raises(M.MarketError, match="not bound to this path"):
        _restart_market(make_world(), str(a / "link" / ".." / "desk.json"))
    assert E.EscrowLedger.load(spelled, world.oracle, world.clock).durable is False  # a plain load binds nothing, as before
    path, other = str(tmp_path / "ledger.json"), str(tmp_path / "other.json")
    world.ledger.save(path)
    world.ledger.save(other)
    real = E.EscrowLedger.from_dict.__func__

    def replaced_meanwhile(cls, raw, oracle, clock):
        os.replace(other, path)  # the name now stands for another file than the one that is being read
        return real(cls, raw, oracle, clock)
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "from_dict", classmethod(replaced_meanwhile))
        with pytest.raises(E.EscrowError, match="not the file that was read"):
            E.EscrowLedger.load(path, world.oracle, world.clock, durable=True)
    assert E.EscrowLedger.load(path, world.oracle, world.clock, durable=True).durable is True  # read again: bound


def test_fix18b_m2_a_second_name_of_a_book_at_its_write_path_does_not_empty_the_book(tmp_path, monkeypatch):
    """MUST-FAIL (review V18 M2). <file>.tmp is a second NAME of the book itself (a hard link), for the ledger and for the
    Desk file. r18 opened it for writing: the book was overwritten before the rename, so a write that failed at the
    rename had already changed the book. r18b removes the name and writes a new file: a failed write leaves the
    book byte for byte as it was, and the next write works."""
    world, desk, ledger = _two_dir_world(tmp_path)
    world.market._save_desk_counts()
    for book in (ledger, desk):
        os.link(book, book + ".tmp")
    ledger_bytes, desk_bytes = _file_bytes(ledger), _file_bytes(desk)
    entries = len(world.ledger.entries)

    def no_rename(src, dst):
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", no_rename)
        with pytest.raises(E.EscrowError, match="could not be written durably"):
            world.fund("ann", 1)
        world.market._desk_posts["2026-01-01"] = world.market._blank_day()
        with pytest.raises(M.MarketError, match="cannot be written"):
            world.market._save_desk_counts()
    assert _file_bytes(ledger) == ledger_bytes and _file_bytes(desk) == desk_bytes  # r18: both were written through the name
    assert len(world.ledger.entries) == entries
    world.fund("ann", 1)
    world.market._save_desk_counts()
    assert len(E.EscrowLedger.load(ledger, world.oracle, world.clock).entries) == entries + 1
    assert "2026-01-01" in _desk(desk)


# ------------------------------------------------------------------ review M3: a valid signature is not yet an authority

def test_fix18b_m3_a_kept_decision_moves_money_only_for_a_configured_signer_and_network(tmp_path):
    """MUST-FAIL (review V18 M3). After a restart r18 took the signer written in the Desk row as its anchor: a marketplace
    with NO signer, or with another Council key, made the refund. r18b: the kept decision moves money only when
    its signer is the configured one or a pinned earlier one, and it was signed for this network; otherwise the
    lock is held and listed from the start. A key change with the old key pinned still closes the lock."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    for configured in (None, throwaway_keypair()):  # no signer; a valid key that is not this hold's authority
        world = _cold_restart_council(world, desk, ledger, configured)
        assert world.market.tick()["recovered"] == [] and _books(world) == before
        assert world.ledger.job_locked("seed-1") is not None
        assert any(job == "seed-1" and "signer" in error for job, _utc, error in world.market.overdue_errors())
        assert any("seed-1" in text and "signer" in text for text in world.market.activation_problems())
    world = _cold_restart_council(world, desk, ledger, council, network="test")  # the right key, another network
    assert any("seed-1" in text and "another network" in text for text in world.market.held_proof_problems())
    assert _books(world) == before
    successor = throwaway_keypair()
    # defs r18d (review V18C M3): an earlier signer is pinned WITH the end of its tenure ({signer, until_utc}); the plain
    # list of addresses of r18b is no longer a form. The decision above was decided at this clock time: inside it
    world = _cold_restart_council(world, desk, ledger, successor,
                                  past=[{"signer": council.ss58_address, "until_utc": world.clock.now}])
    assert world.market.held_proof_problems() == []
    assert world.market.tick()["recovered"] == ["seed-1"] and _refunds(world) == 1
    world.ledger.verify()


def test_fix18b_m3_a_kept_decision_moves_money_only_from_the_lock_record_it_was_signed_for(tmp_path):
    """MUST-FAIL (review V18 M3). The Desk file is rewritten around a real signature: the lock record of a decided migrated
    lock gets an EARLIER deadline and a new (unkeyed) hash. r18 matched job, word and hash only and refunded at the
    rewritten deadline. r18b works the decided record out again from the hold that was signed: this record is not
    it, so nothing moves and it is listed."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    entries = len(world.ledger.entries)
    lock = _lock_record(desk, "job-o")["sha256"]
    world.market.resolve_held_lock("job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, lock, job_id="job-o"))
    data = _desk(desk)
    record = data[M.LOCK_DUE_KEY]["job-o"]
    record["deadline_utc"] = M.add_hours(deadline, -48)
    record["sha256"] = M.lock_life_sha256(record)
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = M.add_hours(deadline, -20)  # past the rewritten deadline + 24 h, long before the real one
    assert world.market.tick()["recovered"] == [] and len(world.ledger.entries) == entries
    assert world.ledger.job_locked("job-o") is not None
    assert any(job == "job-o" and "hold that was signed" in error for job, _utc, error in world.market.overdue_errors())
    assert any("job-o" in text and "hold that was signed" in text for text in world.market.activation_problems())


# ------------------------------------------------------------------ review L1, review L-D: the replay, the inventory, the reconciliation

def test_fix18b_l1_the_j2_refund_after_a_persons_decision_names_the_signed_record_and_is_replayed(tmp_path):
    """MUST-FAIL (review V18 L1). r18: the J2 refund that followed a person's "requester-ineligible" carried the note of a
    process's refund; the replay at start did not know it. r18b: the note names the signed record by its hash and
    a start that finds no kept record for it lists it (activation refused)."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    row = world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    assert world.market.tick()["recovered"] == ["seed-1"]
    refund = [entry for entry in world.ledger.entries if entry.kind == E.KIND_REFUND]
    assert len(refund) == 1 and refund[0].note.endswith(row["decision_sha256"])
    assert refund[0].note == M.HELD_J2_REFUND_NOTE + row["decision_sha256"]
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_refund_problems() == []
    data = _desk(desk)
    del data[M.HELD_PROOFS_KEY]
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)
    missing = world.market.held_refund_problems()
    assert len(missing) == 1 and "seed-1" in missing[0] and missing[0] in world.market.activation_problems()


def test_fix18b_l1_an_open_lock_whose_signed_record_is_missing_is_listed_at_the_start_and_reconciled(tmp_path):
    """MUST-FAIL (review V18 L1). An open lock decided by a person whose signed record is not in the Desk file (a v17 file:
    v17 kept the hash only). r18 said so only when a sweep reached the lock; activation_problems() was silent.
    r18b lists it from the start, and reconcile_held_proof brings the record back from the ORIGINAL signed
    envelope and the lock record as it was held: no new decision, no money; the sweep then closes the lock."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o")
    world.market.resolve_held_lock("job-o", signed)
    data = _desk(desk)
    del data[M.HELD_PROOFS_KEY]
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)
    entries = len(world.ledger.entries)
    assert any("job-o" in text and "held-lock proofs" in text for text in world.market.activation_problems())
    assert world.market.daily_report()["held_proof_problems"] == world.market.held_proof_problems() != []
    with pytest.raises(M.MarketError, match="refused"):
        world.market.reconcile_held_proof("job-o", _held_decision(world, throwaway_keypair(), M.HELD_NEVER_DELIVERED,
                                                                  held["sha256"], job_id="job-o"), held)
    with pytest.raises(M.MarketError, match="lock_sha256"):
        world.market.reconcile_held_proof("job-o", signed, dict(held, deadline_utc=M.add_hours(deadline, 1)))
    assert M.HELD_PROOFS_KEY not in _desk(desk)
    row = world.market.reconcile_held_proof("job-o", signed, held)
    assert row["envelope"] == signed and len(world.ledger.entries) == entries  # no money moved
    assert world.market.held_proof_problems() == [] and _desk(desk)[M.HELD_PROOFS_KEY]["job-o"]["envelope"] == signed
    with pytest.raises(M.MarketError, match="kept for this job already"):
        world.market.reconcile_held_proof("job-o", signed, held)
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = M.add_hours(deadline, 25)
    assert world.market.tick()["recovered"] == ["job-o"] and _refunds(world) == 1


def test_fix18b_ld_an_r17_refund_is_replayed_and_its_signed_record_is_brought_back(tmp_path):
    """MUST-FAIL (review V18 L-D). r17 refunded a decided migrated lock with a note that names no signed record and kept
    none. r18's replay matched only its own note: such a refund was not seen at all. r18b lists it (activation
    refused) until reconcile_held_proof has brought the signed record back; that call moves no money."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o")
    world.clock.now = M.add_hours(deadline, 25)
    world.ledger.refund("job-o", note=R17_HELD_REFUND_NOTE)  # what the r17 sweep entered
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    missing = world.market.held_refund_problems()
    assert len(missing) == 1 and "job-o" in missing[0] and missing[0] in world.market.activation_problems()
    entries = len(world.ledger.entries)
    with pytest.raises(M.MarketError, match="refused"):
        world.market.reconcile_held_proof("job-o", _held_decision(world, throwaway_keypair(), M.HELD_NEVER_DELIVERED,
                                                                  held["sha256"], job_id="job-o"), held)
    world.market.reconcile_held_proof("job-o", signed, held)
    assert world.market.held_refund_problems() == [] and len(world.ledger.entries) == entries
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_refund_problems() == []
    assert [row["job_id"] for row in world.market.held_lock_proofs()] == ["job-o"]


# ------------------------------------------------------------------ review L2: the strong reference, as a test of its own

def test_fix18b_l2_the_gate_outlives_every_outside_reference_to_its_marketplace(tmp_path):
    """GUARD for r18 (review V18 L2 asked for it as a test of its own; it fails on v17, where the gate was a weak
    reference). Nobody holds the marketplace any more and the garbage collector has run: the ledger still has its
    gate, the same object; no other gate is bound unasked and the Desk path is still reserved."""
    import gc
    world, desk, ledger = _disk_world(tmp_path)
    ident = id(world.ledger.gate.__self__)
    world.market = None
    gc.collect()
    gate = world.ledger.gate
    assert gate is not None and id(gate.__self__) == ident
    with pytest.raises(E.EscrowError, match="explicit handover"):
        world.ledger.bind_gate(lambda kind, target=None: None)
    with pytest.raises(E.EscrowError, match="other book"):
        world.ledger.save(desk)


# ---------------------------------------------------------------- DEFS r18d (V18C audits: review H1 = review M3 reopen only; review M1 the handover; review M2 the Council signer at the start; review M3, M4 the kept decisions; review M1; the Lows)
#
# MUST-FAIL tests fail on the r18c code, and on its BEHAVIOUR: each one reaches the line that r18c gets wrong before it
# names anything that only r18d has (the one exception is said in its docstring). GUARD tests pin what r18c already did.
# Owner rulings: an owner ruling (reopen only), an owner ruling (an owner ruling wins over the never-delivered refund of
# an owner ruling), an owner ruling (the Council signer is required at the start, except local testing).


def _as_r18c_took_it(patch):
    """A decision as an OLDER version took it: r18c had no reopen-only rule at the intake. Only the intake's question is
    switched off, for the one call inside the block; the sweep that follows runs the real code. (raising=False: on
    r18c the name does not exist and nothing is switched off, so the test then fails on what r18c DOES.)"""
    patch.setattr(M.Marketplace, "_reopen_only", lambda self, job_id, entry: None, raising=False)


# ------------------------------------------------------------------ review H1 = review M3: a held seeded task with no passing result is reopen only

@pytest.mark.parametrize("word", [M.HELD_INELIGIBLE, M.HELD_ELIGIBLE], ids=["not-eligible-j2-refund", "eligible-no-verdict-refund"])
def test_fix18d_h_a_decided_seeded_hold_with_no_passing_result_is_never_refunded(tmp_path, monkeypatch, word):
    """MUST-FAIL (review V18C H1 = review V18C M3; an owner ruling). The Desk file already carries a person's decision for
    a held seeded task with NO mark (an older version took it). r18c: "not eligible" made the J2 refund at once, and
    "eligible" made the no-verdict refund 24 h after the later of deadline and window end: Treasury money moved on
    an eligibility decision, which is not a fresh verdict. r18d: no refund, ever; the lock is held again and listed
    with the ruling; it is not an error of the sweep."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path, marked=False)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    with monkeypatch.context() as patch:
        _as_r18c_took_it(patch)
        world.market.resolve_held_lock("seed-1", _held_decision(world, council, word, lock))
    world = _cold_restart_council(world, desk, ledger, council)
    for hours in (2, 24 * 30, 24 * 365):
        world.clock.now = M.add_hours(window_end, hours)
        assert world.market.tick()["recovered"] == [] and _books(world) == before
        assert world.ledger.job_locked("seed-1") is not None
    assert _refunds(world) == 0 and world.market.settled_jobs() == []
    assert world.market.held_locks() == ["seed-1"] and "#10894" in world.market.held_reasons()["seed-1"]
    report = world.market.daily_report()
    assert set(report["reopen_only_locks"]) == {"seed-1"} and report["requester_refunds"] == []
    assert not [row for row in world.market.overdue_errors() if row[0] == "seed-1"]
    world.ledger.verify()


def _migrated_seeded_held_lock(tmp_path):
    """As _migrated_held_lock, for a SEEDED task (Treasury money): an open lock of an older Desk file that the migration
    did not attest as never delivered. Its record names no delivery and no mark."""
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    deadline = M.add_hours(world.clock.now, 48)
    world.market.post_job(world.seed_job("seed-m", 1, deadline_utc=deadline))
    data = _desk(desk)
    del data[M.LOCK_DUE_KEY]
    _write_desk(desk, data)
    world.ledger = E.EscrowLedger.load(ledger, world.oracle, world.clock, durable=True)
    world.market = _council_market(world, desk, council)
    world.market.migrate_legacy_desk(open_locks={"seed-m": {"deadline_utc": deadline, "never_delivered": False}})
    record = _lock_record(desk, "seed-m")
    assert world.market.held_locks() == ["seed-m"] and record["life"] == {"state": M.LIFE_HELD} and record["payer"] == "seed"
    return world, desk, ledger, council, deadline


def test_fix18d_h_a_migrated_seeded_held_lock_takes_no_never_delivered_refund(tmp_path, monkeypatch):
    """MUST-FAIL (review V18C H1 = review V18C M3; an owner ruling: "the never-delivered refund route does
    NOT apply where reopen is the only permitted decision"). A migrated held lock paid from the Treasury's seed budget:
    r18c took the signed decision "never-delivered" and sent the lock back to the Treasury after deadline + 24 h
    (an owner ruling). r18d: the decision is refused at the intake; and a decision an older version already took moves
    nothing. (A PAYER's migrated lock keeps an owner ruling: test_fix17_6_a_migrated_held_lock_is_resolved_... is unchanged.)"""
    world, desk, ledger, council, deadline = _migrated_seeded_held_lock(tmp_path)
    seed, entries = world.ledger.balance(E.TREASURY_SEED, "TAO"), len(world.ledger.entries)
    lock = _lock_record(desk, "seed-m")["sha256"]
    signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, lock, job_id="seed-m")
    with pytest.raises(M.MarketError, match="reopen only"):
        world.market.resolve_held_lock("seed-m", signed)
    assert world.market.held_decisions() == [] and _lock_record(desk, "seed-m")["sha256"] == lock
    with monkeypatch.context() as patch:
        _as_r18c_took_it(patch)
        world.market.resolve_held_lock("seed-m", signed)
    world = _cold_restart_council(world, desk, ledger, council)
    for hours in (25, 24 * 30):
        world.clock.now = M.add_hours(deadline, hours)
        assert world.market.tick()["recovered"] == [] and len(world.ledger.entries) == entries
        assert world.ledger.job_locked("seed-m") is not None
    assert world.ledger.balance(E.TREASURY_SEED, "TAO") == seed and _refunds(world) == 0
    assert world.market.held_locks() == ["seed-m"] and "#10894" in world.market.held_reasons()["seed-m"]
    assert set(world.market.reopen_only_locks()) == {"seed-m"}


def test_fix18d_h_a_held_seeded_task_with_a_passing_result_keeps_the_rules_of_10687(tmp_path):
    """GUARD (the scope of an owner ruling is "NO passing result"). A held seeded task whose lead is marked above the gate is not
    reopen only: both eligibility decisions are taken as before (the J2 refund and the saved payout are pinned by
    test_fix16_3_a_signed_not_eligible_decision_... and test_fix16_3_a_signed_eligible_decision_...)."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    assert world.market.reopen_only_locks() == {} and world.market.daily_report()["reopen_only_locks"] == {}
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    assert world.market.held_locks() == [] and world.market.reopen_only_locks() == {}
    assert world.market.tick()["recovered"] == ["seed-1"] and _refunds(world) == 1


# ------------------------------------------------------------------ review M2: no start without the Council signer (except local testing)

def test_fix18d_m2_a_named_network_does_not_start_without_its_council_signer(tmp_path):
    """MUST-FAIL (review V18C M2; an owner ruling). r18c took held_lock_signer=None on every network: a
    funded start on testnet 615 could run with no address that can resolve a held lock. r18d: the marketplace does
    not start at all on a named network without it; with it, it starts; local testing (no network name, or the
    local test network) starts without one, as before."""
    test = make_world()

    def build(**over):
        return M.Marketplace(netuid=test.market._netuid, params=test.params, members=test.members,
                             ledger=E.EscrowLedger(test.oracle, test.clock), oracle=test.oracle, desk=test.desk,
                             clock=test.clock, seed_of=lambda job_id: b"\x07" * 32,
                             category_decision=_decision(test, DEF.CATEGORIES), category_signer=test.addr("registry"),
                             desk_counter_path=str(tmp_path / f"desk-{len(os.listdir(str(tmp_path)))}-{len(over)}.json"),
                             **over)
    with pytest.raises(M.MarketError, match="Council signer"):
        build(network="test")
    signer = throwaway_keypair().ss58_address
    assert build(network="test", held_lock_signer=signer)._held_lock_signer == signer
    for local in (None, "local"):
        assert build(network=local)._held_lock_signer is None


def test_fix18d_m2_a_past_only_signer_list_is_no_authority(tmp_path):
    """MUST-FAIL (review V18C M2: "recovery can also treat a past-only list as authority when no current signer is
    configured"). r18c started with no current signer and a list of earlier ones, and then moved money on a former
    key's decision. r18d refuses that start: earlier signers are named only beside a current one."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    with pytest.raises(M.MarketError, match="beside a current signer"):
        _cold_restart_council(world, desk, ledger, None, past=[council.ss58_address])
    assert world.ledger.job_locked("seed-1") is not None and _refunds(world) == 0


# ------------------------------------------------------------------ review M3: the replay of a kept decision on an OPEN lock

def test_fix18d_m3_a_kept_decision_dated_after_the_market_time_moves_nothing(tmp_path):
    """MUST-FAIL (review V18C M3). The replay compared the decision's time with the row's own recorded_utc (not signed), never
    with the market time: a kept row whose times lie in the future passed every check of r18c and was not listed.
    r18d: while the market time is before the row's times nothing moves and the lock is listed; at that time it closes."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    decided = world.clock.now
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = M.add_hours(decided, -1)  # the market time is BEFORE the times the kept row names
    before = _books(world)
    assert world.market.tick()["recovered"] == [] and _books(world) == before
    assert any("seed-1" in text and "after the market time" in text for text in world.market.held_proof_problems())
    assert any(job == "seed-1" and "after the market time" in error for job, _utc, error in world.market.overdue_errors())
    world.clock.now = decided
    assert world.market.held_proof_problems() == []
    assert world.market.tick()["recovered"] == ["seed-1"] and _refunds(world) == 1


def test_fix18d_m3_an_earlier_signer_is_an_authority_only_inside_its_pinned_tenure(tmp_path):
    """MUST-FAIL (review V18C M3: "a flat list of former keys grants replay authority without bounding them"). r18c took a
    flat list of addresses: a former key was an authority for every hold, for ever (the first refusal below: r18c
    starts on it). r18d pins each earlier signer with the end of its tenure; a kept decision decided after that end
    moves nothing and the lock is listed as held; decided inside it, the lock closes. (The rows with until_utc are
    a form only r18d reads.)"""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    before = _books(world)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    decided, successor = world.clock.now, throwaway_keypair()
    with pytest.raises(M.MarketError, match="until_utc"):
        _cold_restart_council(world, desk, ledger, successor, past=[council.ss58_address])  # no tenure: not a form
    ended = [{"signer": council.ss58_address, "until_utc": M.add_hours(decided, -1)}]
    world = _cold_restart_council(world, desk, ledger, successor, past=ended)
    assert world.market.tick()["recovered"] == [] and _books(world) == before
    assert any("seed-1" in text and "tenure" in text for text in world.market.held_proof_problems())
    assert world.market.held_locks() == ["seed-1"]
    inside = [{"signer": council.ss58_address, "until_utc": decided}]
    world = _cold_restart_council(world, desk, ledger, successor, past=inside)
    assert world.market.held_proof_problems() == [] and world.market.held_locks() == []
    assert world.market.tick()["recovered"] == ["seed-1"] and _refunds(world) == 1


def test_fix18d_m3_a_signed_record_that_was_never_a_hold_moves_nothing(tmp_path):
    """MUST-FAIL (review V18C M3: "do not treat a well-formed matched snapshot as proof it passed live intake"). A lock record
    that has its requester snapshot (eligible) is NOT held: resolve_held_lock refuses it and the sweep pays the
    supplier by rule. Here a "not eligible" decision for exactly that record is written into the Desk file directly
    (a real signature, the decided record worked out from it, every hash right). r18c rebuilt the decided record,
    found it equal and made the J2 refund to the Treasury. r18d applies the intake's own predicate to the signed
    hold: it was not a hold, so nothing moves and it is listed."""
    world, desk, ledger = _disk_world(tmp_path)
    council = throwaway_keypair()
    window_end = _seed_mark_then_window(world)
    world.ledger = E.EscrowLedger.load(ledger, world.oracle, world.clock, durable=True)
    world.market = _council_market(world, desk, council)
    world.clock.now = M.add_hours(window_end, 1)
    record = _lock_record(desk, "seed-1")
    assert record["life"]["requester_seen"]["eligible"] is True  # not a hold: the rule decides it
    signed = _held_decision(world, council, M.HELD_INELIGIBLE, record["sha256"])
    with pytest.raises(M.MarketError, match="not a lock held"):
        world.market.resolve_held_lock("seed-1", signed)
    row = {"job_id": "seed-1", "decision": M.HELD_INELIGIBLE, "decision_sha256": S.parse(signed).payload_sha256,
           "signer": council.ss58_address, "decided_utc": world.clock.now, "recorded_utc": world.clock.now,
           "lock_sha256": record["sha256"], "envelope": signed, "held_record": record}
    decided = world.market._held_decided_record(row)
    assert decided is not None and decided["life"]["boundary_decision"]["eligible"] is False
    data = _desk(desk)
    data[M.LOCK_DUE_KEY]["seed-1"] = decided
    data[M.HELD_PROOFS_KEY] = {"seed-1": row}
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)  # the file loads: every form and hash is right
    before = _books(world)
    assert world.market.tick()["recovered"] == [] and _books(world) == before
    assert world.ledger.job_locked("seed-1") is not None
    assert any("seed-1" in text and "not held" in text for text in world.market.held_proof_problems())


# ------------------------------------------------------------------ review M2: the 72 hours are checked again when the decision is USED (an owner ruling)

@pytest.mark.parametrize("seconds, moves", [(72 * 3600 - 1, True), (72 * 3600, False), (72 * 3600 + 1, False)],
                         ids=["71h59m59s-used", "exactly-72h-refused", "over-72h-refused"])
def test_fix18d_opus_m2_a_decision_72_hours_old_or_more_is_not_used_to_move_money(tmp_path, seconds, moves):
    """MUST-FAIL for the two refused ids, GUARD for the first (review V18C M2; an owner ruling as answered by owner ruling
    an owner ruling: the 72-hour limit is checked when the decision is recorded AND when it is used to move money; 71:59:59
    accepted, exactly 72 h refused). A payer's migrated held lock, decided never-delivered in time; its refund comes
    due at deadline + 24 h. r18c checked the age at the recording only and made the refund however old the decision
    was by then. r18d: at 72 h or more nothing moves, the lock is held again and listed with the reason."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    lock = _lock_record(desk, "job-o")["sha256"]
    world.market.resolve_held_lock("job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, lock, job_id="job-o"))
    decided = world.clock.now
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = _plus_seconds(decided, seconds)
    assert world.clock.now > M.add_hours(deadline, 24)  # the refund is due: only the age of the decision is in question
    entries = len(world.ledger.entries)
    recovered = world.market.tick()["recovered"]
    if moves:
        assert recovered == ["job-o"] and _refunds(world) == 1
        return
    assert recovered == [] and len(world.ledger.entries) == entries and _refunds(world) == 0
    assert world.ledger.job_locked("job-o") is not None
    assert any(job == "job-o" and "72 hours old or more" in error for job, _utc, error in world.market.overdue_errors())
    assert world.market.held_locks() == ["job-o"] and "#10803" in world.market.held_reasons()["job-o"]
    world.clock.now = M.add_hours(world.clock.now, 24 * 30)
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 0  # never, however long it waits


# ------------------------------------------------------------------ review M4: a kept decision brought back for a CLOSED lock

def test_fix18d_m4_a_closed_lock_is_reconciled_against_the_books_of_its_time_and_marked(tmp_path):
    """MUST-FAIL (review V18C M4). An r17 refund (its note names no signed record). r18c took ANY envelope a configured signer
    has signed for the job, also one dated after the refund, and wrote the time of the reconciliation into the row
    as if the decision had been recorded then; at a later start it did not compare the row's signer at all. r18d: a
    decision dated after the ledger close is refused; the row's recorded_utc is the time of that close; the row is
    marked reconciled (archival) and listed in the daily report; and a start with another Council signer lists the
    close again (activation refused)."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    world.clock.now = M.add_hours(deadline, 25)
    world.ledger.refund("job-o", note=R17_HELD_REFUND_NOTE)  # what the r17 sweep entered
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    close = [entry for entry in world.ledger.entries if entry.kind == E.KIND_REFUND][0]
    world.clock.now = M.add_hours(deadline, 30)
    late = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o")  # 5 h AFTER the refund
    with pytest.raises(M.MarketError, match="after the ledger close"):
        world.market.reconcile_held_proof("job-o", late, held)
    assert M.HELD_PROOFS_KEY not in _desk(desk) and len(world.market.held_refund_problems()) == 1
    in_time = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o",
                             decided_utc=M.add_hours(deadline, 24))
    row = world.market.reconcile_held_proof("job-o", in_time, held)
    assert row["recorded_utc"] == close.time  # never the time of the reconciliation
    assert row["reconciled"] == {"utc": world.clock.now, "basis": M.RECONCILED_CLOSED, "close_sha256": close.hash}
    assert world.market.held_refund_problems() == []
    # defs r18h (review V18G L1): one report key for these rows (held_proofs_reconciled was a duplicate)
    listed = world.market.daily_report()["held_proof_reconciled_after_the_fact"]
    assert [item["job_id"] for item in listed] == ["job-o"] and listed[0]["basis"] == M.RECONCILED_CLOSED
    world = _cold_restart_council(world, desk, ledger, council)  # the marked row loads and still stands
    assert world.market.held_refund_problems() == []
    world = _cold_restart_council(world, desk, ledger, throwaway_keypair())  # another Council signer, the old one not pinned
    problems = world.market.held_refund_problems()
    assert len(problems) == 1 and "job-o" in problems[0] and "signer" in problems[0]
    assert problems[0] in world.market.activation_problems()


# ------------------------------------------------------------------ review L1: the close after "requester-eligible"; decided locks that cannot move

def test_fix18d_l1_the_close_after_a_persons_eligible_decision_names_the_signed_record_and_is_replayed(tmp_path):
    """MUST-FAIL (review V18C L1). r18c: the settle that follows a person's "requester-eligible" carried the ordinary note of
    that close: the ledger entry named nothing and the replay at start did not know it. r18d: the note starts with
    the hash of the signed record (the plan hash stays at its end) and a start that finds no kept record for it
    lists it (activation refused)."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    row = world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_ELIGIBLE, lock))
    assert world.market.tick()["recovered"] == ["seed-1"]
    close = [entry for entry in world.ledger.entries if entry.kind == E.KIND_SETTLE]
    assert len(close) == 1 and row["decision_sha256"] in close[0].note
    assert close[0].note.startswith(M.HELD_ELIGIBLE_CLOSE_NOTE + row["decision_sha256"] + ": ")
    assert len(world.market.settled_jobs()) == 1 and _refunds(world) == 0
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_refund_problems() == []
    data = _desk(desk)
    del data[M.HELD_PROOFS_KEY]
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)
    missing = world.market.held_refund_problems()
    assert len(missing) == 1 and "seed-1" in missing[0] and missing[0] in world.market.activation_problems()


def test_fix18d_l1_a_decided_lock_whose_decision_may_not_move_money_is_listed_as_held_with_its_reason(tmp_path):
    """MUST-FAIL (review V18C L1: "held_reasons() still omits already-decided locks blocked by missing/invalid proof"). A
    decided lock whose kept decision is not signed by this marketplace's signer: r18c listed it under
    activation_problems() only; held_locks() and the daily report's held list were empty. r18d lists it there too."""
    world, desk, ledger, council, window_end = _held_lock(tmp_path)
    lock = _lock_record(desk, "seed-1")["sha256"]
    world.market.resolve_held_lock("seed-1", _held_decision(world, council, M.HELD_INELIGIBLE, lock))
    world = _cold_restart_council(world, desk, ledger, throwaway_keypair())  # a signer that is not this hold's authority
    assert world.market.held_locks() == ["seed-1"] and "signer" in world.market.held_reasons()["seed-1"]
    report = world.market.daily_report()
    assert report["held_locks"] == ["seed-1"] and "seed-1" in report["held_reasons"]


# ------------------------------------------------------------------ review M1: the whole handover, the whole operation

def test_fix18d_m1_a_whole_operation_and_a_whole_construction_hold_the_lock_of_the_two_books(tmp_path, monkeypatch):
    """MUST-FAIL (review V18C M1: "the shared lock protects individual writes, not the whole handover boundary"). r18c took
    the ledger's lock for each Desk write and each ledger entry on its own; between them (a post is a Desk write,
    a ledger lock and the job in memory) and during the start-up reconciliation of a new marketplace the lock was
    free, so a handover could cut an operation in two. r18d: a public operation and a construction hold the lock
    from their first step to their last. Probed from another thread, in the middle of each (no timing involved)."""
    import threading
    world, desk, ledger = _disk_world(tmp_path)
    world.fund("ann", 10)
    free = []

    def probe():
        def other():
            got = world.ledger.book_lock.acquire(blocking=False)
            if got:
                world.ledger.book_lock.release()
            free.append(got)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    real_known, real_untracked = M.Marketplace._job_id_known, M.Marketplace._find_untracked_locks

    def known(self, job_id):
        probe()  # inside post_job, before its Desk write and its ledger lock
        return real_known(self, job_id)

    def untracked(self):
        probe()  # inside the constructor's start-up reconciliation, before the swap of the gate
        return real_untracked(self)
    monkeypatch.setattr(M.Marketplace, "_job_id_known", known)
    monkeypatch.setattr(M.Marketplace, "_find_untracked_locks", untracked)
    world.market.post_job(world.job("ann", "job-o", 1))
    assert free == [False]  # r18c: [True], the lock was free in the middle of the post
    world.market = _restart_market(world, desk)
    assert free == [False, False]


def test_fix18d_m1_a_ledger_entry_between_the_read_and_the_handover_refuses_the_start(tmp_path, monkeypatch):
    """MUST-FAIL (review V18C M1: "the final check covers only Desk bytes, not the escrow head"). The new marketplace has read
    its books; an entry is then made in the escrow ledger (the old marketplace is still the writer: its gate lets it
    through); then the binding is swapped. r18c compared the Desk file only and started. r18d: the start fails,
    and the next start reads both books again."""
    world, desk, ledger = _disk_world(tmp_path)
    world.market._save_desk_counts()
    real, made = M.Marketplace._handover_check, []

    def then_a_ledger_entry_is_made(self, book):
        out = real(self, book)  # the Desk file was read just before this pre-check
        if not made:
            made.append(None)
            world.fund("bob", 1)
        return out
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_handover_check", then_a_ledger_entry_is_made)
        with pytest.raises(M.MarketError, match="escrow ledger changed between its read and the handover"):
            _restart_market(world, desk)
    entries = len(world.ledger.entries)
    new = _restart_market(world, desk)
    assert world.ledger.gate.__self__ is new and isinstance(new.tick(), dict) and len(world.ledger.entries) == entries


# ------------------------------------------------------------------ review L1 (= review M1, the failed start), review L3

def test_fix18d_opus_l1_a_marketplace_whose_start_failed_after_the_swap_is_inert(tmp_path, monkeypatch):
    """MUST-FAIL (review V18C L1; review V18C M1: "the failed object's gate has no failed-start fence and is not inert"). The
    start fails AFTER the swap (the Desk file changed: the r18b case). r18c left the failed object bound and not
    stale: a direct ledger call passed its gate and its Desk write would have put the rejected snapshot on disk.
    r18d: its gate refuses every entry, every other use refuses as stale, both files stay byte for byte; the next
    start takes the books over and the same ledger call works."""
    world, desk, ledger = _disk_world(tmp_path)
    old = world.market
    old._save_desk_counts()
    real = M.Marketplace._handover_check

    def then_the_old_one_writes(self, book):
        out = real(self, book)
        if "2026-01-01" not in old._desk_posts:
            old._desk_posts["2026-01-01"] = old._blank_day()
            old._save_desk_counts()
        return out
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_handover_check", then_the_old_one_writes)
        with pytest.raises(M.MarketError, match="changed between its read and the handover"):
            _restart_market(world, desk)
    failed = world.ledger.gate.__self__
    assert failed is not old
    entries, book, desk_bytes = len(world.ledger.entries), _file_bytes(ledger), _file_bytes(desk)
    with pytest.raises(E.EscrowError, match="did not finish its start"):
        world.fund("bob", 1)  # r18c: the deposit was entered under the failed object's gate
    for use in (failed.tick, failed._save_desk_counts, failed.daily_report):
        with pytest.raises(M.MarketError, match="stale"):
            use()
    assert len(world.ledger.entries) == entries and _file_bytes(ledger) == book and _file_bytes(desk) == desk_bytes
    new = _restart_market(world, desk)
    world.fund("bob", 1)
    assert world.ledger.gate.__self__ is new and len(world.ledger.entries) == entries + 1


def test_fix18d_opus_l3_no_desk_write_is_made_before_the_ledger_binding_is_taken(tmp_path, monkeypatch):
    """MUST-FAIL (review V18C L3: "no ledger entry or Desk write may precede the binding"). The constructor of r18c made none,
    but nothing refused one: a write placed in a start-up step went out while the OLD marketplace was still the
    writer, and the start then succeeded. r18d refuses a Desk write of a marketplace that is still starting (and a
    ledger entry made meanwhile is found by the head check: the test above). Nothing is written; the old one stays."""
    world, desk, ledger = _disk_world(tmp_path)
    world.market._save_desk_counts()
    desk_bytes = _file_bytes(desk)
    real = M.Marketplace._find_untracked_locks

    def writes_early(self):
        self._desk_posts["2026-01-01"] = self._blank_day()
        self._save_desk_counts()
        return real(self)
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_find_untracked_locks", writes_early)
        with pytest.raises(M.MarketError, match="still starting"):
            _restart_market(world, desk)
    assert _file_bytes(desk) == desk_bytes and world.ledger.gate.__self__ is world.market
    assert isinstance(world.market.tick(), dict)


# ------------------------------------------------------------------ review M1: the Desk-less handover guard fails closed

def test_fix18d_opus_m1_the_deskless_handover_guard_sees_a_ledger_only_lock_and_fails_closed(tmp_path, monkeypatch):
    """GUARD for the first refusal (the ledger-lock branch of the r18b guard had no test: its only test held the job in
    memory); MUST-FAIL for the second (review V18C M1). A Desk-less marketplace whose only open state is a lock in the
    LEDGER (no job in its memory) is not replaced. And when the ledger cannot list its open locks at all, r18c read
    that as "no open lock" and handed the ledger over; r18d refuses (fail closed). Nothing is changed either time."""
    world = make_world()
    world.fund("ann", 10)
    old = world.market
    world.ledger.lock("job-x", E.party(world.addr("ann")), "TAO", 1 * TAO)  # a lock no job in memory stands for
    assert "job-x" not in old._jobs and world.ledger.open_jobs() == ["job-x"]
    desk = str(tmp_path / "desk.json")
    with pytest.raises(M.MarketError, match="open jobs or open locks"):
        _restart_market(world, desk)
    with monkeypatch.context() as patch:
        patch.setattr(E.EscrowLedger, "open_jobs", None)  # a ledger that cannot list its open locks
        with pytest.raises(M.MarketError, match="cannot list its open locks"):
            _restart_market(world, desk)
    assert world.ledger.gate.__self__ is old and not os.path.exists(desk)
    assert world.ledger.job_locked("job-x") is not None and isinstance(old.tick(), dict)


# ------------------------------------------------------------------ review L2: the fence covers public properties; review L4: the write path

def test_fix18d_opus_l2_public_properties_are_fenced_and_no_public_member_escapes_the_fence():
    """MUST-FAIL for the property (review V18C L2: the fence wrapped plain functions only; a public property answered from a
    stale snapshot); GUARD for the class as it is (no public classmethod; no public staticmethod but the ones listed by
    name in _UNFENCED_STATICS, which cannot be fenced and read no marketplace; every public property but the named
    constant is fenced).
    defs r18e: r18d asserted "no public staticmethod at all" and failed on rail_problems, which is older than the fence.
    It is a static method: it is handed no marketplace (its parameters are pinned below), so it cannot answer from a
    stale snapshot; the call that reads a market's own settings is rail_open, a plain method, fenced like the rest."""
    import inspect

    class Replaced:
        def _replaced(self):
            return True

        def act(self):
            return 1

        @property
        def peek(self):
            return 2

        @property
        def desk_address(self):
            return "the-desk"
    M._fence_public_methods(Replaced)
    replaced = Replaced()
    with pytest.raises(M.MarketError, match="stale"):
        replaced.act()
    with pytest.raises(M.MarketError, match="stale"):
        replaced.peek  # r18c: answered 2
    assert replaced.desk_address == "the-desk"  # the documented constant
    for name, member in vars(M.Marketplace).items():
        if name.startswith("_"):
            continue
        assert not isinstance(member, classmethod), name
        if isinstance(member, staticmethod):
            assert name in M._UNFENCED_STATICS, name  # exempt only by name, with the reason written at that set
            continue
        if isinstance(member, property):
            assert name == "desk_address" or hasattr(member.fget, "__wrapped__"), name
        elif inspect.isfunction(member):
            assert hasattr(member, "__wrapped__"), name
    # defs r18e: the one exempt static method, pinned: its name, that it takes no marketplace (no self, nothing but
    # the rail and the settings handed in), that it answers on the class alone, and that the instance call beside it
    # (rail_open, which reads this market's settings) IS fenced
    # FIX-L: FIX-G added part_hold_id_of (an owner ruling), a pure hash of the job's held-dispute fields, listed with its reason
    assert M._UNFENCED_STATICS == frozenset({"rail_problems", "hold_id_of", "judge_round_for", "part_hold_id_of"})  # RELEASE MERGE 27 Nov: the two judges statics were reviewed and listed with written reasons at _UNFENCED_STATICS
    assert isinstance(vars(M.Marketplace)["rail_problems"], staticmethod)
    assert list(inspect.signature(M.Marketplace.rail_problems).parameters) == [
        "rail", "network", "treasury_fee_address", "treasury_holder"]
    assert M.Marketplace.rail_problems(M.RAIL_ESCROW) == []
    assert hasattr(vars(M.Marketplace)["rail_open"], "__wrapped__")


def test_fix18d_opus_l4_a_write_path_that_cannot_be_examined_refuses_the_book(tmp_path, monkeypatch):
    """MUST-FAIL (review V18C L4; review V18 M2 asked that an unexpected lookup failure refuse before a write). r18c asked
    os.path.islink, which says "not a link" for every failed lookup: a write path that could not be examined passed.
    r18d refuses the book there (nothing is written); once the path can be examined the bind works."""
    world = make_world()
    path = str(tmp_path / "ledger.json")
    assert E.path_alias_problem(path) is None
    real = os.lstat

    def lstat(target, *args, **kwargs):
        if isinstance(target, str) and target.endswith(".tmp"):
            raise PermissionError(13, "Permission denied")
        return real(target, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", lstat)
        assert "cannot be examined" in (E.path_alias_problem(path) or "")
        with pytest.raises(E.EscrowError, match="cannot be examined"):
            world.ledger.persist_to(path)
    assert world.ledger.durable is False and not os.path.exists(path)
    world.ledger.persist_to(path)
    assert world.ledger.durable is True


# ------------------------------------------------------------------ r18d follow-up, an owner ruling: linked after the fact = cleared AND listed

def test_fix18d_10939_a_an_r17_refund_linked_after_the_fact_clears_activation_and_is_listed_every_day(tmp_path):
    """MUST-FAIL (an owner ruling: an r17-era refund linked to a signed record AFTER the fact may clear the
    activation block, "but each is listed in the daily report"). An r17 refund (its note names no signed record)
    blocks the activation. r18c: once reconcile_held_proof had brought the record back the problem was gone and the
    daily report said nothing about it (only the count of kept proofs): the row was hidden. Now the problem is
    cleared AND the row is listed under held_proof_reconciled_after_the_fact with the ledger entry it stands behind:
    on that day, after a restart, when its signer is no longer this marketplace's ("not cleared"), and also when
    the row has lost its mark (a row of the r18c form: r17 kept no record, so it is listed all the same)."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    world.clock.now = M.add_hours(deadline, 25)
    world.ledger.refund("job-o", note=R17_HELD_REFUND_NOTE)  # what the r17 sweep entered
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    close = [entry for entry in world.ledger.entries if entry.kind == E.KIND_REFUND][0]
    blocked = world.market.held_refund_problems()
    assert len(blocked) == 1 and blocked[0] in world.market.activation_problems()
    assert world.market.daily_report()["held_proof_reconciled_after_the_fact"] == []  # nothing linked yet (r18c: no such list)
    world.clock.now = M.add_hours(deadline, 30)
    signed = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o",
                            decided_utc=M.add_hours(deadline, 24))
    row = world.market.reconcile_held_proof("job-o", signed, held)
    linked_at = world.clock.now
    # cleared ...
    assert world.market.held_refund_problems() == []
    assert not any("job-o" in text for text in world.market.activation_problems())

    def listed(market):
        rows = market.daily_report()["held_proof_reconciled_after_the_fact"]
        assert rows == market.held_proof_reconciled_after_the_fact() and [item["job_id"] for item in rows] == ["job-o"]
        item = rows[0]
        assert item["decision"] == M.HELD_NEVER_DELIVERED and item["decision_sha256"] == row["decision_sha256"]
        assert item["signer"] == council.ss58_address and item["decided_utc"] == M.add_hours(deadline, 24)
        assert (item["ledger_entry_seq"], item["ledger_entry_sha256"], item["ledger_entry_utc"]) == (
            close.seq, close.hash, close.time)
        assert item["ledger_note"] == "r17-note-names-no-record"
        return item
    # ... and listed, with the ledger entry it stands behind
    item = listed(world.market)
    assert item["basis"] == M.RECONCILED_CLOSED and item["reconciled_utc"] == linked_at
    assert item["reconciled_close_sha256"] == close.hash and item["activation"] == "cleared"
    # every day, also after a restart, long after
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = M.add_hours(linked_at, 24 * 40)
    assert listed(world.market)["activation"] == "cleared" and world.market.held_refund_problems() == []
    # a row that lost its mark (the r18c form of the row) is listed all the same: it stands behind an r17 note
    data = _desk(desk)
    del data[M.HELD_PROOFS_KEY]["job-o"]["reconciled"]
    _write_desk(desk, data)
    world = _cold_restart_council(world, desk, ledger, council)
    item = listed(world.market)
    assert item["basis"] == M.RECONCILED_UNMARKED and item["reconciled_utc"] is None and item["activation"] == "cleared"
    # another Council signer, the old one not pinned: the problem is back, and the row is still listed, saying so
    world = _cold_restart_council(world, desk, ledger, throwaway_keypair())
    problems = world.market.held_refund_problems()
    assert len(problems) == 1 and problems[0] in world.market.activation_problems()
    assert listed(world.market)["activation"] == "not cleared: " + problems[0]


# ------------------------------------------------------------------ r18d follow-up, an owner ruling: an expired unused decision is replaced ONCE

def _expired_then_replaced(tmp_path):
    """A payer's migrated held lock, decided never-delivered in time; the decision turns exactly 72 hours old before
    any sweep used it (its refund was due: deadline + 24 h has passed); the sweep moves nothing (an owner ruling); then ONE
    fresh signed decision on the same hold replaces it (an owner ruling). Returns the world after the replacement."""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    first = world.market.resolve_held_lock(
        "job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o"))
    decided = world.clock.now
    world = _cold_restart_council(world, desk, ledger, council)
    world.clock.now = _plus_seconds(decided, 72 * 3600)
    assert world.clock.now > M.add_hours(deadline, 24)  # the refund is due: only the age of the decision stops it
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 0  # expired, unused (r18c: refunds here)
    lapsed = world.market.held_decisions_lapsed()
    assert lapsed == {"job-o": {"decision": M.HELD_NEVER_DELIVERED, "decision_sha256": first["decision_sha256"],
                                "decided_utc": decided, "lock_sha256": held["sha256"], "replaceable": True}}
    assert world.market.daily_report()["held_decisions_lapsed"] == lapsed
    assert "#10939" in world.market.held_reasons()["job-o"] and "may replace it" in world.market.held_reasons()["job-o"]
    # the fresh decision signs the hash of the hold AS IT WAS HELD (not of the decided record of now)
    assert _lock_record(desk, "job-o")["sha256"] != held["sha256"]
    fresh = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o")
    second = world.market.resolve_held_lock("job-o", fresh)  # r18c: "is not a lock held for a person's decision"
    return world, desk, ledger, council, held, first, second


def test_fix18d_10939_b_an_expired_unused_decision_is_replaced_once_and_both_records_are_kept_and_listed(tmp_path):
    """MUST-FAIL (an owner ruling: an EXPIRED unused signed held-lock decision may be replaced ONCE by one fresh
    signed decision under the same signer rules, recorded as replacing the old one and shown in the daily report).
    r18c had no 72 h check at the use (it refunds on the expired decision: the first assertion of the helper), and
    r18d before this follow-up had no way out: the lock was held for ever. Now: the fresh decision is recorded as
    replacing the expired one (linked by hash), BOTH signed records are kept in the Desk file, the replacement is
    listed in the daily report for ever, the money moves on the FRESH decision only (the ledger refund names its
    hash), and all of it is read back and replayed at the next starts."""
    world, desk, ledger, council, held, first, second = _expired_then_replaced(tmp_path)
    replaced_at = world.clock.now
    assert second["replaces"] == {"decision_sha256": first["decision_sha256"], "utc": replaced_at}
    assert second["decision_sha256"] != first["decision_sha256"]
    assert second["lock_sha256"] == first["lock_sha256"] == held["sha256"]  # the same hold
    data = _desk(desk)  # both are kept, linked by hash
    assert data[M.HELD_PROOFS_KEY]["job-o"]["decision_sha256"] == second["decision_sha256"]
    assert data[M.HELD_PROOFS_KEY]["job-o"]["replaces"]["decision_sha256"] == first["decision_sha256"]
    assert data[M.HELD_REPLACED_KEY]["job-o"]["decision_sha256"] == first["decision_sha256"]
    assert data[M.HELD_REPLACED_KEY]["job-o"]["envelope"] == first["envelope"]  # the whole signed record
    assert [row["decision_sha256"] for row in world.market.held_lock_proofs_replaced()] == [first["decision_sha256"]]

    def shown(market):
        rows = market.daily_report()["held_decisions_replaced"]
        assert [(r["job_id"], r["replaced_utc"], r["expired"]["decision_sha256"], r["replaced_by"]["decision_sha256"])
                for r in rows] == [("job-o", replaced_at, first["decision_sha256"], second["decision_sha256"])]
    shown(world.market)
    assert world.market.daily_report()["held_decisions_lapsed"] == {} and world.market.held_locks() == []
    world = _cold_restart_council(world, desk, ledger, council)  # both records load and fit each other
    assert world.market.held_proof_problems() == [] and world.market.held_refund_problems() == []
    shown(world.market)
    assert world.market.tick()["recovered"] == ["job-o"] and _refunds(world) == 1
    close = [entry for entry in world.ledger.entries if entry.kind == E.KIND_REFUND]
    assert len(close) == 1 and close[0].note == M.HELD_REFUND_NOTE + second["decision_sha256"]  # the fresh one
    world.market._save_desk_counts()
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_refund_problems() == []  # the replay finds the fresh record behind the refund
    shown(world.market)  # for ever, also after the lock is closed


def test_fix18d_10939_b_a_second_replacement_is_refused(tmp_path):
    """MUST-FAIL (an owner ruling: replaced ONCE; "a second replacement refused"). The fresh decision expires
    unused too. A third signed decision is refused with nothing changed, no money moves, the lock stays held and is
    listed with the reason; the daily report says that no replacement is open to it. (r18c fails in the helper: it
    refunds on the expired first decision, and it takes no second decision at all.)"""
    world, desk, ledger, council, held, first, second = _expired_then_replaced(tmp_path)
    world.clock.now = _plus_seconds(world.clock.now, 72 * 3600)  # the replacement is now 72 hours old, unused
    before, entries = _desk(desk), len(world.ledger.entries)
    third = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o")
    with pytest.raises(M.MarketError, match="second replacement is refused"):
        world.market.resolve_held_lock("job-o", third)
    assert _desk(desk) == before and len(world.ledger.entries) == entries
    assert [row["decision_sha256"] for row in world.market.held_lock_proofs()] == [second["decision_sha256"]]
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 0
    assert world.ledger.job_locked("job-o") is not None
    assert world.market.held_locks() == ["job-o"]
    assert "second replacement is refused" in world.market.held_reasons()["job-o"]
    report = world.market.daily_report()
    assert report["held_decisions_lapsed"]["job-o"]["replaceable"] is False
    assert report["held_decisions_lapsed"]["job-o"]["decision_sha256"] == second["decision_sha256"]
    assert len(report["held_decisions_replaced"]) == 1
    world = _cold_restart_council(world, desk, ledger, council)  # the same after a restart
    with pytest.raises(M.MarketError, match="second replacement is refused"):
        world.market.resolve_held_lock("job-o", third)
    assert world.market.tick()["recovered"] == [] and _refunds(world) == 0


@pytest.mark.parametrize("seconds", [1, 72 * 3600 - 1], ids=["one-second-old", "71h59m59s-old"])
def test_fix18d_10939_b_a_decision_that_is_still_valid_is_never_replaced(tmp_path, seconds):
    """GUARD by behaviour, MUST-FAIL on the text only (an owner ruling: "never while the old one is still
    valid"). A kept decision less than 72 hours old takes no second signed decision: refused, nothing changed, the
    first one stays the kept one and nothing is recorded as replaced. (r18c refuses a second decision as well, with
    its own words "is not a lock held"; it has no "still valid" and no HELD_REPLACED_KEY, so this test fails there.)"""
    world, desk, ledger, council, deadline = _migrated_held_lock(tmp_path)
    held = _lock_record(desk, "job-o")
    first = world.market.resolve_held_lock(
        "job-o", _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o"))
    world.clock.now = _plus_seconds(world.clock.now, seconds)
    before, entries = _desk(desk), len(world.ledger.entries)
    other = _held_decision(world, council, M.HELD_NEVER_DELIVERED, held["sha256"], job_id="job-o")
    with pytest.raises(M.MarketError, match="still valid") as refusal:
        world.market.resolve_held_lock("job-o", other)
    assert "is not a lock held for a person's decision" in str(refusal.value)  # the words of the ordinary refusal stay
    assert _desk(desk) == before and M.HELD_REPLACED_KEY not in before and len(world.ledger.entries) == entries
    assert [row["decision_sha256"] for row in world.market.held_lock_proofs()] == [first["decision_sha256"]]
    assert world.market.held_decisions_lapsed() == {} and world.market.daily_report()["held_decisions_replaced"] == []


def test_fix18d_10939_b_a_replacement_whose_expired_record_is_not_kept_does_not_start(tmp_path):
    """MUST-FAIL (an owner ruling: "keep both, link by hash"). A Desk file in which the fresh row says it
    replaces a decision, but the expired signed record is gone, is refused at the start; so is one in which the
    expired record is there and the fresh row no longer names it. Neither record can be dropped quietly."""
    world, desk, ledger, council, held, first, second = _expired_then_replaced(tmp_path)
    good = _desk(desk)
    data = _desk(desk)
    del data[M.HELD_REPLACED_KEY]
    _write_desk(desk, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _cold_restart_council(world, desk, ledger, council)
    data = _desk(desk)
    data[M.HELD_REPLACED_KEY] = good[M.HELD_REPLACED_KEY]
    del data[M.HELD_PROOFS_KEY]["job-o"]["replaces"]
    _write_desk(desk, data)
    with pytest.raises(M.MarketError, match="malformed"):
        _cold_restart_council(world, desk, ledger, council)
    _write_desk(desk, good)
    world = _cold_restart_council(world, desk, ledger, council)
    assert world.market.held_proof_problems() == [] and len(world.market.daily_report()["held_decisions_replaced"]) == 1

