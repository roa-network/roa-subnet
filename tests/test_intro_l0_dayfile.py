"""Public register and daily files: content, privacy of pending cards, the chained check."""

import copy
import json

import pytest

from roa.common.canonical import canonical_json, hash_canonical
from roa.introduction.envelope import DOMAIN_INTRO_ACCEPT, DOMAIN_INTRO_CARD, open_envelope
from roa.introduction.errors import IntroError
from roa.introduction.register import GENESIS_PREV, _entry_hash
from roa.introduction.report import check_day_file, check_day_file_chain, write_day_file, write_public_register

from _intro_util import TestKey, TestVerifier
from _intro_world import World

D1, D2, D3 = "2026-11-21", "2026-11-22", "2026-11-23"


def two_day_world():
    w = World()
    a, b = w.citizen(), w.citizen()
    n1, n2 = TestKey(), TestKey()
    c1, c2 = w.card(a, n1.address), w.card(b, n2.address)
    w.lodge(c1, 10, D1)
    w.lodge(c2, 11, D1)
    w.register_on_chain(n1, 7300)
    w.bind(w.accept(n1, c1), 7400, D2)
    return w, (a, b, n1, n2, c1, c2)


def files_of(w, days):
    out, prev = [], GENESIS_PREV
    for day in days:
        f = w.register.day_file(day, prev)
        out.append(f)
        prev = f["sha256"]
    return out


def code_of(fn, *a, **k):
    with pytest.raises(IntroError) as info:
        fn(*a, **k)
    return info.value.code


def test_day_file_contents_and_chain():
    w, _ = two_day_world()
    f1, f2 = files_of(w, [D1, D2])
    assert f1["counts"]["lodge"] == 2 and f1["counts"]["bind"] == 0
    assert f2["counts"]["bind"] == 1 and f2["previous_sha256"] == f1["sha256"]
    assert f1["previous_sha256"] == GENESIS_PREV
    assert f2["head"] == w.register.head_hash() and f1["head"] == w.register.entries()[1].hash
    assert f1["share_rate_bp"] == 0 and f2["share_rate_bp"] == 0
    assert f1["network_genesis"] == w.params.network_genesis and f1["rules_sha256"] == w.params.rules_sha256
    assert check_day_file(f1) and check_day_file(f2)
    bad = dict(f2, counts={**f2["counts"], "bind": 2})
    assert not check_day_file(bad)
    bad = dict(f2, share_rate_bp=1)
    bad["sha256"] = hash_canonical({k: v for k, v in bad.items() if k != "sha256"})
    assert not check_day_file(bad)  # rehashed, still refused: the rate is 0


def test_day_file_chain_check_passes_and_reverifies_signatures():
    w, _ = two_day_world()
    replay = check_day_file_chain(files_of(w, [D1, D2]), TestVerifier(), **w.pin(D2, files_of(w, [D1, D2])))
    assert replay.head_hash() == w.register.head_hash()
    assert [b.binding_id for b in replay.bindings()] == [b.binding_id for b in w.register.bindings()]


def test_day_file_chain_refuses_missing_swapped_and_wrong_previous():
    w, (a, b, n1, n2, c1, c2) = two_day_world()
    w.file_cancel(w.cancel(b, c2), 7500, D3)
    f1, f2, f3 = files_of(w, [D1, D2, D3])
    v = TestVerifier()
    check_day_file_chain([f1, f2, f3], v, **w.pin(D3, [f1, f2, f3]))
    assert code_of(check_day_file_chain, [f1, f3], v, **w.pin(D3, [f1, f3])) == "bad-day-chain"      # missing day
    assert code_of(check_day_file_chain, [f2, f1, f3], v, **w.pin(D3, [f2, f1, f3])) == "bad-day-chain"  # swapped
    assert code_of(check_day_file_chain, [f2, f3], v, **w.pin(D3, [f2, f3])) == "bad-day-chain"      # does not start the chain
    wrong = w.register.day_file(D2, "1" * 64)
    assert code_of(check_day_file_chain, [f1, wrong, f3], v, **w.pin(D3, [f1, wrong, f3])) == "bad-day-chain"
    truncated = copy.deepcopy(f2)
    truncated["entries"] = []
    truncated["counts"]["bind"] = 0
    truncated["sha256"] = hash_canonical({k: v2 for k, v2 in truncated.items() if k != "sha256"})
    assert code_of(check_day_file_chain, [f1, truncated], v, **w.pin(D2, [f1, truncated])) == "bad-day-chain"  # head no longer matches


