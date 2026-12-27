"""Schemas of the documents ROA publishes and exchanges (pydantic 2).

Each model here describes exactly the plain structure that the matching object in
the core produces with to_dict() (or public_dict(), public_list(), to_gazette()).
A service that receives such a document validates it with the model before it
uses it: unknown fields are refused, and so are wrong types and malformed hashes.

The models carry no secrets by construction: no model has a field for a key, a
recovery phrase, an operator's identity or a private note.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from .keys import is_valid_ss58

U16_MAX = 65_535


def _check_ss58(value: str) -> str:
    if not is_valid_ss58(value):
        raise ValueError("not a valid account address")
    return value


Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Ss58 = Annotated[str, AfterValidator(_check_ss58)]
UtcTime = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")]
Day = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
SignatureHex = Annotated[str, StringConstraints(pattern=r"^0x[0-9a-f]{128}$")]
DecimalText = Annotated[str, StringConstraints(pattern=r"^-?\d+(\.\d+)?$")]
KeyType = Literal["sr25519", "ed25519"]
Cents = Annotated[int, Field(strict=True)]
NonNegative = Annotated[int, Field(strict=True, ge=0)]
Uid = Annotated[int, Field(strict=True, ge=0, le=U16_MAX)]


class RoaModel(BaseModel):
    """Base: unknown fields are refused, and a validated document cannot be changed."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=False)


# ------------------------------------------------------------------ registry ----


class SignatureBlockModel(RoaModel):
    form: Literal["F-01-A", "F-02", "F-03", "F-04", "F-06", "F-07", "F-09"]
    netuid: Uid
    hotkey: Ss58
    uid: Optional[Uid]
    key_type: KeyType
    block: NonNegative
    time: UtcTime
    text_sha256: Sha256Hex
    signature: SignatureHex


class SignedFormModel(RoaModel):
    """A signed form as sent to the Clerk's service."""

    text: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
    signatures: Annotated[list[SignatureBlockModel], Field(min_length=1, max_length=3)]
    trailer: list[str] = []


class OathSignatureModel(RoaModel):
    """The published Oath record (Constitution 3.2): `published_oath_record()` output / `oath_signature`.

    An empty object (no record on file) is allowed by the Citizen field below, so documents
    written before the record existed still validate.
    """

    format: Literal["ROA-FORM/1"]
    form: Literal["F-02"]
    netuid: Uid
    hotkey: Ss58
    uid: Uid
    key_type: KeyType
    block: NonNegative
    time: UtcTime
    text_sha256: Sha256Hex
    signature: SignatureHex
    constitution_sha256: Sha256Hex
    oath_sha256: Sha256Hex
    commitment_block: Optional[NonNegative] = None
    recheck_anchor: Optional[list[str]] = None


class CitizenPublicModel(RoaModel):
    """One row of the public Citizen Registry (Law 1, section 1.6)."""

    citizen_number: Annotated[int, Field(strict=True, ge=1)]
    hotkey: Ss58
    uid: Uid
    oath_block: NonNegative
    operator_pseudonym: str
    founder_run: bool
    has_vote: bool
    suspended: bool
    form_hashes: dict[str, Sha256Hex]
    #: The public Oath record (Constitution 3.2): the signed Form F-02 text record.
    #: Optional so that published documents written before it still validate;
    #: `{}` = no record on file (an old document, or a member who has not sworn v4).
    oath_signature: OathSignatureModel | dict[str, Any] = {}

    @model_validator(mode="after")
    def _empty_or_valid_oath_signature(self) -> "CitizenPublicModel":
        sig = self.oath_signature
        if isinstance(sig, dict) and sig:
            # a non-empty record must be a valid Oath record (the union's dict branch must not
            # let an untyped, malformed record through: audit D1-4)
            raise ValueError("oath_signature must be a valid Oath record or an empty object")
        return self


class DecisionNoticeModel(RoaModel):
    outcome: Literal["accepted", "refused", "not_admissible"]
    ground: Optional[str]
    detail: Optional[str]


# ----------------------------------------------------------------- validator ----


class WeightVectorModel(RoaModel):
    netuid: Uid
    day: Day
    version_key: NonNegative
    uids: list[Uid]
    units: list[Annotated[int, Field(strict=True, ge=1, le=U16_MAX)]]

    @model_validator(mode="after")
    def _shape(self) -> "WeightVectorModel":
        if len(self.uids) != len(self.units):
            raise ValueError("uids and units differ in length")
        if self.uids != sorted(set(self.uids)):
            raise ValueError("uids must be ascending and unique")
        return self


