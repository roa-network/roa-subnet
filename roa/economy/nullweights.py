"""Null-consensus aware weight setting.

Under Null consensus [installed SDK 11.3.2 and chain docs, read 2026-11-13]:

    ONE validator permit    the registered UID with the highest stake weight holds the
                            only permit; nobody else can set weights, and neither a
                            self-weight nor owning the subnet gets round it
    the row IS the payout   miners are paid by that one validator's raw u16 weights;
                            there is no second validator to average with and no bond
    an EMPTY row            pays every registered UID the same
    up to 2,500 UIDs        floor(2500 / mechanism_count), and max_allowed_uids must be
                            raised to it by the owner
    pruning                 a newcomer replaces the non-immune UID with the lowest
                            emission, so a member left at zero is the first to go

So this module does three things and refuses everything else:

    1. turns the shares of the miner row into one row of raw u16 units. A share is never
       rounded UP to a whole unit: what rounding leaves unpaid on one row (or pays ahead) is
       kept in the rounding carry ledger and paid on later rows, so a very small share may get
       no unit on a given row and is paid through its carry; the alive floor of many tiny
       shares therefore costs no more than its published cap on any row, and each member's
       pay over time equals its shares (build_row; core build round 1, the head text
       corrected to the row builder's behaviour: there is no minimum-unit rule). Before
       validation day, or when no miner holds a share, the row is the burn row: exactly the
       burn UID at 65,535 (build_burn_only_row), never an empty row and never a miner UID
    2. checks, before anything is signed, that the subnet really runs Null, that OUR
       validator hotkey holds the sole permit, that the row fits the chain's limits, that the
       miner keys of the row pass the sanctions gate, and that the planned call carries
       exactly the built row (plain call: decoded and compared; timelocked commit: the outer
       call checked and the encrypted row marked unreadable)
    3. sends the row through the same write guard as every other write, signed by the
       operator's Weights proxy and never by a key that can move funds

If the validator hotkey is NOT the permit holder, nothing is sent: someone else's stake
has overtaken it, and that is an alarm for the owner, not something to retry.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from roa.common.chain import ACTION_SET_WEIGHTS, BittensorBackend, ChainBackend, WeightsSettings, _result_dict
from roa.common.config import NETWORK_LOCAL, WEIGHTS_PROXY_TYPE, Mode, Settings
from roa.common.errors import GuardError, RoaError
from roa.common.fakechain import FakeChain, FakeChainError, fake_call_args
from roa.common.guard import WriteGuard, WritePermit, is_mainnet_genesis, load_operator_key, require_permit
from roa.economy.contribution import RowShares
from roa.validator.ranking import WeightVector
from roa.common.plancall import (
    COMMIT_FUNCTION,
    PLAIN_FUNCTION,
    PlanChangedAtSend,
    sent_call_problems,
    weights_call_problems,
)
from roa.validator.weights import SendRules, Timing, send_timing

U16_MAX = 65_535
NULL_UID_BUDGET = 2_500
NULL_COMMIT_BYTES = 32 * 1024  # floor(32 KiB / mechanism_count) is the ciphertext limit under Null
ROW_ENTRY_BYTES = 4  # a u16 UID and a u16 weight
ROW_OVERHEAD_BYTES = 512  # [A] room for the timelock envelope; not measured against a live chain

CONSENSUS_NULL = "Null"
CONSENSUS_YUMA = "Yuma"

RAW_FUNCTIONS = ("set_mechanism_weights", "commit_timelocked_mechanism_weights")


class NullRefused(RoaError):
    """The row was not sent. failures lists every reason."""

    def __init__(self, failures: Sequence[str]) -> None:
        self.failures = list(failures)
        super().__init__("the weight row was refused: " + "; ".join(self.failures))


# ---------------------------------------------------------------------------
# What the chain says (read at one block)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NullView:
    epoch_consensus: str  # "Null" or "Yuma"
    mechanism_count: int
    max_allowed_uids: int
    permit_uids: tuple[int, ...]  # the UIDs that hold a validator permit (exactly one under Null)
    registered: Mapping[int, str]  # uid -> hotkey


class NullReader(Protocol):
    def null_view(self, netuid: int) -> NullView: ...


def consensus_name(raw: Any) -> str:
    """The storage value of SubnetEpochConsensus as 'Null' or 'Yuma' (the SDK shows
    'Null', {'Null': None} or 1 for Null)."""
    if raw == CONSENSUS_NULL or raw == {CONSENSUS_NULL: None} or (raw == 1 and raw is not True):
        return CONSENSUS_NULL
    return CONSENSUS_YUMA


# ---------------------------------------------------------------------------
# 1. Shares -> one row of raw u16 units
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RowBuild:
    vector: WeightVector | None  # None = an empty row (the chain then pays every UID the same)
    dropped: tuple[dict[str, Any], ...]  # members left out, each with the reason
    treasury_uid: int | None
    treasury_units: int
    max_rounding_error: Fraction  # the largest gap between what an entry was owed and what its units pay
    # v3.1 fix pass (EC-1): the rounding carry ledger of docs 09 s4.2. Key = member hotkey or
    # TREASURY_CARRY_KEY; value = the part of the miner row owed but not paid this time
    # (negative = paid ahead). Empty when nothing is carried.
    carry_out: Mapping[str, Fraction] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = {
            "vector": None if self.vector is None else self.vector.to_dict(),
            "vector_sha256": None if self.vector is None else self.vector.sha256,
            "dropped": [dict(item) for item in self.dropped],
            "treasury_uid": self.treasury_uid,
            "treasury_units": self.treasury_units,
            "max_rounding_error": f"{self.max_rounding_error.numerator}/{self.max_rounding_error.denominator}",
        }
        if self.carry_out:
            out["carry_out"] = carry_to_dict(self.carry_out)
        return out


def _round_half_up(value: Fraction) -> int:
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


#: The carry ledger's key for the Treasury UID's entry (members are keyed by hotkey).
TREASURY_CARRY_KEY = "treasury"
#: Carries are kept on a grid of 1e-12 of the miner row, so the published fractions stay short.
CARRY_GRID = 10**12


def _grid(value: Fraction) -> Fraction:
    return Fraction(_round_half_up(value * CARRY_GRID), CARRY_GRID)


def carry_to_dict(carry: Mapping[str, Fraction]) -> dict[str, str]:
    """The carry ledger as published text: {key: "n/d"}, sorted, zeros left out."""
    return {key: f"{value.numerator}/{value.denominator}" for key, value in sorted(carry.items()) if value != 0}


def carry_from_dict(raw: Any) -> dict[str, Fraction]:
    """Read a published carry ledger back. Each carry is less than the whole row."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise NullRefused(["the carry ledger must be an object of key: fraction"])
    carry: dict[str, Fraction] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key:
            raise NullRefused(["a carry ledger key must be a hotkey or 'treasury'"])
        try:
            amount = Fraction(str(value))
        except (ValueError, ZeroDivisionError):
            raise NullRefused([f"the carry of {key} is not a fraction"]) from None
        if not -1 < amount < 1:
            raise NullRefused([f"the carry of {key} is not a part of the row"])
        if amount != 0:
            carry[key] = amount
    return carry


