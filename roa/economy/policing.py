"""Validator policing, the penalty ladder P0-P4 and the three-stage appeal.

CANONICAL-V3 rows 7, 8, 9 (memory/r99/CANONICAL-V3.md):

    ladder   P0 Notice, P1 Void, P2 weight factor 0.5 for 14 days, P3 suspension 30
             days, P4 exclusion. NOTHING is seized on-chain. Role bonds (Demand
             Creator USD 50, Supplier USD 100, Verifier USD 1,000) are FROZEN while a
             sanction or an appeal runs and are returned afterwards; there is no
             forfeiture path in this code.
    authority before the Verifier bench and the Council are seated only P0/P1 can be
             decided. P2 needs the bench. P3 needs 3 Verifiers + Council 3-of-5; P4
             needs 5 Verifiers + Council 3-of-5. The owner never countersigns and the
             owner's key is refused as an endorser.
    appeals  1 Recompute (free, filed within 30 days; a recomputation of the published
             evidence); 2 Review (3 random Verifiers + 5 tier-S judges, FILED within 72
             hours of the notice, DECIDED in 7 days: CN-PN8); 3 Final (P3/P4 only, jury
             of 7, filed within 7 days of the Review's notice, decided in 14 days; no
             jury until 21 Operator clusters exist). "The notice" is the decision, or
             the outcome of the last stage heard. A stage not decided by its date is
             listed by overdue_appeals() for the monthly record; the credit stays in
             suspense meanwhile.
             An appeal is NEVER decided by the owner key.
             N20 (#6817): while fewer than 21 clusters exist, a P1 Review is decided by
             the majority of the blind panel of 5 tier-S judges inside 7 days; a P2 or
             heavier whose Review cannot be staffed WAITS (not applied, reason
             published: waiting()). bounty(): CN-VA10 20% of the voided credit, cap
             USD 500, after the appeal windows; flat USD 25 for a leaver [proposed].
             Paid ONCE per decision; the signed bounty record is kept in records().
             HOLD (an owner ruling): while a P2+ Review waits, the sanction is OFF (no weight
             cut), the member's earnings in question are HELD in reserve (not paid:
             held(day) -> the pipeline's EpochInputs.held), and the role bond stays
             frozen. When enough Verifiers are seated (set_bench) the case resumes
             automatically (resume_waiting, signed record, 7-day decision clock). Won
             (overturned): the held earnings are paid in full. Lost (upheld): the
             sanction applies to them (hold_release / held_payout).
             A P1 Review with Verifiers seated but fewer than 5 tier-S judges goes to
             the Verifiers (the judge panel is used when it is seated).

Under Null consensus the chain lets one validator set the weights and enforces nothing
else, so a penalty acts on the member's WEIGHT only (factor, suspension, exclusion).

The validator is policed too: check_operator() compares what the operator published with
what was set on chain and with an independent recomputation. The strongest action -
removing the operator's proxy - is an UNSIGNED instruction; this code never signs it.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Sequence

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58
from roa.common.merkle import merkle_root
from roa.economy import signed as S
from roa.economy.market import (
    INCIDENT_AUDIT_FAIL,
    INCIDENT_JUNK,
    INCIDENT_NON_DELIVERY,
    Incident,
    add_hours,
)
from roa.economy.params import BP, EconomyParams

PENALTY_SCHEMA = "roa.penalty/2"
ENDORSE_SCHEMA = "roa.penalty-endorsement/1"
APPEAL_SCHEMA = "roa.appeal/2"
REVIEW_SCHEMA = "roa.penalty-review/2"

SEVERITY_MINOR = "minor"
SEVERITY_MAJOR = "major"
SEVERITY_SEVERE = "severe"
# 0-based ladder index: minor enters at P0 (Notice), major at P1 (Void), severe at P2.
_ENTRY_STEP = {SEVERITY_MINOR: 0, SEVERITY_MAJOR: 1, SEVERITY_SEVERE: 2}

OFFENCE_NON_DELIVERY = "non-delivery"
OFFENCE_JUNK = "junk-delivery"
OFFENCE_AUDIT_FAIL = "audit-fail"
OFFENCE_LIVENESS = "liveness"
OFFENCE_SELF_DEALING = "self-dealing"
OFFENCE_RING = "ring-trading"
OFFENCE_JUDGE_STEERING = "judge-steering"
OFFENCE_FORGED_EVIDENCE = "forged-evidence"
OFFENCES: dict[str, str] = {
    OFFENCE_NON_DELIVERY: SEVERITY_MINOR,
    OFFENCE_JUNK: SEVERITY_MINOR,
    OFFENCE_AUDIT_FAIL: SEVERITY_MINOR,
    OFFENCE_LIVENESS: SEVERITY_MINOR,
    OFFENCE_SELF_DEALING: SEVERITY_MAJOR,
    OFFENCE_RING: SEVERITY_MAJOR,
    OFFENCE_JUDGE_STEERING: SEVERITY_MAJOR,
    OFFENCE_FORGED_EVIDENCE: SEVERITY_SEVERE,
}
INCIDENT_OFFENCE = {
    INCIDENT_NON_DELIVERY: OFFENCE_NON_DELIVERY,
    INCIDENT_JUNK: OFFENCE_JUNK,
    INCIDENT_AUDIT_FAIL: OFFENCE_AUDIT_FAIL,
}

# Endorsements needed, by ladder index (CANONICAL-V3 row 8).
P2, P3, P4 = 2, 3, 4
VERIFIERS_NEEDED = {P2: 1, P3: 3, P4: 5}
COUNCIL_NEEDED = {P3: 3, P4: 3}
COUNCIL_SIZE = 5

STATUS_PROPOSED = "proposed"  # P2-P4 waiting for endorsements; no effect yet
STATUS_IN_FORCE = "in-force"
STATUS_UNDER_APPEAL = "under-appeal"
STATUS_UPHELD = "upheld"
STATUS_OVERTURNED = "overturned"
STATUS_WAITING = "waiting"  # N20: a P2 or heavier whose Review cannot be staffed; not applied meanwhile

# N20 (an owner ruling; CN-PN8, Law 9.2, Constitution 13.7): while the roll holds fewer than 21
# clusters a P1 appeal at stage 2 is decided by the majority of the blind panel of 5 tier-S
# judges, inside 7 days. A P2 or heavier waits, with its reason published, until its Review
# can be staffed.
ROUTE_REVIEWERS = "reviewers"
ROUTE_JUDGE_PANEL = "judge-panel"
# CN-VA10 bounty: 20% of the credit a successful challenge voids or recovers, at most USD 500 a
# case, paid after the appeal window closes; the other 80% goes to the Treasury.
BOUNTY_BP = 2000
BOUNTY_CAP_USD_MICRO = 500 * 10**6
# N20 fix 5 [proposed, N20.md; not yet in a CN row]: an upheld P1 or P2 where nothing can be
# recovered because the offender has left pays a flat USD 25 from the judge-fee surplus.
BOUNTY_FLAT_LEAVER_USD_MICRO = 25 * 10**6
BOUNTY_SCHEMA = "roa.verifier-bounty/1"
RESUME_SCHEMA = "roa.review-resume/1"  # an owner ruling: a waiting Review resumed once the bench is seated
HOLD_RELEASE_SCHEMA = "roa.hold-release/1"  # an owner ruling: what happens to the held earnings
HOLD_PAY_IN_FULL = "pay-in-full"  # the member won: the held earnings are paid in full
HOLD_SANCTION = "sanction-applies"  # the member lost: the sanction applies to the held earnings
# GFIX2 (review GF-02/GF-03, review GF-05; an owner ruling option A): the signed start of a hold (the
# pipeline's held list is built from these records, never from an operator file) and the signed
# payout of a decided hold. The payout unit is the SAME ALPHA that was held (alpha units, 10**9
# = 1 alpha), never a USD value re-priced on the payout day.
HOLD_START_SCHEMA = "roa.hold-start/1"
HOLD_PAYOUT_SCHEMA = "roa.hold-payout/1"
HOLD_UNIT = "alpha-units"
ALPHA_UNITS = 10**9
# GFIX3 (GF2-01, an owner ruling): the reserve a held day sits in (the same text as
# pipeline.HELD_ON_TREASURY / pipeline.HELD_OWED). "owed-reserve" = the held share went to the
# burn UID (no Treasury UID yet) and the Treasury REPAYS it from its own alpha on a win.
RESERVE_TREASURY = "treasury-uid"
RESERVE_OWED = "owed-reserve"
# GFIX3 (an owner ruling, review GF2-05/GF2-08, review GF2-07): the signed Final window of a P3/P4 hold
# kept after an upheld Review. Events: window-open, paused (no jury can form), resumed, filed.
HOLD_FINAL_SCHEMA = "roa.hold-final/1"
FINAL_OPEN = "window-open"
FINAL_PAUSED = "paused"
FINAL_RESUMED = "resumed"
FINAL_FILED = "filed"
_UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

OUTCOME_UPHOLD = "uphold"
OUTCOME_OVERTURN = "overturn"

STAGE_RECOMPUTE = "recompute"
STAGE_REVIEW = "review"
STAGE_FINAL = "final"
STAGES = (STAGE_RECOMPUTE, STAGE_REVIEW, STAGE_FINAL)


class PolicingError(RoaError):
    """A penalty record was refused. Nothing was changed."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise PolicingError(message)


def _day(value: str) -> _dt.date:
    try:
        return _dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise PolicingError("days are written YYYY-MM-DD") from None


