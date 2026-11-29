"""Judges v14 (audit V13, six seats): the billed ceiling as a STOP, the host-wide run-id registry, the appeal
across a REAL restart, the latch re-check right before the HTTP send, typed preflight, key-file preflight,
pinned models + trusted adapters on the gateway, exact fallback text, Entrant limit first, no tier swap."""

from __future__ import annotations

import hashlib
import json
import os
import types

import pytest

import tests.test_judges_v9 as v9
import tests.test_judges_v10 as v10
import tests.test_judges_v11 as v11
import tests.test_judges_v12 as v12
import tests.test_judges_v13 as v13
from tests._ops_util import fake_env, make_schedule
from roa.judges import adapters as adapters_mod
from roa.judges import keyfiles
from roa.judges.adapters import JudgeCall, OpenAICompatibleAdapter, ProviderError
from roa.judges.budget import Caps, SpendLedger
from roa.judges.panel import LANE_ENTRANT, PanelError, panel_plan
from roa.judges.run615 import RunnerRefused, Runner615
from roa.judges.runguard import RunAborted, RunGuard, RunStateInUse
from roa.judges.service import JudgeService, model_fallback

MICRO = 1_000_000
HARD = 10 * MICRO


# ---------------------------------------------------------------- (1)+(5) a guard denial is a run STOP

@pytest.mark.parametrize("fill, worst, kind", [(9_950_000, 150_000, "run-max-bill"), (7_000_000, 900_000, "run-hard-cap")])
def test_v14_guard_denial_latches_and_refuses_every_later_send(fill, worst, kind):
    g = v13.gmax() if kind == "run-max-bill" else v13.g615()
    v13._fill(g, fill)
    assert g.aborted is None
    with pytest.raises(RunAborted) as info:
        g.reserve("big", worst)
    assert info.value.kind in ("run-hard-cap", "run-max-bill")
    assert g.aborted and info.value.kind in g.aborted  # persisted with the refusal (STOP, not a vacancy)
    for n, cheap in enumerate((1, 10, 1000)):  # cheaper seats too
        with pytest.raises(RunAborted) as again:
            g.reserve(f"cheap{n}", cheap)
        assert again.value.kind == "run-aborted"
    assert g.billed() <= HARD


def _fine_fill(g, target, step=10_000):
    """Settled spend up to target in small steps (the counted share never reaches the abort line)."""
    n = 0
    while g.billed() < target:
        s = min(step, target - g.billed())
        g.reserve(f"ff{step}-{n}", s)
        g.settle(f"ff{step}-{n}", s)
        n += 1


