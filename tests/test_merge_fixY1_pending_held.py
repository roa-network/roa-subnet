"""FIX-Y part 1, finding 4 (an owner ruling; rel1 audits 1/4/6): a restart that finds a saved acceptance for a job the
journal does not hold HOLDS it: not taken, not dropped, the job id stays used, every start says so (note AND incident,
and the daily check lists it), and no sweep moves anything for it.

Written to FAIL on the frozen tree (merged/roa/economy/market.py): there the held id was only a local variable of the
replay, the closed-lock case said nothing, the sweeps paid the held job's saved plan, and the id could be used again.

The set-up: an accepted judges-free job j whose Desk copy of its acceptance is kept; the journal is emptied (lost), and
the Desk file has no journal head key (a Desk file that has seen no journal: nothing to check the journal against).
"""

from __future__ import annotations

import json

import pytest

from _eco_util import TAO
from roa.economy import market as M
from test_judges_v15_s1c import CLOSE, Host, _accepted, end_every_process  # noqa: F401 (the autouse fixture of that module)

ROA_JUDGES_OPEN_CATEGORIES = True  # FIX-Y4 / conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open (DEFS J4)


def _held(tmp_path):
    host, w = _accepted(tmp_path)  # job j, its buyer's full acceptance (the Desk file keeps the acceptance's copy)
    desk = json.loads(host.desk.read_bytes())
    assert M.PENDING_KEY in desk and "j" in desk[M.PENDING_KEY], "the set-up needs the Desk copy of the acceptance"
    copy = desk[M.PENDING_KEY]["j"]
    desk.pop(M.JOURNAL_HEAD_KEY, None)  # a Desk file that has seen no journal: nothing to check the journal against
    host.desk.write_bytes(json.dumps(desk, sort_keys=True).encode("utf-8"))
    host.journal.write_bytes(b"")  # the journal does not hold job j at all (lost, or cut back to nothing)
    return host, w, copy


def test_merge_fixY1_x1_a_held_acceptance_is_reported_kept_and_frozen_at_every_start_and_sweep(tmp_path):
    host, _w, copy = _held(tmp_path)
    new = host.boot(CLOSE)  # the start does not stop: the acceptance is held, the rest of the files replay
    notes = " | ".join(new.market.replay_notes())
    assert "the Desk file holds a pending acceptance of a job the journal does not hold; it was NOT taken and is kept" in notes
    assert (M.INCIDENT_PENDING_HELD, "j") in [(item.kind, item.job_id) for item in new.market.incidents()]
    assert [row["job_id"] for row in new.market.pending_acceptances_held()] == ["j"]
    assert any(line.startswith("job j:") and "pending acceptance" in line for line in new.market.hold_daily_check()["alerts"])
    # not taken: no job, and the copy is still the Desk file's (not dropped)
    assert "j" not in new.market._jobs and new.market._pending["j"] == copy
    assert new.ledger.job_locked("j") == ("TAO", TAO)
    # frozen: a sweep long after the deadline moves nothing for it (no review, lock or saved plan is applied)
    new.clock.now = "2027-03-01T00:00:00Z"
    head = new.ledger.head_hash()
    assert new.market.recover_deadlines() == []
    assert new.ledger.head_hash() == head and new.ledger.job_locked("j") == ("TAO", TAO)
    assert new.market._pending["j"] == copy
    # the id stays used: a new job of the same id is refused
    with pytest.raises(M.MarketError):
        new.market.post_job(new.job("ann", "j", 1))
    # a restart reports it again and still holds it
    again = host.boot(CLOSE)
    assert [row["job_id"] for row in again.market.pending_acceptances_held()] == ["j"]
    assert again.ledger.job_locked("j") == ("TAO", TAO)
