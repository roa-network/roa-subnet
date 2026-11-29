"""Anchoring the Assembly's records on the chain: a Merkle root and a hash chain,
written through the raw call Commitments.set_commitment.

What is anchored: Monday's record, the tally and the Keeper's verdicts. For each
the anchor payload states the hash of the full document, a Merkle root over its
leaves (the roll's hotkeys, or the published ballots) and the number of leaves.

Why a hash chain: the chain keeps one commitment per hotkey and every call
replaces it. The slot of the anchoring hotkey therefore holds one Sha256 field:

    head_0 = H("anchor-genesis", netuid, the anchoring hotkey's public key)
    head_n = H("slot-link", head_(n-1), "anchor", digest of payload n)

Whoever has the list of payloads (the anchor log, which is public) can walk from
the genesis value to the head on the chain. A record that was changed or dropped
afterwards breaks the walk.

OPEN POINT for the Keeper. The chain accepts a commitment only from a hotkey that
is registered on the subnet (chain source: AccountNotAllowedCommit). The Clerk's
plain account cannot send it, and the operator's Weights proxy cannot either: the
commitment call is outside the Weights proxy type. So this anchor must be signed
by the Republic's validator hotkey (a key step of the Keeper), or the Clerk needs
a registered hotkey of its own. Law 4, section 4.4 names "one signed remark from
the Clerk's account" for the same record; this code uses set_commitment. Which of
the two is used is the Keeper's decision. Until it is made, two rules hold:

- the anchoring hotkey must be a hotkey of the owner's coldkey that the chain never
  prunes (an immune owner UID): the chain purges a hotkey's commitment slot when its
  UID is removed, and the walk then stops for good (AnchorWriter refuses, and says so);
- a pending record is saved before every send, so that a crash between the send and
  the log write is finished from the record (recover_pending), never guessed.

The code builds and plans the call for any address, and writes only with the key
the operator gives for the run.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from roa.common.canonical import canonical_json, hash_canonical, is_sha256_hex, tagged_hash, u64_be
from roa.common.chain import ACTION_SET_COMMITMENT, ChainBackend, sha256_field
from roa.common.config import Settings
from roa.common.errors import RoaError
from roa.common.guard import WriteGuard, load_operator_key
from roa.common.keys import is_valid_ss58, public_key_of
from roa.common.merkle import merkle_root
from roa.registry.oath import KIND_ANCHOR, SlotLink, next_head

from .proposals import MondayRecord
from .tally import Tally

GENESIS_TAG = "anchor-genesis/v1"

KIND_MONDAY_RECORD = "monday-record"
KIND_TALLY = "tally"
KIND_VERDICT = "verdict"
KIND_DAY_EVIDENCE = "day-evidence"
"""The hash of a day's frozen evidence file, written before
the ranking of that day is computed (docs/14, step 6.3). It is in this list, and not in
a log of its own, because the chain keeps ONE slot per hotkey: if the same hotkey wrote
two separate hash chains, each call would break the other's walk. For this kind the
field 'week_of' holds the day (YYYY-MM-DD), the Merkle root is over the hashes of the
day's work records, and 'leaves' is their number. The payload is built in
roa.validator.daily.day_evidence_anchor."""
ANCHOR_KINDS = (KIND_MONDAY_RECORD, KIND_TALLY, KIND_VERDICT, KIND_DAY_EVIDENCE)


class AnchorError(RoaError):
    """The anchor log and the chain do not agree, or a payload is not well formed."""


@dataclass(frozen=True)
class AnchorPayload:
    kind: str
    netuid: int
    week_of: str
    document_sha256: str
    merkle_root: str
    leaves: int

    def __post_init__(self) -> None:
        if self.kind not in ANCHOR_KINDS:
            raise AnchorError(f"unknown kind of anchor {self.kind!r}")
        if not is_sha256_hex(self.document_sha256) or not is_sha256_hex(self.merkle_root):
            raise AnchorError("an anchor holds SHA-256 hashes in lower-case hex")
        if self.leaves < 0:
            raise AnchorError("the number of leaves cannot be negative")

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "netuid": self.netuid,
            "week_of": self.week_of,
            "document_sha256": self.document_sha256,
            "merkle_root": self.merkle_root,
            "leaves": self.leaves,
        }

    def digest(self) -> str:
        return hash_canonical(self.to_dict())


def monday_anchor(record: MondayRecord) -> AnchorPayload:
    """Anchor of Monday's record: the record's hash and the root of the voters' roll."""
    return AnchorPayload(
        kind=KIND_MONDAY_RECORD,
        netuid=record.netuid,
        week_of=record.week_of,
        document_sha256=record.sha256,
        merkle_root=record.roll_root(),
        leaves=len(record.roll),
    )


