"""FLOORFIX fix round 2, through the real paths: pipeline.run_epoch, rebuild, the chain-of-days
check, the weekly jobs, the demo and the validator command.

What must hold on EVERY path that can pay, rebuild or demo: an unsafe earned day raises before
anything is scored, so no evidence file is written and no weight is sent. And a day published
under the old floor rule keeps rebuilding to the same bytes, as a re-check only.

These tests need throwaway keys and the real SDK (roa.common.testing); where those are absent
(the reduced code copy) the whole module is skipped. The arithmetic is in tests/test_v31_floorfix2.py.
"""

from __future__ import annotations

import json
from dataclasses import replace
from fractions import Fraction

import pytest

try:
    from _eco_util import H, TAO, make_world
    from roa.common.testing import throwaway_keypair
    from roa.economy import pipeline as PL
except ImportError as exc:  # no SDK / no key code in this copy
    pytest.skip(f"needs the real SDK and key code ({exc})", allow_module_level=True)

from roa.common.errors import ConfigError
from roa.economy import admission as AD
from roa.economy import escrow as E
from roa.economy import independence as IND
from roa.economy import invariant as I
from roa.economy import market as M
from roa.economy import weekly as W
from roa.economy.params import (
    LOW_TE_LEGACY,
    LOW_TE_REFUSE,
    RULE_FIELDS,
    RULE_FLOORFIX,
    RULE_LEGACY,
    launch_params,
)

P = launch_params()
OLD = replace(P, invariant_rule=RULE_LEGACY, invariant_rule_from_day=None, low_te_rule=LOW_TE_LEGACY)  # a file from before the fix
UNSAFE = replace(P, emission_tax_bp=500, low_te_rule=LOW_TE_REFUSE)  # option A below the safe point: 0.879
DAY = "2026-11-13"  # the day the jobs of the worlds below settle (the _eco_util clock)
CUT = "2026-11-14"  # a cut-over day one day later
ROW_USD = 500 * 10**6


def _floor_world():
    """As tests/test_v31_admission.py::_floor_world: bob and eve supplied SEEDED work, fay OPEN
    work bought by ann; cy and dee are idle."""
    world = make_world(names=("ann", "bob", "cy", "dee", "eve", "fay"))
    world.fund("ann", 100)
    world.trade("ann", "fay", "job-1", 2)
    world.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * TAO, world.ref(), source=E.SOURCE_OTHER)
    for job_id, name in (("seed-1", "bob"), ("seed-2", "eve")):
        world.market.post_job(world.seed_job(job_id, 2))
        world.market.bid(world.bid(name, job_id))
        world.award_to("desk", job_id, name)
        world.market.deliver(world.delivery(name, job_id))
        world.market.verdict(job_id, 9000, M.METHOD_JUDGES, H)
        world.market.accept(world.acceptance("requester", job_id))  # DEFS J2: the requester accepts
        assert world.market.settle(job_id) is not None
    return world


def _inputs(world, **over):
    registered = {member.uid: member.hotkey for member in world.members}
    registered[9] = throwaway_keypair().ss58_address
    registered[50] = throwaway_keypair().ss58_address
    base = dict(netuid=77, day=DAY, version_key=0, params=P, members=world.members, registered=registered,
                jobs=world.market.settled_jobs(), treasury_uid=9, burn_uid=50, miner_row_usd_micro=ROW_USD,
                validation_start_sha256="cd" * 32)  # fmt: skip
    base.update(over)
    return PL.EpochInputs(**base)


def _names(world):
    return {name: world.addr(name) for name in ("ann", "bob", "cy", "dee", "eve", "fay")}


def _floors(result):
    return {hotkey: share.floor for hotkey, share in result.shares.members.items()}


# ---------------------------------------------------------------- 1. every path refuses an unsafe earned day


def test_run_epoch_refuses_an_unsafe_earned_day_before_anything_is_computed(monkeypatch) -> None:
    world = _floor_world()
    bonded = tuple(_names(world).values())
    scored = []
    monkeypatch.setattr(PL.D, "count_jobs", lambda *a, **k: scored.append("count_jobs") or [])
    monkeypatch.setattr(PL.N, "build_row", lambda *a, **k: scored.append("build_row"))
    for unsafe in (UNSAFE, replace(P, floor_requires_bond=False), replace(P, credit_ceiling_escrow_bp=9500, credit_sp_escrow_bp=7000)):
        with pytest.raises(PL.EvidenceError, match="REFUSED before anything was computed"):
            PL.run_epoch(_inputs(world, params=unsafe, bonded=bonded))
    assert scored == []  # the gate is first: nothing was counted, no row was built


