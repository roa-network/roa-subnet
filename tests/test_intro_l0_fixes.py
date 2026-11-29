"""Regression tests for the review findings of 2026-11-21 (Introduction L0 fix round)."""

import copy
import json

import pytest

from roa.introduction.chain import ChainRead
from roa.introduction.envelope import DOMAIN_INTRO_ACCEPT, seal
from roa.introduction.errors import IntroError
from roa.introduction.params import IntroParams
from roa.introduction.records import build_acceptance
from roa.introduction.register import GENESIS_PREV, IntroductionRegister, _entry_hash, binding_id_of

from _intro_util import TestKey, TestVerifier
from _intro_world import DAY, World


def code_of(fn, *a, **k):
    with pytest.raises(IntroError) as info:
        fn(*a, **k)
    return info.value.code


def load(data):
    # test helper: the operator params equal the file params here (pinning: test_intro_l0_fix3.py)
    return IntroductionRegister.from_dict(data, TestVerifier(), params=IntroParams.from_dict(data["params"]))


def rehash_from(data, start):
    prev = data["entries"][start - 1]["hash"] if start else GENESIS_PREV
    for e in data["entries"][start:]:
        e["prev"] = prev
        e["hash"] = _entry_hash(e["seq"], e["kind"], e["day"], e["block"], e["data"], prev)
        prev = e["hash"]


def flip(sig):
    return sig[:-2] + ("00" if sig[-2:] != "00" else "11")


def bound_world():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200)
    b = w.bind(w.accept(n, card), 300)
    return w, a, n, card, b


# ---- (1) reload / replay re-verifies both signatures, cancel, expiry, supersede -----------
@pytest.mark.parametrize("which", ["card", "acceptance"])
def test_forged_signature_in_bind_entry_refused_on_reload(which):
    w, *_ = bound_world()
    data = w.register.to_dict()
    env = data["entries"][1]["data"][which]
    env["signature"] = flip(env["signature"])
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "bad-signature"


def test_unsigned_bind_entry_refused_on_reload():
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][1]["data"]["acceptance"]["signature"] = "not-a-signature"
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "bad-signature"


def test_key_type_metadata_must_match():
    w = World()
    a = w.citizen()
    env = w.card(a, TestKey().address)
    env["key_type"] = "sr25519"  # the member list says ed25519
    assert code_of(w.lodge, env, 1) == "bad-signature"


def test_validly_signed_self_introduction_refused_on_replay():
    # a writer swaps in a genuine acceptance that names the introducer's own coldkey
    w, a, n, card, b = bound_world()
    data = w.register.to_dict()
    bind = data["entries"][1]["data"]
    rec = build_acceptance(w.params, newcomer_hotkey=n.address, newcomer_coldkey=b.introducer_coldkey,
                           introducer=a.address, card_sha256=card["payload_sha256"], accepted_utc="2026-11-21T12:00:00Z")
    acc = seal(rec, DOMAIN_INTRO_ACCEPT, signer=n.address, key_type="ed25519", sign=n.sign).to_dict()
    bind.update(acceptance=acc, newcomer_coldkey=b.introducer_coldkey,
                binding_id=binding_id_of(card["payload_sha256"], acc["payload_sha256"]))
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "self-introduction"


def test_forged_introducer_coldkey_in_bind_entry_refused():
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][1]["data"]["introducer_coldkey"] = "ed25519:" + "7" * 64
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "introducer-coldkey-mismatch"


def test_signed_cancel_kept_and_reverified_on_reload():
    w = World()
    a = w.citizen()
    card = w.card(a, TestKey().address)
    w.lodge(card, 10)
    w.file_cancel(w.cancel(a, card), 11)
    data = w.register.to_dict()
    assert data["entries"][1]["data"]["cancel"]["domain"] == "ROA-INTRO-CANCEL/1"
    load(copy.deepcopy(data)).verify()
    forged = copy.deepcopy(data)
    forged["entries"][1]["data"]["cancel"]["signature"] = flip(forged["entries"][1]["data"]["cancel"]["signature"])
    w.reattest(forged["entries"], 1)
    assert code_of(load, forged) == "bad-signature"
    unsigned = copy.deepcopy(data)
    unsigned["entries"][1]["data"] = {"card_sha256": card["payload_sha256"]}  # the old, unsigned form
    w.reattest(unsigned["entries"], 1)
    assert code_of(load, unsigned) == "bad-schema"


