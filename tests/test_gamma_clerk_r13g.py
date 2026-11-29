"""R13g rules of the Gamma Clerk (an owner ruling,
an owner ruling).

Every test here must FAIL on the R13f Clerk and pass on the R13g Clerk, except the one
marked COVERAGE; each docstring says why.  Only names that exist in R13f are imported;
R13g behaviour is reached inside the test bodies, so a run on the R13f Clerk fails test
by test.  Fake read-only chain, no network, no keys: the decision verifier is the
test-only stand-in in _gamma_decider.py.  Time is in seconds.
"""

from __future__ import annotations

import sys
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


def tampered(ck, path, val):
    st = ck.state()
    obj = st["jobs"]["j1"]
    for k in path[:-1]:
        obj = obj[k]
    obj[path[-1]] = val
    return st


# ------------------------------- (1) an owner ruling: a failing record is structural
def test_r13g_failing_stored_decision_stops_the_clerk_at_startup():
    """R13f started the Clerk and froze only the job (bad_records) when a stored decision
    failed its check.  Owner ruling: it is STRUCTURAL, the Clerk stops with an
    incident until a person repairs it.  Also covers more digest inputs (review L2)."""
    ch, ck = decided()
    for path, val in ((("held_for_person", "decision", "signed_at"), hours(150)),
                      (("held_for_person", "decision", "signature"), "00" * 64),
                      (("verdict", "share"), 75), (("verdict", "recorded_at"), hours(31)),
                      (("intent_hash",), "0" * 64), (("filed_at",), 1),
                      (("held_for_person", "held_credit"), 1)):
        e = raises(ClerkIncident, GammaClerk, ch, [], 0, state=tampered(ck, path, val), **ARMED)
        assert "person" in str(e), path
    # a rotation without the former list is the same failure: the Clerk does not start
    raises(ClerkIncident, GammaClerk, ch, [], 0, state=ck.state(),
           decision_verifier=D.fake_verifier, deciders=(D.DECIDERS[1],))
    ok = GammaClerk(ch, [], 0, state=ck.state(), decision_verifier=D.fake_verifier,
                    deciders=(D.DECIDERS[1],), former_deciders=(D.DECIDERS[0],))
    assert ok.verify_person_records() == []


# --------------------------- (2) review H1: a settlement names the decision that made it
def test_r13g_settlement_by_a_decision_needs_that_stored_decision():
    """R13f skipped a job with no hold: a state edit that removed the hold AND its index
    entry started cleanly with no decision left to verify, and a settlement naming
    another record id was not checked."""
    ch, ck = decided()
    st = ck.state()
    del st["jobs"]["j1"]["held_for_person"]
    st["person_records"] = {}
    e = raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, **ARMED)
    assert "settled-by-a-missing-decision" in str(e)
    st = tampered(ck, ("settlement", "decision_record"), "rec-Z")
    e = raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, **ARMED)
    assert "settlement-names-another-record" in str(e)


def test_r13g_malformed_hold_or_record_is_an_incident_not_a_crash():
    """R13f compared and hashed stored fields without type checks: a hold that is not a
    dict, a non-integer hold time or a list as record id raised AttributeError/TypeError
    instead of ClerkIncident (review L1)."""
    ch, ck = decided()
    for path, val in ((("held_for_person",), "junk"), (("held_for_person", "since"), "x"),
                      (("held_for_person", "decision", "record_id"), ["rec-A"])):
        raises(ClerkIncident, GammaClerk, ch, [], 0, state=tampered(ck, path, val), **ARMED)


# ------------------------------------------- (3) configuration (review L1, review M3)
def test_r13g_decider_list_is_read_once_and_must_be_iterable():
    """R13f iterated the decider list twice: a generator came out empty (refused as 'no
    decider list') and an int raised TypeError instead of ClerkError."""
    ch, ck = T.funded()
    st = ck.state()
    e = raises(ClerkError, GammaClerk, ch, [], 0, state=st, decision_verifier=D.fake_verifier,
               deciders=5)
    assert "decider list" in str(e)
    c = GammaClerk(ch, [], 0, state=st, decision_verifier=D.fake_verifier,
                   deciders=(d for d in D.DECIDERS))
    assert c.deciders == D.DECIDERS


def test_r13g_strict_refuses_one_reader_twice_and_uncallable_parts():
    """R13f strict checked presence only: the same reader object in both slots, or a clock
    or verifier that cannot be called, was accepted."""
    a, b = T.FakeChain(), T.FakeChain()
    for ch in (a, b):
        ch.add(T.mint("p1", 10 * U, 20 * U))
        ch.finalize()
    # R13h vector change: the positive case passes the strict start-up self-test (endpoints,
    # a plausible UTC clock, a verifier test vector)
    a.endpoint, b.endpoint = "own-node-1", "own-node-2"
    vec = (D.DECIDERS[0], D.DECIDERS[1], b"strict-self-test",  # FIX-N: R13i form (a second, different address)
           bytes.fromhex(D.fake_sig(D.DECIDERS[0], b"strict-self-test")))
    full = {"peer_reader": b, "clock": lambda: 1_800_000_000, "decision_verifier": D.fake_verifier,
            "deciders": D.DECIDERS, "verifier_vector": vec}
    for k, v in (("peer_reader", a), ("clock", 5), ("decision_verifier", "verifier")):
        raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, strict=True, **dict(full, **{k: v}))
    assert isinstance(GammaClerk(a, [T.PUB], a.enable, strict=True, **full).reader, GC.TwoReaders)


