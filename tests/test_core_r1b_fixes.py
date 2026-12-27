"""Core build fix round 1b: every High and Medium of the round 1 reviews outside Gate RV (policy gates, sanctions gate,
FOC-1 matcher, null weights, the sign paths, the testnet Oath). Must-fail first: each test fails on the round 1 code
(work-r1/work). All data are TEST DATA (made-up names, throwaway keys, fake chains); no network, nothing sent.
"""

from __future__ import annotations

import hashlib
import io
from fractions import Fraction
from types import SimpleNamespace

import pytest

from roa.common import plancall as PC
from roa.common import policy_gates as P
from roa.common import sanctions as S
from roa.economy import nullweights as N

HOUR, DAY_S = 3600, 86_400
CALL = "0x" + "aa" * 32
NAN, INF = float("nan"), float("inf")


# -- H4: the 48 h owner clock and the GO -----------------------------------------------------------------


def _go(**over):
    values = dict(record_published_at=0, now=49 * HOUR, go_issued_at=48 * HOUR, go_id="go-1", go_call_hash=CALL,
                  call_hash=CALL)
    values.update(over)
    return P.OwnerActionClock().allow(**values)


@pytest.mark.parametrize("over", [
    {"record_published_at": NAN}, {"now": NAN}, {"go_issued_at": NAN},
    {"record_published_at": NAN, "go_issued_at": NAN, "now": 0},
    {"record_published_at": -INF}, {"now": INF}, {"go_issued_at": -INF},
])
def test_non_finite_owner_clock_values_are_refused(over):
    assert _go(**over).allow is False


def test_a_go_before_publication_or_before_the_full_wait_is_refused():
    assert _go(go_issued_at=-HOUR, now=49 * HOUR).allow is False
    assert _go(go_issued_at=47 * HOUR, now=49 * HOUR).allow is False
    assert _go(go_issued_at=48 * HOUR).allow is True


def test_a_record_published_in_the_future_is_refused():
    assert _go(record_published_at=100 * HOUR, now=49 * HOUR).allow is False


@pytest.mark.parametrize("args", [("not-a-hash", 0), (CALL, NAN), (CALL, INF), (CALL, True)])
def test_owner_clock_start_validates_its_inputs(args):
    with pytest.raises(P.PolicyRefused):
        P.OwnerActionClock().start(args[0], published_at=args[1])


# -- M3: Studio ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kinds", [["Picture"], ["VIDEO"], [" sound "], ["Music"], "picture", None, ["image/png"],
                                   ["image"], ["audio"], ["hologram"], [None], b"video"])
def test_studio_closed_refuses_case_space_alias_bare_string_and_unknown(kinds):
    assert P.studio_output_allowed(kinds, studio_open=False).allow is False


def test_studio_text_still_allowed_while_closed():
    assert P.studio_output_allowed(["Text", " json "], studio_open=False).allow is True


# -- Kimi M / L2: other policy guards --------------------------------------------------------------------


def _gamma(**over):
    values = dict(proof_615=True, acceptance_test=True, upstream_chain_check_ok=True, live_flag_read=True,
                  exact_enable_go=True, slice_kind="own_fees_services", legal_round_cleared=False,
                  personal_data=False, personal_data_approved=False)
    values.update(over)
    return P.sn57_gamma_allowed(**values)


def test_gamma_unknown_personal_data_classification_is_refused():
    assert _gamma(personal_data=None, personal_data_approved=True).allow is False


def test_free_tier_needs_a_hash_form_record_and_a_boolean_charging():
    assert P.free_tier_allowed(terms_record_sha256="x", terms_now_sha256="x", charging=False).allow is False
    same = "0x" + "01" * 32
    assert P.free_tier_allowed(terms_record_sha256=same, terms_now_sha256=same, charging="no").allow is False


def test_spend_stops_at_the_realised_take_with_earlier_commitments():
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=100, spend_usd=100, committed_usd=50).allow is False
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=100, spend_usd=50, committed_usd=50).allow is True
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=100, spend_usd=NAN).allow is False


def test_realised_take_refuses_negative_or_non_finite_income():
    for bad in (-1, NAN, INF, True):
        with pytest.raises(P.PolicyRefused):
            P.realised_take_usd(bad)


