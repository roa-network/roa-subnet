"""Tests for roa.registry.oath: the Oath hash, the slot hash chain, the Oath check."""

import pytest

from core_helpers import DOCS, NETUID, digest, document_set, new_world, oath_form, swear
from roa.common.canonical import sha256_hex
from roa.common.chain import ACTION_SET_COMMITMENT, sha256_field
from roa.common.testing import test_permit as permit_for
from roa.common.testing import throwaway_keypair
from roa.registry.forms import FormError
from roa.registry.oath import (
    KIND_ANCHOR,
    KIND_BALLOT,
    SlotLink,
    chain_reaches,
    next_head,
    oath_commitment_info,
    oath_hash,
    oath_text,
    verify_oath,
    walk_chain,
)

CONSTITUTION = DOCS.constitution.sha256


def test_oath_hash_is_sha256_of_the_six_lines():
    text = oath_text(CONSTITUTION)
    assert text.count("\n") == 5 and not text.endswith("\n")
    assert oath_hash(CONSTITUTION) == sha256_hex(text.encode("utf-8"))
    assert oath_hash(CONSTITUTION) != oath_hash(digest("another constitution"))
    assert oath_commitment_info(CONSTITUTION) == {
        "fields": [{"Sha256": "0x" + oath_hash(CONSTITUTION)}]
    }


def test_slot_chain_is_deterministic_and_order_sensitive():
    start = oath_hash(CONSTITUTION)
    a = SlotLink(KIND_BALLOT, digest("ballot week 1"))
    b = SlotLink(KIND_BALLOT, digest("ballot week 2"))
    assert next_head(start, a) == next_head(start, a)
    assert next_head(start, a) != next_head(start, b)
    assert next_head(start, a) != next_head(start, SlotLink(KIND_ANCHOR, a.payload_sha256))
    assert walk_chain(start, [a, b]) == next_head(next_head(start, a), b)
    assert walk_chain(start, [a, b]) != walk_chain(start, [b, a])
    assert walk_chain(start, []) == start
    assert chain_reaches(start, [a, b], walk_chain(start, [a, b]))
    assert not chain_reaches(start, [a], walk_chain(start, [a, b]))
    assert not chain_reaches("not-a-hash", [a], start)


def test_slot_link_checks_its_fields():
    with pytest.raises(ValueError):
        SlotLink("vote", digest("x"))
    with pytest.raises(ValueError):
        SlotLink(KIND_BALLOT, "abc")
    with pytest.raises(ValueError):
        next_head("abc", SlotLink(KIND_BALLOT, digest("x")))


def test_fresh_oath_is_proven_by_the_slot():
    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    check = verify_oath(oath_form(chain, key, 5), netuid=NETUID,
                        constitution_in_force=CONSTITUTION, chain=chain)
    assert check.hotkey == key.ss58_address and check.uid == 5
    assert check.proven_by == "slot" and check.oath_sha256 == oath_hash(CONSTITUTION)


def test_oath_without_commitment_or_with_another_hash_is_refused():
    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    form = oath_form(chain, key, 5)
    with pytest.raises(FormError, match="no commitment"):
        verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    chain.send_commitment(netuid=NETUID, info={"fields": [sha256_field(digest("something else"))]},
                          signer=key, permit=permit_for(chain, ACTION_SET_COMMITMENT))
    with pytest.raises(FormError, match="hash on the chain"):
        verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)


def test_oath_for_another_constitution_is_refused():
    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    old = document_set("constitution v0", "0.9")
    swear(chain, key, old)
    form = oath_form(chain, key, 5, old)
    with pytest.raises(FormError, match="word for word"):
        verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)


def test_oath_signed_by_a_key_the_chain_does_not_show_is_refused():
    chain, _ = new_world()
    key, impostor = throwaway_keypair(), throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, impostor, 5)
    with pytest.raises(FormError, match="another hotkey"):
        verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)


def test_oath_stays_provable_after_the_slot_was_replaced():
    """A ballot replaces the slot. The new slot carries the head of the chain, and the
    links lead from the Oath hash to that head."""
    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    link = SlotLink(KIND_BALLOT, digest("sealed ballot"))
    head = next_head(oath_hash(CONSTITUTION), link)
    chain.send_commitment(netuid=NETUID, info={"fields": [sha256_field(head)]}, signer=key,
                          permit=permit_for(chain, ACTION_SET_COMMITMENT))
    # an owner ruling item 5: without links the Oath is now found in the blocks (the slot shows the ballot).
    found = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    assert found.proven_by == "blocks"
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain,
                        links=[link])
    assert check.proven_by == "chain" and check.links == 1
    wrong = SlotLink(KIND_BALLOT, digest("another ballot"))
    # wrong links never prove the Oath by links; the Oath itself is still in the blocks (an owner ruling item 5)
    fallback = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain,
                           links=[wrong])
    assert fallback.proven_by == "blocks"
