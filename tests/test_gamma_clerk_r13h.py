"""R13h rules of the Gamma Clerk (an owner ruling).

Every test here must FAIL on the R13g Clerk and pass on the R13h Clerk, except the two
marked COVERAGE; each docstring says why.  Only names that exist in R13g are imported;
R13h behaviour is reached inside the test bodies, so the file loads on R13g and fails
test by test.  Fake read-only chain, no network, no keys: the decision verifier is the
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
UTC_NOW = 1_800_000_000  # a plausible UTC epoch second for the strict self-test
VEC_BYTES = b"strict-self-test"
# FIX-N (gamma R13i, stricter): the vector also names a SECOND, different address (the verifier must refuse it)
VEC = (D.DECIDERS[0], D.DECIDERS[1], VEC_BYTES, bytes.fromhex(D.fake_sig(D.DECIDERS[0], VEC_BYTES)))


def decided():
    """A held job (hold since 110 h) decided by a signed record at 200 h."""
    ch, ck = E.held_job()
    D.decide(ck, "j1", hours(200), "rec-A")
    return ch, ck


def released_recovered_job():
    """Recovered verdict (filed at 0, cutoff 168 h), no notice yet, accepted part
    scored at 10 h and released for payout at 82 h.  First impossible instant for a
    missing notice: 96 h + 1 s, so 11 tempos had come due by then."""
    ch, ck = E.recovered_job(written=10, signed=5)
    ck.enter_score("j1", "accepted", hours(10), BIG, BIG, basis="mark", mark_at=hours(10))
    per = ck.release_payout("j1", "accepted", hours(82))["payout_per_tempo"]
    n = (hours(96) + 1 - hours(82)) // GC.TEMPO_SECONDS
    assert n == 11
    return ch, ck, per, n


def two_readers():
    a, b = T.FakeChain(), T.FakeChain()
    for ch in (a, b):
        ch.add(T.mint("p1", 10 * U, 20 * U))
        ch.finalize()
    a.endpoint, b.endpoint = "own-node-1", "own-node-2"
    return a, b


# ---------------------- (1) review M1: the one-notice hold uses the fixed cap instant
def test_r13h_one_notice_hold_caps_at_the_first_impossible_instant():
    """R13g wrote the notify_verdict 'notice-pair-missing' hold with no cap_at, so a first
    notice recorded at 200 h fixed the cap at 200 h: 20 tempos instead of 11."""
    ch, ck, per, n = released_recovered_job()
    r = ck.notify_verdict("j1", "payer", hours(200))
    assert r["held_for_person"]
    j = ck.s["jobs"]["j1"]
    assert j["held_for_person"]["since"] == hours(200)  # still dated at the transition
    assert j["held_for_person"]["reason"] == "notice-pair-missing"
    assert j["parts"]["accepted"]["tempos_at_hold"] == n
    assert ck.payout_due("j1", "accepted", 20, now=hours(300))["due"] == n * per


# --------------------- (2) review H1: an older snapshot with a written hold is refused
def test_r13h_older_snapshot_is_refused_at_startup():
    """R13g kept STATE_VERSION 'gamma-clerk-r13f': an R13f snapshot whose missing-notice
    hold carried the cap of its hold time (here 20 tempos) loaded and kept naming them.
    R13h bumps the version and refuses older snapshots (a person reconciles)."""
    ch, ck, per, n = released_recovered_job()
    c = GammaClerk(ch, [], 0, state=ck.state(), clock=lambda: hours(150))
    assert c.sweep_notice_holds() == ["j1"]
    st = c.state()
    st["jobs"]["j1"]["parts"]["accepted"]["tempos_at_hold"] = 20  # as an R13f sweep wrote it
    for old in ("gamma-clerk-r13f", "gamma-clerk-r13g"):
        e = raises(ClerkError, GammaClerk, ch, [], 0, state=dict(st, state_version=old))
        assert "version" in str(e), old
    # the current format still loads
    assert GammaClerk(ch, [], 0, state=c.state()).payout_due("j1", "accepted", 20)["due"] == n * per


# --------------------- (3) review M1: strict start-up self-test, not identity only
def test_r13h_strict_self_test_checks_that_the_parts_work():
    """R13g strict accepted a clock returning 0, a verifier that says yes to everything
    and two reader objects for one endpoint; it also had no verifier_vector argument."""
    a, b = two_readers()
    full = {"peer_reader": b, "clock": lambda: UTC_NOW, "decision_verifier": D.fake_verifier,
            "deciders": D.DECIDERS, "verifier_vector": VEC}

    def boom(*_a):
        raise RuntimeError("down")
    back = iter((UTC_NOW, UTC_NOW - 1))
    bad = (("clock", lambda: 0), ("clock", lambda: 5_000_000_000), ("clock", boom),
           ("clock", lambda: next(back)), ("clock", lambda: float(UTC_NOW)),
           ("decision_verifier", lambda *_a: True), ("decision_verifier", lambda *_a: False),
           ("decision_verifier", boom), ("verifier_vector", None),
           ("verifier_vector", (VEC[0], VEC[1], VEC[2], VEC[3][:32])))  # FIX-N: R13i form, signature cut
    for k, v in bad:
        raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, strict=True, **dict(full, **{k: v}))
    for ea, eb in (("own-node-1", "own-node-1"), ("", "own-node-2"), (None, "own-node-2")):
        a.endpoint, b.endpoint = ea, eb
        raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, strict=True, **full)
    a.endpoint, b.endpoint = "own-node-1", "own-node-2"
    assert isinstance(GammaClerk(a, [T.PUB], a.enable, strict=True, **full).reader, GC.TwoReaders)


def test_r13h_stored_decision_without_a_verifier_is_an_incident():
    """R13g raised a plain ClerkError for a ledger holding a decision but started with no
    verifier; under an owner ruling a stored decision that cannot be checked is structural."""
    ch, ck = decided()
    raises(ClerkIncident, GammaClerk, ch, [], 0, state=ck.state())


def test_r13h_same_reader_twice_is_refused_in_every_mode():
    """R13g refused peer_reader is reader only under strict (review L1)."""
    a, _ = two_readers()
    raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, peer_reader=a)


# ------------------------------------------------ (4) review L3: a settlement record
def test_r13h_non_dict_settlement_is_an_incident():
    """R13g skipped a settlement that is not a dict on a job with no hold."""
    ch, ck = T.funded()
    ck.reserve(JobIntent("j1", "p1", 100 * U, 0, 500_000, "v1"), 0)
    ck.settle("j1", 50 * U, BIG, now=1000)
    st = ck.state()
    st["jobs"]["j1"]["settlement"] = "junk"
    e = raises(ClerkIncident, GammaClerk, ch, [], 0, state=st)
    assert "bad-settlement" in str(e)


# --------------------------- (5) review L1: a notice before the last moving write
def test_r13h_notice_before_the_last_moving_write_is_refused():
    """R13g notify_verdict checked write_hw only: after a score entry at clock 50 h, a
    notice written at clock 45 h was accepted."""
    ch, ck = E.recovered_job(written=10, signed=5)
    tick = [hours(50)]
    c = GammaClerk(ch, [], 0, state=ck.state(), clock=lambda: tick[0])
    c.enter_score("j1", "accepted", hours(50), BIG, BIG, basis="mark", mark_at=hours(10))
    assert c.s["jobs"]["j1"].get("commit_hw") == hours(50)
    tick[0] = hours(45)
    before = c.state()
    e = raises(ClerkError, c.notify_verdict, "j1", "payer", hours(40))
    assert "last write" in str(e) and c.state() == before
    tick[0] = hours(55)
    assert c.notify_verdict("j1", "payer", hours(40))["at"] == hours(40)


# ------------------------------------------------------------------- COVERAGE
def test_r13h_coverage_moving_path_takes_job_id_by_keyword():
    """COVERAGE (review L4), expected to pass on R13g too: def run(self, job_id, *a, **k)
    already binds job_id given by keyword, so the TypeError in the finding does not
    occur; R13h reads it explicitly (a[0] or k['job_id']) and this pins that commit_hw
    still advances for a keyword call."""
    ch, ck = T.funded()
    ck.reserve(JobIntent("j1", "p1", 100 * U, 0, 500_000, "v1", (30 * U, 20 * U)), 0)
    ck.settle("j1", 50 * U, BIG, now=1000)
    c = GammaClerk(ch, [], 0, state=ck.state(), clock=lambda: 1000 + hours(200))
    assert c.settle_co_result(job_id="j1", index=0, now=None)["state"] == "RETURNED"
    assert c.s["jobs"]["j1"].get("commit_hw") == 1000 + hours(200)


def test_r13h_coverage_clocked_commit_after_a_decision_keeps_the_record_valid():
    """COVERAGE (review L1), expected to pass on R13g too: commit_hw is not in the job
    digest, so a clocked moving write after a decision leaves the stored record valid at
    a restart, and the restarted Clerk still refuses an earlier clock time."""
    ch, ck = decided()
    c = GammaClerk(ch, [], 0, state=ck.state(), clock=lambda: hours(200), **ARMED)
    c.enter_score("j1", "accepted", hours(200), BIG, BIG, basis="mark", mark_at=hours(120))
    assert c.s["jobs"]["j1"].get("commit_hw") == hours(200)
    r = GammaClerk(ch, [], 0, state=c.state(), **ARMED)
    assert r.verify_person_records() == []
    late = GammaClerk(ch, [], 0, state=c.state(), clock=lambda: hours(190), **ARMED)
    before = late.state()
    e = raises(ClerkError, late.release_payout, "j1", "accepted", hours(190))
    assert "last write" in str(e) and late.state() == before


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_r13h_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
