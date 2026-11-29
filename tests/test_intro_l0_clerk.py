"""Clerk runner (roa.introduction.clerk): CLI per command, lock, save-before-receipt, close rules,
serve chain check, not-durable recovery, finney + mainnet export refused by default.

Synthetic keys only (seeded TestKey written to a 0600 file in tmp_path); no network."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from roa.introduction import clerk as C
from roa.introduction import report
from roa.introduction.chain import HistoryRecord, MemberHistory
from roa.introduction.envelope import DOMAIN_INTRO_ACCEPT, DOMAIN_INTRO_CARD, seal
from roa.introduction.params import IntroParams
from roa.introduction.records import build_acceptance, build_card

import _intro_util as U
from _intro_util import FakeMember, FakeMembers, TestKey

GENESIS = "ab" * 32
D1, D2, D3, D4 = "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24"
TREE = Path(__file__).resolve().parent.parent


class SeededKey(TestKey):
    __test__ = False

    def __init__(self, seed: bytes) -> None:  # same derivation as TestKey, fixed seed
        digest = hashlib.sha512(seed).digest()
        a = int.from_bytes(digest[:32], "little")
        a &= (1 << 254) - 8
        a |= 1 << 254
        self._a, self._prefix = a, digest[32:]
        self.public = U._encode(U._mul(a, U._B))
        self.address = "ed25519:" + self.public.hex()
        self.key_type = "ed25519"


def load_signer(path):  # signer_loader plug-in for the tests (reads the 0600 file only)
    return SeededKey(bytes.fromhex(Path(path).read_text().strip()))


class WorldSource:
    """chain_source plug-in: a finalized read from a JSON world file the test controls."""

    def __init__(self, network, netuid, options):
        self.w = json.loads(Path(options["world"]).read_text())
        self.netuid = self.w["netuid"]

    def genesis_hash(self):
        return self.w["genesis"]

    def finalized_read(self):
        w = self.w
        members = FakeMembers(FakeMember(m["uid"], m["hotkey"], m["coldkey"], "ed25519", m["group"])
                              for m in w["members"])

        class R:
            block, day = w["block"], w["day"]
            registration_block_of = staticmethod(w["reg"].get)
            uid_of = staticmethod(lambda hk: None if members.get(hk) is None else members.get(hk).uid)
        R.members = members
        R.history = MemberHistory(HistoryRecord(m["hotkey"], m["coldkey"], m["group"], m["first"]) for m in w["members"])
        return R


def world_source(network, netuid, options):
    return WorldSource(network, netuid, options)


class Env:
    def __init__(self, root: Path):
        self.root = root
        seed = os.urandom(32)
        self.clerk = SeededKey(seed)
        self.params = IntroParams(network_genesis=GENESIS, clerk=self.clerk.address, clerk_key_type="ed25519")
        for d in ("private", "archive", "stage", "served", "mainnet"):
            (root / d).mkdir()
        for d in ("private", "archive", "stage", "served", "mainnet"):  # exact 0700 (FIX2; mainnet FIX3)
            os.chmod(root / d, 0o700)
        self.key = root / "private" / "clerk.key"
        self.key.write_text(seed.hex())
        os.chmod(self.key, 0o600)
        (root / "params.json").write_text(json.dumps(self.params.to_dict()))
        self.world_path = root / "world.json"
        self.world = {"genesis": GENESIS, "netuid": 615, "block": 10, "day": D1, "members": [], "reg": {}}
        self.save_world()
        self.cfg = {"schema": C.CONFIG_SCHEMA, "network": "test", "netuid": 615,
                    "params_file": str(root / "params.json"), "clerk_key_file": str(self.key),
                    "params_sha256": hashlib.sha256((root / "params.json").read_bytes()).hexdigest(),
                    "private_dir": str(root / "private"), "archive_dir": str(root / "archive"),
                    "stage_dir": str(root / "stage"), "served_dir": str(root / "served"),
                    "chain_source": {"factory": "test_intro_l0_clerk:world_source",
                                     "options": {"world": str(self.world_path)}},
                    "signer_loader": "test_intro_l0_clerk:load_signer", "verifier": "_intro_util:TestVerifier"}
        self.write_cfg()
        self._uid = 0
        self.n = 0

    def write_cfg(self, **over):
        self.cfg_path = self.root / "clerk.json"
        self.cfg_path.write_text(json.dumps({**self.cfg, **over}))

    def save_world(self):
        self.world_path.write_text(json.dumps(self.world))

    def at(self, block, day):
        self.world["block"], self.world["day"] = block, day
        self.save_world()

    def member(self, key, block=0, group=""):
        self._uid += 1
        cold = U.coldkey_address()
        self.world["members"].append({"uid": self._uid, "hotkey": key.address, "coldkey": cold, "group": group,
                                      "first": block})
        self.world["reg"][key.address] = block
        self.save_world()
        return cold

    def filing(self, kind, env):
        self.n += 1
        p = self.root / f"filing{self.n}.json"
        p.write_text(json.dumps({"kind": kind, "envelope": env}))
        return str(p)

    def card(self, intro, newcomer):
        cold = next(m["coldkey"] for m in self.world["members"] if m["hotkey"] == intro.address)
        rec = build_card(self.params, introducer=intro.address, introducer_coldkey=cold,
                         newcomer_hotkey=newcomer.address, card_id=os.urandom(16).hex(),
                         created_utc="2026-11-21T10:00:00Z")
        return seal(rec, DOMAIN_INTRO_CARD, signer=intro.address, key_type="ed25519", sign=intro.sign).to_dict()

    def accept(self, newcomer, card):
        cold = next(m["coldkey"] for m in self.world["members"] if m["hotkey"] == newcomer.address)
        rec = build_acceptance(self.params, newcomer_hotkey=newcomer.address, newcomer_coldkey=cold,
                               introducer=json.loads(card["payload"])["introducer"],
                               card_sha256=card["payload_sha256"], accepted_utc="2026-11-21T12:00:00Z")
        return seal(rec, DOMAIN_INTRO_ACCEPT, signer=newcomer.address, key_type="ed25519",
                    sign=newcomer.sign).to_dict()

    def run(self, *args):
        return C.main(["--config", str(self.cfg_path), "--config-sha256", self.cfg_sha(), *args])

    def cfg_sha(self):  # CLERK FIX2: the deployment config is pinned by sha256 at start
        return hashlib.sha256(self.cfg_path.read_bytes()).hexdigest()

    def cli(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        extra = [str(Path(p).resolve()) for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
        env["PYTHONPATH"] = os.pathsep.join([str(TREE), str(TREE / "tests"), *extra])
        return subprocess.run([sys.executable, "-m", "roa.introduction.clerk", "--config", str(self.cfg_path),
                               "--config-sha256", self.cfg_sha(), *args],
                              capture_output=True, text=True, env=env, cwd=str(self.root), timeout=300)

    def state_entries(self):
        p = self.root / "private" / C.STATE_NAME
        return len(json.loads(p.read_bytes())["entries"]) if p.exists() else 0

    def ls(self, d):
        return sorted(os.listdir(self.root / d))


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def lodge_one(e):
    a, n = TestKey(), TestKey()
    e.member(a)
    card = e.card(a, n)
    return a, n, card


# ---- CLI per command (subprocess) --------------------------------------------------------
def test_cli_every_command(e):
    a, n, card = lodge_one(e)
    r = e.cli("file", e.filing("lodge", card))
    assert r.returncode == 0, r.stderr
    rec = json.loads(r.stdout)
    assert rec["kind"] == "lodge" and rec["block"] == 10 and rec["day"] == D1 and rec["replayed"] is False
    e.at(7300, D1)
    e.member(n, block=7300)
    e.at(7400, D1)
    r = e.cli("file", e.filing("bind", e.accept(n, card)))
    assert r.returncode == 0, r.stderr
    r = e.cli("status")
    assert r.returncode == 0 and json.loads(r.stdout)["bindings"] == 1
    e.at(8000, D2)
    r = e.cli("close-day")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["closed"] == D1
    r = e.cli("serve")
    assert r.returncode == 0, r.stderr
    assert e.ls("served") == [f"intro-register-{D1}.json"]
    assert e.ls("archive") == [f"intro-register-{D1}.json"] and e.ls("stage") == []
    r = e.cli("check")
    assert r.returncode == 0 and json.loads(r.stdout)["through_day"] == D1
    # the key never appears in output
    seed = e.key.read_text().strip()
    assert seed not in r.stdout + r.stderr


def test_filing_cannot_carry_block_or_uid(e):
    a, n, card = lodge_one(e)
    p = e.root / "bad.json"
    p.write_text(json.dumps({"kind": "lodge", "envelope": card, "block": 1}))
    assert e.run("file", str(p)) == C.EXIT_REFUSED
    assert e.state_entries() == 0


def test_blocks_come_from_chain_read(e):
    a, n, card = lodge_one(e)
    e.at(55, D1)
    assert e.run("file", e.filing("lodge", card)) == 0
    reg = report.load_state(e.root / "private" / C.STATE_NAME, e.params, U.TestVerifier())
    assert reg.entries()[0].block == 55


# ---- lock -----------------------------------------------------------------------------
def test_lock_contention_writes_nothing(e):
    a, n, card = lodge_one(e)
    fd = os.open(e.root / "private" / C.LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        for args in (("file", e.filing("lodge", card)), ("close-day", "--day", D1), ("serve",)):
            r = e.cli(*args)
            assert r.returncode == C.EXIT_LOCK, (args, r.stderr)
            assert "lock-held" in r.stderr
        assert e.ls("private") == [C.LOCK_NAME, "clerk.key"] or sorted(e.ls("private")) == sorted([C.LOCK_NAME, "clerk.key"])
        assert e.ls("archive") == [] and e.ls("served") == []
    finally:
        os.close(fd)
    assert e.cli("file", e.filing("lodge", card)).returncode == 0


def test_status_needs_no_lock(e):  # CLERK FIX1: check now takes the lock (test_intro_l0_clerk_fix1)
    fd = os.open(e.root / "private" / C.LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert e.run("status") == 0
    finally:
        os.close(fd)


# ---- save before receipt ---------------------------------------------------------------
def test_state_saved_before_receipt(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    order = []
    real_save, real_receipt = C.save_state, C._receipt
    monkeypatch.setattr(C, "save_state", lambda *x: (order.append("save"), real_save(*x))[1])
    monkeypatch.setattr(C, "_receipt", lambda *x: (order.append("receipt"), real_receipt(*x))[1])
    assert e.run("file", e.filing("lodge", card)) == 0
    assert order == ["save", "receipt"]
    assert e.state_entries() == 1


def test_save_failure_gives_no_receipt_and_rerun_recovers(e, monkeypatch, capsys):
    a, n, card = lodge_one(e)
    f = e.filing("lodge", card)
    real = report.os.fsync
    monkeypatch.setattr(report.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(5, "injected")))
    capsys.readouterr()
    assert e.run("file", f) == C.EXIT_NOT_DURABLE
    out = capsys.readouterr()
    assert out.out == ""  # no receipt
    assert "not-durable" in out.err and "same state file" in out.err  # remedy logged
    monkeypatch.setattr(report.os, "fsync", real)
    assert e.run("file", f) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["seq"] == 0 or rec["seq"] == 1
    assert e.state_entries() == 1


def test_dir_fsync_failure_after_rename_rerun_replays(e, monkeypatch, capsys):
    import stat as st
    a, n, card = lodge_one(e)
    f = e.filing("lodge", card)
    real = report.os.fsync

    def fault(fd):
        if st.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(5, "injected dir")
        return real(fd)
    monkeypatch.setattr(report.os, "fsync", fault)
    assert e.run("file", f) == C.EXIT_NOT_DURABLE
    assert capsys.readouterr().out == ""
    assert e.state_entries() == 1  # visible, unproven
    monkeypatch.setattr(report.os, "fsync", real)
    assert e.run("file", f) == 0
    assert json.loads(capsys.readouterr().out)["replayed"] is True
    assert e.state_entries() == 1


# ---- close / re-close -------------------------------------------------------------------
def test_close_rules(e, capsys):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    assert e.run("close-day", "--day", D1) == C.EXIT_REFUSED  # day-open (chain day == D1)
    e.at(8000, D3)
    assert e.run("close-day") == 0
    assert e.run("close-day") == 0  # next default = D2
    assert e.ls("archive") == [f"intro-register-{D1}.json", f"intro-register-{D2}.json"]
    raw = (e.root / "archive" / f"intro-register-{D2}.json").read_bytes()
    capsys.readouterr()
    assert e.run("close-day", "--day", D2) == 0  # latest: no-op
    assert (e.root / "archive" / f"intro-register-{D2}.json").read_bytes() == raw
    assert e.run("close-day", "--day", D1) == C.EXIT_REFUSED  # older day: refused
    assert "older-day" in capsys.readouterr().err
    pins = json.loads((e.root / "private" / C.PINS_NAME).read_bytes())
    assert set(pins) == {D1, D2}
    assert e.run("close-day", "--day", D4) == C.EXIT_REFUSED  # gap: bad-day-chain


def test_close_uses_3arg_pin_and_full_chain(e, monkeypatch):
    seen = []
    real = C.reader_pin
    monkeypatch.setattr(C, "reader_pin", lambda *a: (seen.append(a), real(*a))[1])
    e.at(8000, D2)
    assert e.run("close-day", "--day", D1) == 0
    assert len(seen) == 1 and len(seen[0]) == 3 and seen[0][1] == D1


# ---- serve ------------------------------------------------------------------------------
def closed_two(e):
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    e.at(8000, D3)
    assert e.run("close-day") == 0 and e.run("close-day") == 0


def test_serve_refuses_when_chain_check_fails(e, capsys):
    closed_two(e)
    hold = e.root / "private" / "held"
    os.replace(e.root / "archive" / f"intro-register-{D1}.json", hold)  # missing middle/first day
    capsys.readouterr()
    assert e.run("serve") == C.EXIT_CHAIN
    assert "chain-check" in capsys.readouterr().err
    assert e.ls("served") == []
    os.replace(hold, e.root / "archive" / f"intro-register-{D1}.json")
    assert e.run("serve") == 0
    assert len(e.ls("served")) == 2 and len(e.ls("archive")) == 2 and e.ls("stage") == []


def test_serve_refuses_tampered_pin_log(e):
    closed_two(e)
    p = e.root / "private" / C.PINS_NAME
    pins = json.loads(p.read_bytes())
    pins[D1] = "0" * 64
    p.write_text(json.dumps(pins))
    assert e.run("serve") == C.EXIT_CHAIN
    assert e.ls("served") == []


def test_serve_runs_full_check_every_time(e, monkeypatch):
    closed_two(e)
    calls = []
    real = C.check_day_file_chain
    monkeypatch.setattr(C, "check_day_file_chain", lambda files, *a, **k: (calls.append(len(files)), real(files, *a, **k))[1])
    assert e.run("serve") == 0 and e.run("serve") == 0
    assert calls == [2, 2]


# ---- not-durable on close + recovery ---------------------------------------------------
def test_close_not_durable_then_same_step_recovers(e, monkeypatch, capsys):
    import stat as st
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == 0
    e.at(8000, D2)
    arch = os.stat(e.root / "archive").st_ino
    real = report.os.fsync

    def fault(fd):
        s = os.fstat(fd)
        if st.S_ISDIR(s.st_mode) and s.st_ino == arch:
            raise OSError(5, "injected")
        return real(fd)
    monkeypatch.setattr(report.os, "fsync", fault)
    capsys.readouterr()
    assert e.run("close-day", "--day", D1) == C.EXIT_NOT_DURABLE
    err = capsys.readouterr().err
    assert "do not serve, move or announce" in err
    assert not (e.root / "private" / C.PINS_NAME).exists()  # no pin, so serve refuses
    assert e.run("serve") == C.EXIT_CHAIN and e.ls("served") == []
    monkeypatch.setattr(report.os, "fsync", real)
    assert e.run("close-day") == 0  # default = the unpinned latest day, same step
    assert e.run("serve") == 0 and e.ls("served") == [f"intro-register-{D1}.json"]


# ---- network + mainnet gates -------------------------------------------------------------
def test_finney_refused(e, capsys):
    e.write_cfg(network="finney")
    assert e.run("status") == C.EXIT_CONFIG
    assert "finney-refused" in capsys.readouterr().err
    e.write_cfg(network="finney", allow_finney=False)
    assert e.run("check") == C.EXIT_CONFIG
    r = e.cli("status")
    assert r.returncode == C.EXIT_CONFIG and "finney-refused" in r.stderr


def test_wrong_genesis_or_netuid_refused(e):
    e.world["genesis"] = "cd" * 32
    e.save_world()
    assert e.run("status") == C.EXIT_CONFIG
    e.world["genesis"], e.world["netuid"] = GENESIS, 616
    e.save_world()
    assert e.run("status") == C.EXIT_CONFIG


def test_mainnet_export_refused_by_default(e, capsys):
    closed_two(e)
    e.write_cfg(served_mainnet_dir=str(e.root / "mainnet"))
    capsys.readouterr()
    assert e.run("serve", "--mainnet") == C.EXIT_REFUSED
    assert "mainnet-export-off" in capsys.readouterr().err
    assert e.ls("mainnet") == [] and e.ls("served") == []


def test_mainnet_export_when_enabled_uses_private_stage(e):
    closed_two(e)
    e.write_cfg(served_mainnet_dir=str(e.root / "mainnet"), mainnet_export_enabled=True)
    assert e.run("serve", "--mainnet") == 0
    assert e.ls("mainnet") == ["intro-mainnet-public.json"] and e.ls("stage") == []


def test_key_file_must_be_0600(e):
    os.chmod(e.key, 0o640)
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == C.EXIT_CONFIG
    assert e.state_entries() == 0


def test_stage_inside_served_refused(e):
    inner = e.root / "served" / "stage"
    inner.mkdir(mode=0o700)
    e.write_cfg(stage_dir=str(inner))
    assert e.run("status") == C.EXIT_CONFIG


def test_wrong_clerk_key_refused(e):
    e.key.write_text(os.urandom(32).hex())
    os.chmod(e.key, 0o600)
    a, n, card = lodge_one(e)
    assert e.run("file", e.filing("lodge", card)) == C.EXIT_CONFIG


def test_plugin_from_scoring_path_refused(e):
    e.write_cfg(verifier="roa.economy.members:Members")
    assert e.run("status") == C.EXIT_CONFIG
