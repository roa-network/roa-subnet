"""Judges v15, steps S2-S5 (audit V14, six seats): D1 the run-id registry at ONE fixed host path, E1 the cached
input price can never be above the plain one, F1 exact phase ids, F2 a market pulse is used only when a verifier
vouches for it, G1 a missing usage count breaks the bound, G2 docstrings, G3 key files and the HTTP client,
G4 wording, G5 the appeal checks.

Two kinds of test, told apart by name:
- every test NOT named test_v15_keep_* fails on the S1c code (the v14 judges code): it is the must-fail evidence;
- the tests named test_v15_keep_* guard behaviour the S1c code already had, so that v15 does not lose it. They are
  no must-fail evidence. They pass on the S1c sources when the two helper files they build runners with
  (tests/test_judges_v10.py, tests/test_judges_v12.py) are at their S1c state too: today's helpers put a test
  pulse verifier in place, which S1c code does not have."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import stat
from decimal import Decimal

import pytest

import tests.test_judges_v10 as v10
import tests.test_judges_v12 as v12
import tests.test_judges_v13 as v13
from tests._ops_util import fake_env, make_schedule
from roa.judges import drand as drand_mod
from roa.judges import adapters as adapters_mod
from roa.judges import families as families_mod
from roa.judges import keyfiles
from roa.judges import runguard
from roa.judges import service as service_mod
from roa.judges.adapters import JudgeCall, OpenAICompatibleAdapter, ProviderError, ProviderReply
from roa.judges.budget import MICRO, CapExceeded, Caps, SpendLedger, validate_against_caps
from roa.judges.drand import QUICKNET_CHAIN_HASH, DrandError
from roa.judges.families import (ModelPrice, ScheduleError, TierSpec, cost_with_cache_microusd, load_schedule,
                                 worst_case_microusd)
from roa.judges import run615 as run615_mod
from roa.judges.run615 import Runner615, RunnerRefused
from roa.judges.runguard import RunAborted, RunGuard, RunStateInUse
from roa.judges.service import JudgeService

# Names that are NEW in v15 are read from their module inside a test (never imported at the top), so on older
# code each test fails on its own instead of the whole file failing to load.


# ================================================================ D1: the run-id registry

def _entry(run_id):
    return os.path.join(RunGuard.REGISTRY_DIR, RunGuard._registry_name(run_id))


def _descriptors_on(path):
    """How many descriptors of THIS process are open on this very path. (Never the process-wide count: other
    tests' objects are collected at any moment and close descriptors of their own.)"""
    count = 0
    for name in os.listdir("/proc/self/fd"):
        try:
            count += os.readlink(f"/proc/self/fd/{name}") == str(path)
        except OSError:
            pass  # the descriptor of the listing itself, already closed
    return count


def test_v15_d1_the_registry_is_one_fixed_host_path_no_env_no_home(tmp_path, monkeypatch):
    assert runguard.RUN_REGISTRY_DIR == "/var/lib/roa/run-registry"
    assert not hasattr(runguard, "RUN_REGISTRY_DIR_ENV")
    source = inspect.getsource(runguard)
    assert "os.environ" not in source and "expanduser" not in source and "getenv" not in source
    # the class constant is the module constant unless a test moved it (conftest moves it for every test)
    assert RunGuard.REGISTRY_DIR != runguard.RUN_REGISTRY_DIR  # conftest: never the host folder in a test
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    g = v13.g615(str(tmp_path / "a" / "g.db"), run_id="same")
    # another shell: another HOME and the v14 variable set. v14 opened a second registry there.
    monkeypatch.setenv("HOME", str(tmp_path / "other-home"))
    monkeypatch.setenv("ROA_RUN_REGISTRY_DIR", str(tmp_path / "other-registry"))
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        v13.g615(str(tmp_path / "b" / "g.db"), run_id="same")
    assert not (tmp_path / "b" / "g.db").exists()
    assert not (tmp_path / "other-home").exists() and not (tmp_path / "other-registry").exists()
    assert os.listdir(RunGuard.REGISTRY_DIR) == [RunGuard._registry_name("same")]
    g.close()


@pytest.mark.parametrize("mode", [0o755, 0o750, 0o770, 0o701, 0o500, 0o1700])
def test_v15_d1_an_existing_folder_with_another_mode_is_refused(tmp_path, monkeypatch, mode):
    folder = tmp_path / "reg"
    folder.mkdir()
    os.chmod(folder, mode)
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", str(folder))
    with pytest.raises(RunStateInUse, match="mode 0700"):
        v13.g615(str(tmp_path / "g.db"), run_id="r")
    assert not (tmp_path / "g.db").exists()  # refused before any file of a fresh guard is made
    os.chmod(folder, 0o700)
    v13.g615(str(tmp_path / "g.db"), run_id="r").close()


def test_v15_d1_a_folder_of_another_account_a_link_a_file_or_a_loose_path_is_refused(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    os.chmod(real, 0o700)
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", str(real))
    uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    with pytest.raises(RunStateInUse, match="another account"):
        v13.g615(str(tmp_path / "g.db"), run_id="r")
    monkeypatch.setattr(os, "geteuid", lambda: uid)
    os.symlink(real, tmp_path / "link")
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", str(tmp_path / "link"))
    with pytest.raises(RunStateInUse, match="no link on the way"):
        v13.g615(str(tmp_path / "g.db"), run_id="r")
    os.symlink(tmp_path, tmp_path / "up")  # a link higher up on the way
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", str(tmp_path / "up" / "real"))
    with pytest.raises(RunStateInUse, match="no link on the way"):
        v13.g615(str(tmp_path / "g.db"), run_id="r")
    (tmp_path / "file").write_text("x")
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", str(tmp_path / "file"))
    with pytest.raises(RunStateInUse, match="plain folder"):
        v13.g615(str(tmp_path / "g.db"), run_id="r")
    for loose in ("relative/reg", str(tmp_path / "x" / ".." / "real"), str(real) + "/", "", None):
        monkeypatch.setattr(RunGuard, "REGISTRY_DIR", loose)
        with pytest.raises(RunStateInUse, match="one fixed absolute path"):
            v13.g615(str(tmp_path / "g.db"), run_id="r")
    assert not (tmp_path / "g.db").exists() and os.listdir(real) == []


def test_v15_d1_a_missing_folder_is_made_0700_and_its_parent_is_synced(tmp_path, monkeypatch):
    folder = tmp_path / "var" / "lib" / "roa" / "run-registry"
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", str(folder))
    synced = []
    real_fsync = os.fsync

    def spy(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    made = []
    real_mkdir = os.mkdir

    def mkdir(path, mode=0o777, **kw):
        made.append((str(path), mode))
        return real_mkdir(path, mode, **kw)

    monkeypatch.setattr(os, "mkdir", mkdir)
    old = os.umask(0o027)
    try:
        g = v13.g615(str(tmp_path / "g.db"), run_id="r")
    finally:
        os.umask(old)
    monkeypatch.setattr(os, "mkdir", real_mkdir)
    assert made[-1] == (str(folder), 0o700)  # owner-only from its first instant, not only after a chmod
    assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o700
    # the name of EVERY folder this start made (var, lib, roa, run-registry), top down, then the new registry file's
    assert synced == [str(tmp_path), str(tmp_path / "var"), str(tmp_path / "var" / "lib"), str(folder.parent), str(folder)]
    del synced[:]
    v13.g615(str(tmp_path / "g2.db"), run_id="r2").close()
    assert synced == [str(folder)]  # nothing was made this time: only the new entry's folder
    g.close()
    # a umask that takes owner bits away: the folder the code made is still exactly 0700
    other = tmp_path / "odd-umask" / "run-registry"
    other.parent.mkdir()
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", str(other))
    old = os.umask(0o277)
    try:
        assert RunGuard.registry_dir() == str(other)
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.lstat(other).st_mode) == 0o700


def _fail_folder_sync(monkeypatch):
    real_fsync = os.fsync
    state = {"on": True, "refused": 0}

    def fsync(fd):
        if state["on"] and stat.S_ISDIR(os.fstat(fd).st_mode):
            state["refused"] += 1
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    return state


def test_v15_d1_a_failed_folder_sync_refuses_the_run_also_on_resume(tmp_path, monkeypatch):
    state = _fail_folder_sync(monkeypatch)
    path = str(tmp_path / "g.db")
    with pytest.raises(RunStateInUse, match="could not be synced to disk"):
        v13.g615(path, run_id="r")
    assert state["refused"] == 1
    with pytest.raises(RunStateInUse, match="could not be synced to disk"):  # the entry exists now: synced again
        v13.g615(path, run_id="r")
    assert state["refused"] == 2
    state["on"] = False
    g = v13.g615(path, run_id="r")  # the lease of the refused starts was given back; the same run resumes
    g.close()
    state["on"] = True
    with pytest.raises(RunStateInUse, match="could not be synced to disk"):
        v13.g615(path, run_id="r")
    # a guard without a run id has no registry entry and needs no folder
    v13.g615(str(tmp_path / "anon.db")).close()


def _guard_then_move_entry(tmp_path, where, *, change=None):
    """A guard file with run id 'old-run' whose registry entry lives where an OLDER version kept it."""
    path = tmp_path / "run" / "g.db"
    path.parent.mkdir(exist_ok=True)
    g = v13.g615(str(path), run_id="old-run")
    uid = g.guard_uid
    g.close()
    fixed = _entry("old-run")
    with open(fixed, encoding="utf-8") as handle:
        entry = json.load(handle)
    assert entry == {"run_id": "old-run", "guard_uid": uid, "state_path": os.path.realpath(str(path))}
    os.unlink(fixed)
    if where == "fixed":
        old = fixed
    elif where == "v13":
        old = path.parent / ("." + RunGuard._registry_name("old-run"))
    else:
        old = os.path.join(RunGuard.LEGACY_REGISTRY_DIRS[0], RunGuard._registry_name("old-run"))
    if change:
        entry.update(change)
    with open(old, "w", encoding="utf-8") as handle:
        json.dump(entry, handle, sort_keys=True)
    return str(path), str(old), entry


@pytest.mark.parametrize("where", ["v13", "v14"])
def test_v15_d1_an_old_entry_of_this_guard_file_is_carried_over(tmp_path, where):
    path, old, entry = _guard_then_move_entry(tmp_path, where)
    before = open(old, "rb").read()
    g = v13.g615(path, run_id="old-run")
    with open(_entry("old-run"), encoding="utf-8") as handle:
        assert json.load(handle) == entry
    assert open(old, "rb").read() == before  # read, never written
    assert [kind for kind, _ in g.events()].count("registry-carried-over") == 1
    g.close()
    g = v13.g615(path, run_id="old-run")  # the next start finds both: nothing is carried twice
    assert [kind for kind, _ in g.events()].count("registry-carried-over") == 1
    g.close()
    # and the run id is now refused everywhere else
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        v13.g615(str(tmp_path / "elsewhere.db"), run_id="old-run")


@pytest.mark.parametrize("where", ["v13", "v14", "fixed"])
@pytest.mark.parametrize("change", [{"guard_uid": "0" * 32}, {"state_path": "/somewhere/else/g.db"}, {"run_id": "x"},
                                    {"extra": 1}])
def test_v15_d1_an_old_entry_of_another_guard_file_refuses_the_run_id(tmp_path, where, change):
    """Also the fixed folder's own entry: the same path with another guard_uid is a REPLACED guard file."""
    path, old, entry = _guard_then_move_entry(tmp_path, where, change=change)
    before = open(old, "rb").read()
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        v13.g615(path, run_id="old-run")
    assert open(old, "rb").read() == before
    assert os.path.exists(_entry("old-run")) == (where == "fixed")  # nothing was carried over


def test_v15_d1_an_old_entry_refuses_a_fresh_guard_file_before_it_is_made(tmp_path):
    # v14 folder: the run id belongs to a guard file somewhere else on the host
    name = RunGuard._registry_name("taken")
    with open(os.path.join(RunGuard.LEGACY_REGISTRY_DIRS[0], name), "w", encoding="utf-8") as handle:
        json.dump({"run_id": "taken", "guard_uid": "a" * 32, "state_path": "/srv/old/g.db"}, handle)
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        v13.g615(str(tmp_path / "fresh.db"), run_id="taken")
    assert not (tmp_path / "fresh.db").exists() and os.listdir(RunGuard.REGISTRY_DIR) == []
    # v13: an entry beside the place of the fresh guard file whose guard file is gone
    name = RunGuard._registry_name("gone")
    (tmp_path / ("." + name)).write_text(json.dumps(
        {"run_id": "gone", "guard_uid": "b" * 32, "state_path": os.path.realpath(str(tmp_path / "g13.db"))}))
    with pytest.raises(RunStateInUse, match="one run id = one guard file"):
        v13.g615(str(tmp_path / "g13.db"), run_id="gone")
    assert not (tmp_path / "g13.db").exists()
    v13.g615(str(tmp_path / "g13.db"), run_id="free").close()  # another run id is free


@pytest.mark.parametrize("where", ["fixed", "v13", "v14"])
@pytest.mark.parametrize("shape", ["not-json", "empty", "link", "folder"])
def test_v15_d1_an_entry_that_cannot_be_read_as_a_plain_file_is_for_a_person(tmp_path, where, shape):
    name = RunGuard._registry_name("r")
    path = tmp_path / "g.db"
    spot = {"fixed": os.path.join(RunGuard.REGISTRY_DIR, name), "v13": str(tmp_path / ("." + name)),
            "v14": os.path.join(RunGuard.LEGACY_REGISTRY_DIRS[0], name)}[where]
    good = json.dumps({"run_id": "r", "guard_uid": "c" * 32, "state_path": os.path.realpath(str(path))})
    if shape == "not-json":
        open(spot, "w").write("{")
    elif shape == "empty":
        open(spot, "w").close()
    elif shape == "link":  # a link to a well-formed entry is still not a plain file
        (tmp_path / "target").write_text(good)
        os.symlink(tmp_path / "target", spot)
    else:
        os.mkdir(spot)
    for _ in range(3):
        with pytest.raises(RunStateInUse, match="unreadable: a person must review"):
            v13.g615(str(path), run_id="r")
    assert not path.exists()
    assert _descriptors_on(spot) == 0  # a refused entry (also a folder) leaves no descriptor open on it


def test_v15_d1_the_v14_default_folder_comes_from_the_account_database_not_from_home(tmp_path, monkeypatch):
    import pwd

    monkeypatch.setattr(RunGuard, "LEGACY_REGISTRY_DIRS", None)
    monkeypatch.setenv("HOME", str(tmp_path / "typed-home"))
    paths = RunGuard._legacy_registry_paths(str(tmp_path / "g.db"), "r")
    name = RunGuard._registry_name("r")
    assert paths == [str(tmp_path / ("." + name)),
                     os.path.join(pwd.getpwuid(os.geteuid()).pw_dir, ".roa", "run-registry", name)]
    # the fixed folder is never listed as its own older version
    monkeypatch.setattr(RunGuard, "LEGACY_REGISTRY_DIRS", (RunGuard.REGISTRY_DIR, str(tmp_path / "v14")))
    assert RunGuard._legacy_registry_paths(str(tmp_path / "g.db"), "r") == [str(tmp_path / ("." + name)),
                                                                             str(tmp_path / "v14" / name)]


# ================================================================ E1: the cached input price

def _tier(family_id, tier, **change):
    def mutate(raw):
        for fam in raw["families"]:
            if fam["family_id"] == family_id:
                fam["tiers"][tier].update(change)
    return mutate


def test_v15_e1_a_cached_price_above_the_plain_price_is_refused_at_load():
    with pytest.raises(ScheduleError, match="cached input price may not be above price_in"):
        make_schedule(mutate=_tier("deepseek", "S", price_in="0.50", price_cache_in="0.500001"))
    with pytest.raises(ScheduleError, match="cached input price may not be above price_in"):
        make_schedule(mutate=_tier("deepseek", "A", price_in="0", price_cache_in="0.01"))
    with pytest.raises(ScheduleError, match="a cached input price needs price_in"):
        make_schedule(mutate=_tier("deepseek", "S", price_in=None, price_cache_in="0.01"))
    with pytest.raises(ScheduleError, match="write the price as a decimal string"):
        make_schedule(mutate=_tier("deepseek", "S", price_cache_in=0.01))
    same = make_schedule(mutate=_tier("deepseek", "S", price_in="0.50", price_cache_in="0.50")).get("deepseek").tiers["S"]
    assert same.price_cache_in == same.price_in == Decimal("0.50")  # equal is allowed
    none = make_schedule(mutate=_tier("deepseek", "S", price_cache_in=None)).get("deepseek").tiers["S"]
    assert none.price_cache_in is None


def test_v15_e1_the_shipped_schedule_has_no_cached_price_above_its_plain_price():
    seen = 0
    for family in load_schedule(None, {}).families:
        for spec in family.tiers.values():
            if spec.price_cache_in is not None:
                seen += 1
                assert spec.price_cache_in <= spec.price_in == families_mod.max_input_price(spec)
    assert seen >= 4


@pytest.mark.parametrize("cache", [None, "0.2", "2", "5"])
def test_v15_e1_the_reservation_counts_every_input_token_at_the_dearest_input_price(cache):
    """Also for a TierSpec built in code (no schedule file checked it): an honest bill inside the token bounds
    never exceeds the reservation, whatever share of the input the provider calls cached."""
    spec = TierSpec(tier="S", model_env="X", price_in=Decimal("2"), price_out=Decimal("10"),
                    price_cache_in=None if cache is None else Decimal(cache))
    dearest = max(Decimal("2"), Decimal(cache or "0"))
    assert families_mod.max_input_price(spec) == dearest
    worst = worst_case_microusd(spec, 1000, 200)
    assert worst == int((1000 + 64) * dearest + 200 * 10)
    for cached in (None, 0, 1, 500, 1064, 5000):
        assert cost_with_cache_microusd(spec, 1064, 200, cached) <= worst
    if cache == "5":  # the v14 hole: reserved at 2 per token, honestly billed at 5
        assert cost_with_cache_microusd(spec, 1064, 200, 1064) == 1064 * 5 + 2000 > (1000 + 64) * 2 + 2000


def _zai_row(**row):
    def mutate(raw):
        v10._sign_glm53(raw)
        for fam in raw["families"]:
            if fam["family_id"] == "zai":
                fam["model_prices"]["glm-5.3"].update(row)
    return mutate


def test_v15_e1_a_fallback_row_keeps_its_own_cached_price():
    zai = make_schedule(mutate=_zai_row(price_in="1.00", price_out="2.00", price_cache_in="0.10")).get("zai")
    assert zai.model_prices["glm-5.3"] == ModelPrice(Decimal("1.00"), Decimal("2.00"), "2026-11-23 test", Decimal("0.10"))
    spec = zai.price_for_model(zai.tiers["S"], "glm-5.3")
    assert (spec.price_in, spec.price_out, spec.price_cache_in) == (Decimal("1.00"), Decimal("2.00"), Decimal("0.10"))
    assert spec.tier == "S" and spec.model_env == zai.tiers["S"].model_env
    plain = make_schedule(mutate=lambda raw: (_zai_row()(raw), _tier("zai", "S", price_cache_in="0.01")(raw))).get("zai")
    assert plain.tiers["S"].price_cache_in == Decimal("0.01") and plain.model_prices["glm-5.3"].price_cache_in is None
    assert plain.price_for_model(plain.tiers["S"], "glm-5.3").price_cache_in is None  # never the TIER's cached price
    with pytest.raises(ScheduleError, match=r"model_prices\.glm-5\.3\.price_cache_in: the cached input price may not be above"):
        make_schedule(mutate=_zai_row(price_in="1.00", price_cache_in="1.01"))
    with pytest.raises(ScheduleError, match="unknown field"):
        make_schedule(mutate=_zai_row(price_cached="0.1"))


def test_v15_e1_a_cached_fallback_call_is_settled_at_the_rows_cached_price():
    schedule = make_schedule(mutate=_zai_row(price_in="1.00", price_out="2.00", price_cache_in="0.10"))
    env = dict(fake_env(schedule), ROA_JUDGE_ZAI_S_MODEL="glm-5.4")
    svc, stub, ledger = v10.build(env=env, schedule=schedule)

    def zai(model):
        if model == "glm-5.4":
            return ProviderError("http-status", billed_unknown=False, status=404,
                                 excerpt='{"error":{"code":"1211","message":"Model does not exist."}}')
        return {"mark": 0.8}

    stub.behaviour["zai"] = zai
    real_call = stub.call

    def call(family, spec, call_, environ):
        reply = real_call(family, spec, call_, environ)
        if family.family_id == "zai":
            reply = ProviderReply(text=reply.text, in_tokens=1000, out_tokens=50, model_reported=None, finish="stop",
                                  http_status=200, cached_in_tokens=600)
        return reply

    stub.call = call
    r = svc.judge(v10.item(v10._zai_s_item(svc)), v10.PULSE)
    seat = [s for s in r.seats if s.family_id == "zai"][0]
    ok = [a for a in seat.attempts if a.outcome == "ok"][0]
    assert ok.model == "glm-5.3"
    assert ok.cost_microusd == 400 * 1 + 60 + 50 * 2  # 400 plain x 1.00 + 600 cached x 0.10 + 50 out x 2.00


def test_v15_e1_the_per_call_limit_counts_a_fallback_row_at_its_dearest_input_price(monkeypatch):
    """validate_against_caps reserves a fallback row through worst_case_microusd: a row whose cached price were
    above its plain price (possible only for a row built in code) is measured at the cached price."""
    schedule = make_schedule(mutate=_zai_row(price_in="1.00", price_out="2.00", price_cache_in="0.10"))
    limits = schedule.limits
    zai = schedule.get("zai")
    dearest_tier = max(worst_case_microusd(spec, limits.max_prompt_bytes, limits.max_out_tokens)
                       for family in schedule.draw_pool() for spec in family.tiers.values() if spec.priced)
    caps = Caps(call_microusd=dearest_tier)
    validate_against_caps(schedule, caps)  # fits: the row is cheaper than the dearest tier
    row = ModelPrice(Decimal("1.00"), Decimal("2.00"), "2026-11-23 test", Decimal("900"))
    monkeypatch.setitem(zai.model_prices, "glm-5.3", row)
    with pytest.raises(ScheduleError, match="above the per-call limit"):
        validate_against_caps(schedule, caps)


# ================================================================ F1: exact phase ids

def _extra_phase(phase_id):
    def mutate(plan):
        extra = json.loads(json.dumps(plan["phases"][0]))
        extra["id"] = phase_id
        for index, item in enumerate(extra["items"]):
            item["item_id"] = f"syn:extra-{index}"
        plan["phases"].append(extra)
    return mutate


def test_v15_f1_p7b_is_the_only_optional_phase(tmp_path):
    assert run615_mod.OPTIONAL_PHASES == ("P7b",)
    assert run615_mod._PHASE_IDS == frozenset([f"P{n}" for n in range(1, 13)] + ["P7b"])
    path = v12._plan(tmp_path, _extra_phase("P7b"))
    plan = Runner615.load_phases(path, v12._sha(path))
    assert [p["id"] for p in plan["phases"]] == [f"P{n}" for n in range(1, 13)] + ["P7b"]


@pytest.mark.parametrize("phase_id", [f"P{n}b" for n in range(1, 13) if n != 7])
def test_v15_f1_every_other_b_phase_is_refused(tmp_path, phase_id):
    """v14's pattern ^P(?:[1-9]|1[0-2])b?$ let all of them through."""
    path = v12._plan(tmp_path, _extra_phase(phase_id))
    with pytest.raises(RunnerRefused, match=r"phase ids are P1\.\.P12 \(optionally P7b\), each once"):
        Runner615.load_phases(path, v12._sha(path))


@pytest.mark.parametrize("phase_id", ["P7b\n", "P7\n", ["P7b"], {"id": "P7b"}])
def test_v15_f1_a_line_end_or_an_id_that_is_no_text_is_refused_not_crashed(tmp_path, phase_id):
    """v14: 'P7b' + a line end passed the pattern ($ matches before a last line end); a list or an object as
    an id crashed with TypeError (the repeat check ran first) instead of a refusal."""
    path = v12._plan(tmp_path, _extra_phase(phase_id))
    with pytest.raises(RunnerRefused, match="phase ids are P1..P12"):
        Runner615.load_phases(path, v12._sha(path))


@pytest.mark.parametrize("phase_id", ["P0", "P13", "p7b", "P7B", "P7bb", "P07", "P7b ", " P7b", "P7", "", 7, None, True])
def test_v15_keep_f1_an_id_outside_the_set_or_a_repeat_is_refused(tmp_path, phase_id):
    path = v12._plan(tmp_path, _extra_phase(phase_id))  # "P7" is a repeat of a required phase
    with pytest.raises(RunnerRefused, match="phase ids are P1..P12"):
        Runner615.load_phases(path, v12._sha(path))


# ================================================================ F2: a market pulse needs a verifier's word

PULSE = v12.v10.PULSE  # the made-up round 1000 the fixture plans name (the helpers' test verifier knows only it)


def test_v15_f2_no_verifier_can_be_built_today_and_without_one_a_pulse_is_refused():
    # v15r2 (audit V15 M1; the first line CHANGED by design): the key is pinned now and the BLS check is wired, but
    # no verifier is built on a host without the BLS library - which is every test's host (tests/conftest.py)
    assert drand_mod.QUICKNET_PUBLIC_KEY_HEX is None or drand_mod._py_ecc_backend() is None
    assert drand_mod.default_pulse_verifier() is None
    assert run615_mod._pulse_verifier() is None  # production: nothing vouches for a typed pulse
    source = inspect.getsource(run615_mod._pulse_verifier)
    assert "return default_pulse_verifier()" in source and "environ" not in source.split('"""')[2]
    assert "pulse_verifier" not in inspect.signature(Runner615.__init__).parameters  # no argument supplies one
    with pytest.raises(DrandError, match="no drand signature verifier is installed"):
        drand_mod.require_authentic(PULSE, None)
    with pytest.raises(DrandError, match="no drand signature verifier is installed"):
        drand_mod.require_authentic(PULSE, drand_mod.default_pulse_verifier())


def test_v15_f2_only_the_answer_true_for_the_quicknet_chain_vouches():
    seen = []

    def yes(pulse, chain_hash):
        seen.append((pulse, chain_hash))
        return True

    assert drand_mod.require_authentic(PULSE, yes) is None
    assert seen == [(PULSE, QUICKNET_CHAIN_HASH)]
    for answer in (False, None, 1, "yes", [True], object()):
        with pytest.raises(DrandError, match="does not vouch for this pulse"):
            drand_mod.require_authentic(PULSE, lambda pulse, chain_hash, a=answer: a)

    def broken(pulse, chain_hash):
        raise ValueError("library error with details that are not repeated")

    with pytest.raises(DrandError, match=r"verifier failed \(ValueError\): the pulse is not vouched for$"):
        drand_mod.require_authentic(PULSE, broken)
    del seen[:]
    for other in ("0" * 64, QUICKNET_CHAIN_HASH.upper(), "", None):
        with pytest.raises(DrandError, match="only a drand quicknet pulse"):
            drand_mod.require_authentic(PULSE, yes, other)
    for no_pulse in ({"round": 1000, "signature": PULSE.signature.hex()}, (1000, PULSE.signature), None):
        with pytest.raises(DrandError, match="only a drand pulse"):
            drand_mod.require_authentic(no_pulse, yes)
    assert seen == []  # another chain or a thing that is no pulse never reaches the verifier


def _no_market_rows(plan):
    plan["phases"][4]["items"].pop()
    plan["market_jobs"] = {}


def test_v15_f2_a_plan_with_a_market_row_is_refused_before_p0_when_nothing_vouches(tmp_path):
    r, stub = v12._runner12(tmp_path, pulse_verifier="production")
    assert r._pulse_verifier is None
    path = v12._plan(tmp_path)
    out = tmp_path / "o.jsonl"
    with pytest.raises(RunnerRefused, match="phase P5: market job job-x: no drand signature verifier is installed"):
        r.preflight(path, v12._sha(path))
    assert r.guard.pin("phases_sha256") is None  # a plan that cannot run is not pinned
    with pytest.raises(RunnerRefused, match="phase P5: market job job-x: no drand signature verifier is installed"):
        r.run(path, str(out), v12._sha(path))
    assert stub.calls == [] and not out.exists() and r.guard.billed() == 0 and r.guard.aborted is None
    assert r.guard.pin("phases_sha256") is None
    # synthetic fixtures stay synthetic: the same runner takes a plan without a market row
    (tmp_path / "syn").mkdir()
    path = v12._plan(tmp_path / "syn", _no_market_rows)
    summary = r.run(path, str(out), v12._sha(path))
    assert summary["stopped"] is None and stub.calls and r.guard.pin("phases_sha256") == v12._sha(path)
    r.close()


def test_v15_f2_the_verifier_is_asked_about_the_markets_posted_round_and_the_named_signature(tmp_path):
    seen = []

    def spy(pulse, chain_hash):
        seen.append((pulse, chain_hash))
        return pulse == PULSE

    r, stub = v12._runner12(tmp_path, pulse_verifier=spy)
    path = v12._plan(tmp_path)
    r.preflight(path, v12._sha(path))
    assert seen == [(PULSE, QUICKNET_CHAIN_HASH)]  # once: the one market row; no synthetic item is asked about
    assert r.guard.pin("phases_sha256") == v12._sha(path)
    r.close()


@pytest.mark.parametrize("case", ["another-signature", "another-round"])
def test_v15_f2_a_market_pulse_the_verifier_does_not_know_is_refused_before_p0(tmp_path, case):
    def mutate(plan):
        if case == "another-signature":  # 48 bytes of the right shape that drand never published for round 1000
            plan["phases"][4]["items"][-1]["pulse_signature_hex"] = v12.v10.pulse(1001).signature.hex()
        else:  # the market posted another round than the one this signature belongs to
            plan["market_jobs"]["job-x"]["drand_round"] = 1001

    r, stub = v12._runner12(tmp_path)  # the helpers' verifier: vouches for the fixture pulse only
    path = v12._plan(tmp_path, mutate)
    out = tmp_path / "o.jsonl"
    with pytest.raises(RunnerRefused, match="phase P5: market job job-x: the drand signature verifier does not vouch"):
        r.preflight(path, v12._sha(path))
    with pytest.raises(RunnerRefused, match="phase P5: market job job-x: the drand signature verifier does not vouch"):
        r.run(path, str(out), v12._sha(path))
    assert stub.calls == [] and not out.exists() and r.guard.pin("phases_sha256") is None
    r.close()


def test_v15_f2_a_market_item_is_checked_again_right_before_it_would_be_judged(tmp_path):
    r, stub = v12._runner12(tmp_path)
    plan = Runner615.load_phases(v12._plan(tmp_path), v12._sha(v12._plan(tmp_path)))
    market = run615_mod._PostedMarket(plan["market_jobs"])
    raw = plan["phases"][4]["items"][-1]
    assert raw["item_id"] == "job-x"
    r._pulse_verifier = None  # as if run() had not checked
    status, record, _ = r._run_item(raw, "P5", "main", market, [])
    assert status == "refused-before-judging" and record["error"] == "DrandError"
    assert "no drand signature verifier is installed" in record["detail"] and stub.calls == []
    r._pulse_verifier = lambda pulse, chain_hash: False
    status, record, _ = r._run_item(raw, "P5", "main", market, [])
    assert status == "refused-before-judging" and "does not vouch" in record["detail"] and stub.calls == []
    # a synthetic item needs no verifier
    status, _, _ = r._run_item(plan["phases"][0]["items"][0], "P1", "main", market, [])
    assert status != "refused-before-judging" and stub.calls
    r.close()


# ================================================================ G1: P0 and a missing usage count

def _p0_with_usage(tmp_path, in_tokens, out_tokens):
    r, stub = v12._runner12(tmp_path)

    def call(family, spec, call_, environ):
        return ProviderReply(text="{}", in_tokens=in_tokens, out_tokens=out_tokens, model_reported=None, finish="stop",
                             http_status=200)

    stub.call = call
    r.canary(["kimi"])
    worst, booked = r.guard._db.execute("SELECT worst_microusd, booked_microusd FROM calls WHERE kind = 'p0'").fetchone()
    aborted = r.guard.aborted
    r.close()
    return worst, booked, aborted


def test_v15_g1_p0_latches_on_an_overlong_output_also_when_the_input_count_is_missing(tmp_path):
    from roa.judges import canary

    worst, booked, aborted = _p0_with_usage(tmp_path, None, canary.MIN_OUT_TOKENS + 1)
    assert aborted and "bound broken" in aborted  # v14: booked, but the run went on
    assert booked == 2 * worst  # and still booked at the counted share: the bill is not known


@pytest.mark.parametrize("in_tokens, out_delta, latched, counted", [
    (None, 0, False, True),      # output exactly at the limit, input missing: counted share, no latch
    (100, None, False, True),    # output count missing: counted share, no latch
    (None, None, False, True),   # nothing reported
    (100, 1, True, False),       # both reported, output above the limit: latch (v14)
    (100, 0, False, False),      # both reported, inside the limit: the actual bill
])
def test_v15_keep_g1_p0_usage_cases_that_did_not_change(tmp_path, in_tokens, out_delta, latched, counted):
    from roa.judges import canary

    out_tokens = None if out_delta is None else canary.MIN_OUT_TOKENS + out_delta
    worst, booked, aborted = _p0_with_usage(tmp_path, in_tokens, out_tokens)
    assert bool(aborted) is latched and (aborted is None or "bound broken" in aborted)
    assert (booked == 2 * worst) is counted and 0 < booked <= 2 * worst


# ================================================================ G2: what the docstrings promise

def _flat(text):
    return " ".join(text.split())


def test_v15_g2_the_ledgers_dispatch_gate_says_run_aborted_not_cap_exceeded():
    doc = _flat(SpendLedger.start.__doc__)
    assert "CapExceeded ('run-aborted') is raised" not in doc  # the v13 text, wrong since v14
    assert "RunAborted is raised again" in doc and "is NOT a CapExceeded" in doc
    assert "RunAborted" in _flat(SpendLedger.reserve.__doc__)


def test_v15_g2_run_aborted_names_every_kind_the_guard_raises():
    source = inspect.getsource(runguard)
    kinds = set(re.findall(r'RunAborted\("([a-z-]+)"', source)) | set(re.findall(r'denied = \("([a-z-]+)"', source))
    assert kinds == {"run-aborted", "run-hard-cap", "run-max-bill", "unbounded-call"}
    for kind in kinds:
        assert kind in RunAborted.__doc__, kind
    assert "not a budget.CapExceeded" in _flat(RunAborted.__doc__)


def test_v15_keep_g2_a_latched_guard_at_the_dispatch_gate_is_run_aborted_and_frees_the_call(tmp_path):
    g = v13.g615(str(tmp_path / "g.db"), run_id="g2")
    led = SpendLedger(str(tmp_path / "l.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led, "MAIN")
    led.guard = g
    call_id = led.reserve(item_id="i", family_id="kimi", tier="A", paid=True, worst_microusd=1000, est_in_tokens=1,
                          max_out_tokens=1, reserve_ok=True)
    g.abort("operator stop")
    with pytest.raises(RunAborted) as stopped:
        led.start(call_id)
    assert not isinstance(stopped.value, CapExceeded) and stopped.value.kind == "run-aborted"
    assert led.open_call_ids() == [] and led.spent_total() == 0 and g.billed() == 0  # released: it costs nothing
    led.close()
    g.close()


# ================================================================ G4: the gate is a re-check, not an atomic step

def test_v15_g4_the_wording_says_last_re_check_and_claims_no_atomic_send():
    for doc in (RunGuard.recheck.__doc__, runguard.__doc__):
        flat = _flat(doc)
        assert "not an atomic step with" in flat and "re-check" in flat.lower()
    assert "last step before the HTTP send" not in _flat(runguard.__doc__)
    assert "the LAST step before the request bytes leave" not in _flat(RunGuard.recheck.__doc__)
    assert "Socket-level atomicity is not claimed" in _flat(runguard.__doc__)
    assert "RE-CHECK" in SpendLedger.recheck.__doc__ and "not an atomic step" in _flat(SpendLedger.recheck.__doc__)
    call_source = inspect.getsource(adapters_mod.JudgeCall)
    assert "LAST RE-CHECK" in call_source and "not an atomic step" in call_source and "as the LAST step" not in call_source
    assert "not an atomic step" in inspect.getsource(adapters_mod._HttpAdapter._post)


def test_v15_keep_g4_a_latch_set_after_the_re_check_does_not_stop_that_one_request():
    """The boundary the wording states: the latch is set while the request is on its way (inside the transport,
    after the gate returned). The request is not un-sent; it stays counted; the NEXT call is refused."""
    httpx = pytest.importorskip("httpx")
    g = v13.g615()
    sent = []

    def handler(request):
        sent.append(request)
        g.abort("latched while the request was on its way")
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False, trust_env=False)
    g.reserve("c1", 1000)
    g.start("c1")
    schedule = make_schedule()
    family = next(f for f in schedule.families if f.enabled and not f.is_local and f.adapter == "openai_compatible")
    reply = OpenAICompatibleAdapter(client).call(family, family.tier_for("A"),
                                                 JudgeCall(system="s", user="u", max_out_tokens=10, gate=lambda: g.recheck("c1")),
                                                 fake_env(schedule))
    assert len(sent) == 1 and reply.out_tokens == 1 and g.aborted
    g.settle("c1", 5)
    assert g.billed() == 5
    with pytest.raises(RunAborted):
        g.reserve("c2", 1000)


# ================================================================ G3: key files and the HTTP client

def _keys(tmp_path, mutate=None):
    def both(raw):
        v10._with_key_files(raw)
        if mutate:
            mutate(raw)

    schedule = make_schedule(mutate=both)
    folder = v10._key_dir(tmp_path, schedule)
    return schedule, folder, {keyfiles.KEYS_DIR_ENV: folder}


def _no_auth(family_id, key_file=True):
    def mutate(raw):
        for fam in raw["families"]:
            if fam["family_id"] == family_id:
                fam["auth_scheme"] = "none"
                if not key_file:
                    fam.pop("key_file", None)
    return mutate


def test_v15_g3_an_outside_family_without_an_auth_scheme_is_not_exempt(tmp_path):
    schedule, folder, env = _keys(tmp_path, _no_auth("deepseek", key_file=False))
    family = schedule.get("deepseek")
    assert family.auth_scheme == "none" and family.enabled and not family.is_local
    assert keyfiles.roa_keys_only_preflight(schedule, env) == ["no-key-file:deepseek"]  # v14: [] (skipped)
    assert keyfiles.key_file_problems(schedule, folder) == ["no-key-file:deepseek"]
    (tmp_path / "b").mkdir()
    schedule, folder, env = _keys(tmp_path / "b", _no_auth("deepseek"))
    assert keyfiles.roa_keys_only_preflight(schedule, env) == []
    os.chmod(os.path.join(folder, "deepseek-judge.env"), 0o644)  # its key file is checked like every other one
    assert keyfiles.roa_keys_only_preflight(schedule, env) == ["key-file-mode-not-600:deepseek-judge.env"]


@pytest.mark.parametrize("mode", [0o700, 0o500, 0o4600, 0o2600, 0o4400])
def test_v15_g3_a_key_file_mode_is_exactly_0600_or_0400(tmp_path, mode):
    """v14 looked at the group/other bits only: owner-execute and the set-id bits passed."""
    schedule, folder, env = _keys(tmp_path)
    name = "kimi-judge.env"
    os.chmod(os.path.join(folder, name), mode)
    assert stat.S_IMODE(os.stat(os.path.join(folder, name)).st_mode) == mode
    assert keyfiles.roa_keys_only_preflight(schedule, env) == [f"key-file-mode-not-600:{name}"]
    with pytest.raises(keyfiles.KeyFileError, match="must be readable by its owner only"):
        keyfiles.read_env_file(os.path.join(folder, name))
    with pytest.raises(keyfiles.KeyFileError, match="must be readable by its owner only"):
        keyfiles.environ_with_key_files(schedule, env, roa_keys_only=True, models_values={})


@pytest.mark.parametrize("mode, ok", [(0o600, True), (0o400, True), (0o640, False), (0o604, False), (0o644, False), (0o660, False)])
def test_v15_keep_g3_owner_only_modes_pass_and_group_or_other_bits_do_not(tmp_path, mode, ok):
    schedule, folder, env = _keys(tmp_path)
    name = "kimi-judge.env"
    os.chmod(os.path.join(folder, name), mode)
    assert keyfiles.roa_keys_only_preflight(schedule, env) == ([] if ok else [f"key-file-mode-not-600:{name}"])
    if ok:
        assert keyfiles.read_env_file(os.path.join(folder, name))


def test_v15_g3_a_key_file_of_another_account_is_refused(tmp_path, monkeypatch):
    schedule, folder, env = _keys(tmp_path)
    assert keyfiles.KEY_FILE_MODES == (0o600, 0o400)
    uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    problems = keyfiles.roa_keys_only_preflight(schedule, env)
    names = sorted({f.key_file for f in schedule.families if f.enabled and not f.is_local})
    assert problems == [f"key-file-owner:{name}" for name in names]
    with pytest.raises(keyfiles.KeyFileError, match="kimi-judge.env must belong to the account that runs the judges"):
        keyfiles.read_env_file(os.path.join(folder, "kimi-judge.env"))


def _swap_after_the_first_look(monkeypatch, path, swap):
    """Run swap() right after the code's FIRST look at the key file: v14's stat by name, v15's fstat on the open
    file. Whatever the code reads after that look is what a change in that window would give it."""
    state = {"done": False}
    real_stat, real_fstat = os.stat, os.fstat

    def fire():
        if not state["done"]:
            state["done"] = True
            swap()

    def stat_(target, *args, **kw):
        result = real_stat(target, *args, **kw)
        if not isinstance(target, int) and os.fspath(target) == str(path):
            fire()
        return result

    def fstat_(fd):
        result = real_fstat(fd)
        try:
            mine = not state["done"] and os.readlink(f"/proc/self/fd/{fd}") == str(path)
        except OSError:
            mine = False  # a descriptor of something else, closed meanwhile: not the key file
        if mine:
            fire()
        return result

    monkeypatch.setattr(os, "stat", stat_)
    monkeypatch.setattr(os, "fstat", fstat_)
    return state


def test_v15_g3_what_was_checked_is_what_is_read(tmp_path, monkeypatch):
    """v14: stat by name, then read by name. A file put in place between the two was read without any check."""
    path = tmp_path / "one.env"
    path.write_text("ROA_JUDGE_TEST_NAME=checked\n")
    os.chmod(path, 0o600)
    loose = tmp_path / "loose.env"
    loose.write_text("ROA_JUDGE_TEST_NAME=swapped\n")
    os.chmod(loose, 0o644)  # a file that would never pass the check
    state = _swap_after_the_first_look(monkeypatch, path, lambda: os.replace(loose, path))
    values = keyfiles.read_env_file(path)
    assert state["done"] and values == {"ROA_JUDGE_TEST_NAME": "checked"}
    monkeypatch.undo()
    with pytest.raises(keyfiles.KeyFileError, match="owner only"):  # the file that is there now is refused on its own
        keyfiles.read_env_file(path)


def _swap_at_the_open(monkeypatch, path, swap, when):
    """Run swap() once, right before or right after the key file at path is opened."""
    state = {"done": False}
    real_open = os.open

    def open_(target, flags, *args, **kw):
        mine = not state["done"] and not isinstance(target, int) and os.fspath(target) == str(path)
        if mine and when == "before":
            state["done"] = True
            swap()
        fd = real_open(target, flags, *args, **kw)
        if mine and when == "after":
            state["done"] = True
            swap()
        return fd

    monkeypatch.setattr(os, "open", open_)
    return state


def test_v15_g3_the_open_file_is_the_one_that_is_checked_not_the_name(tmp_path, monkeypatch):
    """A loose file is opened; a well-kept file is put under the name right after. A check by name would pass
    on the new file while the loose one is read."""
    path = tmp_path / "one.env"
    path.write_text("ROA_JUDGE_TEST_NAME=loose\n")
    os.chmod(path, 0o644)
    good = tmp_path / "good.env"
    good.write_text("ROA_JUDGE_TEST_NAME=good\n")
    os.chmod(good, 0o600)
    state = _swap_at_the_open(monkeypatch, path, lambda: os.replace(good, path), "after")
    with pytest.raises(keyfiles.KeyFileError, match="one.env must be readable by its owner only"):
        keyfiles.read_env_file(path)
    assert state["done"]
    monkeypatch.undo()
    assert keyfiles.read_env_file(path) == {"ROA_JUDGE_TEST_NAME": "good"}


def test_v15_g3_the_preflight_checks_the_file_it_opened_against_the_folder(tmp_path, monkeypatch):
    """The name passes the look by name (inside the folder); right before the open it is pointed outside."""
    schedule, folder, env = _keys(tmp_path)
    inside = os.path.join(folder, "kimi-judge.env")
    outside = tmp_path / "outside.env"
    outside.write_text(open(inside).read())
    os.chmod(outside, 0o600)

    def point_outside():
        os.unlink(inside)
        os.symlink(str(outside), inside)

    state = _swap_at_the_open(monkeypatch, inside, point_outside, "before")
    assert keyfiles.key_file_problems(schedule, folder) == ["key-file-outside-folder:kimi"]
    assert state["done"]


def test_v15_keep_g3_without_roa_keys_only_a_key_file_may_still_be_a_link_to_another_folder(tmp_path):
    schedule, folder, env = _keys(tmp_path)
    inside = os.path.join(folder, "kimi-judge.env")
    outside = tmp_path / "shared.env"
    os.replace(inside, outside)
    os.symlink(str(outside), inside)
    merged = keyfiles.environ_with_key_files(schedule, env, models_values={})  # not a ROA-keys-only run (v14 rule)
    assert merged.get(schedule.get("kimi").api_key_env)


def test_v15_g3_the_read_of_a_roa_keys_only_run_is_confined_to_the_key_folder(tmp_path, monkeypatch):
    schedule, folder, env = _keys(tmp_path)
    name = "kimi-judge.env"
    inside = os.path.join(folder, name)
    assert keyfiles.roa_keys_only_preflight(schedule, env) == []
    # after the preflight looked, the name is pointed at a well-formed file OUTSIDE the folder
    outside = tmp_path / "outside.env"
    outside.write_text(open(inside).read())
    os.chmod(outside, 0o600)
    os.replace(inside, str(tmp_path / "moved.env"))
    os.symlink(str(outside), inside)
    with pytest.raises(keyfiles.KeyFileError, match="kimi-judge.env is not a file inside the key folder"):
        keyfiles.environ_with_key_files(schedule, env, roa_keys_only=True, models_values={})
    with pytest.raises(keyfiles.KeyFileError, match="is not a file inside the key folder"):
        keyfiles.read_env_file(inside, confined_to=folder)
    # the name is moved to ANOTHER file (inside the folder) after the open: the open file is no longer the
    # one the name leads to, so it is not taken
    os.unlink(inside)
    os.replace(str(tmp_path / "moved.env"), inside)
    other = os.path.join(folder, "spare.env")
    with open(other, "w") as handle:
        handle.write(open(inside).read())
    os.chmod(other, 0o600)
    state = _swap_after_the_first_look(monkeypatch, inside, lambda: os.replace(other, inside))
    with pytest.raises(keyfiles.KeyFileError, match="is not a file inside the key folder"):
        keyfiles.read_env_file(inside, confined_to=folder)
    assert state["done"]
    monkeypatch.undo()
    assert keyfiles.read_env_file(inside, confined_to=folder)  # at rest the file is fine


def test_v15_keep_g3_a_link_inside_the_folder_and_a_plain_read_still_work(tmp_path):
    schedule, folder, env = _keys(tmp_path)
    inside = os.path.join(folder, "kimi-judge.env")
    os.replace(inside, os.path.join(folder, "real.env"))
    os.symlink(os.path.join(folder, "real.env"), inside)  # a link whose target is inside the folder (v14 rule)
    assert keyfiles.roa_keys_only_preflight(schedule, env) == []
    merged = keyfiles.environ_with_key_files(schedule, env, roa_keys_only=True, models_values={})
    assert merged.get(schedule.get("kimi").api_key_env)
    outside = tmp_path / "elsewhere.env"
    outside.write_text("ROA_JUDGE_TEST_NAME=v\n")
    os.chmod(outside, 0o600)
    assert keyfiles.read_env_file(outside) == {"ROA_JUDGE_TEST_NAME": "v"}  # no folder named: no confinement
    with pytest.raises(keyfiles.KeyFileError, match="no key file at missing.env"):
        keyfiles.read_env_file(tmp_path / "missing.env")
    with pytest.raises(keyfiles.KeyFileError, match="keys is not a regular file"):
        keyfiles.read_env_file(folder)


def _builder_args(tmp_path):
    schedule = make_schedule(mutate=v10._with_key_files)
    keys = v10._key_dir(tmp_path, schedule)
    g = v13.g615(str(tmp_path / "g.db"), run_id="g3-client")
    led = SpendLedger(str(tmp_path / "l.db"), caps=Caps(month_microusd=9 * MICRO, day_microusd=9 * MICRO))
    g.attach(led, "MAIN")
    led.guard = g
    models = {k: v for k, v in fake_env(schedule).items() if "MODEL" in k or k.endswith("_BASE_URL")}
    blob = json.dumps({"schema": keyfiles.MODELS_SCHEMA, "values": models}, sort_keys=True).encode("utf-8")
    return schedule, led, dict(key_dir=keys, base_environ={}, models_bytes=blob, models_sha256=hashlib.sha256(blob).hexdigest())


def _odd_clients(httpx):
    class Sub(httpx.Client):
        pass

    class OwnTransport(httpx.BaseTransport):
        def handle_request(self, request):
            return httpx.Response(200)

    class SubMock(httpx.MockTransport):
        pass

    plain = dict(follow_redirects=False, trust_env=False)
    answer = lambda request: httpx.Response(200)  # noqa: E731
    return {
        "not-a-plain-httpx-client": lambda: Sub(**plain),
        "mounts": lambda: httpx.Client(mounts={"https://": httpx.MockTransport(answer)}, **plain),
        "mounts ": lambda: httpx.Client(proxy="http://127.0.0.1:9", **plain),
        "transport-type": lambda: httpx.Client(transport=OwnTransport(), **plain),
        "transport-type ": lambda: httpx.Client(transport=SubMock(answer), **plain),
        "transport-proxy": lambda: httpx.Client(transport=httpx.HTTPTransport(proxy="http://127.0.0.1:9"), **plain),
        "transport-socket": lambda: httpx.Client(transport=httpx.HTTPTransport(uds="/nonexistent/judge.sock"), **plain),
        "transport-socket ": lambda: httpx.Client(transport=httpx.HTTPTransport(local_address="127.0.0.1"), **plain),
        "transport-certificates-not-checked": lambda: httpx.Client(verify=False, **plain),
    }


def test_v15_g3_the_builder_takes_only_a_plain_client_over_the_librarys_own_transport(tmp_path):
    """v14 looked at two flags (trust_env, follow_redirects): each of these clients has both right."""
    httpx = pytest.importorskip("httpx")
    schedule, led, args = _builder_args(tmp_path)
    for name, make in _odd_clients(httpx).items():
        client = make()
        assert client.trust_env is False and client.follow_redirects is False
        assert service_mod.http_client_problems(client) == [name.strip()], name
        with pytest.raises(ValueError, match=r"plain httpx.Client over the library's own transport \(names only\): " + name.strip()):
            JudgeService.roa_keys_only_service(schedule, led, http_client=client, **args)
    assert service_mod.http_client_problems(object()) == ["not-a-plain-httpx-client"]
    assert service_mod.http_client_problems(None) == ["not-a-plain-httpx-client"]
    # nothing is found on a plain client, nor on the test double the gateway tests build
    from tests._ops_util import FakeProviders

    assert service_mod.http_client_problems(httpx.Client(follow_redirects=False, trust_env=False)) == []
    assert service_mod.http_client_problems(
        httpx.Client(transport=FakeProviders().transport, follow_redirects=False, trust_env=False)) == []
    # the stated limit: only the transport is checked; a client-wide hook is not looked at
    hooked = httpx.Client(event_hooks={"request": [lambda request: None]}, follow_redirects=False, trust_env=False)
    assert service_mod.http_client_problems(hooked) == [] and "event hooks" in service_mod.http_client_problems.__doc__
    both = httpx.Client(follow_redirects=True, trust_env=True)
    assert service_mod.http_client_problems(both)[:2] == ["trusts-ambient-env", "follows-redirects"]
    led.close()
    led.guard.close()


def test_v15_keep_g3_a_plain_client_and_the_test_double_are_taken(tmp_path):
    httpx = pytest.importorskip("httpx")
    from tests._ops_util import FakeProviders

    schedule, led, args = _builder_args(tmp_path)
    plain = httpx.Client(follow_redirects=False, trust_env=False)
    # exactly the client tests/test_judges_gateway.py builds for its verified service
    double = httpx.Client(transport=FakeProviders().transport, follow_redirects=False, trust_env=False)
    for client in (plain, double):
        svc = JudgeService.roa_keys_only_service(schedule, led, http_client=client, **args)
        assert svc.provenance["adapters"] == "trusted"
        assert all(adapter._client is client for adapter in svc._adapters.values())
    with pytest.raises(ValueError, match="ambient"):  # the v14 message for the two flags is kept
        JudgeService.roa_keys_only_service(schedule, led, http_client=httpx.Client(follow_redirects=True, trust_env=False), **args)
    led.close()
    led.guard.close()


def test_v15_g3_the_gateway_checks_each_adapters_client_the_same_way(tmp_path):
    httpx = pytest.importorskip("httpx")
    # needs the network library of the judging host (v15r2, audit V15 review L5: exc_type named, as test_judges_v12 does)
    gateway = pytest.importorskip("roa.judges.gateway", exc_type=ImportError)
    from tests._ops_util import FakeProviders

    schedule, led, args = _builder_args(tmp_path)
    client = httpx.Client(transport=FakeProviders().transport, follow_redirects=False, trust_env=False)
    svc = JudgeService.roa_keys_only_service(schedule, led, http_client=client, **args)
    gateway.verify_service(svc)  # the fixture's shape passes

    class OwnTransport(httpx.BaseTransport):
        def handle_request(self, request):
            return httpx.Response(200)

    kept, client._transport = client._transport, OwnTransport()  # changed after the builder looked
    with pytest.raises(ValueError, match="unverified judge service.*adapter-client-transport-type:anthropic"):
        gateway.verify_service(svc)
    client._transport = kept
    gateway.verify_service(svc)
    svc._adapters["gemini"]._client = httpx.Client(transport=httpx.HTTPTransport(proxy="http://127.0.0.1:9"),
                                                   follow_redirects=False, trust_env=False)
    with pytest.raises(ValueError, match="adapter-client-transport-proxy:gemini"):
        gateway.verify_service(svc)
    led.close()
    led.guard.close()


# ================================================================ G5: one appeal check, one text

def _appeal_refusal(tmp_path, how):
    w, M = v12._market(tmp_path, "CHECK_JUDGES" if how == "delivered" else "CHECK_BUYER")
    m = w.market
    if how == "in-review":
        m.dispute(w.dispute_record("bob", "job-1"))  # a buyer-checked job goes to the judges by a dispute
        assert m.status("job-1") == M.STATUS_REVIEW
    elif how == "accepted-by-the-poster":
        m.accept(w.acceptance("ann", "job-1"))
        assert m.status("job-1") == M.STATUS_ACCEPTED and m._jobs["job-1"].method == M.METHOD_BUYER
    else:
        assert m.status("job-1") == M.STATUS_DELIVERED
    before = (m.status("job-1"), len(m.journal()), json.dumps(m._job_lanes.get("job-1"), sort_keys=True))
    with pytest.raises(M.MarketError) as refused:
        m.mark_appeal("job-1")
    assert (m.status("job-1"), len(m.journal()), json.dumps(m._job_lanes.get("job-1"), sort_keys=True)) == before
    assert m._jobs["job-1"].appealed is False  # the one appeal is not consumed
    return str(refused.value), M


def test_v15_g5_mark_appeal_has_one_check_and_one_text_for_every_job_without_a_judges_verdict(tmp_path):
    texts = set()
    for how in ("delivered", "in-review", "accepted-by-the-poster"):
        (tmp_path / how).mkdir()
        text, M = _appeal_refusal(tmp_path / how, how)
        assert "only a job decided by the judges can be appealed" in text and "it needs a verdict of the judges" in text
        assert "a job in review has no verdict yet" in text and "acceptance by the poster" in text
        texts.add(text)
    assert len(texts) == 1  # v14: two checks, two texts; the poster's acceptance was told about a review
    source = inspect.getsource(M.Marketplace.mark_appeal)
    assert source.count("_need(decided_by_judges") == 1 and "_need(job.status in (STATUS_REVIEW, STATUS_ACCEPTED)" not in source


def test_v15_keep_g5_a_judges_verdict_is_appealed_once(tmp_path):
    w, M = v12._market(tmp_path, "CHECK_JUDGES")
    m = w.market
    from conftest import payer_accepts
    payer_accepts(w, "job-1")  # FIX-T (#11680 Q1, two keys #7010 b; as FIX-B2 v14 _appealed): the payer's key, then the mark
    m.fix_judge_round("job-1", 1000)
    m.verdict("job-1", 3000, M.METHOD_JUDGES, "ab" * 32)
    assert m.mark_appeal("job-1")["appeal"] is True and m.status("job-1") == M.STATUS_REVIEW
    with pytest.raises(M.MarketError, match="already appealed"):
        m.mark_appeal("job-1")


def test_v15_keep_f2_a_vouched_market_row_runs_as_before(tmp_path):
    r, stub = v12._runner12(tmp_path)
    path = v12._plan(tmp_path)
    summary = r.run(path, str(tmp_path / "o.jsonl"), v12._sha(path))
    assert summary["stopped"] is None and summary["phases"]["P5"].get("refused-before-judging") == 1  # rubric mismatch
    rows = [json.loads(line) for line in open(tmp_path / "o.jsonl")]
    job = [row for row in rows if row["item_id"] == "job-x"][0]
    assert "rubric" in job["record"]["detail"] and "drand" not in job["record"]["detail"]
    r.close()
