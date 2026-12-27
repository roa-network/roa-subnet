"""Code round 2026-11-30, item 3: the plan-check fix (fix pass 1: reviews H1 and H2).

SDK 11.3.2 Plan.to_dict() has no "call" key, so the old check of the planned call (which skipped when it
found no call) checked nothing. roa.common.plancall reads Plan.call itself.

Fix pass 1:
- H1: an encoded call is read only with a CallTable made from reference calls that the chain's OWN metadata
  encoded (the backend asks its SDK client; here a stand-in gives them). No number is written into the
  module: the tests below show a table follows moved numbers, refuses a layout it does not know, and that a
  known weights call is read to its last argument (a bare call header is refused).
- H2: at send time the backend plans again with the send's own signer and refuses, with nothing signed,
  unless that plan's call is the call the sender checked. This is a preflight: SDK execute() plans once more
  itself; the bytes it signs are not read (the live proof stays open: testnet T5/T6).

The regressions that must FAIL on the RC12 base tree are in tests/test_round1130_plan_call_regress.py
(that file imports nothing new, so it runs on both trees).

The byte fixtures below use the numbers of runtime spec 497 (a testnet plan decoded by hand: Proxy.proxy
16/0, account of kind Id, Some(Weights = 20), SubtensorModule 7 / 118 and 119). They are TEST DATA: the
module itself takes its numbers from the reference calls only.

Throwaway keys in memory, fake chains, a stand-in SDK client: no network, no key file.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction
from types import SimpleNamespace

import pytest

from roa.common import Mode, Settings
from roa.common.chain import ACTION_SET_WEIGHTS, BittensorBackend
from roa.common.fakechain import FAKE_GENESIS_HASH, FakeChain
from roa.common.keys import PublicSigner, public_key_of
from roa.common.plancall import (
    COMMIT_FUNCTION,
    PLAIN_FUNCTION,
    UNREADABLE,
    CallTable,
    PlanChangedAtSend,
    PlannedCallUnreadable,
    describe,
    describe_into,
    reference_args,
    sent_call_problems,
    weights_call_problems,
)
from roa.common.testing import TEST_KEY_PATH, live_test_settings, test_permit, throwaway_keypair
from roa.economy import nullweights as N
from roa.validator.ranking import CitizenStanding, build_day
from roa.validator.scoring import DayScore
from roa.validator.weights import COMMIT_FUNCTION as SENDER_COMMIT
from roa.validator.weights import PLAIN_FUNCTION as SENDER_PLAIN
from roa.validator.weights import VectorRefused, WeightSender

F = Fraction
NETUID = 7
DAY = "2026-12-02"

# -- spec 497 numbers: test data only --------------------------------------------------------------
PROXY, PROXY_CALL, KIND_ID, WEIGHTS_TYPE, SUBTENSOR, COMMIT_NO, PLAIN_NO = 16, 0, 0, 20, 7, 118, 119


def _compact(count: int) -> bytes:
    if count < 64:
        return bytes([count << 2])
    assert count < 1 << 14
    return ((count << 2) | 1).to_bytes(2, "little")


def commit_call(netuid=NETUID, commit=b"\x01\x02\x03", reveal_round=6, version=4, pallet=SUBTENSOR, number=COMMIT_NO):
    return (bytes([pallet, number]) + netuid.to_bytes(2, "little") + b"\x00" + _compact(len(commit)) + commit
            + reveal_round.to_bytes(8, "little") + version.to_bytes(2, "little"))


def plain_call(netuid=NETUID, dests=(1, 2), weights=(3, 4), version_key=5, pallet=SUBTENSOR, number=PLAIN_NO):
    return (bytes([pallet, number]) + netuid.to_bytes(2, "little") + b"\x00"
            + _compact(len(dests)) + b"".join(d.to_bytes(2, "little") for d in dests)
            + _compact(len(weights)) + b"".join(w.to_bytes(2, "little") for w in weights)
            + version_key.to_bytes(8, "little"))


def proxied(real: bytes, inner: bytes, proxy_type=(1, WEIGHTS_TYPE), kind=KIND_ID, header=(PROXY, PROXY_CALL)) -> bytes:
    return bytes([header[0], header[1], kind]) + real + bytes(proxy_type) + inner


def references(real: bytes, netuid=NETUID, **numbers):
    """What the chain's metadata would encode for reference_args(netuid) (spec 497 numbers unless moved)."""
    sub, commit_no, plain_no = numbers.get("sub", SUBTENSOR), numbers.get("commit", COMMIT_NO), numbers.get("plain", PLAIN_NO)
    commit = commit_call(netuid, pallet=sub, number=commit_no)
    plain = plain_call(netuid, pallet=sub, number=plain_no)
    proxy = proxied(real, commit, proxy_type=(1, numbers.get("weights", WEIGHTS_TYPE)),
                    header=numbers.get("proxy", (PROXY, PROXY_CALL)))
    return commit, plain, proxy