def test_run_epoch_lets_the_burn_through_under_any_parameters() -> None:
    world = _floor_world()
    for params in (UNSAFE, OLD, P):
        result = PL.run_epoch(_inputs(world, params=params, burn_all=True, validation_start_sha256=None))
        assert result.shares.burned == 1 and not result.shares.members
        assert "invariant" not in result.evidence["outputs"]
        assert PL.rebuild(result.evidence).evidence_sha256 == result.evidence_sha256


def test_rebuild_refuses_an_evidence_file_whose_parameters_break_the_budget() -> None:
    world = _floor_world()
    low = replace(P, emission_tax_bp=500)  # option B: lawful, the Welfare cap in force is 37/107
    good = PL.run_epoch(_inputs(world, params=low, bonded=tuple(_names(world).values())))
    assert good.evidence["outputs"]["invariant"]["welfare_cap_in_force"] == "37/107"
    assert PL.rebuild(good.evidence).evidence_sha256 == good.evidence_sha256
    # the same day published under option A (te 5%: 0.879): a forged file, well-formed, hash and all
    forged = json.loads(json.dumps(good.evidence))
    forged["params"]["low_te_rule"] = LOW_TE_REFUSE
    forged["params_sha256"] = replace(low, low_te_rule=LOW_TE_REFUSE).sha256
    with pytest.raises(PL.EvidenceError, match="REFUSED before anything was computed"):
        PL.rebuild(forged)
    with pytest.raises(W.WeeklyError, match="does not rebuild"):
        W.burn_week([forged], {DAY: 1}, 0, "B", DAY)
    with pytest.raises(W.WeeklyError, match="does not rebuild"):
        W._checked([forged], DAY)


def test_the_demo_runs_under_the_gate() -> None:
    from roa.economy.demo import run_demo

    with pytest.raises(ConfigError, match="extended Invariant"):  # credit 0.9499 alone
        run_demo(replace(P, emission_tax_bp=500, credit_ceiling_escrow_bp=9999, credit_sp_escrow_bp=7499))
    with pytest.raises(ConfigError, match="extended Invariant"):
        run_demo(UNSAFE)
    with pytest.raises(ConfigError, match="published before the fix"):
        run_demo(OLD)
    summary = run_demo()
    statement = summary["evidence"]["outputs"]["invariant"]
    assert statement["rule"] == RULE_FLOORFIX and statement["welfare_cap_in_force"] == "2/5" and statement["total"] == "211/250"
    assert summary["evidence"]["inputs"]["bonded"] is not None  # the demo gives its bond list


def test_the_validator_command_writes_no_evidence_and_sends_nothing_on_an_unsafe_day(tmp_path, monkeypatch) -> None:
    from test_eco_demo_cli import EXIT_OK, EXIT_REFUSED, Net, run

    net = Net(tmp_path, network="local")
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    live = net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key"))
    evidence_folder = tmp_path / "data" / "evidence"
    for name, unsafe in (("a-low-te", UNSAFE), ("old-rule", OLD), ("no-bond-cap", replace(P, floor_requires_bond=False))):
        params_file = tmp_path / f"params-{name}.json"
        params_file.write_text(json.dumps(unsafe.to_dict()))
        net.raw["params_file"] = str(params_file)
        net.config.write_text(json.dumps(net.raw))
        for args in (net.validator_args(), live):
            code, out, err = run(args, chain_factory=net.factory)
            assert code == EXIT_REFUSED, (name, out, err)
            assert "REFUSED before anything was computed" in out and "extended Invariant" in out
            assert not evidence_folder.exists()  # no evidence file
            assert net.chain.weight_calls == []  # no weights
    # the same command under the launch parameters does run and send (the refusal above is the gate's)
    net.raw["params_file"] = None
    net.config.write_text(json.dumps(net.raw))
    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert len(net.chain.weight_calls) == 1 and (evidence_folder / "evidence-2026-11-16.json").exists()


def test_the_validator_command_still_burns_under_parameters_that_cannot_run_an_earned_day(tmp_path) -> None:
    from test_eco_demo_cli import EXIT_OK, Net, run

    net = Net(tmp_path, started=False)  # no validation start: burn-all
    params_file = tmp_path / "params-unsafe.json"
    params_file.write_text(json.dumps(UNSAFE.to_dict()))
    net.raw["params_file"] = str(params_file)
    net.config.write_text(json.dumps(net.raw))
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err
    assert "BURN-ALL" in out and "WARNING: these parameters cannot run an earned day" in out


