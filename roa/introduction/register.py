"""IntroductionRegister: lodged cards, bindings, and a hash-chained public record.

Order of an Introduction:
1. lodge   - the introducer's signed card naming ONE newcomer hotkey is lodged with the
             Clerk at the finalized chain block L of the Clerk's ChainRead, while that
             hotkey is NOT on the member list and never was (MemberHistory, required).
             The chained entry holds the card hash, the introducer, its coldkey, operator
             group and key type (read from the member list), never the newcomer hotkey;
             the card itself stays in the Clerk's private store until binding.
2. (the newcomer registers on chain at block R; BlockAtRegistration of its UID)
3. bind    - the newcomer signs an acceptance of that card. Valid only if L < R, within
             accept_deadline_blocks of R, before the card expires, the two parties are
             distinct (key, coldkey, operator group), the newcomer's coldkey / group was not
             on the member list at or before L, and the newcomer cluster has no binding
             yet: the first valid link wins.

Every chained entry carries the Clerk's signed attestation (ROA-INTRO-CLERK/1, key pinned in
IntroParams) over its seq, kind, day, block, prev and every field. Replay (verify,
from_dict, report.check_day_file_chain) checks that attestation first, so no unsigned field
is ever trusted, then re-checks every rule that can be checked from the entries, including
BOTH signatures of a binding under the key types the Clerk recorded when they were filed
(never the type an envelope names for itself), the signed cancel, card ages, and the cause
of a superseded card. What remains trusted to the Clerk is listed in chain.py.

A rejected call changes nothing: every check runs first, then the due expiries and the
new entries are applied together, and any failure rolls the whole step back.

A day is sealed when its day file is written (report.write_day_file, only after the day
ended); a filing for a sealed day is refused, so no filing is ever stranded outside the
published files. The watermark (day + the head at sealing) is kept in the state file and is
re-checked by verify() and from_dict (bad-seal if an entry sits on a sealed day after it).
Every day file, empty days included, carries the Clerk's signed checkpoint
(ROA-INTRO-CHECKPOINT/1); a reader pins the Clerk key and params sha256 itself.

A binding has no transfer, no state change and no money. Pending cards are bounded per
controller (same coldkey OR same operator group: one coldkey is never split), expire after
card_max_blocks and can be cancelled by a signed cancel.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from roa.common.canonical import hash_canonical, is_sha256_hex, tagged_hash

from .chain import (ChainRead, MemberHistory, check_block, check_day, controller_of, need_chain, need_history,
                    same_controller)
from .envelope import (
    DOMAIN_INTRO_ACCEPT,
    DOMAIN_INTRO_CANCEL,
    DOMAIN_INTRO_CARD,
    DOMAIN_INTRO_CHECKPOINT,
    DOMAIN_INTRO_CLERK,
    DOMAIN_INTRO_MAINNET,
    Envelope,
    NetworkVerifier,
    Verifier,
    open_envelope,
    parse,
    pinned_key_type,
    seal,
)
from .errors import IntroError
from .params import IntroParams
from .records import check_acceptance, check_cancel, check_card

REGISTER_SCHEMA = "roa.intro-register-l0/4"
DAY_FILE_SCHEMA = "roa.intro-register-day/4"
CHECKPOINT_SCHEMA = "roa.intro-checkpoint/1"
MAINNET_PUBLIC_SCHEMA = "roa.intro-mainnet-public/2"
MAINNET_SIGNED_SCHEMA = "roa.intro-mainnet-signed/1"
# the ONLY fields a mainnet public row may hold (owner rule: card sha + both wallets; the two
# wallets are the two HOTKEYS, named so; coldkeys are never public)
MAINNET_ROW_KEYS = ("card_sha256", "introducer_hotkey", "newcomer_hotkey")
MAINNET_FILE_KEYS = frozenset({"schema", "netuid", "network_genesis", "params_sha256", "bindings",
                               "clerk_signature", "sha256"})
PUBLIC_SCHEMA = "roa.intro-register-public/3"
CLERK_SCHEMA = "roa.intro-clerk/1"
GENESIS_PREV = "0" * 64
KINDS = ("lodge", "cancel", "expire", "superseded", "bind")
_ENTRY_KEYS = frozenset({"seq", "kind", "day", "block", "data", "prev", "hash"})
_LODGE_KEYS = frozenset({"card_sha256", "introducer", "introducer_coldkey", "introducer_group",
                         "introducer_key_type", "controller"})
_BIND_KEYS = frozenset({"binding_id", "card", "acceptance", "registration_block", "newcomer_uid",
                        "newcomer_coldkey", "newcomer_group", "newcomer_key_type",
                        "introducer_coldkey", "introducer_group"})


class ClerkSigner(Protocol):
    """The Clerk's signing key, held by the Clerk process only (never by this package)."""

    address: str
    key_type: str

    def sign(self, message: bytes) -> str: ...


def binding_id_of(card_sha256: str, accept_sha256: str) -> str:
    return tagged_hash("intro-binding/v1", bytes.fromhex(card_sha256), bytes.fromhex(accept_sha256)).hex()


def clerk_body(params: IntroParams, seq: int, kind: str, day: str, block: int, prev: str,
               data: Mapping[str, Any]) -> dict[str, Any]:
    """What the Clerk signs for one entry: its place and the hash of all its other fields."""
    try:
        data_sha = hash_canonical(dict(data))
    except TypeError:
        raise IntroError("bad-schema", "entry data is not canonical JSON") from None
    return {"schema": CLERK_SCHEMA, "netuid": params.netuid, "network_genesis": params.network_genesis,
            "seq": seq, "kind": kind, "day": day, "block": block, "prev": prev, "data_sha256": data_sha}


