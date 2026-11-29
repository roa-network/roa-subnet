"""Regression tests for fix round 5 (re-review 4 of 2026-11-21): K1 the daily pin carries the
sha256 of that day's file, so a re-issued day is refused; K2 not-durable wording + the mainnet
export is staged outside the served folder, then moved in; K3 mainnet hotkeys must be valid
addresses + the writer's direct previous-day link check. Throwaway in-memory keys only."""

import copy
import json
import os

import pytest

from roa.introduction import report
from roa.introduction.envelope import DOMAIN_INTRO_MAINNET, seal
from roa.introduction.errors import REFUSAL_CODES, IntroError
from roa.introduction.register import GENESIS_PREV, IntroductionRegister, mainnet_signed_body
from roa.introduction.report import (check_day_file_chain, check_mainnet_public, reader_pin, write_day_file,
                                     write_mainnet_public)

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


def series(w, days, register=None):
    out, prev = [], GENESIS_PREV
    for day in days:
        f = (register or w.register).day_file(day, prev)
        out.append(f)
        prev = f["sha256"]
    return out


def same_clerk_empty_register(w):
    """The Clerk (holding its key) re-issues the same days with other content: nothing filed."""
    return IntroductionRegister(w.params, TestVerifier(), w.clerk)


# ---- K1: the daily pin carries the day file sha256 --------------------------------------------
def test_pin_carries_the_day_file_sha_and_is_required():
    w, _ = world_with_binding()
    files = series(w, [D1, D2, D3])
    pin = reader_pin(w.params, D3, files[-1]["sha256"])
    assert pin["through_day_sha256"] == files[-1]["sha256"]
    check_day_file_chain(files, TestVerifier(), **pin)
    with pytest.raises(TypeError):  # no default: the sha256 must come with the pin
        check_day_file_chain(files, TestVerifier(), expected_clerk=w.params.clerk,
                             expected_params_sha256=w.params.sha256, through_day=D3)
    assert code_of(check_day_file_chain, files, TestVerifier(), **pin | {"through_day_sha256": "x"}) == "params-mismatch"
    assert code_of(reader_pin, w.params, D3, "x") == "params-mismatch"


def test_reissued_day_signed_by_the_clerk_is_refused():
    w, _ = world_with_binding()
    true_files = series(w, [D1, D2, D3])
    pin3 = reader_pin(w.params, D3, true_files[-1]["sha256"])
    reissued = series(World.__new__(World), [D1, D2, D3], same_clerk_empty_register(w))
    # the re-issue is Clerk-signed and self-consistent: without the sha it would pass
    assert reissued[1]["entries"] == [] and reissued[1]["checkpoint"]["signer"] == w.clerk.address
    check_day_file_chain(reissued, TestVerifier(), **pin3 | {"through_day_sha256": reissued[-1]["sha256"]})
    # against the pin published before, it is refused
    assert code_of(check_day_file_chain, reissued, TestVerifier(), **pin3) == "bad-day-chain"
    check_day_file_chain(true_files, TestVerifier(), **pin3)


def test_earlier_pins_kept_by_the_reader_are_checked():
    w, _ = world_with_binding()
    files = series(w, [D1, D2, D3])
    pin = reader_pin(w.params, D3, files[-1]["sha256"])
    v = TestVerifier()
    check_day_file_chain(files, v, **pin, earlier_pins={D1: files[0]["sha256"], D2: files[1]["sha256"]})
    assert code_of(check_day_file_chain, files, v, **pin, earlier_pins={D2: files[0]["sha256"]}) == "bad-day-chain"
    assert code_of(check_day_file_chain, files, v, **pin, earlier_pins={D4: files[0]["sha256"]}) == "bad-day-chain"
    assert code_of(check_day_file_chain, files, v, **pin, earlier_pins={D1: "x"}) == "params-mismatch"


def test_writer_refuses_to_rewrite_a_published_day_with_other_content(tmp_path):
    w, _ = world_with_binding()
    out = tmp_path / "days"
    out.mkdir()
    state = tmp_path / "s.json"
    write_day_file(w.register, D1, out, chain=w.chain(20000, D4), state_path=state)
    other = World()
    with pytest.raises((IntroError, FileExistsError)):
        write_day_file(other.register, D1, out, chain=other.chain(20000, D4), state_path=tmp_path / "o.json")


