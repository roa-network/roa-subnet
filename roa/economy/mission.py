"""The mission budget: where the owner's emission goes, and the only places it may go.

owner decision 2026-11-13 (A3, owner correction 2026-11-13): the owner keeps ALL owner emission (the
owner slot of the emission split) and NEVER sells it for personal gain or income. It serves
the vision, the mission and the mechanism only. It MAY be sold/converted when the subnet's
mission needs it, but only with a purpose code from the published list (document 24, Annex A),
inside the ONE shared monthly sales cap (CN-OW7) with the Welfare Fund first (CN-OW8), and
every conversion is in this public ledger and the monthly record (CN-OW12).

v3.1 alignment (2026-11-13, ALIGN-REPORT C1-C3 and owner decisions #5947 Q1-Q2, #5968):

    purposes  ONE published list for sales and for transfers in kind, each purpose with its
              envelope (doc 24 Annex A; CN-OW2..OW5): infrastructure, judges, Verifiers ->
              operations; seeded work -> seeding; PR -> pr; the Treasury, the buyback and
              the Welfare Fund -> treasury.
    cap       one shared monthly cap for all sales by the Republic's own accounts. The
              Welfare Fund's voted conversions have the FIRST claim: the month's Welfare
              claim is published here (welfare_claim, 0 if none) before any owner-side sale,
              and the owner side uses only cap - claim - what it already sold that month.
    gate      no owner-side sale before the sales gate is open (#5968 item 5; doc 24 3.7):
              the published purpose list (its hash must be this code's list), the published
              cap rule, the risk memo (the review's LQ-2 finding) on file, and the owner's
              written OK. Since owner decision #6039 f (2026-11-13) a transfer in kind to a
              PERSON, and the move into the seed budget (which pays persons in alpha), wait
              for the same gate: nobody is paid in alpha before it; people wait. Transfers to
              the Treasury's own accounts do not wait. The gate also names the hash of the
              testnet evidence for the mission key (#6039 a, runbook T18a): only the minimum
              lock that protects ownership stays on the owner hotkey, and this book is the
              separate, unlocked mission key under the same owner coldkey.
    linked    "owner-linked persons" (#5968 item 4; doc 24 Annex B): the owner-key holder,
              the interim holder, their family and household, their employer and employees,
              bodies they control, the CONTRIBUTORS, and anyone linked to a contributor or
              acting for any of them. Nothing is ever paid to them; the monthly line "paid to
              owner-linked persons" must read 0. A contributor's logged cash cost is recorded
              as a contribution and never repaid from any ROA source (#5947 Q2, #5968 item 3).
    record    every spend/sale/transfer carries purpose, envelope, amount, block and the
              class of its recipient (CN-OW12).

v3.1 fix pass (2026-11-13, audits O1, O2, O3, OA-5, X6):

    cap read  the shared cap is no longer one fixed number: each month's cap is a cap entry
              in this hash chain - the pool reading (block, alpha and TAO reserves) and the
              units it allows (economy/salescap.py: the sale that moves the price 5%,
              about 2.6% of the alpha reserve), never more than the configured ceiling
              (shared_monthly_cap_units; 0 = no sales). Each month is checked against its
              own entry; no cap entry = nothing is sold or paid in kind to persons.
    in kind   a transfer in kind to a PERSON (Verifier, outside Supplier, vendor) counts on
              the owner side of the same cap, after the month's Welfare claim, in the same
              records: a recipient may sell what it receives. Transfers to the Treasury's
              own accounts and to the seed budget do not count (they are not sales).
              Owner decision #6039 f (2026-11-13), audit O4 closed: the first transfer in kind
              to a person waits for the sales gate, like the first sale.
    list      the owner-linked list is committed into the chain (commit_owner_linked: the
              addresses added and removed, the hash of the whole list); no spend or
              conversion before the list in force is committed; a list edited on paper, or a
              removal, shows (verify replays every commit). The signed head carries the hash
              of the committed list and the last cap entry.

What that means in this package, said plainly:

    in      owner emission arrives as the subnet's own alpha, seen on chain. Nothing
            else ever enters this budget, and no other asset is ever held in it.
    out     only four ways:
              spend    paid in kind to a recipient for a listed purpose, naming the decision
              to-seed  moved to the seed budget, to pay seeded tasks in alpha (seeding)
              burn     burned on chain
              convert  sold/swapped on chain for a listed purpose, inside the owner side's
                       remainder of the shared cap, after the gate, proceeds to a named
                       non-owner-linked payee
    never   sold for personal gain or income; lent, pledged or used as collateral; paid
            (in alpha or in proceeds) to the owner, the interim holder, a contributor or
            anyone linked to them. sell()/swap()/lend()/pledge() only refuse; the one way
            to convert is convert(), which checks gate, purpose, cap and payee.

Every entry names the one before it (a hash chain). The head is signed (domain
ROA-MISSION/1) and carried in the monthly record, so anyone can check that the budget
only ever received owner emission and only ever paid it out for the mission.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from roa.common.canonical import hash_canonical
from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58
from roa.economy import salescap as SC
from roa.economy import signed as S

ENTRY_SCHEMA = "roa.mission-entry/1"
HEAD_SCHEMA = "roa.mission-head/2"
BOOK_SCHEMA = "roa.mission-budget/4"  # /4: the sales gate names the mission-key testnet evidence (an owner ruling)
KIND_RECEIVE = "receive"
KIND_SPEND = "spend"
KIND_TO_SEED = "to-seed"
KIND_BURN = "burn"
KIND_CONVERT = "convert"
KIND_WELFARE_CLAIM = "welfare-claim"  # the month's Welfare claim on the shared cap (no units move)
KIND_SALES_GATE = "sales-gate"  # the gate before the first owner-side sale (no units move)
KIND_CAP = "cap"  # the month's shared cap read from the pool (no units move; v3.1 fix pass O1/O3)
KIND_LIST = "owner-linked-list"  # the owner-linked list committed into the chain (no units move; O1)
KINDS = (KIND_RECEIVE, KIND_SPEND, KIND_TO_SEED, KIND_BURN, KIND_CONVERT, KIND_WELFARE_CLAIM, KIND_SALES_GATE, KIND_CAP, KIND_LIST)
_NO_MOVE = (KIND_WELFARE_CLAIM, KIND_SALES_GATE, KIND_CAP, KIND_LIST)
_CAP_FIELDS = {"month", "block", "alpha_reserve_units", "tao_reserve_rao", "move_bp", "cap_units"}
_LIST_FIELDS = {"added", "removed", "list_sha256", "count"}

# The four envelopes of the Owner slot (CN-OW2..OW5; doc 24 3.6).
ENVELOPE_TREASURY = "treasury"  # the weekly transfer to the Treasury (5 of 15 points)
ENVELOPE_SEEDING = "seeding"  # job seeding (4)
ENVELOPE_PR = "pr"  # PR and marketing (3)
ENVELOPE_OPERATIONS = "operations"  # operations (3)
ENVELOPES = (ENVELOPE_TREASURY, ENVELOPE_SEEDING, ENVELOPE_PR, ENVELOPE_OPERATIONS)

# The published purpose list (document 24, Annex A [proposed list]): purpose -> envelope.
# A purpose not on this list is added only by publishing the new list before the first sale
# under it (the sales gate then records the new list's hash).
PURPOSES: dict[str, str] = {
    "mission:infrastructure": ENVELOPE_OPERATIONS,  # servers, storage, chain access
    "mission:judges": ENVELOPE_OPERATIONS,  # the judges' model calls
    "mission:verifiers": ENVELOPE_OPERATIONS,  # Verifier stipends
    "mission:seeding": ENVELOPE_SEEDING,  # seeded jobs, anchor-job bounties to outside Suppliers, judging seeded work
    "mission:pr": ENVELOPE_PR,  # PR and marketing (after the name gate), PR bounties
    "mission:treasury": ENVELOPE_TREASURY,  # the weekly transfer to the Treasury
    "mission:buyback": ENVELOPE_TREASURY,  # a need of the buyback that a published decision names
    "mission:welfare": ENVELOPE_TREASURY,  # a need of the Welfare Fund that a published decision names
}
CONVERSION_PURPOSES = tuple(PURPOSES)  # sales/conversions
SPEND_PURPOSES = tuple(PURPOSES)  # transfers in kind: the same list
PURPOSE_BURN = "mission:burn"  # not a transfer to anyone: alpha destroyed (no envelope)

# The class of a recipient, shown on every outgoing entry (CN-OW12).
RECIPIENT_TREASURY = "treasury"  # the Treasury's own accounts (incl. the buyback and the Welfare Fund)
RECIPIENT_SEED_BUDGET = "seed-budget"  # the seed budget (escrow treasury:seed): to_seed only
RECIPIENT_VERIFIER = "verifier"
RECIPIENT_SUPPLIER = "supplier"  # an outside Supplier (anchor jobs, seeded work, bounties)
RECIPIENT_VENDOR = "vendor"  # infrastructure, the judges' model providers, PR vendors
RECIPIENT_CLASSES = (RECIPIENT_TREASURY, RECIPIENT_SEED_BUDGET, RECIPIENT_VERIFIER, RECIPIENT_SUPPLIER, RECIPIENT_VENDOR)
#: Transfers in kind to these classes count on the owner side of the shared cap (v3.1 fix pass, O2).
PERSON_CLASSES = (RECIPIENT_VERIFIER, RECIPIENT_SUPPLIER, RECIPIENT_VENDOR)

# Who counts as owner-linked (an owner ruling item 4; doc 24 Annex B). The list itself is supplied by the
# owner and published; the code refuses every payment to an address on it.
OWNER_LINKED_DEFINITION = (
    "the owner-key holder and the interim holder; their family and household; their employer and "
    "employees; bodies they control; the contributors; anyone linked to a contributor; anyone acting for any of them"
)

_ASSET = re.compile(r"^(TAO|ALPHA:\d{1,5}|[A-Z][A-Z0-9]{1,9})$")
ZERO_HASH = "0" * 64
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EXTRINSIC = re.compile(r"^0x[0-9a-f]{64}$")
_DECISION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/#-]{0,79}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_MAX_NOTE = 300


def purposes_sha256() -> str:
    """The hash of the published purpose list (purpose -> envelope). The sales gate must name it."""
    return hash_canonical({"schema": "roa.mission-purposes/1", "purposes": dict(sorted(PURPOSES.items()))})


def owner_linked_sha256(addresses: Iterable[str]) -> str:
    """The hash of an owner-linked list (contributors included), as committed into the chain."""
    return hash_canonical({"schema": "roa.owner-linked-list/1", "addresses": sorted(set(addresses))})


class MissionError(RoaError):
    """The mission budget refused an entry. Nothing was written."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise MissionError(message)


