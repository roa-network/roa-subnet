"""FIX-Y part 2, finding 5 (rel1 audits 1 review M / 2 review M / 4 review H / 6 review M; an owner ruling with
an owner ruling): a person's PART-dispute pay or refund decision is used to move money only while it is less than 72
hours old at the moment the escrow LEDGER records the movement (its own clock reading, inside its lock:
_movement_gate), as the held-judges decision; and the closing record carries that very moment.

Written to FAIL on the frozen tree (merged/roa/economy/market.py L11398: _movement_gate returned {} for every part
decision): there settle() asked the 72 hours of its own earlier reading only, the ledger wrote its later one, so
- settle() at 71:59:59 with the ledger reading 72:00:00 MOVED the money (and the next start refused that close);
- a REFUND_WHOLE wrote its refund record with settle()'s reading, not the ledger entry's (L11119 `now`).
(The PAY_ACCEPTED_PART case of the moment test passes on the frozen tree too: its settlement record already took the
ledger entry's time; kept as a guard.) Real files and restarts. NOT run on the writing host: the test server decides.
"""

from __future__ import annotations

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
from roa.economy import market as M

FINAL = {M.PART_PAY: M.STATUS_SETTLED, M.PART_REFUND: M.STATUS_REFUNDED}
H72 = 72 * 3600


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_merge_fixY2_f5_settle_at_71_59_59_with_the_ledger_at_72_00_00_moves_nothing(tmp_path, monkeypatch, outcome):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    _signed, decided = I._unused_pay(monkeypatch, world, outcome)  # in force, unused
    world.clock.now = I._plus(decided, H72 - 1)  # settle() reads 71:59:59 (its early check passes)
    world.ledger._clock = lambda: I._plus(decided, H72)  # the ledger's own reading: exactly 72:00:00
    before, head, balances = files.read(), world.ledger.head_hash(), J._balances(world)
    with pytest.raises(M.MarketError, match="too old") as caught:
        m.settle("job-1")
    assert not isinstance(caught.value, M.MarketStopped) and m._write_stop is None  # a refusal like any other
    # nothing written, nothing moved: the staged plan was put back (_unstage_refused_plan), the files byte for byte
    assert world.ledger.head_hash() == head and J._balances(world) == balances and files.read() == before
    assert m.status("job-1") == M.STATUS_ACCEPTED and m._jobs["job-1"].part_outcome == outcome
    assert world.ledger.job_locked("job-1") is not None
    world.ledger._clock = world.clock
    world = U.restart(world, files)  # the start does not stop (frozen tree: it stops on its own ledger close)
    assert world.market.status("job-1") == M.STATUS_ACCEPTED


@pytest.mark.parametrize("outcome", [M.PART_PAY, M.PART_REFUND])
def test_merge_fixY2_f5_at_71_59_59_on_the_ledger_the_money_moves_and_every_record_says_that_moment(
        tmp_path, monkeypatch, outcome):
    world, files, _deadline = U.held(tmp_path)
    m = world.market
    _signed, decided = I._unused_pay(monkeypatch, world, outcome)
    world.clock.now = I._plus(decided, 3600)  # settle() reads 1 hour after the decision
    moment = I._plus(decided, H72 - 1)  # the ledger records at 71:59:59: still in time
    world.ledger._clock = lambda: moment
    m.settle("job-1")
    assert m.status("job-1") == FINAL[outcome]
    assert world.ledger.entries[-1].time == moment
    record = U.closing(m)
    assert record["refunded_utc" if outcome == M.PART_REFUND else "settled_utc"] == moment  # frozen (refund): settle()'s
    assert record["escrow_entry_hash"] == world.ledger.entries[-1].hash
    world.ledger._clock = world.clock
    world.clock.now = I._plus(moment, 60)
    world = U.restart(world, files)  # the one-moment check (DECIDED_CLOSE_TIME) holds for the part decision too
    assert world.market.status("job-1") == FINAL[outcome]
