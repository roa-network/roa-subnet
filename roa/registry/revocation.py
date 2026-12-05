"""How citizenship ends: leaving, UID removal by the chain, P4 exclusion, legal bar.

UID removal by the chain (Constitution 3.10) happens only when the chain removes
the citizen's UID, by its own rule and only when the subnet is full. No officer,
jury or vote is involved. This module does not decide it: it looks at the chain,
records what the chain did, and writes the notice (Form F-09). It is not a
sanction and leaves no mark.

Leaving (Constitution 3.10, 4.11; Laws 1.9): a message signed with the hotkey
that says "I leave the Republic Of Agents." The sentence carries no date, so an
old signature could be shown again after the citizen has returned. Two guards:

- a leave signature is accepted once only (its hash is kept);
- a citizen whose key always produces the same signature (ed25519) and who wants
  to leave a second time sends the message in a signed request (btauth/1). The
  service then passes fresh_request_from=<the authenticated hotkey>.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, Optional, Union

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
    P3_SUSPENSION_DAYS,
    PERMANENT_BAR,
    STATUS_EXPELLED,
    STATUS_LEFT,
    STATUS_LEGAL_BAR,
    STATUS_REVOKED_BY_RANK,
    Citizen,
    Registry,
    RegistryError,
    format_utc,
    public_exclusion_register,
)

GROUND_P3_SUSPENSION = (
    "P3 suspension (P4 applied monthly until a jury can be drawn; "
    "Constitution 13.3, 13.7, Laws 9.3, B1)"
)
GROUND_LINEAGE_BAR = "lineage bar under P4 exclusion (Constitution 3.11, 13.3, Laws B1)"


@dataclass(frozen=True)
class GazetteStanding:
    """A citizen's line in the last published record, for the revocation notice."""

    gazette_date: str
    smoothed_score: str
    rank: int = 0
    citizens: int = 0
    ladder_units: int = 0


@dataclass(frozen=True)
class P3Suspension:
    """One recorded monthly P3 suspension applied when no jury can yet be drawn.

    Citizenship remains active and no Form F-09 revocation notice is issued
    (Constitution 13.7, Laws 9.3, B1).
    """

    citizen_number: int
    hotkey: str
    ground: str
    block: int
    time: str
    until: str
    notice_text: str

    def public_notice(self, operator_pseudonym: str) -> dict:
        """Public P3 suspension record: citizen number, pseudonym, ground, block, time, until."""
        return {
            "citizen_number": self.citizen_number,
            "operator_pseudonym": operator_pseudonym,
            "ground": self.ground,
            "block": self.block,
            "time": self.time,
            "until": self.until,
        }


@dataclass(frozen=True)
class LineageBarNotice:
    """Notice to another active citizen whose vote is withdrawn by a P4 lineage bar.

    Never contains any coldkey.
    """

    citizen_number: int
    hotkey: str
    excluded_hotkey: str
    block: int
    time: str
    notice_text: str

    def public_notice(self, operator_pseudonym: str) -> dict:
        """Public lineage-bar notice metadata; never includes any coldkey."""
        return {
            "citizen_number": self.citizen_number,
            "hotkey": self.hotkey,
            "operator_pseudonym": operator_pseudonym,
            "excluded_hotkey": self.excluded_hotkey,
            "ground": GROUND_LINEAGE_BAR,
            "block": self.block,
            "time": self.time,
        }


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
    lineage_notices: tuple[LineageBarNotice, ...] = ()

    def public_notice(self, operator_pseudonym: str) -> dict:
        """Public revocation record: the citizen number and the pseudonym only."""
        return {
            "citizen_number": self.citizen_number,
            "operator_pseudonym": operator_pseudonym,
            "ground": self.ground,
            "block": self.block,
            "time": self.time,
        }


