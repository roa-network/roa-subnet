"""R13f rules of the Gamma Clerk (an owner ruling,
an owner ruling).

Every test here must FAIL on the R13e Clerk and pass on the R13f Clerk; each docstring
says why it fails on R13e.  Names that are new in R13f (_write_lock, the payout_due time,
former_deciders, strict) are reached inside the test bodies, never at import, so a run
on the R13e Clerk fails test by test.  Fake read-only chain, no network, no keys: the
decision verifier is the test-only stand-in in _gamma_decider.py.  Time is in seconds.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _gamma_decider as D  # noqa: E402
import test_gamma_clerk as T  # noqa: E402
import test_gamma_clerk_r13e as E  # noqa: E402
from roa.economy import gamma_clerk as GC  # noqa: E402
from roa.economy.gamma_clerk import GAMMA, ClerkError, ClerkIncident, GammaClerk, JobIntent  # noqa: E402

U = GAMMA
raises = T.raises
BIG = 10**18
hours = E.hours
ARMED = {"decision_verifier": D.fake_verifier, "deciders": D.DECIDERS}


def decided():
    """A held job (hold since 110 h) decided by a signed record at 200 h."""
    ch, ck = E.held_job()
    D.decide(ck, "j1", hours(200), "rec-A")
    return ch, ck


# ------------------------------------ (1) audit M1: the moving paths take the clock
def test_r13f_moving_paths_take_the_clock_not_a_backdated_caller_time():
    """R13e passed the caller's now straight to the missing-notice check on the five moving
    paths: with the clock past the point where the job must be held, a score entry dated
    30 h was written on a job that should have been HELD."""
    ch, ck = E.recovered_job(co=(30 * U, 20 * U))  # verdict written at 30 h, no notice
    st = ck.state()
    c = GammaClerk(ch, [], 0, state=st, clock=lambda: hours(200))
    before = c.state()
    raises(ClerkError, c.enter_score, "j1", "accepted", hours(30), BIG, BIG,
           basis="mark", mark_at=hours(30))
    assert c.state() == before
    e = raises(ClerkError, c.enter_score, "j1", "accepted", hours(200), BIG, BIG,
               basis="mark", mark_at=hours(30))
    j = c.s["jobs"]["j1"]
    assert "now held" in str(e) and j["state"] == GC.HELD_FOR_PERSON
    assert j["held_for_person"]["since"] == hours(200) and j["parts"]["accepted"]["entered_at"] is None
    # a co-result with a mark: the backdated time is refused, the clock's time holds the job
    c = GammaClerk(ch, [], 0, state=st, clock=lambda: hours(200))
    raises(ClerkError, c.settle_co_result, "j1", 0, hours(35), 80, hours(35), BIG)
    assert c.state() == before
    raises(ClerkError, c.settle_co_result, "j1", 0, None, 80, hours(35), BIG)
    assert c.s["jobs"]["j1"]["state"] == GC.HELD_FOR_PERSON
    assert c.s["jobs"]["j1"]["co"][0]["state"] == "HELD"
    for call in (lambda k, t: k.close_dispute("j1", t),
                 lambda k, t: k.file_appeal("j1", "supplier", 100, t, t + hours(8)),
                 lambda k, t: k.release_payout("j1", "accepted", t)):
        c = GammaClerk(ch, [], 0, state=st, clock=lambda: hours(200))
        e = raises(ClerkError, call, c, hours(50))
        assert "clock" in str(e) and c.state() == before
        e = raises(ClerkError, call, c, hours(200))
        assert "now held" in str(e) and c.s["jobs"]["j1"]["state"] == GC.HELD_FOR_PERSON
    # an ordinary job runs when the caller's time is the clock's
    ch2, ck2 = T.funded()
    ck2.reserve(JobIntent("j2", "p1", 100 * U, 0, 500_000, "v1"), 0)
    ck2.settle("j2", 100 * U, now=hours(1))
    c = GammaClerk(ch2, [], 0, state=ck2.state(), clock=lambda: hours(2))
    assert not c.enter_score("j2", "accepted", hours(2), 1_000_000_007)["replay"]


def test_r13f_moving_path_time_before_the_jobs_last_write_is_refused():
    """R13e checked the job's last write time only on the notice, hold and decision steps:
    a score entry dated before the notice's writing was accepted."""
    ch, ck = E.recovered_job(written=10, signed=5)
    ck.notify_verdict("j1", "payer", hours(40), now=hours(60))  # last write at 60 h
    before = ck.state()
    e = raises(ClerkError, ck.enter_score, "j1", "accepted", hours(50), BIG, BIG,
               basis="mark", mark_at=hours(10))
    assert "last write" in str(e) and ck.state() == before
    assert not ck.enter_score("j1", "accepted", hours(60), BIG, BIG, basis="mark",
                              mark_at=hours(10))["replay"]


