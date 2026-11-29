"""Regression tests for fix round 2 (re-reviews of 2026-11-21: review K1/K3/N1, review N1/N2,
review H1 + MEDs, review N1). Throwaway in-memory keys only."""

import copy
import json

import pytest

from roa.common.canonical import hash_canonical
from roa.introduction.chain import ChainRead
from roa.introduction.envelope import DOMAIN_INTRO_CLERK, seal
from roa.introduction.errors import IntroError
from roa.introduction.params import IntroParams
from roa.introduction.register import GENESIS_PREV, IntroductionRegister, RegisterView, _entry_hash, clerk_body
from roa.introduction.report import check_day_file_chain, write_day_file

from _intro_util import FakeMember, TestKey, TestVerifier
from _intro_world import DAY, World

D1, D2, D3 = "2026-11-21", "2026-11-22", "2026-11-23"


def code_of(fn, *a, **k):
    with pytest.raises(IntroError) as info:
        fn(*a, **k)
    return info.value.code


def load(data):
    # test helper: the operator params equal the file params here (pinning: test_intro_l0_fix3.py)
    return IntroductionRegister.from_dict(data, TestVerifier(), params=IntroParams.from_dict(data["params"]))


def bound_world():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200)
    b = w.bind(w.accept(n, card), 300)
    return w, a, n, card, b


def rehash_only(entries, start):
    """A writer WITHOUT the Clerk key: re-chains hashes, keeps the old attestation."""
    prev = entries[start - 1]["hash"] if start else GENESIS_PREV
    for e in entries[start:]:
        e["prev"] = prev
        e["hash"] = _entry_hash(e["seq"], e["kind"], e["day"], e["block"], e["data"], prev)
        prev = e["hash"]


def day_file(entries, w, day, prev_sha):
    from roa.introduction.register import DAY_FILE_SCHEMA, KINDS
    body = {"schema": DAY_FILE_SCHEMA, "netuid": w.params.netuid, "network_genesis": w.params.network_genesis,
            "day": day, "params": w.params.to_dict(), "params_sha256": w.params.sha256,
            "rules_sha256": w.params.rules_sha256, "share_rate_bp": 0, "entries": entries,
            "counts": {k: sum(1 for e in entries if e["kind"] == k) for k in KINDS},
            "head": entries[-1]["hash"] if entries else prev_sha, "previous_sha256": prev_sha}
    # fix round 3: every day file carries the Clerk's checkpoint (here by the pinned Clerk,
    # so the entry-level refusal under test is the one that fires)
    from roa.introduction.envelope import DOMAIN_INTRO_CHECKPOINT
    from roa.introduction.register import checkpoint_body
    body["checkpoint"] = seal(checkpoint_body(w.params, body), DOMAIN_INTRO_CHECKPOINT, signer=w.clerk.address,
                              key_type="ed25519", sign=w.clerk.sign).to_dict()
    return {**body, "sha256": hash_canonical(body)}


# ---- (1) no unsigned field is trusted; phantom lodges refused ------------------------------
@pytest.mark.parametrize("field,value", [("introducer_group", "g-forged"), ("introducer_coldkey", "ed25519:" + "7" * 64),
                                         ("controller", "group:other"), ("introducer", "ed25519:" + "8" * 64)])
def test_tampered_lodge_field_refused_without_clerk_key(field, value):
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][0]["data"][field] = value
    rehash_only(data["entries"], 0)
    assert code_of(load, data) == "clerk-unsigned"


@pytest.mark.parametrize("field,value", [("newcomer_group", "g-forged"), ("introducer_group", "g-forged"),
                                         ("registration_block", 150), ("newcomer_uid", 999)])
def test_tampered_bind_field_refused_without_clerk_key(field, value):
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][1]["data"][field] = value
    rehash_only(data["entries"], 1)
    assert code_of(load, data) == "clerk-unsigned"


