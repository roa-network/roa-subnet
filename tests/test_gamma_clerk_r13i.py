"""R13i rules of the Gamma Clerk (an owner ruling).

Every test here must FAIL on the R13h Clerk and pass on the R13i Clerk, except the one
marked COVERAGE; each docstring says why.  Only names that exist in R13h are imported;
R13i behaviour is reached inside the test bodies, so the file loads on R13h and fails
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
from roa.economy.gamma_clerk import GAMMA, ClerkError, ClerkIncident, GammaClerk  # noqa: E402

U = GAMMA
raises = T.raises
BIG = 10**18
hours = E.hours
UTC_NOW = 1_800_000_000  # a plausible UTC epoch second for the strict self-test
VEC_BYTES = b"strict-self-test"
SIG = bytes.fromhex(D.fake_sig(D.DECIDERS[0], VEC_BYTES))
VEC = (D.DECIDERS[0], D.DECIDERS[1], VEC_BYTES, SIG)  # address, second address, bytes, sig


def two_readers():
    a, b = T.FakeChain(), T.FakeChain()
    for ch in (a, b):
        ch.add(T.mint("p1", 10 * U, 20 * U))
        ch.finalize()
    a.endpoint, b.endpoint = "own-node-1", "own-node-2"
    return a, b


def strict_kw(b, **over):
    kw = {"peer_reader": b, "clock": lambda: UTC_NOW, "decision_verifier": D.fake_verifier,
          "deciders": D.DECIDERS, "verifier_vector": VEC, "strict": True}
    kw.update(over)
    return kw


def boom(*_a):
    raise RuntimeError("down")


# ------------------- (1) review M1: the verifier must bind the signature to the address
def test_r13i_self_test_refuses_a_verifier_that_ignores_the_address():
    """R13h checked a flipped signature byte and an added payload byte only: a verifier
    that checks every signature against one fixed address passed.  On R13h the 4-part
    vector is also refused as a bad shape, so the message check and the positive
    construction fail there."""
    a, b = two_readers()
    fixed = lambda _addr, m, s: D.fake_verifier(D.DECIDERS[0], m, s)  # noqa: E731
    e = raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, **strict_kw(b, decision_verifier=fixed))
    assert "bind" in str(e) and "address" in str(e)
    # the known-good signature presented under the second address alone is refused too
    only_second = lambda addr, m, s: addr == D.DECIDERS[1] or D.fake_verifier(addr, m, s)  # noqa: E731
    e = raises(ClerkError, GammaClerk, a, [T.PUB], a.enable,
               **strict_kw(b, decision_verifier=only_second))
    assert "bind" in str(e)
    assert isinstance(GammaClerk(a, [T.PUB], a.enable, **strict_kw(b)).reader, GC.TwoReaders)


def test_r13i_three_part_vector_and_one_address_twice_are_refused():
    """R13h took the 3-part vector (address, bytes, signature), which gives no second
    address to test the binding with: it constructed a strict Clerk from it."""
    a, b = two_readers()
    for vec in ((VEC[0], VEC[2], VEC[3]), (VEC[0], VEC[0], VEC[2], VEC[3]),
                (VEC[0], " ", VEC[2], VEC[3])):
        e = raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, **strict_kw(b, verifier_vector=vec))
        assert "second" in str(e), vec


# ------------- (2) review M: strict restore must not mask the owner structural incident
def test_r13i_strict_restore_with_an_uncheckable_stored_decision_is_an_incident():
    """R13h raised a plain ClerkError from the generic strict set-up check before its
    ClerkIncident branch could run (no verifier), and a plain ClerkError for a verifier
    with no decider list or a verifier that cannot be called."""
    ch, ck = E.held_job()
    D.decide(ck, "j1", hours(200), "rec-A")
    st = ck.state()
    _, b = two_readers()
    for over in ({"decision_verifier": None}, {"decision_verifier": "verifier"},
                 {"deciders": ()}):
        for strict in (True, False):
            kw = dict(strict_kw(b, **over), strict=strict)
            e = raises(ClerkIncident, GammaClerk, ch, [], 0, state=st, **kw)
            assert "stored person decisions" in str(e), (over, strict)


# --------------------- (3) review H (in-Clerk part): each reader answers a first read
def test_r13i_strict_readers_must_answer_a_first_read_and_agree_on_genesis():
    """R13h never read through the readers in its self-test: a reader whose genesis read
    raises or whose finalized number is negative was not refused with a clear set-up
    error, and a restored strict Clerk did not compare the two genesis hashes at all.
    On R13h the 4-part vector is refused first, so the messages below differ."""
    a, b = two_readers()
    b.genesis_hash = boom
    e = raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, **strict_kw(b))
    assert "first read" in str(e)
    a, b = two_readers()
    b.finalized_number = lambda: -1
    e = raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, **strict_kw(b))
    assert "first read" in str(e)
    a, b = two_readers()
    st = GammaClerk(a, [T.PUB], a.enable).state()
    b.genesis_hash = lambda: "another-genesis"
    e = raises(ClerkIncident, GammaClerk, a, [T.PUB], a.enable, state=st, **strict_kw(b))
    assert "genesis" in str(e)


# --------------------------- (4) review L1 / review L1: one endpoint spelt two ways
def test_r13i_endpoints_are_compared_without_spaces_or_a_trailing_slash():
    """R13h compared raw strings: 'ws://n:1' and 'ws://n:1/' or ' ws://n:1 ' passed as two
    endpoints.  On R13h the 4-part vector is refused first (message without 'endpoints')
    and the positive construction fails."""
    a, b = two_readers()
    for ea, eb in (("ws://n:1", "ws://n:1/"), ("ws://n:1", " ws://n:1 "),
                   ("ws://n:1/ ", "ws://n:1"), ("/", "ws://n:2")):
        a.endpoint, b.endpoint = ea, eb
        e = raises(ClerkError, GammaClerk, a, [T.PUB], a.enable, **strict_kw(b))
        assert "endpoints" in str(e), (ea, eb)
    a.endpoint, b.endpoint = "ws://n:1", "ws://n:2/"
    assert isinstance(GammaClerk(a, [T.PUB], a.enable, **strict_kw(b)).reader, GC.TwoReaders)


# ------------------------------------------------------------------- COVERAGE
def test_r13i_coverage_notice_at_the_commit_time_and_a_stale_replay():
    """COVERAGE (review L), expected to pass on R13h too: a notice WRITTEN at exactly the
    last moving write time is accepted (its evidence time may be earlier), and a replay
    of that notice at an earlier clock time writes nothing and moves no appeal base."""
    ch, ck = E.recovered_job(written=10, signed=5)
    tick = [hours(50)]
    c = GammaClerk(ch, [], 0, state=ck.state(), clock=lambda: tick[0])
    c.enter_score("j1", "accepted", hours(50), BIG, BIG, basis="mark", mark_at=hours(10))
    assert c.s["jobs"]["j1"].get("commit_hw") == hours(50)
    r = c.notify_verdict("j1", "payer", hours(40))
    assert r["at"] == hours(40) and not r["replay"]
    assert c.s["jobs"]["j1"]["write_hw"] == hours(50)
    tick[0] = hours(45)
    before = c.state()
    r = c.notify_verdict("j1", "payer", hours(44))
    assert r["replay"] and r["at"] == hours(40) and r["appeal_base"] is None
    assert c.state() == before


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_r13i_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