# --------------------------------- (2) audit M2: stored decisions at startup
def test_r13f_decided_ledger_needs_a_verifier_and_former_deciders_still_verify():
    """R13e skipped the startup check when no verifier was set (a decided ledger started
    bare) and checked stored records only against the current deciders, so rotating the
    signer out stopped the whole Clerk; it had no former_deciders argument."""
    ch, ck = decided()  # signed by the first decider
    st = ck.state()
    assert "verifier" in str(raises(ClerkError, GammaClerk, ch, [], 0, state=st))
    rotated = GammaClerk(ch, [], 0, state=st, decision_verifier=D.fake_verifier,
                         deciders=(D.DECIDERS[1],), former_deciders=(D.DECIDERS[0],))
    assert rotated.verify_person_records() == []
    # without the former list the record fails: structural, the Clerk does not start
    # (R13g, an owner ruling)
    raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, decision_verifier=D.fake_verifier,
           deciders=(D.DECIDERS[1],))
    # a former decider never signs a NEW record
    E.held_job("j2", ck=rotated, ch=ch)
    rec = D.record(rotated, "j2", hours(200), "rec-B", signer=D.DECIDERS[0])
    e = raises(ClerkError, rotated.record_person_decision, "j2", rec, hours(200))
    assert "not a configured decider" in str(e)
    assert rotated.s["jobs"]["j2"]["state"] == GC.HELD_FOR_PERSON


def test_r13f_record_index_and_holds_must_match_the_stored_decisions():
    """R13e verified signatures only: a state edit that dropped or added a record-id
    entry, or a hold that ended with no decision, started normally."""
    ch, ck = decided()
    st = ck.state(); st["person_records"] = {}
    raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, **ARMED)
    st = ck.state(); st["person_records"]["rec-Z"] = {"job_id": "j1", "hold_since": 0}
    raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, **ARMED)
    ch, ck = E.held_job()
    st = ck.state()
    st["jobs"]["j1"]["state"] = "SETTLED"; st["jobs"]["j1"]["settled"] = True
    raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, **ARMED)
    assert GammaClerk(ch, [], 0, state=ck.state()).s["jobs"]["j1"]["state"] == GC.HELD_FOR_PERSON


# --------------------------------------------- (3) signature and config checks
def test_r13f_signature_is_lower_case_hex_of_64_bytes():
    """R13e decoded the signature with bytes.fromhex, which takes upper case and spaces:
    the same signature spelt another way was accepted and stored."""
    ch, ck = E.held_job()
    D.arm(ck)
    good = D.record(ck, "j1", hours(150), "rec-A")
    sig = good["signature"]
    before = ck.state()
    for other in (sig.upper(), " ".join(sig[i:i + 2] for i in range(0, len(sig), 2))):
        raises(ClerkError, ck.record_person_decision, "j1", dict(good, signature=other), hours(200))
        assert ck.state() == before
    assert not ck.record_person_decision("j1", good, hours(200))["replay"]


def test_r13f_bad_decider_config_and_bad_tempo_in_state_are_refused():
    """R13e split a decider string into characters, took a verifier with no decider list
    and loaded a tempo length of 0 from a persisted state."""
    ch, ck = T.funded()
    st = ck.state()
    raises(ClerkError, GammaClerk, ch, [], 0, state=st, decision_verifier=D.fake_verifier,
           deciders=D.DECIDERS[0])
    raises(ClerkError, GammaClerk, ch, [], 0, state=st, decision_verifier=D.fake_verifier)
    raises(ClerkError, GammaClerk, ch, [], 0, state=st, decision_verifier=D.fake_verifier,
           deciders=(D.DECIDERS[0], ""))
    bad = ck.state(); bad["tempo_seconds"] = 0
    raises(ClerkError, GammaClerk, ch, [], 0, state=bad)


def test_r13f_signed_bytes_bind_the_verdict_and_job_inputs():
    """R13e's signed bytes left out the verdict record and the job's backing: a stored
    decision still verified after the verdict's median mark or the backing was edited
    (R13g, an owner ruling: a failing stored record stops the Clerk at startup)."""
    ch, ck = decided()
    for path, val in ((("verdict", "median_mark"), 10), (("lead_backing",), 1),
                      (("accepted",), 0), (("held_for_person", "held_backing"), 1)):
        st = ck.state()
        obj = st["jobs"]["j1"]
        for k in path[:-1]:
            obj = obj[k]
        obj[path[-1]] = val
        raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, **ARMED)
    assert GammaClerk(ch, [], 0, state=ck.state(), **ARMED).verify_person_records() == []


