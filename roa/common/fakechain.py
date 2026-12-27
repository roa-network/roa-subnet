"""An in-memory chain for unit tests and for dry runs without a node.

FakeChain follows the rules that the ROA core depends on, each taken from the
chain source or the SDK source (read 2026-11-12), not from memory:

Commitments pallet (pallets/commitments/src/lib.rs, types.rs):
- only a hotkey registered on the subnet may commit;
- at most 3 fields; a user may not send a TimelockRevealFailed field;
- every call replaces the hotkey's slot;
- space used per call = sum of the field lengths, at least 100 bytes, and the sum
  per hotkey per epoch may not pass 3100 bytes;
- at the reveal, the plaintext of each TimelockEncrypted field whose round has
  come is appended to the hotkey's revealed list (the last 10 are kept); every
  other field stays in the slot; an empty slot is removed; a payload that cannot
  be opened stays as TimelockRevealFailed.

Weights (SDK intents/weights.py and the chain's rate limit):
- the hotkey must be registered; a new vector is refused inside the rate limit;
- the SDK scales the vector with its own normalize() before sending. FakeChain
  calls that same function, so a test sees exactly the numbers a chain would get;
- with commit-reveal on, the call is a timelocked commit and the weights take
  effect only after the reveal period.

Proxy: a write "for" a hotkey needs a Weights proxy from that hotkey to the signer.

FakeChain cannot open a real timelock (that needs the drand network). A test
tells it the plaintext with note_plaintext(); a payload it was not told about
fails to open, as a corrupt ballot would on the chain.

Blocks (block reader, R5-05/R7-04, added 2026-11-15): every call that reaches the chain
is also kept as an extrinsic of the current block (index 0 is a timestamp inherent, as on
a real block), with its success or failure. A refused commitment is kept as a failed
extrinsic, as a dispatch error is on the chain. commitments_in_range() runs the SAME
scanner as BittensorBackend (chain.scan_commitments) over these blocks, rendered in the
plain-dict shapes the substrate decoder gives. Test controls: include_commitment,
include_commit_weights, include_wrapped_commitment, include_extrinsic (calls sent without
a permit), finality_lag (the finalised head trails the head) and prune_block (a block the
node no longer has).

Fix pass 2 (#6604/#6616): one read_block per block (header with parent hash + body), the
runtime spec version of each block (spec_version, upgrade_runtime; the reader accepts
proven_spec_versions), fork_block (the node serves a block of another fork, so the parent-hash
check must stop the read), and the events a carried call's outcome is read from: every slot
write logs the Commitments pallet's write event naming the account written, and
include_wrapped_commitment covers proxy, batch, multisig, derived-account, scheduler and
proxy-in-batch carriers, with a carried call that fails while its carrier succeeds.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from bittensor.intents.weights import normalize as sdk_normalize

from .chain import (
    ACTION_SET_COMMITMENT,
    ACTION_SET_WEIGHTS,
    CALL_SET_COMMITMENT,
    COMMITMENT_REVEALS_KEPT,
    DEFAULT_BLOCKS_PER_CALL,
    PROVEN_SPEC_VERSIONS,
    BlockBody,
    CommitmentPage,
    CommitmentView,
    RevealedView,
    TimelockedField,
    WeightsSettings,
    _field_items,
    check_anchor,
    commitment_space,
    parse_commitment_fields,
    read_finalised_head,
    require_archive_node as _require_archive_node,
    scan_commitments,
    to_bytes,
)
from .config import WEIGHTS_PROXY_TYPE
from .errors import RoaError
from .guard import WritePermit, require_permit
from .plancall import PlanChangedAtSend, sent_call_problems

FAKE_GENESIS_HASH = "0x" + "ab" * 32
MAX_FIELDS = 3
MAX_SPACE_PER_EPOCH = 3100


def fake_call_args(function: str, netuid: int, uids: Sequence[int], values: Sequence[int], version_key: int) -> dict:
    """Fix pass 2 (review N1): the arguments roa.common.plancall.describe() reads from a real weights call, as the
    fake chains plan them: mechanism 0; the plain call's rows and version key; the commit's version (the SDK's
    default commit_reveal_version 4). A commit's drand round and ciphertext size are made anew at every plan
    (plancall.VOLATILE_ARGS), so the fakes give none."""
    if function == "set_mechanism_weights":
        return {"netuid": int(netuid), "mecid": 0, "dests": [int(uid) for uid in uids],
                "weights": [int(value) for value in values], "version_key": int(version_key)}
    return {"netuid": int(netuid), "mecid": 0, "commit_reveal_version": 4}


class FakeChainError(RoaError):
    """The fake chain refused a call, as the real chain would. 'name' is the chain's error name."""

    def __init__(self, name: str, detail: str = "") -> None:
        super().__init__(f"{name}: {detail}" if detail else name)
        self.name = name


