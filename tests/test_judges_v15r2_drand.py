"""Judges v15r2, audit V15 M1 (all five seats): the drand quicknet signature check is wired and stays fail closed.

What is pinned here: the quicknet group public key and its scheme (as the two official relays gave them on
2026-11-24), the signed message of a round, the gate that builds a verifier only from a BLS check that passes a
self-test on REAL published rounds, and that the production default builds nothing on a host without the library.

Two groups of tests:
- with a STAND-IN BLS check (a table of the two real rounds): everything around the curve arithmetic. These run on
  every host. They fail on v15r1 on names that are not there (the whole path is new);
- with the REAL library (py_ecc): the curve arithmetic itself, on the two real rounds. SKIPPED where py_ecc is not
  installed - that is the build host: there these tests have NEVER RUN. They are the proof to look at on the
  judging host after the library is installed (runbook: the self-test must pass there before a market row runs)."""

from __future__ import annotations

import ast
import hashlib
import inspect

import pytest

import tests.test_judges_v12 as v12
from roa.judges import drand as D
from roa.judges import run615 as run615_mod
from roa.judges.drand import QUICKNET_CHAIN_HASH, DrandError, DrandPulse
from roa.judges.run615 import RunnerRefused

#: typed a second time, from the relays' /info replies of 2026-11-24 (the code's copy must be this, byte for byte)
KEY = ("83cf0f2896adee7eb8b5f01fcad3912212c437e0073e911fb90022d3e760183c8c4b450b6a0a6c3ac6a5776a2d1064510d1fec758c921cc22b0e17e63"
       "aaf4bcb5ed66304de9cf809bd274ca73bab4af5a6e9c76a4bc09e76eae8991ef5ece45a")
R1000 = (1000, "b44679b9a59af2ec876b1a6b1ad52ea9b1615fc3982b19576350f93447cb1125e342b73a8dd2bacbe47e4b6b63ed5e39")
R20M = (20000000, "96892582a33552a7b67ba44ef09c3ccd535bbebe760c93ecf45be8958d0c0f06390c6d19d7bf492eb806af7eef6b125c")
TAG = b"BLS_SIG_BLS12381G1_XMD:SHA-256_SSWU_RO_NUL_"
#: the real backend, taken when this file is imported (tests/conftest.py puts "no library" in its place per test)
REAL_BACKEND = getattr(D, "_py_ecc_backend", None)
FIXTURE = v12.v10.PULSE  # the made-up round 1000 of the fixture plans: 48 bytes that no network signed


def _pulse(pair):
    return DrandPulse(round=pair[0], signature=bytes.fromhex(pair[1]))


def _message(number):
    return hashlib.sha256(number.to_bytes(8, "big")).digest()


class Table:
    """A stand-in BLS check: yes exactly for the two real rounds under the pinned key and the G1 tag. It knows
    nothing of curves; it stands where the library's answer would be."""

    def __init__(self, **flaw):
        self.calls, self.flaw = [], flaw
        self.known = {_message(number): bytes.fromhex(signature) for number, signature in (R1000, R20M)}

    def __call__(self, public_key, message, signature, dst):
        self.calls.append((public_key, message, signature, dst))
        key_ok = self.flaw.get("any_key") or public_key == bytes.fromhex(KEY)
        tag_ok = self.flaw.get("any_tag") or dst == TAG
        if self.flaw.get("any_message"):
            pair_ok = signature in self.known.values()
        else:
            pair_ok = self.known.get(message) == signature
        return bool(key_ok and tag_ok and pair_ok)


# ---------------------------------------------------------------- what is pinned

def test_v15r2_m1_the_quicknet_key_and_scheme_are_pinned_as_the_relays_gave_them():
    assert D.QUICKNET_PUBLIC_KEY_HEX == KEY and len(bytes.fromhex(KEY)) == 96 == D.QUICKNET_PUBLIC_KEY_BYTES
    assert D.QUICKNET_SCHEME_ID == "bls-unchained-g1-rfc9380" and D.QUICKNET_SIGNATURE_DST == TAG
    assert D.QUICKNET_SIGNATURE_BYTES == 48
    assert QUICKNET_CHAIN_HASH == "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
    assert [(number, signature) for number, signature, _ in D.QUICKNET_KNOWN_PULSES] == [R1000, R20M]
    for number, signature, randomness in D.QUICKNET_KNOWN_PULSES:  # drand: randomness = SHA-256 of the signature
        assert hashlib.sha256(bytes.fromhex(signature)).hexdigest() == randomness and len(bytes.fromhex(signature)) == 48
    text = inspect.getdoc(D)
    for source in ("https://api.drand.sh/52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971/info",
                   "https://api2.drand.sh/52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971/info",
                   "https://raw.githubusercontent.com/drand/drand/master/crypto/schemes.go", "2026-11-24"):
        assert source in text  # where the values came from, and when


