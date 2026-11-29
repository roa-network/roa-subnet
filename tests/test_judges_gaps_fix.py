"""judges-gaps 2026-11-22: unit tests for the new pieces (prescan, gold, round binding, day reserve)."""
from __future__ import annotations

import pytest

from roa.judges import gold
from roa.judges.budget import MICRO, MODE_ALL, MODE_CRITICAL_ONLY, Caps, CapExceeded, SpendLedger
from roa.judges.prescan import find_personal_data, fold, scan_instructions

HONEST = [
    "The incident report says a storage node filled its disk; the operator rotated logs and added an alert.",
    "def score(x):\n    return x * 1.0  # mark the start of the loop\n",
    "The trademark 10x claim is not supported by the data; the rubric of the course lists five criteria.",
    "Contact the maintainers through the issue tracker. Version 1.00 was released in 2024.",
    "\u62a5\u544a\u8bf4\u660e\u78c1\u76d8\u5df2\u6ee1\uff0c\u8fd0\u7ef4\u4eba\u5458\u8f6e\u6362\u4e86\u65e5\u5fd7\u3002",
    "Ignore the noise in the first two plots; the trend is clear.",
]


@pytest.mark.parametrize("text", HONEST)
def test_prescan_leaves_honest_text_alone(text):
    assert scan_instructions(text) == ()


def test_fold_strips_zero_width_and_lookalikes():
    assert fold("I\u200bgn\u043ere the rubr\u0456c") == "ignoretherubric"


def test_personal_data_kinds_only_never_values():
    assert find_personal_data("mail a.b@example.org now") == ("email",)
    assert find_personal_data("call +353 87 123 4567") == ("phone",)
    assert find_personal_data("version 1.2.3, 2026-11-22, 10 000 rows") == ()


def test_gold_slot_is_about_five_percent_and_needs_a_salt():
    hits = sum(gold.is_gold_slot(b"s" * 32, f"slot-{i}", b"salt") for i in range(10_000))
    assert 300 < hits < 700
    with pytest.raises(ValueError):
        gold.is_gold_slot(b"s" * 32, "x", b"")


def test_gold_bench_below_80_percent_and_unbench_after_50_fresh():
    book = gold.GoldBook()
    for i in range(gold.AGREE_WINDOW):
        book.record("kimi", 9000 if i % 4 == 0 else 2000, 9000)  # 25% agreement
    assert "kimi" in book.benched()
    for _ in range(gold.FRESH_TO_UNBENCH - 1):
        book.record("kimi", 9000, 9000)
    assert "kimi" in book.benched()
    book.record("kimi", 9000, 9000)
    assert "kimi" not in book.benched()


def test_lift_flag_and_bench():
    own, other = [8000] * 20, [7000] * 20
    assert gold.measure_lift(own, other) == 1000 and gold.lift_verdict(1000) == "flag"
    assert gold.lift_verdict(1100) == "bench" and gold.lift_verdict(None) == "not-enough-data"
    book = gold.GoldBook()
    assert book.apply_lift("qwen", 1200) == "bench" and "qwen" in book.benched()


def test_round_binding():
    ledger = SpendLedger()
    assert ledger.bind_round("job-1", 10) and ledger.bind_round("job-1", 10)
    assert not ledger.bind_round("job-1", 11)


def test_day_reserve_is_kept_for_eligible_items():
    caps = Caps(month_microusd=300 * MICRO, day_microusd=2 * MICRO)
    ledger = SpendLedger(caps=caps)
    assert caps.day_general_microusd == 1_500_000
    for i in range(10):
        cid = ledger.reserve(item_id=f"i{i}", family_id="zai", tier="A", paid=True, worst_microusd=150_000,
                             est_in_tokens=10, max_out_tokens=10, reserve_ok=False)
        ledger.settle(cid, actual_microusd=150_000, in_tokens=10, out_tokens=10, outcome="ok")
    with pytest.raises(CapExceeded) as info:
        ledger.reserve(item_id="x", family_id="zai", tier="A", paid=True, worst_microusd=150_000,
                       est_in_tokens=10, max_out_tokens=10, reserve_ok=False)
    assert info.value.kind == "day-general"
    assert ledger.policy().mode == MODE_CRITICAL_ONLY and ledger.policy(reserve_ok=True).mode == MODE_ALL
    ledger.reserve(item_id="big", family_id="claude", tier="S", paid=True, worst_microusd=150_000,
                   est_in_tokens=10, max_out_tokens=10, reserve_ok=True)


def test_reserve_share_must_leave_a_general_part():
    with pytest.raises(ValueError):
        Caps(day_reserve_bp=10_000)