def test_the_params_and_split_commands_refuse_unsafe_and_old_rule_files(tmp_path) -> None:
    from test_eco_demo_cli import EXIT_ERROR, EXIT_OK, run

    for name, params, code in (("ok", P, EXIT_OK), ("unsafe", UNSAFE, EXIT_ERROR), ("old", OLD, EXIT_ERROR)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(params.to_dict()))
        got, out, err = run(["params", "--params", str(path)])
        assert got == code, (name, err)
        if code != EXIT_OK:
            assert "extended Invariant" in err and out == ""


# ---------------------------------------------------------------- 2. cut-over: published days keep their bytes


def test_a_day_published_under_the_old_rule_rebuilds_to_the_same_bytes_as_a_recheck_only() -> None:
    world = _floor_world()
    who = _names(world)
    bonded = (who["bob"], who["cy"], who["fay"])
    # The day as the old code published it: computed here under the old rule, which only a reader
    # naming its cut-over day can do.
    old_day = PL.run_epoch(_inputs(world, params=OLD, bonded=bonded, legacy_replay_before_day=CUT))
    evidence = old_day.evidence
    assert not set(RULE_FIELDS) & set(evidence["params"]) and "invariant" not in evidence["outputs"]
    assert evidence["params_sha256"] == OLD.sha256 != P.sha256
    floors = _floors(old_day)
    (open_job,) = [job for job in world.market.settled_jobs() if job.job_id == "job-1"]
    old_cap = Fraction(22, 100) * Fraction(open_job.tax_usd_micro, 2) / OLD.floor_active_days / ROW_USD
    assert floors[who["fay"]] == min(floors[who["bob"]], old_cap) > 0  # the old rule: 0.22 x her fee bought a floor
    # re-checked with the cut-over day: same bytes
    again = PL.rebuild(evidence, legacy_before_day=CUT)
    assert again.evidence == evidence and again.evidence_sha256 == old_day.evidence_sha256
    assert json.dumps(again.evidence, sort_keys=True) == json.dumps(evidence, sort_keys=True)
    # without the reader's cut-over day, or on / after it: refused
    with pytest.raises(PL.EvidenceError, match="no new day is computed under it"):
        PL.rebuild(evidence)
    with pytest.raises(PL.EvidenceError, match="on or after the cut-over day"):
        PL.rebuild(evidence, legacy_before_day=DAY)
    with pytest.raises(PL.EvidenceError, match="no new day is computed under it"):
        PL.run_epoch(_inputs(world, params=OLD, bonded=bonded))
    # the published old day is never rewritten under the new rule
    with pytest.raises(PL.EvidenceError, match="never recomputed"):
        PL.run_epoch(_inputs(world, bonded=bonded, legacy_replay_before_day=CUT))
    # the same day under the new rule (a network with no old day) differs exactly where it should
    new_day = PL.run_epoch(_inputs(world, bonded=bonded))
    assert _floors(new_day)[who["fay"]] == 0 and _floors(new_day)[who["bob"]] == floors[who["bob"]]
    assert new_day.evidence["params"]["invariant_rule"] == RULE_FLOORFIX
    assert new_day.evidence["outputs"]["invariant"]["rule"] == RULE_FLOORFIX


def test_old_rule_recheck_keeps_the_old_handling_of_missing_data() -> None:
    """Rule sd1-f1b/1 as published: no bond list = the v3 floor for every member; no row value on
    a testnet = no fee cap and the note. Re-checks must reproduce that, not improve it."""
    world = _floor_world()
    who = _names(world)
    v3 = PL.run_epoch(_inputs(world, params=OLD, legacy_replay_before_day=CUT))
    assert all(share.floor > 0 for share in v3.shares.members.values())
    assert PL.rebuild(v3.evidence, legacy_before_day=CUT).evidence_sha256 == v3.evidence_sha256
    no_row = PL.run_epoch(_inputs(world, params=OLD, bonded=(who["bob"], who["fay"]), miner_row_usd_micro=None,
                                  network="test", legacy_replay_before_day=CUT))  # fmt: skip
    assert "SD1 floor cap not applied: no row USD value" in no_row.shares.notes
    assert _floors(no_row)[who["fay"]] > 0


