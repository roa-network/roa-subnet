"""Card and acceptance signatures, domains and fixed texts (test keys made inside the test)."""

import json

import pytest

from roa.introduction.envelope import DOMAIN_INTRO_ACCEPT, open_envelope, signing_message
from roa.introduction.errors import IntroError
from roa.introduction.records import DISCLOSURE_TEXT

from _intro_util import TestKey, TestVerifier, ed25519_verify
from _intro_world import World


def _code(exc_info):
    return exc_info.value.code


def test_rfc8032_vector_1_verifies():
    # RFC 8032 section 7.1, TEST 1 (empty message): proves the test verifier is real Ed25519.
    pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
    assert ed25519_verify(pub, b"", sig)
    assert not ed25519_verify(pub, b"x", sig)


def test_card_signature_verifies_and_lodges():
    w = World()
    a = w.citizen()
    n = TestKey()
    env = w.card(a, n.address)
    _, record = open_envelope(env, "ROA-INTRO-CARD/1", signer=a.address, key_type_of=w.members.key_type_of,
                              verifier=TestVerifier())
    assert record["newcomer_hotkey"] == n.address and record["disclosure"] == DISCLOSURE_TEXT
    receipt = w.lodge(env, block=100)
    assert receipt["card_sha256"] == env["payload_sha256"] and receipt["block"] == 100


def test_signature_by_another_key_refused():
    w = World()
    a, b = w.citizen(), w.citizen()
    env = w.card(a, TestKey().address)
    forged = w.card(a, TestKey().address)
    other = w.card(b, TestKey().address)
    forged["signature"] = other["signature"]
    with pytest.raises(IntroError) as info:
        w.lodge(forged, block=1)
    assert _code(info) == "bad-signature"
    w.lodge(env, block=1)  # the honest one still lodges


def test_card_signed_by_someone_else_than_introducer_refused():
    w = World()
    a, b = w.citizen(), w.citizen()
    env = w.card(a, TestKey().address, signer=b)  # b signs a card naming a as introducer
    with pytest.raises(IntroError) as info:
        w.lodge(env, block=1)
    assert _code(info) == "signer-mismatch"


def test_tampered_payload_refused():
    w = World()
    a = w.citizen()
    env = w.card(a, TestKey().address)
    record = json.loads(env["payload"])
    record["newcomer_hotkey"] = TestKey().address
    env["payload"] = json.dumps(record, sort_keys=True, separators=(",", ":"))
    with pytest.raises(IntroError) as info:
        w.lodge(env, block=1)
    assert _code(info) == "bad-envelope"  # hash no longer matches


def test_wrong_domain_refused_both_ways():
    w = World()
    a = w.citizen()
    env = w.card(a, TestKey().address, domain=DOMAIN_INTRO_ACCEPT)
    with pytest.raises(IntroError) as info:
        w.lodge(env, block=1)
    assert _code(info) == "wrong-domain"
    # an economy domain word can never be used to sign or check here
    with pytest.raises(IntroError) as info:
        signing_message("ROA-JOB/1", "0" * 64)
    assert _code(info) == "wrong-domain"


def test_signer_unknown_to_checker_refused():
    w = World()
    outsider = TestKey()  # not on the checker's own member list
    env = w.card(outsider, TestKey().address, introducer_coldkey="ed25519:" + "1" * 64)
    with pytest.raises(IntroError) as info:
        w.lodge(env, block=1)
    assert _code(info) == "bad-signature"


@pytest.mark.parametrize("field,value,code", [
    ("disclosure", DISCLOSURE_TEXT + " Extra.", "disclosure-altered"),
    ("introducer_no_link", "I have a link.", "no-link-text-altered"),
    ("rules_sha256", "1" * 64, "rules-hash-stale"),
    ("netuid", 7, "wrong-network"),
    ("network_genesis", "cd" * 32, "wrong-network"),
])
def test_altered_card_fields_refused(field, value, code):
    w = World()
    a = w.citizen()
    env = w.card(a, TestKey().address, mutate=lambda r: r.__setitem__(field, value))
    with pytest.raises(IntroError) as info:
        w.lodge(env, block=1)
    assert _code(info) == code


def test_extra_key_refused():
    w = World()
    a = w.citizen()
    env = w.card(a, TestKey().address, mutate=lambda r: r.__setitem__("share_bp", 800))
    with pytest.raises(IntroError) as info:
        w.lodge(env, block=1)
    assert _code(info) == "bad-schema"


def test_acceptance_no_link_text_altered_refused():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=10)
    w.register_on_chain(n, block=20)
    env = w.accept(n, card, mutate=lambda r: r.__setitem__("no_link", "whatever"))
    with pytest.raises(IntroError) as info:
        w.bind(env, block=30)
    assert _code(info) == "no-link-text-altered"
