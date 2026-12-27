"""Judges v15r3 (audit V15R2 of v15r2, six seats: review).

M2. (review; reproduced by a second review.) The Desk file was replaced and only the sync of its folder failed:
    the caller got a plain error, memory went back, and the marketplace WENT ON. Silence then accepted and
    settle() paid a job whose signed dispute was in the Desk file; a second, opposite verdict overwrote the first
    signed one. v15r3: that failure STOPS the marketplace (MarketStopped) like a failed journal write. Nothing
    more is taken on that memory; the next start decides from the files.
F1. (review; review LOW-1, review L1.) Nothing held a judged job during the 72 hour appeal window: a
    settle() right after the verdict ended the appeal right. v15r3: a FIRST verdict of the judges is settled only
    after the window has closed; the appeal is refused only after it. A verdict a start recovered from the Desk
    file gets a Desk-signed "recovered" record, the parties must be told, and the window of such a verdict runs
    from the notice (an owner ruling of 2026-11-24: when both parties are told).
    v15r4 (an owner ruling; CHANGED by design in this file): an appeal at EXACTLY 72 hours is
    late and the job is settled from that instant; the tests of the two removed bases are gone
    (tests/test_judges_v15r4.py has the tests of the fixed rule, of the appeal cutoff and of the hold for a person).
M1. (review.) fix_judge_round took any number. v15r3: the round is derived from the job's
    deadline (first quicknet round after it); any other number is refused. (drand side: test_judges_v15r3_drand.py)
N1 + N2. (review; reproduced by a second review.) A verdict time in the Desk file without its record (a file from before
    v15r2) gave the job back as "delivered" with an EMPTY replay_notes(). v15r3: review + a note. And the dead
    write of that time is gone.

Real files and real restarts, with the helpers of test_judges_v15_s1c.py. This file runs with the REAL rules of
v15r3 (V15R3_RULES: conftest's seam for the older files is off here).

Two kinds of test, told apart by name:
- a test NOT named test_v15r3_keep_* fails on the v15r2 market code, on what the code DOES. The few that can only
  fail on a missing name say so in their docstring;
- test_v15r3_keep_* guard what v15r2 already did and must keep doing. They are no must-fail evidence."""

from __future__ import annotations

import json
import os

import pytest
from conftest import j6_applications_closed, payer_accepts  # FIX-B2 (J6, Q1)

import test_judges_v15_s1c as s1c
from _eco_util import H, NETUID
from roa.economy import escrow as E  # FIX-T: the plain marketplace's own copy of the ledger file
from roa.economy import market as M
from roa.economy import signed as S
from roa.economy.params import launch_params

V15R3_RULES = True  # conftest: this file runs with the real appeal hold and the real derived round

CLOSE, Host, PowerCut = s1c.CLOSE, s1c.Host, s1c.PowerCut
end_every_process = s1c.end_every_process  # no lock is left held after a test of this file either
PENDING = "_pending"
T1 = "2026-11-17T00:00:00Z"        # the verdicts of this file are given here
LAST = "2026-11-19T23:59:59Z"      # the last second of the appeal window of a verdict at T1
END = "2026-11-20T00:00:00Z"       # T1 + 72 hours exactly: the window HAS closed (v15r4, an owner ruling)
AFTER = "2026-11-20T00:00:01Z"     # one second later
SILENT = "2026-11-19T13:00:00Z"    # more than accept_hours (72) after a delivery at CLOSE
ROUND = 34109813                   # the first quicknet round after the test jobs' deadline 2026-11-20T00:00:00Z
#                                    (round 34109812 is published exactly AT the deadline: not after it)
SYNC_STOP = "STOPPED \\(the Desk file was replaced but its folder could not be synced, so what the disk holds is not known"
HELD = "this job's verdict can still be appealed: it is settled only when its 72 hour appeal window has closed"
NOT_STARTED = ("this job's verdict was recovered at a restart and its parties are not recorded as told yet: its 72 hour "
               "appeal window has not started")
CLOSED = "the appeal window \\(72 hours after the judges' verdict\\) is closed"


def _taken(job_id, domain):
    return f"job {job_id}: its {domain} record was taken from the Desk file (the journal did not hold it)"


def _appended(unit, records=1):
    return f"{records} record(s) the journal file did not hold were appended to it (unit {unit})"


def _recovered_note(job_id):
    return (f"job {job_id}: a first verdict of the judges was RECOVERED at this start: tell both parties "
            "(verdict_notices_due), then record_verdict_notice; the job is not settled before its 72 hour appeal "
            "window has run")


def _lost_note(job_id, when, status):
    return (f"job {job_id}: the Desk file holds a verdict time ({when}) without its signed record (a file from before "
            f"v15r2, cut at a verdict): no verdict was taken; the job is '{status}' and must be judged again (a person "
            "must review)")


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


def _judged(tmp_path, *more, check=M.CHECK_JUDGES, fix=True, refuse=()):
    """Job k (and every job named in more): checked by the judges, awarded by rule at the bid close, delivered at T1,
    its judging round fixed (fix=False: not yet; such a job has no judging record in the Desk file).
    FIX-I (an owner ruling, NC-F4; rule an owner ruling b / an owner ruling unchanged): a job named in `refuse` is REFUSED by its
    payer (accept_bp 0, the dispute path) instead of accepted in full. After a full acceptance the payer's key pays
    whatever the mark (D-3), so a test about a refusing verdict that refunds builds its case with this refusal."""
    host, w = s1c._first(tmp_path)
    for job_id in ("k", *more):
        s1c._post(w, job_id, ("bob", "cy", "dee"), check=check)
    w.clock.now = CLOSE
    assert sorted(w.market.close_bidding()) == sorted(("k", *more))
    w.clock.now = T1
    for job_id in ("k", *more):
        s1c._deliver(w, job_id)
        # FIX-B (27 Nov, DEFS two keys an owner ruling): the customer's key turns the money share; a judges mark alone never
        # moves money on a judges-checked payer job (test_two_keys_a_mark_alone...). Accepted here, so the judges'
        # verdict that follows is the mark and the job is ready to settle, as these tests intend.
        if job_id in refuse:
            w.market.accept(w.acceptance("ann", job_id, 0))  # FIX-I NC-F4: the payer refuses; the judges decide
        else:
            w.market.accept(w.acceptance("ann", job_id))
        if fix:
            assert w.market.fix_judge_round(job_id, ROUND) == ROUND  # (the number is given so that this helper also runs on v15r2 code)
    return host, w


def _desk(host):
    return json.loads(host.desk.read_text())


def _between_the_files(monkeypatch, step):
    """The process dies after the Desk file was saved and before the journal unit is written."""
    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_journal_append", s1c._die)
        with pytest.raises(PowerCut):
            step()


