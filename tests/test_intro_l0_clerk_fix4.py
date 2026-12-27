"""CLERK FIX ROUND 4 (GO an owner ruling): the live transport (SdkTransport) uses only bittensor + websockets
(the live venv has no async_substrate_interface). Fake SDK module + fake websocket over the same
WORLD as test_intro_l0_plugins; no network, no keys."""

from __future__ import annotations

import json
import sys

import pytest

from roa.introduction import chain_finalized as CF
from roa.introduction.errors import IntroError

from test_intro_l0_plugins import GEN, WORLD, FakeSubstrate


class FakeWs:
    def __init__(self, sub, log):
        self.sub, self.log, self.out = sub, log, None

    def send(self, text):
        msg = json.loads(text)
        self.log.append(msg["method"])
        reply = self.sub.rpc_request(msg["method"], msg["params"])
        self.out = {"jsonrpc": "2.0", "id": msg["id"], **reply}

    def recv(self, timeout=None):
        return json.dumps(self.out)

    def close(self):
        self.log.append("ws-close")


class Info:
    def __init__(self, h):
        self.hash = h


class FakeClient:
    def __init__(self, sub, log, bad_info=None):
        self.sub, self.log, self.bad_info = sub, log, bad_info

    def _h(self, n):
        return GEN if n == 0 else hex(n)

    def block_info(self, n):
        self.log.append(("block_info", n))
        return Info("0x" + "ee" * 32 if n == self.bad_info else self._h(n))

    def query(self, item, params=None, *, block=None):
        self.log.append(("query", item, block))
        return self.sub.query(item[0], item[1], params, block_hash=self._h(block))

    def query_map(self, item, params=None, *, block=None):
        self.log.append(("query_map", item, block))
        return self.sub.query_map(item[0], item[1], params, block_hash=self._h(block))

    def close(self):
        self.log.append("sdk-close")


def fake_bt(sub, log, *, kwargs_ok=True, bad_info=None):
    class Bt:
        @staticmethod
        def Subtensor(target, **kw):  # noqa: N802 - SDK name
            if kw and not kwargs_ok:
                raise TypeError("unexpected keyword")
            log.append(("Subtensor", target, tuple(sorted(kw))))
            return FakeClient(sub, log, bad_info)
    return Bt


def transport(sub, log, **kw):
    return CF.SdkTransport("ws://127.0.0.1:1", bt_module=fake_bt(sub, log, **kw),
                           ws_connect=lambda url, **k: FakeWs(sub, log))


def source(t):
    return CF.FinalizedChainSource("test", 615, {"endpoint": "ws://127.0.0.1:1", "history_from_block": 100},
                                   substrate_factory=lambda url: t)


def test_sdk_transport_same_read_as_fake_substrate():
    log = []
    r = source(transport(FakeSubstrate(WORLD, head=140), log)).finalized_read()
    ref = source(FakeSubstrate(WORLD, head=140)).finalized_read()
    assert (r.block, r.block_hash, r.day) == (ref.block, ref.block_hash, ref.day) == (140, hex(140), "2026-11-21")
    assert [(m.uid, m.hotkey, m.coldkey) for m in r.members] == [(m.uid, m.hotkey, m.coldkey) for m in ref.members]
    assert sorted((h.hotkey, h.coldkey) for h in r.history) == sorted((h.hotkey, h.coldkey) for h in ref.history)
    assert ("Subtensor", "ws://127.0.0.1:1", ("archive_endpoints", "fallback_endpoints")) in log
    # every SDK storage read is at a pinned block number; only the three read RPC methods are used
    assert all(e[2] is not None for e in log if isinstance(e, tuple) and e[0] in ("query", "query_map"))
    assert {e for e in log if isinstance(e, str)} <= {"chain_getFinalizedHead", "chain_getHeader", "chain_getBlockHash"}
    assert ("query_map", ("SubtensorModule", "Keys"), 140) in log


def test_sdk_transport_falls_back_when_pool_kwargs_unknown():
    log = []
    t = transport(FakeSubstrate(WORLD, head=140), log, kwargs_ok=False)
    assert source(t).finalized_read().block == 140


def test_pin_mismatch_fails_closed():
    t = transport(FakeSubstrate(WORLD, head=140), [], bad_info=140)
    with pytest.raises(IntroError) as ei:
        source(t).finalized_read()
    assert ei.value.code == "chain-read-missing" and "pin mismatch" in str(ei.value)


def test_unpinned_and_write_rpc_refused():
    t = transport(FakeSubstrate(WORLD, head=140), [])
    for call in (lambda: t.query("SubtensorModule", "Owner", ["hA"]),
                 lambda: t.query_map("SubtensorModule", "Keys", [615]),
                 lambda: t.rpc_request("author_submitExtrinsic", ["0x00"])):
        with pytest.raises(IntroError) as ei:
            call()
        assert ei.value.code == "chain-read-missing"
    assert not hasattr(t, "submit") and not hasattr(t, "sign")


def test_rpc_error_and_bad_id_fail_closed():
    class Err(FakeSubstrate):
        def rpc_request(self, method, params):
            return {"error": {"code": 1}}
    with pytest.raises(IntroError) as ei:
        source(transport(Err(WORLD, head=140), [])).finalized_read()
    assert ei.value.code == "chain-read-missing"

    class BadId(FakeWs):
        def recv(self, timeout=None):
            return json.dumps({**self.out, "id": 999})
    sub = FakeSubstrate(WORLD, head=140)
    t = CF.SdkTransport("ws://x", bt_module=fake_bt(sub, []), ws_connect=lambda url, **k: BadId(sub, []))
    with pytest.raises(IntroError) as ei:
        source(t).finalized_read()
    assert ei.value.code == "chain-read-missing"


def test_missing_sdk_module_is_chain_read_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "bittensor", None)  # import bittensor -> ImportError
    with pytest.raises(IntroError) as ei:
        CF.FinalizedChainSource("test", 615, {"endpoint": "ws://127.0.0.1:1"})
    assert ei.value.code == "chain-read-missing"


def test_no_async_substrate_interface_import():
    text = open(CF.__file__).read()
    assert "from async_substrate_interface" not in text and "import substrateinterface" not in text
    assert "import scalecodec" not in text


def test_close_closes_ws_and_sdk():
    log = []
    t = transport(FakeSubstrate(WORLD, head=140), log)
    source(t).finalized_head()
    t.close()
    assert "ws-close" in log and "sdk-close" in log
