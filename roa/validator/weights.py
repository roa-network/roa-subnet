"""Sending the day's weight vector (Incentive Mechanism, sections 6.4, 8.3, 8.4 and 11).

How weights leave this program:

- only as a SetWeights intent, through a ChainBackend with an explicit network.
  The SDK helper function that sets weights with default arguments is never used:
  it opens its own connection and its default network is mainnet;
- signed by the operator's key, which holds a proxy of type "Weights" for the
  Republic's validator hotkey and nothing else (section 11.2). The validator
  hotkey itself is never loaded by this program;
- the default is a dry run: plan() runs every check and asks the chain for a plan,
  and signs nothing. send() needs the write guard's permit.

Commit-reveal. When the subnet has commit-reveal on, the SDK turns the same intent
into a timelocked commit. This module reads the chain's setting first and

- refuses to send when the setting is not the one the scoring law expects
  (section 11.4: commit-reveal stays on);
- reports that the vector takes effect only after the reveal;
- checks that the planned call is the commit call when commit-reveal is on.

The SDK rescales every vector with its own normalize() and, when the subnet's
max_weight_limit is below 65,535, clips it first. A vector built as in section 8.1
passes normalize() unchanged; this is checked on every send with the SDK's own
function. A subnet with max_weight_limit below 65,535 is refused, because the
clip would change the vector.

Citizens the chain replaces during the day (section 8.3, check 3 at send time).
A newcomer that registers takes the UID of the lowest-ranked citizen at once, and
the Incentive Mechanism expects that up to sixteen times between two vectors. The
vector is checked strictly against the Registry when it is built. When it is SENT,
a UID whose hotkey on the chain is no longer the Registry's hotkey is left out of
the vector that goes to the chain, is reported as "removed since the snapshot", and
the rest is sent unchanged. The published hash is checked on the full vector before
anything is left out. One case keeps its entry: the chain shows that the citizen's
own coldkey swapped the UID's hotkey (Law 2.9 gives the citizen 7 days to swear
again with the new key). The outage path (section 6.4) applies the same rule to the
stored vector, whose hotkeys are stored with it.

Readings flagged [A]:

- section 6.4 ("the last valid vector is sent again for at most 48 hours"): the 48
  hours run from the end of the vector's own 24 hours;
- the weights version key is passed to the chain as given in the vector; the chain
  itself refuses a key that is too old.
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from bittensor.intents.weights import normalize as sdk_normalize

from roa.common.chain import ACTION_SET_WEIGHTS, ChainBackend, WeightsSettings
from roa.common.config import Settings
from roa.common.errors import ConfigError, RoaError
from roa.common.guard import WriteGuard, load_operator_key
from roa.common.keys import PublicSigner, is_valid_ss58
from roa.common.plancall import PlanChangedAtSend, weights_call_problems

from .ranking import (
    SEATS,
    U16_MAX,
    DayResult,
    WeightVector,
    ladder_units,
    seat_shares,
    share_bounds,
    shares_to_units,
)

COMMIT_FUNCTION = "commit_timelocked_mechanism_weights"
PLAIN_FUNCTION = "set_mechanism_weights"


class VectorRefused(RoaError):
    """The vector failed a check and was not sent. No person can override this (8.3)."""

    def __init__(self, failures: list[str]) -> None:
        super().__init__("vector refused: " + "; ".join(failures))
        self.failures = list(failures)


@dataclass(frozen=True)
class SendRules:
    tempo: int = 360
    #: No send in the last blocks of a tempo.
    quiet_blocks: int = 10
    resend_hours: int = 24
    outage_hours: int = 48
    #: The setting the scoring law expects (section 11.4: on). The validator command
    #: sets it from --commit-reveal until the Scoring Parameter File is published.
    expect_commit_reveal: bool = True


def format_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# ----------------------------------------------------------------------------
# The checks of section 8.3, and the SDK checks
# ----------------------------------------------------------------------------


def survives_normalize(vector: WeightVector) -> bool:
    """True when the SDK's own normalize() returns the vector unchanged."""
    if not vector.uids:
        return False
    uids, values = sdk_normalize(list(vector.uids), [float(unit) for unit in vector.units])
    return list(uids) == list(vector.uids) and list(values) == list(vector.units)


