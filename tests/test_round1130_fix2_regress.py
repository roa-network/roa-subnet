"""Code round 2026-11-30, fix pass 2 (GPT re-review H1/N1, H2/N2): regressions.

This file imports ONLY names that work-r1-snapshot/ (the round-1 build) already has, so it runs unchanged on
both trees: copy it into a scratch copy of work-r1-snapshot/ and run it there, then run it in work/. The stubs
set on the backend that only work/ reads (_reference_calls, _runtime_identity) are plain attributes, unused there.
The one new keyword (describe(..., decoded=True)) is passed only when describe() takes it.

Expected (per test; "r1" = work-r1-snapshot/, "work" = this pass):

| Test | r1 | work | The r1 behaviour it catches |
|---|---|---|---|
| test_h1_a_plan_is_read_only_at_one_runtime[runtime changed] | FAILS: ok is True | passes | the call was read whatever runtime the plan was made at |
| test_h1_...[runtime unreadable] | FAILS: ok is True | passes | same: no runtime identity was needed at all |
| test_h1_...[one runtime] | passes | passes | control |
| test_n1_the_call_must_name_this_subnet_and_mechanism[netuid 8 / mecid 1] | FAILS: ok is True | passes | the call's arguments were never read (names only) |
| test_n1_an_sdk_plan_is_read_from_its_bytes_only[decoded only / bytes and decoded] | FAILS: ok is True | passes | a decoded form was read without any table, and before the bytes |
| test_n1_malformed_decoded_arguments_are_refused[7 cases] | FAILS: DID NOT RAISE | passes | a decoded call was taken by its argument names only |
| test_n1_a_well_formed_decoded_call_is_read | passes | passes | control |
| test_h2_the_key_signs_only_the_checked_call[re-encrypted commit] | passes | passes | control: a commit encrypted anew is still the checked call |
| test_h2_...[another account / the plain call / another subnet / a payload signed as its hash / the SDK wraps the refusal] | FAILS: DID NOT RAISE (signed and sent) | passes | the call SDK execute() built and signed was never read |
| test_h2_the_null_key_signs_only_the_checked_row[the same row] | passes | passes | control |
| test_h2_the_null_key_...[other weights / another account] | FAILS: DID NOT RAISE (signed and sent) | passes | same, Null sender (plain call, exact bytes) |
| test_h2_the_send_time_plan_must_be_the_whole_checked_call | FAILS: execute ran | passes | r1 had no send-time plan; fix pass 1 compared module/function/proxy only |
| test_n2_a_refusal_at_send_leaves_the_day_unaccepted | FAILS: DID NOT RAISE | passes | (r1 sent the changed call; fix pass 1 refused it but kept the day's vector accepted) |

A test that ERRORS (an exception other than the assertion, or a collection error) on either tree is a fault of
this harness, not a result: report it as such.

The byte fixtures use the numbers of runtime spec 497 (Proxy.proxy 16/0, account kind Id 0, Weights 20,
SubtensorModule 7, commit 118, plain 119): TEST DATA. The stand-in SDK client's execute() does what SDK 11.3.2's
execute() does (study K2:1320-1330): it builds its OWN call, asks the signer to sign a payload that starts with
that call, then submits. A payload longer than 256 bytes is handed over as its 32-byte hash, as the substrate
interface does. Throwaway keys in memory, fake chains, a stand-in SDK client: no network, no key file.
"""

from __future__ import annotations

import hashlib
import inspect
from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction
from types import SimpleNamespace

import pytest

from roa.common import Mode, Settings
from roa.common.chain import BittensorBackend
from roa.common.fakechain import FAKE_GENESIS_HASH, FakeChain
from roa.common.keys import public_key_of
from roa.common.plancall import COMMIT_FUNCTION, PLAIN_FUNCTION, PlannedCallUnreadable, describe
from roa.common.testing import TEST_KEY_PATH, live_test_settings, throwaway_keypair
from roa.economy import nullweights as N
from roa.validator.ranking import CitizenStanding, build_day
from roa.validator.scoring import DayScore
from roa.validator.weights import VectorRefused, WeightSender

F = Fraction
NETUID = 7
DAY = "2026-12-02"
NOW = datetime(2026, 12, 2, 3, 5, tzinfo=timezone.utc)

