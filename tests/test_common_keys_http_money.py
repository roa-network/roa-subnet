"""Tests for roa.common.keys, roa.common.http_signing and roa.common.money.

Every key here is a throwaway key that exists only in memory.
"""

import time
from decimal import Decimal

import pytest
from bittensor import http_auth

from roa.common import keys, money
from roa.common.errors import GuardError
from roa.common.http_signing import RequestVerifier, UnknownSender, sign_request
from roa.common.testing import throwaway_keypair


# ------------------------------------------------------------------ keys ----


@pytest.mark.parametrize("key_type", ["sr25519", "ed25519"])
def test_sign_and_verify_both_key_types(key_type):
    key = throwaway_keypair(key_type)
    message = b"ROA-FORM/1\nForm: test"
    signature = keys.sign_message(key, message)
    assert len(signature) == 64
    assert keys.signer_key_type(key) == key_type
    assert keys.verify_signature(message, signature, key.ss58_address, key_type)
    assert not keys.verify_signature(message + b"x", signature, key.ss58_address, key_type)
    other = throwaway_keypair(key_type)
    assert not keys.verify_signature(message, signature, other.ss58_address, key_type)


def test_verify_refuses_the_wrong_key_type():
    key = throwaway_keypair("sr25519")
    signature = keys.sign_message(key, b"m")
    assert not keys.verify_signature(b"m", signature, key.ss58_address, "ed25519")


def test_verify_returns_false_instead_of_raising():
    key = throwaway_keypair()
    signature = keys.sign_message(key, b"m")
    assert not keys.verify_signature(b"m", signature[:10], key.ss58_address, "sr25519")
    assert not keys.verify_signature(b"m", signature, "not-an-address", "sr25519")
    assert not keys.verify_signature(b"m", signature, key.ss58_address, "ml-dsa-65")
    assert not keys.verify_signature("text", signature, key.ss58_address, "sr25519")
    assert not keys.verify_signature(b"m", "0xabc", key.ss58_address, "sr25519")


def test_key_type_names_and_codes():
    assert keys.key_type_name(keys.key_type_code("sr25519")) == "sr25519"
    assert keys.key_type_name(keys.key_type_code("ed25519")) == "ed25519"
    with pytest.raises(ValueError):
        keys.key_type_code("ecdsa")
    with pytest.raises(ValueError):
        keys.key_type_name(99)


def test_address_checks():
    key = throwaway_keypair()
    assert keys.is_valid_ss58(key.ss58_address)
    assert keys.public_key_of(key.ss58_address) == bytes(key.public_key)
    for bad in ["", "abc", None, 5, key.ss58_address[:-2]]:
        assert not keys.is_valid_ss58(bad)


def test_signature_hex_round_trip():
    key = throwaway_keypair()
    signature = keys.sign_message(key, b"m")
    text = keys.signature_to_hex(signature)
    assert text.startswith("0x") and len(text) == 130
    assert keys.signature_from_hex(text) == signature
    for bad in [text[2:], "0x1234", "0xzz", 5]:
        with pytest.raises(ValueError):
            keys.signature_from_hex(bad)


def test_public_signer_has_an_address_and_cannot_sign():
    key = throwaway_keypair()
    public = keys.PublicSigner(key.ss58_address)
    assert public.ss58_address == key.ss58_address
    assert public.public_key == bytes(key.public_key)
    with pytest.raises(GuardError):
        public.sign(b"anything")
    with pytest.raises(ValueError):
        keys.PublicSigner("nonsense")


# ---------------------------------------------------------- http signing ----


def _verifier(receiver, registry):
    return RequestVerifier(self_hotkey_ss58=receiver.ss58_address, key_type_of=registry.get)


@pytest.mark.parametrize("key_type", ["sr25519", "ed25519"])
def test_signed_request_round_trip(key_type):
    sender, receiver = throwaway_keypair(key_type), throwaway_keypair()
    body = b'{"form":"F-02"}'
    headers = sign_request(
        sender, method="POST", path="/v1/forms?x=1", body=body, receiver_ss58=receiver.ss58_address
    )
    caller = _verifier(receiver, {sender.ss58_address: key_type}).verify(
        headers, body, method="POST", path="/v1/forms?x=1"
    )
    assert caller.hotkey_ss58 == sender.ss58_address


def test_unknown_sender_is_refused_before_any_signature_check():
    sender, receiver = throwaway_keypair(), throwaway_keypair()
    headers = sign_request(sender, method="GET", path="/v1/x", receiver_ss58=receiver.ss58_address)
    with pytest.raises(UnknownSender):
        _verifier(receiver, {}).verify(headers, b"", method="GET", path="/v1/x")


