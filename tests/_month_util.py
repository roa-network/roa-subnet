"""Whole evidence files of quiet days, for the Welfare vote tests (FIX ROUND 5, F1).

Since FIX ROUND 5 a Welfare vote rebuilds every day file of the funded month from its own inputs
(welfare_vote.verify_month -> pipeline.rebuild), so a test month must be made of files that the
pipeline itself computed. These are days with no member and no job: the smallest day run_epoch
accepts. They need no key and no chain code, so they run on any copy of the tree.
"""

from __future__ import annotations

import datetime as _dt
import json
from functools import lru_cache
from typing import Any

from roa.economy import pipeline as PL
from roa.economy import welfare as WF
from roa.economy.members import Members
from roa.economy.params import RULE_LEGACY, EconomyParams, launch_params

START_DAY = "2026-11-01"  # the validation start day every earned test day names
NETUID = 77
ROW_USD_MICRO = 500 * 10**6


def _next_day(day: str) -> str:
    return (_dt.date.fromisoformat(day) + _dt.timedelta(days=1)).isoformat()


@lru_cache(maxsize=None)
def _computed(day: str, params: EconomyParams, burn_all: bool, start_day: str | None, netuid: int = NETUID) -> str:
    inputs = PL.EpochInputs(
        netuid=netuid, day=day, version_key=0, params=params, members=Members.from_list([]),
        registered={9: "treasury-hotkey", 50: "burn-hotkey"}, jobs=[], treasury_uid=9, burn_uid=50,
        miner_row_usd_micro=ROW_USD_MICRO, burn_all=burn_all,
        validation_start_sha256=None if burn_all else "cd" * 32,
        start_day=None if burn_all else start_day,
        # a day of the old rule is only ever a re-check of a day before the cut-over
        legacy_replay_before_day=_next_day(day) if params.invariant_rule == RULE_LEGACY and not burn_all else None,
    )  # fmt: skip
    return json.dumps(PL.run_epoch(inputs).evidence)


def earned_day(day: str, params: EconomyParams | None = None, *, start_day: str | None = START_DAY, netuid: int = NETUID) -> dict[str, Any]:
    """The evidence file of one earned day, as the pipeline wrote it (a fresh copy each call).
    FIX ROUND 6 (G2): netuid gives the same day on another network (a file that rebuilds, of another netuid)."""
    return json.loads(_computed(day, params or launch_params(), False, start_day, netuid))


def burn_all_day(day: str, params: EconomyParams | None = None) -> dict[str, Any]:
    """The evidence file of one pre-validation burn-all day, as the pipeline wrote it."""
    return json.loads(_computed(day, params or launch_params(), True, None))


def month_days(start: str) -> list[str]:
    first = _dt.date.fromisoformat(start)
    return [(first + _dt.timedelta(days=i)).isoformat() for i in range(WF.MONTH_DAYS)]


def earned_month(start: str, params: EconomyParams | None = None, *, start_day: str | None = START_DAY) -> list[dict[str, Any]]:
    """Every day of the 30-day funded month that starts on `start`, each an earned day under params."""
    return [earned_day(day, params, start_day=start_day) for day in month_days(start)]