def test_cancel_signed_by_another_citizen_refused_on_reload():
    w = World()
    a, b = w.citizen(), w.citizen()
    card = w.card(a, TestKey().address)
    w.lodge(card, 10)
    w.file_cancel(w.cancel(a, card), 11)
    data = w.register.to_dict()
    data["entries"][1]["data"]["cancel"] = w.cancel(b, card)
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "signer-mismatch"


def test_early_expire_refused_on_reload():
    w = World(card_max_blocks=1000)
    a = w.citizen()
    card = w.card(a, TestKey().address)
    w.lodge(card, 10)
    data = w.register.to_dict()
    data["entries"].append({"seq": 1, "kind": "expire", "day": DAY, "block": 1010,  # due only at > 1010
                            "data": {"card_sha256": card["payload_sha256"]}, "prev": "", "hash": ""})
    data["pending_card_envelopes"] = {}
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "bad-schema"
    data["entries"][1]["block"] = 1011
    w.reattest(data["entries"], 1)
    load(data).verify()


def test_superseded_must_follow_its_binding_on_reload():
    w = World()
    a, b, n = w.citizen(), w.citizen(), TestKey()
    ca, cb = w.card(a, n.address), w.card(b, n.address)
    w.lodge(ca, 10)
    w.lodge(cb, 11)
    w.register_on_chain(n, 20)
    w.bind(w.accept(n, cb), 30)
    data = w.register.to_dict()
    assert [e["kind"] for e in data["entries"]] == ["lodge", "lodge", "bind", "superseded"]
    load(copy.deepcopy(data)).verify()
    # a superseded entry without its binding before it: refused
    lone = copy.deepcopy(data)
    sup = lone["entries"].pop()
    lone["entries"][2] = dict(sup, seq=2)
    lone["pending_card_envelopes"] = {cb["payload_sha256"]: cb}
    w.reattest(lone["entries"], 2)
    assert code_of(load, lone) == "bad-schema"  # no binding before it


def test_forged_pending_envelope_refused_on_reload():
    w = World()
    a = w.citizen()
    card = w.card(a, TestKey().address)
    w.lodge(card, 10)
    data = w.register.to_dict()
    env = data["pending_card_envelopes"][card["payload_sha256"]]
    env["signature"] = flip(env["signature"])
    assert code_of(load, data) == "bad-signature"


def test_verify_compares_the_whole_state():
    w, *_ = bound_world()
    w.register._pending["f" * 64] = {"introducer": "x", "controller": "y", "lodge_block": 1, "seq": 9}
    assert code_of(w.register.verify) == "bad-schema"


# ---- (2) an existing or pruned operator is not a newcomer --------------------------------
def test_member_history_required_fail_closed():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    assert code_of(w.register.lodge, card, chain=w.chain(10), members=w.members, member_history=None) == "history-missing"
    assert code_of(w.register.lodge, card, chain=w.chain(10), members=w.members, member_history=set()) == "history-missing"
    with pytest.raises(TypeError):
        w.register.lodge(card, chain=w.chain(10), members=w.members)  # no default
    w.lodge(card, 10)
    w.register_on_chain(n, 20)
    acc = w.accept(n, card)
    assert code_of(w.register.bind, acc, chain=w.chain(30), members=w.members, member_history=None) == "history-missing"
    assert w.register.pending_cards() == [card["payload_sha256"]]


def test_existing_citizen_cannot_bind_a_new_hotkey_under_its_coldkey():
    w = World()
    a = w.citizen()
    old = w.citizen()  # an un-introduced citizen since block 0
    n = TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200, coldkey=w.coldkey_of(old))
    assert code_of(w.bind, w.accept(n, card), 300) == "not-new-controller"


def test_existing_operator_group_cannot_bind_a_new_hotkey():
    w = World()
    a = w.citizen()
    w.citizen(group="op-old")
    n = TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200, group="op-old")
    assert code_of(w.bind, w.accept(n, card), 300) == "not-new-controller"


def test_pruned_operator_cannot_come_back_as_newcomer():
    w = World()
    a, n = w.citizen(), TestKey()
    gone_cold = "ed25519:" + "9" * 64
    w.pruned(TestKey().address, coldkey=gone_cold, first_block=5)  # left the list earlier
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200, coldkey=gone_cold)
    assert code_of(w.bind, w.accept(n, card), 300) == "not-new-controller"