def test_changed_body_path_or_method_is_refused():
    sender, receiver = throwaway_keypair(), throwaway_keypair()
    registry = {sender.ss58_address: "sr25519"}
    body = b"abc"
    for kwargs in (
        {"body": b"abd", "method": "POST", "path": "/v1/forms"},
        {"body": body, "method": "PUT", "path": "/v1/forms"},
        {"body": body, "method": "POST", "path": "/v1/other"},
    ):
        headers = sign_request(
            sender, method="POST", path="/v1/forms", body=body, receiver_ss58=receiver.ss58_address
        )
        with pytest.raises(http_auth.BadSignature):
            _verifier(receiver, registry).verify(
                headers, kwargs["body"], method=kwargs["method"], path=kwargs["path"]
            )


def test_request_for_another_receiver_is_refused():
    sender, receiver, other = throwaway_keypair(), throwaway_keypair(), throwaway_keypair()
    headers = sign_request(sender, method="GET", path="/v1/x", receiver_ss58=other.ss58_address)
    with pytest.raises(http_auth.WrongReceiver):
        _verifier(receiver, {sender.ss58_address: "sr25519"}).verify(
            headers, b"", method="GET", path="/v1/x"
        )


def test_replay_and_stale_requests_are_refused():
    sender, receiver = throwaway_keypair(), throwaway_keypair()
    verifier = _verifier(receiver, {sender.ss58_address: "sr25519"})
    headers = sign_request(sender, method="GET", path="/v1/x", receiver_ss58=receiver.ss58_address)
    verifier.verify(headers, b"", method="GET", path="/v1/x")
    with pytest.raises(http_auth.ReplayedRequest):
        verifier.verify(headers, b"", method="GET", path="/v1/x")
    old = sign_request(
        sender,
        method="GET",
        path="/v1/x",
        receiver_ss58=receiver.ss58_address,
        nonce_ns=time.time_ns() - 60 * 10**9,
    )
    with pytest.raises(http_auth.StaleRequest):
        verifier.verify(old, b"", method="GET", path="/v1/x")


def test_key_type_comes_from_the_registry_not_from_the_header():
    """The registry says sr25519; a request that declares ed25519 is refused."""
    sender, receiver = throwaway_keypair("ed25519"), throwaway_keypair()
    headers = sign_request(sender, method="GET", path="/v1/x", receiver_ss58=receiver.ss58_address)
    with pytest.raises(http_auth.BadSignature):
        _verifier(receiver, {sender.ss58_address: "sr25519"}).verify(
            headers, b"", method="GET", path="/v1/x"
        )


def test_missing_sender_header_is_malformed():
    receiver = throwaway_keypair()
    with pytest.raises(http_auth.MalformedAuth):
        _verifier(receiver, {}).verify({}, b"", method="GET", path="/v1/x")


def test_sign_request_needs_a_valid_receiver():
    with pytest.raises(ValueError):
        sign_request(throwaway_keypair(), method="GET", path="/", receiver_ss58="nope")


# ----------------------------------------------------------------- money ----


def test_money_refuses_floats_and_nonsense():
    for bad in (1.5, True, object()):
        with pytest.raises(TypeError):
            money.to_decimal(bad)
    for bad in ("abc", "NaN", "Infinity"):
        with pytest.raises(ValueError):
            money.to_decimal(bad)


def test_usd_cents_round_half_up():
    assert money.usd_to_cents("12.345") == 1235
    assert money.usd_to_cents("12.344") == 1234
    assert money.usd_to_cents("-12.345") == -1235
    assert money.usd_to_cents(3) == 300
    assert money.cents_to_usd_text(1235) == "12.35"
    assert money.cents_to_usd_text(-5) == "-0.05"
    assert money.cents_to_usd_text(0) == "0.00"
    with pytest.raises(TypeError):
        money.cents_to_usd_text(1.0)


def test_prices_have_six_decimals():
    assert money.quantize_price("206.1449224") == Decimal("206.144922")
    assert money.quantize_price("0.0000005") == Decimal("0.000001")
    assert str(money.quantize_price(207)) == "207.000000"


def test_value_in_cents():
    # 12.5 TAO at USD 207.09 = USD 2588.625 -> 2588.63
    assert money.value_in_cents("12.5", "207.09") == 258863
    assert money.value_in_cents(0, "207.09") == 0


def test_tao_and_rao():
    assert money.tao_to_rao("1") == 10**9
    assert money.tao_to_rao("0.002") == 2_000_000
    assert money.rao_to_tao_text(1_500_000_000) == "1.500000000"
    assert money.rao_to_tao_text(-1) == "-0.000000001"
    with pytest.raises(ValueError):
        money.tao_to_rao("0.0000000001")
