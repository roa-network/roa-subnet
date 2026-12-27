"""roa.introduction params: the share rate is 0, the network is named, the texts are pinned."""

import hashlib

import pytest

from roa.common.errors import ConfigError
from roa.introduction import texts
from roa.introduction.errors import IntroError
from roa.introduction.params import INTRO_PARAMS_SCHEMA, IntroParams, RateNotZero

G = "ab" * 32
CLERK = "ed25519:" + "cd" * 32


def P(**kw):
    return IntroParams(**{"network_genesis": G, "clerk": CLERK, "clerk_key_type": "ed25519", **kw})


def test_defaults_valid_and_rate_zero():
    p = P()
    assert p.share_rate_bp == 0
    assert p.netuid == 615
    assert p.to_dict()["schema"] == INTRO_PARAMS_SCHEMA


def test_network_genesis_required_and_not_zero():
    with pytest.raises(TypeError):
        IntroParams()  # no default: the operator must name the chain
    with pytest.raises(ConfigError):
        IntroParams(network_genesis="0" * 64, clerk=CLERK, clerk_key_type="ed25519")


def test_clerk_required_and_in_the_rules_hash():
    with pytest.raises(TypeError):
        IntroParams(network_genesis=G)  # the Clerk key must be named
    for bad in ({"clerk": ""}, {"clerk_key_type": ""}, {"clerk": 5}):
        with pytest.raises(ConfigError):
            P(**bad)
    assert P().rules_sha256 != P(clerk="ed25519:" + "ef" * 32).rules_sha256


@pytest.mark.parametrize("rate", [1, 800, 952, 10000, -1])
def test_non_zero_rate_refused(rate):
    with pytest.raises(RateNotZero) as info:
        P(share_rate_bp=rate)
    assert isinstance(info.value, ConfigError) and isinstance(info.value, IntroError)
    assert info.value.code == "rate-not-zero"


@pytest.mark.parametrize("rate", [0.0, True, False, "0", None])
def test_non_integer_rate_refused(rate):
    with pytest.raises(ConfigError):
        P(share_rate_bp=rate)


def test_from_dict_refuses_non_zero_rate():
    data = P().to_dict()
    data["share_rate_bp"] = 800
    with pytest.raises(RateNotZero):
        IntroParams.from_dict(data)


def test_from_dict_exact_keys():
    data = P().to_dict()
    assert IntroParams.from_dict(data) == P()
    with pytest.raises(ConfigError):
        IntroParams.from_dict({**data, "payout_rate_bp": 0})
    missing = dict(data)
    del missing["max_pending_per_controller"]
    with pytest.raises(ConfigError):
        IntroParams.from_dict(missing)


def test_hash_stable_and_sensitive():
    assert P().sha256 == P().sha256
    assert P().sha256 != P(max_pending_per_controller=4).sha256
    assert P().rules_sha256 != P(max_pending_per_controller=4).rules_sha256


@pytest.mark.parametrize("field,value", [
    ("max_pending_per_controller", 0), ("card_max_blocks", 0), ("accept_deadline_blocks", 0),
    ("netuid", -1), ("network_genesis", "xyz"), ("card_max_blocks", 1.5),
])
def test_bounds(field, value):
    with pytest.raises(ConfigError):
        P(**{field: value})


# ---- the disclosure text (exact words confirmed by the Owner, an owner ruling) ----------------------
PINNED_DISCLOSURE = (
    "This Introduction card carries no payment of any kind, now or later, in TAO, alpha or anything else."
)
PINNED_DISCLOSURE_SHA256 = "a2d5b344344ec502e97c65748c1368f0de4e110c3040db13299ca7fa77cd95b2"


def test_disclosure_text_is_pinned():
    # Any edit of the signed wording must fail here on purpose (a signed card is immutable).
    assert texts.DISCLOSURE_TEXT == PINNED_DISCLOSURE
    assert hashlib.sha256(texts.DISCLOSURE_TEXT.encode("utf-8")).hexdigest() == PINNED_DISCLOSURE_SHA256


def test_disclosure_text_is_bound_into_the_rules_hash(monkeypatch):
    before = P().rules_sha256
    monkeypatch.setattr(texts, "DISCLOSURE_TEXT", texts.DISCLOSURE_TEXT + " ")
    import roa.introduction.params as params_mod
    monkeypatch.setattr(params_mod, "DISCLOSURE_TEXT", texts.DISCLOSURE_TEXT)
    assert P().rules_sha256 != before
