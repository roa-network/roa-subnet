"""Judges v15r2 (audit V15 of v15r1: review H1 / review H1 / review H1 / review H1, review L5, review L4 / review L2).

H1. A dispute (or a part acceptance, or a refusal) set its flag in the Desk file BEFORE its signed record reached the
    journal file. A crash between the two files left a job that was "disputed" in the Desk file and merely
    delivered in the journal; the next start kept it delivered, silence (or its buyer) could accept it, and it was
    paid with no verdict of the judges. v15r2: the Desk save that takes the flag carries the SIGNED record
    (Desk key "_pending"); the next start takes a copy the journal lacks through the same checks as a journal
    record. A dispute flag with no signed record anywhere is a STOP. And no acceptance but the judges' is taken
    for a disputed job (accept, acceptance by silence, settle).
L5. verdict() wrote the verdict's time and closed the open appeal in the Desk file before its journal record. Same
    fix: the signed verdict travels with that save and a crash is made whole. The time in a judging record is
    never copied onto a job.
L4. mark_appeal read the clock twice and checked the window one-sided; replay checks 0 <= elapsed <= 72 h on the
    signed time. Now one reading, the same window.

Real files and real restarts, with the helpers of test_judges_v15_s1c.py. A crash is a BaseException raised at one
of the durable calls on the market's three files (rename, write, fsync).

Two kinds of test, told apart by name:
- a test NOT named test_v15r2_keep_* fails on the v15r1 market code. The Desk key is written as the literal
  "_pending" here (not M.PENDING_KEY), so these tests reach the OLD BEHAVIOUR on v15r1 and fail there on what the
  code does, not on a missing name. The few that cannot (they read the new attribute _pending or the new text
  constant) say so in their docstring;
- test_v15r2_keep_* guard what v15r1 already did and must keep doing. They are no must-fail evidence."""

from __future__ import annotations

import inspect
import json
import os

import pytest

import test_judges_v15_s1c as s1c
from _eco_util import H, NETUID
from roa.economy import market as M
from roa.economy import signed as S

CLOSE, Host, PowerCut = s1c.CLOSE, s1c.Host, s1c.PowerCut
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file either
PENDING = "_pending"  # the Desk key, as a literal on purpose (see the module docstring)
T1 = "2026-11-17T00:00:00Z"   # a time inside the buyer's review window (the delivery is at CLOSE)
SILENT = "2026-11-19T13:00:00Z"  # more than accept_hours (72) after the delivery, before the deadline
# FIX-F (release merge 27 Nov; DEFS REVIEW_DUE_HOURS = 24): a job in review waits 24 hours for its panel verdict, so an
# answer that must still be decided by the judges AFTER the SILENT check is given inside the buyer's window and less
# than 24 hours before SILENT (at T1 its review would be overdue at SILENT: "the panel verdict is overdue")
ANSWERED = "2026-11-18T14:00:00Z"
DISPUTED = "this job is disputed: only a verdict of the judges decides it"
NO_RECORD = ("replay STOPPED at the persisted judging record of job j: the Desk file records a dispute of this job, but "
             "neither the journal nor the Desk file holds the signed record of it")


def _taken(job_id, domain):
    return f"job {job_id}: its {domain} record was taken from the Desk file (the journal did not hold it)"


def _appended(unit, records=1):
    return f"{records} record(s) the journal file did not hold were appended to it (unit {unit})"


def _recovered(job_id):
    """v15r3 (audit V15R2 F1): the note of a FIRST judges' verdict that a start took from the Desk file's copy. The
    start also writes the Desk's signed "recovered" record, so the unit it appends holds two records."""
    return (f"job {job_id}: a first verdict of the judges was RECOVERED at this start: tell both parties "
            "(verdict_notices_due), then record_verdict_notice; the job is not settled before its 72 hour appeal "
            "window has run")


def _delivered(tmp_path, *more):
    """Job j (and every job named in more): buyer-checked, awarded to bob at the bid close, delivered."""
    host, w = s1c._first(tmp_path)
    for job_id in ("j", *more):
        s1c._post(w, job_id)
    w.clock.now = CLOSE
    for job_id in ("j", *more):
        w.market.award(w.award("ann", job_id, "bob"))
        s1c._deliver(w, job_id)
    w.clock.now = T1
    return host, w


def _judged(tmp_path):
    """Job k: checked by the judges, awarded by rule at the bid close, delivered, its judging round fixed."""
    host, w = s1c._first(tmp_path)
    s1c._post(w, "k", ("bob", "cy", "dee"), check=M.CHECK_JUDGES)
    w.clock.now = CLOSE
    assert w.market.close_bidding() == ["k"]
    w.clock.now = T1
    s1c._deliver(w, "k")
    # FIX-F (an owner ruling, DEFS two keys an owner ruling; as FIX-B did in test_judges_v15r3._judged): the payer's key
    # turns first, so the judges' verdict that follows is the mark that decides the job (appealable, then paid)
    w.market.accept(w.acceptance("ann", "k"))
    w.market.fix_judge_round("k", 1000)
    return host, w


def _desk(host):
    return json.loads(host.desk.read_text())


def _between_the_files(monkeypatch, step):
    """The process dies after the Desk file was saved and before the journal unit is written."""
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", s1c._die)
        with pytest.raises(PowerCut):
            step()


