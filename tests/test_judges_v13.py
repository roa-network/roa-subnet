"""(six seats): HARD aggregate ceiling on the MAXIMUM bill,
one run id = one guard file, Entrant = exactly two outside tier-A, no start after the latch, durable appeal,
pins across resume, P12 exclusions, gateway provenance, structured 1211 fallback, drand preflight, P9 resume."""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest

from _ops_util import fake_env, make_schedule
from roa.judges import panel
from roa.judges.budget import MICRO, Caps, CapExceeded, SpendLedger
from roa.judges.families import worst_case_microusd
from roa.judges.run615 import Runner615, RunnerRefused
from roa.judges.runguard import RunAborted, RunGuard, RunStateInUse
from roa.judges.service import STATUS_JUDGED, STATUS_QUEUED, STATUS_REFUSED, JudgeItem, JudgeService

import test_judges_v10 as v10
import test_judges_v11 as v11
import test_judges_v12 as v12

HARD, ABORT = 10 * MICRO, 8 * MICRO


def g615(path=None, run_id=None):
    """The 615 guard as the runner builds it (2x counted share, headroom = hard - abort, bounded calls)."""
    return RunGuard(HARD, ABORT, headroom_microusd=HARD - ABORT, overbill_pct=200, state_path=path, run_id=run_id,
                    require_bounded=True)


def gmax(abort=HARD):
    """The pure maximum-bill rule: every open call counted at exactly its maximum bill, no margin."""
    return RunGuard(HARD, abort, headroom_microusd=0, overbill_pct=100, require_bounded=True)


def _fill(g, target):
    """Settled spend up to exactly target (each call billed at its maximum), on any guard."""
    n = 0
    while g.billed() < target:
        step = min(400_000, target - g.billed())
        g.reserve(f"fill{n}", step)
        g.settle(f"fill{n}", step)
        n += 1


def _max_bills_ok(g):
    open_max = g._db.execute("SELECT COALESCE(SUM(worst_microusd), 0) FROM calls WHERE state = 'open'").fetchone()[0]
    return g.billed() + int(open_max) <= HARD


# ---------------------------------------------------------------- (1) HARD aggregate ceiling on maximum bills

def test_the_reservation_is_the_providers_maximum_bill_price_times_max_tokens():
    schedule = make_schedule()
    spec = schedule.get("kimi").tier_for("S")
    worst = worst_case_microusd(spec, 4000, schedule.limits.max_out_tokens)
    # any honest bill for <= 4000 bytes in (a token covers >= 1 byte) and <= max_out_tokens out is <= worst
    from roa.judges.families import cost_microusd

    assert cost_microusd(spec.price_in, spec.price_out, 4000, schedule.limits.max_out_tokens) <= worst
    assert worst > 0


def test_unbounded_call_is_refused_before_dispatch():
    g = g615()
    with pytest.raises(RunAborted, match="unbounded-call"):
        g.reserve("free", 0)
    assert g.report()["open_calls"] == 0


@pytest.mark.parametrize("seed", range(80))
def test_honest_bills_keep_billed_at_or_below_10_for_every_interleaving(seed):
    """Every provider bills <= its maximum (the reservation): billed <= USD 10 holds UNCONDITIONALLY, and at
    every admission billed + all open maximum bills <= USD 10."""
    rnd = random.Random(seed)
    for g in (g615(), gmax(), gmax(abort=ABORT)):
        open_ids, n = [], 0
        for _ in range(400):
            if open_ids and rnd.random() < 0.4:
                cid, worst = open_ids.pop(rnd.randrange(len(open_ids)))
                g.settle(cid, rnd.randint(0, worst))
            else:
                worst = rnd.randint(1, 400_000)
                try:
                    g.reserve(f"r{n}", worst)
                    g.start(f"r{n}")
                    open_ids.append((f"r{n}", worst))
                    n += 1
                except RunAborted:
                    pass
            assert _max_bills_ok(g)
        for cid, worst in open_ids:
            g.settle(cid, worst)
        assert g.billed() <= HARD


