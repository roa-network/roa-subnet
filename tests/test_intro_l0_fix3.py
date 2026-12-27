"""Regression tests for fix round 3 (re-review 2 of 2026-11-21): I1 reader pins the Clerk
and params; I2 Clerk-signed checkpoint for every day; I3 mainnet public projection;
I4 crash-safe seal/export/state; I5 bind re-checks. Throwaway in-memory keys only."""

import copy
import json
import os
import stat

import pytest

from roa.common.canonical import hash_canonical
from roa.introduction import report
from roa.introduction.chain import ChainRead
from roa.introduction.envelope import DOMAIN_INTRO_CHECKPOINT, seal
from roa.introduction.errors import IntroError
from roa.introduction.register import (GENESIS_PREV, MAINNET_FILE_KEYS, MAINNET_PUBLIC_SCHEMA, MAINNET_ROW_KEYS,
                                       RegisterView, checkpoint_body)
from roa.introduction.report import (check_day_file_chain, load_state, save_state, write_day_file,
                                     write_mainnet_public)
from roa.introduction.texts import DISCLOSURE_TEXT

from _intro_util import TestKey, TestVerifier
from _intro_world import World

D1, D2, D3, D4 = "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24"


def code_of(fn, *a, **k):
    with pytest.raises(IntroError) as info:
        fn(*a, **k)
    return info.value.code


def world_with_binding():
    w = World()
    a, b = w.citizen(group="ops-a"), w.citizen()
    n1, n2 = TestKey(), TestKey()
    c1, c2 = w.card(a, n1.address), w.card(b, n2.address)
    w.lodge(c1, 10, D1)
    w.lodge(c2, 11, D1)
    w.register_on_chain(n1, 7300, group="ops-n")
    w.bind(w.accept(n1, c1), 7400, D2)
    return w, (a, b, n1, n2, c1, c2)


def files_of(w, days):
    out, prev = [], GENESIS_PREV
    for day in days:
        f = w.register.day_file(day, prev)
        out.append(f)
        prev = f["sha256"]
    return out


def rehash(body):
    body["sha256"] = hash_canonical({k: v for k, v in body.items() if k != "sha256"})
    return body


# ---- I1: the reader pins the Clerk key and params sha256 itself ----------------------------
def test_forged_series_signed_with_another_clerk_key_fails():
    w, _ = world_with_binding()
    forger, _ = world_with_binding()  # a whole self-consistent series under the forger's own Clerk key
    forged = files_of(forger, [D1, D2])
    # the forger's series checks against the forger's pin, but never against the trusted one
    check_day_file_chain(forged, TestVerifier(), **forger.pin(D2, forged))
    assert code_of(check_day_file_chain, forged, TestVerifier(), **w.pin(D2, forged)) == "params-mismatch"
    # same params sha claimed, other Clerk: still refused
    assert code_of(check_day_file_chain, forged, TestVerifier(), expected_clerk=w.params.clerk,
                   expected_params_sha256=forger.params.sha256, through_day=D2, through_day_sha256="0" * 64) == "params-mismatch"
    # the true series passes the trusted pin
    check_day_file_chain(files_of(w, [D1, D2]), TestVerifier(), **w.pin(D2, files_of(w, [D1, D2])))


def test_forger_with_the_true_params_but_own_key_fails():
    w, _ = world_with_binding()
    true_files = files_of(w, [D1, D2])
    forger = TestKey()
    forged = copy.deepcopy(true_files[0])
    forged["checkpoint"] = seal(checkpoint_body(w.params, forged), DOMAIN_INTRO_CHECKPOINT, signer=forger.address,
                                key_type="ed25519", sign=forger.sign).to_dict()
    rehash(forged)
    assert code_of(check_day_file_chain, [forged], TestVerifier(), **w.pin(D1, [forged])) == "bad-checkpoint"


