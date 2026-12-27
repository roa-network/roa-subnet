"""Core build round 1, module R1-A: the weight row, the planned call, the signing payload and the
commitment-burn switch. Must-fail tests first: each one below fails on the pinned base tree and passes on
the round 1 code. All data are TEST DATA (throwaway keys, fake chains); no network, no key file, nothing sent.

- burn-only row: before validation day, or with no miner share, the row is exactly [(burn UID, 65535)]
- the plain weights call is decoded and compared exactly with the built row (no silent default)
- the encrypted commit: the outer call is checked and the inner row is marked unreadable
- the prepared extrinsic's genesis hash and runtime spec version are checked before anything is signed
- the commitment-burn switch is refused in every form, unconditionally
- the miner keys of the row pass the sanctions gate before the row is signed (fail closed)
- the rounding carry ledger never carries more than a row's rounding (no cap inflation)
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from roa.common import plancall as PC
from roa.common.config import MAINNET_GENESIS_HASH
from roa.economy import nullweights as N
from test_eco_nullweights import NETUID, DAY, Stage, shares_of


# ---------------------------------------------------------------------------
# burn-only row
# ---------------------------------------------------------------------------


def test_burn_only_row_is_exactly_the_burn_uid_at_65535():
    stage = Stage()
    build = N.build_burn_only_row(dict(stage.chain.uids), NETUID, DAY, version_key=3, burn_uid=1)
    assert build.vector.uids == (1,) and build.vector.units == (N.U16_MAX,)


def test_burn_only_row_refuses_an_unregistered_or_missing_burn_uid():
    stage = Stage()
    with pytest.raises(N.NullRefused):
        N.build_burn_only_row(dict(stage.chain.uids), NETUID, DAY, version_key=3, burn_uid=None)
    with pytest.raises(N.NullRefused):
        N.build_burn_only_row(dict(stage.chain.uids), NETUID, DAY, version_key=3, burn_uid=99)


def test_an_empty_row_is_refused_when_empty_is_forbidden():
    stage = Stage()
    shares = shares_of({}, stage.hotkeys)
    with pytest.raises(N.NullRefused, match="empty"):
        N.build_row(shares, dict(stage.chain.uids), NETUID, DAY, version_key=3, forbid_empty=True)


def test_a_burn_only_sender_refuses_a_row_that_names_a_miner():
    stage = Stage()
    sender = stage.sender(burn_only=True, burn_uid=1)
    with pytest.raises(N.NullRefused, match="burn"):
        sender.prepare(stage.row().vector)
    assert stage.chain.weight_calls == []


def test_a_burn_only_sender_sends_the_burn_row():
    stage = Stage()
    stage.chain.min_allowed_weights = 1
    vector = N.build_burn_only_row(dict(stage.chain.uids), NETUID, DAY, version_key=3, burn_uid=1).vector
    result = stage.sender(burn_only=True, burn_uid=1).send(vector)
    assert result["sent"] is True
    assert stage.chain.weight_calls[-1]["chain_uids"] == [1]


def test_a_burn_only_sender_without_a_burn_uid_is_refused():
    stage = Stage()
    vector = N.build_burn_only_row(dict(stage.chain.uids), NETUID, DAY, version_key=3, burn_uid=1).vector
    with pytest.raises(N.NullRefused):
        stage.sender(burn_only=True, burn_uid=None).prepare(vector)


# ---------------------------------------------------------------------------
# the planned call: plain decode + exact compare; commit outer check + inner unreadable
# ---------------------------------------------------------------------------


class _NoEchoChain(N.FakeNullChain):
    """A chain whose plan gives no chain_uids/chain_values (as the real SDK plan) and, optionally,
    another row inside the planned call than the one asked for."""

    swap_row: bool = False

    def plan_raw_weights(self, **kwargs):
        plan = super().plan_raw_weights(**kwargs)
        plan.pop("chain_uids", None)
        plan.pop("chain_values", None)
        if self.swap_row and plan["call"]["function"] == PC.PLAIN_FUNCTION:
            args = dict(plan["call"]["args"])
            args["weights"] = list(reversed(args["weights"]))
            plan["call"] = dict(plan["call"], args=args)
        return plan

    def send_raw_weights(self, **kwargs):  # never reached in the refusal tests
        raise AssertionError("nothing may be sent")


def _stage_with(chain_cls, commit_reveal=False):
    stage = Stage(commit_reveal=commit_reveal)
    old = stage.chain
    chain = chain_cls(netuid=NETUID, commit_reveal=commit_reveal)
    chain.uids = dict(old.uids)
    chain.stake = dict(old.stake)
    chain.proxies = old.proxies
    stage.chain = chain
    return stage


def test_plain_call_with_another_row_inside_is_refused():
    stage = _stage_with(_NoEchoChain)
    stage.chain.swap_row = True
    with pytest.raises(N.NullRefused, match="row"):
        stage.sender().prepare(stage.row().vector)


def test_plain_call_row_is_decoded_and_matches_exactly():
    stage = _stage_with(_NoEchoChain)
    ready = stage.sender().prepare(stage.row().vector)
    assert ready.ready is True and ready.ciphertext_row_opaque is False


def test_plain_call_without_readable_row_is_refused():
    class _NoArgs(_NoEchoChain):
        def plan_raw_weights(self, **kwargs):
            plan = super().plan_raw_weights(**kwargs)
            args = dict(plan["call"]["args"])
            args.pop("dests")
            plan["call"] = dict(plan["call"], args=args)
            return plan

    stage = _stage_with(_NoArgs)
    with pytest.raises(N.NullRefused):
        stage.sender().prepare(stage.row().vector)


def test_commit_call_marks_the_inner_row_unreadable():
    stage = _stage_with(_NoEchoChain, commit_reveal=True)
    ready = stage.sender().prepare(stage.row().vector)
    assert ready.ready is True and ready.ciphertext_row_opaque is True


def test_echo_row_that_differs_from_the_built_row_is_still_refused():
    class _BadEcho(N.FakeNullChain):
        def plan_raw_weights(self, **kwargs):
            plan = super().plan_raw_weights(**kwargs)
            plan["chain_values"] = list(reversed(plan["chain_values"]))
            return plan

    stage = _stage_with(_BadEcho)
    with pytest.raises(N.NullRefused, match="row"):
        stage.sender().prepare(stage.row().vector)


# ---------------------------------------------------------------------------
# the prepared extrinsic: genesis + spec checked before signing
# ---------------------------------------------------------------------------


from _fix6_unsigned import GENESIS, extension_bytes, make_unsigned, signed_data  # noqa: E402
from test_round1201_fix6 import _RealShapeClient, _send  # noqa: E402
from roa.common.keys import public_key_of  # noqa: E402


def _maker(**changes):
    def make(call, address):
        return make_unsigned(call, address=address, public_key=public_key_of(address), **changes)
    return make


def test_a_prepared_extrinsic_at_another_runtime_is_refused_before_signing():
    make = _maker(spec_version=498, additional=signed_data(spec=498))
    with pytest.raises(PC.PlanChangedAtSend, match="runtime"):
        _send(make=make)


def test_a_prepared_extrinsic_for_another_genesis_is_refused_before_signing():
    from roa.common.testing import throwaway_keypair
    from test_round1130_fix3 import BIG, NETUID as N3, _backend, _Key, commit_call, proxied

    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _RealShapeClient(call)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=N3, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    with pytest.raises(PC.PlanChangedAtSend, match="genesis"):
        backend._execute_checked("intent", netuid=N3, signer=key, proxy_for=validator, checked_call=report["call"],
                                 expected_genesis="0x" + "22" * 32)
    assert key.signed == [] and client.submitted == []


def test_a_prepared_extrinsic_with_the_pinned_genesis_and_spec_is_signed():
    from roa.common.testing import throwaway_keypair
    from test_round1130_fix3 import BIG, NETUID as N3, _backend, _Key, commit_call, proxied

    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _RealShapeClient(call)
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=N3, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    outcome = backend._execute_checked("intent", netuid=N3, signer=key, proxy_for=validator,
                                       checked_call=report["call"], expected_genesis=GENESIS)
    assert outcome["success"] is True and len(key.signed) == 1


def test_send_raw_weights_hands_the_permit_genesis_to_the_signing_check(monkeypatch):
    from roa.common.chain import ACTION_SET_WEIGHTS
    from roa.common.testing import test_permit
    backend = N.BittensorNullBackend.__new__(N.BittensorNullBackend)
    seen = {}
    genesis = "0x" + "11" * 32
    monkeypatch.setattr(N.BittensorNullBackend, "genesis_hash", lambda self: genesis)
    monkeypatch.setattr(N.BittensorNullBackend, "_raw_intent", lambda self, *a: "intent")

    def capture(self, intent, **kwargs):
        seen.update(kwargs)
        return {"success": True}

    monkeypatch.setattr(N.BittensorNullBackend, "_execute_checked", capture)
    permit = test_permit(type("C", (), {"genesis_hash": staticmethod(lambda: genesis)})(), ACTION_SET_WEIGHTS)
    backend.send_raw_weights(netuid=7, uids=[1], units=[1], version_key=0, signer=object(), proxy_for=None,
                             permit=permit, checked_call={"module": "SubtensorModule", "function": "x"})
    assert seen.get("expected_genesis") == genesis


# ---------------------------------------------------------------------------
# commitment-burn switch: refused unconditionally
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module,function,args", [
    ("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 57, "enabled": True}),
    ("AdminUtils", "sudo_set_commit_burn_config", {"netuid": 615, "mechanism": 0}),
    ("Commitments", "set_commit_burn_config", {"netuid": 57, "channel": 0}),
    ("Sudo", "sudo", {"call": {"call_module": "AdminUtils", "call_function": "sudo_set_commit_burn_enabled"}}),
    ("Commitments", "sudo_set_commit_burn", {"netuid": 3}),
])
def test_the_commitment_burn_switch_is_refused(module, function, args):
    problems = PC.forbidden_call_problems(module, function, args)
    assert problems and all("commitment-burn" in text for text in problems)
    with pytest.raises(PC.ForbiddenOwnerCall):
        PC.refuse_forbidden_call(module, function, args)


def test_a_decoded_commitment_burn_call_is_never_a_good_weights_call():
    call = {"module": "AdminUtils", "function": "sudo_set_commit_burn_enabled", "proxy": None, "args": {}}
    problems = PC.weights_call_problems(call, expected_function=PC.PLAIN_FUNCTION, proxy_for=None)
    assert any("commitment-burn" in text for text in problems)


def test_storage_write_of_commit_burn_config_is_refused():
    with pytest.raises(PC.ForbiddenOwnerCall):
        PC.refuse_forbidden_call("System", "set_storage", {"items": [["Commitments.CommitBurnConfig", "0x01"]]})


def test_ordinary_calls_are_not_refused_by_the_burn_guard():
    assert PC.forbidden_call_problems("Commitments", "set_commitment", {"netuid": 57}) == []
    assert PC.forbidden_call_problems("SubtensorModule", PC.PLAIN_FUNCTION, {"netuid": 57}) == []


def test_the_commitment_call_builder_refuses_the_burn_switch(monkeypatch):
    from roa.common import chain as CH

    with pytest.raises(PC.ForbiddenOwnerCall):
        CH.refuse_forbidden_owner_call("AdminUtils", "sudo_set_commit_burn_enabled", {"netuid": 615})


# ---------------------------------------------------------------------------
# miner keys through the sanctions gate before the row is signed
# ---------------------------------------------------------------------------


class _Gate:
    def __init__(self, answer):
        self.answer = answer
        self.asked = []

    def check_hotkeys(self, hotkeys):
        from roa.common.sanctions import Decision

        self.asked.append(list(hotkeys))
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is None:
            return None
        return Decision(self.answer, "test")


def test_a_gate_that_refuses_stops_the_row():
    stage = Stage()
    gate = _Gate(False)
    with pytest.raises(N.NullRefused, match="sanctions"):
        stage.sender(sanctions_gate=gate).prepare(stage.row().vector)
    assert gate.asked and stage.chain.weight_calls == []


@pytest.mark.parametrize("answer", [None, RuntimeError("down")])
def test_a_gate_that_does_not_answer_stops_the_row(answer):
    stage = Stage()
    with pytest.raises(N.NullRefused, match="sanctions"):
        stage.sender(sanctions_gate=_Gate(answer)).prepare(stage.row().vector)


def test_a_clean_gate_lets_the_row_through_and_sees_every_miner_key():
    stage = Stage()
    gate = _Gate(True)
    vector = stage.row().vector
    ready = stage.sender(sanctions_gate=gate).prepare(vector)
    assert ready.ready is True
    assert sorted(gate.asked[0]) == sorted(stage.chain.uids[uid] for uid in vector.uids)


def test_a_required_gate_that_is_missing_stops_the_row():
    stage = Stage()
    with pytest.raises(N.NullRefused, match="sanctions"):
        stage.sender(require_sanctions_gate=True).prepare(stage.row().vector)


# ---------------------------------------------------------------------------
# carry ledger: no cap inflation; head text corrected (no min-1 rule)
# ---------------------------------------------------------------------------


def test_an_inflated_carry_is_refused():
    stage = Stage()
    shares = shares_of({2: Fraction(1, 2), 3: Fraction(1, 2)}, stage.hotkeys)
    carry = {stage.hotkeys[4]: Fraction(1, 10)}  # a tenth of the row: far more than any rounding
    with pytest.raises(N.NullRefused, match="carry"):
        N.build_row(shares, dict(stage.chain.uids), NETUID, DAY, version_key=3, carry_in=carry)


def test_a_rounding_sized_carry_is_kept():
    stage = Stage()
    shares = shares_of({2: Fraction(1, 2), 3: Fraction(1, 2)}, stage.hotkeys)
    carry = {stage.hotkeys[4]: Fraction(1, 10**6)}
    build = N.build_row(shares, dict(stage.chain.uids), NETUID, DAY, version_key=3, carry_in=carry)
    assert build.vector is not None


def test_the_module_head_no_longer_promises_a_minimum_unit():
    assert "at least one unit" not in N.__doc__
    assert "carry" in N.__doc__