# -- spec 497 numbers: test data only --------------------------------------------------------------
PROXY, WEIGHTS_TYPE, SUBTENSOR, COMMIT_NO, PLAIN_NO = 16, 20, 7, 118, 119
#: Bytes after the call in a signing payload (era, nonce, tip, the signed extensions): their content is not read.
EXTENSIONS = bytes(78)


def _compact(count: int) -> bytes:
    if count < 64:
        return bytes([count << 2])
    assert count < 1 << 14
    return ((count << 2) | 1).to_bytes(2, "little")


def commit_call(netuid=NETUID, commit=bytes(range(80)), reveal_round=25_123_456, mecid=0) -> bytes:
    return (bytes([SUBTENSOR, COMMIT_NO]) + netuid.to_bytes(2, "little") + bytes([mecid]) + _compact(len(commit)) + commit
            + reveal_round.to_bytes(8, "little") + (4).to_bytes(2, "little"))


def plain_call(netuid=NETUID, dests=(1, 2), weights=(3, 4), version_key=5) -> bytes:
    return (bytes([SUBTENSOR, PLAIN_NO]) + netuid.to_bytes(2, "little") + b"\x00"
            + _compact(len(dests)) + b"".join(d.to_bytes(2, "little") for d in dests)
            + _compact(len(weights)) + b"".join(w.to_bytes(2, "little") for w in weights)
            + version_key.to_bytes(8, "little"))


def proxied(real: bytes, inner: bytes) -> bytes:
    return bytes([PROXY, 0, 0]) + real + bytes([1, WEIGHTS_TYPE]) + inner


def references(netuid, real_ss58):
    """What the chain's metadata would encode for plancall.reference_args(netuid) (work only)."""
    commit = commit_call(netuid, commit=b"\x01\x02\x03", reveal_round=6)
    return commit, plain_call(netuid), proxied(public_key_of(real_ss58), commit)


class _Key:
    """The send's key: a throwaway address that records every payload it is asked to sign."""

    def __init__(self):
        self.ss58_address = throwaway_keypair().ss58_address
        self.public_key = public_key_of(self.ss58_address)
        self.signed: list = []

    def sign(self, payload):
        self.signed.append(payload)
        return b"\x00" * 64


class _SdkClient:
    """A stand-in SDK 11.3.2 client. plan() hands out plan_calls in turn (the last one again). execute() builds
    its own call (execute_call, else the last plan call), asks the signer to sign the payload that starts with it,
    then submits; wraps_errors: a signing error comes out as the SDK's own error."""

    def __init__(self, *plan_calls, execute_call=None, wraps_errors=False):
        self.plan_calls = list(plan_calls)
        self.execute_call = execute_call
        self.wraps_errors = wraps_errors
        self.planned = 0
        self.executed = 0
        self.submitted: list = []

    def plan(self, intent, signer, **kwargs):
        call = self.plan_calls[min(self.planned, len(self.plan_calls) - 1)]
        self.planned += 1
        return SimpleNamespace(ok=True, call=call, to_dict=lambda: {"op": "set_weights", "ok": True, "violations": []})

    def execute(self, intent, signer, **kwargs):
        self.executed += 1
        call = self.execute_call if self.execute_call is not None else self.plan_calls[-1]
        payload = bytes(call) + EXTENSIONS
        if len(payload) > 256:
            payload = hashlib.blake2b(payload, digest_size=32).digest()
        try:
            signer.sign(payload)
        except Exception:
            if self.wraps_errors:
                raise RuntimeError("the SDK could not sign the extrinsic") from None
            raise
        self.submitted.append(call)
        return SimpleNamespace(success=True, message=None, block_hash="0x01", extrinsic_id="1-1", error=None)


def _backend(cls, client, identities=None):
    backend = cls(Settings(network="local", netuid=NETUID), client=client)
    backend._weights_intent = lambda *args: "intent"
    backend._raw_intent = lambda *args: "intent"
    backend._weights_policy = lambda netuid: "policy"
    backend.genesis_hash = lambda: FAKE_GENESIS_HASH
    backend._reference_calls = references  # work only (fix pass 1)
    if identities is None:
        backend._runtime_identity = lambda: 497  # work only (fix pass 2): one runtime
    else:
        readings = iter(identities)
        backend._runtime_identity = lambda: next(readings)  # work only: the readings in turn; none left = unreadable
    return backend