def test_the_first_day_of_the_new_rule_chains_to_the_last_day_of_the_old_one() -> None:
    world = _floor_world()
    who = _names(world)
    bonded = (who["bob"], who["cy"], who["fay"])
    last_old = PL.run_epoch(_inputs(world, params=OLD, bonded=bonded, legacy_replay_before_day=CUT))
    dated = replace(P, invariant_rule_from_day=CUT)
    carry = PL.N.carry_from_dict(last_old.evidence["outputs"]["row"].get("carry_out"))
    first_new = PL.run_epoch(_inputs(world, params=dated, bonded=bonded, day=CUT, carry_in=carry,
                                     previous_evidence_sha256=last_old.evidence_sha256))  # fmt: skip
    # outstanding items at the cut-over: the rounding carry goes on; bob's seeded work keeps its
    # floor. FIX ROUND 3 (an owner ruling): fay's job was posted and settled under the old rule, so while
    # it is inside the 7-day window its fee buys what that rule promised (0.22 x the half fee / 7
    # days). Round 2 cut that floor to 0 on the cut-over day.
    assert first_new.evidence["previous_evidence_sha256"] == last_old.evidence_sha256
    (open_job,) = [job for job in world.market.settled_jobs() if job.job_id == "job-1"]
    old_cap = Fraction(22, 100) * Fraction(open_job.tax_usd_micro, 2) / P.floor_active_days / ROW_USD
    assert _floors(first_new)[who["bob"]] > 0
    assert _floors(first_new)[who["fay"]] == min(_floors(first_new)[who["bob"]], old_cap) > 0
    # the same job on a network with no cut-over day (no old rule was ever published there): no floor
    assert _floors(PL.run_epoch(_inputs(world, bonded=bonded, day=CUT)))[who["fay"]] == 0
    assert AD.floor_eligible(bonded, world.market.settled_jobs(), CUT, dated) == sorted((who["bob"], who["fay"]))
    files = [last_old.evidence, first_new.evidence]
    # the rule-order part of check_chain_of_days (the rest of that check needs a full month-1 chain)
    PL._check_rule_order(files, CUT)
    PL._check_rule_order(files, None)  # the order alone (old, then new) also holds without the reader's day
    for item in files:
        assert PL.rebuild(item, legacy_before_day=CUT).evidence == item
    # the new file's own start day: not before it
    with pytest.raises(PL.EvidenceError, match="starts on " + CUT):
        PL.run_epoch(_inputs(world, params=dated, bonded=bonded, day=DAY))
    # a chain that goes back to the old rule, or carries a rule on the wrong side of the cut-over
    back = dict(last_old.evidence, day="2026-11-15", previous_evidence_sha256=first_new.evidence_sha256)
    with pytest.raises(PL.EvidenceError, match="goes back to the rule"):
        PL._check_rule_order([last_old.evidence, first_new.evidence, back], None)
    with pytest.raises(PL.EvidenceError, match="on or after the cut-over day"):
        PL._check_rule_order(files, DAY)
    with pytest.raises(PL.EvidenceError, match="before the cut-over day"):
        PL._check_rule_order(files, "2026-11-15")


def test_credit_of_a_job_settled_before_the_cut_over_is_the_same_under_both_rules() -> None:
    """A job settled under the old rule whose 72-hour hold ends after the cut-over is credited on
    its hold day under the new rule. The credit arithmetic did not change: only the floor did."""
    world = _floor_world()
    who = _names(world)
    bonded = tuple(who.values())
    hold_day = "2026-11-16"  # DAY + hold_days (3)
    assert P.hold_days == 3
    under_old = PL.run_epoch(_inputs(world, params=OLD, bonded=bonded, day=hold_day, legacy_replay_before_day="2026-11-17"))
    under_new = PL.run_epoch(_inputs(world, bonded=bonded, day=hold_day))
    for hotkey in who.values():
        old_share, new_share = under_old.shares.members[hotkey], under_new.shares.members[hotkey]
        assert (old_share.supply, old_share.demand) == (new_share.supply, new_share.demand)
    assert under_new.shares.members[who["fay"]].supply > 0  # the open job is credited on its hold day
    assert under_old.shares.members[who["fay"]].floor > 0 == under_new.shares.members[who["fay"]].floor
    # FIX ROUND 3 (an owner ruling): with a cut-over day AFTER the job's settlement (2026-11-14), the new
    # rule pays the job what the old rule would have paid on that day, credit and floor alike
    dated = PL.run_epoch(_inputs(world, params=replace(P, invariant_rule_from_day=CUT), bonded=bonded, day=hold_day))
    for hotkey in who.values():
        old_share, new_share = under_old.shares.members[hotkey], dated.shares.members[hotkey]
        assert (old_share.supply, old_share.demand, old_share.floor) == (new_share.supply, new_share.demand, new_share.floor)


# ---------------------------------------------------------------- 3. missing data fails closed on every network


