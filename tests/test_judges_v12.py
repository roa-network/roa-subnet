"""judges v12 (audit V11, six seats + an owner ruling): billed hard stop without an over-bill assumption,
market identity by lookup, run identity / ledger lease, dispute+appeal for all jobs, keys only, pinned
phases with P9 gold + P12 router, P0 fallback + 2x unknown, gateway verification, spec 09 S4."""

from __future__ import annotations

import hashlib
import json
import os
import random
from pathlib import Path

import pytest

from _ops_util import fake_env, make_schedule
from roa.judges import keyfiles
from roa.judges.adapters import ProviderError
from roa.judges.budget import MICRO, Caps, SpendLedger, validate_against_caps
from roa.judges.families import ADAPTERS, ScheduleError
from roa.judges.run615 import Runner615, RunnerRefused
from roa.judges.runguard import RunAborted, RunGuard, RunStateInUse
from roa.judges.service import JudgeItem, model_fallback

import test_judges_v10 as v10
import test_judges_v11 as v11

HARD, ABORT = 10 * MICRO, 8 * MICRO


def g12(path=None, run_id=None):
    return RunGuard(HARD, ABORT, headroom_microusd=HARD - ABORT, overbill_pct=200, state_path=path, run_id=run_id)


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---------------------------------------------------------------- (1) USD 10 hard on BILLED spend

def test_v12_gpt_case_7_00_plus_0_15_billed_3_10_latches_before_any_further_send():
    g = g12()
    v11._fill_settled(g, 7_000_000)
    g.reserve("big", 150_000)  # admitted: 7.00 + 2 x 0.15 + 2.00 = 9.30 <= 10
    g.reserve("inflight", 100_000)  # another call already in flight
    g.settle("big", 3_100_000)  # a provider bills 3.10 for a 0.15 reservation (20x)
    assert g.billed() == 10_100_000  # recorded honestly (never clipped) ...
    assert g.aborted and any(k == "billed-over-hard" for k, _ in g.events())  # ... and latched in the same step
    with pytest.raises(RunAborted):
        g.reserve("next", 1)  # no further send is admitted
    g.settle("inflight", 50_000)  # the only spend that can still arrive: calls already in flight
    with pytest.raises(RunAborted):
        g.reserve("next2", 1)


@pytest.mark.parametrize("settled, worst, billed, admitted", [
    (7_990_000, 150_000, 2_100_000, False),  # the v10 USD 10.09 case: never admitted in v12
    (7_700_000, 150_000, 2_400_000, True),   # USD 10.10 case: admitted at exactly 10.00; 10.10 recorded + latched
    (7_000_000, 150_000, 2_100_000, True),   # inside the band: 9.10 + abort
])
def test_v12_the_10_09_and_10_10_cases(settled, worst, billed, admitted):
    g = g12()
    v11._fill_settled(g, settled)
    try:
        g.reserve("big", worst)
    except RunAborted:
        assert not admitted and g.billed() == settled <= HARD
        return
    g.settle("big", billed)
    assert g.aborted
    assert g.billed() == settled + billed
    with pytest.raises(RunAborted):
        g.reserve("after", 1)


def test_v12_the_16_20_aggregate_case_stays_at_or_below_10():
    g = g12()
    admitted = []
    for n in range(200):
        try:
            g.reserve(f"c{n}", 150_000)
            admitted.append(f"c{n}")
        except RunAborted:
            break
    for cid in admitted:
        g.settle(cid, 300_000)
    assert len(admitted) <= 27 and g.billed() <= HARD and g.aborted


@pytest.mark.parametrize("seed", range(60))
def test_v12_random_unbounded_overbills_never_admit_a_send_after_the_latch(seed):
    """No cap on the over-bill (up to 60x): the guard never admits a send once any settle went above its
    reservation or above the hard line; and while the in-flight excess stays <= headroom, billed <= hard."""
    rnd = random.Random(seed)
    g = g12()
    open_ids, n, excess, latched_at = [], 0, 0, None
    for step in range(500):
        if open_ids and rnd.random() < 0.45:
            cid, worst = open_ids.pop(rnd.randrange(len(open_ids)))
            billed = rnd.randint(0, 2 * worst)
            if rnd.random() < 0.03:
                billed = rnd.randint(worst, 60 * worst + 3 * MICRO)  # wild over-bill, no assumption
            excess += max(0, billed - 2 * worst)
            g.settle(cid, billed)
            if billed > worst and latched_at is None:
                latched_at = step
                assert g.aborted
        else:
            worst = rnd.randint(1, 150_000)
            try:
                g.reserve(f"r{n}", worst)
                assert latched_at is None, "a send was admitted after the latch"
                open_ids.append((f"r{n}", worst))
                n += 1
            except RunAborted:
                pass
    for cid, worst in open_ids:
        g.settle(cid, worst)
    if excess <= HARD - ABORT:
        assert g.billed() <= HARD
    if g.billed() > HARD:
        assert g.aborted and any(k == "billed-over-hard" for k, _ in g.events())