def _add_days(day: str, days: int) -> str:
    return (_day(day) + _dt.timedelta(days=days)).isoformat()


def _utc_dt(value: Any) -> _dt.datetime:
    try:
        return _dt.datetime.strptime(value, _UTC_FORMAT)
    except (TypeError, ValueError):
        raise PolicingError("times are written YYYY-MM-DDTHH:MM:SSZ") from None


def _seconds_between(earlier: str, later: str) -> int:
    return max(0, int((_utc_dt(later) - _utc_dt(earlier)).total_seconds()))


def _plus_seconds(utc: str, seconds: int) -> str:
    return (_utc_dt(utc) + _dt.timedelta(seconds=seconds)).strftime(_UTC_FORMAT)


@dataclass(frozen=True)
class Decision:
    decision_id: str
    member: str
    offence: str
    severity: str
    step: int  # 0-based rung: 0 = P0 ... 4 = P4
    weight_factor_bp: int
    start_day: str
    end_day: str | None  # the first day the cut no longer applies; None = no end
    evidence_sha256: str
    job_ids: tuple[str, ...]
    decided_utc: str
    appeal_until_utc: str  # last moment for the stage-1 (Recompute) appeal
    sha256: str  # the hash of the signed decision record
    status: str = STATUS_IN_FORCE
    stage: str | None = None  # the appeal stage last filed
    endorsers: tuple[str, ...] = ()
    notice_utc: str = ""  # the notice the next appeal stage counts from ("" = decided_utc)
    decide_by_utc: str | None = None  # the date a filed Review/Final stage must be decided by
    review_route: str | None = None  # N20: reviewers or judge-panel (stage 2 only)
    wait_reason: str | None = None  # N20: why a stage-2 appeal waits (status waiting)
    # an owner ruling HOLD: UTC time the Review began to wait. While set (waiting, then the resumed
    # Review) the sanction is off, the earnings are held and the bond is frozen.
    held_since: str | None = None
    # GFIX3 (an owner ruling): the 7-day Final filing clock of a P3/P4 kept held after an upheld Review is
    # PAUSED while no jury can form (the member stays held and the bond stays frozen); the paused
    # time is added to the window when a jury can form again.
    final_paused_since: str | None = None
    final_paused_seconds: int = 0

    @property
    def notice(self) -> str:
        return self.notice_utc or self.decided_utc

    @property
    def name(self) -> str:
        return f"P{self.step}"

    def active_on(self, day: str) -> bool:
        if self.status in (STATUS_OVERTURNED, STATUS_PROPOSED, STATUS_WAITING) or day < self.start_day:
            return False
        if self.held_since is not None:
            return False  # an owner ruling: sanction off while the held Review is undecided
        return self.end_day is None or day < self.end_day

    def bond_frozen_on(self, day: str) -> bool:
        """The role bond is frozen (never seized) while the sanction or an appeal runs."""
        if self.held_since is not None:
            return True  # GFIX3 (review GF2-02): frozen for the whole hold, the P3/P4 Final window included
        return self.status in (STATUS_UNDER_APPEAL, STATUS_WAITING) or (self.step >= P2 and self.active_on(day))

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "member": self.member,
            "offence": self.offence,
            "severity": self.severity,
            "step": self.step,
            "name": self.name,
            "weight_factor_bp": self.weight_factor_bp,
            "start_day": self.start_day,
            "end_day": self.end_day,
            "evidence_sha256": self.evidence_sha256,
            "job_ids": list(self.job_ids),
            "decided_utc": self.decided_utc,
            "appeal_until_utc": self.appeal_until_utc,
            "sha256": self.sha256,
            "status": self.status,
            "stage": self.stage,
            "endorsers": list(self.endorsers),
            "notice_utc": self.notice,
            "decide_by_utc": self.decide_by_utc,
            "review_route": self.review_route,
            "wait_reason": self.wait_reason,
            **({"held_since": self.held_since} if self.held_since is not None else {}),
            **({"final_paused_since": self.final_paused_since} if self.final_paused_since is not None else {}),
            **({"final_paused_seconds": self.final_paused_seconds} if self.final_paused_seconds else {}),
            "bond_seized": False,
        }