def test_case_7_00_plus_0_15_billed_3_10_latches_and_nothing_starts_after():
    g = g615()
    v11._fill_settled(g, 7_000_000)
    g.reserve("big", 150_000)
    g.start("big")
    g.reserve("queued", 100_000)  # admitted before the latch, not yet sent
    g.settle("big", 3_100_000)  # 20x its own maximum bill: the provider broke its own price
    assert g.billed() == 10_100_000 and g.aborted  # recorded unclipped + latched in the same step
    with pytest.raises(RunAborted):
        g.start("queued")  # (4) an admitted request may not start after the latch
    assert g.call_state("queued") == ("released", 0)
    with pytest.raises(RunAborted):
        g.reserve("next", 1)
    assert any(k == "refused-after-latch" for k, _ in g.events())


@pytest.mark.parametrize("settled, worst, admitted", [
    (9_950_000, 150_000, False),  # USD 10.10 of maximum bills: refused before dispatch
    (9_940_000, 150_000, False),  # USD 10.09: refused
    (9_850_000, 150_000, True),   # USD 10.00 exactly: admitted
])
def test_the_10_09_and_10_10_cases_on_maximum_bills(settled, worst, admitted):
    g = gmax()
    _fill(g, settled)
    try:
        g.reserve("big", worst)
    except RunAborted as exc:
        assert not admitted and exc.kind in ("run-hard-cap", "run-max-bill") and g.billed() == settled
        return
    assert admitted
    g.settle("big", worst)  # an honest bill (<= its maximum)
    assert g.billed() <= HARD


def test_the_16_20_aggregate_case_admits_at_most_10_of_maximum_bills():
    g = gmax()
    admitted = []
    for n in range(108):  # USD 16.20 of 0.15 maximum bills asked for at once
        try:
            g.reserve(f"c{n}", 150_000)
            g.start(f"c{n}")
            admitted.append(f"c{n}")
        except RunAborted:
            pass
    assert len(admitted) == 66  # 66 x 0.15 = 9.90 <= 10 < 67 x 0.15
    for cid in admitted:
        g.settle(cid, 150_000)  # every call bills its full maximum
    assert g.billed() == 9_900_000 <= HARD


@pytest.mark.parametrize("honest", [True, False])
@pytest.mark.parametrize("seed", range(60))
def test_random_over_bills_latch_at_once_and_no_request_starts_after(seed, honest):
    """v14: two variants of the SAME random interleaving per seed.
    honest=True: every bill stays within its published per-call maximum -> billed <= USD 10 at EVERY step.
    honest=False: about 5% of bills go above the provider's own maximum -> the run latches at that settle,
    nothing starts after it, and billed - 10 is bounded by the providers' own excess over their maxima (the
    documented residual; the outer stop is the owner's USD 10/day cap on every ROA key)."""
    rnd = random.Random(1000 + seed)
    g = g615()
    reserved, started, n, over, excess = [], [], 0, False, 0
    for _ in range(500):
        roll = rnd.random()
        if started and roll < 0.35:
            cid, worst = started.pop(rnd.randrange(len(started)))
            bill = rnd.randint(0, worst)
            rogue = rnd.random() < 0.05
            if rogue and not honest:
                bill = rnd.randint(worst + 1, 60 * worst + 3 * MICRO)  # above the provider's own maximum
            g.settle(cid, bill)
            if bill > worst:
                over = True
                excess += bill - worst
                assert g.aborted
            if honest:
                assert g.billed() <= HARD, "an honest bill took billed spend above USD 10"
        elif reserved and roll < 0.7:
            cid, worst = reserved.pop(rnd.randrange(len(reserved)))
            try:
                g.start(cid)
                assert not over and g.aborted is None, "a request started after the latch"
                started.append((cid, worst))
            except RunAborted:
                assert g.aborted
        else:
            worst = rnd.randint(1, 150_000)
            try:
                g.reserve(f"r{n}", worst)
                reserved.append((f"r{n}", worst))
                n += 1
            except RunAborted:
                pass
    for cid, worst in started:
        g.settle(cid, worst)
        if honest:
            assert g.billed() <= HARD
    if honest:
        assert not over and g.billed() <= HARD  # the ceiling holds: really checked, never excused
    else:
        assert g.billed() <= HARD + excess  # residual = only the providers' own over-bills above their maxima
        if g.billed() > HARD:
            assert over and g.aborted