def test_sibling_hotkey_registered_after_the_card_is_still_new():
    w = World()
    a, n, sib = w.citizen(), TestKey(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    cold = w.register_on_chain(sib, 150)
    w.register_on_chain(n, 200, coldkey=cold)
    assert w.bind(w.accept(n, card), 300).newcomer_coldkey == cold


def test_newcomer_coldkey_equal_to_card_introducer_coldkey_refused_after_swap():
    w = World()
    a, n = w.citizen(), TestKey()
    old_cold = w.coldkey_of(a)
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200, coldkey=old_cold)
    assert code_of(w.bind, w.accept(n, card), 300) == "self-introduction"


def test_introducer_coldkey_changed_since_card_refused():
    from _intro_util import FakeMember
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    m = w.members.get(a.address)
    w.members.add(FakeMember(m.uid, m.hotkey, "ed25519:" + "8" * 64, m.key_type, m.operator_group))
    w.register_on_chain(n, 200)
    assert code_of(w.bind, w.accept(n, card), 300) == "introducer-coldkey-mismatch"


# ---- (3) blocks come from the Clerk's chain read, never from the filer --------------------
def test_blocks_only_from_a_chain_read():
    w = World()
    a = w.citizen()
    card = w.card(a, TestKey().address)
    with pytest.raises(TypeError):
        w.register.lodge(card, day=DAY, block=10, members=w.members, member_history=w.history)
    assert code_of(w.register.lodge, card, chain={"block": 10, "day": DAY}, members=w.members,
                   member_history=w.history) == "chain-read-missing"
    with pytest.raises(IntroError):
        ChainRead(block=10, day="2026-02-30", registration_block_of=dict().get)


def test_registration_block_taken_from_chain_read():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200)
    acc = w.accept(n, card)
    # on the member list, but the Clerk's chain read has no registration block: refused
    assert code_of(w.register.bind, acc, chain=ChainRead(300, DAY, {}.get, uid_of=w.uid_of), members=w.members,
                   member_history=w.history) == "not-registered"
    b = w.register.bind(acc, chain=ChainRead(300, DAY, {n.address: 200}.get, uid_of=w.uid_of),
                        members=w.members, member_history=w.history)
    assert b.registration_block == 200
    assert w.register.entries()[-1].data["newcomer_uid"] == w.members.get(n.address).uid


# ---- (4) a rejected call changes nothing ---------------------------------------------------
def _state(w):
    return json.dumps(w.register.to_dict(), sort_keys=True)


def test_rejected_lodge_changes_nothing_even_when_cards_are_due():
    w = World(card_max_blocks=10)
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 1)
    before = _state(w)
    bad = w.card(a, TestKey().address)
    bad["signature"] = flip(bad["signature"])
    assert code_of(w.lodge, bad, 50) == "bad-signature"  # the first card is due at 50
    assert _state(w) == before
    assert code_of(w.lodge, w.card(a, a.address), 60) == "self-introduction"
    assert _state(w) == before
    w.lodge(w.card(a, TestKey().address), 50)  # a valid call expires then lodges
    assert [e.kind for e in w.register.entries()] == ["lodge", "expire", "lodge"]


def test_rejected_bind_on_expired_card_changes_nothing():
    w = World(card_max_blocks=50)
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.register_on_chain(n, 20)
    before = _state(w)
    assert code_of(w.bind, w.accept(n, card), 61) == "card-expired"
    assert _state(w) == before
    assert w.register.expire_due(chain=w.chain(61)) == [card["payload_sha256"]]
    assert code_of(w.bind, w.accept(n, card), 62) == "card-expired"


def test_rejected_call_with_backwards_block_changes_nothing():
    w = World(card_max_blocks=10)
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 100)
    before = _state(w)
    assert code_of(w.lodge, w.card(a, TestKey().address), 99) == "block-order"
    assert code_of(w.lodge, w.card(a, TestKey().address), 200, "2026-11-20") == "block-order"
    assert _state(w) == before


def test_failure_inside_commit_rolls_back(monkeypatch):
    w = World(card_max_blocks=10)
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 1)
    before = _state(w)
    real = IntroductionRegister._apply_lodge

    def boom(self, entry, data):
        raise IntroError("bad-schema", "injected")
    monkeypatch.setattr(IntroductionRegister, "_apply_lodge", boom)
    assert code_of(w.lodge, w.card(a, TestKey().address), 50) == "bad-schema"
    monkeypatch.setattr(IntroductionRegister, "_apply_lodge", real)
    assert _state(w) == before


