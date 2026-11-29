"""Judges v15r3, audit V15R2 M1 (review): a judging round is DERIVED, never accepted.

docs/09 section 7.2, step 1: at POSTED the job fixes a future drand round R: the first round after the delivery
deadline. v15r2 checked that a typed round carries a real drand signature; that never proved the round was the one
of the job's deadline. v15r3: drand.first_round_after(deadline) computes it from the pinned quicknet genesis time
and period, and the 615 runner refuses a market row whose round is any other.

Every test here fails on v15r2 on names that are not there (first_round_after, the pins, the row's deadline_utc):
the path is new. The market side (fix_judge_round) is in tests/test_judges_v15r3.py and fails there on behaviour.

HONEST LIMIT (also in the runbook): in the 615 plan the deadline is itself a typed value of the plan. The check
proves the round was not picked freely; it does not prove the deadline is the job's signed one. The durable market
derives the round from the job's own signed record."""

from __future__ import annotations

import ast
import datetime as dt
import inspect

import pytest

import tests.test_judges_v12 as v12
from roa.judges import drand as D
from roa.judges import run615 as run615_mod
from roa.judges.drand import DrandError
from roa.judges.run615 import Runner615, RunnerRefused

V15R3_RULES = True  # conftest: the real rules (no seam of the older files)

GENESIS, PERIOD = 1692803367, 3  # typed a second time, from the quicknet /info replies of 2026-11-24
ROW_DEADLINE = "2023-08-23T15:59:21Z"  # the fixture plans' market row: round 1000 is the first round after it


