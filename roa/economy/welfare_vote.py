"""A Welfare vote from proposal to payment, end to end (BUILD-NOTES item 7).

    1 proposal   the opener publishes the spend lines (checked by welfare.check_month,
                 under the Welfare cap in force for the month's money: linked_cap) and
                 the voting window
    2 ballots    each member signs a ballot (ROA-WELFARE-BALLOT/1) with its own hotkey;
                 the cluster is read from the registry, never from the ballot
    3 count      one ballot per Operator cluster (the first valid one counts), inside the
                 window, members only; weights from the roll and tenure; welfare.tally
    4 tally      the tally record is signed (ROA-WELFARE-TALLY/1) by the Clerk, the
                 opener and 2 Verifiers; its hash goes on chain
    5 payment    allowed only when all four signatures hold, the hash is on chain and the
                 72-hour challenge window has passed (welfare.payment_allowed)

[A] tenure: full weight after 180 days of membership, linear before (a proposed curve).
"""

from __future__ import annotations

import datetime as _dt
from fractions import Fraction
from typing import Any, Mapping, Sequence

from roa.common.canonical import hash_canonical
from roa.common.errors import RoaError
from roa.economy import admission as AD
from roa.economy import signed as S
from roa.economy import welfare as WF
from roa.economy.members import Member, Members
from roa.economy.params import BP, EconomyParams, launch_params

PROPOSAL_SCHEMA = "roa.welfare-proposal/1"
BALLOT_SCHEMA = "roa.welfare-ballot/1"
TALLY_SCHEMA = "roa.welfare-tally/1"
TALLY_BUNDLE_SCHEMA = "roa.welfare-tally-bundle/1"
FULL_TENURE_DAYS = 180


