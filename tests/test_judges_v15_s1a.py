"""Judges v15 S1a (audit V14 A1-A3): journal replay takes each record kind only from the role that may write
it, checks its schema, applies only legal steps, and is atomic (any error: nothing changed, STOPPED)."""

from __future__ import annotations

import copy

import pytest
from conftest import j6_applications_closed, payer_accepts  # FIX-B2 (J6, Q1)

import tests.test_judges_v12 as v12
import tests.test_judges_v14 as v14
from roa.economy import signed as S

# v15 S1b: the Desk's receipt (JOB_R, DELIVERY_R) follows the job record and the delivery record
# FIX-B2 Q1 (an owner ruling, DEFS two keys an owner ruling): the payer's acceptance (ACCEPT) stands before the judges' verdict (the mark)
JOB, JOB_R, BID, AWARD, DELIVERY, DELIVERY_R, ACCEPT, VERDICT, APPEAL, VERDICT2, SETTLE = range(11)
ALL = list(range(11))


def _settled(tmp_path):
    """job-1 (open, judged) from post to payment: 11 journal records, in the order of the names above."""
    w, M, m = v14._appealed(tmp_path)
    m.verdict("job-1", 9000, M.METHOD_JUDGES, "cd" * 32)
    assert m.settle("job-1") is not None
    journal = m.journal()
    assert [S.parse(e).domain for e in journal] == [
        S.DOMAIN_JOB, S.DOMAIN_JOB, S.DOMAIN_BID, S.DOMAIN_AWARD, S.DOMAIN_DELIVERY, S.DOMAIN_DELIVERY, S.DOMAIN_ACCEPT,
        S.DOMAIN_VERDICT, S.DOMAIN_APPEAL, S.DOMAIN_VERDICT, S.DOMAIN_SETTLE]
    return w, M, m, journal


def _resign(entry, key, **changes):
    """The same record with changes, signed again by key: a well-formed envelope with a valid signature."""
    signed = S.parse(entry)
    record = signed.record()
    record.update(changes)
    return S.seal(record, signed.domain, key).to_dict()


def _fresh(m, M, tmp_path):
    """FIX-R: a restart on the same two books (v14._fresh), built from a marketplace that may be STALE already. DEFS r18b
    (stale = not the writer of its ledger any more): a stale marketplace refuses every read of its ledger property, so
    a second fresh start after an earlier one (which took the binding) names the ledger object directly. Same objects,
    same Desk path; the handover rules of the newer marketplace still run in full."""
    return M.Marketplace(netuid=m._netuid, params=m._params, members=m._members, ledger=m.__dict__["_ledger_book"],
                         oracle=m._oracle, desk=m._desk, clock=m._clock, vetted_buyers=m._vetted, seed_of=m._seed_of,
                         desk_counter_path=m._desk_counter_path)


def _stopped(m, M, tmp_path, journal, match):
    """Replay journal into a fresh marketplace: it must STOP with nothing changed (memory and Desk file)."""
    m2 = _fresh(m, M, tmp_path)
    path = tmp_path / "desk.json"
    before = (path.read_bytes(), copy.deepcopy(m2._job_lanes), copy.deepcopy(m2._saved_draws), copy.deepcopy(m2._desk_posts))
    # FIX-M (FIX-H NC-F2): a fresh marketplace on a ledger whose outbox holds an unconfirmed settlement already shows
    # that re-send (owed to the journal, emitted at construction). The rule stays: the failed replay changes NOTHING.
    owed = (m2.journal(), m2.settled_jobs())
    assert m2._journal == []
    with pytest.raises(M.MarketStopped, match=match):
        m2.replay_journal(journal)
    assert m2._jobs == {} and m2._journal == [] and (m2.journal(), m2.settled_jobs()) == owed
    assert (path.read_bytes(), m2._job_lanes, m2._saved_draws, m2._desk_posts) == before
    return m2


def test_v15_s1a_the_true_journal_replays_and_both_tables_list_the_same_kinds(tmp_path):
    w, M, m, journal = _settled(tmp_path)
    assert set(M.Marketplace._REPLAY_SIGNER) == set(M.Marketplace._REPLAY_SCHEMA)
    assert issubclass(M.MarketStopped, M.MarketError)
    m2 = _fresh(m, M, tmp_path)
    assert m2.replay_journal(journal) == 11 and m2.journal() == journal
    assert m2.status("job-1") == M.STATUS_SETTLED


# ---------------------------------------------------------------- (a) authority per record kind

@pytest.mark.parametrize("index, who, field, match", [
    (VERDICT, "bob", "validator", "only the Desk"),
    (APPEAL, "bob", "validator", "only the Desk"),
    (SETTLE, "bob", "validator", "only the Desk"),
    (AWARD, "bob", "poster", "only the job's poster may award"),
    (DELIVERY, "cy", "supplier", "only the awarded supplier may deliver"),
])
def test_v15_s1a_a_record_signed_by_the_wrong_role_is_refused(tmp_path, index, who, field, match):
    w, M, m, journal = _settled(tmp_path)
    forged = _resign(journal[index], w.keys[who], **{field: w.addr(who)})  # a VALID signature of the wrong party
    _stopped(m, M, tmp_path, journal[:index] + [forged] + journal[index + 1:], match)