class _SdkChain(FakeChain):
    """The fake chain for every read; plan_weights / send_weights are the REAL BittensorBackend over a stand-in client."""

    client = None
    identities = None
    sdk = None

    def _sdk(self):
        if self.sdk is None:
            self.sdk = _backend(BittensorBackend, self.client, self.identities)
        return self.sdk

    def plan_weights(self, **kwargs):
        return self._sdk().plan_weights(**kwargs)

    def send_weights(self, **kwargs):
        return self._sdk().send_weights(**kwargs)


def _yuma(client_for, identities=None, live=True, chain_cls=_SdkChain):
    """A WeightSender over chain_cls; client_for(validator public key) gives the stand-in SDK client."""
    validator, operator = throwaway_keypair(), _Key()
    chain = chain_cls(netuid=NETUID, block=1_000)
    if client_for is not None:
        chain.client, chain.identities = client_for(public_key_of(validator.ss58_address)), identities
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
                        mode=Mode.LIVE if live else Mode.DRY_RUN, key_path=TEST_KEY_PATH if live else None)
    sender = WeightSender(settings, chain, key_loader=lambda path: operator)
    world = SimpleNamespace(chain=chain, sender=sender, result=result, validator=validator, operator=operator,
                            registry={s.uid: s.hotkey for s in standings})
    world.send = lambda: sender.send(result, published_sha256=result.vector.sha256, registry_hotkeys=world.registry, now=NOW)
    world.plan = lambda: sender.plan(result, published_sha256=result.vector.sha256, registry_hotkeys=world.registry,
                                     operator_address=operator.ss58_address)
    return world


def _other() -> bytes:
    return public_key_of(throwaway_keypair().ss58_address)


# -------------------------------------------------- H1: one runtime for the plan and its table ----


@pytest.mark.parametrize("case, identities", [
    ("runtime changed", [497, 498]),   # read before the plan, then again after the call table
    ("runtime unreadable", []),
    ("one runtime", None),
])
def test_h1_a_plan_is_read_only_at_one_runtime(case, identities):
    world = _yuma(lambda real: _SdkClient(proxied(real, commit_call())), identities=identities, live=False)
    report = world.plan()
    if case == "one runtime":
        assert report["ok"] is True, report["failures"]
    else:
        assert report["ok"] is False, "a call read across a runtime change (or with no runtime known) passed the preview"


# -------------------------------------------------- N1: arguments and the encoded form ----------


@pytest.mark.parametrize("inner", [
    pytest.param(lambda: commit_call(netuid=8), id="netuid 8"),
    pytest.param(lambda: commit_call(mecid=1), id="mecid 1"),
])
def test_n1_the_call_must_name_this_subnet_and_mechanism(inner):
    world = _yuma(lambda real: _SdkClient(proxied(real, inner())), live=False)
    assert world.plan()["ok"] is False, "a call for another subnet or mechanism passed the preview"


def _decoded_commit(validator_ss58: str) -> dict:
    inner = {"call_module": "SubtensorModule", "call_function": COMMIT_FUNCTION, "call_args": [
        {"name": "netuid", "value": NETUID}, {"name": "mecid", "value": 0}, {"name": "commit", "value": "0x" + bytes(80).hex()},
        {"name": "reveal_round", "value": 25_123_456}, {"name": "commit_reveal_version", "value": 4}]}
    return {"call_module": "Proxy", "call_function": "proxy", "call_args": [
        {"name": "real", "value": {"Id": validator_ss58}}, {"name": "force_proxy_type", "value": "Weights"},
        {"name": "call", "value": inner}]}


@pytest.mark.parametrize("case", ["decoded only", "bytes and decoded"])
def test_n1_an_sdk_plan_is_read_from_its_bytes_only(case):
    holder = {}

    def client_for(real):
        holder["client"] = client = _SdkClient(None)
        return client

    world = _yuma(client_for, live=False)
    decoded = _decoded_commit(world.validator.ss58_address)
    if case == "decoded only":
        holder["client"].plan_calls = [SimpleNamespace(value=decoded)]
    else:  # the bytes act for another account; the decoded form beside them names the validator
        holder["client"].plan_calls = [SimpleNamespace(data=proxied(_other(), commit_call()), value=decoded)]
    assert world.plan()["ok"] is False, "the decoded form of an SDK plan's call was read in place of its bytes"