class VoteError(RoaError):
    """A Welfare vote step was refused."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise VoteError(message)


def _utc(value: str) -> _dt.datetime:
    try:
        return _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise VoteError("a time is written YYYY-MM-DDTHH:MM:SSZ") from None


def month_evidence_sha256(month_evidence: Sequence[Mapping[str, Any]]) -> str:
    """FIX ROUND 5 (F1): one hash for the evidence files of a funded month: the canonical hash of
    [[day, sha256 of that day's evidence file], ...] in day order. A proposal states it, so the count
    is made on the very files the proposal was built on, and anyone can compare them with the
    published days."""
    try:
        return hash_canonical(sorted([str(item["day"]), hash_canonical(dict(item))] for item in month_evidence))
    except (KeyError, TypeError, ValueError):
        raise WF.WelfareError("an evidence file of the funded month cannot be hashed (no day, or not canonical JSON)") from None


_PROTECTED_REBUILD_KWARGS = frozenset({"prior_fee_txs", "clerk_ss58", "legacy_before_day", "vetted_rule_approved"})


def verify_month(params: EconomyParams, month_evidence: Sequence[Mapping[str, Any]], *, clerk_ss58: str | None = None,
                 vetted_rule_approved: bool = False, rebuild_kwargs: Mapping[str, Any] | None = None) -> None:
    """FIX ROUND 5 (F1): every day file of the funded month is rebuilt from its own inputs
    (pipeline.rebuild: the mode follows from inputs.burn_all, the outputs and the published Welfare
    cap from the inputs under the file's parameters) before the month is used. A file that does not
    rebuild is REFUSED, whatever it states: a relabelled day, a stripped day, a hand-made figure.
    The cut-over day is the one of the parameters that read the month; the Clerk and the #9370 switch
    are the reader's (network file), never the file's."""
    from roa.economy import pipeline as PL  # here, not at import: pipeline is the heavier module

    # Rail F: one fee transfer credits one job across the whole month, and each file is rebuilt
    # knowing the transfers credited on earlier days, with the reader's own Rail F settings
    # (rebuild_kwargs: network, treasury_fee_address, fee_source, fee_price_reader from the network
    # file, as the validator path). Without them a file with credited fee rows is refused (fail closed).
    # FIX 1: the month is materialised ONCE (a generator is read once, never twice) and every
    # rebuild runs over that same sorted list; the keywords verify_month sets itself are refused.
    # FIX 2: a rebuild_kwargs that is not a mapping is refused (WelfareError, not TypeError).
    if rebuild_kwargs is not None and not isinstance(rebuild_kwargs, Mapping):
        raise WF.WelfareError("REFUSED: rebuild_kwargs is not a mapping")
    extra = dict(rebuild_kwargs or {})
    clash = sorted(set(extra) & _PROTECTED_REBUILD_KWARGS)
    if clash:
        raise WF.WelfareError(f"REFUSED: rebuild_kwargs may not set {', '.join(clash)} (verify_month sets them)")
    try:
        ordered = sorted(list(month_evidence), key=lambda item: str(item["day"]))
        PL._check_fee_tx_reuse(ordered)
    except Exception as exc:
        raise WF.WelfareError(f"REFUSED: the evidence files of the funded month do not hold together "
                              f"({type(exc).__name__}: {exc})") from None
    for index, item in enumerate(ordered):
        day = item.get("day") if isinstance(item, Mapping) else None
        try:
            PL.rebuild(item, clerk_ss58=clerk_ss58, legacy_before_day=params.invariant_rule_from_day,
                       vetted_rule_approved=vetted_rule_approved, prior_fee_txs=PL.prior_fee_txs(ordered[:index]),
                       **extra)
        except Exception as exc:  # a file that does not rebuild is never used
            raise WF.WelfareError(f"REFUSED: the evidence of {day} does not rebuild from its own inputs, so the funded month "
                                  f"cannot be read ({type(exc).__name__}: {exc})") from None


def rail_f_settings(config: Any, chain_factory: Any = None, settings: Any = None) -> dict[str, Any]:
    """The Rail F settings a month rebuild needs, read from the reader's OWN network file: the same
    pins the validator path gives pipeline.rebuild (network, treasury_fee_address, fee_price_reader
    and, with a chain, fee_source). No network file: no settings, so a Rail F month is refused."""
    from roa.economy.__main__ import _rebuild_pins  # the validator's own builder, so both paths match

    return _rebuild_pins(config, chain_factory, settings)


def linked_cap(params: EconomyParams, month_evidence: Sequence[Mapping[str, Any]], *, funded_month_start: str,
               clerk_ss58: str | None = None, vetted_rule_approved: bool = False,
               rebuild_kwargs: Mapping[str, Any] | None = None) -> Fraction:
    """FIX ROUND 3 (#9351 a): the Welfare cap a proposal is held to (activity-linked + grants +
    voter-linked vendors, as a share of its spending): the LOWER of the cap in force under the
    parameters (invariant.welfare_cap_in_force) and the lowest cap published by the earned days
    whose money is spent (welfare.month_linked_max). Refused (ConfigError, WelfareError) when
    either cannot be computed: no evidence, an earned day without its figure, parameters that
    fail the combined check. A cap is never assumed to be the full 40%.

    FIX ROUND 5 (F1): the month is first read (welfare.month_linked_max: whole month, modes that
    follow from the inputs, no burn-all day after validation started) and then EVERY day file is
    rebuilt from its own inputs (verify_month). Only then is the cap returned. clerk_ss58 and
    vetted_rule_approved are the reader's network values for that rebuild."""
    from roa.economy.invariant import require_combined_invariant, welfare_cap_in_force

    month_evidence = tuple(month_evidence)  # FIX 2: read once, so a generator is not used up before verify_month
    require_combined_invariant(params)
    if not isinstance(funded_month_start, str):
        raise WF.WelfareError("the funded month is not named (funded_month_start): no Welfare cap can be read for the vote")
    # FIX ROUND 4 (R2): the cut-over day of the parameters that read the month (the same day the network names)
    month_cap = WF.month_linked_max(month_evidence, month_start=funded_month_start, cutover=params.invariant_rule_from_day)
    verify_month(params, month_evidence, clerk_ss58=clerk_ss58, vetted_rule_approved=vetted_rule_approved,
                 rebuild_kwargs=rebuild_kwargs)
    return min(welfare_cap_in_force(params), month_cap)


def _cap_text(cap: Fraction) -> str:
    return f"{cap.numerator}/{cap.denominator}"


def build_proposal(
    proposal_id: str,
    lines: Sequence[WF.SpendLine],
    arrived_usd: int,
    opens_utc: str,
    closes_utc: str,
    opener: str,
    *,
    month_evidence: Sequence[Mapping[str, Any]],
    funded_month_start: str,
    params: EconomyParams | None = None,
    clerk_ss58: str | None = None,
    vetted_rule_approved: bool = False,
    rebuild_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """FIX ROUND 3 (#9351 a): month_evidence (the evidence files of the days whose Welfare money
    the proposal spends) is REQUIRED. The lines are checked against linked_cap(params,
    month_evidence), and the proposal states that cap (linked_max), so the count re-checks the
    same number.

    FIX ROUND 4 (R4): funded_month_start (the first day of the 30-day month the money is funded
    from) is REQUIRED too, and month_evidence must hold every day of that month and no other day
    (welfare.month_linked_max). The proposal states it (funded_month_start), and count re-checks it.

    FIX ROUND 5 (F1): every day file is rebuilt first (linked_cap), and the proposal states the hash
    of the month's files (funded_month_evidence_sha256), which count re-checks."""
    month_evidence = tuple(month_evidence)  # FIX 2: read once (linked_cap + the hash below see the same files)
    cap = linked_cap(params or launch_params(), month_evidence, funded_month_start=funded_month_start,
                     clerk_ss58=clerk_ss58, vetted_rule_approved=vetted_rule_approved, rebuild_kwargs=rebuild_kwargs)
    problems = WF.check_month(lines, arrived_usd, linked_max=cap)
    _need(not problems, "the spend lines break the Welfare rules: " + "; ".join(problems))
    _need(_utc(opens_utc) < _utc(closes_utc), "the window closes after it opens")
    return {
        "schema": PROPOSAL_SCHEMA,
        "proposal_id": proposal_id,
        "opener": opener,
        "opens_utc": opens_utc,
        "closes_utc": closes_utc,
        "arrived_usd": arrived_usd,
        "funded_month_start": funded_month_start,
        "funded_month_evidence_sha256": month_evidence_sha256(month_evidence),
        "linked_max": _cap_text(cap),
        "lines": [
            {"usd": line.usd, "category": line.category, "cluster": line.cluster, "per_head": line.per_head,
             "cash": line.cash, "vendor_linked_to_voter": line.vendor_linked_to_voter,
             "from_unsold_alpha": line.from_unsold_alpha}  # fmt: skip
            for line in lines
        ],
    }


def proposal_sha256(proposal: Mapping[str, Any]) -> str:
    return hash_canonical(dict(proposal))


def cast_ballot(proposal: Mapping[str, Any], voter: Any, yes: bool, cast_utc: str) -> dict[str, Any]:
    record = {
        "schema": BALLOT_SCHEMA,
        "proposal_id": proposal["proposal_id"],
        "proposal_sha256": proposal_sha256(proposal),
        "voter": str(voter.ss58_address),
        "yes": bool(yes),
        "cast_utc": cast_utc,
    }
    return S.seal(record, S.DOMAIN_BALLOT, voter).to_dict()


def tenure_bp(member: Member, day: str) -> int:
    days = (_dt.date.fromisoformat(day) - _dt.date.fromisoformat(member.admitted_day)).days
    return max(0, min(BP, days * BP // FULL_TENURE_DAYS))


def _cluster(member: Member) -> str:
    return member.operator_group or member.coldkey


def count(
    proposal: Mapping[str, Any],
    ballots: Sequence[Mapping[str, Any]],
    members: Members,
    roll: Mapping[str, int],
    council_seated: bool,
    *,
    graduations: Mapping[str, Sequence[str | None]],
    month_evidence: Sequence[Mapping[str, Any]],
    params: EconomyParams | None = None,
    clerk_ss58: str | None = None,
    vetted_rule_approved: bool = False,
    rebuild_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Check every ballot and count the valid ones. Returns the (unsigned) tally record.

    G2 S7 (Law 1.10, PLAN 6.4 S7, owner GO #6821): a cluster votes only once one of its members
    has been graduated for welfare_vote_graduated_days (30) days on the closing day
    (admission.cluster_may_vote). graduations maps cluster -> the graduation days of its members
    (None = not graduated); it is required, so no caller can count without the rule. A cluster
    missing from it has no graduated member."""
    params = params or launch_params()
    month_evidence = tuple(month_evidence)  # FIX 2: read once (linked_cap + the hash check see the same files)
    # FIX ROUND 2 (an owner ruling): a Welfare vote decides money that can flow back to fee payers, so
    # it is counted only under parameters that keep credit + floor + Welfare return +
    # Introduction share at or below 0.85 (ConfigError otherwise: no tally record is made).
    # FIX ROUND 3 (an owner ruling): and the spending itself is held to the Welfare cap in force. The
    # cap is computed again here from the month's evidence (required) and the parameters; the
    # proposal must state exactly that cap and its lines must pass welfare.check_month under
    # it. A proposal built another way, or before a change that lowered the cap, is not counted.
    # FIX ROUND 4 (R4): the funded month is the one the proposal states; the evidence must cover
    # every day of it (linked_cap refuses otherwise), so a vote on a partial month is never counted.
    # FIX ROUND 5 (F1): every day file of that month is rebuilt from its own inputs before it is used
    # (linked_cap -> verify_month), and the files are the ones the proposal was built on (their hash).
    cap = linked_cap(params, month_evidence, funded_month_start=proposal.get("funded_month_start"),
                     clerk_ss58=clerk_ss58, vetted_rule_approved=vetted_rule_approved, rebuild_kwargs=rebuild_kwargs)
    _need(proposal.get("linked_max") == _cap_text(cap),
          f"the proposal does not state the Welfare cap in force ({_cap_text(cap)} of spending)")
    _need(proposal.get("funded_month_evidence_sha256") == month_evidence_sha256(month_evidence),
          "REFUSED: the evidence files given to the count are not the ones the proposal was built on "
          "(funded_month_evidence_sha256)")
    try:
        lines = [WF.SpendLine(**line) for line in proposal["lines"]]
        problems = WF.check_month(lines, proposal["arrived_usd"], linked_max=cap)
    except (KeyError, TypeError, WF.WelfareError) as exc:
        raise VoteError(f"the proposal's spend lines cannot be read ({type(exc).__name__})") from None
    _need(not problems, "the spend lines break the Welfare rules: " + "; ".join(problems))
    wanted_sha = proposal_sha256(proposal)
    opens, closes = _utc(proposal["opens_utc"]), _utc(proposal["closes_utc"])
    day = proposal["closes_utc"][:10]
    counted: list[WF.Ballot] = []
    listed: list[dict[str, Any]] = []
    refused: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in ballots:
        try:
            signed = S.parse(item)
        except S.SignedError:
            refused.append({"voter": "?", "reason": "malformed"})
            continue
        member = members.get(signed.signer)
        reason = None
        if signed.domain != S.DOMAIN_BALLOT:
            reason = "not a ballot"
        elif member is None:
            reason = "not a member"
        elif not S.verify(signed, member.key_type):
            reason = "signature does not hold"
        else:
            record = signed.record()
            cast = _utc(record["cast_utc"])
            if record.get("proposal_sha256") != wanted_sha or record.get("voter") != signed.signer:
                reason = "ballot for another proposal or voter"
            elif not opens <= cast < closes:
                reason = "outside the voting window"
            elif _cluster(member) in seen:
                reason = "one ballot per Operator cluster"
            elif _cluster(member) not in roll:
                reason = "the cluster is not on the roll"
            elif not AD.cluster_may_vote(graduations.get(_cluster(member), ()), day, params):
                reason = "no member of the cluster graduated 30 days ago (S7)"
        if reason is not None:
            refused.append({"voter": signed.signer, "reason": reason})
            continue
        assert member is not None
        cluster = _cluster(member)
        seen.add(cluster)
        yes = bool(signed.record()["yes"])
        counted.append(WF.Ballot(cluster=cluster, contribution_usd=roll[cluster], tenure_bp=tenure_bp(member, day), yes=yes))
        listed.append({"voter": signed.signer, "cluster": cluster, "yes": yes, "ballot_sha256": signed.payload_sha256})
    result = WF.tally(counted, roll, council_seated)
    return {
        "schema": TALLY_SCHEMA,
        "proposal_id": proposal["proposal_id"],
        "proposal_sha256": wanted_sha,
        "counted": sorted(listed, key=lambda row: row["cluster"]),
        "refused": refused,
        "roll_clusters": len(roll),
        **result,
    }


def sign_tally(record: Mapping[str, Any], signer: Any) -> dict[str, Any]:
    _need(record.get("schema") == TALLY_SCHEMA, f"not a {TALLY_SCHEMA} record")
    return S.seal(record, S.DOMAIN_TALLY, signer).to_dict()


def payout_allowed(
    record: Mapping[str, Any],
    signatures: Sequence[Mapping[str, Any]],
    roles: Mapping[str, str],
    onchain_hash: bool,
    published_utc: str,
    now_utc: str,
) -> bool:
    """roles maps address -> clerk | opener | verifier (from the reader's own notes)."""
    if record.get("result") != "passed":
        return False
    wanted = hash_canonical(dict(record))
    signer_roles: list[str] = []
    seen: set[str] = set()
    for item in signatures:
        signed = S.parse(item)
        if signed.domain != S.DOMAIN_TALLY or signed.payload_sha256 != wanted or signed.signer in seen:
            continue
        if signed.signer in roles and S.verify(signed, signed.key_type):
            seen.add(signed.signer)
            signer_roles.append(roles[signed.signer])
    return WF.payment_allowed(signer_roles, onchain_hash, published_utc, now_utc)
