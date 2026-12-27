"""Core build round 1, module R1-D: the frozen core policy guards (roa.common.policy_gates).

Must-fail first (the module does not exist on the pinned base; the must-fail copy carries a non-passing stub).
Each guard is proven by a refusal and by a positive control. TEST DATA only; no network, no money.
"""

from __future__ import annotations

import itertools

import pytest

from roa.common import policy_gates as P

DAY = 86_400
HOUR = 3_600


def route_s(**over):
    values = dict(upstream_chain_check_ok=True, route_s_615_safety_ok=False, sp9_ok=True, supplier_terms_cleared=True,
                  spending_cap_proven=True, user_own_signer_only=True, per_route_exact_go=True, publish_gate_ok=True)
    values.update(over)
    return P.RouteSGate(**values)


# -- route S / M3b -----------------------------------------------------------------------------------


def test_route_s_refused_when_neither_upstream_check_nor_615_safety():
    assert P.route_s_allowed(route_s(upstream_chain_check_ok=False, route_s_615_safety_ok=False)).allow is False


@pytest.mark.parametrize("name", ["sp9_ok", "supplier_terms_cleared", "spending_cap_proven", "user_own_signer_only",
                                  "per_route_exact_go", "publish_gate_ok"])
def test_route_s_refused_when_a_standing_gate_is_false(name):
    for upstream, safety in ((True, False), (False, True), (True, True)):
        gate = route_s(upstream_chain_check_ok=upstream, route_s_615_safety_ok=safety, **{name: False})
        assert P.route_s_allowed(gate).allow is False


@pytest.mark.parametrize("upstream,safety", [(True, False), (False, True), (True, True)])
def test_route_s_opens_when_every_gate_holds(upstream, safety):
    assert P.route_s_allowed(route_s(upstream_chain_check_ok=upstream, route_s_615_safety_ok=safety)).allow is True


@pytest.mark.parametrize("confirmation", [None, "absent", "withdrawn", "given"])
def test_optional_supplier_confirmation_never_blocks_a_cleared_route(confirmation):
    decision = P.route_s_allowed(route_s(), supplier_written_confirmation=confirmation)
    assert decision.allow is True


def test_route_s_gate_must_be_real_booleans():
    with pytest.raises(P.PolicyRefused):
        P.route_s_allowed(route_s(sp9_ok="yes"))


# -- SN57 own gamma (M8) -----------------------------------------------------------------------------


def gamma(**over):
    values = dict(proof_615=True, acceptance_test=True, upstream_chain_check_ok=True, live_flag_read=True,
                  exact_enable_go=True, slice_kind="own_fees_services", legal_round_cleared=False,
                  personal_data=False, personal_data_approved=False)
    values.update(over)
    return values


def test_sn57_gamma_needs_the_upstream_check_even_with_route_s_safety():
    assert P.sn57_gamma_allowed(**gamma(upstream_chain_check_ok=False), route_s_615_safety_ok=True).allow is False


@pytest.mark.parametrize("name", ["proof_615", "acceptance_test", "live_flag_read", "exact_enable_go"])
def test_sn57_gamma_needs_every_gate(name):
    assert P.sn57_gamma_allowed(**gamma(**{name: False})).allow is False


@pytest.mark.parametrize("kind", ["own_fees_services", "judged_rail_g"])
def test_sn57_gamma_carve_out_runs_with_the_legal_round_in_parallel(kind):
    assert P.sn57_gamma_allowed(**gamma(slice_kind=kind)).allow is True


def test_sn57_gamma_carve_out_does_not_cover_other_slices():
    assert P.sn57_gamma_allowed(**gamma(slice_kind="books")).allow is False
    assert P.sn57_gamma_allowed(**gamma(slice_kind="books", legal_round_cleared=True)).allow is True


def test_sn57_gamma_personal_data_still_needs_its_approval():
    assert P.sn57_gamma_allowed(**gamma(personal_data=True)).allow is False
    assert P.sn57_gamma_allowed(**gamma(personal_data=True, personal_data_approved=True)).allow is True


def test_the_legal_carve_out_never_applies_to_route_s():
    assert P.legal_round_non_blocking("route_s", "own_fees_services") is False
    assert P.legal_round_non_blocking("sn57_own_gamma", "books") is False
    assert P.legal_round_non_blocking("sn57_own_gamma", "judged_rail_g") is True


# -- Studio closed -----------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["picture", "video", "sound", "music"])
def test_media_output_is_refused_while_studio_is_closed(kind):
    assert P.studio_output_allowed([kind], studio_open=False).allow is False
    assert P.studio_output_allowed(["text", kind], studio_open=False).allow is False


def test_text_output_is_allowed_and_media_once_studio_opens():
    assert P.studio_output_allowed(["text"], studio_open=False).allow is True
    assert P.studio_output_allowed(["picture"], studio_open=True).allow is True


