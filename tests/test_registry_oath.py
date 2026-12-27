"""Tests for roa.registry.oath: the Oath hash, the slot hash chain, the Oath check."""

import pytest

from core_helpers import DOCS, NETUID, digest, document_set, new_world, oath_form, swear
from roa.registry.forms import build_f02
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
    # v4 Annex B names no hash in the text (it is on the status page): the v4 hash is the same
    # for every Constitution. v3 embedded the hash, so its hash differs per Constitution.
    assert oath_hash(CONSTITUTION) == oath_hash(digest("another constitution"))
    assert oath_hash(CONSTITUTION, version="v3") != oath_hash(digest("another constitution"), version="v3")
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


def test_oath_for_another_constitution_same_v4_text_and_v3_differs():
    # The v4 Oath text names no hash (the hash is on the status page): an F-02 for another
    # constitution is the same text, so it is not refused by the text check. The v3 text
    # embedded the hash and differs for another constitution.
    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    old = document_set("constitution v0", "0.9")
    swear(chain, key, old)
    form = oath_form(chain, key, 5, old)
    verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)  # v4 text: same for both
    assert build_f02(old.constitution.sha256, version="v3") != build_f02(CONSTITUTION, version="v3")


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
    # without links the Oath is now found in the blocks (the slot shows the ballot).
    found = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    assert found.proven_by == "blocks"
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain,
                        links=[link])
    assert check.proven_by == "chain" and check.links == 1
    wrong = SlotLink(KIND_BALLOT, digest("another ballot"))
    # wrong links never prove the Oath by links; the Oath itself is still in the blocks
    fallback = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain,
                           links=[wrong])
    assert fallback.proven_by == "blocks"


# ----------------------------------------------------------------------------
# The published Oath record (Constitution 3.2: the signature entered in the public record)
# ----------------------------------------------------------------------------


def test_v4_oath_hash_is_a_fixed_value():
    # v4 Annex B names no hash in the text, so the v4 Oath hash is the same for every Constitution.
    assert oath_hash(CONSTITUTION) == "fbb399e7f133d762871cf4b0b05d8475364cf8ba49aa3846e427c0b9b2eeec86"
    assert oath_hash(digest("another constitution")) == "fbb399e7f133d762871cf4b0b05d8475364cf8ba49aa3846e427c0b9b2eeec86"


def test_published_oath_record_shape_and_hash():
    from roa.registry.oath import published_oath_record

    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    record = published_oath_record(form, check, netuid=NETUID)
    assert record["format"] == "ROA-FORM/1" and record["form"] == "F-02"
    assert record["hotkey"] == key.ss58_address and record["uid"] == 5
    assert record["text_sha256"] == form.sha256
    assert record["oath_sha256"] == oath_hash(CONSTITUTION)
    assert record["constitution_sha256"] == CONSTITUTION
    assert record["signature"] == form.signatures[0].signature
    assert record["block"] == form.signatures[0].block


def test_verify_published_oath_accepts_the_record_with_and_without_chain():
    from roa.registry.oath import published_oath_record, verify_published_oath

    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    record = published_oath_record(form, check, netuid=NETUID)
    verify_published_oath(record, netuid=NETUID, constitution_in_force=CONSTITUTION)
    verify_published_oath(record, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain,
                          hotkey_of_uid=lambda uid: key.ss58_address if uid == 5 else None)


def test_verify_published_oath_refuses_a_changed_text_or_other_constitution_or_hotkey():
    from roa.registry.oath import published_oath_record, verify_published_oath

    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    record = published_oath_record(form, check, netuid=NETUID)

    changed = dict(record, text_sha256=digest("changed text"))
    with pytest.raises(FormError):
        verify_published_oath(changed, netuid=NETUID, constitution_in_force=CONSTITUTION)
    other = dict(record, constitution_sha256=digest("another constitution"))
    with pytest.raises(FormError):
        verify_published_oath(other, netuid=NETUID, constitution_in_force=CONSTITUTION)
    other_key = dict(record, hotkey=throwaway_keypair().ss58_address)
    with pytest.raises(FormError):
        verify_published_oath(other_key, netuid=NETUID, constitution_in_force=CONSTITUTION)
    missing = {k: v for k, v in record.items() if k != "signature"}
    with pytest.raises(FormError):
        verify_published_oath(missing, netuid=NETUID, constitution_in_force=CONSTITUTION)