def test_v12_assumed_settle_books_the_counted_share_without_an_overbill_abort():
    g = g12()
    g.reserve("u", 100_000)
    g.settle("u", 100_000, assumed=True)
    assert g.billed() == 200_000 and g.aborted is None


# ---------------------------------------------------------------- runner helper (pinned models override)

def _runner12(tmp_path, raw=None, models_extra=None, environ=None, behaviour=None, **kw):
    import roa.judges.run615 as run615_mod

    raw = raw if raw is not None else v10._raw_schedule()
    schedule = make_schedule(mutate=lambda r: (r.clear(), r.update(json.loads(json.dumps(raw, default=str)))))
    pins = v10._write_pinned(tmp_path, raw, schedule)
    if models_extra:
        m = json.loads(Path(pins["models_path"]).read_text())
        m["values"].update(models_extra)
        Path(pins["models_path"]).write_text(json.dumps(m))
        pins["models_sha256"] = _sha(pins["models_path"])
    args = dict(main_db=str(tmp_path / "main.db"), drain_db=str(tmp_path / "drain.db"), guard_db=str(tmp_path / "guard.db"),
                hard_microusd=HARD, abort_microusd=ABORT, headroom_microusd=2 * MICRO, overbill_pct=200,
                main_caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO), drain_caps=Caps(month_microusd=MICRO, day_microusd=800_000),
                environ=environ if environ is not None else {keyfiles.KEYS_DIR_ENV: v10._key_dir(tmp_path, schedule)}, run_id="run-12")
    args.update(pins)
    # v15 test seam only (audit V14 F2): pulse_verifier="production" leaves the runner's own verifier in place
    verifier = kw.pop("pulse_verifier", v10.vouch_for_the_test_pulse)
    args.update(kw)
    stub = v10.Stub()
    stub.behaviour.update(behaviour or {})
    saved = run615_mod._trusted_adapters
    saved_verifier = run615_mod._pulse_verifier
    run615_mod._trusted_adapters = lambda: {n: stub for n in ADAPTERS}
    if verifier != "production":
        run615_mod._pulse_verifier = lambda: verifier
    try:
        return Runner615(**args), stub
    finally:
        run615_mod._trusted_adapters = saved
        run615_mod._pulse_verifier = saved_verifier


# ---------------------------------------------------------------- (9) P0 unknown outcome at 2x

def test_v12_p0_unknown_outcome_is_booked_at_the_counted_share(tmp_path):
    r, stub = _runner12(tmp_path, behaviour={"kimi": ProviderError("timeout", billed_unknown=True)})
    bad = r.canary(["kimi"])
    assert bad == {"kimi": "no-reply"}
    w, b = r.guard._db.execute("SELECT worst_microusd, booked_microusd FROM calls WHERE kind = 'p0'").fetchone()
    assert b == 2 * w and r.guard.aborted is None
    r.close()


# ---------------------------------------------------------------- (7) P0 fallback rule + classifier

def test_v12_p0_uses_the_glm_5_4_to_glm_5_3_fallback_with_its_own_reservation(tmp_path):
    not_offered = ProviderError("http-status", billed_unknown=False, status=400, excerpt=v11.ZAI_1211)
    r, stub = _runner12(tmp_path, raw=v10._raw_schedule(mutate=v10._sign_glm53), models_extra={"ROA_JUDGE_ZAI_S_MODEL": "glm-5.4"},
                        behaviour={"zai": lambda m: not_offered if m == "glm-5.4" else {"mark": 0.8}})
    r.canary(["zai"])
    assert stub.models == [("zai", "glm-5.4"), ("zai", "glm-5.3")]
    rows = r.guard._db.execute("SELECT state FROM calls WHERE kind = 'p0' ORDER BY rowid").fetchall()
    assert [x[0] for x in rows] == ["released", "settled"]  # each model its own reservation
    assert any(k == "p0-model-fallback" for k, _ in r.guard.events())
    r.close()