def _units(value: Any, zero_ok: bool = False) -> int:
    low = 0 if zero_ok else 1
    _need(isinstance(value, int) and not isinstance(value, bool) and low <= value < 2**63, "an amount is a whole number of base units above zero")
    return value


def _day(value: Any) -> str:
    _need(isinstance(value, str) and bool(_DAY.match(value)), "a day is written YYYY-MM-DD")
    return value


def _chain(ref: Any) -> dict[str, Any]:
    _need(isinstance(ref, Mapping) and set(ref) == {"block", "extrinsic_hash"}, "a chain reference holds exactly block and extrinsic_hash")
    block, extrinsic = ref["block"], ref["extrinsic_hash"]
    _need(isinstance(block, int) and not isinstance(block, bool) and block >= 0, "block is a whole number")
    _need(isinstance(extrinsic, str) and bool(_EXTRINSIC.match(extrinsic)), "extrinsic_hash is 0x and 64 lower-case hex characters")
    return {"block": block, "extrinsic_hash": extrinsic}


def _decision(value: Any) -> str:
    _need(isinstance(value, str) and bool(_DECISION.match(value)), "a payment names the decision that allows it")
    return value


def _sha(value: Any, what: str) -> str:
    _need(isinstance(value, str) and bool(_SHA.match(value)), f"{what} is a sha256 in 64 lower-case hex characters")
    return value


