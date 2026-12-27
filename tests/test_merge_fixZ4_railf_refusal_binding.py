"""FIX-Z part 4, row Z-4 = Z4-1 (RC2 audit review M4; an owner ruling; v15 S1b).

A Rail F payer refusal ends the job with ONE Desk refund record (FIX-V) saved with its close intent before the refusal's
journal unit (FIX-Y3 finding 10). The frozen replay (an earlier candidate tree market.py _replay_one REFUND_SCHEMA, branch
'reason refused and rail fee and the job in ctx fee_refused') took ANY Desk-signed 'refused' refund of the job dated at or
after the delivery as the refusal's refund: it never checked that the refund was the one signed for THAT refusal, nor
its time. Now the refund names the refusal it closes (REFUSAL_REF_KEY = the refusal's payload hash) and carries the
Desk's clock at the refusal; replay takes it only so (anything else STOPS, RF1_REFUND_UNBOUND). The live refusal also
gets the bounded delivery-time floor of FIX-Z3-3 (a clock stepped back <= ANSWER_SKEW_SECONDS after the delivery is
taken live AND at replay; beyond it the refusal is refused live, nothing changed) - before, live took any step back and
every later start STOPPED ('cannot come before its delivery').

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): the refund carries no binding; an unbound / re-timed refund is
taken by the start; a 5 s step back stops the restart; a 601 s step back is taken live. Keep guards: the FIX-Y3 cut tests
(tests/test_merge_fixY3_railf_refusal_cut.py) run unchanged. Set-up copied from tests/test_merge_fixY3_railf_refusal_cut.py
(judges s1c Host, all three files, real restarts). Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json
import re

import pytest

import test_judges_v15_s1c as s1c
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S

import test_merge_fixI_part_decisions as I

CLOSE = s1c.CLOSE
ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M/FIX-W): this module drives the judges' Host (s1c)
end_every_process = s1c.end_every_process

AFTER = "2026-11-17T00:00:00Z"
LATER = "2026-11-17T01:00:00Z"
UNBOUND = re.escape(getattr(M, "RF1_REFUND_UNBOUND", "the refund record of a Rail F refusal is not bound"))


def _delivered(tmp_path):
    """Job f on Rail F (one bidder: a direct award), delivered at CLOSE, not yet answered."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "f", rail="fee")
    w.clock.now = CLOSE
    w.market.award(w.award("ann", "f", "bob"))
    s1c._deliver(w, "f")
    return host, w


def _refused(tmp_path):
    host, w = _delivered(tmp_path)
    refusal = w.acceptance("ann", "f", 0)
    w.market.accept(refusal)
    return host, w, S.parse(refusal).payload_sha256


def _refunds(market):
    return [S.parse(item).record() for item in market.journal()
            if S.parse(item).record()["schema"] == M.REFUND_SCHEMA and S.parse(item).record()["job_id"] == "f"]


def _forge_refund(host, w, change):
    """The process is gone; the journal's refund unit of f is replaced by the Desk-signed record `change(record)` gives
    (a VALID Desk signature: the Desk key itself is what a forged or mixed-up history would carry). The Desk file is
    the one after a later save (the marker keeps no copy any more) and holds no journal head (no head check), so only
    the replay decides."""
    host.gone()
    units = host.units()
    last = units[-1]["records"]
    assert len(last) == 1 and S.parse(last[0]).record()["schema"] == M.REFUND_SCHEMA
    record = dict(S.parse(last[0]).record())
    record = change(record)
    units[-1]["records"] = [S.seal(record, S.DOMAIN_SETTLE, w.desk).to_dict()]
    ledger, desk, _journal = host.files()
    raw = json.loads(desk)
    raw.pop(M.JOURNAL_HEAD_KEY, None)
    raw[M.TERMINAL_KEY]["f"].pop("records", None)
    host.files(ledger, json.dumps(raw, sort_keys=True).encode(), s1c._chain([unit["records"] for unit in units]))


def test_fixZ4_1_the_live_refund_names_the_refusal_it_closes_and_restarts_take_it(tmp_path):
    """Fails on fixY: the refund record has no refusal_sha256."""
    host, w, refusal = _refused(tmp_path)
    refunds = _refunds(w.market)
    assert len(refunds) == 1 and refunds[0][M.REFUSAL_REF_KEY] == refusal
    assert refunds[0]["refunded_utc"] == CLOSE and refunds[0]["reason"] == M.REFUND_REFUSED
    marker = json.loads(host.desk.read_text())[M.TERMINAL_KEY]["f"]
    copies = [S.parse(item).record() for item in marker.get("records", ())]
    assert all(row.get(M.REFUSAL_REF_KEY) == refusal for row in copies if row["schema"] == M.REFUND_SCHEMA)
    for now in (AFTER, LATER):
        w = host.restart(w, now)
        assert w.market.status("f") == M.STATUS_REFUNDED and len(_refunds(w.market)) == 1


