"""Council election, removal and appeals: the rule engine (owner decision #6351, E1-E9).

Pure rules, no chain, no clock, no randomness: every function takes the facts and returns
a decision with its reasons, so the same facts always give the same answer and anyone can
recompute it. Draws by lot use a published seed (a drand pulse) through tagged hashes.

Privacy (#6340, E3): nothing here holds a name, an e-mail, a handle or a document. A
candidate is an opaque id; the human check keeps no record but pass/fail inside the
Clerk, and only the aggregate ("4 passed") is published; a bond wallet is published as
its hash. public_*() helpers return what may be published; is_aggregate_only() of
sealed_vote.py must hold for them.

E1  Seats: 2 Treasury oversight seats (12 months, staggered; no keys, no multisig,
    #6355), 1 ombud (12 months), 2 Verifier seats drawn by lot from the published bench.
E2  Who may stand: a human; judged paid work in 3 of the last 6 cycles (first election:
    2 of the last 4); declarations re-confirmed within the last 31 days; bond of USD 100
    in alpha fixed at placement; forfeited only for the listed causes.
E3  Human check by 2 bench members (not the candidate's cluster, not each other's).
E4  Approval voting per seat; a candidate needs BOTH counts: contribution-weighted
    approvals (per-cluster weight = integer square root of its contribution, so a split
    or a big cluster cannot buy weight) AND approving clusters >= ceil(sqrt(N full roll));
    quorum = 30% of the active roll AND at least ceil(sqrt(N)) clusters voting;
    ballots commit-reveal, one per cluster, aggregate-only result.
E5  First election: 10 eligible clusters AND no cluster above 20% of contribution;
    until then the owner is interim; report every 60 days; a written extension if not
    met 6 months (183 days) after day V.
E6  Timing: check + bond, nomination list 14 days, vote 14 days, tally within 24 h;
    no election during a key handover.
E7  Recall: 2/3 on both counts + quorum. Removal for cause: 3 of the other 4 (2 of 3
    if one is conflicted), one appeal to a bench panel. Vacancy: the highest
    count-passing unelected candidate, else a by-election; the interim owner never
    fills an elected seat.
E8  Appeals: interim -> the interim holder decides as a published interim act; seated
    -> Council 3 of 5; blocked -> 3 drawn from the bench, never a party or a party's
    appointee; owner safety veto only on the written list, published within 24 h,
    never over a Welfare-vote result; owner-linked persons never judge owner-linked cases.
    G4 (#6817, owner answer #6826 item 1): at the published handover only the interim
    holder's PERSONAL veto ends; the Entity keeps the E8 SAFETY veto (Constitution 14.1).
    Every key of the interim holder leaves the signer set (handover_signer_set).
E9  Owner-linked: one published test; at most 1 owner-linked member; the Council acts
    as seated only with at least 3 elected members of whom at least 2 are not
    owner-linked (N12: an interim holder alone is never "seated").
AI judges are advisory: an AI never holds a seat or signs (#6160, lesson 46).

Fix pass 6 (#6416/#6442/#6447):
- F6-E-1: the published totals give, per candidate, only the approving-cluster count and
  pass/fail - never the weighted total (with few clusters it names who approved).
- F6-E-3: elected seats are filled in the order of the count (charter 3A.6), not seat by
  seat; an owner-linked candidate passed over stays on the vacancy list (fill_vacancy
  checks E9 again when a seat falls vacant).
- F6-E-4: in an appeal a councillor whose cluster is a party's cluster steps aside, and
  the interim holder never sits on an owner-linked case, seated or not.
- DS6-e1: seated_owner_linked is 0 or 1. DS6-e2: a ballot that names anyone who is not
  standing is not readable and is void (never counted for quorum). DS6-e3: removal counts
  are whole numbers, never true/false.

CR3-FIX (1) (#6523, #6659, #6616, #6622): a Council election is counted through the chain reader.
count_election_from_chain reads every MARKED ballot of the window with the block reader
(tally.council_count_from_chain: the first ballot counts, the earlier extrinsic index wins in a
block, identical same-block copies count once, a later copy is a duplicate, an old-format ballot
is refused on its own), reads each opened line in the Council ballot format (COUNCIL_LINE_PREFIX,
owner-approved #6695 item 1) and only then applies E4/E9 (count_approvals). count_approvals
alone is the rule engine on approvals handed in (a list): its result is stamped
sealed_vote.LIST_BALLOT_FORMAT and ElectionResult.public_dict refuses it - only a result stamped
sealed_vote.BALLOT_FORMAT (from the chain) is ever published (CR3-FIX (2)).
"""

from __future__ import annotations

import datetime as _dt
import math
from dataclasses import dataclass, field, replace
from typing import Iterable, Mapping, Optional, Sequence

from roa.common.canonical import is_sha256_hex, tagged_hash
from roa.common.errors import RoaError

from . import sealed_vote as SV

# --- E1 seats -----------------------------------------------------------------
SEAT_OVERSIGHT = "oversight"
SEAT_OMBUD = "ombud"
SEAT_VERIFIER = "verifier"
ELECTED_SEATS = {SEAT_OVERSIGHT: 2, SEAT_OMBUD: 1}
DRAWN_SEATS = {SEAT_VERIFIER: 2}
COUNCIL_SIZE = 5
TERM_MONTHS = 12

# --- E2 eligibility -------------------------------------------------------------
BOND_USD = 100
DECLARATION_MAX_AGE_DAYS = 31
WORK_RULE = (3, 6)  # judged paid work in 3 of the last 6 cycles
FIRST_WORK_RULE = (2, 4)  # first election
FORFEIT_CAUSES = frozenset({"vote-buying", "fraud", "breach-of-letter"})

# --- E4 counts --------------------------------------------------------------------
QUORUM_BP = 3000
RECALL_NUM, RECALL_DEN = 2, 3

VOID_NOT_ACTIVE = "the cluster is not on the active roll"
VOID_NO_CONTRIBUTION = "the cluster has no contribution record"  # fix pass 4 (CG4-6): also zero, negative or not a whole number
VOID_NOT_STANDING = "the ballot names someone who is not standing"  # fix pass 6 (DS6-e2): not readable in the ballot format

