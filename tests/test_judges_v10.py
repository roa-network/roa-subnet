"""judges v10 (audit V9: review). Stdlib stub judges, no network, no keys."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import datetime, timezone

import pytest

from _ops_util import fake_env, make_schedule, pulse
from roa.judges import keyfiles, panel
from roa.judges.adapters import ProviderError, ProviderReply, default_adapters
from roa.judges.budget import MICRO, CapExceeded, Caps, SpendLedger
from roa.judges.canary import check as canary_check
from roa.judges.drand import seed_from_pulse
from roa.judges.families import ADAPTERS
from roa.judges.run615 import Runner615, RunnerRefused, unconfirmed_prices
from roa.judges.runguard import RunAborted, RunGuard
from roa.judges.service import MARKET_JUDGE_FIELDS, STATUS_JUDGED, STATUS_QUEUED, JudgeItem, JudgeService

PULSE = pulse(1000)
SEED = seed_from_pulse(PULSE)
TASK, RUBRIC, DELIVERY = "Summarise the report in 100 words.", "Complete, correct, short.", "The report says the bridge is safe."
FAIL = ProviderError("http-status", billed_unknown=False, status=500)
H = hashlib.sha256(RUBRIC.encode()).hexdigest()


class Stub:
    def __init__(self):
        self.behaviour: dict = {}
        self.default: object = {"mark": 0.8}
        self.calls: list = []
        self.models: list = []

    def call(self, family, spec, call, environ):
        key = "local" if family.is_local else family.family_id
        self.calls.append(key)
        self.models.append((key, environ.get(spec.model_env)))
        step = self.behaviour.get(key, self.default)
        if callable(step):
            step = step(environ.get(spec.model_env))
        if isinstance(step, Exception):
            raise step
        text = json.dumps({"mark": step["mark"], "reason": "stub", "steering": bool(step.get("steering", False))})
        return ProviderReply(text=text, in_tokens=1000, out_tokens=50, model_reported=None, finish="stop", http_status=200)


def build(ledger=None, env=None, schedule=None):
    schedule = schedule or make_schedule()
    stub = Stub()
    ledger = ledger or SpendLedger(caps=Caps())
    svc = JudgeService(schedule, ledger, {name: stub for name in ADAPTERS}, environ=env or fake_env(schedule))
    return svc, stub, ledger


def item(n="i-1", public=True, **kw):
    return JudgeItem(item_id=n, task_text=TASK, rubric_text=RUBRIC, delivery_text=DELIVERY, public=public, **kw)


def first_three(svc, item_id="i-1"):
    pool = [f.family_id for f in svc.schedule.draw_pool()]
    return [s.family_id for s in panel.draw_panel(item_id, SEED, pool, seats=3).seats]


def next_two(svc, item_id, first):
    pool = [f.family_id for f in svc.schedule.draw_pool()]
    return [s.family_id for s in panel.draw_panel(item_id, SEED, pool, seats=2, tiers=("S", "S"), exclude=first).seats]


def _book(ledger, item_id, fam, worst, actual=None):
    cid = ledger.reserve(item_id=item_id, family_id=fam, tier="A", paid=True, worst_microusd=worst, est_in_tokens=1,
                         max_out_tokens=1, reserve_ok=True)
    ledger.settle(cid, actual_microusd=worst if actual is None else actual, in_tokens=1, out_tokens=1, outcome="ok")


# ---------------------------------------------------------------- owner rule 1: no local seat, public too

@pytest.mark.parametrize("public", [True, False])
@pytest.mark.parametrize("kw", [{}, {"value_usd_micro": 5 * MICRO}, {"value_usd_micro": 900 * MICRO}, {"value_usd_micro": MICRO, "dispute": True}])
def test_r1_any_vacancy_waits_for_an_outside_judge_public_or_not(public, kw):
    svc, stub, _ = build()
    a = first_three(svc)[0]
    stub.behaviour.update({a: FAIL, "local": {"mark": 0.55}})
    r = svc.judge(item(public=public, **kw), PULSE)
    if r.status == STATUS_JUDGED:  # a large/dispute panel that never drew 'a'
        assert a not in {s.family_id for s in r.seats}
    else:
        assert r.q_bp is None and r.status == STATUS_QUEUED
    assert all(s.source != "local" for s in r.seats)


def test_r1_public_20_90_local_55_waits_and_local_is_not_asked():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    stub.behaviour.update({a: {"mark": 0.2}, b: {"mark": 0.9}, c: FAIL, "local": {"mark": 0.55}})
    r = svc.judge(item(public=True), PULSE)
    assert r.status == STATUS_QUEUED and r.q_bp is None and "public: 1-seats-vacant" in r.why
    assert "local" not in stub.calls and all(s.source != "local" for s in r.seats)


def test_r1_random_items_never_hold_a_local_seat_and_judged_means_full_outside_panel():
    for n in range(60):
        svc, stub, _ = build()
        for k, fam in enumerate(f.family_id for f in svc.schedule.draw_pool()):
            stub.behaviour[fam] = FAIL if (n + k) % 5 == 0 else {"mark": 0.5 + 0.05 * ((n + k) % 4)}
        r = svc.judge(item(f"r-{n}", public=n % 2 == 0), PULSE)
        assert all(s.source != "local" for s in r.seats)
        if r.status == STATUS_JUDGED:
            assert all(s.mark_bp is not None and s.source == "drawn" for s in r.seats)


# ---------------------------------------------------------------- owner rule 5: held non-public re-panel stays restricted

def test_r5_held_non_public_re_panel_keeps_mode_restricted():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    d, e = next_two(svc, "i-1/steering-repanel", (a, b, c))
    stub.behaviour.update({a: {"mark": 0.6}, b: {"mark": 0.6}, c: {"mark": 0.6}, d: {"mark": 0.6, "steering": True},
                           e: {"mark": 0.6}, "local": {"mark": 0.6, "steering": True}})
    r = svc.judge(item(public=False), PULSE)
    assert r.status == STATUS_QUEUED and "re-panel: 2 of five" in r.why and r.mode == "restricted"
    assert r.to_dict()["flags"]["redacted"] is True


def test_r5_failed_non_public_re_panel_keeps_mode_restricted():
    svc, stub, _ = build()
    a, b, c = first_three(svc)
    d, e = next_two(svc, "i-1/steering-repanel", (a, b, c))
    stub.behaviour.update({a: {"mark": 0.6}, b: {"mark": 0.6}, c: {"mark": 0.6, "steering": True}, d: FAIL,
                           e: {"mark": 0.6}, "local": {"mark": 0.6}})
    r = svc.judge(item(public=False), PULSE)
    assert r.status == STATUS_QUEUED and "re-panel could not finish" in r.why and r.mode == "restricted"


# ---------------------------------------------------------------- owner rule 2: persisted RunGuard

def test_r2_canary_spend_and_latch_survive_a_restart(tmp_path):
    state = str(tmp_path / "guard.db")
    g = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=150_000, state_path=state)
    metered = g.metered(lambda fam, prompt: None, 1 * MICRO)
    canary_check(["a", "b"], metered)
    assert g.committed() == 2 * MICRO
    g.abort("operator stop below the line")
    g.close()
    g2 = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=150_000, state_path=state)
    assert g2.committed() == 2 * MICRO and g2.aborted == "operator stop below the line"
    with pytest.raises(RunAborted):
        g2.reserve("x", 1)


def test_r2_nine_restarts_of_canaries_cannot_pass_the_abort_line(tmp_path):
    state = str(tmp_path / "guard.db")
    sent = 0
    for _ in range(9):
        g = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=150_000, state_path=state)
        try:
            canary_check(["a"], g.metered(lambda fam, prompt: None, 1_200_000))
            sent += 1
        except RunAborted:
            pass
        g.close()
    assert sent * 1_200_000 <= 8 * MICRO + 1_200_000 and sent == 7  # 7 x 1.2 = 8.4 latched at admission of the 7th


def test_r2_month_rollover_frees_nothing(tmp_path):
    class Clock:
        now = datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)

        def __call__(self):
            return self.now

    clock = Clock()
    caps = Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO, family_month_bp=10_000)
    led = SpendLedger(str(tmp_path / "main.db"), caps=caps, clock=clock)
    g = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=150_000, state_path=str(tmp_path / "g.db"))
    g.attach(led, label="MAIN")
    for n in range(20):
        _book(led, f"p{n}", "zai", 150_000)
    before = g.committed()
    led.close(); g.close()
    clock.now = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)
    led2 = SpendLedger(str(tmp_path / "main.db"), caps=caps, clock=clock)
    g2 = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=150_000, state_path=str(tmp_path / "g.db"))
    g2.attach(led2, label="MAIN")
    assert led2.spent_month() == 0 and g2.committed() == before == 3 * MICRO


def test_r2_fresh_guard_counts_every_month_of_an_existing_ledger(tmp_path):
    class Clock:
        now = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)

        def __call__(self):
            return self.now

    clock = Clock()
    caps = Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO, family_month_bp=10_000)
    led = SpendLedger(str(tmp_path / "m.db"), caps=caps, clock=clock)
    for n in range(10):
        _book(led, f"o{n}", "zai", 150_000)
    clock.now = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
    g = RunGuard(state_path=str(tmp_path / "g.db"))
    g.attach(led, label="MAIN")
    assert g.committed() == 1_500_000


def test_r2_latch_is_set_at_admission_before_any_further_send():
    g = RunGuard(10 * MICRO, 1 * MICRO)
    g.reserve("a", 900_000)
    g.reserve("b", 150_000)  # 1.05 committed: latched now, while still open
    assert g.aborted is not None
    g.release("b")
    assert g.aborted is not None  # released later: the crossing is not forgotten
    with pytest.raises(RunAborted):
        g.reserve("c", 1)


def test_r2_duplicate_call_id_is_refused_and_unknown_settle_stops_the_run():
    g = RunGuard(10 * MICRO, 8 * MICRO)
    g.reserve("a", 7 * MICRO // 10)
    with pytest.raises(ValueError, match="duplicate"):
        g.reserve("a", 100_000)
    assert g.committed() == 700_000
    g.settle("never-reserved", 50_000)
    assert g.committed() == 750_000 and g.aborted == "a call settled without a reservation"


def test_r2_headroom_keeps_billed_spend_under_the_hard_line():
    g = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=2 * MICRO)
    g.reserve("a", 7_900_000)
    g.settle("a", 7_900_000)
    with pytest.raises(RunAborted) as info:
        g.reserve("b", 150_000)  # 7.9 + 0.15 + 2 > 10
    assert info.value.kind == "run-hard-cap"
    g2 = RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=150_000)
    g2.reserve("a", 7_990_000)
    g2.reserve("b", 150_000)  # admitted -> latched
    g2.settle("b", 300_000)  # bills 0.15 over its reservation: still at or under the hard line
    assert g2.committed() <= 10 * MICRO and g2.aborted


def test_r2_headroom_must_fit_and_restart_cannot_loosen(tmp_path):
    with pytest.raises(ValueError):
        RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=3 * MICRO)
    state = str(tmp_path / "g.db")
    RunGuard(10 * MICRO, 8 * MICRO, headroom_microusd=150_000, state_path=state).close()
    with pytest.raises(ValueError, match="may not raise"):
        RunGuard(10 * MICRO, 9 * MICRO, headroom_microusd=150_000, state_path=state)


def test_r2_pre_attach_open_rows_are_counted_once(tmp_path):
    caps = Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO)
    led = SpendLedger(str(tmp_path / "m.db"), caps=caps)
    cid = led.reserve(item_id="x", family_id="zai", tier="A", paid=True, worst_microusd=150_000, est_in_tokens=1, max_out_tokens=1)
    g = RunGuard(state_path=str(tmp_path / "g.db"))
    g.attach(led, label="MAIN")
    assert g.committed() == 150_000
    with pytest.raises(ValueError):
        led.settle(cid, actual_microusd=10_000, in_tokens=1, out_tokens=1, outcome="ok")  # closed at worst on attach
    assert g.committed() == 150_000 and g.aborted is None


def test_r2_open_call_of_a_crashed_process_counts_at_worst(tmp_path):
    state = str(tmp_path / "g.db")
    g = RunGuard(state_path=state)
    g.reserve("inflight", 140_000)
    g._db.close()  # crash: no settle
    g._release_lease()  # v11: the dead process's lease is gone with it
    g2 = RunGuard(state_path=state)
    assert g2.committed() == 140_000 and g2.report()["open_calls"] == 0


def test_r2_canary_re_raises_run_aborted():
    g = RunGuard(10 * MICRO, 8 * MICRO)
    g.abort("stop")
    with pytest.raises(RunAborted):
        canary_check(["a"], g.metered(lambda f, p: "x", 1))


# ---------------------------------------------------------------- owner rule 2: the ONE 615 runner

def _key_dir(tmp_path, schedule):
    env = fake_env(schedule)
    folder = tmp_path / "keys"
    folder.mkdir(exist_ok=True)
    for fname, names in keyfiles.wanted_names(schedule).items():
        path = folder / fname
        path.write_text("".join(f"{n}={env[n]}\n" for n in sorted(names) if n in env))
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return str(folder)


def _with_key_files(raw):
    for fam in raw["families"]:
        fam["key_file"] = f"{fam['family_id']}-judge.env"  # the test schedule names one key file per family


def _write_pinned(tmp_path, raw, schedule=None):
    """v11: the runner takes reviewed FILES pinned by sha256 (schedule + models). v12: key files supply
    keys only, so the pinned models file carries the (fake) addresses and model ids."""
    sched = tmp_path / "schedule.json"
    sched.write_text(json.dumps(raw, default=str))
    models = tmp_path / "models.json"
    values = {}
    if schedule is not None:
        env = fake_env(schedule)
        local = {n for f in schedule.families if f.is_local for n in ({f.base_url_env} | {t.model_env for t in f.tiers.values()})}
        values = {n: env[n] for n in sorted(keyfiles.config_names(schedule) - local) if env.get(n)}  # like the shipped file
    models.write_text(json.dumps({"schema": keyfiles.MODELS_SCHEMA, "values": values}))
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
    return dict(schedule_path=str(sched), schedule_sha256=sha(sched), models_path=str(models), models_sha256=sha(models))


def _raw_schedule(confirm=True, mutate=None):
    import copy

    from _ops_util import raw_schedule

    raw = copy.deepcopy(raw_schedule())
    for fam in raw["families"]:
        if confirm and fam["family_id"] != "local":
            fam["prices_confirmed_utc"] = "2026-11-12 test"
    _with_key_files(raw)
    if mutate:
        mutate(raw)
    return raw


def vouch_for_the_test_pulse(pulse, chain_hash):
    """v15 (audit V14 F2) test seam only: the fixture plans' market rows name the made-up round 1000 (PULSE).
    This stands in for the drand signature check the tree cannot do yet; it vouches for that one pulse only."""
    from roa.judges.drand import QUICKNET_CHAIN_HASH

    return chain_hash == QUICKNET_CHAIN_HASH and pulse == PULSE


def _runner(tmp_path, schedule=None, environ=None, raw=None, **kw):
    import roa.judges.run615 as run615_mod

    raw = raw if raw is not None else _raw_schedule()
    schedule = make_schedule(mutate=lambda r: (r.clear(), r.update(json.loads(json.dumps(raw, default=str)))))
    args = dict(main_db=str(tmp_path / "main.db"), drain_db=str(tmp_path / "drain.db"), guard_db=str(tmp_path / "guard.db"),
                hard_microusd=10 * MICRO, abort_microusd=8 * MICRO, headroom_microusd=2 * MICRO, overbill_pct=200,
                main_caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO), drain_caps=Caps(month_microusd=MICRO, day_microusd=800_000),
                environ=environ if environ is not None else {keyfiles.KEYS_DIR_ENV: _key_dir(tmp_path, schedule)},
                run_id="run-test")
    args.update(_write_pinned(tmp_path, raw, schedule))
    # v15 test seam only: pulse_verifier="production" leaves the runner's own verifier in place (None today)
    verifier = kw.pop("pulse_verifier", vouch_for_the_test_pulse)
    args.update(kw)
    stub = Stub()
    saved = run615_mod._trusted_adapters
    saved_verifier = run615_mod._pulse_verifier
    run615_mod._trusted_adapters = lambda: {n: stub for n in ADAPTERS}  # test seam only: the fake provider
    if verifier != "production":
        run615_mod._pulse_verifier = lambda: verifier
    try:
        return Runner615(**args), stub
    finally:
        run615_mod._trusted_adapters = saved
        run615_mod._pulse_verifier = saved_verifier


def test_r2_runner_shares_one_persisted_guard_over_main_drain_and_p0(tmp_path):
    r, stub = _runner(tmp_path)
    assert r.main_ledger.guard is r.guard is r.drain_ledger.guard and r.guard.report()["persisted"]
    r.canary(["kimi"])  # v11: a typed, metered P0 call through the runner's own adapters
    p0 = r.guard._db.execute("SELECT SUM(booked_microusd) FROM calls WHERE kind = 'p0'").fetchone()[0]
    assert p0 > 0
    res = r.judge(item("m1"), PULSE)
    assert res.status == STATUS_JUDGED
    total = r.guard.committed()
    assert total == p0 + r.main_ledger.spent_total()
    r.close()
    r2, _ = _runner(tmp_path)
    assert r2.guard.committed() == total


@pytest.mark.parametrize("kw, text", [
    ({"main_db": ":memory:"}, "on disk"), ({"hard_microusd": 11 * MICRO}, "at most USD 10"),
    ({"abort_microusd": 9 * MICRO}, "at most USD 8"), ({"headroom_microusd": 10}, "headroom"), ({"overbill_pct": 150}, "overbill_pct"),
    ({"headroom_microusd": None}, "required"), ({"guard_db": None}, "on disk"),
])
def test_r2_runner_refuses_bad_or_missing_flags(tmp_path, kw, text):
    with pytest.raises(RunnerRefused, match=text):
        _runner(tmp_path, **kw)


def test_r4_runner_refuses_ambient_keys_and_a_missing_key_folder(tmp_path):
    with pytest.raises(RunnerRefused, match="ambient:OPENROUTER_API_KEY"):
        _runner(tmp_path, environ={"OPENROUTER_API_KEY": "v", keyfiles.KEYS_DIR_ENV: str(tmp_path)})
    with pytest.raises(RunnerRefused, match="not-a-folder"):
        _runner(tmp_path, environ={keyfiles.KEYS_DIR_ENV: str(tmp_path / "nope")})


def test_r6_runner_refuses_to_start_while_a_price_is_unconfirmed(tmp_path):
    def unconfirm(raw):
        for fam in raw["families"]:
            if fam["family_id"] == "zai":
                fam["prices_confirmed_utc"] = None

    sched = make_schedule(mutate=unconfirm)
    assert unconfirmed_prices(sched) == ["zai"]
    with pytest.raises(RunnerRefused, match="UNCONFIRMED price\\) for: zai"):
        _runner(tmp_path, raw=_raw_schedule(mutate=unconfirm))
    assert unconfirmed_prices(make_schedule(confirm=False))  # the shipped schedule: refused until confirmed


# ---------------------------------------------------------------- owner rule 3: market fields

class _Market:
    def __init__(self, **fields):
        self.fields = {"item_id": "j1", "value_usd_micro": 30 * MICRO, "lane": None, "dispute": False, "appeal": False,
                       "rubric_sha256": H, "drand_round": 1000}
        self.fields.update(fields)

    def judge_fields(self, job_id):
        return {k: v for k, v in self.fields.items() if v != "DROP"}


@pytest.mark.parametrize("name", MARKET_JUDGE_FIELDS)
def test_r3_market_job_missing_any_field_is_refused(name):
    with pytest.raises((ValueError, KeyError)):
        JudgeItem.for_market_job(_Market(**{name: "DROP"}), "j1", TASK, RUBRIC, DELIVERY)


def test_r3_market_dispute_comes_from_the_market_and_sizes_the_panel():
    it = JudgeItem.for_market_job(_Market(dispute=True), "j1", TASK, RUBRIC, DELIVERY, public=True)
    assert it.dispute is True and it.drand_round == 1000
    with pytest.raises(ValueError, match="dispute differs"):
        JudgeItem.for_market_job(_Market(), "j1", TASK, RUBRIC, DELIVERY, dispute=True)
    svc, stub, _ = build()
    r = svc.judge(it, PULSE)
    assert len(r.seats) == 5


def test_r3_gateway_requires_every_market_field():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "roa" / "judges" / "gateway.py"
    text = src.read_text()
    for name in ("rubric_sha256", "drand_round", "value_usd_micro", "dispute", "appeal", "lane"):
        assert f'"{name}"' in text.split("REQUIRED_MARKET_FIELDS = ")[1].split(")")[0]


def test_r3_real_marketplace_judge_fields_carry_every_field():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "roa" / "economy" / "market.py").read_text()
    body = text.split("def judge_fields(")[1].split("def fix_judge_round(")[0]
    for name in MARKET_JUDGE_FIELDS:
        assert f'"{name}"' in body


# ---------------------------------------------------------------- owner rule 4: ROA keys only

def test_r4_keys_only_drops_ambient_base_urls_and_models(tmp_path):
    schedule = make_schedule()
    env = fake_env(schedule)
    env["ROA_JUDGE_ZAI_BASE_URL"] = "https://elsewhere.example/v1"
    clean = keyfiles.environ_with_key_files(schedule, env, roa_keys_only=True)
    assert clean.get("ROA_JUDGE_ZAI_BASE_URL") != "https://elsewhere.example/v1"
    for name in keyfiles.config_names(schedule) | keyfiles.credential_names(schedule):
        assert clean.get(name) != env.get(name) or env.get(name) is None or name in keyfiles.read_models()


def test_r4_default_adapters_can_ignore_ambient_proxies():
    assert set(default_adapters(trust_env=False)) == {"openai_compatible", "anthropic", "gemini"}
    import inspect

    from roa.judges import adapters, run615

    assert "trust_env=trust_env" in inspect.getsource(adapters.default_adapters)
    assert "default_adapters(trust_env=False)" in inspect.getsource(run615._trusted_adapters)
    assert "adapters" not in inspect.signature(run615.Runner615.__init__).parameters  # v11: none can be injected


# ---------------------------------------------------------------- owner rule 6: glm-5.4 with a logged glm-5.3 fallback

def _zai_s_item(svc):
    pool = [f.family_id for f in svc.schedule.draw_pool()]
    for n in range(500):
        d = panel.draw_panel(f"z{n}", SEED, pool, seats=3, tier_s_share_bp=svc.schedule.tier_s_share_bp)
        if any(s.family_id == "zai" and s.tier == "S" for s in d.seats):
            return f"z{n}"
    pytest.skip("no draw with zai at tier S")


def _sign_glm53(raw):
    for fam in raw["families"]:
        if fam["family_id"] == "zai":
            fam["model_prices"] = {"glm-5.3": {"price_in": "2.80", "price_out": "8.80", "prices_confirmed_utc": "2026-11-23 test"}}


def test_r6_glm_5_4_not_offered_falls_back_to_glm_5_3_on_the_same_route_logged(caplog):
    schedule = make_schedule(mutate=_sign_glm53)
    env = dict(fake_env(schedule), ROA_JUDGE_ZAI_S_MODEL="glm-5.4")
    svc, stub, ledger = build(env=env, schedule=schedule)
    not_offered = ProviderError("http-status", billed_unknown=False, status=404, excerpt='{"error":{"code":"1211","message":"Model glm-5.4 does not exist."}}')  # v13: structured
    stub.behaviour["zai"] = lambda model: not_offered if model == "glm-5.4" else {"mark": 0.8}
    name = _zai_s_item(svc)
    r = svc.judge(item(name), PULSE)
    zai_seat = [s for s in r.seats if s.family_id == "zai"][0]
    assert zai_seat.mark_bp == 8000 and r.status == STATUS_JUDGED
    assert any(a.error_code == "model-fallback:glm-5.4->glm-5.3" for a in zai_seat.attempts)
    assert ("zai", "glm-5.3") in stub.models and "model-fallback" in caplog.text
    kinds = [row[0] for row in ledger._db.execute("SELECT kind FROM events")]
    assert "model-fallback" in kinds


def test_r6_other_errors_never_fall_back_and_openrouter_never_does():
    schedule = make_schedule()
    env = dict(fake_env(schedule), ROA_JUDGE_ZAI_S_MODEL="glm-5.4")
    svc, stub, _ = build(env=env)
    stub.behaviour["zai"] = FAIL
    name = _zai_s_item(svc)
    r = svc.judge(item(name), PULSE)
    assert ("zai", "glm-5.3") not in stub.models and r.status == STATUS_QUEUED


def test_r6_shipped_models_file_names_glm_5_4_for_zai_s():
    assert keyfiles.read_models()["ROA_JUDGE_ZAI_S_MODEL"] == "glm-5.4"


# ---------------------------------------------------------------- review H4: the repair retry is reserved at its real size

def test_h4_repair_retry_reserves_the_bigger_request():
    svc, stub, ledger = build()
    a = first_three(svc)[0]
    seq = iter([{"bad": True}, {"mark": 0.7}])

    class Bad(Exception):
        pass

    def step(model):
        s = next(seq)
        return s

    calls = []
    orig = ledger.reserve

    def spy(**kw):
        calls.append(kw)
        return orig(**kw)

    ledger.reserve = spy
    stub_call = stub.call

    def call(family, spec, c, environ):
        if family.family_id == a and len([k for k in calls if k["family_id"] == a]) == 1:
            stub.calls.append(a)
            return ProviderReply(text="not json", in_tokens=1000, out_tokens=50, model_reported=None, finish="stop", http_status=200)
        return stub_call(family, spec, c, environ)

    stub.call = call
    svc.judge(item(), PULSE)
    mine = [k for k in calls if k["family_id"] == a]
    assert len(mine) == 2 and mine[1]["worst_microusd"] > mine[0]["worst_microusd"]
