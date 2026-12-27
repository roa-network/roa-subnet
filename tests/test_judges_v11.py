"""judges v11 (audit V10, six seats): billed-spend hard cap, crash safety, single writer, P0 metering,
market dispute/appeal persistence, glm-5.3 fallback pricing/classifier, the one paid entry point."""

from __future__ import annotations

import hashlib
import json
import random

import pytest

from _ops_util import fake_env, make_schedule
from roa.judges import keyfiles
from roa.judges.adapters import ProviderError
from roa.judges.budget import MICRO, Caps, SpendLedger
from roa.judges.runguard import RunAborted, RunGuard, RunStateInUse
from roa.judges.run615 import RunnerRefused, unsigned_fallbacks
from roa.judges.service import STATUS_JUDGED, STATUS_QUEUED, JudgeItem, model_fallback

import test_judges_v10 as v10

HARD, ABORT = 10 * MICRO, 8 * MICRO


def v11_guard(path=None):
    """The 615 limits as the v11 Runner requires them: headroom = hard - abort, open calls at 2x."""
    return RunGuard(HARD, ABORT, headroom_microusd=HARD - ABORT, overbill_pct=200, state_path=path)


def v10_guard():
    """The FROZEN v10 615 limits (headroom 0.15, open calls at 1x): the overshoot reproductions."""
    return RunGuard(HARD, ABORT, headroom_microusd=150_000)