# ---- K2: wording + stage-then-move ------------------------------------------------------------
def test_not_durable_wording_no_longer_claims_nothing_is_published():
    text = REFUSAL_CODES["not-durable"]
    assert "nothing is published" not in text
    for must in ("may already be visible", "same day", "same state file", "never load another state"):
        assert must in text


def _dirs(tmp_path):
    srv, stage = tmp_path / "srv", tmp_path / "stage"
    srv.mkdir()
    stage.mkdir()
    return srv, stage


def test_mainnet_export_is_staged_outside_then_moved_in(tmp_path):
    w, _ = world_with_binding()
    srv, stage = _dirs(tmp_path)
    path = write_mainnet_public(w.register, srv, stage_dir=stage)
    assert path.parent == srv.resolve() and list(stage.iterdir()) == []
    check_mainnet_public(json.loads(path.read_bytes()), TestVerifier(), **w.mainnet_pin())
    with pytest.raises(TypeError):
        write_mainnet_public(w.register, srv)  # no default: a stage folder is required
    inner = srv / "stage"
    inner.mkdir()
    for bad in (srv, inner, tmp_path, tmp_path / "missing"):  # same, inside, parent of, missing
        assert code_of(write_mainnet_public, w.register, srv, stage_dir=bad) == "stage-not-private"


def test_failed_stage_leaves_the_served_file_untouched(tmp_path, monkeypatch):
    w, _ = world_with_binding()
    srv, stage = _dirs(tmp_path)
    (srv / "intro-mainnet-public.json").write_bytes(b"old")
    real = os.fsync

    def fail_files(fd):
        if not os.path.isdir(f"/proc/self/fd/{fd}"):
            raise OSError(5, "injected file fsync failure")
        return real(fd)
    monkeypatch.setattr(report.os, "fsync", fail_files)
    assert code_of(write_mainnet_public, w.register, srv, stage_dir=stage) == "not-durable"
    monkeypatch.setattr(report.os, "fsync", real)

    def no_move(a, b):
        raise OSError(18, "injected cross-device")
    monkeypatch.setattr(report.os, "replace", no_move)
    assert code_of(write_mainnet_public, w.register, srv, stage_dir=stage) == "stage-not-private"
    assert (srv / "intro-mainnet-public.json").read_bytes() == b"old"
    assert list(stage.iterdir()) == [] and sorted(p.name for p in srv.iterdir()) == ["intro-mainnet-public.json"]


# ---- K3: valid hotkey addresses + direct previous-day link ------------------------------------
def test_mainnet_rows_with_invalid_hotkeys_are_refused_even_if_clerk_signed():
    w, _ = world_with_binding()
    pub = w.register.mainnet_public()
    pin = w.mainnet_pin()
    for field in ("introducer_hotkey", "newcomer_hotkey"):
        bad = copy.deepcopy(pub)
        bad["bindings"][0][field] = "not-an-address"
        body = mainnet_signed_body(w.params.netuid, w.params.network_genesis, w.params.sha256, bad["bindings"])
        bad["clerk_signature"] = seal(body, DOMAIN_INTRO_MAINNET, signer=w.clerk.address, key_type="ed25519",
                                      sign=w.clerk.sign).to_dict()
        bad["sha256"] = report.hash_canonical({k: v for k, v in bad.items() if k != "sha256"})
        assert code_of(check_mainnet_public, bad, TestVerifier(), **pin) == "bad-mainnet-public"
    check_mainnet_public(pub, TestVerifier(), **pin)


def test_writer_checks_the_previous_file_is_that_day(tmp_path):
    w = World()
    a = w.citizen()
    w.lodge(w.card(a, TestKey().address), 10, D1)  # entries on D1 only; D2 is an empty day
    out = tmp_path / "days"
    out.mkdir()
    state = tmp_path / "s.json"
    p1 = write_day_file(w.register, D1, out, chain=w.chain(20000, D4), state_path=state)
    # the D1 body (same head, valid Clerk checkpoint) placed under the D2 name
    (out / f"intro-register-{D2}.json").write_bytes(p1.read_bytes())
    assert code_of(write_day_file, w.register, D3, out, chain=w.chain(20000, D4), state_path=state) == "bad-day-chain"
    assert not (out / f"intro-register-{D3}.json").exists()
