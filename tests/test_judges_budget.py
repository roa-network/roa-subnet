"""The spend ledger: USD 300 a month, 15 a day, 0.45 an item, 0.15 a call, 35% a family."""

from __future__ import annotations

import threading

import pytest

from _ops_util import FixedClock
from roa.judges.budget import (
    MICRO,
    MODE_ALL,
    MODE_CRITICAL_ONLY,
    MODE_HALF,
    CapExceeded,
    Caps,
    SpendLedger,
)

CALL = 150_000


def reserve(ledger: SpendLedger, item: str, family: str = "deepseek", worst: int = CALL, paid: bool = True, **kw) -> str:
    args = dict(item_id=item, family_id=family, tier="A", paid=paid, worst_microusd=worst if paid else 0, est_in_tokens=9000, max_out_tokens=2000,
                reserve_ok=True)  # preload helper: the ledger default is now fail-closed (False)
    args.update(kw)
    return ledger.reserve(**args)


def spend(ledger: SpendLedger, item: str, amount: int, family: str = "deepseek") -> None:
    call_id = reserve(ledger, item, family, worst=max(amount, 1))
    ledger.settle(call_id, actual_microusd=amount, in_tokens=1000, out_tokens=100, outcome="ok")


def test_default_caps_are_the_plan_numbers():
    caps = Caps()
    # CANONICAL-V3 row 10: USD 0.15/call, 0.60/job, 25/day, 300 month 1, 90 per family
    assert caps.month_microusd == 300 * MICRO and caps.day_microusd == 25 * MICRO
    assert caps.item_microusd == 600_000 and caps.call_microusd == 150_000
    assert caps.family_month_microusd == 90 * MICRO
    assert caps.max_in_tokens == 12_000 and caps.max_out_tokens == 2_000


def test_caps_cannot_be_loosened_past_the_founding_limits():
    with pytest.raises(ValueError, match="USD 300"):
        Caps(month_microusd=301 * MICRO)
    with pytest.raises(ValueError, match="12,000 tokens"):
        Caps(max_in_tokens=12_001)
    with pytest.raises(ValueError, match="12,000 tokens"):
        Caps(max_out_tokens=2_001)
    with pytest.raises(ValueError, match="call <= item <= day <= month"):
        Caps(day_microusd=400 * MICRO)
    with pytest.raises(ValueError):
        Caps(call_microusd=0)


def test_reserve_then_settle_books_the_real_cost():
    ledger = SpendLedger()
    call_id = reserve(ledger, "item-1")
    assert ledger.spent_month() == CALL and ledger.spent_item("item-1") == CALL  # worst case while open
    result = ledger.settle(call_id, actual_microusd=54_000, in_tokens=6000, out_tokens=1500, outcome="ok")
    assert result.booked_microusd == 54_000 and not result.over_reservation
    assert ledger.spent_month() == 54_000 and ledger.spent_day() == 54_000
    assert ledger.spent_family_month("deepseek") == 54_000 and ledger.spent_family_month("claude") == 0
    with pytest.raises(ValueError, match="already settled"):
        ledger.settle(call_id, actual_microusd=1, in_tokens=1, out_tokens=1, outcome="ok")
    with pytest.raises(KeyError):
        ledger.settle("nope", actual_microusd=1, in_tokens=1, out_tokens=1, outcome="ok")


def test_unknown_cost_keeps_the_worst_case_booked():
    ledger = SpendLedger()
    call_id = reserve(ledger, "item-1")
    assert ledger.settle(call_id, actual_microusd=None, in_tokens=None, out_tokens=None, outcome="provider_error").booked_microusd == CALL
    assert ledger.spent_month() == CALL


def test_per_call_limits_stop_a_call_before_it_is_booked():
    ledger = SpendLedger()
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-1", worst=CALL + 1)
    assert info.value.kind == "call-usd"
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-1", est_in_tokens=12_001)
    assert info.value.kind == "call-tokens-in"
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-1", max_out_tokens=2_001)
    assert info.value.kind == "call-tokens-out"
    assert ledger.spent_month() == 0 and ledger.attempts_for_item("item-1", paid=True) == 0