def test_entry_without_attestation_refused():
    w, *_ = bound_world()
    data = w.register.to_dict()
    del data["entries"][1]["data"]["clerk"]
    rehash_only(data["entries"], 1)
    assert code_of(load, data) == "clerk-unsigned"


def test_attestation_moved_to_another_place_refused():
    w = World()
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 10)
    w.lodge(w.card(a, TestKey().address), 11)
    data = w.register.to_dict()
    data["entries"][1]["data"]["clerk"] = data["entries"][0]["data"]["clerk"]  # replayed attestation
    rehash_only(data["entries"], 1)
    assert code_of(load, data) == "clerk-unsigned"


def test_phantom_lodge_refused_in_public_chain_check():
    # review P3 / review N1: an invented lodge entry, whole day-file set self-consistent
    w, a, *_ = bound_world()
    f1 = w.register.day_file(DAY, GENESIS_PREV)
    entries = copy.deepcopy(f1["entries"])
    phantom = {"seq": len(entries), "kind": "lodge", "day": DAY, "block": 300,
               "data": {"card_sha256": "e" * 64, "introducer": a.address, "introducer_coldkey": w.coldkey_of(a),
                        "introducer_group": "", "introducer_key_type": "ed25519",
                        "controller": "coldkey:" + w.coldkey_of(a)}, "prev": "", "hash": ""}
    entries.append(phantom)
    rehash_only(entries, len(entries) - 1)  # no attestation at all
    assert code_of(check_day_file_chain, [day_file(entries, w, DAY, GENESIS_PREV)], TestVerifier(), **w.pin(DAY, [day_file(entries, w, DAY, GENESIS_PREV)])) == "clerk-unsigned"
    # attested by some other key (not the Clerk pinned in the params): refused
    other = TestKey()
    w.reattest(entries, len(entries) - 1, clerk=other)
    assert code_of(check_day_file_chain, [day_file(entries, w, DAY, GENESIS_PREV)], TestVerifier(), **w.pin(DAY, [day_file(entries, w, DAY, GENESIS_PREV)])) == "signer-mismatch"
    # the same phantom in the private state file: refused as well (no card envelope either)
    data = w.register.to_dict()
    data["entries"].append(entries[-1])
    assert code_of(load, data) == "signer-mismatch"


def test_clerk_cannot_lodge_a_controller_not_derived_from_the_coldkey():
    # even a writer holding the Clerk key: the controller is recomputed, not trusted
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][0]["data"]["controller"] = "group:elsewhere"
    w.reattest(data["entries"], 0)
    assert code_of(load, data) == "bad-schema"


def test_clerk_cannot_move_a_lodged_card_to_another_coldkey():
    w, *_ = bound_world()
    data = w.register.to_dict()
    other = "ed25519:" + "9" * 64
    data["entries"][0]["data"].update(introducer_coldkey=other, controller="coldkey:" + other)
    data["entries"][1]["data"]["introducer_coldkey"] = other
    w.reattest(data["entries"], 0)
    assert code_of(load, data) == "introducer-coldkey-mismatch"  # the signed card names the true coldkey


def test_writes_need_the_pinned_clerk_signer():
    w = World()
    a = w.citizen()
    w.register = IntroductionRegister(w.params, TestVerifier())  # no Clerk signer
    assert code_of(w.lodge, w.card(a, TestKey().address), 10) == "clerk-signer-missing"
    w.register = IntroductionRegister(w.params, TestVerifier(), TestKey())  # a key that is not the Clerk
    assert code_of(w.lodge, w.card(a, TestKey().address), 10) == "clerk-signer-missing"
    assert w.register.entries() == []


# ---- (2) historical key types pinned ----------------------------------------------------------
def test_card_key_type_pinned_from_lodge_on_replay():
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][1]["data"]["card"]["key_type"] = "sr25519"
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "bad-signature"
    data = w.register.to_dict()
    data["entries"][0]["data"]["introducer_key_type"] = "sr25519"  # the Clerk records another type
    w.reattest(data["entries"], 0)
    assert code_of(load, data) == "bad-signature"