def test_reader_pin_is_required_and_checked():
    w, _ = world_with_binding()
    files = files_of(w, [D1, D2])
    with pytest.raises(TypeError):
        check_day_file_chain(files, TestVerifier())  # no pin: refused by the signature itself
    assert code_of(check_day_file_chain, files, TestVerifier(), expected_clerk="",
                   expected_params_sha256=w.params.sha256, through_day=D2, through_day_sha256="0" * 64) == "params-mismatch"
    assert code_of(check_day_file_chain, files, TestVerifier(), expected_clerk=w.params.clerk,
                   expected_params_sha256="x", through_day=D2, through_day_sha256="0" * 64) == "params-mismatch"
    other = World(max_pending_per_controller=4)
    assert code_of(check_day_file_chain, files, TestVerifier(), expected_clerk=w.params.clerk,
                   expected_params_sha256=other.params.sha256, through_day=D2, through_day_sha256="0" * 64) == "params-mismatch"


def test_state_file_loads_only_under_the_configured_params():
    w, _ = world_with_binding()
    data = w.register.to_dict()
    w.load(copy.deepcopy(data))
    with pytest.raises(TypeError):
        type(w.register).from_dict(copy.deepcopy(data), TestVerifier())  # params must be passed
    forger = World()
    assert code_of(forger.load, copy.deepcopy(data)) == "params-mismatch"
    swapped = copy.deepcopy(data)
    swapped["params"] = forger.params.to_dict()  # file names another Clerk: refused, never adopted
    assert code_of(w.load, swapped) == "params-mismatch"


# ---- I2: a Clerk-signed checkpoint for every day, empty days included -------------------------
def test_every_day_has_a_signed_file_empty_days_included(tmp_path):
    w, (a, b, n1, n2, c1, c2) = world_with_binding()
    state = tmp_path / "state.json"
    out = tmp_path / "days"
    out.mkdir()
    write_day_file(w.register, D1, out, chain=w.chain(20000, D4), state_path=state)
    # D3 before D2 is refused: every day has a file, in order
    assert code_of(write_day_file, w.register, D3, out, chain=w.chain(20000, D4), state_path=state) == "bad-day-chain"
    write_day_file(w.register, D2, out, chain=w.chain(20000, D4), state_path=state)
    p3 = write_day_file(w.register, D3, out, chain=w.chain(20000, D4), state_path=state)  # empty day
    f3 = json.loads(p3.read_bytes())
    assert f3["entries"] == [] and f3["checkpoint"]["domain"] == DOMAIN_INTRO_CHECKPOINT
    files = [json.loads((out / f"intro-register-{d}.json").read_bytes()) for d in (D1, D2, D3)]
    view = check_day_file_chain(files, TestVerifier(), **w.pin(D3, files))
    assert view.head_hash() == w.register.head_hash()


def test_withheld_or_late_added_days_are_refused():
    w, (a, b, n1, n2, c1, c2) = world_with_binding()
    f1, f2, f3 = files_of(w, [D1, D2, D3])
    v = TestVerifier()
    assert code_of(check_day_file_chain, [f1, f3], v, **w.pin(D3, [f1, f3])) == "bad-day-chain"  # gap
    assert code_of(check_day_file_chain, [f1, f2], v, **w.pin(D3, [f1, f2])) == "bad-day-chain"  # withheld tail
    check_day_file_chain([f1, f2, f3], v, **w.pin(D3, [f1, f2, f3]))
    # an empty day appended by someone without the Clerk key
    fake = copy.deepcopy(f3)
    fake["day"], fake["previous_sha256"] = D4, f3["sha256"]
    rehash(fake)
    assert code_of(check_day_file_chain, [f1, f2, f3, fake], v, **w.pin(D4, [f1, f2, f3, fake])) == "bad-checkpoint"
    # a day emptied later (entries dropped, head kept honest) breaks the head or the checkpoint
    emptied = copy.deepcopy(f2)
    emptied["entries"], emptied["counts"] = [], {k: 0 for k in emptied["counts"]}
    emptied["head"] = f1["head"]
    rehash(emptied)
    assert code_of(check_day_file_chain, [f1, emptied], v, **w.pin(D2, [f1, emptied])) == "bad-checkpoint"
    # a checkpoint lifted from another day
    moved = copy.deepcopy(f3)
    moved["checkpoint"] = f2["checkpoint"]
    rehash(moved)
    assert code_of(check_day_file_chain, [f1, f2, moved], v, **w.pin(D3, [f1, f2, moved])) == "bad-checkpoint"
    # a file without its checkpoint fails its own check
    bare = copy.deepcopy(f3)
    del bare["checkpoint"]
    rehash(bare)
    assert code_of(check_day_file_chain, [f1, f2, bare], v, **w.pin(D3, [f1, f2, bare])) == "bad-day-chain"


