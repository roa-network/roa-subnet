"""Core build fix round 1b: Gate RV (roa.common.gate_rv) against the frozen rules CD-N-44, CD-N-47, CD-N-52 and
CD-P-2126 / CD-P-2294 to CD-P-2302. Must-fail first: each test below fails on the round 1 code (work-r1/work).
All keys and signatures are TEST DATA (labels); no network.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import (KEY_A, KEY_B, NOW, Head, PublicRecords, make, opened, rec, scope, sign)


def _signed(record, keys):
    return record.with_signatures(tuple(sign(k, record) for k in keys))


# -- H1: a two-key record never silently clears a one-key restriction (cleared only by name) -------------


def test_an_unnamed_one_key_cut_survives_a_later_two_key_widen():
    gv, public = opened()
    assert gv.submit(rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="stop-1")).applied is True
    wider = rec(3, "widen", scope(limit=200))
    public.publish(wider)
    out = gv.submit(wider)
    assert out.applied is True and "stop-1" in out.reason
    sc = gv.effective_scope("R1")
    assert sc.acts == frozenset({"hold"}) and dict(sc.limits)["per_day"] == 100
    assert gv.authorize("R1", "pay", amount=1).allow is False


def test_a_named_one_key_cut_is_cleared_and_spent():
    gv, public = opened()
    stop = rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="stop-1")
    assert gv.submit(stop).applied is True
    reopen = rec(3, "widen", scope(limit=200), cleared=(G.record_hash(stop),))
    public.publish(reopen)
    assert gv.submit(reopen).applied is True
    assert gv.effective_scope("R1").acts == frozenset({"hold", "pay"})
    assert gv.submit(stop).applied is False  # spent: never applies again
    assert gv.effective_scope("R1").acts == frozenset({"hold", "pay"})


def test_a_one_key_revoke_not_named_keeps_a_later_two_key_open_empty():
    gv, public = opened()
    assert gv.submit(rec(1, "revoke", scope(acts=()), keys=(KEY_B,), rid="rv")).applied is True
    again = rec(2, "open", scope())
    public.publish(again)
    assert gv.submit(again).applied is True
    assert gv.effective_scope("R1") is None


# -- H2: one-key revoke / narrow always work -----------------------------------------------------------


@pytest.mark.parametrize("kind,sc", [("revoke", scope(acts=())), ("narrow", scope(acts=("hold",)))])
def test_one_key_records_apply_with_the_version_store_down(kind, sc):
    gv, _ = opened()
    gv.versions.down = True
    assert gv.submit(rec(2, kind, sc, keys=(KEY_A,))).applied is True


def test_a_one_key_record_carrying_its_base_version_is_accepted():
    gv, _ = opened()
    assert gv.submit(rec(1, "narrow", scope(limit=50), keys=(KEY_A,))).applied is True
    assert dict(gv.effective_scope("R1").limits)["per_day"] == 50


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_orthogonal_one_key_cuts_commute(order):
    gv, _ = opened()
    cuts = [rec(2, "narrow", scope(acts=("hold",)), keys=(KEY_A,), rid="a"),
            rec(2, "narrow", scope(limit=40), keys=(KEY_B,), rid="b")]
    for i in order:
        assert gv.submit(cuts[i]).applied is True
    sc = gv.effective_scope("R1")
    assert sc.acts == frozenset({"hold"}) and dict(sc.limits)["per_day"] == 40


def test_a_revocation_shown_twice_or_on_an_empty_scope_is_accepted():
    gv, _ = opened()
    revoke = rec(2, "revoke", scope(acts=()), keys=(KEY_A,))
    assert gv.submit(revoke).applied is True
    assert gv.submit(revoke).applied is True
    assert gv.submit(rec(3, "revoke", scope(acts=()), keys=(KEY_B,))).applied is True
    empty = make()
    assert empty.submit(rec(1, "revoke", scope(acts=()), keys=(KEY_A,))).applied is True


def test_a_two_key_revoke_with_the_store_down_still_stops():
    gv, _ = opened()
    gv.versions.down = True
    assert gv.submit(rec(2, "revoke", scope(acts=()))).applied is True
    gv.versions.down = False
    assert gv.authorize("R1", "hold").allow is False


# -- H3: authorize fails closed --------------------------------------------------------------------------


def test_authorize_refuses_while_the_version_store_is_down():
    gv, _ = opened()
    gv.versions.down = True
    assert gv.authorize("R1", "pay", amount=1).allow is False


def test_authorize_refuses_on_a_reset_version_store():
    gv, _ = opened()
    gv.versions = G.VersionStore()
    assert gv.authorize("R1", "pay", amount=1).allow is False


def test_a_scope_expiry_in_the_past_empties_the_scope_even_with_a_later_record_expiry():
    public = PublicRecords()
    gv = make(public=public)
    record = G.Record(record_id="r1", route_id="R1", version=1, kind="open", scope=scope(expiry=NOW - 1),
                      issued_at=NOW - 10, expiry=NOW + 1000, finding_hash="f1", ruling_id="r1")
    record = _signed(record, (KEY_A, KEY_B))
    public.publish(record)
    gv.submit(record)
    assert gv.effective_scope("R1") is None


@pytest.mark.parametrize("pins", [G.Pins(key_a=KEY_A, key_b=KEY_B, unconfirmed=frozenset({KEY_A})),
                                  G.Pins(key_a=KEY_A, key_b=KEY_B, retired=frozenset({KEY_B}))])
def test_a_scope_on_a_pin_now_retired_or_unconfirmed_is_empty(pins):
    gv, _ = opened()
    gv.pins = pins
    assert gv.effective_scope("R1") is None
    assert gv.authorize("R1", "pay", amount=1).allow is False


def test_an_identical_scope_one_key_renewal_is_refused():
    gv, _ = opened()
    assert gv.submit(rec(2, "narrow", scope(), keys=(KEY_A,))).applied is False


@pytest.mark.parametrize("kind,sc", [("revoke", scope(acts=())), ("narrow", scope(acts=("hold",)))])
def test_one_key_stop_under_an_unconfirmed_pin_is_accepted(kind, sc):
    gv, _ = opened()
    gv.pins = G.Pins(key_a=KEY_A, key_b=KEY_B, unconfirmed=frozenset({KEY_A}))
    assert gv.submit(rec(2, kind, sc, keys=(KEY_A,))).applied is True


def test_a_retired_key_issues_no_new_one_key_record():
    gv, _ = opened()
    gv.pins = G.Pins(key_a=KEY_A, key_b=KEY_B, retired=frozenset({KEY_A}))
    assert gv.submit(rec(2, "revoke", scope(acts=()), keys=(KEY_A,))).applied is False


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_times_fail_closed(bad):
    gv, _ = opened(head=type("H", (), {"read": staticmethod(lambda: {"committed_at": bad, "proven": True})})())
    assert gv.authorize("R1", "pay", amount=1).allow is False
    public = PublicRecords()
    gv2 = make(public=public)
    record = _signed(G.Record(record_id="x", route_id="R1", version=1, kind="open", scope=scope(),
                              issued_at=NOW, expiry=bad, finding_hash="f1", ruling_id="r1"), (KEY_A, KEY_B))
    assert gv2.submit(record).applied is False
    gv3, _ = opened()
    gv3._clock = lambda: bad
    assert gv3.effective_scope("R1") is None


def test_a_record_whose_scope_names_another_route_is_refused():
    public = PublicRecords()
    gv = make(public=public)
    record = rec(1, "open", scope(routes=("OTHER",)))
    public.publish(record)
    assert gv.submit(record).applied is False
    assert gv.authorize("R1", "pay", amount=1).allow is False


def test_authorize_checks_key_class_and_receiver():
    gv, _ = opened()
    assert gv.authorize("R1", "pay", amount=1, key_class="user_signer", receiver="buyer").allow is True
    assert gv.authorize("R1", "pay", amount=1, key_class="other").allow is False
    assert gv.authorize("R1", "pay", amount=1, receiver="stranger").allow is False


def test_a_replayed_older_two_key_record_after_a_one_key_revoke_stays_refused():
    gv, public = opened()
    gv.submit(rec(1, "revoke", scope(acts=()), keys=(KEY_A,)))
    first = rec(1, "open", scope())
    public.publish(first)
    assert gv.submit(first).applied is False
    assert gv.effective_scope("R1") is None
