"""FIX-Z part 4, row Z-12 = Z4-3 (RC2 audits review M3, review L3, review L; FIX-Y3 finding 11; an owner ruling QA,
an owner ruling hold ids).

The Desk's signed INTAKE receipt of an answer that opens a review (a part acceptance, a Rail E refusal, a dispute) fixes
the review time live and at replay. CANDIDATE-RELEASE-2 (an earlier candidate tree) kept it in the Desk file ONLY: replay read
it from the Desk snapshot (_intake_time), so a start depended on that snapshot (a Desk file put back from an older copy,
or one that lost the key, STOPPED a journal that was whole). Now the receipt is ALSO a Desk-signed JOURNAL record, in the
answer's own unit right after it (roa.answer-intake/1 under the acceptance kind, roa.dispute-intake/1 under the dispute
kind); replay takes review_utc from the journal's receipt; the Desk copy stays as the crash copy of the first save and,
when present, must be that very receipt. An answer with no receipt right after it in the journal STOPS (no legacy form).

FAILS on fixY: the journal holds no receipt; a Desk file without its receipts STOPS the start there; a journal without
receipts starts there (Desk copy). Keep guards (both trees): a Desk copy that differs / a receipt beyond the 600 s bound
stops; the cut-before-the-unit recovery takes the answer once (fixY: one record, here two). Set-up copied from
tests/test_merge_fixY3_intake_time.py (defs durable world, all three files, real restarts).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import pytest

import _fixY2_util as U
import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
import test_merge_fixY3_intake_time as IT
from roa.economy import definitions as DEF
from roa.economy import market as M
from roa.economy import signed as S

MISSING = M.ANSWER_INTAKE_MISSING.split(" (")[0]


class _Z4Helper:
    """FIX-Z5: tests/_fixZ4_util (the FIX-Z4 test-only helper), imported when a test first uses it, NOT at collection.
    The must-fail copy of the older tree (the step script copies only tests/test_merge_fixZ*.py onto fixY) has no such
    helper: a module-level import made the whole file ONE collection error there, so its must-fail evidence did not
    count per test. Now each test fails on its own there (ModuleNotFoundError at its first Z4 use); on fixZ nothing
    changes (the same module, the same functions)."""

    def __getattr__(self, name):
        import _fixZ4_util

        return getattr(_fixZ4_util, name)


Z4 = _Z4Helper()


class Cut(Exception):
    """TEST: the power goes at this call."""


@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixZ4_3_the_answer_and_its_intake_receipt_are_one_journal_unit(tmp_path, how):
    """Fails on fixY: the answer's unit holds the answer alone (the receipt is in the Desk file only)."""
    world, files, live, _signed_at = IT._answered(tmp_path, -300, how)
    last = Z4.units(files)[-1]["records"]
    assert len(last) == 2 and not Z4.is_intake(last[0]) and Z4.is_intake(last[1])
    answer, receipt = S.parse(last[0]), S.parse(last[1])
    record = receipt.record()
    want = M.ANSWER_INTAKE_SCHEMA if how == "part" else M.DISPUTE_INTAKE_SCHEMA
    assert record["schema"] == want and receipt.domain == answer.domain and receipt.signer == world.market.desk_address
    assert record["answer_sha256"] == answer.payload_sha256 and record["received_utc"] == live
    desk = json.loads(files.read()[1])[M.ANSWER_INTAKE_KEY]["job-1"][answer.payload_sha256]
    assert desk == last[1]  # the Desk copy IS the journal's receipt, byte for byte
    for _ in range(2):
        world = U.restart(world, files)
        assert world.market._jobs["job-1"].review_utc == live


@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixZ4_3_a_desk_file_without_its_receipts_still_starts_from_the_journal(tmp_path, how):
    """An older Desk snapshot (no intake receipts): the start takes the review time from the journal. Fails on fixY: there
    the start STOPPED (ANSWER_INTAKE_MISSING: the receipt was in the Desk file only)."""
    world, files, live, signed_at = IT._answered(tmp_path, -300, how)
    due = world.market._review_due["job-1"]["due_utc"]
    U.gone(world)
    Z4.drop_desk_intakes(files)
    for _ in range(2):
        U.boot(world, files)
        job = world.market._jobs["job-1"]
        assert job.status == M.STATUS_REVIEW and job.review_utc == live and job.refusal_utc == signed_at
        assert world.market._review_due["job-1"]["due_utc"] == due and world.market.replay_notes() == []