def _cut(monkeypatch, host, step, at):
    """Run step; the process dies AT durable call number `at` (0 = the first) on the market's files: a rename, a
    write or an fsync of the ledger file, the Desk file, the journal file or their folder. Returns the names of
    the calls that were made before it died (all of them when it never died)."""
    made = []
    real_replace, real_write, real_fsync = os.replace, os.write, os.fsync
    ours = {"escrow.json.tmp", "escrow.json", "desk.json.tmp", "desk.json", "journal.jsonl", host.folder.name}

    def gate(kind, name):
        if name in ours:
            if len(made) == at:
                raise PowerCut()
            made.append((kind, name))

    def replace(source, target):
        gate("rename", os.path.basename(target))
        return real_replace(source, target)

    def write(fd, data):
        gate("write", s1c._fd_name(fd))
        return real_write(fd, data)

    def fsync(fd):
        gate("fsync", s1c._fd_name(fd))
        return real_fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        patch.setattr(os, "write", write)
        patch.setattr(os, "fsync", fsync)
        try:
            step()
        except PowerCut:
            pass
    return made


def _steps(host):
    """The six durable calls of a step that saves the Desk file and then writes one journal unit."""
    folder = host.folder.name
    return [("fsync", "desk.json.tmp"), ("rename", "desk.json"), ("fsync", folder),
            ("write", "journal.jsonl"), ("fsync", "journal.jsonl"), ("fsync", folder)]


def _answers(w):
    """The three signed answers that send a delivered job to the judges, each with the call that takes it."""
    return {"dispute": (S.DOMAIN_DISPUTE, lambda: w.market.dispute(w.dispute_record("bob", "j")),),
            "part acceptance": (S.DOMAIN_ACCEPT, lambda: w.market.accept(w.acceptance("ann", "j", 5000))),
            "refusal": (S.DOMAIN_ACCEPT, lambda: w.market.accept(w.acceptance("ann", "j", 0)))}


# ---------------------------------------------------------------- H1: the dispute's crash window

@pytest.mark.parametrize("answer", ["dispute", "part acceptance", "refusal"])
def test_v15r2_a_dispute_cut_between_the_desk_file_and_the_journal_goes_to_the_judges_all_the_same(tmp_path, monkeypatch, answer):
    host, w = _delivered(tmp_path)
    w.clock.now = ANSWERED  # FIX-F: the review's 24 hours still run at SILENT, when the judges decide below
    domain, step = _answers(w)[answer]
    units = len(host.units())
    _between_the_files(monkeypatch, step)
    # the Desk file holds the flag; the journal file ends at the delivery (v15r1's state after the crash, too)
    assert _desk(host)[M.JOB_LANES_KEY]["j"]["dispute"] is True and len(host.units()) == units
    crashed = host.files()
    w = host.boot(ANSWERED)  # FIX-F: the restart is at the answer's own time (never back in time)
    m = w.market
    # the dispute stands: the job is with the judges (v15r1: it was back to "delivered")
    assert m.status("j") == M.STATUS_REVIEW and m.judge_fields("j")["dispute"] is True
    # FIX-Z4-3 (RC2 audits review M3, review L3, review L; 1 -> 2 records by design): the answer is appended WITH the Desk's
    # intake receipt its first Desk save holds (one unit [answer, receipt], as live writes it)
    assert m.replay_notes() == [_taken("j", domain), _appended(units + 1, 2)]
    # the journal file holds the very record the party signed (not a record the Desk made up)
    assert len(host.units()) == units + 1 and host.records() == m.journal()
    record = S.parse(host.units()[-1]["records"][0]).record()
    assert record["schema"] == (M.DISPUTE_SCHEMA if answer == "dispute" else M.ACCEPT_SCHEMA)
    assert record.get("by", record.get("poster")) == (w.addr("bob") if answer == "dispute" else w.addr("ann"))
    assert host.units()[-1]["records"][0] == json.loads(crashed[1])[PENDING]["j"]
    # silence does not accept it, its buyer cannot accept it, and it cannot be paid
    w.clock.now = SILENT
    assert m.auto_accept() == [] and m.status("j") == M.STATUS_REVIEW
    with pytest.raises(M.MarketError, match="no delivery waiting for acceptance"):
        m.accept(w.acceptance("ann", "j"))
    with pytest.raises(M.MarketError, match="not ready to settle"):
        m.settle("j")
    w = host.restart(w, SILENT)  # the journal file tells the whole story now: nothing to report, nothing to change
    assert w.market.status("j") == M.STATUS_REVIEW
    w.market.verdict("j", 9000, M.METHOD_JUDGES, H)  # the judges (5 tier-S: the panel's side) decide
    w = host.restart(w, SILENT)
    assert w.market.settle("j") is not None
    final = host.restart(w, "2026-11-20T00:00:00Z")
    assert final.market.status("j") == M.STATUS_SETTLED and len(final.market.settled_jobs()) == 1
    assert final.market._jobs["j"].method == M.METHOD_JUDGES
    assert PENDING not in _desk(host)  # nothing is pending any more: the Desk file is back to its v15 form


@pytest.mark.parametrize("answer", ["dispute", "part acceptance", "refusal"])
def test_v15r2_a_cut_at_every_durable_call_of_a_dispute_leaves_it_whole_or_not_made(tmp_path, monkeypatch, answer):
    seen = set()
    for at in range(7):  # 6 durable calls; 6 = the step runs to its end
        folder = tmp_path / f"cut{at}"
        folder.mkdir()
        host, w = _delivered(folder)
        domain, step = _answers(w)[answer]
        units = len(host.units())
        made = _cut(monkeypatch, host, step, at)
        assert made == _steps(host)[:at]  # the Desk file first (with the copy), then the journal unit
        w = host.boot(T1)
        m = w.market
        on_disk = _desk(host)[M.JOB_LANES_KEY].get("j", {}).get("dispute", False)
        seen.add((m.status("j"), bool(m.replay_notes())))
        if at < 2:
            # the Desk file was never replaced: the answer was not made (its sender got no reply and sends it again)
            assert m.status("j") == M.STATUS_DELIVERED and on_disk is False and m.replay_notes() == []
            assert len(host.units()) == units
            step_again = _answers(w)[answer][1]
            step_again()
            assert m.status("j") == M.STATUS_REVIEW
        elif at < 4:
            # the Desk file holds the flag AND the signed record; the journal unit was never written
            assert m.status("j") == M.STATUS_REVIEW and on_disk is True
            assert m.replay_notes() == [_taken("j", domain), _appended(units + 1, 2)]  # FIX-Z4-3: + the intake receipt
        else:
            # the journal unit was written (a cut at its fsync or at the folder's still leaves it in the file)
            assert m.status("j") == M.STATUS_REVIEW and on_disk is True and m.replay_notes() == []
        if at >= 2:
            # the journal holds the record now (it did, or the start appended it): the copy goes with the next save
            m.fix_judge_round("j", 1000)
            assert PENDING not in _desk(host)
        # in every case: the flag and the status agree, the files and the memory tell one story, silence accepts nothing
        assert m.judge_fields("j")["dispute"] is True and host.records() == m.journal()
        w.clock.now = SILENT
        assert m.auto_accept() == [] and m.status("j") == M.STATUS_REVIEW
        host.restart(w, SILENT)
    assert seen == {(M.STATUS_DELIVERED, False), (M.STATUS_REVIEW, True), (M.STATUS_REVIEW, False)}


