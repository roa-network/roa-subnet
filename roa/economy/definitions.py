"""Definitions J1-J7 and the two keys (an owner ruling J1-J7 approved as recommended, #7010 b).

Source: memory/r99/v31/definitions/FINAL-RECOMMENDATIONS.md (17 Nov), Part 1 items 1, 4, 9, 11,
18, 25 and Part 4 J1-J7. This module holds the rules as plain functions; roa.economy.market,
roa.economy.selfdeal and roa.judges.budget call them.

Two keys (principle 6, #7010 b). Work earns credit only when two independent parties have both
said yes: the customer, by accepting the work (signed, or 72 hours of silence), and a valid
judge panel or program, by a mark at or above the gate. The customer's acceptance never sets
the mark. A mark never creates credit, and never moves a customer's money, on its own.

J1 (a). Silence for accept_hours (72) is acceptance. A share the supplier wins only through a
        dispute verdict is money (the approved escrow terms) but earns no credit.
J2 (a). Every seeded task names a requester; the requester accepts (or silence accepts) like a
        customer. The requester never chooses the supplier (the public draw stays). The
        requester must be a key apart from the Desk key that signs the verdict (two independent
        parties) and must not be a member. SEEDED_REQUESTER_REQUIRED says whether a seeded post
        without a requester is refused (True: ruled required, an owner ruling).
J3 (a). A judge call whose job's own paid judge fee covers it is booked in the fee lane, outside
        the day and month caps (per-call and per-job caps still bind). See roa.judges.budget.
J4 (a). The six categories are the closed list; a category opens on its checklist by a signed
        decision (a ROA-CATEGORIES/1 record from the category signer). It fails closed: with no
        signed decision EVERY category is closed (owner ruling Q1: nothing opens until one
        signed decision opens it; the interim Council signer signs data, research, evaluation
        and translation = TIER1_CATEGORIES; code/1 also needs the sandbox security review).
        An empty signed list closes all.
J5 (a). Rail F fee at the LOWER of spot and 7-day average, 2% tolerance: already built
        (roa.economy.fee_reader / contribution.read_fee_transfer); restated here for one place.
J6 (a). Seeded and Entrant tasks: at least 24 h for applications and 24 h for delivery.
J7 (a). Wrong category (2 or more counted judges, at least one tier S, say so) is a flag only, per category, until a signed
        published decision (after a test of at least 100 honest jobs with 1% or fewer false
        flags) moves that category to "enforced"; then the job counts for nobody.

Verdict deadline. A job whose customer key has turned must get its mark within VERDICT_DUE_HOURS.
If it does not, the money moves as the customer released it with no credit ("settled, no
verdict"); a seeded task is refunded to the Treasury (it pays only on a mark at the gate). No
job stays locked forever, and a late mark never back-dates credit: a mark at or after the due
time is refused whether or not the sweep has run (the outcome is a function of the record).

Review deadline (owner ruling Q3). A disputed job or a refused / part-accepted job (review) gets its
panel verdict within REVIEW_DUE_HOURS of entering review; with no verdict by then the lock goes
back to the customer (the poster's escrow, or the Treasury for a seeded task) with no credit and
no incident. an owner ruling B3: on a part acceptance with no panel mark / verdict by then, the
supplier is paid the part the customer accepted itself (its signed accept_bp) and only the rest
goes back, still with no credit. No escrow is locked forever.

Seeded refusal (owner ruling Q2). A requester's refusal of a seeded task is final unless an appeal
is upheld by the five-judge tier-S appeal panel (appeal_upheld). A judges' mark alone never
releases money against the refusal. an owner ruling: an appeal is possible only after the
refusal was judged by the review panel's ordinary mark; an appeal never closes a seeded review
before that.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Iterable, Mapping

BP = 10_000

# ---------------------------------------------------------------- two keys / J1 / J2

#: how the customer's key turned (the accepted share's origin)
HOW_SIGNED = "signed"
HOW_SILENCE = "silence"
HOW_DISPUTE = "dispute"
SHARE_HOWS = (HOW_SIGNED, HOW_SILENCE, HOW_DISPUTE)

CREDIT_SCHEMA = "roa.credit/1"

#: J2: a seeded post must name its requester (True) or is refused. Ruled REQUIRED (an owner ruling).
SEEDED_REQUESTER_REQUIRED = True

#: the mark is due this many hours after the customer's key turns (acceptance or silence)
VERDICT_DUE_HOURS = 24
#: Q3: a job in review (dispute, refusal, part acceptance) gets its panel verdict within this
#: many hours of entering review, else the lock is refunded to the customer with no credit
#: (an owner ruling: a part acceptance then pays the customer's signed part, the rest back)
REVIEW_DUE_HOURS = 24
#: a signed acceptance or dispute names its time within this many seconds of the market clock
ANSWER_SKEW_SECONDS = 600
#: Q2: the appeal panel of a seeded refusal: five tier-S judges (the local seat is not one of
#: them); the appeal is upheld when a majority of the five uphold it
APPEAL_PANEL_SIZE = 5
APPEAL_MIN_UPHELD = 3


#: DEFS fix4 (review H1): one appeal answer = the judge's id, tier, local-seat flag, its answer, the
#: job and the appeal it answers (appeal_sha256), and the hash of the judge's own published answer
APPEAL_ANSWER_FIELDS = frozenset({"judge", "tier", "local", "upheld", "job_id", "appeal_sha256", "proof_sha256"})
_HEX64 = re.compile(r"[0-9a-f]{64}")


def appeal_upheld(answers: Iterable[object], *, job_id: str, appeal_sha256: str, authorised: Iterable[str]) -> bool:
    """Q2: is the appeal against a seeded requester's refusal upheld? Upheld when APPEAL_MIN_UPHELD
    (3) of exactly APPEAL_PANEL_SIZE (5) answers uphold it.

    DEFS fix4 (review H1 / review L2 / review M3 / review M1): the five answers come from five DISTINCT
    judges, every one in authorised (the subnet's tier-S, non-local appeal judges, from the
    network config), tier S, not the local seat, and every answer is bound to THIS job and THIS
    appeal (appeal_sha256) and names the hash of the judge's own published answer. Anything
    else raises ValueError (fail closed: the refusal stands)."""
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("the appeal names its job")
    if not isinstance(appeal_sha256, str) or not _HEX64.fullmatch(appeal_sha256):
        raise ValueError("appeal_sha256 must be 64 lower-case hex characters")
    allowed = frozenset(authorised or ())
    if not allowed:
        raise ValueError("no authorised tier-S appeal judges are configured")
    rows = list(answers)
    if len(rows) != APPEAL_PANEL_SIZE:
        raise ValueError(f"the appeal panel is {APPEAL_PANEL_SIZE} tier-S judges")
    judges: set[str] = set()
    upheld = 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != APPEAL_ANSWER_FIELDS:
            raise ValueError("an appeal answer is {judge, tier, local, upheld, job_id, appeal_sha256, proof_sha256}")
        if row["tier"] != TIER_S or row["local"] is not False or not isinstance(row["upheld"], bool):
            raise ValueError("every appeal judge is tier S and not the local seat; upheld is true or false")
        if not isinstance(row["judge"], str) or row["judge"] not in allowed:
            raise ValueError("an appeal judge is not an authorised tier-S appeal judge")
        if row["judge"] in judges:
            raise ValueError("the five appeal judges are distinct")
        judges.add(row["judge"])
        if row["job_id"] != job_id or row["appeal_sha256"] != appeal_sha256:
            raise ValueError("an appeal answer is bound to another job or appeal")
        if not isinstance(row["proof_sha256"], str) or not _HEX64.fullmatch(row["proof_sha256"]):
            raise ValueError("an appeal answer names the hash of its published answer")
        upheld += 1 if row["upheld"] else 0
    return upheld >= APPEAL_MIN_UPHELD


#: DEFS fix5 (review H1 / review L1 / review M1 / review M1): the signed refusal an appeal answers
#: DEFS fix7 (L1): plus the whole signed context: the subnet, the requester who signed, the dispute
#: reason (None for an acceptance) and the hash of the signed envelope itself
APPEAL_RECORD_FIELDS = frozenset({"job_id", "delivery_sha256", "accept_bp", "criterion", "answer_utc", "answer",
                                  "netuid", "requester", "reason_sha256", "signed_sha256"})
#: the fields of a judge's own published appeal answer that its row must repeat
APPEAL_JUDGE_ANSWER_FIELDS = ("judge", "job_id", "appeal_sha256", "upheld")


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def appeal_record_sha256(record: object) -> str:
    """DEFS fix5: appeal_sha256 = hash (canonical JSON) of the requester's signed refusal: the job,
    the delivery it refused, the accepted part (accept_bp), the failed criterion, the signed answer
    time and the answer kind (acceptance or dispute); DEFS fix7 (L1): and the netuid, the requester
    (signer), the dispute reason_sha256 and the signed envelope's payload hash. The market derives
    it itself; a caller's value must match it."""
    if not isinstance(record, dict) or set(record) != APPEAL_RECORD_FIELDS:
        raise ValueError("the refusal record is {" + ", ".join(sorted(APPEAL_RECORD_FIELDS)) + "}")
    return _canonical_sha256(record)