def _recipient_class(value: Any) -> str:
    _need(value in RECIPIENT_CLASSES, "the class of the recipient is one of: " + ", ".join(RECIPIENT_CLASSES))
    return value


@dataclass(frozen=True)
class Entry:
    seq: int
    kind: str
    units: int
    day: str
    purpose: str | None
    recipient: str | None
    decision: str | None
    chain: dict[str, Any] | None
    note: str
    prev: str
    hash: str
    proceeds: dict[str, Any] | None = None
    envelope: str | None = None
    recipient_class: str | None = None
    gate: dict[str, Any] | None = None

    def body(self) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if self.proceeds is not None:
            extra["proceeds"] = self.proceeds
        if self.gate is not None:
            extra["gate"] = self.gate
        return {
            **extra,
            "schema": ENTRY_SCHEMA,
            "seq": self.seq,
            "kind": self.kind,
            "units": self.units,
            "day": self.day,
            "purpose": self.purpose,
            "envelope": self.envelope,
            "recipient": self.recipient,
            "recipient_class": self.recipient_class,
            "decision": self.decision,
            "chain": self.chain,
            "note": self.note,
            "prev": self.prev,
        }

    @property
    def block(self) -> int | None:
        return None if self.chain is None else self.chain["block"]

    def to_dict(self) -> dict[str, Any]:
        return {**self.body(), "hash": self.hash}


