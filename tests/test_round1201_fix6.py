"""Code round 2026-11-30, fix pass 6 (owner #13388): the offline-signing route on the REAL SDK 11.3.2 shape.

T5b run 2 (test server, 1 Dec, read-only, nothing signed) showed fp5 refusing at step 7 on the real SDK: prepare_call is
sync and returns an UnsignedExtrinsic whose call is call_data (there is NO .call), and the codec fp5 looked for (.codec)
does not exist (the SDK keeps it behind an async RuntimeManager). Fix pass 6 reads call_data, checks the SDK's own
payload pieces (payload = call_data ++ included_in_extrinsic ++ included_in_signed_data, hashed when > 256 bytes),
requires era period 64 (asked for and checked), and accepts a sync or awaitable prepare_call.

MUST-FAIL-ON-FP5 tests (marked [fp5 fails] in their docstrings): the real-shaped extrinsic is signed and submitted;
era period 64 is asked for; an awaitable prepare_call is accepted. Refusal tests are controls: fp5 refused these too
(for another reason); they pin that every check refuses before any key signs. All data are TEST DATA; the stand-in
UnsignedExtrinsic has exactly the 17 real fields (tests/_fix6_unsigned.py). No network, no key file, nothing sent.
"""

from __future__ import annotations

import asyncio
from dataclasses import fields

import pytest

from _fix6_unsigned import (
    REAL_FIELDS,
    FakeUnsignedExtrinsic,
    blake,
    extension_bytes,
    make_unsigned,
    signed_data,
    whole_payload,
)
from roa.common.keys import public_key_of
from roa.common.plancall import PlanChangedAtSend
from roa.common.testing import throwaway_keypair
from test_round1130_fix3 import BIG, NETUID, SMALL, _backend, _Key, _SdkClient, commit_call, proxied


class _RealShapeClient(_SdkClient):
    """prepare_call / submit_signature as SDK 11.3.2 sync.py has them (sync; **kwargs recorded as given)."""

    def __init__(self, *plan_calls, make=None):
        super().__init__(*plan_calls)
        self.make = make
        self.asked: list = []
        self.unsigned: list = []
        self.signatures: list = []

    def _prepare(self, call, *, address, **kwargs):
        self.asked.append(dict(kwargs, address=address))
        period = kwargs.get("period", 64)
        if self.make is not None:
            unsigned = self.make(bytes(call), address)
        else:
            unsigned = make_unsigned(bytes(call), address=address, public_key=public_key_of(address), period=period)
        self.unsigned.append(unsigned)
        return unsigned

    def prepare_call(self, call, *, address, **kwargs):
        return self._prepare(call, address=address, **kwargs)

    def submit_signature(self, unsigned, signature, **kwargs):
        assert not hasattr(unsigned, "call"), "the real UnsignedExtrinsic has no .call"
        self.submitted.append(bytes(unsigned.call_data))
        self.signatures.append(signature)
        return type("R", (), {"success": True, "message": None, "block_hash": "0x01", "extrinsic_id": "1-1",
                              "error": None})()


class _AwaitableClient(_RealShapeClient):
    async def prepare_call(self, call, *, address, **kwargs):  # client.py: async def prepare_call
        return self._prepare(call, address=address, **kwargs)


def _send(client_cls=_RealShapeClient, commit=BIG, **options):
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=commit))
    client = client_cls(call, **options)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    assert report["call"] is not None, report.get("call_unreadable")
    outcome = backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator,
                                       checked_call=report["call"])
    return outcome, client, key, call


def _refused(client_cls=_RealShapeClient, **options):
    with pytest.raises(PlanChangedAtSend) as caught:
        _send(client_cls, **options)
    assert "nothing is signed" in str(caught.value)
    return str(caught.value)


def test_the_stand_in_has_exactly_the_real_fields():
    assert tuple(f.name for f in fields(FakeUnsignedExtrinsic)) == REAL_FIELDS and len(REAL_FIELDS) == 17
    assert not hasattr(make_unsigned(b"\x07\x76", address="a", public_key=bytes(32)), "call")


