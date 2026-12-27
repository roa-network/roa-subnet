"""Code round 2026-11-30, fix pass 1 (review M5): before/after regressions of the plan-check fix.

This file imports ONLY names the RC12 base tree already has, so it runs unchanged on both trees:
copy it into a scratch copy of base/ and run it there, then run it in work/. No new module is copied.

Expected (per test; "base" = RC12, "work" = this round):

| Test | base | work | The base behaviour it catches |
|---|---|---|---|
| test_l735_an_sdk_plan_with_a_wrong_call_passed_the_preview[other account] | FAILS: report ok is True | passes | the SDK backend's report carried no "call" (Plan.to_dict() has none), so the preview's call check skipped itself: a plan acting for another account was "ok" |
| test_l735_...[no call at all] | FAILS: ok is True | passes | same: an SDK plan with no call at all was "ok" |
| test_l735_...[the right call] | passes | passes | control: the right plan is ok on both trees |
| test_the_weight_sender_sent_a_plan_the_new_check_refuses[no call] | FAILS: DID NOT RAISE (sent) | passes | the old check skipped a plan without a call (L735) |
| test_the_weight_sender_sent_...[no proxy / Staking proxy / other account] | FAILS: DID NOT RAISE (sent) | passes | the old check compared the function name only: no proxy check at all |
| test_the_weight_sender_already_refused_the_outer_proxy_call | passes | passes | NOT a regression proof: base already refused a plan naming Proxy.proxy (function name check); kept so it stays refused |
| test_the_null_sender_sent_a_plan_the_new_check_refuses[all five edits] | FAILS: DID NOT RAISE (sent) | passes | the Null sender (the v3 path) had no planned-call check at all |
| test_the_unedited_plans_still_send | passes | passes | control: nothing that sent before is refused |

A test that ERRORS (exception other than the assertion, or a collection error) on either tree is a fault of this
harness, not a result: report it as such. Each edit builds the whole call itself, from fields both trees' fake
plans carry ("origin" and call.function), so no edit depends on the new "proxy" field of the work fakes.

Throwaway keys in memory, fake chains, a stand-in SDK client: no network, no key file.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

import pytest

from roa.common import Mode, Settings
from roa.common.chain import BittensorBackend
from roa.common.fakechain import FakeChain
from roa.common.keys import public_key_of
from roa.common.testing import TEST_KEY_PATH, live_test_settings, throwaway_keypair
from roa.economy import nullweights as N
from roa.validator.ranking import CitizenStanding, build_day
from roa.validator.scoring import DayScore
from roa.validator.weights import VectorRefused, WeightSender

F = Fraction
NETUID = 7
DAY = "2026-12-02"

# Test data: spec 497 numbers (Proxy.proxy 16/0, account kind Id 0, Weights 20, SubtensorModule 7, commit 118, plain 119).


def _commit_call(netuid=NETUID, commit=b"\x01\x02\x03", reveal_round=6):
    assert len(commit) < 64  # one-byte length prefix only
    return bytes([7, 118]) + netuid.to_bytes(2, "little") + b"\x00" + bytes([len(commit) << 2]) + commit + \
        reveal_round.to_bytes(8, "little") + (4).to_bytes(2, "little")


def _plain_call(netuid=NETUID):
    return bytes([7, 119]) + netuid.to_bytes(2, "little") + b"\x00" + bytes([2 << 2]) + b"\x01\x00\x02\x00" + \
        bytes([2 << 2]) + b"\x03\x00\x04\x00" + (5).to_bytes(8, "little")


def _proxied(real: bytes, inner: bytes) -> bytes:
    return bytes([16, 0, 0]) + real + bytes([1, 20]) + inner


def _references(netuid, real_ss58):
    """The reference calls the work backend asks the chain's metadata to encode (unused on base)."""
    commit = _commit_call(netuid)
    return commit, _plain_call(netuid), _proxied(public_key_of(real_ss58), commit)