def check_vector(
    result: DayResult,
    *,
    published_sha256: str,
    registry_hotkeys: Mapping[int, str],
    chain_uid_hotkeys: Optional[Mapping[int, str]] = None,
) -> list[str]:
    """Run checks 1 to 5 of section 8.3 and the normalize check. Returns the failures.

    With chain_uid_hotkeys (the chain at the snapshot block) check 3 also needs the
    chain to show every citizen's Registry hotkey. Without it, as at send time, a
    citizen replaced on the chain since the snapshot is handled by chain_changes():
    its entry is left out of the vector that is sent.
    """
    failures: list[str] = []
    vector = result.vector
    entries = vector.as_mapping()
    holders = result.seat_holders

    # 1. at most twelve seats
    if len(holders) > SEATS or result.k > SEATS:
        failures.append("check 1: more than twelve seats")

    # 2. every seat share between the bounds; the shares are those of section 6
    if holders:
        low, high = share_bounds(result.k)
        for row in holders:
            if row.share is None or not low <= row.share <= high:
                failures.append(f"check 2: the share of seat {row.seat} is outside the bounds")
        expected = seat_shares([(row.hotkey, row.q) for row in holders], result.empty_seats)
        if any(expected.shares.get(row.hotkey) != row.share for row in holders):
            failures.append("check 2: the seat shares are not those of the section 6 formula")
        if expected.owner_share != result.owner_share:
            failures.append("check 2: the owner's share is not that of the section 6 formula")
        seat_units, owner_units = shares_to_units(expected.shares, expected.owner_share)
        if any(entries.get(row.uid) != seat_units[row.hotkey] for row in holders):
            failures.append("check 2: a seat entry is not round(65,535 x share / largest share)")
        if owner_units != result.owner_units or entries.get(result.owner_uid, 0) != owner_units:
            failures.append("check 2: the owner's entry is not the unplaced share")
    elif entries.get(result.owner_uid, 0) != (U16_MAX if result.owner_share > 0 else 0):
        failures.append("check 2: with no seat the whole seat weight goes to the owner's UID")

    # 3. every UID with an entry is a citizen, and the chain shows the Registry's hotkey
    ranked_uids = {row.uid: row.hotkey for row in result.ranking}
    for uid in vector.uids:
        if uid == result.owner_uid:
            if uid in ranked_uids or uid in registry_hotkeys:
                failures.append("check 3: the owner's UID is listed as a citizen")
            continue
        hotkey = ranked_uids.get(uid)
        if hotkey is None:
            failures.append(f"check 3: UID {uid} has an entry and is not in the ranking")
        elif registry_hotkeys.get(uid) != hotkey:
            failures.append(f"check 3: UID {uid} is not this citizen in the Registry")
        elif chain_uid_hotkeys is not None and chain_uid_hotkeys.get(uid) != hotkey:
            failures.append(f"check 3: the chain shows another hotkey for UID {uid}")
    for row in result.ranking:
        if row.uid not in entries:
            failures.append(f"check 3: citizen at rank {row.rank} has no entry")

    # 4. the ladder entries are exactly those of 7.2 for the ranking
    expected_ladder = ladder_units([row.hotkey for row in result.outside])
    for row in result.outside:
        if entries.get(row.uid) != expected_ladder[row.hotkey] or row.units != expected_ladder[row.hotkey]:
            failures.append(f"check 4: the ladder entry at rank {row.rank} is not that of 7.2")
    ranks = [row.rank for row in result.ranking]
    if ranks != list(range(1, len(ranks) + 1)):
        failures.append("check 4: the ranking is not numbered 1, 2, 3, ...")

    # 5. the hash is the one published in the final Gazette
    if vector.sha256 != published_sha256:
        failures.append("check 5: the vector's hash is not the hash published in the Gazette")

    # the SDK must leave the vector as it is
    if vector.uids and max(vector.units) != U16_MAX:
        failures.append("normalize: the largest entry is not 65,535")
    elif not survives_normalize(vector):
        failures.append("normalize: the SDK's normalize() would change the vector")
    return failures


