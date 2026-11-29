"""Ordering, first valid link, refusals and the hash chain of the Introduction register."""

import copy

import pytest

from roa.introduction.errors import IntroError
from roa.introduction.register import IntroductionRegister

from _intro_util import TestKey, TestVerifier
from _intro_world import World


def code_of(fn, *a, **k):
    with pytest.raises(IntroError) as info:
        fn(*a, **k)
    return info.value.code


def bound_world():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=100)
    w.register_on_chain(n, block=200)
    binding = w.bind(w.accept(n, card), block=300)
    return w, a, n, card, binding


# ---- happy path and ordering -----------------------------------------------------------
def test_card_before_registration_then_dual_consent_binds():
    w, a, n, card, b = bound_world()
    assert (b.introducer, b.newcomer_hotkey) == (a.address, n.address)
    assert b.lodge_block == 100 < b.registration_block == 200 <= b.bound_block == 300
    assert w.register.pending_cards() == []
    assert [e.kind for e in w.register.entries()] == ["lodge", "bind"]
    w.register.verify()


def test_late_card_refused_at_lodge_when_newcomer_already_registered():
    w = World()
    a, n = w.citizen(), TestKey()
    w.register_on_chain(n, block=50)
    assert code_of(w.lodge, w.card(a, n.address), 60) == "late-card"


def test_late_card_refused_at_lodge_when_newcomer_was_ever_registered():
    w = World()
    a, n = w.citizen(), TestKey()
    w.pruned(n.address)  # deregistered earlier: on member history, not on the list
    assert code_of(w.lodge, w.card(a, n.address), 60) == "late-card"


def test_late_card_refused_at_bind_when_lodged_at_or_after_registration_block():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=200)  # the Clerk's member list had not yet seen the registration
    w.register_on_chain(n, block=200)  # BlockAtRegistration == lodge block: not strictly before
    assert code_of(w.bind, w.accept(n, card), 250) == "late-card"


def test_acceptance_after_deadline_refused():
    w = World(accept_deadline_blocks=100)
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=10)
    w.register_on_chain(n, block=20)
    assert code_of(w.bind, w.accept(n, card), 121) == "too-late-after-registration"


def test_acceptance_before_registration_refused():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=10)
    assert code_of(w.bind, w.accept(n, card, coldkey="ed25519:" + "2" * 64), 20) == "not-registered"


# ---- self-introduction -------------------------------------------------------------------
def test_self_introduction_newcomer_is_introducer_or_its_coldkey():
    w = World()
    a = w.citizen()
    assert code_of(w.lodge, w.card(a, a.address), 1) == "self-introduction"
    assert code_of(w.lodge, w.card(a, w.coldkey_of(a)), 1) == "self-introduction"


def test_self_introduction_same_coldkey_refused_at_bind():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=10)
    w.register_on_chain(n, block=20, coldkey=w.coldkey_of(a))
    assert code_of(w.bind, w.accept(n, card), 30) == "self-introduction"


def test_self_introduction_same_operator_group_refused_at_bind():
    w = World()
    a, n = w.citizen(group="op-x"), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=10)
    w.register_on_chain(n, block=20, group="op-x")
    assert code_of(w.bind, w.accept(n, card), 30) == "self-introduction"


# ---- duplicates, pending slots, first valid link -----------------------------------------
def test_duplicate_card_and_duplicate_pair_refused():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, block=10)
    assert code_of(w.lodge, card, 11) == "duplicate"
    assert code_of(w.lodge, w.card(a, n.address), 12) == "duplicate"  # new card id, same pair


def test_pending_slots_bounded_and_freed_by_cancel_and_expiry():
    w = World(max_pending_per_controller=2, card_max_blocks=1000)
    a = w.citizen()
    c1, c2 = w.card(a, TestKey().address), w.card(a, TestKey().address)
    w.lodge(c1, 10)
    w.lodge(c2, 11)
    assert code_of(w.lodge, w.card(a, TestKey().address), 12) == "pending-limit"
    w.file_cancel(w.cancel(a, c1), 13)
    w.lodge(w.card(a, TestKey().address), 14)  # slot freed by cancel
    assert code_of(w.lodge, w.card(a, TestKey().address), 15) == "pending-limit"
    w.lodge(w.card(a, TestKey().address), 1012)  # c2 (block 11) expired at > 1011: slot freed
    kinds = [e.kind for e in w.register.entries()]
    assert kinds.count("expire") == 1 and kinds.count("cancel") == 1
    w.register.verify()


def test_only_introducer_may_cancel():
    w = World()
    a, b = w.citizen(), w.citizen()
    card = w.card(a, TestKey().address)
    w.lodge(card, 10)
    assert code_of(w.file_cancel, w.cancel(b, card), 11) == "signer-mismatch"


def test_expired_card_cannot_bind():
    w = World(card_max_blocks=50)
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.register_on_chain(n, 20)
    assert code_of(w.bind, w.accept(n, card), 61) == "card-expired"


def test_first_valid_link_wins_and_other_cards_superseded():
    w = World()
    a, b, n = w.citizen(), w.citizen(), TestKey()
    card_a, card_b = w.card(a, n.address), w.card(b, n.address)
    w.lodge(card_a, 10)
    w.lodge(card_b, 11)
    w.register_on_chain(n, 20)
    won = w.bind(w.accept(n, card_b), 30)
    assert won.introducer == b.address
    assert code_of(w.bind, w.accept(n, card_a), 31) == "already-bound"
    assert [e.kind for e in w.register.entries()] == ["lodge", "lodge", "bind", "superseded"]
    assert w.register.pending_cards() == []


