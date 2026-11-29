"""Judges v15r5o (fix round of the six audits V15R5N, 2026-11-25; an owner ruling).

M  (review M, review M). A start judges a replayed pay decision by the quality gate and rank shares it was TAKEN under (the
   plan the Desk file kept with it), not by the parameters of that start. v15r5n asked 'does this verdict pay?' with
   the start's own gate before it read the kept plan: a start with a higher gate refused a valid decision (PAY_REFUSED).
   A lapsed and replaced pay decision keeps its plan in the Desk file too (hold_lapsed_pay_plan), and is judged by it.
L2 (review L-2, review L-2). Every row of a decided split carries the one moment of its escrow entry; a split whose
   first row names another time than the rest stops the start under the one-moment rule. v15r5n's last-row M1 gate did
   not see the first row; the start stopped on the general S1b line instead.
L4 (review L-4, review L-4, review L-2). The 1..5 bound of the rank shares is ONE pair of constants in roa.economy.params,
   used by the start check of the parameters and by the kept pay plan's form.

Except the paid-split test labelled COVERAGE (relabelled in v15r5p: it passes on v15r5n), every test here fails on the
v15r5n code (the reason is in each docstring); the recorded v15r5n run is 5 failed / 1 passed. (v15r5r: this sentence
said every test fails there; audits V15R5Q review L-2 / review L-1.) New product names are read with getattr or written
out, never at import, so a must-fail run on the old code fails per test."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re

import pytest  # FIX-T: the live outbox refusal (l2)

import test_judges_v15r5 as r5
import test_judges_v15r5e as r5e
import test_judges_v15r5f as r5f
import test_judges_v15r5i as r5i
import test_judges_v15_s1c as s1c
from roa.economy import market as M
from roa.economy import params as P
from roa.economy import signed as S
from roa.economy.params import launch_params

V15R3_RULES = True   # conftest: the real appeal hold and the real derived round
V15R5E_RULES = True  # conftest: the real start gate of the marketplace (the Council signer)
V15R5F_RULES = True  # conftest: the real start gate of 'serve' (no start without a network file)
end_every_process = s1c.end_every_process
configured = r5.configured

#: the texts and the Desk-file key of v15r5o, written out
ONE_MOMENT = "name two different times (one movement has one moment)"
LAPSED_PLAN_KEY = "hold_lapsed_pay_plan"
PLAN_KEY = "hold_pay_plan"
PLAN_MISMATCH = "the pay plan the Desk file keeps with this person's pay decision is not the plan of the job"
PARAMS_NOTE = "kept with it, not by the parameters of this start"
USE_MARK = r5f.USE_MARK
LATER = "2026-11-24T01:00:00Z"
UTC_FORM = "%Y-%m-%dT%H:%M:%SZ"


def _high_gate():
    """The parameters of a later start: the quality gate raised above the lead's mark (9000)."""
    return dataclasses.replace(launch_params(), quality_gate_bp=9500)


def _lanes(host):
    return json.loads(host.desk.read_text())[M.JOB_LANES_KEY]


# ================================================================ M: a replayed pay is judged by its own kept rules

def test_v15r5o_m_a_start_with_a_higher_gate_takes_a_pending_pay_decision_and_pays_its_kept_plan(tmp_path, monkeypatch, configured):
    """Fails on v15r5n: the boot with the higher gate stops at the replay of the decision (the lead's 9000 is under
    9500, so 'does this verdict pay?' was answered with the start's gate before the kept plan was read)."""
    host, w, names = r5e._seeded_held(tmp_path, monkeypatch, co="unmarked", mark=9000)
    m = w.market
    m.apply_hold_decision(r5._decision("s", m._jobs["s"], M.HOLD_PAY))
    kept = _lanes(host)["s"][PLAN_KEY]
    assert kept["gate_bp"] == 5000
    w = host.boot(r5.SETTLE_AFTER, params=_high_gate())
    assert any(PARAMS_NOTE in note for note in w.market.replay_notes())
    paid = w.market.settle("s")
    assert paid is not None and paid.supplier == w.addr(names[0]) and paid.gross_units == kept["payouts"][0][1]
    assert host.restart(w, LATER).market.status("s") == M.STATUS_SETTLED


def test_v15r5o_m_a_start_with_a_higher_gate_after_a_decided_split_was_paid_starts(tmp_path, monkeypatch, configured):
    """COVERAGE (v15r5p relabel; it PASSES on v15r5n, the old docstring said it fails there). The decision record of
    the paid job is judged again at every start, but here the co-delivered result's mark (9500) is still AT the raised
    gate (9500), so 'does this verdict pay?' is yes under either gate and v15r5n starts too. It guards that a start
    with a higher gate keeps starting after a decided split was paid; the must-fail evidence of M is the replaced-
    decision test below."""
    host, w, _names = r5e._seeded_held(tmp_path, monkeypatch, co=9500, mark=9000)
    m = w.market
    m.apply_hold_decision(r5._decision("s", m._jobs["s"], M.HOLD_PAY))
    w.clock.now = r5.SETTLE_AFTER
    assert m.settle("s") is not None and len(m.settled_jobs()) == 2
    new = host.boot(LATER, params=_high_gate())
    assert new.market.status("s") == M.STATUS_SETTLED and len(new.market.settled_jobs()) == 2