def _utc(stamp):
    return dt.datetime.fromtimestamp(stamp, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_v15r3_m1_the_genesis_time_and_the_period_are_pinned_as_numbers():
    assert (D.QUICKNET_GENESIS_PINNED, D.QUICKNET_PERIOD_PINNED) == (GENESIS, PERIOD)
    assert (D.QUICKNET_GENESIS, D.QUICKNET_PERIOD) == (GENESIS, PERIOD)  # the SDK's (or the stand-in's) agree
    assert _utc(GENESIS) == "2023-08-23T15:09:27Z"
    # pinned means WRITTEN here as numbers: a pin that is computed from the SDK's constant pins nothing
    tree = ast.parse(inspect.getsource(D))
    written = {node.targets[0].id: node.value for node in tree.body
               if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
    for name, value in (("QUICKNET_GENESIS_PINNED", GENESIS), ("QUICKNET_PERIOD_PINNED", PERIOD)):
        assert isinstance(written[name], ast.Constant) and written[name].value == value


@pytest.mark.parametrize("offset, wanted", [(0, 2), (1, 2), (2, 2), (3, 3), (4, 3), (5, 3), (6, 4), (2994, 1000), (2996, 1000),
                                             (2997, 1001), (2993, 999)])
def test_v15r3_m1_the_first_round_after_a_deadline_by_hand(offset, wanted):
    """Round r is published at genesis + (r - 1) * 3 s. A round published exactly AT the deadline is not after it."""
    assert D.first_round_after(_utc(GENESIS + offset)) == wanted


def test_v15r3_m1_the_derived_round_is_after_the_deadline_and_the_one_before_it_is_not():
    for deadline in ("2026-11-20T00:00:00Z", "2026-11-20T00:00:01Z", "2026-11-19T23:59:59Z", "2024-02-29T12:00:00Z",
                     "2030-01-01T00:00:00Z", ROW_DEADLINE):
        moment = dt.datetime.strptime(deadline, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        number = D.first_round_after(deadline)
        assert D.round_time(number) > moment >= D.round_time(number - 1)
        assert 0 < (D.round_time(number) - moment).total_seconds() <= PERIOD
    assert D.first_round_after("2026-11-20T00:00:00Z") == 34109813 and D.first_round_after(ROW_DEADLINE) == 1000


class _LooksLikeADeadline:
    """Not text: an object that only PRINTS as a deadline."""

    def __str__(self):
        return "2026-11-20T00:00:00Z"


def test_v15r3_m1_no_round_for_a_deadline_that_is_not_one():
    for bad in (_LooksLikeADeadline(), None, 1795132800, 1795132800.0, b"2026-11-20T00:00:00Z", "", "2026-11-20", "2026-11-20T00:00:00",
                "2026-11-20T00:00:00+00:00", "2026-11-20 00:00:00Z", " 2026-11-20T00:00:00Z", "2026-11-20T00:00:00Z\n",
                "2026-11-20T00:00:00.5Z", True):
        with pytest.raises(DrandError, match="a deadline is a UTC time like"):
            D.first_round_after(bad)
    for unreal in ("2026-02-30T00:00:00Z", "2026-13-01T00:00:00Z", "2026-11-20T24:00:00Z", "2026-11-20T00:60:00Z"):
        with pytest.raises(DrandError, match="the deadline is not a real time"):
            D.first_round_after(unreal)
    for early in ("2023-08-23T15:09:26Z", "2020-01-01T00:00:00Z", "1969-12-31T23:59:59Z"):
        with pytest.raises(DrandError, match="before the genesis of the drand quicknet chain"):
            D.first_round_after(early)


def test_v15r3_m1_no_round_when_the_pins_and_the_sdk_differ(monkeypatch):
    """Two sources, one value, or no round: fail closed."""
    for name, value in (("QUICKNET_GENESIS", GENESIS + 1), ("QUICKNET_PERIOD", 30), ("QUICKNET_GENESIS_PINNED", GENESIS - 3),
                        ("QUICKNET_PERIOD_PINNED", 1)):
        with monkeypatch.context() as patch:
            patch.setattr(D, name, value)
            with pytest.raises(DrandError, match="the pinned quicknet genesis time and period differ from the SDK's"):
                D.first_round_after("2026-11-20T00:00:00Z")
    assert D.first_round_after("2026-11-20T00:00:00Z") == 34109813


def test_v15r3_m1_the_derivation_reads_no_environment_and_no_clock():
    source = inspect.getsource(D.first_round_after)
    for word in ("environ", "getenv", "time.time", "now(", "utcnow"):
        assert word not in source


# ---------------------------------------------------------------- the 615 runner's market rows

def test_v15r3_m1_a_market_row_states_its_deadline(tmp_path):
    assert "deadline_utc" in run615_mod._MARKET_JOB_KEYS

    def without(plan):
        del plan["market_jobs"]["job-x"]["deadline_utc"]

    path = v12._plan(tmp_path, without)
    with pytest.raises(RunnerRefused, match="market job job-x: fields are exactly .*deadline_utc"):
        Runner615.load_phases(path, v12._sha(path))
    for bad, text in (("2023-08-23", "a deadline is a UTC time like"), (None, "a deadline is a UTC time like"),
                      (1692806361, "a deadline is a UTC time like"), ("2023-02-30T00:00:00Z", "the deadline is not a real time"),
                      ("2020-01-01T00:00:00Z", "the deadline is before the genesis of the drand quicknet chain")):
        path = v12._plan(tmp_path, lambda plan: plan["market_jobs"]["job-x"].update(deadline_utc=bad))
        with pytest.raises(RunnerRefused, match="market job job-x: deadline_utc: " + text):
            Runner615.load_phases(path, v12._sha(path))
    plan = Runner615.load_phases(v12._plan(tmp_path), v12._sha(v12._plan(tmp_path)))
    assert plan["market_jobs"]["job-x"]["deadline_utc"] == ROW_DEADLINE
    # the deadline is the plan's evidence for the round, not a judge field
    assert "deadline_utc" not in run615_mod._PostedMarket(plan["market_jobs"]).judge_fields("job-x")


@pytest.mark.parametrize("deadline", ["2023-08-23T15:59:24Z", "2023-08-23T15:59:20Z", "2026-11-20T00:00:00Z"])
def test_v15r3_m1_a_market_row_whose_round_is_not_the_round_of_its_deadline_is_refused_before_p0(tmp_path, deadline):
    """The verifier VOUCHES for the pulse (a real signature of round 1000): in v15r2 that was enough."""
    r, stub = v12._runner12(tmp_path)  # the helpers' verifier vouches for the fixture pulse of round 1000
    path = v12._plan(tmp_path, lambda plan: plan["market_jobs"]["job-x"].update(deadline_utc=deadline))
    out = tmp_path / "o.jsonl"
    text = ("phase P5: market job job-x: drand_round is not the first drand quicknet round after the job's deadline_utc "
            "\\(the round is derived from the deadline, never chosen\\)")
    with pytest.raises(RunnerRefused, match=text):
        r.preflight(path, v12._sha(path))
    assert r.guard.pin("phases_sha256") is None  # a plan that cannot run is not pinned
    with pytest.raises(RunnerRefused, match=text):
        r.run(path, str(out), v12._sha(path))
    assert stub.calls == [] and not out.exists() and r.guard.billed() == 0
    r.close()


def test_v15r3_m1_a_market_item_is_checked_again_right_before_it_would_be_judged(tmp_path):
    r, stub = v12._runner12(tmp_path)
    plan = Runner615.load_phases(v12._plan(tmp_path), v12._sha(v12._plan(tmp_path)))
    raw = plan["phases"][4]["items"][-1]
    assert raw["item_id"] == "job-x"
    rows = {"job-x": dict(plan["market_jobs"]["job-x"], deadline_utc="2023-08-23T15:59:24Z")}  # as if run() had not checked
    status, record, _ = r._run_item(raw, "P5", "main", run615_mod._PostedMarket(rows), [])
    assert status == "refused-before-judging" and record["error"] == "DrandError"
    assert "never chosen" in record["detail"] and stub.calls == []
    rows["job-x"].pop("deadline_utc")  # a row without a deadline: no round can be derived (fail closed)
    status, record, _ = r._run_item(raw, "P5", "main", run615_mod._PostedMarket(rows), [])
    assert status == "refused-before-judging" and "a deadline is a UTC time" in record["detail"] and stub.calls == []
    # the row as the plan has it passes both drand gates (this fixture item is then refused for its rubric text, which
    # is another matter: the answer no longer names drand)
    status, record, _ = r._run_item(raw, "P5", "main", run615_mod._PostedMarket(plan["market_jobs"]), [])
    assert record.get("error") != "DrandError" and "never chosen" not in str(record.get("detail"))
    r.close()


def test_v15r3_keep_a_plan_whose_market_row_names_the_round_of_its_deadline_runs(tmp_path):
    r, stub = v12._runner12(tmp_path)
    path = v12._plan(tmp_path)
    r.preflight(path, v12._sha(path))
    assert r.guard.pin("phases_sha256") == v12._sha(path)
    r.close()


def test_v15r3_keep_without_a_verifier_a_market_row_is_still_refused_first(tmp_path):
    """Nothing got easier: on a host without the BLS library the row is refused as in v15r2, whatever its deadline."""
    r, stub = v12._runner12(tmp_path, pulse_verifier="production")
    path = v12._plan(tmp_path)
    with pytest.raises(RunnerRefused, match="phase P5: market job job-x: no drand signature verifier is installed"):
        r.preflight(path, v12._sha(path))
    r.close()
