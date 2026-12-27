"""judges v9 (audit V8: review 2H/5M/1L, review L1/INFO, review L1/INFO). Stdlib stub judges, no network."""

from __future__ import annotations

import hashlib
import json
import os
import stat

import pytest

from _ops_util import fake_env, make_schedule, pulse
from roa.judges import keyfiles, panel, router
from roa.judges.adapters import ProviderError, ProviderReply
from roa.judges.budget import MICRO, CapExceeded, Caps, SpendLedger
from roa.judges.canary import check as canary_check
from roa.judges.drand import seed_from_pulse
from roa.judges.families import ADAPTERS, readiness
from roa.judges.runguard import RunAborted, RunGuard
from roa.judges.service import STATUS_JUDGED, STATUS_QUEUED, JudgeItem, JudgeService

PULSE = pulse(1000)
SEED = seed_from_pulse(PULSE)
TASK, RUBRIC, DELIVERY = "Summarise the report in 100 words.", "Complete, correct, short.", "The report says the bridge is safe."
FAIL = ProviderError("http-status", billed_unknown=False, status=500)


class Stub:
    def __init__(self):
        self.behaviour: dict = {}
        self.default: object = {"mark": 0.8}
        self.calls: list = []

    def call(self, family, spec, call, environ):
        key = "local" if family.is_local else family.family_id
        self.calls.append(key)
        step = self.behaviour.get(key, self.default)
        if isinstance(step, Exception):
            raise step
        text = json.dumps({"mark": step["mark"], "reason": "stub", "steering": bool(step.get("steering", False))})
        return ProviderReply(text=text, in_tokens=1000, out_tokens=50, model_reported=None, finish="stop", http_status=200)


def build(caps: Caps | None = None, ledger: SpendLedger | None = None):
    schedule = make_schedule()
    stub = Stub()
    ledger = ledger or SpendLedger(caps=caps or Caps())
    svc = JudgeService(schedule, ledger, {name: stub for name in ADAPTERS}, environ=fake_env(schedule))
    return svc, stub, ledger


def item(n="i-1", public=True, **kw):
    return JudgeItem(item_id=n, task_text=TASK, rubric_text=RUBRIC, delivery_text=DELIVERY, public=public, **kw)


def first_three(svc, item_id="i-1", exclude=()):
    pool = [f.family_id for f in svc.schedule.draw_pool()]
    return [s.family_id for s in panel.draw_panel(item_id, SEED, pool, seats=3, exclude=exclude).seats]


def next_two(svc, item_id, first):
    pool = [f.family_id for f in svc.schedule.draw_pool()]
    return [s.family_id for s in panel.draw_panel(item_id, SEED, pool, seats=2, tiers=("S", "S"), exclude=first).seats]


# ---------------------------------------------------------------- H1: non-public, local never fills a seat

def test_h1_non_public_vacancy_waits_and_the_local_mark_never_sets_q():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    stub.behaviour.update({a: {"mark": 0.2}, b: {"mark": 0.9}, c: FAIL, "local": {"mark": 0.55}})
    r = svc.judge(item(public=False), PULSE)
    assert r.status == STATUS_QUEUED and r.q_bp is None and "non-public" in r.why
    assert all(s.source != "local" for s in r.seats)
    # v10 (owner rule 1): the same item made public WAITS too; the local model never fills a seat
    svc2, stub2, _ = build()
    stub2.behaviour.update({a: {"mark": 0.2}, b: {"mark": 0.9}, c: FAIL, "local": {"mark": 0.55}})
    pub = svc2.judge(item(public=True), PULSE)
    assert pub.status == STATUS_QUEUED and pub.q_bp is None and all(s.source != "local" for s in pub.seats)


@pytest.mark.parametrize("kw", [{}, {"value_usd_micro": 5 * MICRO}, {"value_usd_micro": 900 * MICRO}, {"value_usd_micro": 10 * MICRO, "dispute": True}])
def test_h1_non_public_judged_results_never_hold_a_local_seat(kw):
    for n in range(40):
        svc, stub, _ = build()
        pool = [f.family_id for f in svc.schedule.draw_pool()]
        for k, fam in enumerate(pool):
            stub.behaviour[fam] = FAIL if (n + k) % 7 == 0 else {"mark": 0.5 + 0.05 * ((n + k) % 5)}
        r = svc.judge(item(f"np-{n}", public=False, **kw), PULSE)
        assert all(s.source != "local" for s in r.seats)
        if r.status == STATUS_JUDGED:
            assert len({s.family_id for s in r.seats if s.source == "drawn"}) >= 3


# ---------------------------------------------------------------- L1: non-public + local model down