def check_chain(
    chain_settings: WeightsSettings, vector: WeightVector, rules: SendRules = SendRules()
) -> list[str]:
    """Checks against what the chain says now. Returns the failures."""
    failures: list[str] = []
    if chain_settings.max_weight_limit != U16_MAX:
        failures.append(
            f"chain: max_weight_limit is {chain_settings.max_weight_limit}, not 65,535: "
            "the SDK would clip the vector"
        )
    if len(vector.uids) < chain_settings.min_allowed_weights:
        failures.append(
            f"chain: the vector has {len(vector.uids)} entries; "
            f"min_allowed_weights is {chain_settings.min_allowed_weights}"
        )
    if chain_settings.commit_reveal != rules.expect_commit_reveal:
        failures.append(
            "chain: commit-reveal is "
            + ("on" if chain_settings.commit_reveal else "off")
            + ", and the scoring law expects it "
            + ("on" if rules.expect_commit_reveal else "off")
        )
    return failures


# ----------------------------------------------------------------------------
# Check 3 at send time: citizens the chain replaced since the snapshot
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class ChainChange:
    """A citizen UID whose hotkey on the chain is no longer the Registry's hotkey."""

    uid: int
    registry_hotkey: str
    chain_hotkey: Optional[str]
    kept: bool
    reason: str

    def to_dict(self) -> dict:
        return {
            "uid": self.uid,
            "registry_hotkey": self.registry_hotkey,
            "chain_hotkey": self.chain_hotkey,
            "kept": self.kept,
            "reason": self.reason,
        }


REASON_GONE = "the UID is no longer on the chain: removed since the snapshot"
REASON_REPLACED = "the chain shows another hotkey (a new registration): removed since the snapshot"
REASON_SWAPPED = (
    "the citizen's own coldkey swapped the hotkey: the entry is kept while the Registry "
    "lists the citizen (Law 2.9)"
)


def chain_changes(
    expected: Mapping[int, str],
    chain_uid_hotkeys: Mapping[int, str],
    chain_uid_coldkeys: Mapping[int, str],
    known_keys: Mapping[str, Mapping[str, str]],
) -> list[ChainChange]:
    """Every citizen UID of the vector whose chain hotkey is not the Registry's hotkey.

    'expected' maps each citizen UID to the Registry's hotkey. 'known_keys' holds,
    per UID (as text), the hotkey and coldkey the chain showed when the citizen was
    last seen with its Registry hotkey. An entry is kept only when the chain still
    shows that same coldkey (a hotkey swap by the citizen itself); otherwise it is
    dropped. A citizen never seen before with its coldkey is dropped: when in doubt,
    no weight goes to a key that may not be a citizen (only citizens are paid).
    """
    changes: list[ChainChange] = []
    for uid in sorted(expected):
        hotkey = expected[uid]
        on_chain = chain_uid_hotkeys.get(uid)
        if on_chain == hotkey:
            continue
        if on_chain is None:
            changes.append(ChainChange(uid, hotkey, None, False, REASON_GONE))
            continue
        known = known_keys.get(str(uid)) or {}
        coldkey = chain_uid_coldkeys.get(uid)
        swapped = known.get("hotkey") == hotkey and coldkey is not None and coldkey == known.get("coldkey")
        changes.append(
            ChainChange(uid, hotkey, on_chain, swapped, REASON_SWAPPED if swapped else REASON_REPLACED)
        )
    return changes


def drop_entries(vector: WeightVector, uids: Sequence[int]) -> WeightVector:
    """The vector without the entries of the given UIDs; every other entry unchanged."""
    if not uids:
        return vector
    gone = set(uids)
    kept = [(uid, unit) for uid, unit in zip(vector.uids, vector.units) if uid not in gone]
    return WeightVector(
        netuid=vector.netuid,
        day=vector.day,
        version_key=vector.version_key,
        uids=tuple(uid for uid, _ in kept),
        units=tuple(unit for _, unit in kept),
    )


