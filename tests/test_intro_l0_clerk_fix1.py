"""CLERK FIX ROUND 1 (GO an owner ruling): check under the lock, incomplete history refused,
post-rename retries re-prove durability, mainnet = projection only, low items, clean refusals.
Synthetic keys + fakes only; no network."""

from __future__ import annotations

import fcntl
import json
import os

import pytest

from roa.introduction import chain_finalized as CF
from roa.introduction import clerk as C
from roa.introduction import signer_file as SF
from roa.introduction.errors import IntroError

from test_intro_l0_clerk import D1, D2, D3, closed_two, e, lodge_one  # noqa: F401  (fixture e)
from test_intro_l0_plugins import WORLD, FakeKP, FakeSubstrate, keyfile, src


# ---- (1) check takes the Clerk lock ---------------------------------------------------------
def test_check_takes_the_lock(e):
    assert "check" in C.WRITES
    fd = os.open(e.root / "private" / C.LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        r = e.cli("check")
        assert r.returncode == C.EXIT_LOCK and "lock-held" in r.stderr
        assert e.run("status") == 0  # status stays read-only and lock-free
    finally:
        os.close(fd)
    assert e.run("check") == 0


# ---- (2) incomplete member history is refused ----------------------------------------------
def _code(fn):
    with pytest.raises(IntroError) as exc:
        fn()
    return exc.value.code


def test_history_start_after_head_refused():
    assert _code(lambda: src(FakeSubstrate(WORLD, head=140), history_from_block=500).finalized_read()) \
        == "history-missing"


def test_history_cache_coverage_mismatch_and_regressed_watermark_refused(tmp_path):
    hf = tmp_path / "hist.json"
    src(FakeSubstrate(WORLD, head=140), history_file=str(hf)).finalized_read()
    # cache made from block 100; config now says 50 -> refused, not merged
    assert _code(lambda: src(FakeSubstrate(WORLD, head=150), history_file=str(hf),
                             history_from_block=50).finalized_read()) == "history-missing"
    # finalized head behind the cache watermark -> refused
    assert _code(lambda: src(FakeSubstrate(WORLD, head=130), history_file=str(hf)).finalized_read()) \
        == "history-missing"


def test_history_keeps_every_owner():
    world = {**WORLD, 130: {"keys": {0: "hA", 1: "hC"}, "owner": {"hA": "cX", "hC": "cC"}, "reg": {0: 100, 1: 125}}}
    r = src(FakeSubstrate(world, head=140)).finalized_read()
    assert {"cA", "cX"} <= r.history.coldkeys
    assert sorted(h.coldkey for h in r.history if h.hotkey == "hA") == ["cA", "cX"]


def test_clerk_refuses_history_missing_a_current_member(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    real = C.Clerk.read

    def short(self):
        r = self.source.finalized_read()
        r.history = C.MemberHistory(())  # a source that returns an incomplete history
        self.source.finalized_read = lambda: r
        return real(self)
    monkeypatch.setattr(C.Clerk, "read", short)
    capsys.readouterr()
    assert e.run("file", e.filing("lodge", card)) == C.EXIT_REFUSED
    assert "history-missing" in capsys.readouterr().err and e.state_entries() == 0


# ---- (3) post-rename retries prove durability -----------------------------------------------
def test_close_pin_dir_fault_retry_finishes_same_day(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    e.at(8000, D3)
    real = C._fsync_dir
    priv = (e.root / "private").resolve()

    def fault(path):
        if path == priv and (priv / C.PINS_NAME).exists() and (priv / C.PENDING_NAME).exists():
            raise OSError(5, "injected dir")
        return real(path)
    monkeypatch.setattr(C, "_fsync_dir", fault)
    assert e.run("close-day") == C.EXIT_NOT_DURABLE
    assert (priv / C.PINS_NAME).exists() and (priv / C.PENDING_NAME).exists()  # visible, unproven
    capsys.readouterr()
    assert e.run("serve") == C.EXIT_CHAIN and "close-pending" in capsys.readouterr().err
    assert e.ls("served") == []
    assert e.run("close-day", "--day", D2) == C.EXIT_REFUSED  # another day refused while pending
    monkeypatch.setattr(C, "_fsync_dir", real)
    capsys.readouterr()
    assert e.run("close-day") == 0
    assert json.loads(capsys.readouterr().out)["closed"] == D1  # SAME day, not the next one
    assert not (priv / C.PENDING_NAME).exists()
    assert e.run("serve") == 0 and e.ls("served") == [f"intro-register-{D1}.json"]


def test_serve_dir_fault_retry_reproves(e, monkeypatch, capsys):
    closed_two(e)
    real = C._fsync_dir
    served = (e.root / "served").resolve()
    calls = {"fault": 0, "served": 0, "prove": 0}

    def fault(path):
        if path == served:
            calls["served"] += 1
            if calls["fault"] == 0:
                calls["fault"] = 1
                raise OSError(5, "injected dir")
        return real(path)
    monkeypatch.setattr(C, "_fsync_dir", fault)
    assert e.run("serve") == C.EXIT_NOT_DURABLE
    assert e.ls("served") == [f"intro-register-{D1}.json"]  # renamed, unproven
    real_prove = C._prove_file

    def prove(path, sha):
        calls["prove"] += 1
        return real_prove(path, sha)
    monkeypatch.setattr(C, "_prove_file", prove)
    calls["served"] = 0
    assert e.run("serve") == 0
    assert calls["prove"] == 2 and calls["served"] >= 1  # existing file fsynced + sha re-checked, dir fsynced
    pins = json.loads((e.root / "private" / C.PINS_NAME).read_bytes())
    (e.root / "private" / C.PINS_NAME).write_text(json.dumps({**pins, D1: "00" * 32}))
    assert e.run("serve") == C.EXIT_CHAIN  # a byte-identical served file is still checked against the pin


# ---- (4) mainnet = minimized projection only ------------------------------------------------
def test_mainnet_serve_writes_projection_only(e):
    closed_two(e)
    e.write_cfg(served_mainnet_dir=str(e.root / "mainnet"), mainnet_export_enabled=True)
    assert e.run("serve", "--mainnet") == 0
    assert e.ls("mainnet") == ["intro-mainnet-public.json"] and e.ls("served") == []


def test_finney_plain_serve_refused(e, capsys):
    closed_two(e)
    e.write_cfg(network="finney", allow_finney=True)
    capsys.readouterr()
    assert e.run("serve") == C.EXIT_REFUSED
    assert "mainnet-projection-only" in capsys.readouterr().err and e.ls("served") == []


# ---- (5) low items -----------------------------------------------------------------------------
def test_key_file_symlink_refused_by_nofollow(e, tmp_path, monkeypatch):
    real = e.root / "private" / "real.key"
    os.replace(e.key, real)
    os.symlink(real, e.key)
    with pytest.raises(C.ClerkRefused):
        C.check_key_file(e.key)
    monkeypatch.setattr(SF, "check_file", lambda p: None)  # even if the path check is skipped
    with pytest.raises(IntroError) as exc:
        SF.load_signer(e.key, keypair_factory=FakeKP)
    assert exc.value.code == "clerk-signer-missing"


def test_signer_sign_error_is_sanitized(tmp_path):
    k = SF.load_signer(keyfile(tmp_path, {"key_type": "sr25519", "secret_seed": "0x" + "11" * 32}),
                       keypair_factory=FakeKP)

    class Boom:
        ss58_address = k.address

        def sign(self, m):
            raise RuntimeError("secret-ish detail")
    bad = SF.ClerkKey(Boom(), "sr25519")
    with pytest.raises(IntroError) as exc:
        bad.sign(b"x")
    assert "secret-ish" not in str(exc.value)


def test_history_cache_owner_corrupt_symlink_refused(tmp_path, monkeypatch):
    hf = tmp_path / "hist.json"
    src(FakeSubstrate(WORLD, head=140), history_file=str(hf)).finalized_read()
    good = hf.read_bytes()
    monkeypatch.setattr(CF.os, "geteuid", lambda: os.getuid() + 1)
    assert _code(lambda: src(FakeSubstrate(WORLD, head=150), history_file=str(hf)).finalized_read()) \
        == "history-missing"
    monkeypatch.undo()
    hf.write_text("{not json")
    assert _code(lambda: src(FakeSubstrate(WORLD, head=150), history_file=str(hf)).finalized_read()) \
        == "history-missing"
    hf.write_text(json.dumps({**json.loads(good), "records": {"hA": []}}))
    assert _code(lambda: src(FakeSubstrate(WORLD, head=150), history_file=str(hf)).finalized_read()) \
        == "history-missing"
    other = tmp_path / "other.json"
    other.write_bytes(good)
    os.chmod(other, 0o600)
    hf.unlink()
    os.symlink(other, hf)
    assert _code(lambda: src(FakeSubstrate(WORLD, head=150), history_file=str(hf)).finalized_read()) \
        == "history-missing"


def test_served_stray_reported_never_deleted(e, capsys):
    closed_two(e)
    (e.root / "served" / "stray.txt").write_text("x")
    capsys.readouterr()
    assert e.run("serve") == 0
    io = capsys.readouterr()
    assert json.loads(io.out)["stray"] == ["stray.txt"] and "served-stray" in io.err
    assert (e.root / "served" / "stray.txt").read_text() == "x"


def test_raw_oserror_is_clean_not_durable(e, monkeypatch, capsys):
    closed_two(e)

    def boom(self):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(C.Clerk, "archive_days", boom)
    capsys.readouterr()
    assert e.run("serve") == C.EXIT_NOT_DURABLE
    err = capsys.readouterr().err
    assert "not-durable" in err and "re-run the same step" in err and "Traceback" not in err


# ---- (6) review: unexpected missing value = clean refusal ---------------------------------------
def test_missing_saved_entry_is_clean_refusal(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    real = C._existing_entry
    seen = {"n": 0}

    def flaky(reg, kind, env):
        seen["n"] += 1
        return None if seen["n"] > 1 else real(reg, kind, env)
    monkeypatch.setattr(C, "_existing_entry", flaky)
    capsys.readouterr()
    assert e.run("file", e.filing("lodge", card)) == C.EXIT_REFUSED
    io = capsys.readouterr()
    assert "internal-missing" in io.err and io.out == ""


def test_unexpected_value_is_clean_refusal(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)

    def bad(self):
        raise KeyError("block")
    monkeypatch.setattr(C.Clerk, "read", bad)
    capsys.readouterr()
    assert e.run("file", e.filing("lodge", card)) == C.EXIT_REFUSED
    assert "unexpected-value" in capsys.readouterr().err