# --- E5 first election -----------------------------------------------------------
FIRST_MIN_CLUSTERS = 10
FIRST_MAX_SHARE_BP = 2000
INTERIM_REPORT_DAYS = 60
EXTENSION_AFTER_DAYS = 183

# --- E6 timing ------------------------------------------------------------------
NOMINATION_DAYS = 14
VOTE_DAYS = 14
TALLY_HOURS = 24

# --- E8 appeals -------------------------------------------------------------------
VETO_CAUSES = frozenset({"key-compromise", "chain-incident", "binding-legal-order"})
VETO_PUBLISH_HOURS = 24
PANEL_SIZE = 3

KIND_HUMAN = "human"
KIND_AI = "ai"


class CouncilError(RoaError):
    """A Council rule refuses the request; the message says which rule."""


class CouncilAccountingError(CouncilError):
    """CR6 (review CR5-07): the Council count lost track of a voter - a voter with a ballot record that is
    neither counted as a vote nor as exactly one void. It can only come from a defect in this engine (every
    exclusion path in count_approvals records a void), and a silently dropped voter changes votes_counted,
    which feeds quorum (E4) and is published, so it would change a published result: the count stops."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise CouncilError(message)


def ceil_sqrt(n: int) -> int:
    root = math.isqrt(n)
    return root if root * root == n else root + 1


def _day(text: str) -> _dt.date:
    try:
        return _dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        raise CouncilError("a day is YYYY-MM-DD") from None


# ======================================================================== E9 ===
@dataclass(frozen=True)
class LinkFacts:
    """The published owner-linked test (#5968.4): any one fact makes a person owner-linked."""

    relationship: bool = False  # family, household, employer/employee or business partner of the owner
    paid_by_owner_12m: bool = False  # any payment from the owner or an owner-linked person in 12 months
    contributor: bool = False  # a contributor (an owner ruling.4)
    linked_to_linked: bool = False  # linked as above to any owner-linked person

    @property
    def owner_linked(self) -> bool:
        return self.relationship or self.paid_by_owner_12m or self.contributor or self.linked_to_linked


# ======================================================================== E2 ===
@dataclass(frozen=True)
class Candidate:
    candidate_id: str  # opaque id; never a name
    cluster: str
    kind: str = KIND_HUMAN
    work_cycles: tuple = ()  # last cycles, newest last: True = judged paid work in that cycle
    declaration_day: Optional[str] = None
    bond_posted_usd: int = 0
    bond_wallet_sha256: Optional[str] = None
    human_check_passed: bool = False
    links: LinkFacts = field(default_factory=LinkFacts)
    seat: str = SEAT_OVERSIGHT

    @property
    def owner_linked(self) -> bool:
        return self.links.owner_linked


def eligibility(candidate: Candidate, today: str, first_election: bool) -> list[str]:
    """Every reason the candidate may not stand (empty = may stand)."""
    reasons: list[str] = []
    if candidate.kind != KIND_HUMAN:
        reasons.append("E1: only humans hold seats; AI judges are advisory")
    if candidate.seat not in ELECTED_SEATS:
        reasons.append("E1: candidates stand for an elected seat (oversight or ombud); Verifier seats are drawn")
    need, window = FIRST_WORK_RULE if first_election else WORK_RULE
    if sum(1 for cycle in tuple(candidate.work_cycles)[-window:] if cycle) < need:
        reasons.append(f"E2: judged paid work in {need} of the last {window} cycles")
    if candidate.declaration_day is None or not 0 <= (_day(today) - _day(candidate.declaration_day)).days <= DECLARATION_MAX_AGE_DAYS:
        reasons.append("E2: declarations re-confirmed within the last 31 days")
    bond = candidate.bond_posted_usd
    # Fix pass 5 (CG5-5): the bond is a whole number of USD and the wallet a real SHA-256 hash.
    if isinstance(bond, bool) or not isinstance(bond, int) or bond < BOND_USD \
            or not is_sha256_hex(candidate.bond_wallet_sha256):
        reasons.append("E2: bond of USD 100 posted, wallet published as its hash")
    if not candidate.human_check_passed:
        reasons.append("E3: human check by two bench members")
    return reasons


def bond_forfeit(cause: str) -> bool:
    """E2: a bond is forfeited only for a listed cause; anything else returns it."""
    return cause in FORFEIT_CAUSES


# ======================================================================== E3 ===
def draw(seed: str, label: str, pool: Sequence[str], k: int, exclude: Iterable[str] = ()) -> list[str]:
    """Draw k distinct members by lot: order by tagged_hash(seed, label, member)."""
    skip = set(exclude)
    ranked = sorted((tagged_hash("council-draw", seed.encode(), label.encode(), m.encode()), m) for m in set(pool) if m not in skip)
    _need(len(ranked) >= k, f"the pool has {len(ranked)} eligible members, {k} are needed")
    return [member for _, member in ranked[:k]]


def draw_one_per_cluster(seed: str, label: str, bench: Mapping[str, str], k: int, exclude_clusters: Iterable[str] = (),
                         exclude_members: Iterable[str] = ()) -> list[str]:
    """Draw k bench members from k different clusters (bench: member -> cluster)."""
    banned_clusters, banned = set(exclude_clusters), set(exclude_members)
    ranked = sorted((tagged_hash("council-draw", seed.encode(), label.encode(), m.encode()), m) for m in bench if m not in banned and bench[m] not in banned_clusters)
    chosen, used = [], set()
    for _, member in ranked:
        if bench[member] in used:
            continue
        chosen.append(member)
        used.add(bench[member])
        if len(chosen) == k:
            return chosen
    raise CouncilError(f"the bench has members in {len(used)} other clusters, {k} are needed")


def human_checkers(seed: str, candidate: Candidate, bench: Mapping[str, str]) -> list[str]:
    """E3: two bench members, not from the candidate's cluster nor from one cluster."""
    return draw_one_per_cluster(seed, "human-check:" + candidate.candidate_id, bench, 2, exclude_clusters=[candidate.cluster])


def public_check_summary(passed: Sequence[bool]) -> dict:
    """E3: only the aggregate is published - never a per-candidate result."""
    return {"checked": len(passed), "passed": sum(1 for p in passed if p)}


# ======================================================================== E5 ===
@dataclass(frozen=True)
class FirstElection:
    may_hold: bool
    reasons: tuple
    interim_report_due: bool
    extension_statement_due: bool


def first_election(eligible_contribution: Mapping[str, int], day_v: str, today: str, last_report: Optional[str]) -> FirstElection:
    """E5: eligible_contribution = cluster -> contribution of the clusters with an eligible voter."""
    reasons = []
    # Fix pass 5 (CG5-5): every contribution is a whole number, zero or more; a malformed one
    # is refused, never dropped silently.
    for c, v in eligible_contribution.items():
        _need(isinstance(c, str) and bool(c), "E5: a cluster is named by non-empty text")
        _need(isinstance(v, int) and not isinstance(v, bool) and v >= 0,
              f"E5: the contribution of cluster {c} must be a whole number, zero or more")
    clusters = {c: v for c, v in eligible_contribution.items() if v > 0}
    total = sum(clusters.values())
    if len(clusters) < FIRST_MIN_CLUSTERS:
        reasons.append(f"E5: {len(clusters)} eligible clusters, {FIRST_MIN_CLUSTERS} needed")
    if total == 0 or max(clusters.values(), default=0) * 10_000 > FIRST_MAX_SHARE_BP * total:
        reasons.append("E5: one cluster holds more than 20% of the contribution")
    may = not reasons
    since_report = (_day(today) - _day(last_report or day_v)).days
    since_v = (_day(today) - _day(day_v)).days
    _need(since_v >= 0, "E5: day V is after today")
    _need(since_report >= 0, "E5: the last interim report is dated after today (#6400: a future date would hide the 60-day report)")
    return FirstElection(may, tuple(reasons), (not may) and since_report >= INTERIM_REPORT_DAYS,
                         (not may) and since_v >= EXTENSION_AFTER_DAYS)


# ======================================================================== E6 ===
def timetable(nomination_opens: str) -> dict:
    start = _day(nomination_opens)
    vote_opens = start + _dt.timedelta(days=NOMINATION_DAYS)
    vote_closes = vote_opens + _dt.timedelta(days=VOTE_DAYS)
    return {"nomination_opens": start.isoformat(), "vote_opens": vote_opens.isoformat(),
            "vote_closes": vote_closes.isoformat(), "tally_within_hours": TALLY_HOURS}


def may_open_election(key_handover_in_progress: bool, bonds_and_checks_done: bool) -> list[str]:
    reasons = []
    if key_handover_in_progress:
        reasons.append("E6: no election during a key handover")
    if not bonds_and_checks_done:
        reasons.append("E6: candidate check and bond come first")
    return reasons


# ======================================================================== E4 ===
@dataclass(frozen=True)
class SeatCount:
    candidate_id: str
    weighted: int
    clusters: int
    passes: bool


@dataclass(frozen=True)
class ElectionResult:
    quorum_met: bool
    counts: tuple  # SeatCount per candidate, in published order
    elected: tuple  # (seat, candidate id)
    skipped_owner_linked: tuple  # candidate ids passed over by E9
    runners_up: tuple  # count-passing, not elected, best first (E7 vacancy list)
    votes_counted: int
    void_counts: tuple = ()  # ((reason, count), ...): ballots not counted, published as counts only
    #: CR3-FIX (2): SV.BALLOT_FORMAT when counted from the chain (count_election_from_chain);
    #: SV.LIST_BALLOT_FORMAT when count_approvals was given approvals by a caller (internal only);
    #: None for a result built by hand. Only SV.BALLOT_FORMAT is published.
    ballot_format: Optional[str] = None
    #: CR3-FIX (1) (an owner ruling): the number of later ballots ignored (the first ballot counts); from the chain.
    duplicates_ignored: int = 0

    def public_dict(self) -> dict:
        """Aggregate only: totals per candidate id, no voter, cluster or ballot.

        Fix pass 6 (F6-E-1): the weighted total is NOT published. With few voting clusters
        and known contributions it names the approving clusters (the weights are integer
        square roots, so a subset sum is easy to find). It stays in the Clerk's private
        record (counts) and can be checked on request; the published order is the count.

        CR3-FIX (2) (#6616): refused (SV.OldBallotFormatError) unless the result was counted from
        the chain in the marked ballot format (count_election_from_chain)."""
        SV.require_ballot_format(self.ballot_format, "the Council result to publish")
        document = self._public_body()
        if self.duplicates_ignored:
            document["duplicates_ignored"] = self.duplicates_ignored  # a number only (an owner ruling)
        return document

    def _public_body(self) -> dict:
        return {
            "quorum_met": self.quorum_met,
            "votes_counted": self.votes_counted,
            "totals": [{"candidate_id": c.candidate_id, "approving_clusters_count": c.clusters,
                        "passes_both_counts": c.passes} for c in self.counts],
            "elected": [{"seat": s, "candidate_id": c} for s, c in self.elected],
            "passed_over_owner_linked": list(self.skipped_owner_linked),
            "vacancy_order": list(self.runners_up),
            "void_ballots": {reason: n for reason, n in self.void_counts},
        }


def publish_election_result(result: ElectionResult, sensitive_values: Iterable[str] | None = None) -> dict:
    """G2 W (owner GO #6821): the Council result in its published form carries the SAME
    aggregate-only stamp as the weekly tally (Tally.public_dict: aggregate_only true, checked by
    sealed_vote.assert_aggregate_only with every voter/cluster id as a sensitive value). The
    private record (OpenedCount / counts) stays with the Clerk for audit.
    GFIX2 review GF-12: fails closed by design - an election with no electorate (no sensitive
    values to check) raises; the aggregate-only check is never skipped."""
    from roa.governance import sealed_vote as SV

    values = [] if sensitive_values is None else [str(item) for item in sensitive_values]
    # GFIX X16: fail closed - the leak check needs the voter/cluster ids; publishing without them
    # cannot prove the document is aggregate-only.
    _need(bool(values), "the Council result is published only with the voter and cluster ids to check against (aggregate-only)")
    document = {**result.public_dict(), "aggregate_only": True}
    SV.assert_aggregate_only(document, values)
    return document


def cluster_weight(contribution: int) -> int:
    """E4: per-cluster weight is the integer square root of its contribution (quadratic cap)."""
    _need(isinstance(contribution, int) and contribution >= 0, "a contribution is a whole number, zero or more")
    return math.isqrt(contribution)


def count_approvals(
    candidates: Sequence[Candidate],
    approvals: Mapping[str, Iterable[str]],
    contribution: Mapping[str, int],
    *,
    full_roll_clusters: int,
    active_roll: Iterable[str],
    active_roll_clusters: int | None = None,
    seats_open: Mapping[str, int] | None = None,
    seated_owner_linked: int = 0,
) -> ElectionResult:
    """E4 + E9. approvals: cluster -> approved candidate ids (one revealed ballot per
    cluster: the sealed_vote reveal check happens before this). contribution: cluster ->
    contribution of the cluster (all its hotkeys summed: splitting hotkeys adds nothing).

    Fix pass 2 (#6400): only clusters on the ACTIVE roll vote (a cluster that has left
    cannot elect the Council with old contribution). Ballots that are not counted are
    void and published as counts per reason (void_counts), never silently dropped.
    active_roll_clusters defaults to the size of active_roll and may not be smaller.
    """
    seats_open = dict(ELECTED_SEATS if seats_open is None else seats_open)
    by_id = {c.candidate_id: c for c in candidates}
    _need(len(by_id) == len(candidates), "a candidate id appears twice")
    _check_owner_linked_count(seated_owner_linked)
    active = _check_rolls(active_roll, full_roll_clusters, active_roll_clusters)
    active_roll_clusters = len(active)
    threshold = ceil_sqrt(full_roll_clusters)
    void: dict = {}
    voting = []
    for cluster in sorted(approvals):
        if cluster not in active:
            void[VOID_NOT_ACTIVE] = void.get(VOID_NOT_ACTIVE, 0) + 1
        elif not _positive_whole(contribution.get(cluster)):
            # Fix pass 4 (CG4-6): a cluster with no contribution, zero, a negative number or
            # anything that is not a whole number is void - it never counts for quorum or for
            # a candidate's cluster count (no padding with empty clusters).
            void[VOID_NO_CONTRIBUTION] = void.get(VOID_NO_CONTRIBUTION, 0) + 1
        elif not set(approvals[cluster]) <= set(by_id):
            # Fix pass 6 (DS6-e2): a ballot that names anyone who is not standing is not
            # readable in the ballot format: void, never counted for quorum. (A ballot that
            # approves nobody is an abstention and still counts for quorum.)
            void[VOID_NOT_STANDING] = void.get(VOID_NOT_STANDING, 0) + 1
        else:
            voting.append(cluster)
    quorum = 10_000 * len(voting) >= QUORUM_BP * active_roll_clusters and len(voting) >= threshold
    weighted = {cid: 0 for cid in by_id}
    clusters = {cid: 0 for cid in by_id}
    for cluster in sorted(voting):
        for cid in set(approvals[cluster]):
            if cid in by_id:
                weighted[cid] += cluster_weight(contribution[cluster])
                clusters[cid] += 1
    counts = []
    for cid in sorted(by_id, key=lambda c: (-weighted[c], -clusters[c], tagged_hash("tie", c.encode()))):
        counts.append(SeatCount(cid, weighted[cid], clusters[cid], quorum and clusters[cid] >= threshold and weighted[cid] > 0))
    # Fix pass 6 (F6-E-3): one pass in the order of the count (charter 3A.6), not seat by
    # seat: the best-placed passing candidate is seated first, whatever its seat.
    elected, skipped, linked = [], [], seated_owner_linked
    filled = {seat: 0 for seat in seats_open}
    for c in counts:
        cand = by_id[c.candidate_id]
        if not c.passes or cand.seat not in filled or filled[cand.seat] >= seats_open[cand.seat]:
            continue
        if cand.owner_linked and linked >= 1:
            skipped.append(c.candidate_id)
            continue
        elected.append((cand.seat, c.candidate_id))
        linked += 1 if cand.owner_linked else 0
        filled[cand.seat] += 1
    taken = {cid for _, cid in elected}
    # Fix pass 6 (F6-E-3): a passed-over owner-linked candidate stays on the vacancy list
    # (CN-CE5: the highest unelected candidate who passed both counts); fill_vacancy
    # applies E9 again at the time of the vacancy.
    runners = tuple(c.candidate_id for c in counts if c.passes and c.candidate_id not in taken)
    # CR3-FIX (2): approvals handed in by a caller - internal only, never published as they are.
    return ElectionResult(quorum, tuple(counts), tuple(elected), tuple(skipped), runners, len(voting),
                          tuple(sorted(void.items())), ballot_format=SV.LIST_BALLOT_FORMAT)


# ======================================================== CR3-FIX (1): from the chain ===
#: The Council ballot line, owner rule an owner ruling item 1: "Council ballot line format 'ROA-C1|<sorted
#: candidate ids, comma-separated>' (prefix alone = abstain)". The prefix, then the approved candidate
#: ids in sorted order, comma-separated, each once; "ROA-C1|" alone approves nobody (an abstention: it
#: counts for quorum, E4). A line in any other shape is not readable in
#: the ballot format and is void (SV.VOID_BAD_LINE), never counted for quorum.
COUNCIL_LINE_PREFIX = "ROA-C1|"
_ID_FORBIDDEN = frozenset("|, \t\r\n")


def council_ballot_line(approved: Iterable[str]) -> str:
    """The one Council ballot line for a set of approved candidate ids (what a voter commits to).

    CR5 (review CR4-05): 'approved' is a collection of ids; one bare string (or bytes) is refused, so
    council_ballot_line("c1") never becomes the letters of the id."""
    _need(not isinstance(approved, (str, bytes, bytearray)),
          "approved is a collection of candidate ids, not one string (pass [\"c1\"] for one id)")
    ids = sorted(set(approved))
    for cid in ids:
        _need(isinstance(cid, str) and cid != "" and not (set(cid) & _ID_FORBIDDEN),
              "a candidate id in a ballot line is non-empty text without '|', ',' or spaces")
    return COUNCIL_LINE_PREFIX + ",".join(ids)


def parse_council_line(line: object) -> tuple:
    """The approved candidate ids of one Council ballot line, or CouncilError when the line is not
    readable in the Council ballot format (council_ballot_line gives the only readable form)."""
    _need(isinstance(line, str) and line.startswith(COUNCIL_LINE_PREFIX), "not a Council ballot line")
    body = line[len(COUNCIL_LINE_PREFIX):]
    ids = tuple(body.split(",")) if body else ()
    _need(all(cid and not (set(cid) & _ID_FORBIDDEN) for cid in ids), "a Council ballot line names an empty id")
    _need(list(ids) == sorted(set(ids)), "a Council ballot line names its ids once each, in sorted order")
    return ids


@dataclass(frozen=True)
class ChainElection:
    """CR3-FIX (1): a Council election counted from the chain. result is published (public_dict);
    reading (tally.CouncilReading: the opened ballots, the reading, the old-format list) is the
    Clerk's private record and is audited with tally.council_audit_from_chain."""

    result: ElectionResult
    reading: object

    def public_dict(self) -> dict:
        return self.result.public_dict()


def count_election_from_chain(
    chain: object,
    scope: str,
    netuid: int,
    reveals: Mapping,
    *,
    candidates: Sequence["Candidate"],
    contribution: Mapping[str, int],
    voting_keys: Mapping[str, str],
    full_roll_clusters: int,
    active_roll: Iterable[str],
    first_block: int,
    last_block: int,
    active_roll_clusters: Optional[int] = None,
    seats_open: Optional[Mapping[str, int]] = None,
    seated_owner_linked: int = 0,
    reveal_deadline_block: Optional[int] = None,
    leaf_secret: Optional[bytes] = None,
    max_blocks: Optional[int] = None,
    oath_hashes: Iterable[str] = (),
    anchor: Optional[tuple] = None,
) -> ChainElection:
    """CR3-FIX (1): THE Council election count. Every ballot is read from the chain by the block
    reader (tally.council_count_from_chain: marked ballots only, #6616; the first ballot counts,
    #6506/#6523; the earlier extrinsic index wins in one block, #6659 option A; identical copies in
    one block count once, #6604; an old-format ballot is refused on its own, #6622), each opened line
    is read in the Council ballot format, and E4/E9 (count_approvals) runs on the result.

    voting_keys: cluster id -> its ONE voting hotkey (PC-17, #6604 item 1); a write from any other
    hotkey is not a Council ballot. reveals: cluster id -> its reveal(s) (the voter of a Council
    ballot is the cluster). The void ballots of the sealed-vote layer (not revealed, mismatch, late,
    not on the roll, old format) and the lines that are not readable (SV.VOID_BAD_LINE) are added to
    the published void counts; none counts for quorum.

    CR6: anchor (chain.check_anchor; refused at entry when malformed) is passed to the block reader, for a
    count run more than chain.MAX_ANCHOR_WALK blocks after the window. The deadline is recorded in the
    reading (SV.OpenedCount.reveal_deadline_block).

    CR6 (review CR5-07) one void per voter, and #6622: every exclusion path voids that ballot only - the
    sealed layer (not revealed / mismatch / late / not on the roll / old format), the line reader
    (SV.VOID_BAD_LINE) and count_approvals (not on the active roll, no contribution, a candidate not
    standing) each record ONE void for that voter and the count goes on (#6622: only that ballot is
    refused). The accounting check below (votes + voids == voters with a record, and count_approvals'
    own votes + voids == the approvals it was given) can therefore fail only on an engine defect that
    drops a voter WITHOUT a void; such a drop always changes votes_counted (quorum, published), so it
    raises CouncilAccountingError instead of publishing a result that silently left a voter out."""
    from roa.common.chain import check_anchor

    from . import tally as _tally  # the chain path; council.py itself stays pure rules

    anchor = check_anchor(anchor)
    owners: dict = {}
    for cluster, hotkey in voting_keys.items():
        _need(isinstance(hotkey, str) and hotkey != "", "a voting key is a hotkey address")
        _need(hotkey not in owners, "one hotkey is the voting key of two clusters (PC-17: one key each)")
        owners[hotkey] = cluster
    roll = sorted(set(active_roll))
    kwargs = {} if max_blocks is None else {"max_blocks": max_blocks}
    reading = _tally.council_count_from_chain(
        chain,
        scope,
        netuid,
        reveals,
        roll=roll,
        first_block=first_block,
        last_block=last_block,
        voter_of=owners.get,
        reveal_deadline_block=reveal_deadline_block,
        leaf_secret=leaf_secret,
        oath_hashes=oath_hashes,
        anchor=anchor,
        **kwargs,
    )
    approvals: dict = {}
    void: dict = {}
    seen: set = set()
    for ballot in reading.counted.opened:
        # CR5 (review CR4-03): one record, so at most one void, per voter.
        if ballot.voter in seen:
            raise CouncilAccountingError("a Council voter has two ballot records")
        seen.add(ballot.voter)
        if ballot.void_reason is not None:
            void[ballot.void_reason] = void.get(ballot.void_reason, 0) + 1
            continue
        try:
            approvals[ballot.voter] = parse_council_line(ballot.line)
        except CouncilError:
            void[SV.VOID_BAD_LINE] = void.get(SV.VOID_BAD_LINE, 0) + 1
    result = count_approvals(
        candidates,
        approvals,
        contribution,
        full_roll_clusters=full_roll_clusters,
        active_roll=roll,
        active_roll_clusters=active_roll_clusters,
        seats_open=seats_open,
        seated_owner_linked=seated_owner_linked,
    )
    if result.votes_counted + sum(number for _reason, number in result.void_counts) != len(approvals):
        raise CouncilAccountingError(
            "count_approvals did not count every readable ballot once, as a vote or as one void: a voter would be "
            "dropped without a void, which changes votes_counted (quorum, published)")
    for reason, number in result.void_counts:
        # count_approvals voids only voters in 'approvals', and a voter is in 'approvals' only when the
        # sealed layer did NOT void it, so the two void sets are disjoint (one void per voter).
        void[reason] = void.get(reason, 0) + number
    # CR5 (review CR4-03): every voter with a record is counted once - as a vote or as one void.
    if result.votes_counted + sum(void.values()) != len(seen):
        raise CouncilAccountingError("the Council void counts do not give one void per voter")
    result = replace(
        result,
        void_counts=tuple(sorted(void.items())),
        ballot_format=reading.reading.ballot_format,
        duplicates_ignored=len(reading.counted.duplicates),
    )
    return ChainElection(result=result, reading=reading)


def _check_owner_linked_count(seated_owner_linked: object) -> None:
    """Fix pass 6 (DS6-e1): E9 allows at most one owner-linked member, so the number already
    seated is 0 or 1 (a whole number, never true/false and never negative)."""
    _need(isinstance(seated_owner_linked, int) and not isinstance(seated_owner_linked, bool)
          and 0 <= seated_owner_linked <= 1, "E9: seated_owner_linked is 0 or 1 (at most one owner-linked member)")


def _positive_whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _check_rolls(active_roll: Iterable[str], full_roll_clusters: int, active_roll_clusters: int | None) -> set:
    """Fix pass 3 (CG3-7): the roll numbers are cross-checked, never trusted one by one:
    full_roll_clusters >= active_roll_clusters == len(active_roll). A caller cannot shrink
    the active roll to meet quorum or undersize the full roll to lower the threshold."""
    roll = list(active_roll)
    active = set(roll)
    _need(len(active) == len(roll), "a cluster appears twice on the active roll")
    if active_roll_clusters is None:
        active_roll_clusters = len(active)
    _need(isinstance(active_roll_clusters, int) and not isinstance(active_roll_clusters, bool), "active_roll_clusters is a whole number")
    _need(isinstance(full_roll_clusters, int) and not isinstance(full_roll_clusters, bool), "full_roll_clusters is a whole number")
    _need(active_roll_clusters == len(active), "active_roll_clusters must equal the number of clusters on the active roll")
    _need(full_roll_clusters >= active_roll_clusters, "full_roll_clusters is smaller than the active roll")
    _need(len(active) >= 1, "the active roll is empty")
    return active


# ======================================================================== E7 ===
def recall_passes(
    yes_clusters: Mapping[str, int],
    no_clusters: Mapping[str, int],
    *,
    full_roll_clusters: int,
    active_roll: Iterable[str],
    active_roll_clusters: int | None = None,
) -> bool:
    """E7: 2/3 on both counts (weighted and clusters) + quorum. Maps: cluster -> contribution.

    Fix pass 3 (CG3-7): the active roll itself is given; a voter outside it, or with zero
    contribution, is refused (CouncilError) - no inactive cluster pads the cluster count."""
    active = _check_rolls(active_roll, full_roll_clusters, active_roll_clusters)
    active_roll_clusters = len(active)
    voters = set(yes_clusters) | set(no_clusters)
    _need(not set(yes_clusters) & set(no_clusters), "a cluster votes once")
    outside = sorted(voters - active)
    _need(not outside, "a recall voter is not on the active roll")
    for value in list(yes_clusters.values()) + list(no_clusters.values()):
        _need(isinstance(value, int) and not isinstance(value, bool) and value > 0, "a recall voter has no contribution")
    threshold = ceil_sqrt(full_roll_clusters)
    if 10_000 * len(voters) < QUORUM_BP * active_roll_clusters or len(voters) < threshold:
        return False
    w_yes = sum(cluster_weight(v) for v in yes_clusters.values())
    w_all = w_yes + sum(cluster_weight(v) for v in no_clusters.values())
    return (RECALL_DEN * len(yes_clusters) >= RECALL_NUM * len(voters)
            and w_all > 0 and RECALL_DEN * w_yes >= RECALL_NUM * w_all)


def removal_for_cause(votes_for: int, other_members: int, conflicted: int) -> bool:
    """E7: 3 of the other 4; 2 of 3 when one of them is conflicted. Fix pass 2 (#6400): a
    vacant seat leaves 3 others, and removal must still work exactly then: the need is
    two thirds of the members who may vote, rounded up (4 -> 3, 3 -> 2, 2 -> 2)."""
    # Fix pass 6 (DS6-e3): every count is a whole number, never true/false.
    _need(all(isinstance(n, int) and not isinstance(n, bool) for n in (votes_for, other_members, conflicted)),
          "removal counts are whole numbers")
    _need(other_members in (COUNCIL_SIZE - 1, COUNCIL_SIZE - 2), "removal for cause is decided by the other 4 members (3 when a seat is vacant)")
    _need(conflicted in (0, 1), "at most one conflicted member may be set aside")
    eligible = other_members - conflicted
    _need(eligible >= 2, "fewer than 2 members may vote on a removal: a by-election comes first")
    _need(0 <= votes_for <= eligible, "more votes than members who may vote")
    return 3 * votes_for >= 2 * eligible


def fill_vacancy(seat: str, runners_up: Sequence[str], candidates: Mapping[str, Candidate], *, interim_holder: Optional[str],
                 seated_owner_linked: int) -> dict:
    """E7: the highest count-passing unelected candidate for that seat, else a by-election."""
    _check_owner_linked_count(seated_owner_linked)
    for cid in runners_up:
        cand = candidates[cid]
        if cand.seat != seat or cid == interim_holder:
            continue
        if cand.owner_linked and seated_owner_linked >= 1:
            continue
        return {"seat": seat, "filled_by": cid, "by_election": False}
    return {"seat": seat, "filled_by": None, "by_election": True}


# ===================================================================== E9 / N12 ===
@dataclass(frozen=True)
class Member:
    member_id: str
    seat: str
    elected: bool  # False = an interim act holder, never counted as seated
    owner_linked: bool = False
    kind: str = KIND_HUMAN
    #: Fix pass 6 (F6-E-4): the member's cluster, when known; a member whose cluster is a
    #: party's cluster never judges that appeal.
    cluster: Optional[str] = None


def council_seated(members: Sequence[Member]) -> tuple[bool, list[str]]:
    """E9 + N12: the Council acts as seated only with >= 3 elected human members, at most 1
    owner-linked, at least 2 not owner-linked. An interim holder alone is never seated."""
    reasons = []
    elected = [m for m in members if m.elected and m.kind == KIND_HUMAN]
    if any(m.kind != KIND_HUMAN for m in members):
        reasons.append("E1: an AI holds no seat")
    if len(elected) < 3:
        reasons.append(f"N12: {len(elected)} elected members, 3 needed to act as seated")
    if sum(1 for m in elected if m.owner_linked) > 1:
        reasons.append("E9: more than one owner-linked member")
    if sum(1 for m in elected if not m.owner_linked) < 2:
        reasons.append("E9: fewer than 2 members who are not owner-linked")
    return (not reasons, reasons)


def may_sign(member: Member) -> bool:
    """AI judges never sign; an interim holder signs only as a published interim act."""
    return member.kind == KIND_HUMAN


# ======================================================================== E8 ===
@dataclass(frozen=True)
class Appeal:
    appeal_id: str
    parties: tuple  # member ids or cluster ids of the parties
    owner_linked_case: bool = False


@dataclass(frozen=True)
class AppealRoute:
    decided_by: str  # "interim-holder" | "council" | "bench-panel"
    deciders: tuple
    published_as: str


def appeal_route(
    appeal: Appeal,
    *,
    seated: bool,
    interim_holder: Optional[str],
    council: Sequence[Member],
    council_votes: Optional[Mapping[str, bool]],
    bench: Mapping[str, str],
    seed: str,
    appointees: Mapping[str, str] | None = None,
    bench_owner_linked: Iterable[str] = (),
) -> AppealRoute:
    """E8 option B.

    council_votes: member id -> True (for) / False (against); None when the Council could
    not meet (blocked). Fix pass 2 (#6400): only votes of members who may judge count - a
    party's vote, an AI's, an unelected holder's or (owner-linked case) an owner-linked
    member's are set aside - and 3 such votes for are needed.
    appointees: bench member -> who appointed it (a party's appointee never sits).
    bench_owner_linked: bench members who are owner-linked (the published test); they never
    sit on an owner-linked case. A bench member from a party's cluster never sits.
    Interim (not seated): the interim holder decides as a published interim act, except an
    owner-linked case, which goes straight to a bench panel without the interim holder.
    """
    excluded = set(appeal.parties) | {m for m, who in (appointees or {}).items() if who in appeal.parties}
    member_clusters = {m.cluster for m in council if m.cluster}
    party_clusters = {bench[p] for p in appeal.parties if p in bench} | {p for p in appeal.parties if p in set(bench.values())}
    # Fix pass 6 (F6-E-4): a party's cluster is also known from a councillor who is a party,
    # or from a party named by its cluster id.
    party_clusters |= {m.cluster for m in council if m.member_id in appeal.parties and m.cluster}
    party_clusters |= {p for p in appeal.parties if p in member_clusters}
    if appeal.owner_linked_case:
        excluded |= {m.member_id for m in council if m.owner_linked} | set(bench_owner_linked)
        if interim_holder is not None:
            excluded.add(interim_holder)  # fix pass 6 (F6-E-4): never on an owner-linked case, seated or not
    if not seated:
        _need(interim_holder is not None, "no seated Council and no interim holder")
        if not appeal.owner_linked_case:
            return AppealRoute("interim-holder", (interim_holder,), "interim act (published)")
        excluded.add(interim_holder)
        panel = draw_one_per_cluster(seed, "appeal:" + appeal.appeal_id, bench, PANEL_SIZE,
                                     exclude_clusters=party_clusters, exclude_members=excluded)
        return AppealRoute("bench-panel", tuple(panel), "bench panel of 3 (owner-linked case while interim)")
    judges = [m for m in council if m.elected and m.kind == KIND_HUMAN and m.member_id not in excluded
              and not (m.cluster is not None and m.cluster in party_clusters)
              and not (appeal.owner_linked_case and m.owner_linked)]
    judge_ids = {m.member_id for m in judges}
    if council_votes is not None:
        _need(isinstance(council_votes, Mapping), "council_votes is member id -> true or false")
        votes_for = sum(1 for member, vote in council_votes.items() if member in judge_ids and vote is True)
        if votes_for >= 3 and len(judges) >= 3:
            return AppealRoute("council", tuple(sorted(judge_ids)), "Council decision 3 of 5")
    panel = draw_one_per_cluster(seed, "appeal:" + appeal.appeal_id, bench, PANEL_SIZE,
                                 exclude_clusters=party_clusters, exclude_members=excluded)
    return AppealRoute("bench-panel", tuple(panel), "bench panel of 3")


VETOER_INTERIM = "interim-holder"
VETOER_ENTITY = "entity"
VETOERS = (VETOER_INTERIM, VETOER_ENTITY)


def assert_ai_judges_off_council(council_seats: Iterable[str], ai_judge_keys: Iterable[str]) -> None:
    """N20 (owner answer #6826 item 2): AI judges decide P1 appeals only, by signed review
    votes; they never hold a Council seat or a signer key."""
    _need(not (set(council_seats) & set(ai_judge_keys)), "N20: an AI judge never holds a Council seat")


HANDOVER_SCHEMA = "roa.handover/1"
#: G4: roles only the interim holder held before the handover; a key kept in one of them after the
#: handover is a forgotten interim key (GFIX X13).
OWNER_ONLY_ROLES = ("owner-key", "treasury")
#: GFIX2 review GF-08: the fixed signer-role vocabulary; an unknown role (e.g. "Treasury", "owner")
#: is refused so an owner-only role cannot hide under another spelling.
SIGNER_ROLES = ("record-signer", "treasury", "owner-key", "clerk", "council-signer", "entity-signer")


def handover_done_on(handover_record: Mapping | None, today: str) -> bool:
    """G4 (GFIX X13): whether the published handover is in force on today, read from the
    published handover record {"schema": "roa.handover/1", "handover_day": YYYY-MM-DD,
    "sha256": hex} - never from a typed flag. None = no handover published."""
    if handover_record is None:
        return False
    _need(isinstance(handover_record, Mapping) and handover_record.get("schema") == HANDOVER_SCHEMA,
          "G4: the handover record is a roa.handover/1 record")
    sha = handover_record.get("sha256")
    _need(isinstance(sha, str) and len(sha) == 64 and all(ch in "0123456789abcdef" for ch in sha), "G4: the handover record names its sha256")
    import datetime as _dt

    try:
        day = _dt.date.fromisoformat(str(handover_record.get("handover_day")))
        now = _dt.date.fromisoformat(str(today))
    except ValueError:
        raise CouncilError("G4: days are written YYYY-MM-DD") from None
    return day <= now


def owner_veto_allowed(
    cause: str,
    *,
    overrides_welfare_vote: bool,
    published_within_hours: int,
    handover_done: bool | None = None,
    vetoer: str = "interim-holder",
    handover_record: Mapping | None = None,
    today: str | None = None,
) -> list[str]:
    """E8: the safety veto only on the written list, published within 24 h, never over a Welfare vote.

    G4 (#6817; owner answer #6826 item 1): after the published handover the interim holder's
    personal veto ends; the Entity keeps the E8 SAFETY veto (Constitution 14.1) under the
    same three E8 limits. Before the handover the Entity has no veto of its own.

    GFIX X13: the handover state comes from the published handover record (handover_record +
    today, handover_done_on) where the caller has it; a typed handover_done must then agree.
    Without either the state is "before the handover" (the interim period).
    GFIX2: kept for old callers; the first real caller passes handover_record + today (OPEN)."""
    if handover_record is not None or today is not None:
        _need(today is not None, "G4: give today with the handover record")
        from_record = handover_done_on(handover_record, today)
        _need(handover_done is None or handover_done == from_record, "G4: handover_done disagrees with the published handover record")
        handover_done = from_record
    if handover_done is None:
        handover_done = False
    _need(isinstance(handover_done, bool), "handover_done is true or false")
    _need(vetoer in VETOERS, "vetoer is 'interim-holder' or 'entity'")
    reasons = []
    if vetoer == VETOER_INTERIM and handover_done:
        reasons.append("G4: the interim holder's personal veto ended at the published handover (the Entity keeps the E8 safety veto)")
    if vetoer == VETOER_ENTITY and not handover_done:
        reasons.append("G4: the Entity's E8 safety veto starts at the published handover")
    if cause not in VETO_CAUSES:
        reasons.append("E8: the veto is only for key compromise, chain incident or a binding legal order")
    if overrides_welfare_vote:
        reasons.append("E8: the veto never overrides a Welfare-vote result")
    if published_within_hours > VETO_PUBLISH_HOURS:
        reasons.append("E8: the veto and its reasons are published within 24 hours")
    return reasons


@dataclass(frozen=True)
class HandoverSigners:
    """G4 (#6817): the signer set after the published handover (Constitution 1.3, 8.3, 14.1,
    17.2). Addresses only; no names. owner_left is True once no key of the interim holder is
    in the set."""

    signers: tuple  # ((address, role), ...) sorted
    removed: tuple  # interim-holder addresses taken out of the set
    owner_left: bool

    def to_dict(self) -> dict:
        return {"signers": [list(item) for item in self.signers], "removed_count": len(self.removed), "owner_left": self.owner_left}


def handover_signer_set(
    signers: Mapping[str, str],
    interim_holder_keys: Iterable[str],
    entity_signers: Mapping[str, str],
    ai_judge_keys: Iterable[str] = (),
) -> HandoverSigners:
    """G4: at the published handover every key of the interim holder leaves the signer set
    (record signer, Treasury, owner key) and the Entity's authorised signers come in. An
    Entity signer that is an interim-holder key is refused: the holder keeps no signer seat
    and no Treasury key after the handover (Constitution 8.3, 17.2)."""
    interim = set(interim_holder_keys)
    _need(bool(interim), "G4: name the interim holder's keys that leave the signer set")
    unknown = sorted({role for role in list(signers.values()) + list(entity_signers.values()) if role not in SIGNER_ROLES})
    _need(not unknown, "G4: unknown signer role(s): " + ", ".join(map(str, unknown)) + " (roles: " + ", ".join(SIGNER_ROLES) + ")")
    _need(bool(entity_signers), "G4: the Entity names its authorised signers at the handover")
    clash = interim & set(entity_signers)
    _need(not clash, "G4: an interim-holder key may not be an Entity signer after the handover")
    # N20 (owner answer an owner ruling item 2): AI judges never hold a signer key.
    _need(not (set(ai_judge_keys) & (set(entity_signers) | set(signers))), "N20: an AI judge key never holds a signer seat")
    kept = {address: role for address, role in signers.items() if address not in interim}
    for address, role in entity_signers.items():
        _need(kept.get(address, role) == role, "G4: one key holds one signer role")
        kept[address] = role
    # GFIX X13: a key left in an owner-only role that the Entity did not name is a forgotten
    # interim-holder key: refused, so a key missing from interim_holder_keys is caught.
    stale = sorted(address for address, role in kept.items() if role in OWNER_ONLY_ROLES and address not in entity_signers)
    _need(not stale, "G4: a key keeps an owner-only role (owner key or Treasury) that the Entity did not name: list it as an interim-holder key")
    removed = tuple(sorted(address for address in signers if address in interim))
    return HandoverSigners(tuple(sorted(kept.items())), removed, not (interim & set(kept)))