@pytest.mark.parametrize("network", [None, "local", "test", "finney"])
def test_no_bond_data_means_no_alive_floor_on_any_network(network) -> None:
    world = _floor_world()
    result = PL.run_epoch(_inputs(world, network=network))  # bonded not given
    assert all(share.floor == 0 for share in result.shares.members.values())
    assert any("no bond data" in note for note in result.shares.notes)
    assert PL.rebuild(result.evidence).evidence_sha256 == result.evidence_sha256


@pytest.mark.parametrize("network", [None, "local", "test"])
def test_no_row_value_means_every_fee_capped_floor_is_zero(network, monkeypatch) -> None:
    monkeypatch.setattr(I, "FLOOR_WELFARE_CAP", Fraction(30, 100))  # a variant whose multiple is above 0
    world = _floor_world()
    who = _names(world)
    bonded = (who["bob"], who["fay"])
    with_row = PL.run_epoch(_inputs(world, bonded=bonded, network=network))
    assert _floors(with_row)[who["fay"]] > 0  # 0.0245 x her fee does buy a little floor in this variant
    no_row = PL.run_epoch(_inputs(world, bonded=bonded, network=network, miner_row_usd_micro=None))
    assert _floors(no_row)[who["fay"]] == 0  # never "no cap"
    assert _floors(no_row)[who["bob"]] > 0  # seeded work keeps the trusted floor
    assert any("no row USD value" in note for note in no_row.shares.notes)


def test_mainnet_still_refuses_a_day_without_the_row_value() -> None:
    world = _floor_world()
    with pytest.raises(PL.EvidenceError, match="mainnet refuses the day without it"):
        PL.run_epoch(_inputs(world, bonded=(), network="finney", miner_row_usd_micro=None))


def test_a_bad_standing_factor_is_refused_on_the_live_path_too() -> None:
    world = _floor_world()
    who = _names(world)
    for factor in (10_001, -1, True, 0.5):
        with pytest.raises(PL.EvidenceError, match="standing factor"):
            PL.run_epoch(_inputs(world, bonded=(), standing={who["bob"]: factor}))


def test_independence_records_are_checked_and_published() -> None:
    world = _floor_world()  # no vetted job in this world
    with pytest.raises(PL.EvidenceError, match="not a vetted job of the day"):
        PL.run_epoch(_inputs(world, bonded=(), vetted_independent={"job-1": "cd" * 32}))
    plain = PL.run_epoch(_inputs(world, bonded=()))
    assert "vetted_independent" not in plain.evidence["inputs"]  # written only when given


# ---------------------------------------------------------------- the day statement in the evidence


@pytest.mark.parametrize("te_bp,cap,total", [(500, "37/107", "17/20"), (1000, "2/5", "211/250"), (1500, "2/5", "102/125")])
def test_every_earned_day_publishes_its_rule_and_the_welfare_cap_in_force(te_bp, cap, total) -> None:
    world = _floor_world()
    params = replace(P, emission_tax_bp=te_bp)
    result = PL.run_epoch(_inputs(world, params=params, bonded=()))
    statement = result.evidence["outputs"]["invariant"]
    assert statement == I.day_statement(params)
    assert (statement["rule"], statement["welfare_cap_in_force"], statement["total"], statement["limit"]) == (RULE_FLOORFIX, cap, total, "17/20")
    assert result.evidence["params"]["invariant_rule"] == RULE_FLOORFIX
    assert PL.rebuild(result.evidence).evidence_sha256 == result.evidence_sha256
    from roa.economy import welfare as WF

    assert WF.month_linked_max([result.evidence]) == Fraction(cap)


# ---------------------------------------------------------------- FIX ROUND 3 (an owner ruling)