def test_v12_p0_without_a_signed_glm_5_3_row_or_on_other_errors_does_not_fall_back(tmp_path):
    not_offered = ProviderError("http-status", billed_unknown=False, status=400, excerpt=v11.ZAI_1211)
    with pytest.raises(RunnerRefused, match="no signed price row"):  # unsigned glm-5.3 row: the run never starts
        _runner12(tmp_path, models_extra={"ROA_JUDGE_ZAI_S_MODEL": "glm-5.4"}, behaviour={"zai": not_offered})
    other = ProviderError("http-status", billed_unknown=False, status=500, excerpt=v11.ZAI_1211)
    (tmp_path / "b").mkdir()
    r2, stub2 = _runner12(tmp_path / "b", raw=v10._raw_schedule(mutate=v10._sign_glm53),
                          models_extra={"ROA_JUDGE_ZAI_S_MODEL": "glm-5.4"}, behaviour={"zai": other})
    assert r2.canary(["zai"]) == {"zai": "no-reply"} and stub2.models == [("zai", "glm-5.4")]
    r2.close()


@pytest.mark.parametrize("text, falls", [
    # v13 (audit V12 review M7 / review M7): only the STRUCTURED body counts; free text never does
    ("Model does not exist.", False), ('{"error":{"code":"1211","message":"..."}}', True), ('{"code": 1211}', True),
    ("error code: 1211", False), ("model 'glm-5.4' does not exist", False),
    ('{"error":{"message":"Model does not exist."}}', True), ('{"error":{"code":"1211","message":"Model glm-5.3 does not exist."}}', False),
    ('{"error":{"code":"1210","message":"Model does not exist."}}', False), ('{"error":{"message":"Model glm-5.4 does not exist."}}', True),
    ("Unknown Model, please check the model code.", False), ("invalid model", False), ("model not found", False),
    ("model_not_available", False), ("no such model", False), ("the model parameter does not exist here", False),
    ("code 12110", False),
])
def test_v12_not_offered_is_only_zai_code_1211_or_model_does_not_exist(text, falls):
    fam = make_schedule().get("zai")
    exc = ProviderError("http-status", billed_unknown=False, status=400, excerpt=text)
    assert (model_fallback(fam, "glm-5.4", exc) == "glm-5.3") is falls


# ---------------------------------------------------------------- (2) market identity, public required

def _plan(tmp_path, mutate=None):
    p = json.loads(Path(v11._phases(tmp_path)).read_text())
    if mutate:
        mutate(p)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(p))
    return str(path)


@pytest.mark.parametrize("mutate, text", [
    (lambda p: p["phases"][4]["items"][-1].update(market_job=True), "may not carry"),  # no caller flag
    (lambda p: p["phases"][0]["items"][0].update(item_id="P1-0"), "unknown id refused"),
    (lambda p: p["phases"][4]["items"][-1].update(value_usd_micro=1), "may not carry"),  # market value from the record only
    (lambda p: p["phases"][4]["items"][-1].update(dispute=True), "may not carry"),
    (lambda p: p["market_jobs"].update({"syn:x": {}}), "synthetic namespace"),
    (lambda p: p["phases"][0]["items"][0].pop("value_usd_micro"), "needs value_usd_micro"),
    (lambda p: p["phases"][8]["items"][0].pop("gold_mark_bp"), "gold_mark_bp"),
    (lambda p: p["phases"][0]["items"][0].update(gold_mark_bp=1), "only in P9"),
    (lambda p: p["phases"][0].update(items=[]), "non-empty"),
    (lambda p: p.update(extra=1), "unknown top-level"),
])
def test_v12_phases_file_market_identity_and_full_validation(tmp_path, mutate, text):
    path = _plan(tmp_path, mutate)
    with pytest.raises(RunnerRefused, match=text):
        Runner615.load_phases(path, _sha(path))


def test_v12_phases_file_is_pinned(tmp_path):
    path = _plan(tmp_path)
    with pytest.raises(RunnerRefused, match="pin"):
        Runner615.load_phases(path, "0" * 64)
    with pytest.raises(RunnerRefused, match="pin is required"):
        Runner615.load_phases(path, None)