def test_v15r2_m1_the_signed_message_is_the_hash_of_the_round_number_alone():
    assert D.quicknet_message(1000) == hashlib.sha256(b"\x00\x00\x00\x00\x00\x00\x03\xe8").digest()
    assert D.quicknet_message(1) != D.quicknet_message(256) and len(D.quicknet_message(2 ** 64 - 1)) == 32
    for bad in (0, -1, True, 2 ** 64, 1.0, "1000", None):
        with pytest.raises(DrandError, match="a drand round is a whole number from 1"):
            D.quicknet_message(bad)


def test_v15r2_m1_the_library_is_named_in_one_place_and_never_loaded_at_import():
    tree = ast.parse(inspect.getsource(D))
    top = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    names = {alias.name for node in top if isinstance(node, ast.Import) for alias in node.names}
    names |= {node.module for node in top if isinstance(node, ast.ImportFrom)}
    assert not any(name.split(".")[0] == "py_ecc" for name in names)  # importing drand.py needs no BLS library
    users = [node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
             and any(isinstance(inner, ast.ImportFrom) and (inner.module or "").split(".")[0] == "py_ecc" for inner in ast.walk(node))]
    assert users == ["_py_ecc_backend"] and "py_ecc 8.0.0" in D.BLS_LIBRARY


# ---------------------------------------------------------------- the verifier around a BLS check

def test_v15r2_m1_the_verifier_asks_the_bls_check_with_the_pinned_key_the_message_and_the_g1_tag():
    table = Table()
    verifier = D.QuicknetVerifier(table)
    assert verifier(_pulse(R1000), QUICKNET_CHAIN_HASH) is True and verifier(_pulse(R20M), QUICKNET_CHAIN_HASH) is True
    assert table.calls == [(bytes.fromhex(KEY), _message(1000), bytes.fromhex(R1000[1]), TAG),
                           (bytes.fromhex(KEY), _message(20000000), bytes.fromhex(R20M[1]), TAG)]
    del table.calls[:]
    assert verifier(FIXTURE, QUICKNET_CHAIN_HASH) is False  # 48 well-shaped bytes that nobody signed
    assert verifier(DrandPulse(round=1001, signature=bytes.fromhex(R1000[1])), QUICKNET_CHAIN_HASH) is False
    assert len(table.calls) == 2
    del table.calls[:]
    # another chain, a thing that is no pulse, a signature of another size: a no, and the BLS check is not even asked
    assert verifier(_pulse(R1000), "0" * 64) is False and verifier(_pulse(R1000), QUICKNET_CHAIN_HASH.upper()) is False
    assert verifier({"round": 1000, "signature": R1000[1]}, QUICKNET_CHAIN_HASH) is False
    for size in (32, 47, 49, 96):
        assert verifier(DrandPulse(round=1000, signature=bytes.fromhex(R1000[1] * 2)[:size]), QUICKNET_CHAIN_HASH) is False
    assert table.calls == []


def test_v15r2_m1_only_the_answer_true_of_the_bls_check_counts_and_an_error_is_a_refusal():
    for answer in (1, "yes", [True], object(), None, 0, False):
        verifier = D.QuicknetVerifier(lambda key, message, signature, dst, a=answer: a)
        assert verifier(_pulse(R1000), QUICKNET_CHAIN_HASH) is False

    def broken(key, message, signature, dst):
        raise ValueError("a detail of the library that is not repeated")

    with pytest.raises(DrandError, match=r"verifier failed \(ValueError\): the pulse is not vouched for$"):
        D.require_authentic(_pulse(R1000), D.QuicknetVerifier(broken))
    assert D.require_authentic(_pulse(R1000), D.QuicknetVerifier(Table())) is None
    with pytest.raises(DrandError, match="does not vouch for this pulse"):
        D.require_authentic(FIXTURE, D.QuicknetVerifier(Table()))