#: Core build round 1 (R1-A1): the largest carry a row's rounding can leave for one entry. Every entry is paid within
#: one unit of what it is owed, and a row has at least 65,535 units in all, so a carry is below 2 / 65,535 of the row
#: (one unit of rounding plus one unit of the total's own rounding). A carry larger than that is not rounding: it
#: would inflate a payout (and the alive-floor cap) and is refused.
CARRY_LIMIT = Fraction(2, U16_MAX)


def _carry_value(key: Any, value: Any) -> Fraction:
    """Fix round 1b (review M1): a carry is a real fraction; bool, NaN, infinity and text that is not a number are
    NullRefused, never a raw ValueError/TypeError and never True == 1."""
    if isinstance(value, bool) or not isinstance(value, (int, Fraction, float, str)):
        raise NullRefused([f"the carry of {key} is not a fraction"])
    try:
        return Fraction(value) if not isinstance(value, str) else Fraction(value.strip())
    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        raise NullRefused([f"the carry of {key} is not a fraction"]) from None


def _check_carry_in(carry: Mapping[str, Fraction]) -> None:
    if not isinstance(carry, Mapping):
        raise NullRefused(["the carry ledger must be an object of key: fraction"])
    for key in carry:
        if not isinstance(key, str) or not key:
            raise NullRefused(["a carry ledger key must be a hotkey or 'treasury'"])
    too_big = sorted(key for key, value in carry.items()
                     if abs(_carry_value(key, value)) > CARRY_LIMIT + Fraction(1, CARRY_GRID))
    if too_big:
        raise NullRefused([f"the carry of {too_big[0]} is larger than a row's rounding can leave (at most 2 units of "
                           f"65,535): it would inflate the row above its published shares and caps"])


def _tie_key(day: str, key: str) -> str:
    """Equal remainders are ordered by a hash of the day and the key: the order rotates daily."""
    return hashlib.sha256(f"{day}|{key}".encode()).hexdigest()