class _SyncFault:
    """The fault of audit V15R2 M2: the Desk file IS replaced (the rename succeeds) and the very next sync of its
    folder fails, ONCE (a transient I/O error; every later call works). `where` = "sync" (the M2 fault) or "rename"
    (the rename itself fails: nothing was replaced)."""

    def __init__(self, monkeypatch, host, where="sync"):
        self.fired, self._armed, self._host, self._where = 0, False, host, where
        self._replace, self._fsync = os.replace, os.fsync
        monkeypatch.setattr(os, "replace", self.replace)
        monkeypatch.setattr(os, "fsync", self.fsync)

    def replace(self, source, target):
        if os.path.basename(target) == "desk.json" and not self.fired:
            if self._where == "rename":
                self.fired += 1
                raise OSError(5, "Input/output error")
            self._armed = True
        return self._replace(source, target)

    def fsync(self, fd):
        if self._armed and s1c._fd_name(fd) == self._host.folder.name:
            self._armed = False
            self.fired += 1
            raise OSError(5, "Input/output error")
        return self._fsync(fd)


def _fault(monkeypatch, host, step, where="sync", error=M.MarketStopped, match=SYNC_STOP + ": Input/output error"):
    """Run step under the fault; it must raise `error`. The fault is gone afterwards (the disk is fine again)."""
    with monkeypatch.context() as patch:
        fault = _SyncFault(patch, host, where)
        with pytest.raises(error, match=match) as caught:
            step()
        assert fault.fired == 1
    return caught.value


def _every_call_is_refused(host, w, job_id="j"):
    """After the stop: every call that takes a record or changes a job is refused, and no file moves."""
    m, files = w.market, host.files()
    calls = dict(s1c._every_call(w))
    calls.update({"verdict": lambda: m.verdict(job_id, 3000, M.METHOD_JUDGES, H), "settle": lambda: m.settle(job_id),
                  "mark_appeal": lambda: m.mark_appeal(job_id), "fix_judge_round": lambda: m.fix_judge_round(job_id, ROUND),
                  "record_verdict_notice": lambda: m.record_verdict_notice(job_id)})
    for name, call in calls.items():
        with pytest.raises(M.MarketStopped, match=SYNC_STOP) as caught:
            call()
        assert "start it again" in str(caught.value), name
    assert host.files() == files


# ================================================================ M2: the Desk file replaced, its folder not synced

@pytest.mark.parametrize("answer", ["dispute", "part acceptance", "refusal"])
def test_v15r3_m2_a_dispute_whose_folder_sync_failed_stops_the_market_and_is_never_paid_by_silence(tmp_path, monkeypatch, answer):
    """review's reproduction M2a. v15r2: MarketError, memory back to delivered, then auto_accept() took the job by
    silence, settle() PAID it, that save erased the copy, and the next start was clean with no note."""
    host, w = _delivered(tmp_path)
    m = w.market
    steps = {"dispute": (S.DOMAIN_DISPUTE, lambda: m.dispute(w.dispute_record("bob", "j"))),
             "part acceptance": (S.DOMAIN_ACCEPT, lambda: m.accept(w.acceptance("ann", "j", 5000))),
             "refusal": (S.DOMAIN_ACCEPT, lambda: m.accept(w.acceptance("ann", "j", 0)))}
    domain, step = steps[answer]
    units, head = len(host.units()), w.ledger.head_hash()
    error = _fault(monkeypatch, host, step)
    assert "start it again" in str(error)
    # the disk holds the step: the flag and the signed record. The journal does not.
    on_disk = _desk(host)
    assert on_disk[M.JOB_LANES_KEY]["j"]["dispute"] is True and len(host.units()) == units
    assert S.parse(on_disk[PENDING]["j"]).domain == domain
    crashed = host.files()
    # the SAME process, the disk fine again: silence accepts nothing and nothing is paid (v15r2 paid here)
    w.clock.now = SILENT
    with pytest.raises(M.MarketStopped, match=SYNC_STOP):
        m.auto_accept()
    with pytest.raises(M.MarketStopped, match=SYNC_STOP):
        m.settle("j")
    _every_call_is_refused(host, w)
    assert host.files() == crashed and w.ledger.head_hash() == head and m.settled_jobs() == []
    # the next start decides from the files: the signed answer stands, the job is with the judges
    w = host.boot(SILENT)
    m = w.market
    assert m.status("j") == M.STATUS_REVIEW and m.judge_fields("j")["dispute"] is True
    assert m.replay_notes() == [_taken("j", domain), _appended(units + 1, 2)]  # FIX-Z4-3: + its Desk intake receipt
    assert host.units()[-1]["records"][0] == json.loads(crashed[1])[PENDING]["j"]
    assert m.auto_accept() == [] and m.status("j") == M.STATUS_REVIEW
    with pytest.raises(M.MarketError, match="not ready to settle"):
        m.settle("j")
    w = host.restart(w, SILENT)
    assert w.market.status("j") == M.STATUS_REVIEW and w.market.settled_jobs() == []


def test_v15r3_m2_a_verdict_whose_folder_sync_failed_stops_the_market_and_is_never_overwritten(tmp_path, monkeypatch):
    """review's reproduction M2d. v15r2: memory back to delivered, the same process took the OPPOSITE verdict (3000)
    and the first signed verdict (9000) was overwritten in silence: two Desk-signed verdicts for one job."""
    host, w = _judged(tmp_path)
    m = w.market
    units = len(host.units())
    _fault(monkeypatch, host, lambda: m.verdict("k", 9000, M.METHOD_JUDGES, H))
    first = _desk(host)[PENDING]["k"]
    assert S.parse(first).record()["quality_bp"] == 9000 and len(host.units()) == units
    crashed = host.files()
    with pytest.raises(M.MarketStopped, match=SYNC_STOP):
        m.verdict("k", 3000, M.METHOD_JUDGES, H)  # the opposite verdict is NOT taken
    _every_call_is_refused(host, w, "k")
    assert host.files() == crashed and _desk(host)[PENDING]["k"] == first
    w = host.boot("2026-11-17T01:00:00Z")
    m = w.market
    job = m._jobs["k"]
    assert (m.status("k"), job.method, job.quality_bp, job.accept_bp, job.verdict_utc) == (
        M.STATUS_ACCEPTED, M.METHOD_JUDGES, 9000, 10000, T1)
    assert m.replay_notes() == [_taken("k", S.DOMAIN_VERDICT), _recovered_note("k"), _appended(units + 1, 2)]
    assert host.units()[-1]["records"][0] == first
    with pytest.raises(M.MarketError, match="no delivery waiting for a verdict"):
        m.verdict("k", 3000, M.METHOD_JUDGES, H)
    verdicts = [r for r in map(lambda item: S.parse(item).record(), m.journal()) if r["schema"] == M.VERDICT_SCHEMA]
    assert [v["quality_bp"] for v in verdicts] == [9000]  # one verdict, the first one