# ---- (5) private duplicate check, weak card ids --------------------------------------------
@pytest.mark.parametrize("card_id", ["0" * 32, "01" * 16, "0123" * 8])
def test_weak_card_id_refused(card_id):
    w = World()
    a = w.citizen()
    with pytest.raises(IntroError) as info:
        w.card(a, TestKey().address, card_id=card_id)
    assert info.value.code == "weak-card-id"


def test_repeated_card_id_refused():
    w = World()
    a = w.citizen()
    cid = "0123456789abcdef0123456789abcdef"
    w.lodge(w.card(a, TestKey().address, card_id=cid), 10)
    assert code_of(w.lodge, w.card(a, TestKey().address, card_id=cid), 11) == "duplicate"


# ---- (7) pending cap per controller group --------------------------------------------------
def test_pending_cap_is_per_controller_not_per_hotkey():
    w = World(max_pending_per_controller=2)
    a1 = w.citizen()
    a2 = w.citizen(coldkey=w.coldkey_of(a1))  # same controller, second hotkey
    w.lodge(w.card(a1, TestKey().address), 10)
    w.lodge(w.card(a2, TestKey().address), 11)
    assert code_of(w.lodge, w.card(a2, TestKey().address), 12) == "pending-limit"
    g1, g2 = w.citizen(group="op-g"), w.citizen(group="op-g")
    w.lodge(w.card(g1, TestKey().address), 13)
    w.lodge(w.card(g2, TestKey().address), 14)
    assert code_of(w.lodge, w.card(g1, TestKey().address), 15) == "pending-limit"


def test_same_controller_cannot_double_card_one_newcomer():
    w = World()
    a1 = w.citizen()
    a2 = w.citizen(coldkey=w.coldkey_of(a1))
    n = TestKey()
    w.lodge(w.card(a1, n.address), 10)
    assert code_of(w.lodge, w.card(a2, n.address), 11) == "duplicate"


# ---- (9) detached outputs -------------------------------------------------------------------
def test_returned_records_are_detached():
    w, *_ = bound_world()
    head = w.register.head_hash()
    w.register.entries()[1].data["card"]["signature"] = "x"
    w.register.to_dict()["entries"][1]["data"]["registration_block"] = 1
    w.register.day_file(DAY, GENESIS_PREV)["entries"][1]["data"]["newcomer_coldkey"] = "x"
    w.register.public_register()["bindings"][0]["introducer"] = "x"
    assert w.register.head_hash() == head
    w.register.verify()


def test_input_envelope_mutation_after_filing_changes_nothing():
    w = World()
    a = w.citizen()
    card = w.card(a, TestKey().address)
    w.lodge(card, 10)
    card["signature"] = "x"
    w.register.verify()
    load(w.register.to_dict())


# ---- LOW: strict dates ------------------------------------------------------------------------
@pytest.mark.parametrize("day", ["2026-99-99", "2026-02-30", "abcd-ef-gh"])
def test_impossible_days_refused(day):
    w = World()
    with pytest.raises(IntroError):
        w.chain(1, day)


def test_impossible_utc_refused():
    from roa.introduction.records import build_card
    w = World()
    a = w.citizen()
    with pytest.raises(IntroError) as info:
        build_card(w.params, introducer=a.address, introducer_coldkey=w.coldkey_of(a),
                   newcomer_hotkey=TestKey().address, card_id="0123456789abcdef0123456789abcdef",
                   created_utc="2026-13-40T25:61:61Z")
    assert info.value.code == "bad-schema"


def test_boundaries_deadline_and_expiry():
    w = World(accept_deadline_blocks=100, card_max_blocks=1000)
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.register_on_chain(n, 20)
    w.bind(w.accept(n, card), 120)  # exactly the deadline: allowed
    w2 = World(card_max_blocks=1000)
    a2, n2 = w2.citizen(), TestKey()
    card2 = w2.card(a2, n2.address)
    w2.lodge(card2, 10)
    w2.register_on_chain(n2, 1000)
    w2.bind(w2.accept(n2, card2), 1010)  # block == lodge + card_max: not yet expired