def test_v12_a_market_job_is_bound_by_lookup_of_its_id(tmp_path):
    def fix_rubric(p):
        p["phases"][4]["items"][-1]["rubric_text"] = v10.RUBRIC

    r, _ = _runner12(tmp_path)
    seen = []
    real = r.judge

    def spy(item, pulse, **kw):
        seen.append(item)
        return real(item, pulse, **kw)

    r.judge = spy
    path = _plan(tmp_path, fix_rubric)
    r.run(path, str(tmp_path / "o.jsonl"), _sha(path))
    job = [i for i in seen if i.item_id == "job-x"][0]
    assert job.market_bound and job.value_usd_micro == 30 * MICRO and job.drand_round == 1000 and job.dispute is False
    assert all(i.item_id.startswith("syn:") or i.market_bound for i in seen)
    r.close()


def test_v12_public_is_required_everywhere():
    with pytest.raises(TypeError):
        JudgeItem(item_id="i", task_text="t", rubric_text="r", delivery_text="d")  # no default
    with pytest.raises(ValueError, match="public is required"):
        JudgeItem.for_market_job(v10._Market(), "j1", v10.TASK, v10.RUBRIC, v10.DELIVERY)
    with pytest.raises(ValueError, match="market path only"):
        JudgeItem.for_market_job(v10._Market(), "j1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True, market_bound=True)


def test_v12_router_never_rewrites_a_market_bound_dispute_flag():
    from roa.judges.router import PURPOSE_DISPUTE, FamilyCaps, JudgeRouter

    svc, stub, _ = v10.build()
    router = JudgeRouter(svc, FamilyCaps(month_microusd={f.family_id: 9 * MICRO for f in svc.schedule.draw_pool()}), 5 * MICRO)
    item = JudgeItem.for_market_job(v10._Market(), "j1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
    with pytest.raises(ValueError, match="market record"):
        router.judge(item, v10.PULSE, value_usd_micro=30 * MICRO, purpose=PURPOSE_DISPUTE)
    assert stub.calls == []


# ---------------------------------------------------------------- (3) run lease, ledger binding, resume

def test_v12_a_second_guard_cannot_take_the_same_ledgers_live_or_later(tmp_path):
    lp = str(tmp_path / "main.db")
    caps = Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO)
    g1 = g12(str(tmp_path / "g1.db"), run_id="run-a")
    led = SpendLedger(lp, caps=caps)
    g1.attach(led, "MAIN")
    g2 = g12(str(tmp_path / "g2.db"), run_id="run-b")  # another guard file
    with pytest.raises(RunStateInUse):
        g2.attach(SpendLedger(lp, caps=caps), "MAIN")  # live: the ledger lease is held
    led.close()
    g1.close()
    with pytest.raises(RunStateInUse, match="another run guard"):
        g2.attach(SpendLedger(lp, caps=caps), "MAIN")  # later: the ledger is bound to run-a
    g2.close()


def test_v12_resume_is_bound_to_the_same_run_id(tmp_path):
    gp = str(tmp_path / "g.db")
    g12(gp, run_id="run-a").close()
    with pytest.raises(RunStateInUse, match="another run id"):
        g12(gp, run_id="run-b")
    g12(gp, run_id="run-a").close()


def test_v12_memory_guard_state_is_refused_for_paid_runs(tmp_path):
    from roa.judges.__main__ import main

    with pytest.raises(ValueError, match="memory"):
        g12(":memory:")
    rc = main(["serve", "--db", str(tmp_path / "l.db"), "--gateway-hotkey", "x", "--trusted-caller", "y", "--run-hard-usd", "10",
               "--run-abort-usd", "8", "--run-headroom-usd", "2", "--run-state", ":memory:"])
    assert rc == 1
    with pytest.raises(RunnerRefused, match="run_id"):
        _runner12(tmp_path, run_id="")


def test_v12_results_file_of_another_run_or_a_torn_line_refuses_the_restart(tmp_path):
    r, _ = _runner12(tmp_path)
    path = _plan(tmp_path)
    out = tmp_path / "o.jsonl"
    out.write_text(json.dumps({"phase": "P0", "item_id": "canary", "run_id": "other", "phases_sha256": _sha(path)}) + "\n")
    with pytest.raises(RunnerRefused, match="another run"):
        r.run(path, str(out), _sha(path))
    out.write_text('{"phase": "P0", "item_id": "can')
    with pytest.raises(RunnerRefused, match="torn"):
        r.run(path, str(out), _sha(path))
    r.close()


def test_v12_crash_recovered_inflight_row_does_not_pause_the_family(tmp_path):
    gp, lp = str(tmp_path / "g.db"), str(tmp_path / "l.db")
    caps = Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO)
    g = g12(gp, run_id="r")
    led = SpendLedger(lp, caps=caps)
    g.attach(led, "MAIN")
    v11._ledger_call(led, 10_000)  # open in the guard and the ledger; then the process dies
    led.close()
    g._db.close()
    g._release_lease()
    g2 = g12(gp, run_id="r")
    led2 = SpendLedger(lp, caps=caps)
    g2.attach(led2, "MAIN")
    assert "kimi" not in led2.paused() and led2.spent_total() == 10_000 and g2.billed() == 20_000
    g2.close()


