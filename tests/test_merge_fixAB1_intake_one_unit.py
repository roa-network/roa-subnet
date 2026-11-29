"""FIX-AB part 1, item 6 (RC4 audits review M3, review M; RC3 review M3 carried; FIX-Z4-3 'the receipt is in the answer's own
unit'): at a start from the journal FILE, an answer that opened a review and its Desk intake receipt are taken ONLY as one
journal unit.

On CANDIDATE-RELEASE-4 (an earlier candidate tree) roa/economy/market.py _start_from_files flattened the units
(`entries = [item for unit in units for item in unit]`) and _replay_one only asked that the receipt be the NEXT record:
a journal file holding [answer] and [receipt] as two individually valid, hash-linked units started (live never writes
that: one unit [answer, receipt]). Now the unit of every entry goes into the replay and the pair must share it
(ANSWER_INTAKE_SPLIT). The in-memory replay (replay_journal) keeps the adjacency rule; the records a start takes from the
Desk file (a pending answer and the intake receipt of its first save) carry no unit and are taken as before.

- the split tests (part acceptance, dispute) FAIL on fixAA (the start took the split pair);
- keep guards (both trees): the whole unit restarts twice; a Desk file without its receipts still starts from the
  journal's unit. Set-up: tests/test_merge_fixZ4_intake_journal.py (defs durable world, all three files, real starts;
  the journal written back hash-linked with the Desk file's journal head removed, so only the replay decides).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import pytest

import _fixY2_util as U
import _fixZ4_util as Z4
import test_merge_fixY3_intake_time as IT
from roa.economy import market as M

SPLIT = "are in two journal units"


def _split_answer_unit(records):
    """[answer, receipt] -> [answer], [receipt]; every other unit as it is."""
    if len(records) == 2 and not Z4.is_intake(records[0]) and Z4.is_intake(records[1]):
        return [[records[0]], [records[1]]]
    return [records]


@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixAB1_6_an_answer_and_its_receipt_split_over_two_valid_units_stop_every_start(tmp_path, how):
    world, files, _live, _signed_at = IT._answered(tmp_path, -300, how)
    U.gone(world)
    sets = []
    for unit in Z4.units(files):
        sets.extend(_split_answer_unit(list(unit["records"])))
    assert len(sets) == len(Z4.units(files)) + 1  # exactly the answer's unit was split
    Z4.write_units(files, sets)
    for _ in range(2):
        text = U.refused(world, files, SPLIT)  # fixAA: the start took the pair (adjacent records)
        assert "job-1" in text and "a person must review" in text


@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixAB1_6_keep_guard_the_whole_unit_restarts_and_a_desk_without_receipts_still_starts(tmp_path, how):
    world, files, live, _signed_at = IT._answered(tmp_path, -300, how)
    last = Z4.units(files)[-1]["records"]
    assert len(last) == 2 and Z4.is_intake(last[1])  # live wrote ONE unit [answer, receipt]
    for _ in range(2):
        world = U.restart(world, files)
        assert world.market._jobs["job-1"].review_utc == live
    U.gone(world)
    Z4.drop_desk_intakes(files)
    U.boot(world, files)
    assert world.market._jobs["job-1"].review_utc == live and world.market.replay_notes() == []