def test_v15r2_a_dispute_flag_without_its_signed_record_does_not_start(tmp_path, monkeypatch):
    """The state a v15r1 process left after the crash: the flag in the Desk file, no record anywhere."""
    host, w = _delivered(tmp_path)
    _between_the_files(monkeypatch, lambda: w.market.dispute(w.dispute_record("bob", "j")))
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw.pop(PENDING, None)
    assert raw[M.JOB_LANES_KEY]["j"]["dispute"] is True
    host.files(ledger, json.dumps(raw).encode(), journal)
    text = host.refused(NO_RECORD)
    assert text.endswith("nothing was changed (a person must review)")
    # the same flag WITH the journal record of the dispute starts (the flag alone was the problem)
    host.files(ledger, desk, journal)
    w = host.boot(T1)
    assert w.market.status("j") == M.STATUS_REVIEW


def test_v15r2_keep_an_appeal_sets_the_dispute_flag_too_and_still_starts(tmp_path):
    """mark_appeal writes the flag "dispute" beside "appeal" (v11). That job has no dispute record and must start."""
    host, w = _judged(tmp_path)
    w.market.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    w.market.mark_appeal("k")
    saved = _desk(host)[M.JOB_LANES_KEY]["k"]
    assert saved["dispute"] is True and saved["appeal"] is True and saved["appeal_open"] is True
    w = host.restart(w, "2026-11-17T03:00:00Z")
    assert w.market.status("k") == M.STATUS_REVIEW
    w.market.verdict("k", 9000, M.METHOD_JUDGES, H)
    w = host.restart(w, "2026-11-17T04:00:00Z")
    assert w.market.settle("k") is not None  # an appealed job (flag "dispute" set) is paid on the judges' verdict
    host.restart(w, "2026-11-18T00:00:00Z")


# ---------------------------------------------------------------- H1: the pending copy is checked like a journal record

def _cut_dispute(tmp_path, monkeypatch, *more):
    host, w = _delivered(tmp_path, *more)
    before = host.files()
    _between_the_files(monkeypatch, lambda: w.market.dispute(w.dispute_record("bob", "j")))
    return host, w, before, host.files()


def _with_pending(host, files, change):
    raw = json.loads(files[1])
    raw[PENDING] = change(raw[PENDING])
    host.files(files[0], json.dumps(raw).encode(), files[2])


def test_v15r2_a_pending_copy_under_another_job_is_refused(tmp_path, monkeypatch):
    host, w, _, cut = _cut_dispute(tmp_path, monkeypatch, "k")
    _with_pending(host, cut, lambda pending: {"k": pending["j"]})
    host.refused("replay STOPPED at the Desk file's pending record of job k: the Desk file holds a pending record of "
                 "another job, or of a kind that is never pending")


def test_v15r2_a_pending_copy_of_a_kind_that_is_never_pending_is_refused(tmp_path, monkeypatch):
    host, w, _, cut = _cut_dispute(tmp_path, monkeypatch)
    w.clock.now = "2026-11-17T00:30:00Z"  # records of their own (another time than the journal's)
    whole = w.acceptance("ann", "j")  # signed by the poster, never sent: a FULL acceptance takes no flag, keeps no copy
    bid = w.bid("bob", "j")
    # the Desk's OWN acceptance by silence, validly signed by the Desk: the right kind of envelope, another schema
    silence = S.seal({"schema": M.ACCEPT_SILENCE_SCHEMA, "netuid": NETUID, "job_id": "j", "validator": w.market.desk_address,
                      "delivery_sha256": w.market._jobs["j"].delivery_sha256, "accept_bp": 10000,
                      "accept_utc": w.clock.now}, S.DOMAIN_ACCEPT, w.keys["desk"]).to_dict()
    # a dispute of a schema that does not exist, validly signed by a party
    odd = S.seal({"schema": "roa.dispute/2", "netuid": NETUID, "job_id": "j", "by": w.addr("bob"), "reason_sha256": H,
                  "dispute_utc": w.clock.now}, S.DOMAIN_DISPUTE, w.keys["bob"]).to_dict()
    for envelope in (whole, bid, silence, odd):
        _with_pending(host, cut, lambda pending: {"j": envelope})
        # FIX-T: in the merged start the persisted judging record (dispute flag, FIX-H NC-F3) is checked against the
        # signed records first: a pending copy that is not the dispute's signed record leaves the flag without its
        # record, and the start STOPS there, one check earlier. Either STOP refuses the wrong kind; nothing is taken
        host.refused("replay STOPPED at (the Desk file's pending record of job j: the Desk file holds a pending record of "
                     "another job, or of a kind that is never pending|the persisted judging record of job j: the Desk file "
                     "records a dispute of this job, but neither the journal nor the Desk file holds the signed record of it)")
    # a part acceptance of the same poster IS a kind that can be pending (the same check lets it through)
    part = w.acceptance("ann", "j", 4000)
    # FIX-Z6 (FIX-Z4-3, owner-approved fix round an owner ruling / row Z-12): a pending answer that opens a review is taken only
    # WITH the Desk's intake receipt of that very answer, which live keeps in the same FIRST Desk save. Without it the
    # start still STOPS (the new stop, unchanged) ...
    _with_pending(host, cut, lambda pending: {"j": part})
    host.refused("the Desk file holds the pending answer of job j but not its intake receipt", now=T1)
    # ... so the copy of the right kind is put back as live writes it: the pending answer AND its receipt (signed by this
    # Desk in the answer's domain, at the answer's own time); the kind check above is the same and lets it through
    receipt = w.market._answer_intake_receipt("j", S.parse(part), w.clock.now).to_dict()
    raw = json.loads(cut[1])
    raw[PENDING] = {"j": part}
    raw[M.ANSWER_INTAKE_KEY] = {"j": {S.parse(part).payload_sha256: receipt}}
    host.files(cut[0], json.dumps(raw).encode(), cut[2])
    new = host.boot(T1)
    assert new.market.status("j") == M.STATUS_REVIEW and new.market.replay_notes()[0] == _taken("j", S.DOMAIN_ACCEPT)