def test_v15r3_m2_an_appeal_verdict_whose_folder_sync_failed_stops_too(tmp_path, monkeypatch):
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")
    w.clock.now = "2026-11-17T03:00:00Z"
    units = len(host.units())
    _fault(monkeypatch, host, lambda: m.verdict("k", 3000, M.METHOD_JUDGES, H))
    with pytest.raises(M.MarketStopped, match=SYNC_STOP):
        m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w = host.boot("2026-11-17T04:00:00Z")
    m = w.market
    assert (m.status("k"), m._jobs["k"].quality_bp, m._jobs["k"].verdict_utc) == (M.STATUS_ACCEPTED, 3000, "2026-11-17T03:00:00Z")
    assert m.replay_notes() == [_taken("k", S.DOMAIN_VERDICT), _appended(units + 1)]  # an appeal verdict: no "recovered"
    assert m.verdict_notices_due() == []
    # FIX-T (two keys an owner ruling b / an owner ruling): the payer accepted in full (_judged), so the appeal panel's 3000 is the mark:
    # no further appeal, settled at once - the payer's share is paid, below the gate it earns no credit
    paid = m.settle("k")
    assert paid is not None and paid.credit_bp == 0 and paid.quality_bp == 0


def test_v15r3_m2_an_appeal_whose_folder_sync_failed_stops_and_is_made_whole_at_the_start(tmp_path, monkeypatch):
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    _fault(monkeypatch, host, lambda: m.mark_appeal("k"))
    assert _desk(host)[M.JOB_LANES_KEY]["k"]["appeal_open"] is True
    w.clock.now = AFTER
    with pytest.raises(M.MarketStopped, match=SYNC_STOP):
        m.settle("k")  # v15r2: memory said "accepted, not appealed" and this PAID a job whose appeal was on disk
    w = host.boot("2026-11-17T03:00:00Z")
    assert w.market.status("k") == M.STATUS_REVIEW and w.market.judge_fields("k")["appeal"] is True
    assert w.market.replay_notes()[0] == "job k: the appeal's reopen record was written again from the Desk file (the journal did not hold it)"


def test_v15r3_m2_any_desk_save_whose_folder_sync_failed_stops(tmp_path, monkeypatch):
    """The rule is in the one place every Desk save goes through: also a save that carries no signed record."""
    host, w = _judged(tmp_path, fix=False)
    m = w.market
    _fault(monkeypatch, host, lambda: m.fix_judge_round("k", ROUND))
    assert _desk(host)[M.JOB_LANES_KEY]["k"]["drand_round"] == ROUND  # on disk; the caller was told it failed
    _every_call_is_refused(host, w, "k")
    w = host.boot(T1)
    assert w.market.judge_fields("k")["drand_round"] == ROUND and w.market.replay_notes() == []
    assert w.market.fix_judge_round("k", ROUND) == ROUND


def test_v15r3_m2_a_payment_whose_marker_save_lost_its_folder_sync_stops_and_is_paid_exactly_once(tmp_path, monkeypatch):
    """settle() saves the finished-job marker (with the closing records) after the ledger file and before the journal;
    a failed save there is not raised (the ledger has moved). v15r2 went on and wrote the journal unit on a disk
    state it did not know. v15r3 stops; the next start takes the settlement from the marker: paid once."""
    host, w = s1c._accepted(tmp_path)
    m = w.market
    units = len(host.units())
    ledger_before = host.ledger.read_bytes()
    with monkeypatch.context() as patch:
        # FIX-T: merged DEFS fix9 L3 saves the staged plan in the Desk file BEFORE the ledger moves; the fault of this
        # test is the MARKER save, the first Desk save after the escrow ledger file took the payment
        fault = _SyncFault(patch, host)
        real_replace = os.replace

        def replace_after_the_ledger(source, target):
            if os.path.basename(target) == "desk.json" and host.ledger.read_bytes() == ledger_before:
                return fault._replace(source, target)  # the staged-plan save: not the fault
            return real_replace(source, target)

        patch.setattr(os, "replace", replace_after_the_ledger)
        with pytest.raises(M.MarketStopped, match=SYNC_STOP):
            m.settle("j")
        assert fault.fired == 1
    assert host.ledger.read_bytes() != ledger_before
    assert len(host.units()) == units and M.TERMINAL_KEY in _desk(host)  # the marker is on disk, the journal unit is not
    with pytest.raises(M.MarketStopped, match=SYNC_STOP):
        m.settle("j")
    new = host.boot(CLOSE)
    assert new.market.status("j") == M.STATUS_SETTLED and len(new.market.settled_jobs()) == 1
    assert len(host.units()) == units + 1 and any("closing record(s) taken from the Desk file" in note for note in new.market.replay_notes())
    with pytest.raises(M.MarketError, match="not ready to settle"):
        new.market.settle("j")  # never paid twice
    final = host.restart(new, "2026-11-17T00:00:00Z")
    assert len(final.market.settled_jobs()) == 1


def test_v15r3_m2_the_stop_has_its_text_and_is_raised_by_the_save_itself():
    """Reads the new name DESK_SYNC_STOP (fails on v15r2 on that name: the pin of the text)."""
    assert M.DESK_SYNC_STOP == ("the Desk file was replaced but its folder could not be synced, so what the disk holds "
                                "is not known")
    assert issubclass(M.MarketStopped, M.MarketError)


def test_v15r3_keep_a_desk_save_that_fails_before_the_rename_is_a_plain_error_and_nothing_stops(tmp_path, monkeypatch):
    """Nothing was replaced: the Desk file is as it was, memory goes back, the answer is simply sent again."""
    host, w = _delivered(tmp_path)
    m = w.market
    before = host.files()
    error = _fault(monkeypatch, host, lambda: m.dispute(w.dispute_record("bob", "j")), where="rename", error=M.MarketError,
                   match="the Desk counter file cannot be written: Input/output error")
    assert not isinstance(error, M.MarketStopped) and m._write_stop is None
    desk_tmp = host.desk.with_name("desk.json.tmp")
    assert host.files() == before and m.status("j") == M.STATUS_DELIVERED and m._pending == {} and desk_tmp.exists()
    m.dispute(w.dispute_record("bob", "j"))  # sent again: taken
    assert m.status("j") == M.STATUS_REVIEW
    w = host.restart(w, T1)
    assert w.market.status("j") == M.STATUS_REVIEW


def test_v15r3_keep_a_marketplace_without_a_desk_file_has_nothing_to_sync(tmp_path):
    w_host, w = s1c._first(tmp_path)
    # FIX-T (as FIX-R in s1c pre_v15): DEFS r18 (review V17 M1) refuses a second marketplace with no Desk path on the ledger
    # the host's market holds (a fencing rule); the plain marketplace gets its own loaded copy of the ledger file
    plain = M.Marketplace(netuid=NETUID, params=launch_params(), members=w.members,
                          ledger=E.EscrowLedger.load(w_host.ledger, w.oracle, w.clock), oracle=w.oracle,
                          desk=w.desk, clock=w.clock, seed_of=lambda job_id: b"\x07" * 32)
    plain._save_desk_counts()
    assert plain._write_stop is None