@pytest.mark.parametrize("commit", [BIG, SMALL], ids=["payload over 256 bytes", "small payload"])
def test_a_real_shaped_extrinsic_is_signed_and_submitted(commit):
    """[fp5 fails] fp5 read unsigned.call (absent) and refused; fp6 reads call_data and signs through sign_unhashed."""
    outcome, client, key, call = _send(commit=commit)
    whole = whole_payload(client.unsigned[0])
    assert whole.startswith(call)
    assert key.signed == [blake(whole) if len(whole) > 256 else whole]
    assert client.submitted == [call] and outcome["success"] is True and client.executed == 0


def test_era_period_64_is_asked_for():
    """[fp5 fails] fp5 left the era period to the SDK default; fp6 asks for period 64 explicitly."""
    _outcome, client, _key, _call = _send()
    assert client.asked[0]["period"] == 64 and client.asked[0]["tip"] == 0


def test_an_awaitable_prepare_call_is_accepted():
    """[fp5 fails] fp5 refused any awaitable; fp6 runs it to its result when no event loop is running."""
    outcome, client, key, call = _send(_AwaitableClient)
    assert client.submitted == [call] and outcome["success"] is True and len(key.signed) == 1


def test_an_awaitable_inside_a_running_loop_is_refused():
    async def inside():
        _refused(_AwaitableClient)

    asyncio.run(inside())


def _with(**changes):
    def make(call, address):
        options = {"address": address, "public_key": public_key_of(address)}
        options.update(changes)  # an override replaces the default instead of being passed twice
        return make_unsigned(call, **options)

    return make


@pytest.mark.parametrize("make, reason", [
    pytest.param(_with(period=128), "era period", id="era period 128"),
    pytest.param(_with(period=32), "era period", id="era period 32"),
    pytest.param(_with(era="00"), "not mortal", id="immortal era"),
    pytest.param(_with(era={"period": 64}), "current block", id="era without current"),
    pytest.param(_with(extra=extension_bytes(era_bytes=b"\x86\x02")), "era of period 64",
                 id="era bytes of period 128 under an era dict of 64"),
    pytest.param(_with(extra=extension_bytes(nonce=4)), "era of period 64", id="nonce bytes are not the nonce"),
    pytest.param(_with(additional=signed_data(spec=498)), "runtime versions", id="spec version not in signed data"),
    pytest.param(_with(additional=signed_data(era_hash="0x" + "44" * 32)), "genesis and era block hash",
                 id="era block hash not in signed data"),
    pytest.param(_with(genesis_hash="0x1234"), "32-byte hash", id="genesis not a hash"),
    pytest.param(_with(address="5Fother"), "address", id="another address"),
    pytest.param(_with(public_key=bytes(32)), "public key", id="another public key"),
    pytest.param(_with(tip_asset_id=1), "tip asset", id="a tip asset"),
    pytest.param(_with(tip=1), "tip", id="a tip"),
    pytest.param(_with(payload=b"\x00" * 32), "own payload", id="payload not its pieces"),
    pytest.param(_with(included_in_signed_data=b"\x01"), "own payload", id="pieces changed after the payload"),
    pytest.param(_with(spec_version=None), "no value for spec_version", id="no spec version"),
])
def test_every_check_refuses_before_any_key_signs(make, reason):
    """Controls (fp5 refused these too, at .call): each fp6 check refuses on its own, nothing signed or sent."""
    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _RealShapeClient(call, make=make)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=NETUID, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    with pytest.raises(PlanChangedAtSend) as caught:
        backend._execute_checked("intent", netuid=NETUID, signer=key, proxy_for=validator, checked_call=report["call"])
    assert key.signed == [] and client.submitted == [] and client.executed == 0
    assert reason in str(caught.value) and "nothing is signed" in str(caught.value)


@pytest.mark.parametrize("name", list(REAL_FIELDS))
def test_a_missing_real_field_is_refused(name):
    def make(call, address):
        unsigned = make_unsigned(call, address=address, public_key=public_key_of(address))
        delattr(unsigned, name)
        return unsigned

    message = _refused(make=make)
    assert f"carries no {name}" in message


def test_the_mortal_era_encoding_matches_hand_written_bytes():
    from roa.common.chain import BittensorBackend

    assert BittensorBackend._mortal_era_bytes(64, 1000) == b"\x85\x02"
    assert BittensorBackend._mortal_era_bytes(64, 0) == b"\x05\x00"
    assert BittensorBackend._compact(3) == b"\x0c" and BittensorBackend._compact(64) == b"\x01\x01"