def tally_anchor(tally: Tally) -> AnchorPayload:
    """Anchor of the tally: the tally's hash and the root of the published ballots."""
    return AnchorPayload(
        kind=KIND_TALLY,
        netuid=tally.netuid,
        week_of=tally.week_of,
        document_sha256=tally.sha256,
        merkle_root=tally.ballots_root(),
        leaves=len(tally.ballots),
    )


def verdict_anchor(verdict_document: Mapping[str, Any], netuid: int, week_of: str) -> AnchorPayload:
    """Anchor of one Keeper's verdict (its signed document as a plain structure)."""
    return AnchorPayload(
        kind=KIND_VERDICT,
        netuid=netuid,
        week_of=week_of,
        document_sha256=hash_canonical(dict(verdict_document)),
        merkle_root=merkle_root([canonical_json(dict(verdict_document))]).hex(),
        leaves=1,
    )


def genesis_head(netuid: int, anchor_address: str) -> str:
    """The head before the first anchor of this hotkey on this subnet."""
    if not is_valid_ss58(anchor_address):
        raise AnchorError("the anchoring address is not a valid address")
    return tagged_hash(GENESIS_TAG, u64_be(netuid), public_key_of(anchor_address)).hex()


def anchor_commitment(previous_head: str, payload: AnchorPayload) -> tuple[dict, str, SlotLink]:
    """The commitment for one anchor: (info, new head, link)."""
    link = SlotLink(KIND_ANCHOR, payload.digest())
    head = next_head(previous_head, link)
    return {"fields": [sha256_field(head)]}, head, link


@dataclass
class AnchorLog:
    """The public list of anchors written by one hotkey, oldest first."""

    netuid: int
    anchor_address: str
    entries: list = field(default_factory=list)
    #: The anchor being sent now: saved before the send, cleared once the log holds it.
    pending: Optional[dict] = None

    def head(self) -> str:
        if self.entries:
            return self.entries[-1]["head"]
        return genesis_head(self.netuid, self.anchor_address)

    def append(self, payload: AnchorPayload, head: str, block: Optional[int]) -> None:
        self.entries.append({"payload": payload.to_dict(), "head": head, "block": block})

    def verify(self) -> bool:
        """Walk the chain again from the genesis value. True when every stored head fits."""
        head = genesis_head(self.netuid, self.anchor_address)
        for entry in self.entries:
            try:
                payload = AnchorPayload(**entry["payload"])
            except (AnchorError, TypeError):
                return False
            head = next_head(head, SlotLink(KIND_ANCHOR, payload.digest()))
            if head != entry["head"]:
                return False
        return True

    def contains(self, payload: AnchorPayload) -> bool:
        return any(entry["payload"] == payload.to_dict() for entry in self.entries)

    def to_dict(self) -> dict:
        data = {"netuid": self.netuid, "anchor_address": self.anchor_address,
                "entries": list(self.entries)}
        if self.pending is not None:
            data["pending"] = dict(self.pending)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AnchorLog":
        pending = data.get("pending")
        return cls(netuid=int(data["netuid"]), anchor_address=str(data["anchor_address"]),
                   entries=list(data.get("entries", [])),
                   pending=dict(pending) if pending is not None else None)

    def save(self, path: str) -> None:
        text = json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)

    @classmethod
    def load(cls, path: str) -> "AnchorLog":
        with open(path, encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))


def chain_head(chain: ChainBackend, netuid: int, anchor_address: str) -> Optional[str]:
    """The head the chain shows in the anchoring hotkey's slot, or None when the slot is empty."""
    slot = chain.commitment(netuid, anchor_address)
    if slot is None:
        return None
    if len(slot.sha256) != 1 or slot.timelocked or slot.other_fields:
        raise AnchorError("the anchoring hotkey's slot does not hold exactly one head hash")
    return slot.sha256[0]


def verify_anchors(chain: ChainBackend, log: AnchorLog) -> bool:
    """True when the log walks correctly and ends at the head the chain shows now."""
    if not log.verify():
        return False
    try:
        on_chain = chain_head(chain, log.netuid, log.anchor_address)
    except AnchorError:
        return False
    if on_chain is None:
        return not log.entries
    return on_chain == log.head()