class PenaltyBook:
    """The list of penalty decisions and what follows from them."""

    def __init__(
        self,
        netuid: int,
        params: EconomyParams,
        desk: Any,
        owner_address: str,
        clock: Callable[[], str],
        key_type_of: Callable[[str], str | None],
        verifiers: Sequence[str] = (),
        council: Sequence[str] = (),
        tier_s_judges: Sequence[str] = (),
        clusters: int = 0,
        bench_key_type: str = "sr25519",
        network: str | None = None,
    ) -> None:
        """desk signs decisions (the validator's record key). owner_address is the owner's
        key: it is REFUSED as an endorser, reviewer or juror (CANONICAL-V3 rows 8-9).
        verifiers / council / tier_s_judges are the seated bench (empty before seating:
        then only P0/P1 can be decided). clusters is the number of Operator clusters."""
        _need(is_valid_ss58(owner_address), "the owner address is not a valid address")
        _need(owner_address != str(desk.ss58_address), "the validator cannot be the owner key")
        _check_bench(owner_address, str(desk.ss58_address), verifiers, council, tier_s_judges)
        self._netuid = netuid
        self._params = params
        self._desk = desk
        self._owner = owner_address
        self._clock = clock
        self._key_type_of = key_type_of
        self._verifiers = tuple(sorted(set(verifiers)))
        self._council = tuple(sorted(set(council)))
        self._judges = tuple(sorted(set(tier_s_judges)))
        self._clusters = clusters
        self._bench_key_type = bench_key_type
        # G10 (externals G8 review G-01, review): on "finney" a hold payout must be BOUND to the
        # published evidence hashes and the chain's row read (pay_hold(published_sha256_by_day=,
        # row_reader=)); caller-typed row amounts are refused there.
        self._network = network
        self._decisions: dict[str, Decision] = {}
        self._records: list[dict[str, Any]] = []
        self._endorse: dict[str, dict[str, set[str]]] = {}
        self._bounties: dict[str, dict[str, Any]] = {}  # decision_id -> the bounty record (paid once)
        self._holds: dict[str, dict[str, Any]] = {}  # decision_id -> the hold-release record (an owner ruling)
        self._hold_payouts: dict[str, dict[str, Any]] = {}  # decision_id -> the signed payout (paid ONCE)
        # GFIX2 review GF-07: a book built with a full bench resumes its waiting cases at once
        self.resume_waiting()

    def restore(self, decisions: Iterable[Decision], records: Sequence[Any] = ()) -> list[Decision]:
        """GFIX2 review GF-07: put back the decisions of a book rebuilt after a restart (from the
        published records; persistence itself is outside this module, NOT-SHOWN). Waiting cases
        are resumed at once when the bench is already seated. Returns the resumed cases.

        GFIX3 (review GF2-03): records = the book's PUBLISHED signed records (the same list
        penalty-records.json carries). The hold releases, the hold payouts and the bounties are
        rebuilt from them, so after a restart a decided hold can still be paid, a hold is never
        paid twice (paid once per decision across restarts) and a lapsed hold never gets a
        second release. A hold/payout/bounty record not signed by this book's record key is
        refused."""
        _need(not self._records and not self._decisions, "restore a fresh book only (once)")
        desk = str(self._desk.ss58_address)
        kept: list[dict[str, Any]] = []
        for item in records:
            try:
                signed = S.parse(item)
            except S.SignedError as exc:
                raise PolicingError(f"a published record is malformed: {exc}") from None
            record = signed.record()
            schema = record.get("schema") if signed.domain == S.DOMAIN_PENALTY else None
            if schema in (HOLD_START_SCHEMA, HOLD_RELEASE_SCHEMA, HOLD_PAYOUT_SCHEMA, BOUNTY_SCHEMA, HOLD_FINAL_SCHEMA, RESUME_SCHEMA):
                _need(signed.signer == desk and S.verify(signed, "sr25519"), "a hold, payout or bounty record is not signed by this book's record key")
                _need(record.get("netuid") == self._netuid, "a published record is for another subnet")
                decision_id = record.get("decision_id")
                _need(isinstance(decision_id, str) and bool(decision_id), "a published record names its decision")
                if schema == HOLD_RELEASE_SCHEMA:
                    _need(decision_id not in self._holds, "a hold is released twice in the published records")
                    self._holds[decision_id] = {k: v for k, v in record.items()}
                elif schema == HOLD_PAYOUT_SCHEMA:
                    _need(decision_id not in self._hold_payouts, "a hold is paid twice in the published records")
                    self._hold_payouts[decision_id] = {k: v for k, v in record.items()}
                elif schema == BOUNTY_SCHEMA:
                    _need(decision_id not in self._bounties, "a bounty is paid twice in the published records")
                    self._bounties[decision_id] = {name: record.get(name) for name in
                                                   ("schema", "decision_id", "basis", "bounty_usd_micro", "treasury_usd_micro")}
            kept.append(signed.to_dict())
        for decision in decisions:
            _need(isinstance(decision, Decision), "restore takes Decision objects")
            _need(decision.decision_id not in self._decisions, "a decision is restored twice")
            if decision.held_since is not None and decision.decision_id in self._holds:
                decision = replace(decision, held_since=None, final_paused_since=None)  # released already
            self._decisions[decision.decision_id] = decision
            self._endorse.setdefault(decision.decision_id, {"verifier": set(), "council": set()})
        self._records.extend(kept)
        return self.resume_waiting()

    # ------------------------------------------------------------------ the bench

    def set_bench(
        self,
        *,
        verifiers: Sequence[str] | None = None,
        council: Sequence[str] | None = None,
        tier_s_judges: Sequence[str] | None = None,
        clusters: int | None = None,
    ) -> list[Decision]:
        """Seat a new bench (same checks as at construction). #6836: every waiting Review is
        resumed automatically once enough Verifiers are seated. Returns the resumed cases."""
        new_v = self._verifiers if verifiers is None else tuple(sorted(set(verifiers)))
        new_c = self._council if council is None else tuple(sorted(set(council)))
        new_j = self._judges if tier_s_judges is None else tuple(sorted(set(tier_s_judges)))
        _check_bench(self._owner, str(self._desk.ss58_address), new_v, new_c, new_j)
        if clusters is not None:
            _need(isinstance(clusters, int) and not isinstance(clusters, bool) and clusters >= 0, "clusters is a whole number")
            self._clusters = clusters
        self._verifiers, self._council, self._judges = new_v, new_c, new_j
        return self.resume_waiting()

    def resume_waiting(self) -> list[Decision]:
        """#6836: move every waiting Review to the Verifiers once review_verifiers are seated.
        Signed by the record key; the 7-day decision clock starts now; the hold stays until the
        outcome."""
        self.release_lapsed_holds()
        if len(self._verifiers) < self._params.review_verifiers:
            return []
        now = self._clock()
        out = []
        for decision in sorted(self._decisions.values(), key=lambda item: item.decision_id):
            if decision.status != STATUS_WAITING:
                continue
            decide_by = add_hours(now, 24 * self._params.review_decide_days)
            record = {
                "schema": RESUME_SCHEMA,
                "netuid": self._netuid,
                "decision_id": decision.decision_id,
                "route": ROUTE_REVIEWERS,
                "verifiers_seated": len(self._verifiers),
                "resumed_utc": now,
                "decide_by_utc": decide_by,
            }
            signed = S.seal(record, S.DOMAIN_PENALTY, self._desk)
            updated = replace(decision, status=STATUS_UNDER_APPEAL, review_route=ROUTE_REVIEWERS, decide_by_utc=decide_by, wait_reason=None)
            self._decisions[decision.decision_id] = updated
            self._records.append(signed.to_dict())
            out.append(updated)
        return out

    # ------------------------------------------------------------------ reading

    @property
    def bench_seated(self) -> bool:
        return len(self._verifiers) >= 1 and len(self._council) >= 3

    def max_step(self) -> int:
        """Highest rung that may be decided now (0-based)."""
        if not self.bench_seated:
            return 1  # before bench + Council: only P0/P1
        return len(self._params.ladder) - 1

    def decisions(self) -> list[Decision]:
        return list(self._decisions.values())

    def get(self, decision_id: str) -> Decision:
        _need(decision_id in self._decisions, "unknown decision")
        return self._decisions[decision_id]

    def overdue_appeals(self, now_utc: str) -> list[str]:
        """Decisions whose filed Review or Final stage passed its decision date undecided
        (CN-PN8: 7 days; CN-PN9: 14 days). Published in the monthly record."""
        return sorted(
            d.decision_id
            for d in self._decisions.values()
            if d.status == STATUS_UNDER_APPEAL and d.decide_by_utc is not None and now_utc > d.decide_by_utc
        )

    def records(self) -> list[dict[str, Any]]:
        """Every signed record (decisions, endorsements, appeals, reviews), in order. Public.

        GFIX3 (review GF2-07): a lapsed Final window is released before the export, so the
        published penalty-records.json never shows a lapsed hold as open."""
        self.release_lapsed_holds()
        return [dict(item) for item in self._records]

    def standing(self, day: str) -> dict[str, int]:
        """Weight factor in basis points for every member under a weight cut on this day.

        G9 (review G-02): a lapsed P3/P4 Final window is released first (as held() and records()
        do), so standing() read before records() on the first day after the deadline shows the
        sanction, never "no cut and not held"."""
        self.release_lapsed_holds()
        out: dict[str, int] = {}
        for decision in self._decisions.values():
            if decision.active_on(day) and decision.weight_factor_bp < BP:
                out[decision.member] = min(out.get(decision.member, BP), decision.weight_factor_bp)
        return dict(sorted(out.items()))

    def held(self, day: str) -> dict[str, str]:
        """#6836: member -> decision id for every member whose earnings are held in reserve on
        this day (a P2+ Review waiting, or resumed and not yet decided). The pipeline holds
        these members' shares (EpochInputs.held): not paid, not burned."""
        self.release_lapsed_holds()
        out: dict[str, str] = {}
        for decision in sorted(self._decisions.values(), key=lambda item: item.decision_id):
            if decision.held_since is not None and decision.held_since[:10] <= day:
                out.setdefault(decision.member, decision.decision_id)
        return dict(sorted(out.items()))

    def held_all(self, day: str) -> dict[str, tuple[str, ...]]:
        """GFIX3 (review GF2-04): member -> EVERY decision id holding the member on this day (a
        member can have a second hold). held(day) gives the earliest one."""
        self.release_lapsed_holds()
        out: dict[str, list[str]] = {}
        for decision in sorted(self._decisions.values(), key=lambda item: item.decision_id):
            if decision.held_since is not None and decision.held_since[:10] <= day:
                out.setdefault(decision.member, []).append(decision.decision_id)
        return {member: tuple(ids) for member, ids in sorted(out.items())}

    def _jury_can_form(self) -> bool:
        """#6866: a Final jury can form when the roll holds jury_min_clusters Operator clusters and
        jury_size Verifiers are seated."""
        return self._clusters >= self._params.jury_min_clusters and len(self._verifiers) >= self._params.jury_size

    def _final_deadline(self, decision: Decision) -> str:
        """The last moment of the Final filing window: the notice + final_file_days, plus every
        span the clock was paused because no jury could form (#6866)."""
        paused = decision.final_paused_seconds
        if decision.final_paused_since is not None:
            paused += _seconds_between(decision.final_paused_since, self._clock())
        return _plus_seconds(add_hours(decision.notice, 24 * self._params.final_file_days), paused)

    def _final_record(self, decision: Decision, event: str, now: str, **extra: Any) -> None:
        record = {"schema": HOLD_FINAL_SCHEMA, "netuid": self._netuid, "decision_id": decision.decision_id,
                  "member": decision.member, "event": event, "at_utc": now, **extra}
        self._records.append(S.seal(record, S.DOMAIN_PENALTY, self._desk).to_dict())

    def hold_release(self, decision_id: str) -> dict[str, Any]:
        """#6836: the signed record of what happens to a decided hold's earnings."""
        _need(decision_id in self._holds, "this decision has no decided hold")
        return dict(self._holds[decision_id])

    def frozen_bonds(self, day: str) -> list[str]:
        """Members whose role bond is frozen on this day. Bonds are never seized.
        G9 (review G-02): lapsed holds are released first, like standing()."""
        self.release_lapsed_holds()
        return sorted({d.member for d in self._decisions.values() if d.bond_frozen_on(day)})

    def voided_jobs(self) -> list[str]:
        """Jobs whose credit is voided by an in-force P1 or higher decision."""
        out: set[str] = set()
        for decision in self._decisions.values():
            if decision.step >= 1 and decision.status not in (STATUS_OVERTURNED, STATUS_PROPOSED):
                out.update(decision.job_ids)
        return sorted(out)

    def decisions_root(self) -> str:
        """Merkle root over the hashes of all decisions (for the monthly record)."""
        leaves = [bytes.fromhex(decision.sha256) for decision in self._decisions.values()]
        return merkle_root(leaves).hex() if leaves else "0" * 64

    def summary(self, start_day: str, end_day: str) -> dict[str, Any]:
        """Counts for decisions made on start_day <= day < end_day."""
        by_step: dict[str, int] = {}
        by_offence: dict[str, int] = {}
        overturned = 0
        for decision in self._decisions.values():
            if not start_day <= decision.decided_utc[:10] < end_day:
                continue
            by_step[decision.name] = by_step.get(decision.name, 0) + 1
            by_offence[decision.offence] = by_offence.get(decision.offence, 0) + 1
            overturned += decision.status == STATUS_OVERTURNED
        return {
            "decisions": sum(by_step.values()),
            "by_step": dict(sorted(by_step.items())),
            "by_offence": dict(sorted(by_offence.items())),
            "overturned": overturned,
            "bonds_seized": 0,
        }

    # ------------------------------------------------------------------ deciding

    def _prior_count(self, member: str, day: str) -> int:
        earliest = _add_days(day, -self._params.penalty_lookback_days)
        return sum(
            1
            for decision in self._decisions.values()
            if decision.member == member
            and decision.status not in (STATUS_OVERTURNED, STATUS_PROPOSED)
            and earliest <= decision.start_day <= day
        )

    def decide(
        self,
        member: str,
        offence: str,
        evidence_sha256: str,
        day: str,
        job_ids: Sequence[str] = (),
    ) -> Decision:
        """Enter a penalty decision. Signed by the validator's record key.

        P0/P1 take effect at once. P2 and above are PROPOSED and take effect only when the
        bench (and for P3/P4 the Council) has endorsed them; before the bench is seated
        the step is capped at P1."""
        _need(is_valid_ss58(member), "the member is not a valid address")
        _need(member != self._owner, "the owner key is not a member")
        _need(offence in OFFENCES, "unknown offence")
        _need(is_sha256_hex(evidence_sha256), "a decision names the hash of its evidence")
        _day(day)
        severity = OFFENCES[offence]
        ladder = self._params.ladder
        step = min(len(ladder) - 1, _ENTRY_STEP[severity] + self._prior_count(member, day), self.max_step())
        rung = ladder[step]
        now = self._clock()
        decision_id = f"P-{len(self._decisions) + 1:06d}"
        record = {
            "schema": PENALTY_SCHEMA,
            "netuid": self._netuid,
            "decision_id": decision_id,
            "validator": str(self._desk.ss58_address),
            "member": member,
            "offence": offence,
            "severity": severity,
            "step": step,
            "weight_factor_bp": rung.weight_factor_bp,
            "start_day": day,
            "end_day": None if rung.days == 0 else _add_days(day, rung.days),
            "evidence_sha256": evidence_sha256,
            "job_ids": sorted(set(job_ids)),
            "decided_utc": now,
            "appeal_until_utc": add_hours(now, 24 * self._params.recompute_appeal_days),
        }
        signed = S.seal(record, S.DOMAIN_PENALTY, self._desk)
        decision = Decision(
            decision_id=decision_id,
            member=member,
            offence=offence,
            severity=severity,
            step=step,
            weight_factor_bp=rung.weight_factor_bp,
            start_day=day,
            end_day=record["end_day"],
            evidence_sha256=evidence_sha256,
            job_ids=tuple(record["job_ids"]),
            decided_utc=now,
            appeal_until_utc=record["appeal_until_utc"],
            sha256=signed.payload_sha256,
            status=STATUS_PROPOSED if step >= P2 else STATUS_IN_FORCE,
        )
        self._decisions[decision_id] = decision
        self._endorse[decision_id] = {"verifier": set(), "council": set()}
        self._records.append(signed.to_dict())
        return decision

    def endorse(self, data: Any) -> Decision:
        """A Verifier's or Council member's signed endorsement of a proposed P2-P4."""
        signed = self._parse(data, S.DOMAIN_PENALTY)
        record = signed.record()
        _need(set(record) == {"schema", "netuid", "decision_id", "role", "endorse_utc"}, "an endorsement holds: schema, netuid, decision_id, role, endorse_utc")
        _need(record["schema"] == ENDORSE_SCHEMA and record["netuid"] == self._netuid, "this endorsement is for another book")
        _need(signed.signer != self._owner, "the owner key never countersigns a penalty")
        role = record["role"]
        seats = {"verifier": self._verifiers, "council": self._council}
        _need(role in seats and signed.signer in seats[role], "the signer does not hold that seat")
        _need(S.verify(signed, self._bench_key_type), "the signature does not hold")
        decision = self.get(record["decision_id"])
        _need(decision.status == STATUS_PROPOSED, "this decision is not waiting for endorsements")
        self._endorse[decision.decision_id][role].add(signed.signer)
        self._records.append(signed.to_dict())
        got = self._endorse[decision.decision_id]
        ok = len(got["verifier"]) >= VERIFIERS_NEEDED[decision.step] and len(got["council"]) >= COUNCIL_NEEDED.get(decision.step, 0)
        endorsers = tuple(sorted(got["verifier"] | got["council"]))
        updated = replace(decision, endorsers=endorsers, status=STATUS_IN_FORCE if ok else STATUS_PROPOSED)
        self._decisions[decision.decision_id] = updated
        return updated

    def decide_incidents(self, incidents: Iterable[Incident], day: str) -> list[Decision]:
        """One decision per member and offence for the marketplace's incidents of a day."""
        grouped: dict[tuple[str, str], list[Incident]] = {}
        for incident in incidents:
            if incident.utc[:10] != day or incident.kind not in INCIDENT_OFFENCE:
                continue
            grouped.setdefault((incident.member, INCIDENT_OFFENCE[incident.kind]), []).append(incident)
        out = []
        for (member, offence), items in sorted(grouped.items()):
            evidence = hash_canonical([item.to_dict() for item in items])
            out.append(self.decide(member, offence, evidence, day, job_ids=[item.job_id for item in items]))
        return out

    # ------------------------------------------------------------------ appeal and review

    def _parse(self, data: Any, domain: str) -> S.Signed:
        try:
            signed = S.parse(data)
        except S.SignedError as exc:
            raise PolicingError(str(exc)) from None
        _need(signed.domain == domain, "this record is of another kind")
        return signed

    def appeal(self, data: Any) -> None:
        """A member's signed appeal, naming its stage (recompute, review or final)."""
        signed = self._parse(data, S.DOMAIN_APPEAL)
        record = signed.record()
        _need(
            set(record) == {"schema", "netuid", "decision_id", "member", "stage", "grounds_sha256", "appeal_utc"},
            "an appeal holds exactly: schema, netuid, decision_id, member, stage, grounds_sha256, appeal_utc",
        )
        _need(record["schema"] == APPEAL_SCHEMA and record["netuid"] == self._netuid, "this appeal is for another book")
        decision = self.get(record["decision_id"])
        _need(record["member"] == decision.member == signed.signer, "only the penalised member may appeal")
        key_type = self._key_type_of(signed.signer)
        _need(key_type is not None and S.verify(signed, key_type), "the signature does not hold")
        _need(is_sha256_hex(record["grounds_sha256"]), "an appeal names the hash of its grounds")
        stage = record["stage"]
        _need(stage in STAGES, "the stage is recompute, review or final")
        now = self._clock()
        route = None
        if stage == STAGE_RECOMPUTE:
            _need(decision.status == STATUS_IN_FORCE and decision.stage is None, "this decision is not open to appeal")
            _need(now <= decision.appeal_until_utc, "the appeal window has closed")
        elif stage == STAGE_REVIEW:
            _need(decision.stage in (None, STAGE_RECOMPUTE) and decision.status in (STATUS_IN_FORCE, STATUS_UPHELD), "this decision is not open to a review")
            # CN-PN8: filed within 72 hours of the notice (the decision, or a Recompute's outcome)
            limit = add_hours(decision.notice, self._params.review_file_hours)
            _need(now <= limit, "the review window has closed")
            decide_by = add_hours(now, 24 * self._params.review_decide_days)
            small_roll = self._clusters < self._params.jury_min_clusters
            if decision.step == 1 and small_roll and len(self._judges) >= self._params.review_tier_s_judges:
                route = ROUTE_JUDGE_PANEL
            elif len(self._verifiers) >= self._params.review_verifiers:
                route = ROUTE_REVIEWERS  # also a P1 when the judge panel is not seated (regression fix)
            elif decision.step >= P2:
                seated = f"{len(self._verifiers)} of {self._params.review_verifiers} Verifiers"
                reason = (f"N20: the Review cannot be staffed ({seated}); the sanction is off, the earnings in question "
                          "are held in reserve and the bond stays frozen until the Review is decided (#6836). The days "
                          "between the decision and this filing were cut and are not held or restored (as for any appeal)")
                self._decisions[decision.decision_id] = replace(
                    decision, status=STATUS_WAITING, stage=stage, decide_by_utc=None, review_route=None, wait_reason=reason,
                    held_since=now,
                )
                self._records.append(signed.to_dict())
                # GFIX2 (review GF-05, review GF-02): the signed start of the hold; the day's held list is
                # built from these records (held_from_records), never typed by the operator
                start = {"schema": HOLD_START_SCHEMA, "netuid": self._netuid, "decision_id": decision.decision_id,
                         "member": decision.member, "step": decision.step, "held_since": now}
                self._records.append(S.seal(start, S.DOMAIN_PENALTY, self._desk).to_dict())
                return
            elif decision.step == 1 and small_roll:
                _need(False, "N20: the blind judge panel for a P1 appeal is not seated")
            else:
                _need(False, "no Review bench is seated yet")
        else:
            _need(decision.step >= P3, "a Final appeal is open for P3/P4 only")
            _need(decision.stage == STAGE_REVIEW and decision.status == STATUS_UPHELD, "a Final appeal follows an upheld Review")
            _need(self._clusters >= self._params.jury_min_clusters, f"no jury until {self._params.jury_min_clusters} Operator clusters exist")
            _need(now <= self._final_deadline(decision), "the final-appeal window has closed")  # GFIX3: paused time added (an owner ruling)
            decide_by = add_hours(now, 24 * self._params.final_decide_days)
        if stage == STAGE_RECOMPUTE:
            decide_by = None  # stage 1: fixed in the next row; no separate clock
        self._decisions[decision.decision_id] = replace(
            decision, status=STATUS_UNDER_APPEAL, stage=stage, decide_by_utc=decide_by, review_route=route, wait_reason=None
        )
        self._records.append(signed.to_dict())
        if stage == STAGE_FINAL and decision.held_since is not None:
            # GFIX3: the records show the Final was filed, so the daily run keeps the member held
            self._final_record(decision, FINAL_FILED, now)

    def waiting(self) -> list[dict[str, Any]]:
        """N20: cases that wait for a Review to be staffed, with the published reason."""
        return [
            {"decision_id": d.decision_id, "step": d.name, "reason": d.wait_reason, "since_utc": d.held_since}
            for d in sorted(self._decisions.values(), key=lambda item: item.decision_id)
            if d.status == STATUS_WAITING
        ]

    def bounty(self, decision_id: str, voided_credit_usd_micro: int, offender_left: bool) -> dict[str, Any]:
        """N20 / CN-VA10: the Verifier bounty of a decision that stands, once every appeal window
        has closed. 20% of the voided or recovered credit, at most USD 500; the other 80% goes to
        the Treasury. An upheld P1 or P2 with nothing recoverable because the offender has left
        pays the flat USD 25 [proposed] and no more (owner answer #6826 item 3). Every bounty is
        paid only after the LATER of the 30-day Recompute window and the 72 h Review window."""
        whole = isinstance(voided_credit_usd_micro, int) and not isinstance(voided_credit_usd_micro, bool)
        _need(whole and voided_credit_usd_micro >= 0, "the voided credit is a whole number, 0 or more")
        _need(isinstance(offender_left, bool), "offender_left is true or false")
        decision = self.get(decision_id)
        _need(decision_id not in self._bounties, "the bounty of this decision is already paid (once per decision)")
        _need(decision.status in (STATUS_IN_FORCE, STATUS_UPHELD) and decision.step >= 1, "no bounty: the decision does not stand as a void or heavier")
        now = self._clock()
        closes = max(decision.appeal_until_utc, add_hours(decision.notice, self._params.review_file_hours))
        if decision.step >= P3 and decision.stage == STAGE_REVIEW and decision.status == STATUS_UPHELD:
            # a P3/P4 upheld at Review can still go to a Final appeal: wait for that window too
            closes = max(closes, self._final_deadline(decision))  # GFIX3: a paused window (an owner ruling) is not closed
        _need(now > closes, "no bounty before the appeal window closes")
        if voided_credit_usd_micro > 0:
            bounty = min(voided_credit_usd_micro * BOUNTY_BP // BP, BOUNTY_CAP_USD_MICRO)
            treasury = voided_credit_usd_micro - bounty
            basis = "voided-credit"
        elif offender_left and decision.step in (1, P2):
            bounty, treasury, basis = BOUNTY_FLAT_LEAVER_USD_MICRO, 0, "flat-leaver"
        else:
            bounty, treasury, basis = 0, 0, "nothing-voided"
        if bounty == 0 and treasury == 0:
            # GFIX2 review GF-04: a call that pays nothing does not use up the decision's one bounty
            # (the voided credit may not be known yet); nothing is signed or stored
            return {"schema": BOUNTY_SCHEMA, "decision_id": decision_id, "basis": basis, "bounty_usd_micro": 0,
                    "treasury_usd_micro": 0, "recorded": False}
        result = {
            "schema": BOUNTY_SCHEMA,
            "decision_id": decision_id,
            "basis": basis,
            "bounty_usd_micro": bounty,
            "treasury_usd_micro": treasury,
        }
        signed = S.seal({**result, "netuid": self._netuid, "voided_credit_usd_micro": voided_credit_usd_micro,
                         "offender_left": offender_left, "paid_utc": now}, S.DOMAIN_PENALTY, self._desk)
        self._bounties[decision_id] = dict(result)
        self._records.append(signed.to_dict())
        return dict(result)

    def bounties(self) -> list[dict[str, Any]]:
        """Every bounty paid, one per decision (for the monthly record)."""
        return [dict(self._bounties[key]) for key in sorted(self._bounties)]

    def review(self, data: Any) -> Decision:
        """Decide the stage under appeal. NEVER by the owner key.

        recompute  one record by the validator's desk (it reran the published evidence)
        review     signed votes of 3 distinct seated Verifiers / tier-S judges; majority
        final      signed votes of a jury of 7 distinct seated jurors; majority
        """
        items = list(data) if isinstance(data, (list, tuple)) else [data]
        _need(bool(items), "a review needs at least one signed record")
        votes: dict[str, str] = {}
        decision_id = None
        parsed = []
        for item in items:
            signed = self._parse(item, S.DOMAIN_PENALTY)
            _need(signed.signer != self._owner, "an appeal is never decided by the owner key")
            record = signed.record()
            _need(
                set(record) == {"schema", "netuid", "decision_id", "outcome", "reasons_sha256", "review_utc"},
                "a review holds exactly: schema, netuid, decision_id, outcome, reasons_sha256, review_utc",
            )
            _need(record["schema"] == REVIEW_SCHEMA and record["netuid"] == self._netuid, "this review is for another book")
            _need(record["outcome"] in (OUTCOME_UPHOLD, OUTCOME_OVERTURN), "the outcome is uphold or overturn")
            _need(is_sha256_hex(record["reasons_sha256"]), "a review names the hash of its reasons")
            _need(decision_id in (None, record["decision_id"]), "all votes must name one decision")
            decision_id = record["decision_id"]
            decision = self.get(decision_id)
            _need(decision.status == STATUS_UNDER_APPEAL, "this decision is not under appeal")
            self._check_reviewer(signed, decision)
            votes[signed.signer] = record["outcome"]
            parsed.append(signed)
        decision = self.get(decision_id)
        assert decision.stage is not None
        review_needed = self._params.review_tier_s_judges if decision.review_route == ROUTE_JUDGE_PANEL else self._params.review_verifiers
        needed = {STAGE_RECOMPUTE: 1, STAGE_REVIEW: review_needed, STAGE_FINAL: self._params.jury_size}[decision.stage]
        _need(len(votes) >= needed, f"this stage needs {needed} distinct signed votes")
        overturn = sum(1 for v in votes.values() if v == OUTCOME_OVERTURN)
        status = STATUS_OVERTURNED if overturn * 2 > len(votes) else STATUS_UPHELD
        # the outcome is the new notice: the next stage's filing window counts from it
        now = self._clock()
        # GFIX2 (review GF-06, review GF-01): a P3/P4 upheld at Review can still be overturned by a Final
        # appeal. Its earnings stay HELD (sanction off, nothing burned) until the Final is decided or
        # its filing window closes unused (release_lapsed_holds). P2 is released at Review as before.
        keep_for_final = (decision.held_since is not None and status == STATUS_UPHELD
                          and decision.stage == STAGE_REVIEW and decision.step >= P3)
        updated = replace(decision, status=status, notice_utc=now, decide_by_utc=None,
                          held_since=decision.held_since if keep_for_final else None)
        paused = keep_for_final and not self._jury_can_form()
        if keep_for_final:
            # GFIX3 (an owner ruling): no jury can form -> the Final filing clock does not run (held + frozen)
            updated = replace(updated, final_paused_since=now if paused else None, final_paused_seconds=0)
        self._decisions[decision.decision_id] = updated
        for signed in parsed:
            self._records.append(signed.to_dict())
        if keep_for_final:
            self._final_record(updated, FINAL_OPEN, now, notice_utc=now, final_file_days=self._params.final_file_days)
            if paused:
                self._final_record(updated, FINAL_PAUSED, now)
        if decision.held_since is not None and not keep_for_final:
            # an owner ruling: the held earnings follow the outcome
            self._write_release(decision, HOLD_PAY_IN_FULL if status == STATUS_OVERTURNED else HOLD_SANCTION, now)
        return updated

    def _write_release(self, decision: Decision, outcome: str, now: str) -> None:
        assert decision.held_since is not None
        if decision.decision_id in self._holds:
            return  # GFIX3 (review GF2-03): one release per decision, also after a restore
        release = {
            "schema": HOLD_RELEASE_SCHEMA,
            "netuid": self._netuid,
            "decision_id": decision.decision_id,
            "member": decision.member,
            "outcome": outcome,
            "held_from_day": decision.held_since[:10],
            "held_to_day": now[:10],
            "weight_factor_bp": decision.weight_factor_bp,
            "start_day": decision.start_day,
            "end_day": decision.end_day,
            "release_utc": now,
        }
        signed_release = S.seal(release, S.DOMAIN_PENALTY, self._desk)
        self._holds[decision.decision_id] = dict(release)
        self._records.append(signed_release.to_dict())

    def release_lapsed_holds(self) -> list[str]:
        """GFIX2: a P3/P4 upheld at Review whose Final filing window has closed with no Final
        appeal: the hold ends and the sanction applies (signed release). Returns the ids.

        GFIX3 (an owner ruling): while no jury can form (_jury_can_form) the window's clock is
        PAUSED: the member stays held, the bond stays frozen, and a signed "paused" record is
        written; when a jury can form again the clock resumes ("resumed" record, the paused
        time is added to the window). A window that ran out while a jury could form lapses.
        Called by held(), held_all(), records(), set_bench() and resume_waiting(); the daily run
        reads the same signed records (held_from_records) and ends a lapsed hold itself."""
        now = self._clock()
        jury = self._jury_can_form()
        out = []
        for decision in sorted(self._decisions.values(), key=lambda item: item.decision_id):
            if not (decision.held_since is not None and decision.status == STATUS_UPHELD and decision.stage == STAGE_REVIEW):
                continue
            paused = decision.final_paused_since is not None
            if not paused and now > self._final_deadline(decision):
                self._decisions[decision.decision_id] = replace(decision, held_since=None)
                if decision.decision_id not in self._holds:  # GFIX3 (review GF2-03): never a second release
                    self._write_release(decision, HOLD_SANCTION, now)
                    out.append(decision.decision_id)
                continue
            if not jury and not paused:
                self._decisions[decision.decision_id] = replace(decision, final_paused_since=now)
                self._final_record(decision, FINAL_PAUSED, now)
            elif jury and paused:
                assert decision.final_paused_since is not None
                total = decision.final_paused_seconds + _seconds_between(decision.final_paused_since, now)
                updated = replace(decision, final_paused_since=None, final_paused_seconds=total)
                self._decisions[decision.decision_id] = updated
                self._final_record(updated, FINAL_RESUMED, now, paused_seconds_total=total,
                                   final_deadline_utc=self._final_deadline(updated))
        return out

    def open_holds(self, now_utc: str) -> list[dict[str, Any]]:
        """review GF-11: every hold still open with its age in whole days (monthly record).
        #6836 sets no time limit; the age is published."""
        out = []
        for d in sorted(self._decisions.values(), key=lambda item: item.decision_id):
            if d.held_since is None:
                continue
            age = (_day(now_utc[:10]) - _day(d.held_since[:10])).days
            out.append({"decision_id": d.decision_id, "step": d.name, "since_utc": d.held_since, "age_days": age, "status": d.status})
        return out

    def pay_hold(
        self,
        decision_id: str,
        evidence_by_day: Mapping[str, Mapping[str, Any] | None],
        row_alpha_units_by_day: Mapping[str, int] | None = None,
        *,
        published_sha256_by_day: Mapping[str, str] | None = None,
        row_reader: Callable[[str], int] | None = None,
    ) -> dict[str, Any]:
        """GFIX2 (review GF-03; an owner ruling option A): pay out a decided hold ONCE, in the SAME
        ALPHA that was held. For every held day the published evidence file is read: its netuid
        and day must match; the alpha held that day is the listed share of the day's miner row
        (row_alpha_units_by_day, the chain's emission read [A], 10**9 units = 1 alpha). Every day
        from held_from_day up to AND including held_to_day must be given (G9: the release day is
        required, None when no run happened that day); any other day is refused. Won: all of it is paid. Lost: the sanction
        applies on the days it covers (P2 0.5, P3/P4 0). A second call is refused (also after a
        restart: restore(records=)). The transfer and the burn are owner/Entity key steps: this
        method only signs the record of what is due (unsigned instructions).

        GFIX3 (review+review GF2-01, an owner ruling): every day carries its reserve. treasury-uid: the
        held alpha sits on the Treasury UID; the kept part is paid from it and the cut part is
        still TO BE BURNED (burn_units). owed-reserve: the held alpha was already burned on chain
        (no Treasury UID yet); NOTHING is burned again (already_burned_units) and the kept part
        is REPAID by the Treasury from its own alpha, same alpha units (repay_from_treasury_units).
        GFIX3 (review GF2-04): a day whose evidence lists no entry for this hold (zero share,
        burn-all day, the run before the filing or after the release) counts 0 units and is
        written as not-listed; a day with no run is given as None (no-run, 0 units, no row read).
        A day listed under two holds of the member (decision_ids) is paid ONCE, by the payout of
        the hold released last, with the strictest sanction of all of them; the other payout
        writes it as deferred (the other hold is still open) or paid-by-other.

        G10 (externals G8: review G-01, review): BOUND inputs. published_sha256_by_day = the
        sha256 of each day's PUBLISHED evidence file (read from the archive / chain of days, never
        typed); each given evidence must hash to it. row_reader(day) = the chain's emission read of
        the day's miner row (alpha units); it replaces the typed row_alpha_units_by_day. Give both
        or neither. A book built with network="finney" refuses the typed form. The record says
        inputs "bound" or "typed" (typed = test/testnet only, never the basis of a mainnet transfer)."""
        release = self.hold_release(decision_id)
        _need(decision_id not in self._hold_payouts, "this hold is already paid out (once per decision)")
        _need(isinstance(evidence_by_day, Mapping), "give the evidence by day")
        start, end = _day(release["held_from_day"]), _day(release["held_to_day"])
        # G9 (review G-06): the release day itself is REQUIRED too (its evidence file, or None for a
        # day with no run): a run before the release that day lists the member as held, and that
        # day's alpha must not stay on the Treasury UID because the day was left out.
        needed = {(start + _dt.timedelta(days=i)).isoformat() for i in range((end - start).days + 1)}
        allowed = needed
        given = set(evidence_by_day)
        _need(needed <= given, "every held day needs its evidence file (or None for a day with no run): missing " + ", ".join(sorted(needed - given)))
        _need(given <= allowed, "a day outside the hold was given: " + ", ".join(sorted(given - allowed)))
        ran = {day for day in given if evidence_by_day[day] is not None}
        bound = published_sha256_by_day is not None or row_reader is not None
        if bound:
            _need(published_sha256_by_day is not None and row_reader is not None and callable(row_reader),
                  "bound payout: give both published_sha256_by_day and row_reader (the chain's row read)")
            _need(row_alpha_units_by_day is None, "bound payout: the row is read from the chain (row_reader), never typed")
            _need(isinstance(published_sha256_by_day, Mapping) and set(published_sha256_by_day) >= ran,
                  "bound payout: every day with an evidence file needs its published sha256")
            # G11 (review G10-01, review G10-05): in bound mode the published map is AUTHORITATIVE. A held
            # day for which an evidence file was published may not be given as None ("no run"): that
            # would write the day as 0 held / 0 paid and leave its alpha on the Treasury UID. The
            # archive reader may answer None for a day with no published file (an explicit no-run).
            published_days = {day for day in needed if published_sha256_by_day.get(day) is not None}
            hidden = sorted(published_days - ran)
            _need(not hidden, "bound payout: a day with a published evidence file was given as no-run: " + ", ".join(hidden))
            _need(all(value is None or isinstance(value, str) for value in published_sha256_by_day.values()),
                  "bound payout: a published sha256 is a string, or None for a day with no published file")
            for day in sorted(ran):
                _need(hash_canonical(dict(evidence_by_day[day])) == published_sha256_by_day[day],
                      f"{day}: the evidence given is not the published evidence file of that day")
            row_alpha_units_by_day = {day: row_reader(day) for day in sorted(ran)}
        else:
            _need(self._network != "finney", "on finney a hold payout is bound: give published_sha256_by_day and row_reader "
                                             "(caller-typed row amounts are refused)")
            _need(isinstance(row_alpha_units_by_day, Mapping), "give the miner row read by day")
        _need(set(row_alpha_units_by_day) == ran, "give the miner row read for exactly the days with an evidence file")
        from fractions import Fraction

        days = []
        totals = {"paid_from_reserve_units": 0, "repay_from_treasury_units": 0, "burn_units": 0, "already_burned_units": 0}
        for day in sorted(given):
            evidence = evidence_by_day[day]
            if evidence is None:
                days.append({"day": day, "status": "no-run", "held_units": 0, "paid_units": 0})
                continue
            _need(isinstance(evidence, Mapping) and evidence.get("netuid") == self._netuid and evidence.get("day") == day,
                  f"{day}: the evidence file is not this subnet's file for that day")
            entries = [e for e in ((evidence.get("outputs") or {}).get("held") or [])
                       if isinstance(e, Mapping) and e.get("hotkey") == release["member"]
                       and (e.get("decision_id") == decision_id or decision_id in (e.get("decision_ids") or ()))]
            sha = hash_canonical(dict(evidence))
            if not entries:
                days.append({"day": day, "status": "not-listed", "evidence_sha256": sha, "held_units": 0, "paid_units": 0})
                continue
            _need(len(entries) == 1, f"{day}: the evidence lists this hold more than once")
            entry = entries[0]
            try:
                share = Fraction(str(entry["share"]))
            except (KeyError, ValueError, ZeroDivisionError):
                raise PolicingError(f"{day}: the held share is not a fraction") from None
            row = row_alpha_units_by_day[day]
            _need(isinstance(row, int) and not isinstance(row, bool) and row >= 0, f"{day}: the row read is a whole number of alpha units")
            _need(0 <= share <= 1, f"{day}: the held share is between 0 and 1")
            reserve = entry.get("reserve", RESERVE_TREASURY)
            _need(reserve in (RESERVE_TREASURY, RESERVE_OWED), f"{day}: the held entry names an unknown reserve")
            held_units = int(share * row)  # floor: never more than was held
            ids = sorted({str(entry.get("decision_id"))} | {str(x) for x in (entry.get("decision_ids") or ())})
            others = [other for other in ids if other != decision_id]
            row_out: dict[str, Any] = {"day": day, "evidence_sha256": sha, "share": str(share), "reserve": reserve, "held_units": held_units}
            if others and any(other not in self._holds for other in others):
                days.append({**row_out, "status": "deferred", "paid_units": 0,
                             "note": "also held for " + ", ".join(others) + ": paid by the hold released last"})
                continue
            releases = [self._holds[i] if i != decision_id else release for i in ids]
            payer = max(releases, key=lambda r: (str(r["release_utc"]), str(r["decision_id"])))
            if payer["decision_id"] != decision_id:
                days.append({**row_out, "status": "paid-by-other", "paid_units": 0, "paid_by": payer["decision_id"]})
                continue
            factor = BP
            for r in releases:
                in_sanction = r["start_day"] <= day and (r["end_day"] is None or day < r["end_day"])
                if r["outcome"] == HOLD_SANCTION and in_sanction:
                    factor = min(factor, int(r["weight_factor_bp"]))
            keep = held_units * factor // BP
            cut = held_units - keep
            if reserve == RESERVE_TREASURY:
                part = {"paid_from_reserve_units": keep, "repay_from_treasury_units": 0, "burn_units": cut, "already_burned_units": 0}
            else:  # an owner ruling: burned at emission; never burned twice; the kept part is repaid by the Treasury
                part = {"paid_from_reserve_units": 0, "repay_from_treasury_units": keep, "burn_units": 0, "already_burned_units": cut}
            for name, value in part.items():
                totals[name] += value
            days.append({**row_out, "status": "held", "paid_units": keep, **part})
        paid = totals["paid_from_reserve_units"] + totals["repay_from_treasury_units"]
        record = {
            "schema": HOLD_PAYOUT_SCHEMA,
            "netuid": self._netuid,
            "decision_id": decision_id,
            "member": release["member"],
            "outcome": release["outcome"],
            "unit": HOLD_UNIT,
            "days": days,
            "paid_units": paid,
            **totals,
            "inputs": "bound" if bound else "typed",
            "payout_utc": self._clock(),
            "transfer": "owner/Entity Treasury key step (unsigned instruction; this program never signs a transfer)",
        }
        if totals["repay_from_treasury_units"]:
            record["repay"] = ("#6852: the Treasury repays repay_from_treasury_units from its own alpha, in the same alpha units, "
                               "for the owed-reserve days (their held alpha was burned at emission and is not burned again)")
        signed = S.seal(record, S.DOMAIN_PENALTY, self._desk)
        self._hold_payouts[decision_id] = dict(record)
        self._records.append(signed.to_dict())
        return dict(record)

    def hold_payouts(self) -> list[dict[str, Any]]:
        """Every hold payout (for the monthly record)."""
        return [dict(self._hold_payouts[key]) for key in sorted(self._hold_payouts)]

    def _check_reviewer(self, signed: S.Signed, decision: Decision) -> None:
        stage = decision.stage
        if stage == STAGE_RECOMPUTE:
            _need(signed.signer == str(self._desk.ss58_address), "a Recompute is answered by the validator's record key")
            _need(S.verify(signed, "sr25519"), "the signature does not hold")
            return
        if stage == STAGE_REVIEW and decision.review_route == ROUTE_JUDGE_PANEL:
            _need(decision.step == 1, "N20: the AI judge panel decides P1 appeals only")
            allowed = set(self._judges)  # N20: the blind judge panel decides a P1 appeal while the roll is small
        else:
            # N20 (an owner ruling item 2): AI judges sign review votes on P1 appeals only
            judges_ok = stage == STAGE_REVIEW and decision.step == 1
            allowed = set(self._verifiers) | (set(self._judges) if judges_ok else set())
        _need(signed.signer in allowed, "the signer is not seated for this stage")
        _need(signed.signer != decision.member, "a member cannot review its own case")
        _need(S.verify(signed, self._bench_key_type), "the signature does not hold")


def _check_bench(owner: str, desk: str, verifiers: Sequence[str], council: Sequence[str], tier_s_judges: Sequence[str]) -> None:
    bench = set(verifiers) | set(council) | set(tier_s_judges)
    _need(owner not in bench, "the owner key may not sit on the bench, the Council or the judges")
    _need(len(set(council)) <= COUNCIL_SIZE, "the Council has at most 5 seats")
    # N20 (owner answer an owner ruling item 2): AI judges decide P1 appeals only (signed review votes);
    # never a Council seat, never a signer key (the validator's record key or the owner key).
    _need(not (set(tier_s_judges) & set(council)), "N20: an AI judge never holds a Council seat")
    _need(desk not in set(tier_s_judges), "N20: an AI judge never holds a signer key")


def held_payout(release: Mapping[str, Any], held_by_day: Mapping[str, int]) -> dict[str, int]:
    """#6836: what the reserve pays out of the held earnings (USD micro per day) once the
    Review is decided. Won: everything. Lost: the sanction applies on the days it covers (the
    weight factor of the rung: P2 0.5, P3/P4 0); the rest of a lost day goes to the burn, as
    any sanction cut does (CN-MI10). Days outside the sanction are paid.

    GFIX2: a PREVIEW only (nothing is recorded). The payout itself is PenaltyBook.pay_hold:
    once per decision, signed, read from the evidence files, in the same alpha that was held."""
    _need(isinstance(release, Mapping) and release.get("schema") == HOLD_RELEASE_SCHEMA, "a hold-release record is needed")
    paid = burned = 0
    for day, amount in sorted(held_by_day.items()):
        _day(day)
        _need(isinstance(amount, int) and not isinstance(amount, bool) and amount >= 0, "a held amount is a whole number, 0 or more")
        in_sanction = release["start_day"] <= day and (release["end_day"] is None or day < release["end_day"])
        if release["outcome"] == HOLD_PAY_IN_FULL or not in_sanction:
            paid += amount
        else:
            keep = amount * int(release["weight_factor_bp"]) // BP
            paid += keep
            burned += amount - keep
    return {"paid_usd_micro": paid, "burned_usd_micro": burned}


def _whole_or_refuse(value: Any, what: str) -> int:
    _need(isinstance(value, int) and not isinstance(value, bool) and value >= 0, f"a hold-final record: {what} is a whole number")
    return value


def _hold_ids_on_day(records: Sequence[Any], day: str, netuid: int, record_key: str) -> dict[str, list[str]]:
    _day(day)
    starts: dict[str, dict[str, Any]] = {}
    ends: dict[str, str] = {}
    finals: dict[str, dict[str, Any]] = {}
    _need(isinstance(records, (list, tuple)), "the penalty records are a list of signed records")
    for item in records:
        try:
            signed = S.parse(item)
        except S.SignedError as exc:
            raise PolicingError(f"a penalty record is malformed: {exc}") from None
        if signed.domain != S.DOMAIN_PENALTY:
            continue
        record = signed.record()
        schema = record.get("schema")
        if schema not in (HOLD_START_SCHEMA, HOLD_RELEASE_SCHEMA, HOLD_FINAL_SCHEMA):
            continue
        _need(signed.signer == record_key and S.verify(signed, "sr25519"), "a hold record is not signed by the validator's record key")
        _need(record.get("netuid") == netuid, "a hold record is for another subnet")
        decision_id = record.get("decision_id")
        _need(isinstance(decision_id, str) and bool(decision_id), "a hold record names its decision")
        if schema == HOLD_START_SCHEMA:
            _need(decision_id not in starts, "a hold is started twice")
            starts[decision_id] = record
        elif schema == HOLD_RELEASE_SCHEMA:
            ends[decision_id] = str(record.get("held_to_day"))
        else:
            state = finals.setdefault(decision_id, {"notice": None, "days": 0, "paused_since": None, "paused": 0, "filed": False})
            event = record.get("event")
            if event == FINAL_OPEN:
                state["notice"] = str(record.get("notice_utc"))
                state["days"] = _whole_or_refuse(record.get("final_file_days"), "final_file_days")
            elif event == FINAL_PAUSED:
                state["paused_since"] = str(record.get("at_utc"))
            elif event == FINAL_RESUMED:
                state["paused_since"] = None
                state["paused"] = _whole_or_refuse(record.get("paused_seconds_total"), "paused_seconds_total")
            elif event == FINAL_FILED:
                state["filed"] = True
            else:
                _need(False, "a hold-final record names an unknown event")
    day_start = f"{day}T00:00:00Z"
    out: dict[str, list[str]] = {}
    for decision_id in sorted(starts):
        start = starts[decision_id]
        if not str(start["held_since"])[:10] <= day:
            continue
        if decision_id in ends and day >= ends[decision_id]:
            continue
        state = finals.get(decision_id)
        if state is not None and state["notice"] and not state["filed"] and state["paused_since"] is None:
            # GFIX3 (review GF2-07, review GF2-08): the daily run ends a lapsed Final window itself,
            # from the signed records, without waiting for the book to write the release
            deadline = _plus_seconds(add_hours(state["notice"], 24 * state["days"]), state["paused"])
            if day_start > deadline:
                continue
        out.setdefault(start["member"], []).append(decision_id)
    return dict(sorted(out.items()))


def held_from_records(records: Sequence[Any], day: str, netuid: int, record_key: str) -> dict[str, str]:
    """GFIX2 (review GF-05, review GF-02): the day's held list (member -> decision id) built from
    the book's PUBLISHED signed records, never typed by the operator. A hold starts with a
    roa.hold-start/1 record and ends with the roa.hold-release/1 record of the same decision;
    a member is held on day when start day <= day < release day. Only records signed by the
    validator's record key (record_key) count; a record that does not verify is refused.

    GFIX3: record_key is the key CONFIGURED for the validator (networks penalty_record_key),
    never the key a records file names for itself (review GF2-02 / review GF2-06). A P3/P4 hold
    kept for the Final window (roa.hold-final/1) also ends on the first day that begins after
    the window closed with no Final filed; while the window is paused (#6866, no jury) it
    never ends this way. A member with two holds is listed under the earliest decision id
    (held_all_from_records lists them all)."""
    return {member: ids[0] for member, ids in _hold_ids_on_day(records, day, netuid, record_key).items()}


def held_all_from_records(records: Sequence[Any], day: str, netuid: int, record_key: str) -> dict[str, tuple[str, ...]]:
    """GFIX3 (review GF2-04): member -> every decision id holding the member on day."""
    return {member: tuple(ids) for member, ids in _hold_ids_on_day(records, day, netuid, record_key).items()}


# ---------------------------------------------------------------------------
# The owner's oversight of the validator operator
# ---------------------------------------------------------------------------

FINDING_NOT_REPRODUCIBLE = "vector-not-reproducible"
FINDING_WEIGHTS_DIFFER = "weights-differ-from-published"
FINDING_MISSED_EPOCHS = "missed-epochs"
FINDING_EVIDENCE_LATE = "evidence-published-after-weights"
FINDING_REPAYMENT_LATE = "infrastructure-repayment-late"
FINDING_PROXY_SCOPE = "proxy-wider-than-weights"

ACTION_NONE = "none"
ACTION_NOTICE = "notice"
ACTION_REMOVE_PROXY = "remove-proxy"


@dataclass(frozen=True)
class EpochReport:
    """One epoch as the owner's independent watcher saw it."""

    day: str
    published_vector_sha256: str | None  # what the operator published
    recomputed_vector_sha256: str | None  # what the watcher computed from the published evidence
    chain_vector_sha256: str | None  # what was really set on chain; None = nothing was set
    evidence_before_weights: bool = True


@dataclass(frozen=True)
class Repayment:
    """The operator's monthly repayment of the owner's infrastructure costs."""

    month: str  # YYYY-MM
    due_usd_micro: int
    paid_usd_micro: int
    paid_day: str | None = None


REPAYMENT_CARRY_MONTHS = 6  # CN-VA21: a shortfall is carried forward for at most six months (NEW-OPEN 4, default (a))


@dataclass(frozen=True)
class RepaymentStatement:
    """The Validator Operator's monthly repayment statement (CN-VA21; #5947 Q3; #5968 items 2-3).

    The list the Operator repays: the infrastructure the Owner carried for the validator role
    (two servers) plus the judges' model calls, NET of the judge fees already collected for the
    same calls (#5968 item 2). What is due is capped at the Operator's fee for the month: the
    Operator's repayment is the ONLY repayment of a contributor's costs, and never more than its
    fee (#5968 item 3). A shortfall is carried forward for at most six months, oldest first;
    what is still unpaid then lapses and is recorded in the contributor cost ledger as a
    contribution, never repaid from any ROA source (owner alpha, Treasury, Welfare).
    """

    month: str
    infrastructure_usd_micro: int
    judge_calls_usd_micro: int
    judge_fees_netted_usd_micro: int
    list_usd_micro: int  # infrastructure + max(0, judge calls - judge fees for the same calls)
    operator_fee_usd_micro: int
    carried_in: tuple[tuple[str, int], ...]
    due_usd_micro: int  # min(list + carried in, fee)
    carried_out: tuple[tuple[str, int], ...]
    lapsed_to_contributions: tuple[tuple[str, int], ...]

    def repayment(self, paid_usd_micro: int, paid_day: str | None) -> Repayment:
        return Repayment(self.month, self.due_usd_micro, paid_usd_micro, paid_day)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "roa.operator-repayment/1",
            "month": self.month,
            "infrastructure_usd_micro": self.infrastructure_usd_micro,
            "judge_calls_usd_micro": self.judge_calls_usd_micro,
            "judge_fees_netted_usd_micro": self.judge_fees_netted_usd_micro,
            "list_usd_micro": self.list_usd_micro,
            "operator_fee_usd_micro": self.operator_fee_usd_micro,
            "carried_in": [list(item) for item in self.carried_in],
            "due_usd_micro": self.due_usd_micro,
            "carried_out": [list(item) for item in self.carried_out],
            "lapsed_to_contributions": [list(item) for item in self.lapsed_to_contributions],
        }


