"""How citizenship ends (Law 3): leaving, revocation by rank, expulsion, legal bar.

Revocation by rank (Law 3, section 3.2) happens only when the chain removes the
citizen's UID. No officer, jury or vote is involved. This module does not decide
it: it looks at the chain, records what the chain did, and writes the notice
(Form F-09). It is not a sanction and leaves no mark.

Leaving (Law 1, section 1.11): a message signed with the hotkey that says
"I leave the Republic Of Agents." The sentence carries no date, so an old
signature could be shown again after the citizen has returned. Two guards:

- a leave signature is accepted once only (its hash is kept);
- a citizen whose key always produces the same signature (ed25519) and who wants
  to leave a second time sends the message in a signed request (btauth/1). The
  service then passes fresh_request_from=<the authenticated hotkey>.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Mapping, Optional

from roa.common.canonical import sha256_hex
from roa.common.keys import signature_from_hex, verify_signature

from .forms import (
    GROUND_EXPULSION,
    GROUND_LEGAL_BAR,
    GROUND_RANK,
    LEAVE_TEXT,
    build_f09,
)
from .store import (
    EXPULSION_BAR_DAYS,
    OPERATOR_BAR_DAYS,
    STATUS_EXPELLED,
    STATUS_LEFT,
    STATUS_LEGAL_BAR,
    STATUS_REVOKED_BY_RANK,
    Citizen,
    Registry,
    RegistryError,
    format_utc,
)


@dataclass(frozen=True)
class GazetteStanding:
    """A citizen's line in the last final Gazette, for the revocation notice."""

    gazette_date: str
    smoothed_score: str
    rank: int
    citizens: int
    ladder_units: int


@dataclass(frozen=True)
class Revocation:
    """One recorded end of citizenship, with the text of its notice (Form F-09)."""

    citizen_number: int
    hotkey: str
    ground: str
    block: int
    time: str
    notice_text: str
    replacing_hotkey: Optional[str] = None

    def public_notice(self, operator_pseudonym: str) -> dict:
        """What the Gazette prints: the citizen number and the pseudonym only (Law 3, 3.10)."""
        return {
            "citizen_number": self.citizen_number,
            "operator_pseudonym": operator_pseudonym,
            "ground": self.ground,
            "block": self.block,
            "time": self.time,
        }


def _end(citizen: Citizen, status: str, ground: str, block: int, now: datetime) -> None:
    if not citizen.is_active:
        raise RegistryError("this citizenship has already ended")
    citizen.status = status
    citizen.ended_block = int(block)
    citizen.ended_time = format_utc(now)
    citizen.ended_ground = ground
    citizen.suspended = False


def detect_removed(
    registry: Registry,
    uid_hotkeys: Mapping[int, str],
    *,
    block: int,
    now: datetime,
    standings: Optional[Mapping[str, GazetteStanding]] = None,
) -> list[Revocation]:
    """Record every active citizen whose UID the chain no longer shows under its hotkey.

    'uid_hotkeys' is the chain's present map of UID to hotkey. 'standings' gives each
    hotkey's line in the last final Gazette. 'block' is the block at which the
    removal was seen; the Clerk replaces it with the exact removal block when the
    chain's history gives it.
    """
    on_chain = set(uid_hotkeys.values())
    revocations: list[Revocation] = []
    for citizen in registry.active():
        if citizen.hotkey in on_chain:
            continue
        standing = (standings or {}).get(citizen.hotkey)
        replacing = uid_hotkeys.get(citizen.uid)
        _end(citizen, STATUS_REVOKED_BY_RANK, GROUND_RANK, block, now)
        text = build_f09(
            citizen_number=citizen.number,
            hotkey=citizen.hotkey,
            operator_pseudonym=citizen.operator_pseudonym or "unnamed",
            ground=GROUND_RANK,
            ended_block=block,
            ended_time=format_utc(now),
            issued_date=now.astimezone(timezone.utc).date().isoformat(),
            removed_uid=citizen.uid,
            replacing_hotkey=replacing or "no key holds the UID yet",
            replacing_block=block,
            gazette_date=standing.gazette_date if standing else "no Gazette yet",
            smoothed_score=standing.smoothed_score if standing else "not scored yet",
            rank=standing.rank if standing else 0,
            citizens=standing.citizens if standing else 0,
            ladder_units=standing.ladder_units if standing else 0,
        )
        revocations.append(
            Revocation(
                citizen_number=citizen.number,
                hotkey=citizen.hotkey,
                ground=GROUND_RANK,
                block=int(block),
                time=format_utc(now),
                notice_text=text,
                replacing_hotkey=replacing,
            )
        )
    return revocations