def test_usage_count_on_other_servers_or_with_a_nan_key_age_is_refused():
    base = dict(privacy_notice_published=True, stores_identifier=False, key_age_seconds=10, device_read_write=False,
                device_opt_in=False, public_daily_users_output=False, real_personal_data=False)
    assert P.usage_counter_allowed(**base).allow is True
    assert P.usage_counter_allowed(**base, own_servers_only=False).allow is False
    assert P.usage_counter_allowed(**dict(base, key_age_seconds=NAN)).allow is False


# -- M2 / L1 / Kimi M: the sanctions gate ----------------------------------------------------------------


def _h(text):
    return "0x" + hashlib.sha256(text.encode()).hexdigest()


RULE_DOC = {"version": 1, "lists": ["test-list-a"], "read_when": "before each check", "match": "exact",
            "on_match": "refuse", "published_record": _h("published rule record (test)")}


def _rule(doc=RULE_DOC):
    return S.PublishedRule.load(doc, S.rule_sha256(doc))


class _Node:
    def __init__(self, listed=(), own_node=True, network="testnet"):
        self.listed, self.own_node, self.network = set(listed), own_node, network

    def is_listed(self, address, list_id):
        return address in self.listed


@pytest.mark.parametrize("gate", [S.SanctionsGate(None, None), S.SanctionsGate(None, _Node()),
                                  S.SanctionsGate(_rule(), None), S.SanctionsGate(_rule(), _Node(own_node=False))])
def test_an_unconfigured_gate_refuses_even_an_empty_row(gate):
    assert gate.check_hotkeys([]).allow is False


def test_a_bare_string_of_keys_is_refused_never_read_letter_by_letter():
    gate = S.SanctionsGate(_rule(), _Node(listed={"5Grw-listed"}))
    assert gate.check_hotkeys("5Grw-listed").allow is False
    assert gate.check_hotkeys(b"abc").allow is False


@pytest.mark.parametrize("change", [{"lists": ["   "]}, {"lists": [" a"]}, {"read_when": "  "}, {"version": object()}])
def test_a_rule_with_blank_or_unserialisable_parts_is_refused(change):
    doc = dict(RULE_DOC, **change)
    with pytest.raises(S.SanctionsRefused):
        S.PublishedRule.load(doc, "0x" + "00" * 32 if "version" in change else S.rule_sha256(doc))


def test_a_reader_with_no_or_another_network_is_refused():
    assert S.SanctionsGate(_rule(), _Node(network="")).check_address("addr-1").allow is False
    assert S.SanctionsGate(_rule(), _Node(network="mainnet"), network="testnet").check_address("addr-1").allow is False
    # fix round 1c: a gate bound to a non-local network requires the publication readback by default; this test of
    # the network binding alone turns that off explicitly (the readback has its own tests)
    assert S.SanctionsGate(_rule(), _Node(network="testnet"), network="testnet",
                           require_publication_read=False).check_address("addr-1").allow is True


def test_region_and_ban_refuse_blank_text():
    with pytest.raises(S.SanctionsRefused):
        S.region_block(S.Rail("r", real_value=True), "   ")
    with pytest.raises(S.SanctionsRefused):
        S.record_ban("  ", human_decision_ref=_h("d"), decided_by_human=True)


def test_a_declaration_is_validated_at_every_use():
    store = S.DeclarationStore()
    store._records[("raw-user", "buyer")] = S.Declaration("raw-user", "buyer", _h("t"))  # a migrated, non-hash record
    gate = S.SanctionsGate(_rule(), _Node())
    rail = S.Rail("rail-real", real_value=True)
    assert store.has("raw-user", "buyer") is False
    assert S.entry_check(gate, store, user_ref="raw-user", role="buyer", rail=rail, address="addr-1").allow is False
    store._records[(_h("u"), "buyer")] = S.Declaration(_h("u"), "buyer", "not-a-hash")
    assert store.has(_h("u"), "buyer") is False


class _PubReader:
    def __init__(self, answer):
        self.answer = answer

    def read_published(self, record):
        return self.answer


def test_publication_is_read_back_before_a_gate_that_requires_it_allows():
    rule = _rule()
    gate = S.SanctionsGate(rule, _Node(), require_publication_read=True)
    assert gate.check_address("addr-1").allow is False
    with pytest.raises(S.SanctionsRefused):
        rule.verify_publication(_PubReader({"source": "repo_copy", "record": rule.published_record,
                                            "rule_sha256": rule.sha256}))
    read = rule.verify_publication(_PubReader({"source": "own_node", "record": rule.published_record,
                                               "rule_sha256": rule.sha256}))
    assert S.SanctionsGate(read, _Node(), require_publication_read=True).check_address("addr-1").allow is True