def table_for(real: bytes, netuid=NETUID, **numbers) -> CallTable:
    commit, plain, proxy = references(real, netuid, **numbers)
    return CallTable.from_references(commit=commit, plain=plain, proxy=proxy, real_public_key=real, netuid=netuid)


def a_real_commit(netuid=NETUID) -> bytes:
    """A full commit call as a plan carries it: a longer ciphertext and a real-looking round."""
    return commit_call(netuid, commit=bytes(range(80)), reveal_round=25_123_456)


def _core(described):
    """Fix pass 2: a read call also names its arguments, the table's spec version and its encoded bytes' sha256;
    the tests of fix pass 1 compare the module, function and proxy only."""
    return {key: described[key] for key in ("module", "function", "proxy")}


# -------------------------------------------------------------------- the call table ----


def test_the_names_agree_with_the_sender():
    assert (COMMIT_FUNCTION, PLAIN_FUNCTION) == (SENDER_COMMIT, SENDER_PLAIN)


def test_the_reference_arguments_are_the_ones_the_layouts_read():
    args = reference_args(NETUID)
    assert set(args) == {COMMIT_FUNCTION, PLAIN_FUNCTION}
    assert args[PLAIN_FUNCTION]["netuid"] == NETUID == args[COMMIT_FUNCTION]["netuid"]


def test_the_table_takes_its_numbers_from_the_chains_own_encoding():
    real = public_key_of(throwaway_keypair().ss58_address)
    assert table_for(real).to_dict() == {
        "subtensor_pallet": 7, "calls": {COMMIT_FUNCTION: 118, PLAIN_FUNCTION: 119},
        "proxy": [16, 0], "address_kind": 0, "weights_proxy_type": 20, "spec_version": None,
    }
    moved = table_for(real, sub=9, commit=200, plain=201, proxy=(30, 5), weights=21)
    assert moved.to_dict() == {
        "subtensor_pallet": 9, "calls": {COMMIT_FUNCTION: 200, PLAIN_FUNCTION: 201},
        "proxy": [30, 5], "address_kind": 0, "weights_proxy_type": 21, "spec_version": None,
    }


def test_a_call_is_read_with_the_numbers_of_its_own_runtime_and_refused_under_another():
    validator = throwaway_keypair().ss58_address
    real = public_key_of(validator)
    moved = table_for(real, sub=9, commit=200, plain=201, proxy=(30, 5), weights=21)
    moved_commit = commit_call(commit=bytes(range(80)), reveal_round=25_123_456, pallet=9, number=200)
    moved_call = proxied(real, moved_commit, proxy_type=(1, 21), header=(30, 5))
    assert describe(moved_call, moved)["function"] == COMMIT_FUNCTION
    assert weights_call_problems(describe(moved_call, moved), expected_function=COMMIT_FUNCTION, proxy_for=validator) == []
    # the same bytes read with the spec 497 numbers are not a Weights-proxied commit: refused, never misread
    old = table_for(real)
    assert _core(describe(moved_call, old)) == {"module": "pallet 30", "function": "call 5", "proxy": None}
    assert weights_call_problems(describe(moved_call, old), expected_function=COMMIT_FUNCTION, proxy_for=validator)
    # and a spec 497 call read with the moved numbers is refused the same way
    assert weights_call_problems(describe(proxied(real, a_real_commit()), moved),
                                 expected_function=COMMIT_FUNCTION, proxy_for=validator)
    # a runtime that gives number 20 to another proxy type: a call that carries 20 is not taken for Weights
    reassigned = table_for(real, weights=21)
    described = describe(proxied(real, a_real_commit()), reassigned)
    assert described["proxy"]["proxy_type"] == "index 20"
    assert any("proxy type is index 20" in text for text in
               weights_call_problems(described, expected_function=COMMIT_FUNCTION, proxy_for=validator))