def checkpoint_body(params: IntroParams, body: Mapping[str, Any]) -> dict[str, Any]:
    """What the Clerk signs for one day file: network, day, chain links, counts and the hash
    of the whole file body (sha256 and checkpoint excluded)."""
    rest = {k: v for k, v in body.items() if k not in ("sha256", "checkpoint")}
    return {"schema": CHECKPOINT_SCHEMA, "netuid": params.netuid, "network_genesis": params.network_genesis,
            "params_sha256": params.sha256, "rules_sha256": params.rules_sha256, "day": body["day"],
            "previous_sha256": body["previous_sha256"], "head": body["head"], "counts": dict(body["counts"]),
            "body_sha256": hash_canonical(rest)}


def check_checkpoint(params: IntroParams, verifier: Verifier, body: Mapping[str, Any]) -> None:
    """The day file's checkpoint must be the pinned Clerk's signature over exactly this file."""
    try:
        _, record = open_envelope(body["checkpoint"], DOMAIN_INTRO_CHECKPOINT, signer=params.clerk,
                                  key_type_of=pinned_key_type(params.clerk_key_type), verifier=verifier)
    except IntroError as exc:
        raise IntroError("bad-checkpoint", f"{exc.code}: day {body.get('day')!r}") from None
    if record != checkpoint_body(params, body):
        raise IntroError("bad-checkpoint", f"the checkpoint does not cover exactly day file {body.get('day')!r}")


@dataclass(frozen=True)
class Binding:
    binding_id: str
    introducer: str
    introducer_coldkey: str
    newcomer_hotkey: str
    newcomer_coldkey: str
    newcomer_group: str
    newcomer_uid: int
    card_sha256: str
    accept_sha256: str
    lodge_block: int
    registration_block: int
    bound_block: int
    bound_day: str
    seq: int


@dataclass(frozen=True)
class Entry:
    seq: int
    kind: str
    day: str
    block: int
    data: Mapping[str, Any]
    prev: str
    hash: str

    def to_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "kind": self.kind, "day": self.day, "block": self.block,
                "data": copy.deepcopy(dict(self.data)), "prev": self.prev, "hash": self.hash}


def _entry_hash(seq: int, kind: str, day: str, block: int, data: Mapping[str, Any], prev: str) -> str:
    return hash_canonical({"seq": seq, "kind": kind, "day": day, "block": block, "data": dict(data), "prev": prev})


def entry_from_dict(raw: Any, index: int, prev: str) -> Entry:
    """A stored entry, checked for shape, place in the chain and its own hash."""
    if not isinstance(raw, Mapping) or set(raw) != _ENTRY_KEYS or not isinstance(raw["data"], Mapping):
        raise IntroError("bad-schema", "entry keys")
    entry = Entry(raw["seq"], raw["kind"], raw["day"], raw["block"], copy.deepcopy(dict(raw["data"])),
                  raw["prev"], raw["hash"])
    if entry.seq != index or entry.prev != prev:
        raise IntroError("bad-schema", f"entry {index} out of order or unchained")
    try:
        expected = _entry_hash(entry.seq, entry.kind, entry.day, entry.block, entry.data, entry.prev)
    except TypeError:
        raise IntroError("bad-schema", f"entry {index} is not canonical JSON") from None
    if entry.hash != expected:
        raise IntroError("bad-schema", f"entry {index} hash does not match")
    return entry


def _text_field(data: Mapping[str, Any], name: str, *, empty_ok: bool = False) -> str:
    value = data[name]
    if not isinstance(value, str) or (not value and not empty_ok) or len(value) > 128:
        raise IntroError("bad-schema", f"{name} is text")
    return value