def test_v15r2_a_pending_copy_is_no_way_around_the_signature(tmp_path, monkeypatch):
    host, w, _, cut = _cut_dispute(tmp_path, monkeypatch)

    def forged(pending):
        envelope = dict(pending["j"])
        last = envelope["signature"][-1]
        envelope["signature"] = envelope["signature"][:-1] + ("0" if last != "0" else "1")
        return {"j": envelope}

    _with_pending(host, cut, forged)
    host.refused("replay STOPPED at the pending record of job j in the Desk file")
    # and not around the signer either: a dispute signed by somebody who is no party of the job
    w.clock.now = "2026-11-17T00:30:00Z"
    _with_pending(host, cut, lambda pending: {"j": w.dispute_record("dee", "j")})
    host.refused("the pending record of job j in the Desk file \\(.*\\): only the two parties of a job may dispute it")


def test_v15r2_a_pending_copy_the_journal_went_past_is_a_stop(tmp_path, monkeypatch):
    """The Desk file holds a signed dispute; the journal holds a full acceptance instead. Two stories: a person
    must review (the copy is never dropped in silence, and it never undoes what the journal says)."""
    host, w, before, cut = _cut_dispute(tmp_path, monkeypatch)
    host.files(*before)
    other = host.boot(T1)
    other.market.accept(other.acceptance("ann", "j"))
    accepted = host.files()
    host.files(accepted[0], cut[1], accepted[2])
    host.refused("the pending record of job j in the Desk file \\(.*\\): there is no delivery to dispute")


def test_v15r2_a_pending_copy_beside_a_new_empty_journal_is_a_stop(tmp_path, monkeypatch):
    """A clean start needs a Desk file without the key: a copy of a job the journal does not hold is not dropped."""
    host, w, _, cut = _cut_dispute(tmp_path, monkeypatch)
    host.files(cut[0], cut[1], b"")
    host.refused("the pending record of job j in the Desk file \\(.*\\): unknown job")
    host.files(cut[0], cut[1], None)  # no journal file at all
    host.refused("the pending record of job j in the Desk file \\(.*\\): unknown job")


@pytest.mark.parametrize("bad", [[], {"j": []}, {"j": {}}, {"no id!": {"domain": "x"}}, "j"])
def test_v15r2_a_malformed_pending_key_is_a_malformed_desk_file(tmp_path, monkeypatch, bad):
    host, w, _, cut = _cut_dispute(tmp_path, monkeypatch)
    _with_pending(host, cut, lambda pending: bad)
    host.refused("the Desk counter file is malformed \\(pending records\\)", error=M.MarketError)


def test_v15r2_the_copy_goes_with_the_next_save_once_the_journal_holds_the_record(tmp_path):
    host, w = _delivered(tmp_path, "k")
    signed = w.dispute_record("bob", "j")
    w.market.dispute(signed)
    # no crash: the Desk file was saved before the unit, so it still holds the copy; the journal holds the record
    # FIX-Z4-3: the unit is [the dispute, the Desk's intake receipt of it] (the receipt is the last record, by design)
    assert _desk(host)[PENDING] == {"j": signed} and host.records()[-2] == signed
    assert S.parse(host.records()[-1]).record()["answer_sha256"] == S.parse(signed).payload_sha256
    w.market.fix_judge_round("j", 1000)  # the next save of the Desk file, in the SAME process: the copy is gone
    assert PENDING not in _desk(host)
    # and across a restart: the copy of k's dispute is in the Desk file when the process ends
    other = w.dispute_record("ann", "k")
    w.market.dispute(other)
    assert _desk(host)[PENDING] == {"k": other}
    w = host.restart(w, T1)  # a copy the journal holds is nothing to report and nothing to write
    w.market.fix_judge_round("k", 1000)  # the next save of the Desk file
    assert PENDING not in _desk(host)
    host.restart(w, T1)