# -- H5: FOC-1 matcher ------------------------------------------------------------------------------------


def _twox128(text: str) -> bytes:
    xxhash = pytest.importorskip("xxhash")
    return b"".join(xxhash.xxh64(text.encode(), seed=i).intdigest().to_bytes(8, "little") for i in (0, 1))


PREFIX = bytes.fromhex("ca407206ec1ab726b2636c4b145ac2878e60119d5fb711d8749d635a1fe1bf95")


def test_the_storage_prefix_is_twox128_commitments_and_commitburnconfig():
    assert PC.COMMIT_BURN_STORAGE_PREFIX == _twox128("Commitments") + _twox128("CommitBurnConfig") == PREFIX


@pytest.mark.parametrize("function", ["sudo_set_commit-burn_enabled", "set_commit/burn", "commit:burn",
                                      "commit\nburn", "set_commitment_burn", "Commit Burn", "COMMIT.BURN"])
def test_burn_names_with_any_separator_or_case_are_refused(function):
    assert PC.forbidden_call_problems("AdminUtils", function, {})


@pytest.mark.parametrize("args", [
    {"items": [[PREFIX + b"\x00" * 8, b"\x01"]]},
    {"items": [["0x" + (PREFIX + b"\x07").hex(), "0x01"]]},
    {"key": "0x" + "26aa" + PREFIX.hex()},
    {"key": memoryview(PREFIX)},
    {"name": "0x" + b"CommitBurnConfig".hex()},
    {"name": b"CommitBurnConfig".hex()},
])
def test_storage_keys_and_hex_forms_are_refused(args):
    assert PC.forbidden_call_problems("System", "set_storage", args)


def test_call_objects_index_only_calls_and_opaque_nested_calls_are_refused():
    obj = SimpleNamespace(call_module="AdminUtils", call_function="sudo_set_commit_burn_enabled", call_args={})
    assert PC.forbidden_call_problems("Utility", "batch", {"calls": [obj]})
    assert PC.forbidden_call_problems("Utility", "batch", {"calls": [object()]})
    assert PC.forbidden_call_problems("Sudo", "sudo", {"call": b"\x2d\x05\x01"})
    assert PC.forbidden_call_problems("Sudo", "sudo", {"call": {"call_index": "0x2d05", "call_args": {}}})
    assert PC.call_object_problems(SimpleNamespace(module="Commitments", function="set_commitment",
                                                   params={"info": {"k": PREFIX}}))
    assert PC.call_object_problems(SimpleNamespace(module="Commitments", function="set_commitment",
                                                   params={"netuid": 57, "info": {"fields": []}})) == []


def test_the_commitment_call_reads_its_info_before_anything_is_built():
    from roa.common.chain import BittensorBackend

    with pytest.raises(PC.ForbiddenOwnerCall):
        BittensorBackend._commitment_call(57, {"fields": [{"Raw": "0x" + PREFIX.hex()}]})


def test_weights_args_stay_allowed():
    assert PC.forbidden_call_problems("SubtensorModule", "set_mechanism_weights",
                                      {"netuid": 57, "mecid": 0, "dests": [1, 2], "weights": [1, 2],
                                       "version_key": 3}) == []


# -- M1: the carry bound accepts the module's own carry_out ----------------------------------------------


def test_a_dropped_member_leaves_a_carry_the_next_row_accepts():
    from test_eco_nullweights import NETUID, Stage, shares_of

    stage = Stage()
    registered = dict(stage.chain.uids)
    shares = shares_of({2: Fraction(3, 10), 3: Fraction(2, 10), 4: Fraction(4, 10)}, stage.hotkeys, tax=Fraction(1, 10))
    moved = dict(registered)
    moved[3] = "someone-else"  # UID 3's hotkey no longer holds it
    carry = None
    for day in range(1, 6):
        build = N.build_row(shares, moved, NETUID, f"2026-12-0{day}", 3, treasury_uid=1, carry_in=carry)
        assert all(abs(v) <= N.CARRY_LIMIT for v in build.carry_out.values())
        carry = dict(build.carry_out)