def test_no_late_add_to_a_sealed_day(tmp_path):
    w, (a, b, n1, n2, c1, c2) = world_with_binding()
    write_day_file(w.register, D1, tmp_path, chain=w.chain(7450, D3), state_path=tmp_path / "s.json")
    write_day_file(w.register, D2, tmp_path, chain=w.chain(7450, D3), state_path=tmp_path / "s.json")
    assert code_of(w.file_cancel, w.cancel(b, c2), 7460, D2) == "day-sealed"


# ---- I3: mainnet public projection = card sha + both wallets only ----------------------------
def test_mainnet_projection_is_card_sha_and_both_wallets_only(tmp_path):
    w, (a, b, n1, n2, c1, c2) = world_with_binding()
    pub = w.register.mainnet_public()
    assert set(pub) == set(MAINNET_FILE_KEYS) and pub["schema"] == MAINNET_PUBLIC_SCHEMA
    assert pub["sha256"] == hash_canonical({k: v for k, v in pub.items() if k != "sha256"})
    [row] = pub["bindings"]  # one binding; the pending card of b is not there at all
    assert tuple(sorted(row)) == tuple(sorted(MAINNET_ROW_KEYS))
    binding = w.register.bindings()[0]
    assert row == {"card_sha256": binding.card_sha256, "introducer_hotkey": a.address, "newcomer_hotkey": n1.address}
    rows_text, text = json.dumps(pub["bindings"]), json.dumps(pub)
    for hidden in ("pending", "uid", "block", "signature", "payload"):
        assert hidden not in rows_text
    for hidden in (c2["payload_sha256"], b.address, n2.address, w.coldkey_of(a), w.coldkey_of(n1), "ops-a", "ops-n",
                   "pending", binding.binding_id, binding.accept_sha256):
        assert hidden not in text
    (tmp_path / "srv").mkdir()
    (tmp_path / "stage").mkdir()
    path = write_mainnet_public(w.register, tmp_path / "srv", stage_dir=tmp_path / "stage")
    assert json.loads(path.read_bytes()) == pub
    view = check_day_file_chain(files_of(w, [D1, D2]), TestVerifier(), **w.pin(D2, files_of(w, [D1, D2])))
    assert isinstance(view, RegisterView) and view.mainnet_rows() == pub["bindings"]


def test_mainnet_projection_empty_while_only_pending():
    w = World()
    a, n = w.citizen(group="ops-a"), TestKey()
    w.lodge(w.card(a, n.address), 10, D1)
    assert w.register.mainnet_public()["bindings"] == []


# ---- I4: crash-safe seal / export / state ------------------------------------------------------
def test_crash_after_state_save_before_day_file_finishes_on_retry(tmp_path, monkeypatch):
    w, _ = world_with_binding()
    state, out = tmp_path / "state.json", tmp_path / "days"
    out.mkdir()
    real = report._write_new

    def crash(path, data):
        raise OSError("power cut")
    monkeypatch.setattr(report, "_write_new", crash)
    with pytest.raises(OSError):
        write_day_file(w.register, D1, out, chain=w.chain(7450, D3), state_path=state)
    assert list(out.iterdir()) == []
    # restart from the state on disk: the day is sealed, no filing can land on it
    reg = load_state(state, w.params, TestVerifier(), w.clerk)
    assert reg.sealed_through == D1
    monkeypatch.setattr(report, "_write_new", real)
    w.register = reg
    write_day_file(w.register, D1, out, chain=w.chain(7450, D3), state_path=state)
    write_day_file(w.register, D2, out, chain=w.chain(7450, D3), state_path=state)
    files = [json.loads((out / f"intro-register-{d}.json").read_bytes()) for d in (D1, D2)]
    check_day_file_chain(files, TestVerifier(), **w.pin(D2, files))
    assert sorted(p.name for p in out.iterdir()) == [f"intro-register-{D1}.json", f"intro-register-{D2}.json"]
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o600