def test_v15_s1a_accept_and_dispute_only_from_the_parties_of_the_job(tmp_path):
    w, M = v12._market(tmp_path, "CHECK_BUYER")
    m = w.market
    base = m.journal()  # job + receipt, bid, award, delivery + receipt
    accept, dispute = w.acceptance("ann", "job-1"), w.dispute_record("bob", "job-1")
    _stopped(m, M, tmp_path, base + [_resign(accept, w.keys["bob"], poster=w.addr("bob"))], "only the job's customer \\(its poster, or a seeded task's requester\\) may accept")  # FIX-N: merged DEFS J2 text
    _stopped(m, M, tmp_path, base + [_resign(dispute, w.keys["cy"], by=w.addr("cy"))], "only the two parties")
    m2 = _fresh(m, M, tmp_path)
    # FIX-Z4-3 (RC2 audits review M3, review L3, review L; FIX-Z1-a): a dispute opens a review, so it counts only with the
    # Desk's intake receipt right after it (live writes the two as ONE unit); this hand-made journal gives it, signed by
    # the Desk at the dispute's own time (6 -> 8 records by design; without it the start STOPS)
    intake = m2._answer_intake_receipt("job-1", S.parse(dispute), S.parse(dispute).record()["dispute_utc"]).to_dict()
    assert m2.replay_journal(base + [dispute, intake]) == 8 and m2.status("job-1") == M.STATUS_REVIEW  # the supplier is a party


def test_v15_s1a_a_seeded_job_is_replayed_only_from_the_desk(tmp_path):
    w, M = v12._market(tmp_path, "CHECK_JUDGES")
    fake = w.job("ann", "job-seed", 1, demand_class=M.CLASS_SEED, check=M.CHECK_JUDGES)  # signed by a member
    _stopped(w.market, M, tmp_path, [fake], "only the Treasury's job desk posts seeded jobs")


def test_v15_s1a_a_cancel_is_replayed_from_the_poster_only_and_is_final(tmp_path):
    w, M = v12._market(tmp_path, "CHECK_BUYER")
    m = w.market
    m.post_job(w.job("ann", "job-2"))
    cancel = S.seal({"schema": M.CANCEL_SCHEMA, "netuid": m._netuid, "job_id": "job-2", "job_sha256": m._jobs["job-2"].sha256,
                     "poster": w.addr("ann"), "cancel_utc": w.clock.now}, S.DOMAIN_CANCEL, w.keys["ann"]).to_dict()
    m.cancel(cancel)
    journal = m.journal()
    forged = _resign(cancel, w.keys["bob"], poster=w.addr("bob"))
    _stopped(m, M, tmp_path, journal[:-1] + [forged], "only the job's poster may cancel")
    _stopped(m, M, tmp_path, journal + [cancel], "can no longer be cancelled")
    m2 = _fresh(m, M, tmp_path)
    assert m2.replay_journal(journal) == len(journal)
    assert m2.status("job-2") == M.STATUS_REFUNDED and m2.status("job-1") == M.STATUS_DELIVERED


# ---------------------------------------------------------------- (b) schema per kind

@pytest.mark.parametrize("changes, match", [
    ({"note": "x"}, "unknown fields"),
    ({"schema": "roa.delivery/2"}, "schema must be"),
    ({"delivery_sha256": "XY"}, "64 lower-case hex"),
])
def test_v15_s1a_the_schema_is_checked_per_kind(tmp_path, changes, match):
    w, M, m, journal = _settled(tmp_path)
    bad = _resign(journal[DELIVERY], w.keys["bob"], **changes)  # the right supplier, the wrong form
    _stopped(m, M, tmp_path, journal[:DELIVERY] + [bad], match)


def test_v15_s1a_a_kind_that_is_not_listed_is_refused(tmp_path):
    w, M, m, journal = _settled(tmp_path)
    other = S.seal({"netuid": m._netuid, "job_id": "job-1", "validator": m.desk_address}, S.DOMAIN_PENALTY, w.desk).to_dict()
    _stopped(m, M, tmp_path, journal + [other], "not replayable here")


# ---------------------------------------------------------------- (c) only legal steps

TO_DELIVERED = [JOB, JOB_R, BID, AWARD, DELIVERY, DELIVERY_R]
TO_ACCEPTED = TO_DELIVERED + [ACCEPT]  # FIX-B2 Q1: the payer's key is in; the verdict below is the mark