@dataclass
class _Slot:
    block: int
    fields: list


@dataclass
class FakeChain:
    netuid: int = 7
    block: int = 1_000
    tempo: int = 360
    genesis: str = FAKE_GENESIS_HASH
    commit_reveal: bool = True
    reveal_period_epochs: int = 1
    rate_limit_blocks: int = 100
    min_allowed_weights: int = 1
    max_weight_limit: int = 65_535
    uids: dict[int, str] = field(default_factory=dict)
    #: The coldkey that owns each UID's hotkey (a new registration brings its own).
    coldkeys: dict[int, str] = field(default_factory=dict)
    proxies: dict[str, set] = field(default_factory=dict)
    slots: dict[str, _Slot] = field(default_factory=dict)
    revealed_store: dict[str, list] = field(default_factory=dict)
    plaintexts: dict[bytes, bytes] = field(default_factory=dict)
    space_used: dict[tuple, int] = field(default_factory=dict)
    last_weights_block: dict[str, int] = field(default_factory=dict)
    weight_calls: list = field(default_factory=list)
    commitment_calls: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    #: block -> the extrinsics included in it, in order (see _log_extrinsic).
    extrinsics_log: dict = field(default_factory=dict)
    #: The finalised head trails the head by this many blocks.
    finality_lag: int = 0
    #: Blocks the node no longer has (pruned): the block reader must stop on them.
    missing_blocks: set = field(default_factory=set)
    #: Fix pass 2: the runtime spec version of every block (spec_changes: block -> the version
    #: from that block on) and the versions the reader accepts.
    spec_version: int = 490
    spec_changes: dict = field(default_factory=dict)
    proven_spec_versions: frozenset = PROVEN_SPEC_VERSIONS
    #: Blocks the node serves from another fork (the parent-hash continuity check must stop).
    forked_blocks: set = field(default_factory=set)
    #: CR3-FIX (3): None = an archive node. A number N = a pruning node that keeps the state
    #: (runtime version, events) of the last N blocks below the head only.
    pruning_keep: Optional[int] = None

    # -- test controls --------------------------------------------------------

    def register(self, uid: int, hotkey_ss58: str, coldkey_ss58: Optional[str] = None) -> None:
        """Put a hotkey on a UID. A hotkey already on that UID is removed first.

        Without a coldkey the hotkey gets an owner of its own, so two registrations
        never share a coldkey unless a test says so.
        """
        if uid in self.uids and self.uids[uid] != hotkey_ss58:
            self.remove(uid)
        self.uids[int(uid)] = hotkey_ss58
        self.coldkeys[int(uid)] = coldkey_ss58 or ("coldkey-of:" + hotkey_ss58)

    def swap_hotkey(self, uid: int, new_hotkey_ss58: str) -> str:
        """The owner's coldkey swaps the hotkey of a UID: same UID, same coldkey, new hotkey."""
        old = self.uids[int(uid)]
        self.uids[int(uid)] = new_hotkey_ss58
        return old

    def remove(self, uid: int) -> Optional[str]:
        """The chain removes a UID: its hotkey loses the slot and can no longer commit."""
        hotkey = self.uids.pop(int(uid), None)
        self.coldkeys.pop(int(uid), None)
        if hotkey is not None:
            self.slots.pop(hotkey, None)
            self.removed.append((int(uid), hotkey, self.block))
        return hotkey

    def advance(self, blocks: int) -> int:
        if blocks < 0:
            raise ValueError("blocks must not be negative")
        self.block += int(blocks)
        return self.block

    def grant_weights_proxy(self, real_hotkey: str, delegate: str) -> None:
        self.proxies.setdefault(real_hotkey, set()).add((delegate, WEIGHTS_PROXY_TYPE))

    def revoke_weights_proxy(self, real_hotkey: str, delegate: str) -> None:
        self.proxies.get(real_hotkey, set()).discard((delegate, WEIGHTS_PROXY_TYPE))

    def prune_block(self, number: int) -> None:
        """The node no longer has this block (a pruned node): reading it is an error."""
        self.missing_blocks.add(int(number))

    def fork_block(self, number: int) -> None:
        """The node serves this block from another fork: its hash is not the parent hash that the
        next block names (and not the finalised head's hash when it is the head)."""
        self.forked_blocks.add(int(number))

    def upgrade_runtime(self, from_block: int, spec_version: int) -> None:
        """A runtime upgrade: blocks from from_block on run spec_version."""
        self.spec_changes[int(from_block)] = int(spec_version)

    def spec_at(self, number: int) -> int:
        version = self.spec_version
        for start in sorted(self.spec_changes):
            if number >= start:
                version = self.spec_changes[start]
        return version

    def include_extrinsic(
        self,
        signer: Optional[str],
        module: str,
        function: str,
        args: dict,
        ok: bool = True,
        events: Optional[list] = None,
    ) -> int:
        """Put any extrinsic into the current block (no checks). events: extra (pallet, event,
        attributes) it applied, before its System event. Returns its index."""
        return self._log_extrinsic(signer, module, function, args, ok, events)

    def include_commitment(self, hotkey_ss58: str, info: dict, *, ok: bool = True, netuid: Optional[int] = None) -> int:
        """A set_commitment signed by the hotkey, in the current block, without a permit.

        ok=True runs the chain's checks and writes the slot, exactly as send_commitment
        does (a refusal is kept as a failed extrinsic and raised). ok=False includes an
        extrinsic that failed in dispatch: nothing else changes. Returns its index."""
        netuid = self.netuid if netuid is None else int(netuid)
        if not ok:
            return self._log_extrinsic(
                hotkey_ss58, "Commitments", "set_commitment", {"netuid": netuid, "info": info}, False
            )
        space = self._checked_commitment(netuid, info, hotkey_ss58)
        return self._write_commitment(netuid, info, hotkey_ss58, space)

    def include_commit_weights(
        self, hotkey_ss58: str, commit_hash_hex: str, *, ok: bool = True, netuid: Optional[int] = None
    ) -> int:
        """A SubtensorModule.commit_weights signed by the hotkey, in the current block."""
        netuid = self.netuid if netuid is None else int(netuid)
        text = commit_hash_hex[2:] if commit_hash_hex.startswith("0x") else commit_hash_hex
        return self._log_extrinsic(
            hotkey_ss58, "SubtensorModule", "commit_weights", {"netuid": netuid, "commit_hash": "0x" + text}, ok
        )

    def include_wrapped_commitment(
        self,
        signer_ss58: str,
        info: dict,
        *,
        real: Optional[str] = None,
        wrapper: Optional[str] = None,
        written: Optional[str] = None,
        ok: bool = True,
        inner_ok: bool = True,
        netuid: Optional[int] = None,
    ) -> int:
        """A set_commitment carried by another call, in the current block. wrapper:

        - "proxy" (the default when real is given): Proxy.proxy for 'real'; writes real's slot;
        - "batch" (the default otherwise): Utility.batch signed by the signer; writes its slot;
        - "multisig": Multisig.as_multi; writes 'written' (the multisig account: neither the
          signer nor a 'real');
        - "derivative": Utility.as_derivative; writes 'written' (the derived account);
        - "scheduler": Scheduler.schedule (a pallet outside the old allow-list); it only
          schedules, so nothing is written and no Commitments event is applied;
        - "proxy-in-batch": Utility.batch of one Proxy.proxy for 'real'; writes real's slot.

        ok: the carrier's own outcome. inner_ok=False: the carrier succeeds but the carried call
        fails (the carrier's failure event is applied; nothing is written). When both hold, the
        slot is written and the Commitments write event names the account. Returns the
        carrier's index."""
        netuid = self.netuid if netuid is None else int(netuid)
        wrapper = wrapper or ("proxy" if real is not None else "batch")
        inner = _render_call("Commitments", "set_commitment", {"netuid": netuid, "info": info})
        failure: Optional[tuple] = None
        if wrapper in ("proxy", "proxy-in-batch") and real is None:
            raise ValueError(f"a {wrapper} carrier needs real=")
        if wrapper in ("multisig", "derivative") and written is None:
            raise ValueError(f"a {wrapper} carrier needs written= (the account whose slot it writes)")
        if wrapper == "proxy":
            module, function, args = "Proxy", "proxy", {"real": real, "force_proxy_type": None, "call": inner}
            target = real
            failure = ("Proxy", "ProxyExecuted", {"result": {"Err": {"Module": "Commitments"}}})
        elif wrapper == "batch":
            module, function, args = "Utility", "batch", {"calls": [inner]}
            target = signer_ss58
            failure = ("Utility", "BatchInterrupted", {"index": 0, "error": {"Module": "Commitments"}})
        elif wrapper == "multisig":
            module, function = "Multisig", "as_multi"
            args = {"threshold": 2, "other_signatories": [], "maybe_timepoint": None, "call": inner, "max_weight": 0}
            target = written
            failure = ("Multisig", "MultisigExecuted", {"multisig": written, "result": {"Err": {"Module": "Commitments"}}})
        elif wrapper == "derivative":
            if not inner_ok:
                raise ValueError("Utility.as_derivative fails as a whole: use ok=False")
            module, function, args = "Utility", "as_derivative", {"index": 0, "call": inner}
            target = written
        elif wrapper == "scheduler":
            module, function = "Scheduler", "schedule"
            args = {"when": self.block + 1, "maybe_periodic": None, "priority": 0, "call": inner}
            target = None
        elif wrapper == "proxy-in-batch":
            proxied = _render_call("Proxy", "proxy", {"real": real, "force_proxy_type": None, "call": inner})
            module, function, args = "Utility", "batch", {"calls": [proxied]}
            target = real
            failure = ("Utility", "BatchInterrupted", {"index": 0, "error": {"Module": "Commitments"}})
        else:
            raise ValueError(f"unknown wrapper {wrapper!r}")
        events: list = []
        if ok and inner_ok and target is not None:
            events.append(("Commitments", "Commitment", {"netuid": netuid, "who": target}))
            self.slots[target] = _Slot(block=self.block, fields=list(info.get("fields", [])))
        elif ok and not inner_ok and failure is not None:
            events.append(failure)
        return self._log_extrinsic(signer_ss58, module, function, args, ok, events)

    def finalised_head(self) -> int:
        """The finalised head (the backends give it too: the fixed end of the rewritten check)."""
        return self.block - self.finality_lag

    def finalised_anchor(self) -> tuple:
        """CR6: the finalised head as (number, hash), one reading - as BittensorBackend.finalised_anchor."""
        return check_anchor(read_finalised_head(_FakeBlockSource(self)))

    def require_archive_node(self) -> None:
        """CR3-FIX (3): the same archive probe as BittensorBackend (chain.require_archive_node)."""
        _require_archive_node(_FakeBlockSource(self))

    def note_plaintext(self, encrypted: bytes, plaintext: bytes) -> None:
        """Tell the fake chain what a sealed payload holds, so that reveal() can open it."""
        self.plaintexts[bytes(encrypted)] = bytes(plaintext)

    def reveal(self, drand_round: int) -> int:
        """Open every timelocked field whose round is at or before drand_round.

        Returns the number of payloads opened.
        """
        opened = 0
        for hotkey in list(self.slots):
            slot = self.slots[hotkey]
            remaining: list = []
            for entry in slot.fields:
                kept = True
                for variant, value in _field_items(entry):
                    if variant != "TimelockEncrypted":
                        continue
                    if int(value["reveal_round"]) > drand_round:
                        continue
                    kept = False
                    encrypted = to_bytes(value["encrypted"])
                    plaintext = self.plaintexts.get(encrypted)
                    if plaintext:
                        history = self.revealed_store.setdefault(hotkey, [])
                        history.append(RevealedView(block=self.block, data=plaintext))
                        del history[:-COMMITMENT_REVEALS_KEPT]
                        opened += 1
                    else:
                        remaining.append({"TimelockRevealFailed": dict(value)})
                if kept:
                    remaining.append(entry)
            if remaining:
                slot.fields = remaining
            else:
                del self.slots[hotkey]
        return opened

    # -- ChainBackend: reads --------------------------------------------------

    def genesis_hash(self) -> str:
        return self.genesis

    def current_block(self) -> int:
        return self.block

    def uid_hotkeys(self, netuid: int) -> dict[int, str]:
        self._check_netuid(netuid)
        return dict(self.uids)

    def uid_coldkeys(self, netuid: int) -> dict[int, str]:
        self._check_netuid(netuid)
        return {uid: self.coldkeys.get(uid, "coldkey-of:" + hotkey) for uid, hotkey in self.uids.items()}

    def weights_settings(self, netuid: int) -> WeightsSettings:
        self._check_netuid(netuid)
        return WeightsSettings(
            commit_reveal=self.commit_reveal,
            reveal_period_epochs=self.reveal_period_epochs,
            rate_limit_blocks=self.rate_limit_blocks,
            min_allowed_weights=self.min_allowed_weights,
            max_weight_limit=self.max_weight_limit,
            blocks_until_next_epoch=self.tempo - (self.block % self.tempo),
        )

    def commitment(self, netuid: int, hotkey_ss58: str) -> Optional[CommitmentView]:
        self._check_netuid(netuid)
        slot = self.slots.get(hotkey_ss58)
        if slot is None:
            return None
        return parse_commitment_fields(slot.block, slot.fields)

    def revealed(self, netuid: int, hotkey_ss58: str) -> list[RevealedView]:
        self._check_netuid(netuid)
        return list(self.revealed_store.get(hotkey_ss58, []))

    def commitments_in_range(
        self,
        netuid: int,
        hotkeys: Any,
        first_block: int,
        last_block: Optional[int] = None,
        *,
        max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
        calls: Sequence[str] = (CALL_SET_COMMITMENT,),
        after_hash: Optional[str] = None,
        anchor: Optional[tuple] = None,
    ) -> CommitmentPage:
        """The block reader over this chain's blocks: the same scanner as BittensorBackend."""
        self._check_netuid(netuid)
        return scan_commitments(
            _FakeBlockSource(self),
            netuid,
            hotkeys,
            first_block,
            last_block,
            max_blocks=max_blocks,
            calls=calls,
            after_hash=after_hash,
            proven_specs=self.proven_spec_versions,
            anchor=anchor,
        )

    # -- ChainBackend: weights ------------------------------------------------

    def plan_weights(
        self,
        *,
        netuid: int,
        uids: Sequence[int],
        units: Sequence[int],
        version_key: int,
        signer: Any,
        proxy_for: Optional[str],
    ) -> dict:
        self._check_netuid(netuid)
        origin = proxy_for or signer.ss58_address
        violations: list[str] = []
        if origin not in self.uids.values():
            violations.append(f"NotRegistered: hotkey {origin} has no UID on netuid {netuid}")
        if proxy_for and (signer.ss58_address, WEIGHTS_PROXY_TYPE) not in self.proxies.get(
            proxy_for, set()
        ):
            violations.append("NotProxy: the signer holds no Weights proxy for this hotkey")
        last = self.last_weights_block.get(origin)
        if last is not None and self.block - last < self.rate_limit_blocks:
            violations.append(
                f"RateLimited: weights were set {self.block - last} blocks ago; "
                f"the limit is {self.rate_limit_blocks}"
            )
        chain_uids, chain_values = sdk_normalize(list(uids), [float(unit) for unit in units])
        if len(chain_uids) < self.min_allowed_weights:
            violations.append("InvalidArgument: fewer weights than min_allowed_weights")
        function = (
            "commit_timelocked_mechanism_weights" if self.commit_reveal else "set_mechanism_weights"
        )
        return {
            "op": "set_weights",
            "ok": not violations,
            "violations": violations,
            "signer_address": signer.ss58_address,
            "origin": origin,
            "proxy_type": WEIGHTS_PROXY_TYPE if proxy_for else None,
            # code round 2026-11-30: the call as roa.common.plancall.describe() gives it for a real plan,
            # with the proxy wrapper (account acted for, proxy type) when the call goes through a proxy
            "call": {
                "module": "SubtensorModule",
                "function": function,
                "proxy": {"real": proxy_for, "proxy_type": WEIGHTS_PROXY_TYPE} if proxy_for else None,
                # fix pass 2 (review N1): the arguments, as describe() reads them from a real call
                "args": fake_call_args(function, netuid, chain_uids, chain_values, version_key),
            },
            "commit_reveal": self.commit_reveal,
            "chain_uids": chain_uids,
            "chain_values": chain_values,
            "version_key": int(version_key),
        }

    def send_weights(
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
        plan = self.plan_weights(
            netuid=netuid,
            uids=uids,
            units=units,
            version_key=version_key,
            signer=signer,
            proxy_for=proxy_for,
        )
        # Fix pass 1 (review H2): the fake plans again here, as SDK execute() does; a checked call that is not the
        # call planned now is refused before anything is signed (None = a caller that checked nothing: not compared).
        if checked_call is not None:
            changed = sent_call_problems(checked_call, plan.get("call"))
            if changed:
                raise PlanChangedAtSend(changed)
        if not plan["ok"]:
            raise FakeChainError(plan["violations"][0].split(":")[0], plan["violations"][0])
        signer.sign(b"fake-chain weights extrinsic")  # a key that cannot sign fails here
        self.last_weights_block[plan["origin"]] = self.block
        effective = self.block
        if self.commit_reveal:
            effective = self.block + self.reveal_period_epochs * self.tempo
        record = dict(plan)
        record.update({"block": self.block, "effective_block": effective})
        self.weight_calls.append(record)
        weights_call = {"netuid": int(netuid), "uids": list(plan["chain_uids"]), "values": list(plan["chain_values"])}
        if proxy_for:
            inner = _render_call("SubtensorModule", plan["call"]["function"], weights_call)
            self._log_extrinsic(signer.ss58_address, "Proxy", "proxy",
                                {"real": proxy_for, "force_proxy_type": WEIGHTS_PROXY_TYPE, "call": inner}, True)
        else:
            self._log_extrinsic(signer.ss58_address, "SubtensorModule", plan["call"]["function"], weights_call, True)
        return {"success": True, "block": self.block, "effective_block": effective, "error": None}

    # -- ChainBackend: commitments --------------------------------------------

    def _check_commitment(self, netuid: int, info: dict, signer_address: str) -> int:
        self._check_netuid(netuid)
        if signer_address not in self.uids.values():
            raise FakeChainError("AccountNotAllowedCommit", "the hotkey is not registered here")
        fields = list(info.get("fields", []))
        if len(fields) > MAX_FIELDS:
            raise FakeChainError("TooManyFieldsInCommitmentInfo", f"{len(fields)} fields")
        for entry in fields:
            for variant, _value in _field_items(entry):
                if variant == "TimelockRevealFailed":
                    raise FakeChainError("TimelockRevealFailedNotAllowed")
        space = commitment_space(info)
        epoch = self.block // self.tempo
        used = self.space_used.get((signer_address, epoch), 0)
        if used + space > MAX_SPACE_PER_EPOCH:
            raise FakeChainError("SpaceLimitExceeded", f"{used} + {space} > {MAX_SPACE_PER_EPOCH}")
        return space

    def plan_commitment(self, *, netuid: int, info: dict, signer_address: str) -> dict:
        try:
            space = self._check_commitment(netuid, info, signer_address)
        except FakeChainError as exc:
            return {
                "module": "Commitments",
                "function": "set_commitment",
                "params": {"netuid": netuid, "info": info},
                "signer_address": signer_address,
                "composed": False,
                "ok": False,
                "violations": [str(exc)],
            }
        return {
            "module": "Commitments",
            "function": "set_commitment",
            "params": {"netuid": netuid, "info": info},
            "signer_address": signer_address,
            "composed": True,
            "ok": True,
            "violations": [],
            "space": space,
        }

    def send_commitment(
        self, *, netuid: int, info: dict, signer: Any, permit: WritePermit
    ) -> dict:
        require_permit(permit, ACTION_SET_COMMITMENT, chain_genesis_hash=self.genesis)
        address = signer.ss58_address
        space = self._checked_commitment(netuid, info, address)
        signer.sign(b"fake-chain commitment extrinsic")
        self._write_commitment(netuid, info, address, space)
        return {"success": True, "block": self.block, "error": None}

    def _checked_commitment(self, netuid: int, info: dict, address: str) -> int:
        """_check_commitment; a refusal is kept in the block as a failed extrinsic (a
        dispatch error on the chain), then raised."""
        try:
            return self._check_commitment(netuid, info, address)
        except FakeChainError:
            self._log_extrinsic(address, "Commitments", "set_commitment", {"netuid": int(netuid), "info": info}, False)
            raise

    def _write_commitment(self, netuid: int, info: dict, address: str, space: int) -> int:
        """A checked commitment reaches the chain: space, slot, call record and extrinsic."""
        epoch = self.block // self.tempo
        self.space_used[(address, epoch)] = self.space_used.get((address, epoch), 0) + space
        self.slots[address] = _Slot(block=self.block, fields=list(info.get("fields", [])))
        self.commitment_calls.append({"hotkey": address, "block": self.block, "info": info})
        return self._log_extrinsic(
            address,
            "Commitments",
            "set_commitment",
            {"netuid": int(netuid), "info": info},
            True,
            [("Commitments", "Commitment", {"netuid": int(netuid), "who": address})],
        )

    # -- helpers --------------------------------------------------------------

    def _log_extrinsic(
        self, signer: Optional[str], module: str, function: str, args: dict, ok: bool, events: Optional[list] = None
    ) -> int:
        """Keep one extrinsic in the current block; index 0 of a block is its timestamp inherent.
        events: the (pallet, event, attributes) it applied besides its System event."""
        records = self.extrinsics_log.setdefault(self.block, [])
        if not records:
            records.append({"signer": None, "module": "Timestamp", "function": "set", "args": {"now": self.block},
                            "ok": True, "events": []})
        records.append({"signer": signer, "module": module, "function": function, "args": dict(args), "ok": bool(ok),
                        "events": list(events or [])})
        return len(records) - 1

    def _check_netuid(self, netuid: int) -> None:
        if int(netuid) != self.netuid:
            raise FakeChainError("SubnetNotExists", f"netuid {netuid}")

    def timelocked_in_slot(self, hotkey_ss58: str) -> tuple[TimelockedField, ...]:
        view = self.commitment(self.netuid, hotkey_ss58)
        return view.timelocked if view else ()


def _render_call(module: str, function: str, args: dict) -> dict:
    """One call in the substrate decoder's shape."""
    return {
        "call_module": module,
        "call_function": function,
        "call_args": [{"name": name, "value": value} for name, value in args.items()],
    }


_HASH_MASK = (1 << 200) - 1
_FORK_BIT = 1 << 200


class _FakeBlockSource:
    """FakeChain's blocks in the shapes the substrate decoder gives (plain dicts), so the
    tests run the same scanner (chain.scan_commitments) as BittensorBackend. Fix pass 2: one
    read_block per block (header + body), parent hashes, each block's runtime spec version, and
    the events from which a carried call's outcome is read."""

    def __init__(self, chain: FakeChain) -> None:
        self._chain = chain

    @staticmethod
    def _hash(number: int) -> str:
        return "0x%064x" % number

    @staticmethod
    def _number(block_hash: str) -> int:
        return int(block_hash, 16) & _HASH_MASK

    def finalised_head(self) -> int:
        return self._chain.finalised_head()

    def finalised_head_hash(self) -> Optional[str]:
        return self._hash(self._chain.finalised_head())

    def finalised_head_pair(self) -> tuple:
        """CR6: (number, hash) of the finalised head as one reading (chain.read_finalised_head)."""
        number = self._chain.finalised_head()
        return number, self._hash(number)

    def block_hash(self, number: int) -> Optional[str]:
        if number < 0 or number > self._chain.block or number in self._chain.missing_blocks:
            return None
        if number in self._chain.forked_blocks:
            return "0x%064x" % (number | _FORK_BIT)  # a block of another fork at this height
        return self._hash(number)

    def _records(self, block_hash: str) -> list:
        return self._chain.extrinsics_log.get(self._number(block_hash), [])

    def read_block(self, block_hash: str) -> BlockBody:
        number = self._number(block_hash)
        records = self._records(block_hash)
        return BlockBody(
            number=number,
            parent_hash=self._hash(number - 1) if number > 0 else "0x" + "00" * 32,
            extrinsics=[
                {"address": record["signer"], "call": _render_call(record["module"], record["function"], record["args"])}
                for record in records
            ],
            extrinsic_hashes=[
                "0x" + hashlib.blake2b(
                    json.dumps([number, index, record], sort_keys=True, default=str).encode("utf-8"), digest_size=32
                ).hexdigest()
                for index, record in enumerate(records)
            ],
        )

    def _state_kept(self, block_hash: str) -> None:
        """CR3-FIX (3): a pruning node no longer has the state of an old block."""
        keep = self._chain.pruning_keep
        if keep is not None and self._number(block_hash) < self._chain.block - keep:
            raise RuntimeError("State already discarded for this block (pruning node)")

    def events(self, block_hash: str) -> list:
        self._state_kept(block_hash)
        out: list = []
        for index, record in enumerate(self._records(block_hash)):
            for module, name, attributes in record.get("events", ()):
                out.append({"extrinsic_idx": index, "event": {"module_id": module, "event_id": name, "attributes": attributes}})
            out.append(
                {
                    "extrinsic_idx": index,
                    "event": {"module_id": "System", "event_id": "ExtrinsicSuccess" if record["ok"] else "ExtrinsicFailed"},
                }
            )
        return out

    def spec_version(self, block_hash: str) -> int:
        self._state_kept(block_hash)
        return self._chain.spec_at(self._number(block_hash))