def test_output_above_max_tokens_breaks_the_bound_and_latches(tmp_path):
    g = g615(str(tmp_path / "g.db"), run_id="r")
    led = SpendLedger(str(tmp_path / "l.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led, "MAIN")
    cid = led.reserve(item_id="i", family_id="kimi", tier="S", paid=True, worst_microusd=10_000, est_in_tokens=10, max_out_tokens=100)
    led.start(cid)
    led.settle(cid, actual_microusd=5_000, in_tokens=10, out_tokens=101, outcome="ok")
    assert g.aborted and "bound broken" in g.aborted
    g.close()


# ---------------------------------------------------------------- (4) no admitted request starts after the latch

def test_service_dispatch_gate_never_sends_after_the_latch(tmp_path):
    g = g615(str(tmp_path / "g.db"), run_id="r")
    led = SpendLedger(str(tmp_path / "l.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led, "MAIN")
    svc, stub, _ = v10.build(ledger=led)
    real = g.reserve

    def latch_after_admission(call_id, worst, kind="ledger"):
        real(call_id, worst, kind)
        g.abort("another request latched the run")  # e.g. a concurrent settle above its maximum

    g.reserve = latch_after_admission
    with pytest.raises(RunAborted):  # v14: the latch is a run STOP, never a vacant seat
        svc.judge(v10.item("gate-1"), v10.PULSE)
    assert stub.calls == []
    assert led.spent_total() == 0 and g.billed() == 0
    g.close()


# ---------------------------------------------------------------- (2) one run id = one guard file

def test_a_fresh_guard_file_can_never_reuse_a_run_id(tmp_path):
    gp = tmp_path / "g.db"
    caps = Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO)
    g = g615(str(gp), run_id="run-a")
    led = SpendLedger(str(tmp_path / "l.db"), caps=caps)
    g.attach(led, "MAIN")
    g.reserve("p0:x", 100_000, kind="p0")
    g.settle("p0:x", 100_000)  # P0 spend lives only in the guard file
    led.close()
    g.close()
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        g615(str(tmp_path / "other.db"), run_id="run-a")  # another file, same run id
    os.rename(gp, tmp_path / "g.db.moved")  # the guard file replaced by a fresh one at the same path
    for side in ("-wal", "-shm"):
        if os.path.exists(str(gp) + side):
            os.rename(str(gp) + side, str(tmp_path / ("moved" + side)))
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        g615(str(gp), run_id="run-a")
    assert not gp.exists()  # the refused fresh guard created no file
    os.rename(tmp_path / "g.db.moved", gp)  # the original guard file: P0 spend and the run survive
    for side in ("-wal", "-shm"):
        if os.path.exists(str(tmp_path / ("moved" + side))):
            os.rename(str(tmp_path / ("moved" + side)), str(gp) + side)
    g2 = g615(str(gp), run_id="run-a")
    assert g2.billed() >= 100_000
    g2.close()


def test_ledgers_are_bound_to_the_guard_file_not_only_the_run_name(tmp_path):
    caps = Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO)
    lp = str(tmp_path / "l.db")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    g1 = g615(str(tmp_path / "a" / "g.db"), run_id="run-x")
    led = SpendLedger(lp, caps=caps)
    g1.attach(led, "MAIN")
    led.close()
    g1.close()
    # v14: the run-id registry is host-wide: the same run name in ANOTHER directory is refused outright
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        g615(str(tmp_path / "b" / "g.db"), run_id="run-x")
    assert not (tmp_path / "b" / "g.db").exists()
    g3 = g615(str(tmp_path / "b" / "g.db"), run_id="run-y")  # another run id: its own guard file
    with pytest.raises(RunStateInUse, match="another run guard"):
        g3.attach(SpendLedger(lp, caps=caps), "MAIN")  # and it can never take over run-x's ledger
    g3.close()


def test_results_lines_of_another_guard_file_refuse_the_restart(tmp_path):
    r, _ = v12._runner12(tmp_path)
    path = v12._plan(tmp_path)
    out = tmp_path / "o.jsonl"
    out.write_text(json.dumps({"phase": "P0", "item_id": "canary", "run_id": "run-12", "phases_sha256": v12._sha(path),
                               "guard_uid": "f" * 32}) + "\n")
    with pytest.raises(RunnerRefused, match="another guard file"):
        r.run(path, str(out), v12._sha(path))
    r.close()


# ---------------------------------------------------------------- (6) pins bound across resume

def test_caps_and_phases_are_pinned_across_resume(tmp_path):
    r, _ = v12._runner12(tmp_path)
    path = v12._plan(tmp_path)
    out = str(tmp_path / "o.jsonl")
    r.run(path, out, v12._sha(path))
    r.close()
    with pytest.raises(RunStateInUse, match="main_caps"):
        v12._runner12(tmp_path, main_caps=Caps(month_microusd=9 * MICRO, day_microusd=8 * MICRO))
    r2, _ = v12._runner12(tmp_path)
    other = tmp_path / "plan2.json"
    p = json.loads(Path(path).read_text())
    p["phases"][0]["note"] = "changed"
    other.write_text(json.dumps(p))
    with pytest.raises(RunStateInUse, match="phases_sha256"):
        r2.run(str(other), out, v12._sha(other))
    r2.close()


# ---------------------------------------------------------------- (3) Entrant: v4 - the local judge and two tier-A

def test_entrant_panel_plan_is_exactly_two_tier_a():
    # v4 (spec 09 S4): "the cheapest panel (the local judge and two tier-A judges)" - the plan
    # draws two outside tier-A seats and adds the local judge's seat (local_seat=True).
    plan = panel.panel_plan(2 * MICRO, lane="entrant")
    assert plan.tiers == ("A", "A") and plan.size == panel.SIZE_ENTRANT and plan.judged and plan.local_seat
    assert panel.panel_plan(2 * MICRO, lane="entrant", cap_used_bp=8_000).tiers == ("A", "A")
    assert not panel.panel_plan(2 * MICRO, lane="entrant", cap_used_bp=10_000).judged
    assert panel.panel_plan(2 * MICRO, lane="entrant", dispute=True).tiers == panel.TIERS_LARGE
    assert not panel.panel_plan(2 * MICRO, lane="entrant", dispute=True).local_seat
    with pytest.raises(panel.PanelError, match="at most USD 5"):
        panel.panel_plan(6 * MICRO, lane="entrant")
    assert panel.median_bp([7000, 8001]) == 7500 and panel.needs_review_two([5000, 7600])


def test_entrant_item_is_judged_by_the_local_judge_and_two_tier_a_median_of_three():
    svc, stub, _ = v10.build()
    stub.default = {"mark": 0.7}
    result = svc.judge(v10.item("ent-1", value_usd_micro=2 * MICRO, lane="entrant"), v10.PULSE)
    assert result.status == STATUS_JUDGED and result.why.startswith("median-of-three")
    # the two outside seats are tier-A; the local seat is the schedule's local family (tier S in the
    # fixture; spec 09 s7.1 calls the local model tier A)
    assert [s.tier for s in result.seats[:2]] == ["A", "A"]
    assert [s.source for s in result.seats] == ["drawn", "drawn", "local"]
    assert len({s.family_id for s in result.seats}) == 3 and "local" in stub.calls
    assert result.q_bp == 7000


def test_entrant_marks_far_apart_or_one_flag_are_held():
    # v4: the Entrant panel is a 3-seat panel (the local judge and two tier-A judges), so it
    # follows the standard 3-seat rules: a spread above 25 points, or one steering flag, adds
    # two tier-S judges (re-panel, median-of-five); two or more flags hold the item.
    svc, stub, _ = v10.build()
    first = panel.draw_panel("ent-2", v10.SEED, [f.family_id for f in svc.schedule.draw_pool()], tiers=("A", "A")).seats
    stub.behaviour[first[0].family_id] = {"mark": 0.9}
    stub.behaviour[first[1].family_id] = {"mark": 0.3}
    held = svc.judge(v10.item("ent-2", value_usd_micro=2 * MICRO, lane="entrant"), v10.PULSE)
    assert held.status == STATUS_JUDGED and "median-of-five" in held.why and len(held.seats) == 5
    svc2, stub2, _ = v10.build()
    first = panel.draw_panel("ent-3", v10.SEED, [f.family_id for f in svc2.schedule.draw_pool()], tiers=("A", "A")).seats
    stub2.behaviour[first[0].family_id] = {"mark": 0.8, "steering": True}
    stub2.behaviour[first[1].family_id] = {"mark": 0.8, "steering": True}
    flagged = svc2.judge(v10.item("ent-3", value_usd_micro=2 * MICRO, lane="entrant"), v10.PULSE)
    assert flagged.status == STATUS_QUEUED and flagged.held_q_bp is not None  # two flags hold the item


def test_entrant_task_above_usd_5_is_refused():
    svc, stub, _ = v10.build()
    result = svc.judge(v10.item("ent-4", value_usd_micro=6 * MICRO, lane="entrant"), v10.PULSE)
    assert result.status == STATUS_REFUSED and stub.calls == []


# ---------------------------------------------------------------- (7) P12 keeps the P0 exclusions

def test_router_keeps_the_callers_exclusions():
    from roa.judges.router import FamilyCaps, JudgeRouter

    svc, stub, _ = v10.build()
    router = JudgeRouter(svc, FamilyCaps(month_microusd={f.family_id: 9 * MICRO for f in svc.schedule.draw_pool()}), 5 * MICRO)
    out = v10.first_three(svc, "r-1")[0]
    routed = router.judge(v10.item("r-1"), v10.PULSE, value_usd_micro=30 * MICRO, exclude=[out])
    assert out not in [s.family_id for s in routed.panel_result.seats] and out not in stub.calls


def test_never_calls_a_family_dropped_in_p0(tmp_path):
    r, stub = v12._runner12(tmp_path, behaviour={"kimi": {"mark": 0.8}})
    path = v12._plan(tmp_path)
    out = tmp_path / "o.jsonl"
    real = r.canary
    r.canary = lambda fams=None: dict(real(fams), kimi="changed")  # kimi failed P0
    r.run(path, str(out), v12._sha(path))
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    p12 = [x for x in rows if x["phase"] == "P12"][0]
    assert "kimi" in p12["excluded"]
    seats = (p12["record"].get("panel") or {}).get("seats") or []
    assert all(s.get("family_id") != "kimi" for s in seats)
    r.close()


# ---------------------------------------------------------------- (8) gateway provenance: builder only

def _keys(tmp_path, schedule):
    return v10._key_dir(tmp_path, schedule)


def test_roa_keys_only_is_provenance_not_a_flag(tmp_path):
    schedule = make_schedule(mutate=v10._with_key_files)
    with pytest.raises(ValueError, match="provenance"):
        JudgeService(schedule, SpendLedger(caps=Caps()), {}, environ={}, roa_keys_only=True)
    led = SpendLedger(str(tmp_path / "l.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    with pytest.raises(ValueError, match="persisted run guard"):
        JudgeService.roa_keys_only_service(schedule, led, key_dir=_keys(tmp_path, schedule), base_environ={})
    g = g615(str(tmp_path / "g.db"), run_id="gw")
    g.attach(led, "MAIN")
    env = fake_env(schedule)
    models = {k: v for k, v in env.items() if k not in {f.api_key_env for f in schedule.families}}
    svc = JudgeService.roa_keys_only_service(schedule, led, key_dir=_keys(tmp_path, schedule), base_environ={}, models_values=models,
                                             adapters={})
    assert svc.roa_keys_only and svc.provenance["run_id"] == "gw" and svc.provenance["guard_uid"] == g.guard_uid
    assert g.pin("key_dir") == os.path.realpath(_keys(tmp_path, schedule))
    with pytest.raises(ValueError, match="preflight"):
        JudgeService.roa_keys_only_service(schedule, led, key_dir=_keys(tmp_path, schedule),
                                           base_environ={schedule.get("kimi").api_key_env: "ambient"})
    (tmp_path / "o").mkdir()
    other = v10._key_dir(tmp_path / "o", schedule)  # v14: a complete key folder (preflight passes), but another one
    with pytest.raises(RunStateInUse, match="key_dir"):
        JudgeService.roa_keys_only_service(schedule, led, key_dir=str(other), base_environ={})
    g.close()


def test_market_bound_is_not_an_init_field():
    with pytest.raises(TypeError):
        JudgeItem(item_id="i", task_text="t", rubric_text="r", delivery_text="d", public=True, market_bound=True)
    item = JudgeItem.for_market_job(v10._Market(), "j1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
    assert item.market_bound


# ---------------------------------------------------------------- (10) drand preflight

@pytest.mark.parametrize("mutate, text", [
    (lambda p: p["phases"][0]["items"][0].update(drand_round=0), "above 0"),
    (lambda p: p["phases"][0]["items"][0].update(drand_round=-5), "above 0"),
    (lambda p: p["phases"][0]["items"][0].update(pulse_signature_hex="ab" * 32), "48 bytes"),
    (lambda p: p["phases"][0]["items"][0].update(pulse_signature_hex="zz" * 48), "48 bytes"),
    (lambda p: p["market_jobs"]["job-x"].update(drand_round=0), "drand_round"),
    (lambda p: p["market_jobs"]["job-x"].update(extra=1), "fields are exactly"),
    (lambda p: p["market_jobs"]["job-x"].update(lane="vip"), "lane"),
])
def test_bad_drand_round_or_signature_fails_preflight(tmp_path, mutate, text):
    path = v12._plan(tmp_path, mutate)
    with pytest.raises(RunnerRefused, match=text):
        Runner615.load_phases(path, v12._sha(path))


# ---------------------------------------------------------------- (11) P9 keeps observations on resume; sticky STOP

def test_observations_survive_a_resume(tmp_path):
    r, _ = v12._runner12(tmp_path)
    path = v12._plan(tmp_path)
    out = str(tmp_path / "o.jsonl")
    first = r.run(path, out, v12._sha(path))
    r.close()
    r2, stub2 = v12._runner12(tmp_path)
    second = r2.run(path, out, v12._sha(path))
    assert stub2.calls == [] and second["gold_agreement_bp"] == first["gold_agreement_bp"]
    fam = sorted(first["gold_agreement_bp"])[0]
    assert r2.main.gold.agreement_bp(fam) is not None
    r2.close()


def test_a_stopped_run_stays_stopped(tmp_path):
    r, _ = v12._runner12(tmp_path)
    path = v12._plan(tmp_path)
    out = str(tmp_path / "o.jsonl")
    real = r._run_item

    def aborted_item(raw, phase_id, *a):
        if phase_id == "P3":
            return "aborted", {"error": "run-hard-cap"}, {}
        return real(raw, phase_id, *a)

    r._run_item = aborted_item
    s = r.run(path, out, v12._sha(path))
    assert s["stopped"] and r.guard.aborted  # an item refused by the guard stops the run and latches it
    r.close()
    r2, stub2 = v12._runner12(tmp_path)
    assert r2.run(path, out, v12._sha(path))["stopped"] and stub2.calls == []
    r2.close()


# ---------------------------------------------------------------- (5) appeal: window, settled, restart, never twice

def test_appeal_window_settled_refusal_and_restart_durability(tmp_path):
    w, M = v12._market(tmp_path, "CHECK_JUDGES")
    m = w.market
    # (b two keys): the payer's key first, so the judges' verdict decides the
    # job and can be appealed (a mark alone leaves it delivered: 'only a job decided by the judges can be appealed')
    m.accept(w.acceptance("ann", "job-1"))
    m.fix_judge_round("job-1", 1000)
    m.verdict("job-1", 3000, M.METHOD_JUDGES, "ab" * 32)
    m._jobs["job-1"].verdict_utc = "2000-01-01T00:00:00Z"  # the verdict is older than the window
    with pytest.raises(M.MarketError, match="appeal window"):
        m.mark_appeal("job-1")
    m._jobs["job-1"].verdict_utc = m._clock()
    m.mark_appeal("job-1")
    raw = json.loads((tmp_path / "desk.json").read_text())
    assert raw[M.JOB_LANES_KEY]["job-1"]["appeal_open"] is True
    job = m._jobs.pop("job-1")  # restart without journal replay
    m._desk_posts = m._load_desk_counts()
    with pytest.raises(M.MarketError, match="already appealed"):
        m.mark_appeal("job-1")  # once, also across a restart
    m._jobs["job-1"] = job
    m.verdict("job-1", 9000, M.METHOD_JUDGES, "cd" * 32)  # the appeal panel decides
    assert m._job_lanes["job-1"]["appeal_open"] is False


def test_a_paid_job_is_never_appealed_or_paid_twice(tmp_path):
    w, M = v12._market(tmp_path, "CHECK_JUDGES")
    m = w.market
    m.accept(w.acceptance("ann", "job-1"))  # (two keys): decided, so ready to settle
    m.fix_judge_round("job-1", 1000)
    m.verdict("job-1", 9000, M.METHOD_JUDGES, "ab" * 32)
    m._job_lanes["job-1"]["appeal_open"] = True  # an open appeal (e.g. restored from disk)
    with pytest.raises(M.MarketError, match="appeal of this job is open"):
        m.settle("job-1")
    m._job_lanes["job-1"]["appeal_open"] = False
    m.settle("job-1")
    with pytest.raises(M.MarketError):
        m.mark_appeal("job-1")  # settled: refused
    with pytest.raises(M.MarketError):
        m.settle("job-1")  # never paid twice