# ------------------------------------- (4) review H2: one fixed cap, bounded by time
def test_r13g_payout_cap_is_fixed_at_the_first_impossible_instant_and_bounded_by_time():
    """R13f capped a job that must be held at the time of each query (the cap grew from
    97 h to 150 h with no sweep in between), wrote the sweep's cap at the sweep time, and
    named 20 tempos at 96 h when only 11 had elapsed since the 82 h release."""
    ch, ck = E.recovered_job(written=10, signed=5)
    ck.enter_score("j1", "accepted", hours(10), BIG, BIG, basis="mark", mark_at=hours(10))
    ck.notify_verdict("j1", "payer", hours(40))
    per = ck.release_payout("j1", "accepted", hours(82))["payout_per_tempo"]
    s0 = ck.state()
    n = (hours(96) + 1 - hours(82)) // GC.TEMPO_SECONDS
    assert n == 11
    d = ck.payout_due("j1", "accepted", 20, now=hours(96))  # fits exactly: not held
    assert not d["held_for_person"] and d["due"] == 11 * per
    for t in (hours(97), hours(150)):
        c = GammaClerk(ch, [], 0, state=s0, clock=lambda t=t: t)
        d = c.payout_due("j1", "accepted", 20)
        assert d["held_for_person"] and d["due"] == n * per, t
    c = GammaClerk(ch, [], 0, state=s0, clock=lambda: hours(150))
    assert c.sweep_notice_holds() == ["j1"]
    assert c.s["jobs"]["j1"]["held_for_person"]["since"] == hours(150)  # dated at the sweep
    assert c.s["jobs"]["j1"]["parts"]["accepted"]["tempos_at_hold"] == n
    assert c.payout_due("j1", "accepted", 99)["due"] == n * per


# ----------------------------- (5) review M1: clock regression after a moving write
def test_r13g_moving_write_at_an_earlier_clock_time_is_refused():
    """R13f checked moving paths only against the notice/hold/decision write time: after a
    co-result settled at clock 200 h, a second co-result at clock 190 h was written.
    Older evidence (a mark received at 100 h) is still taken at a later commit time."""
    ch, ck = T.funded()
    t0 = 1000
    ck.reserve(JobIntent("j1", "p1", 100 * U, 0, 500_000, "v1", (30 * U, 20 * U)), 0)
    ck.settle("j1", 50 * U, BIG, now=t0)
    tick = [t0 + hours(200)]
    c = GammaClerk(ch, [], 0, state=ck.state(), clock=lambda: tick[0])
    assert c.settle_co_result("j1", 0, None)["state"] == "RETURNED"
    assert c.s["jobs"]["j1"].get("commit_hw") == t0 + hours(200)
    tick[0] = t0 + hours(190)
    before = c.state()
    e = raises(ClerkError, c.settle_co_result, "j1", 1, None)
    assert "last write" in str(e) and c.state() == before
    tick[0] = t0 + hours(210)
    r = c.settle_co_result("j1", 1, None, 80, t0 + hours(100), BIG)
    assert r["state"] == "USED" and r["decided_at"] == t0 + hours(210)


# ---------------------------------------------------------- (6) citation (an owner ruling)
def test_r13g_signed_decision_cites_11136_11204():
    """R13f cited an owner ruling alone, and its notes moved the source to an owner ruling.  Owner ruling
    an owner ruling: "cite 'an owner ruling' in code + papers"."""
    for doc in (GC.person_decision_payload.__doc__, GammaClerk.record_person_decision.__doc__,
                GC.__doc__):
        assert "#11136/#11204" in (doc or "")
    assert "#10795" not in (GC.__doc__ or "")


# --------------------------------------------- (7) COVERAGE: digest after later writes
def test_r13g_coverage_stored_decision_still_verifies_after_later_writes():
    """COVERAGE (review L4), expected to pass on R13f too: the job digest reads fields that no
    later writer changes, so score entries and a payout release after the decision leave
    the stored record valid at a restart.  Under an owner ruling a writer that changed one of them
    would turn every restart into a structural stop; this guards against that."""
    ch, ck = decided()
    ck.enter_score("j1", "accepted", hours(200), BIG, BIG, basis="mark", mark_at=hours(120))
    if "disputed" in ck.s["jobs"]["j1"]["parts"]:
        ck.enter_score("j1", "disputed", hours(200), BIG, BIG, basis="mark", mark_at=hours(120))
    assert ck.release_payout("j1", "accepted", hours(300))["payout_released"]
    c = GammaClerk(ch, [], 0, state=ck.state(), **ARMED)
    assert c.verify_person_records() == []


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_r13g_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