def test_verify_published_oath_chain_path_checks_the_commitment_block():
    from roa.registry.oath import published_oath_record, verify_published_oath

    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    record = published_oath_record(form, check, netuid=NETUID)
    verify_published_oath(record, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    # a record naming a block that is not where the commitment was found is refused
    wrong_block = dict(record, commitment_block=(record["commitment_block"] or 0) + 1)
    with pytest.raises(FormError):
        verify_published_oath(wrong_block, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    # no commitment block named -> refused on the chain path
    no_block = {k: v for k, v in record.items() if k != "commitment_block"}
    with pytest.raises(FormError):
        verify_published_oath(no_block, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)


def test_oaths_document_carries_the_published_records_sorted_by_uid():
    from roa.registry.oath import OATHS_SCHEMA, oaths_document, published_oath_record

    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    record = published_oath_record(form, check, netuid=NETUID)
    other = dict(record, uid=2, hotkey=throwaway_keypair().ss58_address)
    document = oaths_document([record, other], netuid=NETUID, day="2026-12-27")
    assert document["schema"] == OATHS_SCHEMA
    assert document["netuid"] == NETUID and document["day"] == "2026-12-27"
    assert [row["uid"] for row in document["oaths"]] == [2, 5]
    assert oaths_document([], netuid=NETUID, day="2026-12-27")["oaths"] == []
    with pytest.raises(FormError):
        oaths_document([dict(record, netuid=NETUID + 1)], netuid=NETUID, day="2026-12-27")
    with pytest.raises(FormError):
        oaths_document([dict(record, form="F-01-A")], netuid=NETUID, day="2026-12-27")


def test_oaths_document_refuses_bad_inputs():
    from roa.registry.oath import oaths_document, published_oath_record

    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    record = published_oath_record(form, check, netuid=NETUID)
    day = "2026-12-27"
    # day must be a real YYYY-MM-DD calendar day
    for bad_day in ("not-a-date", "  ", "2026-13-01", "2026-02-30", "20261227"):
        with pytest.raises(FormError):
            oaths_document([record], netuid=NETUID, day=bad_day)
    # netuid must be a whole number, not a bool
    with pytest.raises(FormError):
        oaths_document([record], netuid=True, day=day)
    # the record must be an object, and carry the F-02 fields
    with pytest.raises(FormError):
        oaths_document(["not a record"], netuid=NETUID, day=day)
    with pytest.raises(FormError):
        oaths_document([dict(record, format="ROA-SIGNED/1")], netuid=NETUID, day=day)
    with pytest.raises(FormError):
        oaths_document([dict(record, netuid=float(NETUID))], netuid=NETUID, day=day)
    with pytest.raises(FormError):
        oaths_document([dict(record, uid=None)], netuid=NETUID, day=day)
    with pytest.raises(FormError):
        oaths_document([dict(record, hotkey="")], netuid=NETUID, day=day)
    # the same record twice is refused (not silently listed twice)
    with pytest.raises(FormError):
        oaths_document([record, record], netuid=NETUID, day=day)
    # equal uids sort by hotkey
    a = dict(record, uid=5, hotkey="5" + "A" * 47)
    b = dict(record, uid=5, hotkey="5" + "B" * 47)
    document = oaths_document([b, a], netuid=NETUID, day=day)
    assert [row["hotkey"] for row in document["oaths"]] == [a["hotkey"], b["hotkey"]]


def test_verify_published_oath_can_check_an_old_constitution_record_when_asked():
    # audit D1-6: a historical record (v3 text, its own Constitution) is checked with
    # require_current=False; the default still refuses it as not current.
    from core_helpers import signed
    from roa.registry.forms import build_f02, oath_lines
    from roa.registry.oath import oath_hash, published_oath_record, verify_published_oath

    chain, _ = new_world()
    key = throwaway_keypair()
    chain.register(5, key.ss58_address)
    swear(chain, key)
    form = oath_form(chain, key, 5)
    check = verify_oath(form, netuid=NETUID, constitution_in_force=CONSTITUTION, chain=chain)
    record = published_oath_record(form, check, netuid=NETUID)
    old_constitution = digest("an older constitution")
    old_text = build_f02(old_constitution, version="v3")
    old_form = signed(old_text, key, "F-02", 5, chain)
    old_block = old_form.signatures[0]
    old = dict(record, constitution_sha256=old_constitution,
               text_sha256=sha256_hex(old_text.encode("utf-8")),
               oath_sha256=oath_hash(old_constitution, version="v3"),
               signature=old_block.signature, time=old_block.time,
               key_type=old_block.key_type)
    # default: refused as not current
    with pytest.raises(FormError):
        verify_published_oath(old, netuid=NETUID, constitution_in_force=CONSTITUTION)
    # require_current=False rebuilds the v3 text from the named Constitution and verifies the signature
    verify_published_oath(old, netuid=NETUID, constitution_in_force=CONSTITUTION, require_current=False)
    # a tampered historical record is still refused
    with pytest.raises(FormError):
        verify_published_oath(dict(old, text_sha256=digest("changed")), netuid=NETUID,
                              constitution_in_force=CONSTITUTION, require_current=False)