def _replaced(tmp_path, monkeypatch):
    """C3 of an owner ruling: a pay decision lapses unused, a drawn result is delivered on time, the ONE replacement pay decision
    is taken on the job as it stands. Returns (host, world, first plan, first record hash, replacement plan, lead)."""
    host, w, names = r5i._open_window_held(tmp_path, monkeypatch)
    m = w.market
    job = m._jobs["s"]
    first = r5._decision("s", job, M.HOLD_PAY)
    m.apply_hold_decision(first)
    first_plan = json.loads(json.dumps(job.hold_pay_plan))
    r5i.late_result_refused(host, w, "s", names[1])  # FIX-M (an owner ruling): the result set froze at the requester's acceptance
    w.clock.now = USE_MARK
    m.apply_hold_decision(r5._decision("s", job, M.HOLD_PAY, decided=USE_MARK, replaces_sha256=first["payload_sha256"]))
    return host, w, first_plan, first["payload_sha256"], json.loads(json.dumps(job.hold_pay_plan)), w.addr(names[0])


def test_v15r5o_m_a_replaced_pay_decision_keeps_its_plan_and_a_higher_gate_start_judges_it_by_that_plan(tmp_path, monkeypatch, configured):
    """Fails on v15r5n: no lapsed plan is kept in the Desk file (the key is absent), and the boot with the higher gate
    stops at the replay of the lapsed record, judged by the start's gate."""
    host, w, first_plan, first_sha, plan, lead = _replaced(tmp_path, monkeypatch)
    assert _lanes(host)["s"].get(LAPSED_PLAN_KEY) == {first_sha: first_plan}
    w = host.boot(USE_MARK, params=_high_gate())
    assert w.market._jobs["s"].hold_pay_plan == plan
    paid = w.market.settle("s")
    assert paid is not None and paid.supplier == lead and paid.gross_units == plan["payouts"][0][1]


def test_v15r5o_m_a_changed_lapsed_plan_stops_the_start(tmp_path, monkeypatch, configured):
    """Fails on v15r5n: that code never writes the lapsed plan (KeyError on the edit below) and refuses a Desk file
    holding it as malformed (another text). Here the start must stop because the kept lapsed plan is not the plan of
    the replayed records."""
    host, _w, _first_plan, first_sha, _plan, _lead = _replaced(tmp_path, monkeypatch)
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw[M.JOB_LANES_KEY]["s"][LAPSED_PLAN_KEY][first_sha]["payouts"][0][1] -= 1
    host.files(ledger, json.dumps(raw).encode(), journal)
    assert "replay STOPPED at" in host.refused(PLAN_MISMATCH, now=USE_MARK)


# ================================================================ L2: every row of a decided split has the one moment

def test_v15r5o_l2_a_decided_split_whose_first_row_names_another_time_stops_the_start(tmp_path, monkeypatch, configured):
    """The market without the rule writes the FIRST settlement of a two-result split a minute after the escrow entry;
    the last row keeps the entry's time, so the last-row M1 gate cannot see it. Fails on v15r5n: the start stops on
    the general S1b line ('share one escrow entry and one time'), not under the one-moment rule."""
    host, w, _names = r5e._seeded_held(tmp_path, monkeypatch, co=9500, mark=9000)
    m = w.market
    m.apply_hold_decision(r5._decision("s", m._jobs["s"], M.HOLD_PAY))
    w.clock.now = r5.SETTLE_AFTER
    seal = S.seal
    moved = {}

    def first_row_later(record, *args, **kwargs):
        if record.get("schema") == M.SETTLEMENT_SCHEMA and record.get("job_id") == "s":
            at = dt.datetime.strptime(record["settled_utc"], UTC_FORM) + dt.timedelta(seconds=60)
            moved["entry"] = record["settled_utc"]
            record = {**record, "settled_utc": at.strftime(UTC_FORM)}
            moved["row"] = record["settled_utc"]
        return seal(record, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(S, "seal", first_row_later)
        # FIX-T (FIX-N N-3; FIX-R R-1): the merged market is STRICTER live: the closing records are signed before the
        # finished-job marker (whose copy keeps them), and the durable outbox then refuses the row whose time is not its
        # ledger close's. The ledger has moved (it cannot move back); nothing reached the journal
        with pytest.raises(M.MarketError, match="the presigned settlement record is not the record of this payment|the "
                                                "outbox holds a scoring row that is not the one its settlement signs for"):
            m.settle("s")
    assert moved and w.ledger.entries[-1].time == moved["entry"]
    # ... and the start that reads that marker copy stops under the one-moment rule (the row the market without the rule
    # wrote), never on a general line
    text = host.refused(re.escape(ONE_MOMENT), now=LATER)
    assert "replay STOPPED at" in text and moved["entry"] in text and moved["row"] in text


# ================================================================ L4: one shared bound for the rank shares

def test_v15r5o_l4_the_rank_share_bound_is_one_shared_constant():
    """Fails on v15r5n: params has no SEED_DRAW_SHARES_MIN / _MAX and the market wrote its own 1..5."""
    low, high = getattr(P, "SEED_DRAW_SHARES_MIN", None), getattr(P, "SEED_DRAW_SHARES_MAX", None)
    assert (low, high) == (1, 5)
    assert getattr(M, "SEED_DRAW_SHARES_MIN", None) is low and getattr(M, "SEED_DRAW_SHARES_MAX", None) is high
    plan = {"split": True, "payouts": [["x", 1]], "gate_bp": 5000, "shares_bp": [1000] * high}
    assert M._pay_plan_form(plan)
    assert not M._pay_plan_form({**plan, "shares_bp": [1000] * (high + 1)})
    assert not M._pay_plan_form({**plan, "shares_bp": []})
