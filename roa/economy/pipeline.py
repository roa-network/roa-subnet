"""One epoch end to end.

    settled jobs  ->  what counts (anti-self-dealing)  ->  proof of work and proof of
    contribution  ->  shares of the miner row (tax, pools, ceilings, penalties)  ->
    one row of raw u16 weights  ->  the evidence file

The evidence file holds every input and every output of the day. Anyone can hand it
to rebuild() and get the same shares and the same row, or learn exactly where their
result differs. The validator publishes the file BEFORE it sets the weights; the
owner's watcher and any member can therefore check a row before it takes effect.

Nothing here reads the chain, the clock or the network: the same inputs always give
the same file, to the last byte.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from typing import Any, Mapping, Sequence

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import ConfigError, RoaError
from roa.economy import admission as AD
from roa.economy import contribution as C
from roa.economy import copies as CP
from roa.economy import independence as IND
from roa.economy import invariant as INV
from roa.economy import nullweights as N
from roa.economy import selfdeal as D
from roa.economy import validation_start as VS
from roa.economy.market import SettledJob
from roa.economy.members import Members
from roa.economy.market import CLASS_VETTED
from roa.economy.params import BP, RAIL_ESCROW, RULE_FLOORFIX, RULE_LEGACY, EconomyParams, is_day

EVIDENCE_SCHEMA = "roa.economy-evidence/1"


# Rail F fee reads in evidence files are accepted only because run_epoch now verifies every ok row
# in full (fee_reader.verify_fee_row: receiver from the reader, buyer as sender, job window, price,
# fee due and credit re-derived from the row's own dated TAO readings and spot at its payment block,
# those prices within 5% of the reader's own fixed public TAO/USD sources (FIX-5), the transfer re-read on chain,
# no reuse of a hash held by another job). Setting this False refuses every evidence file that
# carries fee reads (the earlier fail-closed guard). Pinned by tests/test_v31_railf.py.
RAIL_F_EVIDENCE_VERIFIED = True
#: Rail F FIX-7 (review RAILF6 H1): two ok fee rows of ONE file sharing one tx hash (case-normalised) are refused
FEE_SAME_DAY_REUSE_CHECK = True


class EvidenceError(RoaError):
    """An evidence file is malformed, or its outputs do not follow from its inputs."""


class FeeRowRefused(EvidenceError):
    """A Rail F fee row does not verify: the day is refused (never credited unchecked). The CLI
    prints it as REFUSED (exit 2), not as a malformed file."""


@dataclass(frozen=True)
class EpochInputs:
    netuid: int
    day: str
    version_key: int
    params: EconomyParams
    members: Members
    registered: Mapping[int, str]  # the chain at the snapshot block: uid -> hotkey
    jobs: Sequence[SettledJob]  # every settled job that may still count
    standing: Mapping[str, int] = field(default_factory=dict)  # weight factors of members under a penalty
    treasury_uid: int | None = None
    miner_row_usd_micro: int | None = None  # the dollar value of this epoch's miner emission
    burn_uid: int | None = None  # CANONICAL-V3 row 11: UID whose weight is burned (owner-coldkey UID or Reserve UID)
    funding_edges: Sequence[tuple[str, str]] = ()
    rate_card: Mapping[str, int] = field(default_factory=dict)
    previous_evidence_sha256: str | None = None
    snapshot_block: int | None = None
    # v3.1 (owner decision 2026-11-13 item 14): until the validation mechanism starts, 100% of the miner
    # row goes to the burn UID (economy/validation_start.py). The library default stays
    # "earned" so the v3 proofs keep running; the validator command takes the mode from
    # the network configuration, whose default (no validation_start) is burn-all.
    burn_all: bool = False
    validation_start_sha256: str | None = None  # the signed start record in force (earned mode)
    # v3.1 anti-flood AF2: hotkeys holding a full posted bond. With it, the floor pool goes
    # only to bonded members with an accepted job lately (economy/admission.py); None keeps
    # the v3 floor (every member in good standing).
    bonded: tuple[str, ...] | None = None
    # v3.1 lanes (economy/contribution.py): day S (months for the Lane B share b are counted
    # from it; None = month 1) and the Operator clusters in their first 30 days (CN-MI14).
    start_day: str | None = None
    probation_clusters: tuple[str, ...] = ()
    # v3.1 fix pass (EC-1): the rounding carry ledger read from the previous evidence file's
    # outputs.row.carry_out (docs 09 s4.2). Not used in burn-all mode.
    carry_in: Mapping[str, Fraction] = field(default_factory=dict)
    # CN-MI8 option C (an owner ruling): Lane A credit per month (month -> basis points of the
    # miner row, read from the published evidence) and the Council's published Lane B
    # decisions (month -> "cut" | "wait"). Empty = no Lane A yet, so b stays at its start.
    lane_a_bp_by_month: Mapping[int, int] = field(default_factory=dict)
    lane_b_council: Mapping[int, str] = field(default_factory=dict)
    # Fix pass 2 (an owner ruling): the Lane B cuts the previous day's evidence recorded
    # (outputs.lane_b_cuts_taken). b never rises: fewer cuts today are refused. None = not
    # given (first day, or an evidence file from before this field).
    lane_b_cuts_before: int | None = None
    # Fix pass 2 (an owner ruling, B11): deliveries checked for copies before scoring
    # (economy/copies.py). A zeroed record's job supplies nothing today; the report and its
    # incidents go into the evidence outputs. Empty = no check (older evidence unchanged).
    copy_items: Sequence[CP.DeliveryItem] = ()
    # Fix pass 3 (CG3-2, an owner ruling): the published evidence carries copy evidence as hashes and
    # fingerprints only (CP.PublicDeliveryItem); the Clerk keeps the texts. A rebuild reads
    # these public items and the published report (copy_report_published) and re-checks the
    # report from them (CP.report_from_public). copy_items (with texts) never go into the file.
    copy_public: Sequence[CP.PublicDeliveryItem] = ()
    copy_report_published: Mapping[str, Any] | None = None
    # Fix pass 3 (CG3-4): job id -> task/rubric text, Clerk-private; its shingles are not evidence.
    copy_task_texts: Mapping[str, str] = field(default_factory=dict)
    # Fix pass 3 (CG3-5): the month of the latest Lane B cut, from the previous evidence
    # (outputs.lane_b_last_cut_month). No catch-up: one new cut a month at most.
    lane_b_cut_month_before: int | None = None
    # Fix pass 3 (CG3-6): month -> SHA-256 of that month's PUBLISHED replacement evidence. A
    # Council cut in month m must name exactly the hash given for month m - 1.
    lane_b_replacement_evidence: Mapping[int, str] = field(default_factory=dict)
    # Fix pass 4 (CG4-3): the Clerk's signature over the day's near-copy audit root
    # (copies.near_audit_root): {"clerk_ss58", "key_type", "signature" (hex)}. Required when
    # the copy report has a near finding; published in the evidence inputs.
    near_audit_signature: Mapping[str, str] | None = None
    # Fix pass 6 (F6-B-4): the Clerk the reader trusts (her address from the network file).
    # Never written into the evidence - it is the reader's own trust anchor. When set, a near
    # finding must be signed by exactly this Clerk.
    clerk_ss58: str | None = None
    # G2 S5/S6 (Law 1.10, PLAN 6.4 S5/S6, owner GO an owner ruling): what the admission rules know of each
    # member (admission.Activity, route-blind). With it, an Entrant is every member that has not
    # graduated (a full bond AND 7 days without a sanction: admission.is_entrant), and each
    # Entrant's credit first fills its Supplier bond (admission.bond_fill_split, at
    # unit_price_micro = USD micro per whole unit, the 7-day price). None = the older rule
    # (Entrant = not in bonded; no bond fill), so older evidence files rebuild unchanged.
    activities: Mapping[str, AD.Activity] | None = None
    unit_price_micro: int | None = None
    # an owner ruling HOLD (policing.PenaltyBook.held(day)): member -> decision id of a waiting / resumed
    # P2+ Review. The member's share of the day is held in reserve on the Treasury UID (not paid,
    # not burned) and listed in outputs.held; empty = nothing held (older files unchanged).
    held: Mapping[str, str] = field(default_factory=dict)
    # GFIX3 (review GF2-04): member -> EVERY decision id holding the member today, when there is
    # more than one (policing.held_all_from_records); the entry then lists them in decision_ids.
    # Empty = one hold per member (older files unchanged).
    held_also: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # G9 (review): the network the day runs on (the reader's own setting, never
    # written into the evidence, like clerk_ss58). On "finney" a floor-cap day without the row's
    # dollar value is refused; elsewhere it is noted in outputs.notes.
    network: str | None = None
    # RAIL-F: job id -> fee evidence row (fee_reader.read_fee) for every Rail F job of the day.
    # Published in the evidence inputs (with the holder); a Rail F job without a good row counts
    # for nobody. Every ok row is verified in full by run_epoch (fee_reader.verify_fee_row), on the
    # daily run and on every rebuild. Empty = no Rail F job (older files unchanged).
    fee_reads: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # FIX ROUND 2 (an owner ruling), FIX ROUND 3 (an owner ruling): vetted job id -> the independence entry of that
    # job: the record of economy/independence.py (buyer, supplier and credit_to are separate
    # parties) with the signature of the Clerk the reader names (clerk_ss58). Each entry is
    # checked here (format, job, network, signer); one that does not hold stops the day. Only
    # the SUPPLIER of a vetted job listed here keeps the uncapped (trusted) floor; its credit_to,
    # and both sides of any other vetted job, are capped by the fee like open work. Published
    # in the evidence inputs when not empty.
    vetted_independent: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # FIX ROUND 4 (R1, an owner ruling hard switch): the independence records above are refused on EVERY
    # network until this is True. The approval is the owner's rule, not a Clerk's signature; the
    # network file carries it (vetted_record_rule_approved, written only when True). Written into
    # the evidence inputs only when True, so a day computed without it reads as before.
    vetted_rule_approved: bool = False
    # FIX ROUND 3 (an owner ruling, grandfathering); FIX ROUND 4 (R3): escrow job id -> its POSTING RECORD
    # (economy/posting.py: a Clerk-signed record of the posting day of a job posted BEFORE the
    # cut-over day of the parameters and settled on or after it). A bare day string is refused.
    # Such a job keeps the old rule's terms (admission.job_rule). A job settled before the cut-over
    # day needs no entry, and a Rail F job carries its posting time itself. Published in the
    # evidence inputs when not empty; refused when the parameters name no cut-over day.
    posted_before_cutover: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # FIX ROUND 2 (cut-over): the reader's own cut-over day (never written into the evidence,
    # like network and clerk_ss58). Only with it, and only for a day before it, is a file
    # published under the old rule re-checked (invariant.epoch_gate). rebuild() sets it from its
    # caller; the validator command never does, so no new day runs under the old rule.
    legacy_replay_before_day: str | None = None
    # Rail F build: with fee rows the evidence also publishes the network's treasury_fee_address
    # and, FIX-5, each row's own dated TAO/USD: job id -> {asset, readings (the 7 UTC days before
    # the payment day), spot (at the payment block)} (fee_reader.tao_prices_for_payment). A rebuild
    # may pin the address from its own network file (rebuild(treasury_fee_address=...)).
    fee_treasury_address: str | None = None
    fee_prices: Mapping[str, Any] | None = None
    # Reader-only (never written): a chain source to re-read each fee transfer
    # (fee_reader.SubstrateFeeSource), tx hash -> job id of fee rows credited on earlier days, and
    # FIX-5 the verifier's own TAO/USD reader (roa.economy.tao_usd.TaoUsdReader from the reader's
    # network file) the published prices are checked against.
    fee_source: Any = None
    fee_prior_txs: Mapping[str, str] = field(default_factory=dict)
    fee_price_reader: Any = None


NEAR_SIGNATURE_FIELDS = ("clerk_ss58", "key_type", "signature")


@dataclass(frozen=True)
class EpochResult:
    evidence: dict[str, Any]
    evidence_sha256: str
    counted: list[D.CountedJob]
    scores: dict[str, C.MemberScore]
    shares: C.RowShares
    row: N.RowBuild


def _fraction_text(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def _inputs_dict(inputs: EpochInputs) -> dict[str, Any]:
    return {
        "members": inputs.members.to_list(),
        "registered": [[uid, hotkey] for uid, hotkey in sorted(inputs.registered.items())],
        "jobs": [job.to_dict() for job in sorted(inputs.jobs, key=lambda job: job.job_id)],
        "standing": dict(sorted(inputs.standing.items())),
        "treasury_uid": inputs.treasury_uid,
        "burn_uid": inputs.burn_uid,
        "miner_row_usd_micro": inputs.miner_row_usd_micro,
        # SD1: (a, b) or (a, b, utc). G9 (review G-02, review G-12): one form (selfdeal.normalise_edge),
        # so a file rebuilds to the same edges; an untimed edge is written with 2 items, never "None"
        "funding_edges": sorted(list(D.normalise_edge(edge)) for edge in inputs.funding_edges),
        "rate_card": dict(sorted(inputs.rate_card.items())),
        "burn_all": inputs.burn_all,
        "validation_start_sha256": inputs.validation_start_sha256,
        "bonded": None if inputs.bonded is None else sorted(inputs.bonded),
        "start_day": inputs.start_day,
        "probation_clusters": sorted(inputs.probation_clusters),
        **({"carry_in": N.carry_to_dict(inputs.carry_in)} if N.carry_to_dict(inputs.carry_in) else {}),
        **({"lane_a_bp_by_month": {str(m): v for m, v in sorted(inputs.lane_a_bp_by_month.items())}} if inputs.lane_a_bp_by_month else {}),
        **({"lane_b_council": {str(m): v for m, v in sorted(inputs.lane_b_council.items())}} if inputs.lane_b_council else {}),
        **({"lane_b_cuts_before": inputs.lane_b_cuts_before} if inputs.lane_b_cuts_before is not None else {}),
        **({"lane_b_cut_month_before": inputs.lane_b_cut_month_before} if inputs.lane_b_cut_month_before is not None else {}),
        **({"lane_b_replacement_evidence": {str(m): v for m, v in sorted(inputs.lane_b_replacement_evidence.items())}}
           if inputs.lane_b_replacement_evidence else {}),
        # CG3-2 (an owner ruling): hashes and fingerprints only, never a delivery's text
        **({"copy_items": [item.to_dict() for item in sorted(_public_copy_items(inputs), key=lambda item: item.record_id)]}
           if _public_copy_items(inputs) else {}),
        # CG4-3: the Clerk's signature over the near-copy audit root (only with a near finding)
        **({"near_audit_signature": dict(sorted(inputs.near_audit_signature.items()))} if inputs.near_audit_signature else {}),
        # G2 S5/S6: present only when given (older files keep their form and hash)
        **({"activities": {h: asdict(a) for h, a in sorted(inputs.activities.items())}} if inputs.activities is not None else {}),
        **({"unit_price_micro": inputs.unit_price_micro} if inputs.unit_price_micro is not None else {}),
        **({"held": dict(sorted(inputs.held.items()))} if inputs.held else {}),
        **({"held_also": {h: list(ids) for h, ids in sorted(inputs.held_also.items())}} if inputs.held_also else {}),
        **({"fee_reads": {j: dict(row) for j, row in sorted(inputs.fee_reads.items())}} if inputs.fee_reads else {}),
        **({"vetted_independent": {j: {**entry, "record": dict(entry["record"])} for j, entry in sorted(inputs.vetted_independent.items())}}
           if inputs.vetted_independent else {}),
        **({"posted_before_cutover": {j: {**entry, "record": dict(entry["record"])} for j, entry in sorted(inputs.posted_before_cutover.items())}}
           if inputs.posted_before_cutover else {}),
        **({"vetted_rule_approved": True} if inputs.vetted_rule_approved else {}),
        **({"fee_treasury_address": inputs.fee_treasury_address} if inputs.fee_reads else {}),
        **({"fee_prices": inputs.fee_prices} if inputs.fee_reads else {}),
        # Rail F build (review M-3): the network is published when known, so a rebuild runs the same
        # network rules (a file without it rebuilds as before, with no network)
        **({"network": inputs.network} if inputs.network is not None else {}),
    }


def check_near_signature(report: CP.CopyReport, signature: Mapping[str, str] | None,
                         expected_clerk: str | None = None) -> None:
    """Fix pass 4 (CG4-3): a report with a near-copy finding needs the Clerk's signature over
    its near_audit_root. No near finding: no signature may be given (nothing to sign).

    Fix pass 6 (F6-B-4): with expected_clerk (the Clerk named in the network file) the
    signature must be hers - a validator cannot sign its own near findings."""
    root = report.near_audit_root()
    if root is None:
        if signature:
            raise EvidenceError("a near-copy audit signature is given but the copy report has no near-copy finding")
        return
    if not isinstance(signature, Mapping) or set(signature) != set(NEAR_SIGNATURE_FIELDS) \
            or not all(isinstance(signature[name], str) and signature[name] for name in NEAR_SIGNATURE_FIELDS):
        raise EvidenceError("a near-copy finding needs the Clerk's signed audit root (near_audit_signature: clerk_ss58, key_type, signature)")
    from roa.common.keys import signature_from_hex, verify_signature  # key code only when there is something to verify

    try:
        ok = verify_signature(CP.near_audit_message(root), signature_from_hex(signature["signature"]), signature["clerk_ss58"], signature["key_type"])
    except Exception:  # a malformed signature, address or key type fails closed
        ok = False
    if not ok:
        raise EvidenceError("the near-copy audit root is not signed by the named Clerk")
    if expected_clerk is not None and signature["clerk_ss58"] != expected_clerk:
        raise EvidenceError("the near-copy audit root is signed by another Clerk than the one named in the network file")


def _public_copy_items(inputs: EpochInputs) -> list[CP.PublicDeliveryItem]:
    if inputs.copy_items:
        return [item.public() for item in inputs.copy_items]
    return list(inputs.copy_public)


def _check_copy_coverage(counted: Sequence[D.CountedJob], inputs: EpochInputs) -> None:
    """Fix pass 6 (F6-B-2): with copy evidence, every job credited today (its hold ends
    today) with supply above zero must have its delivery item. Before this the check ran one
    way only (every item must name a settled job), so a job left out of the Clerk's list was
    paid without ever being compared."""
    covered = {item.job_id for item in _public_copy_items(inputs)}
    missing = sorted(
        item.job.job_id
        for item in counted
        if item.supply_usd_micro > 0
        and item.job.job_id not in covered
        and C.days_between(item.job.settled_day, inputs.day) == inputs.params.hold_days
    )
    if missing:
        raise EvidenceError("with copy evidence every job credited today needs its delivery item; missing: " + ", ".join(missing))


def _lane_b_in_use(inputs: EpochInputs) -> bool:
    return bool(inputs.lane_a_bp_by_month or inputs.lane_b_council or inputs.lane_b_cuts_before is not None)


def _job_deterministic(jobs: Sequence[SettledJob]) -> dict[str, bool]:
    """CG3-3: the deterministic flag of each settled job, from its spec (SettledJob.deterministic)."""
    return {job.job_id: bool(getattr(job, "deterministic", False)) for job in jobs}


def apply_copy_report(counted: Sequence[D.CountedJob], report: CP.CopyReport, items: Sequence[CP.DeliveryItem]) -> list[D.CountedJob]:
    """Zero the supply side of every job whose delivery is a copy (before scoring)."""
    zero = CP.zeroed_job_ids(report, items)
    return [
        replace(item, supply_usd_micro=0, reasons=tuple(item.reasons) + (CP.ZEROED_JOB_REASON,)) if item.job.job_id in zero else item
        for item in counted
    ]


def _burn_all_shares() -> C.RowShares:
    """The whole miner row to the burn UID; no member, no Treasury, nothing stranded."""
    return C.RowShares(
        members={},
        treasury_tax=Fraction(0),
        treasury_unplaced=Fraction(0),
        stranded=Fraction(0),
        notes=(VS.BURN_ALL_NOTE,),
        burned=Fraction(1),
    )


def bond_fill(shares: C.RowShares, entrants: Sequence[str], inputs: EpochInputs) -> list[dict[str, Any]]:
    """G2 S5 (AF4, Law 1.10): an Entrant's first credit fills its Supplier bond of USD 100.

    Each Entrant's share of the row is valued in units (share x the row's dollar value / the
    7-day unit price) and split by admission.bond_fill_split into the part kept toward the bond
    and the part paid out. The row itself is not changed: the chain route is the collateral
    floor, which captures earned emission into the lock until the floor is met (docs collateral
    page; [A] until chain test G1.17). This record is what the floor must capture, published
    with the day's evidence so anyone can check it."""
    assert inputs.activities is not None
    price = inputs.unit_price_micro
    if not isinstance(price, int) or isinstance(price, bool) or price <= 0:
        raise EvidenceError("activities were given, so the S5 bond fill needs unit_price_micro (USD micro per whole unit, "
                            "the 7-day average: params.price_7d_avg), above 0")
    if inputs.miner_row_usd_micro is None:
        raise EvidenceError("the bond fill needs miner_row_usd_micro (the dollar value of the day's miner row)")
    out = []
    for hotkey in sorted(entrants):
        member = shares.members.get(hotkey)
        if member is None or member.share <= 0:
            continue
        units = int(member.share * inputs.miner_row_usd_micro * 10**9 // price)
        keep, pay = AD.bond_fill_split(units, inputs.activities.get(hotkey, AD.Activity()), inputs.params, price)
        if keep:
            out.append({"hotkey": hotkey, "uid": member.uid, "credit_units": units, "to_bond_units": keep, "paid_units": pay})
    return out


def carry_bond_fill(activities: Mapping[str, AD.Activity], fill: Sequence[Mapping[str, Any]],
                    unit_price_micro: int, day: str | None = None, params: EconomyParams | None = None) -> dict[str, AD.Activity]:
    """GFIX X10 (S5): the next day's activities after a day's bond fill, so the same fill is not
    shown again. A fixed bond (N11) gains the kept units in its lock; an unfixed bond gains their
    USD value at the day's 7-day price. The chain's lock read (G1.17, [A]) replaces this when it
    exists."""
    out = dict(activities)
    for item in fill:
        hotkey, keep = item["hotkey"], int(item["to_bond_units"])
        activity = out.get(hotkey, AD.Activity())
        if activity.bond_fixed_on is not None:
            # GFIX2 review GF-09: the kept units raise the collateral floor and the lock together
            # (is_bonded reads both)
            activity = replace(activity, bond_locked_alpha_units=activity.bond_locked_alpha_units + keep,
                               bond_floor_alpha_units=activity.bond_floor_alpha_units + keep)
        else:
            activity = replace(activity, bond_posted_usd_micro=activity.bond_posted_usd_micro + keep * unit_price_micro // 10**9)
        if day is not None and params is not None:
            # GFIX2 review GF-09: the day the bond becomes full starts the S6 clean-day clock
            if activity.sp_bond_full_on is None and AD.is_bonded(activity, params, AD.ROLE_SUPPLIER):
                activity = replace(activity, sp_bond_full_on=day)
            if activity.dc_bond_full_on is None and AD.is_bonded(activity, params, AD.ROLE_DEMAND):
                activity = replace(activity, dc_bond_full_on=day)
        out[hotkey] = activity
    return out


HELD_ON_TREASURY = "treasury-uid"
HELD_OWED = "owed-reserve"


def _hold_shares(shares: C.RowShares, held: Mapping[str, str], has_treasury: bool, *,
                 member_hotkeys: Sequence[str] | None = None, has_burn_uid: bool = False,
                 held_also: Mapping[str, Sequence[str]] | None = None) -> tuple[C.RowShares, list[dict[str, Any]]]:
    """#6836: move held members' shares to the Treasury reserve (treasury_held).

    GFIX2 review GF-01: with no Treasury UID registered the epoch does NOT fail for everyone. The
    held share goes to the burn UID's entry (so nobody else gains from it and the row stays
    whole) and is listed with reserve "owed-reserve": a recorded reserve the Treasury owes the
    member in the same alpha units if the Review is won (PenaltyBook.pay_hold reads the list the
    same way). Only when there is a share to hold and neither a Treasury UID nor a burn UID
    exists is the day refused (launch requires the burn UID).
    GFIX3 (review GF2-03, #6852 the daily run never stops): the held list is built from signed
    records, so a held hotkey that is no longer a member (it left the roll during the hold) is
    RECORDED (share 0, note not-a-member) and skipped; the run goes on. A member under two holds
    is listed once, under the earliest decision id, with every id in decision_ids."""
    if not held:
        return shares, []
    known = set(member_hotkeys) if member_hotkeys is not None else set(shares.members)
    for hotkey, decision_id in sorted(held.items()):
        if not isinstance(decision_id, str) or not decision_id:
            raise EvidenceError("a held member names its decision id")
    reserve = HELD_ON_TREASURY if has_treasury else HELD_OWED
    members = dict(shares.members)
    moved = Fraction(0)
    listed = []
    for hotkey, decision_id in sorted(held.items()):
        also = sorted({decision_id, *((held_also or {}).get(hotkey) or ())})
        extra = {"decision_ids": also} if len(also) > 1 else {}
        if hotkey not in known:
            listed.append({"hotkey": hotkey, "uid": None, "decision_id": decision_id, "share": "0", "note": "not-a-member", **extra,
                           **({} if has_treasury else {"reserve": reserve})})
            continue
        member = members.get(hotkey)
        if member is None or member.share <= 0:
            continue
        moved += member.share
        listed.append({"hotkey": hotkey, "uid": member.uid, "decision_id": decision_id, "share": _fraction_text(member.share), **extra,
                       **({} if has_treasury else {"reserve": reserve})})
        members[hotkey] = replace(member, floor=Fraction(0), supply=Fraction(0), demand=Fraction(0), share=Fraction(0))
    if moved > 0 and not has_treasury and not has_burn_uid:
        raise EvidenceError("#6836: held earnings need the Treasury UID, or the burn UID with an owed-reserve record; neither is configured")
    if has_treasury:
        return replace(shares, members=members, treasury_held=shares.treasury_held + moved), listed
    return replace(shares, members=members, burned=shares.burned + moved), listed


def _refuse_unapproved_vetted(vetted_independent: Mapping[str, Any], approved: Any, rule: str) -> None:
    """FIX ROUND 4 (R1, #9370 hard switch): every vetted-buyer independence record is refused on
    EVERY network until the owner approves the rule (vetted_record_rule_approved in the network file,
    carried as EpochInputs.vetted_rule_approved). A Clerk's signature is not that approval. Nothing
    is computed and nothing is written when a record is refused here."""
    del rule  # the record belongs to floorfix/2 (checked by run_epoch); the switch does not depend on it
    if vetted_independent and approved is not True:
        raise EvidenceError("vetted-buyer independence records are REFUSED: the rule is not approved (#9370); "
                            "they are used only once vetted_record_rule_approved is True in the network file")


def _flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise EvidenceError(f"{name} must be true or false")
    return value


def _stated_approval(raw: Mapping[str, Any]) -> bool:
    """FIX ROUND 5 (F4): the vetted_rule_approved line of an evidence file. It is a statement of the file,
    never the reader's switch (rebuild takes that from the network parameters)."""
    return _flag(raw.get("vetted_rule_approved", False), "vetted_rule_approved")


def _check_posted_before_cutover(inputs: EpochInputs, jobs: Sequence[SettledJob], rule: str) -> dict[str, str]:
    """FIX ROUND 3 (#9351 d); FIX ROUND 4 (R3): the posting days that keep a job on the old
    rule's terms come ONLY from a Clerk-signed posting record per job (economy/posting.py), bound
    to the job, the settlement, the poster and the network, and dated before the cut-over day.
    A bare day string, a hand-written entry or an entry for another job is refused. Returns
    {job id: posting day} of the entries that hold (the input of admission.job_rule)."""
    from roa.economy import posting as PO

    listed = inputs.posted_before_cutover
    by_id = {job.job_id: job for job in jobs}
    if not isinstance(listed, Mapping) or set(listed) - set(by_id):
        raise EvidenceError("a posting record is given for a job that is not a job of the day")
    if not listed:
        return {}
    start = inputs.params.invariant_rule_from_day
    if rule != RULE_FLOORFIX or start is None:
        raise EvidenceError("posting records before a cut-over need the rule " + RULE_FLOORFIX + " and its start day (invariant_rule_from_day)")
    days: dict[str, str] = {}
    for job_id, entry in listed.items():
        try:
            days[job_id] = PO.check_entry(entry, by_id[job_id], inputs.netuid, inputs.day, inputs.clerk_ss58, start)
        except PO.PostingError as exc:
            raise EvidenceError(f"the posting record of {job_id} does not hold: {exc}") from None
    return days


def run_epoch(inputs: EpochInputs) -> EpochResult:
    """Compute one epoch and make its evidence file.

    FIX ROUND 2: invariant.epoch_gate runs FIRST. An earned day whose parameters do not keep
    credit + floor + Welfare return + Introduction share at or below 0.85 raises here, before
    anything is scored: no result, so no evidence file and no row for any caller (the
    validator command, rebuild, the demo, the weekly jobs)."""
    if not isinstance(inputs.burn_all, bool):
        raise EvidenceError("burn_all must be true or false")
    try:
        rule = INV.epoch_gate(inputs.params, inputs.day, burn_all=inputs.burn_all,
                              legacy_replay_before_day=inputs.legacy_replay_before_day, standing=inputs.standing)
    except ConfigError as exc:
        raise EvidenceError(f"REFUSED before anything was computed: {exc}") from None
    if inputs.previous_evidence_sha256 is not None and not is_sha256_hex(inputs.previous_evidence_sha256):
        raise EvidenceError("previous_evidence_sha256 must be a hash, or null for the first epoch")
    jobs = sorted(inputs.jobs, key=lambda job: job.job_id)
    if len({job.job_id for job in jobs}) != len(jobs):
        raise EvidenceError("a job is listed twice")
    if not isinstance(inputs.burn_all, bool):
        raise EvidenceError("burn_all must be true or false")
    if inputs.validation_start_sha256 is not None and not is_sha256_hex(inputs.validation_start_sha256):
        raise EvidenceError("validation_start_sha256 must be a hash, or null")
    if inputs.burn_all and inputs.validation_start_sha256 is not None:
        raise EvidenceError("burn-all mode and a validation start cannot both be in force on one day")
    # G9 (review G-02, review G-12): every funding edge in one form; anything else is refused here
    try:
        funding_edges = [D.normalise_edge(edge) for edge in inputs.funding_edges]
        if inputs.network == "finney":  # G11 (an owner ruling): mainnet takes measured edges only (anti-dust)
            D.require_measured(funding_edges, "finney")
    except ValueError as exc:
        raise EvidenceError(f"a funding edge is malformed: {exc}") from None
    # WIRE (SD1): the direct-award factor fixed at award time (a = 0.5) reaches R8
    award_factor_bp = {job.job_id: job.award_factor_bp for job in jobs if job.award_factor_bp != BP}
    # RAIL-F (an owner ruling): the rail comes from the job record; fee rows only for Rail F jobs of the day
    rails = {job.job_id: job.rail for job in jobs if job.rail != RAIL_ESCROW}
    if not isinstance(inputs.fee_reads, Mapping) or set(inputs.fee_reads) - set(rails):
        raise EvidenceError("a fee read is given for a job that is not a Rail F job of the day")
    for job_id, row in inputs.fee_reads.items():
        if not isinstance(row, Mapping) or row.get("job_id") != job_id:
            raise EvidenceError("a fee read must be an object naming its own job")
    vetted_jobs = {job.job_id: job for job in jobs if job.demand_class == CLASS_VETTED}
    if not isinstance(inputs.vetted_independent, Mapping) or set(inputs.vetted_independent) - set(vetted_jobs):
        raise EvidenceError("an independence record is given for a job that is not a vetted job of the day")
    if inputs.vetted_independent and rule != RULE_FLOORFIX:
        raise EvidenceError("independence records belong to the rule " + RULE_FLOORFIX)
    _refuse_unapproved_vetted(inputs.vetted_independent, inputs.vetted_rule_approved, rule)
    for job_id, entry in inputs.vetted_independent.items():
        # FIX ROUND 3 (an owner ruling): the defined record, for this job and network, signed by the
        # Clerk the reader names. Anything else is refused, never skipped.
        try:
            IND.check_entry(entry, vetted_jobs[job_id], inputs.netuid, inputs.day, inputs.clerk_ss58)
        except IND.IndependenceError as exc:
            raise EvidenceError(f"the independence record of {job_id} does not hold: {exc}") from None
    posted_days = _check_posted_before_cutover(inputs, jobs, rule)
    _check_fee_reads(inputs, jobs)  # Rail F build (review H-2, review G14-02): every ok row verified, else refused
    # G9 (review G-01, review G-01): R2 dated per job, up to the scoring day (inputs.day)
    counted = D.count_jobs(
        jobs, inputs.members, inputs.params, funding_edges, inputs.rate_card, award_factor_bp=award_factor_bp,
        scoring_day=inputs.day, fee_reads=inputs.fee_reads,
    )
    _links_by_day, all_links = D.links_for_jobs(jobs, funding_edges, inputs.day)
    copy_report: CP.CopyReport | None = None
    if inputs.copy_items and inputs.copy_public:
        raise EvidenceError("give the Clerk's copy items or the published ones, not both")
    if inputs.copy_items:
        try:
            copy_report = CP.find_copies(
                list(inputs.copy_items), job_deterministic=_job_deterministic(jobs), task_texts=dict(inputs.copy_task_texts)
            )
        except CP.CopyError as exc:
            raise EvidenceError(f"the copy check inputs are malformed: {exc}") from None
        counted = apply_copy_report(counted, copy_report, list(inputs.copy_items))
    elif inputs.copy_public:
        # A rebuild from the published file: no texts; the report is re-checked from hashes,
        # fingerprints and the job specs (CG3-2/CG3-3).
        try:
            CP.check_deterministic(inputs.copy_public, _job_deterministic(jobs))
            copy_report = CP.report_from_public(list(inputs.copy_public), inputs.copy_report_published or {})
        except CP.CopyError as exc:
            raise EvidenceError(f"the published copy report does not hold: {exc}") from None
        counted = apply_copy_report(counted, copy_report, list(inputs.copy_public))
    if copy_report is not None:
        check_near_signature(copy_report, inputs.near_audit_signature, inputs.clerk_ss58)
        _check_copy_coverage(counted, inputs)  # fix pass 6 (F6-B-2): job -> item as well as item -> job
    elif inputs.near_audit_signature:
        raise EvidenceError("a near-copy audit signature is given without copy evidence")
    # v3.1: with a bond list, every member without a full role bond is an Entrant (CN-MI28; the 7 clean
    # days of graduation are the admission rules' business, economy/admission.py)
    entrants = None if inputs.bonded is None else sorted(m.hotkey for m in inputs.members if m.hotkey not in set(inputs.bonded))
    if inputs.activities is not None:
        # G2 S6: graduation = a full bond AND graduation_clean_days without a sanction (admission.is_entrant)
        entrants = AD.entrant_hotkeys(inputs.activities, [m.hotkey for m in inputs.members], inputs.day, inputs.params)
    scores = C.score_members(counted, inputs.members, inputs.params, inputs.day, entrants=entrants,
                             rails=rails, fee_reads=inputs.fee_reads)
    lane_b = C.lane_b_state(
        inputs.start_day, inputs.day, inputs.params, inputs.lane_a_bp_by_month, inputs.lane_b_council, inputs.lane_b_cuts_before,
        inputs.lane_b_cut_month_before, inputs.lane_b_replacement_evidence,
    )
    lane_b_bp = lane_b.b_bp
    has_treasury = inputs.treasury_uid is not None
    if inputs.burn_all:
        if inputs.burn_uid is None:
            raise N.NullRefused(["burn-all mode needs the burn UID: an empty row would pay every registered UID the same"])
        shares = _burn_all_shares()
    else:
        floor_eligible = None
        floor_caps = None
        floor_cap_missing = False
        floor_notes: list[str] = []
        if rule == RULE_FLOORFIX:
            # FIX ROUND 2 (an owner ruling): missing bond or row data never opens a floor, on any network.
            from roa.economy.admission import floor_eligible as _floor_eligible
            from roa.economy.admission import floor_fee_caps as _floor_fee_caps

            row_known = (isinstance(inputs.miner_row_usd_micro, int) and not isinstance(inputs.miner_row_usd_micro, bool)
                         and inputs.miner_row_usd_micro > 0)
            if inputs.bonded is None:
                floor_eligible = []  # no bond data: nobody is shown to hold a role bond, so nobody draws a floor
                floor_notes.append("AF2: no bond data was given; no alive floor today (rule " + RULE_FLOORFIX + ")")
            else:
                # FIX ROUND 3 (an owner ruling, Laws 1.8): an Entrant draws no alive floor. With the
                # admission records (activities) a member with a full bond that has not graduated
                # yet is still an Entrant; a bond alone does not open the floor.
                not_graduated = set(entrants or ())
                floor_eligible = [h for h in _floor_eligible(inputs.bonded, counted, inputs.day, inputs.params) if h not in not_graduated]
            if not row_known:
                if inputs.network == "finney":
                    raise EvidenceError("SD1: the alive-floor cap needs miner_row_usd_micro (the dollar value of the day's miner row); "
                                        "mainnet refuses the day without it")
                floor_notes.append("SD1: no row USD value; every fee-capped alive floor is 0 today (rule " + RULE_FLOORFIX + ")")
            floor_caps = _floor_fee_caps(counted, inputs.day, inputs.params, inputs.miner_row_usd_micro,
                                         fee_reads=inputs.fee_reads, vetted_independent=inputs.vetted_independent,
                                         posted_before_cutover=posted_days)
        elif inputs.bonded is not None and inputs.params.floor_requires_bond:
            from roa.economy.admission import floor_eligible as _floor_eligible
            from roa.economy.admission import floor_fee_caps as _floor_fee_caps

            # SD1 (F1): only jobs that COUNT after R1-R6 make a member active
            floor_eligible = _floor_eligible(inputs.bonded, counted, inputs.day, inputs.params)
            # SD1 (F1b): each UID's floor <= floor_fee_multiple x the fees it paid in the window (trusted work exempt)
            if not inputs.miner_row_usd_micro or inputs.miner_row_usd_micro <= 0:
                # G9 (review): no silent fail-open of the floor fee cap
                if inputs.network == "finney":
                    raise EvidenceError("SD1: the alive-floor cap needs miner_row_usd_micro (the dollar value of the day's miner row); "
                                        "mainnet refuses the day without it")
                floor_cap_missing = True
            floor_caps = _floor_fee_caps(counted, inputs.day, inputs.params, inputs.miner_row_usd_micro)
        shares = C.row_shares(
            scores,
            inputs.standing,
            inputs.params,
            has_treasury_uid=has_treasury,
            miner_row_usd_micro=inputs.miner_row_usd_micro,
            floor_eligible=floor_eligible,
            # old rule: an empty result meant "no cap"; rule floorfix/2 passes the caps as they are
            floor_cap_share=floor_caps if rule == RULE_FLOORFIX else (floor_caps or None),
            lane_b_bp=lane_b_bp,
            # G9 (review G-07, review G-05): the per-cluster caps see clusters joined by funding links
            clusters=D.funding_clusters(inputs.members, [m.hotkey for m in inputs.members], all_links),
            probation=inputs.probation_clusters,
        )
        if floor_cap_missing:
            shares = replace(shares, notes=tuple(shares.notes) + ("SD1 floor cap not applied: no row USD value",))
        if floor_notes:
            shares = replace(shares, notes=tuple(shares.notes) + tuple(floor_notes))
    held_list: list[dict[str, Any]] = []
    if not inputs.burn_all:
        shares, held_list = _hold_shares(shares, inputs.held, has_treasury,
                                         member_hotkeys=[m.hotkey for m in inputs.members], has_burn_uid=inputs.burn_uid is not None,
                                         held_also=inputs.held_also)
    row = N.build_row(
        shares,
        inputs.registered,
        inputs.netuid,
        inputs.day,
        inputs.version_key,
        treasury_uid=inputs.treasury_uid,
        max_uids=inputs.params.max_uids,
        burn_uid=inputs.burn_uid,
        carry_in=None if inputs.burn_all else inputs.carry_in,
    )
    if row.vector is None:
        # Fix round 1b (frozen CD-N-38 (3), CD-P-80: the no-miner row names only the burn
        # UID): the production path never yields an empty row (an empty row pays every registered UID the same).
        # A day on which no miner holds a share sends the burn row: exactly the burn UID at 65,535. Without a burn
        # UID the day is refused.
        burn_row = N.build_burn_only_row(inputs.registered, inputs.netuid, inputs.day, inputs.version_key,
                                         inputs.burn_uid)
        row = replace(burn_row, dropped=tuple(row.dropped) + tuple(burn_row.dropped))
    if inputs.burn_all:
        failures = VS.check_burn_row(row.vector, inputs.burn_uid)
        if failures:
            raise N.NullRefused(failures)
    outputs = {
        "mode": VS.MODE_BURN_ALL if inputs.burn_all else VS.MODE_EARNED,
        "reduced_jobs": D.report(counted),
        "suspects": D.suspects(counted),
        "scores": [
            {
                "hotkey": score.hotkey,
                "uid": score.uid,
                "work_trusted": _fraction_text(score.work_trusted),
                "work_open": _fraction_text(score.work_open),
                "contribution_trusted": _fraction_text(score.contribution_trusted),
                "contribution_open": _fraction_text(score.contribution_open),
                "tax_credit_supply": _fraction_text(score.tax_credit_supply),
                "tax_credit_demand": _fraction_text(score.tax_credit_demand),
                "jobs_supplied": score.jobs_supplied,
                "jobs_created": score.jobs_created,
                "work_entrant": _fraction_text(score.work_entrant),
            }
            for score in sorted(scores.values(), key=lambda item: item.uid)
        ],
        "shares": [item.to_dict() for item in sorted(shares.members.values(), key=lambda item: item.uid)],
        "lane_b_bp": None if inputs.burn_all else lane_b_bp,
        "treasury_tax": _fraction_text(shares.treasury_tax),
        "treasury_unplaced": _fraction_text(shares.treasury_unplaced),
        "stranded": _fraction_text(shares.stranded),
        "burned": _fraction_text(shares.burned),
        # CG4-7: today's Lane A credit in basis points of the miner row (rounded down); the
        # month's Lane A history is recomputed from these (check_chain_of_days)
        "lane_a_bp": 0 if inputs.burn_all else int(shares.lane_a * BP),
        "notes": list(shares.notes),
        "row": row.to_dict(),
    }
    if rule == RULE_FLOORFIX and not inputs.burn_all:
        # FIX ROUND 2: the rule and its terms for this day, with the Welfare cap in force
        # (welfare.month_linked_max reads it). Never written under the old rule or on a burn-all
        # day, so those files keep their bytes.
        outputs["invariant"] = INV.day_statement(inputs.params)
    if shares.lane_a_scaled and not inputs.burn_all:
        outputs["lane_a_scaled"] = True  # G9 (review G-09): read by weekly.lane_a_over_budget_from (N02)
    late_r2 = late_kickback_flags(counted, inputs.members, funding_edges, inputs.day)
    if late_r2:
        # G11 (review G10-03, review G10-08): money sent back AFTER a job's settled day zeroes it now;
        # credit already paid on earlier days is not clawed back, so the job goes to the Verifiers
        # (P-track) by this published flag. Written only when non-empty (older files keep their hash).
        outputs["late_r2_flags"] = late_r2
    if _lane_b_in_use(inputs):
        outputs["lane_b_cuts_taken"] = lane_b.cuts_taken
        outputs["lane_b_council_notice"] = lane_b.council_notice
        if lane_b.last_cut_month is not None:
            outputs["lane_b_last_cut_month"] = lane_b.last_cut_month  # CG3-5: carried to the next day
    if copy_report is not None:
        outputs["copies"] = copy_report.to_dict()  # zeroed records and incidents, published
    if inputs.activities is not None and not inputs.burn_all:
        outputs["bond_fill"] = bond_fill(shares, entrants or [], inputs)  # G2 S5
        bonds = AD.bond_records(inputs.activities, inputs.params)  # N11: amount, day, 7-day price
        if bonds:
            outputs["bonds_fixed"] = bonds
    if held_list:
        outputs["held"] = held_list  # an owner ruling
        if has_treasury:
            outputs["treasury_held"] = _fraction_text(shares.treasury_held)
        else:
            # GFIX2 review GF-01: no Treasury UID yet; the held share is owed from the Treasury (recorded reserve)
            outputs["held_owed"] = _fraction_text(sum((Fraction(item["share"]) for item in held_list), Fraction(0)))
    evidence = {
        "schema": EVIDENCE_SCHEMA,
        "netuid": inputs.netuid,
        "day": inputs.day,
        "version_key": inputs.version_key,
        "snapshot_block": inputs.snapshot_block,
        "previous_evidence_sha256": inputs.previous_evidence_sha256,
        "params": inputs.params.to_dict(),
        "params_sha256": inputs.params.sha256,
        "inputs": _inputs_dict(inputs),
        "outputs": outputs,
    }
    return EpochResult(
        evidence=evidence,
        evidence_sha256=hash_canonical(evidence),
        counted=counted,
        scores=scores,
        shares=shares,
        row=row,
    )


def _check_fee_reads(inputs: EpochInputs, jobs: Sequence[SettledJob]) -> None:
    """Rail F build: refuse the day when any ok fee row does not verify in full. Runs inside
    run_epoch, so neither the daily run nor a rebuild (nor a direct library call) can credit an
    unverified row. Rows with ok false credit nothing and pass."""
    from roa.economy import fee_reader as FR  # local import: fee_reader imports contribution only

    if not inputs.fee_reads:
        return
    by_id = {job.job_id: job for job in jobs}
    failures = []
    for job_id, row in sorted(inputs.fee_reads.items()):
        try:
            problems = FR.verify_fee_row(
                by_id[job_id], row, network=inputs.network, treasury_fee_address=inputs.fee_treasury_address,
                members=inputs.members, params=inputs.params, prices=inputs.fee_prices,
                source=inputs.fee_source, prior_txs=inputs.fee_prior_txs, price_reader=inputs.fee_price_reader,
            )
        except Exception as exc:  # FIX-3 (RF2-04): a malformed row is refused, never a traceback
            problems = [f"the fee row could not be checked ({type(exc).__name__})"]
        if problems:
            failures.append(f"{job_id}: " + "; ".join(problems))
    if FEE_SAME_DAY_REUSE_CHECK:
        # FIX-7 (review RAILF6 H1): one payment credits one job, also inside one day's file (the
        # single-file rebuild / verify --evidence path never runs the across-days check)
        reused = FR.reused_tx_jobs(inputs.fee_reads)
        if reused:
            failures.append("one fee transfer is credited to more than one job on the same day (no reuse): "
                            + ", ".join(reused))
    if failures:
        raise FeeRowRefused("a Rail F fee row does not verify - REFUSED: " + " | ".join(failures))


def inputs_from_evidence(evidence: Mapping[str, Any]) -> EpochInputs:
    """Read the inputs back out of a published evidence file."""
    if not isinstance(evidence, Mapping) or evidence.get("schema") != EVIDENCE_SCHEMA:
        raise EvidenceError(f"not a {EVIDENCE_SCHEMA} file")
    wanted = {
        "schema", "netuid", "day", "version_key", "snapshot_block", "previous_evidence_sha256",
        "params", "params_sha256", "inputs", "outputs",
    }  # fmt: skip
    if set(evidence) != wanted:
        raise EvidenceError("the evidence file must hold exactly: " + ", ".join(sorted(wanted)))
    try:
        params = EconomyParams.from_dict(evidence["params"])
        raw = evidence["inputs"]
        inputs = EpochInputs(
            netuid=evidence["netuid"],
            day=evidence["day"],
            version_key=evidence["version_key"],
            params=params,
            members=Members.from_list(raw["members"]),
            registered={int(uid): hotkey for uid, hotkey in raw["registered"]},
            jobs=[SettledJob.from_dict(item) for item in raw["jobs"]],
            standing=dict(raw["standing"]),
            treasury_uid=raw["treasury_uid"],
            burn_uid=raw["burn_uid"],
            miner_row_usd_micro=raw["miner_row_usd_micro"],
            funding_edges=[tuple(edge) for edge in raw["funding_edges"]],
            rate_card=dict(raw["rate_card"]),
            previous_evidence_sha256=evidence["previous_evidence_sha256"],
            snapshot_block=evidence["snapshot_block"],
            burn_all=raw["burn_all"],
            validation_start_sha256=raw["validation_start_sha256"],
            bonded=None if raw["bonded"] is None else tuple(raw["bonded"]),
            start_day=raw["start_day"],
            probation_clusters=tuple(raw["probation_clusters"]),
            carry_in=N.carry_from_dict(raw.get("carry_in")),
            lane_a_bp_by_month={int(m): v for m, v in (raw.get("lane_a_bp_by_month") or {}).items()},
            lane_b_council={int(m): v for m, v in (raw.get("lane_b_council") or {}).items()},
            lane_b_cuts_before=raw.get("lane_b_cuts_before"),
            # CG3-2: the file holds the public form only; a text in it is refused (an owner ruling)
            copy_public=tuple(CP.PublicDeliveryItem.from_dict(item) for item in (raw.get("copy_items") or ())),
            copy_report_published=(evidence.get("outputs") or {}).get("copies"),
            lane_b_cut_month_before=raw.get("lane_b_cut_month_before"),
            lane_b_replacement_evidence={int(m): v for m, v in (raw.get("lane_b_replacement_evidence") or {}).items()},
            near_audit_signature=raw.get("near_audit_signature"),
            activities=None if raw.get("activities") is None else {h: AD.Activity(**a) for h, a in raw["activities"].items()},
            unit_price_micro=raw.get("unit_price_micro"),
            held=dict(raw.get("held") or {}),
            held_also={h: tuple(ids) for h, ids in (raw.get("held_also") or {}).items()},
            fee_reads=dict(raw.get("fee_reads") or {}),
            vetted_independent=dict(raw.get("vetted_independent") or {}),
            posted_before_cutover=dict(raw.get("posted_before_cutover") or {}),
            # FIX ROUND 5 (F4): what the FILE states (written only as true: one form). It grants nothing by
            # itself: rebuild() refuses it unless the reader's network parameters carry the approval too.
            vetted_rule_approved=_stated_approval(raw),
            fee_treasury_address=raw.get("fee_treasury_address"),
            fee_prices=raw.get("fee_prices"),
            network=raw.get("network"),
        )
        if inputs.network not in (None, "local", "test", "finney"):
            # Rail F FIX-2 (RF-05): an unknown network name is refused, never read as a lax one
            raise EvidenceError("the evidence file names an unknown network")
        if inputs.fee_reads and not RAIL_F_EVIDENCE_VERIFIED:
            # Fail closed switch (kept): with the flag False any evidence carrying fee reads is refused.
            raise FeeRowRefused("the evidence file carries Rail F fee reads, which this version does not accept")
    except (FeeRowRefused, EvidenceError):
        raise
    except RoaError as exc:
        raise EvidenceError(f"the evidence file's inputs are malformed: {exc}") from None
    except (KeyError, TypeError, ValueError) as exc:
        raise EvidenceError(f"the evidence file's inputs are malformed: {type(exc).__name__}") from None
    if params.sha256 != evidence["params_sha256"]:
        raise EvidenceError("params_sha256 does not match the parameters in the file")
    for hotkey, factor in inputs.standing.items():
        if isinstance(factor, bool) or not isinstance(factor, int) or not 0 <= factor <= BP:
            raise EvidenceError("a standing factor must be a whole number of basis points from 0 to 10000")
    return inputs


def late_kickback_flags(counted: Sequence[Any], members: Any, funding_edges: Sequence[Any],
                        scoring_day: str) -> list[dict[str, Any]]:
    """G11 (review G10-03, review G10-08): jobs settled BEFORE the scoring day that R2 zeroes today only
    because of a funding edge dated after their settled day (a late kickback): the links as of the
    settled day alone did not link payer and maker. Aggregate: job id, settled day, flag. The R2
    check is forward-only (no clawback); this published flag is the Verifiers' lead (P-track)."""
    out = []
    for item in counted:
        job = item.job
        if job.settled_day >= scoring_day or not any(r.startswith(D.RULE_FUNDING) for r in item.reasons):
            continue
        at_settle = D.funding_links(funding_edges, job.settled_day)
        payers = D._identities(members, job.poster) | D._identities(members, job.credit_to)
        makers = D._identities(members, job.supplier)
        if any(b in at_settle.get(a, ()) for a in payers for b in makers):
            continue  # already linked when it settled: not a late kickback
        out.append({"job_id": job.job_id, "settled_day": job.settled_day, "flag": "late-R2-kickback"})
    return out


def rebuild(evidence: Mapping[str, Any], private_copy_items: Sequence[CP.DeliveryItem] | None = None,
            task_texts: Mapping[str, str] | None = None, clerk_ss58: str | None = None,
            legacy_before_day: str | None = None, vetted_rule_approved: bool = False, *,
            network: str | None = None, treasury_fee_address: str | None = None, fee_source: Any = None,
            prior_fee_txs: Mapping[str, str] | None = None, fee_price_reader: Any = None) -> EpochResult:
    """Recompute an epoch from its own evidence file; raise if the outputs differ.

    This is the check anyone can run: the published row follows from the published
    inputs under the published parameters, or this function says where it does not.

    Fix pass 3 (CG3-2): the copy report is re-checked from the public items. The Clerk (or
    an auditor holding the Clerk's texts) passes private_copy_items: every published
    fingerprint must then be the fingerprint of its text, and the full copy check (near
    copies included) must give the published report.

    Fix pass 4 (CG4-3): WITHOUT the Clerk's texts a near-copy finding cannot be re-derived, so
    it is accepted only under the Clerk-signed near_audit_root published in the day's
    evidence, and only when the caller names the Clerk it trusts (clerk_ss58, from the
    Council's published records): the root is recomputed from the published shared-shingle
    hashes (mismatch -> EvidenceError) and its signature must be that Clerk's. Without
    clerk_ss58 any near finding is refused. WITH the texts every finding is re-derived.

    FIX ROUND 2 (cut-over): legacy_before_day is the reader's cut-over day for this network
    (network file: invariant_rule_from_day). A file published under the old floor rule is
    re-checked under that rule, to the same bytes, only when its day lies before it; without a
    cut-over day such a file is refused. A file of the new rule dated before it is refused too.

    FIX ROUND 5 (F4, #9370): vetted_rule_approved is the READER's switch (network file:
    vetted_record_rule_approved), like clerk_ss58 and legacy_before_day. It is never taken from the
    evidence file: a file that says the rule is approved is refused unless the reader's own
    parameters say so too. Default False, so a re-check that names no network trusts no such file.
    """
    inputs = inputs_from_evidence(evidence)
    if inputs.vetted_rule_approved and vetted_rule_approved is not True:
        raise EvidenceError("REFUSED: the evidence file says the vetted-buyer rule is approved, but the network parameters of this "
                            "re-check do not (#9370): the switch is read from the network file, never from an evidence file")
    if legacy_before_day is not None:
        inputs = replace(inputs, legacy_replay_before_day=legacy_before_day)
    # Rail F build (review M-3): the rebuild runs the evidence's own network (published since this
    # build). A reader that pins its network (its own network file) refuses a file of another
    # network; a file written before the network was published is ALSO run once under the pinned
    # network, so the network's own refusals (e.g. finney: a floor-cap day without the row's dollar
    # value) fire on it too.
    if network is not None and inputs.network is not None and inputs.network != network:
        raise FeeRowRefused(f"the evidence file is for network {inputs.network!r}, not {network!r} - REFUSED")
    # FIX-7 (review RAILF6 M1): a networkless file is run ONCE, under the pinned network, AFTER the
    # address checks and the reader's own fee pins (chain source, prior txs, price reader) are in
    # place; the old pre-run ran without the pins and so refused every honest networkless file.
    pinned_in = network is not None and inputs.network is None
    if inputs.fee_reads:
        ok_rows = any(isinstance(row, Mapping) and row.get("ok") is True for row in inputs.fee_reads.values())
        if treasury_fee_address is not None and inputs.fee_treasury_address != treasury_fee_address:
            raise FeeRowRefused("the evidence's treasury_fee_address is not the one in the reader's network file - REFUSED")
        if ok_rows and treasury_fee_address is None:
            # Rail F FIX-2 (RF-05): on EVERY network, also a file that calls itself "local": the
            # file's own word never decides which checks run on its credited fee rows
            raise FeeRowRefused("credited Rail F fee rows: the rebuild needs the treasury_fee_address of the reader's own "
                                "network file (never the one the file names; use --config) - REFUSED")
        if ok_rows and network is None:
            # FIX-6 (unused library path): an address pinned without the network would let a file
            # that calls itself "local" skip the price and chain checks on its credited rows
            raise FeeRowRefused("credited Rail F fee rows: the rebuild needs the network of the reader's own network "
                                "file too (never the file's own word; use --config) - REFUSED")
        # FIX-5: fee_price_reader = the reader's own fixed public TAO/USD sources (never the file's numbers)
        inputs = replace(inputs, fee_source=fee_source, fee_prior_txs=dict(prior_fee_txs or {}),
                         fee_price_reader=fee_price_reader)
    published_copies = (evidence.get("outputs") or {}).get("copies")
    if private_copy_items is None and isinstance(published_copies, Mapping) \
            and any(isinstance(row, Mapping) and row.get("reason") == CP.REASON_NEAR_TEXT for row in published_copies.get("zeroed") or ()):
        signer = (inputs.near_audit_signature or {}).get("clerk_ss58")
        if clerk_ss58 is None:
            raise EvidenceError("the copy report has a near-copy finding: a rebuild without the Clerk's texts needs the Clerk's address (clerk_ss58) to check her signed audit root")
        if signer != clerk_ss58:
            raise EvidenceError("the near-copy audit root is not signed by the Clerk named for this rebuild")
    if clerk_ss58 is not None:
        inputs = replace(inputs, clerk_ss58=clerk_ss58)  # fix pass 6 (F6-B-4): run_epoch pins the Clerk too
    if private_copy_items is not None:
        try:
            CP.verify_fingerprints(list(inputs.copy_public), list(private_copy_items))
            full = CP.find_copies(list(private_copy_items), job_deterministic=_job_deterministic(inputs.jobs), task_texts=dict(task_texts or {}))
        except CP.CopyError as exc:
            raise EvidenceError(f"the Clerk's texts do not match the published copy evidence: {exc}") from None
        if full.to_dict() != (evidence.get("outputs") or {}).get("copies"):
            raise EvidenceError("the full copy check on the Clerk's texts does not give the published copy report")
    if pinned_in:
        try:
            result = run_epoch(replace(inputs, network=network))
        except FeeRowRefused:
            raise  # Rail F FIX-2 (RF-10): a fee refusal stays a REFUSED, never an ERROR
        except (RoaError, ValueError) as exc:
            raise EvidenceError(f"the evidence file does not hold under the {network} rules: {exc}") from None
        # the file names no network: compare and hash it in its own (networkless) form
        own = dict(result.evidence)
        own["inputs"] = {k: v for k, v in own["inputs"].items() if k != "network"}
        result = replace(result, evidence=own, evidence_sha256=hash_canonical(own))
    else:
        result = run_epoch(inputs)
    theirs, ours = evidence["outputs"], result.evidence["outputs"]
    if theirs != ours:
        differing = sorted(key for key in set(theirs) | set(ours) if theirs.get(key) != ours.get(key))
        raise EvidenceError("the outputs do not follow from the inputs; differing parts: " + ", ".join(differing))
    if result.evidence["inputs"] != evidence["inputs"]:
        raise EvidenceError("the inputs are not written in the canonical order")
    return result


def _file_rule(item: Mapping[str, Any]) -> str:
    """The extended-Invariant rule an evidence file was computed under (its own parameters)."""
    return item["params"].get("invariant_rule", RULE_LEGACY)


def _check_rule_order(files: Sequence[Mapping[str, Any]], legacy_before_day: str | None) -> None:
    """FIX ROUND 2 (cut-over): over the earned days of a chain the rule changes at most once,
    from the old rule to floorfix/2, never back; the first day of the new rule is not before
    the start day its own parameters name; and with the reader's cut-over day, every earned
    old-rule day lies before it and every earned new-rule day on or after it."""
    first_new: str | None = None
    for item in files:
        if not _earned(item) or not isinstance(item.get("params"), Mapping):
            continue  # a file without parameters is refused by rebuild(); this check only orders rules
        rule, day = _file_rule(item), item["day"]
        if rule == RULE_FLOORFIX:
            first_new = first_new or day
            start = item["params"].get("invariant_rule_from_day")
            if start is not None and day < start:
                raise EvidenceError(f"the evidence of {day} is dated before the start day of its own rule ({start})")
            if legacy_before_day is not None and day < legacy_before_day:
                raise EvidenceError(f"the evidence of {day} carries the rule {RULE_FLOORFIX} before the cut-over day {legacy_before_day}")
        elif rule == RULE_LEGACY:
            if first_new is not None:
                raise EvidenceError(f"the evidence of {day} goes back to the rule {RULE_LEGACY} after {first_new} ran under {RULE_FLOORFIX}")
            if legacy_before_day is not None and not day < legacy_before_day:
                raise EvidenceError(f"the evidence of {day} carries the rule {RULE_LEGACY} on or after the cut-over day {legacy_before_day}")
        else:
            raise EvidenceError(f"the evidence of {day} names a rule this version does not know")


def check_chain_of_days(files: Sequence[Mapping[str, Any]], legacy_before_day: str | None = None) -> None:
    """Evidence files in day order: each must name the hash of the one before it.

    Fix pass 6 (F6-C-3, DS6-c1/c2, GLM6-4): one start day for the whole chain; an
    earned-mode file under a signed validation start must name it; and the chain is checked
    from month 1 (its first earned-mode file lies in month 1), so a chain begun later cannot
    reset the Lane B cuts. Every month that has ended is claimed (see _check_lane_a_history)."""
    _check_one_start(files)
    _check_rule_order(files, legacy_before_day)
    _check_fee_tx_reuse(files)  # Rail F build: one fee transfer credits one job, across all days
    previous: Mapping[str, Any] | None = None
    for item in files:
        if previous is not None:
            if item["day"] <= previous["day"]:
                raise EvidenceError("the evidence files are not in day order")
            if item["previous_evidence_sha256"] != hash_canonical(dict(previous)):
                raise EvidenceError(f"the evidence of {item['day']} does not name the evidence of {previous['day']}")
            _check_lane_b_carried(previous, item)
        previous = item
    _check_lane_a_history(files)
    _check_replacement_evidence(files)


#: Months are 30-day spans counted from day S (as lane_b_state counts them).
MONTH_DAYS = 30


def _check_fee_tx_reuse(files: Sequence[Mapping[str, Any]]) -> None:
    from roa.economy import fee_reader as FR

    days = {}
    for item in files:
        rows = ((item.get("inputs") or {}).get("fee_reads") or {}) if isinstance(item, Mapping) else {}
        if rows:
            days[str(item.get("day"))] = rows
    reused = FR.reused_tx_across_days(days)
    if reused:
        raise FeeRowRefused("a Rail F fee transfer is credited to more than one job across days - REFUSED: "
                            + ", ".join(f"{day} {job}" for day, job in reused))


def prior_fee_txs(files: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """tx hash (normalised) -> job id of every ok fee row in earlier evidence files."""
    from roa.economy import fee_reader as FR

    out: dict[str, str] = {}
    for item in files:
        for job_id, row in sorted(((item.get("inputs") or {}).get("fee_reads") or {}).items()):
            if isinstance(row, Mapping) and row.get("ok") is True and row.get("tx_hash"):
                out.setdefault(FR._tx_key(row["tx_hash"]), job_id)
    return out


def _evidence_month(item: Mapping[str, Any]) -> int:
    """The month number of an evidence file, counted like lane_b_state (30-day months from day S)."""
    start = (item.get("inputs") or {}).get("start_day")
    return 1 if start is None else max(0, C.days_between(start, item["day"])) // 30 + 1


def _earned(item: Mapping[str, Any]) -> bool:
    """An evidence file of an earned-mode day (Lane B applies); burn-all days are left out."""
    return (item.get("inputs") or {}).get("burn_all") is not True


def _check_one_start(files: Sequence[Mapping[str, Any]]) -> None:
    """Fix pass 6 (F6-C-3 c, DS6-c1, DS6-c2): the start day is one fact for the whole chain."""
    earned = [item for item in files if _earned(item)]
    for item in earned:
        inputs = item.get("inputs") or {}
        if inputs.get("validation_start_sha256") is not None and inputs.get("start_day") is None:
            raise EvidenceError(f"the evidence of {item['day']} is in earned mode under a validation start but names no "
                                "start_day (the Lane B months are counted from it)")
    if len({(item.get("inputs") or {}).get("start_day") for item in earned}) > 1:
        raise EvidenceError("the evidence files name more than one start_day: one start day holds for the whole chain")
    if earned and _evidence_month(earned[0]) > 1:
        raise EvidenceError(f"the chain's first earned-mode file ({earned[0]['day']}) is in month {_evidence_month(earned[0])}: "
                            "check the chain from day S (month 1), or the Lane B cuts cannot be checked")


def _check_lane_a_history(files: Sequence[Mapping[str, Any]]) -> None:
    """Fix pass 4 (CG4-7): Lane A history is never taken on a validator's word. Each claimed
    lane_a_bp_by_month[m] must be the Lane A credit recomputed from month m's own evidence in
    this chain: the mean of its days' outputs.lane_a_bp, rounded down. A month is claimed only
    after it ends. A month inside the chain's span with no evidence day may only be claimed as 0.

    Fix pass 5 (CG5-4): a month with evidence days is claimed only when EVERY one of its
    MONTH_DAYS days has an evidence file in this chain; the mean of the days present is
    never enough (publishing only the high days would inflate it). A month before the
    chain's first day cannot be recomputed here and may only be claimed as 0: check the
    chain from day S.

    Fix pass 6 (F6-C-3 a/b): (b) the month's figure is the sum of its days' lane_a_bp over
    MONTH_DAYS - a day with no evidence file counts as 0, so leaving days out can only lower
    the figure, never raise it, and one lost day no longer blocks a month for ever; (a) an
    earned-mode file in month M must claim EVERY month 1 .. M-1 (b falls when outside work
    replaces it: leaving a month unclaimed cannot hold b up)."""
    # Fix pass 6: burn-all days pay no Lane A and Lane B does not apply to them, so only
    # earned-mode files are read here (a burn-all day never counts as a day of month 1).
    files = [item for item in files if _earned(item)]
    if not files:
        return
    daily: dict[int, list] = {}
    covered: dict[int, set] = {}
    first_month = _evidence_month(files[0])
    for item in files:
        month = _evidence_month(item)
        claims = (item.get("inputs") or {}).get("lane_a_bp_by_month") or {}
        for key, value in claims.items():
            m = int(key)
            if m >= month:
                raise EvidenceError(f"the evidence of {item['day']} claims Lane A for month {m}, which has not ended")
            if m < first_month:
                if value != 0:
                    raise EvidenceError(f"the evidence of {item['day']} claims {value} bp of Lane A for month {m}, which is before this chain's first file: check the chain from day S")
                continue
            days = daily.get(m)
            if not days:
                if value != 0:
                    raise EvidenceError(f"the evidence of {item['day']} claims {value} bp of Lane A for month {m}, which has no evidence day")
                continue
            if any(day is None for day in days):
                raise EvidenceError(f"Lane A of month {m} cannot be recomputed: an evidence day of that month has no lane_a_bp")
            recomputed = sum(days) // MONTH_DAYS  # fix pass 6 (F6-C-3 b): a day without evidence counts as 0
            if value != recomputed:
                raise EvidenceError(f"the evidence of {item['day']} claims {value} bp of Lane A for month {m}; that month's evidence gives {recomputed}")
        if _earned(item) and (item.get("inputs") or {}).get("start_day") is not None:
            claimed = {int(key) for key in claims}
            unclaimed = [m for m in range(1, month) if m not in claimed]
            if unclaimed:
                raise EvidenceError(f"the evidence of {item['day']} leaves Lane A of month(s) {unclaimed} unclaimed: every month "
                                    "that has ended is claimed (fix pass 6, F6-C-3)")
        lane_a = (item.get("outputs") or {}).get("lane_a_bp")
        daily.setdefault(month, []).append(lane_a if isinstance(lane_a, int) and not isinstance(lane_a, bool) else None)
        covered.setdefault(month, set()).add(item["day"])


def _check_replacement_evidence(files: Sequence[Mapping[str, Any]]) -> None:
    """Fix pass 5 (CG5-2): a replacement evidence hash is never self-certified. Every
    lane_b_replacement_evidence[m] must equal the canonical hash of month m's FINAL evidence
    file in this chain (the last file of month m, which exists only once month m has ended).
    A month that has not ended, or that has no evidence file in the chain, is refused."""
    last_of_month: dict[int, Mapping[str, Any]] = {}
    for item in [item for item in files if _earned(item)]:  # fix pass 6: earned-mode days only
        month = _evidence_month(item)
        claims = (item.get("inputs") or {}).get("lane_b_replacement_evidence") or {}
        for key, value in claims.items():
            try:
                m = int(key)
            except (TypeError, ValueError):
                raise EvidenceError(f"the evidence of {item['day']} names replacement evidence for a month that is not a number") from None
            if m >= month:
                raise EvidenceError(f"the evidence of {item['day']} names replacement evidence of month {m}, which has not ended")
            final = last_of_month.get(m)
            if final is None:
                raise EvidenceError(f"the replacement evidence of month {m} cannot be checked: month {m} has no evidence file in this chain")
            if value != hash_canonical(dict(final)):
                raise EvidenceError(f"the replacement evidence hash of month {m} is not the hash of month {m}'s final evidence file ({final['day']})")
        last_of_month[month] = item


def _check_lane_b_carried(previous: Mapping[str, Any], item: Mapping[str, Any]) -> None:
    """Fix pass 2 (#6400): Lane B facts carry from day to day. The cuts recorded yesterday are
    today's lane_b_cuts_before, and a month of Lane A history once published is never changed."""
    before = previous.get("outputs", {}).get("lane_b_cuts_taken")
    inputs = item.get("inputs", {})
    if before is not None and inputs.get("lane_b_cuts_before") != before:
        raise EvidenceError(f"the evidence of {item['day']} does not carry the {before} Lane B cuts recorded the day before")
    last = previous.get("outputs", {}).get("lane_b_last_cut_month")
    if last is not None and inputs.get("lane_b_cut_month_before") != last:
        raise EvidenceError(f"the evidence of {item['day']} does not carry the month of the latest Lane B cut ({last})")
    for month, value in (previous.get("inputs", {}).get("lane_b_replacement_evidence") or {}).items():
        if (inputs.get("lane_b_replacement_evidence") or {}).get(month, value) != value:
            raise EvidenceError(f"the evidence of {item['day']} rewrites the replacement evidence hash of month {month}")
    old = previous.get("inputs", {}).get("lane_a_bp_by_month") or {}
    new = inputs.get("lane_a_bp_by_month") or {}
    for month, value in old.items():
        if month in new and new[month] != value:
            raise EvidenceError(f"the evidence of {item['day']} rewrites Lane A of month {month}")
    for month, value in (previous.get("inputs", {}).get("lane_b_council") or {}).items():
        if (inputs.get("lane_b_council") or {}).get(month, value) != value:
            raise EvidenceError(f"the evidence of {item['day']} rewrites the Council's Lane B decision of month {month}")