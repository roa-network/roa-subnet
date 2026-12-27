"""Seating the Verifier bench, the Council and juries from the member registry.

BUILD-NOTES item 4. Before seating only P0/P1 penalties can be decided (policing.py).
Seats are filled by a public draw, never by appointment:

    eligible    a member in good standing (no penalty in force at P2 or above), a full
                Verifier bond posted (verifier_bond_usd_micro), at least min_tenure_days
                since admission, and not linked to the owner (the owner key and anyone
                the owner names never sit on the bench, the Council or a jury).
    the draw    rank = sha256("ROA-SEAT/1" | seed | role | hotkey) over the eligible list;
                walk the ranking and keep one seat per coldkey cluster. The seed is
                public randomness fixed BEFORE the eligible list is published (e.g. a
                future block hash), so nobody can steer it.
    the terms   Verifiers: review_verifiers seats or more (default 3, up to 7); Council: 5
                seats (COUNCIL_SIZE), disjoint from the Verifiers and from their clusters. A jury of jury_size (7)
                from distinct clusters, drawn per case, excluding the parties; no jury
                until jury_min_clusters (21) clusters exist.

The seating record (roa.seating/1) is signed (ROA-SEATING/1) and published; the
PenaltyBook is built with exactly its lists.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from roa.common.errors import RoaError
from roa.economy import signed as S
from roa.economy.params import EconomyParams
from roa.economy.policing import COUNCIL_SIZE

SEATING_SCHEMA = "roa.seating/1"
JURY_SCHEMA = "roa.jury/1"
ROLE_VERIFIER = "verifier"
ROLE_COUNCIL = "council"
ROLE_JUROR = "juror"
MIN_TENURE_DAYS = 30


class SeatingError(RoaError):
    """A seat cannot be filled as asked."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise SeatingError(message)


@dataclass(frozen=True)
class Candidate:
    hotkey: str
    coldkey: str  # the cluster
    admitted_day: str
    verifier_bond_usd_micro: int = 0
    penalty_step_in_force: int = 0  # 0 = none; P2 and above disqualify


def eligible(candidates: Iterable[Candidate], day: str, params: EconomyParams, owner_linked: Iterable[str] = ()) -> list[Candidate]:
    linked = set(owner_linked)
    today = _dt.date.fromisoformat(day)
    out = []
    for item in candidates:
        tenure = (today - _dt.date.fromisoformat(item.admitted_day)).days
        if item.hotkey in linked or item.coldkey in linked:
            continue
        if item.penalty_step_in_force >= 2 or item.verifier_bond_usd_micro < params.verifier_bond_usd_micro:
            continue
        if tenure < MIN_TENURE_DAYS:
            continue
        out.append(item)
    return sorted(out, key=lambda item: item.hotkey)


def _rank(seed: bytes, role: str, hotkey: str) -> bytes:
    return hashlib.sha256(b"ROA-SEAT/1\x00" + seed + role.encode() + b"\x00" + hotkey.encode()).digest()


def draw(pool: Sequence[Candidate], seed: bytes, role: str, seats: int, exclude: Iterable[str] = ()) -> list[str]:
    """seats hotkeys, one per cluster, by the public ranking. Refuses if too few clusters."""
    _need(isinstance(seed, (bytes, bytearray)) and len(seed) == 32, "the seed is 32 bytes of public randomness")
    _need(seats >= 1, "at least one seat")
    skip = set(exclude)
    chosen: list[str] = []
    clusters: set[str] = set()
    for item in sorted(pool, key=lambda c: _rank(bytes(seed), role, c.hotkey)):
        if item.hotkey in skip or item.coldkey in clusters:
            continue
        chosen.append(item.hotkey)
        clusters.add(item.coldkey)
        if len(chosen) == seats:
            return chosen
    raise SeatingError(f"only {len(chosen)} distinct clusters are eligible for {seats} {role} seat(s)")


def seat_bench(
    candidates: Iterable[Candidate],
    seed: bytes,
    day: str,
    term: str,
    params: EconomyParams,
    owner_linked: Iterable[str] = (),
    verifier_seats: int | None = None,
) -> dict[str, Any]:
    """The Verifier bench and the Council for one term (unsigned record)."""
    pool = eligible(candidates, day, params, owner_linked)
    seats = verifier_seats if verifier_seats is not None else params.review_verifiers
    _need(params.review_verifiers <= seats <= 7, f"the bench has {params.review_verifiers} to 7 Verifier seats")
    verifiers = draw(pool, seed, ROLE_VERIFIER, seats)
    # one seat per cluster across the bench AND the Council: no cluster holds both
    taken = {item.coldkey for item in pool if item.hotkey in verifiers}
    council = draw(pool, seed, ROLE_COUNCIL, COUNCIL_SIZE, exclude=[item.hotkey for item in pool if item.coldkey in taken])
    return {
        "schema": SEATING_SCHEMA,
        "term": term,
        "day": day,
        "seed_hex": bytes(seed).hex(),
        "eligible": [item.hotkey for item in pool],
        "verifiers": sorted(verifiers),
        "council": sorted(council),
        "rule": "public draw, one seat per coldkey cluster, owner-linked keys never seated",
    }


def sign_seating(record: dict[str, Any], signer: Any) -> dict[str, Any]:
    _need(record.get("schema") == SEATING_SCHEMA, f"not a {SEATING_SCHEMA} record")
    return S.seal(record, S.DOMAIN_SEATING, signer).to_dict()


def check_seating(record: dict[str, Any], candidates: Iterable[Candidate], params: EconomyParams, owner_linked: Iterable[str] = ()) -> None:
    """Anyone can redo the draw from the published seed and eligible list."""
    again = seat_bench(candidates, bytes.fromhex(record["seed_hex"]), record["day"], record["term"], params, owner_linked,
                       verifier_seats=len(record["verifiers"]))  # fmt: skip
    _need(again == record, "the seating does not follow from its seed and eligible list")


def draw_jury(case_id: str, pool: Sequence[Candidate], seed: bytes, params: EconomyParams, parties: Iterable[str]) -> dict[str, Any]:
    """A jury for one Final appeal: jury_size jurors from distinct clusters, no party."""
    clusters = {item.coldkey for item in pool}
    _need(len(clusters) >= params.jury_min_clusters, f"no jury until {params.jury_min_clusters} clusters exist")
    party_set = set(parties)
    excluded = {item.hotkey for item in pool if item.hotkey in party_set or item.coldkey in party_set}
    jurors = draw(pool, seed, f"{ROLE_JUROR}:{case_id}", params.jury_size, exclude=excluded)
    return {"schema": JURY_SCHEMA, "case_id": case_id, "seed_hex": bytes(seed).hex(), "jurors": sorted(jurors)}