def _fill_settled(g, target):
    """Book settled spend up to exactly target with admitted calls (each billed at its reservation),
    never letting the counted open share reach the abort line."""
    n = 0
    while g.billed() < target:
        step = min(400_000, target - g.billed(), (ABORT - g.billed() - 1) * 100 // (2 * g.overbill_pct))
        g.reserve(f"fill{n}", step)
        g.settle(f"fill{n}", step)
        n += 1


# ---------------------------------------------------------------- (1) USD 10 hard on BILLED spend

def test_v11_reproduce_the_v10_10_09_overshoot_then_v11_stops_at_or_below_10():
    old = v10_guard()
    _fill_settled(old, 7_990_000)
    old.reserve("big", 150_000)
    old.settle("big", 2_100_000)  # a provider bills 2.10 for a 0.15 reservation
    assert old.billed() == 10_090_000  # v10: USD 10.09 (audit V10 review H1 / review H1)

    new = v11_guard()
    _fill_settled(new, 7_990_000)
    with pytest.raises(RunAborted):
        new.reserve("big", 150_000)  # 7.99 + 2 x 0.15 + headroom 2.00 > 10: never sent
    assert new.billed() == 7_990_000 <= HARD


def test_v11_one_large_overbill_inside_the_band_stays_under_10_and_blocks_further_sends():
    g = v11_guard()
    _fill_settled(g, 7_000_000)
    g.reserve("big", 150_000)
    g.settle("big", 2_100_000)
    assert g.billed() == 9_100_000 <= HARD and g.aborted
    with pytest.raises(RunAborted):
        g.reserve("next", 1)


def test_v11_reproduce_the_v10_16_20_aggregate_overshoot_then_v11_stops_at_or_below_10():
    old = v10_guard()
    admitted = []
    for n in range(200):
        try:
            old.reserve(f"c{n}", 150_000)
            admitted.append(f"c{n}")
        except RunAborted:
            break
    for cid in admitted:
        old.settle(cid, 300_000)
    assert len(admitted) == 54 and old.billed() == 16_200_000  # v10: USD 16.20 (review H1)

    new = v11_guard()
    admitted = []
    for n in range(200):
        try:
            new.reserve(f"c{n}", 150_000)
            admitted.append(f"c{n}")
        except RunAborted:
            break
    for cid in admitted:
        new.settle(cid, 300_000)  # every in-flight call bills 2x its reservation
    assert len(admitted) <= 27 and new.billed() <= HARD and new.aborted


@pytest.mark.parametrize("seed", range(40))
def test_v11_random_concurrent_overbills_never_pass_the_hard_line(seed):
    rnd = random.Random(seed)
    g = v11_guard()
    open_ids, n = [], 0
    big_left = HARD - ABORT  # one call may bill up to the headroom above its counted share
    for _ in range(400):
        if open_ids and rnd.random() < 0.45:
            cid, worst = open_ids.pop(rnd.randrange(len(open_ids)))
            billed = rnd.randint(0, 2 * worst)
            if big_left and rnd.random() < 0.05:
                extra = rnd.randint(0, big_left)
                big_left -= extra
                billed += extra
            g.settle(cid, billed)
        else:
            worst = rnd.randint(1, 150_000)
            try:
                g.reserve(f"r{n}", worst)
                open_ids.append((f"r{n}", worst))
                n += 1
            except RunAborted:
                pass
    for cid, worst in open_ids:
        g.settle(cid, 2 * worst)
    assert g.billed() <= HARD


def test_v11_runner_refuses_a_headroom_that_does_not_cover_the_band(tmp_path):
    with pytest.raises(RunnerRefused, match="hard - abort"):
        v10._runner(tmp_path, headroom_microusd=150_000)
    with pytest.raises(RunnerRefused, match="overbill_pct"):
        v10._runner(tmp_path, overbill_pct=100)


def test_v11_p0_metered_floor_actual_usage_zero_refused():
    g = v11_guard()
    with pytest.raises(ValueError):
        g.metered(lambda f, p: "x", 0)
    with pytest.raises(ValueError, match="floor"):
        g.metered(lambda f, p: "x", 10, floor_microusd=100)
    ask = g.metered(lambda f, p: {"cost": 40}, 100, floor_microusd=50, cost_of=lambda r: r["cost"])
    ask("kimi", "p")
    assert g.billed() == 40 and g.aborted is None
    ask2 = g.metered(lambda f, p: {"cost": 500}, 100, floor_microusd=50, cost_of=lambda r: r["cost"])
    ask2("kimi", "p")
    assert g.billed() == 540 and g.aborted  # actual above its reservation: abort


def test_v11_runner_p0_is_typed_and_metered_at_actual_usage(tmp_path):
    r, stub = v10._runner(tmp_path)
    bad = r.canary(["kimi", "zai"])
    assert set(bad) == {"kimi", "zai"}  # the stub does not echo: dropped from the run
    rows = r.guard._db.execute("SELECT kind, worst_microusd, booked_microusd FROM calls WHERE kind = 'p0'").fetchall()
    assert len(rows) == 2 and all(w > 0 and 0 < b <= w for _, w, b in rows)  # floor > 0; booked = usage
    assert stub.calls == ["kimi", "zai"]
    r.close()


# ---------------------------------------------------------------- (2) crash safety, single writer

def _ledger_call(led, worst=10_000):
    return led.reserve(item_id="i", family_id="kimi", tier="A", paid=True, worst_microusd=worst, est_in_tokens=1,
                       max_out_tokens=1, reserve_ok=True)


def test_v11_crash_between_guard_and_ledger_keeps_actual_charge_and_abort(tmp_path):
    gp, lp = str(tmp_path / "g.db"), str(tmp_path / "l.db")
    g = v11_guard(gp)
    led = SpendLedger(lp, caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led, "MAIN")
    cid = _ledger_call(led)
    real = g.settle

    def settle_then_die(call_id, booked):
        real(call_id, booked)
        raise SystemExit("power cut after the guard commit")

    g.settle = settle_then_die
    with pytest.raises(SystemExit):
        led.settle(cid, actual_microusd=20_000, in_tokens=1, out_tokens=1, outcome="ok")
    led.close()
    g.close()
    g2 = v11_guard(gp)
    led2 = SpendLedger(lp, caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g2.attach(led2, "MAIN")
    assert g2.billed() == 20_000 and led2.spent_total() == 20_000  # review H2: was ledger 20,000 vs guard 10,000
    assert g2.aborted and "kimi" in led2.paused()  # the latch and the pause survive
    with pytest.raises(Exception):
        _ledger_call(led2)


def test_v11_guard_error_never_rolls_back_after_commit(tmp_path):
    g = v11_guard()
    led = SpendLedger(caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led)
    cid = _ledger_call(led)

    def boom(call_id, booked):
        raise ValueError("guard refused")

    g.settle = boom
    with pytest.raises(ValueError, match="guard refused"):  # not 'cannot rollback - no transaction is active'
        led.settle(cid, actual_microusd=5_000, in_tokens=1, out_tokens=1, outcome="ok")
    assert cid in led.open_call_ids()


def test_v11_single_writer_lease_refuses_concurrent_recovery(tmp_path):
    gp = str(tmp_path / "g.db")
    g = v11_guard(gp)
    g.reserve("live", 100_000)
    with pytest.raises(RunStateInUse):
        v11_guard(gp)  # a second process would have closed the live call: refused instead
    assert g.call_state("live") == ("open", None)
    g.settle("live", 50_000)
    g.close()
    assert v11_guard(gp).billed() == 50_000


def test_v11_runner_second_instance_is_refused(tmp_path):
    r, _ = v10._runner(tmp_path)
    with pytest.raises(RunStateInUse):
        v10._runner(tmp_path)
    r.close()


def test_v11_tightened_limits_are_persisted_and_never_loosened(tmp_path):
    gp = str(tmp_path / "g.db")
    v11_guard(gp).close()
    RunGuard(HARD, 6 * MICRO, headroom_microusd=4 * MICRO, overbill_pct=300, state_path=gp).close()
    with pytest.raises(ValueError, match="may not"):
        v11_guard(gp)  # back to 10/8 headroom 2 at 200%: looser than the persisted 10/6/4/300
    assert RunGuard(HARD, 6 * MICRO, headroom_microusd=4 * MICRO, overbill_pct=300, state_path=gp).report()["abort_microusd"] == 6 * MICRO


def test_v11_crashed_open_call_counts_at_the_overbill_share_and_latch_is_kept(tmp_path):
    gp = str(tmp_path / "g.db")
    g = v11_guard(gp)
    g.reserve("inflight", 100_000)
    g.abort("operator stop")
    g._db.close()
    g._release_lease()  # crash
    g2 = v11_guard(gp)
    assert g2.billed() == 200_000 and g2.aborted == "operator stop"
    assert ("crash-recovery", "1 open call(s) of an earlier process counted at 200% of worst") in g2.events()


# ---------------------------------------------------------------- (4) market dispute / appeal persisted

def _market_world(tmp_path):
    try:
        from _eco_util import make_world
    except ImportError:  # a host without the real bittensor package skips these
        pytest.skip("market world needs the real bittensor package")

    w = make_world()
    w.market._desk_counter_path = str(tmp_path / "desk.json")
    w.fund("ann", 10)
    from roa.economy import market as M

    w.market.post_job(w.job("ann", "job-1", 2, check=M.CHECK_BUYER))
    w.market.bid(w.bid("bob", "job-1"))
    w.award_to("ann", "job-1", "bob")
    w.market.deliver(w.delivery("bob", "job-1"))
    return w, M


def test_v11_live_dispute_and_appeal_flags(tmp_path):
    w, M = _market_world(tmp_path)
    assert w.market.judge_fields("job-1")["dispute"] is False
    with pytest.raises(M.MarketError, match="appealed"):
        w.market.mark_appeal("job-1")
    w.market.dispute(w.dispute_record("bob", "job-1"))
    assert w.market.judge_fields("job-1")["dispute"] is True
    with pytest.raises(M.MarketError, match="verdict"):
        w.market.mark_appeal("job-1")  # v14: a job in review has no verdict yet: its one appeal is not consumed
    w.market.verdict("job-1", 8000, M.METHOD_JUDGES, "ab" * 32)
    assert w.market.judge_fields("job-1")["dispute"] is True  # sticky after the verdict
    fields = w.market.mark_appeal("job-1")
    assert fields["appeal"] is True and fields["dispute"] is True


def test_v11_persisted_flags_survive_a_restart_and_old_records_fail_closed(tmp_path):
    w, M = _market_world(tmp_path)
    m = w.market
    m._job_lanes["job-1"] = {"lane": None, "posted_value_usd_micro": 30 * MICRO, "posted_day": "2026-11-13",
                             "rubric_sha256": v10.H, "drand_round": 1000, "dispute": False, "appeal": False}
    job = m._jobs["job-1"]
    m.dispute(w.dispute_record("bob", "job-1"))
    m.verdict("job-1", 3000, M.METHOD_JUDGES, "ab" * 32)  # v14: an appeal is of a judges' verdict
    m.mark_appeal("job-1")
    saved = m._job_lanes["job-1"]
    assert saved["dispute"] is True and saved["appeal"] is True
    del m._jobs["job-1"]  # restart: only the persisted record is left
    f = m.judge_fields("job-1")
    assert f["dispute"] is True and f["appeal"] is True
    # FIX-AC2 (option b, fail closed): FIX-AC1 H2 takes the market's panel binding (delivery, round, phase, reopen record)
    # when a dispute / appeal item is built. The Desk record does not carry those facts, so after a restart with no live
    # job the build is refused. The old expectation (an item built after restart) is wrong for this state: the flags
    # still survive the restart (asserted above); the build needs the live job. Evidence: a test-server log
    with pytest.raises(M.MarketError, match="unknown job"):
        JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY, public=True)
    m._job_lanes["job-1"] = {k: v for k, v in saved.items() if k not in ("dispute", "appeal")}  # a pre-v11 record
    with pytest.raises(ValueError, match="lack"):
        JudgeItem.for_market_job(m, "job-1", v10.TASK, v10.RUBRIC, v10.DELIVERY)
    m._jobs["job-1"] = job


def test_v11_desk_file_keeps_the_flags(tmp_path):
    w, M = _market_world(tmp_path)
    m = w.market
    m._job_lanes["job-1"] = {"lane": None, "posted_value_usd_micro": 30 * MICRO, "posted_day": "2026-11-13",
                             "rubric_sha256": v10.H, "dispute": False, "appeal": False}
    m.dispute(w.dispute_record("bob", "job-1"))
    raw = json.loads((tmp_path / "desk.json").read_text())
    assert raw[M.JOB_LANES_KEY]["job-1"]["dispute"] is True
    m._desk_posts = m._load_desk_counts()  # the reload accepts the new keys
    assert m._job_lanes["job-1"]["dispute"] is True


# ---------------------------------------------------------------- (6) keys-only: pins, no injection, local

def test_v11_runner_refuses_unpinned_or_changed_config(tmp_path):
    with pytest.raises(RunnerRefused, match="pin"):
        v10._runner(tmp_path, schedule_sha256="0" * 64)
    with pytest.raises(RunnerRefused, match="pin is required"):
        v10._runner(tmp_path, models_sha256=None)


def test_v11_runner_ignores_ambient_models_and_schedule_selectors(tmp_path):
    other = tmp_path / "evil-models.json"
    other.write_text(json.dumps({"schema": keyfiles.MODELS_SCHEMA, "values": {"ROA_JUDGE_ZAI_BASE_URL": "https://elsewhere.example/v1"}}))
    env = {keyfiles.KEYS_DIR_ENV: v10._key_dir(tmp_path, make_schedule(mutate=v10._with_key_files)),
           keyfiles.MODELS_FILE_ENV: str(other), "ROA_JUDGE_SCHEDULE": str(other)}
    r, _ = v10._runner(tmp_path, environ=env)
    assert r.environ.get("ROA_JUDGE_ZAI_BASE_URL") != "https://elsewhere.example/v1"
    assert r.environ[keyfiles.MODELS_FILE_ENV] != str(other)
    r.close()


def test_v11_local_readiness_is_preflighted_and_reported(tmp_path):
    r, _ = v10._runner(tmp_path)
    assert r.local_status == "ready" or r.local_status.startswith("absent: ")
    assert r.report()["local"] == r.local_status
    r.close()

    def no_local_key_file(raw):
        for fam in raw["families"]:
            if fam["family_id"] == "local":
                fam.pop("key_file", None)

    # v14: the run-id registry is host-wide: a second run in another folder names its own run id
    r2, _ = v10._runner(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, raw=v10._raw_schedule(mutate=no_local_key_file),
                        run_id="run-test-x")
    assert r2.local_status.startswith("absent: ") and "ROA_JUDGE_LOCAL" in r2.local_status
    r2.close()


# ---------------------------------------------------------------- (7) glm-5.3 fallback: own price, explicit signal

ZAI_1211 = '{"error":{"code":"1211","message":"Model does not exist."}}'  # v13: the structured z.ai body

@pytest.mark.parametrize("text, falls", [
    ('{"error":{"code":"1211","message":"Model glm-5.4 does not exist."}}', True),  # v13: structured signal only
    ("model glm-5.4 does not exist", False), ("Unknown Model, please check the model code.", False),  # v12: nothing broader
    ("model_not_found", False), ("temperature is not supported for this model", False),
    ("max_tokens too large for model", False), ("invalid parameter: model", False),
])
def test_v11_fallback_only_on_an_explicit_not_offered_signal(text, falls):
    fam = make_schedule().get("zai")
    exc = ProviderError("http-status", billed_unknown=False, status=400, excerpt=text)
    assert (model_fallback(fam, "glm-5.4", exc) == "glm-5.3") is falls


def test_v11_fallback_settles_at_glm_5_3_own_rates():
    def price(raw):
        v10._sign_glm53(raw)
        for fam in raw["families"]:
            if fam["family_id"] == "zai":
                fam["model_prices"]["glm-5.3"].update(price_in="1.00", price_out="2.00")

    schedule = make_schedule(mutate=price)
    env = dict(fake_env(schedule), ROA_JUDGE_ZAI_S_MODEL="glm-5.4")
    svc, stub, ledger = v10.build(env=env, schedule=schedule)
    stub.behaviour["zai"] = lambda m: ProviderError("http-status", billed_unknown=False, status=404, excerpt=ZAI_1211) if m == "glm-5.4" else {"mark": 0.8}
    name = v10._zai_s_item(svc)
    r = svc.judge(v10.item(name), v10.PULSE)
    seat = [s for s in r.seats if s.family_id == "zai"][0]
    ok = [a for a in seat.attempts if a.outcome == "ok"][0]
    assert ok.cost_microusd == 1000 * 1 + 50 * 2  # 1000 in x 1.00 + 50 out x 2.00 per Mtok, in micro-USD


def test_v11_unsigned_fallback_row_leaves_the_seat_vacant_and_the_runner_refuses(tmp_path):
    schedule = make_schedule()  # fixture: no glm-5.3 row
    env = dict(fake_env(schedule), ROA_JUDGE_ZAI_S_MODEL="glm-5.4")
    svc, stub, ledger = v10.build(env=env, schedule=schedule)
    stub.behaviour["zai"] = lambda m: ProviderError("http-status", billed_unknown=False, status=404, excerpt=ZAI_1211)
    r = svc.judge(v10.item(v10._zai_s_item(svc)), v10.PULSE)
    assert r.status == STATUS_QUEUED and ("zai", "glm-5.3") not in stub.models
    assert unsigned_fallbacks(schedule, env) == ["zai:glm-5.3"]


def test_v11_shipped_schedule_has_an_unsigned_glm_5_3_row():
    from roa.judges.families import load_schedule

    zai = load_schedule(None, {}).get("zai")
    assert zai.model_prices["glm-5.3"].prices_confirmed_utc is None  # shipped schedule stays unsigned


# ---------------------------------------------------------------- (5) one frozen paid entry point

def _phases(tmp_path, items_per_phase=1):
    """v12: synthetic items in the 'syn:' namespace state their value; market jobs by id; P9 gold marks; pinned."""
    ids = [f"P{n}" for n in range(1, 13)]
    sig = v10.PULSE.signature.hex()
    phases = []
    for pid in ids:
        items = [{"item_id": f"syn:{pid}-{k}", "task_text": v10.TASK, "rubric_text": v10.RUBRIC, "delivery_text": v10.DELIVERY,
                  "public": True, "drand_round": 1000, "pulse_signature_hex": sig, "value_usd_micro": 2 * MICRO}
                 for k in range(items_per_phase)]
        if pid == "P9":
            for it in items:
                it["gold_mark_bp"] = 8000
        phases.append({"id": pid, "ledger": "drain" if pid == "P7" else "main", "items": items})
    phases[4]["items"].append({"item_id": "job-x", "task_text": v10.TASK, "rubric_text": "another rubric", "delivery_text": v10.DELIVERY,
                               "public": True, "pulse_signature_hex": sig})
    plan = {"schema": "roa.run615-phases/1", "p0_families": ["kimi"], "phases": phases,
            "market_jobs": {"job-x": {"rubric_sha256": v10.H, "drand_round": 1000, "value_usd_micro": 30 * MICRO,
                                      "dispute": False, "appeal": False, "lane": None,
                                      # v15r3 (audit V15R2 M1): a market row states its deadline; round 1000 is
                                      # the first quicknet round after this one (genesis + 2994 s)
                                      "deadline_utc": "2023-08-23T15:59:21Z"}}}
    path = tmp_path / "phases.json"
    path.write_text(json.dumps(plan))
    return str(path)


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_v11_run_executes_p0_to_p12_on_one_guard_and_resumes(tmp_path):
    r, stub = v10._runner(tmp_path)
    out = str(tmp_path / "out.jsonl")
    ph = _phases(tmp_path)
    summary = r.run(ph, out, _sha(ph))
    assert summary["stopped"] is None and list(summary["phases"]) == ["P0"] + [f"P{n}" for n in range(1, 13)]
    assert summary["phases"]["P5"].get("refused-before-judging") == 1  # rubric mismatch: 0 calls
    rows = [json.loads(x) for x in open(out)]
    assert rows[0]["phase"] == "P0" and rows[-1]["phase"] == "END"
    total = r.guard.billed()
    assert total == r.main_ledger.spent_total() + r.drain_ledger.spent_total() + \
        r.guard._db.execute("SELECT SUM(booked_microusd) FROM calls WHERE kind = 'p0'").fetchone()[0]
    calls = len(stub.calls)
    r.close()
    r2, stub2 = v10._runner(tmp_path)
    r2.run(ph, out, _sha(ph))  # restart: everything already written is skipped
    assert stub2.calls == [] and r2.guard.billed() == total and calls > 0
    r2.close()


def test_v11_run_stops_for_good_when_the_guard_aborts(tmp_path):
    r, stub = v10._runner(tmp_path)
    r.guard.abort("operator stop")
    ph = _phases(tmp_path)
    summary = r.run(ph, str(tmp_path / "out.jsonl"), _sha(ph))
    assert summary["stopped"].startswith("run-aborted") and stub.calls == []
    r.close()


def test_v11_phases_file_must_cover_p1_to_p12_and_require_public(tmp_path):
    from roa.judges.run615 import Runner615

    p = json.loads(open(_phases(tmp_path)).read())
    p["phases"] = p["phases"][:-1]
    (tmp_path / "bad.json").write_text(json.dumps(p))
    with pytest.raises(RunnerRefused, match="lacks: P12"):
        Runner615.load_phases(str(tmp_path / "bad.json"), _sha(tmp_path / "bad.json"))
    p = json.loads(open(_phases(tmp_path)).read())
    del p["phases"][0]["items"][0]["public"]
    (tmp_path / "bad2.json").write_text(json.dumps(p))
    with pytest.raises(RunnerRefused, match="public"):
        Runner615.load_phases(str(tmp_path / "bad2.json"), _sha(tmp_path / "bad2.json"))


def test_v11_serve_refuses_paid_mode_without_the_guard(tmp_path):
    from roa.judges.__main__ import main

    rc = main(["serve", "--db", str(tmp_path / "l.db"), "--gateway-hotkey", "x", "--trusted-caller", "y"])
    assert rc == 1
    rc = main(["serve", "--db", str(tmp_path / "l.db"), "--gateway-hotkey", "x", "--trusted-caller", "y",
               "--run-hard-usd", "10", "--run-abort-usd", "8"])
    assert rc == 1  # headroom and state must come with them


def test_v11_cli_run615_preflight_needs_pins_and_overbill(tmp_path, capsys):
    from roa.judges.__main__ import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args(["run615", "--main-db", "a", "--drain-db", "b", "--guard-db", "c", "--hard-usd", "10",
                                   "--abort-usd", "8", "--headroom-usd", "2", "--main-month-usd", "9", "--main-day-usd", "9",
                                   "--drain-month-usd", "1", "--drain-day-usd", "0.8"])
    capsys.readouterr()


# ---------------------------------------------------------------- (8) docs

def test_v11_spec_09_says_a_vacancy_waits_and_never_a_local_seat():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "roa" / "documents" / "09-INCENTIVE-MECHANISM-SPEC.md").read_text()
    assert "vacant" in text and "never fills a seat" in text