def sent_vector_failures(sent: WeightVector, changes: Sequence[ChainChange]) -> list[str]:
    """Checks on the vector that is sent after replaced citizens were left out.

    Nothing is rescaled: if leaving an entry out would remove the largest entry, the
    SDK would rescale every other entry, so the vector is refused and the Keeper acts.
    """
    dropped = [change.uid for change in changes if not change.kept]
    if not dropped:
        return []
    if not sent.uids:
        return [f"send: every entry would be left out (UIDs {dropped} were replaced); the Keeper acts"]
    if max(sent.units) != U16_MAX:
        return [
            f"send: leaving out UIDs {dropped} removes the largest entry; the vector is refused "
            "and the Keeper acts"
        ]
    if not survives_normalize(sent):
        return ["normalize: the SDK's normalize() would change the vector that is sent"]
    return []


def changes_report(changes: Sequence[ChainChange], sent: WeightVector) -> dict:
    """The part of a send report that names the citizens replaced since the snapshot."""
    return {
        "removed_since_snapshot": [change.to_dict() for change in changes if not change.kept],
        "kept_hotkey_swaps": [change.to_dict() for change in changes if change.kept],
        "sent_vector_sha256": sent.sha256,
        "sent_entries": len(sent.uids),
    }


# ----------------------------------------------------------------------------
# What the sender remembers
# ----------------------------------------------------------------------------


@dataclass
class SenderState:
    """One vector per day, the last valid vector for the outage rule, and the keys the
    chain last showed for each citizen UID (to tell a hotkey swap by the citizen's own
    coldkey from a new registration)."""

    days: dict = field(default_factory=dict)
    last_valid: Optional[dict] = None
    citizen_keys: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"days": self.days, "last_valid": self.last_valid, "citizen_keys": self.citizen_keys}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SenderState":
        return cls(
            days=dict(data.get("days", {})),
            last_valid=data.get("last_valid"),
            citizen_keys=dict(data.get("citizen_keys", {})),
        )

    def save(self, path: str) -> None:
        text = json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)

    @classmethod
    def load(cls, path: str) -> "SenderState":
        if not os.path.exists(path):
            return cls()
        with open(path, encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))

    def other_vector_today(self, vector: WeightVector) -> bool:
        """Check 6: True when another new vector was already accepted for this day."""
        entry = self.days.get(vector.day)
        return entry is not None and entry["sha256"] != vector.sha256

    def accept(
        self, vector: WeightVector, now: datetime, hotkeys: Optional[Mapping[int, str]] = None
    ) -> None:
        """Remember a vector that passed every check as the day's vector.

        'hotkeys' maps every citizen UID of the vector to its Registry hotkey; it is
        stored with the vector so that the outage rule can leave out a citizen the
        chain replaced later.
        """
        if self.other_vector_today(vector):
            raise VectorRefused(["check 6: another new vector was already accepted for this day"])
        if vector.day not in self.days:
            self.days[vector.day] = {
                "sha256": vector.sha256,
                "accepted_at": format_time(now),
                "sends": 0,
                "last_block": None,
            }
            self.last_valid = {
                "vector": vector.to_dict(),
                "accepted_at": format_time(now),
                "hotkeys": {str(uid): hotkey for uid, hotkey in sorted((hotkeys or {}).items())},
            }

    def outage_hotkeys(self) -> Optional[dict[int, str]]:
        """The citizen hotkeys stored with the last valid vector; None from an older build."""
        if self.last_valid is None or "hotkeys" not in self.last_valid:
            return None
        return {int(uid): str(hotkey) for uid, hotkey in self.last_valid["hotkeys"].items()}

    def note_citizen_keys(
        self,
        expected: Mapping[int, str],
        chain_uid_hotkeys: Mapping[int, str],
        chain_uid_coldkeys: Mapping[int, str],
    ) -> None:
        """Remember the coldkey the chain shows for each citizen UID that still holds
        the Registry's hotkey (read only; no chain write)."""
        for uid, hotkey in expected.items():
            coldkey = chain_uid_coldkeys.get(uid)
            if chain_uid_hotkeys.get(uid) == hotkey and coldkey:
                self.citizen_keys[str(uid)] = {"hotkey": hotkey, "coldkey": str(coldkey)}

    def record_send(self, vector: WeightVector, block: int) -> None:
        entry = self.days[vector.day]
        entry["sends"] += 1
        entry["last_block"] = int(block)

    def last_block(self, vector: WeightVector) -> Optional[int]:
        entry = self.days.get(vector.day)
        return None if entry is None else entry["last_block"]

    def outage_vector(self, now: datetime, rules: SendRules = SendRules()) -> Optional[WeightVector]:
        """Section 6.4: the last valid vector, while it may still be sent again."""
        if self.last_valid is None:
            return None
        accepted = parse_time(self.last_valid["accepted_at"])
        if now > accepted + timedelta(hours=rules.resend_hours + rules.outage_hours):
            return None
        data = self.last_valid["vector"]
        return WeightVector(
            netuid=data["netuid"],
            day=data["day"],
            version_key=data["version_key"],
            uids=tuple(data["uids"]),
            units=tuple(data["units"]),
        )