def appeal_answer_sha256(answer: object) -> str:
    """DEFS fix5: the hash of a judge's own published (signed) appeal answer = its row's proof."""
    if not isinstance(answer, dict):
        raise ValueError("a judge's appeal answer is a mapping")
    return _canonical_sha256(answer)


def verify_appeal_proofs(answers: Iterable[object], answer_of: object) -> None:
    """DEFS fix5 (review H1): every row's proof_sha256 is the hash of the judge's own signed answer,
    read back by answer_of(judge, job_id, appeal_sha256) (the producer verifies the judge's
    signature before it returns an answer), and the answer says what the row says. No reader, no
    answer or any mismatch raises ValueError (fail closed: the refusal stands)."""
    if not callable(answer_of):
        raise ValueError("no reader of the judges' signed appeal answers is configured")
    for row in answers:
        assert isinstance(row, dict)
        try:
            answer = answer_of(row["judge"], row["job_id"], row["appeal_sha256"])
        except Exception as exc:  # noqa: BLE001 - any reader failure refuses the appeal
            raise ValueError(f"the signed answer of {row['judge']} cannot be read: {type(exc).__name__}") from None
        if isinstance(answer, Mapping):
            answer = dict(answer)
        if not isinstance(answer, dict):
            raise ValueError(f"there is no signed answer from {row['judge']} for this appeal")
        if appeal_answer_sha256(answer) != row["proof_sha256"]:
            raise ValueError(f"the proof of {row['judge']} is not the hash of its signed answer")
        if any(answer.get(name) != row[name] for name in APPEAL_JUDGE_ANSWER_FIELDS):
            raise ValueError(f"the signed answer of {row['judge']} says something else")