def test_v15r2_a_marketplace_without_a_journal_file_takes_the_copy_through_replay_journal(tmp_path):
    """The older way to restart (no journal file: the caller hands the published journal to replay_journal). The
    caller had published everything up to the delivery when the process died; the dispute is in the Desk file."""
    host, w = _delivered(tmp_path)
    published = list(w.market.journal())
    signed = w.dispute_record("bob", "j")
    w.market.dispute(signed)
    desk = host.desk.read_bytes()
    plain = host.boot(T1, journal_path=None, ledger_path=None)
    # FIX-Z4-3 (1 -> 2 records by design): the pending dispute is taken WITH its Desk intake receipt (the record after it)
    assert plain.market.replay_journal(published) == len(published) + 2
    assert plain.market.status("j") == M.STATUS_REVIEW and plain.market.journal()[-2] == signed
    intake = plain.market.journal()[-1]
    assert S.parse(intake).record()["schema"] == M.DISPUTE_INTAKE_SCHEMA
    assert plain.market.replay_notes() == [_taken("j", S.DOMAIN_DISPUTE)]
    plain.clock.now = SILENT
    assert plain.market.auto_accept() == []
    # the flag without the copy: the same STOP as with a journal file (v15r1: the job came back "delivered")
    raw = json.loads(desk)
    del raw[PENDING]
    host.desk.write_bytes(json.dumps(raw).encode())
    again = host.boot(T1, journal_path=None, ledger_path=None)
    with pytest.raises(M.MarketStopped, match=NO_RECORD):
        again.market.replay_journal(published)
    # FIX-Z4-3: with the record AND its intake receipt right after it (as the journal holds them): it starts
    assert again.market.replay_journal(published + [signed, intake]) == len(published) + 2
    assert again.market.status("j") == M.STATUS_REVIEW and again.market.replay_notes() == []


def test_v15r2_a_failed_save_takes_neither_the_flag_nor_the_copy(tmp_path, monkeypatch):
    """Reads the new attribute _pending (on v15r1 it fails on that name; the v15 S1b tests pin the rest)."""
    host, w = _delivered(tmp_path)
    m = w.market
    before = host.files()

    def no_disk(self):
        raise M.MarketError("the Desk counter file cannot be written: TEST")

    for step in (lambda: m.dispute(w.dispute_record("bob", "j")), lambda: m.accept(w.acceptance("ann", "j", 0))):
        with monkeypatch.context() as patch:
            patch.setattr(M.Marketplace, "_save_desk_counts", no_disk)
            with pytest.raises(M.MarketError, match="cannot be written: TEST"):
                step()
        assert m.status("j") == M.STATUS_DELIVERED and m._jobs["j"].disputed is False and m._pending == {}
        assert host.files() == before
    m.dispute(w.dispute_record("bob", "j"))  # and the next try is taken whole
    assert m.status("j") == M.STATUS_REVIEW and list(_desk(host)[PENDING]) == ["j"]


# ---------------------------------------------------------------- H1: no acceptance but the judges' for a disputed job

def _disputed_but_delivered(tmp_path):
    """A job that is delivered AND disputed in memory. No call of v15r2 leaves a job so (a dispute puts it in
    review in the same step, and a start STOPs on the flag without its record); v15r1's start did. The guards
    below hold even then."""
    host, w = _delivered(tmp_path)
    w.market._jobs["j"].disputed = True
    w.clock.now = SILENT
    return host, w


def test_v15r2_silence_never_accepts_a_disputed_job(tmp_path):
    host, w = _disputed_but_delivered(tmp_path)
    m = w.market
    units = len(host.units())
    assert m.auto_accept() == [] and m.status("j") == M.STATUS_DELIVERED and len(host.units()) == units
    with pytest.raises(M.MarketError, match=DISPUTED):
        m._accept_by_silence(m._jobs["j"])
    assert m.status("j") == M.STATUS_DELIVERED and len(host.units()) == units
    # the very same job without the flag is accepted by silence (the guard is the flag, nothing else)
    m._jobs["j"].disputed = False
    assert m.auto_accept() == ["j"] and m._jobs["j"].method == M.METHOD_SILENCE


def test_v15r2_the_buyer_cannot_accept_a_disputed_job(tmp_path):
    host, w = _disputed_but_delivered(tmp_path)
    m = w.market
    w.clock.now = T1
    units = len(host.units())
    for share in (10000, 5000, 0):
        with pytest.raises(M.MarketError, match=DISPUTED):
            m.accept(w.acceptance("ann", "j", share))
    assert m.status("j") == M.STATUS_DELIVERED and len(host.units()) == units
    m.dispute(w.dispute_record("ann", "j"))  # what it CAN do: dispute (again); the job goes to the judges
    assert m.status("j") == M.STATUS_REVIEW


@pytest.mark.parametrize("method", [M.METHOD_BUYER, M.METHOD_SILENCE])
def test_v15r2_a_disputed_job_is_paid_only_on_a_verdict_of_the_judges(tmp_path, method):
    host, w = s1c._accepted(tmp_path)  # job j, accepted by its buyer
    m = w.market
    job = m._jobs["j"]
    job.disputed, job.method = True, method
    with pytest.raises(M.MarketError, match="this job is disputed: it is paid or refunded only on a verdict of the judges"):
        m.settle("j")
    assert m.status("j") == M.STATUS_ACCEPTED and m.settled_jobs() == []
    job.disputed = False
    assert m.settle("j") is not None  # the same job without the flag is paid


def test_v15r2_keep_a_disputed_job_the_judges_decided_is_paid_or_refunded(tmp_path):
    host, w = _delivered(tmp_path, "k")
    m = w.market
    w.clock.now = ANSWERED  # FIX-F: both reviews' 24 hours still run at SILENT, when the judges decide
    m.dispute(w.dispute_record("bob", "j"))
    m.accept(w.acceptance("ann", "k", 0))  # a refusal: to the judges as well
    assert m.status("j") == m.status("k") == M.STATUS_REVIEW
    w.clock.now = SILENT
    assert m.auto_accept() == []
    m.verdict("j", 9000, M.METHOD_JUDGES, H)
    m.verdict("k", 1000, M.METHOD_JUDGES, H)
    w = host.restart(w, SILENT)
    assert w.market.settle("j") is not None and w.market.settle("k") is None  # paid; refused = refunded
    final = host.restart(w, "2026-11-20T00:00:00Z")
    assert final.market.status("j") == M.STATUS_SETTLED and final.market.status("k") == M.STATUS_REFUNDED


