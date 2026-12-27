"""The spend gateway ledger: the money rules for judge calls, enforced before a call leaves.

Limits (plan v2 11.4.2, decision D29, Papers P-6 section 7), all in US dollars:

    a month          300.00   hard stop (founding period)
    a day             15.00
    a work item        0.45   three calls
    a call             0.15   and at most 12,000 tokens in, 2,000 out
    a family, month   35% of the month's cap (105.00)
    retries           one per failed call, then the seat is vacant and the item waits
                      (v10/v11: the local model never takes a seat)

At 80% of the month's cap only a random half of ordinary items is judged. When the
cap cannot pay for one more call, every paid call stops (test L10 of the dry-run:
"stops all calls at the monthly cap"). Every item then waits in the public queue
(no item is ever judged by the local model alone).
A mark is never invented to save money.

How the cap is kept honest

- Money is whole micro-dollars (1e-6 USD) in SQLite. No floats.
- reserve() books the WORST case of a call before it is sent, inside one database
  transaction, so two calls at the same moment cannot pass the cap together.
- settle() replaces the reservation with the cost from the provider's own token
  count. With no token count, the worst case stays booked.
- If a provider ever reports more than was reserved, the family is paused until a
  person has looked at it.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from datetime import timedelta as _timedelta
from typing import Any, Callable

from roa.judges.families import Schedule, ScheduleError, worst_case_microusd

MICRO = 1_000_000
#: Founding-period ceiling. A higher monthly cap needs a Law and a code change.
FOUNDING_MONTH_CAP_MICROUSD = 300 * MICRO

MODE_ALL = "all"
MODE_HALF = "half"
MODE_CRITICAL_ONLY = "critical-only"

OUTCOMES = ("ok", "provider_error", "bad_reply", "unknown")
#: G2 S3 (fix pass EC-6, PLAN 6.4 S3): judge calls for the Entrant lane are booked with
#: lane=LANE_ENTRANT and stay inside Caps.entrant_day_microusd (USD 5 of the USD 25 day budget).
LANE_ENTRANT = "entrant"
#: DEFS J3 (a) (an owner ruling): a call paid from its own job's judge fee is booked in the fee lane. Fee-lane
#: calls sit OUTSIDE the day, month and family-month caps (the caps bind only calls with no fee
#: behind them); the per-call and per-item caps and family pauses still bind, and the item's fee-lane
#: calls together may never cost more than the fee paid for that item (fund_item).
LANE_FEE = "fee"
#: the SQL test of a call that counts against the day / month / family caps (everything but the fee lane)
_CAPPED = "id NOT IN (SELECT call_id FROM call_lanes WHERE lane = 'fee')"


def seeded_posts_allowed(remaining_month_microusd: int, days_left: int, avg_cost_microusd: int,
                         remaining_day_microusd: int | None = None) -> int:
    """N05 (#6817; 09 s8.3, s7.6): "The Desk posts in a day no more seeded deliveries than the
    remaining month's judge budget divided by the remaining days and by the average cost per
    delivery." At 100% of the monthly cap the answer is 0: no new seeded task is posted.
    remaining_day_microusd, when given, also bounds the day (the day cap still binds)."""
    for name, value in (("remaining_month_microusd", remaining_month_microusd), ("days_left", days_left),
                        ("avg_cost_microusd", avg_cost_microusd)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be a whole number")
    if days_left <= 0 or avg_cost_microusd <= 0:
        raise ValueError("days_left and avg_cost_microusd must be above 0")
    if remaining_month_microusd <= 0:
        return 0
    allowed = remaining_month_microusd // days_left // avg_cost_microusd
    if remaining_day_microusd is not None:
        allowed = min(allowed, max(0, remaining_day_microusd) // avg_cost_microusd)
    return allowed


class CapExceeded(RuntimeError):
    """A money or size limit stops this call. kind says which one."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True)
class Caps:
    # CANONICAL-V3 row 10: USD 0.15 per call, 0.60 per job, 25 per day, 300 in month 1,
    # per family min(key limit, 90) per month (90 / 300 = 3,000 bp).
    month_microusd: int = 300 * MICRO
    day_microusd: int = 25 * MICRO
    item_microusd: int = 600_000
    call_microusd: int = 150_000
    family_month_bp: int = 3000
    max_in_tokens: int = 12_000
    max_out_tokens: int = 2_000
    # v3.1 (doc 09 section 7.3): a 3-seat panel plus a 5 tier-S re-panel, one retry each. The
    # money caps above (USD 0.15 a call, USD 0.60 a job: CN-JG13/JG14) still bind first.
    max_paid_attempts_per_item: int = 16
    max_local_attempts_per_item: int = 2  # one call, one retry
    half_sampling_bp: int = 8000  # 80% of the month's cap
    # G2 S3 (EC-6): the Entrant lane's share of the day budget: USD 5 of USD 25 [proposed]
    entrant_day_microusd: int = 5 * MICRO
    # JG-G8 (J08-DRAIN, judges-gaps 2026-11-22): the last 25% of the day cap is a reserve that only
    # reserve-eligible items may spend (jobs of USD 20 or more, disputes, appeals, critical items).
    # A flood of cheap jobs fills only the general 75%: the reserve keeps big jobs, disputes, appeals
    # and critical items judged. Past the general share every other item WAITS in the queue (never a
    # lone local mark) until the next day; it is not judged by fewer seats.
    day_reserve_bp: int = 2500

    def __post_init__(self) -> None:
        for name in (
            "month_microusd",
            "day_microusd",
            "item_microusd",
            "call_microusd",
            "family_month_bp",
            "max_in_tokens",
            "max_out_tokens",
            "max_paid_attempts_per_item",
            "max_local_attempts_per_item",
            "half_sampling_bp",
            "entrant_day_microusd",
            "day_reserve_bp",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a whole number above 0")
        if self.month_microusd > FOUNDING_MONTH_CAP_MICROUSD:
            raise ValueError("the monthly judge cap cannot be above USD 300 in the founding period")
        if not (self.call_microusd <= self.item_microusd <= self.day_microusd <= self.month_microusd):
            raise ValueError("limits must satisfy call <= item <= day <= month")
        # G2 S3: entrant_day_microusd is a sub-cap; the day cap still binds every call, so a smaller
        # test day cap needs no matching change (no ValueError here, L110: older Caps(...) stay valid).
        if self.family_month_bp > 10_000 or self.half_sampling_bp > 10_000 or self.day_reserve_bp >= 10_000:
            raise ValueError("shares are basis points up to 10000")
        if self.max_in_tokens > 12_000 or self.max_out_tokens > 2_000:
            raise ValueError("a call is limited to 12,000 tokens in and 2,000 out")

    @property
    def family_month_microusd(self) -> int:
        return self.month_microusd * self.family_month_bp // 10_000

    @property
    def day_reserve_active(self) -> bool:
        """JG-G8 fix2: the day reserve only exists when the day cap is a real slice of the month
        (day < month). With day == month there is no separate day to drain, and the month rules of
        c10 (80% -> sampled half / three tier A; cap -> critical only) must stay exact."""
        return self.day_microusd < self.month_microusd

    @property
    def day_general_microusd(self) -> int:
        """JG-G8: the part of the day cap open to every item (the rest is the reserve)."""
        if not self.day_reserve_active:
            return self.day_microusd
        return self.day_microusd - self.day_microusd * self.day_reserve_bp // 10_000


@dataclass(frozen=True)
class PolicyState:
    mode: str  # MODE_ALL, MODE_HALF or MODE_CRITICAL_ONLY
    reason: str
    month_spent_microusd: int
    day_spent_microusd: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "reason": self.reason,
            "month_spent_microusd": self.month_spent_microusd,
            "day_spent_microusd": self.day_spent_microusd,
        }


@dataclass(frozen=True)
class SettleResult:
    call_id: str
    booked_microusd: int
    over_reservation: bool
    family_paused: bool


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    created_utc TEXT NOT NULL,
    day TEXT NOT NULL,
    month TEXT NOT NULL,
    item_id TEXT NOT NULL,
    family_id TEXT NOT NULL,
    tier TEXT NOT NULL,
    paid INTEGER NOT NULL,
    reserved_microusd INTEGER NOT NULL,
    actual_microusd INTEGER,
    est_in_tokens INTEGER NOT NULL,
    max_out_tokens INTEGER NOT NULL,
    in_tokens INTEGER,
    out_tokens INTEGER,
    state TEXT NOT NULL CHECK (state IN ('open', 'settled', 'released')),
    outcome TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS calls_month ON calls (month);
CREATE INDEX IF NOT EXISTS calls_day ON calls (day);
CREATE INDEX IF NOT EXISTS calls_item ON calls (item_id);
CREATE INDEX IF NOT EXISTS calls_family_month ON calls (family_id, month);
CREATE TABLE IF NOT EXISTS paused (
    family_id TEXT PRIMARY KEY,
    since_utc TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS call_lanes (
    call_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS item_fees (
    item_id TEXT PRIMARY KEY,
    fee_microusd INTEGER NOT NULL CHECK (fee_microusd > 0),
    funded_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS item_rounds (
    item_id TEXT PRIMARY KEY,
    drand_round INTEGER NOT NULL,
    at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at_utc TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""

#: What a row counts for: the real cost once settled, the worst case while open.
_COUNTED = "COALESCE(SUM(CASE state WHEN 'settled' THEN actual_microusd WHEN 'open' THEN reserved_microusd ELSE 0 END), 0)"


class SpendLedger:
    """SQLite ledger of judge calls. Safe for threads; one writer at a time."""

    def __init__(self, path: str = ":memory:", caps: Caps | None = None, clock: Callable[[], datetime] = _utc_now):
        self.caps = caps or Caps()
        self._clock = clock
        #: v9 (audit V8 review H2): an optional run-wide guard (roa.judges.runguard.RunGuard.attach)
        #: shared by every ledger of a test run; it refuses paid calls past the run's abort/hard line.
        self.guard: Any = None
        #: v10: the ledger's file (the RunGuard's per-ledger label; ':memory:' for a test ledger)
        self.path = path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=30.0)
        self._db.execute("PRAGMA busy_timeout = 30000")
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = FULL")
        self._db.executescript(_SCHEMA)

    # -- time ---------------------------------------------------------------

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("the clock must return a time with a time zone")
        return now.astimezone(timezone.utc)

    @staticmethod
    def _stamp(now: datetime) -> tuple[str, str, str]:
        return now.isoformat(timespec="seconds"), now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")

    # -- reading ------------------------------------------------------------

    def _sum(self, where: str, params: tuple[Any, ...]) -> int:
        row = self._db.execute(f"SELECT {_COUNTED} FROM calls WHERE {where}", params).fetchone()
        return int(row[0])

    def spent_month(self, month: str | None = None) -> int:
        """What counts against the month cap (DEFS J3: fee-lane calls are outside it)."""
        with self._lock:
            return self._sum(f"month = ? AND {_CAPPED}", (month or self._stamp(self._now())[2],))

    def spent_total(self) -> int:
        """v10 (audit V9 review H2): every month of this ledger (the RunGuard's starting spend)."""
        with self._lock:
            return self._sum("1 = 1", ())

    def spent_day(self, day: str | None = None) -> int:
        """What counts against the day cap (DEFS J3: fee-lane calls are outside it)."""
        with self._lock:
            return self._sum(f"day = ? AND {_CAPPED}", (day or self._stamp(self._now())[1],))

    def spent_fee_lane_month(self, month: str | None = None) -> int:
        """DEFS J3: what fee-funded calls cost in a month (reported, outside the caps)."""
        with self._lock:
            return self._sum(f"month = ? AND NOT {_CAPPED}", (month or self._stamp(self._now())[2],))

    def item_fee(self, item_id: str) -> int:
        """DEFS J3: the judge fee paid for this item (0 = none: its calls stay inside the caps)."""
        with self._lock:
            row = self._db.execute("SELECT fee_microusd FROM item_fees WHERE item_id = ?", (item_id,)).fetchone()
            return int(row[0]) if row else 0

    def fund_item(self, item_id: str, fee_microusd: int) -> None:
        """DEFS J3 (a): record the judge fee paid for one item (once). Its judge calls may then be
        booked in the fee lane, outside the day and month caps, up to this amount in total."""
        if not isinstance(item_id, str) or not item_id:
            raise ValueError("item_id is a non-empty text")
        if isinstance(fee_microusd, bool) or not isinstance(fee_microusd, int) or fee_microusd <= 0:
            raise ValueError("fee_microusd must be a whole number above 0")
        with self._lock:
            now_iso = self._stamp(self._now())[0]
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if self._db.execute("SELECT 1 FROM item_fees WHERE item_id = ?", (item_id,)).fetchone():
                    raise ValueError("this item's judge fee is already recorded")
                self._db.execute("INSERT INTO item_fees (item_id, fee_microusd, funded_utc) VALUES (?, ?, ?)",
                                 (item_id, fee_microusd, now_iso))
                self._event(now_iso, "item-funded", f"{item_id} {fee_microusd}")
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def spent_item(self, item_id: str) -> int:
        with self._lock:
            return self._sum("item_id = ?", (item_id,))

    def spent_family_month(self, family_id: str, month: str | None = None) -> int:
        with self._lock:
            return self._sum(f"family_id = ? AND month = ? AND {_CAPPED}", (family_id, month or self._stamp(self._now())[2]))

    def spent_lane_day(self, lane: str, day: str | None = None) -> int:
        """G2 S3: what calls booked for one lane (LANE_ENTRANT) count on a day."""
        with self._lock:
            return self._sum("day = ? AND id IN (SELECT call_id FROM call_lanes WHERE lane = ?)",
                             (day or self._stamp(self._now())[1], lane))

    def attempts_for_item(self, item_id: str, paid: bool) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) FROM calls WHERE item_id = ? AND paid = ? AND state != 'released'",
                (item_id, 1 if paid else 0),
            ).fetchone()
            return int(row[0])

    def paused(self) -> dict[str, str]:
        with self._lock:
            return {row[0]: row[1] for row in self._db.execute("SELECT family_id, reason FROM paused ORDER BY family_id")}

    def bind_round(self, item_id: str, drand_round: int) -> bool:
        """JG-G11 (J05-PULSE): the first drand round used for an item is kept; True when this
        round is that round (or the first), False for any other round (a re-draw attempt)."""
        with self._lock:
            now_iso, _, _ = self._stamp(self._now())
            self._db.execute("INSERT OR IGNORE INTO item_rounds (item_id, drand_round, at_utc) VALUES (?, ?, ?)",
                             (item_id, int(drand_round), now_iso))
            row = self._db.execute("SELECT drand_round FROM item_rounds WHERE item_id = ?", (item_id,)).fetchone()
            return int(row[0]) == int(drand_round)

    def policy(self, reserve_ok: bool = False) -> PolicyState:
        """What may be judged right now. reserve_ok: the item may spend the day reserve (JG-G8)."""
        with self._lock:
            month_spent = self.spent_month()
            day_spent = self.spent_day()
        caps = self.caps
        guard = self.guard
        if guard is not None and (guard.aborted is not None or guard.committed() + caps.call_microusd + guard.headroom_microusd > guard.hard_microusd):
            # v9 (H2): the run-wide stop is reached: no paid call; every item waits (never local-only)
            return PolicyState(MODE_CRITICAL_ONLY, "run-abort-reached", month_spent, day_spent)
        if caps.month_microusd - month_spent < caps.call_microusd:
            return PolicyState(MODE_CRITICAL_ONLY, "month-cap-reached", month_spent, day_spent)
        if caps.day_microusd - day_spent < caps.call_microusd:
            return PolicyState(MODE_CRITICAL_ONLY, "day-cap-reached", month_spent, day_spent)
        if not reserve_ok and caps.day_general_microusd - day_spent < caps.call_microusd:
            return PolicyState(MODE_CRITICAL_ONLY, "day-general-share-reached", month_spent, day_spent)
        if month_spent * 10_000 >= caps.month_microusd * caps.half_sampling_bp:
            return PolicyState(MODE_HALF, "month-at-80-percent", month_spent, day_spent)
        return PolicyState(MODE_ALL, "within-budget", month_spent, day_spent)

    def seeded_post_allowance(self, avg_cost_microusd: int, days_left: int | None = None) -> int:
        """N05: how many seeded deliveries the Desk may post today, from this ledger's month and
        day caps. days_left defaults to the days left in the calendar month, today included."""
        now = self._now()
        if days_left is None:
            following = (now.replace(day=28) + _timedelta(days=4)).replace(day=1)
            days_left = (following.date() - now.date()).days
        with self._lock:
            month_spent = self.spent_month()
            day_spent = self.spent_day()
        return seeded_posts_allowed(self.caps.month_microusd - month_spent, days_left, avg_cost_microusd,
                                    self.caps.day_microusd - day_spent)

    # -- writing ------------------------------------------------------------

    def log_event(self, kind: str, detail: str) -> None:
        """v10: write one event (no value, no key) to the ledger's event log, e.g. a model fallback."""
        with self._lock:
            self._event(self._stamp(self._now())[0], kind, detail)

    def _event(self, now_iso: str, kind: str, detail: str) -> None:
        self._db.execute("INSERT INTO events (at_utc, kind, detail) VALUES (?, ?, ?)", (now_iso, kind, detail[:500]))

    def reserve(
        self,
        *,
        item_id: str,
        family_id: str,
        tier: str,
        paid: bool,
        worst_microusd: int,
        est_in_tokens: int,
        max_out_tokens: int,
        lane: str | None = None,
        reserve_ok: bool = False,
    ) -> str:
        """Book the worst case of one call, or raise CapExceeded. Returns the call id.
        With a run guard a paid call is admitted there first: a guard denial or a set latch raises RunAborted
        (v14: a run STOP that propagates; never CapExceeded, never a vacant seat) and nothing is booked here.

        paid=True for an outside family, paid=False for the local model.
        G2 S3 (EC-6): lane=LANE_ENTRANT books the call to the Entrant lane, which may spend at most
        caps.entrant_day_microusd a day (inside the day cap, which still binds).
        """
        if lane is not None and lane not in (LANE_ENTRANT, LANE_FEE):
            raise ValueError("lane is None, 'entrant' or 'fee'")
        for name, value in (("worst_microusd", worst_microusd), ("est_in_tokens", est_in_tokens), ("max_out_tokens", max_out_tokens)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a whole number, 0 or more")
        # "paid" means a call to an outside family (its price may be 0); the local model is never paid.
        if not paid and worst_microusd != 0:
            raise ValueError("a call to the local model cannot carry a cost")
        caps = self.caps
        if est_in_tokens > caps.max_in_tokens:
            raise CapExceeded("call-tokens-in", f"{est_in_tokens} > {caps.max_in_tokens}")
        if max_out_tokens > caps.max_out_tokens or max_out_tokens <= 0:
            raise CapExceeded("call-tokens-out", f"{max_out_tokens} > {caps.max_out_tokens}")
        if worst_microusd > caps.call_microusd:
            raise CapExceeded("call-usd", f"{worst_microusd} > {caps.call_microusd}")
        with self._lock:
            now = self._now()
            now_iso, day, month = self._stamp(now)
            self._db.execute("BEGIN IMMEDIATE")
            try:
                attempts = int(
                    self._db.execute(
                        "SELECT COUNT(*) FROM calls WHERE item_id = ? AND paid = ? AND state != 'released'",
                        (item_id, 1 if paid else 0),
                    ).fetchone()[0]
                )
                limit = caps.max_paid_attempts_per_item if paid else caps.max_local_attempts_per_item
                if attempts >= limit:
                    raise CapExceeded("item-calls", f"{attempts} attempts already made for this item")
                if paid:
                    if self._db.execute("SELECT 1 FROM paused WHERE family_id = ?", (family_id,)).fetchone():
                        raise CapExceeded("family-paused", family_id)
                    if self._sum("item_id = ?", (item_id,)) + worst_microusd > caps.item_microusd:
                        raise CapExceeded("item-usd", item_id)
                if paid and lane == LANE_FEE:
                    # DEFS J3 (a): judged from the item's own fee, outside the day/month/family caps
                    row = self._db.execute("SELECT fee_microusd FROM item_fees WHERE item_id = ?", (item_id,)).fetchone()
                    if row is None:
                        raise CapExceeded("fee-lane-unfunded", item_id)
                    if self._sum(f"item_id = ? AND NOT {_CAPPED}", (item_id,)) + worst_microusd > int(row[0]):
                        raise CapExceeded("fee-lane-item", item_id)
                elif paid:
                    if self._sum(f"family_id = ? AND month = ? AND {_CAPPED}", (family_id, month)) + worst_microusd > caps.family_month_microusd:
                        raise CapExceeded("family-month", family_id)
                    if self._sum(f"day = ? AND {_CAPPED}", (day,)) + worst_microusd > caps.day_microusd:
                        raise CapExceeded("day", day)
                    # RELEASE MERGE (27 Nov): DEFS J3 (an owner ruling) puts fee-lane calls OUTSIDE the day cap, so they are
                    # outside its general share too (JG-G8 reserve is a slice of the day cap); count only capped calls
                    if (not reserve_ok and lane != LANE_FEE
                            and self._sum(f"day = ? AND {_CAPPED}", (day,)) + worst_microusd > caps.day_general_microusd):
                        raise CapExceeded("day-general", day)
                    if lane == LANE_ENTRANT and self._sum(
                        "day = ? AND id IN (SELECT call_id FROM call_lanes WHERE lane = ?)", (day, LANE_ENTRANT)
                    ) + worst_microusd > caps.entrant_day_microusd:
                        raise CapExceeded("entrant-lane-day", day)
                    if self._sum(f"month = ? AND {_CAPPED}", (month,)) + worst_microusd > caps.month_microusd:
                        raise CapExceeded("month", month)
                call_id = uuid.uuid4().hex
                if paid and self.guard is not None:
                    # v9 (H2): the run-wide guard admits the worst case BEFORE dispatch, or the call stops.
                    # v14 (audit V13 review M2 / review M2 / review M3): a guard denial is RunAborted (a run STOP,
                    # latched in the guard), never turned into CapExceeded (a vacant seat): it propagates.
                    self.guard.reserve(call_id, worst_microusd)
                self._db.execute(
                    "INSERT INTO calls (id, created_utc, day, month, item_id, family_id, tier, paid, reserved_microusd,"
                    " est_in_tokens, max_out_tokens, state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')",
                    (call_id, now_iso, day, month, item_id, family_id, tier, 1 if paid else 0, worst_microusd, est_in_tokens, max_out_tokens),
                )
                if lane is not None:
                    self._db.execute("INSERT INTO call_lanes (call_id, lane) VALUES (?, ?)", (call_id, lane))
                self._db.execute("COMMIT")
                return call_id
            except BaseException:
                self._db.execute("ROLLBACK")
                if paid and self.guard is not None and "call_id" in locals():
                    self.guard.release(call_id)
                raise

    def settle(
        self,
        call_id: str,
        *,
        actual_microusd: int | None,
        in_tokens: int | None,
        out_tokens: int | None,
        outcome: str,
    ) -> SettleResult:
        """Close a reservation with the real cost. None means "unknown: keep the worst case"."""
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {OUTCOMES}")
        if actual_microusd is not None and (isinstance(actual_microusd, bool) or not isinstance(actual_microusd, int) or actual_microusd < 0):
            raise ValueError("actual_microusd must be a whole number, 0 or more")
        with self._lock:
            now_iso = self._stamp(self._now())[0]
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT state, reserved_microusd, family_id, paid, max_out_tokens FROM calls WHERE id = ?", (call_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(call_id)
                state, reserved, family_id, paid, max_out = row[0], int(row[1]), row[2], bool(row[3]), int(row[4])
                if state != "open":
                    raise ValueError(f"call {call_id} is already {state}")
                booked = reserved if actual_microusd is None else actual_microusd
                if not paid:
                    booked = 0
                over = paid and booked > reserved
                pause = over
                if over:
                    self._event(now_iso, "over-reservation", f"{family_id}: booked {booked} > reserved {reserved} (call {call_id})")
                    # DEFS J3: a fee-lane call booked above its reservation can take the item past its
                    # fee; record that, so the overrun is visible (the next fee-lane reserve is refused)
                    lane_row = self._db.execute(
                        "SELECT c.item_id FROM calls c JOIN call_lanes l ON l.call_id = c.id WHERE c.id = ? AND l.lane = ?",
                        (call_id, LANE_FEE)).fetchone()
                    if lane_row is not None:
                        fee_row = self._db.execute("SELECT fee_microusd FROM item_fees WHERE item_id = ?", (lane_row[0],)).fetchone()
                        spent = self._sum(f"item_id = ? AND id != ? AND NOT {_CAPPED}", (lane_row[0], call_id)) + booked
                        if fee_row is not None and spent > int(fee_row[0]):
                            self._event(now_iso, "fee-lane-overrun", f"{lane_row[0]}: {spent} > fee {int(fee_row[0])} (call {call_id})")
                if paid and out_tokens is not None and out_tokens > max_out:
                    pause = True
                    self._event(now_iso, "output-above-limit", f"{family_id}: {out_tokens} tokens out > {max_out} (call {call_id})")
                if pause:
                    self._db.execute(
                        "INSERT OR IGNORE INTO paused (family_id, since_utc, reason) VALUES (?, ?, ?)",
                        (family_id, now_iso, "provider reported more than the limit; a person must review"),
                    )
                self._db.execute(
                    "UPDATE calls SET state = 'settled', actual_microusd = ?, in_tokens = ?, out_tokens = ?, outcome = ? WHERE id = ?",
                    (booked, in_tokens, out_tokens, outcome, call_id),
                )
                if paid and self.guard is not None:
                    # v11 (audit V10 review H2 / review H2 / review M2): the run guard is the write-ahead record.
                    # It is settled FIRST, while this transaction is still open: a crash after it leaves the
                    # actual charge and any abort latch in the guard, and attach() re-applies it to this row.
                    # v13: output above the call's max_out_tokens = the maximum-bill bound broke: run latch too
                    broken = out_tokens is not None and out_tokens > max_out
                    if broken:
                        self.guard.settle(call_id, booked, bound_broken=True)
                    else:
                        self.guard.settle(call_id, booked)  # v9 (H2): over-reservation aborts the run
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")  # v11: no ROLLBACK is ever issued after this COMMIT
            return SettleResult(call_id=call_id, booked_microusd=booked, over_reservation=over, family_paused=pause)

    def release(self, call_id: str, note: str) -> None:
        """Cancel a reservation because the request never left this machine. Costs nothing."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute("SELECT state FROM calls WHERE id = ?", (call_id,)).fetchone()
                if row is None:
                    raise KeyError(call_id)
                if row[0] != "open":
                    raise ValueError(f"call {call_id} is already {row[0]}")
                self._db.execute("UPDATE calls SET state = 'released', actual_microusd = 0, note = ? WHERE id = ?", (note[:300], call_id))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            # v11: released in the guard after the commit (a crash between them keeps the guard's row
            # open, which crash recovery counts as billed: the safe direction); never a ROLLBACK here
            if self.guard is not None:
                self.guard.release(call_id)

    def bind_run(self, run_key: str, guard_uid: str | None = None) -> None:
        """v12 (audit V11 review M1 / review M1): a ledger file used by a persisted run guard is bound to that
        run; another guard (another run state file) attaching it is refused.
        v13 (audit V12 review H2 / review H2 / review M2): bound to the run id AND the guard file's uid, so a
        fresh or replacement guard file naming the same run id is refused too (P0 spend + latch survive)."""
        from roa.judges.runguard import RunStateInUse

        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("CREATE TABLE IF NOT EXISTS run_binding (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
                row = self._db.execute("SELECT v FROM run_binding WHERE k = 'run'").fetchone()
                uid = self._db.execute("SELECT v FROM run_binding WHERE k = 'guard'").fetchone()
                if row is None:
                    self._db.execute("INSERT INTO run_binding (k, v) VALUES ('run', ?)", (str(run_key),))
                    if guard_uid is not None:
                        self._db.execute("INSERT INTO run_binding (k, v) VALUES ('guard', ?)", (str(guard_uid),))
                elif str(row[0]) != str(run_key):
                    raise RunStateInUse("this ledger file is bound to another run guard (refused)")
                elif guard_uid is not None and (uid is None or str(uid[0]) != str(guard_uid)):
                    raise RunStateInUse("this ledger file is bound to another run guard file of this run id (refused)")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def start(self, call_id: str) -> None:
        """v13 (audit V12 review M2 / review M2): the dispatch gate, right before the request leaves. With a run
        guard: once its abort latch is set the reservation is released here (costs nothing) and the guard's
        RunAborted is raised again, unchanged.

        v14 / v15 (audit V14 review L2 / review L4 / review L3 / review L5: this text used to promise
        CapExceeded): the latch is a run STOP. RunAborted is NOT a CapExceeded and is never turned into one,
        so the service cannot take it for a vacant seat; it travels up to the runner (STOP, exit 3) or the
        gateway (503). Without a run guard this is a no-op."""
        if self.guard is None:
            return
        from roa.judges.runguard import RunAborted

        try:
            self.guard.start(call_id)
        except RunAborted:
            # v14: the latch is a run STOP (RunAborted propagates), never a vacant seat
            self.release(call_id, "refused at dispatch: the run guard latched")
            raise

    def recheck(self, call_id: str) -> None:
        """v14: the last latch RE-CHECK right before the HTTP send (JudgeCall.gate). RunAborted when latched.
        v15 (audit V14 review M2): a re-check, not an atomic step with the send (see RunGuard.recheck)."""
        if self.guard is not None:
            self.guard.recheck(call_id)

    def open_call_ids(self) -> list[str]:
        """v11: ids of rows still open (crash recovery at RunGuard.attach)."""
        with self._lock:
            return [str(r[0]) for r in self._db.execute("SELECT id FROM calls WHERE state = 'open' AND paid = 1")]

    def recover_from_guard(self, call_id: str, booked_microusd: int) -> None:
        """v11 (audit V10 review H2): a crash came after the run guard settled this call and before this
        ledger committed it. Book the guard's ACTUAL amount (pause the family if above the reservation)."""
        booked = int(booked_microusd)
        with self._lock:
            now_iso = self._stamp(self._now())[0]
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute("SELECT state, reserved_microusd, family_id FROM calls WHERE id = ?", (call_id,)).fetchone()
                if row is None or row[0] != "open":
                    self._db.execute("ROLLBACK")
                    return
                if booked > int(row[1]):
                    self._db.execute("INSERT OR IGNORE INTO paused (family_id, since_utc, reason) VALUES (?, ?, ?)",
                                     (row[2], now_iso, "provider reported more than the limit; a person must review"))
                    self._event(now_iso, "over-reservation", f"{row[2]}: booked {booked} > reserved {row[1]} (call {call_id}, recovered)")
                self._db.execute("UPDATE calls SET state = 'settled', actual_microusd = ?, outcome = 'unknown',"
                                 " note = 'recovered from the run guard' WHERE id = ?", (booked, call_id))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def close_stale(self, older_than_seconds: int = 900) -> int:
        """Settle reservations left open by a crash at their worst case ("assume billed")."""
        with self._lock:
            now = self._now()
            cutoff = datetime.fromtimestamp(now.timestamp() - older_than_seconds, tz=timezone.utc).isoformat(timespec="seconds")
            cursor = self._db.execute(
                "UPDATE calls SET state = 'settled', actual_microusd = CASE paid WHEN 1 THEN reserved_microusd ELSE 0 END,"
                " outcome = 'unknown', note = 'closed as stale' WHERE state = 'open' AND (created_utc < ? OR ? = 0)",
                (cutoff, int(older_than_seconds)),
            )
            return cursor.rowcount

    def pause_family(self, family_id: str, reason: str) -> None:
        with self._lock:
            now_iso = self._stamp(self._now())[0]
            self._db.execute(
                "INSERT OR REPLACE INTO paused (family_id, since_utc, reason) VALUES (?, ?, ?)", (family_id, now_iso, reason[:300])
            )
            self._event(now_iso, "family-paused", f"{family_id}: {reason}")

    def resume_family(self, family_id: str, reason: str) -> None:
        with self._lock:
            now_iso = self._stamp(self._now())[0]
            self._db.execute("DELETE FROM paused WHERE family_id = ?", (family_id,))
            self._event(now_iso, "family-resumed", f"{family_id}: {reason}")

    # -- reporting ----------------------------------------------------------

    def report(self, month: str | None = None) -> dict[str, Any]:
        """The public monthly report: spend per family, counts, limits. No secrets exist here."""
        with self._lock:
            chosen = month or self._stamp(self._now())[2]
            families = []
            for row in self._db.execute(
                f"SELECT family_id, {_COUNTED}, COUNT(*), SUM(CASE outcome WHEN 'ok' THEN 1 ELSE 0 END),"
                " COALESCE(SUM(in_tokens), 0), COALESCE(SUM(out_tokens), 0)"
                " FROM calls WHERE month = ? AND state != 'released' GROUP BY family_id ORDER BY family_id",
                (chosen,),
            ):
                families.append(
                    {
                        "family_id": row[0],
                        "spent_microusd": int(row[1]),
                        "calls": int(row[2]),
                        "calls_ok": int(row[3] or 0),
                        "in_tokens": int(row[4]),
                        "out_tokens": int(row[5]),
                    }
                )
            events = [
                {"at_utc": row[0], "kind": row[1], "detail": row[2]}
                for row in self._db.execute("SELECT at_utc, kind, detail FROM events WHERE at_utc LIKE ? ORDER BY id", (chosen + "%",))
            ]
            policy = self.policy() if month is None else None
            return {
                "month": chosen,
                "currency": "USD",
                "unit": "micro-USD (1e-6)",
                "caps": {
                    "month_microusd": self.caps.month_microusd,
                    "day_microusd": self.caps.day_microusd,
                    "item_microusd": self.caps.item_microusd,
                    "call_microusd": self.caps.call_microusd,
                    "family_month_microusd": self.caps.family_month_microusd,
                    "max_in_tokens": self.caps.max_in_tokens,
                    "max_out_tokens": self.caps.max_out_tokens,
                },
                "spent_microusd": self._sum("month = ?", (chosen,)),
                "families": families,
                "paused": self.paused(),
                "events": events,
                "policy": None if policy is None else policy.to_dict(),
            }

    def close(self) -> None:
        with self._lock:
            self._db.close()


def validate_against_caps(schedule: Schedule, caps: Caps) -> None:
    """Refuse a schedule in which some drawn judge could not afford the largest allowed item.

    With this check passed, every enabled family and tier can take any item that fits
    the size limits without breaking the per-call limit, even in the worst case.
    """
    limits = schedule.limits
    if limits.max_in_tokens > caps.max_in_tokens or limits.max_out_tokens > caps.max_out_tokens:
        raise ScheduleError("the schedule's token limits are above the spend caps")
    for family in schedule.draw_pool():
        specs = [(name, family.tiers[name]) for name in sorted(family.tiers)]
        # v12 (audit V11 review L3): a fallback model's own price row must fit the per-call limit too
        for model in sorted(getattr(family, "model_prices", {}) or {}):
            for name in sorted(family.tiers):
                fb = family.price_for_model(family.tiers[name], model)
                if fb is not None:
                    specs.append((f"{name}/{model}", fb))
        for name, spec in specs:
            if not spec.priced:
                continue  # not ready anyway: readiness() reports the missing price
            worst = worst_case_microusd(spec, limits.max_prompt_bytes, limits.max_out_tokens)
            if worst > caps.call_microusd:
                raise ScheduleError(
                    f"family {family.family_id} tier {name}: the largest allowed item could cost {worst} micro-USD, "
                    f"above the per-call limit of {caps.call_microusd}. Lower the size limits or disable the tier."
                )
