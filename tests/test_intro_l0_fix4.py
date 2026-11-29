"""Regression tests for fix round 4 (re-review 3 of 2026-11-21): J1 the reader pin carries
the required through_day; J2 durability fails closed + predecessor checkpoint; J3 the
mainnet public file is Clerk-signed and pinned to the network; J4 the public fields name the
two hotkeys. Throwaway in-memory keys only."""

import copy
import json
import os
import stat
from pathlib import Path

import pytest

from roa.common.canonical import hash_canonical
from roa.introduction import report
from roa.introduction.envelope import DOMAIN_INTRO_CHECKPOINT, DOMAIN_INTRO_MAINNET, seal
from roa.introduction.errors import IntroError
from roa.introduction.register import MAINNET_ROW_KEYS, mainnet_signed_body
from roa.introduction.report import (check_day_file_chain, check_mainnet_public, load_state, reader_pin,
                                     save_state, write_day_file, write_mainnet_public)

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


def rehash(body):
    body["sha256"] = hash_canonical({k: v for k, v in body.items() if k != "sha256"})
    return body


def written(w, out, days, state):
    for day in days:
        write_day_file(w.register, day, out, chain=w.chain(20000, D4), state_path=state)
    return [json.loads((out / f"intro-register-{d}.json").read_bytes()) for d in days]


# ---- J1: through_day is required and comes with the pin ---------------------------------------
def test_reader_pin_carries_the_day_and_the_checker_requires_it(tmp_path):
    w, _ = world_with_binding()
    out = tmp_path / "days"
    out.mkdir()
    files = written(w, out, [D1, D2, D3], tmp_path / "s.json")
    pin = reader_pin(w.params, D3, files[-1]["sha256"])
    assert set(pin) == {"expected_clerk", "expected_params_sha256", "through_day", "through_day_sha256"}
    assert pin["through_day"] == D3
    check_day_file_chain(files, TestVerifier(), **pin)
    with pytest.raises(TypeError):  # no optional path: through_day must be passed
        check_day_file_chain(files, TestVerifier(), expected_clerk=w.params.clerk,
                             expected_params_sha256=w.params.sha256, through_day_sha256=files[-1]["sha256"])
    assert code_of(check_day_file_chain, files, TestVerifier(), expected_clerk=w.params.clerk,
                   expected_params_sha256=w.params.sha256, through_day=None,
                   through_day_sha256=files[-1]["sha256"]) == "params-mismatch"
    assert code_of(check_day_file_chain, files, TestVerifier(), **pin | {"through_day": "x"}) \
        == "bad-schema"
    assert code_of(reader_pin, w.params, "", files[-1]["sha256"]) == "bad-schema"


def test_truncated_or_withheld_tail_is_refused(tmp_path):
    w, _ = world_with_binding()
    out = tmp_path / "days"
    out.mkdir()
    files = written(w, out, [D1, D2, D3], tmp_path / "s.json")
    v = TestVerifier()
    for prefix in (files[:1], files[:2]):  # genuine prefixes, each self-consistent
        assert code_of(check_day_file_chain, prefix, v, **w.pin(D3, prefix)) == "bad-day-chain"
    assert code_of(check_day_file_chain, files, v, **w.pin(D4, files)) == "bad-day-chain"  # pin later than the series
    assert code_of(check_day_file_chain, files, v, **w.pin(D2, files)) == "bad-day-chain"  # series past the pin
    check_day_file_chain(files, v, **w.pin(D3, files))


# ---- J2: durability fails closed ----------------------------------------------------------------
def _fail_fsync_on(monkeypatch, target_dir=None, files=False):
    real = os.fsync

    def fake(fd):
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            if target_dir is not None and st.st_ino == os.stat(target_dir).st_ino:
                raise OSError(5, "injected dir fsync failure")
        elif files:
            raise OSError(5, "injected file fsync failure")
        return real(fd)
    monkeypatch.setattr(report.os, "fsync", fake)


def test_state_dir_fsync_failure_stops_the_close(tmp_path, monkeypatch):
    w, _ = world_with_binding()
    state_dir, out = tmp_path / "state", tmp_path / "days"
    state_dir.mkdir()
    out.mkdir()
    _fail_fsync_on(monkeypatch, target_dir=state_dir)
    assert code_of(write_day_file, w.register, D1, out, chain=w.chain(7450, D3),
                   state_path=state_dir / "s.json") == "not-durable"
    assert w.register.sealed_through == "" and list(out.iterdir()) == []  # no day file published
    monkeypatch.undo()
    write_day_file(w.register, D1, out, chain=w.chain(7450, D3), state_path=state_dir / "s.json")
    assert load_state(state_dir / "s.json", w.params, TestVerifier()).sealed_through == D1