def test_a_job_posted_before_the_cut_over_and_settled_after_it_keeps_the_old_terms_by_its_posting_day() -> None:
    """(d) The cut-over day is the very day job-1 settled. Without its posting record the job has the
    rule of the day (no fee-bought floor). With the Clerk-signed posting record (posted the day
    before), fay's floor is what the old rule promised when the job was posted. FIX ROUND 4 (R3): a
    bare day is refused; only the signed record is used."""
    world = _floor_world()
    who = _names(world)
    bonded = (who["bob"], who["cy"], who["fay"])
    dated = replace(P, invariant_rule_from_day=DAY)
    clerk = throwaway_keypair()
    (open_job,) = [job for job in world.market.settled_jobs() if job.job_id == "job-1"]
    assert open_job.posted_utc is None  # an escrow job does not carry its posting time
    old_cap = Fraction(22, 100) * Fraction(open_job.tax_usd_micro, 2) / P.floor_active_days / ROW_USD
    plain = PL.run_epoch(_inputs(world, params=dated, bonded=bonded))
    assert _floors(plain)[who["fay"]] == 0 and "posted_before_cutover" not in plain.evidence["inputs"]
    entry = _posting_entry(clerk, open_job, "2026-11-12")
    kept = PL.run_epoch(_inputs(world, params=dated, bonded=bonded, clerk_ss58=clerk.ss58_address,
                                posted_before_cutover={"job-1": entry}))
    assert _floors(kept)[who["fay"]] == min(_floors(kept)[who["bob"]], old_cap) > 0
    assert kept.evidence["inputs"]["posted_before_cutover"]["job-1"] == entry
    assert PL.rebuild(kept.evidence, clerk_ss58=clerk.ss58_address).evidence_sha256 == kept.evidence_sha256
    # FIX ROUND 5 (F2): the settled job keeps the posting hash of the Desk's signed settlement, the evidence
    # publishes it, and a posting record that names another posting (well signed by the Clerk) stops the day.
    assert open_job.job_sha256 == world.market.references("job-1")["job_sha256"] == entry["record"]["posting_sha256"]
    assert open_job.to_dict()["job_sha256"] == open_job.job_sha256
    assert [job["job_sha256"] for job in kept.evidence["inputs"]["jobs"] if job["job_id"] == "job-1"] == [open_job.job_sha256]
    with pytest.raises(PL.EvidenceError, match="another posting than the Desk's settlement"):
        PL.run_epoch(_inputs(world, params=dated, bonded=bonded, clerk_ss58=clerk.ss58_address,
                             posted_before_cutover={"job-1": _posting_entry(clerk, open_job, "2026-11-12", posting_sha256="cd" * 32)}))
    with pytest.raises(PL.EvidenceError, match="gives no hash of its posting"):  # a job file from before this round: nothing to compare
        bare = [replace(job, job_sha256=None) for job in world.market.settled_jobs()]
        PL.run_epoch(_inputs(world, params=dated, bonded=bonded, clerk_ss58=clerk.ss58_address, jobs=bare,
                             posted_before_cutover={"job-1": entry}))
    with pytest.raises(PL.EvidenceError, match="does not hold"):  # FIX ROUND 4 (R3): a bare day is refused
        PL.run_epoch(_inputs(world, params=dated, bonded=bonded, clerk_ss58=clerk.ss58_address,
                             posted_before_cutover={"job-1": "2026-11-12"}))
    with pytest.raises(PL.EvidenceError, match="not a job of the day"):
        PL.run_epoch(_inputs(world, params=dated, bonded=bonded, clerk_ss58=clerk.ss58_address,
                             posted_before_cutover={"job-9": entry}))
    for not_before in (DAY, "2026-11-20"):
        with pytest.raises(PL.EvidenceError, match="on or after the cut-over"):
            PL.run_epoch(_inputs(world, params=dated, bonded=bonded, clerk_ss58=clerk.ss58_address,
                                 posted_before_cutover={"job-1": _posting_entry(clerk, open_job, not_before)}))
    with pytest.raises(PL.EvidenceError, match="start day"):  # a network with no cut-over day has no old job
        PL.run_epoch(_inputs(world, bonded=bonded, clerk_ss58=clerk.ss58_address, posted_before_cutover={"job-1": entry}))
    with pytest.raises(PL.EvidenceError, match="needs no posting record"):  # settled before the cut-over: needs no entry
        PL.run_epoch(_inputs(world, params=replace(P, invariant_rule_from_day=CUT), bonded=bonded, day=CUT,
                             clerk_ss58=clerk.ss58_address, posted_before_cutover={"job-1": _posting_entry(clerk, open_job, "2026-11-12", decided=CUT)}))  # fmt: skip