def test_v15r2_the_guards_share_one_text_and_the_key_has_its_name():
    """Reads the two new names (fails on v15r1 on the names: it is the pin of the names themselves)."""
    assert M.DISPUTED_WAITS == DISPUTED and M.PENDING_KEY == PENDING
    assert set(M.Marketplace._PENDING_KINDS.items()) == {(S.DOMAIN_DISPUTE, M.DISPUTE_SCHEMA), (S.DOMAIN_ACCEPT, M.ACCEPT_SCHEMA),
                                                         (S.DOMAIN_VERDICT, M.VERDICT_SCHEMA)}


# ---------------------------------------------------------------- L5: the verdict's crash window

def test_v15r2_a_first_verdict_cut_between_the_files_is_taken_from_its_copy(tmp_path, monkeypatch):
    host, w = _judged(tmp_path)
    units = len(host.units())
    _between_the_files(monkeypatch, lambda: w.market.verdict("k", 9000, M.METHOD_JUDGES, H))
    saved = _desk(host)
    # v15r3 (audit V15R2 review N1; this line CHANGED by design): the judging record no longer holds the verdict's
    # time (a dead write since v15r2); the time is in the signed copy, asserted below
    assert "verdict_utc" not in saved[M.JOB_LANES_KEY]["k"] and len(host.units()) == units
    w = host.boot("2026-11-17T01:00:00Z")
    m = w.market
    # the verdict the Desk signed is not lost (v15r1: the job was back to "delivered", with a verdict time on it)
    job = m._jobs["k"]
    assert (m.status("k"), job.method, job.quality_bp, job.accept_bp, job.verdict_utc) == (
        M.STATUS_ACCEPTED, M.METHOD_JUDGES, 9000, 10000, T1)
    # v15r3 (audit V15R2 F1; CHANGED by design): a recovered FIRST verdict also gets the Desk's "recovered" record
    assert m.replay_notes() == [_taken("k", S.DOMAIN_VERDICT), _recovered("k"), _appended(units + 1, 2)]
    assert host.units()[-1]["records"][0] == saved[PENDING]["k"] and host.records() == m.journal()
    assert S.open_signed(saved[PENDING]["k"], S.DOMAIN_VERDICT, signer=m.desk_address)["verdict_utc"] == T1
    with pytest.raises(M.MarketError, match="no delivery waiting for a verdict"):
        m.verdict("k", 3000, M.METHOD_JUDGES, H)  # one verdict; a second needs an appeal
    w = host.restart(w, "2026-11-17T02:00:00Z")
    # v15r5 (audit V15R4 review-2; CHANGED by design): a verdict a start recovered is appealed only after the Desk's
    # notice to both parties is recorded (v15r2 took the appeal at once, counted from the verdict's own time)
    with pytest.raises(M.MarketError, match="not recorded as told yet"):
        w.market.mark_appeal("k")
    w.market.record_verdict_notice("k")
    w.market.mark_appeal("k")
    w.market.verdict("k", 9000, M.METHOD_JUDGES, H)
    w = host.restart(w, "2026-11-17T03:00:00Z")
    assert w.market.settle("k") is not None
    host.restart(w, "2026-11-18T00:00:00Z")


def test_v15r2_an_appeal_verdict_cut_between_the_files_is_taken_from_its_copy(tmp_path, monkeypatch):
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")
    w.clock.now = "2026-11-17T03:00:00Z"
    units = len(host.units())
    _between_the_files(monkeypatch, lambda: m.verdict("k", 3000, M.METHOD_JUDGES, H))  # the appeal panel refuses the delivery
    saved = _desk(host)[M.JOB_LANES_KEY]["k"]
    # the Desk file says: appeal closed, verdict at 03:00. The journal file ends at the reopen record.
    # (v15r3, audit V15R2 N1, CHANGED by design: the time is no longer written into the judging record)
    assert saved["appeal_open"] is False and "verdict_utc" not in saved and len(host.units()) == units
    w = host.boot("2026-11-17T04:00:00Z")
    m = w.market
    job = m._jobs["k"]
    # v15r1: the job stayed in review while the Desk file said its appeal was closed
    # FIX-F (an owner ruling; FIX-D B2-3): the payer accepted in full (the customer's key, in
    # _judged), so the appeal panel's refusing mark (3000) is the quality and the credit; the money share stays the
    # payer's whole accepted share (accept_bp 10000): paid, once
    assert (m.status("k"), job.quality_bp, job.accept_bp, job.verdict_utc) == (M.STATUS_ACCEPTED, 3000, 10000, "2026-11-17T03:00:00Z")
    assert m.replay_notes() == [_taken("k", S.DOMAIN_VERDICT), _appended(units + 1)]
    with pytest.raises(M.MarketError, match="already appealed"):
        m.mark_appeal("k")
    w = host.restart(w, "2026-11-17T05:00:00Z")
    assert w.market.settle("k") is not None  # the appeal verdict decides the mark; the accepted share is paid, once
    final = host.restart(w, "2026-11-18T00:00:00Z")
    assert final.market.status("k") == M.STATUS_SETTLED and len(final.market.settled_jobs()) == 1


