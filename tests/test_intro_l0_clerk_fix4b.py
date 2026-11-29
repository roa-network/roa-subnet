"""CLERK FIX ROUND 4b (GO an owner ruling): live 615 history scan refused with no cause. Every read refusal now
names its real cause (type + short message, block); hash pins compare normalised forms; nested /
numpy-like SDK integers unwrap. Fakes only; no network, no keys."""

from __future__ import annotations

import pytest

from roa.introduction import chain_finalized as CF
from roa.introduction.errors import IntroError

from test_intro_l0_clerk_fix4 import FakeClient, Info, fake_bt, source, transport
from test_intro_l0_plugins import WORLD, FakeSubstrate, Obj


def test_pruned_old_state_names_block_and_cause():
    sub = FakeSubstrate(WORLD, head=140, missing={100})
    with pytest.raises(IntroError) as ei:
        source(transport(sub, [])).finalized_read()
    msg = str(ei.value)
    assert ei.value.code == "history-missing"
    assert "at block 100" in msg and "RuntimeError: state discarded" in msg and "archive" in msg


def test_transport_detail_has_type_and_message_no_userinfo():
    def boom():
        raise ConnectionError("refused by wss://user:pw@host.example now")
    with pytest.raises(IntroError) as ei:
        CF._transport(boom)
    msg = str(ei.value)
    assert "ConnectionError: refused by" in msg and "pw@" not in msg


def test_immunity_bad_value_reports_type_and_value():
    class Bad(FakeSubstrate):
        def query(self, module, item, params, block_hash=None):
            return Obj("n/a") if item == "ImmunityPeriod" else super().query(module, item, params, block_hash)
    with pytest.raises(IntroError) as ei:
        source(transport(Bad(WORLD, head=140), [])).finalized_read()
    # the type name depends on whether the SDK unwraps .value (Obj on fakes, str on the real SDK); both must refuse and show the value
    msg = str(ei.value)
    assert msg.startswith("history-missing: ImmunityPeriod could not be read: value ") and "'n/a'" in msg


def test_immunity_query_error_keeps_cause():
    class Bad(FakeSubstrate):
        def query(self, module, item, params, block_hash=None):
            if item == "ImmunityPeriod":
                raise KeyError("ImmunityPeriod not in metadata")
            return super().query(module, item, params, block_hash)
    with pytest.raises(IntroError) as ei:
        source(transport(Bad(WORLD, head=140), [])).finalized_read()
    assert ei.value.code == "history-missing" and "KeyError" in str(ei.value) and "at block 140" in str(ei.value)


def test_nested_and_integral_values_unwrap():
    class Np(int):  # stands for numpy / SDK integer types (numbers.Integral, not plain int path)
        pass
    assert CF._int(Obj(Obj(50400))) == 50400 and CF._int(Np(7)) == 7 and CF._int("0x10") == 16
    assert CF._int(Obj(True)) is None and CF._int(Obj(None)) is None and CF._int(1.5) is None


@pytest.mark.parametrize("form", ["upper", "noprefix", "bytes"])
def test_pin_accepts_equal_hash_in_other_forms(form):
    class C(FakeClient):
        def block_info(self, n):
            h = self._h(n)
            return Info({"upper": "0x" + h[2:].upper(), "noprefix": h[2:],
                         "bytes": bytes.fromhex(h[2:].rjust(len(h[2:]) + len(h[2:]) % 2, "0"))}[form])
    sub, log = FakeSubstrate(WORLD, head=140), []
    bt = fake_bt(sub, log)
    bt.Subtensor = staticmethod(lambda target, **kw: C(sub, log))
    t = CF.SdkTransport("ws://x", bt_module=bt, ws_connect=lambda url, **k: __import__(
        "test_intro_l0_clerk_fix4").FakeWs(sub, log))
    if form == "bytes":  # fake hashes are short hex like 0x8c; bytes form only equal when even-length
        t._client = C(sub, log)
    assert source(t).finalized_read().block == 140


def test_pin_mismatch_shows_both_hashes():
    t = transport(FakeSubstrate(WORLD, head=140), [], bad_info=140)
    with pytest.raises(IntroError) as ei:
        source(t).finalized_read()
    assert "pinned=" in str(ei.value) and "sdk=" in str(ei.value) and "ee" in str(ei.value)


def test_block_info_error_and_rpc_error_detail():
    class C(FakeClient):
        def block_info(self, n):
            raise ValueError("block not found")
    sub, log = FakeSubstrate(WORLD, head=140), []
    bt = fake_bt(sub, log)
    bt.Subtensor = staticmethod(lambda target, **kw: C(sub, log))
    t = CF.SdkTransport("ws://x", bt_module=bt, ws_connect=lambda url, **k: __import__(
        "test_intro_l0_clerk_fix4").FakeWs(sub, log))
    with pytest.raises(IntroError) as ei:
        source(t).finalized_read()
    assert "SDK block_info failed: ValueError: block not found" in str(ei.value)

    class Err(FakeSubstrate):
        def rpc_request(self, method, params):
            return {"error": {"code": 4003, "message": "State already discarded"}}
    with pytest.raises(IntroError) as ei:
        source(transport(Err(WORLD, head=140), [])).finalized_read()
    assert "4003 State already discarded" in str(ei.value)