@dataclass(frozen=True)
class Timing:
    due: bool
    reason: str


def send_timing(
    *,
    current_block: int,
    last_block: Optional[int],
    chain_settings: WeightsSettings,
    rules: SendRules = SendRules(),
) -> Timing:
    """Section 8.4: the same vector is sent every tempo; never in the last blocks of a
    tempo; never inside the chain's rate limit."""
    until_epoch = chain_settings.blocks_until_next_epoch
    if until_epoch is None:
        return Timing(False, "the chain did not say when the next epoch starts")
    if until_epoch <= rules.quiet_blocks:
        return Timing(False, f"{until_epoch} blocks before the epoch: inside the quiet window")
    if last_block is None:
        return Timing(True, "first send of this vector")
    since = current_block - last_block
    if since < chain_settings.rate_limit_blocks:
        return Timing(False, f"sent {since} blocks ago: inside the chain's rate limit")
    if since < rules.tempo:
        return Timing(False, f"sent {since} blocks ago: the next send is one tempo after the last")
    return Timing(True, f"sent {since} blocks ago: one tempo has passed")


# ----------------------------------------------------------------------------
# The sender
# ----------------------------------------------------------------------------


# Code round 2026-11-30, fix pass 1: _planned_function (the old check, which skipped a plan without a call) is
# removed; the check is roa.common.plancall.weights_call_problems (see _plan_failures).


@dataclass(frozen=True)
class _Prepared:
    """Everything one send needs, computed once from the chain as it is now."""

    failures: list
    chain_settings: WeightsSettings
    sent: WeightVector
    changes: tuple
    expected: dict
    chain_hotkeys: dict
    coldkeys: dict