@pytest.mark.parametrize("case", ["no binding", "another refusal", "time an hour later", "time an hour earlier"])
def test_fixZ4_1_a_refund_not_bound_to_its_refusal_stops_every_start(tmp_path, case):
    """Fails on fixY: there an unbound or re-timed 'refused' refund of f after its delivery was taken (the start passed);
    the 'another refusal' record was refused only for its unknown field (another text)."""
    host, w, refusal = _refused(tmp_path)

    def change(record):
        if case == "no binding":
            record.pop(M.REFUSAL_REF_KEY, None)
        elif case == "another refusal":
            record[M.REFUSAL_REF_KEY] = "ab" * 32
        elif case == "time an hour later":
            record["refunded_utc"] = I._plus(CLOSE, 3600)
        else:
            record["refunded_utc"] = I._plus(CLOSE, -3600)
        return record

    _forge_refund(host, w, change)
    for now in (AFTER, LATER):  # the same on every start; no file changes (Host.refused checks)
        text = host.refused(UNBOUND if case != "time an hour earlier" else f"{UNBOUND}|before its delivery", now=now)
        assert "nothing was changed" in text


def test_fixZ4_1_the_binding_key_on_any_other_refund_stops_the_start(tmp_path):
    """An expired Rail E job's refund (REFUND_EXPIRED, the escrow rail) carrying a refusal binding: STOP (the key is
    written only on a Rail F refusal's refund). Fails on fixY with another text (the unknown field)."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "x", bidders=())  # no bid: it expires at its deadline (as test_judges_v15_s1b's job x)
    w.clock.now = "2026-11-20T00:00:01Z"  # past the default deadline: nothing delivered
    assert w.market.expire() == ["x"]
    host.gone()
    units = host.units()
    record = dict(S.parse(units[-1]["records"][-1]).record())
    assert record["schema"] == M.REFUND_SCHEMA and record["job_id"] == "x"
    record[M.REFUSAL_REF_KEY] = "cd" * 32
    units[-1]["records"][-1] = S.seal(record, S.DOMAIN_SETTLE, w.desk).to_dict()
    ledger, desk, _journal = host.files()
    raw = json.loads(desk)
    raw.pop(M.JOURNAL_HEAD_KEY, None)
    (raw.get(M.TERMINAL_KEY) or {}).get("x", {}).pop("records", None)
    host.files(ledger, json.dumps(raw, sort_keys=True).encode(), s1c._chain([unit["records"] for unit in units]))
    host.refused(UNBOUND + ".*only the refund that closes a Rail F payer refusal", now="2026-11-20T01:00:00Z")


@pytest.mark.parametrize("back", [1, 5, DEF.ANSWER_SKEW_SECONDS])
def test_fixZ4_1_a_refusal_after_a_small_clock_step_back_is_taken_and_replays(tmp_path, back):
    """Fails on fixY: the refund's time is before the delivery's receipt time; the live market took it and the restart
    STOPPED ('the refund of a refused Rail F delivery cannot come before its delivery')."""
    host, w = _delivered(tmp_path)
    w.clock.now = I._plus(CLOSE, -back)
    refusal = w.acceptance("ann", "f", 0)
    w.market.accept(refusal)
    refunds = _refunds(w.market)
    assert len(refunds) == 1 and refunds[0]["refunded_utc"] == I._plus(CLOSE, -back)
    assert refunds[0][M.REFUSAL_REF_KEY] == S.parse(refusal).payload_sha256
    for now in (AFTER, LATER):
        w = host.restart(w, now)
        assert w.market.status("f") == M.STATUS_REFUNDED and len(_refunds(w.market)) == 1


def test_fixZ4_1_beyond_the_bound_the_live_refusal_is_refused_and_nothing_changes(tmp_path):
    """Fails on fixY: a refusal at a clock 601 s before the delivery was taken (and every later start stopped)."""
    host, w = _delivered(tmp_path)
    w.clock.now = I._plus(CLOSE, -(DEF.ANSWER_SKEW_SECONDS + 1))
    before, records = host.files(), len(w.market.journal())
    job = w.market._jobs["f"]
    with pytest.raises(M.MarketError, match="before the delivery"):
        w.market.accept(w.acceptance("ann", "f", 0))  # its signed time = the stepped-back clock: within the skew
    assert host.files() == before and len(w.market.journal()) == records
    assert job.status == M.STATUS_DELIVERED and job.accept_bp is None and "f" not in w.market._terminal
    w.clock.now = CLOSE  # the clock is right again: the same answer is taken
    w.market.accept(w.acceptance("ann", "f", 0))
    assert w.market.status("f") == M.STATUS_REFUNDED and len(_refunds(w.market)) == 1
    host.restart(w, AFTER)
