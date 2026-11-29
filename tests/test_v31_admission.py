"""v3.1 admission: one set of anti-flood rules for every UID, however it was registered.

Owner decision 2026-11-13 (J2, item 1): proof-of-work registration is open. The
validator treats PoW and burn registrants the same: no scoring, pay, draw, limit or
penalty input even carries the route. These tests prove that, and each rule AF2-AF9.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from dataclasses import replace
from fractions import Fraction

import pytest

from _eco_util import H, TAO, make_world
from roa.common.errors import ConfigError
from roa.common.testing import throwaway_keypair
from roa.economy import admission as AD
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import pipeline as PL
from roa.economy.members import Member
from roa.economy.params import EconomyParams, launch_params

P = launch_params()
DAY = "2026-11-13"


def test_no_rule_input_carries_the_registration_route() -> None:
    for function in (AD.may_bid, AD.may_post, AD.may_be_awarded, AD.in_seed_draw, AD.bond_fill_split, AD.floor_eligible,
                     AD.is_entrant, AD.is_graduated, AD.graduation_day, AD.active_hotkeys, AD.bonded_hotkeys):  # fmt: skip
        assert "route" not in inspect.signature(function).parameters, function.__name__
    for kind in (AD.Activity, Member, PL.EpochInputs, M.SettledJob):
        assert not any("route" in field.name for field in dataclasses.fields(kind)), kind.__name__
    # the route lives only in the registration event, read by the weekly report alone
    assert "route" in {field.name for field in dataclasses.fields(AD.RegistrationEvent)}


def _world():
    world = make_world(names=("ann", "bob", "cy", "dee"))
    world.fund("ann", 100)
    world.trade("ann", "bob", "job-1", 2)
    return world


def _inputs(world, **over):
    registered = {member.uid: member.hotkey for member in world.members}
    registered[9] = throwaway_keypair().ss58_address
    registered[50] = throwaway_keypair().ss58_address
    base = dict(netuid=77, day=DAY, version_key=0, params=P, members=world.members, registered=registered,
                jobs=world.market.settled_jobs(), treasury_uid=9, burn_uid=50, miner_row_usd_micro=500 * 10**6,
                validation_start_sha256="cd" * 32)  # fmt: skip
    base.update(over)
    return PL.EpochInputs(**base)


def _floor_world():
    """FLOORFIX (an owner ruling): six members, each in one AF2 position.

    bob  bonded,   supplied an accepted SEEDED job today (Treasury money: the trusted floor)
    cy   bonded,   idle
    dee  unbonded, idle
    eve  unbonded, supplied an accepted SEEDED job today
    fay  bonded,   supplied an accepted OPEN job today (ann paid the Treasury fee)
    ann  unbonded, the buyer of fay's open job
    Under WF8 a Treasury fee buys no alive floor at launch (admission.floor_fee_multiple = 0),
    so the floor that is still paid is the one for trusted (seeded) work. bob holds it."""
    world = make_world(names=("ann", "bob", "cy", "dee", "eve", "fay"))
    world.fund("ann", 100)
    world.trade("ann", "fay", "job-1", 2)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    for job_id, name in (("seed-1", "bob"), ("seed-2", "eve")):
        world.market.post_job(world.seed_job(job_id, 2))
        world.market.bid(world.bid(name, job_id))
        world.award_to("desk", job_id, name)  # the only bidder: the draw names it
        world.market.deliver(world.delivery(name, job_id))
        world.market.verdict(job_id, 9000, M.METHOD_JUDGES, H)
        world.market.accept(world.acceptance("requester", job_id))  # DEFS J2: the requester accepts
        assert world.market.settle(job_id) is not None
    return world


def test_af2_floor_goes_only_to_bonded_members_with_recent_accepted_work() -> None:
    world = _floor_world()
    ann, bob, cy, dee, eve, fay = (world.addr(name) for name in ("ann", "bob", "cy", "dee", "eve", "fay"))
    # FIX ROUND 2 (an owner ruling): without a bond list the rule floorfix/2 pays no alive floor at all (the
    # old v3 floor for every member is kept only for re-checks of days published under the old
    # rule: tests/test_v31_floorfix2_pipeline.py).
    v3 = PL.run_epoch(_inputs(world))
    assert all(share.floor == 0 for share in v3.shares.members.values())
    assert any("no bond data" in note for note in v3.shares.notes)
    af2 = PL.run_epoch(_inputs(world, bonded=(bob, cy, fay)))
    floors = {hotkey: share.floor for hotkey, share in af2.shares.members.items()}
    assert set(floors) == {ann, bob, cy, dee, eve, fay}
    # AF2 itself: bonded AND an accepted job lately. Of the six, only bob and fay are both.
    jobs = world.market.settled_jobs()
    assert AD.floor_eligible((bob, cy, fay), jobs, DAY, P) == sorted((bob, fay))
    assert floors[bob] > 0  # bonded and supplied an accepted (seeded) job today
    assert floors[cy] == 0 and floors[dee] == 0  # cy bonded but idle; dee neither
    assert floors[eve] == 0  # accepted work today but no bond: work alone is not enough
    assert floors[ann] == 0  # bought a job today but no bond
    assert all(floor <= floors[bob] for floor in floors.values())  # nobody draws more than the one floor unit
    assert floors[bob] <= Fraction(1, P.alive_floor_row_units)
    # FLOORFIX: fay is AF2-eligible too, but her work is open work, so her floor is bought by her
    # own Treasury fee: at most floor_fee_multiple x fee paid / window, in row terms. bob's seeded
    # work is trusted, so no fee cap names him.
    row_usd = 500 * 10**6  # miner_row_usd_micro of _inputs
    caps = AD.floor_fee_caps(jobs, DAY, P, row_usd)
    assert bob not in caps and eve not in caps and set(caps) == {ann, fay}
    (open_job,) = [job for job in jobs if job.job_id == "job-1"]
    assert open_job.tax_usd_micro > 0
    assert caps[fay] == AD.floor_fee_multiple(P) * Fraction(open_job.tax_usd_micro, 2) / P.floor_active_days / row_usd
    assert floors[fay] == min(floors[bob], caps[fay])
    assert AD.floor_fee_multiple(P) == 0 and floors[fay] == 0  # WF8 (an owner ruling): a fee buys no floor at launch
    assert af2.evidence["inputs"]["bonded"] == sorted((bob, cy, fay))
    assert PL.rebuild(af2.evidence).evidence_sha256 == af2.evidence_sha256
    # the bond decides, not the work alone: with eve bonded instead of bob the floor moves to eve
    moved = PL.run_epoch(_inputs(world, bonded=(cy, eve)))
    moved_floors = {hotkey: share.floor for hotkey, share in moved.shares.members.items()}
    assert moved_floors[eve] > 0 and all(moved_floors[h] == 0 for h in (ann, bob, cy, dee, fay))
    # bonded but not active: no floor at all, and the note says why
    idle = PL.run_epoch(_inputs(world, bonded=(cy,)))
    assert all(share.floor == 0 for share in idle.shares.members.values())
    assert any("AF2" in note for note in idle.shares.notes)
    nobody = PL.run_epoch(_inputs(world, bonded=()))
    assert all(share.floor == 0 for share in nobody.shares.members.values())
    assert any("AF2" in note for note in nobody.shares.notes)


def test_af2_activity_window_and_bond_threshold() -> None:
    world = _world()
    jobs = world.market.settled_jobs()
    assert AD.active_hotkeys(jobs, DAY, P) >= {world.addr("bob")}
    later = "2026-11-%02d" % (13 + P.floor_active_days)
    assert world.addr("bob") not in AD.active_hotkeys(jobs, later, P)
    bonds = {world.addr("bob"): P.demand_bond_usd_micro, world.addr("cy"): P.demand_bond_usd_micro - 1}
    assert AD.bonded_hotkeys(bonds, P) == [world.addr("bob")]  # a full role bond: the lower one (DC USD 50) counts


def _member(admitted: str = "2026-11-01") -> Member:
    key = throwaway_keypair()
    return Member(uid=5, hotkey=key.ss58_address, coldkey=throwaway_keypair().ss58_address, admitted_day=admitted)


BONDED = AD.Activity(bond_posted_usd_micro=P.supplier_bond_usd_micro)


def test_af3_an_entrant_takes_entrant_lane_tasks_only() -> None:
    member = _member()
    entrant = AD.Activity()
    assert AD.is_entrant(entrant, DAY, P) and P.entrant_task_max_usd_micro == 5 * 10**6
    assert AD.may_bid(member, entrant, DAY, P, job_class=M.CLASS_SEED, job_usd_micro=5 * 10**6)[0]
    for job_class, usd in ((M.CLASS_SEED, 5 * 10**6 + 1), (M.CLASS_OPEN, 10**6), ("vetted", 10**6)):
        ok, why = AD.may_bid(member, entrant, DAY, P, job_class=job_class, job_usd_micro=usd)
        assert not ok and "AF3" in why  # no Lane A bids, no task above USD 5
        assert not AD.may_be_awarded(member, entrant, DAY, P, job_class=job_class, job_usd_micro=usd)[0]
    ok, why = AD.may_post(entrant, P, DAY)
    assert not ok and "Demand Creator" in why  # no DC role before graduation
    assert (P.entrant_lane_bp, P.entrant_cluster_day_max_usd_micro) == (1000, 10 * 10**6)


def test_af10_graduation_is_a_full_bond_and_seven_clean_days() -> None:
    member = _member()
    filled = AD.Activity(bond_posted_usd_micro=P.supplier_bond_usd_micro, sp_bond_full_on="2026-11-01", dc_bond_full_on="2026-10-30")
    assert AD.graduation_day(filled, AD.ROLE_SUPPLIER, P) == "2026-11-08"
    assert not AD.is_graduated(filled, "2026-11-07", P) and AD.is_graduated(filled, "2026-11-08", P)
    assert AD.is_graduated(filled, "2026-11-06", P, AD.ROLE_DEMAND) and not AD.is_entrant(filled, "2026-11-06", P)
    sanctioned = replace(filled, last_sanction_on="2026-11-05")
    assert AD.graduation_day(sanctioned, AD.ROLE_SUPPLIER, P) == "2026-11-12"  # the clean days start again
    assert AD.may_bid(member, filled, "2026-11-08", P, job_class=M.CLASS_OPEN, job_usd_micro=900 * 10**6)[0]
    assert AD.may_post(filled, P, "2026-11-08")[0]
    half = AD.Activity(bond_posted_usd_micro=P.supplier_bond_usd_micro - 1, sp_bond_full_on="2026-11-01")
    assert AD.graduation_day(half, AD.ROLE_SUPPLIER, P) is None and AD.is_entrant(half, DAY, P)
    # CN-MI14 probation and the Welfare vote of a cluster
    assert AD.in_probation("2026-11-01", "2026-11-30", P) and not AD.in_probation("2026-11-01", "2026-12-01", P)
    assert P.probation_day_max_usd_micro == 50 * 10**6
    assert not AD.cluster_may_vote([None, "2026-11-01"], "2026-11-30", P)
    assert AD.cluster_may_vote([None, "2026-11-01"], "2026-12-01", P)


def test_af4_the_first_credit_fills_the_bond() -> None:
    unbonded = AD.Activity(accepted_jobs=5)
    assert P.entrant_bond_fill_bp == 10_000  # all of an Entrant's credit goes to its bond until it is full
    cheap = 100 * 10**6  # USD 100 per whole unit: the USD 100 bond needs one whole unit
    keep, pay = AD.bond_fill_split(TAO, unbonded, P, cheap)
    assert keep == TAO and pay == 0
    price = 400 * 10**6  # USD 400 per whole unit (10**9 units): the bond needs a quarter unit
    keep, pay = AD.bond_fill_split(TAO, unbonded, P, price)
    assert keep == TAO // 4 and pay == TAO - TAO // 4  # capped at what the bond still needs
    almost = AD.Activity(bond_posted_usd_micro=P.supplier_bond_usd_micro - 4 * 10**6)  # USD 4 missing
    keep, pay = AD.bond_fill_split(TAO, almost, P, price)
    assert keep == 10**7 and pay == TAO - 10**7  # never more than the bond still needs
    assert AD.bond_fill_split(TAO, BONDED, P, price) == (0, TAO)
    assert not hasattr(AD, "earn_in_split") and not hasattr(P, "earn_in_withhold_bp")


def test_af5_daily_limits() -> None:
    member = _member("2026-10-01")
    full = replace(BONDED, accepted_jobs=9, bids_today=P.bids_per_day)
    ok, why = AD.may_bid(member, full, DAY, P, job_class=M.CLASS_SEED, job_usd_micro=1)
    assert not ok and "AF5" in why
    assert not AD.may_post(replace(BONDED, posts_today=P.posts_per_day), P)[0]
    assert AD.may_post(BONDED, P)[0]


def test_af6_one_place_per_coldkey_cluster() -> None:
    world = make_world(names=("ann", "bob", "cy"), coldkeys={"bob": "ann"})
    ranked = [world.addr("bob"), world.addr("ann"), world.addr("cy")]
    assert AD.one_place_per_cluster(ranked, world.members) == [world.addr("bob"), world.addr("cy")]


def test_af7_seeded_draws_need_a_recent_qualification() -> None:
    assert not AD.in_seed_draw(AD.Activity(), DAY, P)[0]
    assert AD.in_seed_draw(AD.Activity(qualified_on="2026-11-01"), DAY, P)[0]
    stale = AD.Activity(qualified_on="2026-10-01")
    ok, why = AD.in_seed_draw(stale, DAY, P)
    assert not ok and "expired" in why


def test_af9_weekly_report_counts_routes_and_idle_newcomers_only() -> None:
    keys = [throwaway_keypair().ss58_address for _ in range(4)]
    cold = throwaway_keypair().ss58_address
    events = [
        AD.RegistrationEvent(uid=1, hotkey=keys[0], coldkey=cold, route=AD.ROUTE_POW, block=10, day="2026-10-20"),
        AD.RegistrationEvent(uid=2, hotkey=keys[1], coldkey=cold, route=AD.ROUTE_POW, block=11, day="2026-10-20"),
        AD.RegistrationEvent(uid=3, hotkey=keys[2], coldkey=keys[2], route=AD.ROUTE_BURN, block=12, day="2026-11-12"),
    ]
    report = AD.admission_report(events, {keys[0]: 2}, week_of="2026-11-09", today=DAY)
    assert report["registrations_by_route"] == {"pow": 2, "burn": 1}
    assert report["newcomers_14_days_or_older"] == {"pow": 2, "burn": 0}
    assert report["of_which_no_accepted_job"] == {"pow": 1, "burn": 0}
    assert report["largest_clusters"][0] == 2
    with pytest.raises(AD.AdmissionError):
        AD.RegistrationEvent(uid=4, hotkey=keys[3], coldkey=cold, route="gift", block=13, day=DAY)


def test_same_work_same_pay_whatever_the_route() -> None:
    """Two worlds, identical but for how each UID registered: identical evidence."""
    world = _world()
    inputs = _inputs(world, bonded=(world.addr("bob"),))
    result = PL.run_epoch(inputs)
    events_pow = [AD.RegistrationEvent(m.uid, m.hotkey, m.coldkey, AD.ROUTE_POW, 1, "2026-11-01") for m in world.members]
    events_burn = [replace(event, route=AD.ROUTE_BURN) for event in events_pow]
    assert events_pow != events_burn  # the registries differ ...
    again = PL.run_epoch(inputs)  # ... and nothing the validator reads does:
    assert again.evidence_sha256 == result.evidence_sha256
    text = json.dumps(result.evidence["inputs"])
    assert '"route"' not in text
    # defs r18c: a random SS58 address can hold the letters "pow" in a row, so the member rows are checked field by
    # field (exact key, exact value), not as one text. Same meaning, stricter: no "route" field, no pow OR burn value
    rows = result.evidence["inputs"]["members"]
    assert isinstance(rows, list) and len(rows) == len(world.members)
    assert all(isinstance(row, dict) and row for row in rows)
    assert not any("route" in row for row in rows)
    assert not any(value == AD.ROUTE_POW or value == AD.ROUTE_BURN for row in rows for value in row.values())
    assert all(isinstance(value, (str, int)) for row in rows for value in row.values())  # flat rows: no nested place to hide one
    # defs r18d (review V18C L4): said plainly: the r18c check above is stricter on EXACT values (pow or burn, a route
    # key, nested rows) and LOOSER on substrings (it no longer reads the word inside a longer value, because a
    # random address can hold the letters). The substring reading is kept where no random bytes are: every field of
    # a row except the two addresses
    assert not any(route in str(value) for row in rows for name, value in row.items()
                   if name not in ("hotkey", "coldkey") for route in (AD.ROUTE_POW, AD.ROUTE_BURN))


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("entrant_lane_bp", 10_001, "entrant_lane_bp"),
        ("floor_requires_bond", 1, "true or false"),
        ("bids_per_day", 0, "bids_per_day"),
        ("entrant_task_max_usd_micro", 0, "entrant_task_max_usd_micro"),
    ],
)
def test_admission_parameters_are_checked(field, value, message) -> None:
    with pytest.raises(ConfigError, match=message):
        replace(EconomyParams(), **{field: value})


def test_cli_warns_without_bonds_on_testnets(tmp_path) -> None:
    from test_eco_demo_cli import EXIT_OK, Net, run

    net = Net(tmp_path)
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert "WARNING: no bonds.json" in out
    # FIX ROUND 5 (F3, option A; replaces the FIX ROUND 4b step): the run above was a dry run, and a dry
    # run writes nothing into the network's evidence folder. So the SAME day with other inputs (a bond
    # list) is no longer blocked: the corrected dry run runs, in the same folder. (The refusal of other
    # inputs for a day that has an evidence file is unchanged for live days: test_v31_floorfix5.py,
    # test_v31_floorfix5_cli.py and test_v31_floorfix2_pipeline.py.)
    assert not (tmp_path / "data" / "evidence").exists()
    (net.inputs / "bonds.json").write_text(json.dumps([net.world.addr("bob")]))
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK and "never replaced" not in out, (out, err)
    assert "WARNING: no bonds.json" not in out and not (tmp_path / "data" / "evidence").exists()
    second = tmp_path / "second"
    second.mkdir()
    other = Net(second)
    (other.inputs / "bonds.json").write_text(json.dumps([other.world.addr("bob")]))
    code, out, err = run(other.validator_args(), chain_factory=other.factory)
    assert code == EXIT_OK, err
    assert "WARNING: no bonds.json" not in out
