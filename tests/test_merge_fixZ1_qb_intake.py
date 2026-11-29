"""FIX-Z part 1, finding Z1-a (an owner ruling QB; 615 inventory: no legacy journal exists): a review-opening answer
with NO Desk intake receipt STOPS every start - no "pre-release history" branch (TWO_KEY_RELEASE_UTC removed).

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): there the test marketplace (not live, no network) took an answer
signed in mid-Nov 2026 (before the placeholder 2026-11-27T00:00:00Z) with no receipt and used its signed time as the
review time. Same set-up as tests/test_merge_fixY3_intake_time.py (defs durable world; no judges category flag there).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

import _fixY2_util as U
import test_merge_fixY3_intake_time as IT
from roa.economy import market as M


@pytest.mark.parametrize("how", ["part", "dispute"])
@pytest.mark.parametrize("skew", [-300, 0, 300])
def test_fixZ1_qb_an_answer_with_no_intake_receipt_stops_every_start(tmp_path, how, skew):
    world, files, _live, _signed_at = IT._answered(tmp_path, skew, how) if skew else _answered_now(tmp_path, how)
    # FIX-Z4-3 (RC2 audits review M3, review L3, review L; CHANGED by design): the receipt is ALSO a journal record right after
    # the answer; 'no receipt' = neither file holds it (the Desk file without it alone starts from the journal)
    import _fixZ4_util as Z4

    U.gone(world)
    Z4.drop_journal_intakes(files)
    raw = json.loads(files.read()[1])
    raw.pop(M.ANSWER_INTAKE_KEY)
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())
    for _ in range(2):  # the same on every start; no file changes (U.refused checks)
        text = U.refused(world, files, M.ANSWER_INTAKE_MISSING.split(" (")[0])
        assert "a person must review" in text


def _answered_now(tmp_path, how):
    """As IT._answered but with the signed time = the market clock (skew 0): IT._answered asserts review_utc != signed_at,
    which a zero skew cannot meet, so the answer is taken here directly."""
    import test_defs_j1_j7 as J
    import test_merge_fixI_part_decisions as I  # noqa: F401
    from _eco_util import H, NETUID
    from roa.economy import signed as S

    world, files = U.durable_world(tmp_path)
    J._delivered(world)
    world.clock.now = M.add_hours(world.clock.now, 1)
    signed_at = world.clock.now
    if how == "part":
        world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2, accept_utc=signed_at))
    else:
        record = {"schema": M.DISPUTE_SCHEMA, "netuid": NETUID, "job_id": "job-1", "by": world.addr("bob"),
                  "reason_sha256": H, "dispute_utc": signed_at}
        world.market.dispute(S.seal(record, S.DOMAIN_DISPUTE, world.keys["bob"]).to_dict())
    assert world.market._jobs["job-1"].status == M.STATUS_REVIEW
    return world, files, world.market._jobs["job-1"].review_utc, signed_at