class IntroductionRegister:
    def __init__(self, params: IntroParams, verifier: Verifier | None = None,
                 clerk_signer: ClerkSigner | None = None) -> None:
        if not isinstance(params, IntroParams):
            raise TypeError("params must be IntroParams")
        self.params = params
        self.verifier: Verifier = verifier or NetworkVerifier()
        self._clerk = clerk_signer
        self._entries: list[Entry] = []
        # state rebuilt from entries
        self._pending: dict[str, dict[str, Any]] = {}  # card_sha256 -> lodge facts + lodge_block, seq
        self._closed: dict[str, str] = {}  # card_sha256 -> "cancel" | "expire" | "superseded" | "bind"
        self._bindings: dict[str, Binding] = {}
        self._bound_hotkeys: set[str] = set()
        self._bound_coldkeys: set[str] = set()
        self._bound_groups: set[str] = set()
        self._uid_reg: dict[int, int] = {}  # newcomer_uid -> registration_block of its last binding
        # private side store (not chained, not public): card envelopes of pending cards
        self._card_envelopes: dict[str, dict[str, Any]] = {}
        # private watermark: the last UTC day whose day file is out (sealed); "" = none
        self._sealed_through = ""
        self._sealed_head = GENESIS_PREV  # head over all entries on days <= _sealed_through

    # ---- reading (every result is a detached copy) ----------------------------------------
    def entries(self) -> list[Entry]:
        return [copy.deepcopy(e) for e in self._entries]

    def head_hash(self) -> str:
        return self._entries[-1].hash if self._entries else GENESIS_PREV

    def bindings(self) -> list[Binding]:
        return sorted(self._bindings.values(), key=lambda b: b.seq)

    def get(self, binding_id: str) -> Binding | None:
        return self._bindings.get(binding_id)

    def binding_of_newcomer(self, hotkey: str) -> Binding | None:
        for binding in self._bindings.values():
            if binding.newcomer_hotkey == hotkey:
                return binding
        return None

    def pending_count(self, coldkey: str, operator_group: str = "") -> int:
        """Pending cards held by one controller (same coldkey OR same operator group)."""
        return sum(1 for item in self._pending.values()
                   if same_controller(item["introducer_coldkey"], item["introducer_group"], coldkey, operator_group))

    def pending_cards(self) -> list[str]:
        return sorted(self._pending)

    @property
    def sealed_through(self) -> str:
        return self._sealed_through

    # ---- state snapshot for all-or-nothing steps ----------------------------------------
    _STATE = ("_entries", "_pending", "_closed", "_bindings", "_bound_hotkeys", "_bound_coldkeys",
              "_bound_groups", "_uid_reg", "_card_envelopes", "_sealed_through", "_sealed_head")

    def _snapshot(self) -> dict[str, Any]:
        return {name: copy.deepcopy(getattr(self, name)) for name in self._STATE}

    def _restore(self, snap: Mapping[str, Any]) -> None:
        for name, value in snap.items():
            setattr(self, name, value)

    def _need_clerk(self) -> ClerkSigner:
        clerk = self._clerk
        if (clerk is None or getattr(clerk, "address", None) != self.params.clerk
                or getattr(clerk, "key_type", None) != self.params.clerk_key_type or not callable(getattr(clerk, "sign", None))):
            raise IntroError("clerk-signer-missing")
        return clerk

    def _commit(self, chain: ChainRead, steps: list[tuple[str, dict[str, Any]]]) -> list[Entry]:
        """Apply the due expiries, then the steps, as one unit; on any refusal undo all."""
        self._need_clerk()
        snap = self._snapshot()
        try:
            due = self._due(chain.block)
            out = [self._append("expire", chain, {"card_sha256": sha}) for sha in due]
            out += [self._append(kind, chain, data) for kind, data in steps]
            return out
        except BaseException:
            self._restore(snap)
            raise

    def _append(self, kind: str, chain: ChainRead, data: Mapping[str, Any]) -> Entry:
        clerk = self._need_clerk()
        seq = len(self._entries)
        prev = self.head_hash()
        body = copy.deepcopy(dict(data))
        attestation = seal(clerk_body(self.params, seq, kind, chain.day, chain.block, prev, body),
                           DOMAIN_INTRO_CLERK, signer=clerk.address, key_type=clerk.key_type, sign=clerk.sign)
        body["clerk"] = attestation.to_dict()
        entry = Entry(seq, kind, chain.day, chain.block, body, prev,
                      _entry_hash(seq, kind, chain.day, chain.block, body, prev))
        self._apply(entry)
        self._entries.append(entry)
        return entry

    def _due(self, block: int) -> list[str]:
        return [sha for _, sha in sorted((item["seq"], sha) for sha, item in self._pending.items()
                                         if block > item["lodge_block"] + self.params.card_max_blocks)]

    def _check_order(self, chain: ChainRead) -> None:
        if self._entries and (chain.block < self._entries[-1].block or chain.day < self._entries[-1].day):
            raise IntroError("block-order", "blocks and days must not go backwards")
        if self._sealed_through and chain.day <= self._sealed_through:
            raise IntroError("day-sealed", f"days up to {self._sealed_through} are sealed")

    # ---- replay-grade rules (live writes and every reload run these) -----------------------
    def _clerk_data(self, entry: Entry) -> dict[str, Any]:
        """Check the Clerk's attestation of the entry; return the entry's other fields."""
        data = copy.deepcopy(dict(entry.data))
        if "clerk" not in data:
            raise IntroError("clerk-unsigned", "entry has no Clerk attestation")
        raw = data.pop("clerk")
        _, record = open_envelope(raw, DOMAIN_INTRO_CLERK, signer=self.params.clerk,
                                  key_type_of=pinned_key_type(self.params.clerk_key_type), verifier=self.verifier)
        if record != clerk_body(self.params, entry.seq, entry.kind, entry.day, entry.block, entry.prev, data):
            raise IntroError("clerk-unsigned", "the Clerk attestation does not cover exactly this entry")
        return data

    def _apply(self, entry: Entry) -> None:
        if entry.kind not in KINDS:
            raise IntroError("not-transferable" if "transfer" in str(entry.kind) else "bad-schema",
                             f"unknown entry kind {entry.kind!r}")
        check_day(entry.day)
        check_block(entry.block)
        if self._entries and (entry.block < self._entries[-1].block or entry.day < self._entries[-1].day):
            raise IntroError("block-order", "blocks and days must not go backwards")
        data = self._clerk_data(entry)
        if entry.kind == "lodge":
            self._apply_lodge(entry, data)
        elif entry.kind == "cancel":
            if set(data) != {"card_sha256", "cancel"}:
                raise IntroError("bad-schema", "cancel entry keys")
            lodged = self._pending_of(data["card_sha256"])
            self._not_expired(lodged, entry.block)
            env, record = open_envelope(data["cancel"], DOMAIN_INTRO_CANCEL, signer=lodged["introducer"],
                                        key_type_of=pinned_key_type(lodged["introducer_key_type"]),
                                        verifier=self.verifier)
            check_cancel(record, self.params)
            if record["card_sha256"] != data["card_sha256"] or record["introducer"] != lodged["introducer"]:
                raise IntroError("signer-mismatch", "only the introducer of a card may cancel it")
            self._close(data["card_sha256"], "cancel")
        elif entry.kind == "expire":
            if set(data) != {"card_sha256"}:
                raise IntroError("bad-schema", "expire entry keys")
            lodged = self._pending_of(data["card_sha256"])
            if not entry.block > lodged["lodge_block"] + self.params.card_max_blocks:
                raise IntroError("bad-schema", "expire entry before the card's life ended")
            self._close(data["card_sha256"], "expire")
        elif entry.kind == "superseded":
            self._apply_superseded(entry, data)
        else:
            self._apply_bind(entry, data)

    def _pending_of(self, sha: Any) -> dict[str, Any]:
        if not isinstance(sha, str) or sha not in self._pending:
            raise IntroError("unknown-card")
        return self._pending[sha]

    def _not_expired(self, lodged: Mapping[str, Any], block: int) -> None:
        if block > lodged["lodge_block"] + self.params.card_max_blocks:
            raise IntroError("card-expired")

    def _close(self, sha: str, how: str) -> None:
        del self._pending[sha]
        self._closed[sha] = how
        self._card_envelopes.pop(sha, None)

    def _apply_lodge(self, entry: Entry, data: Mapping[str, Any]) -> None:
        if set(data) != _LODGE_KEYS:
            raise IntroError("bad-schema", "lodge entry keys")
        sha = data["card_sha256"]
        if not is_sha256_hex(sha):
            raise IntroError("bad-schema", "card_sha256 must be 64 lower-case hex characters")
        intro = _text_field(data, "introducer")
        cold = _text_field(data, "introducer_coldkey")
        group = _text_field(data, "introducer_group", empty_ok=True)
        kind = _text_field(data, "introducer_key_type")
        if not self.verifier.address_ok(intro) or intro == cold:
            raise IntroError("bad-schema", "lodge introducer is not a valid hotkey address")
        if data["controller"] != controller_of(cold, group):
            raise IntroError("bad-schema", "lodge controller is not derived from the introducer's coldkey and group")
        if sha in self._pending or sha in self._closed:
            raise IntroError("duplicate", "card already lodged")
        if self.pending_count(cold, group) >= self.params.max_pending_per_controller:
            raise IntroError("pending-limit")
        self._pending[sha] = {"introducer": intro, "introducer_coldkey": cold, "introducer_group": group,
                              "introducer_key_type": kind, "controller": data["controller"],
                              "lodge_block": entry.block, "seq": entry.seq}

    def _open_card(self, raw: Any, lodged: Mapping[str, Any]) -> tuple[Envelope, dict[str, Any]]:
        """Open a card under the signer and key type recorded at lodge; it must match the lodge."""
        env, card = open_envelope(raw, DOMAIN_INTRO_CARD, signer=lodged["introducer"],
                                  key_type_of=pinned_key_type(lodged["introducer_key_type"]), verifier=self.verifier)
        check_card(card, self.params)
        if card["introducer_coldkey"] != lodged["introducer_coldkey"]:
            raise IntroError("introducer-coldkey-mismatch", "the card names another coldkey than its lodge entry")
        return env, card

    def _apply_superseded(self, entry: Entry, data: Mapping[str, Any]) -> None:
        if set(data) != {"card_sha256", "binding_id", "card"}:
            raise IntroError("bad-schema", "superseded entry keys")
        lodged = self._pending_of(data["card_sha256"])
        self._not_expired(lodged, entry.block)
        binding = self._bindings.get(data["binding_id"])
        last = self._entries[-1] if self._entries else None
        if (binding is None or binding.bound_block != entry.block or last is None
                or last.kind not in ("bind", "superseded") or last.block != entry.block
                or last.data.get("binding_id") != binding.binding_id):
            raise IntroError("bad-schema", "a superseded card must follow the binding that closed it")
        env, card = self._open_card(data["card"], lodged)
        if env.payload_sha256 != data["card_sha256"] or card["newcomer_hotkey"] != binding.newcomer_hotkey:
            raise IntroError("bad-schema", "the superseded card does not name the bound newcomer")
        self._close(data["card_sha256"], "superseded")

    def _apply_bind(self, entry: Entry, data: Mapping[str, Any]) -> None:
        if set(data) != _BIND_KEYS:
            raise IntroError("bad-schema", "bind entry keys")
        cold = _text_field(data, "newcomer_coldkey")
        intro_cold = _text_field(data, "introducer_coldkey")
        group = _text_field(data, "newcomer_group", empty_ok=True)
        intro_group = _text_field(data, "introducer_group", empty_ok=True)
        newcomer_kind = _text_field(data, "newcomer_key_type")
        sha = parse(data["card"]).payload_sha256
        lodged = self._pending_of(sha)
        self._not_expired(lodged, entry.block)
        card_env, card = self._open_card(data["card"], lodged)
        accept_env = parse(data["acceptance"])
        hot = accept_env.record().get("newcomer_hotkey")
        if not isinstance(hot, str) or hot != card["newcomer_hotkey"]:
            raise IntroError("card-audience")
        accept_env, accept = open_envelope(accept_env, DOMAIN_INTRO_ACCEPT, signer=hot,
                                           key_type_of=pinned_key_type(newcomer_kind), verifier=self.verifier)
        check_acceptance(accept, self.params)
        if accept["card_sha256"] != sha:
            raise IntroError("card-audience")
        if accept["introducer"] != card["introducer"]:
            raise IntroError("not-transferable", "the acceptance names another introducer than the card")
        if intro_cold != card["introducer_coldkey"]:
            raise IntroError("introducer-coldkey-mismatch", "bind entry names another introducer coldkey than the card")
        reg, uid = data["registration_block"], data["newcomer_uid"]
        check_block(reg)
        if isinstance(uid, bool) or not isinstance(uid, int) or not 0 <= uid <= 65535:
            raise IntroError("bad-schema", "newcomer_uid must be a whole number from 0 to 65535")
        if uid in self._uid_reg and not self._uid_reg[uid] < reg:
            raise IntroError("bad-schema", "a recycled UID has a later registration block than its last binding")
        if not lodged["lodge_block"] < reg:
            raise IntroError("late-card", "card lodged at or after the newcomer's registration block")
        if entry.block < reg or entry.block - reg > self.params.accept_deadline_blocks:
            raise IntroError("too-late-after-registration")
        if accept["newcomer_coldkey"] != cold:
            raise IntroError("newcomer-coldkey-mismatch")
        intro = card["introducer"]
        if (hot in (intro, intro_cold) or cold in (intro, intro_cold)
                or same_controller(cold, group, intro_cold, intro_group)
                or same_controller(cold, group, lodged["introducer_coldkey"], lodged["introducer_group"])):
            raise IntroError("self-introduction")
        if hot in self._bound_hotkeys or cold in self._bound_coldkeys or (group and group in self._bound_groups):
            raise IntroError("already-bound")
        bid = binding_id_of(sha, accept_env.payload_sha256)
        if data["binding_id"] != bid:
            raise IntroError("bad-schema", "binding_id does not match the two consents")
        binding = Binding(bid, intro, intro_cold, hot, cold, group, uid, sha, accept_env.payload_sha256,
                          lodged["lodge_block"], reg, entry.block, entry.day, entry.seq)
        self._close(sha, "bind")
        self._bindings[bid] = binding
        self._bound_hotkeys.add(hot)
        self._bound_coldkeys.add(cold)
        self._uid_reg[uid] = reg
        if group:
            self._bound_groups.add(group)

    # ---- writing -------------------------------------------------------------------------
    def expire_due(self, *, chain: ChainRead) -> list[str]:
        """Close every card whose life ended before chain.block (the Clerk's sweep)."""
        chain = need_chain(chain)
        self._check_order(chain)
        return [e.data["card_sha256"] for e in self._commit(chain, [])]

    def seal_day(self, day: str, *, chain: ChainRead) -> None:
        """Close a UTC day: only after it ended (chain.day > day); later filings for it, or
        any earlier day, are refused (day-sealed). report.write_day_file calls this first."""
        chain = need_chain(chain)
        check_day(day)
        if not chain.day > day:
            raise IntroError("day-open", f"day {day} has not ended at chain day {chain.day}")
        if self._entries and (chain.block < self._entries[-1].block or chain.day < self._entries[-1].day):
            raise IntroError("block-order", "blocks and days must not go backwards")
        if day > self._sealed_through:
            self._sealed_through = day
            self._sealed_head = self._head_through(day)

    def _head_through(self, day: str) -> str:
        head = GENESIS_PREV
        for e in self._entries:
            if e.day <= day:
                head = e.hash
        return head

    def _check_seal(self) -> None:
        """The watermark must match the entries: the head over sealed days is the head
        recorded at sealing (nothing was added to a sealed day afterwards)."""
        if self._sealed_through == "":
            if self._sealed_head != GENESIS_PREV:
                raise IntroError("bad-seal", "a seal head without a sealed day")
            return
        check_day(self._sealed_through)
        if self._head_through(self._sealed_through) != self._sealed_head:
            raise IntroError("bad-seal", f"entries on days up to {self._sealed_through} differ from the seal")

    def _live_card(self, sha: str, block: int) -> dict[str, Any]:
        """A pending card that has not expired at block; refusals change nothing."""
        if sha not in self._pending:
            raise IntroError("card-expired" if self._closed.get(sha) == "expire" else "unknown-card")
        self._not_expired(self._pending[sha], block)
        return self._pending[sha]

    def lodge(self, card_envelope: Any, *, chain: ChainRead, members: Any, member_history: MemberHistory) -> dict[str, Any]:
        """Lodge a signed card. Returns the Clerk receipt {seq, card_sha256, block, day, entry_hash}."""
        chain, history = need_chain(chain), need_history(member_history)
        self._need_clerk()
        self._check_order(chain)
        env = parse(copy.deepcopy(card_envelope))
        card = env.record()
        check_card(card, self.params)
        introducer, newcomer = card["introducer"], card["newcomer_hotkey"]
        open_envelope(env, DOMAIN_INTRO_CARD, signer=introducer, key_type_of=members.key_type_of,
                      verifier=self.verifier)
        member = members.get(introducer)
        if member is None:
            raise IntroError("introducer-not-citizen")
        if member.coldkey != card["introducer_coldkey"]:
            raise IntroError("introducer-coldkey-mismatch")
        if newcomer in (introducer, member.coldkey):
            raise IntroError("self-introduction")
        if not self.verifier.address_ok(newcomer):
            raise IntroError("bad-schema", "newcomer_hotkey is not a valid address")
        if newcomer in members or newcomer in history.hotkeys:
            raise IntroError("late-card", "the newcomer hotkey is (or was) already registered")
        if newcomer in history.coldkeys or any(m.coldkey == newcomer for m in members):
            raise IntroError("self-introduction", "the newcomer hotkey is a member's coldkey")
        group = getattr(member, "operator_group", "") or ""
        for other in members:  # one coldkey, one controller: never two operator groups
            if other.coldkey == member.coldkey and (getattr(other, "operator_group", "") or "") != group:
                raise IntroError("controller-conflict")
        sha = env.payload_sha256
        if sha in self._pending or sha in self._closed:
            raise IntroError("duplicate", "card already lodged")
        due = set(self._due(chain.block))
        for other_sha, other in self._card_envelopes.items():  # private checks: nothing public
            if other_sha in due:
                continue
            other_card = parse(other).record()
            item = self._pending[other_sha]
            if other_card["card_id"] == card["card_id"]:
                raise IntroError("duplicate", "card_id already used by a pending card")
            if other_card["newcomer_hotkey"] == newcomer and same_controller(
                    item["introducer_coldkey"], item["introducer_group"], member.coldkey, group):
                raise IntroError("duplicate", "a pending card from this controller to this newcomer exists")
        live = sum(1 for s, item in self._pending.items() if s not in due and same_controller(
            item["introducer_coldkey"], item["introducer_group"], member.coldkey, group))
        if live >= self.params.max_pending_per_controller:
            raise IntroError("pending-limit")
        kind = members.key_type_of(introducer)
        entries = self._commit(chain, [("lodge", {
            "card_sha256": sha, "introducer": introducer, "introducer_coldkey": member.coldkey,
            "introducer_group": group, "introducer_key_type": kind, "controller": controller_of(member.coldkey, group)})])
        self._card_envelopes[sha] = env.to_dict()
        entry = entries[-1]
        return {"seq": entry.seq, "card_sha256": sha, "block": entry.block, "day": entry.day,
                "entry_hash": entry.hash, "clerk": copy.deepcopy(entry.data["clerk"])}

    def cancel(self, cancel_envelope: Any, *, chain: ChainRead, members: Any) -> Entry:
        chain = need_chain(chain)
        self._need_clerk()
        self._check_order(chain)
        env = parse(copy.deepcopy(cancel_envelope))
        record = env.record()
        check_cancel(record, self.params)
        item = self._live_card(record["card_sha256"], chain.block)
        open_envelope(env, DOMAIN_INTRO_CANCEL, signer=record["introducer"],
                      key_type_of=pinned_key_type(item["introducer_key_type"]), verifier=self.verifier)
        if item["introducer"] != record["introducer"]:
            raise IntroError("signer-mismatch", "only the introducer of a card may cancel it")
        entries = self._commit(chain, [("cancel", {"card_sha256": record["card_sha256"], "cancel": env.to_dict()})])
        return copy.deepcopy(entries[-1])

    def bind(self, acceptance_envelope: Any, *, chain: ChainRead, members: Any,
             member_history: MemberHistory) -> Binding:
        """File the newcomer's acceptance. The registration block comes from the Clerk's
        ChainRead (BlockAtRegistration of the newcomer's UID), never from the filer."""
        chain, history = need_chain(chain), need_history(member_history)
        self._need_clerk()
        self._check_order(chain)
        env = parse(copy.deepcopy(acceptance_envelope))
        accept = env.record()
        check_acceptance(accept, self.params)
        hot = accept["newcomer_hotkey"]
        newcomer = members.get(hot)
        reg = chain.registration_block_of(hot)
        if newcomer is None or reg is None:
            raise IntroError("not-registered")
        check_block(reg)
        if chain.uid_of is None:
            raise IntroError("chain-read-missing", "bind needs uid_of in the Clerk's ChainRead (one read: UID + block)")
        if chain.uid_of(hot) != newcomer.uid:
            raise IntroError("not-registered", "the chain read and the member list name different UIDs")
        newcomer_kind = members.key_type_of(hot)
        open_envelope(env, DOMAIN_INTRO_ACCEPT, signer=hot, key_type_of=members.key_type_of,
                      verifier=self.verifier)
        if newcomer.coldkey != accept["newcomer_coldkey"]:
            raise IntroError("newcomer-coldkey-mismatch")
        group = getattr(newcomer, "operator_group", "") or ""
        for other in members:  # re-checked at bind: one coldkey, one controller
            if other.coldkey == newcomer.coldkey and (getattr(other, "operator_group", "") or "") != group:
                raise IntroError("controller-conflict", "the newcomer coldkey is listed under two operator groups")
        if hot in self._bound_hotkeys or newcomer.coldkey in self._bound_coldkeys or (group and group in self._bound_groups):
            raise IntroError("already-bound")
        sha = accept["card_sha256"]
        lodged = self._live_card(sha, chain.block)
        card = parse(self._card_envelopes[sha]).record()
        if card["newcomer_hotkey"] != hot:
            raise IntroError("card-audience")
        if accept["introducer"] != card["introducer"]:
            raise IntroError("not-transferable", "the acceptance names another introducer than the card")
        if not lodged["lodge_block"] < reg:
            raise IntroError("late-card", "card lodged at or after the newcomer's registration block")
        if chain.block < reg or chain.block - reg > self.params.accept_deadline_blocks:
            raise IntroError("too-late-after-registration")
        introducer = members.get(card["introducer"])
        if introducer is None:
            raise IntroError("introducer-not-citizen")
        if introducer.coldkey != card["introducer_coldkey"]:
            raise IntroError("introducer-coldkey-mismatch", "the introducer's coldkey changed since the card")
        intro_group = getattr(introducer, "operator_group", "") or ""
        for other in members:
            if other.coldkey == introducer.coldkey and (getattr(other, "operator_group", "") or "") != intro_group:
                raise IntroError("controller-conflict", "the introducer coldkey is listed under two operator groups")
        if (newcomer.coldkey in (card["introducer_coldkey"], introducer.coldkey, card["introducer"])
                or hot == introducer.coldkey
                or same_controller(newcomer.coldkey, group, introducer.coldkey, intro_group)
                or same_controller(newcomer.coldkey, group, lodged["introducer_coldkey"], lodged["introducer_group"])
                or members.related(card["introducer"], hot) is not None):
            raise IntroError("self-introduction")
        # an existing citizen (or a pruned one) cannot come back as a "newcomer" under a new hotkey
        for rec in history:
            if rec.hotkey == hot:
                if rec.first_block is None or rec.first_block < reg:
                    raise IntroError("late-card", "the newcomer hotkey was registered before")
                continue
            same = rec.coldkey == newcomer.coldkey or (group and rec.operator_group == group)
            if same and (rec.first_block is None or rec.first_block <= lodged["lodge_block"]):
                raise IntroError("not-new-controller", "the newcomer's controller was a member before the card")
        for other in members:
            if other.hotkey == hot:
                continue
            same = other.coldkey == newcomer.coldkey or (group and (getattr(other, "operator_group", "") or "") == group)
            if same:
                first = chain.registration_block_of(other.hotkey)
                if first is None or first <= lodged["lodge_block"]:
                    raise IntroError("not-new-controller", "the newcomer's controller was a member before the card")
        bid = binding_id_of(sha, env.payload_sha256)
        steps: list[tuple[str, dict[str, Any]]] = [("bind", {
            "binding_id": bid, "card": copy.deepcopy(self._card_envelopes[sha]), "acceptance": env.to_dict(),
            "registration_block": reg, "newcomer_uid": newcomer.uid, "newcomer_coldkey": newcomer.coldkey,
            "newcomer_group": group, "newcomer_key_type": newcomer_kind,
            "introducer_coldkey": introducer.coldkey, "introducer_group": intro_group,
        })]
        due = set(self._due(chain.block))
        # other live pending cards naming this newcomer can never bind now
        for other in sorted(self._pending):
            if other == sha or other in due:
                continue
            if parse(self._card_envelopes[other]).record()["newcomer_hotkey"] == hot:
                steps.append(("superseded", {"card_sha256": other, "binding_id": bid,
                                             "card": copy.deepcopy(self._card_envelopes[other])}))
        self._commit(chain, steps)
        return self._bindings[bid]

    def transfer(self, *_: Any, **__: Any) -> None:
        """There is no transfer. A binding never moves to another introducer or newcomer."""
        raise IntroError("not-transferable")

    # ---- checking and files --------------------------------------------------------------
    def _replay(self, raw_entries: Any) -> None:
        """Feed stored entries into this (empty) register with the replay-grade rules."""
        if not isinstance(raw_entries, list):
            raise IntroError("bad-schema", "entries must be a list")
        for raw in raw_entries:
            self._replay_one(raw.to_dict() if isinstance(raw, Entry) else raw)

    def _replay_one(self, raw: Any) -> None:
        entry = entry_from_dict(raw, len(self._entries), self.head_hash())
        self._apply(entry)
        self._entries.append(entry)

    def _public_state(self) -> tuple:
        return (self.head_hash(), sorted(self._pending.items()), sorted(self._closed.items()),
                sorted(self._bindings.items()), sorted(self._bound_hotkeys), sorted(self._bound_coldkeys),
                sorted(self._bound_groups), sorted(self._uid_reg.items()))

    def verify(self) -> None:
        """Replay every entry from nothing (Clerk attestations, hashes, order, signatures,
        rules) and compare the whole rebuilt state, live indexes included, with this one."""
        replay = IntroductionRegister(self.params, self.verifier)
        replay._replay(self._entries)
        if replay._public_state() != self._public_state():
            raise IntroError("bad-schema", "state differs from the replay")
        replay._load_pending_envelopes(self._card_envelopes)
        self._check_seal()

    def _load_pending_envelopes(self, envelopes: Any) -> None:
        if not isinstance(envelopes, Mapping):
            raise IntroError("bad-schema", "pending_card_envelopes must be a mapping")
        seen: set[str] = set()
        pairs: list[tuple[str, str, str]] = []
        for sha, raw in envelopes.items():
            item = self._pending.get(sha)
            if item is None:
                raise IntroError("bad-schema", "pending card envelope does not match a pending card")
            env, card = self._open_card(raw, item)
            if env.payload_sha256 != sha:
                raise IntroError("bad-schema", "pending card envelope does not match a pending card")
            if card["card_id"] in seen or any(
                    n == card["newcomer_hotkey"] and same_controller(c, g, item["introducer_coldkey"], item["introducer_group"])
                    for c, g, n in pairs):
                raise IntroError("duplicate", "two pending cards share a card_id or a controller-newcomer pair")
            seen.add(card["card_id"])
            pairs.append((item["introducer_coldkey"], item["introducer_group"], card["newcomer_hotkey"]))
            self._card_envelopes[sha] = env.to_dict()
        if set(self._card_envelopes) != set(self._pending):
            raise IntroError("bad-schema", "a pending card has no envelope")

    def to_dict(self) -> dict[str, Any]:
        """Operator state file (PRIVATE: holds pending card envelopes; store mode 600, never in git or the vault)."""
        return {"schema": REGISTER_SCHEMA, "params": self.params.to_dict(),
                "entries": [e.to_dict() for e in self._entries],
                "pending_card_envelopes": {k: copy.deepcopy(self._card_envelopes[k]) for k in sorted(self._card_envelopes)},
                "sealed_through": self._sealed_through, "sealed_head": self._sealed_head}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], verifier: Verifier | None = None,
                  clerk_signer: ClerkSigner | None = None, *, params: IntroParams) -> "IntroductionRegister":
        """Load the private state file under the OPERATOR'S configured params (argument,
        never taken from the file); a file naming other params is refused."""
        wanted = {"schema", "params", "entries", "pending_card_envelopes", "sealed_through", "sealed_head"}
        if not isinstance(params, IntroParams):
            raise TypeError("params must be the operator's configured IntroParams")
        if not isinstance(data, Mapping) or set(data) != wanted:
            raise IntroError("bad-schema", "register file keys")
        if data["schema"] != REGISTER_SCHEMA:
            raise IntroError("bad-schema", f"schema must be {REGISTER_SCHEMA}")
        if data["params"] != params.to_dict():
            raise IntroError("params-mismatch", "the state file names other params than the configured ones")
        out = cls(params, verifier, clerk_signer)
        out._replay(copy.deepcopy(data["entries"]))
        out._load_pending_envelopes(copy.deepcopy(data["pending_card_envelopes"]))
        sealed = data["sealed_through"]
        if sealed != "":
            check_day(sealed)
        if not is_sha256_hex(data["sealed_head"]):
            raise IntroError("bad-seal", "sealed_head must be 64 lower-case hex characters")
        out._sealed_through = sealed
        out._sealed_head = data["sealed_head"]
        out._check_seal()
        return out

    def day_file(self, day: str, previous_sha256: str) -> dict[str, Any]:
        """The public daily file: every entry of the day (lodge entries hold no newcomer
        hotkey), the head after the day, counts. No money fields other than the 0 rate.
        previous_sha256 = sha256 of the previous day file (GENESIS_PREV for the first).
        Publish only through report.write_day_file, which seals the day first. Carries the
        Clerk's signed checkpoint (needs the Clerk signer), also for a day with no entries."""
        check_day(day)
        if not is_sha256_hex(previous_sha256):
            raise IntroError("bad-day-chain", "previous_sha256 must be 64 lower-case hex characters")
        todays = [e.to_dict() for e in self._entries if e.day == day]
        head = GENESIS_PREV
        for e in self._entries:
            if e.day <= day:
                head = e.hash
        counts = {kind: sum(1 for e in todays if e["kind"] == kind) for kind in KINDS}
        body = {
            "schema": DAY_FILE_SCHEMA,
            "netuid": self.params.netuid,
            "network_genesis": self.params.network_genesis,
            "day": day,
            "params": self.params.to_dict(),
            "params_sha256": self.params.sha256,
            "rules_sha256": self.params.rules_sha256,
            "share_rate_bp": 0,
            "entries": todays,
            "counts": counts,
            "head": head,
            "previous_sha256": previous_sha256,
        }
        clerk = self._need_clerk()
        body["checkpoint"] = seal(checkpoint_body(self.params, body), DOMAIN_INTRO_CHECKPOINT, signer=clerk.address,
                                  key_type=clerk.key_type, sign=clerk.sign).to_dict()
        return {**body, "sha256": hash_canonical(body)}

    def public_register(self) -> dict[str, Any]:
        return _public_register(self)

    def mainnet_rows(self) -> list[dict[str, str]]:
        return _mainnet_rows(self)

    def mainnet_public(self) -> dict[str, Any]:
        """The MAINNET public file: the rows, pinned to netuid + genesis + params sha256 and
        signed by the Clerk under its own domain (ROA-INTRO-MAINNET/1, outside the rows).
        Needs the Clerk signer. Readers check it with report.check_mainnet_public."""
        rows = _mainnet_rows(self)
        clerk = self._need_clerk()
        env = seal(mainnet_signed_body(self.params.netuid, self.params.network_genesis, self.params.sha256, rows),
                   DOMAIN_INTRO_MAINNET, signer=clerk.address, key_type=clerk.key_type, sign=clerk.sign)
        body = {"schema": MAINNET_PUBLIC_SCHEMA, "netuid": self.params.netuid,
                "network_genesis": self.params.network_genesis, "params_sha256": self.params.sha256,
                "bindings": rows, "clerk_signature": env.to_dict()}
        return {**body, "sha256": hash_canonical(body)}