def test_l1_non_public_with_the_local_model_down_keeps_the_full_outside_panel():
    svc, stub, _ = build()
    stub.behaviour["local"] = FAIL
    r = svc.judge(item(public=False), PULSE)
    assert r.status == STATUS_JUDGED and r.why.endswith("local-check-unavailable")
    assert len({s.family_id for s in r.seats if s.source == "drawn"}) == 3 and all(s.source == "drawn" for s in r.seats)
    assert r.to_dict()["flags"]["redacted"] is True


def test_l1_non_public_local_down_and_one_vacancy_waits():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    stub.behaviour.update({c: FAIL, "local": FAIL})
    r = svc.judge(item(public=False), PULSE)
    assert r.status == STATUS_QUEUED and r.q_bp is None


# ---------------------------------------------------------------- M2 / review L1: steering re-panel recheck

def test_m2_local_mark_is_checked_again_against_the_final_median():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    d, e = next_two(svc, "i-1/steering-repanel", (a, b, c))
    stub.behaviour.update({a: {"mark": 0.3}, b: {"mark": 0.55}, c: {"mark": 0.95, "steering": True},
                           d: {"mark": 0.95}, e: {"mark": 0.95}, "local": {"mark": 0.55}})
    r = svc.judge(item(public=False), PULSE)
    assert len(r.seats) == 5 and r.status == STATUS_QUEUED and r.q_bp is None and r.held_q_bp == 9500
    assert "after the re-panel" in r.why and stub.calls.count("local") == 1 and r.mode == "restricted"


def test_m2_final_recheck_agreeing_keeps_the_mode_restricted():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    d, e = next_two(svc, "i-1/steering-repanel", (a, b, c))
    stub.behaviour.update({a: {"mark": 0.5}, b: {"mark": 0.55}, c: {"mark": 0.6, "steering": True},
                           d: {"mark": 0.6}, e: {"mark": 0.6}, "local": {"mark": 0.55}})
    r = svc.judge(item(public=False), PULSE)
    assert r.status == STATUS_JUDGED and r.q_bp == 6000 and r.mode == "restricted"
    assert r.why.endswith("local-check-agrees") and stub.calls.count("local") == 1


def test_local_flag_still_counts_after_the_re_panel():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    d, e = next_two(svc, "i-1/steering-repanel", (a, b, c))
    stub.behaviour.update({a: {"mark": 0.6}, b: {"mark": 0.6}, c: {"mark": 0.6}, d: {"mark": 0.6, "steering": True},
                           e: {"mark": 0.6}, "local": {"mark": 0.6, "steering": True}})
    r = svc.judge(item(public=False), PULSE)
    assert r.status == STATUS_QUEUED and "re-panel: 2 of five" in r.why


# ---------------------------------------------------------------- M3: market posts rubric hash AND round

class _Market:
    def __init__(self, **extra):
        self.extra = extra

    def judge_fields(self, job_id):
        return {"item_id": job_id, "value_usd_micro": 30 * MICRO, "lane": None, "dispute": False, "appeal": False, **self.extra}  # v10


@pytest.mark.parametrize("bad", [None, 0, -5, True, "1000"])
def test_m3_market_job_without_a_valid_posted_round_is_refused(bad):
    h = hashlib.sha256(RUBRIC.encode()).hexdigest()
    extra = {"rubric_sha256": h} if bad is None else {"rubric_sha256": h, "drand_round": bad}
    with pytest.raises(ValueError, match="drand_round"):
        JudgeItem.for_market_job(_Market(**extra), "j1", TASK, RUBRIC, DELIVERY)
    with pytest.raises(ValueError, match="drand_round"):  # the caller can never supply the missing round
        JudgeItem.for_market_job(_Market(**extra), "j1", TASK, RUBRIC, DELIVERY, drand_round=1000)


def test_m3_market_job_with_both_fields_is_judged_on_the_posted_round():
    h = hashlib.sha256(RUBRIC.encode()).hexdigest()
    it = JudgeItem.for_market_job(_Market(rubric_sha256=h, drand_round=1000), "j1", TASK, RUBRIC, DELIVERY, public=True)
    assert it.drand_round == 1000 and it.value_usd_micro == 30 * MICRO
    svc, stub, ledger = build()
    assert svc.judge(it, PULSE).status == STATUS_JUDGED
    assert ledger.bind_round("j1", 1001) is False  # the round stays bound


# ---------------------------------------------------------------- M4: one job value

def _router(svc):
    return router.JudgeRouter(svc, router.load_caps(), single_max_usd_micro=20 * MICRO)


def test_m4_router_value_sizes_the_service_panel():
    svc, stub, _ = build()
    r = _router(svc).judge(item(), PULSE, value_usd_micro=900 * MICRO)
    assert r.route == "panel" and r.status == STATUS_JUDGED
    assert len(r.panel_result.seats) == 5 and {s.tier for s in r.panel_result.seats} == {"S"}
    assert r.panel_result.reserve_ok is True


