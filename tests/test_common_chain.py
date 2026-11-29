"""Tests for roa.common.chain (pure helpers) and roa.common.fakechain.

BittensorBackend itself is not run here: it needs a chain. Its two guard paths
(no permit, no write) are tested with a client that fails on any use.
"""

import pytest

from roa.common import DryRunOnly, GuardError, Settings
from roa.common.chain import (
    ACTION_SET_COMMITMENT,
    ACTION_SET_WEIGHTS,
    BittensorBackend,
    ChainBackend,
    commitment_space,
    parse_commitment_fields,
    parse_revealed,
    sha256_field,
    timelocked_field,
    to_bytes,
)
from roa.common.fakechain import FAKE_GENESIS_HASH, FakeChain, FakeChainError
from roa.common.keys import PublicSigner
from roa.common.testing import test_permit as permit_for
from roa.common.testing import throwaway_keypair

NETUID = 7
DIGEST = "11" * 32


# ----------------------------------------------------------- pure helpers ----


def test_to_bytes_reads_every_shape_the_sdk_hands_over():
    assert to_bytes(b"ab") == b"ab"
    assert to_bytes("0x6162") == b"ab"
    assert to_bytes([97, 98]) == b"ab"
    assert to_bytes("ab") == b"ab"
    with pytest.raises(TypeError):
        to_bytes(5)


def test_parse_commitment_fields_sorts_the_variants():
    fields = [
        {"TimelockEncrypted": {"encrypted": "0x0102", "reveal_round": 99}},
        {"Sha256": "0x" + DIGEST},
        "ResetBondsFlag",
        {"Raw4": "0x61626364"},
        {"TimelockRevealFailed": {"encrypted": "0x03", "reveal_round": 5}},
    ]
    view = parse_commitment_fields(1234, fields)
    assert view.block == 1234
    assert view.sha256 == (DIGEST,)
    assert view.timelocked[0].encrypted == b"\x01\x02" and view.timelocked[0].reveal_round == 99
    assert view.failed_rounds == (5,)
    assert view.other_fields == 2


def test_parse_revealed_orders_by_block():
    entries = [("0x6162", 30), (b"cd", 10), ("plain", 20)]
    views = parse_revealed(entries)
    assert [(v.block, v.data) for v in views] == [(10, b"cd"), (20, b"plain"), (30, b"ab")]
    assert parse_revealed(None) == []


def test_commitment_space_follows_the_chain_rule():
    assert commitment_space({"fields": [sha256_field(DIGEST)]}) == 100  # 32, raised to the minimum
    big = {"fields": [timelocked_field(b"x" * 300, 9), sha256_field(DIGEST)]}
    assert commitment_space(big) == 332
    assert commitment_space({"fields": []}) == 100


def test_field_builders_check_their_input():
    assert sha256_field("0x" + DIGEST.upper()) == {"Sha256": "0x" + DIGEST}
    with pytest.raises(ValueError):
        sha256_field("abcd")
    with pytest.raises(ValueError):
        timelocked_field(b"x" * 1025, 9)
    with pytest.raises(ValueError):
        timelocked_field(b"x", 0)
    field = timelocked_field(b"\x01\x02", 77)
    assert field == {"TimelockEncrypted": {"encrypted": "0x0102", "reveal_round": 77}}


# -------------------------------------------------------------- fake chain ----


def _chain_with(*keys):
    chain = FakeChain(netuid=NETUID)
    for uid, key in enumerate(keys):
        chain.register(uid, key.ss58_address)
    return chain


def test_fake_chain_is_a_chain_backend():
    assert isinstance(FakeChain(), ChainBackend)
    assert FakeChain().genesis_hash() == FAKE_GENESIS_HASH


def test_commitment_needs_a_registered_hotkey_and_a_permit():
    member, stranger = throwaway_keypair(), throwaway_keypair()
    chain = _chain_with(member)
    info = {"fields": [sha256_field(DIGEST)]}
    with pytest.raises(DryRunOnly):
        chain.send_commitment(netuid=NETUID, info=info, signer=member, permit=None)
    permit = permit_for(chain, ACTION_SET_COMMITMENT)
    with pytest.raises(FakeChainError) as refused:
        chain.send_commitment(netuid=NETUID, info=info, signer=stranger, permit=permit)
    assert refused.value.name == "AccountNotAllowedCommit"
    assert chain.plan_commitment(netuid=NETUID, info=info, signer_address=stranger.ss58_address)[
        "ok"
    ] is False
    result = chain.send_commitment(netuid=NETUID, info=info, signer=member, permit=permit)
    assert result["success"]
    assert chain.commitment(NETUID, member.ss58_address).sha256 == (DIGEST,)