@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixZ4_3_a_journal_without_the_receipt_stops_every_start(tmp_path, how):
    """The Desk copy alone is not enough: an answer with no receipt right after it STOPS. Fails on fixY: there the journal
    never held a receipt and the start took the Desk copy."""
    world, files, _live, _signed_at = IT._answered(tmp_path, -300, how)
    U.gone(world)
    Z4.drop_journal_intakes(files)
    for _ in range(2):
        text = U.refused(world, files, MISSING)
        assert "a person must review" in text
    Z4.drop_desk_intakes(files)  # neither file holds it: the same STOP
    U.refused(world, files, MISSING)


def test_fixZ4_3_a_receipt_before_its_answer_or_after_another_record_stops(tmp_path):
    """The receipt must be the record RIGHT AFTER its answer. Fails on fixY with another text (its replay table refused the
    receipt's schema)."""
    world, files, _live, _signed_at = IT._answered(tmp_path, -300)
    U.gone(world)
    Z4.map_journal(files, lambda records: list(reversed(records)) if any(map(Z4.is_intake, records)) else records)
    U.refused(world, files, "this Desk receipt follows no record")


def test_fixZ4_3_a_desk_copy_that_is_another_receipt_stops_the_start(tmp_path):
    """Both files hold a receipt of the answer, re-signed by the Desk with another time within the bound: the two files do
    not tell one story - STOP (ANSWER_INTAKE_BAD). Keep guard on fixY (there the Desk copy alone was read: no STOP for a
    time within the bound -> fails there)."""
    world, files, live, _signed_at = IT._answered(tmp_path, -300)
    U.gone(world)
    raw = json.loads(files.read()[1])
    rows = raw[M.ANSWER_INTAKE_KEY]["job-1"]
    (answer, envelope), = rows.items()
    rows[answer] = Z4.resign_intake(envelope, world.desk, received_utc=I._plus(live, 1))
    files.desk.write_bytes(json.dumps(raw, sort_keys=True).encode())
    U.refused(world, files, M.ANSWER_INTAKE_BAD)


def test_fixZ4_3_a_journal_receipt_beyond_the_bound_stops_every_start(tmp_path):
    """The journal's receipt re-signed by the Desk to 601 s before the delivery (the Desk copy gone): STOP - the receipt is
    held to the very bounds of the live intake (skew to the signed answer, FIX-Z3-3's delivery floor), now read from the
    journal. Fails on fixY with another text (its replay table refused the receipt's schema)."""
    world, files, _live, _signed_at = IT._answered(tmp_path, -300)
    delivered = world.market._jobs["job-1"].delivered_utc
    U.gone(world)
    Z4.drop_desk_intakes(files)
    beyond = I._plus(delivered, -(DEF.ANSWER_SKEW_SECONDS + 1))
    Z4.map_journal(files, lambda records: [Z4.resign_intake(item, world.desk, received_utc=beyond) if Z4.is_intake(item)
                                           else item for item in records])
    for _ in range(2):
        U.refused(world, files, M.ANSWER_INTAKE_BAD)


@pytest.mark.parametrize("how", ["part", "dispute"])
def test_fixZ4_3_a_cut_before_the_answers_unit_takes_answer_and_receipt_from_the_desk_once(tmp_path, monkeypatch, how):
    """The first Desk save (pending answer + receipt) is on disk, the journal unit is not: the next start takes BOTH from
    the Desk file and appends them as ONE unit; the review time is the live one; two clean restarts."""
    world, files = U.durable_world(tmp_path)
    J._delivered(world)
    world.clock.now = M.add_hours(world.clock.now, 1)
    units = len(Z4.units(files))

    def cut(self, records):
        raise Cut()

    monkeypatch.setattr(M.Marketplace, "_journal_append", cut)
    with pytest.raises(Cut):
        IT_answer(world, how, I._plus(world.clock.now, -300))
    monkeypatch.undo()
    live = world.clock.now
    assert len(Z4.units(files)) == units
    U.boot(world, files)
    notes = world.market.replay_notes()
    assert any("was taken from the Desk file" in note for note in notes)
    assert any(note.startswith("2 record(s) the journal file did not hold were appended") for note in notes)
    last = Z4.units(files)[-1]["records"]
    assert len(Z4.units(files)) == units + 1 and len(last) == 2 and Z4.is_intake(last[1])
    assert world.market._jobs["job-1"].review_utc == live
    for _ in range(2):
        world = U.restart(world, files)
        assert world.market._jobs["job-1"].review_utc == live


def IT_answer(world, how, signed_at):
    """The answer of IT._answered, taken at the current clock with the given signed time."""
    from _eco_util import H, NETUID

    if how == "part":
        return world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2, accept_utc=signed_at))
    record = {"schema": M.DISPUTE_SCHEMA, "netuid": NETUID, "job_id": "job-1", "by": world.addr("bob"),
              "reason_sha256": H, "dispute_utc": signed_at}
    return world.market.dispute(S.seal(record, S.DOMAIN_DISPUTE, world.keys["bob"]).to_dict())