# ================================================================ F1: the settle hold of the appeal window

def test_v15r3_f1_a_first_verdict_of_the_judges_is_not_settled_inside_its_appeal_window(tmp_path):
    """review's probe: v15r2 settled 0 seconds after the verdict, and the appeal was then refused ("a settled,
    refunded or paid job cannot be appealed")."""
    host, w = _judged(tmp_path, "k2", "k3")
    m = w.market
    for job_id, mark in (("k", 9000), ("k2", 9000), ("k3", 3000)):
        m.verdict(job_id, mark, M.METHOD_JUDGES, H)
    head, units = w.ledger.head_hash(), len(host.units())
    for now in (T1, "2026-11-18T12:00:00Z", LAST):  # 0 s, 36 h and one second before the 72-hour mark
        w.clock.now = now
        for job_id in ("k", "k2", "k3"):  # a pass (paid) and a fail (refunded) alike
            with pytest.raises(M.MarketError, match=HELD + " \\(at 2026-11-20T00:00:00Z\\)") as caught:
                m.settle(job_id)
            assert not isinstance(caught.value, M.MarketStopped)
    assert w.ledger.head_hash() == head and len(host.units()) == units and m.settled_jobs() == []  # nothing moved
    assert [m.status(job_id) for job_id in ("k", "k2", "k3")] == [M.STATUS_ACCEPTED] * 3
    # the right the hold protects: in the last second of the window the appeal is still taken
    m.mark_appeal("k2")
    assert m.status("k2") == M.STATUS_REVIEW
    w = host.restart(w, LAST)
    m = w.market
    # v15r4 (an owner ruling): at EXACTLY 72 hours the appeal is late, and from that instant the job is settled
    w.clock.now = END
    with pytest.raises(M.MarketError, match=CLOSED):
        m.mark_appeal("k")
    assert m.settle("k") is not None and m.settle("k3") is not None  # FIX-F (an owner ruling two keys, an owner ruling): the payer accepted in full; a refusing mark is the quality only: paid
    with pytest.raises(M.MarketError, match="not ready to settle"):
        m.settle("k2")  # in review: it waits for the appeal panel
    # the appeal panel's verdict has no further appeal: it is settled at once
    m.verdict("k2", 9000, M.METHOD_JUDGES, H)
    assert m.settle("k2") is not None
    final = host.restart(w, "2026-11-20T01:00:00Z")
    assert [final.market.status(job_id) for job_id in ("k", "k2", "k3")] == [M.STATUS_SETTLED] * 3  # FIX-F (D-3)
    assert len(final.market.settled_jobs()) == 3


def test_v15r3_f1_a_disputed_job_the_judges_decided_is_held_too(tmp_path):
    host, w = _delivered(tmp_path, "k")
    m = w.market
    m.dispute(w.dispute_record("bob", "j"))
    m.accept(w.acceptance("ann", "k", 5000))  # a part acceptance: the whole job goes to the judges
    m.verdict("j", 9000, M.METHOD_JUDGES, H)
    m.verdict("k", 1000, M.METHOD_JUDGES, H)
    for job_id in ("j", "k"):
        with pytest.raises(M.MarketError, match=HELD):
            m.settle(job_id)
    w = host.restart(w, AFTER)
    # FIX-F (an owner ruling; FIX-D B2-3): a dispute verdict is never below the payer's accepted part: k's refusing
    # verdict pays the 5000 the payer accepted (the rest goes back); it does not refund the whole lock
    assert w.market.settle("j") is not None and w.market.settle("k") is not None
    assert w.market._jobs["k"].accept_bp == 5000


def test_v15r3_f1_a_seeded_task_the_judges_marked_is_held_too(tmp_path):
    host, w = s1c._first(tmp_path)
    m = w.market
    m.post_job(w.seed_job("s", 2))
    for name in ("bob", "cy", "dee"):
        m.bid(w.bid(name, "s"))
    names = [w.name_of(address) for address, _share in m.seed_draw("s")]
    j6_applications_closed(w, "s")  # FIX-B2: J6, 24 h of applications before the award
    m.award(w.award("desk", "s", names[0]))
    for name in names[1:]:
        m.seed_codeliver(w.delivery(name, "s"))
    m.deliver(w.delivery(names[0], "s"))
    m.accept(w.acceptance("requester", "s"))  # FIX-F (an owner ruling): the customer's key, then the mark decides
    m.verdict("s", 8000, M.METHOD_JUDGES, H)  # at T0 + 24 h (FIX-B2: J6 moved the award, so every time below is +24 h)
    m.seed_coverdict("s", w.addr(names[1]), 9500, H)
    m.seed_coverdict("s", w.addr(names[2]), 7000, H)
    head = w.ledger.head_hash()
    with pytest.raises(M.MarketError, match=HELD + " \\(at 2026-11-17T00:00:00Z\\)"):
        m.settle("s")
    w.clock.now = "2026-11-16T23:59:59Z"
    with pytest.raises(M.MarketError, match=HELD):
        m.settle("s")
    assert w.ledger.head_hash() == head
    w.clock.now = "2026-11-17T00:00:00Z"  # v15r4 (an owner ruling): settled AT the 72-hour mark
    assert m.settle("s") is not None
    new = host.restart(w, "2026-11-17T01:00:00Z")
    assert len(new.market.settled_jobs()) == 3


def test_v15r3_keep_what_was_never_appealable_is_settled_at_once(tmp_path):
    """A program's verdict, the buyer's own acceptance and acceptance by silence are no verdicts of the judges."""
    host, w = _judged(tmp_path, check=M.CHECK_PROGRAM)
    w.market.verdict("k", 9000, M.METHOD_PROGRAM, H)
    assert w.market.settle("k") is not None
    (tmp_path / "b").mkdir()
    host2, w2 = s1c._accepted(tmp_path / "b")
    assert w2.market.settle("j") is not None
    (tmp_path / "c").mkdir()
    host3, w3 = _delivered(tmp_path / "c")
    w3.clock.now = SILENT
    assert w3.market.auto_accept() == ["j"] and w3.market.settle("j") is not None


def test_v15r3_the_seam_of_the_older_test_files_is_off_here_and_is_no_product_switch():
    """(Reads the new names of v15r3: on v15r2 it fails on those names.)"""
    import inspect

    import conftest

    assert V15R3_RULES is True and conftest.OLD_TEST_ROUND == 1000
    assert M.Marketplace._hold_for_appeal.__qualname__ == "Marketplace._hold_for_appeal"  # the real one
    assert M.Marketplace.judge_round_for("2026-11-20T00:00:00Z") == ROUND
    # the product reads no environment variable and no flag for either rule
    source = inspect.getsource(M.Marketplace._hold_for_appeal) + inspect.getsource(M.Marketplace.judge_round_for) \
        + inspect.getsource(M.Marketplace._appeal_base) + inspect.getsource(M.Marketplace.fix_judge_round)
    assert "environ" not in source and "getenv" not in source


