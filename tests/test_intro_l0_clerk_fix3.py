"""CLERK FIX ROUND 3 (GO an owner ruling): close-day marker before the day file (UTC midnight retries),
params + history settings pinned, history cache confined to the private folder and exact 0600,
0750 served mode, key-file parent folders, served sha recomputed from content, served_mainnet_dir
checked, chain transport errors = chain-read-missing. Synthetic keys + fakes only; no network."""

from __future__ import annotations

import errno
import hashlib
import json
import os

import pytest

from roa.introduction import chain_finalized as CF
from roa.introduction import clerk as C
from roa.introduction import report
from roa.introduction.errors import IntroError

from test_intro_l0_clerk import D1, D2, D3, closed_two, e, lodge_one  # noqa: F401  (fixture e)
from test_intro_l0_plugins import WORLD, FakeSubstrate, src


def _out(capsys):
    return json.loads(capsys.readouterr().out)


def _marker(e):
    p = e.root / "private" / C.PENDING_NAME
    return json.loads(p.read_bytes())["day"] if p.exists() else None


# ---- R1: the chosen day is recorded before write_day_file; retries cross UTC midnight -----
def test_first_empty_close_fault_then_midnight_retry_finishes_same_day(e, monkeypatch, capsys):
    e.at(500, D2)  # empty register: default day = chain day - 1 = D1
    real_link = report.os.link

    def boom(a, b, *k, **kw):
        if "intro-register-" in os.fspath(b):
            raise OSError(errno.EIO, "injected link")
        return real_link(a, b, *k, **kw)
    monkeypatch.setattr(report.os, "link", boom)
    assert e.run("close-day") == C.EXIT_NOT_DURABLE
    assert _marker(e) == D1 and e.ls("archive") == []  # sealed in state, no file, marker names D1
    monkeypatch.setattr(report.os, "link", real_link)
    e.at(9000, D3)  # UTC midnight passed before the bare retry
    capsys.readouterr()
    assert e.run("close-day") == 0
    assert _out(capsys)["closed"] == D1 and _marker(e) is None  # SAME day, never D2
    assert e.run("close-day") == 0 and _out(capsys)["closed"] == D2
    assert e.run("serve") == 0


def test_marker_unlink_dir_fsync_fault_cannot_advance_day(e, monkeypatch, capsys):
    e.at(500, D2)
    real = C._fsync_dir
    priv = (e.root / "private").resolve()

    def fault(path):
        if path == priv and (priv / C.PINS_NAME).exists() and not (priv / C.PENDING_NAME).exists():
            raise OSError(errno.EIO, "injected dir")
        return real(path)
    monkeypatch.setattr(C, "_fsync_dir", fault)
    capsys.readouterr()
    assert e.run("close-day") == 0  # the close is committed (pin proven); cleanup fault is logged
    out = capsys.readouterr()
    rec = json.loads(out.out)
    assert rec["closed"] == D1 and rec["marker_cleared"] is False
    assert "close-marker-clear-not-durable" in out.err
    monkeypatch.setattr(C, "_fsync_dir", real)
    # a crash brings the unlinked marker back; midnight passes; the bare retry finishes D1 again
    (priv / C.PENDING_NAME).write_text(json.dumps({"day": D1}))
    e.at(9000, D3)
    assert e.run("close-day") == 0 and _out(capsys)["closed"] == D1 and _marker(e) is None
    assert e.run("close-day") == 0 and _out(capsys)["closed"] == D2


def test_marker_unlink_fault_keeps_marker_and_retry_same_day(e, monkeypatch, capsys):
    e.at(500, D2)
    real_unlink = type(e.root).unlink

    def unlink(self, *a, **k):
        if self.name == C.PENDING_NAME:
            raise OSError(errno.EIO, "injected unlink")
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(type(e.root), "unlink", unlink)
    assert e.run("close-day") == C.EXIT_NOT_DURABLE and _marker(e) == D1
    monkeypatch.setattr(type(e.root), "unlink", real_unlink)
    e.at(9000, D3)
    capsys.readouterr()
    assert e.run("close-day") == 0 and _out(capsys)["closed"] == D1