def test_crash_during_state_save_changes_nothing(tmp_path, monkeypatch):
    w, _ = world_with_binding()
    state, out = tmp_path / "state.json", tmp_path / "days"
    out.mkdir()
    save_state(w.register, state)
    before = state.read_bytes()

    def crash(path, data, mode):
        raise OSError("disk full")
    monkeypatch.setattr(report, "_replace_atomic", crash)
    with pytest.raises(OSError):
        write_day_file(w.register, D1, out, chain=w.chain(7450, D3), state_path=state)
    assert w.register.sealed_through == "" and list(out.iterdir()) == [] and state.read_bytes() == before
    monkeypatch.undo()
    write_day_file(w.register, D1, out, chain=w.chain(7450, D3), state_path=state)
    assert load_state(state, w.params, TestVerifier()).sealed_through == D1


def test_refused_close_changes_nothing(tmp_path):
    w, _ = world_with_binding()
    assert code_of(write_day_file, w.register, D2, tmp_path, chain=w.chain(7450, D3),
                   state_path=tmp_path / "s.json") == "bad-day-chain"  # D1 has entries but no file
    assert w.register.sealed_through == "" and list(tmp_path.iterdir()) == []


def test_verify_and_load_check_the_seal_watermark(tmp_path):
    w, _ = world_with_binding()
    write_day_file(w.register, D1, tmp_path, chain=w.chain(7450, D3), state_path=tmp_path / "s.json")
    w.register.verify()
    data = w.register.to_dict()
    assert data["sealed_head"] == w.register.entries()[1].hash
    bad = dict(copy.deepcopy(data), sealed_head="1" * 64)
    assert code_of(w.load, bad) == "bad-seal"
    bad = dict(copy.deepcopy(data), sealed_head="x")
    assert code_of(w.load, bad) == "bad-seal"
    # an entry slipped onto the sealed day (seal watermark pushed later than the file) is caught
    later = dict(copy.deepcopy(data), sealed_through=D2)
    assert code_of(w.load, later) == "bad-seal"
    w.register._sealed_head = "2" * 64
    assert code_of(w.register.verify) == "bad-seal"


# ---- I5: bind re-checks the controller and needs the UID read ----------------------------------
def test_bind_refuses_newcomer_coldkey_under_two_groups():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    cold = w.register_on_chain(n, 200, group="g-one")
    w.citizen(coldkey=cold, group="g-two", block=250)
    assert code_of(w.bind, w.accept(n, card), 300) == "controller-conflict"
    assert w.register.bindings() == []


def test_bind_requires_uid_in_the_chain_read():
    w = World()
    a, n = w.citizen(), TestKey()
    card = w.card(a, n.address)
    w.lodge(card, 100)
    w.register_on_chain(n, 200)
    acc = w.accept(n, card)
    no_uid = ChainRead(300, D1, w.reg_block.get)
    assert code_of(w.register.bind, acc, chain=no_uid, members=w.members, member_history=w.history) == "chain-read-missing"
    w.bind(acc, 300)


def test_card_text_and_zero_rate_unchanged():
    assert DISCLOSURE_TEXT == ("This Introduction card carries no payment of any kind, now or later, "
                               "in TAO, alpha or anything else.")
    w, _ = world_with_binding()
    f1 = files_of(w, [D1])[0]
    assert f1["share_rate_bp"] == 0 and w.params.share_rate_bp == 0
