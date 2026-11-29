"""The chain, as far as the ROA core needs it.

ROA code never talks to the SDK directly. It talks to a ChainBackend:

- BittensorBackend (below) is the thin wrapper over the installed SDK
  (bittensor 11.3.2). It always passes the network explicitly, and it never uses
  the SDK's helper functions that open their own connection with default
  arguments (the set_weights helper defaults to mainnet).
- FakeChain (roa.common.fakechain) is an in-memory chain for unit tests.

SDK calls used here, each read in the installed package source on 2026-11-12:

- bt.Subtensor(network_or_ws_url)                    blocking client, connects lazily
- client.block, client.block_info(0).hash            head block number; genesis hash
- client.neurons.neurons(netuid)                     list of Neuron(uid, hotkey, coldkey, ...)
- client.subnets.commit_reveal_enabled(netuid)
- client.hyperparameters.reveal_period / weights_rate_limit /
  min_allowed_weights / max_weight_limit (netuid)
- client.epochs.blocks_until_next_epoch(netuid)
- client.identity.commitment(netuid, hotkey)         Commitment(block, deposit, data, fields)
- client.identity.revealed_commitment(netuid, hotkey) raw list of (data, reveal_block)
- bt.SetWeights(netuid=, uids=, weights=, version_key=) with
  client.plan(...) / client.execute(..., proxy_for=, proxy_type="Weights", policy=)
- bt.calls.Commitments.set_commitment(netuid=, info=) with client.compose(call)
  and client.submit_call(call, signer, signer="hotkey", policy=Policy(allow_raw_calls=True))

Block reader (R5-05/R7-04; added 2026-11-15):
BittensorBackend.commitments_in_range() returns EVERY successful commitment call of a
hotkey on one subnet in a block range, read from the extrinsics of FINALISED blocks, each
with its block number and extrinsic index. bittensor 11.3.2's Subtensor exposes NO substrate
interface (proven 2026-11-15), so the backend opens its own SubstrateInterface
(async_substrate_interface) on the same explicit endpoint (block_source()), and sends
chain_getFinalizedHead, chain_getHeader, chain_getBlockHash and state_getRuntimeVersion with
substrate.rpc_request, get_block once per block and get_events for a block that holds a target
call. PROVEN for direct set_commitment calls (CR3-FIX (13)): the marked-ballot proof on the
private ARCHIVE chain (127.0.0.1:19945, 2026-11-15) passed 54/54 through this normal repo path.
NOT proven: wrapped/carried calls and their event names at spec 490 (CR2-03, OPEN: the operator
proves it on chain). The first private-chain proof's slot reader commitment() returned 1 of 6
commitments, because the slot holds only the LAST write.
So commitment() is kept for "latest" displays and head/oath lookups only, and nothing that
counts or audits a count reads it.

Fix pass 2 of the block reader (2026-11-15, #6604/#6616; review CR-02..CR-10, review CR-03..CR-12;
the carried-call part is NOT proven on a chain - CR2-03 OPEN): a target call carried by any other call (proxy, batch, multisig,
derived account, sudo, scheduler - any pallet) is listed for every signer and matched by
block, with the carried call's own outcome read from the block's events (the Commitments
pallet's write events name the slot written); a missing or unreadable netuid, an unknown
Commitments call, a runtime spec version outside PROVEN_SPEC_VERSIONS and an unsigned target
call stop the read, never a silent skip; each block's parent hash must be the hash of the block
read before it (across pages too), and a page that ends at the finalised head must end on that
head's hash; each block body is fetched once (get_block, with its header): the raw block is no
longer fetched a second time.

Status: the pure helpers in this file are unit-tested. Two things were proven
read-only on mainnet on 2026-11-12T17:39:52Z (wss://entrypoint-finney.opentensor.ai:443,
block 9,491,787; nothing signed, nothing sent): client.block_info(0).hash returns the
genesis hash, and a commitment with one TimelockEncrypted field and one Sha256 field,
built by the two helpers below, is encoded by client.compose(). The rest of
BittensorBackend (plan, execute, submit) has NOT been run against any chain [A];
the dry-run scripts on the local chain (Ring 1) are its test.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Optional, Protocol, Sequence, runtime_checkable

from .config import WEIGHTS_PROXY_TYPE, Settings
from .errors import ChainUnavailable, RoaError
from .guard import WritePermit, require_permit

ACTION_SET_WEIGHTS = "set_weights"
ACTION_SET_COMMITMENT = "set_commitment"

#: The calls the block reader returns: our name -> (pallet, call) as the chain metadata names them.
CALL_SET_COMMITMENT = "set_commitment"
CALL_COMMIT_WEIGHTS = "commit_weights"
READER_CALLS = {
    CALL_SET_COMMITMENT: ("Commitments", "set_commitment"),
    CALL_COMMIT_WEIGHTS: ("SubtensorModule", "commit_weights"),
}
#: Pallets the first reader searched for carried calls. Fix pass 2 (review CR-03, review CR-06): the
#: reader now searches EVERY extrinsic that is not a target call, whatever its pallet, so this
#: set is informational only (the usual carriers). A carried target call is listed in
#: CommitmentPage.wrapped, never returned as a commitment.
WRAPPER_PALLETS = frozenset({"Proxy", "Utility", "Multisig", "Sudo"})
#: Calls of the Commitments pallet the reader knows [confirm against the metadata of every proven
#: spec version]. Any other Commitments call, direct or carried, stops the read (fix pass 2).
KNOWN_COMMITMENTS_CALLS = frozenset({"set_commitment", "set_rate_limit", "set_max_space"})
#: The Commitments pallet's own events for a slot write, as (pallet, event); their 'who' names the
#: account whose slot was written [confirm the names and fields on the proven spec].
COMMITMENT_EVENTS = frozenset({("Commitments", "Commitment"), ("Commitments", "TimelockCommitment")})
#: Events that show a carried call failed although its carrier succeeded.
CARRIED_FAILURE_EVENTS = frozenset({("Utility", "BatchInterrupted"), ("Utility", "ItemFailed")})
#: Events whose dispatch result (Ok / Err) is the outcome of the carried call.
CARRIED_RESULT_EVENTS = frozenset(
    {("Proxy", "ProxyExecuted"), ("Multisig", "MultisigExecuted"), ("Sudo", "Sudid"), ("Sudo", "SudoAsDone"),
     ("Utility", "DispatchedAs")}
)
#: Runtime spec versions the reader is proven on (fix pass 2, review CR-04). 490: the private-chain
#: ballot proof ran at mainnet spec 490 (exact mode, kept as the historical record). 497: the full
#: 54-check marked proof ran on a private archive-mode chain on the official v497 runtime (same code
#: hash as mainnet), and a range read across that chain's 490 -> 497 upgrade read both versions,
#: 26 Nov 2026. A block at any version outside this set stops the read; a version is added only
#: after that proof has been rerun at it [A].
PROVEN_SPEC_VERSIONS = frozenset({490, 497})
#: Blocks one reader call reads when the caller gives no number, and the most it may read.
DEFAULT_BLOCKS_PER_CALL = 500
MAX_BLOCKS_PER_CALL = 2000

#: Limits of the Commitments pallet, from the chain source (pallets/commitments).
COMMITMENT_MIN_SPACE = 100
COMMITMENT_MAX_TIMELOCK_BYTES = 1024
COMMITMENT_REVEALS_KEPT = 10


@dataclass(frozen=True)
class WeightsSettings:
    """What the chain says about weight setting on one subnet, read at one moment."""

    commit_reveal: bool
    reveal_period_epochs: int
    rate_limit_blocks: int
    min_allowed_weights: int
    max_weight_limit: int
    blocks_until_next_epoch: Optional[int]


@dataclass(frozen=True)
class TimelockedField:
    encrypted: bytes
    reveal_round: int


@dataclass(frozen=True)
class CommitmentView:
    """One hotkey's commitment slot."""

    block: int
    sha256: tuple[str, ...]
    timelocked: tuple[TimelockedField, ...]
    failed_rounds: tuple[int, ...]
    other_fields: int


@dataclass(frozen=True)
class RevealedView:
    """One payload the chain opened: the reveal block and the plaintext bytes as stored."""

    block: int
    data: bytes


@runtime_checkable
class ChainBackend(Protocol):
    """Reads and writes the ROA core needs. Writes need a WritePermit."""

    def genesis_hash(self) -> str: ...

    def current_block(self) -> int: ...

    def uid_hotkeys(self, netuid: int) -> dict[int, str]: ...

    def uid_coldkeys(self, netuid: int) -> dict[int, str]: ...

    def weights_settings(self, netuid: int) -> WeightsSettings: ...

    def commitment(self, netuid: int, hotkey_ss58: str) -> Optional[CommitmentView]:
        """The SLOT: the hotkey's LAST write only. For "latest" displays and head/oath
        lookups; never for a count or an audit (use commitments_in_range)."""
        ...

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
    ) -> "CommitmentPage":
        """Every successful commitment in finalised blocks (scan_commitments). after_hash: the
        hash of block first_block - 1 as read by the page before (parent-hash continuity).
        CR7 (review CR6-09): anchor, an explicit finalised (number, hash) (check_anchor), is part of the
        contract, so every backend takes it (read_all_commitments passes it when given).
        The backends also give finalised_head() (not part of this protocol, so that other
        implementations keep passing isinstance)."""
        ...

    def revealed(self, netuid: int, hotkey_ss58: str) -> list[RevealedView]: ...

    def plan_weights(
        self,
        *,
        netuid: int,
        uids: Sequence[int],
        units: Sequence[int],
        version_key: int,
        signer: Any,
        proxy_for: Optional[str],
    ) -> dict: ...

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
    ) -> dict: ...

    def plan_commitment(self, *, netuid: int, info: dict, signer_address: str) -> dict: ...

    def send_commitment(
        self, *, netuid: int, info: dict, signer: Any, permit: WritePermit
    ) -> dict: ...


# ----------------------------------------------------------------------------
# Pure helpers: decoded chain values -> our views
# ----------------------------------------------------------------------------