def test_day_file_chain_refuses_forged_bind_signature_even_rehashed():
    w, _ = two_day_world()
    f1, f2 = files_of(w, [D1, D2])
    forged = copy.deepcopy(f2)
    entry = forged["entries"][0]
    sig = entry["data"]["acceptance"]["signature"]
    entry["data"]["acceptance"]["signature"] = sig[:-2] + ("00" if sig[-2:] != "00" else "11")
    entry["hash"] = _entry_hash(entry["seq"], entry["kind"], entry["day"], entry["block"], entry["data"], entry["prev"])
    forged["head"] = entry["hash"]
    forged["sha256"] = hash_canonical({k: v for k, v in forged.items() if k != "sha256"})
    assert check_day_file(forged)  # the file on its own is consistent
    # without the Clerk key the rewritten entry is refused at its attestation
    assert code_of(check_day_file_chain, [f1, forged], TestVerifier(), **w.pin(D2, [f1, forged])) == "clerk-unsigned"
    # even a writer holding the Clerk key cannot make the forged consent pass
    w.reattest([copy.deepcopy(f1["entries"][-1]), entry], 1)
    forged["head"] = entry["hash"]
    forged["sha256"] = hash_canonical({k: v for k, v in forged.items() if k != "sha256"})
    assert code_of(check_day_file_chain, [f1, forged], TestVerifier(), **w.pin(D2, [f1, forged])) == "bad-signature"


def test_pending_newcomer_hotkey_not_published_before_binding():
    w, (a, b, n1, n2, c1, c2) = two_day_world()
    text1 = json.dumps(w.register.day_file(D1, GENESIS_PREV))
    assert n1.address not in text1 and n2.address not in text1  # lodge entries hide the newcomer
    text2 = json.dumps(w.register.day_file(D2, GENESIS_PREV))
    assert n1.address in text2 and n2.address not in text2  # public once bound; n2 still pending
    assert n2.address not in json.dumps(w.register.public_register())


def test_public_lodge_entries_cannot_be_matched_to_a_known_hotkey():
    # An observer who knows every candidate hotkey and the introducer finds nothing in a
    # lodge entry that depends on the newcomer: only the card hash (with a random 128-bit card_id).
    w, (a, b, n1, n2, c1, c2) = two_day_world()
    f1 = w.register.day_file(D1, GENESIS_PREV)
    for e in f1["entries"]:
        assert set(e["data"]) == {"card_sha256", "introducer", "introducer_coldkey", "introducer_group",
                                   "introducer_key_type", "controller", "clerk"}
    w2 = World()
    a2 = w2.citizen()
    x, y = TestKey(), TestKey()
    w2.lodge(w2.card(a2, x.address), 10)
    w3 = World()
    a3 = w3.citizen(key=a2, coldkey=w2.coldkey_of(a2))
    w3.lodge(w3.card(a3, y.address), 10)
    e2, e3 = w2.register.entries()[0].data, w3.register.entries()[0].data
    drop = ("card_sha256", "clerk")  # the Clerk attestation covers the card hash, nothing newcomer-specific
    assert {k: v for k, v in e2.items() if k not in drop} == {k: v for k, v in e3.items() if k not in drop}
    att = json.loads(e2["clerk"]["payload"])
    assert set(att) == {"schema", "netuid", "network_genesis", "seq", "kind", "day", "block", "prev", "data_sha256"}


