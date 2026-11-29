"""Unearned miner emission is burned, and reconciled every week (CANONICAL-V3 row 11).

Rule: emission that no member earned is BURNED, never kept and never handed out.
  - first the burn slot of the split vector (set by the owner at registration);
  - the remainder goes to a burn UID in the weight row:
      Option B  the owner-coldkey UID: the chain burns its miner pay and counts it in
                MinerBurned (only if test N10 passes);
      Option A  Reserve UIDs: their stake is burned weekly by an UNSIGNED instruction.
  - every week a reconciliation is published: what the evidence files said should be
    burned against what the chain's MinerBurned counter (Option B) or the Reserve burn
    receipts (Option A) show. A gap above the tolerance is a finding, never ignored.

This module computes and explains. It never signs and never sends.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Sequence

from roa.common.errors import RoaError

OPTION_A = "A"  # Reserve UIDs, stake burned weekly
OPTION_B = "B"  # owner-coldkey UID, chain counts MinerBurned
OPTIONS = (OPTION_A, OPTION_B)
RECONCILIATION_SCHEMA = "roa.miner-burned-reconciliation/1"
DEFAULT_TOLERANCE_BP = 50  # 0.5% of the expected amount


class BurnError(RoaError):
    """A reconciliation input is malformed."""


@dataclass(frozen=True)
class BurnLine:
    day: str
    miner_emission_units: int  # alpha emitted to the miner side that day, base units
    burned_share: Fraction  # RowShares.burned of that day's evidence
    evidence_sha256: str

    def expected_units(self) -> int:
        if not 0 <= self.burned_share <= 1:
            raise BurnError("a burned share is between 0 and 1")
        if isinstance(self.miner_emission_units, bool) or not isinstance(self.miner_emission_units, int) or self.miner_emission_units < 0:
            raise BurnError("miner emission is whole base units, 0 or more")
        value = self.burned_share * self.miner_emission_units
        return value.numerator // value.denominator


def weekly_reconciliation(
    lines: Sequence[BurnLine],
    chain_burned_units: int,
    option: str,
    week_of: str,
    tolerance_bp: int = DEFAULT_TOLERANCE_BP,
) -> dict[str, Any]:
    """Compare the week's expected burn with what the chain shows. Published weekly."""
    if option not in OPTIONS:
        raise BurnError("option is A (Reserve UIDs) or B (owner-coldkey UID)")
    if len(lines) > 7 or len({line.day for line in lines}) != len(lines):
        raise BurnError("a week holds at most 7 distinct days")
    if isinstance(chain_burned_units, bool) or not isinstance(chain_burned_units, int) or chain_burned_units < 0:
        raise BurnError("the chain reading is whole base units, 0 or more")
    expected = sum(line.expected_units() for line in lines)
    gap = chain_burned_units - expected
    allowed = expected * tolerance_bp // 10_000
    ok = abs(gap) <= allowed
    out: dict[str, Any] = {
        "schema": RECONCILIATION_SCHEMA,
        "week_of": week_of,
        "option": option,
        "source": "MinerBurned (chain counter)" if option == OPTION_B else "Reserve UID burn receipts",
        "days": [line.day for line in sorted(lines, key=lambda l: l.day)],
        "evidence": [line.evidence_sha256 for line in sorted(lines, key=lambda l: l.day)],
        "expected_burn_units": expected,
        "chain_burn_units": chain_burned_units,
        "gap_units": gap,
        "tolerance_units": allowed,
        "kept_units": 0,
        "status": "reconciled" if ok else "FINDING: burned amount does not match the evidence",
    }
    if option == OPTION_A:
        out["instruction"] = {
            "instruction": "burn-reserve-stake",
            "amount_units": expected,
            "signed": False,
            "note": "the Reserve UIDs' stake is burned weekly; this program never signs it",
        }
    return out