def _month_index(month: str) -> int:
    _need(isinstance(month, str) and len(month) == 7 and month[4] == "-" and month[:4].isdigit() and month[5:].isdigit()
          and 1 <= int(month[5:]) <= 12, "a month is written YYYY-MM")  # fmt: skip
    return int(month[:4]) * 12 + int(month[5:]) - 1


def repayment_statement(
    month: str,
    *,
    infrastructure_usd_micro: int,
    judge_calls_usd_micro: int,
    judge_fees_same_calls_usd_micro: int,
    operator_fee_usd_micro: int,
    carried_in: Sequence[tuple[str, int]] = (),
) -> RepaymentStatement:
    """Build the month's statement (day 5) from which the Operator pays by day 10 (CN-VA21)."""
    for name, value in (
        ("infrastructure_usd_micro", infrastructure_usd_micro),
        ("judge_calls_usd_micro", judge_calls_usd_micro),
        ("judge_fees_same_calls_usd_micro", judge_fees_same_calls_usd_micro),
        ("operator_fee_usd_micro", operator_fee_usd_micro),
    ):
        _need(isinstance(value, int) and not isinstance(value, bool) and value >= 0, f"{name} is a whole number, 0 or more")
    now = _month_index(month)
    netted = min(judge_fees_same_calls_usd_micro, judge_calls_usd_micro)  # fees above the calls' cost are not a credit
    listed = infrastructure_usd_micro + judge_calls_usd_micro - netted
    queue: list[list[Any]] = []
    lapsed: list[tuple[str, int]] = []
    for old_month, amount in carried_in:
        _need(isinstance(amount, int) and not isinstance(amount, bool) and amount > 0, "a carried amount is a whole number above zero")
        age = now - _month_index(old_month)
        _need(age > 0, "a carried amount is from an earlier month")
        if age > REPAYMENT_CARRY_MONTHS:
            lapsed.append((old_month, amount))  # past the carry period: a contribution
        else:
            queue.append([old_month, amount, age])
    queue.sort(key=lambda item: item[0])
    if listed > 0:
        queue.append([month, listed, 0])
    fee_left = operator_fee_usd_micro
    for item in queue:  # oldest first
        paid = min(item[1], fee_left)
        item[1] -= paid
        fee_left -= paid
    due = operator_fee_usd_micro - fee_left
    carried_out: list[tuple[str, int]] = []
    for old_month, amount, age in queue:
        if amount <= 0:
            continue
        if age >= REPAYMENT_CARRY_MONTHS:
            lapsed.append((old_month, amount))  # its sixth later month has passed
        else:
            carried_out.append((old_month, amount))
    return RepaymentStatement(
        month=month,
        infrastructure_usd_micro=infrastructure_usd_micro,
        judge_calls_usd_micro=judge_calls_usd_micro,
        judge_fees_netted_usd_micro=netted,
        list_usd_micro=listed,
        operator_fee_usd_micro=operator_fee_usd_micro,
        carried_in=tuple((m, a) for m, a in carried_in),
        due_usd_micro=due,
        carried_out=tuple(carried_out),
        lapsed_to_contributions=tuple(sorted(lapsed)),
    )


