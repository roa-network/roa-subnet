"""Clerk default plug-ins: chain_finalized (read-only source) + signer_file (0600 key loader).
Fakes only; no network. One optional test runs only when ROA_INTRO_TEST_CHAIN names a test chain url."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from roa.introduction import clerk as C
from roa.introduction.chain import MemberHistory
from roa.introduction.chain_finalized import FinalizedChainSource, finalized_source
from roa.introduction.errors import IntroError
from roa.introduction.signer_file import ClerkKey, load_signer

GEN = "0x" + "ab" * 32
DAY_MS = 1_795_219_200_000  # 2026-11-21T00:00:00Z


class Obj:
    def __init__(self, value):
        self.value = value


class FakeSubstrate:
    """blocks: number -> {"keys": {uid: hot}, "owner": {hot: cold}, "reg": {uid: block}}. Records every call."""

    def __init__(self, blocks, head, immunity=10, ms=DAY_MS, missing=()):
        self.blocks, self.head, self.immunity, self.ms, self.missing = blocks, head, immunity, ms, set(missing)
        self.calls = []

    def _n(self, h):
        return int(h[2:], 16) if h != GEN else 0

    def _state(self, h):
        n = self._n(h)
        if n in self.missing:
            raise RuntimeError("state discarded")
        return self.blocks[max(b for b in self.blocks if b <= n)]

    def rpc_request(self, method, params):
        self.calls.append(method)
        if method == "chain_getFinalizedHead":
            return {"result": hex(self.head)}
        if method == "chain_getHeader":
            return {"result": {"number": hex(self._n(params[0]))}}
        if method == "chain_getBlockHash":
            return {"result": GEN if params[0] == 0 else hex(params[0])}
        raise AssertionError(method)

    def query(self, module, item, params, block_hash=None):
        self.calls.append(item)
        if item == "Now":
            return Obj(self.ms)
        if item == "ImmunityPeriod":
            return Obj(self.immunity)
        s = self._state(block_hash)
        if item == "Owner":
            return Obj(s["owner"][params[0]])
        if item == "BlockAtRegistration":
            return Obj(s["reg"].get(params[1]))
        raise AssertionError(item)

    def query_map(self, module, item, params, block_hash=None):
        self.calls.append(item)
        assert params == [615]
        return [(Obj(uid), Obj(hot)) for uid, hot in self._state(block_hash)["keys"].items()]


WORLD = {
    0: {"keys": {}, "owner": {}, "reg": {}},
    100: {"keys": {0: "hA", 1: "hB"}, "owner": {"hA": "cA", "hB": "cB"}, "reg": {0: 100, 1: 100}},
    125: {"keys": {0: "hA", 1: "hC"}, "owner": {"hA": "cA", "hC": "cC"}, "reg": {0: 100, 1: 125}},  # hB pruned
}


def src(sub, **opts):
    o = {"endpoint": "ws://127.0.0.1:1", "history_from_block": 100, **opts}
    return FinalizedChainSource("test", 615, o, substrate_factory=lambda url: sub)


def test_finalized_read_and_full_history_incl_pruned():
    sub = FakeSubstrate(WORLD, head=140, immunity=10)
    s = src(sub)
    assert s.netuid == 615 and s.genesis_hash() == "ab" * 32
    r = s.finalized_read()
    assert (r.block, r.day) == (140, "2026-11-21")
    assert [m.hotkey for m in r.members] == ["hA", "hC"] and r.members.get("hC").coldkey == "cC"
    assert r.uid_of("hC") == 1 and r.registration_block_of("hC") == 125 and r.uid_of("hB") is None
    assert isinstance(r.history, MemberHistory)
    assert r.history.hotkeys == {"hA", "hB", "hC"} and "cB" in r.history.coldkeys  # pruned hB kept
    assert {h.hotkey: h.first_block for h in r.history}["hB"] == 100
    assert r.members.related("hA", "cA") == "same-coldkey" and r.members.key_type_of("hA") == "sr25519"


def test_never_signs_or_sends():
    sub = FakeSubstrate(WORLD, head=140)
    src(sub).finalized_read()
    allowed = {"chain_getFinalizedHead", "chain_getHeader", "chain_getBlockHash", "Now", "ImmunityPeriod",
               "Keys", "Owner", "BlockAtRegistration"}
    assert set(sub.calls) <= allowed
    assert not hasattr(FinalizedChainSource, "submit") and not hasattr(FinalizedChainSource, "sign")


def test_stride_capped_by_immunity():
    sub = FakeSubstrate(WORLD, head=140, immunity=10)
    src(sub, history_stride=1000).finalized_read()
    assert sub.calls.count("Keys") == 1 + 4 + 1  # head read + samples 100,110,120,130 + head sample


def test_history_file_cache_resumes_and_is_0600(tmp_path):
    hf = tmp_path / "hist.json"
    sub = FakeSubstrate(WORLD, head=140)
    src(sub, history_file=str(hf)).finalized_read()
    assert oct(os.stat(hf).st_mode & 0o777) == "0o600"
    sub2 = FakeSubstrate({0: WORLD[0], 100: WORLD[125]}, head=150)  # hB gone everywhere now
    r = src(sub2, history_file=str(hf)).finalized_read()
    assert "hB" in r.history.hotkeys and json.loads(hf.read_text())["scanned_through"] == 150
    os.chmod(hf, 0o644)
    with pytest.raises(IntroError) as e:
        src(sub2, history_file=str(hf)).finalized_read()
    assert e.value.code == "history-missing"


def test_pruned_state_fails_closed():
    sub = FakeSubstrate(WORLD, head=140, missing={100})
    with pytest.raises(IntroError) as e:
        src(sub).finalized_read()
    assert e.value.code == "history-missing"


def test_history_start_required():
    with pytest.raises(IntroError) as e:
        FinalizedChainSource("test", 615, {"endpoint": "ws://x"},
                             substrate_factory=lambda u: FakeSubstrate(WORLD, 140)).finalized_read()
    assert e.value.code == "history-missing"


def test_network_rules():
    f = lambda u: FakeSubstrate(WORLD, 140)  # noqa: E731
    for net in ("finney", "local", "mainnet"):
        with pytest.raises(IntroError) as e:
            FinalizedChainSource(net, 615, {"endpoint": "ws://x"}, substrate_factory=f)
        assert e.value.code == "wrong-network"
    assert FinalizedChainSource("finney", 615, {"endpoint": "ws://x", "allow_finney": True},
                                substrate_factory=f).network == "finney"
    with pytest.raises(IntroError):
        FinalizedChainSource("test", 615, {}, substrate_factory=f)  # no endpoint
    with pytest.raises(IntroError):
        FinalizedChainSource("test", 615, {"endpoint": "ws://x", "bogus": 1}, substrate_factory=f)


# ---- signer_file -------------------------------------------------------------------------
SEED = "0x" + "11" * 32


class FakeKP:
    def __init__(self, seed, kt):
        self.seed, self.ss58_address = seed, "addr-" + kt

    def sign(self, m):
        return bytes(64)


def keyfile(tmp_path, body, mode=0o600):
    p = tmp_path / "clerk.key"
    p.write_text(json.dumps(body))
    os.chmod(p, mode)
    return p


def test_signer_loads_0600_and_matches_interface(tmp_path):
    k = load_signer(keyfile(tmp_path, {"key_type": "ed25519", "secret_seed": SEED}), keypair_factory=FakeKP)
    assert isinstance(k, ClerkKey) and (k.address, k.key_type) == ("addr-ed25519", "ed25519")
    assert k.sign(b"m") == "0x" + "00" * 64
    k2 = load_signer(keyfile(tmp_path, {"secretSeed": SEED, "ss58Address": "addr-sr25519"}), keypair_factory=FakeKP)
    assert k2.key_type == "sr25519"


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_signer_refuses_wider_perms(tmp_path, mode):
    with pytest.raises(IntroError):
        load_signer(keyfile(tmp_path, {"secret_seed": SEED}, mode), keypair_factory=FakeKP)


def test_signer_refuses_missing_symlink_bad_content(tmp_path):
    with pytest.raises(IntroError):
        load_signer(tmp_path / "none", keypair_factory=FakeKP)
    real = keyfile(tmp_path, {"secret_seed": SEED})
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(IntroError):
        load_signer(link, keypair_factory=FakeKP)
    for body in ({"secret_seed": "0x12"}, {"secretSeed": SEED, "ss58Address": "other"},
                 {"secret_seed": SEED, "key_type": "ecdsa"}, {"crypto": "encrypted"}):
        with pytest.raises(IntroError):
            load_signer(keyfile(tmp_path, body), keypair_factory=FakeKP)


def test_signer_never_shows_key_material(tmp_path, capsys):
    k = load_signer(keyfile(tmp_path, {"secret_seed": SEED}), keypair_factory=FakeKP)
    seedhex = SEED[2:]
    assert seedhex not in repr(k) and seedhex not in str(k)
    with pytest.raises(TypeError):
        __import__("pickle").dumps(k)
    try:
        load_signer(keyfile(tmp_path, {"secretSeed": SEED, "ss58Address": "other"}), keypair_factory=FakeKP)
    except IntroError as exc:
        assert seedhex not in str(exc)
    out = capsys.readouterr()
    assert seedhex not in out.out + out.err


# ---- clerk wiring -------------------------------------------------------------------------
def test_defaults_wired_in_clerk():
    assert C.OPTIONAL["chain_source"]["factory"] == "roa.introduction.chain_finalized:finalized_source"
    assert C.OPTIONAL["signer_loader"] == "roa.introduction.signer_file:load_signer"
    assert C._plugin(C.DEFAULT_CHAIN_SOURCE, "chain_source") is finalized_source
    assert C._plugin(C.DEFAULT_SIGNER_LOADER, "signer_loader") is load_signer


@pytest.mark.skipif(not os.environ.get("ROA_INTRO_TEST_CHAIN"), reason="set ROA_INTRO_TEST_CHAIN=ws(s)://<test chain>")
def test_live_test_chain_read_only():
    netuid = int(os.environ.get("ROA_INTRO_TEST_NETUID", "615"))
    url = os.environ["ROA_INTRO_TEST_CHAIN"]
    # CLERK FIX4b: default history start = the finalized head (a non-archive node prunes old state;
    # a deep scan needs ROA_INTRO_TEST_FROM + an archive endpoint)
    frm = os.environ.get("ROA_INTRO_TEST_FROM")
    frm = int(frm) if frm else finalized_source("test", netuid, {"endpoint": url}).finalized_head()[0]
    s = finalized_source("test", netuid, {"endpoint": url, "history_from_block": frm})
    # CLERK FIX4: genesis + finalized head + one UID/member read (netuid 615), read-only
    gen = s.genesis_hash()
    assert len(gen) == 64 and all(c in "0123456789abcdef" for c in gen)
    want = os.environ.get("ROA_INTRO_TEST_GENESIS")
    if want:
        assert gen == want.lower().removeprefix("0x")
    head, head_hash = s.finalized_head()
    assert head > 0 and head_hash.startswith("0x") and len(head_hash) == 66 and s.block_hash(head) == head_hash
    keys = s.keys_at(head_hash)
    assert keys, "netuid has no registered UID at the finalized head"
    uid, hot = min(keys.items())
    assert isinstance(uid, int) and isinstance(hot, str) and hot
    assert isinstance(s.coldkey_of(hot, head_hash), str)
    r = s.finalized_read()
    assert r.block >= head and r.members.get(hot) is not None and r.uid_of(hot) == uid
    assert isinstance(r.history, MemberHistory)