def test_a_permit_for_weights_does_not_open_commitments():
    member = throwaway_keypair()
    chain = _chain_with(member)
    weights_permit = permit_for(chain, ACTION_SET_WEIGHTS)
    with pytest.raises(GuardError):
        chain.send_commitment(
            netuid=NETUID, info={"fields": [sha256_field(DIGEST)]}, signer=member,
            permit=weights_permit,
        )


def test_each_commitment_replaces_the_slot():
    member = throwaway_keypair()
    chain = _chain_with(member)
    permit = permit_for(chain, ACTION_SET_COMMITMENT)
    chain.send_commitment(netuid=NETUID, info={"fields": [sha256_field("aa" * 32)]},
                          signer=member, permit=permit)
    chain.advance(5)
    chain.send_commitment(netuid=NETUID, info={"fields": [sha256_field("bb" * 32)]},
                          signer=member, permit=permit)
    view = chain.commitment(NETUID, member.ss58_address)
    assert view.sha256 == ("bb" * 32,) and view.block == 1005


def test_commitment_limits_of_the_pallet():
    member = throwaway_keypair()
    chain = _chain_with(member)
    permit = permit_for(chain, ACTION_SET_COMMITMENT)
    four = {"fields": [sha256_field(DIGEST)] * 4}
    with pytest.raises(FakeChainError) as too_many:
        chain.send_commitment(netuid=NETUID, info=four, signer=member, permit=permit)
    assert too_many.value.name == "TooManyFieldsInCommitmentInfo"
    failed = {"fields": [{"TimelockRevealFailed": {"encrypted": "0x01", "reveal_round": 1}}]}
    with pytest.raises(FakeChainError) as not_allowed:
        chain.send_commitment(netuid=NETUID, info=failed, signer=member, permit=permit)
    assert not_allowed.value.name == "TimelockRevealFailedNotAllowed"
    # 3100 bytes per epoch: three payloads of 1000 fit, the fourth does not
    big = {"fields": [timelocked_field(b"y" * 1000, 50)]}
    for _ in range(3):
        chain.send_commitment(netuid=NETUID, info=big, signer=member, permit=permit)
    with pytest.raises(FakeChainError) as full:
        chain.send_commitment(netuid=NETUID, info=big, signer=member, permit=permit)
    assert full.value.name == "SpaceLimitExceeded"
    chain.advance(chain.tempo)  # a new epoch: the space is free again
    assert chain.send_commitment(netuid=NETUID, info=big, signer=member, permit=permit)["success"]


def test_reveal_moves_the_plaintext_and_keeps_the_other_fields():
    member = throwaway_keypair()
    chain = _chain_with(member)
    permit = permit_for(chain, ACTION_SET_COMMITMENT)
    sealed = b"sealed-bytes"
    chain.note_plaintext(sealed, b"ROA1|P17:Y")
    info = {"fields": [timelocked_field(sealed, 500), sha256_field(DIGEST)]}
    chain.send_commitment(netuid=NETUID, info=info, signer=member, permit=permit)
    assert chain.reveal(499) == 0
    assert chain.revealed(NETUID, member.ss58_address) == []
    chain.advance(3)
    assert chain.reveal(500) == 1
    revealed = chain.revealed(NETUID, member.ss58_address)
    assert [(item.block, item.data) for item in revealed] == [(1003, b"ROA1|P17:Y")]
    view = chain.commitment(NETUID, member.ss58_address)
    assert view.timelocked == () and view.sha256 == (DIGEST,)


def test_reveal_of_an_unknown_payload_is_kept_as_failed():
    member = throwaway_keypair()
    chain = _chain_with(member)
    permit = permit_for(chain, ACTION_SET_COMMITMENT)
    info = {"fields": [timelocked_field(b"garbage", 500)]}
    chain.send_commitment(netuid=NETUID, info=info, signer=member, permit=permit)
    assert chain.reveal(500) == 0
    view = chain.commitment(NETUID, member.ss58_address)
    assert view.failed_rounds == (500,) and view.timelocked == ()
    assert chain.revealed(NETUID, member.ss58_address) == []


def test_only_the_last_ten_reveals_are_kept():
    member = throwaway_keypair()
    chain = _chain_with(member)
    permit = permit_for(chain, ACTION_SET_COMMITMENT)
    for number in range(12):
        sealed = f"sealed-{number}".encode()
        chain.note_plaintext(sealed, f"plain-{number}".encode())
        chain.send_commitment(netuid=NETUID, info={"fields": [timelocked_field(sealed, 10 + number)]},
                              signer=member, permit=permit)
        chain.advance(chain.tempo)
        chain.reveal(10 + number)
    kept = chain.revealed(NETUID, member.ss58_address)
    assert len(kept) == 10 and kept[0].data == b"plain-2" and kept[-1].data == b"plain-11"