# ---------------------------------------------------------------- F1: a verdict recovered at a start

def _recovered(tmp_path, monkeypatch, boot_at):
    """Job k: its first judges' verdict (9000, at T1) reached the Desk file and never the journal; the process died;
    a new one starts at boot_at."""
    host, w = _judged(tmp_path)
    units = len(host.units())
    _between_the_files(monkeypatch, lambda: w.market.verdict("k", 9000, M.METHOD_JUDGES, H))
    w = host.boot(boot_at)
    assert w.market.replay_notes() == [_taken("k", S.DOMAIN_VERDICT), _recovered_note("k"), _appended(units + 1, 2)]
    return host, w


def test_v15r3_f1_a_recovered_first_verdict_gets_a_signed_record_and_both_parties_must_be_told(tmp_path, monkeypatch):
    host, w = _recovered(tmp_path, monkeypatch, "2026-11-17T05:00:00Z")
    m = w.market
    unit = host.units()[-1]["records"]
    verdict = S.parse(unit[0])
    assert verdict.record()["schema"] == M.VERDICT_SCHEMA and verdict.record()["verdict_utc"] == T1  # never changed
    recovered = S.open_signed(unit[1], S.DOMAIN_VERDICT, signer=m.desk_address)
    assert recovered == {"schema": M.VERDICT_RECOVERED_SCHEMA, "netuid": NETUID, "job_id": "k", "validator": m.desk_address,
                         "verdict_sha256": verdict.payload_sha256, "recovered_utc": "2026-11-17T05:00:00Z"}
    job = m._jobs["k"]
    assert (job.verdict_utc, job.verdict_recovered_utc, job.verdict_notice_utc) == (T1, "2026-11-17T05:00:00Z", None)
    assert m.verdict_notices_due() == [{"job_id": "k", "poster": w.addr("ann"), "supplier": job.supplier,
                                        "verdict_sha256": verdict.payload_sha256, "verdict_utc": T1, "accept_bp": 10000,
                                        "quality_bp": 9000, "recovered_utc": "2026-11-17T05:00:00Z"}]
    # the journal tells the whole story: the next start has nothing to report and the job is still due a notice
    w = host.restart(w, "2026-11-17T06:00:00Z")
    m = w.market
    assert [item["job_id"] for item in m.verdict_notices_due()] == ["k"]
    assert m._jobs["k"].verdict_recovered_utc == "2026-11-17T05:00:00Z"
    # the Desk records the notice, once
    w.clock.now = "2026-11-17T07:00:00Z"
    units = len(host.units())
    notice = S.open_signed(m.record_verdict_notice("k"), S.DOMAIN_VERDICT, signer=m.desk_address)
    assert notice == {"schema": M.VERDICT_NOTICE_SCHEMA, "netuid": NETUID, "job_id": "k", "validator": m.desk_address,
                      "verdict_sha256": verdict.payload_sha256, "notice_utc": "2026-11-17T07:00:00Z"}
    assert len(host.units()) == units + 1 and m.verdict_notices_due() == [] and m._jobs["k"].verdict_notice_utc == "2026-11-17T07:00:00Z"
    with pytest.raises(M.MarketError, match="already recorded \\(once\\)"):
        m.record_verdict_notice("k")
    w = host.restart(w, "2026-11-17T08:00:00Z")
    assert w.market._jobs["k"].verdict_notice_utc == "2026-11-17T07:00:00Z" and w.market.verdict_notices_due() == []


def test_v15r3_f1_the_window_of_a_recovered_verdict_runs_from_the_notice(tmp_path, monkeypatch):
    """review's probe: after a recovered verdict and 73 hours down, v15r2 refused the appeal (window closed) and
    settled at once. Owner ruling: the window starts when both parties are recorded as told.
    (The job's appeal cutoff is 2026-11-24T00:00:00Z, 168 hours after its delivery at T1: this window ends
    before it. A window that would run past it: tests/test_judges_v15r4.py.)"""
    host, w = _recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")  # 73 hours after the verdict
    m = w.market
    head = w.ledger.head_hash()
    # nobody was told yet: the window has not started. Not settled, however long the market was down.
    for now in ("2026-11-20T01:00:00Z", "2026-11-30T00:00:00Z"):
        w.clock.now = now
        with pytest.raises(M.MarketError, match=NOT_STARTED):
            m.settle("k")
    assert w.ledger.head_hash() == head
    w.clock.now = "2026-11-20T02:00:00Z"
    m.record_verdict_notice("k")
    # from the notice: 72 hours, to the second
    for now in ("2026-11-20T02:00:00Z", "2026-11-23T01:59:59Z"):
        w.clock.now = now
        with pytest.raises(M.MarketError, match=HELD + " \\(at 2026-11-23T02:00:00Z\\)"):
            m.settle("k")
    w = host.restart(w, "2026-11-23T02:00:00Z")  # v15r4 (an owner ruling): EXACTLY 72 hours after the notice
    m = w.market
    with pytest.raises(M.MarketError, match=CLOSED):
        m.mark_appeal("k")
    assert m.held_for_person() == [] and m.settle("k") is not None
    final = host.restart(w, "2026-11-23T03:00:00Z")
    assert final.market.status("k") == M.STATUS_SETTLED
    # v15r4 (an owner ruling): the rule is fixed; the setting and its list of values are gone
    assert not hasattr(M, "RECOVERED_VERDICT_APPEAL_BASE") and not hasattr(M, "RECOVERED_VERDICT_APPEAL_BASES")


@pytest.mark.parametrize("when", ["before the notice", "inside the window", "at its last second"])
def test_v15r3_f1_a_recovered_verdict_can_be_appealed_until_its_window_has_closed(tmp_path, monkeypatch, when):
    host, w = _recovered(tmp_path, monkeypatch, "2026-11-20T01:00:00Z")  # 73 hours after the verdict (v15r2: closed)
    m = w.market
    if when != "before the notice":
        w.clock.now = "2026-11-20T02:00:00Z"
        m.record_verdict_notice("k")
    w.clock.now = {"before the notice": "2026-11-21T00:00:00Z", "inside the window": "2026-11-21T00:00:00Z",
                   "at its last second": "2026-11-23T01:59:59Z"}[when]  # v15r4: one second before the 72-hour mark
    if when == "before the notice":  # v15r5 (audit V15R4 review): no appeal before the notice; the refused one is not used up
        with pytest.raises(M.MarketError, match="not recorded as told yet"):
            m.mark_appeal("k")
        assert m.status("k") == M.STATUS_ACCEPTED and not m._jobs["k"].appealed
        return
    m.mark_appeal("k")
    assert m.status("k") == M.STATUS_REVIEW and m.verdict_notices_due() == []
    with pytest.raises(M.MarketError, match="no recovered first verdict of the judges waiting for a notice"):
        m.record_verdict_notice("k")  # an appealed verdict is no longer waiting for a notice
    w = host.restart(w, "2026-11-23T03:00:00Z")  # the journal replays under the same rule
    w.market.verdict("k", 3000, M.METHOD_JUDGES, H)
    # FIX-F (an owner ruling): after the payer's full acceptance an appeal verdict pays the whole award
    # (the panel's refusing mark sets the quality and the credit, not the money)
    assert w.market.settle("k") is not None
    host.restart(w, "2026-11-23T04:00:00Z")


