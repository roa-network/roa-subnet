"""The demo accounts: derived from the chain's public development account, in memory only."""

from __future__ import annotations

from bittensor.sp_core import Keypair

from roa.common.keys import is_valid_ss58


def test_the_binding_derives_keys_from_the_public_development_account():
    alice = Keypair.create_from_uri("//Alice")
    assert is_valid_ss58(alice.ss58_address)
    again = Keypair.create_from_uri("//Alice")
    assert again.ss58_address == alice.ss58_address  # the same public account every time
    owner = Keypair.create_from_uri("//Alice//roa-demo//owner")
    citizen = Keypair.create_from_uri("//Alice//roa-demo//citizen//1")
    assert len({alice.ss58_address, owner.ss58_address, citizen.ss58_address}) == 3
    print("ALICE", alice.ss58_address, "crypto_type", alice.crypto_type)