def test_per_item_limit_of_60_cents_and_sixteen_attempts():
    ledger = SpendLedger()
    for _ in range(4):
        reserve(ledger, "item-1")
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-1")
    assert info.value.kind == "item-usd"
    reserve(ledger, "item-2")  # another item is not affected

    # v3.1: a 3-seat panel plus a 5 tier-S re-panel, one retry each = 16 attempts (doc 09 s7.3);
    # the USD 0.60 a job cap (CN-JG14) still binds first for real prices.
    assert Caps().max_paid_attempts_per_item == 16
    cheap = SpendLedger()
    for _ in range(16):
        spend(cheap, "item-1", 1_000)
    with pytest.raises(CapExceeded) as info:
        reserve(cheap, "item-1", worst=1_000)
    assert info.value.kind == "item-calls"


def test_day_limit_then_a_new_day():
    clock = FixedClock("2026-11-12T10:00:00+00:00")
    ledger = SpendLedger(caps=Caps(month_microusd=3 * MICRO, day_microusd=450_000, item_microusd=450_000, family_month_bp=10_000), clock=clock)
    for i in range(3):
        spend(ledger, f"item-{i}", CALL)
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-x")
    assert info.value.kind == "day"
    assert ledger.policy().mode == MODE_CRITICAL_ONLY and ledger.policy().reason == "day-cap-reached"
    clock.set("2026-11-13T00:00:01+00:00")
    assert ledger.spent_day() == 0 and ledger.policy().mode == MODE_ALL
    reserve(ledger, "item-x")


def test_month_limit_is_a_hard_stop_then_a_new_month():
    clock = FixedClock("2026-11-30T10:00:00+00:00")
    caps = Caps(month_microusd=600_000, day_microusd=600_000, family_month_bp=10_000)
    ledger = SpendLedger(caps=caps, clock=clock)
    for i in range(4):
        spend(ledger, f"item-{i}", CALL)
    assert ledger.spent_month() == 600_000
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-x", worst=1)
    assert info.value.kind == "family-month"  # the same family: its own share is checked first
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-x", family="zai", worst=1)  # another family: the day and month limits stop it
    assert info.value.kind in ("day", "month")
    clock.set("2026-12-01T00:00:01+00:00")
    assert ledger.spent_month() == 0
    reserve(ledger, "item-x")
    assert ledger.spent_month("2026-11") == 600_000  # last month's record stays


def test_month_limit_alone():
    clock = FixedClock("2026-11-12T10:00:00+00:00")
    ledger = SpendLedger(caps=Caps(month_microusd=600_000, day_microusd=450_000, item_microusd=450_000, family_month_bp=10_000), clock=clock)
    for i in range(3):
        spend(ledger, f"item-{i}", CALL)
    clock.set("2026-11-13T10:00:00+00:00")
    spend(ledger, "item-3", CALL)
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-x", family="zai", worst=1)
    assert info.value.kind == "month"


def test_family_share_of_30_percent():
    ledger = SpendLedger(caps=Caps(month_microusd=1 * MICRO, day_microusd=1 * MICRO))
    assert ledger.caps.family_month_microusd == 300_000  # 90 of 300 = 30%
    spend(ledger, "item-1", CALL, family="claude")
    spend(ledger, "item-2", CALL, family="claude")
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-3", family="claude")
    assert info.value.kind == "family-month"
    reserve(ledger, "item-3", family="zai")


def test_policy_all_then_half_at_80_percent_then_critical_only():
    ledger = SpendLedger(caps=Caps(month_microusd=3 * MICRO, day_microusd=3 * MICRO, family_month_bp=10_000))
    assert ledger.policy().mode == MODE_ALL
    for i in range(15):
        spend(ledger, f"item-{i}", CALL)  # 2.25 of 3.00 = 75%
    assert ledger.policy().mode == MODE_ALL
    spend(ledger, "item-15", CALL)  # 2.40 = 80%
    state = ledger.policy()
    assert state.mode == MODE_HALF and state.reason == "month-at-80-percent" and state.month_spent_microusd == 2_400_000
    for i in range(16, 19):
        spend(ledger, f"item-{i}", CALL)  # 2.85: 0.15 left, exactly one call
    assert ledger.policy().mode == MODE_HALF
    spend(ledger, "item-19", 1)  # less than one call left
    state = ledger.policy()
    assert state.mode == MODE_CRITICAL_ONLY and state.reason == "month-cap-reached"


