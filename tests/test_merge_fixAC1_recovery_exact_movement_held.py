"""FIX-AC1 H1, the HELD-JUDGES cases (RC4 audit finding H1; an owner ruling). See
tests/test_merge_fixAC1_recovery_exact_movement.py for the rule. Set-up: tests/test_merge_fixAA1_recovery_signed_binding_held.py
(judges Host, job k held for a person, settle() cut at the escrow ledger call, the no-journal recovery view). Both
refusal tests FAIL on RC5 (no movement statement; the verdict time and the exact wait were never checked).
"""

from __future__ import annotations

import pytest

import test_merge_fixAA1_recovery_signed_binding_held as AH
import test_judges_v15r5f as r5f
from roa.economy import market as M
from roa.economy import signed as S

V15R3_RULES = True
V15R5E_RULES = True
ROA_JUDGES_OPEN_CATEGORIES = True
end_every_process = AH.end_every_process
configured = AH.configured

PROOF_KEY = M.PERSON_DECISION_PROOF_KEY
MOVE_KEY = getattr(M, "PERSON_DECISION_MOVEMENT_KEY", "movement")


def _rehash(entry, job_id):
    entry["decision_sha256"] = M.entry_decision_sha256(job_id, entry)


# ------------------------------------------------------------------ held judges job k

def _desk_key(host):
    probe = host.boot(r5f.USE_LAST)
    return probe.market._desk


def test_fixAC1_h1_held_the_wait_runs_from_the_later_of_verdict_and_notice(tmp_path, monkeypatch, configured):
    """This Desk's statement says the verdict came AFTER the notice (re-signed with the Desk's own key, the only key that
    can): the money moves only from verdict + 72 h, never at notice + 72 h. RC5 asked notice + 72 h only."""
    host = AH._held_cut(tmp_path, monkeypatch, M.HOLD_REFUND)
    desk = _desk_key(host)
    verdict_later = "2026-11-23T00:00:00Z"  # wait end 2026-11-26T00:00:00Z (the notice wait ends 2026-11-24T00:00:01Z)

    def later(raw):
        entry = raw[M.REVIEW_DUE_KEY]["k"]
        record = S.parse(entry[PROOF_KEY][MOVE_KEY]).record()  # RC5: KeyError
        record["facts"]["verdict_utc"] = verdict_later
        entry[PROOF_KEY][MOVE_KEY] = S.seal(record, S.DOMAIN_RECOVERY_MOVEMENT, desk).to_dict()
        _rehash(entry, "k")

    AH._edit_host_desk(host, later)
    new = AH._held_recovering(host, "2026-11-25T23:59:59Z")
    head = new.ledger.head_hash()
    new.market.recover_deadlines()
    assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
    assert M.RECOVERY_DECISION_REFUSED in AH._errors(new.market, "k")
    new.clock.now = "2026-11-26T00:00:00Z"
    new.ledger._clock = lambda: "2026-11-26T00:00:00Z"
    new.market.recover_deadlines()
    assert new.ledger.job_locked("k") is None  # from max(verdict, notice) + 72 h it moves


def test_fixAC1_h1_held_a_notice_wait_end_moved_later_is_refused_as_a_mismatch(tmp_path, monkeypatch, configured):
    """The binding's wait end edited (hashes recomputed): it no longer says what this Desk signed. RC5 accepted any value
    at or after notice + 72 h and moved the money."""
    host = AH._held_cut(tmp_path, monkeypatch, M.HOLD_PAY)

    def edit(raw):
        entry = raw[M.REVIEW_DUE_KEY]["k"]
        entry[M.PERSON_DECISION_KEY]["not_before_utc"] = "2026-11-24T00:00:02Z"
        _rehash(entry, "k")

    AH._edit_host_desk(host, edit)
    new = AH._held_recovering(host, r5f.USE_LAST)
    head = new.ledger.head_hash()
    new.market.recover_deadlines()
    assert new.ledger.head_hash() == head and new.ledger.job_locked("k") is not None
    assert "another wait" in AH._errors(new.market, "k")


@pytest.mark.parametrize("outcome", [M.HOLD_PAY, M.HOLD_REFUND])
def test_fixAC1_h1_held_keep_guard_moves_at_71_59_59(tmp_path, monkeypatch, configured, outcome):
    host = AH._held_cut(tmp_path, monkeypatch, outcome)
    new = AH._held_recovering(host, r5f.USE_LAST)
    new.market.recover_deadlines()
    assert new.ledger.job_locked("k") is None