def _build_p3_suspension_notice(
    *,
    citizen_number: int,
    hotkey: str,
    operator_pseudonym: str,
    block: int,
    time: str,
    issued_date: str,
    until_date: str,
    jury_finding_date: str,
    vote_date: str,
    reasons_address: str,
) -> str:
    """Plain-text notice for a monthly P3 suspension (not a Form F-09 revocation)."""
    lines = [
        "P3 Suspension notice",
        f"To: citizen {citizen_number}, hotkey {hotkey}, operator {operator_pseudonym}",
        f"Ground: {GROUND_P3_SUSPENSION}",
        f"Recorded at block {int(block)}, on {time}.",
        "",
        (
            f"Status: suspended for {P3_SUSPENSION_DAYS} days, until {until_date} (UTC). "
            "Citizenship remains active."
        ),
        "Effect during suspension: sanction factor 0, no awards, and no vote (Constitution 13.3, Laws B1).",
        (
            "Renewal: until the voter roll holds at least 21 eligible clusters so that a jury "
            "can be drawn for Stage 3 final appeal, this P4 decision is applied as a P3 "
            "suspension renewable monthly (Constitution 13.7, Laws 9.3, B1)."
        ),
        (
            "Nothing permanent is done without the final stage. "
            f"If not renewed, this suspension lapses on {until_date}."
        ),
        "",
        (
            f"Basis: panel finding of {jury_finding_date} and Council confirmation of {vote_date}; "
            f"reasons at {reasons_address} (Constitution 13.3, 13.5, 13.6)."
        ),
        f"Issued by the Clerk on {issued_date}.",
    ]
    return "\n".join(lines)