def test_a_provider_that_reports_more_than_reserved_is_paused():
    ledger = SpendLedger()
    call_id = reserve(ledger, "item-1", family="kimi", worst=100_000)
    result = ledger.settle(call_id, actual_microusd=120_000, in_tokens=20_000, out_tokens=100, outcome="ok")
    assert result.over_reservation and result.family_paused and result.booked_microusd == 120_000
    assert "kimi" in ledger.paused()
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-2", family="kimi")
    assert info.value.kind == "family-paused"
    reserve(ledger, "item-2", family="zai")
    ledger.resume_family("kimi", "reviewed by the operator (test)")
    reserve(ledger, "item-3", family="kimi")
    kinds = [event["kind"] for event in ledger.report()["events"]]
    assert kinds == ["over-reservation", "family-resumed"]


def test_more_output_than_allowed_pauses_the_family():
    ledger = SpendLedger()
    call_id = reserve(ledger, "item-1", family="qwen")
    result = ledger.settle(call_id, actual_microusd=10_000, in_tokens=100, out_tokens=2_500, outcome="ok")
    assert result.family_paused and not result.over_reservation


def test_release_costs_nothing_and_does_not_count_as_an_attempt():
    ledger = SpendLedger()
    call_id = reserve(ledger, "item-1")
    ledger.release(call_id, "connect error")
    assert ledger.spent_month() == 0 and ledger.attempts_for_item("item-1", paid=True) == 0
    with pytest.raises(ValueError):
        ledger.release(call_id, "again")


def test_local_calls_are_free_and_limited_to_two_per_item():
    ledger = SpendLedger()
    for _ in range(2):
        call_id = reserve(ledger, "item-1", family="local", paid=False)
        ledger.settle(call_id, actual_microusd=0, in_tokens=5000, out_tokens=100, outcome="ok")
    with pytest.raises(CapExceeded) as info:
        reserve(ledger, "item-1", family="local", paid=False)
    assert info.value.kind == "item-calls"
    assert ledger.spent_month() == 0
    with pytest.raises(ValueError, match="local model cannot carry a cost"):
        ledger.reserve(item_id="i", family_id="local", tier="S", paid=False, worst_microusd=5, est_in_tokens=1, max_out_tokens=1)


def test_stale_reservations_are_closed_at_the_worst_case():
    clock = FixedClock("2026-11-12T10:00:00+00:00")
    ledger = SpendLedger(clock=clock)
    reserve(ledger, "item-1")
    clock.set("2026-11-12T10:20:00+00:00")
    reserve(ledger, "item-2")
    assert ledger.close_stale(older_than_seconds=900) == 1
    assert ledger.spent_item("item-1") == CALL and ledger.spent_month() == 2 * CALL


def test_many_threads_cannot_pass_the_cap_together():
    caps = Caps(month_microusd=900_000, day_microusd=900_000, family_month_bp=10_000)
    ledger = SpendLedger(caps=caps)
    granted: list[str] = []
    refused: list[str] = []
    barrier = threading.Barrier(24)

    def worker(index: int) -> None:
        barrier.wait()
        try:
            granted.append(reserve(ledger, f"item-{index}"))
        except CapExceeded as exc:
            refused.append(exc.kind)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(24)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(granted) == 6 and len(refused) == 18  # 6 x 0.15 = 0.90
    assert ledger.spent_month() == 900_000


def test_spend_survives_a_restart(tmp_path):
    path = str(tmp_path / "spend.sqlite")
    first = SpendLedger(path)
    spend(first, "item-1", 54_000)
    first.pause_family("zai", "test")
    first.close()
    second = SpendLedger(path)
    assert second.spent_month() == 54_000 and "zai" in second.paused()
    second.close()


def test_report_has_totals_per_family_and_no_secret():
    ledger = SpendLedger()
    spend(ledger, "item-1", 54_000, family="claude")
    spend(ledger, "item-2", 3_000, family="deepseek")
    report = ledger.report()
    assert report["currency"] == "USD" and report["spent_microusd"] == 57_000
    assert [f["family_id"] for f in report["families"]] == ["claude", "deepseek"]
    assert report["families"][0] == {"family_id": "claude", "spent_microusd": 54_000, "calls": 1, "calls_ok": 1, "in_tokens": 1000, "out_tokens": 100}
    assert report["caps"]["month_microusd"] == 300 * MICRO and report["policy"]["mode"] == MODE_ALL


def test_clock_without_time_zone_is_refused():
    from datetime import datetime

    ledger = SpendLedger(clock=lambda: datetime(2026, 11, 12, 10, 0, 0))
    with pytest.raises(ValueError, match="time zone"):
        ledger.spent_month()