class MissionBudget:
    """The owner-emission ledger. Alpha of one subnet only."""

    def __init__(
        self,
        netuid: int,
        owner_linked: Iterable[str] = (),
        shared_monthly_cap_units: int = 0,
        contributors: Iterable[str] = (),
    ) -> None:
        _need(isinstance(netuid, int) and not isinstance(netuid, bool) and 0 < netuid <= 65535, "netuid must be 1..65535")
        _need(isinstance(shared_monthly_cap_units, int) and not isinstance(shared_monthly_cap_units, bool) and 0 <= shared_monthly_cap_units < 2**63,
              "the shared monthly sales cap is a whole number of base units (0 = no sales)")  # fmt: skip
        # CN-OW7: the ONE pool-impact cap (5 points of 100 a month) for ALL sales by the Republic's own
        # accounts, Welfare conversions first (CN-OW8). v3.1 fix pass (O1/O3): each month's cap is the
        # month's cap entry read from the pool (set_month_cap); this configured number is only a CEILING
        # on it (0 = no sales at all), in base units of alpha.
        self.shared_monthly_cap_units = shared_monthly_cap_units
        self.netuid = netuid
        self.asset = f"ALPHA:{netuid}"
        linked, givers = set(owner_linked), set(contributors)
        for address in linked | givers:
            _need(is_valid_ss58(address), "an owner-linked address or a contributor must be a valid address")
        self._contributors = frozenset(givers)
        self._owner_linked = frozenset(linked | givers)  # contributors are owner-linked (an owner ruling item 4)
        self._entries: list[Entry] = []
        self._balance = 0
        self._seen: set[str] = set()

    # ------------------------------------------------------------------ reading

    @property
    def balance(self) -> int:
        return self._balance

    @property
    def entries(self) -> tuple[Entry, ...]:
        return tuple(self._entries)

    @property
    def owner_linked(self) -> frozenset[str]:
        return self._owner_linked

    def head_hash(self) -> str:
        return self._entries[-1].hash if self._entries else ZERO_HASH

    def converted_in_month(self, month: str) -> int:
        """Owner-side sales in one month (YYYY-MM)."""
        return sum(e.units for e in self._entries if e.kind == KIND_CONVERT and e.day.startswith(month + "-"))

    def in_kind_to_persons_in_month(self, month: str) -> int:
        """Owner alpha paid in kind to persons (Verifiers, outside Suppliers, vendors) in one month (O2)."""
        return sum(
            e.units for e in self._entries
            if e.kind == KIND_SPEND and e.recipient_class in PERSON_CLASSES and e.day.startswith(month + "-")
        )  # fmt: skip

    def owner_side_used(self, month: str) -> int:
        """The owner side's use of the shared cap in a month: sales plus transfers in kind to persons."""
        return self.converted_in_month(month) + self.in_kind_to_persons_in_month(month)

    def cap_entry(self, month: str) -> dict[str, Any] | None:
        """The month's pool reading and the cap it allows (the cap entry), or None."""
        caps = [e.gate for e in self._entries if e.kind == KIND_CAP and e.gate and e.gate["month"] == month]
        return dict(caps[-1]) if caps else None

    def month_cap(self, month: str) -> int:
        """The month's shared cap: the pool reading's units, never above the configured ceiling; 0 without a reading."""
        entry = self.cap_entry(month)
        return 0 if entry is None else min(entry["cap_units"], self.shared_monthly_cap_units)

    def committed_owner_linked(self) -> frozenset[str] | None:
        """The owner-linked list as committed in the chain (None = never committed)."""
        listed: set[str] | None = None
        for entry in self._entries:
            if entry.kind == KIND_LIST and entry.gate:
                listed = (set() if listed is None else listed) | set(entry.gate["added"])
                listed -= set(entry.gate["removed"])
        return None if listed is None else frozenset(listed)

    def owner_linked_committed(self) -> bool:
        """The list in force (contributors included) is the last committed list."""
        return self.committed_owner_linked() == self._owner_linked

    def welfare_claim_for(self, month: str) -> int | None:
        """The month's Welfare claim on the shared cap (the latest one published), or None."""
        claims = [e.units for e in self._entries if e.kind == KIND_WELFARE_CLAIM and e.day.startswith(month + "-")]
        return claims[-1] if claims else None

    def owner_side_headroom(self, month: str) -> int:
        """What the owner side may still sell or pay in kind to persons this month:
        the month's cap - Welfare claim - owner-side use so far (CN-OW8; v3.1 fix pass O2/O3)."""
        claim = self.welfare_claim_for(month)
        if claim is None:
            return 0
        return max(0, self.month_cap(month) - claim - self.owner_side_used(month))

    def sales_gate(self) -> dict[str, Any] | None:
        gates = [e.gate for e in self._entries if e.kind == KIND_SALES_GATE]
        return gates[-1] if gates else None

    def sales_gate_open(self) -> bool:
        gate = self.sales_gate()
        return gate is not None and gate["purpose_list_sha256"] == purposes_sha256()

    # ------------------------------------------------------------------ writing

    def _post(self, kind: str, units: int, day: str, *, purpose=None, recipient=None, decision=None, chain=None, note: str = "",
              proceeds=None, recipient_class=None, gate=None) -> Entry:  # fmt: skip
        _need(kind in KINDS, "unknown kind of mission entry")
        _need(isinstance(note, str) and len(note) <= _MAX_NOTE, f"a note is at most {_MAX_NOTE} characters")
        if chain is not None:
            _need(chain["extrinsic_hash"] not in self._seen, "this chain transfer is already entered")
        delta = 0 if kind in _NO_MOVE else units if kind == KIND_RECEIVE else -units
        _need(self._balance + delta >= 0, "the mission budget does not hold that much")
        envelope = PURPOSES.get(purpose) if purpose is not None else None
        partial = Entry(len(self._entries), kind, units, day, purpose, recipient, decision, chain, note, self.head_hash(), "", proceeds,
                        envelope, recipient_class, gate)  # fmt: skip
        entry = Entry(**{**partial.__dict__, "hash": hash_canonical(partial.body())})
        self._entries.append(entry)
        self._balance += delta
        if chain is not None:
            self._seen.add(chain["extrinsic_hash"])
        return entry

    def receive(self, units: int, chain_ref: Mapping[str, Any], day: str, note: str = "") -> Entry:
        """Owner emission arrived, seen on chain. The only way in."""
        return self._post(KIND_RECEIVE, _units(units), _day(day), chain=_chain(chain_ref), note=note)

    def add_owner_linked(self, addresses: Iterable[str], *, contributors: bool = False) -> None:
        """Add persons to the owner-linked list (in memory). Commit the list before the next spend or sale."""
        added = set(addresses)
        for address in added:
            _need(is_valid_ss58(address), "an owner-linked address or a contributor must be a valid address")
        if contributors:
            self._contributors = frozenset(self._contributors | added)
        self._owner_linked = frozenset(self._owner_linked | added)

    def remove_owner_linked(self, addresses: Iterable[str]) -> None:
        """Take persons off the list (in memory, e.g. a mistaken entry). The next commit shows the removal."""
        gone = set(addresses)
        self._contributors = frozenset(self._contributors - gone)
        self._owner_linked = frozenset(self._owner_linked - gone)

    def commit_owner_linked(self, day: str, note: str = "") -> Entry:
        """Commit the owner-linked list in force into the chain (v3.1 fix pass, O1): what was added and
        removed since the last commit, and the hash of the whole list. A removal stays visible."""
        before = self.committed_owner_linked()
        now = set(self._owner_linked)
        _need(before is None or set(before) != now, "the owner-linked list has not changed since its last commit")
        previous = set() if before is None else set(before)
        gate = {
            "added": sorted(now - previous),
            "removed": sorted(previous - now),
            "list_sha256": owner_linked_sha256(now),
            "count": len(now),
        }
        return self._post(KIND_LIST, 0, _day(day), note=note, gate=gate)

    def set_month_cap(self, month: str, block: int, alpha_reserve_units: int, tao_reserve_rao: int, day: str, note: str = "",
                      move_bp: int = SC.MOVE_BP) -> Entry:  # fmt: skip
        """Publish the month's pool reading and the shared cap it allows (v3.1 fix pass, O1/O3). One per
        month, on a day of that month, before the month's Welfare claim."""
        day = _day(day)
        _need(isinstance(month, str) and day[:7] == month, "the cap entry is made on a day of its own month")
        _need(self.cap_entry(month) is None, "this month already has its cap entry")
        _need(self.welfare_claim_for(month) is None and self.owner_side_used(month) == 0,
              "the cap entry comes before the month's Welfare claim and before any sale")  # fmt: skip
        _need(isinstance(block, int) and not isinstance(block, bool) and block >= 0, "block is a whole number")
        _units(alpha_reserve_units)
        _units(tao_reserve_rao)
        try:
            cap_units = SC.cap_units_from_pool(alpha_reserve_units, move_bp)
        except ValueError as exc:
            raise MissionError(str(exc)) from None
        gate = {"month": month, "block": block, "alpha_reserve_units": alpha_reserve_units, "tao_reserve_rao": tao_reserve_rao,
                "move_bp": move_bp, "cap_units": cap_units}  # fmt: skip
        return self._post(KIND_CAP, 0, day, note=note, gate=gate)

    def spend(self, units: int, purpose: str, recipient: str, decision: str, chain_ref: Mapping[str, Any], day: str, note: str = "",
              *, recipient_class: str) -> Entry:  # fmt: skip
        """Pay alpha in kind to a recipient for a listed purpose (doc 24 Annex A). To a person (Verifier,
        outside Supplier, vendor) it counts on the owner side of the shared cap, Welfare first (O2), and it waits for
        the sales gate (#6039 f)."""
        _need(purpose in SPEND_PURPOSES, "owner emission is spent on a listed mission purpose only: " + ", ".join(SPEND_PURPOSES))
        _need(is_valid_ss58(recipient), "the recipient must be a valid address")
        _need(recipient not in self._owner_linked, "owner emission is never paid to the owner, a contributor or anyone linked to them (no personal gain)")
        _need(self.owner_linked_committed(), "commit the owner-linked list in force (commit_owner_linked) before paying anyone")
        units, day, recipient_class = _units(units), _day(day), _recipient_class(recipient_class)
        if recipient_class in PERSON_CLASSES:
            month = day[:7]
            _need(self.sales_gate() is not None,
                  "no alpha is paid to a person before the sales gate (#6039 f): published purpose list and cap rule, risk memo on file, "
                  "the owner's written OK and the mission-key testnet evidence")  # fmt: skip
            _need(self.sales_gate_open(), "the purpose list changed since the sales gate: publish the new list (a new gate entry) first")
            _need(self.welfare_claim_for(month) is not None,
                  "Welfare first (CN-OW8): publish this month's Welfare claim (0 if none) before a transfer in kind to a person")  # fmt: skip
            _need(units <= self.owner_side_headroom(month),
                  f"over the owner side's remainder of the shared cap ({self.owner_side_headroom(month)} units left this month): "
                  "a transfer in kind to a person counts like a sale")  # fmt: skip
        return self._post(
            KIND_SPEND, units, day, purpose=purpose, recipient=recipient,
            decision=_decision(decision), chain=_chain(chain_ref), note=note, recipient_class=recipient_class,
        )  # fmt: skip

    def to_seed(self, units: int, decision: str, day: str, note: str = "") -> Entry:
        """Move alpha to the seed budget, to pay seeded tasks in alpha (escrow treasury:seed; envelope seeding).
        The seed budget pays persons in alpha, so the move waits for the sales gate (#6039 f)."""
        _need(self.sales_gate() is not None,
              "the seed budget pays persons in alpha, so no alpha moves there before the sales gate (#6039 f)")  # fmt: skip
        _need(self.sales_gate_open(), "the purpose list changed since the sales gate: publish the new list (a new gate entry) first")
        return self._post(KIND_TO_SEED, _units(units), _day(day), purpose="mission:seeding", decision=_decision(decision), note=note,
                          recipient_class=RECIPIENT_SEED_BUDGET)  # fmt: skip

    def burn(self, units: int, chain_ref: Mapping[str, Any], day: str, note: str = "") -> Entry:
        """Alpha burned on chain."""
        return self._post(KIND_BURN, _units(units), _day(day), purpose=PURPOSE_BURN, chain=_chain(chain_ref), note=note)

    def welfare_claim(self, units: int, decision: str, day: str, note: str = "") -> Entry:
        """Publish the month's Welfare claim on the shared cap (CN-OW8): the units of alpha the month's
        voted Welfare spends need converted (0 if none). It must come before any owner-side sale in that
        month; a later claim for the same month replaces the earlier one."""
        units, day = _units(units, zero_ok=True), _day(day)
        _need(units <= self.month_cap(day[:7]), "the Welfare claim is larger than the month's shared cap (publish the month's cap entry first)")
        return self._post(KIND_WELFARE_CLAIM, units, day, decision=_decision(decision), note=note)

    def open_sales_gate(self, purpose_list_sha256: str, cap_rule_sha256: str, risk_memo_sha256: str, owner_ok: str, day: str,
                        note: str = "", *, mission_key_test_sha256: str) -> Entry:  # fmt: skip
        """Open the gate before the first owner-side sale (#5968 item 5; doc 24 3.7): the published purpose
        list (must be this code's list), the published cap rule, the risk memo (the review's LQ-2 finding)
        on file, the owner's written OK (a reference to it), and the hash of the testnet evidence that the
        minimum lock on the owner hotkey leaves the separate mission key free (#6039 a, runbook T18a). Since
        #6039 f no transfer in kind to a person and no move to the seed budget comes before this gate."""
        _need(_sha(purpose_list_sha256, "the purpose list hash") == purposes_sha256(),
              "the purpose list named by the gate is not the published list in this code (publish it first)")  # fmt: skip
        gate = {
            "purpose_list_sha256": purpose_list_sha256,
            "cap_rule_sha256": _sha(cap_rule_sha256, "the cap rule hash"),
            "risk_memo_sha256": _sha(risk_memo_sha256, "the risk memo hash"),
            "owner_ok": _decision(owner_ok),
            "mission_key_test_sha256": _sha(mission_key_test_sha256, "the mission-key testnet evidence hash"),
        }
        return self._post(KIND_SALES_GATE, 0, _day(day), decision=gate["owner_ok"], note=note, gate=gate)

    def convert(self, units: int, purpose: str, payee: str, proceeds_asset: str, proceeds_units: int, decision: str,
                chain_ref: Mapping[str, Any], day: str, note: str = "", *, recipient_class: str) -> Entry:  # fmt: skip
        """Sell/convert owner alpha for a published purpose, inside the owner side's remainder of the shared cap."""
        _need(self.sales_gate() is not None,
              "the first owner-side sale waits for the sales gate: published purpose list and cap rule, risk memo on file, the owner's written OK (#5968)")  # fmt: skip
        _need(self.sales_gate_open(), "the purpose list changed since the sales gate: publish the new list (a new gate entry) first")
        _need(purpose in CONVERSION_PURPOSES, "owner alpha is converted only with a published mission purpose code: " + ", ".join(CONVERSION_PURPOSES))
        _need(is_valid_ss58(payee), "the payee must be a valid address")
        _need(payee not in self._owner_linked, "owner emission is never sold for the owner, a contributor or anyone linked to them (no personal gain or income)")
        _need(self.owner_linked_committed(), "commit the owner-linked list in force (commit_owner_linked) before any sale")
        units, day = _units(units), _day(day)
        _need(isinstance(proceeds_asset, str) and bool(_ASSET.match(proceeds_asset)) and proceeds_asset != self.asset, "the proceeds asset must be another named asset")
        proceeds_units = _units(proceeds_units)
        recipient_class = _recipient_class(recipient_class)
        month = day[:7]
        _need(self.welfare_claim_for(month) is not None,
              "Welfare first (CN-OW8): publish this month's Welfare claim on the shared cap (0 if none) before an owner-side sale")  # fmt: skip
        _need(units <= self.owner_side_headroom(month),
              f"over the owner side's remainder of the shared cap ({self.owner_side_headroom(month)} units left this month after the Welfare claim)")  # fmt: skip
        return self._post(
            KIND_CONVERT, units, day, purpose=purpose, recipient=payee, decision=_decision(decision),
            chain=_chain(chain_ref), note=note, proceeds={"asset": proceeds_asset, "units": proceeds_units}, recipient_class=recipient_class,
        )  # fmt: skip

    def sell(self, *args: Any, **kwargs: Any) -> None:
        """No sale for personal gain or income. Mission conversions go through convert()."""
        raise MissionError("owner emission is never sold for personal gain or income; mission conversions use convert() with a purpose code inside the shared cap (A3)")

    swap = sell

    def lend(self, *args: Any, **kwargs: Any) -> None:
        raise MissionError("owner emission is never lent, pledged or used as collateral (A3)")

    pledge = lend

    def repay_contribution(self, *args: Any, **kwargs: Any) -> None:
        """A contributor's logged cash cost is a contribution: never repaid from the Owner slot (#5947 Q2, #5968 item 3)."""
        raise MissionError("a contributor's logged cost is recorded as a contribution and never repaid from any ROA source (#5947 Q2, #5968)")

    # ------------------------------------------------------------------ checking and publishing

    def verify(self) -> None:
        previous, balance, seen = ZERO_HASH, 0, set()
        owner_sold: dict[str, int] = {}
        claim: dict[str, int] = {}
        gate: dict[str, Any] | None = None
        caps: dict[str, int] = {}
        listed: set[str] | None = None
        for index, entry in enumerate(self._entries):
            _need(entry.seq == index, "the entries are not numbered in order")
            _need(entry.prev == previous, "an entry does not name the one before it")
            _need(entry.hash == hash_canonical(entry.body()), "an entry's hash does not match its body")
            _need(entry.kind in KINDS, "unknown kind of mission entry")
            if entry.purpose is not None and entry.purpose != PURPOSE_BURN:
                _need(entry.envelope == PURPOSES.get(entry.purpose), "an entry's envelope is not its purpose's envelope")
            if entry.kind == KIND_LIST:
                _need(isinstance(entry.gate, Mapping) and set(entry.gate) == _LIST_FIELDS, "an owner-linked list entry is incomplete")
                before = set() if listed is None else listed
                added, removed = set(entry.gate["added"]), set(entry.gate["removed"])
                _need(not (added & before) and removed <= before, "an owner-linked list entry adds a listed person or removes an unlisted one")
                listed = (before | added) - removed
                _need(entry.gate["list_sha256"] == owner_linked_sha256(listed) and entry.gate["count"] == len(listed),
                      "an owner-linked list entry's hash does not match the list it builds")  # fmt: skip
            if entry.kind == KIND_CAP:
                _need(isinstance(entry.gate, Mapping) and set(entry.gate) == _CAP_FIELDS, "a cap entry is incomplete")
                month = entry.gate["month"]
                _need(month == entry.day[:7] and month not in caps and month not in claim, "a cap entry is out of place (one per month, before its Welfare claim)")
                try:
                    again = SC.cap_units_from_pool(entry.gate["alpha_reserve_units"], entry.gate["move_bp"])
                except ValueError:
                    again = -1
                _need(again == entry.gate["cap_units"], "a cap entry's units do not follow from its pool reading")
                caps[month] = min(entry.gate["cap_units"], self.shared_monthly_cap_units)
            if entry.kind == KIND_SPEND:
                _need(entry.purpose in SPEND_PURPOSES and entry.recipient not in self._owner_linked and entry.recipient_class in RECIPIENT_CLASSES,
                      "a spend breaks the mission rule")  # fmt: skip
                _need(listed is not None and entry.recipient not in listed, "a spend was entered before the owner-linked list was committed, or to a listed person")
                if entry.recipient_class in PERSON_CLASSES:
                    month = entry.day[:7]
                    _need(gate is not None, "a transfer in kind to a person was entered before the sales gate was open (#6039 f)")
                    _need(month in claim, "a transfer in kind to a person was entered before the month's Welfare claim (Welfare first)")
                    owner_sold[month] = owner_sold.get(month, 0) + entry.units
                    _need(owner_sold[month] + claim[month] <= caps.get(month, 0),
                          "owner-side sales and transfers in kind in a month exceed the shared cap left after the Welfare claim")  # fmt: skip
            if entry.kind == KIND_TO_SEED:
                _need(gate is not None, "a move to the seed budget was entered before the sales gate was open (#6039 f)")
            if entry.kind == KIND_WELFARE_CLAIM:
                _need(entry.units <= caps.get(entry.day[:7], 0), "a Welfare claim exceeds the month's shared cap")
                claim[entry.day[:7]] = entry.units
            if entry.kind == KIND_SALES_GATE:
                _need(isinstance(entry.gate, Mapping) and set(entry.gate) == {"purpose_list_sha256", "cap_rule_sha256", "risk_memo_sha256", "owner_ok", "mission_key_test_sha256"},
                      "a sales gate entry is incomplete")  # fmt: skip
                gate = dict(entry.gate)
            if entry.kind == KIND_CONVERT:
                _need(entry.purpose in CONVERSION_PURPOSES and entry.recipient not in self._owner_linked and entry.proceeds is not None
                      and entry.recipient_class in RECIPIENT_CLASSES, "a conversion breaks the mission rule")  # fmt: skip
                _need(gate is not None, "a conversion was entered before the sales gate was open")
                _need(listed is not None and entry.recipient not in listed, "a conversion was entered before the owner-linked list was committed, or to a listed person")
                month = entry.day[:7]
                _need(month in claim, "a conversion was entered before the month's Welfare claim (Welfare first)")
                owner_sold[month] = owner_sold.get(month, 0) + entry.units
                _need(owner_sold[month] + claim[month] <= caps.get(month, 0),
                      "owner-side sales and transfers in kind in a month exceed the shared cap left after the Welfare claim")  # fmt: skip
            if entry.chain is not None:
                _need(entry.chain["extrinsic_hash"] not in seen, "a chain transfer is entered twice")
                seen.add(entry.chain["extrinsic_hash"])
            if entry.kind not in _NO_MOVE:
                balance += entry.units if entry.kind == KIND_RECEIVE else -entry.units
            _need(balance >= 0, "the budget went below zero")
            previous = entry.hash
        _need(balance == self._balance, "the balance does not match the entries")
        _need(listed is None or listed == set(self._owner_linked),
              "the owner-linked list differs from the last committed list (commit it, or the file was edited)")  # fmt: skip

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": BOOK_SCHEMA,
            "netuid": self.netuid,
            "asset": self.asset,
            "owner_linked": sorted(self._owner_linked - self._contributors),
            "contributors": sorted(self._contributors),
            "owner_linked_definition": OWNER_LINKED_DEFINITION,
            "shared_monthly_cap_units": self.shared_monthly_cap_units,
            "purposes_sha256": purposes_sha256(),
            "entries": [entry.to_dict() for entry in self._entries],
            "head": self.head_hash(),
            "balance": self._balance,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "MissionBudget":
        _need(isinstance(raw, Mapping) and raw.get("schema") == BOOK_SCHEMA, f"not a {BOOK_SCHEMA} file")
        book = cls(raw["netuid"], raw.get("owner_linked", ()), raw.get("shared_monthly_cap_units", 0), raw.get("contributors", ()))
        _need(raw.get("asset") == book.asset, "the file names another asset")
        for item in raw["entries"]:
            fields = {key: item[key] for key in ("seq", "kind", "units", "day", "purpose", "recipient", "decision", "chain", "note", "prev", "hash")}
            entry = Entry(**fields, proceeds=item.get("proceeds"), envelope=item.get("envelope"), recipient_class=item.get("recipient_class"),
                          gate=item.get("gate"))  # fmt: skip
            book._entries.append(entry)
            if entry.kind not in _NO_MOVE:
                book._balance += entry.units if entry.kind == KIND_RECEIVE else -entry.units
            if entry.chain is not None:
                book._seen.add(entry.chain["extrinsic_hash"])
        book.verify()
        _need(raw.get("head") == book.head_hash() and raw.get("balance") == book.balance, "the file's head or balance does not match its entries")
        return book

    def month_summary(self, month: str) -> dict[str, Any]:
        """What the budget did in one month (YYYY-MM), for the monthly record (CN-OW12)."""
        _need(isinstance(month, str) and bool(re.match(r"^\d{4}-(0[1-9]|1[0-2])$", month)), "a month is written YYYY-MM")
        received = to_seed = burned = 0
        spent: dict[str, int] = {}
        converted: dict[str, int] = {}
        proceeds: dict[str, int] = {}
        by_envelope: dict[str, int] = {}
        by_class: dict[str, int] = {}
        to_linked = 0
        movements: list[dict[str, Any]] = []
        for entry in self._entries:
            if not entry.day.startswith(month + "-"):
                continue
            if entry.kind == KIND_RECEIVE:
                received += entry.units
            elif entry.kind == KIND_SPEND:
                assert entry.purpose is not None
                spent[entry.purpose] = spent.get(entry.purpose, 0) + entry.units
            elif entry.kind == KIND_CONVERT:
                assert entry.purpose is not None and entry.proceeds is not None
                converted[entry.purpose] = converted.get(entry.purpose, 0) + entry.units
                proceeds[entry.proceeds["asset"]] = proceeds.get(entry.proceeds["asset"], 0) + entry.proceeds["units"]
            elif entry.kind == KIND_TO_SEED:
                to_seed += entry.units
            elif entry.kind == KIND_BURN:
                burned += entry.units
            if entry.kind in (KIND_SPEND, KIND_CONVERT, KIND_TO_SEED, KIND_BURN):
                if entry.envelope is not None:
                    by_envelope[entry.envelope] = by_envelope.get(entry.envelope, 0) + entry.units
                if entry.recipient_class is not None:
                    by_class[entry.recipient_class] = by_class.get(entry.recipient_class, 0) + entry.units
                if entry.recipient is not None and entry.recipient in self._owner_linked:
                    to_linked += entry.units
                movements.append({
                    "kind": entry.kind, "purpose": entry.purpose, "envelope": entry.envelope, "units": entry.units,
                    "block": entry.block, "recipient_class": entry.recipient_class, "day": entry.day,
                })  # fmt: skip
        claim = self.welfare_claim_for(month)
        list_changes = [
            {"day": e.day, "added": len(e.gate["added"]), "removed": len(e.gate["removed"]), "list_sha256": e.gate["list_sha256"]}
            for e in self._entries if e.kind == KIND_LIST and e.day.startswith(month + "-")
        ]  # fmt: skip
        committed = self.committed_owner_linked()
        return {
            "schema": "roa.mission-month/3",
            "month": month,
            "asset": self.asset,
            "received_units": received,
            "spent_units_by_purpose": dict(sorted(spent.items())),
            "to_seed_units": to_seed,
            "burned_units": burned,
            "sold_units": sum(converted.values()),
            "converted_units_by_purpose": dict(sorted(converted.items())),
            "conversion_proceeds": dict(sorted(proceeds.items())),
            "units_by_envelope": dict(sorted(by_envelope.items())),
            "units_by_recipient_class": dict(sorted(by_class.items())),
            "movements": movements,
            "paid_to_owner_linked_units": to_linked,  # CN-OW12: this line must always read 0
            "shared_monthly_cap_units": self.shared_monthly_cap_units,
            "cap_reading": self.cap_entry(month),
            "month_cap_units": self.month_cap(month),
            "welfare_claim_units": claim,
            "in_kind_to_persons_units": self.in_kind_to_persons_in_month(month),
            "released_to_market_units": self.owner_side_used(month),  # owner-side sales + transfers in kind to persons
            "owner_side_headroom_units": self.owner_side_headroom(month),
            "owner_linked_list_sha256": None if committed is None else owner_linked_sha256(committed),
            "owner_linked_list_changes": list_changes,  # a removal shows here
            "owner_linked_removals_this_month": sum(change["removed"] for change in list_changes),
            "sales_gate_open": self.sales_gate_open(),
            "balance_units_now": self._balance,
            "head": self.head_hash(),
            "rule": "owner emission is never sold for personal gain or income; sales only for a published purpose, after the sales gate, "
            "inside the shared monthly cap read from the pool with Welfare first; transfers in kind to persons count on the owner side "
            "of the same cap; nothing to owner-linked persons; the owner-linked list is committed in the chain (A3, #5947 Q1, #5968)",
        }

    def sealed_head(self, signer: Any) -> dict[str, Any]:
        committed = self.committed_owner_linked()
        caps = [e.gate for e in self._entries if e.kind == KIND_CAP and e.gate]
        record = {
            "schema": HEAD_SCHEMA, "netuid": self.netuid, "head": self.head_hash(), "entries": len(self._entries), "balance_units": self._balance,
            "owner_linked_list_sha256": None if committed is None else owner_linked_sha256(committed),
            "last_cap": None if not caps else {"month": caps[-1]["month"], "cap_units": caps[-1]["cap_units"], "block": caps[-1]["block"]},
        }  # fmt: skip
        return S.seal(record, S.DOMAIN_MISSION, signer).to_dict()