def _read_decoded(raw):
    extra = {"decoded": True} if "decoded" in inspect.signature(describe).parameters else {}
    return describe(raw, **extra)


GOOD_PLAIN = [{"name": "netuid", "value": NETUID}, {"name": "mecid", "value": 0}, {"name": "dests", "value": [1, 2]},
              {"name": "weights", "value": [3, 4]}, {"name": "version_key", "value": 5}]


def _with(name, value=..., *, drop=False, twice=False):
    out = []
    for item in GOOD_PLAIN:
        if item["name"] != name:
            out.append(dict(item))
        elif drop:
            out.append({"name": name})
        else:
            out.append({"name": name, "value": item["value"] if value is ... else value})
            if twice:
                out.append({"name": name, "value": item["value"]})
    return out


MALFORMED = [
    pytest.param([dict(item, value=0) if item["name"] in ("dests", "weights") else item for item in GOOD_PLAIN],
                 id="a number where a list is due"),
    pytest.param(_with("weights", [70_000, 1]), id="a value out of range"),
    pytest.param(_with("netuid", "7"), id="a number given as text"),
    pytest.param(_with("mecid", True), id="a bool for a number"),
    pytest.param(_with("netuid", twice=True), id="a name twice"),
    pytest.param(_with("version_key", drop=True), id="an argument without a value"),
    pytest.param(_with("weights", [3]), id="rows of different lengths"),
]


@pytest.mark.parametrize("args", MALFORMED)
def test_n1_malformed_decoded_arguments_are_refused(args):
    with pytest.raises(PlannedCallUnreadable):
        _read_decoded({"call_module": "SubtensorModule", "call_function": PLAIN_FUNCTION, "call_args": args})


def test_n1_a_well_formed_decoded_call_is_read():
    described = _read_decoded({"call_module": "SubtensorModule", "call_function": PLAIN_FUNCTION, "call_args": GOOD_PLAIN})
    assert described["function"] == PLAIN_FUNCTION and described["proxy"] is None


# -------------------------------------------------- H2/N2: the call the SDK signs --------------------


SIGN_CASES = [
    pytest.param(lambda real: dict(execute_call=proxied(real, commit_call(commit=bytes(range(1, 81)), reveal_round=25_123_999))),
                 True, id="re-encrypted commit"),
    pytest.param(lambda real: dict(execute_call=proxied(_other(), commit_call())), False, id="another account"),
    pytest.param(lambda real: dict(execute_call=proxied(real, plain_call())), False, id="the plain call"),
    pytest.param(lambda real: dict(execute_call=proxied(real, commit_call(netuid=8))), False, id="another subnet"),
    pytest.param(lambda real: dict(plan_calls=[proxied(real, commit_call(commit=bytes(200)))]), False,
                 id="a payload signed as its hash"),
    pytest.param(lambda real: dict(execute_call=proxied(_other(), commit_call()), wraps_errors=True), False,
                 id="the SDK wraps the refusal"),
]


@pytest.mark.parametrize("make, sent", SIGN_CASES)
def test_h2_the_key_signs_only_the_checked_call(make, sent):
    def client_for(real):
        options = make(real)
        plan_calls = options.pop("plan_calls", [proxied(real, commit_call())])
        return _SdkClient(*plan_calls, **options)

    world = _yuma(client_for)
    client = world.chain.client
    if sent:
        assert world.send()["sent"] is True
        assert len(world.operator.signed) == 1 and len(client.submitted) == 1
        return
    with pytest.raises(VectorRefused):
        world.send()
    assert world.operator.signed == [] and client.submitted == [], "the key signed a call that was not the checked one"
    # N2: a refusal at the send boundary (nothing signed) does not make the vector the day's accepted vector
    assert world.sender.state.days == {} and world.sender.state.last_valid is None