# v15r4 (an owner ruling): three tests stood here, of the bases "restart" and "verdict" and of the constant that
# chose between them. Those are removed from the code; the fixed rule is tested in tests/test_judges_v15r4.py.


def test_v15r3_f1_replay_closes_the_window_of_a_recovered_verdict_after_its_notice(tmp_path, monkeypatch):
    """The reopen record replay writes again from the Desk file's persisted appeal time is refused when that time is
    after the window (the Desk file is not signed: its time is checked like any other)."""
    host, w = _recovered(tmp_path, monkeypatch, "2026-11-18T00:00:00Z")
    m = w.market
    w.clock.now = "2026-11-18T01:00:00Z"
    m.record_verdict_notice("k")  # the window runs to 2026-11-21T01:00:00Z
    w.clock.now = "2026-11-18T02:00:00Z"
    _between_the_files(monkeypatch, lambda: m.mark_appeal("k"))
    crashed = host.files()
    raw = json.loads(crashed[1])
    raw[M.JOB_LANES_KEY]["k"]["appeal_utc"] = "2026-11-21T01:00:01Z"
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    host.refused("the appeal window \\(72 hours after the judges' verdict\\) was closed")
    raw[M.JOB_LANES_KEY]["k"]["appeal_utc"] = "2026-11-16T23:59:59Z"  # before the verdict itself
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    host.refused("the appeal window \\(72 hours after the judges' verdict\\) was closed")
    # v15r4 (an owner ruling): EXACTLY 72 hours after the notice is late in replay too (v15r3 took it)
    raw[M.JOB_LANES_KEY]["k"]["appeal_utc"] = "2026-11-21T01:00:00Z"
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    host.refused("the appeal window \\(72 hours after the judges' verdict\\) was closed")
    raw[M.JOB_LANES_KEY]["k"]["appeal_utc"] = "2026-11-21T00:59:59Z"  # its last second
    host.files(crashed[0], json.dumps(raw).encode(), crashed[2])
    assert host.boot("2026-11-21T02:00:00Z").market.status("k") == M.STATUS_REVIEW


def _journal_with(host, w, *records):
    """The three files with one more unit in the journal: these Desk-signed records (the test plays a Desk that
    writes what the live paths never write)."""
    ledger, desk, journal = host.files()
    units = [unit["records"] for unit in host.units()] + [[S.seal(dict(record), S.DOMAIN_VERDICT, w.keys["desk"]).to_dict()
                                                          for record in records]]
    raw = json.loads(desk)
    raw.pop(M.JOURNAL_HEAD_KEY, None)
    host.files(ledger, json.dumps(raw).encode(), s1c._chain(units))


def test_v15r3_f1_the_two_new_records_are_taken_only_where_they_belong(tmp_path, monkeypatch):
    host, w = _judged(tmp_path, "k2")
    m = w.market
    signed = m.verdict("k", 9000, M.METHOD_JUDGES, H)  # a verdict the parties saw: never recovered
    sha = S.parse(signed).payload_sha256
    desk = m.desk_address
    with pytest.raises(M.MarketError, match="no recovered first verdict of the judges waiting for a notice"):
        m.record_verdict_notice("k")
    with pytest.raises(M.MarketError, match="no recovered first verdict of the judges waiting for a notice"):
        m.record_verdict_notice("k2")  # no verdict at all
    assert m.verdict_notices_due() == []
    w.market.close()
    saved = host.files()
    recovered = {"schema": M.VERDICT_RECOVERED_SCHEMA, "netuid": NETUID, "job_id": "k", "validator": desk,
                 "verdict_sha256": sha, "recovered_utc": "2026-11-17T01:00:00Z"}
    notice = {"schema": M.VERDICT_NOTICE_SCHEMA, "netuid": NETUID, "job_id": "k", "validator": desk,
              "verdict_sha256": sha, "notice_utc": "2026-11-17T02:00:00Z"}
    cases = [
        ((notice,), "a notice is recorded only for a recovered verdict"),
        ((recovered, recovered), "already recorded as recovered \\(once\\)"),
        ((recovered, notice, notice), "the notice of this verdict is already recorded \\(once\\)"),
        ((dict(recovered, verdict_sha256=H),), "not about the job's standing first verdict of the judges"),
        ((dict(recovered, job_id="k2"),), "not about the job's standing first verdict of the judges"),
        ((dict(recovered, recovered_utc="yesterday"),), "recovered_utc must be UTC time"),
        ((recovered, dict(notice, notice_utc="soon")), "notice_utc must be UTC time"),
        ((dict(recovered, extra=1),), "has unknown fields: extra"),
    ]
    for records, text in cases:
        host.files(*saved)
        _journal_with(host, w, *records)
        host.refused(text)
    # signed by somebody who is not the Desk: refused like any Desk-only kind
    host.files(*saved)
    ledger, desk_file, journal = host.files()
    forged = S.seal(dict(recovered, validator=w.addr("bob")), S.DOMAIN_VERDICT, w.keys["bob"]).to_dict()
    host.files(ledger, desk_file, s1c._chain([unit["records"] for unit in host.units()] + [[forged]]))
    host.refused("only the Desk signs a roa.verdict-recovered/1 record")
    # and where they DO belong they are taken
    host.files(*saved)
    _journal_with(host, w, recovered, notice)
    new = host.boot("2026-11-17T03:00:00Z")
    job = new.market._jobs["k"]
    assert (job.verdict_recovered_utc, job.verdict_notice_utc) == ("2026-11-17T01:00:00Z", "2026-11-17T02:00:00Z")