@pytest.mark.parametrize("pick, match", [
    ([JOB, JOB_R, BID, DELIVERY], "not waiting for a delivery"),  # no award record
    (TO_ACCEPTED + [VERDICT, VERDICT], "no delivery waiting for a verdict"),  # decided twice
    (TO_ACCEPTED + [VERDICT, APPEAL, APPEAL], "already appealed"),  # once per job
    (TO_ACCEPTED + [VERDICT, APPEAL, SETTLE], "not ready to settle"),  # the appeal is open
    (TO_ACCEPTED + [VERDICT, SETTLE], "never settled|does not match the replayed job"),  # another verdict
    (ALL + [SETTLE], "not ready to settle"),  # never paid twice
    (ALL + [BID], "not open for bids"),  # a settled job takes no record
    (ALL + [APPEAL], "already appealed"),
    ([JOB, JOB_R, JOB], "already used"),
    ([BID], "unknown job"),
])
def test_v15_s1a_only_legal_steps_are_replayed(tmp_path, pick, match):
    w, M, m, journal = _settled(tmp_path)
    _stopped(m, M, tmp_path, [journal[i] for i in pick], match)


# ---------------------------------------------------------------- (d) atomic, STOP, retry

def test_v15_s1a_replay_is_atomic_stops_the_market_and_a_good_retry_lifts_the_stop(tmp_path):
    w, M, m, journal = _settled(tmp_path)
    forged = _resign(journal[SETTLE], w.keys["bob"], validator=w.addr("bob"))
    m2 = _stopped(m, M, tmp_path, journal[:SETTLE] + [forged], "record 11 .*only the Desk")  # 10 good records, 1 bad
    # FIX-R (FIX-H NC-F2, as FIX-M in _stopped): the fresh marketplace already shows the outbox's owed re-send from its
    # construction; the rule stays: nothing a STOPPED marketplace or a failed replay does changes it
    owed = m2.journal()
    with pytest.raises(M.MarketStopped, match="STOPPED"):
        m2.post_job(w.job("ann", "job-2"))  # a stopped marketplace takes no record
    assert m2._jobs == {} and m2._journal == [] and m2.journal() == owed

    def broken():
        yield from journal[:4]
        raise RuntimeError("journal file unreadable")

    with pytest.raises(M.MarketStopped, match="RuntimeError"):
        m2.replay_journal(broken())  # an unexpected error is a STOP too
    assert m2._jobs == {} and m2._journal == [] and m2.journal() == owed
    assert m2.replay_journal(journal) == 11 and m2.status("job-1") == M.STATUS_SETTLED  # retry with the true journal
    assert m2.post_job(w.job("ann", "job-2")) == "job-2"  # the stop is lifted
    with pytest.raises(M.MarketError, match="fresh"):
        m2.replay_journal(journal)  # a running marketplace is never replayed into (and not stopped by the try)
    assert m2.status("job-2") == M.STATUS_OPEN


# ---------------------------------------------------------------- seeded jobs (lead only; co-results are S1b)

def test_v15_s1a_a_seeded_award_is_replayed_only_to_the_lead_of_the_rebuilt_draw(tmp_path):
    from roa.economy import escrow as E

    w, M = v12._market(tmp_path, "CHECK_JUDGES")
    m = w.market
    w.ledger.deposit(E.TREASURY_SEED, "TAO", 10 * 10**9, w.ref(), source=E.SOURCE_OTHER)
    m.post_job(w.seed_job("seed-1", 2))
    for name in ("ann", "bob", "cy"):
        m.bid(w.bid(name, "seed-1", 10**9))
    lead = w.name_of(m.seed_award_choice("seed-1"))
    other = next(name for name in ("ann", "bob", "cy") if name != lead)
    j6_applications_closed(w, "seed-1")  # FIX-B2: J6, 24 h of applications before the award
    m.award(w.award("desk", "seed-1", lead))
    co_delivery = w.delivery(other, "seed-1")  # a drawn supplier's own result (live: seed_codeliver)
    m.deliver(w.delivery(lead, "seed-1"))
    m.verdict("seed-1", 9000, M.METHOD_JUDGES, "ab" * 32)
    m.accept(w.acceptance("requester", "seed-1"))  # FIX-N: DEFS two keys (an owner ruling, J2): the requester's key too
    assert m.settle("seed-1") is not None
    journal = m.journal()
    m2 = _fresh(m, M, tmp_path)
    assert m2.replay_journal(journal) == len(journal) and m2.status("seed-1") == M.STATUS_SETTLED
    assert m2._jobs["seed-1"].draw == m._jobs["seed-1"].draw and len(m2._jobs["seed-1"].draw) == 3  # rebuilt, never []
    at = next(i for i, e in enumerate(journal)
              if S.parse(e).domain == S.DOMAIN_AWARD and S.parse(e).record()["job_id"] == "seed-1")
    wrong = _resign(journal[at], w.desk, supplier=w.addr(other), bid_sha256=m._jobs["seed-1"].bids[w.addr(other)][1])
    _stopped(m, M, tmp_path, journal[:at] + [wrong], "fixed rule names")  # even the Desk cannot award past the draw
    # v15 S1b: a drawn supplier's own result is replayable now, but only with the Desk's receipt as the next record
    _stopped(m, M, tmp_path, journal[:at + 1] + [co_delivery], "ends before the Desk receipt of the last co-delivery")