class AnchorWriter:
    """Plans and writes anchors for one anchoring hotkey. Dry run by default."""

    def __init__(
        self,
        settings: Settings,
        chain: ChainBackend,
        log: AnchorLog,
        key_loader: Optional[Callable[[str], Any]] = None,
        save: Optional[Callable[[AnchorLog], None]] = None,
    ) -> None:
        self.settings = settings
        self.chain = chain
        self.log = log
        self._save = save  # called with the log before and after every send
        self.netuid = settings.require_netuid()
        if log.netuid != self.netuid:
            raise AnchorError("the anchor log belongs to another subnet")
        self._key_loader = key_loader

    def _previous_head(self) -> str:
        if not self.log.verify():
            raise AnchorError("the anchor log does not walk: it was changed")
        expected = self.log.head()
        on_chain = chain_head(self.chain, self.netuid, self.log.anchor_address)
        if on_chain is None:
            if self.log.entries:
                raise AnchorError(
                    "the log has anchors and the chain shows none: the anchoring hotkey's slot "
                    "was purged (the chain removed its UID). Anchoring stops; the Keeper starts a "
                    "new log from an immune owner hotkey and anchors this log's head in it"
                )
            return expected
        pending = self.log.pending
        if on_chain != expected:
            if pending is not None and on_chain == pending.get("new_head"):
                raise AnchorError(
                    "the chain shows the pending anchor: the last send landed but the log was "
                    "not written; run recover_pending() before the next anchor"
                )
            raise AnchorError("the head on the chain is not the head of the anchor log")
        if pending is not None:
            self.log.pending = None  # the pending send never landed: the chain is unchanged
        return expected

    def _store(self) -> None:
        if self._save is not None:
            self._save(self.log)

    def recover_pending(self, block: Optional[int] = None) -> dict:
        """Finish a send that landed on the chain but not in the log (a crash between
        the two). Only when the chain shows exactly the pending head."""
        pending = self.log.pending
        if pending is None:
            raise AnchorError("there is no pending anchor")
        if not self.log.verify() or pending.get("previous_head") != self.log.head():
            raise AnchorError("the pending anchor does not follow the anchor log")
        payload = AnchorPayload(**pending["payload"])
        _, head, _ = anchor_commitment(self.log.head(), payload)
        if head != pending.get("new_head"):
            raise AnchorError("the pending anchor's head does not fit its payload")
        if chain_head(self.chain, self.netuid, self.log.anchor_address) != head:
            raise AnchorError("the chain does not show the pending anchor")
        self.log.append(payload, head, block)
        self.log.pending = None
        self._store()
        return {"recovered": True, "head": head, "payload_digest": payload.digest()}

    def plan(self, payload: AnchorPayload) -> dict:
        """Dry run: the commitment that would be sent. Signs nothing, sends nothing."""
        if payload.netuid != self.netuid:
            raise AnchorError("the payload belongs to another subnet")
        previous = self._previous_head()
        info, head, link = anchor_commitment(previous, payload)
        plan = self.chain.plan_commitment(
            netuid=self.netuid, info=info, signer_address=self.log.anchor_address
        )
        return {
            "mode": "dry-run",
            "anchor_address": self.log.anchor_address,
            "payload": payload.to_dict(),
            "payload_digest": payload.digest(),
            "previous_head": previous,
            "new_head": head,
            "link": link.to_dict(),
            "info": info,
            "chain_plan": plan,
            "ok": plan.get("ok", plan.get("composed", False)) is not False,
        }

    def write(self, payload: AnchorPayload) -> dict:
        """Write one anchor with the key the operator gave for this run. Needs the write guard."""
        permit = WriteGuard(self.settings).check_write(
            action=ACTION_SET_COMMITMENT, chain_genesis_hash=self.chain.genesis_hash()
        )
        signer = load_operator_key(permit, action=ACTION_SET_COMMITMENT, loader=self._key_loader)
        if signer.ss58_address != self.log.anchor_address:
            raise AnchorError("the key given is not the key of the anchoring hotkey")
        report = self.plan(payload)
        if not report["ok"]:
            raise AnchorError("the chain refused the plan: " + "; ".join(
                report["chain_plan"].get("violations", ["no reason given"])))
        self.log.pending = {
            "payload": payload.to_dict(),
            "previous_head": report["previous_head"],
            "new_head": report["new_head"],
        }
        self._store()  # saved BEFORE the send: a crash after it is recovered, not guessed
        outcome = self.chain.send_commitment(
            netuid=self.netuid, info=report["info"], signer=signer, permit=permit
        )
        sent = bool(outcome.get("success"))
        if sent:
            self.log.append(payload, report["new_head"], outcome.get("block"))
            self.log.pending = None
        self._store()
        report.update({"mode": "live", "sent": sent, "chain_result": outcome,
                       "is_mainnet": permit.is_mainnet})
        return report