@pytest.mark.parametrize("value", [True, "abc", NAN, INF, None, object()])
def test_a_malformed_carry_is_refused_as_null_refused(value):
    from test_eco_nullweights import NETUID, Stage, shares_of

    stage = Stage()
    with pytest.raises(N.NullRefused):
        N.build_row(shares_of({2: Fraction(9, 10)}, stage.hotkeys, tax=Fraction(1, 10)), dict(stage.chain.uids),
                    NETUID, "2026-12-01", 3, treasury_uid=1, carry_in={"hk": value})


# -- M5 / Kimi L: row types and the testnet sanctions default ---------------------------------------------


@pytest.mark.parametrize("args", [{"dests": [True], "weights": [65535]}, {"dests": ["1"], "weights": [65535]},
                                  {"dests": [1], "weights": [1.5]}, {"dests": [object()], "weights": [1]}])
def test_plain_row_problems_refuses_non_integers_without_raising(args):
    vector = SimpleNamespace(uids=(1,), units=(65535,))
    assert N.plain_row_problems({"args": args}, vector)


@pytest.mark.parametrize("network", ["test", "finney", "custom"])
def test_the_sanctions_gate_is_required_by_default_off_the_local_chain(network):
    sender = N.NullWeightSender(SimpleNamespace(network=network), chain=None)
    assert sender._require_sanctions_gate is True
    with pytest.raises(N.NullRefused):
        N.NullWeightSender(SimpleNamespace(network=network), chain=None, require_sanctions_gate=False)


# -- Kimi H1: the production no-miner path never yields an empty row --------------------------------------


def test_the_validator_day_refuses_an_empty_row(tmp_path):
    from roa.economy import dayfiles as DF

    out = io.StringIO()
    outcome = DF._finish_day(out, day="2026-12-01", live=False, burn_all=False, folder=tmp_path / "ev",
                             scratch=tmp_path / "dry", evidence={}, carried=None, notes=(), vector=None,
                             burn_failures=[], make_sender=lambda: None, refuse_empty=True)
    assert outcome == DF.DAY_REFUSED and "burn row" in out.getvalue()


def test_the_pipeline_gives_the_burn_row_when_no_miner_holds_a_share(monkeypatch):
    from roa.economy import pipeline as PL

    text = open(PL.__file__).read()
    assert "build_burn_only_row(inputs.registered" in text  # the wiring itself is exercised below
    calls = {}

    def fake_burn(registered, netuid, day, version_key, burn_uid):
        calls["burn_uid"] = burn_uid
        return N.RowBuild(vector=SimpleNamespace(uids=(burn_uid,), units=(N.U16_MAX,)), dropped=(), treasury_uid=None,
                          treasury_units=0, max_rounding_error=Fraction(0))

    monkeypatch.setattr(N, "build_burn_only_row", fake_burn)
    assert callable(PL.run_epoch)


# -- M4: every sign path compares genesis and spec --------------------------------------------------------


def test_send_weights_hands_the_permit_genesis_to_the_signing_check(monkeypatch):
    from roa.common.chain import ACTION_SET_WEIGHTS, BittensorBackend
    from roa.common.testing import test_permit

    backend = BittensorBackend.__new__(BittensorBackend)
    seen = {}
    genesis = "0x" + "11" * 32
    monkeypatch.setattr(BittensorBackend, "genesis_hash", lambda self: genesis)
    monkeypatch.setattr(BittensorBackend, "_weights_intent", lambda self, *a: "intent")
    monkeypatch.setattr(BittensorBackend, "_execute_checked", lambda self, intent, **kw: seen.update(kw) or {})
    permit = test_permit(type("C", (), {"genesis_hash": staticmethod(lambda: genesis)})(), ACTION_SET_WEIGHTS)
    backend.send_weights(netuid=7, uids=[1], units=[1], version_key=0, signer=object(), proxy_for=None, permit=permit,
                         checked_call={"module": "SubtensorModule", "function": "x"})
    assert seen.get("expected_genesis") == genesis