@pytest.mark.parametrize("which", ["first", "appeal"])
def test_v15r2_a_cut_at_every_durable_call_of_a_verdict_leaves_it_whole_or_not_made(tmp_path, monkeypatch, which):
    seen = set()
    # FIX-T: the merged FIRST verdict on a payer job whose key has turned saves the Desk file more than once before its
    # journal unit (the signed copy with the flags, then the two keys' lock life: DEFS r14); the appeal verdict saves it
    # once. The durable calls are read from an uncut run: whole Desk saves, then the ONE journal unit LAST (S1c order)
    ref = tmp_path / "reference"
    ref.mkdir()
    ref_host, ref_w = _judged(ref)
    if which == "appeal":
        ref_w.market.verdict("k", 9000, M.METHOD_JUDGES, H)
        ref_w.clock.now = "2026-11-17T02:00:00Z"
        ref_w.market.mark_appeal("k")
    ref_w.clock.now = "2026-11-17T03:00:00Z"
    steps = _cut(monkeypatch, ref_host, lambda: ref_w.market.verdict("k", 3000, M.METHOD_JUDGES, H), 10**6)
    desk_block, tail = _steps(ref_host)[:3], _steps(ref_host)[3:]
    assert steps[-3:] == tail and len(steps) % 3 == 0 and len(steps) >= 6
    assert all(steps[i:i + 3] == desk_block for i in range(0, len(steps) - 3, 3))  # nothing but whole Desk saves before
    if which == "appeal":
        assert steps == _steps(ref_host)  # one Desk save, as before
    last_cut = len(steps) - 3  # dying AT the journal write: the unit was never written
    for at in range(len(steps) + 1):
        folder = tmp_path / f"cut{at}"
        folder.mkdir()
        host, w = _judged(folder)
        m = w.market
        before_status, before_time = M.STATUS_DELIVERED, None
        if which == "appeal":
            m.verdict("k", 9000, M.METHOD_JUDGES, H)
            w.clock.now = "2026-11-17T02:00:00Z"
            m.mark_appeal("k")
            before_status, before_time = M.STATUS_REVIEW, T1
        w.clock.now = "2026-11-17T03:00:00Z"
        units = len(host.units())
        made = _cut(monkeypatch, host, lambda: m.verdict("k", 3000, M.METHOD_JUDGES, H), at)
        assert made == [(kind, host.folder.name if name == ref_host.folder.name else name) for kind, name in steps][:at]
        w = host.boot("2026-11-17T04:00:00Z")
        m = w.market
        job, saved = m._jobs["k"], _desk(host)[M.JOB_LANES_KEY]["k"]
        if at < 2:  # the Desk file was never replaced: no verdict was given; the judges' call is made again
            assert (m.status("k"), job.verdict_utc, m.replay_notes()) == (before_status, before_time, [])
            # (v15r3, audit V15R2 N1, CHANGED by design: no verdict time in the judging record, before or after)
            assert "verdict_utc" not in saved and saved.get("appeal_open", False) is (which == "appeal")
            m.verdict("k", 3000, M.METHOD_JUDGES, H)
        elif at <= last_cut:  # the Desk file holds the signed verdict; the journal unit was never written
            # v15r3 (audit V15R2 F1; CHANGED by design): a recovered FIRST verdict gets the Desk's "recovered" record
            assert m.replay_notes() == ([_taken("k", S.DOMAIN_VERDICT), _appended(units + 1)] if which == "appeal" else
                                        [_taken("k", S.DOMAIN_VERDICT), _recovered("k"), _appended(units + 1, 2)])
        else:
            assert m.replay_notes() == []
        seen.add(at < 2 or bool(m.replay_notes()))
        # in every case: one story. The job has the verdict's time exactly when it has the verdict
        job, saved = m._jobs["k"], _desk(host)[M.JOB_LANES_KEY]["k"]
        # FIX-F (an owner ruling two keys; an owner ruling): the payer accepted in full before the verdict, so the
        # verdict (first or appeal) is the mark (3000) and the money share is the payer's (10000)
        assert (m.status("k"), job.quality_bp, job.accept_bp) == (M.STATUS_ACCEPTED, 3000, 10000)
        # (v15r3, audit V15R2 N1, CHANGED by design: the time is the verdict record's; the judging record holds none)
        assert job.verdict_utc == ("2026-11-17T04:00:00Z" if at < 2 else "2026-11-17T03:00:00Z") and "verdict_utc" not in saved
        assert saved.get("appeal_open", False) is False
        assert host.records() == m.journal()
        w = host.restart(w, "2026-11-17T05:00:00Z")
        assert w.market.settle("k") is not None  # FIX-F: the accepted share is paid (D-3); the mark sets no refund
    assert seen == {True, False}


def test_v15r2_a_verdict_time_in_the_desk_file_is_never_put_on_a_job_no_verdict_reached(tmp_path, monkeypatch):
    """The state a v15r1 process left: the verdict's time in the judging record, no verdict record anywhere."""
    host, w = _judged(tmp_path)
    _between_the_files(monkeypatch, lambda: w.market.verdict("k", 9000, M.METHOD_JUDGES, H))
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw.pop(PENDING, None)
    # v15r3 (audit V15R2 review N1 + N2; this test CHANGED by design): v15r3 writes no verdict time into the
    # judging record, so the test puts in what a v15r1 process wrote. And the start is no longer silent about it:
    # v15r2 gave the job back as "delivered" with an EMPTY replay_notes(); now the job waits for the judges in
    # review and a note says why (tests/test_judges_v15r3.py has the must-fail version of this).
    assert "verdict_utc" not in raw[M.JOB_LANES_KEY]["k"]
    raw[M.JOB_LANES_KEY]["k"]["verdict_utc"] = T1
    host.files(ledger, json.dumps(raw).encode(), journal)
    w = host.boot("2026-11-17T01:00:00Z")
    m = w.market
    assert m.status("k") == M.STATUS_REVIEW and len(m.replay_notes()) == 1
    assert "holds a verdict time (2026-11-17T00:00:00Z) without its signed record" in m.replay_notes()[0]
    assert m._jobs["k"].verdict_utc is None  # v15r1: "2026-11-17T00:00:00Z", on a job the judges had not decided
    with pytest.raises(M.MarketError):
        m.mark_appeal("k")
    m.verdict("k", 9000, M.METHOD_JUDGES, H)  # the judges' verdict is recorded (again)
    assert m._jobs["k"].verdict_utc == "2026-11-17T01:00:00Z"
    host.restart(w, "2026-11-17T02:00:00Z")