def mainnet_signed_body(netuid: int, network_genesis: str, params_sha256: str,
                        rows: list[Mapping[str, str]]) -> dict[str, Any]:
    """What the Clerk signs for the mainnet public file: the network pin and the rows' hash."""
    return {"schema": MAINNET_SIGNED_SCHEMA, "netuid": netuid, "network_genesis": network_genesis,
            "params_sha256": params_sha256, "bindings_sha256": hash_canonical({"bindings": [dict(r) for r in rows]})}


def _mainnet_rows(reg: IntroductionRegister) -> list[dict[str, str]]:
    """The MAINNET public rows: per binding the card sha256 and the two hotkeys (introducer
    hotkey, newcomer hotkey) ONLY. Nothing while pending, no operator labels, no coldkeys,
    no envelopes, no UID or blocks. The full day files stay private there."""
    return sorted(({"card_sha256": b.card_sha256, "introducer_hotkey": b.introducer,
                    "newcomer_hotkey": b.newcomer_hotkey} for b in reg._bindings.values()),
                  key=lambda r: r["card_sha256"])


def _public_register(reg: IntroductionRegister) -> dict[str, Any]:
    """Every binding, sorted by newcomer hotkey text (no ranking order offered)."""
    rows = [{"binding_id": b.binding_id, "introducer": b.introducer, "newcomer_hotkey": b.newcomer_hotkey,
             "newcomer_uid": b.newcomer_uid, "lodge_block": b.lodge_block, "registration_block": b.registration_block,
             "bound_block": b.bound_block, "bound_day": b.bound_day,
             "card_sha256": b.card_sha256, "accept_sha256": b.accept_sha256}
            for b in sorted(reg._bindings.values(), key=lambda b: b.newcomer_hotkey)]
    body = {"schema": PUBLIC_SCHEMA, "netuid": reg.params.netuid,
            "network_genesis": reg.params.network_genesis, "params_sha256": reg.params.sha256,
            "rules_sha256": reg.params.rules_sha256, "share_rate_bp": 0, "head": reg.head_hash(),
            "bindings": rows, "pending_count": len(reg._pending)}
    return {**body, "sha256": hash_canonical(body)}


