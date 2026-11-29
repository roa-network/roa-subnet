"""FIX-AF4: the pre-sign binding checks compare CANONICAL bytes (schema-typed digests), never Python == alone.

RC11 (FIX-AF3) signs the verified snapshot's own binding after checking it against the market's live binding with Python
==. True == 1 and 1.0 == 1 in Python, but canonical JSON encodes them differently (true / 1; a float is not canonical at
all), so the signed bytes could differ from the binding the market holds. FIX-AF4: every binding (the market's, the one
the result was judged under, the snapshot's, and on the give path the binding read again before signing) must have
exactly the binding fields, each a str / int of its schema (never a Boolean or a float for an int field), and the same
canonical_sha256; otherwise the call is refused before anything is signed or appended.

Cases (x sign, give): the market's binding differs from the judged one only by a Boolean for an integer, or by a float
for an integer, or the judged binding carries the Boolean and the market the integer. All FAIL on CANDIDATE-RELEASE-11
(signed there). Keep guards: the same patched binding with equal integers on both sides is still signed, and a genuine
binding is still signed. Set-up: the Rig of tests/test_merge_fixAA2_panel_verdict_e2e.py. Throwaway keys only. Written on
a host without pytest: the test server decides.
"""

from __future__ import annotations

import pytest

import test_merge_fixAA2_panel_verdict_e2e as E2E
from roa.economy import market as M
from roa.economy import signed as S

FIXZ3_RULES = True  # the real gate (as the e2e module)

SCHEMA = (r"the market's panel binding is not of its schema \(its exact fields as texts and whole numbers\): nothing is "
          r"signed")
ANOTHER = "the panel result was judged under another market binding"

# (netuid while judged, netuid when signed, the expected refusal)
CASES = {
    "market bool, judged int": (1, True, SCHEMA),
    "market float, judged int": (1, 1.0, SCHEMA),
    "judged bool, market int": (True, 1, ANOTHER),
}


def _counting_seal(monkeypatch):
    seals = {"n": 0}
    real_seal = S.seal

    def counting(*args, **kwargs):
        seals["n"] += 1
        return real_seal(*args, **kwargs)

    monkeypatch.setattr(S, "seal", counting)
    return seals


def _patched(rig, monkeypatch, judged, signed):
    """The market's binding with netuid = judged while the item is judged, then netuid = signed. Every other field is the
    market's own; the two netuid values are equal under Python ==."""
    m = rig.disputed()
    real = m.panel_binding_of
    state = {"netuid": judged}
    monkeypatch.setattr(m, "panel_binding_of", lambda job_id: dict(real(job_id), netuid=state["netuid"]))
    result = rig.judge()
    assert result.market_binding["netuid"] == judged and type(result.market_binding["netuid"]) is type(judged)
    state["netuid"] = signed
    return m, result


@pytest.mark.parametrize("case", sorted(CASES))
@pytest.mark.parametrize("path", ["sign", "give"])
def test_fixaf4_a_binding_equal_only_in_python_is_refused_before_anything_is_signed(tmp_path, monkeypatch, case, path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    judged, signed, expected = CASES[case]
    assert judged == signed and type(judged) is not type(signed)  # equal in Python, different canonical bytes
    m, result = _patched(rig, monkeypatch, judged, signed)
    seals = _counting_seal(monkeypatch)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match=expected):
        if path == "sign":
            mv.sign_panel_answers(m, "job-1", result, rig.judges)
        else:
            mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert seals["n"] == 0  # nothing was signed
    assert E2E._answers_on_disk(rig) == []  # nothing was appended
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


def test_fixaf4_a_binding_changed_to_a_python_equal_value_before_signing_is_refused_on_give(tmp_path, monkeypatch):
    """The re-read right before signing (FIX-AF2) returns the same binding with an int field as a Boolean."""
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m, result = _patched(rig, monkeypatch, 1, 1)
    real_read = rig.store.answers_for
    real_binding = m.panel_binding_of
    state = {"moved": False}

    def read(job_id, panel_sha256):
        out = real_read(job_id, panel_sha256)
        state["moved"] = True
        return out

    def binding(job_id):
        info = dict(real_binding(job_id))
        if state["moved"]:
            info["netuid"] = True
        return info

    monkeypatch.setattr(m, "panel_binding_of", binding)
    monkeypatch.setattr(rig.store, "answers_for", read)
    seals = _counting_seal(monkeypatch)
    before, units = rig.files.read(), len(m.journal())
    with pytest.raises(mv.PanelVerdictRefused, match="panel binding changed while the earlier answers were read"):
        mv.give_panel_verdict(m, "job-1", result, rig.judges, rig.store)
    assert seals["n"] == 0
    assert E2E._answers_on_disk(rig) == []
    assert rig.files.read() == before and len(m.journal()) == units and m.status("job-1") == M.STATUS_REVIEW


def test_fixaf4_keep_equal_bindings_are_still_signed(tmp_path, monkeypatch):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m, result = _patched(rig, monkeypatch, 1, 1)  # the same patched binding, integers on both sides
    envelopes, rows, judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    answers = [S.parse(envelope).record() for envelope in envelopes]
    assert len(answers) == 5 and all(a["netuid"] == 1 and type(a["netuid"]) is int for a in answers)
    assert judging == result.finalized_record()["record_sha256"]


def test_fixaf4_keep_a_genuine_binding_is_still_signed(tmp_path):
    mv = E2E._mv()
    rig = E2E.Rig(tmp_path)
    m = rig.disputed()
    result = rig.judge()
    envelopes, _rows, _judging = mv.sign_panel_answers(m, "job-1", result, rig.judges)
    binding = m.panel_binding_of("job-1")
    answers = [S.parse(envelope).record() for envelope in envelopes]
    assert len(answers) == 5
    assert all(a["netuid"] == binding["netuid"] and a["panel_sha256"] == binding["panel_sha256"] for a in answers)
