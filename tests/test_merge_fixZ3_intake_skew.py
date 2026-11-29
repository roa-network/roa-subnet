"""FIX-Z part 3, finding Z3-3 (RC2 audit review M1: backward wall-clock skew). The market clock steps back a few seconds
right after a delivery (an NTP step); the payer's part acceptance / a party's dispute is taken live (its signed time is
within ANSWER_SKEW_SECONDS of the clock) and the Desk's intake receipt then names a time slightly BEFORE the delivery's
receipt time. Replay (_intake_time) refused any such receipt ('its time is before the delivery'), so every later start
STOPPED on an answer the live market had taken.

Now ONE bounded tolerance, the same as the signed time's (ANSWER_SKEW_SECONDS, 600 s, both ways): live takes an intake up
to 600 s before the delivery and refuses beyond it before anything changes (INTAKE_BEFORE_DELIVERY); replay takes exactly
that and never more (beyond it = STOP).

FAILS on CANDIDATE-RELEASE-2 (an earlier candidate tree): the restart after a 5 s / 600 s step back STOPS; a 601 s step back is
taken live. Keep guard (both trees): a receipt forged to -601 s stops every start.
Set-up copied from tests/test_merge_fixY3_intake_time.py (defs durable world, all three files, real restarts).
Written on a host without pytest: NOT run here; the test server decides.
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

REFUSED = getattr(M, "INTAKE_BEFORE_DELIVERY", "more than ANSWER_SKEW_SECONDS before the delivery")


def _answer(world, how, signed_at):
    if how == "part":
        return world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2, accept_utc=signed_at))
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": NETUID, "job_id": "job-1", "by": world.addr("bob"),
              "reason_sha256": H, "dispute_utc": signed_at}
    return world.market.dispute(S.seal(record, S.DOMAIN_DISPUTE, world.keys["bob"]).to_dict())


def _stepped_back(tmp_path, back, how="part"):
    """job-1 delivered; then the market clock steps back `back` seconds; the answer is signed at the delivery time."""
    world, files = U.durable_world(tmp_path)
    J._delivered(world)
    delivered = world.market._jobs["job-1"].delivered_utc
    assert delivered is not None
    world.clock.now = I._plus(delivered, -back)
    return world, files, delivered


@pytest.mark.parametrize("how", ["part", "dispute"])
@pytest.mark.parametrize("back", [1, 5, DEF.ANSWER_SKEW_SECONDS])
def test_fixZ3_3_an_answer_taken_after_a_small_clock_step_back_replays_with_the_same_review_time(tmp_path, how, back):
    world, files, delivered = _stepped_back(tmp_path, back, how)
    _answer(world, how, delivered)
    job = world.market._jobs["job-1"]
    live = job.review_utc
    assert job.status == M.STATUS_REVIEW and live == I._plus(delivered, -back)  # the Desk's clock, before the delivery
    due = world.market._review_due["job-1"]["due_utc"]
    for _ in range(2):
        world = U.restart(world, files)
        job = world.market._jobs["job-1"]
        assert job.review_utc == live and world.market._review_due["job-1"]["due_utc"] == due


@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixZ3_3_beyond_the_bound_the_live_answer_is_refused_and_nothing_changes(tmp_path, how):
    world, files, delivered = _stepped_back(tmp_path, DEF.ANSWER_SKEW_SECONDS + 1, how)
    before, units = files.read(), len(world.market.journal())
    with pytest.raises(M.MarketError, match="before the delivery"):
        _answer(world, how, world.clock.now)  # its signed time = the (stepped back) market clock: within the skew
    assert files.read() == before and len(world.market.journal()) == units
    job = world.market._jobs["job-1"]
    assert job.status == M.STATUS_DELIVERED and not job.disputed and world.market._pending == {}
    world.clock.now = delivered  # the clock is right again: the same answer is taken
    _answer(world, how, delivered)
    assert world.market._jobs["job-1"].status == M.STATUS_REVIEW
    U.restart(world, files)


def _receipt_at(world, files, when):
    """The Desk's intake receipt of job-1's answer re-signed by the Desk with received_utc = when (a forged file)."""
    raw = json.loads(files.read()[1])
    rows = raw[M.ANSWER_INTAKE_KEY]["job-1"]
    (answer, envelope), = rows.items()
    record = dict(S.parse(envelope).record())
    record["received_utc"] = when
    rows[answer] = S.seal(record, S.parse(envelope).domain, world.desk).to_dict()
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())


def test_fixZ3_3_keep_guard_replay_never_takes_a_receipt_beyond_the_bound(tmp_path):
    world, files, delivered = _stepped_back(tmp_path, 5)
    _answer(world, "part", delivered)
    U.gone(world)
    _receipt_at(world, files, I._plus(delivered, -(DEF.ANSWER_SKEW_SECONDS + 1)))  # 601 s: beyond the bound
    for _ in range(2):
        U.refused(world, files, M.ANSWER_INTAKE_BAD)