def test_v15r3_f1_a_new_verdict_clears_the_recovered_state_and_a_failed_save_puts_it_back(tmp_path, monkeypatch):
    host, w = _recovered(tmp_path, monkeypatch, "2026-11-17T05:00:00Z")
    m = w.market
    job = m._jobs["k"]
    first = job.verdict_sha256
    w.clock.now = "2026-11-17T06:00:00Z"
    # v15r5 (audit V15R4 review-2; CHANGED by design): the appeal of a recovered verdict needs its notice recorded first
    with pytest.raises(M.MarketError, match="not recorded as told yet"):
        m.mark_appeal("k")
    m.record_verdict_notice("k")
    m.mark_appeal("k")
    w.clock.now = "2026-11-17T07:00:00Z"

    def no_disk(self):
        raise M.MarketError("the Desk counter file cannot be written: TEST")

    with monkeypatch.context() as patch:
        patch.setattr(M.Marketplace, "_save_desk_counts", no_disk)
        with pytest.raises(M.MarketError, match="cannot be written: TEST"):
            m.verdict("k", 3000, M.METHOD_JUDGES, H)
    assert (job.verdict_sha256, job.verdict_recovered_utc, job.verdict_utc) == (first, "2026-11-17T05:00:00Z", T1)
    assert job.verdict_notice_utc == "2026-11-17T06:00:00Z"  # the notice is put back with the rest
    signed = m.verdict("k", 3000, M.METHOD_JUDGES, H)
    assert job.verdict_sha256 == S.parse(signed).payload_sha256 != first
    assert (job.verdict_recovered_utc, job.verdict_notice_utc) == (None, None)
    w = host.restart(w, "2026-11-17T08:00:00Z")
    assert w.market._jobs["k"].verdict_recovered_utc is None and w.market.verdict_notices_due() == []


def test_v15r3_f1_a_recovered_dispute_gets_no_recovered_record(tmp_path, monkeypatch):
    """(Reads the new call verdict_notices_due: on v15r2 it fails on that name.)"""
    host, w = _delivered(tmp_path)
    units = len(host.units())
    _between_the_files(monkeypatch, lambda: w.market.dispute(w.dispute_record("bob", "j")))
    w = host.boot(T1)
    assert w.market.replay_notes() == [_taken("j", S.DOMAIN_DISPUTE), _appended(units + 1, 2)]  # FIX-Z4-3: + its receipt
    assert w.market.verdict_notices_due() == []


def test_v15r3_f1_a_recovered_program_verdict_is_no_verdict_of_the_judges(tmp_path, monkeypatch):
    """Only a judges' verdict can be appealed: a program's recovered verdict gets no record and no hold.
    (Reads the new call verdict_notices_due: on v15r2 it fails on that name.)"""
    host, w = _judged(tmp_path, check=M.CHECK_PROGRAM)  # with a judging record: the verdict's save carries its copy
    units = len(host.units())
    _between_the_files(monkeypatch, lambda: w.market.verdict("k", 9000, M.METHOD_PROGRAM, H))
    w = host.boot("2026-11-17T01:00:00Z")
    assert w.market.replay_notes() == [_taken("k", S.DOMAIN_VERDICT), _appended(units + 1)]
    assert w.market.verdict_notices_due() == [] and w.market.settle("k") is not None


# ================================================================ M1: the judging round is derived, never accepted

def test_v15r3_m1_the_judging_round_is_the_first_round_after_the_deadline_and_no_other_is_taken(tmp_path):
    """v15r2 took any number above 0, once: whoever called fix_judge_round chose the round (review M1)."""
    host, w = _judged(tmp_path, fix=False)
    m = w.market
    assert m.job_record("k")["deadline_utc"] == "2026-11-20T00:00:00Z"
    before = host.files()
    for other in (1000, 1, ROUND - 1, ROUND + 1, 2 ** 63):
        with pytest.raises(M.MarketError, match="this is not the job's judging round: the round is the first drand quicknet "
                                                "round after the job's deadline and no other is taken"):
            m.fix_judge_round("k", other)
    for no_number in (0, -1, True, "34109813", 34109813.0):
        with pytest.raises(M.MarketError, match="drand_round is a whole number above 0"):
            m.fix_judge_round("k", no_number)
    assert host.files() == before and m.judge_fields("k")["drand_round"] is None  # nothing was fixed, nothing written
    assert m.fix_judge_round("k") == ROUND  # no number is needed: the market derives it
    assert m.judge_fields("k")["drand_round"] == ROUND and _desk(host)[M.JOB_LANES_KEY]["k"]["drand_round"] == ROUND
    assert m.fix_judge_round("k", ROUND) == ROUND and m.fix_judge_round("k") == ROUND  # the same round again: fine
    with pytest.raises(M.MarketError, match="not the job's judging round"):
        m.fix_judge_round("k", ROUND + 1)
    w = host.restart(w, T1)
    assert w.market.judge_fields("k")["drand_round"] == ROUND


def test_v15r3_m1_the_round_follows_the_jobs_own_signed_deadline(tmp_path):
    host, w = s1c._first(tmp_path)
    s1c._post(w, "a", check=M.CHECK_JUDGES)
    s1c._post(w, "b", check=M.CHECK_JUDGES, deadline_utc="2026-11-20T00:00:01Z")
    s1c._post(w, "c", check=M.CHECK_JUDGES, deadline_utc="2026-11-19T23:59:59Z")
    m = w.market
    assert [m.fix_judge_round(job_id) for job_id in ("a", "b", "c")] == [ROUND, ROUND, ROUND - 1]
    assert M.Marketplace.judge_round_for("2026-11-20T00:00:03Z") == ROUND + 1


def test_v15r3_m1_a_round_in_the_desk_file_that_is_not_the_derived_one_does_not_start(tmp_path):
    """The Desk file is not signed. v15r2 took whatever number stood there as the job's round."""
    host, w = _judged(tmp_path)
    w.market.close()
    ledger, desk, journal = host.files()
    for other in (1000, ROUND + 1, "34109813", True):
        raw = json.loads(desk)
        raw[M.JOB_LANES_KEY]["k"]["drand_round"] = other
        host.files(ledger, json.dumps(raw).encode(), journal)
        host.refused("the persisted judging record of this job holds a drand round that is not the first round after the "
                     "job's deadline")
    host.files(ledger, desk, journal)
    assert host.boot(T1).market.judge_fields("k")["drand_round"] == ROUND


def test_v15r3_m1_no_round_is_fixed_when_it_cannot_be_derived(tmp_path, monkeypatch):
    """Fail closed. (Reads the new function drand.first_round_after: on v15r2 it fails on that name.)"""
    from roa.judges import drand

    host, w = _judged(tmp_path, fix=False)
    m = w.market
    before = host.files()

    def broken(deadline_utc):
        raise RuntimeError("TEST: no drand module")

    with monkeypatch.context() as patch:
        patch.setattr(drand, "first_round_after", broken)
        for call in (lambda: m.fix_judge_round("k"), lambda: m.fix_judge_round("k", ROUND)):
            with pytest.raises(M.MarketError, match="the drand round of a job cannot be derived from its deadline: TEST"):
                call()
    with monkeypatch.context() as patch:
        patch.setattr(drand, "QUICKNET_PERIOD", 30)  # the SDK's constant and the pin differ
        with pytest.raises(M.MarketError, match="cannot be derived from its deadline: the pinned quicknet genesis time and "
                                                "period differ from the SDK's"):
            m.fix_judge_round("k")
    assert host.files() == before and m.judge_fields("k")["drand_round"] is None
    assert m.fix_judge_round("k") == ROUND