def test_v15r2_keep_an_appeal_closed_in_the_desk_file_alone_stays_open_in_the_journal(tmp_path, monkeypatch):
    """v15r1's state after a cut appeal verdict (no copy): the journal decides. The job is in review, with the time
    of the verdict the journal holds, cannot be paid, and takes the appeal panel's verdict."""
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")
    w.clock.now = "2026-11-17T03:00:00Z"
    _between_the_files(monkeypatch, lambda: m.verdict("k", 3000, M.METHOD_JUDGES, H))
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw.pop(PENDING, None)
    host.files(ledger, json.dumps(raw).encode(), journal)
    w = host.boot("2026-11-17T04:00:00Z")
    m = w.market
    assert m.status("k") == M.STATUS_REVIEW and m._jobs["k"].verdict_utc == T1 and m.replay_notes() == []
    with pytest.raises(M.MarketError, match="not ready to settle"):
        m.settle("k")
    m.verdict("k", 3000, M.METHOD_JUDGES, H)
    w = host.restart(w, "2026-11-17T05:00:00Z")
    # FIX-T (two keys an owner ruling b / an owner ruling, as FIX-F in the cut test above): the payer accepted in full before the
    # verdict, so the appeal panel's 3000 is the MARK: the payer's share is paid, below the gate it earns no credit
    paid = w.market.settle("k")
    assert paid is not None and paid.credit_bp == 0 and paid.quality_bp == 0


def test_v15r2_a_failed_save_of_a_verdict_takes_no_copy(tmp_path, monkeypatch):
    """Reads the new attribute _pending (on v15r1 it fails on that name; the v15 S1b tests pin the rest)."""
    host, w = _judged(tmp_path)
    m = w.market
    before = host.files()

    def no_disk(self):
        raise M.MarketError("the Desk counter file cannot be written: TEST")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", no_disk)
        with pytest.raises(M.MarketError, match="cannot be written: TEST"):
            m.verdict("k", 9000, M.METHOD_JUDGES, H)
    assert m.status("k") == M.STATUS_DELIVERED and m._jobs["k"].verdict_utc is None and m._pending == {}
    assert "verdict_utc" not in m._job_lanes["k"] and host.files() == before
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    assert _desk(host)[PENDING]["k"] == host.records()[-1]
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")  # the next save of the Desk file, in the same process: the verdict's copy is gone
    assert PENDING not in _desk(host)


# ---------------------------------------------------------------- L4: the appeal's one reading of the clock

class _Ticking:
    """A clock that gives each time of a list once, then the last one for good."""

    def __init__(self, *times):
        self.times = list(times)

    def __call__(self):
        return self.times.pop(0) if len(self.times) > 1 else self.times[0]


def test_v15r2_an_appeal_reads_the_clock_once_and_signs_the_time_it_checked(tmp_path):
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)  # verdict at T1; the window closes 72 hours later
    inside, outside = "2026-11-19T23:59:59Z", "2026-11-20T00:00:01Z"
    clock = _Ticking(inside, outside)  # the window closes between two readings
    m._clock = clock
    m.mark_appeal("k")
    # v15r1 checked the first reading and signed the second: a reopen record outside the window, which its own
    # replay refuses (the next start STOPPED)
    reopen = S.open_signed(host.records()[-1], S.DOMAIN_APPEAL, signer=m.desk_address)
    assert reopen["appeal_utc"] == inside  # the time that was checked (later readings are the Desk save's own)
    assert _desk(host)[M.JOB_LANES_KEY]["k"]["appeal_utc"] == inside
    w = host.boot(outside)
    assert w.market.status("k") == M.STATUS_REVIEW and w.market.replay_notes() == []


def test_v15r2_an_appeal_before_its_verdict_is_refused_as_replay_refuses_it(tmp_path):
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    units = len(host.units())
    w.clock.now = "2026-11-16T23:59:59Z"  # the clock went back: one second BEFORE the verdict
    with pytest.raises(M.MarketError, match="the appeal window \\(72 hours after the judges' verdict\\) is closed"):
        m.mark_appeal("k")  # v15r1 took it; the reopen record then stopped the next start
    assert m.status("k") == M.STATUS_ACCEPTED and len(host.units()) == units and not m._jobs["k"].appealed
    w = host.restart(w, T1)
    w.market.mark_appeal("k")  # the one appeal was not used up


# v15r4 (an owner ruling; this list CHANGED by design): an appeal at EXACTLY 72 hours is late. v15r3 took it.
@pytest.mark.parametrize("when, taken", [("2026-11-17T00:00:00Z", True), ("2026-11-19T23:59:59Z", True),
                                         ("2026-11-20T00:00:00Z", False), ("2026-11-20T00:00:01Z", False)])
def test_v15r2_keep_the_appeal_window_has_both_ends_live_and_after_a_restart(tmp_path, when, taken):
    host, w = _judged(tmp_path)
    w.market.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = when
    if taken:
        w.market.mark_appeal("k")
        w = host.restart(w, when)
        assert w.market.status("k") == M.STATUS_REVIEW
    else:
        with pytest.raises(M.MarketError, match="is closed"):
            w.market.mark_appeal("k")
        host.restart(w, when)


# ---------------------------------------------------------------- wording

def test_v15r2_the_comments_claim_the_same_record_not_the_same_bytes():
    source = inspect.getsource(M)
    assert "the very record the" not in source  # v15r1: "it is the very record the dead process had sealed"
    assert "same payload, same hash; the signature's bytes may differ" in source