@pytest.mark.parametrize("change", [
    "netuid as four bytes", "extra byte", "other values", "same number twice", "two pallets",
    "proxy account of 20 bytes", "proxy without the option", "proxy around another call", "proxy in the weights pallet",
])
def test_a_table_is_refused_when_the_chains_encoding_is_not_the_layout_read_here(change):
    real = public_key_of(throwaway_keypair().ss58_address)
    commit, plain, proxy = references(real)
    if change == "netuid as four bytes":
        commit = commit[:2] + NETUID.to_bytes(4, "little") + commit[4:]
    elif change == "extra byte":
        plain = plain + b"\x00"
    elif change == "other values":
        plain = plain_call(version_key=6)
    elif change == "same number twice":
        plain = plain_call(number=COMMIT_NO)
    elif change == "two pallets":
        plain = plain_call(pallet=8)
    elif change == "proxy account of 20 bytes":
        proxy = bytes([PROXY, PROXY_CALL, KIND_ID]) + real[:20] + bytes([1, WEIGHTS_TYPE]) + commit
    elif change == "proxy without the option":
        proxy = bytes([PROXY, PROXY_CALL, KIND_ID]) + real + bytes([WEIGHTS_TYPE]) + commit
    elif change == "proxy around another call":
        proxy = proxied(real, plain)
    elif change == "proxy in the weights pallet":
        proxy = proxied(real, commit, header=(SUBTENSOR, 50))
    with pytest.raises(PlannedCallUnreadable):
        CallTable.from_references(commit=commit, plain=plain, proxy=proxy, real_public_key=real, netuid=NETUID)


# -------------------------------------------------------------------- reading the call ----


def test_without_a_table_an_encoded_call_is_never_read():
    real = public_key_of(throwaway_keypair().ss58_address)
    with pytest.raises(PlannedCallUnreadable, match="no call table"):
        describe(proxied(real, a_real_commit()))
    with pytest.raises(PlannedCallUnreadable, match="metadata said no"):
        describe(proxied(real, a_real_commit()), None, no_table_reason="metadata said no")
    report = describe_into({}, SimpleNamespace(call=proxied(real, a_real_commit())), None, "metadata said no")
    assert report["call"] is None and report["call_unreadable"] == "metadata said no" and report["call_table"] is None
    assert weights_call_problems(report["call"], expected_function=COMMIT_FUNCTION, proxy_for=None) == [UNREADABLE]


def test_a_full_proxied_commit_and_a_full_plain_call_are_read_in_every_carrier():
    validator = throwaway_keypair().ss58_address
    real = public_key_of(validator)
    table = table_for(real)
    for inner, function in ((a_real_commit(), COMMIT_FUNCTION), (plain_call(dests=tuple(range(40)), weights=tuple(range(40))), PLAIN_FUNCTION)):
        data = proxied(real, inner)
        want = {"module": "SubtensorModule", "function": function, "proxy": {"real": "0x" + real.hex(), "proxy_type": "Weights"}}

        class HexOnly:
            def hex(self, _data=data):
                return "0x" + _data.hex()

        for shape in (data, bytearray(data), "0x" + data.hex(), data.hex(), SimpleNamespace(data=data),
                      SimpleNamespace(value=data), HexOnly()):
            assert _core(describe(shape, table)) == want
        assert weights_call_problems(want, expected_function=function, proxy_for=validator) == []
    direct = describe(plain_call(), table)
    assert _core(direct) == {"module": "SubtensorModule", "function": PLAIN_FUNCTION, "proxy": None}
    assert direct["args"] == {"netuid": NETUID, "mecid": 0, "dests": [1, 2], "weights": [3, 4], "version_key": 5}
    assert weights_call_problems(direct, expected_function=PLAIN_FUNCTION, proxy_for=None) == []


def test_a_call_header_without_its_arguments_or_with_bytes_left_over_is_unreadable():
    real = public_key_of(throwaway_keypair().ss58_address)
    table = table_for(real)
    for data in (
        bytes([SUBTENSOR, COMMIT_NO]),                       # the header only (accepted before fix pass 1)
        proxied(real, bytes([SUBTENSOR, COMMIT_NO])),        # the same inside the proxy
        proxied(real, a_real_commit()[:-1]),                 # the last argument cut short
        proxied(real, a_real_commit() + b"\x00"),            # a byte after the last argument
        plain_call()[:6],                                    # the vector length without its entries
        bytes([SUBTENSOR, COMMIT_NO]) + NETUID.to_bytes(2, "little") + b"\x00" + b"\xff",  # a length longer than the call
    ):
        with pytest.raises(PlannedCallUnreadable):
            describe(data, table)


