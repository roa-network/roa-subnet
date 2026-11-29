"""Gold tasks, agreement benching and own-family lift (judges-gaps 2026-11-22, JG-G10).

CN-JG11: "5% of calls are gold tasks"; a family below 80% agreement over its last 200 gold
answers is benched until it passes 50 fresh ones. CN-JG5: own-family lift is measured
monthly from gold answers: flag above 5 points, bench above 10.

The book is an in-process record with a JSON-able state; the Judge Runner persists it with the
spend ledger. draw exclusion reads benched() itself (JudgeService(gold=...)), so a caller can no
longer keep a benched family in the draw by leaving it out of "exclude".

Gold items must look like any other item: same prompt frame, same drand path, ids from the same
space. is_gold_slot() is keyed on the public seed and a private salt held by the Runner, so a
supplier cannot tell which slots are gold.
"""
from __future__ import annotations

import hashlib
from collections import deque
from dataclasses import dataclass, field

GOLD_SHARE_BP = 500  # 5% of calls
AGREE_WINDOW = 200
AGREE_MIN_BP = 8000  # 80%
AGREE_TOLERANCE_BP = 1000  # a gold answer agrees when within 10 points of the gold mark
FRESH_TO_UNBENCH = 50
LIFT_FLAG_BP = 500  # 5 points
LIFT_BENCH_BP = 1000  # 10 points
MIN_LIFT_SAMPLES = 20


def is_gold_slot(seed: bytes, slot_id: str, salt: bytes) -> bool:
    """True for about 5% of slots; needs the Runner's private salt."""
    if not salt:
        raise ValueError("a gold salt is required")
    d = hashlib.sha256(b"roa.judges.gold/1" + bytes(salt) + bytes(seed) + slot_id.encode("utf-8")).digest()
    return int.from_bytes(d[:2], "big") % 10_000 < GOLD_SHARE_BP


def measure_lift(own_family_marks_bp: list[int], other_family_marks_bp: list[int]) -> int | None:
    """Own-family lift in basis points: mean mark a family gives answers written by its own
    family minus the mean it gives the same gold tasks answered by others. None below MIN_LIFT_SAMPLES."""
    if len(own_family_marks_bp) < MIN_LIFT_SAMPLES or len(other_family_marks_bp) < MIN_LIFT_SAMPLES:
        return None
    return sum(own_family_marks_bp) // len(own_family_marks_bp) - sum(other_family_marks_bp) // len(other_family_marks_bp)


def lift_verdict(lift_bp: int | None) -> str:
    if lift_bp is None:
        return "not-enough-data"
    if lift_bp > LIFT_BENCH_BP:
        return "bench"
    if lift_bp > LIFT_FLAG_BP:
        return "flag"
    return "ok"


@dataclass
class GoldBook:
    window: dict[str, deque] = field(default_factory=dict)
    benched_since: dict[str, str] = field(default_factory=dict)  # family -> reason
    fresh_passes: dict[str, int] = field(default_factory=dict)

    def record(self, family_id: str, mark_bp: int, gold_bp: int) -> None:
        agree = abs(int(mark_bp) - int(gold_bp)) <= AGREE_TOLERANCE_BP
        w = self.window.setdefault(family_id, deque(maxlen=AGREE_WINDOW))
        if family_id in self.benched_since:
            if agree:
                self.fresh_passes[family_id] = self.fresh_passes.get(family_id, 0) + 1
                if self.fresh_passes[family_id] >= FRESH_TO_UNBENCH and self.benched_since[family_id] == "agreement":
                    del self.benched_since[family_id]
                    self.fresh_passes.pop(family_id, None)
                    w.clear()
            else:
                self.fresh_passes[family_id] = 0
            return
        w.append(agree)
        if len(w) == AGREE_WINDOW and sum(w) * 10_000 < AGREE_MIN_BP * AGREE_WINDOW:
            self.benched_since[family_id] = "agreement"
            self.fresh_passes[family_id] = 0

    def apply_lift(self, family_id: str, lift_bp: int | None) -> str:
        verdict = lift_verdict(lift_bp)
        if verdict == "bench":
            self.benched_since[family_id] = "own-family-lift"
        return verdict

    def agreement_bp(self, family_id: str) -> int | None:
        w = self.window.get(family_id)
        if not w:
            return None
        return sum(w) * 10_000 // len(w)

    def benched(self) -> tuple[str, ...]:
        return tuple(sorted(self.benched_since))

    def pool_alert(self, pool: list[str] | tuple[str, ...], seats: int = 3) -> str | None:
        """L4: an alert text when benching leaves fewer families than a panel needs (every item would
        wait 'fewer-than-three-families'); None when the pool is wide enough. The bench never clears
        by itself (50 fresh gold passes, or an owner review): the Runner must page on this alert."""
        left = [f for f in pool if f not in self.benched_since]
        if len(left) < seats:
            return f"gold-bench-pool-too-small: {len(left)} of {len(pool)} families left, a panel needs {seats}"
        return None