# ---------------------------------------------------------------- (6) run: P9 gold, P12 router, last-step abort

def test_v12_run_records_p9_gold_and_sends_p12_through_the_router(tmp_path):
    r, _ = _runner12(tmp_path)
    path = _plan(tmp_path)
    out = tmp_path / "o.jsonl"
    summary = r.run(path, str(out), _sha(path))
    assert summary["stopped"] is None and summary["gold_agreement_bp"]
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert all(x["run_id"] == "run-12" and x["phases_sha256"] == _sha(path) for x in rows)
    p9 = [x for x in rows if x["phase"] == "P9"][0]
    p12 = [x for x in rows if x["phase"] == "P12"][0]
    assert p9["gold"] and "route" in p12
    assert r.main.gold.agreement_bp(sorted(p9["gold"])[0]) is not None
    r.close()


def test_v12_an_abort_in_the_last_paid_step_is_a_stop_not_end(tmp_path):
    r, _ = _runner12(tmp_path)
    real = r._run_item

    def last(raw, phase_id, *a):
        out = real(raw, phase_id, *a)
        if phase_id == "P12":
            r.guard.abort("billed above the line in the last step")
        return out

    r._run_item = last
    path = _plan(tmp_path)
    out = tmp_path / "o.jsonl"
    summary = r.run(path, str(out), _sha(path))
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert summary["stopped"].startswith("run-aborted") and rows[-1]["phase"] == "STOP"
    assert not any(x["phase"] == "END" for x in rows)
    r.close()


def test_v12_cli_needs_the_phases_pin_and_the_run_id():
    from roa.judges.__main__ import build_parser

    base = ["run615", "--main-db", "a", "--drain-db", "b", "--guard-db", "c", "--schedule", "s", "--schedule-sha256", "0" * 64,
            "--models", "m", "--models-sha256", "0" * 64, "--hard-usd", "10", "--abort-usd", "8", "--headroom-usd", "2",
            "--main-month-usd", "9", "--main-day-usd", "9", "--drain-month-usd", "1", "--drain-day-usd", "0.8", "--overbill-pct", "200"]
    with pytest.raises(SystemExit):
        build_parser().parse_args(base)  # --run-id missing
    args = build_parser().parse_args(base + ["--run-id", "r1", "--phases", "p.json"])
    with pytest.raises(ValueError, match="phases-sha256"):
        args.func(args)


# ---------------------------------------------------------------- (5) keys only

def test_v12_key_files_supply_only_keys_and_models_bytes_are_not_reread(tmp_path, monkeypatch):
    schedule = make_schedule(mutate=v10._with_key_files)
    folder = v10._key_dir(tmp_path, schedule)
    zai = Path(folder) / "zai-judge.env"
    zai.write_text(zai.read_text() + "ROA_JUDGE_ZAI_BASE_URL=https://elsewhere.example/v1\nROA_JUDGE_ZAI_S_MODEL=other\n")
    os.chmod(zai, 0o600)
    env = keyfiles.environ_with_key_files(schedule, {keyfiles.KEYS_DIR_ENV: folder}, roa_keys_only=True,
                                          models_values={"ROA_JUDGE_ZAI_BASE_URL": "https://pinned.example/v1"})
    assert env["ROA_JUDGE_ZAI_BASE_URL"] == "https://pinned.example/v1" and env.get("ROA_JUDGE_ZAI_S_MODEL") != "other"
    assert env.get("ROA_JUDGE_ZAI_API_KEY")  # the key still comes from its file

    def no_reread(*a, **k):
        raise AssertionError("the models file was read again by path")

    monkeypatch.setattr(keyfiles, "read_models", no_reread)
    r, _ = _runner12(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path)
    r.close()