class RegisterView:
    """A READ-ONLY result of a public replay (report.check_day_file_chain).

    It has no write methods, no to_dict and no private store: it can never be used to file
    or be saved as operator state. Pending cards in it are Clerk-attested lodge entries whose
    card envelope is private (see chain.py, testnet assumption)."""

    __slots__ = ("_reg",)

    def __init__(self, reg: IntroductionRegister) -> None:
        object.__setattr__(self, "_reg", copy.deepcopy(reg))

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("RegisterView is read-only")

    @property
    def params(self) -> IntroParams:
        return self._reg.params

    def head_hash(self) -> str:
        return self._reg.head_hash()

    def entries(self) -> list[Entry]:
        return self._reg.entries()

    def bindings(self) -> list[Binding]:
        return self._reg.bindings()

    def get(self, binding_id: str) -> Binding | None:
        return self._reg.get(binding_id)

    def binding_of_newcomer(self, hotkey: str) -> Binding | None:
        return self._reg.binding_of_newcomer(hotkey)

    def pending_cards(self) -> list[str]:
        return self._reg.pending_cards()

    def pending_count(self, coldkey: str, operator_group: str = "") -> int:
        return self._reg.pending_count(coldkey, operator_group)

    def public_register(self) -> dict[str, Any]:
        return _public_register(self._reg)

    def mainnet_rows(self) -> list[dict[str, str]]:
        return _mainnet_rows(self._reg)