def appeal_proof_sha256(answers: Iterable[object]) -> str:
    """DEFS fix4 (review H1): the hash of the appeal panel's five answers (canonical JSON, sorted by
    judge id), stated in the signed verdict so anyone can check the published answers."""
    rows = sorted((dict(row) for row in answers), key=lambda row: str(row.get("judge")))  # type: ignore[arg-type]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def credited_share_bp(how: str | None, accepted_bp: int | None, customer_part_bp: int = 0) -> int:
    """The share of the job (basis points of the award) that may earn credit.

    how = how the money share was fixed; accepted_bp = that money share; customer_part_bp = the
    part the customer itself accepted in a signed part-acceptance before a dispute (0 for a
    refusal or a supplier's dispute). J1 (a): signed or silence -> the whole accepted share;
    dispute -> only what the customer itself accepted, never the part won through the verdict.
    """
    if how is None or accepted_bp is None:
        return 0  # the customer's key never turned: no credit (an owner ruling)
    if how not in SHARE_HOWS:
        raise ValueError("how is signed, silence or dispute")
    if not 0 <= accepted_bp <= BP or not 0 <= customer_part_bp <= BP:
        raise ValueError("shares are 0 to 10,000 basis points")
    if how == HOW_DISPUTE:
        return min(accepted_bp, customer_part_bp)
    return accepted_bp


def gated_credit_bp(how: str | None, accepted_bp: int | None, mark_bp: int | None, gate_bp: int,
                    customer_part_bp: int = 0) -> int:
    """The credited share, but 0 unless the mark is at or above the gate (both keys)."""
    if not two_keys_ok(how, accepted_bp, mark_bp, gate_bp, customer_part_bp):
        return 0
    return credited_share_bp(how, accepted_bp, customer_part_bp)


def two_keys_ok(how: str | None, accepted_bp: int | None, mark_bp: int | None, gate_bp: int,
                customer_part_bp: int = 0) -> bool:
    """True only when both keys turned: a credited share above 0 AND a mark at or above the gate."""
    if mark_bp is None or mark_bp < gate_bp:
        return False
    return credited_share_bp(how, accepted_bp, customer_part_bp) > 0


# ---------------------------------------------------------------- J4 / J7 categories