def test_acceptance_key_type_pinned_on_replay():
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][1]["data"]["newcomer_key_type"] = "sr25519"
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "bad-signature"


def test_cancel_key_type_pinned_and_age_checked_on_replay():
    w = World(card_max_blocks=1000)
    a = w.citizen()
    card = w.card(a, TestKey().address)
    w.lodge(card, 10)
    w.file_cancel(w.cancel(a, card), 11)
    data = w.register.to_dict()
    data["entries"][1]["data"]["cancel"]["key_type"] = "sr25519"
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "bad-signature"
    data = w.register.to_dict()
    data["entries"][1]["block"] = 2000  # a cancel after the card's life ended (review parity)
    w.reattest(data["entries"], 1)
    assert code_of(load, data) == "card-expired"


# ---- (3) day closure: no filing stranded after export ---------------------------------------
def test_day_file_only_after_the_day_ended(tmp_path):
    w = World()
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 10, D1)
    assert code_of(write_day_file, w.register, D1, tmp_path, chain=w.chain(11, D1), state_path=tmp_path / "state.json") == "day-open"
    assert list(tmp_path.iterdir()) == [] and w.register.sealed_through == ""
    write_day_file(w.register, D1, tmp_path, chain=w.chain(7300, D2), state_path=tmp_path / "state.json")
    assert code_of(w.lodge, w.card(a, TestKey().address), 7301, D1) == "day-sealed"
    assert code_of(w.register.expire_due, chain=w.chain(7301, D1)) == "day-sealed"


def test_seal_survives_restart():
    w = World()
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 10, D1)
    w.register.seal_day(D1, chain=w.chain(7300, D2))
    data = w.register.to_dict()
    assert data["sealed_through"] == D1
    w.register = w.load(data, clerk=w.clerk)
    assert code_of(w.lodge, w.card(a, TestKey().address), 7301, D1) == "day-sealed"
    w.lodge(w.card(a, TestKey().address), 7301, D2)
    bad = dict(data, sealed_through="2026-02-30")
    assert code_of(load, bad) == "bad-schema"


# ---- (4) one coldkey never split across controller buckets ---------------------------------
def test_one_coldkey_under_two_operator_groups_refused():
    w = World()
    a1 = w.citizen(group="g1")
    w.citizen(coldkey=w.coldkey_of(a1), group="g2")  # same coldkey, another label
    assert code_of(w.lodge, w.card(a1, TestKey().address), 10) == "controller-conflict"
    w2 = World()
    b1 = w2.citizen(group="g1")
    w2.citizen(coldkey=w2.coldkey_of(b1))  # same coldkey, no label
    assert code_of(w2.lodge, w2.card(b1, TestKey().address), 10) == "controller-conflict"


def test_pending_cap_counts_coldkey_and_group_together():
    w = World(max_pending_per_controller=2)
    a1 = w.citizen(group="g1")
    a2 = w.citizen(group="g1")  # another coldkey, same operator group
    w.lodge(w.card(a1, TestKey().address), 10)
    w.lodge(w.card(a2, TestKey().address), 11)
    assert code_of(w.lodge, w.card(a2, TestKey().address), 12) == "pending-limit"
    assert w.register.pending_count(w.coldkey_of(a1), "g1") == 2
    assert w.register.pending_count(w.coldkey_of(a1)) == 1


def test_label_change_after_lodge_does_not_strand_the_card():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    m = w.members.get(a.address)
    w.members.add(FakeMember(m.uid, m.hotkey, m.coldkey, m.key_type, "new-label"))  # Clerk relabels
    w.register_on_chain(n, 20)
    b = w.bind(w.accept(n, card), 30)
    assert b.introducer_coldkey == m.coldkey
    load(w.register.to_dict()).verify()