@pytest.mark.parametrize("raw", [
    None, b"", b"\x07", "not hex", "0x1", 5, object(),
    bytes([16, 0, 0]) + b"\x01" * 10,                                  # cut short inside the account
    bytes([16, 0, 1]) + b"\x01" * 32 + bytes([1, 20]) + commit_call(),   # the account is not of kind Id
    bytes([16, 0, 0]) + b"\x01" * 32 + bytes([2, 20]) + commit_call(),   # the proxy type is not an option
    bytes([16, 0, 0]) + b"\x01" * 32 + bytes([1]),                       # the proxy type byte is missing
    bytes([16, 0, 0]) + b"\x01" * 32 + bytes([1, 20, 7]),                # the inner call is cut short
])
def test_a_call_that_cannot_be_read_is_unreadable(raw):
    with pytest.raises(PlannedCallUnreadable):
        describe(raw, table_for(b"\x01" * 32))


def _decoded(validator, inner_args, proxy_type="Weights", extra=None):
    args = [{"name": "real", "value": {"Id": validator}}, {"name": "force_proxy_type", "value": proxy_type},
            {"name": "call", "value": {"call_module": "SubtensorModule", "call_function": PLAIN_FUNCTION, "call_args": inner_args}}]
    return SimpleNamespace(value={"call_module": "Proxy", "call_function": "proxy", "call_args": args + (extra or [])})


# fix pass 2 (review N1): a positive case with values of the right kinds (fix pass 1 gave 0 for the list arguments)
PLAIN_ARGS = [{"name": "netuid", "value": NETUID}, {"name": "mecid", "value": 0}, {"name": "dests", "value": [1, 2]},
              {"name": "weights", "value": [3, 4]}, {"name": "version_key", "value": 5}]


def test_a_decoded_call_is_read_when_it_carries_exactly_its_arguments():
    validator = throwaway_keypair().ss58_address
    described = describe(_decoded(validator, PLAIN_ARGS), decoded=True)
    assert _core(described) == {"module": "SubtensorModule", "function": PLAIN_FUNCTION,
                                "proxy": {"real": validator, "proxy_type": "Weights"}}
    assert described["args"] == {"netuid": NETUID, "mecid": 0, "dests": [1, 2], "weights": [3, 4], "version_key": 5}
    assert weights_call_problems(described, expected_function=PLAIN_FUNCTION, proxy_for=validator) == []
    for broken in (_decoded(validator, {}), _decoded(validator, PLAIN_ARGS[:-1]),
                   _decoded(validator, PLAIN_ARGS, extra=[{"name": "more", "value": 1}])):
        with pytest.raises(PlannedCallUnreadable):
            describe(broken, decoded=True)
    numbered = describe(_decoded(validator, PLAIN_ARGS, proxy_type=20), decoded=True)  # a bare number is not a type
    assert any("proxy type is index 20" in text for text in
               weights_call_problems(numbered, expected_function=PLAIN_FUNCTION, proxy_for=validator))
    with pytest.raises(PlannedCallUnreadable, match="decoded form"):  # fix pass 2: never without decoded=True
        describe(_decoded(validator, PLAIN_ARGS))


def test_every_wrong_call_is_refused():
    validator = throwaway_keypair().ss58_address
    real = public_key_of(validator)
    table = table_for(real)

    def problems(data, expected=COMMIT_FUNCTION, proxy_for=validator):
        return weights_call_problems(describe(data, table), expected_function=expected, proxy_for=proxy_for)

    assert any("expected set_mechanism_weights" in t for t in problems(proxied(real, a_real_commit()), expected=PLAIN_FUNCTION))
    assert any("is call 200" in t for t in problems(proxied(real, bytes([SUBTENSOR, 200]) + b"\x00")))
    assert any("pallet 9.call 118" in t for t in problems(proxied(real, bytes([9, 118]) + a_real_commit()[2:])))
    assert any("is Proxy.proxy" in t for t in problems(proxied(real, proxied(real, a_real_commit()))))  # a proxy inside a proxy
    assert any("proxy type is None" in t for t in problems(proxied(real, a_real_commit(), proxy_type=(0,))))
    assert any("proxy type is index 8" in t for t in problems(proxied(real, a_real_commit(), proxy_type=(1, 8))))
    other = public_key_of(throwaway_keypair().ss58_address)
    assert any("another account" in t for t in problems(proxied(other, a_real_commit())))
    assert any("not sent through the Weights proxy" in t for t in problems(a_real_commit()))
    assert any("no proxy was asked for" in t for t in problems(proxied(real, a_real_commit()), proxy_for=None))
    assert weights_call_problems({"function": COMMIT_FUNCTION}, expected_function=COMMIT_FUNCTION, proxy_for=None) == [UNREADABLE]
    assert weights_call_problems("x", expected_function=COMMIT_FUNCTION, proxy_for=None) == [UNREADABLE]