def test_third_party_check_from_public_files_only():
    w, (a, b, n1, n2, c1, c2) = two_day_world()
    f1, f2 = files_of(w, [D1, D2])
    lodged = {e["data"]["card_sha256"]: e["block"] for e in f1["entries"] if e["kind"] == "lodge"}
    bind = [e for e in f2["entries"] if e["kind"] == "bind"][0]["data"]
    v = TestVerifier()
    _, card = open_envelope(bind["card"], DOMAIN_INTRO_CARD, signer=a.address,
                            key_type_of=lambda _addr: "ed25519", verifier=v)
    _, acc = open_envelope(bind["acceptance"], DOMAIN_INTRO_ACCEPT, signer=n1.address,
                           key_type_of=lambda _addr: "ed25519", verifier=v)
    card_sha = bind["card"]["payload_sha256"]
    assert acc["card_sha256"] == card_sha
    assert lodged[card_sha] < bind["registration_block"]  # card lodged before registration


def test_public_register_sorted_and_no_money():
    w = World()
    keys = [TestKey() for _ in range(4)]
    a = w.citizen()
    cards = [w.card(a, k.address) for k in keys]
    for i, c in enumerate(cards):
        w.lodge(c, 10 + i)
    for i, k in enumerate(keys):
        w.register_on_chain(k, 100 + i)
    for i, (k, c) in enumerate(zip(keys, cards)):
        w.bind(w.accept(k, c), 200 + i)
    pub = w.register.public_register()
    hot = [r["newcomer_hotkey"] for r in pub["bindings"]]
    assert hot == sorted(hot) and len(hot) == 4
    assert pub["share_rate_bp"] == 0 and pub["network_genesis"] == w.params.network_genesis
    words = json.dumps(pub).lower()
    for word in ("accru", "payout", "iou", "owed", "debt", "ledger"):
        assert word not in words


def test_write_day_file_chains_itself_and_never_rewrites(tmp_path):
    w, (a, b, n1, n2, c1, c2) = two_day_world()
    c3 = w.chain(7500, D3)
    # day 2 cannot be written before day 1 (earlier days have entries but no file)
    assert code_of(write_day_file, w.register, D2, tmp_path, chain=c3, state_path=tmp_path / "state.json") == "bad-day-chain"
    p1 = write_day_file(w.register, D1, tmp_path, chain=c3, state_path=tmp_path / "state.json")
    assert p1.read_bytes() == canonical_json(w.register.day_file(D1, GENESIS_PREV))
    write_day_file(w.register, D1, tmp_path, chain=c3, state_path=tmp_path / "state.json")  # same bytes: fine
    p2 = write_day_file(w.register, D2, tmp_path, chain=c3, state_path=tmp_path / "state.json")
    f1, f2 = json.loads(p1.read_bytes()), json.loads(p2.read_bytes())
    assert f2["previous_sha256"] == f1["sha256"]
    check_day_file_chain([f1, f2], TestVerifier(), **w.pin(D2, [f1, f2]))
    # day 2 is sealed: a late filing for it is refused BEFORE anything changes (never stranded)
    head = w.register.head_hash()
    assert code_of(w.file_cancel, w.cancel(b, c2), 7401, D2) == "day-sealed"
    assert w.register.head_hash() == head and w.register.sealed_through == D2
    # the same filing on day 3 goes in, and day 3 chains on cleanly
    w.file_cancel(w.cancel(b, c2), 7501, D3)
    p3 = write_day_file(w.register, D3, tmp_path, chain=w.chain(15000, "2026-11-24"), state_path=tmp_path / "state.json")
    check_day_file_chain([f1, f2, json.loads(p3.read_bytes())], TestVerifier(), **w.pin(D3, [f1, f2, json.loads(p3.read_bytes())]))
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([p1.name, p2.name, p3.name, "state.json"])  # no temp files left (state = private state file)
    pub = write_public_register(w.register, tmp_path)
    assert json.loads(pub.read_bytes())["head"] == w.register.head_hash()


def test_write_day_file_refuses_out_of_order(tmp_path):
    w, _ = two_day_world()
    c3 = w.chain(7500, D3)
    write_day_file(w.register, D1, tmp_path, chain=c3, state_path=tmp_path / "state.json")
    write_day_file(w.register, D2, tmp_path, chain=c3, state_path=tmp_path / "state.json")
    assert code_of(write_day_file, w.register, D1.replace("21", "20"), tmp_path, chain=c3, state_path=tmp_path / "state.json") == "bad-day-chain"