def to_bytes(value: Any) -> bytes:
    """Bytes from the shapes the SDK hands over: bytes, '0x' hex, a list of ints, or text."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        if value.startswith("0x"):
            return bytes.fromhex(value[2:])
        return value.encode("utf-8")
    if isinstance(value, (list, tuple)):
        return bytes(int(item) for item in value)
    raise TypeError(f"cannot read bytes from {type(value).__name__}")


def _field_items(entry: Any) -> list[tuple[str, Any]]:
    """(variant, payload) pairs of one decoded commitment field.

    Unit variants arrive as a string, variants with a payload as a one-key dict
    (the same shapes the SDK's own decoder handles, metagraph._field_items).
    """
    if isinstance(entry, str) and entry:
        return [(entry, None)]
    if isinstance(entry, dict):
        return list(entry.items())
    return []


def parse_commitment_fields(block: int, fields: Sequence[Any]) -> CommitmentView:
    """Sort the decoded fields of one commitment into the parts ROA uses."""
    sha256: list[str] = []
    timelocked: list[TimelockedField] = []
    failed: list[int] = []
    other = 0
    for entry in fields or []:
        for variant, value in _field_items(entry):
            if variant == "Sha256":
                sha256.append(to_bytes(value).hex())
            elif variant == "TimelockEncrypted" and isinstance(value, dict):
                timelocked.append(
                    TimelockedField(
                        encrypted=to_bytes(value["encrypted"]),
                        reveal_round=int(value["reveal_round"]),
                    )
                )
            elif variant == "TimelockRevealFailed" and isinstance(value, dict):
                failed.append(int(value["reveal_round"]))
            else:
                other += 1
    return CommitmentView(
        block=int(block),
        sha256=tuple(sha256),
        timelocked=tuple(timelocked),
        failed_rounds=tuple(failed),
        other_fields=other,
    )


def parse_revealed(entries: Any) -> list[RevealedView]:
    """Decode the raw list of (data, reveal_block) pairs, oldest first."""
    out: list[RevealedView] = []
    for entry in entries or []:
        data, reveal_block = entry
        out.append(RevealedView(block=int(reveal_block), data=to_bytes(data)))
    out.sort(key=lambda item: item.block)
    return out


def commitment_space(info: dict) -> int:
    """Bytes a commitment counts against the hotkey's space limit (chain source:
    sum of the field lengths, and at least 100)."""
    total = 0
    for entry in info.get("fields", []):
        for variant, value in _field_items(entry):
            if variant in ("Sha256", "BlakeTwo256", "Keccak256", "ShaThree256"):
                total += 32
            elif variant in ("TimelockEncrypted", "TimelockRevealFailed") and isinstance(value, dict):
                total += len(to_bytes(value["encrypted"]))
            elif variant.startswith("Raw") or variant == "BigRaw":
                total += len(to_bytes(value))
    return max(total, COMMITMENT_MIN_SPACE)


def sha256_field(digest_hex: str) -> dict:
    """One Sha256 commitment field. The shape was proven by the SDK research seat (compose-only)."""
    text = digest_hex[2:] if digest_hex.startswith("0x") else digest_hex
    if len(text) != 64:
        raise ValueError("a Sha256 field holds 32 bytes")
    bytes.fromhex(text)
    return {"Sha256": "0x" + text.lower()}


def timelocked_field(encrypted: bytes, reveal_round: int) -> dict:
    """One TimelockEncrypted commitment field.

    The field names come from the chain source (types.rs: encrypted, reveal_round).
    The SDK's composer accepts this form: proven by compose-only on mainnet,
    2026-11-12 (variant byte 0x86, compact length, the bytes, the round as u64).
    """
    if len(encrypted) > COMMITMENT_MAX_TIMELOCK_BYTES:
        raise ValueError("timelocked payload is larger than the chain's limit of 1024 bytes")
    if int(reveal_round) <= 0:
        raise ValueError("reveal_round must be positive")
    return {
        "TimelockEncrypted": {
            "encrypted": "0x" + bytes(encrypted).hex(),
            "reveal_round": int(reveal_round),
        }
    }


# ----------------------------------------------------------------------------
# The block reader (R5-05/R7-04): every commitment, from finalised blocks
# ----------------------------------------------------------------------------


class BlockReadError(RoaError):
    """The block reader could not read what it needs. Never skipped: the caller stops.

    'block' is the block number concerned, when there is one."""

    def __init__(self, message: str, block: Optional[int] = None) -> None:
        super().__init__(message)
        self.block = block


class MissingBlockError(BlockReadError):
    """A block inside the range is not available from the node (pruned, or not imported)."""


class BlockNotFinalisedError(BlockReadError):
    """The range reaches past the finalised head: ask again once it is finalised."""


class PruningNodeError(MissingBlockError):
    """CR3-FIX (3): the node is not an archive node (it cannot give the state of an old block).
    Every count and every audit of a count refuses such a node before it reads a ballot."""


# CR3-FIX (3): the block whose state an archive node must still give. A pruning node keeps only
# the state of recent blocks (about 256 by default), so the runtime version of block 1 - read
# from that block's state - is the probe. [to be proven on chain: one archive node answers it,
# one pruning node refuses it.]
ARCHIVE_PROBE_BLOCK = 1

# CR5 (review CR4-03, review CR4-02, review CR4-02): a range that ends below the finalised head is tied
# to the finalised chain BY HASH: the reader walks parent hashes from the finalised head (re-read after
# the range) down to the block after the range end. The walk is bounded: a range that ends more than
# MAX_ANCHOR_WALK blocks below the finalised head is refused unless the caller gives an explicit
# finalised anchor (number, hash) at most MAX_ANCHOR_WALK blocks above the end. 14,400 blocks is about
# two days at 12 s a block: a count or an audit run within two days of the window's close needs no
# anchor. Each step is one header read (SubstrateBlockSource.parent_of) when the source gives one.
MAX_ANCHOR_WALK = 14_400


def check_anchor(anchor: Any) -> Optional[tuple]:
    """CR6 (review CR5-02/CR5-06, review CR5-01/CR5-04): the shape of an explicit finalised anchor,
    checked AT ENTRY of every public read, count, audit and Oath check, before anything is read.

    None (no anchor), or (block number, block hash): a whole number zero or more and a 32-byte hash in
    hex ('0x' optional). Returns (number, '0x' + lower-case hex). Anything else is a ValueError, so a
    malformed anchor is never carried through a whole range read and found only at its last page.

    Where an anchor comes from (runbook rule): a finalised (number, hash) the caller RECORDED EARLIER
    (for example backend.finalised_anchor() read when the window closed, kept with the Clerk's record),
    never a hash asked from the same node at audit time. The reader also checks it against the node
    (the node's hash at that number must be the anchor's hash), so a mistyped or forked anchor stops
    the read with a clear refusal.

    CR7 (review CR6-03, review CR6-04, review CR6-01): the RANGE of a usable anchor is fixed by the range it
    ties: when the range ends below the finalised head, the anchor's number must be at least end + 1 and at
    most end + MAX_ANCHOR_WALK. Both bounds are checked by scan_commitments at entry, before any block is
    read. So record the anchor once the head has PASSED the end of the range it will tie (for an Oath:
    signed block + window_after; registry.oath.OathCheck.recheck_anchor gives one), never earlier.
    When the range ends AT the finalised head the anchor is not needed: it is still checked against the
    node (at or below the head, the node's hash), then not used."""
    if anchor is None:
        return None
    if isinstance(anchor, (str, bytes, bytearray)):
        raise ValueError("anchor is a (block number, block hash) pair, not one string")
    try:
        top, top_hash = anchor
    except (TypeError, ValueError):
        raise ValueError("anchor is a (block number, block hash) pair") from None
    if isinstance(top, bool) or not isinstance(top, int) or top < 0:
        raise ValueError("anchor is a (block number, block hash) pair: the number is a whole number, zero or more")
    if not isinstance(top_hash, str) or not top_hash:
        raise ValueError("anchor is a (block number, block hash) pair: the hash is 32 bytes in hex")
    try:
        text = _hash_hex(top_hash)
    except (ValueError, TypeError):
        raise ValueError("anchor is a (block number, block hash) pair: the hash is 32 bytes in hex") from None
    return top, "0x" + text


def _hash_equal(left: Any, right: Any) -> bool:
    """Two 32-byte hashes in any of the shapes decoders give; False when either is unreadable."""
    try:
        return left is not None and right is not None and _hash_hex(left) == _hash_hex(right)
    except (ValueError, TypeError):
        return False


def read_finalised_head(source: Any) -> tuple:
    """CR6 (review CR5-05, review CR5-05): the finalised head as ONE reading, (number, hash or None).

    A source with finalised_head_pair() gives both from one header: the hash first, then the number
    from THAT hash's header (SubstrateBlockSource), so finality moving on between two calls can never
    pair a number with another block's hash. Any other source must keep the BlockSource contract
    (finalised_head_hash() = the hash of the head its last finalised_head() returned, kept from that
    call); the two calls below are then one reading. Every failure is a BlockReadError."""
    pair = getattr(source, "finalised_head_pair", None)
    try:
        if callable(pair):
            got = pair()
            try:
                number, head_hash = got
            except (TypeError, ValueError):
                raise BlockReadError("the finalised head gives no readable (number, hash)") from None
        else:
            number = source.finalised_head()
            head_hash = source.finalised_head_hash()
    except BlockReadError:
        raise
    except Exception as exc:
        raise BlockReadError(f"the finalised head could not be read: {type(exc).__name__}: {exc}") from exc
    value = _as_int(number)
    if value is None:
        raise BlockReadError("the finalised head gives no readable block number")
    if head_hash is None or (isinstance(head_hash, (str, bytes, bytearray)) and not head_hash):
        return value, None
    # CR7 (review CR6-04, review CR6-09): one shape for the head hash - "0x" + lower-case hex - whatever the
    # source gives (hex text, bare hex, bytes, a scale object); a value that is not a 32-byte hash is refused
    # here, never turned into text such as "b'...'" and refused later as a false mismatch.
    try:
        return value, "0x" + _hash_hex(head_hash)
    except (ValueError, TypeError):
        raise BlockReadError(f"the finalised head (block {value}) gives a hash that is not 32 bytes") from None


def _verify_anchor(source: Any, anchor: tuple, head: int, end: int) -> None:
    """CR6 (review CR5-06, review CR5-04): an explicit anchor must be at or below the finalised head, and
    the node's hash at the anchor's number must be the anchor's hash (one cheap read). Fails closed."""
    top, top_hash = anchor
    if top > head:
        raise BlockReadError(
            f"the finalised anchor {top} is above the node's finalised head {head}: an anchor is a finalised block", end
        )
    node_hash = _source_call(top, "the anchor's block hash", source.block_hash, top, missing=True)
    if not node_hash:
        raise MissingBlockError(
            f"block {top} (the finalised anchor) is missing on the node: read this range from an archive node", top
        )
    if not _hash_equal(node_hash, top_hash):
        raise BlockReadError(
            f"block {top}: the anchor hash given is not the node's hash at that number (a mistyped anchor, a fork, "
            "or another chain): the anchor is refused; use a finalised (number, hash) recorded earlier",
            end,
        )


def require_archive_node(source: BlockSource) -> None:
    """CR3-FIX (3): refuse a pruning node, clearly, before any count: the block hash and the
    runtime version (state) of ARCHIVE_PROBE_BLOCK must both be readable. Fails closed: any error,
    or no answer, is a PruningNodeError."""
    number = ARCHIVE_PROBE_BLOCK
    reason = ""
    try:
        block_hash = source.block_hash(number)
        if not block_hash:
            reason = "the node gives no hash for it"
        elif _as_int(source.spec_version(block_hash)) is None:
            reason = "the node gives no runtime version for it"
    except Exception as exc:  # the node refused the old state: that is what a pruning node does
        reason = f"{type(exc).__name__}: {exc}"
    if reason:
        raise PruningNodeError(
            f"the node is not an archive node: the state of block {number} cannot be read ({reason}). "
            "Counting and auditing refuse a pruning node: use an archive node",
            number,
        )


@dataclass(frozen=True)
class ChainCommitment:
    """One successful commitment extrinsic, as the block reader found it."""

    block: int
    extrinsic_index: int
    hotkey: str
    netuid: int
    #: CALL_SET_COMMITMENT or CALL_COMMIT_WEIGHTS.
    call: str
    #: set_commitment: the fields as parse_commitment_fields sorts them (view.block == block).
    view: Optional[CommitmentView] = None
    #: commit_weights: the weights commit hash, lower-case hex without 0x.
    commit_hash: Optional[str] = None
    #: blake2-256 of the raw extrinsic ("0x" hex), when the node gave the raw block.
    extrinsic_hash: Optional[str] = None

    @property
    def position(self) -> tuple:
        """(block, extrinsic index): the chain's own order, unique per extrinsic."""
        return (self.block, self.extrinsic_index)

    @property
    def sha256(self) -> tuple:
        return self.view.sha256 if self.view is not None else ()


@dataclass(frozen=True)
class WrappedCommitment:
    """A target call for this subnet carried inside another call (proxy, batch, multisig,
    derived account, sudo, scheduler, or any other pallet). Listed so that it is never lost
    without a trace; never returned as a commitment (a ballot is a direct call signed by the
    hotkey, and that rule is published with the audit procedure).

    Fix pass 2 (review CR-02/CR-03/CR-04, review CR-06/CR-07): every carried target call for the
    subnet is listed, whoever signed it (no key filter: a multisig, derived or sudo-as account
    matches neither the signer nor 'real'). Its outcome comes from the block's events:
    outer_success is the carrier's System event; inner_success is True when the Commitments
    pallet's own write event at this extrinsic names a slot of this subnet, False when the
    carrier failed or an event shows the carried call failed, None when the events do not say.
    written: the accounts those Commitments events name (the slots actually written)."""

    block: int
    extrinsic_index: int
    signer: Optional[str]
    #: The 'real' argument of the closest proxy call around the target call, if any.
    real: Optional[str]
    #: The outermost carrier, "Pallet.call".
    wrapper: str
    inner_call: str
    outer_success: bool
    inner_success: Optional[bool] = None
    written: tuple = ()

    @property
    def wrote(self) -> bool:
        """Known to have written a slot (the Commitments pallet's own event says so)."""
        return self.outer_success and self.inner_success is True

    @property
    def may_have_written(self) -> bool:
        """Not known to have failed: the carrier succeeded and no event shows a failure."""
        return self.outer_success and self.inner_success is not False


@dataclass(frozen=True)
class CommitmentPage:
    """What one reader call read: the blocks first_block..last_scanned."""

    #: ChainCommitment, in (block, extrinsic index) order.
    entries: tuple
    #: WrappedCommitment, in (block, extrinsic index) order.
    wrapped: tuple
    first_block: int
    last_scanned: int
    #: The end of the range asked for (the finalised head when the caller gave none).
    range_last: int
    #: Where to resume (the first block not read yet); None when the range is complete.
    next_block: Optional[int]
    finalised_head: int
    #: Fix pass 2 (review CR-09): the hash of block last_scanned. The next page is asked with it as
    #: after_hash, so the parent-hash continuity check runs across pages too.
    last_hash: Optional[str] = None
    #: Fix pass 2 (review CR-04): the runtime spec versions of the blocks read (each one proven).
    spec_versions: tuple = ()
    #: CR7 (review CR6-08): the finalised (number, hash) the range end was tied to (_anchor_end: the anchor
    #: given, else the re-read finalised head), in check_anchor's shape; None when the range ends at the
    #: finalised head (nothing to tie). A count keeps it with its record, so a later audit can pass it as
    #: 'anchor' (it is then checked against the auditor's own node).
    anchor: Optional[tuple] = None

    @property
    def complete(self) -> bool:
        return self.next_block is None


@dataclass(frozen=True)
class BlockBody:
    """One block as the node gave it, fetched ONCE (fix pass 2, review CR-10): the number and parent
    hash from its header, the decoded extrinsics, and their hashes when the decoder gives them
    (informational; None when it does not)."""

    number: Optional[int]
    parent_hash: Optional[str]
    extrinsics: list
    extrinsic_hashes: Optional[list] = None


@runtime_checkable
class BlockSource(Protocol):
    """Raw access to blocks: decoded extrinsics and events as plain dicts. Fix pass 2: each block
    body is fetched once, with its header (read_block)."""

    def finalised_head(self) -> int: ...

    def finalised_head_hash(self) -> Optional[str]:
        """The hash of the head that the last finalised_head() call returned.

        CR6 (review CR5-05) - the CONTRACT: this is the hash OF THE HEAD THAT THIS SOURCE'S LAST
        finalised_head() CALL RETURNED, kept from that call; never a fresh read of the node's
        finalised head (a fresh read could name a newer head and pair a number with another block's
        hash). A source that cannot keep it gives finalised_head_pair() instead (see
        read_finalised_head): one reading, the hash first and the number from that hash's header
        (SubstrateBlockSource). The reader always goes through read_finalised_head."""
        ...

    def block_hash(self, number: int) -> Optional[str]: ...

    def read_block(self, block_hash: str) -> BlockBody: ...

    def events(self, block_hash: str) -> list: ...

    def spec_version(self, block_hash: str) -> int: ...


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def ss58_encode(public_key: bytes, prefix: int = 42) -> str:
    """The SS58 address of a 32-byte public key (one-byte prefix, 2-byte blake2b checksum)."""
    data = bytes([prefix]) + bytes(public_key)
    raw = data + hashlib.blake2b(b"SS58PRE" + data, digest_size=64).digest()[:2]
    number = int.from_bytes(raw, "big")
    out = ""
    while number:
        number, rest = divmod(number, 58)
        out = _B58[rest] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def _plain(obj: Any) -> Any:
    """The decoded value of an SDK scale object (its .value), or the object itself."""
    if isinstance(obj, (dict, list, tuple, str, bytes, bytearray, int)) or obj is None:
        return obj
    return getattr(obj, "value", obj)


def _as_int(value: Any) -> Optional[int]:
    value = _plain(value)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 16) if value.startswith("0x") else int(value)
        except ValueError:
            return None
    return None


def normalise_address(address: Any) -> Optional[str]:
    """The signer of a decoded extrinsic as an SS58 address (None when unsigned).

    Decoders give an SS58 string, a '0x' 32-byte public key, 32 bytes or ints, or a
    one-key dict such as {"Id": ...} (MultiAddress)."""
    address = _plain(address)
    if address is None:
        return None
    if isinstance(address, dict):
        if len(address) != 1:
            raise BlockReadError(f"cannot read a signer from a dict with keys {sorted(map(str, address))}")
        return normalise_address(next(iter(address.values())))
    # CR3-FIX (10): a malformed key (non-hex '0x' text, a byte value above 255, a non-number item)
    # is a BlockReadError like every other unreadable signer, never a raw ValueError or TypeError.
    try:
        if isinstance(address, (bytes, bytearray)) and len(address) == 32:
            return ss58_encode(bytes(address))
        if isinstance(address, (list, tuple)) and len(address) == 32:
            return ss58_encode(bytes(int(item) for item in address))
        if isinstance(address, str):
            if address.startswith("0x") and len(address) == 66:
                return ss58_encode(bytes.fromhex(address[2:]))
            return address
    except (ValueError, TypeError) as exc:
        raise BlockReadError(f"cannot read a signer: {type(exc).__name__}: {exc}") from exc
    raise BlockReadError(f"cannot read a signer from {type(address).__name__}")


def call_parts(call: Any) -> tuple:
    """(pallet, call, args by name) of one decoded call; (None, None, {}) when it is not one."""
    call = _plain(call)
    if not isinstance(call, dict):
        return None, None, {}
    raw_args = call.get("call_args", [])
    if isinstance(raw_args, dict):
        args = {name: _plain(value) for name, value in raw_args.items()}
    else:
        args = {}
        for item in raw_args or []:
            if isinstance(item, dict) and "name" in item:
                args[item["name"]] = _plain(item.get("value"))
    return call.get("call_module"), call.get("call_function"), args


def decode_extrinsic(extrinsic: Any, block: int, index: int) -> tuple:
    """(signer, pallet, call, args) of one decoded extrinsic.

    An extrinsic that cannot be read is an error, never skipped: it could be a commitment."""
    value = _plain(extrinsic)
    if not isinstance(value, dict) or not isinstance(_plain(value.get("call")), dict):
        raise BlockReadError(f"block {block}: extrinsic {index} could not be decoded", block)
    module, function, args = call_parts(value.get("call"))
    if not module or not function:
        raise BlockReadError(f"block {block}: extrinsic {index} names no pallet or call", block)
    try:
        signer = normalise_address(value.get("address"))
    except BlockReadError as exc:
        raise BlockReadError(f"block {block}: extrinsic {index}: {exc}", block) from exc
    return signer, module, function, args


def extrinsic_outcomes(events: Any, block: int) -> dict:
    """extrinsic index -> True (System.ExtrinsicSuccess) or False (System.ExtrinsicFailed)."""
    outcomes: dict = {}
    for raw in events or []:
        event = _plain(raw)
        if not isinstance(event, dict):
            continue
        index = event.get("extrinsic_idx")
        if index is None:
            phase = _plain(event.get("phase"))
            if isinstance(phase, dict) and "ApplyExtrinsic" in phase:
                index = phase["ApplyExtrinsic"]
        if index is None:
            continue
        inner = _plain(event.get("event"))
        inner = inner if isinstance(inner, dict) else event
        module, name = inner.get("module_id"), inner.get("event_id")
        if module != "System" or name not in ("ExtrinsicSuccess", "ExtrinsicFailed"):
            continue
        ok = name == "ExtrinsicSuccess"
        index = _event_index(index, block)
        if outcomes.get(index, ok) != ok:
            raise BlockReadError(f"block {block}: extrinsic {index} has both a success and a failure event", block)
        outcomes[index] = ok
    return outcomes


def _hash_hex(value: Any) -> str:
    """A 32-byte hash as decoders give it ('0x' hex, bare hex, bytes, ints) -> lower-case hex.
    Fix pass 2 (review CR-12): a value that is not exactly 32 bytes is a ValueError."""
    value = _plain(value)
    if isinstance(value, (list, tuple)) and len(value) == 1 and isinstance(value[0], (list, tuple, bytes, bytearray, str)):
        return _hash_hex(value[0])
    if isinstance(value, str):
        text = value[2:] if value.startswith("0x") else value
        bytes.fromhex(text)  # ValueError for anything that is not hex
        text = text.lower()
    else:
        text = to_bytes(value).hex()
    if len(text) != 64:
        raise ValueError(f"a hash is 32 bytes, not {len(text) // 2}")
    return text


def flatten_fields(fields: Any) -> list:
    """The field entries of a decoded CommitmentInfo, flat (decoders may nest the bounded
    vector in one or more lists or tuples)."""
    fields = _plain(fields)
    if not isinstance(fields, (list, tuple)):
        raise BlockReadError(f"commitment fields are a list, not {type(fields).__name__}")
    out: list = []
    for entry in fields:
        entry = _plain(entry)
        if isinstance(entry, (list, tuple)):
            out.extend(flatten_fields(entry))
        else:
            out.append(entry)
    return out


def view_from_call_info(block: int, info: Any) -> CommitmentView:
    """The fields of one decoded set_commitment call, as a CommitmentView at that block.

    Fix pass 2 (review CR-03, review CR-05): every field must be a variant name or a one-key variant
    dict; any other shape is an error, never a field that silently disappears (a ballot is exactly
    the marker and one hash, so a lost field could make another write look like a ballot)."""
    info = _plain(info)
    if not isinstance(info, dict):
        raise BlockReadError(f"block {block}: a set_commitment call carries no readable info", block)
    try:
        entries = []
        for entry in flatten_fields(info.get("fields")):
            if not ((isinstance(entry, str) and entry) or (isinstance(entry, dict) and len(entry) == 1)):
                raise BlockReadError(f"a commitment field has an unknown shape ({type(entry).__name__})")
            if isinstance(entry, dict) and "Sha256" in entry:
                entry = {"Sha256": "0x" + _hash_hex(entry["Sha256"])}
            elif isinstance(entry, dict) and "TimelockEncrypted" in entry and not isinstance(
                _plain(entry["TimelockEncrypted"]), dict
            ):
                raise BlockReadError("a TimelockEncrypted field carries no encrypted bytes and round")
            entries.append(entry)
        return parse_commitment_fields(block, entries)
    except BlockReadError as exc:
        raise BlockReadError(f"block {block}: {exc}", block) from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise BlockReadError(f"block {block}: commitment fields could not be read: {type(exc).__name__}: {exc}", block) from exc


def _inner_calls(value: Any, real: Any = None):
    """(call, real) for every decoded call nested anywhere inside a value (the calls a carrier
    holds). 'real' is the raw 'real' argument of the closest enclosing call that has one (a
    proxy call), else the one given."""
    value = _plain(value)
    if isinstance(value, dict):
        if "call_module" in value and "call_function" in value:
            yield value, real
            args = call_parts(value)[2]
            inner_real = args.get("real") if args.get("real") is not None else real
            for item in args.values():
                yield from _inner_calls(item, inner_real)
        else:
            for item in value.values():
                yield from _inner_calls(item, real)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _inner_calls(item, real)


def _hotkey_filter(hotkeys: Any) -> Optional[frozenset]:
    if hotkeys is None:
        return None
    if isinstance(hotkeys, str):
        return frozenset({hotkeys})
    keys = frozenset(hotkeys)
    if not keys:
        # fix pass 2 (review CR-11): an empty collection would silently read nothing
        raise ValueError("hotkeys is None (every signer), one address, or at least one address")
    return keys


def _check_known_call(module: Any, function: Any, number: int, index: int) -> None:
    """Fix pass 2 (review CR-04): a Commitments call the reader does not know stops the read, so a
    renamed call never makes the reader silently see nothing."""
    if module == "Commitments" and function not in KNOWN_COMMITMENTS_CALLS:
        raise BlockReadError(
            f"block {number}: extrinsic {index}: unknown call Commitments.{function} (renamed call metadata?): "
            "the reader stops; prove the reader on the private chain at this runtime first",
            number,
        )


def _target_netuid(args: dict, number: int, index: int, name: str) -> int:
    """The netuid of a target call. Fix pass 2 (review CR-07, review CR-03): a missing or unreadable
    netuid stops the read; it is never skipped as 'another subnet'."""
    if "netuid" not in args:
        raise BlockReadError(
            f"block {number}: extrinsic {index}: a {name} call carries no netuid argument (renamed call metadata?)",
            number,
        )
    value = _as_int(args.get("netuid"))
    if value is None:
        raise BlockReadError(f"block {number}: extrinsic {index}: unreadable netuid in a {name} call", number)
    return value


def events_by_extrinsic(events: Any, block: int) -> dict:
    """extrinsic index -> [(pallet, event, attributes)] of every event that extrinsic applied, in order."""
    out: dict = {}
    for raw in events or []:
        event = _plain(raw)
        if not isinstance(event, dict):
            continue
        index = event.get("extrinsic_idx")
        if index is None:
            phase = _plain(event.get("phase"))
            if isinstance(phase, dict) and "ApplyExtrinsic" in phase:
                index = phase["ApplyExtrinsic"]
        if index is None:
            continue
        inner = _plain(event.get("event"))
        inner = inner if isinstance(inner, dict) else event
        attributes = inner.get("attributes", event.get("attributes"))
        out.setdefault(_event_index(index, block), []).append(
            (inner.get("module_id"), inner.get("event_id"), _plain(attributes))
        )
    return out


def _event_index(value: Any, block: int) -> int:
    """CR3-FIX (10): the extrinsic index an event names, as a whole number zero or more; anything
    else is a BlockReadError that names the block (never a raw ValueError or TypeError)."""
    index = _as_int(value)
    if index is None or index < 0:
        raise BlockReadError(f"block {block}: an event carries no readable extrinsic index ({value!r})", block)
    return index


def _event_values(attributes: Any) -> Any:
    """Event attributes as a dict by name, or a list in order (decoders give either; some give a
    list of {"name", "value"} items)."""
    attributes = _plain(attributes)
    if isinstance(attributes, (list, tuple)) and attributes:
        items = [_plain(item) for item in attributes]
        if all(isinstance(item, dict) and "value" in item for item in items):
            if all("name" in item for item in items):
                return {item["name"]: _plain(item["value"]) for item in items}
            return [_plain(item["value"]) for item in items]
    return attributes


def _commitment_write(attributes: Any, number: int) -> tuple:
    """(netuid, who) of a Commitments write event [confirm the field names on the proven spec]."""
    values = _event_values(attributes)
    netuid: Any = None
    who: Any = None
    if isinstance(values, dict):
        netuid, who = values.get("netuid"), values.get("who")
    elif isinstance(values, (list, tuple)) and len(values) >= 2:
        netuid, who = values[0], values[1]
    netuid = _as_int(netuid)
    if netuid is None or who is None:
        raise BlockReadError(f"block {number}: a Commitments event carries no readable subnet and account", number)
    try:
        return netuid, normalise_address(who)
    except BlockReadError as exc:
        raise BlockReadError(f"block {number}: {exc}", number) from exc


def _is_err(value: Any) -> bool:
    """True when a decoded dispatch result is an Err (a one-key dict {"Err": ...}, or "Err")."""
    value = _plain(value)
    if isinstance(value, str):
        return value == "Err"
    if isinstance(value, dict):
        return "Err" in value or any(_is_err(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_is_err(item) for item in value)
    return False


def _carried_outcome(events: list, outer_success: bool, netuid: int, number: int, carried: int = 1) -> tuple:
    """(inner_success, written) of a carrier extrinsic, from the events it applied (fix pass 2).

    CR3-FIX (9): 'carried' is how many target calls for this subnet the extrinsic carries. With one,
    a Commitments write event for the subnet means it wrote (True), a failure event with no write
    means it failed (False), and silence is unknown (None). With several, one outcome holds for all
    of them only when it is the same for each: a write event for every one and no failure (True), or
    no write at all and a failure (False). Any mix - a batch where one carried call wrote and another
    failed - is unknown (None) for every row, never True for all; 'written' still names the accounts
    the events show. An unknown outcome never excuses a slot write (tally._wrapped_write_at)."""
    if not outer_success:
        return False, ()
    written: list = []
    writes = 0
    failed = False
    for module, name, attributes in events:
        if (module, name) in COMMITMENT_EVENTS:
            event_netuid, who = _commitment_write(attributes, number)
            if event_netuid == netuid and who is not None:
                writes += 1
                if who not in written:
                    written.append(who)
        elif (module, name) in CARRIED_FAILURE_EVENTS:
            failed = True
        elif (module, name) in CARRIED_RESULT_EVENTS and _is_err(attributes):
            failed = True
    if carried <= 1:
        if written:
            return True, tuple(written)
        if failed:
            return False, ()
        return None, ()
    if writes >= carried and not failed:
        return True, tuple(written)
    if writes == 0 and failed:
        return False, ()
    return None, tuple(written)


def _same_hash(left: Any, right: Any) -> bool:
    """CR7 (review CR6-04, review CR6-09): ONE hash comparison for the whole reader (parent hashes, the head
    hash, the anchor walk). Two 32-byte hashes compare by value whatever the shape a decoder gives ('0x' or
    bare hex, any case, bytes): the same rule as _hash_equal. Only a value that is not a 32-byte hash (a
    hand-made test source) falls back to the plain text compare, case-insensitive."""
    if left is None or right is None:
        return False
    try:
        return _hash_hex(left) == _hash_hex(right)
    except (ValueError, TypeError):
        return str(left).lower() == str(right).lower()


def _source_call(number: int, what: str, fn: Any, *args: Any, missing: bool = False) -> Any:
    """One BlockSource call; every failure becomes a BlockReadError that names the block."""
    try:
        return fn(*args)
    except BlockReadError as exc:
        kind = type(exc) if exc.block is None else None
        if kind is None:
            raise
        raise kind(f"block {number}: {what}: {exc}", number) from exc
    except Exception as exc:  # the node or the decoder failed: never treated as an empty block
        kind = MissingBlockError if missing else BlockReadError
        raise kind(f"block {number}: {what} could not be read: {type(exc).__name__}: {exc}", number) from exc


def _read_block(
    source: BlockSource, number: int, netuid: int, keys: Optional[frozenset], wanted: dict
) -> tuple:
    """(entries, wrapped, block hash, parent hash) of one block. The body is fetched once
    (read_block, fix pass 2); the events only when the block holds a target call."""
    block_hash = _source_call(number, "the block hash", source.block_hash, number, missing=True)
    if not block_hash:
        raise MissingBlockError(
            f"block {number} is missing on the node (pruned or not imported): read this range from an archive node",
            number,
        )
    body = _source_call(number, "the block", source.read_block, block_hash, missing=True)
    if body is None or body.extrinsics is None:
        raise MissingBlockError(f"block {number}: the node returned no block body", number)
    # CR3-FIX (10): a block number that is not a whole number is a BlockReadError, never a raw error.
    body_number = _as_int(body.number)
    if body_number is None:
        # CR2-05: the hash-to-block check needs the number; a body without one is refused.
        raise BlockReadError(f"block {number}: the node gave no block number (the hash-to-block check needs it)", number)
    if body_number != number:
        raise BlockReadError(f"block {number}: the node returned block {body.number} for its hash", number)
    if not body.parent_hash:
        raise BlockReadError(f"block {number}: the node gave no parent hash (the continuity check needs it)", number)
    extrinsics = list(body.extrinsics)
    hashes = body.extrinsic_hashes
    if hashes is not None and len(hashes) != len(extrinsics):
        raise BlockReadError(
            f"block {number}: {len(hashes)} extrinsic hashes but {len(extrinsics)} decoded extrinsics", number
        )
    outcomes: Optional[dict] = None
    applied: Optional[dict] = None

    def load_events() -> None:
        nonlocal outcomes, applied
        if outcomes is None:
            # missing=True (fix pass 2, review CR-06): events lost to state pruning are a missing block
            events = _source_call(number, "the events", source.events, block_hash, missing=True)
            if events is None:
                raise MissingBlockError(f"block {number}: the node returned no events", number)
            outcomes = extrinsic_outcomes(events, number)
            applied = events_by_extrinsic(events, number)

    def outcome(index: int) -> bool:
        load_events()
        if index not in outcomes:
            raise BlockReadError(f"block {number}: extrinsic {index} has no success or failure event", number)
        return outcomes[index]

    entries: list = []
    wrapped: list = []
    for index, extrinsic in enumerate(extrinsics):
        signer, module, function, args = decode_extrinsic(extrinsic, number, index)
        _check_known_call(module, function, number, index)
        name = wanted.get((module, function))
        if name is not None:
            if _target_netuid(args, number, index, f"{module}.{function}") != netuid:
                continue
            if signer is None:
                # fix pass 2 (review CR-05, review CR-04): checked before the key filter, never a silent drop
                raise BlockReadError(f"block {number}: extrinsic {index} is an unsigned {module}.{function}", number)
            if keys is not None and signer not in keys:
                continue
            if not outcome(index):
                continue  # a failed extrinsic changed nothing on the chain
            view: Optional[CommitmentView] = None
            commit_hash: Optional[str] = None
            if name == CALL_SET_COMMITMENT:
                view = view_from_call_info(number, args.get("info"))
            else:
                try:
                    commit_hash = _hash_hex(args.get("commit_hash"))
                except (ValueError, TypeError) as exc:
                    raise BlockReadError(f"block {number}: extrinsic {index}: unreadable commit hash", number) from exc
            entries.append(
                ChainCommitment(
                    block=number,
                    extrinsic_index=index,
                    hotkey=signer,
                    netuid=netuid,
                    call=name,
                    view=view,
                    commit_hash=commit_hash,
                    extrinsic_hash=hashes[index] if hashes is not None else None,
                )
            )
            continue
        # Fix pass 2 (review CR-02/CR-03, review CR-06): every other extrinsic is searched for carried
        # target calls, whatever its pallet, and none is filtered by key (a multisig or derived
        # account matches neither the signer nor 'real').
        carried = []
        for call, raw_real in _inner_calls(args, args.get("real")):
            inner_module, inner_function, inner_args = call_parts(call)
            _check_known_call(inner_module, inner_function, number, index)
            inner_name = wanted.get((inner_module, inner_function))
            if inner_name is None:
                continue
            if _target_netuid(inner_args, number, index, f"{inner_module}.{inner_function}") != netuid:
                continue
            carried.append((inner_name, raw_real))
        if not carried:
            continue
        success = outcome(index)
        inner_success, written = _carried_outcome(applied.get(index, []), success, netuid, number, len(carried))
        for inner_name, raw_real in carried:
            try:
                real = normalise_address(raw_real) if raw_real is not None else None
            except BlockReadError as exc:
                raise BlockReadError(f"block {number}: extrinsic {index}: {exc}", number) from exc
            wrapped.append(
                WrappedCommitment(
                    number, index, signer, real, f"{module}.{function}", inner_name, success, inner_success, written
                )
            )
    return entries, wrapped, block_hash, body.parent_hash


def _page_specs(source: BlockSource, first: int, stop: int, proven: frozenset) -> tuple:
    """Fix pass 2 (review CR-04): the runtime spec versions of one page, each in the proven set, so
    a runtime whose call metadata may differ (a renamed pallet, call or argument) stops the read
    instead of giving zero entries. Read at the first and the last block: spec versions only
    grow, so when the two are equal every block between has that version; when they differ,
    every block of the page is read."""

    def spec(number: int) -> int:
        block_hash = _source_call(number, "the block hash", source.block_hash, number, missing=True)
        if not block_hash:
            raise MissingBlockError(
                f"block {number} is missing on the node (pruned or not imported): read this range from an archive node",
                number,
            )
        value = _as_int(_source_call(number, "the runtime version", source.spec_version, block_hash, missing=True))
        if value is None:
            raise BlockReadError(f"block {number}: the runtime spec version could not be read", number)
        if value not in proven:
            raise BlockReadError(
                f"block {number}: runtime spec version {value} is not a proven version {sorted(proven)}: its call "
                "metadata may differ, so the reader stops; rerun the private-chain proof at this version, then add it",
                number,
            )
        return value

    first_spec = spec(first)
    last_spec = first_spec if stop == first else spec(stop)
    if first_spec == last_spec:
        return (first_spec,)
    return tuple(sorted({spec(number) for number in range(first, stop + 1)}))


def scan_commitments(
    source: BlockSource,
    netuid: int,
    hotkeys: Any,
    first_block: int,
    last_block: Optional[int] = None,
    *,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    calls: Sequence[str] = (CALL_SET_COMMITMENT,),
    after_hash: Optional[str] = None,
    proven_specs: Any = PROVEN_SPEC_VERSIONS,
    anchor: Optional[tuple] = None,
) -> CommitmentPage:
    """Every successful commitment call of the given hotkeys on one subnet, read from the
    extrinsics of FINALISED blocks first_block..last_block (both included; last_block None =
    the finalised head), at most max_blocks blocks per call: resume from page.next_block.

    - only direct calls named in 'calls' (set_commitment by default, commit_weights on
      request) whose extrinsic has a System.ExtrinsicSuccess event; a failed one is left out;
    - every entry carries its block and extrinsic index; entries come in (block, index)
      order, so the same blocks always give the same list;
    - an identical call re-sent in a later block, or sent twice in one block, gives one
      entry per extrinsic;
    - a block the node cannot give (MissingBlockError), an extrinsic that cannot be decoded,
      or a target call with no success/failure event stops the read (BlockReadError); no
      block is ever skipped;
    - a range past the finalised head is refused (BlockNotFinalisedError);
    - a target call carried by any other call is listed in page.wrapped (for every signer,
      with its inner outcome), never returned as a commitment.

    Fix pass 2: an unsigned target call, a target call with a missing or unreadable netuid,
    an unknown Commitments call and a block whose runtime spec version is not in proven_specs
    stop the read; each block's parent hash must be the hash of the block read before it
    (after_hash: the hash of block first_block - 1 as the page before read it), and a page that
    ends at the finalised head must end on that head's hash.

    CR5: a page that ends the range below the finalised head is tied to the finalised chain by hash
    (_anchor_end: a bounded parent-hash walk from the re-read finalised head, or from 'anchor', an
    explicit finalised (number, hash) the caller holds, when the range ends more than MAX_ANCHOR_WALK
    blocks below the head).

    hotkeys: one SS58 address, a non-empty collection of them, or None for every signer."""
    calls = tuple(calls)
    if not calls or any(name not in READER_CALLS for name in calls):
        raise ValueError(f"calls must be taken from {sorted(READER_CALLS)}")
    for name, value in (("first_block", first_block), ("last_block", last_block)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ValueError(f"{name} is a whole number, zero or more")
    if first_block is None:
        raise ValueError("first_block is required")
    if isinstance(max_blocks, bool) or not isinstance(max_blocks, int) or not 1 <= max_blocks <= MAX_BLOCKS_PER_CALL:
        raise ValueError(f"max_blocks is a whole number from 1 to {MAX_BLOCKS_PER_CALL}")
    proven = frozenset(int(value) for value in (proven_specs or ()))
    if not proven:
        raise ValueError("proven_specs names at least one runtime spec version")
    anchor = check_anchor(anchor)  # CR6: a malformed anchor is refused here, before any read
    wanted = {READER_CALLS[name]: name for name in calls}
    keys = _hotkey_filter(hotkeys)
    netuid = int(netuid)
    head, head_hash = read_finalised_head(source)  # CR6: one reading (number and hash of one block)
    if not head_hash:
        # CR3-FIX (4): the end anchor is never skipped because a source gives no head hash.
        raise BlockReadError(
            f"the node gave no hash for the finalised head (block {head}): the range cannot be tied to the "
            "finalised chain, so the reader stops"
        )
    end = head if last_block is None else last_block
    if end > head:
        raise BlockNotFinalisedError(f"block {end} is not finalised yet (finalised head {head})", end)
    if first_block > end:
        if last_block is None:
            raise BlockNotFinalisedError(f"block {first_block} is not finalised yet (finalised head {head})", first_block)
        raise ValueError("first_block is after last_block")
    if end < head:
        # CR7 (review CR6-03, review CR6-04): the anchor's range is known here, so it is checked here, before
        # any block is read (it was found only after the last page): at least end + 1, at most
        # MAX_ANCHOR_WALK above the end. Without an anchor, a range that ends too far below the head is
        # refused here too (the head can only move up, so the walk at the end would refuse it anyway).
        if anchor is not None:
            top = anchor[0]
            if top > head:
                raise BlockReadError(
                    f"the finalised anchor {top} is above the node's finalised head {head}: an anchor is a finalised "
                    "block",
                    end,
                )
            if top < end + 1:
                raise BlockReadError(
                    f"the finalised anchor {top} is not between block {end + 1} and the finalised head {head}: an "
                    "anchor is a finalised block AFTER the range end (record it once the head has passed the end)",
                    end,
                )
            if top - end > MAX_ANCHOR_WALK:
                raise BlockReadError(
                    f"block {end}: the range ends {top - end} blocks below the finalised anchor {top} (more than "
                    f"{MAX_ANCHOR_WALK}): give an explicit finalised anchor (number, hash) at most {MAX_ANCHOR_WALK} "
                    "blocks after the range end",
                    end,
                )
        elif head - end > MAX_ANCHOR_WALK:
            raise BlockReadError(
                f"block {end}: the range ends {head - end} blocks below the finalised block it is tied to (more than "
                f"{MAX_ANCHOR_WALK}): give an explicit finalised anchor (number, hash) at most {MAX_ANCHOR_WALK} blocks "
                "after the range end",
                end,
            )
    if anchor is not None:
        # CR6 (review CR5-06, review CR5-04): an explicit anchor is checked against the node EARLY (before
        # the range is read): at or below the finalised head, and the node's hash at its number. When the
        # range ends AT the head (CR7, review CR6-09 test 11) the anchor is checked the same way, then unused.
        _verify_anchor(source, anchor, head, end)
    stop = min(end, first_block + max_blocks - 1)
    specs = _page_specs(source, first_block, stop, proven)
    entries: list = []
    wrapped: list = []
    previous = after_hash
    block_hash: Optional[str] = None
    for number in range(first_block, stop + 1):
        found, carried, block_hash, parent = _read_block(source, number, netuid, keys, wanted)
        if previous is not None and not _same_hash(parent, previous):
            raise BlockReadError(
                f"block {number}: its parent hash is not the hash of block {number - 1} as read: the blocks do not "
                "form one chain (a fork, or a node behind a load balancer); read the whole range again from one "
                "archive node",
                number,
            )
        previous = block_hash
        entries.extend(found)
        wrapped.extend(carried)
    if stop == head and not _same_hash(block_hash, head_hash):
        raise BlockReadError(
            f"block {stop}: its hash is not the hash of the finalised head: read again from one archive node", stop
        )
    tied: Optional[tuple] = None
    if stop == end and end < head:
        tied = _anchor_end(source, end, block_hash, anchor=anchor)
    entries.sort(key=lambda item: item.position)
    wrapped.sort(key=lambda item: (item.block, item.extrinsic_index))
    return CommitmentPage(
        entries=tuple(entries),
        wrapped=tuple(wrapped),
        first_block=first_block,
        last_scanned=stop,
        range_last=end,
        next_block=stop + 1 if stop < end else None,
        finalised_head=head,
        last_hash=str(block_hash),
        spec_versions=specs,
        anchor=tied,
    )


def _anchor_end(source: BlockSource, end: int, end_hash: Optional[str], *, anchor: Optional[tuple] = None) -> tuple:
    """CR3-FIX (4) + CR5: tie a range that ends BELOW the finalised head to the finalised chain BY HASH.

    1. The block after the end (end + 1) must name the end's hash as its parent.
    2. The node's finalised head is read again (number AND hash) and must be at or past end + 1.
    3. CR5 (review CR4-03, review CR4-02, review CR4-02): the parent hashes are walked from that
       finalised head's hash (or from 'anchor', see below) down to height end + 1, and the hash
       reached there must be the hash of end + 1 that step 1 read. So a coherent fork served for the
       range AND its successor, with a finalised head answered from the canonical chain, is refused.
       The walk is bounded (MAX_ANCHOR_WALK); a range that ends further below the head is refused
       unless 'anchor' is given.

    anchor: an explicit (number, hash) of a finalised block that the caller holds (for example the
    finalised head recorded when the window closed). It must be at or past end + 1, at or below the
    finalised head, and at most MAX_ANCHOR_WALK blocks above the end; the walk then starts from it.
    CR6 (review CR5-06, review CR5-04): the anchor is no longer trusted as given - the node's hash at the
    anchor's number must be the anchor's hash (_verify_anchor), else the read stops with that reason.
    CR6 (review CR5-05): the finalised head is re-read as one reading (read_finalised_head).

    Every check fails closed (BlockReadError or MissingBlockError): parent-hash continuity inside the
    range then makes every block of the range an ancestor of a finalised block.

    CR7 (review CR6-08): returns the finalised (number, hash) the end was tied to (CommitmentPage.anchor)."""
    after = end + 1
    next_hash = _source_call(after, "the block hash", source.block_hash, after, missing=True)
    if not next_hash:
        raise MissingBlockError(
            f"block {after} (the block after the range end) is missing on the node: the end cannot be tied to the "
            "finalised chain; read this range from an archive node",
            after,
        )
    body = _source_call(after, "the block", source.read_block, next_hash, missing=True)
    if body is None or _as_int(body.number) != after:
        raise BlockReadError(f"block {after}: the node did not return that block for its hash", after)
    if not _same_hash(body.parent_hash, end_hash):
        raise BlockReadError(
            f"block {end}: the range end is not the parent of block {after} on the node's chain: it is not on the "
            "finalised chain (a fork, or a node behind a load balancer); read the whole range again from one archive node",
            end,
        )
    # CR6 (review CR5-05): the head is read again as ONE reading (number and hash of the same block).
    again, again_hash = read_finalised_head(source)
    if again < after:
        raise BlockReadError(
            f"block {end}: the node's finalised head ({again}) is now below block {after}: the range end is not "
            "anchored to a finalised block; read again from one archive node",
            end,
        )
    if anchor is not None:
        top, top_hash = check_anchor(anchor)
        if top < after or top > again:
            raise BlockReadError(
                f"the finalised anchor {top} is not between block {after} and the finalised head {again}", end
            )
        _verify_anchor(source, (top, top_hash), again, end)  # CR6: the node's hash at the anchor's number
    else:
        top, top_hash = again, again_hash
        if not top_hash:
            raise BlockReadError(
                f"the node gave no hash for the finalised head (block {again}): the range end cannot be tied to "
                "the finalised chain by hash, so the reader stops", end,
            )
    if top - end > MAX_ANCHOR_WALK:
        raise BlockReadError(
            f"block {end}: the range ends {top - end} blocks below the finalised block it is tied to (more than "
            f"{MAX_ANCHOR_WALK}): give an explicit finalised anchor (number, hash) at most {MAX_ANCHOR_WALK} blocks "
            "after the range end",
            end,
        )
    _walk_to(source, top, str(top_hash), after, next_hash, end)
    return top, str(top_hash)


def _parent_of(source: Any, number: int, block_hash: str) -> tuple:
    """CR5: (number, parent hash) of the block with this hash - a header read when the source gives
    one (parent_of), else the block itself (read_block). Fails closed."""
    reader = getattr(source, "parent_of", None)
    if callable(reader):
        got = _source_call(number, "the block header", reader, block_hash, missing=True)
        try:
            got_number, parent = got
        except (TypeError, ValueError):
            raise BlockReadError(f"block {number}: the header gives no readable number or parent hash", number) from None
    else:
        body = _source_call(number, "the block", source.read_block, block_hash, missing=True)
        got_number, parent = (None, None) if body is None else (body.number, body.parent_hash)
    if _as_int(got_number) != number or not parent:
        raise BlockReadError(f"block {number}: the node did not return that block for its hash", number)
    return number, str(parent)


def _walk_to(source: Any, top: int, top_hash: str, target: int, target_hash: Any, end: int) -> None:
    """CR5: walk parent hashes from (top, top_hash) down to height 'target'; the hash reached must be
    target_hash (the hash of the block after the range end, as the range read gave it)."""
    number, current = top, top_hash
    while number > target:
        _number, parent = _parent_of(source, number, current)
        number, current = number - 1, parent
    if not _same_hash(current, target_hash):
        raise BlockReadError(
            f"block {end}: the block after the range end is not the ancestor of the finalised block {top} at its "
            "height: the range is not on the finalised chain (a fork, or a node behind a load balancer); read the "
            "whole range again from one archive node",
            end,
        )


def read_all_commitments(
    reader: Any,
    netuid: int,
    hotkeys: Any,
    first_block: int,
    last_block: Optional[int] = None,
    *,
    max_blocks: int = DEFAULT_BLOCKS_PER_CALL,
    calls: Sequence[str] = (CALL_SET_COMMITMENT,),
    anchor: Optional[tuple] = None,
) -> CommitmentPage:
    """Every page of reader.commitments_in_range() for one range, joined into one complete
    page. CR5: anchor (an explicit finalised (number, hash), see _anchor_end) is passed to the
    reader only when given, so readers without it keep working for ranges near the head.
    The end is fixed by the first page, so a finalised head that moves on while the
    pages are read does not change the range.

    Fix pass 2 (review CR-09, review CR-09): every page must start where it was asked to, the
    pages must follow each other without a gap, and each page after the first is asked with the
    hash of the last block before it (after_hash), so the joined page is one chain.
    CR8 (review CR7-06): with last_block None the anchor goes to the first page only.
    CR9 (review CR8-02, review CR8-03): a later page of a read to the head is asked with the fixed end and no anchor
    (an anchor at or below the first page's head cannot tie a later end). When the finalised head has moved more
    than MAX_ANCHOR_WALK blocks past that end while the pages were read, the reader refuses (fail closed) and this
    function re-raises the refusal with an achievable step: run the read again with last_block set to the fixed
    end and a finalised anchor recorded at most MAX_ANCHOR_WALK blocks after it."""
    anchor = check_anchor(anchor)  # CR6: refused at entry, before the first page is read
    if hotkeys is not None and not isinstance(hotkeys, str):
        hotkeys = tuple(hotkeys)
    extra = {} if anchor is None else {"anchor": anchor}
    page = reader.commitments_in_range(netuid, hotkeys, first_block, last_block, max_blocks=max_blocks, calls=calls,
                                       **extra)
    if page.first_block != first_block:
        raise BlockReadError(f"the block reader started at block {page.first_block}, not at {first_block}")
    end = page.range_last
    entries: list = []
    wrapped: list = []
    specs: set = set()
    while True:
        entries.extend(page.entries)
        wrapped.extend(page.wrapped)
        specs.update(page.spec_versions)
        if page.next_block is None:
            if page.last_scanned != end:
                raise BlockReadError(f"the block reader stopped at block {page.last_scanned}, before the end {end}")
            break
        if page.range_last != end or page.next_block != page.last_scanned + 1 or page.next_block <= page.first_block:
            raise BlockReadError("the block reader did not move on through the range without a gap")
        if not page.last_hash or str(page.last_hash) == "None":
            # CR3-FIX (4): the next page's parent-hash check is never skipped for want of a hash.
            raise BlockReadError(
                f"the block reader gave no hash for block {page.last_scanned}: the next page cannot be tied to it"
            )
        expected = page.next_block
        if last_block is None:
            # CR8 (review CR7-06): the end was fixed by the first page (the head then), and the anchor was checked
            # there; a later page is asked with that fixed end, which a head that moved on leaves below the
            # anchor's range, so the anchor is not passed again (the end is within reach of the head just read).
            extra = {}
        try:
            page = reader.commitments_in_range(
                netuid, hotkeys, expected, end, max_blocks=max_blocks, calls=calls, after_hash=page.last_hash,
                **extra
            )
        except BlockReadError as exc:
            # CR9 (review CR8-02, review CR8-03): the reader's "give an explicit finalised anchor" cannot be done
            # through a read to the head; name the step that can.
            if last_block is not None or "explicit finalised anchor" not in str(exc):
                raise
            raise BlockReadError(
                f"{exc}. This read to the head fixed its end at block {end} on the first page and the finalised head "
                f"has since moved more than {MAX_ANCHOR_WALK} blocks past it: run the read again with "
                f"last_block={end} and a finalised anchor recorded at most {MAX_ANCHOR_WALK} blocks after it",
                end,
            ) from exc
        if page.first_block != expected:
            raise BlockReadError(f"the block reader started at block {page.first_block}, not at {expected}")
    return CommitmentPage(
        entries=tuple(sorted(entries, key=lambda item: item.position)),
        wrapped=tuple(sorted(wrapped, key=lambda item: (item.block, item.extrinsic_index))),
        first_block=first_block,
        last_scanned=end,
        range_last=end,
        next_block=None,
        finalised_head=page.finalised_head,
        last_hash=page.last_hash,
        spec_versions=tuple(sorted(specs)),
        anchor=getattr(page, "anchor", None),  # CR7: the last page ties the end
    )


class SubstrateBlockSource:
    """BlockSource over a substrate interface (the backend's own SubstrateInterface on the explicit
    endpoint: bittensor 11.3.2's client holds none).

    Proven for direct calls by the 54/54 marked-ballot proof on the archive chain (2026-11-15;
    CR3-FIX (13)): get_block's 'header' keys parentHash and number, and rpc_request returning
    {"result": ...}, are what that run read. Calls: rpc_request for chain_getFinalizedHead,
    chain_getHeader, chain_getBlockHash and state_getRuntimeVersion; get_block(block_hash=)
    ONCE per block, which gives the header and the decoded extrinsics (fix pass 2, review CR-10:
    the raw chain_getBlock is no longer fetched a second time); get_events(block_hash=) only
    for a block that holds a target call. Still open: each decoded extrinsic's extrinsic_hash
    (informational only; never used to count)."""

    def __init__(self, substrate: Any) -> None:
        self._substrate = substrate
        self._head_hash: Optional[str] = None

    def _rpc(self, method: str, params: list) -> Any:
        reply = self._substrate.rpc_request(method, params)
        if isinstance(reply, dict):
            if reply.get("error"):
                raise BlockReadError(f"{method}: {reply['error']}")
            return reply.get("result")
        return reply

    def finalised_head_pair(self) -> tuple:
        """CR6 (review CR5-05): (number, hash) of the finalised head as ONE reading: the hash first
        (chain_getFinalizedHead), the number from THAT hash's header (chain_getHeader)."""
        head_hash = self._rpc("chain_getFinalizedHead", [])
        header = self._rpc("chain_getHeader", [head_hash]) if head_hash else None
        number = _as_int(header.get("number")) if isinstance(header, dict) else None
        if number is None or not head_hash:
            raise BlockReadError("the finalised header could not be read")
        self._head_hash = str(head_hash)
        return number, self._head_hash

    def finalised_head(self) -> int:
        return self.finalised_head_pair()[0]

    def finalised_head_hash(self) -> Optional[str]:
        return self._head_hash

    def block_hash(self, number: int) -> Optional[str]:
        result = self._rpc("chain_getBlockHash", [int(number)])
        return str(result) if result else None

    def parent_of(self, block_hash: str) -> tuple:
        """CR5: (number, parent hash) from the header only (chain_getHeader): one light read per step
        of the end-anchor walk (chain._anchor_end)."""
        header = self._rpc("chain_getHeader", [block_hash])
        if not isinstance(header, dict):
            raise MissingBlockError(f"block {block_hash}: the header could not be read")
        return _as_int(header.get("number")), header.get("parentHash")

    def read_block(self, block_hash: str) -> BlockBody:
        block = self._substrate.get_block(block_hash=block_hash)
        if not block or block.get("extrinsics") is None:
            raise MissingBlockError(f"block {block_hash} could not be read")
        header = _plain(block.get("header"))
        header = header if isinstance(header, dict) else {}
        items = list(block["extrinsics"])
        hashes: Optional[list] = []
        for item in items:
            value = getattr(item, "extrinsic_hash", None)
            if value is None:
                plain = _plain(item)
                value = plain.get("extrinsic_hash") if isinstance(plain, dict) else None
            try:
                hashes.append("0x" + _hash_hex(value))
            except (TypeError, ValueError):
                hashes = None  # informational only: the decoder gave no usable hash
                break
        parent = header.get("parentHash")
        number = _as_int(header.get("number"))
        if number is None or not parent:
            # CR2-05: a header without a readable number or parent hash is refused, never passed on
            # (the hash-to-block check and the continuity check both need them).
            raise BlockReadError(f"block {block_hash}: the header gives no readable block number or parent hash")
        return BlockBody(
            number=number,
            parent_hash=str(parent),
            extrinsics=[_plain(item) for item in items],
            extrinsic_hashes=hashes,
        )

    def events(self, block_hash: str) -> list:
        return [_plain(item) for item in self._substrate.get_events(block_hash=block_hash) or []]

    def spec_version(self, block_hash: str) -> int:
        result = self._rpc("state_getRuntimeVersion", [block_hash])
        value = _as_int(result.get("specVersion")) if isinstance(result, dict) else None
        if value is None:
            raise BlockReadError(f"block {block_hash}: the runtime version could not be read")
        return value


# ----------------------------------------------------------------------------
# The SDK wrapper
# ----------------------------------------------------------------------------


class BittensorBackend:
    """ChainBackend over the installed SDK. The network is always given explicitly."""

    def __init__(
        self,
        settings: Settings,
        client: Any = None,
        block_source: Optional[BlockSource] = None,
        proven_spec_versions: Any = PROVEN_SPEC_VERSIONS,
    ) -> None:
        self._settings = settings
        self._client = client
        self._block_source = block_source
        #: CR2-07: a block source given by the caller is the caller's; close() keeps it.
        self._source_injected = block_source is not None
        #: CR2-07: the substrate interface block_source() opened itself (bittensor 11.3.2 has none on
        #: the client); close() closes it.
        self._own_substrate: Any = None
        #: Fix pass 2 (review CR-04): the runtime spec versions the block reader accepts.
        self._proven_specs = frozenset(int(value) for value in proven_spec_versions)

    # -- connection -----------------------------------------------------------

    def client(self) -> Any:
        if self._client is None:
            import bittensor as bt

            # An explicit target every time: the SDK's own default is mainnet.
            target = self._settings.endpoint or self._settings.network
            self._client = bt.Subtensor(target)
        return self._client

    def close(self) -> None:
        """Close the client and (CR2-07) the substrate interface block_source() opened itself. A block
        source the caller gave is kept (it is the caller's to close)."""
        own, self._own_substrate = self._own_substrate, None
        try:
            closer = getattr(own, "close", None) if own is not None else None
            if callable(closer):
                closer()
        finally:
            if not self._source_injected:
                self._block_source = None  # it held the closed client's (or its own) substrate interface
            if self._client is not None:
                self._client.close()
                self._client = None

    # -- reads ----------------------------------------------------------------

    def genesis_hash(self) -> str:
        # Block 0's HEADER hash needs no state; a pruning node has discarded block 0's state (L111).
        client = self.client()
        block_hash = None
        try:
            block_hash = self.block_source().block_hash(0)
        except Exception:
            block_hash = None
        if not block_hash:
            info = client.block_info(0)
            block_hash = getattr(info, "hash", None)
        if not block_hash:
            raise ChainUnavailable("the genesis hash could not be read")
        return str(block_hash).lower()

    def current_block(self) -> int:
        return int(self.client().block)

    def uid_hotkeys(self, netuid: int) -> dict[int, str]:
        neurons = self.client().neurons.neurons(netuid)
        return {int(neuron.uid): str(neuron.hotkey) for neuron in neurons or []}

    def uid_coldkeys(self, netuid: int) -> dict[int, str]:
        """The coldkey that owns each UID's hotkey (the same SDK call as uid_hotkeys)."""
        neurons = self.client().neurons.neurons(netuid)
        return {int(neuron.uid): str(neuron.coldkey) for neuron in neurons or []}

    def weights_settings(self, netuid: int) -> WeightsSettings:
        client = self.client()
        return WeightsSettings(
            commit_reveal=bool(client.subnets.commit_reveal_enabled(netuid)),
            reveal_period_epochs=int(client.hyperparameters.reveal_period(netuid)),
            rate_limit_blocks=int(client.hyperparameters.weights_rate_limit(netuid)),
            min_allowed_weights=int(client.hyperparameters.min_allowed_weights(netuid)),
            max_weight_limit=int(client.hyperparameters.max_weight_limit(netuid)),
            blocks_until_next_epoch=client.epochs.blocks_until_next_epoch(netuid),
        )

    def commitment(self, netuid: int, hotkey_ss58: str) -> Optional[CommitmentView]:
        """The SLOT: the hotkey's LAST write only (proven on the private chain 2026-11-15:
        1 of 6 commitments). Kept for "latest" displays and head/oath lookups; never for a
        count or an audit: those use commitments_in_range()."""
        record = self.client().identity.commitment(netuid, hotkey_ss58)
        if record is None:
            return None
        return parse_commitment_fields(int(record.block), list(record.fields or []))

    def block_source(self) -> BlockSource:
        """The finalised-block access of the block reader (the client's substrate interface)."""
        if self._block_source is None:
            substrate = getattr(self.client(), "substrate", None)
            if substrate is None:
                # bittensor 11.3.2: Subtensor exposes no substrate interface (proven 2026-11-15).
                # Open one on the same explicit endpoint; never a default network.
                endpoint = self._settings.endpoint
                if not endpoint:
                    raise ChainUnavailable("the block reader needs an explicit endpoint (no substrate interface on the SDK client)")
                try:
                    from async_substrate_interface.sync_substrate import SubstrateInterface
                except Exception as exc:  # pragma: no cover - depends on the installed SDK
                    raise ChainUnavailable(f"async_substrate_interface is not installed: {exc}") from exc
                try:
                    substrate = SubstrateInterface(url=endpoint)
                except Exception as exc:
                    # CR3-FIX (11): a node that cannot be reached is ChainUnavailable, never a raw error.
                    raise ChainUnavailable(
                        f"the block reader could not connect to its endpoint: {type(exc).__name__}: {exc}"
                    ) from exc
                self._own_substrate = substrate  # CR2-07: ours to close (close())
            self._block_source = SubstrateBlockSource(substrate)
        return self._block_source

    def finalised_head(self) -> int:
        """The finalised head as the block reader's node gives it (fix pass 2: the fixed end of
        the timelock path's rewritten check is read from here)."""
        return int(self.block_source().finalised_head())

    def finalised_anchor(self) -> tuple:
        """CR6: the finalised head as (number, hash), one reading - what the Clerk records when a window
        closes, so that a later count or audit can pass it as 'anchor' (check_anchor)."""
        number, head_hash = read_finalised_head(self.block_source())
        if not head_hash:
            raise BlockReadError(f"the node gave no hash for the finalised head (block {number})")
        return check_anchor((number, head_hash))

    def require_archive_node(self) -> None:
        """CR3-FIX (3): refuse a pruning node before any count (PruningNodeError)."""
        require_archive_node(self.block_source())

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
        """Every successful commitment in finalised blocks (scan_commitments): the reader
        for every count and every audit of a count (R5-05/R7-04). Proven for direct calls on the
        archive chain (54/54, 2026-11-15); carried calls: CR2-03 OPEN."""
        return scan_commitments(
            self.block_source(),
            netuid,
            hotkeys,
            first_block,
            last_block,
            max_blocks=max_blocks,
            calls=calls,
            after_hash=after_hash,
            proven_specs=self._proven_specs,
            anchor=anchor,
        )

    def revealed(self, netuid: int, hotkey_ss58: str) -> list[RevealedView]:
        return parse_revealed(self.client().identity.revealed_commitment(netuid, hotkey_ss58))

    # -- weights --------------------------------------------------------------

    def _weights_intent(
        self, netuid: int, uids: Sequence[int], units: Sequence[int], version_key: int
    ) -> Any:
        import bittensor as bt

        return bt.SetWeights(
            netuid=int(netuid),
            uids=[int(uid) for uid in uids],
            weights=[float(unit) for unit in units],
            version_key=int(version_key),
        )

    @staticmethod
    def _weights_policy(netuid: int) -> Any:
        import bittensor as bt

        # Only this subnet, and nothing that spends.
        return bt.Policy(allowed_netuids=[int(netuid)], max_spend_tao=0)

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
        intent = self._weights_intent(netuid, uids, units, version_key)
        plan = self.client().plan(
            intent,
            signer,
            policy=self._weights_policy(netuid),
            proxy_for=proxy_for,
            proxy_type=WEIGHTS_PROXY_TYPE if proxy_for else None,
        )
        report = dict(plan.to_dict())
        report["ok"] = bool(plan.ok)
        return report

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
    ) -> dict:
        require_permit(permit, ACTION_SET_WEIGHTS)  # no chain read without a permit
        require_permit(permit, ACTION_SET_WEIGHTS, chain_genesis_hash=self.genesis_hash())
        intent = self._weights_intent(netuid, uids, units, version_key)
        result = self.client().execute(
            intent,
            signer,
            policy=self._weights_policy(netuid),
            proxy_for=proxy_for,
            proxy_type=WEIGHTS_PROXY_TYPE if proxy_for else None,
            wait_for_inclusion=True,
            wait_for_finalization=True,
        )
        return _result_dict(result)

    # -- commitments ----------------------------------------------------------

    @staticmethod
    def _commitment_call(netuid: int, info: dict) -> Any:
        import bittensor as bt

        return bt.calls.Commitments.set_commitment(netuid=int(netuid), info=info)

    def plan_commitment(self, *, netuid: int, info: dict, signer_address: str) -> dict:
        call = self._commitment_call(netuid, info)
        composed = self.client().compose(call)  # encodes against the chain's metadata; signs nothing
        return {
            "module": call.module,
            "function": call.function,
            "params": call.params,
            "signer_address": signer_address,
            "composed": composed is not None,
            "space": commitment_space(info),
        }

    def send_commitment(
        self, *, netuid: int, info: dict, signer: Any, permit: WritePermit
    ) -> dict:
        require_permit(permit, ACTION_SET_COMMITMENT)  # no chain read without a permit
        require_permit(permit, ACTION_SET_COMMITMENT, chain_genesis_hash=self.genesis_hash())
        import bittensor as bt

        call = self._commitment_call(netuid, info)
        result = self.client().submit_call(
            call,
            signer,
            signer="hotkey",
            policy=bt.Policy(allow_raw_calls=True),
            wait_for_inclusion=True,
            wait_for_finalization=True,
        )
        return _result_dict(result)


def _result_dict(result: Any) -> dict:
    """The parts of an ExtrinsicResult that go into ROA records."""
    return {
        "success": bool(getattr(result, "success", False)),
        "message": getattr(result, "message", None),
        "block_hash": getattr(result, "block_hash", None),
        "extrinsic_id": getattr(result, "extrinsic_id", None),
        "error": str(getattr(result, "error", None)) if getattr(result, "error", None) else None,
    }