# ------------------------------------------- the SDK backends: plan with the chain's own numbers ----


class _Client:
    """A stand-in SDK client: plan() hands out the given plans in turn (the last one again when they run
    out); execute() records what it was asked and signs nothing."""

    def __init__(self, *calls, ok=True, has_call=True):
        self._calls = list(calls) or [None]
        self._ok, self._has = ok, has_call
        self.planned = 0
        self.executed: list = []

    def plan(self, intent, signer, **kwargs):
        call = self._calls[min(self.planned, len(self._calls) - 1)]
        ok = self._ok if not isinstance(self._ok, list) else self._ok[min(self.planned, len(self._ok) - 1)]
        self.planned += 1
        plan = SimpleNamespace(ok=ok, to_dict=lambda: {"op": "set_weights", "ok": ok, "violations": []})
        if self._has:
            plan.call = call
        return plan

    def execute(self, intent, signer, **kwargs):
        self.executed.append(kwargs)
        return SimpleNamespace(success=True, message=None, block_hash="0x01", extrinsic_id="1-1", error=None)


def _backend(cls, client, references_from=None):
    backend = cls(Settings(network="local", netuid=NETUID), client=client)
    backend._weights_intent = lambda *args: "intent"
    backend._raw_intent = lambda *args: "intent"
    backend._weights_policy = lambda netuid: "policy"
    backend.genesis_hash = lambda: FAKE_GENESIS_HASH
    backend._runtime_identity = lambda: 497  # fix pass 2 (H1): the runtime the plan and its table are bound to
    if references_from is None:
        backend._reference_calls = lambda netuid, real_ss58: references(public_key_of(real_ss58), netuid)
    else:
        backend._reference_calls = references_from
    return backend


BACKENDS = [(BittensorBackend, "plan_weights", "send_weights"), (N.BittensorNullBackend, "plan_raw_weights", "send_raw_weights")]


@pytest.mark.parametrize("cls, plan_method, _send", BACKENDS)
def test_the_sdk_backends_read_the_call_from_the_plan_with_the_chains_numbers(cls, plan_method, _send):
    validator, operator = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    args = dict(netuid=NETUID, uids=[1], units=[65535], version_key=0, signer=PublicSigner(operator), proxy_for=validator)
    report = getattr(_backend(cls, _Client(proxied(public_key_of(validator), a_real_commit()))), plan_method)(**args)
    assert report["call"]["function"] == COMMIT_FUNCTION and report["call"]["proxy"]["proxy_type"] == "Weights"
    assert report["call_table"]["weights_proxy_type"] == 20
    assert weights_call_problems(report["call"], expected_function=COMMIT_FUNCTION, proxy_for=validator) == []
    missing = getattr(_backend(cls, _Client(has_call=False)), plan_method)(**args)
    assert missing["call"] is None and missing["call_unreadable"]
    assert weights_call_problems(missing["call"], expected_function=COMMIT_FUNCTION, proxy_for=validator) == [UNREADABLE]


@pytest.mark.parametrize("cls, plan_method, _send", BACKENDS)
def test_without_the_chains_numbers_the_backend_reads_no_encoded_call(cls, plan_method, _send):
    validator, operator = throwaway_keypair().ss58_address, throwaway_keypair().ss58_address
    args = dict(netuid=NETUID, uids=[1], units=[65535], version_key=0, signer=PublicSigner(operator), proxy_for=validator)

    def no_metadata(netuid, real_ss58):
        raise RuntimeError("the node gave no metadata")

    report = getattr(_backend(cls, _Client(proxied(public_key_of(validator), a_real_commit())), no_metadata), plan_method)(**args)
    assert report["call"] is None and report["call_table"] is None and "RuntimeError" in report["call_unreadable"]
    unknown = getattr(_backend(cls, _Client(proxied(public_key_of(validator), a_real_commit())),
                               lambda netuid, real: (b"\x07\x76", b"\x07\x77", b"\x10\x00")), plan_method)(**args)
    assert unknown["call"] is None and "does not know" in unknown["call_unreadable"]


