"""v3.1 fix pass (audits C3, EC-2): the step rule's earned share is earned alpha over ALL
emission, not over the miner row."""

from __future__ import annotations

from fractions import Fraction

import pytest

from roa.economy import split as SP
from roa.economy import weekly as W


def test_earned_share_is_taken_over_all_emission() -> None:
    launch = SP.SplitVector.of(SP.LAUNCH_BP)  # miner part 0.33
    assert W.earned_total_share(Fraction(40, 100), launch) == Fraction(40, 100) * Fraction(33, 100)
    with pytest.raises(W.WeeklyError):
        W.earned_total_share(Fraction(3, 2), launch)


def test_forty_percent_of_the_row_earned_keeps_the_miner_part_at_its_minimum() -> None:
    """Audit C3's case: 40% of the miner row earned. Over the miner row the old reading gave
    M = 0.50 (0.40 + 0.10; with the N02 lead 0.02 it is 0.42) while 60% of the row was still unearned; over all emission the
    earned share is 0.132 and M stays at 0.33."""
    launch = SP.SplitVector.of(SP.LAUNCH_BP)
    baselines = [Fraction(30, 100)] * 7
    old = SP.step_vector(launch, baselines, Fraction(40, 100))
    new = SP.step_vector(launch, baselines, W.earned_total_share(Fraction(40, 100), launch))
    assert old.miner_bp == 4200  # G1 (an owner ruling, N02): 0.40 + g 0.02; was 5000 with the withdrawn + 0.10
    assert new.miner_bp == 3300
    assert new.burn_bp + new.owner_bp + new.validator_bp + new.miner_bp == SP.BP