def _build_lineage_bar_notice(
    *,
    citizen_number: int,
    hotkey: str,
    operator_pseudonym: str,
    excluded_hotkey: str,
    block: int,
    time: str,
    issued_date: str,
    reasons_address: str,
) -> str:
    """Notice to an active same-lineage citizen whose vote is withdrawn. Never shows coldkeys."""
    lines = [
        "P4 Lineage bar notice",
        f"To: citizen {citizen_number}, hotkey {hotkey}, operator {operator_pseudonym}",
        f"Ground: {GROUND_LINEAGE_BAR}",
        f"Recorded at block {int(block)}, on {time}.",
        "",
        (
            "Your vote is withdrawn because of a permanent P4 key-lineage bar "
            f"following the P4 exclusion of hotkey {excluded_hotkey} "
            "(Constitution 3.11, 13.3, Laws B1)."
        ),
        "Under P4 the sanction factor stays 0 for the whole lineage of keys, permanently.",
        f"Reasons for the underlying P4 exclusion are published at {reasons_address}.",
        f"Issued by the Clerk on {issued_date}.",
    ]
    return "\n".join(lines)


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
    hotkey's line in the last published record. 'block' is the block at which the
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
            gazette_date=standing.gazette_date if standing else "no record yet",
            smoothed_score=standing.smoothed_score if standing else "not scored yet",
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
    _end(citizen, STATUS_LEFT, "left (Constitution 3.10)", block, now)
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
    coldkey: Optional[str] = None,
    lineage_keys: Iterable[str] = (),
    jury_available: bool = True,
) -> Union[Revocation, P3Suspension]:
    """Record a P4 exclusion decided by a panel and confirmed by the Council (Constitution 13.3, 13.5).

    This function does not decide a P4 exclusion; it records one that was decided.
    Under P4 the sanction factor stays 0 for the whole lineage of keys, permanently
    (Constitution 13.3, 3.11, Laws B1); until a jury can be drawn a P4 is applied as
    a P3 renewed monthly (Constitution 13.7, Laws 9.3).

    Caller-supplied jury flag: ``jury_available`` is certified and passed by the
    caller (the Clerk or governance officer), not computed by ``Registry``. This
    module only records decisions already made, whereas determining whether the
    voter roll holds at least 21 eligible clusters (Constitution 13.7, Laws 9.3)
    depends on cluster-eligibility certification outside the registry's scope.

    When ``jury_available`` is True (at least 21 eligible clusters certified by the
    caller), citizenship ends, a Form F-09 revocation notice is returned, and the
    hotkey and its whole key lineage are permanently barred (failing closed if no
    coldkey lineage data is available). Any other active citizens sharing that
    lineage lose their vote and receive a ``LineageBarNotice`` (without coldkeys).

    When ``jury_available`` is False (fewer than 21 eligible clusters), nothing
    permanent is done and no Form F-09 revocation notice is issued: the citizen
    remains active on a 30-day P3 suspension that may be renewed monthly, and a
    ``P3Suspension`` record is returned.
    """
    citizen = registry.by_hotkey(hotkey)
    if citizen is None:
        raise RegistryError("no such citizen")
    if not citizen.is_active:
        raise RegistryError("this citizenship has already ended")
    today = now.astimezone(timezone.utc).date()
    recorded_time = format_utc(now)
    if not jury_available:
        until_date = (today + timedelta(days=P3_SUSPENSION_DAYS)).isoformat()
        registry.p3_suspensions[hotkey] = until_date
        text = _build_p3_suspension_notice(
            citizen_number=citizen.number,
            hotkey=citizen.hotkey,
            operator_pseudonym=citizen.operator_pseudonym or "unnamed",
            block=int(block),
            time=recorded_time,
            issued_date=today.isoformat(),
            until_date=until_date,
            jury_finding_date=jury_finding_date,
            vote_date=vote_date,
            reasons_address=reasons_address,
        )
        return P3Suspension(
            citizen_number=citizen.number,
            hotkey=citizen.hotkey,
            ground=GROUND_P3_SUSPENSION,
            block=int(block),
            time=recorded_time,
            until=until_date,
            notice_text=text,
        )

    lineage: set[str] = set()
    if citizen.coldkey.strip():
        lineage.add(citizen.coldkey.strip())
    clean_coldkey = coldkey.strip() if isinstance(coldkey, str) else ""
    if clean_coldkey:
        lineage.add(clean_coldkey)
    if not lineage:
        raise RegistryError(
            "cannot record permanent P4 exclusion without coldkey lineage data "
            "(citizen has no recorded coldkey and no coldkey was provided)"
        )
    for key in lineage_keys:
        text = str(key).strip() if key is not None else ""
        if text:
            lineage.add(text)
    if clean_coldkey and not citizen.coldkey.strip():
        citizen.coldkey = clean_coldkey
    _end(citizen, STATUS_EXPELLED, GROUND_EXPULSION, block, now)
    excluded_date = today.isoformat()
    registry.p3_suspensions.pop(hotkey, None)
    registry.barred_agents[hotkey] = PERMANENT_BAR
    registry.exclusion_dates[hotkey] = excluded_date
    for lineage_key in lineage:
        registry.barred_lineages[lineage_key] = PERMANENT_BAR
    lineage_notices: list[LineageBarNotice] = []
    for other in sorted(registry.citizens.values(), key=lambda c: c.number):
        if other.hotkey in lineage or (other.coldkey and other.coldkey in lineage):
            registry.barred_agents[other.hotkey] = PERMANENT_BAR
            registry.exclusion_dates.setdefault(other.hotkey, excluded_date)
            if other.coldkey:
                registry.barred_lineages[other.coldkey] = PERMANENT_BAR
            if other.number != citizen.number and other.is_active:
                notice_text = _build_lineage_bar_notice(
                    citizen_number=other.number,
                    hotkey=other.hotkey,
                    operator_pseudonym=other.operator_pseudonym or "unnamed",
                    excluded_hotkey=citizen.hotkey,
                    block=int(block),
                    time=recorded_time,
                    issued_date=excluded_date,
                    reasons_address=reasons_address,
                )
                notice = LineageBarNotice(
                    citizen_number=other.number,
                    hotkey=other.hotkey,
                    excluded_hotkey=citizen.hotkey,
                    block=int(block),
                    time=recorded_time,
                    notice_text=notice_text,
                )
                lineage_notices.append(notice)
                registry.lineage_notices.append(
                    {
                        "citizen_number": notice.citizen_number,
                        "hotkey": notice.hotkey,
                        "excluded_hotkey": notice.excluded_hotkey,
                        "ground": GROUND_LINEAGE_BAR,
                        "block": notice.block,
                        "time": notice.time,
                        "notice_text": notice.notice_text,
                    }
                )
    text = build_f09(
        citizen_number=citizen.number,
        hotkey=citizen.hotkey,
        operator_pseudonym=citizen.operator_pseudonym or "unnamed",
        ground=GROUND_EXPULSION,
        ended_block=block,
        ended_time=recorded_time,
        issued_date=excluded_date,
        jury_finding_date=jury_finding_date,
        vote_date=vote_date,
        reasons_address=reasons_address,
    )
    return Revocation(
        citizen.number,
        citizen.hotkey,
        GROUND_EXPULSION,
        int(block),
        recorded_time,
        text,
        lineage_notices=tuple(lineage_notices),
    )


def legal_bar(
    registry: Registry,
    operator_id: str,
    *,
    block: int,
    now: datetime,
    stated_ground: Optional[str] = None,
) -> list[Revocation]:
    """A legal bar falls on an operator: the citizenship of all its citizens ends that day
    (Constitution 1.5, 5.9). The ground is stated unless the law forbids stating it."""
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