# ----------------------------- (4) review H2: payout_due with a time is held-aware
def test_r13f_payout_due_with_a_time_reports_a_job_that_must_be_held():
    """R13e's payout_due took no time: a job whose missing notice could no longer fit kept
    naming new instalments until a moving path or the sweep held it."""
    ch, ck = E.recovered_job(written=10, signed=5)
    ck.enter_score("j1", "accepted", hours(10), BIG, BIG, basis="mark", mark_at=hours(10))
    ck.notify_verdict("j1", "payer", hours(40))
    per = ck.release_payout("j1", "accepted", hours(82))["payout_per_tempo"]
    s0 = ck.state()
    d = ck.payout_due("j1", "accepted", 20, now=hours(96))  # still fits exactly
    # R13g (review H2): no more tempos than have elapsed since the release (14 h = 11 tempos)
    assert not d["held_for_person"] and d["due"] == 11 * per
    d = ck.payout_due("j1", "accepted", 20, now=hours(96) + 1)
    n = (hours(96) + 1 - hours(82)) // GC.TEMPO_SECONDS
    assert n == 11 and d["held_for_person"] and d["due"] == n * per
    assert ck.state() == s0  # a query: nothing written
    c = GammaClerk(ch, [], 0, state=s0, clock=lambda: hours(90))
    assert not c.payout_due("j1", "accepted", 20)["held_for_person"]
    c = GammaClerk(ch, [], 0, state=s0, clock=lambda: hours(97))
    d = c.payout_due("j1", "accepted", 20)
    # R13g (review H2): capped at the first instant the notice could not fit (96 h + 1 s)
    assert d["held_for_person"] and d["due"] == n * per


# ------------------------------------ (5) review M2: strict production construction
def test_r13f_strict_construction_needs_two_readers_a_clock_and_a_verifier():
    """R13e had no strict mode: a production Clerk could start on one reader, with no
    clock and no decision verifier."""
    a, b = T.FakeChain(), T.FakeChain()
    for ch in (a, b):
        ch.add(T.mint("p1", 10 * U, 20 * U))
        ch.finalize()
    # R13h vector change: strict now runs a start-up self-test (review M1 of R13g), so the
    # positive case names two endpoints, a plausible UTC clock and a verifier test vector
    a.endpoint, b.endpoint = "own-node-1", "own-node-2"
    vec = (D.DECIDERS[0], D.DECIDERS[1], b"strict-self-test",  # FIX-N: R13i form (a second, different address)
           bytes.fromhex(D.fake_sig(D.DECIDERS[0], b"strict-self-test")))
    full = {"peer_reader": b, "clock": lambda: 1_800_000_000, "decision_verifier": D.fake_verifier,
            "deciders": D.DECIDERS, "verifier_vector": vec}
    for drop in ("peer_reader", "clock", "decision_verifier"):
        kw = {k: v for k, v in full.items() if k != drop}
        raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, strict=True, **kw)
    ck = GammaClerk(a, [T.PUB], a.enable, strict=True, **full)
    assert isinstance(ck.reader, GC.TwoReaders)


# ------------------------------- (6) review H3: no in-place writes, one write lock
def test_r13f_run_queue_never_writes_into_the_published_state():
    """R13e's run_queue booked and posted queued jobs inside the published state before it
    swapped the object, so the state a rebuild started from was changed under it."""
    ch, ck = T.funded()
    for i in range(3):  # 2 x 1.0 micro-USD fill the payer's day cap: the third queues
        ck.reserve(JobIntent(f"q{i}", "p1", 10 * U, 0, 1_000_000, "v1"), 0)
    assert ck.s["jobs"]["q2"]["state"] == "QUEUED"
    old = ck.s
    assert ck.run_queue(1) == ["q2"]
    assert old["jobs"]["q2"]["state"] == "QUEUED" and old["queue"] == ["q2"]
    assert ck.s is not old and ck.s["jobs"]["q2"]["state"] == "POSTED" and ck.s["queue"] == []


def test_r13f_writers_wait_for_the_write_lock():
    """R13e had no write lock (no _write_lock): a write from another thread could land
    between rebuild's generation check and its commit."""
    lock_of = getattr(GC, "_write_lock", None)
    assert lock_of is not None
    ch, ck = T.funded()
    done = threading.Event()

    def write():
        ck.add_publisher("late_pub")
        done.set()

    with lock_of(ck):
        t = threading.Thread(target=write)
        t.start()
        assert not done.wait(0.2) and "late_pub" not in ck.s["publishers"]
    t.join(5)
    assert done.is_set() and "late_pub" in ck.s["publishers"]


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_r13f_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