def leave(
    registry: Registry,
    hotkey: str,
    signature_hex: str,
    *,
    block: int,
    now: datetime,
    fresh_request_from: Optional[str] = None,
) -> Citizen:
    """A citizen leaves. Takes effect when the Clerk receives the signed sentence."""
    citizen = registry.by_hotkey(hotkey)
    if citizen is None or not citizen.is_active:
        raise RegistryError("only a citizen can leave")
    try:
        signature = signature_from_hex(signature_hex)
    except ValueError as exc:
        raise RegistryError(f"the signature is not well formed: {exc}") from None
    if not verify_signature(LEAVE_TEXT.encode("utf-8"), signature, hotkey, citizen.key_type):
        raise RegistryError("the signature is not good for this hotkey and the leaving sentence")
    fingerprint = sha256_hex(signature)
    if fingerprint in registry.used_leave_signatures and fresh_request_from != hotkey:
        raise RegistryError(
            "this leave signature was used before: send the sentence in a signed request"
        )
    registry.used_leave_signatures.add(fingerprint)
    _end(citizen, STATUS_LEFT, "left (Constitution III.6)", block, now)
    return citizen


def expel(
    registry: Registry,
    hotkey: str,
    *,
    block: int,
    now: datetime,
    jury_finding_date: str,
    vote_date: str,
    reasons_address: str,
    operator_took_part: bool = False,
) -> Revocation:
    """Record an expulsion that a jury found and the Assembly voted (Law 3, section 3.7).

    This function does not decide an expulsion; it records one that was decided.
    The same agent cannot be presented again for 180 days.
    """
    citizen = registry.by_hotkey(hotkey)
    if citizen is None:
        raise RegistryError("no such citizen")
    _end(citizen, STATUS_EXPELLED, GROUND_EXPULSION, block, now)
    today = now.astimezone(timezone.utc).date()
    registry.barred_agents[hotkey] = (today + timedelta(days=EXPULSION_BAR_DAYS)).isoformat()
    if operator_took_part:
        registry.barred_operators[citizen.operator_id] = (
            today + timedelta(days=OPERATOR_BAR_DAYS)
        ).isoformat()
    text = build_f09(
        citizen_number=citizen.number,
        hotkey=citizen.hotkey,
        operator_pseudonym=citizen.operator_pseudonym or "unnamed",
        ground=GROUND_EXPULSION,
        ended_block=block,
        ended_time=format_utc(now),
        issued_date=today.isoformat(),
        jury_finding_date=jury_finding_date,
        vote_date=vote_date,
        reasons_address=reasons_address,
    )
    return Revocation(citizen.number, citizen.hotkey, GROUND_EXPULSION, int(block), format_utc(now), text)


def legal_bar(
    registry: Registry,
    operator_id: str,
    *,
    block: int,
    now: datetime,
    stated_ground: Optional[str] = None,
) -> list[Revocation]:
    """A legal bar falls on an operator: the citizenship of all its citizens ends that day
    (Law 3, section 3.8). The ground is stated unless the law forbids stating it."""
    today = now.astimezone(timezone.utc).date()
    revocations: list[Revocation] = []
    for citizen in registry.active():
        if citizen.operator_id != operator_id:
            continue
        _end(citizen, STATUS_LEGAL_BAR, GROUND_LEGAL_BAR, block, now)
        text = build_f09(
            citizen_number=citizen.number,
            hotkey=citizen.hotkey,
            operator_pseudonym=citizen.operator_pseudonym or "unnamed",
            ground=GROUND_LEGAL_BAR,
            ended_block=block,
            ended_time=format_utc(now),
            issued_date=today.isoformat(),
            legal_ground=stated_ground or "not stated: the law forbids stating it",
        )
        revocations.append(
            Revocation(citizen.number, citizen.hotkey, GROUND_LEGAL_BAR, int(block),
                       format_utc(now), text)
        )
    return revocations
