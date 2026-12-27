"""R13e rules of the Gamma Clerk (an owner ruling,
an owner ruling).

Every test here must FAIL on the R13d Clerk and pass on the R13e Clerk; each docstring
says why it fails on R13d.  Fake read-only chain, no network, no keys: the decision
verifier is the test-only stand-in in _gamma_decider.py.  Time is in seconds.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _gamma_decider as D  # noqa: E402
import test_gamma_clerk as T  # noqa: E402
from roa.economy import gamma_clerk as GC  # noqa: E402
from roa.economy.gamma_clerk import GAMMA, ClerkError, ClerkIncident, GammaClerk, JobIntent  # noqa: E402

U = GAMMA
raises = T.raises
BIG = 10**18
TEMPO = GC.TEMPO_SECONDS


def hours(n):
    return n * 3600


def recovered_job(written=30, signed=20, accepted=20 * U, co=(), job="j1", ck=None, ch=None):
    """Refusal filed at 0; verdict signed at signed h, written at written h after a restart.
    The refusal-filing + 168 h cutoff is at hours(168)."""
    if ck is None:
        ch, ck = T.funded()
    ck.reserve(JobIntent(job, "p1", 100 * U, 0, 500_000, "v1", tuple(co)), 0)
    ck.open_dispute(job, accepted, now=0)
    ck.record_verdict(job, 50, now=hours(written), supplier_stated=100, median_mark=80,
                      signed_at=hours(signed))
    return ch, ck


def held_job(job="j1", ck=None, ch=None):
    """A recovered verdict held for a person: notices at 40 h and 110 h, hold since 110 h."""
    ch, ck = recovered_job(job=job, ck=ck, ch=ch)
    ck.notify_verdict(job, "payer", hours(40))
    assert ck.notify_verdict(job, "supplier", hours(110))["held_for_person"]
    return ch, ck


# ---------------------------------- (1) an owner ruling signed, verified decision record
def test_r13e_person_decision_must_be_a_signed_verified_record():
    """R13d took free strings (decision, decided_by, record_ref) and had no decision_bytes,
    no verifier and no decider list: the record call and the refusals below fail there."""
    ch, ck = held_job()
    D.arm(ck)
    j = ck.s["jobs"]["j1"]
    hold = dict(j["held_for_person"])
    before = ck.state()
    t = hours(150)
    good = D.record(ck, "j1", t, "rec-A")
    # no verifier configured: refused (the Clerk never trusts an unverified record)
    bare = GammaClerk(ch, [], 0, state=before)
    assert "verifier" in str(raises(ClerkError, bare.record_person_decision, "j1", good, hours(200)))
    bad = [
        dict(good, signature="00" * 32),  # forged
        D.record(ck, "j1", t, "rec-A", signer=D.OUTSIDER),  # not a configured decider
        D.record(ck, "j1", t, "rec-A", sign_as=D.DECIDERS[1]),  # signed by another address
        D.record(ck, "j1", hours(100), "rec-A"),  # signed before the hold started
        D.record(ck, "j1", hours(201), "rec-A"),  # signed after its recording
        dict(good, decision="pay_supplier"),
        dict(good, signed_at=t + 1),  # the bytes signed are not these
        {k: v for k, v in good.items() if k != "signature"},
    ]
    for wrong_job, since in (("j9", hold["since"]), ("j1", hold["since"] - 1)):
        h = dict(hold, since=since)
        p = GC.person_decision_payload(ck.s["genesis"], ck.s["netuid"], wrong_job, "verdict_stands",
                                       h, j["held_c"], 50, "rec-A", D.DECIDERS[0], t)
        bad.append(dict(good, signature=D.fake_sig(D.DECIDERS[0], p)))  # another job / hold
    for rec in bad:
        raises(ClerkError, ck.record_person_decision, "j1", rec, hours(200))
        assert ck.state() == before
    r = ck.record_person_decision("j1", good, hours(200))
    assert r["outcome"] == "verdict" and r["decision_record"] == "rec-A" and not r["replay"]
    stored = ck.s["jobs"]["j1"]["held_for_person"]["decision"]
    assert stored["signature"] == good["signature"] and stored["signer"] == D.DECIDERS[0]
    assert ck.s["person_records"]["rec-A"] == {"job_id": "j1", "hold_since": hours(110)}
    credit = ck.balance("p1")
    # replay: the same record only, verified again
    assert ck.record_person_decision("j1", good, hours(300))["replay"]
    raises(ClerkError, ck.record_person_decision, "j1", dict(good, record_id="rec-B"), hours(300))
    assert ck.balance("p1") == credit
    # a restart with the verifier verifies every stored record again
    D.arm(GammaClerk(ch, [], 0, state=ck.state(), decision_verifier=D.fake_verifier,
                     deciders=D.DECIDERS))
    tampered = ck.state()
    tampered["jobs"]["j1"]["held_for_person"]["decision"]["signed_at"] += 1
    # R13g (an owner ruling): a stored record that fails at startup is structural:
    # the Clerk does not start (the R13e behaviour, restored)
    raises(ClerkIncident, GammaClerk, ch, [], 0, state=tampered,
           decision_verifier=D.fake_verifier, deciders=D.DECIDERS)
    ck.s["jobs"]["j1"]["held_for_person"]["decision"]["signed_at"] += 1
    raises(ClerkIncident, ck.record_person_decision, "j1",
           dict(good, signed_at=good["signed_at"] + 1), hours(300))


def test_r13e_a_record_id_is_used_once_across_jobs():
    """R13d had no record ids: a record of one job could be presented again for another."""
    ch, ck = held_job("j1")
    held_job("j2", ck=ck, ch=ch)
    D.decide(ck, "j1", hours(200), "rec-A")
    before = ck.state()
    rec = D.record(ck, "j2", hours(200), "rec-A")  # validly signed for j2, but the id is used
    assert "used" in str(raises(ClerkError, ck.record_person_decision, "j2", rec, hours(200)))
    assert ck.state() == before and ck.s["jobs"]["j2"]["state"] == GC.HELD_FOR_PERSON
    assert D.decide(ck, "j2", hours(200), "rec-B")["decision_record"] == "rec-B"


# --------------------------------------------- (2) an owner ruling no score entry while held
def test_r13e_enter_score_refused_while_held_then_works_after_the_decision():
    """R13d had no hold check in enter_score: the score and the Treasury share were written
    on a held job."""
    ch, ck = held_job()
    before = ck.state()
    e = raises(ClerkError, ck.enter_score, "j1", "accepted", hours(120), BIG, BIG,
               basis="mark", mark_at=hours(120))
    assert "held" in str(e) and ck.state() == before
    D.decide(ck, "j1", hours(200))
    p = ck.enter_score("j1", "accepted", hours(200), BIG, BIG, basis="mark", mark_at=hours(120))
    assert p["gross_alpha"] > 0 and not p["replay"]


# ------------------------------- (3) payout cap fixed at the hold, pure payout_due
def test_r13e_payout_due_cap_comes_from_the_hold_not_from_queries():
    """R13d capped at the highest count ever asked (tempos_reported) and wrote it on every
    query: with no query before the hold it named 0, and payout_due changed the state."""
    ch, ck = recovered_job(written=10, signed=5)
    ck.enter_score("j1", "accepted", hours(10), BIG, BIG, basis="mark", mark_at=hours(10))
    ck.notify_verdict("j1", "payer", hours(40))
    p = ck.release_payout("j1", "accepted", hours(82))
    per = p["payout_per_tempo"]
    s0 = ck.state()
    assert ck.payout_due("j1", "accepted", 5)["due"] == 5 * per and ck.state() == s0  # a pure query
    ck = GammaClerk(ch, [], 0, state=s0)  # nobody asked payout_due before the hold
    since = hours(96) + 1
    assert ck.notify_verdict("j1", "supplier", since)["held_for_person"]
    n = (since - hours(82)) // TEMPO
    assert n == 11 and ck.s["jobs"]["j1"]["parts"]["accepted"]["tempos_at_hold"] == n
    s1 = ck.state()
    for asked in (0, 3, 11, 12, 99):
        d = ck.payout_due("j1", "accepted", asked)
        assert d["held_for_person"] and d["due"] == min(asked, n) * per
    assert ck.state() == s1


# ------------------------------------- (4) a hold is never re-opened by a notice
def test_r13e_late_notice_after_the_decision_never_reholds_the_job():
    """R13d re-held a decided job when the missing notice came after the decision and
    replaced the decision record with an undecided hold."""
    ch, ck = recovered_job()
    ck.notify_verdict("j1", "payer", hours(40))
    assert ck.hold_if_notice_late("j1", hours(97))["held_for_person"]
    D.decide(ck, "j1", hours(120), "rec-A")
    credit, settled = ck.balance("p1"), ck.state()["jobs"]["j1"]["settlement"]
    for t in (hours(150), hours(400)):
        ck2 = GammaClerk(ch, [], 0, state=ck.state(), decision_verifier=D.fake_verifier,
                         deciders=D.DECIDERS)  # R13f: a decided ledger needs its verifier
        n = ck2.notify_verdict("j1", "supplier", t)
        j = ck2.s["jobs"]["j1"]
        assert not n["held_for_person"] and n["appeal_until"] is None
        assert j["state"] == "SETTLED" and j["settlement"] == settled
        assert j["held_for_person"]["decision"]["record_id"] == "rec-A"
        assert j["verdict"]["appeal_base"] is None and ck2.balance("p1") == credit
        assert not ck2.hold_if_notice_late("j1", t + 1)["held_for_person"]
        assert ck2.close_dispute("j1", t + 1)["replay"]
        assert GammaClerk(ch, [], 0, state=ck2.state(), decision_verifier=D.fake_verifier,
                          deciders=D.DECIDERS).verify_person_records() == []


def test_r13e_notice_while_held_sets_no_appeal_base():
    """R13d computed the appeal base from a notice that arrived while the job was held,
    leaving the verdict and the hold record out of step."""
    ch, ck = recovered_job()
    assert ck.notify_verdict("j1", "payer", hours(110))["held_for_person"]
    n = ck.notify_verdict("j1", "supplier", hours(40))
    j = ck.s["jobs"]["j1"]
    assert n["held_for_person"] and n["appeal_base"] is None and n["appeal_until"] is None
    assert j["verdict"]["appeal_base"] is None and j["held_for_person"]["appeal_base"] is None
    assert j["verdict"]["notice"]["supplier"] == hours(40)  # kept as a record


# -------------------------------------------- (5) trusted time of the hold steps
def test_r13e_write_time_never_goes_back_and_a_clock_wins():
    """R13d took any caller time at or after the notice: a write dated before the job's
    previous write was accepted, and it had no clock to inject."""
    ch, ck = recovered_job()
    ck.notify_verdict("j1", "payer", hours(40), now=hours(90))
    before = ck.state()
    raises(ClerkError, ck.notify_verdict, "j1", "supplier", hours(60), now=hours(60))
    raises(ClerkError, ck.hold_if_notice_late, "j1", hours(89))
    assert ck.state() == before
    # omitted now: never before the job's last write
    assert ck.notify_verdict("j1", "supplier", hours(60))["appeal_base"] == hours(60)
    assert ck.s["jobs"]["j1"]["write_hw"] == hours(90)
    # an injected clock: the step is dated by it, a different caller time is refused
    ch, ck = recovered_job()
    ck = GammaClerk(ch, [], 0, state=ck.state(), clock=lambda: hours(100))
    raises(ClerkError, ck.notify_verdict, "j1", "payer", hours(40), now=hours(41))
    n = ck.notify_verdict("j1", "payer", hours(40))
    assert n["held_for_person"] and ck.s["jobs"]["j1"]["held_for_person"]["since"] == hours(100)


# ------------------------------- (6) the missing-notice hold cannot be outrun
def test_r13e_moving_paths_put_a_late_missing_notice_job_on_hold():
    """R13d only held such a job if hold_if_notice_late was called: close_dispute and
    settle_co_result refused or moved it while it stayed VERDICT; no sweep existed."""
    ch, ck = recovered_job(co=(30 * U, 20 * U))  # no notice at all
    raises(ClerkError, ck.close_dispute, "j1", hours(96))  # 96 h + 72 h = cutoff: still fits
    assert ck.s["jobs"]["j1"]["state"] == "VERDICT"
    e = raises(ClerkError, ck.close_dispute, "j1", hours(96) + 1)
    j = ck.s["jobs"]["j1"]
    assert "now held" in str(e) and j["state"] == GC.HELD_FOR_PERSON
    assert j["held_for_person"]["reason"] == "notice-pair-missing" and j["held_for_person"]["since"] == hours(96) + 1
    # a co-result at its own cutoff cannot move a job that should be held
    ch, ck = recovered_job(co=(30 * U, 20 * U))
    credit = ck.balance("p1")
    raises(ClerkError, ck.settle_co_result, "j1", 1, hours(169))
    assert ck.s["jobs"]["j1"]["state"] == GC.HELD_FOR_PERSON
    assert ck.s["jobs"]["j1"]["co"][1]["state"] == "HELD" and ck.balance("p1") == credit
    # the runner's sweep: strict boundary, once
    ch, ck = recovered_job()
    assert ck.sweep_notice_holds(hours(96)) == []
    assert ck.sweep_notice_holds(hours(96) + 1) == ["j1"]
    assert ck.sweep_notice_holds(hours(200)) == []


# ------------------------------ (7) rebuild reconciles credited backing (no Q_OVER)
def test_r13e_rebuild_with_stale_credited_backing_is_an_incident():
    """R13d committed this rebuild: it reached the head, the checkpoint reconciled and no
    credit fell, while the spend kept 500 alpha of backing that the chain gives as 300."""
    ch, ck = T.setup()
    ch.add(T.mint("p1", 100 * U, 500 * U))  # cheap mint, lost by the live index
    ch.finalize(); ck.sync()
    ck.s["deposits"]["p1"] = {"g": 0, "a": 0}
    ch.add(T.mint("p1", 500 * U, 500 * U))
    ch.add(T.spend("p1", T.PUB, 500 * U))  # inside the live index: no quarantine
    ch.finalize(); ck.sync()
    assert ck.quarantine_journal() == [] and ck.balance("p1") == {"credit": 500 * U, "backing": 500 * U}
    before = ck.state()
    assert "incident" in str(raises(ClerkIncident, ck.rebuild))
    assert ck.state() == before


def test_r13e_rebuild_does_not_overwrite_a_write_made_while_it_ran():
    """R13d committed its copy over a publisher added while the replay ran: the write was lost."""
    ch, ck = T.funded()
    orig, armed = ch.events, {"on": False}

    def events(h):
        if armed["on"]:
            armed["on"] = False
            ck.add_publisher("late_pub")
        return orig(h)

    ch.events = events
    armed["on"] = True
    rb = ck.rebuild()
    assert not rb["committed"] and rb["sync"]["stopped"] == "ledger-written-during-rebuild"
    assert "late_pub" in ck.s["publishers"]
    assert ck.rebuild()["committed"] and "late_pub" in ck.s["publishers"]


# ---------------------------------------------- (8) an owner ruling two own readers
def test_r13e_two_readers_disagreeing_is_an_incident_and_credits_nothing():
    """R13d had no second reader (no peer_reader argument): one reader's word was enough."""
    a, b = T.FakeChain(), T.FakeChain()
    for ch in (a, b):
        ch.add(T.mint("p1", 1000 * U, 2000 * U))
        ch.add(T.spend("p1", T.PUB, 2000 * U))
        ch.finalize()
    ck = GammaClerk(a, [T.PUB], a.enable, peer_reader=b)
    ck.sync()
    assert ck.checkpoint()["ok"] and ck.balance("p1")["credit"] == 2000 * U
    a.add(T.mint("p2", 50 * U, 100 * U)); a.finalize()  # the peer is behind: a gap, no incident
    assert ck.sync()["blocks"] == 0
    b.add(T.mint("p2", 50 * U, 900 * U)); b.finalize()  # the two disagree on the block
    a.add(T.spend("p2", T.PUB, 100 * U)); b.add(T.spend("p2", T.PUB, 100 * U))
    a.finalize(); b.finalize()
    before = ck.state()
    raises(ClerkIncident, ck.sync)
    assert ck.state() == before and ck.balance("p2")["credit"] == 0
    b.genesis_hash = lambda: "other"
    raises(ClerkIncident, ck.sync)


# --------------------------------- (9) an owner ruling one held job, only that job
def test_r13e_held_job_freezes_only_that_job():
    """R13d let enter_score run on the held job; the other job of the same payer must run
    normally (credit, score, payout) while the first is held."""
    ch, ck = held_job("j1")
    ck.reserve(JobIntent("j2", "p1", 100 * U, 0, 500_000, "v1"), 0)
    s = ck.settle("j2", 100 * U, 1_000_000_007, now=hours(111))
    assert s["supplier_alpha"] > 0
    assert ck.release_payout("j2", "accepted", hours(111) + GC.HOLD)["payout_released"]
    assert ck.payout_due("j2", "accepted", 20)["due"] > 0
    raises(ClerkError, ck.enter_score, "j1", "accepted", hours(120), BIG, BIG,
           basis="mark", mark_at=hours(120))
    assert ck.s["jobs"]["j1"]["state"] == GC.HELD_FOR_PERSON and "p1" not in ck.s["frozen_hotkeys"]


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_r13e_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