def test_a_bonded_member_that_has_not_graduated_draws_no_alive_floor() -> None:
    """(e) Laws 1.8: an Entrant draws no alive floor. bob and eve both hold a full bond and both
    supplied accepted seeded work; bob's bond has been full for 12 days, eve's since today."""
    world = _floor_world()
    who = _names(world)
    bob, eve = who["bob"], who["eve"]
    bonded = (bob, eve)
    by_bond_alone = PL.run_epoch(_inputs(world, bonded=bonded))  # no admission records: the bond is all that is known
    assert _floors(by_bond_alone)[bob] > 0 and _floors(by_bond_alone)[eve] > 0
    full = P.supplier_bond_usd_micro
    activities = {bob: AD.Activity(bond_posted_usd_micro=full, sp_bond_full_on="2026-11-01"),
                  eve: AD.Activity(bond_posted_usd_micro=full, sp_bond_full_on=DAY)}  # fmt: skip
    assert P.graduation_clean_days == 7
    assert not AD.is_entrant(activities[bob], DAY, P) and AD.is_entrant(activities[eve], DAY, P)
    result = PL.run_epoch(_inputs(world, bonded=bonded, activities=activities, unit_price_micro=400 * 10**6))
    assert AD.floor_eligible(bonded, world.market.settled_jobs(), DAY, P) == sorted(bonded)  # AF2 alone names both
    assert _floors(result)[bob] > 0 and _floors(result)[eve] == 0
    assert PL.rebuild(result.evidence).evidence_sha256 == result.evidence_sha256


def _signed_entry(clerk, record) -> dict:
    from roa.common import keys

    return {"record": record, "clerk_ss58": clerk.ss58_address, "key_type": keys.signer_key_type(clerk),
            "signature": keys.signature_to_hex(keys.sign_message(clerk, IND.signing_message(record)))}  # fmt: skip


def _posting_entry(clerk, job, posted_day, *, decided=DAY, netuid=77, posting_sha256=None) -> dict:
    """FIX ROUND 4 (R3): the Clerk-signed posting record of an escrow job (economy/posting.py)."""
    from roa.common import keys
    from roa.economy import posting as PO

    # FIX ROUND 5 (F2): the record names the posting hash of the Desk's settlement of the job (job.job_sha256)
    record = PO.build_record(job, netuid, job.job_sha256 if posting_sha256 is None else posting_sha256, posted_day, decided)
    return {"record": record, "clerk_ss58": clerk.ss58_address, "key_type": keys.signer_key_type(clerk),
            "signature": keys.signature_to_hex(keys.sign_message(clerk, PO.signing_message(record)))}  # fmt: skip


def test_a_vetted_job_keeps_the_trusted_floor_only_under_a_clerk_signed_independence_record() -> None:
    """(e) One vetted job: ann (a vetted buyer) pays bob. Without a record bob's floor is capped by
    the fee (0 at launch). With the record of that job, signed by the Clerk the reader names, bob
    draws the normal floor; ann, the demand side, never does."""
    world = make_world(names=("ann", "bob", "cy", "dee"), vetted={"acme": "ann"})
    world.fund("ann", 100)
    job = world.trade("ann", "bob", "vet-1", 2, demand_class=M.CLASS_VETTED, buyer_ref="acme")
    ann, bob = world.addr("ann"), world.addr("bob")
    clerk, stranger = throwaway_keypair(), throwaway_keypair()
    bonded = (ann, bob)
    assert job.demand_class == M.CLASS_VETTED and job.settled_day == DAY

    def run(entry=None, reader_clerk=clerk.ss58_address, approved=True):
        over = {} if entry is None else {"vetted_independent": {"vet-1": entry}}
        return PL.run_epoch(_inputs(world, bonded=bonded, clerk_ss58=reader_clerk, vetted_rule_approved=approved, **over))

    assert _floors(run())[bob] == 0  # no record: capped like open work
    record = IND.build_record(job, 77, DAY)
    entry = _signed_entry(clerk, record)
    with pytest.raises(PL.EvidenceError, match="not approved"):  # FIX ROUND 4 (R1): a valid record is refused until the rule is approved
        run(entry, approved=False)
    held = run(entry)
    assert _floors(held)[bob] > 0 and _floors(held)[ann] == 0
    assert held.evidence["inputs"]["vetted_independent"] == {"vet-1": entry}
    # FIX ROUND 5 (F4): the re-check takes the owner-ruled switch from the reader's network parameters, never from the file
    assert held.evidence["inputs"]["vetted_rule_approved"] is True
    assert PL.rebuild(held.evidence, clerk_ss58=clerk.ss58_address, vetted_rule_approved=True).evidence_sha256 == held.evidence_sha256
    with pytest.raises(PL.EvidenceError, match="never from an evidence file"):
        PL.rebuild(held.evidence, clerk_ss58=clerk.ss58_address)  # the file says approved; this reader's network does not
    with pytest.raises(PL.EvidenceError, match="none is named"):  # a reader that names no Clerk trusts no record
        PL.rebuild(held.evidence, vetted_rule_approved=True)
    with pytest.raises(PL.EvidenceError, match="none is named"):
        run(entry, reader_clerk=None)
    with pytest.raises(PL.EvidenceError, match="another Clerk"):
        run(_signed_entry(stranger, record))  # well signed, by a key the reader does not name
    with pytest.raises(PL.EvidenceError, match="not signed by the named Clerk"):
        run(dict(entry, signature=_signed_entry(stranger, record)["signature"]))
    with pytest.raises(PL.EvidenceError, match="another job or settlement"):
        run(_signed_entry(clerk, dict(record, settlement_sha256="cd" * 32)))  # signed, but for another settlement
    with pytest.raises(PL.EvidenceError, match="another network"):
        run(_signed_entry(clerk, dict(record, netuid=78)))
    with pytest.raises(PL.EvidenceError, match="does not hold"):
        run("cd" * 32)  # the bare hash round 2 accepted


