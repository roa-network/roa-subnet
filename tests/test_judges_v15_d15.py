"""Judges v15, an owner decision (the two open points S1c left for the market's files).

(a) The Desk file says how much of the journal file it has SEEN (units + the hash of that unit). A lower bound,
    checked at every start: a journal file that was cut at a line end, lost or replaced no longer starts. The
    journal's own hash chain cannot see a cut at a line end; until now only a finished job's marker or the escrow
    ledger could, and a cut-off acceptance, delivery or verdict went unseen.
(b) ONE process per set of files: a lock beside the journal file, taken before any file is read and held until
    close(). A second marketplace on the same files does not start (until now it was noticed at its first write).

Real files and real restarts, with the helpers of test_judges_v15_s1c.py.

Two kinds of test, told apart by name:
- every test NOT named test_v15_keep_* fails on the S1c market code: it is the must-fail evidence. Said plainly:
  on S1c code many of them fail on a NAME that is not there yet (M.JOURNAL_HEAD_KEY, close()), before they reach
  the old behaviour; that each check is pinned is shown by the mutation run (the check removed = a test fails);
- the two tests named test_v15_keep_* guard what S1c already did (a Desk file that has seen nothing leaves the
  start to the replay; the replay's own text comes first). They are no must-fail evidence, and they cannot be
  run against the S1c code as they stand: they use the new key's name and the Host helper as decision 15
  changed it (it calls close())."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

import test_judges_v15_s1c as s1c
from _eco_util import NETUID
from roa.common.canonical import hash_canonical
from roa.economy import escrow as E
from roa.economy import market as M
from roa.economy.params import launch_params

CLOSE, Host, PowerCut = s1c.CLOSE, s1c.Host, s1c.PowerCut
LATER = "2026-11-25T00:00:00Z"
end_every_process = s1c.end_every_process  # the same clean-up for this file: no lock is left held after a test


def _seen(host):
    return json.loads(host.desk.read_text()).get(M.JOURNAL_HEAD_KEY)


def _lines(data):
    return data.split(b"\n")[:-1]


def _join(lines):
    return b"".join(line + b"\n" for line in lines)


def _two_jobs(tmp_path, last="pay j"):
    """Job j accepted by its buyer (5 units), job k posted and bid on (2 units), then one more step that saves the
    Desk file right before its own unit 8: j is PAID (a finished-job marker), or k is AWARDED (no marker at all).
    Either way the Desk file has seen 7 units."""
    host, w = s1c._accepted(tmp_path)
    s1c._post(w, "k", ("cy",), deadline_utc=LATER)
    if last == "pay j":
        assert w.market.settle("j") is not None
    else:
        w.clock.now = w.market.bid_close("k")
        w.market.award(w.award("ann", "k", "cy"))
        assert M.TERMINAL_KEY not in json.loads(host.desk.read_text())
    units = host.units()
    assert len(units) == 8 and _seen(host) == {"units": 7, "hash": units[6]["hash"]}
    return host, w, units


# ================================================================ (a) the journal head the Desk file has seen

def test_v15_d15_every_desk_save_names_the_journal_head_it_has_seen(tmp_path):
    host, w = s1c._first(tmp_path)
    m = w.market
    assert M.JOURNAL_HEAD_KEY == "_journal_head" and not host.desk.exists()
    s1c._post(w, "j")
    w.clock.now = CLOSE
    m.award(w.award("ann", "j", "bob"))  # the award saves the Desk file (its draw) BEFORE its own unit is written
    units = host.units()
    assert len(units) == 3 and _seen(host) == {"units": 2, "hash": units[1]["hash"]}  # a lower bound: 2 of 3
    assert units[1]["hash"] == hash_canonical({name: units[1][name] for name in ("schema", "seq", "prev", "records")})
    s1c._deliver(w, "j")
    m.accept(w.acceptance("ann", "j"))
    # FIX-I (NC-F7; DEFS r14 H1, kept by the merge): the acceptance SAVES the Desk file (the lock-life record) before its
    # own unit is written, so the Desk names the 4 units it had seen then (still a lower bound: 4 of 5)
    units = host.units()
    assert len(units) == 5 and _seen(host) == {"units": 4, "hash": units[3]["hash"]}
    assert m.settle("j") is not None
    units = host.units()
    # FIX-N M-2 (an owner ruling, judges S1b decision 10): the finished-job marker is saved BEFORE the closing unit
    # again (FIX-M had 6: the merge saved it after); every Desk save of the settle comes before its unit: seen 5
    assert len(units) == 6 and _seen(host) == {"units": 5, "hash": units[4]["hash"]}
    m._save_desk_counts()
    assert _seen(host) == {"units": 6, "hash": units[5]["hash"]} == {"units": m.journal_file()["units"], "hash": m.journal_file()["head"]}
    # before the first unit the head is the genesis hash
    other = Host(tmp_path / "other")
    other.folder.mkdir()
    fresh = other.boot()
    fresh.market._save_desk_counts()
    assert _seen(other) == {"units": 0, "hash": M.JOURNAL_GENESIS_HASH}
    host.restart(w, CLOSE)


def test_v15_d15_a_journal_cut_at_a_line_end_does_not_start(tmp_path):
    """The hole S1c named (open point O1): job j's acceptance and job k are cut off at a line end. The chain of
    what is left is whole and every record replays; S1c started and said nothing about the lost acceptance
    (no finished job, so no marker to miss it; job k's escrow lock was a note)."""
    host, w, units = _two_jobs(tmp_path, last="award k")
    now = w.clock.now
    ledger, desk, journal = host.files()
    lines = _lines(journal)
    for keep in (6, 4, 1):
        host.files(ledger, desk, _join(lines[:keep]))
        text = host.refused(f"the journal file holds {keep} unit\\(s\\), fewer than the 7 the Desk file last saw: it was "
                            "cut at a line end, lost, or put back from an older copy", now=now)
        assert text.startswith("the marketplace does not start: ") and "nothing was changed (a person must review)" in text
    # the same with the cut start of the next unit behind it: nothing is removed by a start that fails
    host.files(ledger, desk, _join(lines[:6]) + lines[6][:40])
    host.refused("the journal file holds 6 unit\\(s\\), fewer than the 7 the Desk file last saw", now=now)
    # exactly what the Desk file has seen is enough: the award's own unit may be missing (a crash right after its
    # Desk save); that step was never acknowledged
    host.files(ledger, desk, _join(lines[:7]))
    assert host.boot(now).market.status("k") == M.STATUS_OPEN
    host.files(ledger, desk, journal)
    host.restart(w, now)  # the whole file starts


def test_v15_d15_a_lost_journal_beside_open_jobs_does_not_start(tmp_path):
    """No finished job, so no marker: an empty or missing journal file gave S1c a start with two notes about
    escrow locks and no job in memory."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "j")
    w.clock.now = CLOSE
    w.market.award(w.award("ann", "j", "bob"))
    s1c._deliver(w, "j")
    ledger, desk, journal = host.files()
    # FIX-I (NC-F7): the merged Desk file may carry the marker lane EMPTY; what counts is that no job has a marker
    # FIX-R: merged DEFS r14 (lock-life record, as FIX-I NC-F7 for the acceptance): the delivery SAVES the Desk file
    # before its own unit is written, so the Desk names the 3 units it had seen then (still a lower bound: 3 of 4)
    assert not json.loads(desk).get(M.TERMINAL_KEY) and _seen(host)["units"] == 3
    for lost in (b"", None):
        host.files(ledger, desk, lost)
        host.refused("the journal file holds 0 unit\\(s\\), fewer than the 3 the Desk file last saw")
    host.files(ledger, desk, journal)
    host.restart(w, CLOSE)


def test_v15_d15_a_journal_file_that_was_written_again_does_not_start(tmp_path):
    host, w, units = _two_jobs(tmp_path)
    ledger, desk, journal = host.files()
    sets = [unit["records"] for unit in units]
    assert s1c._chain(sets) == journal
    # the same records in the same order and as many units, grouped another way: every record replays, the chain
    # is whole - and it is not the file the Desk file has seen
    again = s1c._chain([sets[0][:1], sets[0][1:]] + sets[1:6] + [sets[6] + sets[7]])
    assert len(_lines(again)) == 8 and again != journal
    host.files(ledger, desk, again)
    host.refused("the journal file is not the one the Desk file last saw \\(its unit 7 is another unit\\): it was replaced "
                 "or written again")
    host.files(ledger, desk, journal)
    host.restart(w, CLOSE)


def test_v15_d15_the_head_is_a_lower_bound_every_crash_between_the_two_files_still_starts(tmp_path, monkeypatch):
    host, w, units = _two_jobs(tmp_path)
    # the payment's own crash: the Desk file was saved (it has seen 7), the journal never took unit 8
    ledger, desk, journal = host.files()
    host.files(ledger, desk, _join(_lines(journal)[:7]))
    new = host.boot(CLOSE)
    assert new.market.status("j") == M.STATUS_SETTLED and len(host.units()) == 8  # taken from the marker, appended
    assert _seen(host)["units"] == 7  # no file but the journal was touched by the start
    # a step dies between its Desk save and its journal write: the Desk file has seen exactly what the journal holds
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", s1c._die)
        with pytest.raises(PowerCut):
            new.market.post_job(new.seed_job("s", 2))
    held = len(host.units())
    assert _seen(host) == {"units": held, "hash": host.units()[-1]["hash"]}
    after = host.boot(CLOSE)
    assert sorted(after.market._jobs) == ["j", "k"] and len(after.market.replay_notes()) == 1  # the orphan lock of s
    # the Desk file has seen the LAST unit, and that unit lost only its line end (a write cut at its last byte):
    # the unit is whole, it counts, and it is the unit the Desk file saw
    after.market._save_desk_counts()
    ledger, desk, journal = host.files()
    assert _seen(host)["units"] == len(_lines(journal)) == held
    host.files(ledger, desk, journal[:-1])
    whole = host.boot(CLOSE)
    assert any("had no line end" in note for note in whole.market.replay_notes()) and host.journal.read_bytes() == journal


def test_v15_d15_a_start_makes_the_journal_it_read_durable_before_a_desk_save_can_name_it(tmp_path, monkeypatch):
    """The bound is only sound when the Desk file names units that are ON DISK. A unit whose writer died between
    its write and its fsync is in the file a new process reads; that process syncs the journal file at its start,
    before it counts the unit (S1c synced at a start only when it removed a cut tail or added a line end)."""
    host, w, units = _two_jobs(tmp_path)
    w.market.close()
    before = host.files()
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        events.append(("fsync", s1c._fd_name(fd)))
        return real_fsync(fd)

    def replace(source, target):
        events.append(("rename", os.path.basename(target)))
        return real_replace(source, target)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    new = host.boot(CLOSE)  # a plain start: nothing to remove, nothing to add
    # FIX-R: the merged start also makes the Desk file it read durable (fsync of the file and its folder, no
    # rename = no write). Kept: the journal file is synced at the start, and not one byte of any file changed
    assert ("fsync", "journal.jsonl") in events and not [event for event in events if event[0] == "rename"]
    assert host.files() == before  # synced; not one byte changed
    del events[:]
    new.market._save_desk_counts()
    assert events == [("fsync", "desk.json.tmp"), ("rename", "desk.json"), ("fsync", tmp_path.name)]
    assert _seen(host)["units"] == 8
    # a start whose journal sync FAILS does not start (it could not vouch for what it read)
    monkeypatch.undo()

    def no_sync(fd):
        if s1c._fd_name(fd) == "journal.jsonl":
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", no_sync)
    host.refused("the marketplace's files cannot be written at its start: Input/output error", M.MarketError)
    assert _lock_is_free(tmp_path / "journal.jsonl.lock")  # and a start that fails there holds nothing


def test_v15_d15_the_head_in_the_desk_file_never_moves_down_and_has_one_form(tmp_path):
    host, w, units = _two_jobs(tmp_path)
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    # a Desk file that has seen MORE than this journal file holds is not talked down by a save of a marketplace
    # that could never have started on it; the start refuses first
    ahead = dict(raw, **{M.JOURNAL_HEAD_KEY: {"units": 9, "hash": "ab" * 32}})
    host.files(ledger, json.dumps(ahead).encode(), journal)
    host.refused("the journal file holds 8 unit\\(s\\), fewer than the 9 the Desk file last saw")
    host.files(ledger, desk, journal)
    m = host.boot(CLOSE).market
    m._desk_journal_head = {"units": 9, "hash": "ab" * 32}  # as if the file said so: the save keeps the higher one
    m._save_desk_counts()
    assert _seen(host) == {"units": 9, "hash": "ab" * 32}
    # one form only; anything else is a malformed Desk file (no start, nothing changed)
    host.gone()
    for bad in ({"units": -1, "hash": "ab" * 32}, {"units": True, "hash": "ab" * 32}, {"units": "7", "hash": "ab" * 32},
                {"units": 7, "hash": "AB" * 32}, {"units": 7, "hash": "ab" * 31}, {"units": 7}, {"hash": "ab" * 32},
                {"units": 7, "hash": "ab" * 32, "bytes": 1}, {"units": 0, "hash": "ab" * 32},
                {"units": 7, "hash": M.JOURNAL_GENESIS_HASH}, {"units": -1, "hash": M.JOURNAL_GENESIS_HASH},
                [7, "ab" * 32], "7", 7):
        host.files(ledger, json.dumps(dict(raw, **{M.JOURNAL_HEAD_KEY: bad})).encode(), journal)
        host.refused("the Desk counter file is malformed \\(journal head\\)", M.MarketError)
    host.files(ledger, json.dumps(dict(raw, **{M.JOURNAL_HEAD_KEY: None})).encode(), journal)
    assert host.boot(CLOSE).market.status("j") == M.STATUS_SETTLED  # null = it has seen nothing


def test_v15_d15_a_marketplace_without_a_journal_file_writes_no_head_and_hands_back_one_it_read(tmp_path):
    host, w, units = _two_jobs(tmp_path)
    seen = _seen(host)
    host.gone()

    def plain(path, ledger=None):
        # FIX-R: merged DEFS fix9 M1 - a Desk file whose outbox names a ledger close loads only beside that ledger
        # (an empty book is refused: "the outbox holds an output of a ledger close that the ledger does not have")
        return M.Marketplace(netuid=NETUID, params=launch_params(), members=w.members,
                             ledger=E.EscrowLedger(w.oracle, w.clock) if ledger is None else ledger,
                             oracle=w.oracle, desk=w.desk, clock=w.clock, desk_counter_path=str(path))

    other = plain(tmp_path / "plain-desk.json")
    other._save_desk_counts()
    assert M.JOURNAL_HEAD_KEY not in json.loads((tmp_path / "plain-desk.json").read_text())  # older forms stay as they were
    reader = plain(host.desk, E.EscrowLedger.load(host.ledger, w.oracle, w.clock))
    assert reader._desk_journal_head == seen
    reader._save_desk_counts()
    assert _seen(host) == seen


def test_v15_keep_d15_a_desk_file_that_has_seen_nothing_leaves_the_start_to_the_replay(tmp_path):
    """A Desk file from before v15, or none: no head, no check. What S1c did with a cut journal stays."""
    host, w, units = _two_jobs(tmp_path)
    ledger, desk, journal = host.files()
    unseen = json.loads(desk)
    del unseen[M.JOURNAL_HEAD_KEY]
    host.files(ledger, json.dumps(unseen).encode(), _join(_lines(journal)[:7]))
    new = host.boot(CLOSE)
    assert new.market.status("j") == M.STATUS_SETTLED and len(new.market.replay_notes()) == 2
    # ... and so does its limit: without the head a journal cut further back starts, as it did in S1c
    (tmp_path / "b").mkdir()
    host, w, units = _two_jobs(tmp_path / "b", last="award k")
    now = w.clock.now
    ledger, desk, journal = host.files()
    unseen = json.loads(desk)
    del unseen[M.JOURNAL_HEAD_KEY]
    host.files(ledger, json.dumps(unseen).encode(), _join(_lines(journal)[:4]))
    cut = host.boot(now)
    assert cut.market.status("j") == M.STATUS_DELIVERED and sorted(cut.market._jobs) == ["j"]
    assert cut.market.replay_notes() == [f"job k: {s1c.ORPHAN} (a person must review)"]


def test_v15_keep_d15_the_replays_own_text_comes_first(tmp_path):
    host, w, units = _two_jobs(tmp_path)
    ledger, desk, journal = host.files()
    host.files(ledger, desk, b"")  # also fewer units than the Desk file saw; the replay names the finished job
    host.refused("replay STOPPED at the Desk file's marker of finished job j: the Desk file marks this job as finished but "
                 "the journal does not hold it")


# ================================================================ (b) one process per set of files

def _descriptors_on(path):
    """How many descriptors of THIS process are open on this very path (by path, never by descriptor number:
    a number that was closed can be handed out again to anything)."""
    count = 0
    for name in os.listdir("/proc/self/fd"):
        try:
            count += os.readlink(f"/proc/self/fd/{name}") == str(path)
        except OSError:
            pass  # the descriptor of the listing itself, already closed
    return count


def _lock_is_free(path):
    """Asked from ANOTHER process: can the lock beside the journal file be taken right now?"""
    code = ("import fcntl, os, sys\n"
            "fd = os.open(sys.argv[1], os.O_RDWR)\n"
            "try:\n"
            "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "except BlockingIOError:\n"
            "    print('held')\n"
            "else:\n"
            "    print('free')\n")
    return subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, timeout=60).stdout.strip() == "free"


def test_v15_d15_a_second_marketplace_on_the_same_files_does_not_start(tmp_path):
    host, w = s1c._accepted(tmp_path)
    lock = tmp_path / ("journal.jsonl" + M.WRITER_LOCK_SUFFIX)
    assert M.WRITER_LOCK_SUFFIX == ".lock" and lock.exists() and lock.read_bytes() == b""
    assert not _lock_is_free(lock)  # a real lock of the operating system: another process cannot take it
    second = Host(tmp_path)  # another process on the same three files (this helper object has ended nothing)
    text = second.refused("another marketplace holds these files \\(one process per set of files; the lock beside the "
                          "journal file is taken\\)")
    assert text.startswith("the marketplace does not start: ") and "nothing was read or changed" in text
    assert w.market.settle("j") is not None  # the first one is untouched and works on
    second.refused("another marketplace holds these files")
    files = host.files()
    w.market.close()  # done: the files are given back
    assert host.files() == files and _lock_is_free(lock) and lock.exists()
    new = second.boot(CLOSE)
    assert new.market.status("j") == M.STATUS_SETTLED and new.market.replay_notes() == [] and not _lock_is_free(lock)
    Host(tmp_path).refused("another marketplace holds these files")


def test_v15_d15_the_lock_is_taken_before_any_file_is_read(tmp_path):
    host, w = s1c._accepted(tmp_path)
    ledger, desk, journal = host.files()
    # with the first process alive, the three files are made unreadable for a start: the second start must not
    # get as far as reading any of them
    host.files(ledger, b"{not json", b"not a journal\n")  # (the test helper itself loads the ledger file)
    Host(tmp_path).refused("another marketplace holds these files")
    host.files(ledger, desk, journal)
    w.market.close()
    Host(tmp_path).boot(CLOSE)


def test_v15_d15_a_start_that_fails_gives_the_lock_back(tmp_path):
    host, w = s1c._accepted(tmp_path)
    ledger, desk, journal = host.files()
    lock = tmp_path / "journal.jsonl.lock"
    w.market.close()
    # each of these starts fails AFTER it took the lock, at another place; none may keep it
    fresh = E.EscrowLedger(w.oracle, w.clock)
    for files, match, error, over in (
            ((ledger, b"{not json", journal), "the Desk counter file cannot be read", M.MarketError, {}),
            ((b"{not json", desk, journal), "the escrow ledger file cannot be read", M.MarketError, {"ledger": fresh}),
            ((ledger, desk, b"not a journal\n"), "the marketplace does not start: line 1 of the journal file", M.MarketStopped, {}),
            ((ledger, desk, _join(_lines(journal)[:3])), "replay STOPPED at", M.MarketStopped, {"desk": s1c._key("another desk")}),
            # FIX-R: the Desk file's pending copy of the acceptance (FIX-H NC-F3) is replayed and refused first
            ((ledger, desk, _join(_lines(journal)[:1])), "the journal file holds 1 unit\\(s\\), fewer than|replay STOPPED at the "
             "pending record of job j in the Desk file", M.MarketStopped, {})):
        host.files(*files)
        Host(tmp_path).refused(match, error, **over)
        assert _lock_is_free(lock), match
    host.files(ledger, desk, journal)
    assert Host(tmp_path).boot(CLOSE).market.status("j") == M.STATUS_ACCEPTED


def test_v15_d15_one_lock_for_every_name_of_the_same_journal_file(tmp_path):
    (tmp_path / "real").mkdir()
    host, w = s1c._accepted(tmp_path / "real")
    os.symlink(tmp_path / "real", tmp_path / "link")
    through_link = Host(tmp_path / "link")  # the same three files by another name
    through_link.refused("another marketplace holds these files")
    assert not (tmp_path / "link" / "journal.jsonl.lock").is_symlink() and (tmp_path / "real" / "journal.jsonl.lock").exists()
    # the journal file itself under another name (a link to it): still the one lock, beside the REAL file
    os.symlink(tmp_path / "real" / "journal.jsonl", tmp_path / "real" / "alias.jsonl")
    Host(tmp_path / "real").refused("another marketplace holds these files", journal_path=str(tmp_path / "real" / "alias.jsonl"))
    assert not (tmp_path / "real" / "alias.jsonl.lock").exists()
    # another set of files is another lock
    (tmp_path / "other").mkdir()
    Host(tmp_path / "other").boot()
    w.market.close()
    # FIX-R: merged DEFS r18 - a book is bound and written at its REAL path only: the start through the link is
    # refused (no file changed, the lock given back); the same files start under their real name
    through_link.refused("the Desk counter file is not bound to this path", M.MarketError)
    assert _lock_is_free(tmp_path / "real" / "journal.jsonl.lock")
    assert Host(tmp_path / "real").boot(CLOSE).market.status("j") == M.STATUS_ACCEPTED


def test_v15_d15_a_closed_marketplace_takes_nothing_more_and_still_answers_reads(tmp_path):
    host, w = s1c._accepted(tmp_path)
    m = w.market
    files, journal, state = host.files(), m.journal(), s1c._state(m)
    m.close()
    m.close()  # again: nothing happens
    assert M.CLOSED_REASON == "it was closed: close() gave its files back"
    for name, call in s1c._every_call(w).items():
        with pytest.raises(M.MarketStopped, match="STOPPED \\(it was closed: close\\(\\) gave its files back\\)") as stopped:
            call()
        # closed in good order: nothing is behind, so the text of a failed write is not used
        assert "start a new marketplace from the files" in str(stopped.value) and "memory may be ahead" not in str(stopped.value), name
    assert host.files() == files and m.journal() == journal and s1c._state(m) == state
    assert m.status("j") == M.STATUS_ACCEPTED and m.journal_file()["units"] == 5 and m.replay_notes() == []
    # a marketplace that stopped over a failed write keeps that reason when it is closed, and gives the lock back
    again = host.boot(CLOSE)
    again.market._write_stop = "the journal file could not be written: test"
    again.market.close()
    with pytest.raises(M.MarketStopped, match="STOPPED \\(the journal file could not be written: test\\); memory may be ahead"):
        again.market.settle("j")
    assert _lock_is_free(tmp_path / "journal.jsonl.lock")
    # a marketplace without files has no lock; close() stops it all the same
    plain = M.Marketplace(netuid=NETUID, params=launch_params(), members=w.members, ledger=E.EscrowLedger(w.oracle, w.clock),
                          oracle=w.oracle, desk=w.desk, clock=w.clock)
    assert plain._writer_lock is None
    plain.close()
    with pytest.raises(M.MarketStopped, match="it was closed"):
        plain.close_bidding()


def test_v15_d15_the_lock_is_given_back_by_close_and_by_nothing_else_while_the_process_lives(tmp_path):
    """A marketplace that is merely dropped keeps its lock (no hidden release at some later moment): the one
    who wires it calls close(). close() closes the descriptor, not only the lock."""
    import gc

    host, w = s1c._accepted(tmp_path)
    lock = tmp_path / "journal.jsonl.lock"
    market = w.market
    fd = market._writer_lock
    assert isinstance(fd, int) and _descriptors_on(lock) == 1 and not _lock_is_free(lock)
    assert not hasattr(M.Marketplace, "__del__")
    host.running = None  # the test helper's own reference
    del w, market
    gc.collect()
    assert _descriptors_on(lock) == 1 and not _lock_is_free(lock)  # dropped, not closed: still held
    Host(tmp_path).refused("another marketplace holds these files")
    os.close(fd)  # the end of the process, played by the test: the operating system gives the lock back
    assert _descriptors_on(lock) == 0 and _lock_is_free(lock)
    again = Host(tmp_path).boot(CLOSE)
    assert _descriptors_on(lock) == 1
    again.market.close()
    # close() closes the descriptor itself (not only the lock on it): nothing of this process is open on the file
    assert again.market._writer_lock is None and _descriptors_on(lock) == 0 and _lock_is_free(lock)


def test_v15_d15_no_lock_no_start(tmp_path, monkeypatch):
    host, w = s1c._accepted(tmp_path)
    w.market.close()
    files = host.files()
    real_flock = M.fcntl.flock

    def no_locks(fd, operation):
        raise OSError(37, "No locks available")

    monkeypatch.setattr(M.fcntl, "flock", no_locks)
    Host(tmp_path).refused("the marketplace's files cannot be locked: No locks available", M.MarketError)
    monkeypatch.setattr(M.fcntl, "flock", real_flock)
    monkeypatch.setattr(M, "fcntl", None)
    Host(tmp_path).refused("no file locking on this platform: a marketplace with a journal file cannot be guarded", M.MarketError)
    monkeypatch.undo()
    real_open = os.open

    def no_lock_file(path, flags, *args, **kw):
        if str(path).endswith(M.WRITER_LOCK_SUFFIX):
            raise OSError(30, "Read-only file system")
        return real_open(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", no_lock_file)
    Host(tmp_path).refused("the marketplace's lock file cannot be opened: Read-only file system", M.MarketError)
    monkeypatch.undo()
    assert host.files() == files and Host(tmp_path).boot(CLOSE).market.status("j") == M.STATUS_ACCEPTED