def test_file_fsync_failure_stops_the_close_and_keeps_the_old_state(tmp_path, monkeypatch):
    w, _ = world_with_binding()
    state, out = tmp_path / "s.json", tmp_path / "days"
    out.mkdir()
    save_state(w.register, state)
    before = state.read_bytes()
    _fail_fsync_on(monkeypatch, files=True)
    assert code_of(write_day_file, w.register, D1, out, chain=w.chain(7450, D3), state_path=state) == "not-durable"
    assert state.read_bytes() == before and w.register.sealed_through == "" and list(out.iterdir()) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["days", "s.json"]  # no temp file left


def test_day_dir_fsync_failure_raises_and_retry_finishes(tmp_path, monkeypatch):
    w, _ = world_with_binding()
    state, out = tmp_path / "s.json", tmp_path / "days"
    out.mkdir()
    _fail_fsync_on(monkeypatch, target_dir=out)
    assert code_of(write_day_file, w.register, D1, out, chain=w.chain(7450, D3), state_path=state) == "not-durable"
    _fail_fsync_on(monkeypatch, target_dir=out)  # the retry's own dir fsync also fails: still refused
    assert code_of(write_day_file, w.register, D1, out, chain=w.chain(7450, D3), state_path=state) == "not-durable"
    monkeypatch.undo()
    p = write_day_file(w.register, D1, out, chain=w.chain(7450, D3), state_path=state)
    check_day_file_chain([json.loads(p.read_bytes())], TestVerifier(), **w.pin(D1, [json.loads(p.read_bytes())]))


def test_dir_open_failure_is_not_durable(tmp_path, monkeypatch):
    w, _ = world_with_binding()
    real = os.open

    def fake(path, flags, *a):
        if Path(path).is_dir():
            raise OSError(13, "injected open failure")
        return real(path, flags, *a)
    monkeypatch.setattr(report.os, "open", fake)
    assert code_of(save_state, w.register, tmp_path / "s.json") == "not-durable"


def test_predecessor_with_a_foreign_checkpoint_is_refused_before_any_change(tmp_path):
    w, _ = world_with_binding()
    state, out = tmp_path / "s.json", tmp_path / "days"
    out.mkdir()
    [f1] = written(w, out, [D1], state)
    forger = TestKey()
    bad = copy.deepcopy(f1)
    bad["checkpoint"] = seal({"x": 1}, DOMAIN_INTRO_CHECKPOINT, signer=forger.address, key_type="ed25519",
                             sign=forger.sign).to_dict()
    rehash(bad)  # passes its own check (keys, counts, self hash), not the pinned checkpoint
    assert report.check_day_file(bad)
    path = out / f"intro-register-{D1}.json"
    os.chmod(path, 0o644)
    path.write_bytes(json.dumps(bad).encode())
    state_before = state.read_bytes()
    assert code_of(write_day_file, w.register, D2, out, chain=w.chain(20000, D4), state_path=state) == "bad-day-chain"
    assert w.register.sealed_through == D1 and state.read_bytes() == state_before
    assert sorted(p.name for p in out.iterdir()) == [path.name]


# ---- J3 + J4: Clerk-signed mainnet file, pinned to the network; hotkey field names ---------------
def test_mainnet_file_is_clerk_signed_and_reader_checks_it(tmp_path):
    w, (a, b, n1, n2, c1, c2) = world_with_binding()
    (tmp_path / "srv").mkdir()
    (tmp_path / "stage").mkdir()
    path = write_mainnet_public(w.register, tmp_path / "srv", stage_dir=tmp_path / "stage")
    pub = json.loads(path.read_bytes())
    rows = check_mainnet_public(pub, TestVerifier(), **w.mainnet_pin())
    assert rows == [{"card_sha256": w.register.bindings()[0].card_sha256, "introducer_hotkey": a.address,
                     "newcomer_hotkey": n1.address}]
    assert pub["clerk_signature"]["domain"] == DOMAIN_INTRO_MAINNET and pub["clerk_signature"]["signer"] == w.clerk.address
    assert pub["netuid"] == w.params.netuid and pub["network_genesis"] == w.params.network_genesis
    assert pub["params_sha256"] == w.params.sha256


