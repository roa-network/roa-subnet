"""FIX-Y part 3, finding 11 (rel1 audit 4 review M; an owner ruling QA, an owner ruling hold ids, an owner ruling cutoff).

Live accept() / dispute() open a review at the MARKET's clock (review_utc = now); the frozen replay
(merged/roa/economy/market.py _replay_one ACCEPT_SCHEMA / DISPUTE_SCHEMA) opened it at the party's SIGNED time, which
may be up to ANSWER_SKEW_SECONDS (600 s) away. So a restart moved the judges' decision deadline, and a valid signed
part decision bound to the live hold_id (part_hold_id_of hashes review_utc) stopped the next start. Now the Desk signs
an INTAKE receipt of the answer (its own clock) in the answer's first durable save (Desk file, ANSWER_INTAKE_KEY,
never pruned) and BOTH paths take review_utc from it; the signed filing time stays the refusal filing (cutoff).

The skew tests are EXPECTED to fail on the frozen tree (review_utc after a restart = the signed time; the start with a
decision on the live hold stops). Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
from _eco_util import H, NETUID
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S

SKEWS = [-300, 300]  # the signed time 5 minutes before / after the market's clock (both inside the 600 s skew)


def _answered(tmp_path, skew, how="part"):
    """job-1 (Rail E, delivered); one hour later its payer answers with a signed time `skew` seconds off the market
    clock: a PART acceptance (4000 bp, a dispute for the judges) or a supplier's dispute."""
    world, files = U.durable_world(tmp_path)
    J._delivered(world)
    world.clock.now = M.add_hours(world.clock.now, 1)
    signed_at = I._plus(world.clock.now, skew)
    if how == "part":
        world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2, accept_utc=signed_at))
    else:
        record = {"schema": M.DISPUTE_SCHEMA, "netuid": NETUID, "job_id": "job-1", "by": world.addr("bob"),
                  "reason_sha256": H, "dispute_utc": signed_at}
        world.market.dispute(S.seal(record, S.DOMAIN_DISPUTE, world.keys["bob"]).to_dict())
    job = world.market._jobs["job-1"]
    assert job.status == M.STATUS_REVIEW and job.review_utc == world.clock.now != signed_at
    assert job.refusal_utc == signed_at  # the filing time (the appeal cutoff) stays the signed one
    return world, files, job.review_utc, signed_at


@pytest.mark.parametrize("skew", SKEWS)
@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixY3_f11_a_restart_keeps_the_desk_intake_time_as_the_review_time(tmp_path, skew, how):
    """Fails on the frozen tree: after the restart review_utc is the signed time."""
    world, files, live, signed_at = _answered(tmp_path, skew, how)
    due = world.market._review_due["job-1"]["due_utc"]
    for _ in range(2):
        world = U.restart(world, files)
        job = world.market._jobs["job-1"]
        assert job.review_utc == live and job.refusal_utc == signed_at
        assert world.market._review_due["job-1"]["due_utc"] == due


@pytest.mark.parametrize("skew", SKEWS)
def test_fixY3_f11_a_signed_part_decision_on_the_live_hold_is_replayed_at_its_exact_deadline(tmp_path, skew):
    """Fails on the frozen tree: the decision names the hold_id of the live review time; the replayed job had the
    signed time, so the start stopped at the decision record ('the decision names another hold')."""
    world, files, live, _signed_at = _answered(tmp_path, skew)
    deadline = M.add_hours(live, DEF.REVIEW_DUE_HOURS)
    world.clock.now = deadline  # EXACTLY the judges' decision deadline (live): held
    world.market.tick()
    assert "job-1" in J._held_for_a_person(world.market)
    hold = M.Marketplace.part_hold_id_of("job-1", world.market._jobs["job-1"])
    U.boot(world, files)  # the hold, replayed (a real start from the files): the same hold id
    assert M.Marketplace.part_hold_id_of("job-1", world.market._jobs["job-1"]) == hold
    m = world.market
    m.apply_part_decision(I._part(m, M.PART_REOPEN, world.clock.now))  # moves no money
    world = U.restart(world, files)
    world = U.restart(world, files)
    assert world.market.status("job-1") == M.STATUS_REVIEW


def test_fixY3_f11_an_intake_receipt_that_does_not_hold_stops_the_start(tmp_path):
    """The receipt re-signed by the Desk with a time 700 s from the signed answer (beyond the 600 s skew the live
    intake allows): the start STOPS; nothing is written."""
    # FIX-Y4: skew -300, not 0. With 0 the signed time equals the market clock and _answered's own precondition
    # (review_utc == clock.now != signed_at) can never hold; -300 is the same skew the other intake tests use.
    world, files, _live, signed_at = _answered(tmp_path, -300)
    ledger, desk, journal = files.read()
    raw = json.loads(desk)
    rows = raw[M.ANSWER_INTAKE_KEY]["job-1"]
    (answer, envelope), = rows.items()
    record = dict(S.parse(envelope).record())
    record["received_utc"] = I._plus(signed_at, 700)  # 700 s from the signed answer: beyond ANSWER_SKEW_SECONDS (600)
    rows[answer] = S.seal(record, S.DOMAIN_ACCEPT, world.desk).to_dict()
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())
    U.refused(world, files, M.ANSWER_INTAKE_BAD)


def test_fixY3_f11_no_intake_receipt_is_old_history_only(tmp_path, monkeypatch):
    """No receipt. FIX-Z1-a (an owner ruling QB, 615 inventory: no legacy journal exists): there is no old-history branch any
    more - the start STOPS on every marketplace, whatever the answer's signed time (the name is kept for the diff trail).
    FIX-Z4-3 (RC2 audits review M3, review L3, review L; CHANGED by design): the receipt is ALSO a journal record right after
    the answer, so 'no receipt' now means: neither the journal nor the Desk file holds it (a Desk file without it alone
    starts from the journal: tests/test_merge_fixZ4_intake_journal.py)."""
    import _fixZ4_util as Z4

    world, files, _live, signed_at = _answered(tmp_path, -300)
    U.gone(world)
    Z4.drop_journal_intakes(files)
    ledger, desk, journal = files.read()
    raw = json.loads(desk)
    raw.pop(M.ANSWER_INTAKE_KEY)
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())
    assert not hasattr(M, "TWO_KEY_RELEASE_UTC")
    U.refused(world, files, M.ANSWER_INTAKE_MISSING.split(" (")[0])