@dataclass(frozen=True)
class OperatorReview:
    findings: tuple[dict[str, Any], ...]
    action: str
    instruction: dict[str, Any] | None = field(default=None)

    def to_dict(self) -> dict[str, Any]:
        return {"findings": [dict(item) for item in self.findings], "action": self.action, "instruction": self.instruction}


def check_operator(
    epochs: Sequence[EpochReport],
    repayment: Repayment | None,
    proxy_types: Sequence[str],
    params: EconomyParams,
    today: str,
    validator_hotkey: str = "",
    operator_address: str = "",
) -> OperatorReview:
    """Compare what the operator did with what it should have done; name the action."""
    findings: list[dict[str, Any]] = []

    def add(code: str, severity: str, detail: str) -> None:
        findings.append({"code": code, "severity": severity, "detail": detail})

    missed = 0
    for epoch in epochs:
        if epoch.chain_vector_sha256 is None:
            missed += 1
            continue
        if epoch.published_vector_sha256 != epoch.recomputed_vector_sha256:
            add(FINDING_NOT_REPRODUCIBLE, SEVERITY_MAJOR, f"{epoch.day}: the published vector cannot be recomputed from the published evidence")
        if epoch.chain_vector_sha256 != epoch.published_vector_sha256:
            add(FINDING_WEIGHTS_DIFFER, SEVERITY_MAJOR, f"{epoch.day}: the weights on chain are not the published vector")
        if not epoch.evidence_before_weights:
            add(FINDING_EVIDENCE_LATE, SEVERITY_MINOR, f"{epoch.day}: the evidence was published after the weights were set")
    if missed >= params.operator_missed_epochs_major:
        add(FINDING_MISSED_EPOCHS, SEVERITY_MAJOR, f"{missed} epoch(s) without weights")
    elif missed >= params.operator_missed_epochs_notice:
        add(FINDING_MISSED_EPOCHS, SEVERITY_MINOR, f"{missed} epoch(s) without weights")

    if repayment is not None and repayment.paid_usd_micro < repayment.due_usd_micro:
        year, month = (int(part) for part in repayment.month.split("-"))
        following = _dt.date(year + (month == 12), month % 12 + 1, 1)
        due_day = following.replace(day=params.operator_repayment_due_day).isoformat()
        if today > due_day:
            days_late = (_day(today) - _day(due_day)).days
            severity = SEVERITY_MAJOR if days_late > 30 else SEVERITY_MINOR
            add(FINDING_REPAYMENT_LATE, severity, f"{repayment.month}: repayment due {due_day} is {days_late} day(s) late")

    wider = sorted(set(proxy_types) - {"Weights"})
    if wider:
        add(FINDING_PROXY_SCOPE, SEVERITY_MAJOR, "the operator holds a proxy other than Weights: " + ", ".join(wider))

    if any(item["severity"] == SEVERITY_MAJOR for item in findings):
        instruction = {
            "instruction": "remove-proxy",
            "call": "Proxy.remove_proxy",
            "real": validator_hotkey,
            "delegate": operator_address,
            "proxy_type": "Weights",
            "signed": False,
            "note": "to be signed by the owner; this program never signs it",
        }
        return OperatorReview(findings=tuple(findings), action=ACTION_REMOVE_PROXY, instruction=instruction)
    if findings:
        return OperatorReview(findings=tuple(findings), action=ACTION_NOTICE)
    return OperatorReview(findings=(), action=ACTION_NONE)