def test_m4_router_refuses_a_value_that_differs_from_the_item():
    svc, stub, _ = build()
    with pytest.raises(ValueError, match="one job value"):
        _router(svc).judge(item(value_usd_micro=5 * MICRO), PULSE, value_usd_micro=900 * MICRO)
    assert stub.calls == []


# ---------------------------------------------------------------- M1 / INFO-2: router keeps the service disposition

@pytest.mark.parametrize("local, judged", [(0.58, True), (0.56, True), (0.54, False)])
def test_m1_non_public_router_uses_the_service_25_point_check_once(local, judged):
    svc, stub, _ = build()
    stub.default = {"mark": 0.8}
    stub.behaviour["local"] = {"mark": local}
    r = _router(svc).judge(item(public=False), PULSE, value_usd_micro=MICRO)
    assert stub.calls.count("local") == 1 and r.attempts == []
    assert r.status == (STATUS_JUDGED if judged else STATUS_QUEUED)
    assert r.why.count("local-check-agrees") == (1 if judged else 0)
    assert r.local_mark_bp == int(round(local * 10000))


# ---------------------------------------------------------------- H2: run-wide USD 10 hard cap / USD 8 abort

def _book(ledger, item_id, fam, amount, actual=None):
    cid = ledger.reserve(item_id=item_id, family_id=fam, tier="A", paid=True, worst_microusd=amount,
                         est_in_tokens=10, max_out_tokens=10, reserve_ok=True)
    ledger.settle(cid, actual_microusd=amount if actual is None else actual, in_tokens=10, out_tokens=10, outcome="ok")


def test_h2_615_ledgers_fit_and_a_third_does_not():
    guard = RunGuard()
    main = SpendLedger(caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    drain = SpendLedger(caps=Caps(month_microusd=1 * MICRO, day_microusd=800_000))
    guard.attach(main)
    guard.attach(drain)
    with pytest.raises(ValueError, match="hard ceiling"):
        guard.attach(SpendLedger(caps=Caps(month_microusd=1 * MICRO, day_microusd=MICRO)))
    with pytest.raises(ValueError):
        RunGuard(hard_microusd=8 * MICRO, abort_microusd=10 * MICRO)


def test_h2_abort_at_8_is_shared_by_both_ledgers_and_sticky():
    guard = RunGuard()
    main = SpendLedger(caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO, family_month_bp=10_000))
    drain = SpendLedger(caps=Caps(month_microusd=1 * MICRO, day_microusd=800_000, family_month_bp=10_000))
    guard.attach(main)
    guard.attach(drain)
    n = 0
    while guard.committed() < 7_400_000:
        _book(main, f"m{n}", "zai", 150_000)
        n += 1
    for k in range(4):
        _book(drain, f"d{k}", "kimi", 150_000)  # SUM of both ledgers passes 8
    assert guard.committed() >= 8 * MICRO and guard.aborted
    for ledger in (main, drain):
        with pytest.raises(RunAborted) as info:  # v14: a guard refusal is a run STOP (RunAborted), never CapExceeded
            ledger.reserve(item_id="x", family_id="qwen", tier="A", paid=True, worst_microusd=1000, est_in_tokens=1, max_out_tokens=1, reserve_ok=True)
        assert info.value.kind == "run-aborted"
        assert ledger.policy(reserve_ok=True).reason == "run-abort-reached"
    # the local model (unpaid) is not a spend and is not refused by the guard
    cid = main.reserve(item_id="x", family_id="local", tier="S", paid=False, worst_microusd=0, est_in_tokens=1, max_out_tokens=1)
    main.release(cid, "test")


def test_h2_hard_cap_refuses_a_reservation_that_would_pass_10():
    guard = RunGuard(hard_microusd=1 * MICRO, abort_microusd=1 * MICRO)
    guard.reserve("a", 900_000)
    with pytest.raises(RunAborted) as info:
        guard.reserve("b", 150_000)
    assert info.value.kind == "run-hard-cap"
    # v14: the denial latched the run (STOP): nothing is admitted any more, a cheaper call included
    assert guard.aborted and "run-hard-cap" in guard.aborted
    guard.release("a")
    with pytest.raises(RunAborted) as again:
        guard.reserve("b", 1)
    assert again.value.kind == "run-aborted"


def test_h2_settlement_above_the_reservation_aborts_the_run():
    guard = RunGuard()
    main = SpendLedger(caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    guard.attach(main)
    _book(main, "o1", "zai", 100_000, actual=140_000)
    assert guard.aborted == "a provider settled above its reservation"
    with pytest.raises(RunAborted):  # v14
        main.reserve(item_id="o2", family_id="kimi", tier="A", paid=True, worst_microusd=1, est_in_tokens=1, max_out_tokens=1)


def test_h2_existing_spend_counts_when_a_ledger_is_attached():
    main = SpendLedger(caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO, family_month_bp=10_000))
    for n in range(54):
        _book(main, f"p{n}", "zai", 150_000)  # 8.10 before the guard exists (a restart)
    guard = RunGuard()
    guard.attach(main)
    assert guard.aborted is not None