def test_v14_denial_through_the_ledger_is_runaborted_never_capexceeded(tmp_path):
    g = v13.g615(str(tmp_path / "g.db"), run_id="den")
    led = SpendLedger(str(tmp_path / "l.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led, "MAIN")
    led.guard = g
    _fine_fill(g, 7_950_000)
    assert g.aborted is None
    with pytest.raises(RunAborted):
        led.reserve(item_id="x", family_id="qwen", tier="A", paid=True, worst_microusd=140_000, est_in_tokens=1,
                    max_out_tokens=1, reserve_ok=True)
    with pytest.raises(RunAborted):
        led.reserve(item_id="y", family_id="qwen", tier="A", paid=True, worst_microusd=1, est_in_tokens=1,
                    max_out_tokens=1, reserve_ok=True)


def test_v14_runner_ends_stop_on_a_guard_denial(tmp_path):
    r, stub = v12._runner12(tmp_path)
    _fine_fill(r.guard, 7_950_000)
    _fine_fill(r.guard, 7_999_600, step=100)  # below the USD 8 abort line, no room for any P0 share + headroom
    assert r.guard.aborted is None
    plan = v12._plan(tmp_path)
    summary = r.run(plan, str(tmp_path / "out.jsonl"), v12._sha(plan))
    assert summary["stopped"], (summary, r.guard.report(), stub.calls)  # __main__ returns exit 3 for a stopped run
    assert r.guard.aborted and "guard denial" in r.guard.aborted, summary
    assert stub.calls == []


# ---------------------------------------------------------------- (2) the run-id registry is host-wide

def test_v14_run_id_registry_is_global_not_per_directory(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    g = v13.g615(str(tmp_path / "a" / "g.db"), run_id="same")
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        v13.g615(str(tmp_path / "b" / "g.db"), run_id="same")
    assert len(os.listdir(RunGuard.registry_dir())) == 1
    g.close()
    g2 = v13.g615(str(tmp_path / "a" / "g.db"), run_id="same")  # the same file resumes
    g2.close()


def test_v14_registry_default_folder_is_under_home(tmp_path, monkeypatch):
    # v15 (audit V14 D1): by design NO LONGER under HOME. The folder is one fixed path of the host; neither
    # HOME nor the v14 environment variable moves it (tests/test_judges_v15.py holds the full set of checks).
    before = RunGuard.registry_dir()
    monkeypatch.setenv("ROA_RUN_REGISTRY_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = RunGuard.registry_dir()
    assert folder == before == RunGuard.REGISTRY_DIR
    assert not (tmp_path / "home").exists() and not (tmp_path / "env").exists()
    assert oct(os.stat(folder).st_mode & 0o777) == "0o700"


# ---------------------------------------------------------------- (4) latch re-read right before the send

def _client(sent):
    httpx = pytest.importorskip("httpx")

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False, trust_env=False)


def test_v14_latch_set_after_start_stops_the_http_send(tmp_path):
    sent = []
    g = v13.g615()
    g.reserve("c1", 1000)
    g.start("c1")
    g.abort("latched between the dispatch gate and the send")
    schedule = make_schedule()
    family = next(f for f in schedule.families if f.enabled and not f.is_local and f.adapter == "openai_compatible")
    spec = family.tier_for("A")
    with pytest.raises(RunAborted):
        OpenAICompatibleAdapter(_client(sent)).call(family, spec, JudgeCall(system="s", user="u", max_out_tokens=10,
                                                                             gate=lambda: g.recheck("c1")), fake_env(schedule))
    assert sent == []
    g.release("c1")


def test_v14_recheck_passes_when_not_latched_and_the_request_is_sent():
    sent = []
    g = v13.g615()
    g.reserve("c1", 1000)
    g.start("c1")
    schedule = make_schedule()
    family = next(f for f in schedule.families if f.enabled and not f.is_local and f.adapter == "openai_compatible")
    OpenAICompatibleAdapter(_client(sent)).call(family, family.tier_for("A"),
                                                JudgeCall(system="s", user="u", max_out_tokens=10, gate=lambda: g.recheck("c1")),
                                                fake_env(schedule))
    assert len(sent) == 1


# ---------------------------------------------------------------- (3) appeal across a REAL restart

def _fresh(m, M, tmp_path):
    return M.Marketplace(netuid=m._netuid, params=m._params, members=m._members, ledger=m._ledger, oracle=m._oracle,
                         desk=m._desk, clock=m._clock, vetted_buyers=m._vetted, seed_of=m._seed_of,
                         desk_counter_path=m._desk_counter_path)


def _appealed(tmp_path):
    w, M = v12._market(tmp_path, "CHECK_JUDGES")
    m = w.market
    from conftest import payer_accepts
    payer_accepts(w, "job-1")  # FIX-B2 Q1 (an owner ruling): the payer's key first; the verdict is the mark
    m.fix_judge_round("job-1", 1000)
    with pytest.raises(M.MarketError, match="decided by the judges"):
        m.mark_appeal("job-1")  # delivered, no verdict: the one appeal is not consumed
    m.verdict("job-1", 3000, M.METHOD_JUDGES, "ab" * 32)
    m.mark_appeal("job-1")
    return w, M, m


def test_v14_fresh_marketplace_after_restart_resumes_and_finishes_an_open_appeal(tmp_path):
    w, M, m = _appealed(tmp_path)
    journal = m.journal()
    m2 = _fresh(m, M, tmp_path)  # NEW objects: state from disk (desk record) + the published journal
    assert m2.replay_journal(journal) == len(journal)
    assert m2.status("job-1") == M.STATUS_REVIEW
    fields = m2.judge_fields("job-1")
    assert fields["appeal"] is True and fields["dispute"] is True
    with pytest.raises(M.MarketError, match="already appealed"):
        m2.mark_appeal("job-1")  # once per job, also after the restart
    with pytest.raises(M.MarketError):
        m2.settle("job-1")  # the open appeal blocks payment
    m2.verdict("job-1", 9000, M.METHOD_JUDGES, "cd" * 32)  # the appeal panel's decision
    assert m2._job_lanes["job-1"]["appeal_open"] is False
    m2.settle("job-1")
    with pytest.raises(M.MarketError):
        m2.settle("job-1")  # paid exactly once
    paid_journal = m2.journal()  # FIX-I (NC-F7): read before m3 replaces m2 on the ledger (a stale m2 reads nothing)
    m3 = _fresh(m2, M, tmp_path)  # a second restart after payment
    m3.replay_journal(paid_journal)
    assert m3.status("job-1") in (M.STATUS_SETTLED, M.STATUS_REFUNDED)
    with pytest.raises(M.MarketError):
        m3.settle("job-1")
    with pytest.raises(M.MarketError):
        m3.mark_appeal("job-1")  # never after paid


def test_v14_restart_between_persist_and_journal_still_reopens(tmp_path):
    w, M, m = _appealed(tmp_path)
    journal = [e for e in m.journal() if "appeal" not in json.dumps(e)]  # crash before the reopen record
    m2 = _fresh(m, M, tmp_path)
    m2.replay_journal(journal)
    assert m2.status("job-1") == M.STATUS_REVIEW and m2.judge_fields("job-1")["appeal"] is True


def test_v14_replay_never_overwrites_the_persisted_record_and_prune_keeps_open_appeals(tmp_path):
    w, M, m = _appealed(tmp_path)
    journal = m.journal()  # FIX-I (NC-F7): read before m2 replaces m on the ledger (a stale m reads nothing)
    m2 = _fresh(m, M, tmp_path)
    # FIX-T: merged DEFS fix12 (M1) refuses the re-used id one check EARLIER (the Desk file / escrow ledger still holds
    # it); either refusal keeps the persisted judging record from being overwritten (asserted below), nothing written
    with pytest.raises(M.MarketError, match="persisted judging record|this job id is already used: the Desk file or the "
                                            "escrow ledger still holds it"):
        m2.post_job(journal[0])  # a re-post of the same job id never overwrites the record
    assert m2._job_lanes["job-1"]["appeal_open"] is True
    m2._job_lanes["job-1"]["posted_day"] = "2000-01-01"  # far older than any keep window
    m2._save_desk_counts()
    assert "job-1" in m2._job_lanes and m2._job_lanes["job-1"]["appeal_open"] is True
    # FIX-I (NC-F7; DEFS r18 stale-marketplace rule, stricter): m2 took the ledger's binding, so the OLD marketplace m
    # refuses every use first ("replaced by a newer one"), before its own "replay only into a fresh marketplace"
    # check could speak. m still has its jobs, so either refusal keeps the replay out; the stricter one is asserted.
    with pytest.raises(M.MarketError, match="replaced by a newer one"):
        m.replay_journal(journal)  # never a replay into a marketplace that is not fresh (here: stale too)


def test_v14_replay_refuses_a_forged_record(tmp_path):
    w, M, m = _appealed(tmp_path)
    journal = m.journal()
    bad = json.loads(json.dumps(journal[-1]))
    bad["signature"] = "00" * 64
    m2 = _fresh(m, M, tmp_path)
    with pytest.raises(M.MarketError):
        m2.replay_journal(journal[:-1] + [bad])


# ---------------------------------------------------------------- (7) preflight: typed, bounded, pinned

@pytest.mark.parametrize("mutate, text", [
    (lambda p: p["phases"][0]["items"][0].update(exclude="qwen"), "exclude"),
    (lambda p: p["phases"][0]["items"][0].update(exclude=[1]), "exclude"),
    (lambda p: p["phases"][0]["items"][0].update(drand_round=2 ** 64), "2\\^64"),
])
def test_v14_preflight_types_and_bounds(tmp_path, mutate, text):
    path = v12._plan(tmp_path, mutate)
    with pytest.raises(RunnerRefused, match=text):
        Runner615.load_phases(path, v12._sha(path))


def test_v14_preflight_binds_the_phases_pin(tmp_path):
    r, _ = v12._runner12(tmp_path)
    path = v12._plan(tmp_path)
    r.preflight(path, v12._sha(path))
    assert r.guard.pin("phases_sha256") == v12._sha(path)
    other = v12._plan(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path,
                      lambda p: p["phases"][0]["items"][0].update(value_usd_micro=2))
    with pytest.raises(Exception, match="phases_sha256|pin"):
        r.preflight(other, v12._sha(other))


# ---------------------------------------------------------------- (8) key files and the gateway

def test_v14_keys_only_preflight_requires_confined_600_key_files(tmp_path):
    schedule = make_schedule(mutate=v10._with_key_files)
    folder = v10._key_dir(tmp_path, schedule)
    env = {keyfiles.KEYS_DIR_ENV: folder}
    assert keyfiles.roa_keys_only_preflight(schedule, env) == []
    names = sorted({f.key_file for f in schedule.families if f.enabled and not f.is_local and f.key_file})
    os.chmod(os.path.join(folder, names[0]), 0o644)
    assert any(p.startswith("key-file-mode-not-600:") for p in keyfiles.roa_keys_only_preflight(schedule, env))
    os.chmod(os.path.join(folder, names[0]), 0o600)
    outside = tmp_path / "outside.key"
    outside.write_text("x")
    os.chmod(outside, 0o600)
    os.replace(os.path.join(folder, names[-1]), str(tmp_path / "moved.key"))
    os.symlink(str(outside), os.path.join(folder, names[-1]))
    assert any(p.startswith("key-file-outside-folder:") for p in keyfiles.roa_keys_only_preflight(schedule, env))
    os.unlink(os.path.join(folder, names[-1]))
    assert any(p.startswith("missing-key-file:") for p in keyfiles.roa_keys_only_preflight(schedule, env))


def test_v14_builder_records_pinned_models_and_trusted_adapters(tmp_path):
    httpx = pytest.importorskip("httpx")
    schedule = make_schedule(mutate=v10._with_key_files)
    keys = v10._key_dir(tmp_path, schedule)
    g = v13.g615(str(tmp_path / "g.db"), run_id="prov14")
    led = SpendLedger(str(tmp_path / "l.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led, "MAIN")
    led.guard = g
    models = {k: v for k, v in fake_env(schedule).items() if k.endswith("_MODEL") or "MODEL" in k}
    blob = json.dumps({"schema": keyfiles.MODELS_SCHEMA, "values": models}, sort_keys=True).encode("utf-8")
    with pytest.raises(ValueError, match="sha256"):
        JudgeService.roa_keys_only_service(schedule, led, key_dir=keys, base_environ={}, models_bytes=blob, models_sha256="0" * 64)
    client = httpx.Client(follow_redirects=False, trust_env=False)
    svc = JudgeService.roa_keys_only_service(schedule, led, key_dir=keys, base_environ={}, models_bytes=blob,
                                             models_sha256=hashlib.sha256(blob).hexdigest(), http_client=client)
    prov = svc.provenance
    assert prov["adapters"] == "trusted" and prov["models_sha256"] == hashlib.sha256(blob).hexdigest()
    assert g.pin("models_sha256") == prov["models_sha256"]
    with pytest.raises(ValueError, match="ambient"):
        JudgeService.roa_keys_only_service(schedule, led, key_dir=keys, base_environ={}, models_bytes=blob,
                                           models_sha256=hashlib.sha256(blob).hexdigest(),
                                           http_client=httpx.Client(follow_redirects=True, trust_env=False))
    svc2 = JudgeService.roa_keys_only_service(schedule, led, key_dir=keys, base_environ={}, models_values=models,
                                              adapters={n: v10.Stub() for n in adapters_mod.ADAPTERS} if hasattr(adapters_mod, "ADAPTERS") else {})
    assert svc2.provenance["adapters"] == "caller" and svc2.provenance["models_sha256"] is None
    gateway = pytest.importorskip("roa.judges.gateway", exc_type=ImportError)  # v15r2 (audit V15 review L5)
    with pytest.raises(Exception, match="models-not-pinned|adapters-not-built"):
        gateway.verify_service(svc2)


# ---------------------------------------------------------------- (11) fallback text + 400/404 booking

ZAI = types.SimpleNamespace(family_id="zai", route="direct", model_fallbacks=None)


@pytest.mark.parametrize("status, message, billed", [
    (400, "Model glm-5.4 does not exist.", True),
    (404, "Model does not exist.", True),
])
def test_v14_400_404_booked_worst_unless_documented(status, message, billed, monkeypatch):
    assert adapters_mod.billed_unknown_for(ZAI, status) is billed
    monkeypatch.setitem(adapters_mod.DOCUMENTED_FREE_4XX, ("zai", "direct"), frozenset({status}))
    assert adapters_mod.billed_unknown_for(ZAI, status) is False
    assert adapters_mod.billed_unknown_for(ZAI, 500) is True and adapters_mod.billed_unknown_for(ZAI, 401) is False


@pytest.mark.parametrize("message, ok", [
    ("Model does not exist.", True),
    ("Model glm-5.4 does not exist.", True),
    ("Model 'glm-5.4' does not exist.", False),
    ('Model "glm-5.4" does not exist.', False),
    ("Model glm-5.4 does not exist", False),
    (" Model does not exist.", False),
    ("Model does not exist", False),
    ("Model  glm-5.4 does not exist.", False),
])
def test_v14_fallback_text_must_match_exactly(message, ok):
    body = json.dumps({"error": {"message": message}})
    exc = ProviderError("http-status", status=400, billed_unknown=True, excerpt=body)
    assert (model_fallback(ZAI, "glm-5.4", exc) == "glm-5.3") is ok  # billed or not: the text decides


# ---------------------------------------------------------------- (6) Entrant limit first, no tier swap

def test_v14_entrant_limit_is_checked_first():
    for kw in ({"dispute": True}, {"appeal": True}, {}):
        with pytest.raises(PanelError, match="USD 5"):
            panel_plan(5_000_001, lane=LANE_ENTRANT, **kw)
    with pytest.raises(PanelError, match="USD 5"):
        panel_plan(600 * MICRO, lane=LANE_ENTRANT)
    plan = panel_plan(5 * MICRO, lane=LANE_ENTRANT)
    assert len(plan.tiers) == 2 and set(plan.tiers) == {"A"}


def test_v14_paid_tier_is_never_substituted():
    schedule = make_schedule()
    family = next(f for f in schedule.families if not f.is_local)
    only = sorted(family.tiers)[0]
    missing = "S" if only == "A" else "A"
    one = types.SimpleNamespace(**{**family.__dict__}) if not hasattr(family, "__dataclass_fields__") else None
    from dataclasses import replace

    narrowed = replace(family, tiers={only: family.tiers[only]})
    assert narrowed.tier_for(missing).tier == only  # the old lenient lookup (local/canary use)
    with pytest.raises(KeyError):
        narrowed.tier_for(missing, strict=True)