def test_a_removed_uid_loses_its_slot_and_cannot_commit():
    member = throwaway_keypair()
    chain = _chain_with(member)
    permit = permit_for(chain, ACTION_SET_COMMITMENT)
    info = {"fields": [sha256_field(DIGEST)]}
    chain.send_commitment(netuid=NETUID, info=info, signer=member, permit=permit)
    assert chain.remove(0) == member.ss58_address
    assert chain.commitment(NETUID, member.ss58_address) is None
    with pytest.raises(FakeChainError):
        chain.send_commitment(netuid=NETUID, info=info, signer=member, permit=permit)


def test_weights_pass_through_the_sdk_normalize_and_need_registration():
    validator, miner = throwaway_keypair(), throwaway_keypair()
    chain = _chain_with(validator, miner)
    plan = chain.plan_weights(netuid=NETUID, uids=[0, 1, 2], units=[65535, 16, 1],
                              version_key=3, signer=validator, proxy_for=None)
    assert plan["ok"] and plan["chain_uids"] == [0, 1, 2] and plan["chain_values"] == [65535, 16, 1]
    assert plan["call"]["function"] == "commit_timelocked_mechanism_weights"
    stranger = throwaway_keypair()
    refused = chain.plan_weights(netuid=NETUID, uids=[0], units=[65535], version_key=0,
                                 signer=stranger, proxy_for=None)
    assert not refused["ok"] and refused["violations"][0].startswith("NotRegistered")


def test_weights_without_commit_reveal_use_the_plain_call():
    validator = throwaway_keypair()
    chain = _chain_with(validator)
    chain.commit_reveal = False
    plan = chain.plan_weights(netuid=NETUID, uids=[0], units=[65535], version_key=0,
                              signer=validator, proxy_for=None)
    assert plan["call"]["function"] == "set_mechanism_weights" and plan["commit_reveal"] is False


def test_weights_proxy_rate_limit_and_delay():
    validator, operator = throwaway_keypair(), throwaway_keypair()
    chain = _chain_with(validator)
    permit = permit_for(chain, ACTION_SET_WEIGHTS)
    call = dict(netuid=NETUID, uids=[0], units=[65535], version_key=0, signer=operator,
                proxy_for=validator.ss58_address)
    with pytest.raises(FakeChainError) as no_proxy:
        chain.send_weights(**call, permit=permit)
    assert no_proxy.value.name == "NotProxy"
    chain.grant_weights_proxy(validator.ss58_address, operator.ss58_address)
    with pytest.raises(DryRunOnly):
        chain.send_weights(**call, permit=None)
    result = chain.send_weights(**call, permit=permit)
    assert result["success"] and result["effective_block"] == chain.block + chain.tempo
    with pytest.raises(FakeChainError) as limited:
        chain.send_weights(**call, permit=permit)
    assert limited.value.name == "RateLimited"
    chain.advance(chain.rate_limit_blocks)
    assert chain.send_weights(**call, permit=permit)["success"]
    chain.revoke_weights_proxy(validator.ss58_address, operator.ss58_address)
    chain.advance(chain.rate_limit_blocks)
    with pytest.raises(FakeChainError):
        chain.send_weights(**call, permit=permit)
    assert len(chain.weight_calls) == 2


def test_a_public_address_can_plan_and_cannot_send():
    validator = throwaway_keypair()
    chain = _chain_with(validator)
    public = PublicSigner(validator.ss58_address)
    call = dict(netuid=NETUID, uids=[0], units=[65535], version_key=0, signer=public,
                proxy_for=None)
    assert chain.plan_weights(**call)["ok"]
    with pytest.raises(GuardError):
        chain.send_weights(**call, permit=permit_for(chain, ACTION_SET_WEIGHTS))
    assert chain.weight_calls == []


def test_wrong_netuid_is_refused():
    chain = FakeChain(netuid=NETUID)
    with pytest.raises(FakeChainError):
        chain.uid_hotkeys(NETUID + 1)


# ------------------------------------------------- the SDK wrapper's guard ----


class _ExplodingClient:
    """A client that fails the test if anything touches it."""

    def __getattr__(self, name):
        raise AssertionError(f"the chain client was used ({name}) without a permit")


def test_bittensor_backend_refuses_to_send_without_a_permit():
    backend = BittensorBackend(Settings(netuid=NETUID), client=_ExplodingClient())
    signer = PublicSigner(throwaway_keypair().ss58_address)
    with pytest.raises(DryRunOnly):
        backend.send_weights(netuid=NETUID, uids=[0], units=[65535], version_key=0,
                             signer=signer, proxy_for=None, permit=None)
    with pytest.raises(DryRunOnly):
        backend.send_commitment(netuid=NETUID, info={"fields": [sha256_field(DIGEST)]},
                                signer=signer, permit=None)