def test_h2_service_with_an_aborted_run_makes_no_outside_call_and_items_wait():
    main = SpendLedger(caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    guard = RunGuard()
    guard.attach(main)
    guard.abort("operator stop")
    svc, stub, _ = build(ledger=main)
    for it in (item("a"), item("b", critical=True), item("c", value_usd_micro=900 * MICRO), item("d", public=False),
               item("e", value_usd_micro=MICRO, dispute=True)):
        r = svc.judge(it, PULSE)
        assert r.status == STATUS_QUEUED and r.q_bp is None
    assert stub.calls == []


def test_h2_service_stops_mid_run_when_the_abort_line_is_crossed():
    probe, _, probe_ledger = build()
    assert probe.judge(item("probe"), PULSE).status == STATUS_JUDGED
    per_item = probe_ledger.spent_month()
    assert per_item > 0
    main = SpendLedger(caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    guard = RunGuard(hard_microusd=9 * MICRO, abort_microusd=5 * per_item)
    guard.attach(main)
    svc, stub, _ = build(ledger=main)
    statuses = []
    for n in range(12):
        try:
            statuses.append(svc.judge(item(f"s{n}"), PULSE).status)
        except RunAborted:  # v14: the latch is a run STOP (RunAborted), the caller stops
            statuses.append("stopped")
    assert statuses[:4] == [STATUS_JUDGED] * 4 and "stopped" in statuses and guard.aborted
    assert guard.committed() <= 5 * per_item + 3 * main.caps.call_microusd  # at most one panel in flight past the line
    before = len(stub.calls)
    try:  # the ledger policy already says run-abort-reached (the item waits, 0 calls) or the guard refuses
        assert svc.judge(item("late"), PULSE).status == STATUS_QUEUED
    except RunAborted:
        pass
    assert len(stub.calls) == before


def test_h2_p0_canary_is_metered_by_the_same_guard():
    guard = RunGuard(hard_microusd=MICRO, abort_microusd=MICRO)
    asked = []

    def ask(fam, prompt):
        asked.append(fam)
        return None

    metered = guard.metered(ask, 300_000)
    with pytest.raises(RunAborted):  # v10: the run-wide stop ends P0 loudly (never recorded as no-reply)
        canary_check(["a", "b", "c", "d", "e"], metered)
    assert asked == ["a", "b", "c"]
    assert guard.committed() == 900_000


# ---------------------------------------------------------------- M5: ROA keys only

def test_m5_preflight_names_ambient_credentials_without_values():
    schedule = make_schedule()
    env = {"OPENROUTER_API_KEY": "x-value-1", "HOME": "/tmp"}
    problems = keyfiles.roa_keys_only_preflight(schedule, env)
    assert "ambient:OPENROUTER_API_KEY" in problems and f"missing:{keyfiles.KEYS_DIR_ENV}" in problems
    assert "x-value-1" not in repr(problems)
    # v10: a key folder that does not exist is refused
    assert keyfiles.roa_keys_only_preflight(schedule, {keyfiles.KEYS_DIR_ENV: "/nowhere"}) == [f"not-a-folder:{keyfiles.KEYS_DIR_ENV}"]
    # v14: every enabled outside family needs a key_file, confined to the folder, present, mode 600
    problems = keyfiles.roa_keys_only_preflight(schedule, {keyfiles.KEYS_DIR_ENV: os.path.dirname(__file__)})
    assert problems and all(p.startswith("no-key-file:") for p in problems)


def test_m5_roa_keys_only_drops_ambient_keys_and_takes_the_key_file(tmp_path):
    schedule = make_schedule()
    env = fake_env(schedule)
    outside = [f for f in schedule.draw_pool() if not f.is_local and f.auth_scheme != "none"]
    fam = outside[0]
    assert readiness(fam, env).ready
    clean = keyfiles.environ_with_key_files(schedule, env, roa_keys_only=True)
    assert not clean.get(fam.api_key_env) and fam.api_key_env in readiness(fam, clean).missing
    if fam.key_file is not None:
        path = tmp_path / fam.key_file
        path.write_text(f"{fam.api_key_env}=from-roa-file\n")
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        merged = keyfiles.environ_with_key_files(schedule, dict(env, **{keyfiles.KEYS_DIR_ENV: str(tmp_path)}), roa_keys_only=True)
        assert merged[fam.api_key_env] == "from-roa-file"