@pytest.mark.parametrize("key", [None, "", KEY[:-2], KEY + "00", KEY.upper(), "zz" + KEY[2:], bytes.fromhex(KEY), 5])
def test_v15r2_m1_a_verifier_takes_only_a_96_byte_key_and_a_function(monkeypatch, key):
    if key is None:
        monkeypatch.setattr(D, "QUICKNET_PUBLIC_KEY_HEX", None)  # no key given and none pinned
    with pytest.raises(DrandError, match="96 bytes of lower-case hex"):
        D.QuicknetVerifier(Table(), key)
    with pytest.raises(DrandError, match="a BLS check is a function"):
        D.QuicknetVerifier("not a function", KEY)


# ---------------------------------------------------------------- the gate: a verifier is built only after the self-test

def test_v15r2_m1_a_bls_check_that_knows_the_real_rounds_builds_a_verifier():
    table = Table()
    verifier = D.build_pulse_verifier(lambda: table)
    assert isinstance(verifier, D.QuicknetVerifier) and verifier._verify is table
    assert D.quicknet_self_test(verifier, table) is True and D.quicknet_self_test(verifier) is True
    assert D.require_authentic(_pulse(R20M), verifier) is None


@pytest.mark.parametrize("name, check", [
    ("yes to everything", lambda key, message, signature, dst: True),
    ("no to everything", lambda key, message, signature, dst: False),
    ("truthy, not True", lambda key, message, signature, dst: 1),
    ("an error", lambda key, message, signature, dst: 1 // 0),
    ("ignores the message (a real signature passes for any round)", Table(any_message=True)),
    ("ignores the key", Table(any_key=True)),
])
def test_v15r2_m1_a_bls_check_that_fails_the_self_test_builds_nothing(name, check):
    assert D.build_pulse_verifier(lambda: check) is None
    assert D.quicknet_self_test(D.QuicknetVerifier(check), check) is False


def test_v15r2_m1_the_self_test_refuses_each_thing_it_names():
    table = Table()
    good = D.QuicknetVerifier(table)

    def flawed(change):
        def verifier(pulse, chain_hash):
            answer = good(pulse, chain_hash)
            return change(pulse, chain_hash, answer)
        return verifier

    real = {bytes.fromhex(R1000[1]), bytes.fromhex(R20M[1])}
    assert D.quicknet_self_test(flawed(lambda pulse, chain, answer: answer)) is True  # the frame itself changes nothing
    # accepts a real signature for the other round's number
    assert D.quicknet_self_test(flawed(lambda pulse, chain, answer: answer or bytes(pulse.signature) in real)) is False
    # accepts on another chain
    assert D.quicknet_self_test(flawed(lambda pulse, chain, answer: answer or good(pulse, QUICKNET_CHAIN_HASH))) is False
    # accepts a signature with one bit changed (for its own round only: nothing else about it is wrong)
    assert D.quicknet_self_test(flawed(lambda pulse, chain, answer: answer or (chain == QUICKNET_CHAIN_HASH and bytes(
        pulse.signature)[:-1] == table.known.get(_message(pulse.round), b"")[:-1]))) is False
    # refuses one of the real rounds
    assert D.quicknet_self_test(flawed(lambda pulse, chain, answer: answer and pulse.round != 20000000)) is False
    # gives None where a no is due
    assert D.quicknet_self_test(flawed(lambda pulse, chain, answer: answer or None)) is False


def test_v15r2_m1_a_mistyped_vector_or_too_few_vectors_build_nothing(monkeypatch):
    table = Table()
    first, second = D.QUICKNET_KNOWN_PULSES
    monkeypatch.setattr(D, "QUICKNET_KNOWN_PULSES", (first, (second[0], second[1], first[2])))  # randomness of another round
    assert D.build_pulse_verifier(lambda: table) is None
    monkeypatch.setattr(D, "QUICKNET_KNOWN_PULSES", (first,))  # one round cannot be crossed with another
    assert D.build_pulse_verifier(lambda: table) is None
    monkeypatch.setattr(D, "QUICKNET_KNOWN_PULSES", (first, second))
    assert D.build_pulse_verifier(lambda: table) is not None


def test_v15r2_m1_no_library_no_key_or_a_backend_that_fails_build_nothing(monkeypatch):
    asked = []

    def none():
        asked.append("backend")
        return None

    def fails():
        raise ImportError("TEST")

    assert D.build_pulse_verifier(none) is None and asked == ["backend"]
    assert D.build_pulse_verifier(fails) is None
    assert D.build_pulse_verifier(lambda: "not a function") is None
    monkeypatch.setattr(D, "QUICKNET_PUBLIC_KEY_HEX", None)
    del asked[:]
    assert D.build_pulse_verifier(none) is None and asked == []  # no pinned key: the library is not even asked
    assert D.build_pulse_verifier(lambda: Table()) is None  # ... and nothing is built, whatever the library


def test_v15r2_m1_the_production_default_is_built_once_and_only_from_the_backend(monkeypatch):
    assert D.default_pulse_verifier() is None and run615_mod._pulse_verifier() is None  # a host without the library
    made = []

    def backend():
        made.append(Table())
        return made[-1]

    monkeypatch.setattr(D, "_py_ecc_backend", backend)
    assert D.default_pulse_verifier() is None  # the answer of this process stands (built once)
    D._default_verifier_once.cache_clear()  # a new process
    verifier = D.default_pulse_verifier()
    assert isinstance(verifier, D.QuicknetVerifier) and D.default_pulse_verifier() is verifier and len(made) == 1
    assert run615_mod._pulse_verifier() is verifier
    assert inspect.signature(D.default_pulse_verifier).parameters == {}  # no argument reaches it
    source = inspect.getsource(D.default_pulse_verifier) + inspect.getsource(D._default_verifier_once) + inspect.getsource(D.build_pulse_verifier)
    assert "os." not in source and "getenv" not in source and "import os" not in inspect.getsource(D)  # no environment


def test_v15r2_m1_with_a_verifier_a_typed_pulse_nobody_signed_is_still_refused_before_p0(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "_py_ecc_backend", lambda: Table())
    D._default_verifier_once.cache_clear()
    r, stub = v12._runner12(tmp_path, pulse_verifier="production")
    assert isinstance(r._pulse_verifier, D.QuicknetVerifier)
    path = v12._plan(tmp_path)  # its market row names the fixture pulse: round 1000 with a made-up signature
    with pytest.raises(RunnerRefused, match="phase P5: market job job-x: the drand signature verifier does not vouch for this pulse"):
        r.preflight(path, v12._sha(path))
    assert r.guard.pin("phases_sha256") is None and stub.calls == []


# ---------------------------------------------------------------- the REAL library (skipped where it is not installed)

def _real():
    pytest.importorskip("py_ecc", reason="the BLS library is not installed on this host: the real check has NOT run here")
    verify = REAL_BACKEND()
    assert verify is not None, "py_ecc is installed but lacks a name the check uses (another version than 8.0.0?)"
    return verify


def test_v15r2_m1_real_library_the_two_published_rounds_verify_and_nothing_near_them_does():
    verify = _real()
    key = bytes.fromhex(KEY)
    for number, signature in (R1000, R20M):
        assert verify(key, _message(number), bytes.fromhex(signature), TAG) is True
    assert verify(key, _message(1001), bytes.fromhex(R1000[1]), TAG) is False  # the wrong round
    assert verify(key, _message(1000), bytes.fromhex(R20M[1]), TAG) is False  # another round's signature
    assert verify(key, _message(1000), bytes.fromhex(R1000[1]), b"BLS_SIG_BLS12381G2_XMD:SHA-256_SSWU_RO_NUL_") is False  # the wrong tag
    assert verify(key, _message(1000), FIXTURE.signature, TAG) is False  # 48 bytes nobody signed
    assert verify(key[48:] + key[:48], _message(1000), bytes.fromhex(R1000[1]), TAG) is False  # no key of the network
    assert verify(key, _message(1000), bytes.fromhex(R1000[1])[:47], TAG) is False
    assert verify(key, _message(1000), b"\xc0" + b"\x00" * 47, TAG) is False  # the point at infinity signs nothing


def test_v15r2_m1_real_library_the_production_default_builds_the_verifier_and_it_vouches_only_for_real_rounds(monkeypatch):
    _real()
    monkeypatch.setattr(D, "_py_ecc_backend", REAL_BACKEND)
    D._default_verifier_once.cache_clear()
    verifier = D.default_pulse_verifier()
    assert isinstance(verifier, D.QuicknetVerifier)  # the self-test passed on this host
    assert D.require_authentic(_pulse(R1000), verifier) is None
    with pytest.raises(DrandError, match="does not vouch for this pulse"):
        D.require_authentic(FIXTURE, verifier)
    with pytest.raises(DrandError, match="does not vouch for this pulse"):
        D.require_authentic(DrandPulse(round=1001, signature=bytes.fromhex(R1000[1])), verifier)