# ================================================================ N1 + N2: a verdict time without its record

def _v15r1_cut_verdict(tmp_path, monkeypatch, check=M.CHECK_JUDGES):
    """The three files a v15r1 process left when it died at a first verdict of job k: the verdict's time in the
    judging record, no signed verdict anywhere (v15r1 kept no copy), the journal ending at the delivery."""
    host, w = _judged(tmp_path, check=check)
    method = M.METHOD_JUDGES if check == M.CHECK_JUDGES else M.METHOD_PROGRAM
    _between_the_files(monkeypatch, lambda: w.market.verdict("k", 9000, method, H))
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    assert raw.pop(PENDING)["k"]
    raw[M.JOB_LANES_KEY]["k"]["verdict_utc"] = T1
    host.files(ledger, json.dumps(raw).encode(), journal)
    return host


def test_v15r3_n2_a_verdict_time_without_its_record_is_review_and_a_note_never_a_silent_delivered(tmp_path, monkeypatch):
    """review N2, reproduced by a second review: v15r2 started, gave the job back as "delivered" and replay_notes() was EMPTY."""
    host = _v15r1_cut_verdict(tmp_path, monkeypatch)
    before = host.files()
    w = host.boot("2026-11-17T01:00:00Z")
    m = w.market
    assert m.replay_notes() == [_lost_note("k", T1, "review")]
    # FIX-I (NC-F7; an owner ruling two keys): _judged gives the payer's FULL key before the verdict, so accept_bp holds the
    # payer's own 10000 (never a share inferred from the stray verdict time); the mark itself is still not inferred
    assert m.status("k") == M.STATUS_REVIEW and m._jobs["k"].verdict_utc is None
    assert m._jobs["k"].quality_bp is None and m._jobs["k"].accept_bp in (None, 10000)
    assert host.files() == before  # a note, not a change: nothing was inferred, nothing was written
    with pytest.raises(M.MarketError, match="not ready to settle"):
        m.settle("k")
    with pytest.raises(M.MarketError, match="only a job decided by the judges can be appealed"):
        m.mark_appeal("k")
    # not judged yet: the next start says it again (the note does not wear off)
    w.market.close()
    w = host.boot("2026-11-17T02:00:00Z")
    m = w.market
    assert m.replay_notes() == [_lost_note("k", T1, "review")] and m.status("k") == M.STATUS_REVIEW
    # judged again: the verdict is a record now, the stray time is gone, and the next start is clean
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    assert "verdict_utc" not in _desk(host)[M.JOB_LANES_KEY]["k"]
    w = host.restart(w, "2026-11-17T03:00:00Z")
    assert w.market.status("k") == M.STATUS_ACCEPTED and w.market._jobs["k"].verdict_utc == "2026-11-17T02:00:00Z"


def test_v15r3_n2_a_program_checked_job_stays_delivered_but_is_never_silent(tmp_path, monkeypatch):
    """A review would ask the judges for a verdict the next replay refuses ("this job is checked by program")."""
    host = _v15r1_cut_verdict(tmp_path, monkeypatch, check=M.CHECK_PROGRAM)
    w = host.boot("2026-11-17T01:00:00Z")
    m = w.market
    assert m.replay_notes() == [_lost_note("k", T1, "delivered")] and m.status("k") == M.STATUS_DELIVERED
    m.verdict("k", 9000, M.METHOD_PROGRAM, H)
    w = host.restart(w, "2026-11-17T02:00:00Z")
    assert w.market.status("k") == M.STATUS_ACCEPTED


def test_v15r3_n2_a_lost_appeal_verdict_time_is_a_note_too(tmp_path, monkeypatch):
    """v15r1 at an appeal panel's verdict: the journal ends at the reopen record; the Desk file holds the lost
    verdict's time. The job is in review (the journal says so); v15r2 said nothing."""
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")
    m.close()
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw[M.JOB_LANES_KEY]["k"]["verdict_utc"] = "2026-11-17T03:00:00Z"
    host.files(ledger, json.dumps(raw).encode(), journal)
    w = host.boot("2026-11-17T04:00:00Z")
    assert w.market.replay_notes() == [_lost_note("k", "2026-11-17T03:00:00Z", "review")]
    assert w.market.status("k") == M.STATUS_REVIEW and w.market._jobs["k"].verdict_utc == T1


def test_v15r3_n2_a_verdict_time_on_a_buyer_checked_job_nobody_disputed_does_not_start(tmp_path):
    """Two stores, two stories: a buyer-checked job gets a verdict only after a dispute. Silence could accept it."""
    host, w = _delivered(tmp_path)
    w.market.fix_judge_round("j", ROUND)
    w.market.close()
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw[M.JOB_LANES_KEY]["j"]["verdict_utc"] = T1
    host.files(ledger, json.dumps(raw).encode(), journal)
    host.refused("replay STOPPED at the persisted judging record of job j: the Desk file records a verdict time of this "
                 "buyer-checked job, but the journal holds neither a dispute nor a verdict of it")


def test_v15r3_n1_the_verdicts_time_is_not_written_into_the_judging_record(tmp_path):
    """review N1: a dead write since v15r2 (nothing read it)."""
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    assert "verdict_utc" not in _desk(host)[M.JOB_LANES_KEY]["k"] and "verdict_utc" not in m._job_lanes["k"]
    assert m._jobs["k"].verdict_utc == T1  # the job has it, from the verdict record
    w.clock.now = "2026-11-17T02:00:00Z"
    m.mark_appeal("k")
    w.clock.now = "2026-11-17T03:00:00Z"
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    assert "verdict_utc" not in _desk(host)[M.JOB_LANES_KEY]["k"]
    host.restart(w, "2026-11-17T04:00:00Z")


def test_v15r3_keep_a_desk_file_of_v15r2_with_the_time_of_the_verdict_the_journal_holds_starts_without_a_note(tmp_path):
    """What v15r2 wrote in good order: the same time in the judging record and in the verdict record."""
    host, w = _judged(tmp_path)
    m = w.market
    m.verdict("k", 9000, M.METHOD_JUDGES, H)
    m.close()
    ledger, desk, journal = host.files()
    raw = json.loads(desk)
    raw[M.JOB_LANES_KEY]["k"]["verdict_utc"] = T1
    host.files(ledger, json.dumps(raw).encode(), journal)
    new = host.boot("2026-11-17T01:00:00Z")
    assert new.market.replay_notes() == [] and new.market.status("k") == M.STATUS_ACCEPTED
    assert new.market._jobs["k"].verdict_utc == T1