# ------------------------------------------------------ H2: the send boundary of the SDK backends ----


def _send_args(cls, signer, validator):
    permit = test_permit(SimpleNamespace(genesis_hash=lambda: FAKE_GENESIS_HASH), ACTION_SET_WEIGHTS, netuid=NETUID)
    return dict(netuid=NETUID, uids=[1], units=[65535], version_key=0, signer=signer, proxy_for=validator, permit=permit)


@pytest.mark.parametrize("cls, plan_method, send_method", BACKENDS)
def test_the_backend_signs_only_when_the_call_planned_at_send_is_the_call_checked(cls, plan_method, send_method):
    operator, validator = throwaway_keypair(), throwaway_keypair().ss58_address
    real = public_key_of(validator)
    good = proxied(real, a_real_commit())
    checked = getattr(_backend(cls, _Client(good)), plan_method)(
        netuid=NETUID, uids=[1], units=[65535], version_key=0, signer=operator, proxy_for=validator)["call"]
    client = _Client(good)
    getattr(_backend(cls, client), send_method)(**_send_args(cls, operator, validator), checked_call=checked)
    assert client.planned == 1 and len(client.executed) == 1
    other = public_key_of(throwaway_keypair().ss58_address)
    for at_send in (proxied(real, plain_call()),               # commit-reveal switched off in between
                    proxied(other, a_real_commit()),           # acting for another account
                    a_real_commit(),                           # no proxy any more
                    proxied(real, a_real_commit(), proxy_type=(1, 8)),  # another proxy type
                    b"\x07\x76"):                              # a call that cannot be read
        client = _Client(at_send)
        with pytest.raises(PlanChangedAtSend):
            getattr(_backend(cls, client), send_method)(**_send_args(cls, operator, validator), checked_call=checked)
        assert client.executed == []
    client = _Client(good, ok=False)
    with pytest.raises(PlanChangedAtSend, match="not ok"):
        getattr(_backend(cls, client), send_method)(**_send_args(cls, operator, validator), checked_call=checked)
    assert client.executed == []
    client = _Client(good)
    with pytest.raises(PlanChangedAtSend, match="no checked planned call"):
        getattr(_backend(cls, client), send_method)(**_send_args(cls, operator, validator))
    assert client.executed == [] and client.planned == 0


def test_sent_call_problems_compares_module_function_and_proxy():
    checked = {"module": "SubtensorModule", "function": COMMIT_FUNCTION, "proxy": {"real": "0x" + "11" * 32, "proxy_type": "Weights"}}
    assert sent_call_problems(checked, dict(checked)) == []
    assert sent_call_problems(None, checked) and sent_call_problems(checked, None)
    assert sent_call_problems(checked, dict(checked, function=PLAIN_FUNCTION))
    assert sent_call_problems(checked, dict(checked, proxy=None))
    assert sent_call_problems(checked, dict(checked, proxy={"real": "0x" + "22" * 32, "proxy_type": "Weights"}))
    # fix pass 2 (review H2): the whole call, not only its shape
    with_args = dict(checked, args={"netuid": NETUID, "mecid": 0, "reveal_round": 6, "commit_size": 3,
                                    "commit_reveal_version": 4}, spec_version=497, encoded_sha256="aa")
    reencrypted = dict(with_args, args=dict(with_args["args"], reveal_round=7, commit_size=5), encoded_sha256="bb")
    assert sent_call_problems(with_args, reencrypted) == []  # a commit is encrypted anew at every plan
    assert any("arguments differ" in t for t in
               sent_call_problems(with_args, dict(with_args, args=dict(with_args["args"], netuid=8))))
    assert any("runtime spec version differ" in t for t in sent_call_problems(with_args, dict(with_args, spec_version=498)))
    plain = {"module": "SubtensorModule", "function": PLAIN_FUNCTION, "proxy": None,
             "args": {"netuid": NETUID, "mecid": 0, "dests": [1], "weights": [3], "version_key": 5}, "encoded_sha256": "aa"}
    assert any("encoded bytes differ" in t for t in sent_call_problems(plain, dict(plain, encoded_sha256="bb")))


