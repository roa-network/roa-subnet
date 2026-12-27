"""The judge router: which judges mark one delivery, and what each family may spend.

The families (owner decision of 2026-11-13): Claude, OpenAI, review, z.ai, review,
MiniMax, review, Qwen, and the local review-5.3-Flash. Tier S or tier A is drawn per seat.
Which family judges is drawn from a public random value (drand), so neither the
validator nor the supplier can choose the judge.

Two routes

    single   the full outside panel (three judges from three different families, through
             roa.judges.service) plus the local model as an extra check only: its mark never
             sets q, and a spread above agree_bp holds the item for review. If too few outside
             families answer, the item waits. No item is ever judged by one outside family.
    panel    three judges from three different families; the median counts
             (roa.judges.service).

Which route
    dispute          panel, tier S on every seat (two parties disagree: the strongest check)
    seed             panel (Treasury money, and the award was made by rule)
    audit            single (a random sample of buyer-accepted jobs)
    delivery         single up to a set job value, panel above it

Spend caps
    one cap per family per month (config/caps.json): one cap per API key. A family
    whose month's spend has reached its cap is left out of the draw until the next
    month. These caps sit INSIDE the service's own caps (per call, per item, per day,
    per month), which still apply to every call.

Data rule: no item is ever judged by one model, on any route. Anything that is not public data
goes to the service's full panel (same seats and tiers as a public item,
outside families on the network's own keys) with the local model as an extra check; its
record is redacted. Secret shapes and personal data are refused before any call.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping

from roa.judges._canon import canonical_sha256
from roa.judges.budget import FOUNDING_MONTH_CAP_MICROUSD, MICRO, MODE_ALL
from roa.judges.drand import DrandPulse
from roa.judges.families import KNOWN_FAMILIES, Schedule
from roa.judges.service import STATUS_JUDGED, STATUS_QUEUED, Attempt, ItemResult, JudgeItem, JudgeService

CAPS_SCHEMA = "roa.judge-caps/1"
FAMILY_MONTH_MAX_USD = 90  # CANONICAL-V3 row 10: per family min(key limit, 90) a month
DEFAULT_CAPS_PATH = Path(__file__).resolve().parent / "config" / "caps.json"

ROUTE_SINGLE = "single"
ROUTE_PANEL = "panel"

PURPOSE_DELIVERY = "delivery"
PURPOSE_DISPUTE = "dispute"
PURPOSE_AUDIT = "audit"
PURPOSE_SEED = "seed"
PURPOSES = (PURPOSE_DELIVERY, PURPOSE_DISPUTE, PURPOSE_AUDIT, PURPOSE_SEED)

BP = 10_000


class CapsError(ValueError):
    """The spend caps file is malformed."""


@dataclass(frozen=True)
class FamilyCaps:
    """One monthly spend cap per outside family (per API key), in whole micro-dollars."""

    month_microusd: Mapping[str, int]
    source: str = "<memory>"
    reserve_microusd: int = 0  # unallotted part of the month's ceiling (CANONICAL-V3: USD 10)

    def cap(self, family_id: str) -> int:
        """A family that is not listed has a cap of zero: it is never called."""
        return int(self.month_microusd.get(family_id, 0))

    def total(self) -> int:
        return sum(self.month_microusd.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": CAPS_SCHEMA,
            "month_usd": {family: value // MICRO for family, value in sorted(self.month_microusd.items())},
            "reserve_usd": self.reserve_microusd // MICRO,
        }

    def missing_for(self, schedule: Schedule) -> list[str]:
        """Enabled outside families that have no cap (and so will never be drawn)."""
        return [f.family_id for f in schedule.draw_pool() if self.cap(f.family_id) <= 0]


def parse_caps(raw: Any, source: str = "<memory>") -> FamilyCaps:
    if not isinstance(raw, Mapping):
        raise CapsError("the caps file must be an object")
    extra = set(raw) - {"_readme", "schema", "month_usd", "reserve_usd"}
    if extra:
        raise CapsError("unknown names in the caps file: " + ", ".join(sorted(extra)))
    if raw.get("schema") != CAPS_SCHEMA:
        raise CapsError(f"the caps file must say schema {CAPS_SCHEMA}")
    listed = raw.get("month_usd")
    if not isinstance(listed, Mapping):
        raise CapsError("month_usd must map a family to whole US dollars per month")
    out: dict[str, int] = {}
    for family, usd in listed.items():
        if family not in KNOWN_FAMILIES or family == "local":
            raise CapsError(f"month_usd names an unknown outside family: {family!r}")
        if isinstance(usd, bool) or not isinstance(usd, int) or usd < 0:
            raise CapsError(f"the cap of {family} must be whole US dollars, 0 or more")
        if usd > FAMILY_MONTH_MAX_USD:
            raise CapsError(f"the cap of {family} is above USD {FAMILY_MONTH_MAX_USD} a month (CANONICAL-V3 row 10)")
        out[family] = usd * MICRO
    reserve = raw.get("reserve_usd", 0)
    if isinstance(reserve, bool) or not isinstance(reserve, int) or reserve < 0:
        raise CapsError("reserve_usd must be whole US dollars, 0 or more")
    if sum(out.values()) + reserve * MICRO > FOUNDING_MONTH_CAP_MICROUSD:
        raise CapsError(
            f"the family caps add up to more than the month's hard ceiling of USD {FOUNDING_MONTH_CAP_MICROUSD // MICRO}"
        )
    return FamilyCaps(month_microusd=out, source=source, reserve_microusd=reserve * MICRO)


def load_caps(path: str | Path | None = None) -> FamilyCaps:
    target = Path(path) if path is not None else DEFAULT_CAPS_PATH
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CapsError(f"no caps file at {target}") from None
    except ValueError:
        raise CapsError(f"{target} is not JSON") from None
    return parse_caps(raw, source=str(target))


@dataclass(frozen=True)
class RouteDecision:
    route: str
    tier_s_share_bp: int | None  # None = the schedule's own share
    reason: str


def decide_route(*, value_usd_micro: int, purpose: str, single_max_usd_micro: int) -> RouteDecision:
    """Which route an item takes. Fixed rules, no judgment."""
    if purpose not in PURPOSES:
        raise ValueError("purpose must be one of: " + ", ".join(PURPOSES))
    if isinstance(value_usd_micro, bool) or not isinstance(value_usd_micro, int) or value_usd_micro < 0:
        raise ValueError("value_usd_micro must be a whole number, 0 or more")
    if purpose == PURPOSE_DISPUTE:
        return RouteDecision(ROUTE_PANEL, BP, "a dispute is decided by a five tier S dispute panel")
    if purpose == PURPOSE_SEED:
        return RouteDecision(ROUTE_PANEL, None, "a seeded job is paid with Treasury money")
    if purpose == PURPOSE_AUDIT:
        return RouteDecision(ROUTE_SINGLE, None, "an audit is a sampled check")
    if value_usd_micro > single_max_usd_micro:
        return RouteDecision(ROUTE_PANEL, None, "the job's value is above the single-judge limit")
    return RouteDecision(ROUTE_SINGLE, None, "the job's value is within the single-judge limit")


@dataclass
class RoutedResult:
    item_id: str
    purpose: str
    route: str
    reason: str
    status: str
    why: str
    q_bp: int | None
    schedule_hash: str
    left_out_over_cap: tuple[str, ...]
    drawn_family: str | None = None
    drawn_tier: str | None = None
    drawn_mark_bp: int | None = None
    local_mark_bp: int | None = None
    escalated: bool = False
    attempts: list[Attempt] = field(default_factory=list)
    panel_result: ItemResult | None = None

    @property
    def cost_microusd(self) -> int:
        own = sum(attempt.cost_microusd for attempt in self.attempts)
        return own + (self.panel_result.cost_microusd if self.panel_result is not None else 0)

    @property
    def public(self) -> bool:
        """False when the item is not public data (or there is no service record): the record is redacted."""
        return self.panel_result is not None and bool(self.panel_result.public)

    def to_dict(self) -> dict[str, Any]:
        """The public record of how this item was judged (no raw replies of private items)."""
        redact = not self.public
        return {
            "item_id": self.item_id,
            "purpose": self.purpose,
            "route": self.route,
            "reason": self.reason,
            "status": self.status,
            "why": self.why,
            "q_bp": self.q_bp,
            "schedule_hash": self.schedule_hash,
            "left_out_over_cap": list(self.left_out_over_cap),
            "drawn_family": self.drawn_family,
            "drawn_tier": self.drawn_tier,
            "drawn_mark_bp": self.drawn_mark_bp,
            "local_mark_bp": self.local_mark_bp,
            "escalated": self.escalated,
            "cost_microusd": self.cost_microusd,
            "attempts": [attempt.to_dict(redact) for attempt in self.attempts],
            "panel": None if self.panel_result is None else self.panel_result.to_dict(),
        }

    @property
    def proof_sha256(self) -> str:
        """The hash a verdict names as its proof."""
        return canonical_sha256(self.to_dict())


class JudgeRouter:
    def __init__(
        self,
        service: JudgeService,
        caps: FamilyCaps,
        single_max_usd_micro: int,
        agree_bp: int = 2000,
    ) -> None:
        if not 0 <= agree_bp <= BP:
            raise ValueError("agree_bp must be between 0 and 10000")
        self._service = service
        self._caps = caps
        self._single_max = single_max_usd_micro
        self._agree_bp = agree_bp

    def over_cap(self) -> tuple[str, ...]:
        """Outside families that cannot take one more call inside their month's cap."""
        ledger = self._service.ledger
        one_call = ledger.caps.call_microusd
        out = []
        for family in self._service.schedule.draw_pool():
            if ledger.spent_family_month(family.family_id) + one_call > self._caps.cap(family.family_id):
                out.append(family.family_id)
        return tuple(out)

    def spend_report(self) -> dict[str, Any]:
        """Spend against cap for every outside family this month."""
        ledger = self._service.ledger
        lines = {}
        for family in self._service.schedule.draw_pool():
            spent = ledger.spent_family_month(family.family_id)
            lines[family.family_id] = {"spent_microusd": spent, "cap_microusd": self._caps.cap(family.family_id)}
        return {"families": lines, "month_microusd": ledger.spent_month(), "over_cap": list(self.over_cap())}

    def _from_panel(self, item: JudgeItem, purpose: str, decision: RouteDecision, left_out: tuple[str, ...], result: ItemResult, escalated: bool = False) -> RoutedResult:
        return RoutedResult(
            item_id=item.item_id,
            purpose=purpose,
            route=ROUTE_PANEL if not escalated else ROUTE_SINGLE,
            reason=decision.reason,
            status=result.status,
            why=result.why if not escalated else f"escalated-to-panel; {result.why}",
            q_bp=result.q_bp,
            schedule_hash=result.schedule_hash,
            left_out_over_cap=left_out,
            escalated=escalated,
            panel_result=result,
        )

    def judge(self, item: JudgeItem, pulse: DrandPulse, *, value_usd_micro: int, purpose: str = PURPOSE_DELIVERY,
              exclude: Iterable[str] = ()) -> RoutedResult:
        """Every route goes through the service (no item is ever judged by one outside family).

        The service runs the drand round check, the secret / personal-data / instruction prescans and
        the budget rules before any call, then the full outside panel (three or more families); v10: the
        local model never fills a seat (every vacancy waits for an outside judge). On the single route the local model is asked
        as an extra check only: its mark never sets q, a spread above agree_bp holds the item, and
        a local model that is down leaves the full panel's result standing. Too few outside
        families answering means the item waits; no mark is invented.
        """
        decision = decide_route(value_usd_micro=value_usd_micro, purpose=purpose, single_max_usd_micro=self._single_max)
        # v9 (audit V8 review M4): ONE job value. The value the route is chosen on is the value the service
        # sizes the panel and the day reserve on; a value-less item takes it, a different value is refused.
        bound = item.market_bound
        binding = getattr(item, "market_binding", None)
        if item.value_usd_micro is None:
            item = replace(item, value_usd_micro=value_usd_micro)
            if bound:
                object.__setattr__(item, "market_bound", True)  # v13: market_bound is not an init field
            if binding is not None:
                object.__setattr__(item, "market_binding", binding)  # FIX-AC1 H2: nor is the panel binding
        elif int(item.value_usd_micro) != int(value_usd_micro):
            raise ValueError("value_usd_micro differs from the item's own value: one job value is used")
        left_out = self.over_cap()
        if purpose == PURPOSE_DISPUTE and not item.dispute:
            if item.market_bound:
                # v12 (audit V11 review H2 / review H2): bound market metadata is never rewritten by a route
                raise ValueError("a market-bound item's dispute flag comes from the market record: refused")
            item = replace(item, dispute=True)  # a dispute takes the service's five tier S dispute panel
            # FIX-AC1 H2: not market-bound here, so it carries no panel binding (its result is never signed as one)
        # v13 (audit V12 review L1 / review M5 / review M5 / review M3): the caller's exclusions (the 615 run's
        # P0-dropped families and an item's own exclude list) are kept on the router path too
        result = self._service.judge(item, pulse, exclude=tuple(left_out) + tuple(sorted(set(exclude))))
        routed = self._from_panel(item, purpose, decision, left_out, result)
        routed.route = decision.route
        if decision.route == ROUTE_SINGLE:
            self._local_extra_check(routed, result)
        return routed

    def _local_extra_check(self, routed: RoutedResult, result: ItemResult) -> None:
        if not result.public:
            # v9 (audit V8 review M1, review INFO-2): the service already ran its own local check (25 points,
            # against the FINAL median) on a non-public item. Its disposition and why stand unchanged
            # (judged or held): no second local call, no second threshold, no second suffix; the mark is
            # only copied into the route record.
            asked = [a.mark_bp for a in result.local_attempts if a.outcome == "ok" and a.mark_bp is not None]
            routed.local_mark_bp = asked[-1] if asked else None
            return
        if result.status != STATUS_JUDGED or result.q_bp is None or result.prompt is None:
            return
        filled = [s.mark_bp for s in result.seats if s.source == "local" and s.mark_bp is not None]
        if filled:
            local_mark = filled[0]  # old records only: since v10 no route gives the local model a seat
        else:
            local_mark = self._service._ask_local(result.item_id, result.prompt, routed.attempts, lane=result.lane)
        routed.local_mark_bp = local_mark
        if local_mark is None:
            routed.why = f"{routed.why}; local-check-unavailable"
            return
        if abs(int(local_mark) - int(result.q_bp)) > self._agree_bp:
            routed.status, routed.q_bp = STATUS_QUEUED, None
            # the inner panel record is held too: no judged status and no mark anywhere in the record
            result.held_q_bp, result.q_bp, result.status = result.q_bp, None, STATUS_QUEUED
            result.why = f"held-for-review: local check differs from the panel; {result.why}"
            routed.why = f"held-for-review: local check differs from the panel; {routed.why}"
            return
        routed.why = f"{routed.why}; local-check-agrees"