# ---- (5) public replay is read-only ------------------------------------------------------------
def test_public_replay_returns_a_read_only_view():
    w, *_ = bound_world()
    view = check_day_file_chain([w.register.day_file(DAY, GENESIS_PREV)], TestVerifier(), **w.pin(DAY, [w.register.day_file(DAY, GENESIS_PREV)]))
    assert isinstance(view, RegisterView) and not isinstance(view, IntroductionRegister)
    for name in ("lodge", "bind", "cancel", "expire_due", "seal_day", "to_dict", "day_file", "transfer"):
        assert not hasattr(view, name)
    with pytest.raises(AttributeError):
        view._reg = None
    assert view.head_hash() == w.register.head_hash()
    assert view.public_register() == w.register.public_register()


# ---- (6) registration_block / newcomer_uid from one recorded chain read -------------------
def test_uid_from_the_chain_read_must_match_the_member_list():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 10)
    w.register_on_chain(n, 20)
    wrong = ChainRead(30, DAY, w.reg_block.get, uid_of=lambda _h: 4242)
    assert code_of(w.register.bind, w.accept(n, card), chain=wrong, members=w.members,
                   member_history=w.history) == "not-registered"
    uid = w.members.get(n.address).uid
    right = ChainRead(30, DAY, w.reg_block.get, uid_of=lambda _h: uid)
    b = w.register.bind(w.accept(n, card), chain=right, members=w.members, member_history=w.history)
    assert b.newcomer_uid == uid and b.registration_block == 20
    assert w.register.public_register()["bindings"][0]["newcomer_uid"] == uid


def test_registration_block_bound_to_the_clerk_record():
    # review P4: a fabricated registration_block is refused without the Clerk key
    w, *_ = bound_world()
    data = w.register.to_dict()
    data["entries"][1]["data"]["registration_block"] = 250
    rehash_only(data["entries"], 1)
    assert code_of(load, data) == "clerk-unsigned"


def test_recycled_uid_must_have_a_later_registration_block():
    w, a, n, card, b = bound_world()
    c, n2 = w.citizen(), TestKey()
    card2 = w.card(c, n2.address)
    w.lodge(card2, 400)
    w.register_on_chain(n2, 500)
    w.bind(w.accept(n2, card2), 600)
    data = w.register.to_dict()
    data["entries"][-1]["data"]["newcomer_uid"] = b.newcomer_uid  # the first binding's UID, recycled
    w.reattest(data["entries"], len(data["entries"]) - 1)
    load(data)  # a recycled UID with a later registration block: fine
    # ...but never with a block at or before that UID's earlier registration
    data2 = w.register.to_dict()
    data2["entries"][-1]["data"].update(newcomer_uid=b.newcomer_uid, registration_block=b.registration_block)
    w.reattest(data2["entries"], len(data2["entries"]) - 1)
    assert code_of(load, data2) == "bad-schema"


# ---- no money --------------------------------------------------------------------------------
def test_clerk_attestation_carries_no_money_field():
    w, *_ = bound_world()
    for e in w.register.to_dict()["entries"]:
        att = json.loads(e["data"]["clerk"]["payload"])
        assert att["schema"] == "roa.intro-clerk/1" and att["data_sha256"]
        words = json.dumps(att).lower()
        for word in ("accru", "payout", "iou", "owed", "debt", "ledger", "amount"):
            assert word not in words
    assert w.register.public_register()["share_rate_bp"] == 0


def test_clerk_body_matches_what_is_signed():
    w, *_ = bound_world()
    e = w.register.entries()[0]
    body = {k: v for k, v in e.data.items() if k != "clerk"}
    assert json.loads(e.data["clerk"]["payload"]) == clerk_body(w.params, e.seq, e.kind, e.day, e.block, e.prev, body)
    assert e.data["clerk"]["domain"] == DOMAIN_INTRO_CLERK and e.data["clerk"]["signer"] == w.params.clerk
    _ = seal  # same envelope format as every other record