def test_the_evidence_of_an_earned_day_whose_row_was_sent_is_never_replaced(tmp_path, monkeypatch) -> None:
    """(d) FIX ROUND 4 (R5): a day's evidence file is never replaced: other inputs for that day are
    refused (nothing written, nothing sent). Once the row is sent the sent record's rules apply, and
    a stored file that is no longer the one the row was sent under is refused too.

    FIX ROUND 5 (F3, option A): the evidence folder holds the record of LIVE days only. A dry run
    writes to data_dir/dry-run, so a dry run with wrong inputs no longer blocks its day; the refusals
    for a day that HAS an evidence file are unchanged, for dry and live runs alike."""
    from test_eco_demo_cli import EXIT_OK, EXIT_REFUSED, Net, run

    net = Net(tmp_path, network="local")
    monkeypatch.setattr("roa.common.guard.load_key_file", lambda path: net.operator)
    dry, live = net.validator_args(), net.validator_args("--live", "--key-path", str(tmp_path / "proxy-key"))
    folder = tmp_path / "data" / "evidence"
    target, marker = folder / "evidence-2026-11-16.json", folder / "sent-2026-11-16.json"
    emission = net.inputs / "emission.json"
    first_inputs = emission.read_text()

    scratch = tmp_path / "data" / "dry-run" / "evidence-2026-11-16.json"
    code, out, err = run(dry, chain_factory=net.factory)
    assert code == EXIT_OK and scratch.exists() and not folder.exists(), err  # FIX ROUND 5: nothing in the evidence folder
    first_bytes = scratch.read_bytes()
    emission.write_text(json.dumps({"miner_row_usd_micro": 600 * 10**6}))
    code, out, err = run(dry, chain_factory=net.factory)  # other inputs, dry: runs (the day is not blocked), nothing canonical
    assert code == EXIT_OK and "never replaced" not in out and "evidence written" not in out, (out, err)
    assert scratch.read_bytes() != first_bytes and not folder.exists() and net.chain.weight_calls == []
    emission.write_text(first_inputs)
    code, out, err = run(dry, chain_factory=net.factory)  # the first inputs again: the dry-run copy follows the inputs
    assert code == EXIT_OK and not folder.exists() and not marker.exists(), err
    again, first = json.loads(scratch.read_bytes()), json.loads(first_bytes)
    assert {k: v for k, v in again.items() if k != "snapshot_block"} == {k: v for k, v in first.items() if k != "snapshot_block"}

    code, out, err = run(live, chain_factory=net.factory)
    assert code == EXIT_OK and len(net.chain.weight_calls) == 1, err
    sent_bytes = target.read_bytes()
    assert json.loads(marker.read_text()) == {"schema": "roa.evidence-sent/1", "day": "2026-11-16",
                                              "evidence_sha256": PL.hash_canonical(json.loads(sent_bytes))}  # fmt: skip

    code, out, err = run(dry, chain_factory=net.factory)  # the same inputs again: the stored file is kept
    assert "evidence kept" in out and "REFUSED: the row of" not in out and target.read_bytes() == sent_bytes

    emission.write_text(json.dumps({"miner_row_usd_micro": 600 * 10**6}))
    for args in (dry, live):
        code, out, err = run(args, chain_factory=net.factory)
        assert code == EXIT_REFUSED, (out, err)
        assert "already sent" in out and "A published day is never replaced" in out
        assert target.read_bytes() == sent_bytes and len(net.chain.weight_calls) == 1
    emission.write_text(first_inputs)

    changed = json.loads(sent_bytes)
    changed["outputs"]["notes"] = ["edited after the send"]
    target.write_text(json.dumps(changed))
    code, out, err = run(dry, chain_factory=net.factory)
    assert code == EXIT_REFUSED and "is not the one its row was sent under" in out
    assert len(net.chain.weight_calls) == 1