def test_v12_shipped_models_file_pins_the_direct_addresses():
    raw = json.loads((Path(keyfiles.__file__).parent / "config" / "models.json").read_text())
    assert raw["values"]["ROA_JUDGE_ZAI_BASE_URL"].startswith("https://") and raw["values"]["ROA_JUDGE_ZAI_S_MODEL"] == "glm-5.4"


def test_v12_a_fallback_price_row_must_fit_the_call_cap():
    def huge(raw):
        v10._sign_glm53(raw)
        for fam in raw["families"]:
            if fam["family_id"] == "zai":
                fam["model_prices"]["glm-5.3"].update(price_in="90000.00", price_out="90000.00")

    with pytest.raises(ScheduleError, match="glm-5.3"):
        validate_against_caps(make_schedule(mutate=huge), Caps())


# ---------------------------------------------------------------- (8) gateway refuses unverified services

def test_v12_gateway_refuses_an_unverified_service():
    gw = pytest.importorskip("roa.judges.gateway", exc_type=ImportError)
    svc, _, _ = v10.build()
    with pytest.raises(ValueError, match="unverified"):
        gw.verify_service(svc)
    with pytest.raises(ValueError, match="JudgeService"):
        gw.verify_service(object())


# ---------------------------------------------------------------- (4) dispute/appeal for ALL jobs (real Marketplace)

def _market(tmp_path, check_name):
    try:
        from _eco_util import make_world
    except ImportError:
        pytest.skip("market world needs the real bittensor package")
    from roa.economy import market as M

    w = make_world()
    w.market._desk_counter_path = str(tmp_path / "desk.json")
    w.fund("ann", 10)
    w.market.post_job(w.job("ann", "job-1", 2, check=getattr(M, check_name)))
    w.market.bid(w.bid("bob", "job-1"))
    w.award_to("ann", "job-1", "bob")
    w.market.deliver(w.delivery("bob", "job-1"))
    return w, M


def test_v12_a_buyer_job_dispute_is_persisted_on_disk_and_survives_a_restart(tmp_path):
    w, M = _market(tmp_path, "CHECK_BUYER")
    m = w.market
    assert "job-1" not in m._job_lanes  # a non-seeded job: no lane record at posting
    m.dispute(w.dispute_record("bob", "job-1"))
    raw = json.loads((tmp_path / "desk.json").read_text())
    assert raw[M.JOB_LANES_KEY]["job-1"]["dispute"] is True  # written to disk, not only the journal
    m._desk_posts = m._load_desk_counts()  # reload from the file
    job = m._jobs.pop("job-1")  # restart without journal replay
    assert m.judge_fields("job-1")["dispute"] is True
    m._jobs["job-1"] = job


def test_v12_appeal_reopens_a_judges_verdict_once_and_unknown_jobs_are_refused(tmp_path):
    w, M = _market(tmp_path, "CHECK_JUDGES")
    m = w.market
    from conftest import payer_accepts
    payer_accepts(w, "job-1")  # FIX-B2 Q1 (an owner ruling): the payer's key first; the verdict is the mark
    m.fix_judge_round("job-1", 1000)
    m.verdict("job-1", 3000, M.METHOD_JUDGES, "ab" * 32)
    fields = m.mark_appeal("job-1")  # the appeal reopens the decided job
    assert fields["appeal"] is True and m.status("job-1") == M.STATUS_REVIEW
    m.verdict("job-1", 9000, M.METHOD_JUDGES, "cd" * 32)  # the appeal panel's decision is taken
    with pytest.raises(M.MarketError, match="already appealed"):
        m.mark_appeal("job-1")
    with pytest.raises(M.MarketError):
        m.mark_appeal("no-such-job")
    raw = json.loads((tmp_path / "desk.json").read_text())
    assert raw[M.JOB_LANES_KEY]["job-1"]["appeal"] is True and raw[M.JOB_LANES_KEY]["job-1"]["drand_round"] == 1000


# ---------------------------------------------------------------- (10) an owner ruling: spec 09 S4

def test_v12_spec_09_s4_entrant_lane_is_two_outside_tier_a_judges_in_both_copies():
    root = Path(__file__).resolve().parents[1]
    a = (root / "docs" / "09-INCENTIVE-MECHANISM-SPEC.md").read_text()
    b = (root / "roa" / "documents" / "09-INCENTIVE-MECHANISM-SPEC.md").read_text()
    assert a == b
    assert "two outside tier-A judges" in a and "the local judge and two tier-A judges" not in a