def test_refused_close_leaves_no_marker(e, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0  # an entry on D1
    assert e.run("close-day", "--day", D1) == C.EXIT_REFUSED  # day-open: before any marker
    assert _marker(e) is None
    e.at(9000, D3)
    capsys.readouterr()
    assert e.run("close-day", "--day", D2) == C.EXIT_REFUSED  # D1 has entries, no file: bad-day-chain
    assert "bad-day-chain" in capsys.readouterr().err and _marker(e) is None
    assert e.run("close-day") == 0 and _out(capsys)["closed"] == D1


# ---- R2: params pinned by its own sha256; history settings pinned -------------------------
def test_params_file_pinned_by_sha256(e, capsys):
    e.write_cfg(params_sha256="00" * 32)
    capsys.readouterr()
    assert e.run("status") == C.EXIT_CONFIG and "params-sha-mismatch" in capsys.readouterr().err
    e.write_cfg(params_sha256="XY")
    assert e.run("status") == C.EXIT_CONFIG
    cfg = {k: v for k, v in e.cfg.items() if k != "params_sha256"}
    e.cfg_path.write_text(json.dumps(cfg))
    assert e.run("status") == C.EXIT_CONFIG  # required key
    e.write_cfg()
    assert e.run("status") == 0


def _default_cfg(e, **opts):
    o = {"endpoint": "ws://127.0.0.1:1", "history_from_block": 0, **opts}
    e.write_cfg(chain_source={"factory": C.DEFAULT_CHAIN_SOURCE, "options": o})
    return e.cfg_path, e.cfg_sha()


def _cfg_code(e, **opts):
    try:
        C.load_config(*_default_cfg(e, **opts))
    except C.ClerkRefused as exc:
        return exc.code
    return "ok"


def test_default_source_needs_pinned_history_start(e):
    assert _cfg_code(e) == "ok"
    e.write_cfg(chain_source={"factory": C.DEFAULT_CHAIN_SOURCE, "options": {"endpoint": "ws://127.0.0.1:1"}})
    with pytest.raises(C.ClerkRefused):
        C.load_config(e.cfg_path, e.cfg_sha())


def test_history_cache_sampling_policy_pinned(tmp_path):
    hf = tmp_path / "h.json"
    src(FakeSubstrate(WORLD, head=140), history_file=str(hf)).finalized_read()
    with pytest.raises(IntroError) as ei:
        src(FakeSubstrate(WORLD, head=150), history_file=str(hf), history_stride=5).finalized_read()
    assert ei.value.code == "history-missing"
    src(FakeSubstrate(WORLD, head=150), history_file=str(hf)).finalized_read()  # same policy: ok


# ---- R5: history_file confined to private_dir, exact 0600 ---------------------------------
def test_history_file_confined_to_private(e):
    priv = e.root / "private"
    assert _cfg_code(e, history_file=str(priv / "intro-history.json")) == "ok"
    for bad in (e.root / "h.json", e.root / "archive" / "h.json", e.root / "served" / "h.json",
                priv / C.STATE_NAME, priv / C.PINS_NAME, priv / C.PENDING_NAME, priv / C.LOCK_NAME,
                priv / ".hidden.json", priv / "clerk.key", priv / "sub" / "h.json"):
        assert _cfg_code(e, history_file=str(bad)) == "bad-config", bad


@pytest.mark.parametrize("mode", [0o400, 0o700, 0o640])
def test_history_cache_exact_0600(tmp_path, mode):
    hf = tmp_path / "h.json"
    src(FakeSubstrate(WORLD, head=140), history_file=str(hf)).finalized_read()
    assert os.stat(hf).st_mode & 0o777 == 0o600
    os.chmod(hf, mode)
    with pytest.raises(IntroError) as ei:
        src(FakeSubstrate(WORLD, head=150), history_file=str(hf)).finalized_read()
    assert ei.value.code == "history-missing"


# ---- R3: 0750 positive; key-file parent folders --------------------------------------------
def test_served_mode_0750_positive(e):
    os.chmod(e.root / "served", 0o750)
    assert e.run("status") == C.EXIT_CONFIG  # not named: refused
    e.write_cfg(served_dir_mode="0750")
    assert e.run("status") == 0
    closed_two(e)
    assert e.run("serve") == 0 and len(e.ls("served")) == 2


def test_key_file_parent_folders_checked(e, capsys):
    sub = e.root / "private" / "keys"
    sub.mkdir()
    key = sub / "clerk.key"
    key.write_bytes(e.key.read_bytes())
    os.chmod(key, 0o600)
    e.write_cfg(clerk_key_file=str(key))
    for mode, ok in ((0o700, True), (0o777, False), (0o770, False), (0o1777, True)):
        os.chmod(sub, mode)
        capsys.readouterr()
        rc = e.run("status")
        assert (rc == 0) is ok, (oct(mode), rc)
        if not ok:
            assert "key-file" in capsys.readouterr().err
    os.chmod(sub, 0o700)


# ---- R4: serve recomputes each served file's sha256 from its content ------------------------
def test_served_sha_recomputed_from_content(e):
    closed_two(e)
    assert e.run("serve") == 0
    pins = json.loads((e.root / "private" / C.PINS_NAME).read_bytes())
    dest = e.root / "served" / f"intro-register-{D1}.json"
    body = json.loads(dest.read_bytes())
    body["entries"] = []  # content changed, declared sha256 field kept
    body["counts"] = {k: 0 for k in body["counts"]}
    tampered = e.root / "tampered.json"
    tampered.write_text(json.dumps(body))
    assert C._content_sha(tampered.read_bytes()) is None
    with pytest.raises(C.ClerkRefused):
        C._prove_file(tampered, pins[D1])
    C._prove_file(dest, pins[D1])  # the genuine file passes


# ---- review: served_mainnet_dir checked like the other folders ---------------------------------
def test_served_mainnet_dir_checked(e, capsys):
    e.write_cfg(served_mainnet_dir=str(e.root / "mainnet"))
    assert e.run("status") == 0
    os.chmod(e.root / "mainnet", 0o755)
    capsys.readouterr()
    assert e.run("status") == C.EXIT_CONFIG and "mode exactly" in capsys.readouterr().err
    os.chmod(e.root / "mainnet", 0o700)
    inner = e.root / "served" / "m"
    inner.mkdir(mode=0o700)
    e.write_cfg(served_mainnet_dir=str(inner))
    assert e.run("status") == C.EXIT_CONFIG
    e.write_cfg(served_mainnet_dir=str(e.root / "missing"))
    assert e.run("status") == C.EXIT_CONFIG


# ---- review F1: transport errors = chain-read-missing (exit 5), never exit 1 / 4 ---------------
class DownSubstrate(FakeSubstrate):
    def __init__(self, exc, *a, **k):
        super().__init__(*a, **k)
        self.exc = exc

    def rpc_request(self, method, params):
        raise self.exc


@pytest.mark.parametrize("exc", [ConnectionRefusedError(111, "refused"), TimeoutError("t"), RuntimeError("ws")])
def test_source_transport_error_is_chain_read_missing(exc):
    with pytest.raises(IntroError) as ei:
        src(DownSubstrate(exc, WORLD, head=140)).finalized_read()
    assert ei.value.code == "chain-read-missing"
    with pytest.raises(IntroError) as ei:
        CF.FinalizedChainSource("test", 615, {"endpoint": "ws://127.0.0.1:1"},
                                substrate_factory=lambda url: (_ for _ in ()).throw(exc))
    assert ei.value.code == "chain-read-missing"


@pytest.mark.parametrize("exc", [ConnectionResetError(104, "reset"), RuntimeError("ws closed")])
def test_clerk_transport_error_exit5(e, monkeypatch, capsys, exc):
    a, n, card = lodge_one(e)

    def down(self):
        raise exc
    import test_intro_l0_clerk as T
    monkeypatch.setattr(T.WorldSource, "finalized_read", down)
    for args in (("check",), ("file", e.filing("lodge", card)), ("close-day",)):
        capsys.readouterr()
        assert e.run(*args) == C.EXIT_REFUSED, args
        err = capsys.readouterr().err
        assert "chain-read-missing" in err and "not-durable" not in err and "Traceback" not in err
    assert e.state_entries() == 0 and _marker(e) is None
    monkeypatch.setattr(T.WorldSource, "genesis_hash", down)
    capsys.readouterr()
    assert e.run("status") == C.EXIT_REFUSED and "chain-read-missing" in capsys.readouterr().err


def test_usage_line_names_new_flags():
    doc = C.__doc__
    assert "--config-sha256" in doc and "expire" in doc and "served_dir_mode" in doc and "params_sha256" in doc
    assert hashlib.sha256  # stdlib only
