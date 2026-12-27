"""CLERK FIX ROUND 2 (GO an owner ruling): raw I/O errors on every command, pin-log fault retry, full
re-verification of replayed filings + idempotent expire, exact-0600 key on the fd, exact folder
modes, served allowlist, pinned deployment config. Synthetic keys + fakes only; no network."""

from __future__ import annotations

import errno
import json
import os
import stat as st

import pytest

from roa.introduction import clerk as C
from roa.introduction import report
from roa.introduction import signer_file as SF
from roa.introduction.envelope import DOMAIN_INTRO_CANCEL, seal
from roa.introduction.errors import IntroError
from roa.introduction.records import build_cancel

from test_intro_l0_clerk import D1, D2, D3, closed_two, e, lodge_one  # noqa: F401  (fixture e)
from test_intro_l0_plugins import FakeKP, keyfile

ENOSPC = OSError(errno.ENOSPC, "No space left on device")


def _fault_open(monkeypatch, needle):
    real = os.open

    def fake(path, *a, **k):
        if needle in os.fspath(path):
            raise ENOSPC
        return real(path, *a, **k)
    monkeypatch.setattr(report.os, "open", fake)  # report.os is os: every module sees it
    return real


def _not_durable(capsys):
    out = capsys.readouterr()
    assert out.out == "" and "Traceback" not in out.err
    ev = json.loads(out.err.strip().splitlines()[-1])
    assert ev["event"] == "not-durable" and ev["remedy"], ev
    return ev