#: J4 (a): the closed list (item 25). Version is part of the name.
CATEGORIES = ("data/1", "text/1", "code/1", "research/1", "evaluation/1", "translation/1")
#: J4 (a): code/1 needs, on top of the four checklist items, a written sandbox security review
CODE_CATEGORY = "code/1"
#: Q1: the four launch categories the interim Council signer signs (data, research, evaluation,
#: translation). NOT open by default: they open only through that signed decision.
TIER1_CATEGORIES = ("data/1", "research/1", "evaluation/1", "translation/1")
#: J4 fail-closed default with no signed decision: nothing is open (Q1)
DEFAULT_OPEN_CATEGORIES: tuple[str, ...] = ()
#: the signed category decision record
CATEGORY_DECISION_SCHEMA = "roa.categories/1"
_KIND = re.compile(r"^([a-z0-9][a-z0-9_-]{0,39})(?:\.[a-z0-9][a-z0-9._-]{0,38})?/([0-9]{1,4})$")

#: J7 modes
CATEGORY_FLAG_ONLY = "flag"
CATEGORY_ENFORCED = "enforced"
#: J7 (a) [proposed numbers in the design]: the test that may move a category to enforced
J7_MIN_HONEST_JOBS = 100
J7_MAX_FALSE_BP = 100  # 1%
#: NC12: wrong category needs 2 or more counted judges saying so, at least one of them tier S
WRONG_CATEGORY_MIN_JUDGES = 2
TIER_S = "S"
TIER_A = "A"


def miscategorised(answers: Iterable[object]) -> bool:
    """J7 / D1-category: answers = the panel's fit answers, each {"tier": "S"|"A", "local": bool,
    "fits": bool}. The local seat is not counted. Miscategorised when 2 or more counted judges
    answer no and at least one of them is tier S (when only tier-A judges said no, the caller
    adds two tier-S judges and asks again; their answers are then part of this list)."""
    no_all = no_s = 0
    for answer in answers:
        if not isinstance(answer, dict) or set(answer) != {"tier", "local", "fits"}:
            raise ValueError("a fit answer is {tier, local, fits}")
        if answer["tier"] not in (TIER_S, TIER_A) or not isinstance(answer["local"], bool) \
                or not isinstance(answer["fits"], bool):
            raise ValueError("a fit answer has tier S or A, local and fits true or false")
        if answer["local"] or answer["fits"]:
            continue
        no_all += 1
        no_s += 1 if answer["tier"] == TIER_S else 0
    return no_all >= WRONG_CATEGORY_MIN_JUDGES and no_s >= 1


def category_of(kind: str) -> str | None:
    """'code.review/1' -> 'code/1'; 'text/1' -> 'text/1'. None when the kind has another form."""
    if not isinstance(kind, str):
        return None
    match = _KIND.match(kind)
    if match is None:
        return None
    return f"{match.group(1)}/{match.group(2)}"


def category_problems(kind: str, open_categories: Iterable[str] | None) -> list[str]:
    """J4 (a) / QJ2: the kind's category must be on the closed list AND open. Fail closed: with
    no signed open list (None) every category is closed (Q1)."""
    category = category_of(kind)
    if category is None or category not in CATEGORIES:
        return [f"J4: the job's category must be one of {', '.join(CATEGORIES)} (kind '{kind}')"]
    opened = set(DEFAULT_OPEN_CATEGORIES if open_categories is None else open_categories)
    if category not in opened:
        return [f"J4: category {category} is not open for jobs (its checklist and signed decision are missing)"]
    return []


def check_open_categories(open_categories: Iterable[str]) -> tuple[str, ...]:
    values = tuple(open_categories)
    for value in values:
        if value not in CATEGORIES:
            raise ValueError(f"J4: {value!r} is not on the closed list")
    if len(set(values)) != len(values):
        raise ValueError("J4: the open list names a category twice")
    return values


def check_enforced_categories(enforced: Iterable[str]) -> tuple[str, ...]:
    values = tuple(enforced)
    for value in values:
        if value not in CATEGORIES:
            raise ValueError(f"J7: {value!r} is not on the closed list")
    if len(set(values)) != len(values):
        raise ValueError("J7: the enforced list names a category twice")
    return values