class RankRowModel(RoaModel):
    rank: Annotated[int, Field(strict=True, ge=1)]
    hotkey: Ss58
    uid: Uid
    q: DecimalText
    v: DecimalText
    eligible: bool
    founder_run: bool
    seat: Optional[Annotated[int, Field(strict=True, ge=1, le=12)]]
    skipped_by_limit: bool
    share: Optional[DecimalText]
    share_exact: Optional[str]
    units: Annotated[int, Field(strict=True, ge=0, le=U16_MAX)]


class GazetteDayModel(RoaModel):
    """The day's ranking and weight vector as published in the final Gazette."""

    netuid: Uid
    day: Day
    owner_uid: Uid
    seats: Annotated[int, Field(strict=True, ge=0, le=12)]
    empty_seats: Annotated[int, Field(strict=True, ge=0, le=12)]
    owner_share: DecimalText
    owner_share_exact: str
    owner_units: Annotated[int, Field(strict=True, ge=0, le=U16_MAX)]
    ranking: list[RankRowModel]
    removal_order: Annotated[list[Ss58], Field(max_length=16)]
    founder_run_unit_share: DecimalText
    vector: WeightVectorModel
    vector_sha256: Sha256Hex


# ---------------------------------------------------------------- governance ----


class ProposalRefModel(RoaModel):
    number: Annotated[int, Field(strict=True, ge=1)]
    sha256: Sha256Hex
    kind: str


class MondayRecordModel(RoaModel):
    netuid: Uid
    week_of: Day
    proposals: list[ProposalRefModel]
    roll_root: Sha256Hex
    roll_size: NonNegative
    roll_block: NonNegative
    reveal_round: Annotated[int, Field(strict=True, ge=1)]
    window_first_block: NonNegative
    window_last_block: NonNegative
    founder_run_count: NonNegative
    founding_period: bool
    independent_operators: Optional[NonNegative] = None


class BallotRecordModel(RoaModel):
    """One ballot as published after the count."""

    hotkey: Ss58
    commit_block: NonNegative
    reveal_round: Optional[int]
    sealed_sha256: Optional[Sha256Hex]
    head: Optional[Sha256Hex]
    line: Optional[str]
    valid: bool
    void_reason: Optional[str]
    advisory: bool
    choices: dict[str, Literal["Y", "N", "A"]]

    @model_validator(mode="after")
    def _consistent(self) -> "BallotRecordModel":
        if self.valid and self.void_reason is not None:
            raise ValueError("a valid ballot has no void reason")
        if not self.valid and self.void_reason is None:
            raise ValueError("a void ballot states its reason")
        return self


class ProposalResultModel(RoaModel):
    number: Annotated[int, Field(strict=True, ge=1)]
    kind: str
    yes: NonNegative
    no: NonNegative
    abstain: NonNegative
    valid_ballots: NonNegative
    roll_size: NonNegative
    advisory_yes: NonNegative
    advisory_no: NonNegative
    advisory_abstain: NonNegative
    threshold_met: bool
    turnout_met: bool
    outcome: Literal[
        "passed", "keeper_decides", "lapsed", "rerun", "passed_needs_keeper_consent", "failed"
    ]

    @model_validator(mode="after")
    def _adds_up(self) -> "ProposalResultModel":
        if self.yes + self.no + self.abstain != self.valid_ballots:
            raise ValueError("yes, no and abstain do not add up to the valid ballots")
        return self


class TallyModel(RoaModel):
    record_sha256: Sha256Hex
    week_of: Day
    netuid: Uid
    reveal_round: Annotated[int, Field(strict=True, ge=1)]
    ballots: list[BallotRecordModel]
    ballots_root: Sha256Hex
    results: list[ProposalResultModel]
    ballots_sent: NonNegative
    ballots_not_opened: NonNegative
    rerun: bool


class AnchorPayloadModel(RoaModel):
    kind: Literal["monday-record", "tally", "verdict"]
    netuid: Uid
    week_of: Day
    document_sha256: Sha256Hex
    merkle_root: Sha256Hex
    leaves: NonNegative