class WeightSender:
    """Plans and sends the day's vector for one subnet."""

    def __init__(
        self,
        settings: Settings,
        chain: ChainBackend,
        state: Optional[SenderState] = None,
        rules: SendRules = SendRules(),
        key_loader: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self.settings = settings
        self.chain = chain
        self.state = state if state is not None else SenderState()
        self.rules = rules
        self._key_loader = key_loader
        self.netuid = settings.require_netuid()
        if not settings.validator_hotkey_ss58 or not is_valid_ss58(settings.validator_hotkey_ss58):
            raise ConfigError(
                "no validator hotkey address set: the operator's key sends weights as its proxy"
            )
        self.validator_hotkey = settings.validator_hotkey_ss58

    def _coldkeys(self) -> dict[int, str]:
        """The chain's coldkey per UID; empty for a backend that cannot tell (then no
        swap can be recognised and a replaced UID is always left out)."""
        reader = getattr(self.chain, "uid_coldkeys", None)
        if not callable(reader):
            return {}
        return {int(uid): str(key) for uid, key in reader(self.netuid).items()}

    @staticmethod
    def _expected(result: DayResult) -> dict[int, str]:
        """Every citizen UID of the vector and its Registry hotkey (the owner UID is not
        a citizen and is never left out)."""
        uids = set(result.vector.uids)
        return {
            row.uid: row.hotkey
            for row in result.ranking
            if row.uid in uids and row.uid != result.owner_uid
        }

    def _prepare(
        self, result: DayResult, published_sha256: str, registry_hotkeys: Mapping[int, str]
    ) -> "_Prepared":
        failures: list[str] = []
        if result.netuid != self.netuid or result.vector.netuid != self.netuid:
            failures.append("the vector was built for another subnet")
        chain_settings = self.chain.weights_settings(self.netuid)
        # Checks 1-5 on the PUBLISHED vector (the hash is checked before anything is left out).
        failures += check_vector(
            result, published_sha256=published_sha256, registry_hotkeys=registry_hotkeys
        )
        expected = self._expected(result)
        chain_hotkeys = dict(self.chain.uid_hotkeys(self.netuid))
        coldkeys = self._coldkeys()
        changes = chain_changes(expected, chain_hotkeys, coldkeys, self.state.citizen_keys)
        sent = drop_entries(result.vector, [change.uid for change in changes if not change.kept])
        failures += sent_vector_failures(sent, changes)
        failures += check_chain(chain_settings, sent, self.rules)
        if self.state.other_vector_today(result.vector):
            failures.append("check 6: another new vector was already accepted for this day")
        return _Prepared(failures, chain_settings, sent, tuple(changes), expected, chain_hotkeys, coldkeys)

    def _report(self, result: DayResult, chain_settings: WeightsSettings) -> dict:
        delay = None
        if chain_settings.commit_reveal and chain_settings.blocks_until_next_epoch is not None:
            delay = chain_settings.reveal_period_epochs * self.rules.tempo
        return {
            "netuid": self.netuid,
            "day": result.vector.day,
            "vector_sha256": result.vector.sha256,
            "entries": len(result.vector.uids),
            "seats": len(result.seat_holders),
            "owner_units": result.owner_units,
            "version_key": result.vector.version_key,
            "commit_reveal": chain_settings.commit_reveal,
            "expected_call": COMMIT_FUNCTION if chain_settings.commit_reveal else PLAIN_FUNCTION,
            "takes_effect": (
                f"after the reveal, about {delay} blocks after the commit"
                if chain_settings.commit_reveal
                else "at the next epoch"
            ),
            "proxy_for": self.validator_hotkey,
            "proxy_type": self.settings.proxy_type,
        }

    def plan(
        self,
        result: DayResult,
        *,
        published_sha256: str,
        registry_hotkeys: Mapping[int, str],
        operator_address: str,
    ) -> dict:
        """Dry run: every check and the chain's plan. Signs nothing, sends nothing."""
        prepared = self._prepare(result, published_sha256, registry_hotkeys)
        failures, chain_settings = prepared.failures, prepared.chain_settings
        report = self._report(result, chain_settings)
        report.update(changes_report(prepared.changes, prepared.sent))
        report["mode"] = "dry-run"
        report["failures"] = failures
        report["guard"] = WriteGuard(self.settings).describe(self._genesis_or_none())
        if operator_address == self.validator_hotkey:
            failures.append("the operator's key must be a proxy, not the validator hotkey itself")
        if not failures:
            plan = self.chain.plan_weights(
                netuid=self.netuid,
                uids=list(prepared.sent.uids),
                units=list(prepared.sent.units),
                version_key=prepared.sent.version_key,
                signer=PublicSigner(operator_address),
                proxy_for=self.validator_hotkey,
            )
            report["chain_plan"] = plan
            failures += self._plan_failures(plan, chain_settings, proxy_for=self.validator_hotkey,
                                            expected_args=self._expected_args(chain_settings, prepared.sent))
        report["ok"] = not failures
        return report

    def _expected_args(self, chain_settings: WeightsSettings, vector: WeightVector) -> dict:
        """Fix pass 2 (review N1): the arguments the planned call must carry: this subnet, mechanism 0 (the intent
        names no other) and, on the plain path, the vector's version key (a commit carries it inside its
        ciphertext, which is not read)."""
        expected: dict = {"netuid": int(self.netuid), "mecid": 0}
        if not chain_settings.commit_reveal:
            expected["version_key"] = int(vector.version_key)
        return expected

    def _genesis_or_none(self) -> Optional[str]:
        try:
            return self.chain.genesis_hash()
        except RoaError:
            return None

    @staticmethod
    def _plan_failures(
        plan: Mapping[str, Any], chain_settings: WeightsSettings, proxy_for: Optional[str] = None,
        expected_args: Optional[Mapping[str, Any]] = None,
    ) -> list[str]:
        failures = [f"chain plan: {text}" for text in plan.get("violations", [])]
        if plan.get("ok") is False and not failures:
            failures.append("chain plan: the chain refused the plan")
        expected = COMMIT_FUNCTION if chain_settings.commit_reveal else PLAIN_FUNCTION
        # Code round 2026-11-30 (the plan-check fix): the planned call must be readable and must be the
        # expected weights call, through the Weights proxy for proxy_for (and through no proxy without it).
        # Before, a plan without a readable call passed this check without being checked.
        # Fix pass 2 (review N1): with expected_args, the call's subnet, mechanism (and plain version key) too.
        failures += weights_call_problems(plan.get("call"), expected_function=expected, proxy_for=proxy_for,
                                          expected_args=expected_args)
        return failures

    def send(
        self,
        result: DayResult,
        *,
        published_sha256: str,
        registry_hotkeys: Mapping[int, str],
        now: datetime,
    ) -> dict:
        """Send the day's vector if it is due. Raises VectorRefused or a GuardError.

        A citizen the chain replaced since the snapshot is left out of what is sent
        (see the module text); the report names it under "removed_since_snapshot".
        """
        prepared = self._prepare(result, published_sha256, registry_hotkeys)
        if prepared.failures:
            raise VectorRefused(prepared.failures)
        chain_settings = prepared.chain_settings
        self.state.note_citizen_keys(prepared.expected, prepared.chain_hotkeys, prepared.coldkeys)
        report = self._report(result, chain_settings)
        report.update(changes_report(prepared.changes, prepared.sent))
        report["mode"] = "live"
        accepted = self.state.days.get(result.vector.day)
        if accepted is not None:
            first = parse_time(accepted["accepted_at"])
            if now > first + timedelta(hours=self.rules.resend_hours):
                report.update({"sent": False, "reason": "the vector's 24 hours are over"})
                return report
        timing = send_timing(
            current_block=self.chain.current_block(),
            last_block=self.state.last_block(result.vector),
            chain_settings=chain_settings,
            rules=self.rules,
        )
        if not timing.due:
            report.update({"sent": False, "reason": timing.reason})
            return report
        return self._sign_and_send(
            prepared.sent,
            chain_settings,
            report,
            now,
            timing.reason,
            accept=(result.vector, prepared.expected),
        )

    def send_outage_vector(self, *, now: datetime) -> dict:
        """Section 6.4: no valid new vector could be made. Send the last valid one again,
        for at most 48 hours. Returns a report; raises VectorRefused when none may be sent."""
        vector = self.state.outage_vector(now, self.rules)
        if vector is None:
            raise VectorRefused(
                ["outage: there is no valid vector young enough to send again; the Keeper acts"]
            )
        hotkeys = self.state.outage_hotkeys()
        if hotkeys is None:
            raise VectorRefused(
                [
                    "outage: the stored vector carries no citizen hotkeys, so a citizen the "
                    "chain replaced could not be left out; the Keeper acts"
                ]
            )
        chain_settings = self.chain.weights_settings(self.netuid)
        chain_hotkeys = dict(self.chain.uid_hotkeys(self.netuid))
        changes = chain_changes(hotkeys, chain_hotkeys, self._coldkeys(), self.state.citizen_keys)
        sent = drop_entries(vector, [change.uid for change in changes if not change.kept])
        failures = sent_vector_failures(sent, changes)
        failures += check_chain(chain_settings, sent, self.rules)
        if not any(not change.kept for change in changes) and not survives_normalize(sent):
            failures.append("normalize: the SDK's normalize() would change the vector")
        if failures:
            raise VectorRefused(failures)
        report = {
            "netuid": self.netuid,
            "day": vector.day,
            "vector_sha256": vector.sha256,
            "mode": "live",
            "outage": True,
            "commit_reveal": chain_settings.commit_reveal,
        }
        report.update(changes_report(changes, sent))
        entry = self.state.days.get(vector.day)
        timing = send_timing(
            current_block=self.chain.current_block(),
            last_block=None if entry is None else entry["last_block"],
            chain_settings=chain_settings,
            rules=self.rules,
        )
        if not timing.due:
            report.update({"sent": False, "reason": timing.reason})
            return report
        return self._sign_and_send(sent, chain_settings, report, now, timing.reason)

    def _sign_and_send(
        self,
        vector: WeightVector,
        chain_settings: WeightsSettings,
        report: dict,
        now: datetime,
        reason: str,
        accept: Optional[tuple[WeightVector, Mapping[int, str]]] = None,
    ) -> dict:
        """Sign and send 'vector' (the vector as sent). 'accept' carries the published
        vector and its citizen hotkeys on a normal send; None on the outage path."""
        permit = WriteGuard(self.settings).check_write(
            action=ACTION_SET_WEIGHTS, chain_genesis_hash=self.chain.genesis_hash()
        )
        signer = load_operator_key(permit, action=ACTION_SET_WEIGHTS, loader=self._key_loader)
        if signer.ss58_address == self.validator_hotkey:
            raise VectorRefused(
                ["the operator's key must be a proxy, not the validator hotkey itself"]
            )
        call = dict(
            netuid=self.netuid,
            uids=list(vector.uids),
            units=list(vector.units),
            version_key=vector.version_key,
            signer=signer,
            proxy_for=self.validator_hotkey,
        )
        plan = self.chain.plan_weights(**call)
        failures = self._plan_failures(plan, chain_settings, proxy_for=self.validator_hotkey,
                                       expected_args=self._expected_args(chain_settings, vector))
        if failures:
            raise VectorRefused(failures)
        restore: Optional[tuple] = None
        if accept is not None:
            published, hotkeys = accept
            # fix pass 2 (review N2): what accept() may change, kept so that a refusal at the send boundary
            # (PlanChangedAtSend: nothing was signed) leaves the state as it was
            restore = (published.day, published.day in self.state.days, copy.deepcopy(self.state.last_valid))
            self.state.accept(published, now, hotkeys)
        try:
            # fix pass 1 (review H2): the backend refuses when the call it plans at send time is not the checked one
            outcome = self.chain.send_weights(**call, permit=permit, checked_call=plan.get("call"))
        except PlanChangedAtSend as exc:
            # Fix pass 2 (review N2): nothing was signed, so the vector is not the day's accepted vector and does not
            # become the last valid one (outage rule). Any other send error keeps the existing policy: the vector
            # stays accepted, as before this round.
            if restore is not None:
                day, had_day, last_valid = restore
                if not had_day:
                    self.state.days.pop(day, None)
                    self.state.last_valid = last_valid
            raise VectorRefused(exc.failures) from None
        if outcome.get("success"):
            if vector.day in self.state.days:
                self.state.record_send(vector, self.chain.current_block())
        report.update(
            {
                "sent": bool(outcome.get("success")),
                "reason": reason,
                "signer_address": signer.ss58_address,
                "is_mainnet": permit.is_mainnet,
                "chain_result": outcome,
            }
        )
        return report