class _SdkNullChain(N.FakeNullChain):
    """FakeNullChain for every read; plan_raw_weights / send_raw_weights are the REAL BittensorNullBackend."""

    client = None
    sdk = None

    def _sdk(self):
        if self.sdk is None:
            self.sdk = _backend(N.BittensorNullBackend, self.client)
        return self.sdk

    def plan_raw_weights(self, **kwargs):
        return self._sdk().plan_raw_weights(**kwargs)

    def send_raw_weights(self, **kwargs):
        return self._sdk().send_raw_weights(**kwargs)


ROW = dict(dests=(2, 3), weights=(65535, 30000), version_key=3)


def _null(client_for):
    chain = _SdkNullChain(netuid=NETUID, commit_reveal=False)
    validator, operator = throwaway_keypair(), _Key()
    chain.client = client_for(public_key_of(validator.ss58_address))
    chain.register(0, validator.ss58_address)
    for uid in (2, 3):
        chain.register(uid, throwaway_keypair().ss58_address)
    chain.stake = {0: 1_000_000}
    chain.grant_weights_proxy(validator.ss58_address, operator.ss58_address)
    settings = replace(live_test_settings(netuid=NETUID), validator_hotkey_ss58=validator.ss58_address)
    sender = N.NullWeightSender(settings, chain, rules=N.SendRules(expect_commit_reveal=False), key_loader=lambda path: operator)
    vector = N.WeightVector(netuid=NETUID, day=DAY, version_key=3, uids=(2, 3), units=(65535, 30000))
    return chain, sender, vector, operator


NULL_CASES = [
    pytest.param(lambda real: proxied(real, plain_call(**ROW)), True, id="the same row"),
    pytest.param(lambda real: proxied(real, plain_call(**dict(ROW, weights=(65535, 30001)))), False, id="other weights"),
    pytest.param(lambda real: proxied(_other(), plain_call(**ROW)), False, id="another account"),
]


@pytest.mark.parametrize("execute_call, sent", NULL_CASES)
def test_h2_the_null_key_signs_only_the_checked_row(execute_call, sent):
    chain, sender, vector, operator = _null(
        lambda real: _SdkClient(proxied(real, plain_call(**ROW)), execute_call=execute_call(real)))
    if sent:
        assert sender.send(vector)["sent"] is True
        assert len(operator.signed) == 1 and len(chain.client.submitted) == 1
        return
    with pytest.raises(N.NullRefused):
        sender.send(vector)
    assert operator.signed == [] and chain.client.submitted == [], "the key signed a row that was not the checked one"
    assert sender.state.last_vector_sha256 is None


def test_h2_the_send_time_plan_must_be_the_whole_checked_call():
    """The plan made at send time has the same module, function and proxy but other weights: refused before execute()."""
    def client_for(real):
        other_row = proxied(real, plain_call(**dict(ROW, weights=(65535, 30001))))
        return _SdkClient(proxied(real, plain_call(**ROW)), other_row, execute_call=other_row)

    chain, sender, vector, operator = _null(client_for)
    with pytest.raises(N.NullRefused):
        sender.send(vector)
    assert chain.client.executed == 0 and operator.signed == []


class _RecomposeOnce(FakeChain):
    """The fake chain plans the checked call; while recompose is on, it plans another call at send."""

    recompose = True
    _sending = False

    def plan_weights(self, **kwargs):
        plan = super().plan_weights(**kwargs)
        if self._sending and self.recompose:
            plan = dict(plan, call=dict(plan["call"], function=PLAIN_FUNCTION))
        return plan

    def send_weights(self, **kwargs):
        self._sending = True
        try:
            return super().send_weights(**kwargs)
        finally:
            self._sending = False


def test_n2_a_refusal_at_send_leaves_the_day_unaccepted():
    world = _yuma(None, chain_cls=_RecomposeOnce)
    with pytest.raises(VectorRefused):
        world.send()
    assert world.chain.weight_calls == []
    assert world.sender.state.days == {} and world.sender.state.last_valid is None
    assert world.sender.state.outage_vector(NOW) is None, "a refused vector became the outage rule's last valid vector"
    world.chain.recompose = False  # the retry, with nothing changed at send: sent, and only now accepted
    assert world.send()["sent"] is True
    assert world.sender.state.days[DAY]["sends"] == 1 and world.sender.state.last_valid is not None