class _SdkPlan:
    """A stand-in SDK 11.3.2 Plan: to_dict() has exactly the keys the SDK's Plan.to_dict() gives (no "call");
    the built call is the attribute .call (absent when has_call is False)."""

    def __init__(self, call, has_call=True):
        if has_call:
            self.call = call
        self.ok = True

    def to_dict(self):
        return {"op": "set_weights", "summary": "", "signer": "hotkey", "signer_address": "", "args": {},
                "fee_tao": "0", "shielded": False, "spend_tao": "0", "spend_unbounded": False, "effects": [],
                "warnings": [], "violations": [], "ok": True, "preview": None, "docs_url": None}


class _SdkClient:
    def __init__(self, plan):
        self._plan = plan

    def plan(self, intent, signer, **kwargs):
        return self._plan


class _SdkPlanChain(FakeChain):
    """The fake chain for every read; plan_weights is the REAL BittensorBackend.plan_weights over a stand-in client."""

    sdk_plan = None

    def plan_weights(self, **kwargs):
        backend = BittensorBackend(Settings(network="local", netuid=self.netuid), client=_SdkClient(self.sdk_plan))
        backend._weights_intent = lambda *args: "intent"
        backend._weights_policy = lambda netuid: "policy"
        backend._reference_calls = _references  # work only (fix pass 1, H1): the chain's own numbers
        backend._runtime_identity = lambda: 497  # work only (fix pass 2, H1): one runtime for the plan and its table
        return backend.plan_weights(**kwargs)


class _EditedChain(FakeChain):
    """The fake chain, with the plan the SENDER checks changed by 'edit'; the chain's own send is unchanged."""

    edit = None
    _sending = False

    def plan_weights(self, **kwargs):
        plan = super().plan_weights(**kwargs)
        return plan if self._sending or self.edit is None else self.edit(plan)

    def send_weights(self, **kwargs):
        self._sending = True
        try:
            return super().send_weights(**kwargs)
        finally:
            self._sending = False


class _World:
    def __init__(self, chain_cls=_EditedChain, live=True):
        self.chain = chain_cls(netuid=NETUID, block=1_000)
        self.validator, self.operator = throwaway_keypair(), throwaway_keypair()
        self.chain.register(0, self.validator.ss58_address)
        self.chain.grant_weights_proxy(self.validator.ss58_address, self.operator.ss58_address)
        standings, scores = [], {}
        for index in range(5):
            key = throwaway_keypair()
            self.chain.register(index + 1, key.ss58_address)
            standings.append(CitizenStanding(hotkey=key.ss58_address, uid=index + 1, citizen_number=index + 1, oath_block=100 + index))
            scores[key.ss58_address] = DayScore(key.ss58_address, F(0), F(0), F(1), F(0), F(1), F(95 - 3 * index, 100), False)
        self.result = build_day(netuid=NETUID, day=DAY, standings=standings, scores=scores, owner_uid=0)
        self.registry = {s.uid: s.hotkey for s in standings}
        settings = Settings(network="local", netuid=NETUID, validator_hotkey_ss58=self.validator.ss58_address,
                            mode=Mode.LIVE if live else Mode.DRY_RUN, key_path=TEST_KEY_PATH if live else None)
        self.sender = WeightSender(settings, self.chain, key_loader=lambda path: self.operator)

    def send(self):
        return self.sender.send(self.result, published_sha256=self.result.vector.sha256, registry_hotkeys=self.registry,
                                now=datetime(2026, 12, 2, 3, 5, tzinfo=timezone.utc))

    def plan(self):
        return self.sender.plan(self.result, published_sha256=self.result.vector.sha256, registry_hotkeys=self.registry,
                                operator_address=self.operator.ss58_address)


# -- L735 through the real SDK backend's report ----------------------------------------------------


@pytest.mark.parametrize("case", ["other account", "no call at all", "the right call"])
def test_l735_an_sdk_plan_with_a_wrong_call_passed_the_preview(case):
    world = _World(_SdkPlanChain, live=False)
    validator = public_key_of(world.validator.ss58_address)
    if case == "other account":
        world.chain.sdk_plan = _SdkPlan(_proxied(public_key_of(throwaway_keypair().ss58_address), _commit_call(commit=bytes(40))))
    elif case == "no call at all":
        world.chain.sdk_plan = _SdkPlan(None, has_call=False)
    else:
        world.chain.sdk_plan = _SdkPlan(_proxied(validator, _commit_call(commit=bytes(40))))
    report = world.plan()
    if case == "the right call":
        assert report["ok"] is True, report["failures"]
    else:
        assert report["ok"] is False, "the preview passed a plan whose call was not checked"


