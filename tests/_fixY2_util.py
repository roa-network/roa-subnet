"""FIX-Y part 2 (release 27 Nov, rel1 audit findings 3, 5, 6, 7): shared helpers of tests/test_merge_fixY2_*.py.

A Rail E part-acceptance dispute HELD for a person (an owner ruling QA; FIX-G / FIX-H / FIX-I), on a marketplace
that keeps ALL THREE files (escrow ledger file, Desk file, journal file: judges v15 S1c). A restart here is a REAL
restart: the running process is gone (its writer lock given back, as test_judges_v15_s1c.Host.gone does), the ledger
is loaded again from its file and a new marketplace starts from the Desk file and the journal file.

The decisions are signed by the throwaway PERSON key of test_merge_fixI_part_decisions (no names, no secrets).
Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import test_defs_j1_j7 as J
import test_merge_fixI_part_decisions as I
from _eco_util import APPEAL_JUDGES, appeal_answer_of, make_world
from roa.common.keys import signer_key_type
from roa.economy import definitions as DEF
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy import signed as S

PERSON = I.PERSON
GONE = "TEST: the process that ran this marketplace is gone"


class Files:
    """The three files of one validator host (the marketplace writes them; the test only reads them)."""

    def __init__(self, folder: Path):
        self.ledger, self.desk, self.journal = folder / "escrow.json", folder / "desk.json", folder / "journal.jsonl"

    def read(self):
        return tuple(path.read_bytes() if path.exists() else None for path in (self.ledger, self.desk, self.journal))

    def lane(self, job_id="job-1"):
        """The job's judging record in the Desk FILE (None when it was pruned)."""
        return (json.loads(self.desk.read_bytes()).get(M.JOB_LANES_KEY) or {}).get(job_id)

    def part_accepted(self, job_id="job-1"):
        """The part decisions' acceptance times kept in the Desk FILE (FIX-G PART_ACCEPTED_KEY), or None."""
        lane = self.lane(job_id)
        return None if lane is None else lane.get(M.PART_ACCEPTED_KEY)


def market(world, files):
    """The marketplace of test_merge_fixI_part_decisions._market, with its three files."""
    return M.Marketplace(netuid=world.market._netuid, params=world.params, members=world.members, ledger=world.ledger,
                         oracle=world.oracle, desk=world.desk, clock=world.clock, seed_of=lambda job_id: b"\x07" * 32,
                         category_decision=J._decision(world, DEF.CATEGORIES), category_signer=world.addr("registry"),
                         appeal_judges=APPEAL_JUDGES, appeal_answer_of=appeal_answer_of,
                         desk_counter_path=str(files.desk), journal_path=str(files.journal), ledger_path=str(files.ledger),
                         hold_decision_signer=PERSON.ss58_address, hold_decision_key_type=signer_key_type(PERSON))


def durable_world(tmp_path):
    world = make_world()
    files = Files(Path(tmp_path))
    world.market = market(world, files)  # before any entry: the ledger file is made at this start
    return world, files


def held(tmp_path):
    """job-1 (Rail E, judges-checked, delivered); the payer accepts a PART (4000 bp: a dispute, an owner ruling); no verdict by
    the judges' decision deadline: HELD for a person (an owner ruling QA). The clock stands AT that deadline."""
    world, files = durable_world(tmp_path)
    J._delivered(world)
    world.market.accept(world.acceptance("ann", "job-1", 4000, criterion=2))
    deadline = M.add_hours(world.market._jobs["job-1"].review_utc, DEF.REVIEW_DUE_HOURS)
    world.clock.now = deadline
    world.market.tick()
    assert "job-1" in J._held_for_a_person(world.market)
    return world, files, deadline


def gone(world):
    """The running process is gone: the operating system gives its lock back (as s1c Host.gone)."""
    old = world.market
    old._release_writer_lock()
    if old._write_stop is None:
        old._write_stop = GONE


def boot(world, files):
    """A NEW process on the same files: the ledger from its file, then the marketplace from its Desk and journal files."""
    gone(world)
    world.ledger = E.EscrowLedger.load(files.ledger, world.oracle, world.clock)
    world.market = market(world, files)
    return world


def restart(world, files):
    """A restart that must succeed and change nothing: the same statuses, the same journal, no note."""
    old = world.market
    statuses = {job_id: old.status(job_id) for job_id in old._jobs}
    journal, before = old.journal(), files.read()
    boot(world, files)
    new = world.market
    assert {job_id: new.status(job_id) for job_id in new._jobs} == statuses
    assert new.journal() == journal and new.replay_notes() == []
    assert files.read()[2] == before[2]  # the journal file took nothing
    return world


def refused(world, files, match):
    """A start that must STOP for a person: no marketplace is built and no file is changed."""
    gone(world)
    before = files.read()
    ledger = E.EscrowLedger.load(files.ledger, world.oracle, world.clock)
    with pytest.raises(M.MarketStopped, match=match) as caught:
        world.ledger = ledger
        market(world, files)
    assert files.read() == before
    return str(caught.value)


def save_ledger(world, files):
    """A closure the escrow ledger alone made reaches the ledger FILE (a bound ledger wrote it itself already)."""
    if getattr(world.ledger, "durable_path", None) is None:
        world.ledger.save(files.ledger)


def closing(market, job_id="job-1"):
    """The last closing record (settlement or refund) of job_id in the market's journal."""
    rows = [S.parse(item).record() for item in market.journal()]
    rows = [row for row in rows if row.get("job_id") == job_id and row["schema"] in (M.SETTLEMENT_SCHEMA, M.REFUND_SCHEMA)]
    assert rows, "no closing record of the job in the journal"
    return rows[-1]