def test_studio_flag_must_be_a_real_boolean():
    assert P.studio_output_allowed(["picture"], studio_open="yes").allow is False


# -- internal usage count ------------------------------------------------------------------------------


def counter(**over):
    values = dict(privacy_notice_published=True, stores_identifier=False, key_age_seconds=HOUR, device_read_write=False,
                  device_opt_in=False, public_daily_users_output=False, real_personal_data=False,
                  personal_data_approved=False)
    values.update(over)
    return values


def test_counter_refused_before_the_privacy_notice_is_published():
    assert P.usage_counter_allowed(**counter(privacy_notice_published=False)).allow is False


@pytest.mark.parametrize("over", [{"stores_identifier": True}, {"key_age_seconds": DAY + 1},
                                  {"device_read_write": True}, {"public_daily_users_output": True},
                                  {"real_personal_data": True}])
def test_counter_refusals(over):
    assert P.usage_counter_allowed(**counter(**over)).allow is False


def test_counter_runs_after_publication_while_personal_data_approval_is_pending():
    assert P.usage_counter_allowed(**counter()).allow is True
    assert P.usage_counter_allowed(**counter(device_read_write=True, device_opt_in=True)).allow is True


# -- 18% ceiling, spend, funding -----------------------------------------------------------------------


def test_ceiling_above_the_realised_take_is_refused():
    assert P.slice_spend_allowed(ceiling_usd=181, realised_take_usd=180, spend_usd=10).allow is False


def test_spend_past_the_ceiling_is_refused():
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=180, spend_usd=101).allow is False


@pytest.mark.parametrize("source", ["treasury", "buffer"])
def test_treasury_or_buffer_funding_is_refused(source):
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=180, spend_usd=10, source=source).allow is False


def test_carry_forward_is_refused():
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=180, spend_usd=10, carry_forward_usd=5).allow is False


def test_spend_within_ceiling_and_take_is_allowed():
    assert P.slice_spend_allowed(ceiling_usd=100, realised_take_usd=180, spend_usd=100).allow is True


def test_take_rate_is_eighteen_percent():
    assert P.TAKE_RATE_BP == 1800
    assert P.realised_take_usd(1000) == 180


# -- free tier -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("over", [{"terms_record_sha256": None}, {"terms_now_sha256": "0x" + "02" * 32},
                                  {"charging": True}])
def test_free_tier_refusals(over):
    values = dict(terms_record_sha256="0x" + "01" * 32, terms_now_sha256="0x" + "01" * 32, charging=False)
    values.update(over)
    assert P.free_tier_allowed(**values).allow is False


def test_free_tier_allowed_and_paid_needs_price_go_and_take():
    same = "0x" + "01" * 32
    assert P.free_tier_allowed(terms_record_sha256=same, terms_now_sha256=same, charging=False).allow is True
    assert P.free_tier_allowed(terms_record_sha256=same, terms_now_sha256=same, charging=True, price_usd=5,
                               exact_go=True, take_room_usd=10).allow is True
    for price, go, room in itertools.product((None, 5), (False, True), (0, 10)):
        if (price, go, room) != (5, True, 10):
            assert P.free_tier_allowed(terms_record_sha256=same, terms_now_sha256=same, charging=True,
                                       price_usd=price, exact_go=go, take_room_usd=room).allow is False


# -- one 48 h owner clock + 7-day single-use GO --------------------------------------------------------


CALL = "0x" + "aa" * 32


def test_owner_action_after_48h_with_a_fresh_matching_go_is_accepted_once():
    clock = P.OwnerActionClock()
    assert clock.allow(record_published_at=0, now=49 * HOUR, go_issued_at=48 * HOUR, go_id="go-1",
                       go_call_hash=CALL, call_hash=CALL).allow is True
    assert clock.allow(record_published_at=0, now=50 * HOUR, go_issued_at=48 * HOUR, go_id="go-1",
                       go_call_hash=CALL, call_hash=CALL).allow is False  # reused GO


@pytest.mark.parametrize("over", [
    {"now": 47 * HOUR},
    {"go_issued_at": 49 * HOUR - 8 * DAY},
    {"go_call_hash": "0x" + "bb" * 32},
    {"record_published_at": None},
    {"go_issued_at": 50 * HOUR},
])
def test_owner_action_refusals(over):
    values = dict(record_published_at=0, now=49 * HOUR, go_issued_at=48 * HOUR, go_id="go-1", go_call_hash=CALL,
                  call_hash=CALL)
    values.update(over)
    assert P.OwnerActionClock().allow(**values).allow is False


def test_only_one_owner_clock_runs_per_call():
    clock = P.OwnerActionClock()
    assert clock.start(CALL, published_at=0) is True
    assert clock.start(CALL, published_at=10 * HOUR) is False  # a second clock for the same call is refused
    assert clock.started_at(CALL) == 0
