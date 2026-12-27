"""Anti-self-dealing rules.

Self-dealing is the first attack on a marketplace that pays for trade: one party buys
from itself to collect the reward on both sides. The rules below decide how much of
each settled job COUNTS. They never change what was paid, and they never punish; they
report, and the penalty ladder (roa.economy.policing) decides.

Rules, applied in this order to every settled job in the window

    R1 related parties      buyer and supplier are the same party by the member list
                            (same hotkey, same coldkey, same declared operator group):
                            the job counts for nobody
    R2 funding trail        one side funded the other side's wallet (edges supplied by a
                            chain reader): the job counts for nobody
    R3 quality gate         a delivery marked below the gate counts for nobody
    R4 rate ceiling         a job counts up to a multiple of its kind's published rate
    R5 trading in a ring    A buys from B and B buys from A, A -> B -> C -> A, or (v3.1)
                            A -> B -> C -> D -> A: the volume that goes round is netted
                            out (rings of up to cycle_max_len = 4 parties)
    R6 one counterparty     open trade with one counterparty counts up to a set share of
                            the member's whole counted value, on each side

Seeded jobs (Treasury money) and jobs from vetted buyers are "trusted demand": R5 and
R6 do not apply to them, because the payer is known not to be the supplier.

One more rule lives in scoring, because it needs the value of the epoch's emission:

    R7 tax-backed ceiling   what a member earns from OPEN trade can never be more than a
                            set multiple of the tax that trade paid. At 1.0 x, a party
                            trading with itself cannot earn more than it paid in.

What these rules cannot see: two parties with separate keys, separate funding and no
ring between them, who agree in private. That case is left to the audits of deliveries
by the judges, to the tax-backed ceiling, and to complaints with evidence.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Iterable, Mapping, Sequence

from roa.economy.market import CLASS_OPEN, SettledJob
from roa.economy.members import Members
from roa.economy.params import BP, RAIL_ESCROW, RAIL_FEE, EconomyParams

RULE_RELATED = "R1-related"
RULE_FUNDING = "R2-funding-trail"
RULE_QUALITY = "R3-quality-gate"
RULE_RATE = "R4-rate-ceiling"
RULE_RING = "R5-ring"
RULE_PAIR = "R6-one-counterparty"
RULE_FEE = "R0-rail-f-fee"  # RAIL-F (an owner ruling): a Rail F job without a credited Treasury fee counts for nobody
RULE_TWO_KEYS = "R9-two-keys"  # DEFS (an owner ruling, J1): no customer key for the work (money only)
RULE_CATEGORY = "R10-wrong-category"  # DEFS J7: wrong category in an ENFORCED category
RULE_CATEGORY_FLAG = "R10-category-flag"  # DEFS J7: flag only (credit kept)
RULE_DIRECT_AWARD = "R8-direct-award"  # SD1: doc 09 11.2/11.3, fewer than 3 bidding clusters -> a = 0.5
FLAG_PRICE = "F-price-3x-median"  # SD1: doc 09 11.3 price check; a flag for the Verifiers, counts are unchanged

# SD1 (F2): doc 09 11.2 "the funding graph within 3 hops in 30 days"
FUNDING_MAX_HOPS = 3
FUNDING_WINDOW_DAYS = 30
# SD1: doc 09 11.2 "Bids from one cluster count as one. Fewer than 3 clusters is a direct award (a = 0.5)"
OPEN_DRAW_MIN_CLUSTERS = 3
DIRECT_AWARD_FACTOR_BP = 5000
# SD1: doc 09 11.3 "jobs above 3x the category median per judged unit are flagged for the Verifiers"
PRICE_FLAG_MULTIPLE = 3
PRICE_FLAG_MIN_JOBS = 3  # [GDC] a median of fewer than 3 jobs in a category is not a price


@dataclass(frozen=True)
class CountedJob:
    """A settled job and what it counts for on each side, in micro-dollars."""

    job: SettledJob
    supply_usd_micro: int
    demand_usd_micro: int
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job.job_id,
            "gross_usd_micro": self.job.gross_usd_micro,
            "supply_usd_micro": self.supply_usd_micro,
            "demand_usd_micro": self.demand_usd_micro,
            "reasons": list(self.reasons),
        }


def _identities(members: Members, address: str | None) -> set[str]:
    if address is None:
        return set()
    member = members.get(address)
    if member is None and hasattr(members, "by_hotkey_key"):
        member = members.by_hotkey_key(address)  # DEFS fix5: any SS58 encoding of a member hotkey
    return {address} if member is None else {address, member.hotkey, member.coldkey}


def _demand_party(job: SettledJob) -> str:
    """The party on the paying side for ring and counterparty rules."""
    return job.credit_to or job.poster


def _cluster(members: Members, address: str) -> str:
    """The Operator cluster a party belongs to (CN-MI19 nets flows between clusters): its
    declared operator group, else its coldkey, else the bare address."""
    member = members.get(address)
    if member is None:
        return f"addr:{address}"
    if member.operator_group:
        return f"group:{member.operator_group}"
    return f"coldkey:{member.coldkey}"


cluster_of = _cluster  # public name (economy/contribution.py caps per Operator cluster)


_EDGE_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EDGE_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _edge_day(stamp: Any) -> _dt.date:
    return _dt.date.fromisoformat(str(stamp)[:10])


#: G11 (an owner ruling): a RECEIVED transfer links the wallet that received it only when it was at
#: least USD 25 and the wallet then spent from it (anti-dust). A transfer the wallet MADE itself
#: always links it. Owner number.
FUNDING_MIN_RECEIVED_USD_MICRO = 25_000_000


def edge_is_measured(edge: Sequence[Any]) -> bool:
    """G11: a measured edge [from, to, utc, usd_micro] or [from, to, utc, usd_micro, spent]
    carries direction, a full UTC time and the USD value (the chain reader's form)."""
    return len(edge) in (4, 5)


def require_measured(edges: Iterable[Sequence[Any]], where: str) -> None:
    """G11 (#6929): on mainnet / a live market every funding edge must be measured; an
    unmeasured [a, b] / [a, b, t] edge cannot be checked against the anti-dust rule."""
    for edge in edges:
        if not edge_is_measured(normalise_edge(edge)):
            raise ValueError(f"{where}: a funding edge without direction, time and USD value cannot be checked "
                             "against the anti-dust rule (#6929); the chain reader gives [from, to, utc, usd_micro]")


def normalise_edge(edge: Any) -> tuple[Any, ...]:
    """G9 (review G-02, review G-12): the ONE form of a funding edge. [a, b] is an untimed edge
    (it counts always); [a, b, t] is timed, t a UTC day "YYYY-MM-DD" or a UTC time
    "YYYY-MM-DDTHH:MM:SSZ". A None time, a number, a malformed or unreal time, or any other
    shape is refused with ValueError (write [a, b] when the time is not known). Returns a tuple
    that serialises and rebuilds to itself.

    G11 (#6929): the MEASURED form [from, to, utc, usd_micro] or [from, to, utc, usd_micro,
    spent] - from SENT usd_micro to `to` at the full UTC time utc; spent (bool, optional) says
    whether `to` spent from its wallet after it (when absent it is read from the later edges
    `to` sent). The unmeasured forms keep their old meaning (a link both ways) and are refused
    on mainnet / a live market (require_measured)."""
    if isinstance(edge, (str, bytes)) or not isinstance(edge, (tuple, list)) or len(edge) not in (2, 3, 4, 5):
        raise ValueError("a funding edge is [a, b], [a, b, utc], [from, to, utc, usd_micro] or [from, to, utc, usd_micro, spent]")
    a, b = edge[0], edge[1]
    if not (isinstance(a, str) and a and isinstance(b, str) and b):
        raise ValueError("a funding edge names two addresses")
    if len(edge) == 2:
        return (a, b)
    stamp = edge[2]
    if len(edge) in (4, 5):
        if not isinstance(stamp, str) or not _EDGE_UTC.match(stamp):
            raise ValueError("a measured funding edge has a full UTC time YYYY-MM-DDTHH:MM:SSZ")
        try:
            _dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            raise ValueError("a funding edge time is not a real time") from None
        usd = edge[3]
        if isinstance(usd, bool) or not isinstance(usd, int) or usd < 0:
            raise ValueError("a measured funding edge has a whole USD micro value of 0 or more")
        if len(edge) == 5:
            if not isinstance(edge[4], bool):
                raise ValueError("the spent flag of a funding edge is true or false")
            return (a, b, stamp, usd, edge[4])
        return (a, b, stamp, usd)
    if not isinstance(stamp, str) or not (_EDGE_DAY.match(stamp) or _EDGE_UTC.match(stamp)):
        raise ValueError("a funding edge time is a UTC day or UTC time string; write [a, b] when it is not known (null is refused)")
    try:
        if len(stamp) == 10:
            _dt.date.fromisoformat(stamp)
        else:
            _dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValueError("a funding edge time is not a real time") from None
    return (a, b, stamp)


def _pair_total(edge: tuple[Any, ...], measured: Sequence[tuple[Any, ...]]) -> int:
    """G13 (review G12-04 A): the value one sender sent one receiver over all measured edges in
    the window (slices under USD 25 are summed, so value cut in slices is still seen)."""
    return sum(int(e[3]) for e in measured if e[0] == edge[0] and e[1] == edge[1])


def _received_counts(edge: tuple[Any, ...], measured: Sequence[tuple[Any, ...]]) -> bool:
    """G11 (#6929): does a measured transfer link its RECEIVER? Only when it was at least
    USD 25 and the receiver spent from its wallet afterwards (explicit flag, else a later
    measured transfer the receiver sent, among the edges given).
    G13 (review G12-04 A): "at least USD 25" is the SUM of what this sender sent this receiver
    in the window, not one edge alone."""
    if edge[3] < FUNDING_MIN_RECEIVED_USD_MICRO and _pair_total(edge, measured) < FUNDING_MIN_RECEIVED_USD_MICRO:
        return False
    if len(edge) == 5:
        return bool(edge[4])
    # G13 owner ruling: spent = sent out to anyone OTHER than the original sender
    return any(other[0] == edge[1] and other[1] != edge[0] and other[2] > edge[2] for other in measured)


def _fanout_pairs(measured: Sequence[tuple[Any, ...]]) -> set[tuple[str, str]]:
    """Rail F build (review G13-09): value fanned out through SEVERAL middle wallets. For a sender A
    and a final receiver R, the value that reached R through A's first-hop receivers M is summed
    over all M: per middle the smaller of what A sent M and what M sent R at or after A's first
    transfer to M (a middle cannot pass on more than it got from A). When that sum is at least
    USD 25 and R spent from its wallet afterwards (to anyone other than A and those middles), A and
    R are linked like a strong transfer. Bounded: exactly two hops, measured edges only; edges are
    indexed by sender once, so the work is O(sum over senders of out-degree x the middles'
    out-degree). It only ADDS links. Rail F FIX-2 (RF-08): an explicit spent flag on the middles'
    transfers to R wins (as in the direct rule), and a middle that passed on nothing is not counted."""
    out_sum: dict[tuple[str, str], int] = {}
    first: dict[tuple[str, str], str] = {}
    by_sender: dict[str, set[str]] = {}
    edges_of: dict[str, list[tuple[Any, ...]]] = {}
    for e in measured:
        edges_of.setdefault(str(e[0]), []).append(e)
    for e in measured:
        a, b = str(e[0]), str(e[1])
        if a == b:
            continue
        out_sum[(a, b)] = out_sum.get((a, b), 0) + int(e[3])
        if (a, b) not in first or str(e[2]) < first[(a, b)]:
            first[(a, b)] = str(e[2])
        by_sender.setdefault(a, set()).add(b)
    pairs: set[tuple[str, str]] = set()
    for a in sorted(by_sender):
        middles = by_sender[a]
        reach: dict[str, int] = {}
        via: dict[str, set[str]] = {}
        for m in sorted(middles):
            got = out_sum[(a, m)]
            if got <= 0:
                continue
            since = first[(a, m)]
            onward: dict[str, int] = {}
            for e in edges_of.get(m, ()):
                if str(e[1]) not in (a, m) and str(e[2]) >= since:
                    onward[str(e[1])] = onward.get(str(e[1]), 0) + int(e[3])
            for r, value in onward.items():
                if min(got, value) <= 0:
                    continue  # passed on nothing: not a middle
                reach[r] = reach.get(r, 0) + min(got, value)
                via.setdefault(r, set()).add(m)
        for r, value in reach.items():
            if len(via[r]) < 2 or value < FUNDING_MIN_RECEIVED_USD_MICRO:
                continue  # one middle wallet: already covered by the per-pair sums
            arrived = min(first[(m, r)] for m in via[r] if (m, r) in first)
            skip = {a} | via[r]
            flags = [bool(e[4]) for m in via[r] for e in edges_of.get(m, ()) if len(e) == 5 and str(e[1]) == r]
            if any(flags):
                pairs.add((a, r))
                continue
            if flags:
                continue  # an explicit spent=false wins, as in the direct rule
            if any(str(o[1]) not in skip and str(o[2]) > arrived for o in edges_of.get(r, ())):
                pairs.add((a, r))
    return pairs


def _edge_in_window(edge: tuple[Any, ...], end: _dt.date | None, last: _dt.date | None, window_days: int,
                    close_utc: str | None) -> bool:
    if len(edge) == 2:
        return True
    if close_utc is not None:
        # G11 (review G10-02, an owner ruling "clusters frozen exactly at bid close"): a full-time edge
        # counts only at or before the close second; a day-only edge only on a day BEFORE the close
        # day (its time on the close day is unknown, so it cannot be placed before the close).
        stamp = str(edge[2])
        if len(stamp) == 10:
            if stamp >= close_utc[:10]:
                return False
        elif stamp > close_utc:
            return False
    if end is None or last is None:
        return True
    day = _edge_day(edge[2])
    return not (day < end - _dt.timedelta(days=window_days) or day > last)


def funding_links(
    funding_edges: Iterable[Sequence[Any]],
    as_of: str | None = None,
    max_hops: int = FUNDING_MAX_HOPS,
    window_days: int = FUNDING_WINDOW_DAYS,
    until: str | None = None,
    *,
    close_utc: str | None = None,
    strong_only: bool = False,
) -> dict[str, set[str]]:
    """SD1 (F2): who is linked to whom by the funding graph within max_hops transfers.

    An edge is (a, b) or (a, b, utc) (normalise_edge; any other form raises ValueError). A
    timestamped edge counts when its day is from window_days before as_of up to as_of, or up
    to until when until is later (G9: money sent back after the job settled, up to the scoring
    day, is seen). An edge without a time counts always (the chain reader's direct edges, as
    before). Direction is ignored: X funded Y and Y funded X link the same two parties.
    Returns address -> the addresses reachable in 1..max_hops hops (bounded breadth-first
    walk; never the address itself).

    G11 (an owner ruling, anti-dust): a MEASURED edge (normalise_edge) is STRONG when its receiver
    took at least USD 25 and spent from it; a strong edge links both ends at any hop, like an
    unmeasured edge. A weak measured edge (dust, or never spent) links only the wallet that MADE
    it: it is used only as a first hop out of its own sender, and the pair (sender, receiver) is
    then linked both ways for the pair rules (R2, a bidder against the poster). A weak edge never
    carries a link through to a third wallet, so an outsider's dust cannot tie two honest wallets
    together. strong_only=True leaves weak edges out entirely: the CLUSTER merge (draw, caps, R5)
    is built on strong links only, so a dust sender cannot drag honest wallets into one cluster.
    close_utc: only edges at or before that second count (the draw is frozen at bid close)."""
    end = None if as_of is None else _edge_day(as_of)
    last = end
    if end is not None and until is not None and _edge_day(until) > end:
        last = _edge_day(until)
    edges = [normalise_edge(raw) for raw in funding_edges]
    edges = [e for e in edges if _edge_in_window(e, end, last, window_days, close_utc)]
    measured = [e for e in edges if edge_is_measured(e)]
    graph: dict[str, set[str]] = {}  # strong links, both ways
    own: dict[str, set[str]] = {}  # weak links, only out of the wallet that made the transfer
    for edge in edges:
        a, b = edge[0], edge[1]
        if a == b:
            continue
        if edge_is_measured(edge) and not _received_counts(edge, measured):
            if not strong_only:
                own.setdefault(a, set()).add(b)
            continue
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
    for a, b in sorted(_fanout_pairs(measured)):  # Rail F build (review G13-09): fan-out through middles
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
    links: dict[str, set[str]] = {}
    for start in sorted(set(graph) | set(own)):
        seen = {start}
        frontier = {start}
        for hop in range(max_hops):
            nxt = {n for node in frontier for n in graph.get(node, ()) if n not in seen}
            if hop == 0:
                nxt |= {n for n in own.get(start, ()) if n not in seen}
            frontier = nxt
            if not frontier:
                break
            seen |= frontier
        links[start] = seen - {start}
    # the wallet a sender made a weak transfer to is linked back to that sender only (the judged
    # wallet made it); the receiver gains no other link from it
    for sender, receivers in own.items():
        for receiver in receivers:
            links.setdefault(receiver, set()).add(sender)
    return links


def links_for_jobs(
    jobs: Sequence[SettledJob], funding_edges: Iterable[Sequence[Any]], scoring_day: str | None = None
) -> tuple[dict[str, dict[str, set[str]]], dict[str, set[str]]]:
    """G9 (review G-01, review G-01): the funding links of each settled job, dated by ITS day.

    For a job settled on day D scored on day S the window is D - 30 days .. S (S >= D): money
    sent before the job (up to 30 days) AND money sent back after it, up to the scoring day,
    is seen. One links map per distinct settled day (memoised). scoring_day None = the newest
    settled day of the batch (the safe direction: later edges still count). Returns
    (settled_day -> links, the union of all of them for the cluster and ring rules)."""
    edges = [normalise_edge(edge) for edge in funding_edges]
    latest = max((job.settled_day for job in jobs), default=None)
    scoring = scoring_day if scoring_day is not None else latest
    by_day: dict[str, dict[str, set[str]]] = {}
    union: dict[str, set[str]] = {}
    for job in jobs:
        day = job.settled_day
        if day in by_day:
            continue
        until = scoring if scoring is not None and scoring > day else None
        by_day[day] = funding_links(edges, day, until=until)
        # G11 (an owner ruling): the union feeds the cluster merge (R5, caps): STRONG links only
        for node, linked in funding_links(edges, day, until=until, strong_only=True).items():
            union.setdefault(node, set()).update(linked)
    if not jobs and edges:
        union = funding_links(edges, scoring_day, strong_only=True)
    return by_day, union


def funding_clusters(members: Members, addresses: Iterable[str], links: Mapping[str, set[str]]) -> dict[str, str]:
    """G9 (review G-07, review G-05): the Operator cluster of each address, with clusters that the
    funding graph links (3 hops / 30 days, funding_links) merged into one. A merged cluster
    keeps the smallest label of its parts, so a cluster no edge touches keeps its own label
    (cluster_of) and the cluster-keyed draw hash is unchanged for it. Used for the open-award
    draw (one cluster = one, poster cluster out), the per-cluster caps and the R5 ring check."""
    addresses = sorted(set(addresses))
    base = {address: _cluster(members, address) for address in addresses}
    parent = {label: label for label in base.values()}

    def find(label: str) -> str:
        while parent[label] != label:
            parent[label] = parent[parent[label]]
            label = parent[label]
        return label

    def union(x: str, y: str) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            keep, drop = (rx, ry) if rx < ry else (ry, rx)
            parent[drop] = keep

    owner: dict[str, str] = {}
    for address in addresses:
        for ident in _identities(members, address) or {address}:
            if ident in owner:
                union(owner[ident], base[address])
            else:
                owner[ident] = base[address]
    for ident, label in sorted(owner.items()):
        for other in sorted(links.get(ident, ())):
            if other in owner:
                union(label, owner[other])
    return {address: find(base[address]) for address in addresses}


def open_award_draw(
    bids: Mapping[str, int],
    cluster: Mapping[str, str],
    seed: bytes,
    job_id: str,
    poster_cluster: str | None = None,
) -> dict[str, Any]:
    """SD1: doc 09 11.2/11.3 open award by public random draw.

    bids: supplier -> ask. cluster: supplier -> its Operator cluster (cluster_of). seed: the
    32-byte public randomness fixed when bidding closes (a drand round, like the seed draw).
    Bids from one cluster count as one: per cluster only its lowest ask stays (ties by the
    draw hash). Bids from the poster's own cluster are dropped (they are not independent).
    With OPEN_DRAW_MIN_CLUSTERS or more clusters the award is DRAWN among the cluster
    representatives (the poster cannot pick) and the credit factor a = 1; with fewer it is a
    direct award: the poster may pick any remaining bid and a = 0.5 (factor_bp 5000).
    Returns {"supplier": drawn or None, "clusters": n, "direct": bool, "factor_bp": int,
    "eligible": [suppliers]}; aggregate and public, so anyone can re-run it."""
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError("the seed must be 32 bytes")

    def rank(supplier: str) -> bytes:
        return hashlib.sha256(b"ROA-OPEN-DRAW/1\x00" + bytes(seed) + job_id.encode() + b"\x00" + supplier.encode()).digest()

    best: dict[str, str] = {}
    for supplier in sorted(bids):
        group = cluster.get(supplier, f"addr:{supplier}")
        if poster_cluster is not None and group == poster_cluster:
            continue
        held = best.get(group)
        if held is None or (bids[supplier], rank(supplier)) < (bids[held], rank(held)):
            best[group] = supplier
    eligible = sorted(best.values())
    if len(best) >= OPEN_DRAW_MIN_CLUSTERS:
        # Fix 2026-11-16 (flooding sim): draw the CLUSTER, not the supplier. Ranking the
        # cluster representatives with the same hash that picked them inside their cluster let a
        # cluster bidding with N hotkeys win about N/(N+k) of draws. A separate cluster-keyed hash
        # makes every cluster equally likely, however many hotkeys it bids with.
        def cluster_rank(group: str) -> bytes:
            return hashlib.sha256(b"ROA-OPEN-DRAW-CLUSTER/1\x00" + bytes(seed) + job_id.encode() + b"\x00" + group.encode()).digest()

        drawn = best[min(best, key=lambda g: (cluster_rank(g), g))]
        return {"supplier": drawn, "clusters": len(best), "direct": False, "factor_bp": BP, "eligible": eligible}
    return {"supplier": None, "clusters": len(best), "direct": True, "factor_bp": DIRECT_AWARD_FACTOR_BP, "eligible": eligible}


def price_flags(
    jobs: Sequence[SettledJob],
    judged_units: Mapping[str, int] | None = None,
    multiple: int = PRICE_FLAG_MULTIPLE,
    min_jobs: int = PRICE_FLAG_MIN_JOBS,
) -> list[dict[str, Any]]:
    """SD1: doc 09 11.3 price check. Price per judged unit = gross USD / judged units (1 when
    not given). Category = the job's kind. A job above multiple x the category median (of the
    window's jobs, min_jobs or more in the category) is flagged for the Verifiers. The list is
    published (aggregate: job id, kind, price, median); counts are not changed here.

    G9 (review G-08): a THIN category (fewer than min_jobs jobs, e.g. a fresh kind an operator
    uses only for its own jobs) is checked against the market-wide median of all the window's
    jobs (when that has min_jobs or more); the flag then says median_scope "market"."""
    units = dict(judged_units or {})
    price: dict[str, Fraction] = {}
    by_kind: dict[str, list[Fraction]] = {}
    for job in jobs:
        n = units.get(job.job_id, 1)
        if n <= 0 or job.gross_usd_micro <= 0:
            continue
        price[job.job_id] = Fraction(job.gross_usd_micro, n)
        by_kind.setdefault(job.kind, []).append(price[job.job_id])
    medians: dict[str, Fraction] = {}
    for kind, values in by_kind.items():
        if len(values) < min_jobs:
            continue
        values = sorted(values)
        mid = len(values) // 2
        medians[kind] = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
    everything = sorted(price.values())
    market: Fraction | None = None
    if len(everything) >= min_jobs:
        mid = len(everything) // 2
        market = everything[mid] if len(everything) % 2 else (everything[mid - 1] + everything[mid]) / 2
    out = []
    for job in jobs:
        if job.job_id not in price:
            continue
        median, scope = medians.get(job.kind), "category"
        if median is None:
            median, scope = market, "market"  # G9 (review G-08): thin category
        if median is None:
            continue
        if price[job.job_id] > multiple * median:
            out.append({"job_id": job.job_id, "kind": job.kind, "price_per_unit_usd_micro": int(price[job.job_id]),
                        "category_median_usd_micro": int(median), "median_scope": scope, "flag": FLAG_PRICE})
    return out


def _scale(value: int, part: Fraction) -> int:
    scaled = value * part
    return scaled.numerator // scaled.denominator  # rounded down: never count more than the rule allows


def count_jobs(
    jobs: Sequence[SettledJob],
    members: Members,
    params: EconomyParams,
    funding_edges: Iterable[Sequence[Any]] = (),
    rate_card: Mapping[str, int] | None = None,
    award_factor_bp: Mapping[str, int] | None = None,
    judged_units: Mapping[str, int] | None = None,
    scoring_day: str | None = None,
    fee_reads: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[CountedJob]:
    """Apply R1 to R6 (+ SD1: R2 on the 3-hop/30-day funding graph, R8 direct-award factor,
    the price flag). The result is in the order of the input; nothing is dropped.

    G9: R2 is dated per job (links_for_jobs: the job's settled day - 30 days .. scoring_day),
    so a funding edge 11 days before an older job is caught however new the batch's newest job
    is, and a kickback sent after settlement (up to the scoring day) is caught too. The R5
    ring check works on clusters merged by the funding links (funding_clusters). An award
    factor is exactly 10000 or 5000 (anything else is refused)."""
    links_by_day, all_links = links_for_jobs(jobs, funding_edges, scoring_day)  # SD1 (F2) + G9
    factors = dict(award_factor_bp or {})
    for job_id, value in factors.items():  # G9 (review G-10): one form
        if isinstance(value, bool) or value not in (BP, DIRECT_AWARD_FACTOR_BP):
            raise ValueError(f"the award factor of {job_id} must be {BP} or {DIRECT_AWARD_FACTOR_BP}")
    rates = dict(rate_card or {})
    supply = [job.gross_usd_micro for job in jobs]
    demand = [job.gross_usd_micro for job in jobs]
    reasons: list[list[str]] = [[] for _ in jobs]

    def zero(index: int, rule: str) -> None:
        supply[index] = 0
        demand[index] = 0
        reasons[index].append(rule)

    # RAIL-F (an owner ruling): fee reads (fee_reader.read_fee rows). A hash shared by two rows = both refused.
    from roa.economy.contribution import fee_read_credit  # lazy: contribution imports market
    from roa.economy.fee_reader import reused_tx_jobs

    reads = dict(fee_reads or {})
    reused = set(reused_tx_jobs(reads))

    # R0 (Rail F fee), R1, R2, R3, R4: one job at a time
    for index, job in enumerate(jobs):
        if getattr(job, "rail", RAIL_ESCROW) == RAIL_FEE and (
                job.job_id in reused or fee_read_credit(job, reads.get(job.job_id), params) is None):
            zero(index, RULE_FEE)  # missing / short / misdirected / reused fee: counts for nobody
            continue
        why = members.related(job.poster, job.supplier)
        if why is None and job.credit_to is not None:
            why = members.related(job.credit_to, job.supplier)
        requester = getattr(job, "requester", None)  # DEFS fix3 (review M3): the seeded task's customer key
        if why is None and requester is not None:
            why = members.related(requester, job.supplier)
        if why is not None:
            zero(index, f"{RULE_RELATED}:{why}")
            continue
        payers = _identities(members, job.poster) | _identities(members, job.credit_to) | _identities(members, requester)
        makers = _identities(members, job.supplier)
        links = links_by_day[job.settled_day]
        # SD1 (F2): up to 3 hops / 30 days. G13 (review G12-04 B): both directions, so a transfer the
        # supplier made itself (a weak first hop out of its own wallet) links it to the payer too
        if any(b in links.get(a, ()) or a in links.get(b, ()) for a in payers for b in makers):
            zero(index, RULE_FUNDING)
            continue
        # DEFS: records settled before the two keys carry no credit_bp and read as full credit
        # (one-way: they were signed under the earlier rule; the rollout note says so)
        credit_bp = getattr(job, "credit_bp", BP)
        flag = getattr(job, "category_flag", None)
        if flag == "enforced":
            zero(index, RULE_CATEGORY)
            continue
        if credit_bp == 0:
            zero(index, RULE_TWO_KEYS)
            continue
        if job.quality_bp < params.quality_gate_bp:
            zero(index, RULE_QUALITY)
            continue
        if job.kind in rates:
            ceiling = (rates[job.kind] * params.rate_ceiling_multiple_bp) // BP
            if job.gross_usd_micro > ceiling:
                supply[index] = demand[index] = ceiling
                reasons[index].append(RULE_RATE)
        # DEFS J1: only the customer's own accepted part earns credit. Applied AFTER the rate
        # ceiling, so the ceiling can never lift a part-credited job back to full value.
        if credit_bp < BP:
            supply[index] = _scale(supply[index], Fraction(credit_bp, BP))
            demand[index] = _scale(demand[index], Fraction(credit_bp, BP))
            reasons[index].append(RULE_TWO_KEYS)
        if flag == "flag":
            reasons[index].append(RULE_CATEGORY_FLAG)
        factor = factors.get(job.job_id, BP)  # SD1: direct award (fewer than 3 bidding clusters) counts a = 0.5
        if job.demand_class == CLASS_OPEN and factor < BP:
            supply[index] = _scale(supply[index], Fraction(factor, BP))
            demand[index] = _scale(demand[index], Fraction(factor, BP))
            reasons[index].append(RULE_DIRECT_AWARD)

    # R5: rings among open trade. Work on totals per ordered pair of Operator clusters
    # (payer cluster -> supplier cluster; CN-MI19).
    open_index = [i for i, job in enumerate(jobs) if job.demand_class == CLASS_OPEN and supply[i] > 0]
    flow: dict[tuple[str, str], int] = {}
    # G9 (review G-07, review G-05): clusters joined by the funding graph count as one in the ring check
    merged = funding_clusters(
        members, [p for i in open_index for p in (_demand_party(jobs[i]), jobs[i].supplier)], all_links
    )

    def ring_key(job: SettledJob) -> tuple[str, str]:
        return (merged[_demand_party(job)], merged[job.supplier])

    for i in open_index:
        key = ring_key(jobs[i])
        flow[key] = flow.get(key, 0) + supply[i]
    remaining = dict(flow)
    for a, b in sorted(flow):
        if a < b and (b, a) in remaining:
            ring = min(remaining[(a, b)], remaining[(b, a)])
            remaining[(a, b)] -= ring
            remaining[(b, a)] -= ring
    if params.cycle_max_len >= 3:
        follows: dict[str, list[str]] = {}
        for a, b in sorted(flow):
            follows.setdefault(a, []).append(b)
        for x, y in sorted(flow):  # a fixed order, so that everyone nets the same rings
            for z in follows.get(y, ()):
                if z == x or (z, x) not in remaining:
                    continue
                ring = min(remaining[(x, y)], remaining[(y, z)], remaining[(z, x)])
                if ring > 0:
                    remaining[(x, y)] -= ring
                    remaining[(y, z)] -= ring
                    remaining[(z, x)] -= ring
    if params.cycle_max_len >= 4:  # v3.1: rings of four parties (w -> x -> y -> z -> w)
        for w, x in sorted(flow):  # the same fixed order for everyone
            for y in follows.get(x, ()):
                if y in (w, x):
                    continue
                for z in follows.get(y, ()):
                    if z in (w, x, y) or (z, w) not in remaining:
                        continue
                    ring = min(remaining[(w, x)], remaining[(x, y)], remaining[(y, z)], remaining[(z, w)])
                    if ring > 0:
                        remaining[(w, x)] -= ring
                        remaining[(x, y)] -= ring
                        remaining[(y, z)] -= ring
                        remaining[(z, w)] -= ring
    for i in open_index:
        key = ring_key(jobs[i])
        if remaining[key] < flow[key]:
            part = Fraction(remaining[key], flow[key])
            supply[i] = _scale(supply[i], part)
            demand[i] = _scale(demand[i], part)
            reasons[i].append(RULE_RING)

    # R6: one counterparty's share of a member's counted value, each side on its own.
    def cap_side(values: list[int], own: callable, other: callable) -> None:  # type: ignore[valid-type]
        total: dict[str, int] = {}
        for i, job in enumerate(jobs):
            party = own(job)
            if party is not None:
                total[party] = total.get(party, 0) + values[i]
        pair: dict[tuple[str, str], int] = {}
        for i in open_index:
            party = own(jobs[i])
            if party is not None and values[i] > 0:
                key = (party, other(jobs[i]))
                pair[key] = pair.get(key, 0) + values[i]
        for i in open_index:
            party = own(jobs[i])
            if party is None or values[i] == 0:
                continue
            key = (party, other(jobs[i]))
            allowed = (total[party] * params.pair_cap_bp) // BP
            if pair[key] > allowed:
                values[i] = _scale(values[i], Fraction(allowed, pair[key]))
                if RULE_PAIR not in reasons[i]:
                    reasons[i].append(RULE_PAIR)

    cap_side(supply, lambda job: job.supplier, _demand_party)
    cap_side(demand, lambda job: job.credit_to, lambda job: job.supplier)

    for flag in price_flags(jobs, judged_units):  # SD1: published with the report, for the Verifiers
        for i, job in enumerate(jobs):
            if job.job_id == flag["job_id"]:
                reasons[i].append(FLAG_PRICE)

    return [
        CountedJob(job=job, supply_usd_micro=supply[i], demand_usd_micro=demand[i], reasons=tuple(reasons[i]))
        for i, job in enumerate(jobs)
    ]


def report(counted: Sequence[CountedJob]) -> list[dict[str, Any]]:
    """The published list of jobs that a rule reduced, with the rule's name."""
    return [item.to_dict() for item in counted if item.reasons]


def suspects(counted: Sequence[CountedJob]) -> dict[str, list[str]]:
    """Members named by R1, R2 or R5, with the jobs that named them. For policing."""
    out: dict[str, list[str]] = {}
    for item in counted:
        if any(reason.startswith((RULE_RELATED, RULE_FUNDING, RULE_RING)) for reason in item.reasons):
            for party in {item.job.supplier, item.job.credit_to}:
                if party is not None:
                    out.setdefault(party, []).append(item.job.job_id)
    return {party: sorted(jobs) for party, jobs in sorted(out.items())}