def build_row(
    shares: RowShares,
    registered: Mapping[int, str],
    netuid: int,
    day: str,
    version_key: int,
    treasury_uid: int | None = None,
    max_uids: int = NULL_UID_BUDGET,
    burn_uid: int | None = None,
    carry_in: Mapping[str, Fraction] | None = None,
    forbid_empty: bool = False,
) -> RowBuild:
    """Turn shares of the miner row into raw u16 units, with the rounding carry ledger.

    v3.1 fix pass (audit EC-1; docs 09 s4.2): a share is never rounded UP to a whole unit.
    Each entry is owed its share plus its carry from the last row; the owed amounts are
    scaled (the burn entry, when it is the largest, gets exactly 65,535 units and absorbs
    the rounding; otherwise the largest entry gets 65,535), floored to whole units, and the
    units left over by the floors are handed out one by one to the largest remainders
    (ties: a hash of the day and the key). What an entry was owed and not paid - or was
    paid ahead - is its carry for the next row (carry_out), kept on a grid of 1e-12 of the
    row. So the alive floor of many tiny shares costs what the published cap says on every
    row (within one unit in total), and each member's pay over time equals its shares.

    A member whose hotkey no longer sits at its UID is left out (its seat was taken), and
    the reason is recorded; its carry is forfeited. A carry of a hotkey with no share today
    is paid when its UID is still held; a negative carry with no share today is dropped.

    Core build round 1: a carry larger than a row's rounding (CARRY_LIMIT) is refused, and
    forbid_empty=True refuses a result that would be an empty row (the chain would then pay
    every UID the same): the caller sends the burn row (build_burn_only_row) instead.
    """
    if carry_in is not None and not isinstance(carry_in, Mapping):
        raise NullRefused(["the carry ledger must be an object of key: fraction"])
    _check_carry_in(dict(carry_in or {}))
    carry = {key: _carry_value(key, value) for key, value in (carry_in or {}).items()}
    owed: dict[int, Fraction] = {}
    key_of: dict[int, str] = {}
    dropped_share = Fraction(0)  # fix round 1b (review M1): the shares of members whose seat was taken
    dropped: list[dict[str, Any]] = []
    for hotkey, item in sorted(shares.members.items(), key=lambda pair: pair[1].uid):
        if item.share <= 0:
            continue
        if registered.get(item.uid) != hotkey:
            carry.pop(hotkey, None)
            dropped_share += item.share
            dropped.append({"uid": item.uid, "hotkey": hotkey, "reason": "the hotkey no longer holds this UID"})
            continue
        owed[item.uid] = item.share + carry.pop(hotkey, Fraction(0))
        key_of[item.uid] = hotkey
    treasury_share = shares.treasury
    treasury_carry = carry.pop(TREASURY_CARRY_KEY, Fraction(0))
    if treasury_share > 0:
        if treasury_uid is None:
            raise NullRefused(["the shares give a part to the Treasury, and no Treasury UID is configured"])
        if treasury_uid not in registered:
            raise NullRefused([f"the Treasury UID {treasury_uid} is not registered on the subnet"])
        if treasury_uid in owed:
            raise NullRefused([f"UID {treasury_uid} is both a member and the Treasury"])
        owed[treasury_uid] = treasury_share + treasury_carry
        key_of[treasury_uid] = TREASURY_CARRY_KEY
    elif treasury_carry > 0 and treasury_uid is not None and treasury_uid in registered and treasury_uid not in owed:
        owed[treasury_uid] = treasury_carry
        key_of[treasury_uid] = TREASURY_CARRY_KEY
    uid_of = {hotkey: uid for uid, hotkey in registered.items()}
    for hotkey, amount in sorted(carry.items()):
        uid = uid_of.get(hotkey)
        if amount <= 0:
            continue  # paid ahead with no share today: dropped (less than one unit)
        if uid is None or uid in owed or uid in (treasury_uid, burn_uid):
            dropped.append({"uid": uid, "hotkey": hotkey, "reason": "carry forfeited: the hotkey holds no UID"})
            continue
        owed[uid] = amount
        key_of[uid] = hotkey
    burned_share = getattr(shares, "burned", Fraction(0))
    if burned_share > 0:
        # CANONICAL-V3 row 11: unearned emission is burned, never kept and never handed to
        # members. The burn UID's weight is burned by the chain (owner-coldkey UID, Option
        # B) or its stake is burned weekly (Reserve UID, Option A); see economy/burn.py.
        if burn_uid is None:
            raise NullRefused(["the shares burn unearned emission, and no burn UID is configured"])
        if burn_uid not in registered:
            raise NullRefused([f"the burn UID {burn_uid} is not registered on the subnet"])
        if burn_uid in owed:
            raise NullRefused([f"UID {burn_uid} is both the burn UID and a member or the Treasury"])
    top_owed = max((value for value in owed.values() if value > 0), default=Fraction(0))
    if top_owed <= 0 and burned_share <= 0:
        if forbid_empty:
            raise NullRefused(["the row would be empty, and an empty row pays every UID the same: send the burn row"])
        return RowBuild(None, tuple(dropped), treasury_uid, 0, Fraction(0))
    entries = len([value for value in owed.values() if value > 0]) + (1 if burned_share > 0 else 0)
    if entries > max_uids:
        raise NullRefused([f"the row has {entries} entries; the limit is {max_uids}"])
    absorber = burned_share > 0 and burned_share >= top_owed
    scale = U16_MAX / (burned_share if absorber else max(top_owed, burned_share))
    exact = {uid: value * scale for uid, value in owed.items()}
    base = {uid: max(0, x.numerator // x.denominator) for uid, x in exact.items()}
    target = _round_half_up(sum(exact.values(), Fraction(0)))
    spare = max(0, target - sum(base.values()))
    candidates = [uid for uid, x in exact.items() if x - base[uid] > 0 and base[uid] < U16_MAX]
    candidates.sort(key=lambda uid: (-(exact[uid] - base[uid]), _tie_key(day, key_of[uid])))
    for uid in candidates[:spare]:
        base[uid] += 1
    units = {uid: count for uid, count in base.items() if count > 0}
    if burned_share > 0:
        units[burn_uid] = U16_MAX if absorber else max(1, _round_half_up(burned_share * scale))
    total_units = sum(units.values())
    carry_out: dict[str, Fraction] = {}
    error = Fraction(0)
    # Fix round 1b (review M1): the rounding gap is measured against the row's ACTIVE denominator: the whole row less
    # the shares of members left out because their seat was taken. Those shares are not in the row and the chain
    # normalises the units, so measuring against the whole row turned a dropped share into a carry far above a row's
    # rounding, which the next row then refused as its own carry_in. With nothing dropped the active denominator is
    # the whole row (1) and every carry is exactly as before.
    active = Fraction(1) - dropped_share
    if active <= 0:
        active = Fraction(1)
    for uid, value in owed.items():
        gap = value - Fraction(units.get(uid, 0), total_units) * active
        error = max(error, abs(gap))
        kept = _grid(gap)
        if kept != 0:
            carry_out[key_of[uid]] = kept
    # the bound build_row puts on its carry_in holds for its own carry_out (post-condition, never relaxed)
    _check_carry_in(carry_out)
    ordered = sorted(units)
    vector = WeightVector(
        netuid=netuid,
        day=day,
        version_key=version_key,
        uids=tuple(ordered),
        units=tuple(units[uid] for uid in ordered),
    )
    return RowBuild(
        vector=vector,
        dropped=tuple(dropped),
        treasury_uid=treasury_uid if treasury_share > 0 else None,
        treasury_units=units.get(treasury_uid, 0) if treasury_uid is not None else 0,
        max_rounding_error=error,
        carry_out=carry_out,
    )


def build_burn_only_row(
    registered: Mapping[int, str],
    netuid: int,
    day: str,
    version_key: int,
    burn_uid: int | None,
) -> RowBuild:
    """Core build round 1 (R1-A2): the row before validation day, or when no miner holds a share: exactly one entry,
    the burn UID at 65,535. Never an empty row (an empty row pays every registered UID the same) and never a miner UID."""
    if burn_uid is None or isinstance(burn_uid, bool) or not isinstance(burn_uid, int):
        raise NullRefused(["a burn-only row needs the burn UID, and none is configured"])
    if burn_uid not in registered:
        raise NullRefused([f"the burn UID {burn_uid} is not registered on the subnet"])
    vector = WeightVector(netuid=netuid, day=day, version_key=version_key, uids=(burn_uid,), units=(U16_MAX,))
    return RowBuild(vector=vector, dropped=(), treasury_uid=None, treasury_units=0, max_rounding_error=Fraction(0))


def burn_only_problems(vector: WeightVector | None, burn_uid: int | None) -> list[str]:
    """Core build round 1 (R1-A2): what is wrong with a row that must be the burn row ([] = nothing)."""
    if burn_uid is None or isinstance(burn_uid, bool) or not isinstance(burn_uid, int):
        return ["a burn-only row needs the burn UID, and none is configured"]
    if vector is None:
        return ["a burn-only row is exactly the burn UID at 65535; an empty row is refused"]
    if tuple(vector.uids) != (burn_uid,) or tuple(vector.units) != (U16_MAX,):
        return ["a burn-only row is exactly the burn UID at 65535; this row names other UIDs (a miner UID is refused)"]
    return []


# ---------------------------------------------------------------------------
# 2. Checks before anything is signed
# ---------------------------------------------------------------------------


def check_null(view: NullView, validator_hotkey: str, vector: WeightVector | None) -> list[str]:
    """Every reason the row must not be sent now (empty = none)."""
    failures: list[str] = []
    if view.epoch_consensus != CONSENSUS_NULL:
        failures.append(f"the subnet runs {view.epoch_consensus} consensus, not Null: this sender is for Null only")
    if view.mechanism_count != 1:
        failures.append(f"the subnet has {view.mechanism_count} emission mechanisms; this build handles exactly one")
    budget = NULL_UID_BUDGET // max(1, view.mechanism_count)
    if view.max_allowed_uids > budget:
        failures.append(f"max_allowed_uids is {view.max_allowed_uids}, above the Null budget of {budget}")
    our_uid = next((uid for uid, hotkey in view.registered.items() if hotkey == validator_hotkey), None)
    if our_uid is None:
        failures.append("the validator hotkey is not registered on the subnet")
    elif len(view.permit_uids) != 1:
        failures.append(f"{len(view.permit_uids)} UIDs hold a validator permit; Null has exactly one")
    elif view.permit_uids[0] != our_uid:
        failures.append(
            f"UID {view.permit_uids[0]} holds the sole validator permit, not our UID {our_uid}: "
            "another hotkey has more stake weight. Nothing is sent; tell the owner"
        )
    if vector is not None:
        if len(vector.uids) > view.max_allowed_uids:
            failures.append(f"the row has {len(vector.uids)} entries; max_allowed_uids is {view.max_allowed_uids}")
        missing = [uid for uid in vector.uids if uid not in view.registered]
        if missing:
            failures.append(f"the row names UIDs that are not registered: {missing[:5]}")
        if our_uid is not None and our_uid in vector.uids:
            failures.append("the row pays the validator's own UID; the validator is not a miner")
    return failures


def check_limits(chain_settings: WeightsSettings, vector: WeightVector, mechanism_count: int = 1) -> list[str]:
    """The chain's own limits for a raw row."""
    failures: list[str] = []
    if len(vector.uids) < chain_settings.min_allowed_weights:
        failures.append(
            f"the row has {len(vector.uids)} entries; min_allowed_weights is {chain_settings.min_allowed_weights}"
        )
    if max(vector.units) * U16_MAX > chain_settings.max_weight_limit * sum(vector.units):
        failures.append("the largest weight is above max_weight_limit for a raw row")
    if chain_settings.commit_reveal:
        size = len(vector.uids) * ROW_ENTRY_BYTES + ROW_OVERHEAD_BYTES
        limit = NULL_COMMIT_BYTES // max(1, mechanism_count)
        if size > limit:
            failures.append(f"the row needs about {size} bytes; the commit limit is {limit}")
    return failures


# ---------------------------------------------------------------------------
# 3. The sender
# ---------------------------------------------------------------------------


class RawChain(Protocol):
    """A chain backend that can send a raw u16 row and can read the Null state."""

    def genesis_hash(self) -> str: ...

    def current_block(self) -> int: ...

    def weights_settings(self, netuid: int) -> WeightsSettings: ...

    def null_view(self, netuid: int) -> NullView: ...

    def plan_raw_weights(
        self, *, netuid: int, uids: Sequence[int], units: Sequence[int], version_key: int, signer: Any, proxy_for: Optional[str]
    ) -> dict: ...

    def send_raw_weights(
        self,
        *,
        netuid: int,
        uids: Sequence[int],
        units: Sequence[int],
        version_key: int,
        signer: Any,
        proxy_for: Optional[str],
        permit: WritePermit,
        checked_call: Optional[dict] = None,
    ) -> dict: ...


@dataclass(frozen=True)
class ReadySend:
    """FIX ROUND 6 (G1): the outcome of NullWeightSender.prepare. ready True: every check a send makes
    has passed and submit may send the row. ready False: nothing is sent (reason says why: the row is
    not due, or the mode is not live). The signer is the operator key object already loaded for this
    one send; it is held in memory only and is never written or printed."""

    vector: WeightVector
    ready: bool
    reason: str
    signer: Any = field(default=None, repr=False, compare=False)
    proxy_for: Optional[str] = None
    permit: Any = field(default=None, repr=False, compare=False)
    #: fix pass 1 (review H2): the planned call prepare checked; submit hands it to the backend, which refuses
    #: when the call it plans at send time is another one
    checked_call: Any = field(default=None, repr=False, compare=False)
    #: core build round 1 (R1-A3): True for a timelocked commit: the row inside the ciphertext cannot be read before the
    #: reveal, so only the outer call (function, subnet, mechanism 0, proxy) was checked
    ciphertext_row_opaque: bool = False


@dataclass
class NullSenderState:
    """What the sender remembers between runs: the last row it sent and when."""

    last_vector_sha256: str | None = None
    last_block: int | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_vector_sha256": self.last_vector_sha256,
            "last_block": self.last_block,
            "history": list(self.history),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "NullSenderState":
        return cls(
            last_vector_sha256=raw.get("last_vector_sha256"),
            last_block=raw.get("last_block"),
            history=list(raw.get("history", [])),
        )


def sanctions_gate_for(config: Any, chain: Any) -> Any:
    """Fix round 1c (CD-SG-03): the sanctions gate the validator command hands its sender. The local chain: None
    (the sender's own rule lets only the local chain send without one). Every other network: a gate bound to the
    config's network, with the published rule from <data_dir>/sanctions-rule.json, its publication read back on
    our own node, and our own node's list-data reader from chain.sanctions_reader(network). Anything missing or
    wrong gives a gate that refuses (fail closed); nothing here raises.

    Fix round 1e (review R1D-L2, [A] OWED / pre-production): no real chain backend (BittensorBackend) implements
    sanctions_reader(network) yet, so non-local production sending continues to fail closed via RefusingGate until
    the own-node list adapter and owner/legal-approved published rule exist."""
    from pathlib import Path

    from roa.common import sanctions as S

    network = getattr(config, "network", None)
    if network == NETWORK_LOCAL:
        return None
    make_reader = getattr(chain, "sanctions_reader", None)
    reader = None
    if callable(make_reader):
        try:
            reader = make_reader(network)
        except Exception as exc:  # noqa: BLE001 - no reader = refused
            return S.RefusingGate(f"our own node's list reader could not be opened ({type(exc).__name__}): refused")
    data_dir = getattr(config, "data_dir", None)
    if not isinstance(data_dir, str) or not data_dir:
        return S.RefusingGate("the network file names no data folder for the sanctions rule: refused")
    return S.gate_for_network(network, Path(data_dir) / S.RULE_FILE_NAME, reader)


class NullWeightSender:
    """Plans and sends the one validator's row. A dry run reads and signs nothing."""

    def __init__(
        self,
        settings: Settings,
        chain: RawChain,
        state: NullSenderState | None = None,
        rules: SendRules | None = None,
        key_loader: Callable[[str], Any] | None = None,
        allow_direct_hotkey: bool = False,
        burn_only: bool = False,
        burn_uid: int | None = None,
        sanctions_gate: Any = None,
        require_sanctions_gate: Optional[bool] = None,
    ) -> None:
        self._settings = settings
        self._chain = chain
        self.state = state or NullSenderState()
        self._rules = rules or SendRules()
        self._key_loader = key_loader
        self._allow_direct_hotkey = allow_direct_hotkey
        # core build round 1 (R1-A2): before validation day / no miner share, only the burn row is accepted
        self._burn_only = bool(burn_only)
        self._burn_uid = burn_uid
        # core build round 1 (R1-A4): the sanctions gate checks the row's miner keys before signing.
        # Fix round 1b (review M5, CD-SG-03 "the test network included"): required by default on every network that
        # is not the local development chain (the test network and mainnet, and any other name: fail closed), on a
        # mainnet genesis whatever the settings say, and whenever require_sanctions_gate is True. Only an explicit
        # require_sanctions_gate=False on the local chain sends without one.
        self._sanctions_gate = sanctions_gate
        if require_sanctions_gate is None:
            require_sanctions_gate = getattr(settings, "network", None) != NETWORK_LOCAL
        elif not isinstance(require_sanctions_gate, bool):
            raise NullRefused(["require_sanctions_gate is a yes/no value"])
        if require_sanctions_gate is False and getattr(settings, "network", None) != NETWORK_LOCAL:
            raise NullRefused(["the sanctions gate is required on every network but the local chain (the test network "
                               "included): it cannot be switched off here"])
        self._require_sanctions_gate = require_sanctions_gate

    # -- checks shared by plan and send ---------------------------------------

    def _checks(self, vector: WeightVector) -> tuple[list[str], NullView, WeightsSettings]:
        netuid = self._settings.require_netuid()
        failures: list[str] = []
        if vector.netuid != netuid:
            failures.append(f"the row is for netuid {vector.netuid}; the settings say {netuid}")
        validator = self._settings.validator_hotkey_ss58
        if not validator:
            failures.append("no validator hotkey address is configured")
        view = self._chain.null_view(netuid)
        chain_settings = self._chain.weights_settings(netuid)
        failures += check_null(view, validator or "", vector)
        failures += check_limits(chain_settings, vector, view.mechanism_count)
        if self._burn_only:  # core build round 1 (R1-A2)
            failures += burn_only_problems(vector, self._burn_uid)
        # Fix pass 4 (CG4-8): the chain's commit-reveal must be what the rules (the network
        # file: the law) expect. Before this, NullWeightSender never compared them, so a chain
        # with commit-reveal switched off would have been sent a plain row.
        if chain_settings.commit_reveal != self._rules.expect_commit_reveal:
            failures.append(
                "chain: commit-reveal is " + ("on" if chain_settings.commit_reveal else "off")
                + ", and the scoring law expects it " + ("on" if self._rules.expect_commit_reveal else "off")
            )
        return failures, view, chain_settings

    def timing(self, vector: WeightVector, chain_settings: WeightsSettings) -> Timing:
        same = self.state.last_vector_sha256 == vector.sha256
        return send_timing(
            current_block=self._chain.current_block(),
            last_block=self.state.last_block if same else None,
            chain_settings=chain_settings,
            rules=self._rules,
        )

    def plan(self, vector: WeightVector) -> dict[str, Any]:
        """What would be sent and whether it would be allowed. Signs nothing."""
        failures, view, chain_settings = self._checks(vector)
        timing = self.timing(vector, chain_settings)
        return {
            "mode": self._settings.mode.value,
            "network": self._settings.network,
            "netuid": vector.netuid,
            "day": vector.day,
            "entries": len(vector.uids),
            "vector_sha256": vector.sha256,
            "epoch_consensus": view.epoch_consensus,
            "permit_uids": list(view.permit_uids),
            "commit_reveal": chain_settings.commit_reveal,
            "ok": not failures,
            "failures": failures,
            "due": timing.due,
            "timing": timing.reason,
        }

    def prepare(self, vector: WeightVector) -> "ReadySend":
        """FIX ROUND 6 (G1): every check a send makes, with nothing sent.

        The checks of send, in the order of send: the Null checks, the timing, the mode, the write
        guard, the operator key and its proxy rule, and the chain's own plan of the raw row. Raises
        NullRefused or GuardError exactly where send raised them. Returns a ReadySend: ready False (with
        the reason) when the row is not due or the mode is not live; ready True when the next step is
        the submission itself (submit). A caller that must write its record before the send calls
        prepare first, writes only when ready, then calls submit."""
        failures, view, chain_settings = self._checks(vector)
        if failures:
            raise NullRefused(failures)
        timing = self.timing(vector, chain_settings)
        if not timing.due:
            return ReadySend(vector=vector, ready=False, reason=timing.reason)
        if self._settings.mode is not Mode.LIVE:
            return ReadySend(vector=vector, ready=False, reason="dry run: nothing is signed")
        genesis = self._chain.genesis_hash()
        permit = WriteGuard(self._settings).check_write(action=ACTION_SET_WEIGHTS, chain_genesis_hash=genesis)
        signer = load_operator_key(permit, action=ACTION_SET_WEIGHTS, loader=self._key_loader)
        validator = self._settings.validator_hotkey_ss58
        proxy_for: Optional[str] = validator
        if str(signer.ss58_address) == validator:
            if not self._allow_direct_hotkey or is_mainnet_genesis(genesis):
                raise GuardError(
                    "the key on this machine is the validator hotkey itself. The operator signs "
                    "with a Weights proxy; on mainnet nothing else is accepted"
                )
            proxy_for = None
        self._sanctions_check(vector, view, genesis)  # core build round 1 (R1-A4): before anything is planned or signed
        plan = self._chain.plan_raw_weights(
            netuid=vector.netuid,
            uids=vector.uids,
            units=vector.units,
            version_key=vector.version_key,
            signer=signer,
            proxy_for=proxy_for,
        )
        if not plan.get("ok"):
            raise NullRefused([str(item) for item in plan.get("violations", ["the chain plan was not ok"])])
        # Core build round 1 (R1-A3): no silent default. A backend that reports the row it plans (chain_uids /
        # chain_values) must report exactly the built row; a backend that reports none is judged on the call itself
        # (below). Before, a missing report was replaced by the built row, so the comparison checked nothing.
        for name, want in (("chain_uids", vector.uids), ("chain_values", vector.units)):
            if name in plan and (not _int_list(plan[name]) or list(plan[name]) != list(want)):
                raise NullRefused(["the row that would reach the chain is not the row that was built"])
        # Code round 2026-11-30 (the plan-check fix), after every earlier check: the planned call must be
        # readable and be the expected weights call, through the Weights proxy for the validator hotkey
        # (or through no proxy on a direct local send). This path had no planned-call check before.
        expected = COMMIT_FUNCTION if chain_settings.commit_reveal else PLAIN_FUNCTION
        # Fix pass 2 (review N1): and its arguments must name this row's subnet, mechanism 0 (the intent names no
        # other) and, on the plain path, this row's version key (a commit carries it inside its ciphertext).
        expected_args: dict[str, Any] = {"netuid": int(vector.netuid), "mecid": 0}
        if not chain_settings.commit_reveal:
            expected_args["version_key"] = int(vector.version_key)
        call_problems = weights_call_problems(plan.get("call"), expected_function=expected, proxy_for=proxy_for,
                                              expected_args=expected_args)
        if call_problems:
            raise NullRefused(call_problems)
        # Core build round 1 (R1-A3, owner decision on the row check): a plain call is decoded and its row compared
        # exactly with the built row (refused on any difference, or when the row cannot be read); a timelocked commit
        # carries its row inside the ciphertext: its outer call was checked above and the row is marked unreadable.
        opaque = bool(chain_settings.commit_reveal)
        if not opaque:
            row_problems = plain_row_problems(plan.get("call"), vector)
            if row_problems:
                raise NullRefused(row_problems)
        return ReadySend(vector=vector, ready=True, reason=timing.reason, signer=signer, proxy_for=proxy_for, permit=permit,
                         checked_call=plan.get("call"), ciphertext_row_opaque=opaque)

    def _sanctions_check(self, vector: WeightVector, view: NullView, genesis: Optional[str]) -> None:
        """Core build round 1 (R1-A4): every hotkey the row pays is checked by the sanctions gate before the row is
        planned for signing. Refused: a gate that is required and missing, a gate that does not answer (an error or no
        decision), a gate that refuses any key. The gate holds no key and only answers allow or refuse."""
        gate = self._sanctions_gate
        if gate is None:
            if self._require_sanctions_gate or is_mainnet_genesis(genesis):
                raise NullRefused(["sanctions gate: no gate is configured, and this send requires one; nothing is signed"])
            return
        hotkeys = [view.registered.get(uid) for uid in vector.uids]
        if any(not isinstance(key, str) or not key for key in hotkeys):
            raise NullRefused(["sanctions gate: a UID of the row has no readable hotkey; nothing is signed"])
        try:
            decision = gate.check_hotkeys(list(hotkeys))
        except Exception as exc:  # noqa: BLE001 - a gate that cannot answer refuses (fail closed)
            raise NullRefused([f"sanctions gate: no answer ({type(exc).__name__}); nothing is signed"]) from None
        allow = getattr(decision, "allow", None)
        if allow is not True:
            reason = getattr(decision, "reason", None) if allow is False else "no decision"
            raise NullRefused([f"sanctions gate: the row is refused ({reason}); nothing is signed"])

    def submit(self, ready: "ReadySend") -> dict[str, Any]:
        """FIX ROUND 6 (G1): the submission of a row that prepare found ready. Nothing else is accepted."""
        if (not isinstance(ready, ReadySend) or not ready.ready or ready.permit is None or ready.signer is None
                or not isinstance(ready.checked_call, Mapping)):
            raise NullRefused(["only a row that passed every check of the send is submitted"])
        vector = ready.vector
        try:
            result = self._chain.send_raw_weights(
                netuid=vector.netuid,
                uids=vector.uids,
                units=vector.units,
                version_key=vector.version_key,
                signer=ready.signer,
                proxy_for=ready.proxy_for,
                permit=ready.permit,
                checked_call=dict(ready.checked_call),
            )
        except PlanChangedAtSend as exc:  # fix pass 1 (review H2): nothing was signed
            raise NullRefused(exc.failures) from None
        if result.get("success"):
            block = result.get("block", self._chain.current_block())
            self.state.last_vector_sha256 = vector.sha256
            self.state.last_block = block
            self.state.history.append({"day": vector.day, "vector_sha256": vector.sha256, "block": block})
            del self.state.history[:-400]
        return {"sent": bool(result.get("success")), "vector_sha256": vector.sha256, "chain": result}

    def send(self, vector: WeightVector) -> dict[str, Any]:
        """Send the row. Raises NullRefused when a check fails; returns the chain's answer.
        FIX ROUND 6 (G1): the same checks, in the same order, as before: prepare, then submit."""
        ready = self.prepare(vector)
        if not ready.ready:
            return {"sent": False, "reason": ready.reason, "vector_sha256": vector.sha256}
        return self.submit(ready)


def plain_row_problems(call: Any, vector: WeightVector) -> list[str]:
    """Core build round 1 (R1-A3): the row inside a decoded plain weights call (set_mechanism_weights: dests, weights)
    compared exactly with the built row ([] = the same). Unreadable = refused."""
    args = call.get("args") if isinstance(call, Mapping) else None
    if not isinstance(args, Mapping):
        return ["chain plan: the row inside the planned call could not be read; nothing is sent"]
    dests, weights = args.get("dests"), args.get("weights")
    # fix round 1b (review M5): every value must be a whole number (bool is not); else refused, never raised
    if not _int_list(dests) or not _int_list(weights):
        return ["chain plan: the row inside the planned call could not be read; nothing is sent"]
    if list(dests) != [int(x) for x in vector.uids] or list(weights) != [int(x) for x in vector.units]:
        return ["chain plan: the row inside the planned call is not the row that was built; nothing is sent"]
    return []


def _int_list(values: Any) -> bool:
    """A list or tuple of whole numbers (bool is not a whole number here)."""
    return isinstance(values, (list, tuple)) and all(isinstance(x, int) and not isinstance(x, bool) for x in values)


# ---------------------------------------------------------------------------
# Chain backends that know Null
# ---------------------------------------------------------------------------


class BittensorNullBackend(BittensorBackend):
    """The SDK backend with a raw u16 row and a reader of the Null state.

    [A] The storage reads below follow the names the installed SDK 11.3.2 itself uses
    (SubnetEpochConsensus, ValidatorPermit, MaxAllowedUids, MechanismCountCurrent); they
    were NOT run against a live Null subnet in this build. Run the read-only dry run on
    the local chain and on testnet before any live use.
    """

    def _raw_intent(self, netuid: int, uids: Sequence[int], units: Sequence[int], version_key: int) -> Any:
        import bittensor as bt

        return bt.SetWeights(
            netuid=int(netuid),
            uids=[int(uid) for uid in uids],
            weights=[int(unit) for unit in units],
            version_key=int(version_key),
            raw_u16=True,
        )

    def _query(self, name: str, params: list) -> Any:
        # SDK 11.3.2: the backend is private (_substrate); the public read is
        # client.query((pallet, item), params) on the sync client.
        return self.client().query(("SubtensorModule", name), params)

    #: Rail F FIX-3 (RF2-01): the public entry endpoint of each SDK network name, as the vendor docs
    #: list them (concepts/network). Used for fee reads only when the network file names no endpoint.
    FEE_PUBLIC_ENDPOINTS = {
        "finney": "wss://entrypoint-finney.opentensor.ai:443",
        "test": "wss://test.finney.opentensor.ai:443",
    }
    #: tests put a stand-in here (url -> substrate interface); None = the installed
    #: async_substrate_interface, exactly as block_source() opens it
    _fee_substrate_factory: Any = None

    def _open_fee_substrate(self, url: str) -> Any:
        """Rail F FIX-3 (RF2-01): our OWN SubstrateInterface on an explicit URL, the same pattern as
        BittensorBackend.block_source(): the SDK client holds no substrate interface, so the fee
        reader never looks for one on it. Every interface opened here is closed by close()."""
        factory = self._fee_substrate_factory
        if factory is None:
            from async_substrate_interface.sync_substrate import SubstrateInterface

            def factory(target: str) -> Any:
                return SubstrateInterface(url=target)

        substrate = factory(url)
        self.__dict__.setdefault("_fee_substrates", []).append(substrate)
        return substrate

    def _fee_endpoint(self) -> Any:
        endpoint = getattr(self._settings, "endpoint", None)
        if endpoint:
            return str(endpoint)
        return self.FEE_PUBLIC_ENDPOINTS.get(str(getattr(self._settings, "network", "") or ""))

    def fee_source(self) -> Any:
        """Rail F build: a reader of Rail F fee transfers (fee_reader.SubstrateFeeSource) on the
        network's own endpoint (the network file's endpoint, else the public entry endpoint of the
        network name), over a substrate interface this backend opens itself (FIX-3, RF2-01: it
        never relies on the SDK client having one). None when no endpoint is known or it cannot be
        opened (then no Rail F fee is credited: fail closed). Opened once per backend.
        [A] Only the open (SubstrateInterface(url=...)) and get_block/get_events are shared with
        block_source(); the other calls SubstrateFeeSource makes (finalised head, block number,
        block hash, block time) and finding a transfer by its extrinsic hash are unproven until
        the testnet live check."""
        from roa.economy.fee_reader import SubstrateFeeSource

        existing = self.__dict__.get("_fee_recent")
        if existing is not None:
            return existing
        url = self._fee_endpoint()
        if not url:
            return None
        try:
            substrate = self._open_fee_substrate(url)
        except Exception:  # an endpoint that cannot be reached credits nothing (fail closed)
            return None
        if not callable(getattr(substrate, "get_block_hash", None)):
            return None
        source = SubstrateFeeSource(substrate)
        self.__dict__["_fee_recent"] = source
        self.__dict__["_fee_recent_substrate"] = substrate
        return source

    def fee_archive_source(self, endpoint: str) -> Any:
        """Rail F FIX-2/FIX-3 (RF-03, RF2-01): a fee transfer reader over an ARCHIVE endpoint (for fee
        blocks the weight endpoint has pruned), on a substrate interface this backend opens itself.
        The archive must be the SAME chain: its block-0 hash must equal the one the network's own
        endpoint gives, else None. None also when it cannot be opened (no fee is credited)."""
        from roa.economy.fee_reader import SubstrateFeeSource

        if self.fee_source() is None:
            return None
        recent = self.__dict__.get("_fee_recent_substrate")
        try:
            substrate = self._open_fee_substrate(str(endpoint))
            want = recent.get_block_hash(0)
            got = substrate.get_block_hash(0)
        except Exception:
            return None
        if not want or not got or str(want).lower() != str(got).lower():
            return None  # another chain, or one that cannot say: nothing is read from it
        return SubstrateFeeSource(substrate)

    def close(self) -> None:
        """Rail F FIX-3: also close the substrate interfaces the fee reader opened."""
        opened = self.__dict__.pop("_fee_substrates", [])
        self.__dict__.pop("_fee_recent", None)
        self.__dict__.pop("_fee_recent_substrate", None)
        try:
            for substrate in opened:
                closer = getattr(substrate, "close", None)
                if callable(closer):
                    try:
                        closer()
                    except Exception:  # pragma: no cover - a close error must not hide the rest
                        pass
        finally:
            super().close()

    def null_view(self, netuid: int) -> NullView:
        permits = self._query("ValidatorPermit", [int(netuid)])
        value = getattr(permits, "value", permits) or []
        mechanisms = self._query("MechanismCountCurrent", [int(netuid)])
        mechanism_count = int(getattr(mechanisms, "value", mechanisms) or 1)
        max_uids = self._query("MaxAllowedUids", [int(netuid)])
        consensus = self._query("SubnetEpochConsensus", [int(netuid)])
        return NullView(
            epoch_consensus=consensus_name(getattr(consensus, "value", consensus)),
            mechanism_count=mechanism_count,
            max_allowed_uids=int(getattr(max_uids, "value", max_uids) or 0),
            permit_uids=tuple(index for index, held in enumerate(value) if held),
            registered=self.uid_hotkeys(netuid),
        )

    def plan_raw_weights(
        self, *, netuid: int, uids: Sequence[int], units: Sequence[int], version_key: int, signer: Any, proxy_for: Optional[str]
    ) -> dict:
        identity = self._read_identity()  # fix pass 2 (review H1): the runtime BEFORE the plan
        plan = self.client().plan(
            self._raw_intent(netuid, uids, units, version_key),
            signer,
            policy=self._weights_policy(netuid),
            proxy_for=proxy_for,
            proxy_type=WEIGHTS_PROXY_TYPE if proxy_for else None,
        )
        report = dict(plan.to_dict())
        report["ok"] = bool(plan.ok)
        # Code round 2026-11-30: the call is read from Plan.call itself (Plan.to_dict() names none);
        # fix pass 1 (review H1): with the numbers of the chain's own metadata (BittensorBackend._call_table);
        # fix pass 2: bound to the plan's runtime (BittensorBackend._bound_table)
        return self._describe_plan(report, plan, netuid, proxy_for or getattr(signer, "ss58_address", None), identity)

    def send_raw_weights(
        self,
        *,
        netuid: int,
        uids: Sequence[int],
        units: Sequence[int],
        version_key: int,
        signer: Any,
        proxy_for: Optional[str],
        permit: WritePermit,
        checked_call: Optional[dict] = None,
    ) -> dict:
        require_permit(permit, ACTION_SET_WEIGHTS)  # no chain read without a permit
        require_permit(permit, ACTION_SET_WEIGHTS, chain_genesis_hash=self.genesis_hash())
        intent = self._raw_intent(netuid, uids, units, version_key)
        # Fix pass 1 (review H2): no checked call, or another call planned now = nothing signed. Fix pass 2: and the
        # call the SDK asks the key to sign must be the checked call (BittensorBackend._execute_checked).
        # Core build round 1 (R1-A5): and the prepared extrinsic must carry the permitted genesis.
        return self._execute_checked(intent, netuid=netuid, signer=signer, proxy_for=proxy_for, checked_call=checked_call,
                                     expected_genesis=permit.genesis_hash)


@dataclass
class FakeNullChain(FakeChain):
    """The in-memory chain with Null consensus: one permit holder, raw rows, 2,500 UIDs.

    stake maps a UID to its stake weight; the permit holder is the UID with the most
    (the lowest UID wins a tie), as on the chain.
    """

    consensus: str = CONSENSUS_NULL
    mechanism_count: int = 1
    max_allowed_uids: int = NULL_UID_BUDGET
    stake: dict[int, int] = field(default_factory=dict)

    def permit_uid(self) -> int | None:
        held = {uid: self.stake.get(uid, 0) for uid in self.uids}
        if not held or max(held.values()) <= 0:
            return None
        top = max(held.values())
        return min(uid for uid, value in held.items() if value == top)

    def null_view(self, netuid: int) -> NullView:
        self._check_netuid(netuid)
        permit = self.permit_uid()
        return NullView(
            epoch_consensus=self.consensus,
            mechanism_count=self.mechanism_count,
            max_allowed_uids=self.max_allowed_uids,
            permit_uids=() if permit is None else (permit,),
            registered=dict(self.uids),
        )

    def plan_raw_weights(
        self, *, netuid: int, uids: Sequence[int], units: Sequence[int], version_key: int, signer: Any, proxy_for: Optional[str]
    ) -> dict:
        self._check_netuid(netuid)
        origin = proxy_for or signer.ss58_address
        violations: list[str] = []
        if self.consensus != CONSENSUS_NULL:
            violations.append("RawNotNull: raw_u16 requires a subnet running Null consensus")
        origin_uid = next((uid for uid, hotkey in self.uids.items() if hotkey == origin), None)
        if origin_uid is None:
            violations.append(f"NotRegistered: hotkey {origin} has no UID on netuid {netuid}")
        elif origin_uid != self.permit_uid():
            violations.append("NotAuthorized: only the sole Null validator permit holder may set weights")
        if proxy_for and (signer.ss58_address, WEIGHTS_PROXY_TYPE) not in self.proxies.get(proxy_for, set()):
            violations.append("NotProxy: the signer holds no Weights proxy for this hotkey")
        last = self.last_weights_block.get(origin)
        if last is not None and self.block - last < self.rate_limit_blocks:
            violations.append(f"RateLimited: weights were set {self.block - last} blocks ago; the limit is {self.rate_limit_blocks}")
        pairs = [(int(uid), int(unit)) for uid, unit in zip(uids, units) if int(unit) > 0]
        if any(unit > U16_MAX for _uid, unit in pairs) or len(list(uids)) != len(list(units)):
            violations.append("InvalidArgument: raw weights must be whole numbers from 0 to 65535")
        if not pairs:
            violations.append("InvalidArgument: all weights are zero")
        elif max(unit for _uid, unit in pairs) * U16_MAX > self.max_weight_limit * sum(unit for _uid, unit in pairs):
            violations.append("InvalidArgument: raw weights exceed max_weight_limit")
        if len(pairs) < self.min_allowed_weights:
            violations.append("InvalidArgument: fewer weights than min_allowed_weights")
        if any(uid not in self.uids for uid, _unit in pairs):
            violations.append("InvalidArgument: a weight names a UID that is not registered")
        function = "commit_timelocked_mechanism_weights" if self.commit_reveal else "set_mechanism_weights"
        return {
            "op": "set_weights",
            "ok": not violations,
            "violations": violations,
            "signer_address": signer.ss58_address,
            "origin": origin,
            "proxy_type": WEIGHTS_PROXY_TYPE if proxy_for else None,
            # code round 2026-11-30: the call as roa.common.plancall.describe() gives it for a real plan
            # (fix pass 2: with its arguments)
            "call": {
                "module": "SubtensorModule",
                "function": function,
                "proxy": {"real": proxy_for, "proxy_type": WEIGHTS_PROXY_TYPE} if proxy_for else None,
                "args": fake_call_args(function, netuid, [uid for uid, _unit in pairs], [unit for _uid, unit in pairs],
                                       version_key),
            },
            "commit_reveal": self.commit_reveal,
            "raw_u16": True,
            "chain_uids": [uid for uid, _unit in pairs],
            "chain_values": [unit for _uid, unit in pairs],
            "version_key": int(version_key),
        }

    def send_raw_weights(
        self,
        *,
        netuid: int,
        uids: Sequence[int],
        units: Sequence[int],
        version_key: int,
        signer: Any,
        proxy_for: Optional[str],
        permit: WritePermit,
        checked_call: Optional[dict] = None,
    ) -> dict:
        require_permit(permit, ACTION_SET_WEIGHTS, chain_genesis_hash=self.genesis)
        plan = self.plan_raw_weights(
            netuid=netuid, uids=uids, units=units, version_key=version_key, signer=signer, proxy_for=proxy_for
        )
        # Fix pass 1 (review H2): as the SDK backend, a checked call that is not the call planned now is refused
        # before anything is signed (None = a caller of the fake that checked nothing: not compared).
        if checked_call is not None:
            changed = sent_call_problems(checked_call, plan.get("call"))
            if changed:
                raise PlanChangedAtSend(changed)
        if not plan["ok"]:
            raise FakeChainError(plan["violations"][0].split(":")[0], plan["violations"][0])
        signer.sign(b"fake-chain raw weights extrinsic")  # a key that cannot sign fails here
        self.last_weights_block[plan["origin"]] = self.block
        effective = self.block + self.reveal_period_epochs * self.tempo if self.commit_reveal else self.block
        record = dict(plan)
        record.update({"block": self.block, "effective_block": effective})
        self.weight_calls.append(record)
        return {"success": True, "block": self.block, "effective_block": effective, "error": None}

    def payout(self) -> dict[int, Fraction]:
        """Each UID's share of the miner emission under the last row that took effect.

        An empty history means an empty row: every registered UID is paid the same.
        """
        if not self.weight_calls:
            count = len(self.uids)
            return {uid: Fraction(1, count) for uid in sorted(self.uids)} if count else {}
        last = self.weight_calls[-1]
        total = sum(last["chain_values"])
        return {uid: Fraction(value, total) for uid, value in zip(last["chain_uids"], last["chain_values"])}