class KeeperVerdictModel(RoaModel):
    domain: Literal["ROA-KEEPER-VERDICT/1"]
    netuid: Uid
    proposal_number: Annotated[int, Field(strict=True, ge=1)]
    tally_sha256: Sha256Hex
    decision: Literal["adopt", "reject", "veto", "consent"]
    ground: Optional[Literal["a", "b", "c", "d", "e"]]
    ground_text: Optional[str]
    reasons: Annotated[str, StringConstraints(min_length=1)]
    time: UtcTime
    keeper: Ss58
    key_type: Optional[KeyType]
    signature: Optional[SignatureHex]

    @model_validator(mode="after")
    def _veto_has_a_ground(self) -> "KeeperVerdictModel":
        if (self.decision == "veto") != (self.ground is not None):
            raise ValueError("a veto, and only a veto, names a ground")
        return self


# ------------------------------------------------------------------ treasury ----


class PriceReadingModel(RoaModel):
    source: Annotated[str, StringConstraints(min_length=1)]
    price_usd: DecimalText
    time: UtcTime
    feed_block: Optional[int]


class PriceSnapshotModel(RoaModel):
    asset: str
    block: NonNegative
    time: UtcTime
    readings: Annotated[list[PriceReadingModel], Field(min_length=1, max_length=3)]
    price_usd: DecimalText
    rule: str
    flags: list[str]


class PostingModel(RoaModel):
    account: str
    cents: Cents
    asset: Optional[str]
    units: Optional[DecimalText]


class LedgerEntryPublicModel(RoaModel):
    """One ledger entry as published. There is no field for a private note or a name."""

    number: Annotated[int, Field(strict=True, ge=1)]
    time: UtcTime
    block: Optional[int]
    block_hash: Optional[str]
    extrinsic_hash: Optional[str]
    wallet_role: str
    wallet_address: Optional[Ss58]
    asset: str
    amount: DecimalText
    price: Optional[PriceSnapshotModel]
    usd_cents: NonNegative
    usd: DecimalText
    category: str
    authority: Annotated[str, StringConstraints(min_length=1)]
    signer_role: Annotated[str, StringConstraints(min_length=1)]
    note: str
    postings: Annotated[list[PostingModel], Field(min_length=2)]
    previous_hash: Sha256Hex
    corrects: Optional[int]
    hash: Optional[Sha256Hex] = None

    @model_validator(mode="after")
    def _balanced(self) -> "LedgerEntryPublicModel":
        if sum(posting.cents for posting in self.postings) != 0:
            raise ValueError("debits and credits differ")
        return self


class WeeklyBudgetModel(RoaModel):
    week_of: Day
    income_cents: NonNegative
    carry_in_cents: NonNegative
    liquid_treasury_cents: NonNegative
    alpha_set_aside_cents: NonNegative
    other_set_aside_cents: NonNegative
    alpha_to_burn_cents: NonNegative
    welfare_alpha_cents: NonNegative
    market_purchase_cents: NonNegative
    welfare_other_cents: NonNegative
    buyback_cents: NonNegative
    welfare_cents: NonNegative
    carry_out_cents: NonNegative


class QuoteModel(RoaModel):
    tao_in_rao: Annotated[int, Field(strict=True, ge=1)]
    alpha_out_rao: Annotated[int, Field(strict=True, ge=1)]
    pool_tao_rao: Annotated[int, Field(strict=True, ge=1)]
    block: Annotated[int, Field(strict=True, ge=1)]
    price_rao_per_alpha: DecimalText


class StepModel(RoaModel):
    step: Annotated[str, StringConstraints(pattern=r"^B[1-9]$")]
    who: str
    what: str
    key_step: bool


class IntentModel(RoaModel):
    intent: Literal["AddStakeLimit", "TransferStake"]
    signer: str
    args: dict


class BuybackInstructionModel(RoaModel):
    """An unsigned buyback instruction. It can only describe an unsigned order with
    no partial fill, sent as an encrypted submission."""

    unsigned: Literal[True]
    netuid: Uid
    week_of: Day
    tranche_number: Annotated[int, Field(strict=True, ge=1)]
    buyback_wallet: Ss58
    treasury_wallet: Ss58
    validator_hotkey: Ss58
    amount_rao: Annotated[int, Field(strict=True, ge=1)]
    amount_tao: DecimalText
    limit_price_rao: Annotated[int, Field(strict=True, ge=1)]
    allow_partial: Literal[False]
    encrypted_submission: Literal[True]
    quote: QuoteModel
    tao_price: PriceSnapshotModel
    usd_cents: NonNegative
    remaining_cents_after: NonNegative
    drawn_minute: Optional[Annotated[int, Field(strict=True, ge=0, le=1439)]]
    steps: Annotated[list[StepModel], Field(min_length=9, max_length=9)]
    intents: dict[Literal["B5", "B7"], IntentModel]