# -- the edits: each builds the whole call --------------------------------------------------------


def _call(plan, proxy):
    return {"module": "SubtensorModule", "function": plan["call"]["function"], "proxy": proxy}


def _no_call(plan):
    return {key: value for key, value in plan.items() if key != "call"}


def _outer_call(plan):
    return dict(plan, call={"module": "Proxy", "function": "proxy", "proxy": None})


def _no_proxy(plan):
    return dict(plan, call=_call(plan, None))


def _staking_proxy(plan):
    return dict(plan, call=_call(plan, {"real": plan["origin"], "proxy_type": "Staking"}))


def _other_account(plan):
    return dict(plan, call=_call(plan, {"real": throwaway_keypair().ss58_address, "proxy_type": "Weights"}))


SENT_BY_BASE = [
    pytest.param(_no_call, id="no call"),
    pytest.param(_no_proxy, id="no proxy"),
    pytest.param(_staking_proxy, id="Staking proxy"),
    pytest.param(_other_account, id="other account"),
]
ALL_EDITS = SENT_BY_BASE + [pytest.param(_outer_call, id="outer proxy call")]


@pytest.mark.parametrize("edit", SENT_BY_BASE)
def test_the_weight_sender_sent_a_plan_the_new_check_refuses(edit):
    world = _World()
    world.chain.edit = edit
    with pytest.raises(VectorRefused):
        world.send()
    assert world.chain.weight_calls == []
    dry = _World(live=False)
    dry.chain.edit = edit
    assert dry.plan()["ok"] is False


def test_the_weight_sender_already_refused_the_outer_proxy_call():
    world = _World()
    world.chain.edit = _outer_call
    with pytest.raises(VectorRefused):
        world.send()
    assert world.chain.weight_calls == []


class _EditedNullChain(N.FakeNullChain):
    edit = None
    _sending = False

    def plan_raw_weights(self, **kwargs):
        plan = super().plan_raw_weights(**kwargs)
        return plan if self._sending or self.edit is None else self.edit(plan)

    def send_raw_weights(self, **kwargs):
        self._sending = True
        try:
            return super().send_raw_weights(**kwargs)
        finally:
            self._sending = False


def _null_stage(edit=None):
    chain = _EditedNullChain(netuid=NETUID, commit_reveal=False)
    validator, operator = throwaway_keypair(), throwaway_keypair()
    chain.register(0, validator.ss58_address)
    for uid in (2, 3):
        chain.register(uid, throwaway_keypair().ss58_address)
    chain.stake = {0: 1_000_000}
    chain.grant_weights_proxy(validator.ss58_address, operator.ss58_address)
    chain.edit = edit
    settings = replace(live_test_settings(netuid=NETUID), validator_hotkey_ss58=validator.ss58_address)
    sender = N.NullWeightSender(settings, chain, rules=N.SendRules(expect_commit_reveal=False), key_loader=lambda path: operator)
    vector = N.WeightVector(netuid=NETUID, day=DAY, version_key=3, uids=(2, 3), units=(65535, 30000))
    return chain, sender, vector


@pytest.mark.parametrize("edit", ALL_EDITS)
def test_the_null_sender_sent_a_plan_the_new_check_refuses(edit):
    chain, sender, vector = _null_stage(edit)
    with pytest.raises(N.NullRefused):
        sender.send(vector)
    assert chain.weight_calls == [] and sender.state.last_vector_sha256 is None


def test_the_unedited_plans_still_send():
    assert _World(live=False).plan()["ok"] is True
    world = _World()
    assert world.send()["sent"] is True and len(world.chain.weight_calls) == 1
    chain, sender, vector = _null_stage()
    assert sender.send(vector)["sent"] is True and len(chain.weight_calls) == 1

