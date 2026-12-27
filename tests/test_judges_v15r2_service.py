"""Judges v15r2, audit V15 L3 (review L3 / review L2 / review L3 / review L3): production code no longer takes a client
that sends through httpx.MockTransport (the library's test double; its handler is the caller's own code).

Every test of the suite runs with the seam service._test_double_allowed answering yes (tests/conftest.py), because
the tests build their services over that double. The tests here put the REAL function back and look at what
production answers. The tests not named test_v15r2_keep_* fail on v15r1 (the seam is a new name; the first test
also fails there on the old behaviour once the name is read through getattr)."""

from __future__ import annotations

import inspect

import pytest

import tests.test_judges_v15 as v15
from roa.judges import service as service_mod
from roa.judges.service import JudgeService

#: the production function, taken when this file is imported (conftest replaces it for each test)
REAL = getattr(service_mod, "_test_double_allowed", None)


def _double(httpx):
    return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)), follow_redirects=False,
                        trust_env=False)


def test_v15r2_l3_production_refuses_the_test_double_by_its_own_name(monkeypatch):
    httpx = pytest.importorskip("httpx")
    if REAL is not None:
        monkeypatch.setattr(service_mod, "_test_double_allowed", REAL)
    assert service_mod.http_client_problems(_double(httpx)) == ["transport-test-double"]  # v15r1: [] (taken)
    # a real network client is as welcome as before, and the other findings keep their names beside the new one
    assert service_mod.http_client_problems(httpx.Client(follow_redirects=False, trust_env=False)) == []
    loose = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)), follow_redirects=True, trust_env=True)
    assert service_mod.http_client_problems(loose) == ["trusts-ambient-env", "follows-redirects", "transport-test-double"]


def test_v15r2_l3_the_production_answer_is_no_and_nothing_outside_the_code_changes_it():
    assert REAL() is False and inspect.signature(REAL).parameters == {}
    source = inspect.getsource(REAL)
    assert "return False" in source and "os." not in source and "getenv" not in source


@pytest.mark.parametrize("answer", [1, "yes", None, 0, [True]])
def test_v15r2_l3_only_the_answer_true_lets_the_test_double_through(monkeypatch, answer):
    httpx = pytest.importorskip("httpx")
    monkeypatch.setattr(service_mod, "_test_double_allowed", lambda: answer)
    assert service_mod.http_client_problems(_double(httpx)) == ["transport-test-double"]


def test_v15r2_l3_the_production_builder_refuses_a_service_over_the_test_double(tmp_path, monkeypatch):
    httpx = pytest.importorskip("httpx")
    schedule, led, args = v15._builder_args(tmp_path)
    monkeypatch.setattr(service_mod, "_test_double_allowed", REAL)
    with pytest.raises(ValueError, match="the library's own transport \\(names only\\): transport-test-double$"):
        JudgeService.roa_keys_only_service(schedule, led, http_client=_double(httpx), **args)
    svc = JudgeService.roa_keys_only_service(schedule, led, http_client=httpx.Client(follow_redirects=False, trust_env=False), **args)
    assert svc.provenance["adapters"] == "trusted"
    led.close()
    led.guard.close()


def test_v15r2_keep_l3_under_the_tests_seam_the_test_double_is_taken_as_before():
    httpx = pytest.importorskip("httpx")
    assert service_mod.http_client_problems(_double(httpx)) == []  # what every other test of the suite relies on