def test_spoofed_mainnet_projection_is_refused():
    w, (a, b, n1, n2, c1, c2) = world_with_binding()
    pub = w.register.mainnet_public()
    v, pin = TestVerifier(), w.mainnet_pin()
    # rows swapped, file rehashed: the Clerk signature no longer covers them
    swapped = copy.deepcopy(pub)
    swapped["bindings"][0]["introducer_hotkey"] = b.address
    assert code_of(check_mainnet_public, rehash(swapped), v, **pin) == "bad-mainnet-public"
    # a whole file made by another Clerk (own key, own params) under the true pin
    forger, _ = world_with_binding()
    assert code_of(check_mainnet_public, forger.register.mainnet_public(), v, **pin) == "bad-mainnet-public"
    # the forger re-signs the true rows under the true network names with its own key
    fake = copy.deepcopy(pub)
    fk = TestKey()
    fake["clerk_signature"] = seal(mainnet_signed_body(pub["netuid"], pub["network_genesis"], pub["params_sha256"],
                                                       pub["bindings"]), DOMAIN_INTRO_MAINNET, signer=fk.address,
                                   key_type="ed25519", sign=fk.sign).to_dict()
    assert code_of(check_mainnet_public, rehash(fake), v, **pin) == "bad-mainnet-public"
    # a true Clerk signature from another domain (a day checkpoint) lifted into the file
    lifted = copy.deepcopy(pub)
    lifted["clerk_signature"] = w.register.day_file(D1, "0" * 64)["checkpoint"]
    assert code_of(check_mainnet_public, rehash(lifted), v, **pin) == "bad-mainnet-public"
    # the true file under another netuid / genesis / params pin
    for key, value in (("expected_netuid", pin["expected_netuid"] + 1), ("expected_network_genesis", "cd" * 32),
                       ("expected_params_sha256", "1" * 64), ("expected_clerk", fk.address),
                       ("expected_clerk_key_type", "sr25519")):
        assert code_of(check_mainnet_public, pub, v, **(pin | {key: value})) == "bad-mainnet-public"
    # the file relabelled to another network (rehashed): refused by the pin and by the signature
    moved = copy.deepcopy(pub)
    moved["netuid"] += 1
    assert code_of(check_mainnet_public, rehash(moved), v, **(pin | {"expected_netuid": moved["netuid"]})) \
        == "bad-mainnet-public"
    # extra field, dropped signature, broken self hash, duplicated row
    for mutate in (lambda d: d.update(extra=1), lambda d: d.pop("clerk_signature"),
                   lambda d: d["bindings"].append(dict(d["bindings"][0]))):
        bad = copy.deepcopy(pub)
        mutate(bad)
        assert code_of(check_mainnet_public, rehash(bad), v, **pin) == "bad-mainnet-public"
    broken = copy.deepcopy(pub)
    broken["sha256"] = "2" * 64
    assert code_of(check_mainnet_public, broken, v, **pin) == "bad-mainnet-public"
    check_mainnet_public(pub, v, **pin)


def test_public_fields_name_the_hotkeys_and_never_coldkeys():
    w, (a, b, n1, n2, c1, c2) = world_with_binding()
    assert MAINNET_ROW_KEYS == ("card_sha256", "introducer_hotkey", "newcomer_hotkey")
    pub = w.register.mainnet_public()
    text = json.dumps(pub)
    assert "wallet" not in text and "coldkey" not in text
    assert w.coldkey_of(a) not in text and w.coldkey_of(n1) not in text
    rows = check_mainnet_public(pub, TestVerifier(), **w.mainnet_pin())
    assert set(rows[0]) == set(MAINNET_ROW_KEYS)


def test_mainnet_file_needs_the_clerk_and_the_view_cannot_sign():
    w, _ = world_with_binding()
    view = check_day_file_chain([w.register.day_file(D1, "0" * 64), ], TestVerifier(), **w.pin(D1, [w.register.day_file(D1, "0" * 64), ]))
    assert not hasattr(view, "mainnet_public") and view.mainnet_rows() == []
    unsigned = type(w.register).from_dict(w.register.to_dict(), TestVerifier(), None, params=w.params)
    assert code_of(unsigned.mainnet_public) == "clerk-signer-missing"
