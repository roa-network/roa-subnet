"""FIX-Z part 1, finding Z1-a (an owner ruling QB "check 615 journals first, accept only money-setting verdict records
written BEFORE the two-key release, refuse newer"; RC2 audits review H1, review H1, review M3, review M1, review M).

The read-only inventory (a test-server log) found NO marketplace journal anywhere:
there are no 615 legacy records. So the release cut-off (TWO_KEY_RELEASE_UTC, and RF1_RELEASE_UTC = the same instant) and
every "pre-release history" branch it opened are REMOVED:
  (1) a money-setting (non-mark) verdict on a DELIVERED job STOPS every start, whatever its verdict_utc;
  (2) a Rail F refusal with no refund record anywhere STOPS every start, whatever its signed time (no listed history);
  (3) (test_merge_fixZ1_qb_intake.py) a review-opening answer with no Desk intake receipt STOPS every start.

Each test here FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): there the test marketplace (not live, no network)
with records dated 13-17 Nov 2026 (before 2026-11-27T00:00:00Z) took (1) as ACCEPTED and (2) as REFUNDED with a note, and
the module still had the two constants. Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json
import re

import pytest

import test_judges_v15_s1c as s1c
import test_merge_fixY1_two_key_cutoff as QB
from roa.economy import market as M

ROA_JUDGES_OPEN_CATEGORIES = True  # conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open (DEFS J4)
end_every_process = s1c.end_every_process

EARLY = "2026-11-14T10:00:00Z"  # well before the old placeholder instant 2026-11-27T00:00:00Z
AFTER = "2026-11-17T00:00:00Z"
LATER = "2026-11-17T01:00:00Z"


def test_fixZ1_qb_the_release_cut_off_constants_are_gone():
    """No cut-off instant is left to grandfather by: fails on fixY (TWO_KEY_RELEASE_UTC / RF1_* still defined)."""
    for name in ("TWO_KEY_RELEASE_UTC", "RF1_RELEASE_UTC", "RF1_LEGACY_NOTE"):
        assert not hasattr(M, name), name


@pytest.mark.parametrize("accept_bp", [M.BP, 0])  # a part share on a delivery is refused earlier ('whole award or refuses')
def test_fixZ1_qb_an_old_dated_money_verdict_on_an_unanswered_delivery_stops_every_start(tmp_path, accept_bp):
    """fixY took it (test marketplace, accept_bp None, verdict_utc before the placeholder) as ACCEPTED: now a STOP, the
    files untouched, and the same again on a second start (no start ever takes it)."""
    host, w = QB._judged_delivery(tmp_path)
    QB._with_unit(host, QB._forged(w, EARLY, accept_bp))
    for now in (s1c.CLOSE, AFTER):
        text = host.refused(QB.REFUSED, M.MarketStopped, now=now)
        assert "never taken" in text


def test_fixZ1_qb_a_mark_only_verdict_on_a_delivery_still_replays_as_a_mark(tmp_path):
    """Keep guard (passes on fixY too): the live verdict()'s own form (a mark, no money share) is untouched."""
    host, w = QB._judged_delivery(tmp_path)
    QB._with_unit(host, QB._forged(w, EARLY, None))
    again = host.boot(s1c.CLOSE)
    assert again.market.status("j") == M.STATUS_DELIVERED
    with pytest.raises(M.MarketError):
        again.market.settle("j")


def _railf_delivered(tmp_path):
    host, w = s1c._first(tmp_path)
    s1c._post(w, "f", rail="fee")
    w.clock.now = s1c.CLOSE
    w.market.award(w.award("ann", "f", "bob"))
    s1c._deliver(w, "f")
    return host, w


def test_fixZ1_qb_a_rail_f_refusal_with_no_refund_anywhere_stops_every_start(tmp_path, monkeypatch):
    """The old (pre-RF-1) order: the refusal's unit only, no close intent, no marker, no refund record, signed on
    16 Nov (before the old placeholder). fixY took it as REFUNDED + RF1_LEGACY_NOTE; now every start STOPS, files untouched."""
    host, w = _railf_delivered(tmp_path)
    monkeypatch.setattr(M.Marketplace, "_stage_fee_refusal", lambda self, job_id, job, refusal, now: None)
    monkeypatch.setattr(M.Marketplace, "_mark_terminal", s1c._die)
    with pytest.raises(s1c.PowerCut):
        w.market.accept(w.acceptance("ann", "f", 0))
    monkeypatch.undo()
    assert "f" not in (json.loads(host.desk.read_text()).get(M.TERMINAL_KEY) or {})
    for now in (AFTER, LATER):
        text = host.refused(re.escape(M.RF1_REFUND_MISSING), now=now)
        assert "a person must review" in text