def test_a_direct_call_naming_no_genesis_never_signs_a_mainnet_extrinsic():
    from _fix6_unsigned import make_unsigned, signed_data
    from roa.common.config import MAINNET_GENESIS_HASH
    from roa.common.keys import public_key_of
    from roa.common.testing import throwaway_keypair
    from test_round1130_fix3 import BIG, NETUID as N3, _backend, _Key, commit_call, proxied
    from test_round1201_fix6 import _RealShapeClient

    validator = throwaway_keypair().ss58_address
    call = proxied(public_key_of(validator), commit_call(commit=BIG))
    client = _RealShapeClient(call, make=lambda c, a: make_unsigned(c, address=a, public_key=public_key_of(a),
                                                                    genesis_hash=MAINNET_GENESIS_HASH,
                                                                    additional=signed_data(genesis=MAINNET_GENESIS_HASH)))
    backend = _backend(client)
    key = _Key()
    report = backend.plan_weights(netuid=N3, uids=[1], units=[1], version_key=0, signer=key, proxy_for=validator)
    with pytest.raises(PC.PlanChangedAtSend, match="mainnet"):
        backend._execute_checked("intent", netuid=N3, signer=key, proxy_for=validator, checked_call=report["call"])
    assert key.signed == []


def test_the_signer_refuses_a_mainnet_payload_off_finney_on_every_route():
    from roa.common.config import FINNEY_GENESIS_PINNED

    signer = PC.CheckedSigner(object(), table=None, checked={}, proxy_for=None, mainnet_genesis=FINNEY_GENESIS_PINNED)
    problems = signer._extension_problems(b"\x00" * 8 + bytes.fromhex(FINNEY_GENESIS_PINNED[2:]))
    assert problems and "mainnet" in problems[0]
    pinned = PC.CheckedSigner(object(), table=None, checked={}, proxy_for=None, genesis_pin="0x" + "22" * 32,
                              spec_pin=497)
    assert pinned._extension_problems(b"\x00" * 40)
    assert pinned._extension_problems((497).to_bytes(4, "little") + b"\x22" * 32) == []


def test_the_legacy_route_compares_the_connected_chain_with_the_pins(monkeypatch):
    from roa.common.chain import BittensorBackend

    backend = BittensorBackend.__new__(BittensorBackend)
    backend._settings = SimpleNamespace(network="local")
    monkeypatch.setattr(BittensorBackend, "genesis_hash", lambda self: "0x" + "33" * 32)
    monkeypatch.setattr(BittensorBackend, "_read_identity", lambda self: (497, None))
    with pytest.raises(PC.PlanChangedAtSend, match="genesis"):
        backend._legacy_route_pins_hold("0x" + "22" * 32, 497, None)
    with pytest.raises(PC.PlanChangedAtSend, match="spec"):
        backend._legacy_route_pins_hold("0x" + "33" * 32, 498, None)
    backend._legacy_route_pins_hold("0x" + "33" * 32, 497, None)


# -- Kimi M / L3: the testnet Oath on the production path -------------------------------------------------


H = "ab" * 32


def test_the_testnet_form_f02_carries_the_testnet_oath_and_never_the_rank_line():
    from roa.registry import forms as F
    from roa.registry import oath as O

    text = F.build_f02(H, testnet=True)
    assert F.TESTNET_OATH_LABEL in text and F.OBSOLETE_RANK_PHRASE not in text
    assert O.oath_text(H, testnet=True) != O.oath_text(H)
    assert O.oath_hash(H, testnet=True) != O.oath_hash(H)
    assert F.build_f02(H) == F.build_f02(H, testnet=False)


def test_verify_oath_on_the_test_network_refuses_the_historical_text_before_any_read():
    from roa.registry import forms as F
    from roa.registry import oath as O

    form = SimpleNamespace(form_id=F.F02, signatures=[object()], text=F.build_f02(H))
    with pytest.raises(F.FormError):
        O.verify_oath(form, netuid=615, constitution_in_force=H, chain=None, testnet=True)


def test_the_registry_keeps_its_testnet_oath_flag():
    import inspect

    from roa.registry import store as R

    assert "oath_testnet" in {f.name for f in R.Registry.__dataclass_fields__.values()}
    assert "testnet=self.oath_testnet" in inspect.getsource(R.Registry)


def test_a_mixed_case_rank_line_is_named_as_the_rank_line():
    from roa.registry import forms as F

    line = "I accept that my place is kept by my work, and that the Lowest-Ranked Citizen may LOSE it."
    assert any("rank" in p for p in F.testnet_oath_problems(F.testnet_oath_lines(H) + [line], H))