# ------------------------------------------- the senders refuse a call that changed at send time ----


class _RecomposingChain(FakeChain):
    """The fake chain plans the checked call, then (as execute() does) plans again at send: another call."""

    _sending = False

    def plan_weights(self, **kwargs):
        plan = super().plan_weights(**kwargs)
        if self._sending:
            plan = dict(plan, call=dict(plan["call"], function=PLAIN_FUNCTION))
        return plan

    def send_weights(self, **kwargs):
        self._sending = True
        try:
            return super().send_weights(**kwargs)
        finally:
            self._sending = False


def _world(chain_cls=FakeChain):
    chain = chain_cls(netuid=NETUID, block=1_000)
    validator, operator = throwaway_keypair(), throwaway_keypair()
    chain.register(0, validator.ss58_address)
    chain.grant_weights_proxy(validator.ss58_address, operator.ss58_address)
    standings, scores = [], {}
    for index in range(5):
        key = throwaway_keypair()
        chain.register(index + 1, key.ss58_address)
        standings.append(CitizenStanding(hotkey=key.ss58_address, uid=index + 1, citizen_number=index + 1, oath_block=100 + index))
        scores[key.ss58_address] = DayScore(key.ss58_address, F(0), F(0), F(1), F(0), F(1), F(95 - 3 * index, 100), False)
    result = build_day(netuid=NETUID, day=DAY, standings=standings, scores=scores, owner_uid=0)
    settings = Settings(network="local", netuid=NETUID, validator_hotkey_ss58=validator.ss58_address,
                        mode=Mode.LIVE, key_path=TEST_KEY_PATH)
    sender = WeightSender(settings, chain, key_loader=lambda path: operator)
    registry = {s.uid: s.hotkey for s in standings}
    return chain, sender, result, registry


def test_the_weight_sender_sends_when_nothing_changed_and_refuses_when_the_call_changed_at_send():
    chain, sender, result, registry = _world()
    now = datetime(2026, 12, 2, 3, 5, tzinfo=timezone.utc)
    assert sender.send(result, published_sha256=result.vector.sha256, registry_hotkeys=registry, now=now)["sent"] is True
    chain, sender, result, registry = _world(_RecomposingChain)
    with pytest.raises(VectorRefused) as refused:
        sender.send(result, published_sha256=result.vector.sha256, registry_hotkeys=registry, now=now)
    assert any("not the call that was checked" in text for text in refused.value.failures)
    assert chain.weight_calls == []


class _RecomposingNullChain(N.FakeNullChain):
    _sending = False

    def plan_raw_weights(self, **kwargs):
        plan = super().plan_raw_weights(**kwargs)
        if self._sending:
            plan = dict(plan, call=dict(plan["call"], proxy=None))
        return plan

    def send_raw_weights(self, **kwargs):
        self._sending = True
        try:
            return super().send_raw_weights(**kwargs)
        finally:
            self._sending = False


@pytest.mark.parametrize("chain_cls, sent", [(N.FakeNullChain, True), (_RecomposingNullChain, False)])
def test_the_null_sender_refuses_a_call_that_changed_at_send(chain_cls, sent):
    chain = chain_cls(netuid=NETUID, commit_reveal=False)
    validator, operator = throwaway_keypair(), throwaway_keypair()
    chain.register(0, validator.ss58_address)
    for uid in (2, 3):
        chain.register(uid, throwaway_keypair().ss58_address)
    chain.stake = {0: 1_000_000}
    chain.grant_weights_proxy(validator.ss58_address, operator.ss58_address)
    settings = replace(live_test_settings(netuid=NETUID), validator_hotkey_ss58=validator.ss58_address)
    sender = N.NullWeightSender(settings, chain, rules=N.SendRules(expect_commit_reveal=False), key_loader=lambda path: operator)
    vector = N.WeightVector(netuid=NETUID, day=DAY, version_key=3, uids=(2, 3), units=(65535, 30000))
    if sent:
        assert sender.send(vector)["sent"] is True and len(chain.weight_calls) == 1
        return
    with pytest.raises(N.NullRefused) as refused:
        sender.send(vector)
    assert any("not the call that was checked" in text for text in refused.value.failures)
    assert chain.weight_calls == [] and sender.state.last_vector_sha256 is None
    ready = sender.prepare(vector)
    with pytest.raises(N.NullRefused, match="only a row that passed"):
        sender.submit(replace(ready, checked_call=None))