def test_newcomer_cluster_bound_once_second_hotkey_same_coldkey_refused():
    w, a, n, card, b = bound_world()
    c = w.citizen()
    n2 = TestKey()
    card2 = w.card(c, n2.address)
    w.lodge(card2, 400)
    w.register_on_chain(n2, 500, coldkey=b.newcomer_coldkey)  # same controller, new hotkey
    assert code_of(w.bind, w.accept(n2, card2), 600) == "already-bound"


def test_acceptance_from_other_hotkey_than_card_audience_refused():
    w = World()
    a, n, other = w.citizen(), TestKey(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.register_on_chain(other, 20)
    assert code_of(w.bind, w.accept(other, card), 30) == "card-audience"


def test_acceptance_signed_by_wrong_key_refused():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.register_on_chain(n, 20)
    assert code_of(w.bind, w.accept(n, card, signer=a), 30) == "signer-mismatch"


def test_introducer_must_still_be_citizen_at_bind():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.members.remove(a.address)  # the introducer left the member list after lodging
    w.register_on_chain(n, 20)
    assert code_of(w.bind, w.accept(n, card), 30) == "introducer-not-citizen"


def test_introducer_coldkey_must_match_member_list():
    w = World()
    a = w.citizen()
    env = w.card(a, TestKey().address, introducer_coldkey="ed25519:" + "4" * 64)
    assert code_of(w.lodge, env, 1) == "introducer-coldkey-mismatch"


# ---- never transferable --------------------------------------------------------------------
def test_transfer_method_always_refused():
    w, a, n, card, b = bound_world()
    c = w.citizen()
    assert code_of(w.register.transfer, b.binding_id, c.address) == "not-transferable"


def test_acceptance_naming_other_introducer_refused():
    w = World()
    a, c, n = w.citizen(), w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.register_on_chain(n, 20)
    assert code_of(w.bind, w.accept(n, card, introducer=c.address), 30) == "not-transferable"


def test_rebinding_bound_newcomer_to_new_introducer_refused():
    w, a, n, card, b = bound_world()
    c = w.citizen()
    # the newcomer is registered now, so no new card can even be lodged for it
    assert code_of(w.lodge, w.card(c, n.address), 400) == "late-card"


def test_injected_transfer_entry_refused_on_load():
    w, *_ = bound_world()
    data = w.register.to_dict()
    from roa.introduction.register import _entry_hash
    prev = data["entries"][-1]["hash"]
    fake = {"seq": 2, "kind": "transfer", "day": "2026-11-21", "block": 301,
            "data": {"binding_id": "x", "to": "y"}, "prev": prev}
    fake["hash"] = _entry_hash(2, "transfer", "2026-11-21", 301, fake["data"], prev)
    data["entries"].append(fake)
    assert code_of(w.load, data) == "not-transferable"


def _rehash_from(data, start):
    from roa.introduction.register import _entry_hash
    prev = data["entries"][start - 1]["hash"] if start else "0" * 64
    for e in data["entries"][start:]:
        e["prev"] = prev
        e["hash"] = _entry_hash(e["seq"], e["kind"], e["day"], e["block"], e["data"], prev)
        prev = e["hash"]


def test_replay_refuses_forged_late_binding_even_with_valid_hashes():
    # A second party replaying the files enforces lodge block < registration block itself.
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][1]["data"]["registration_block"] = 100  # == lodge block
    w.reattest(data["entries"], 1)
    assert code_of(w.load, data) == "late-card"


def test_replay_refuses_forged_cluster_in_bind_entry():
    w, a, n, card, b = bound_world()
    c, n2 = w.citizen(), TestKey()
    card2 = w.card(c, n2.address)
    w.lodge(card2, 400)
    w.register_on_chain(n2, 500)  # different coldkey: binds legally
    w.bind(w.accept(n2, card2), 600)
    data = w.register.to_dict()
    data["entries"][-1]["data"]["newcomer_coldkey"] = b.newcomer_coldkey  # forge: same cluster
    w.reattest(data["entries"], len(data["entries"]) - 1)
    # the signed acceptance inside still names the true coldkey: the forged entry is caught
    assert code_of(w.load, data) == "newcomer-coldkey-mismatch"


# ---- hash chain --------------------------------------------------------------------------
def test_round_trip_and_tamper_detection():
    w, *_ = bound_world()
    data = w.register.to_dict()
    again = w.load(copy.deepcopy(data))
    assert again.head_hash() == w.register.head_hash()
    assert [b.binding_id for b in again.bindings()] == [b.binding_id for b in w.register.bindings()]

    tampered = copy.deepcopy(data)
    tampered["entries"][0]["data"]["introducer"] = "ed25519:" + "5" * 64
    with pytest.raises(IntroError):
        w.load(tampered)

    reordered = copy.deepcopy(data)
    reordered["entries"].reverse()
    with pytest.raises(IntroError):
        w.load(reordered)

    dropped = copy.deepcopy(data)
    del dropped["entries"][0]
    with pytest.raises(IntroError):
        w.load(dropped)


def test_blocks_never_go_backwards():
    w = World()
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 100)
    assert code_of(w.lodge, w.card(a, TestKey().address), 99) == "block-order"