def check_category_decision(record: object, netuid: int, signer: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """J4 / J7: the fields of a signed category decision (the signature is checked by the caller,
    pinned to the category signer). Returns (open, enforced). Every category opened needs its
    checklist; the record states it per category, and code/1 also states its sandbox review."""
    if not isinstance(record, dict):
        raise ValueError("J4: a category decision is an object")
    wanted = {"schema", "netuid", "signer", "open", "enforced", "checklists", "decided_utc"}
    if set(record) != wanted:
        raise ValueError("J4: a category decision has the fields " + ", ".join(sorted(wanted)))
    if record["schema"] != CATEGORY_DECISION_SCHEMA:
        raise ValueError(f"J4: a category decision has schema {CATEGORY_DECISION_SCHEMA}")
    if record["netuid"] != netuid:
        raise ValueError("J4: this category decision is for another subnet")
    if record["signer"] != signer:
        raise ValueError("J4: the category decision is not from the category signer")
    if not isinstance(record["open"], list) or not isinstance(record["enforced"], list):
        raise ValueError("J4: open and enforced are lists")
    opened = check_open_categories(record["open"])
    enforced = check_enforced_categories(record["enforced"])
    checklists = record["checklists"]
    if not isinstance(checklists, dict) or set(checklists) != set(opened):
        raise ValueError("J4: the decision gives one checklist per open category")
    for category, items in checklists.items():
        need = CHECKLIST_ITEMS + ((CODE_SANDBOX_ITEM,) if category == CODE_CATEGORY else ())
        if not isinstance(items, dict) or set(items) != set(need):
            raise ValueError(f"J4: the checklist of {category} names " + ", ".join(need))
        for name, digest in items.items():
            if not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
                raise ValueError(f"J4: checklist item {name} of {category} is the sha256 of its published proof")
    if not isinstance(record["decided_utc"], str):
        raise ValueError("J4: decided_utc is a time")
    return opened, enforced


def category_decision_record(netuid: int, signer: str, opened: Iterable[str], enforced: Iterable[str],
                             proof_sha256: dict[str, dict[str, str]], decided_utc: str) -> dict:
    """Build the record of a category decision (to be signed by the category signer with domain
    ROA-CATEGORIES/1). proof_sha256 maps each opened category to its checklist item hashes."""
    return {"schema": CATEGORY_DECISION_SCHEMA, "netuid": netuid, "signer": signer, "open": list(opened),
            "enforced": list(enforced), "checklists": {k: dict(v) for k, v in proof_sha256.items()},
            "decided_utc": decided_utc}


def checklist_for(category: str, digest: str) -> dict[str, str]:
    """Every checklist item of one category with the same proof hash (demo and tests)."""
    need = CHECKLIST_ITEMS + ((CODE_SANDBOX_ITEM,) if category == CODE_CATEGORY else ())
    return {name: digest for name in need}


#: J4 (a) item 25: the four checklist items of every category, and the fifth for code/1
CHECKLIST_ITEMS = ("program_and_vectors", "rubric", "gold_tasks", "refusing_checks")
CODE_SANDBOX_ITEM = "sandbox_security_review"


def may_enforce_category(honest_jobs: int, false_flags: int) -> bool:
    """J7 (a): a category may move from flag to enforced only after at least 100 honest jobs with
    1% or fewer false wrong-category flags (then by a signed, published decision)."""
    if honest_jobs < J7_MIN_HONEST_JOBS or false_flags < 0:
        return False
    return false_flags * BP <= honest_jobs * J7_MAX_FALSE_BP


def wrong_category_effect(kind: str, flagged: bool, enforced: Iterable[str]) -> str | None:
    """J7: None (no flag), 'flag' (recorded, credit kept) or 'enforced' (counts for nobody)."""
    if not flagged:
        return None
    return CATEGORY_ENFORCED if category_of(kind) in set(enforced) else CATEGORY_FLAG_ONLY


# ---------------------------------------------------------------- J6 windows

#: J6 (a): the same windows as open jobs (an owner ruling) for every seeded and Entrant task
DESK_MIN_APPLY_HOURS = 24
DESK_MIN_DELIVERY_HOURS = 24


def desk_window_ok(seconds_post_to_deadline: float) -> bool:
    return seconds_post_to_deadline >= (DESK_MIN_APPLY_HOURS + DESK_MIN_DELIVERY_HOURS) * 3600


# ---------------------------------------------------------------- J3 judge budget

def fee_covers_panel(fee_microusd: int, worst_panel_microusd: int) -> bool:
    """J3 (a): a job is judged from its own fee, outside the day/month caps, only when the paid
    judge fee covers the panel's worst case. Used by Marketplace.fund_judge_fee before the fee is
    recorded in the judge ledger (fund_item), which then bounds the fee lane per item."""
    return fee_microusd > 0 and fee_microusd >= worst_panel_microusd