# ---- (a) raw OSError from report.py write paths -> exit 4 + remedy, every command ----------
def test_file_state_write_oserror_exit4(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    f = e.filing("lodge", card)
    real = _fault_open(monkeypatch, ".intro-state.json.")  # report._replace_atomic os.open
    capsys.readouterr()
    assert e.run("file", f) == C.EXIT_NOT_DURABLE
    _not_durable(capsys)
    monkeypatch.setattr(report.os, "open", real)
    assert e.run("file", f) == 0 and e.state_entries() == 1


def test_file_state_rename_oserror_exit4(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    f = e.filing("lodge", card)
    real = os.replace
    monkeypatch.setattr(report.os, "replace", lambda *a: (_ for _ in ()).throw(ENOSPC))
    capsys.readouterr()
    assert e.run("file", f) == C.EXIT_NOT_DURABLE
    _not_durable(capsys)
    monkeypatch.setattr(report.os, "replace", real)
    assert e.run("file", f) == 0 and e.state_entries() == 1


def test_close_archive_write_oserror_exit4(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    e.at(8000, D2)
    real = os.link
    monkeypatch.setattr(report.os, "link", lambda *a: (_ for _ in ()).throw(ENOSPC))  # report._write_new
    capsys.readouterr()
    assert e.run("close-day") == C.EXIT_NOT_DURABLE
    _not_durable(capsys)
    assert e.ls("archive") == []
    monkeypatch.setattr(report.os, "link", real)
    assert e.run("close-day") == 0 and e.ls("archive") == [f"intro-register-{D1}.json"]


def test_serve_copy_oserror_exit4(e, monkeypatch, capsys):
    closed_two(e)
    real = C.shutil.copyfileobj
    monkeypatch.setattr(C.shutil, "copyfileobj", lambda *a: (_ for _ in ()).throw(ENOSPC))
    capsys.readouterr()
    assert e.run("serve") == C.EXIT_NOT_DURABLE
    _not_durable(capsys)
    monkeypatch.setattr(C.shutil, "copyfileobj", real)
    assert e.run("serve") == 0 and len(e.ls("served")) == 2


def test_check_and_status_oserror_exit4(e, monkeypatch, capsys):
    real = _fault_open(monkeypatch, C.LOCK_NAME)  # check takes the lock
    capsys.readouterr()
    assert e.run("check") == C.EXIT_NOT_DURABLE
    _not_durable(capsys)
    monkeypatch.setattr(report.os, "open", real)
    real_iter = type(e.root).iterdir
    monkeypatch.setattr(type(e.root), "iterdir",
                        lambda self: (_ for _ in ()).throw(PermissionError(errno.EACCES, "denied")))
    assert e.run("status") == C.EXIT_NOT_DURABLE
    _not_durable(capsys)
    monkeypatch.setattr(type(e.root), "iterdir", real_iter)
    assert e.run("status") == 0


# ---- (b) save_pins post-rename dir-fsync fault (os level) -> bare re-run, SAME day ----------
def test_pin_log_dir_fsync_fault_bare_rerun_same_day(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    e.at(8000, D3)
    priv = (e.root / "private").resolve()
    real = os.fsync

    def fault(fd):
        pins = priv / C.PINS_NAME
        if st.S_ISDIR(os.fstat(fd).st_mode) and pins.exists() and D1 in json.loads(pins.read_bytes()):
            raise OSError(errno.EIO, "injected dir fsync")
        return real(fd)
    monkeypatch.setattr(C.os, "fsync", fault)
    capsys.readouterr()
    assert e.run("close-day") == C.EXIT_NOT_DURABLE
    _not_durable(capsys)
    assert D1 in json.loads((priv / C.PINS_NAME).read_bytes()) and (priv / C.PENDING_NAME).exists()
    monkeypatch.setattr(C.os, "fsync", real)
    assert e.run("close-day") == 0
    assert json.loads(capsys.readouterr().out)["closed"] == D1  # SAME day, never D2
    assert not (priv / C.PENDING_NAME).exists()
    assert e.run("close-day") == 0 and json.loads(capsys.readouterr().out)["closed"] == D2


def test_pin_log_rename_fault_bare_rerun_same_day(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    e.at(8000, D3)
    real = os.replace

    def fault(src, dst, *a, **k):
        if os.fspath(dst).endswith(C.PINS_NAME):
            raise ENOSPC
        return real(src, dst, *a, **k)
    monkeypatch.setattr(C.os, "replace", fault)
    assert e.run("close-day") == C.EXIT_NOT_DURABLE
    monkeypatch.setattr(C.os, "replace", real)
    capsys.readouterr()
    assert e.run("close-day") == 0 and json.loads(capsys.readouterr().out)["closed"] == D1


# ---- (c) replayed filings fully re-verified; expire idempotent -------------------------------
def _tamper_sig(env):
    s = env["signature"]
    return {**env, "signature": s[:-1] + ("0" if s[-1] != "0" else "1")}


def test_replayed_lodge_reverified(e, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    capsys.readouterr()
    assert e.run("file", e.filing("lodge", _tamper_sig(card))) == C.EXIT_REFUSED
    out = capsys.readouterr()
    assert out.out == "" and "replay-mismatch" in out.err
    junk = {"payload_sha256": card["payload_sha256"]}  # a known digest alone never gets a receipt
    assert e.run("file", e.filing("lodge", junk)) == C.EXIT_REFUSED
    out = capsys.readouterr()
    assert out.out == "" and "bad-envelope" in out.err
    assert e.run("file", e.filing("lodge", card)) == 0
    assert json.loads(capsys.readouterr().out)["replayed"] is True
    assert e.state_entries() == 1


def test_replayed_bind_and_cancel_reverified(e, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    e.at(7300, D1)
    e.member(n, block=7300)
    e.at(7400, D1)
    acc = e.accept(n, card)
    assert e.run("file", e.filing("bind", acc)) == 0
    count = e.state_entries()
    capsys.readouterr()
    assert e.run("file", e.filing("bind", _tamper_sig(acc))) == C.EXIT_REFUSED
    assert "replay-mismatch" in capsys.readouterr().err
    assert e.run("file", e.filing("bind", acc)) == 0
    assert json.loads(capsys.readouterr().out)["replayed"] is True
    # the bound card left the pending store: a replayed lodge is checked against the bind entry copy
    assert e.run("file", e.filing("lodge", _tamper_sig(card))) == C.EXIT_REFUSED
    assert e.run("file", e.filing("lodge", card)) == 0
    assert e.state_entries() == count
    # cancel: second card, cancel it, replay tampered / genuine
    n2 = type(a)()
    card2 = e.card(a, n2)
    assert e.run("file", e.filing("lodge", card2)) == 0
    rec = build_cancel(e.params, introducer=a.address, card_sha256=card2["payload_sha256"])
    cancel = seal(rec, DOMAIN_INTRO_CANCEL, signer=a.address, key_type="ed25519", sign=a.sign).to_dict()
    assert e.run("file", e.filing("cancel", cancel)) == 0
    capsys.readouterr()
    assert e.run("file", e.filing("cancel", _tamper_sig(cancel))) == C.EXIT_REFUSED
    assert "replay-mismatch" in capsys.readouterr().err
    assert e.run("file", e.filing("cancel", cancel)) == 0
    assert json.loads(capsys.readouterr().out)["replayed"] is True
    # cancelled card: no stored envelope copy left -> signature checked under the recorded signer
    assert e.run("file", e.filing("lodge", _tamper_sig(card2))) == C.EXIT_REFUSED
    assert "bad-signature" in capsys.readouterr().err
    assert e.run("file", e.filing("lodge", card2)) == 0


def test_expire_is_idempotent_and_takes_no_envelope(e, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    capsys.readouterr()
    assert e.run("file", e.filing("expire", card)) == C.EXIT_REFUSED
    assert "an expire filing holds no envelope" in capsys.readouterr().err
    e.at(10 ** 7, D1)
    assert e.run("file", e.filing("expire", None)) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["expired"] == [card["payload_sha256"]] and first["pending"] == 0
    n_entries = e.state_entries()
    assert e.run("file", e.filing("expire", None)) == 0  # re-run: same state, nothing closed twice
    again = json.loads(capsys.readouterr().out)
    assert again["expired"] == [] and again["pending"] == 0 and e.state_entries() == n_entries


# ---- (d) key file: exactly 0600, checked on the opened fd -----------------------------------
@pytest.mark.parametrize("mode", [0o400, 0o200, 0o700, 0o640])
def test_key_exact_0600(e, tmp_path, mode):
    os.chmod(e.key, mode)
    with pytest.raises(C.ClerkRefused):
        C.check_key_file(e.key)
    p = keyfile(tmp_path, {"key_type": "ed25519", "secret_seed": "0x" + "11" * 32}, mode=mode)
    if mode & 0o400:
        with pytest.raises(IntroError):
            SF.load_signer(p, keypair_factory=FakeKP)
    os.chmod(e.key, 0o600)


def test_key_loader_no_path_stat(tmp_path, monkeypatch):
    p = keyfile(tmp_path, {"key_type": "ed25519", "secret_seed": "0x" + "11" * 32})
    real = os.stat

    def no_path_stat(path, *a, **k):
        if os.fspath(path) == os.fspath(p):
            raise AssertionError("stat on the key path (must be fstat on the opened fd)")
        return real(path, *a, **k)
    monkeypatch.setattr(SF.os, "stat", no_path_stat)
    assert SF.load_signer(p, keypair_factory=FakeKP).key_type == "ed25519"
    SF.check_file(p)


# ---- (e) config pinned, exact folder modes, served allowlist -------------------------------
def test_config_sha_pinned(e, capsys):
    good = e.cfg_sha()
    e.write_cfg(allow_finney=False)  # any byte change = another config
    capsys.readouterr()
    assert C.main(["--config", str(e.cfg_path), "--config-sha256", good, "status"]) == C.EXIT_CONFIG
    assert "config-sha-mismatch" in capsys.readouterr().err
    assert C.main(["--config", str(e.cfg_path), "--config-sha256", "ab", "status"]) == C.EXIT_CONFIG
    with pytest.raises(SystemExit):  # no pin given: refused by the CLI
        C.main(["--config", str(e.cfg_path), "status"])
    assert e.run("status") == 0


@pytest.mark.parametrize("d,mode", [("private", 0o750), ("archive", 0o500), ("stage", 0o711),
                                    ("served", 0o755), ("served", 0o777)])
def test_folder_modes_exact(e, capsys, d, mode):
    os.chmod(e.root / d, mode)
    capsys.readouterr()
    assert e.run("status") == C.EXIT_CONFIG
    assert "mode exactly" in capsys.readouterr().err
    os.chmod(e.root / d, 0o700)


def test_served_web_mode_only_when_named(e):
    os.chmod(e.root / "served", 0o755)
    e.write_cfg(served_dir_mode="0755")
    assert e.run("status") == 0
    e.write_cfg(served_dir_mode="0777")
    assert e.run("status") == C.EXIT_CONFIG


def test_served_allowlist_reports_never_deletes(e, capsys):
    closed_two(e)
    (e.root / "served" / "index.html").write_text("x")
    (e.root / "served" / "intro-register-1999-01-01.json").write_text("{}")
    capsys.readouterr()
    assert e.run("serve") == 0
    out = capsys.readouterr()
    stray = ["index.html", "intro-register-1999-01-01.json"]
    assert json.loads(out.out)["stray"] == stray and "served-stray" in out.err
    assert e.run("status") == 0
    assert json.loads(capsys.readouterr().out)["stray"] == stray
    assert set(stray) <= set(e.ls("served"))  # never deleted
