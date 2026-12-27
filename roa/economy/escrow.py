"""The escrow ledger.

A book of who holds what: several assets, each in whole base units, with a US dollar
figure beside every movement. It is the place where three rules that the chain does
not enforce are enforced before any payout:

    a job is paid only from money that was locked for it
    the compulsory tax is withheld when the job is settled, not asked for afterwards
    a bond that a penalty forfeits is moved to the Treasury by a recorded decision

THE CODE NEVER MOVES A COIN. A deposit is entered after a chain reader has seen the
transfer (block and extrinsic hash go into the entry). A withdrawal is first a request
in this book, then an UNSIGNED instruction for the wallet's signers, and only after
the signed transfer is seen on chain is it entered as paid. Whoever holds the wallet
keys is outside this program.

Accounts
    world                 the outside: the other side of deposits and withdrawals
    party:<address>       a member's or an outside payer's free balance
    bond:<address>        a member's bond
    job:<job id>          money locked for one job
    pending:<address>     a withdrawal that has been asked for and not yet paid
    treasury:seed         the Treasury's budget for the jobs it seeds
    treasury:tax          job tax collected
    treasury:penalties    forfeited bonds
    treasury:main         the Treasury's other holdings

Every entry moves each asset from accounts to accounts so that the movements of one
asset add up to zero. No account but "world" may go below zero. Entries are chained by
hash; changing an old entry changes every hash after it.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import threading
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58
from roa.economy import assets as A
from roa.economy.oracle import PriceOracle, PriceUnavailable, Quote, try_quote, usd_text
from roa.economy.mission import PURPOSE_BURN as _PURPOSE_BURN
from roa.economy.mission import PURPOSES as _MISSION_PURPOSE_LIST

LEDGER_SCHEMA = "roa.escrow-ledger/1"
GENESIS_HASH = "0" * 64
BP = 10_000

WORLD = "world"
TREASURY_SEED = "treasury:seed"
TREASURY_TAX = "treasury:tax"
TREASURY_PENALTIES = "treasury:penalties"
TREASURY_MAIN = "treasury:main"
# v3.1 (owner decision 2026-11-13, A3, owner correction 2026-11-13): owner emission is NEVER sold for
# personal gain or income; it serves the vision, mission and mechanism. It lands in this account and
# nowhere else; it is never converted here (mission conversions with a purpose code and the
# monthly sales cap go through economy/mission.py convert()), never moved except to the seed budget (seeded
# tasks paid in alpha), and spent only on a listed mission purpose (economy/mission.py).
TREASURY_MISSION = "treasury:mission"
TREASURY_ACCOUNTS = (TREASURY_SEED, TREASURY_TAX, TREASURY_PENALTIES, TREASURY_MAIN, TREASURY_MISSION)
# v3.1: the one published purpose list of document 24, Annex A (economy/mission.py PURPOSES), plus burning.
MISSION_PURPOSES = tuple(_MISSION_PURPOSE_LIST) + (_PURPOSE_BURN,)

KIND_DEPOSIT = "deposit"
KIND_WITHDRAW_REQUEST = "withdraw-request"
KIND_WITHDRAW_PAID = "withdraw-paid"
KIND_WITHDRAW_CANCEL = "withdraw-cancel"
KIND_BOND_POST = "bond-post"
KIND_BOND_RETURN = "bond-return"
KIND_BOND_SLASH = "bond-slash"
KIND_LOCK = "lock"
KIND_SETTLE = "settle"
KIND_REFUND = "refund"
KIND_TRANSFER = "transfer"
KIND_CONVERT = "convert"
KIND_SPEND = "spend"
KINDS = (
    KIND_DEPOSIT,
    KIND_WITHDRAW_REQUEST,
    KIND_WITHDRAW_PAID,
    KIND_WITHDRAW_CANCEL,
    KIND_BOND_POST,
    KIND_BOND_RETURN,
    KIND_BOND_SLASH,
    KIND_LOCK,
    KIND_SETTLE,
    KIND_REFUND,
    KIND_TRANSFER,
    KIND_CONVERT,
    KIND_SPEND,
)

# Where the Treasury's money comes from (named on every deposit to a Treasury account).
SOURCE_OWNER_EMISSION = "owner-emission"
SOURCE_EMISSION_TAX = "emission-tax"
SOURCE_OPERATOR_REPAYMENT = "operator-repayment"
SOURCE_GIFT = "gift"
SOURCE_OTHER = "other"
TREASURY_SOURCES = (
    SOURCE_OWNER_EMISSION,
    SOURCE_EMISSION_TAX,
    SOURCE_OPERATOR_REPAYMENT,
    SOURCE_GIFT,
    SOURCE_OTHER,
)

_MAX_NOTE = 400
_JOB_ID_MAX = 120


class EscrowError(RoaError):
    """The ledger refused an entry. Nothing was written."""


class CommitUncertain(RoaError):
    """DEFS r15 (M1): a bound ledger could NOT prove whether its last entry is on disk. The file was renamed over the
    old book (the new book, with the entry, was visible on disk) and the flush of the directory then failed; the
    old book was written back, best effort, and that write may have failed too. So the disk may hold the entry or
    not, and after a power loss either book may come back.

    This is deliberately NOT an EscrowError: an EscrowError says "nothing was written", and a caller acts on that
    (it drops its recovery record, it tells the poster that nothing was locked). On CommitUncertain a caller must
    drop NOTHING and promise nothing: every record it wrote before the call stays as it is.

    The ledger is FENCED from here on: the entry does not stand in memory, and every later entry of any kind is
    refused with this same error, until the ledger is loaded again from its file (EscrowLedger.load): the file is
    the authority, and the start-up reconciliation of the marketplace reads it against the Desk file.

    kind / job_id / entry_hash / seq / head_before name the entry whose commit is uncertain; restored says whether
    the old book was written back in full (file and directory flushed) after the failure."""

    def __init__(self, message: str, *, kind: str | None = None, job_id: str | None = None,
                 entry_hash: str | None = None, seq: int | None = None, head_before: str | None = None,
                 restored: bool = False) -> None:
        super().__init__(message)
        self.kind = kind
        self.job_id = job_id
        self.entry_hash = entry_hash
        self.seq = seq
        self.head_before = head_before
        self.restored = restored


class _AfterRename(OSError):
    """DEFS r15 (M1): a ledger write failed AFTER its rename (the directory flush): the file holds the new book."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise EscrowError(message)


def path_alias_problem(path: str | os.PathLike[str]) -> str | None:
    """DEFS r18: None, or why a book (the escrow ledger, the Desk file) may not be bound or written at `path`. A book
    is written beside itself and renamed (<file>.tmp, then the file), so the name it is given must BE the file:

    * the path, made absolute, is its own real path: no link at the file itself and none in a folder above it. A
      link at the file compares equal to its target when resolved, but the rename replaces the LINK, not the file
      it points to: from then on the name and the book it stood for are two things (r17 compared resolved paths,
      then stored and wrote the spelling it was given);
    * the write path beside it (<file>.tmp) is not a link: the new book would be written THROUGH it to another
      file, and the rename would then put that link in the book's place.

    Reads only. A path that does not exist yet is fine (its existing folders are resolved). No filesystem path is
    put into the reason (it can reach the public daily report). The check and the write are two steps: the folder
    of a book belongs to one writer (the runbook's rule); this check finds a wrong layout, it is not a lock."""
    absolute = os.path.abspath(os.fspath(path))
    if os.path.realpath(absolute) != absolute:
        return ("the path is a link, or passes through one (an alias): a book is bound and written at its real "
                "path only")
    # DEFS r18d (review V18C L4): the write path is examined with lstat itself. r18 used os.path.islink, which answers
    # False for EVERY lookup failure (no permission, a folder that is a file, an I/O error): a write path that could
    # not be examined passed as "not a link". Now only "there is nothing there" passes; any other failure of the
    # lookup refuses the path before anything is written (fail closed)
    try:
        mode = os.lstat(absolute + ".tmp").st_mode
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return ("the write path beside the file (.tmp) cannot be examined: a book is bound and written only where "
                "its write path can be checked")
    if stat.S_ISLNK(mode):
        return "the write path beside the file (.tmp) is a link: a book is never written through a link"
    return None


def path_spelling_problem(path: str | os.PathLike[str]) -> str | None:
    """DEFS r18b (review V18 M2): None, or why the SPELLING of a book's path is refused. A path with a ".." step has two
    readings: the lexical one (os.path.abspath drops the step and the folder before it) and the one the system
    walks (it enters that folder first; when the folder is a link, ".." leaves from the link's target). r18
    checked and bound the first and read the second: a durable load could read one file and bind another. A
    book's path is spelled without "..". Reads nothing."""
    parts = Path(os.fspath(path)).parts
    if ".." in parts:
        return 'the path has a ".." step: a book is bound at a path spelled without one (one reading only)'
    return None


def clear_write_path(temporary: str | os.PathLike[str]) -> None:
    """DEFS r18b (review V18 M2): make the write path of a book (<file>.tmp) free before it is written. Whatever name is
    left there (the rest of a failed write, or a second NAME of the book itself: a hard link) is removed, never
    opened: r18 opened it for writing, which emptied the file behind the name, and when that file was the book
    the book was gone before the rename. The caller then creates the write path anew and exclusively (open mode
    "x"). Removing a name does not touch the file other names still point to. Raises OSError when the name cannot
    be removed (a folder, no permission): the write is refused before anything is opened."""
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass


def party(address: str) -> str:
    _need(is_valid_ss58(address), "a party is named by a valid address")
    return f"party:{address}"


def bond(address: str) -> str:
    _need(is_valid_ss58(address), "a bond is named by a valid address")
    return f"bond:{address}"


def pending(address: str) -> str:
    _need(is_valid_ss58(address), "a pending withdrawal is named by a valid address")
    return f"pending:{address}"


def job_account(job_id: str) -> str:
    _need(
        isinstance(job_id, str) and 0 < len(job_id) <= _JOB_ID_MAX and ":" not in job_id and job_id.strip() == job_id,
        "a job id is 1 to 120 characters without a colon",
    )
    return f"job:{job_id}"


def _check_account(name: str) -> str:
    _need(isinstance(name, str), "an account name must be text")
    if name == WORLD or name in TREASURY_ACCOUNTS:
        return name
    head, sep, tail = name.partition(":")
    _need(bool(sep) and head in ("party", "bond", "pending", "job") and bool(tail), f"unknown account {name!r}")
    if head == "job":
        job_account(tail)
    else:
        _need(is_valid_ss58(tail), f"account {name!r} does not name a valid address")
    return name


@dataclass(frozen=True)
class Move:
    account: str
    asset: str
    units: int  # signed: plus adds to the account

    def to_dict(self) -> dict[str, Any]:
        return {"account": self.account, "asset": self.asset, "units": self.units}


@dataclass(frozen=True)
class Entry:
    seq: int
    time: str
    kind: str
    moves: tuple[Move, ...]
    usd_micro: int | None  # the dollar size of the entry at the quote of its time; None = unpriced
    quotes: tuple[dict[str, Any], ...]
    ref: dict[str, Any]
    note: str
    prev: str
    hash: str

    def body(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "time": self.time,
            "kind": self.kind,
            "moves": [move.to_dict() for move in self.moves],
            "usd_micro": self.usd_micro,
            "quotes": [dict(quote) for quote in self.quotes],
            "ref": dict(self.ref),
            "note": self.note,
            "prev": self.prev,
        }

    def to_dict(self) -> dict[str, Any]:
        out = self.body()
        out["hash"] = self.hash
        out["usd"] = None if self.usd_micro is None else usd_text(self.usd_micro)
        return out


@dataclass(frozen=True)
class Settlement:
    """What settling one job did, in the job's asset and in dollars at that moment."""

    job_id: str
    asset: str
    gross_units: int
    supplier_units: int
    tax_units: int
    refund_units: int
    gross_usd_micro: int
    supplier_usd_micro: int
    tax_usd_micro: int
    quote: Quote
    entry_seq: int
    entry_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "asset": self.asset,
            "gross_units": self.gross_units,
            "supplier_units": self.supplier_units,
            "tax_units": self.tax_units,
            "refund_units": self.refund_units,
            "gross_usd_micro": self.gross_usd_micro,
            "supplier_usd_micro": self.supplier_usd_micro,
            "tax_usd_micro": self.tax_usd_micro,
            "quote": self.quote.to_dict(),
            "entry_seq": self.entry_seq,
            "entry_hash": self.entry_hash,
        }


def _round_half_up(value: Fraction) -> int:
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


def tax_units(gross_units: int, tax_bp: int) -> int:
    """The tax on a gross amount, in base units, rounded half up."""
    _need(0 <= tax_bp <= BP, "tax_bp must be between 0 and 10000")
    A.check_units(gross_units)
    return _round_half_up(Fraction(gross_units * tax_bp, BP))


def _chain_ref(ref: Mapping[str, Any] | None) -> dict[str, Any]:
    """A reference to a transfer seen on chain: block (whole number) and extrinsic hash."""
    _need(isinstance(ref, Mapping), "a chain reference is required: block and extrinsic_hash")
    assert ref is not None
    _need(set(ref) == {"block", "extrinsic_hash"}, "a chain reference holds exactly block and extrinsic_hash")
    block, extrinsic = ref["block"], ref["extrinsic_hash"]
    _need(not isinstance(block, bool) and isinstance(block, int) and block >= 0, "block must be a whole number")
    _need(
        isinstance(extrinsic, str) and extrinsic.startswith("0x") and is_sha256_hex(extrinsic[2:]),
        "extrinsic_hash must be 0x and 64 lower-case hex characters",
    )
    return {"block": block, "extrinsic_hash": extrinsic}


class EscrowLedger:
    """The book. One instance per ledger file; every change goes through one lock."""

    def __init__(self, oracle: PriceOracle, clock: Callable[[], str]) -> None:
        self._oracle = oracle
        self._clock = clock
        self._entries: list[Entry] = []
        self._balances: dict[tuple[str, str], int] = {}
        self._job_payer: dict[str, tuple[str, str]] = {}  # job id -> (payer account, asset)
        self._job_closed: set[str] = set()
        self._seen_chain_refs: set[str] = set()
        self._lock = threading.RLock()
        # DEFS r14 (M ledger durability): the durable path of this ledger (None = kept in memory only; the caller
        # saves it). Once a path is bound (persist_to, or load(..., durable=True)) EVERY entry is written to that
        # file and flushed (file and directory) BEFORE the call that made it returns.
        self._path: Path | None = None
        # DEFS r15 (M1): set once a bound write could not prove its commit (CommitUncertain). From then on this
        # object refuses every entry: only a fresh load from the file clears it
        self._uncertain: dict[str, Any] | None = None
        # DEFS r17 / r18: the ONE gate of this ledger (None = no marketplace has taken this book). It is asked before
        # every entry and before a bind or a save (bind_gate). A STRONG reference: the gate lives as long as the
        # ledger does. (r17 kept a list of weak references and asked the newest one alive: the gate went away
        # with the last outside reference to its marketplace, and a newer marketplace took its place unasked)
        self._gate: Callable[[str, Path | None], str | None] | None = None

    # ------------------------------------------------------------------ reading

    @property
    def entries(self) -> tuple[Entry, ...]:
        return tuple(self._entries)

    def head_hash(self) -> str:
        return self._entries[-1].hash if self._entries else GENESIS_HASH

    def balance(self, account: str, asset: str) -> int:
        return self._balances.get((_check_account(account), A.check_asset(asset)), 0)

    def holdings(self, account: str) -> dict[str, int]:
        _check_account(account)
        return {
            asset: units for (name, asset), units in sorted(self._balances.items()) if name == account and units != 0
        }

    def accounts(self) -> tuple[str, ...]:
        return tuple(sorted({name for (name, _asset), units in self._balances.items() if units != 0}))

    @property
    def durable(self) -> bool:
        """DEFS r14: True when this ledger is bound to a file: every entry is on disk (file and directory flushed)
        before the call that made it returns. False: the ledger lives in memory and its caller saves it."""
        return self._path is not None

    @property
    def durable_path(self) -> str | None:
        return None if self._path is None else str(self._path)

    @property
    def commit_uncertain(self) -> dict[str, Any] | None:
        """DEFS r15 (M1): None, or the entry whose commit this ledger could not prove (kind, job_id, entry_hash,
        seq, head_before, restored, error). While it is set the ledger is fenced: every entry is refused with
        CommitUncertain. It is cleared only by loading the ledger again from its file."""
        return None if self._uncertain is None else dict(self._uncertain)

    @property
    def gate(self) -> Callable[[str, Path | None], str | None] | None:
        """DEFS r18: the gate bound to this ledger (bind_gate), or None. Whoever takes the binding over reads it
        here and names it (bind_gate(new, replaces=...))."""
        return self._gate

    @property
    def book_lock(self) -> Any:
        """DEFS r18b (review V18 M1): the ledger's own re-entrant lock, the ONE lock of the two books. Every entry and the
        gate's compare-and-swap run under it already; a marketplace also holds it for each whole Desk write and for
        the whole handover (swap, then the check that the Desk file is still the one it read). So a Desk write
        of the old marketplace is either finished before the swap (and then seen by that check) or starts after
        it (and is then refused as stale): none is in flight across a handover."""
        return self._lock

    def bind_gate(self, gate: Callable[[str, Path | None], str | None], *,
                  replaces: Callable[[str, Path | None], str | None] | None = None) -> None:
        """DEFS r17: a marketplace built on this ledger registers its gate here. gate(kind, target) returns None, or
        the reason why the ledger must not write now. It is asked BEFORE every entry (target None; kind = the entry
        kind) and before a bind or a save (kind "bind" / "save", target = the path that would be written). A
        reason refuses the call with EscrowError: nothing is written, nothing moved. The marketplace uses it so
        that no money of a job moves while its own book (the Desk file) has a write that is not flushed yet, and
        so that no ledger write is made while the two books share a path.

        DEFS r18: ONE binding, held strongly, changed only by an explicit handover.
        * A ledger has at most one gate. It is a strong reference, a bound method and a plain function alike: the
          gate does not go away when nobody else holds the marketplace (no garbage collection can open the
          ledger). There is no call that takes a gate off again: once a marketplace has taken this book, the
          ledger object is never without a gate. A ledger that never had a marketplace has none.
        * The first bind takes the free place. Binding the SAME gate again changes nothing. ANOTHER gate is
          refused, unless the caller names the gate it replaces (replaces=the gate that is bound now): the one
          step of a handover. It is a compare-and-swap under the ledger's lock: of two callers that both name
          the old gate, one wins and the other is refused. The marketplace decides WHETHER a handover is right
          (Marketplace._take_ledger_binding: the same two books, started again); the ledger only makes sure
          that it never happens unasked."""
        _need(callable(gate), "a ledger gate is a function of an entry kind and a path")
        with self._lock:
            current = self._gate
            if current is None:
                _need(replaces is None, "this ledger has no gate to hand over (replaces names one)")
                self._gate = gate
                return
            if current == gate:
                return
            _need(replaces is not None and replaces == current,
                  "this ledger has its gate already: another gate is bound only by an explicit handover that names "
                  "the gate it replaces (bind_gate(new, replaces=the gate bound now))")
            self._gate = gate

    def _gate_refusal(self, kind: str, target: Path | None = None) -> str | None:
        """DEFS r17 / r18: None, or why the ledger's gate refuses this write (see bind_gate)."""
        gate = self._gate
        return None if gate is None else gate(kind, target)

    def _fenced(self, what: str) -> None:
        """DEFS r15 (M1) / r17: raise CommitUncertain when this ledger is fenced (the commit of its last entry could
        not be proved). `what` names the step that is refused."""
        held = self._uncertain
        if held is None:
            return
        raise CommitUncertain(
            f"the ledger is fenced: the commit of entry {held['seq']} ({held['kind']}"
            + (f", job {held['job_id']}" if held["job_id"] is not None else "")
            + f") is UNCERTAIN; no {what} is taken until the ledger is loaded again from its file",
            kind=held["kind"], job_id=held["job_id"], entry_hash=held["entry_hash"], seq=held["seq"],
            head_before=held["head_before"], restored=held["restored"])

    def persist_to(self, path: str | os.PathLike[str]) -> None:
        """DEFS r14: bind this ledger to a file and write it there now, durably. From here on every entry (lock,
        settle, refund, ...) is on disk before its call returns; an entry that cannot be written is taken back
        and its call raises EscrowError (nothing moved). A failed first write leaves the ledger unbound.
        DEFS r17: the bind goes through the fence and the gate, as every entry does. A FENCED ledger is not bound
        or written anywhere (CommitUncertain): its memory may be one entry behind its file, and writing it out
        would put the older book over the newer one. A bound ledger is not bound again to ANOTHER path (the paths
        of a running book do not change; a ledger that is to live elsewhere is loaded from that file). A path
        that is, or whose write path is, the existing file of a marketplace's other book is refused by that
        marketplace's gate before anything is written.
        DEFS r18: the ledger is bound at its REAL path only (path_alias_problem): a path that is a link, or passes
        through one, or whose write path (.tmp) is a link, is refused, and the binding that is stored is that real
        absolute path (r17 compared resolved paths and then stored and wrote the spelling it was given: a link
        at the file passed the compare, and the first write replaced the link, not the book). Every later write
        checks the bound path again (_write). The gate also refuses a path RESERVED by the marketplace's other
        book while that book's file does not exist yet."""
        with self._lock:
            self._fenced("bind (persist_to)")
            # DEFS r18b (review V18 M2): one reading of the path only (no ".." step), as for a durable load
            spelling = path_spelling_problem(path)
            _need(spelling is None, f"the ledger is not bound to this path: {spelling}")
            alias = path_alias_problem(path)
            _need(alias is None, f"the ledger is not bound to this path: {alias}")
            target = Path(os.path.abspath(os.fspath(path)))
            _need(self._path is None or self._path == target,
                  "the ledger is bound to its file already: it is not bound to another path")
            refusal = self._gate_refusal("bind", target)
            _need(refusal is None, f"the ledger is not bound to this path: {refusal}")
            try:
                self._write(target)
            except OSError as exc:
                raise EscrowError(f"the ledger file cannot be written durably: {exc.strerror or exc}") from None
            self._path = target

    def adopt_file(self, path: str | os.PathLike[str]) -> bool:
        """FIX-Y5 (an owner ruling Q3 one writer; judges v15 decision 15 'a plain start changes no file'): bind this
        ledger to the file that ALREADY holds its book, WITHOUT writing it. True = bound. False = the file does not hold
        exactly the bytes persist_to would write for this book now: nothing is bound and nothing is written (the caller
        decides; Marketplace._start_from_files then binds with persist_to, as before). Every rule of persist_to applies
        first (fence, one reading of the path, no link, not bound to another path, the gate's 'bind' answer), and the
        rule of load(durable=True) after the compare: the file and its folder are flushed (fsync) before the binding
        stands, and the name must still be the regular file that was read (same device and inode). Any failure there
        raises EscrowError: nothing is bound. The ledger stays the ONE writer of its file; this only spares the rewrite
        of a file that already holds the book byte for byte."""
        with self._lock:
            self._fenced("bind (adopt_file)")
            spelling = path_spelling_problem(path)
            _need(spelling is None, f"the ledger is not bound to this path: {spelling}")
            alias = path_alias_problem(path)
            _need(alias is None, f"the ledger is not bound to this path: {alias}")
            target = Path(os.path.abspath(os.fspath(path)))
            _need(self._path is None or self._path == target,
                  "the ledger is bound to its file already: it is not bound to another path")
            refusal = self._gate_refusal("bind", target)
            _need(refusal is None, f"the ledger is not bound to this path: {refusal}")
            try:
                opened = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError as exc:
                raise EscrowError(f"the ledger file cannot be read to bind it: {exc.strerror or exc}") from None
            try:
                seen = os.fstat(opened)
                _need(stat.S_ISREG(seen.st_mode), "the ledger is not bound to this path: it is not a regular file")
                with os.fdopen(os.dup(opened), "rb") as handle:
                    data = handle.read()
                if data != json.dumps(self.to_dict(), indent=1, sort_keys=True).encode("utf-8"):
                    return False  # not this book byte for byte: nothing bound, nothing written
                try:
                    os.fsync(opened)
                    folder = os.open(target.parent, os.O_RDONLY)
                    try:
                        os.fsync(folder)
                    finally:
                        os.close(folder)
                except OSError as exc:
                    raise EscrowError("the ledger file could not be made durable at its bind (file and directory flush): "
                                      f"{exc.strerror or exc}; no ledger is bound") from None
                try:
                    named = os.stat(target, follow_symlinks=False)
                except OSError:
                    named = None
                _need(named is not None and stat.S_ISREG(named.st_mode)
                      and (named.st_dev, named.st_ino) == (seen.st_dev, seen.st_ino) and path_alias_problem(target) is None,
                      "the ledger file at this path is not the file that was read (it was replaced or moved while it was "
                      "bound): no ledger is bound")
            finally:
                os.close(opened)
            self._path = target
            return True

    def open_jobs(self) -> list[str]:
        """DEFS r14: the job ids whose lock is still open (locked once, not closed, still holding units), sorted.
        Read only. Used at a marketplace start to find a lock that no recovery record covers."""
        with self._lock:
            return sorted(job_id for job_id in self._job_payer
                          if job_id not in self._job_closed and self.holdings(job_account(job_id)))

    def job_payer(self, job_id: str) -> str | None:
        """DEFS r14: the account that funded a job's lock (a party account or the Treasury's seed budget), or None."""
        held = self._job_payer.get(job_id)
        return None if held is None else held[0]

    def has_job(self, job_id: str) -> bool:
        """DEFS fix12 (M1): True when this ledger has ever held a lock for the job id (open or closed). Read only."""
        return job_id in self._job_payer

    def job_locked(self, job_id: str) -> tuple[str, int] | None:
        """(asset, units) still locked for a job, or None when the job holds nothing."""
        held = self.holdings(job_account(job_id))
        if not held:
            return None
        ((asset, units),) = held.items()
        return asset, units

    # ------------------------------------------------------------------ writing (private)

    def _post(
        self,
        kind: str,
        moves: Sequence[Move],
        ref: Mapping[str, Any],
        note: str,
        price_asset: str | None,
        price_units: int,
        need_price: bool,
        quote: Quote | None = None,
        admit: Any = None,
        when: str | None = None,
    ) -> Entry:
        # v15r5h (an owner ruling): `when` = the entry's time when the caller has ALREADY read the clock for this
        # very entry (_movement_time: one reading, inside the lock, checked by the caller's gate). None = read it here.
        # MERGE: DEFS `admit` and judges `when` are both kept; admit is asked with that same single time (below).
        # DEFS r15 (M1): fenced. Memory and the file may disagree by one entry: nothing more is entered
        self._fenced(f"entry ({kind})")
        # DEFS r17: the gate of the marketplace on this ledger (bind_gate). A reason refuses the entry before
        # anything is checked or written: a definite refusal, nothing moved
        refusal = self._gate_refusal(kind)
        if refusal is not None:
            raise EscrowError(f"no entry ({kind}) is taken: {refusal}")
        _need(kind in KINDS, f"unknown entry kind {kind!r}")
        _need(isinstance(note, str) and len(note) <= _MAX_NOTE, f"a note is text of at most {_MAX_NOTE} characters")
        _need(len(moves) >= 2, "an entry moves value between at least two accounts")
        sums: dict[str, int] = {}
        after = dict(self._balances)
        for move in moves:
            _check_account(move.account)
            A.check_asset(move.asset)
            A.check_units(move.units, "units", allow_negative=True)
            _need(move.units != 0, "an entry cannot move zero")
            sums[move.asset] = sums.get(move.asset, 0) + move.units
            key = (move.account, move.asset)
            after[key] = after.get(key, 0) + move.units
        for asset, total in sums.items():
            _need(total == 0, f"the movements of {asset} do not add up to zero")
        for (account, asset), units in after.items():
            if account != WORLD and units < 0:
                raise EscrowError(f"{account} does not hold enough {asset}")
        quotes: list[dict[str, Any]] = []
        usd: int | None = None
        if price_asset is not None:
            if quote is None:
                if need_price:
                    try:
                        quote = self._oracle.quote(price_asset)
                    except PriceUnavailable as exc:
                        raise EscrowError(f"no price, no {kind}: {exc}") from None
                else:
                    quote = try_quote(self._oracle, price_asset)
            if quote is not None:
                _need(quote.asset == price_asset, "the quote is for another asset")
                usd = quote.value_usd_micro(price_units)
                quotes.append(quote.to_dict())
        # DEFS r18f (review V18E F3; an owner ruling): ONE reading of the clock for this entry, made here, inside the
        # ledger's lock (every caller of _post holds it) and before any balance or file is changed. `admit`, when
        # given, is asked with exactly that time: it raises to refuse the entry (nothing is written, nothing
        # moved). The time it was asked with is the time written on the entry, so a check of "how old is the
        # decision at the close" and the close itself can never read two different times
        # MERGE: when the caller's gate already read the clock (judges v15r5h), that reading IS the stamp, so the
        # gate, admit and the entry all see one and the same time
        stamp = self._clock() if when is None else when
        if admit is not None:
            admit(stamp)
        seq = len(self._entries) + 1
        body = {
            "seq": seq,
            "time": stamp,
            "kind": kind,
            "moves": [move.to_dict() for move in moves],
            "usd_micro": usd,
            "quotes": quotes,
            "ref": dict(ref),
            "note": note,
            "prev": self.head_hash(),
        }
        if self._entries:
            _need(body["time"] >= self._entries[-1].time, "entries must be in time order")
        entry = Entry(
            seq=seq,
            time=body["time"],
            kind=kind,
            moves=tuple(moves),
            usd_micro=usd,
            quotes=tuple(quotes),
            ref=dict(ref),
            note=note,
            prev=body["prev"],
            hash=hash_canonical(body),
        )
        before = self._balances
        self._entries.append(entry)
        self._balances = {key: units for key, units in after.items() if units != 0}
        if self._path is not None:
            # DEFS r14 (M ledger durability): a bound ledger writes the entry to its file and flushes the file and
            # its directory BEFORE the entry stands. A write that fails takes the entry back (memory is as it
            # was) and refuses the call, so a caller never acts (a Desk write, a published settlement, a
            # dropped recovery record) on a movement that is not on disk
            # DEFS r15 (M1): two different failures. BEFORE the rename (the file beside, its flush, the rename
            # itself): the ledger file is the old book, untouched: a definite refusal (EscrowError, nothing was
            # written). AFTER the rename (the directory flush): the file held the new book, and no retry can prove
            # what a power loss would bring back: the commit is UNCERTAIN (CommitUncertain) and the ledger is fenced
            try:
                self._write(self._path)
            except _AfterRename as exc:
                self._entries.pop()
                self._balances = before
                restored = False
                try:
                    # the old book is written back, best effort, so that the file most likely agrees with memory.
                    # Whether this works or not the answer stays "uncertain": a failed directory flush is not
                    # undone by a later good one
                    self._write(self._path)
                    restored = True
                except OSError:
                    pass
                job_id = ref.get("job_id") if isinstance(ref.get("job_id"), str) else None
                self._uncertain = {"kind": kind, "job_id": job_id, "entry_hash": entry.hash, "seq": seq,
                                   "head_before": body["prev"], "restored": restored,
                                   "error": str(exc.strerror or exc)}
                raise CommitUncertain(
                    f"the commit of ledger entry {seq} ({kind}" + (f", job {job_id}" if job_id is not None else "")
                    + ") is UNCERTAIN: the file was renamed but its directory could not be flushed "
                    f"({exc.strerror or exc}); the old book was " + ("" if restored else "NOT ") + "written back. "
                    "Nothing is refused and nothing is confirmed: keep every record, load the ledger again from its "
                    "file and reconcile", kind=kind, job_id=job_id, entry_hash=entry.hash, seq=seq,
                    head_before=body["prev"], restored=restored) from None
            except OSError as exc:
                self._entries.pop()
                self._balances = before
                raise EscrowError(f"the ledger entry could not be written durably ({kind} refused): "
                                  f"{exc.strerror or exc}") from None
        return entry

    def _movement_time(self, gate: Callable[[str], None] | None) -> str | None:
        """v15r5h (an owner ruling): the time a job's money moves at. Called INSIDE the ledger lock, right before
        the entry is written. With a gate: the clock is read ONCE, the gate is asked about that very reading (it
        raises to refuse: nothing was written, nothing moved), and the same reading is the entry's time (_post is
        given it and reads no clock again). So what the gate allowed is exactly what the book records, however
        long the steps before it took and whatever the clock did between two readings. Without a gate: None (the
        entry reads the clock itself, as before)."""
        if gate is None:
            return None
        when = self._clock()
        gate(when)
        return when

    def _use_chain_ref(self, ref: Mapping[str, Any] | None) -> dict[str, Any]:
        clean = _chain_ref(ref)
        _need(
            clean["extrinsic_hash"] not in self._seen_chain_refs,
            "this chain transfer is already in the ledger",
        )
        return clean

    # ------------------------------------------------------------------ deposits and withdrawals

    def deposit(
        self,
        account: str,
        asset: str,
        units: int,
        chain_ref: Mapping[str, Any],
        note: str = "",
        source: str | None = None,
    ) -> Entry:
        """Enter a transfer that arrived at the escrow wallet (seen on chain by a reader).

        A deposit to a Treasury account names its source (owner emission, emission tax,
        operator repayment, gift, other), so that the Treasury's income can be read by
        source from the book alone."""
        with self._lock:
            _check_account(account)
            _need(account != WORLD and not account.startswith(("job:", "pending:")), "deposits go to a party, a bond or the Treasury")
            if account in TREASURY_ACCOUNTS:
                _need(source in TREASURY_SOURCES, "a deposit to the Treasury names its source: " + ", ".join(TREASURY_SOURCES))
                _need(
                    (source == SOURCE_OWNER_EMISSION) == (account == TREASURY_MISSION),
                    "owner emission goes to the mission account, and the mission account holds owner emission only",
                )
            else:
                _need(source is None, "only deposits to the Treasury name a source")
            A.check_units(units)
            _need(units > 0, "a deposit must be more than zero")
            ref = self._use_chain_ref(chain_ref)
            details: dict[str, Any] = {"chain": ref}
            if source is not None:
                details["source"] = source
            entry = self._post(
                KIND_DEPOSIT,
                [Move(WORLD, asset, -units), Move(account, asset, units)],
                details,
                note,
                asset,
                units,
                need_price=False,
            )
            self._seen_chain_refs.add(ref["extrinsic_hash"])
            return entry

    def request_withdrawal(self, address: str, asset: str, units: int, note: str = "") -> Entry:
        """Move a free balance to 'pending'. The payout itself is signed outside this program."""
        with self._lock:
            A.check_units(units)
            _need(units > 0, "a withdrawal must be more than zero")
            return self._post(
                KIND_WITHDRAW_REQUEST,
                [Move(party(address), asset, -units), Move(pending(address), asset, units)],
                {"address": address},
                note,
                asset,
                units,
                need_price=False,
            )

    def cancel_withdrawal(self, address: str, asset: str, units: int, note: str = "") -> Entry:
        with self._lock:
            A.check_units(units)
            _need(units > 0, "an amount must be more than zero")
            return self._post(
                KIND_WITHDRAW_CANCEL,
                [Move(pending(address), asset, -units), Move(party(address), asset, units)],
                {"address": address},
                note,
                asset,
                units,
                need_price=False,
            )

    def confirm_withdrawal(self, address: str, asset: str, units: int, chain_ref: Mapping[str, Any], note: str = "") -> Entry:
        """Enter a payout that was signed outside and seen on chain."""
        with self._lock:
            A.check_units(units)
            _need(units > 0, "an amount must be more than zero")
            ref = self._use_chain_ref(chain_ref)
            entry = self._post(
                KIND_WITHDRAW_PAID,
                [Move(pending(address), asset, -units), Move(WORLD, asset, units)],
                {"address": address, "chain": ref},
                note,
                asset,
                units,
                need_price=False,
            )
            self._seen_chain_refs.add(ref["extrinsic_hash"])
            return entry

    def payout_instructions(self) -> list[dict[str, Any]]:
        """Unsigned instructions for every pending withdrawal. Signing is done elsewhere."""
        out = []
        for (account, asset), units in sorted(self._balances.items()):
            if account.startswith("pending:") and units > 0:
                out.append(
                    {
                        "instruction": "transfer",
                        "to": account.split(":", 1)[1],
                        "asset": asset,
                        "units": units,
                        "amount": A.format_units(units, asset),
                        "signed": False,
                    }
                )
        return out

    # ------------------------------------------------------------------ bonds

    def post_bond(self, address: str, asset: str, units: int, note: str = "") -> Entry:
        with self._lock:
            A.check_units(units)
            _need(units > 0, "a bond must be more than zero")
            return self._post(
                KIND_BOND_POST,
                [Move(party(address), asset, -units), Move(bond(address), asset, units)],
                {"address": address},
                note,
                asset,
                units,
                need_price=False,
            )

    def return_bond(self, address: str, asset: str, units: int, note: str = "") -> Entry:
        with self._lock:
            A.check_units(units)
            _need(units > 0, "an amount must be more than zero")
            return self._post(
                KIND_BOND_RETURN,
                [Move(bond(address), asset, -units), Move(party(address), asset, units)],
                {"address": address},
                note,
                asset,
                units,
                need_price=False,
            )

    def bond_value_usd_micro(self, address: str) -> int | None:
        """The dollar value of a member's bond now; None when any part of it is unpriced."""
        total = 0
        for asset, units in self.holdings(bond(address)).items():
            quote = try_quote(self._oracle, asset)
            if quote is None:
                return None
            total += quote.value_usd_micro(units)
        return total

    def slash_bond(self, *args: Any, **kwargs: Any) -> list[Entry]:
        """REMOVED in v3 (CANONICAL-V3 row 7): bonds are frozen during a sanction or an
        appeal and are NEVER seized. This method always refuses."""
        raise EscrowError("bonds are never seized (CANONICAL-V3 row 7)")

    def _removed_v2_slash_bond(self, address: str, slash_bp: int, decision_sha256: str, note: str = "") -> list[Entry]:  # pragma: no cover
        """v2 forfeiture, unreachable: kept only so the diff is reviewable. Do not call."""
        raise EscrowError("bonds are never seized (CANONICAL-V3 row 7)")
        with self._lock:
            _need(0 < slash_bp <= BP, "slash_bp must be between 1 and 10000")
            _need(is_sha256_hex(decision_sha256), "a slash names the hash of its penalty decision")
            held = self.holdings(bond(address))
            plan = []
            for asset, units in held.items():
                take = min(units, _round_half_up(Fraction(units * slash_bp, BP)))
                if take > 0:
                    try:
                        quote = self._oracle.quote(asset)
                    except PriceUnavailable as exc:
                        raise EscrowError(f"no price, no bond-slash: {exc}") from None
                    plan.append((asset, take, quote))
            entries = []
            for asset, take, quote in plan:
                entries.append(
                    self._post(
                        KIND_BOND_SLASH,
                        [Move(bond(address), asset, -take), Move(TREASURY_PENALTIES, asset, take)],
                        {"address": address, "decision_sha256": decision_sha256, "slash_bp": slash_bp},
                        note,
                        asset,
                        take,
                        need_price=True,
                        quote=quote,
                    )
                )
            return entries

    # ------------------------------------------------------------------ jobs

    def lock(self, job_id: str, payer_account: str, asset: str, units: int, note: str = "") -> Entry:
        """Lock a job's budget. The payer is a party account or the Treasury's seed budget."""
        with self._lock:
            account = job_account(job_id)
            _check_account(payer_account)
            _need(
                payer_account.startswith("party:") or payer_account == TREASURY_SEED,
                "a job is funded from a party's free balance or from the Treasury's seed budget",
            )
            _need(job_id not in self._job_payer, "this job already has a lock")
            A.check_units(units)
            _need(units > 0, "a job's budget must be more than zero")
            entry = self._post(
                KIND_LOCK,
                [Move(payer_account, asset, -units), Move(account, asset, units)],
                {"job_id": job_id, "payer": payer_account},
                note,
                asset,
                units,
                need_price=False,
            )
            self._job_payer[job_id] = (payer_account, asset)
            return entry

    def settle(
        self,
        job_id: str,
        supplier_address: str,
        tax_bp: int,
        accept_bp: int = BP,
        note: str = "",
        gross_units: int | None = None,
        admit: Any = None,
        gate: Callable[[str], None] | None = None,
    ) -> Settlement:
        """Pay a job out of its lock: supplier, tax, and a refund of any part not accepted.

        accept_bp is the accepted share of the lock (10,000 = all of it); gross_units,
        when given, names the accepted amount directly (an award below the budget). The
        tax is taken from the accepted amount; the supplier receives the rest of it.
        Needs a price for the job's asset at this moment: no price, no settlement.

        v15r5h (an owner ruling): gate(time), when given, is asked inside the lock about the ONE clock reading
        this entry is written with (_movement_time); it raises to refuse and nothing is written.
        """
        with self._lock:
            _need(job_id in self._job_payer, "this job has no lock")
            _need(job_id not in self._job_closed, "this job is already closed")
            _need(0 < accept_bp <= BP, "accept_bp must be between 1 and 10000")
            payer_account, asset = self._job_payer[job_id]
            locked = self.balance(job_account(job_id), asset)
            _need(locked > 0, "this job holds nothing")
            try:
                quote = self._oracle.quote(asset)
            except PriceUnavailable as exc:
                raise EscrowError(f"no price, no settle: {exc}") from None
            if gross_units is None:
                gross = _round_half_up(Fraction(locked * accept_bp, BP))
            else:
                A.check_units(gross_units)
                _need(gross_units <= locked, "the accepted amount is more than the job holds")
                gross = gross_units
                accept_bp = (gross * BP) // locked
            _need(gross > 0, "the accepted amount rounds to nothing")
            tax = tax_units(gross, tax_bp)
            net = gross - tax
            refund = locked - gross
            moves = [Move(job_account(job_id), asset, -locked)]
            if net > 0:
                moves.append(Move(party(supplier_address), asset, net))
            if tax > 0:
                moves.append(Move(TREASURY_TAX, asset, tax))
            if refund > 0:
                moves.append(Move(payer_account, asset, refund))
            when = self._movement_time(gate)
            entry = self._post(
                KIND_SETTLE,
                moves,
                {
                    "job_id": job_id,
                    "supplier": supplier_address,
                    "payer": payer_account,
                    "tax_bp": tax_bp,
                    "accept_bp": accept_bp,
                    "gross_units": gross,
                    "tax_units": tax,
                    "refund_units": refund,
                },
                note,
                asset,
                gross,
                need_price=True,
                quote=quote,
                admit=admit,  # DEFS r18f: asked with the time of this entry, before anything is written (_post)
                when=when,
            )
            self._job_closed.add(job_id)
            return Settlement(
                job_id=job_id,
                asset=asset,
                gross_units=gross,
                supplier_units=net,
                tax_units=tax,
                refund_units=refund,
                gross_usd_micro=quote.value_usd_micro(gross),
                supplier_usd_micro=quote.value_usd_micro(net),
                tax_usd_micro=quote.value_usd_micro(tax),
                quote=quote,
                entry_seq=entry.seq,
                entry_hash=entry.hash,
            )

    def settle_split(self, job_id: str, payouts: Sequence[tuple[str, int]], note: str = "",
                     admit: Any = None, gate: Callable[[str], None] | None = None) -> list[Settlement]:
        """Pay a SEEDED job's lock to its drawn suppliers in one entry (v3.1).

        payouts: [(supplier address, gross units), ...] in rank order, at most five,
        each above zero, no supplier twice, together no more than the lock. Seeded jobs
        pay no tax. What is not paid goes back to the seed budget. One Settlement per
        supplier; all share the same ledger entry (the refund is on the first).
        """
        with self._lock:
            _need(job_id in self._job_payer, "this job has no lock")
            _need(job_id not in self._job_closed, "this job is already closed")
            payer_account, asset = self._job_payer[job_id]
            _need(payer_account == TREASURY_SEED, "only a seeded job (paid from the seed budget) is split among drawn suppliers")
            _need(1 <= len(payouts) <= 5, "a seeded job pays one to five drawn suppliers")
            suppliers = [address for address, _ in payouts]
            _need(len(set(suppliers)) == len(suppliers), "a supplier is named twice")
            for _, units in payouts:
                A.check_units(units)
                _need(units > 0, "a payout must be above zero")
            locked = self.balance(job_account(job_id), asset)
            _need(locked > 0, "this job holds nothing")
            paid = sum(units for _, units in payouts)
            _need(paid <= locked, "the payouts are more than the job holds")
            try:
                quote = self._oracle.quote(asset)
            except PriceUnavailable as exc:
                raise EscrowError(f"no price, no settle: {exc}") from None
            refund = locked - paid
            moves = [Move(job_account(job_id), asset, -locked)]
            moves += [Move(party(address), asset, units) for address, units in payouts]
            if refund > 0:
                moves.append(Move(payer_account, asset, refund))
            when = self._movement_time(gate)  # v15r5h (an owner ruling): one clock reading, checked, then written
            entry = self._post(
                KIND_SETTLE,
                moves,
                {
                    "job_id": job_id,
                    "suppliers": suppliers,
                    "payer": payer_account,
                    "tax_bp": 0,
                    "gross_units": paid,
                    "payouts": [[address, units] for address, units in payouts],
                    "refund_units": refund,
                },
                note,
                asset,
                paid,
                need_price=True,
                quote=quote,
                admit=admit,  # DEFS r18f: asked with the time of this entry, before anything is written (_post)
                when=when,
            )
            self._job_closed.add(job_id)
            return [
                Settlement(
                    job_id=job_id,
                    asset=asset,
                    gross_units=units,
                    supplier_units=units,
                    tax_units=0,
                    refund_units=refund if index == 0 else 0,
                    gross_usd_micro=quote.value_usd_micro(units),
                    supplier_usd_micro=quote.value_usd_micro(units),
                    tax_usd_micro=0,
                    quote=quote,
                    entry_seq=entry.seq,
                    entry_hash=entry.hash,
                )
                for index, (_, units) in enumerate(payouts)
            ]

    def refund(self, job_id: str, note: str = "", admit: Any = None,
               gate: Callable[[str], None] | None = None) -> Entry:
        """Give a job's whole lock back to its payer (no delivery, or a lost dispute).

        DEFS r18f: admit(time), when given, is asked inside the ledger's lock with the time this entry will carry,
        before anything is written; it raises to refuse the refund (settle and settle_split take it too).
        v15r5h (an owner ruling): gate(time), when given: as in settle()."""
        with self._lock:
            _need(job_id in self._job_payer, "this job has no lock")
            _need(job_id not in self._job_closed, "this job is already closed")
            payer_account, asset = self._job_payer[job_id]
            locked = self.balance(job_account(job_id), asset)
            _need(locked > 0, "this job holds nothing")
            when = self._movement_time(gate)
            entry = self._post(
                KIND_REFUND,
                [Move(job_account(job_id), asset, -locked), Move(payer_account, asset, locked)],
                {"job_id": job_id, "payer": payer_account},
                note,
                asset,
                locked,
                need_price=False,
                admit=admit,
                when=when,
            )
            self._job_closed.add(job_id)
            return entry

    def refund_less_fee(self, job_id: str, fee_units: int, note: str = "") -> Entry:
        """G11 (an owner ruling): a job cancelled AFTER its bid close still owes the Treasury fee.
        The fee goes to the Treasury tax account; the rest of the lock goes back to its payer.
        A refund entry (so a reload closes the job as before), with the fee in its ref."""
        with self._lock:
            _need(job_id in self._job_payer, "this job has no lock")
            _need(job_id not in self._job_closed, "this job is already closed")
            payer_account, asset = self._job_payer[job_id]
            locked = self.balance(job_account(job_id), asset)
            _need(locked > 0, "this job holds nothing")
            A.check_units(fee_units)
            _need(0 <= fee_units <= locked, "the fee is more than the job holds")
            moves = [Move(job_account(job_id), asset, -locked)]
            if locked - fee_units > 0:
                moves.append(Move(payer_account, asset, locked - fee_units))
            if fee_units > 0:
                moves.append(Move(TREASURY_TAX, asset, fee_units))
            entry = self._post(
                KIND_REFUND,
                moves,
                {"job_id": job_id, "payer": payer_account, "treasury_fee_units": fee_units},
                note,
                asset,
                locked,
                need_price=False,
            )
            self._job_closed.add(job_id)
            return entry

    # ------------------------------------------------------------------ Treasury movements

    def transfer(self, source: str, target: str, asset: str, units: int, authority: str, note: str = "") -> Entry:
        """Move value between two Treasury accounts, naming the decision that allows it."""
        with self._lock:
            _need(source in TREASURY_ACCOUNTS and target in TREASURY_ACCOUNTS, "transfers are between Treasury accounts only")
            _need(source != target, "source and target are the same account")
            _need(target != TREASURY_MISSION, "the mission account receives owner emission only")
            _need(
                source != TREASURY_MISSION or target == TREASURY_SEED,
                "owner emission leaves the mission account only for the seed budget (seeded tasks paid in alpha)",
            )
            _need(isinstance(authority, str) and bool(authority.strip()), "a transfer names its authority")
            A.check_units(units)
            _need(units > 0, "an amount must be more than zero")
            return self._post(
                KIND_TRANSFER,
                [Move(source, asset, -units), Move(target, asset, units)],
                {"authority": authority},
                note,
                asset,
                units,
                need_price=False,
            )

    def spend(
        self,
        account: str,
        asset: str,
        units: int,
        chain_ref: Mapping[str, Any],
        category: str,
        authority: str,
        note: str = "",
    ) -> Entry:
        """Enter a Treasury payment that was signed outside and seen on chain."""
        with self._lock:
            _need(account in TREASURY_ACCOUNTS, "only the Treasury spends through this entry")
            _need(isinstance(category, str) and bool(category.strip()) and len(category) <= 40, "a payment names its category")
            _need(
                not any(word in category.lower() for word in ("contribution", "contributor", "repay")),
                "a contributor's logged cost is a contribution: never repaid from any ROA source (#5947 Q2, #5968 item 3);"
                " the only repayment is the Validator Operator's, from its fee",
            )
            _need(
                account != TREASURY_MISSION or category in MISSION_PURPOSES,
                "owner emission is spent on a mission purpose only: " + ", ".join(MISSION_PURPOSES),
            )
            _need(isinstance(authority, str) and bool(authority.strip()), "a payment names its authority")
            A.check_units(units)
            _need(units > 0, "an amount must be more than zero")
            ref = self._use_chain_ref(chain_ref)
            entry = self._post(
                KIND_SPEND,
                [Move(account, asset, -units), Move(WORLD, asset, units)],
                {"chain": ref, "category": category, "authority": authority},
                note,
                asset,
                units,
                need_price=False,
            )
            self._seen_chain_refs.add(ref["extrinsic_hash"])
            return entry

    def record_conversion(
        self,
        account: str,
        from_asset: str,
        from_units: int,
        to_asset: str,
        to_units: int,
        chain_ref: Mapping[str, Any],
        note: str = "",
    ) -> Entry:
        """Enter a swap that was signed outside and seen on chain (for example alpha to TAO)."""
        with self._lock:
            _need(account in TREASURY_ACCOUNTS, "only Treasury holdings are converted")
            _need(account != TREASURY_MISSION, "owner emission is never sold or converted from the escrow account; mission conversions go through the mission budget (purpose code + monthly cap, A3)")
            _need(from_asset != to_asset, "a conversion changes the asset")
            A.check_units(from_units)
            A.check_units(to_units)
            _need(from_units > 0 and to_units > 0, "both sides of a conversion must be more than zero")
            ref = self._use_chain_ref(chain_ref)
            before = try_quote(self._oracle, from_asset)
            after = try_quote(self._oracle, to_asset)
            details: dict[str, Any] = {"chain": ref, "from_asset": from_asset, "to_asset": to_asset}
            if before is not None and after is not None:
                details["value_before_usd_micro"] = before.value_usd_micro(from_units)
                details["value_after_usd_micro"] = after.value_usd_micro(to_units)
            entry = self._post(
                KIND_CONVERT,
                [
                    Move(account, from_asset, -from_units),
                    Move(WORLD, from_asset, from_units),
                    Move(WORLD, to_asset, -to_units),
                    Move(account, to_asset, to_units),
                ],
                details,
                note,
                to_asset,
                to_units,
                need_price=False,
            )
            self._seen_chain_refs.add(ref["extrinsic_hash"])
            return entry

    # ------------------------------------------------------------------ the dollar view

    def statement(self, prefix: str = "") -> dict[str, Any]:
        """Holdings now, each with its dollar value at today's quote. Dollars are the display."""
        lines = []
        total = 0
        unpriced = []
        quotes: dict[str, Quote | None] = {}
        for (account, asset), units in sorted(self._balances.items()):
            if account == WORLD or units == 0 or not account.startswith(prefix):
                continue
            if asset not in quotes:
                quotes[asset] = try_quote(self._oracle, asset)
            quote = quotes[asset]
            value = None if quote is None else quote.value_usd_micro(units)
            if value is None:
                unpriced.append(asset)
            else:
                total += value
            lines.append(
                {
                    "account": account,
                    "asset": asset,
                    "units": units,
                    "amount": A.format_units(units, asset),
                    "usd_micro": value,
                    "usd": "unpriced" if value is None else usd_text(value),
                }
            )
        return {
            "time": self._clock(),
            "lines": lines,
            "total_usd_micro": total,
            "total_usd": usd_text(total),
            "unpriced_assets": sorted(set(unpriced)),
            "quotes": {asset: quote.to_dict() for asset, quote in sorted(quotes.items()) if quote is not None},
        }

    # ------------------------------------------------------------------ checking and storing

    def verify(self) -> None:
        """Recompute every hash and every balance from the first entry. Raises on any break."""
        prev = GENESIS_HASH
        balances: dict[tuple[str, str], int] = {}
        for index, entry in enumerate(self._entries, start=1):
            _need(entry.seq == index, f"entry {index} has the wrong number")
            _need(entry.prev == prev, f"entry {index} does not follow the entry before it")
            _need(hash_canonical(entry.body()) == entry.hash, f"entry {index} was changed after it was written")
            sums: dict[str, int] = {}
            for move in entry.moves:
                sums[move.asset] = sums.get(move.asset, 0) + move.units
                key = (move.account, move.asset)
                balances[key] = balances.get(key, 0) + move.units
            _need(all(total == 0 for total in sums.values()), f"entry {index} does not balance")
            for (account, asset), units in balances.items():
                _need(account == WORLD or units >= 0, f"entry {index} leaves {account} below zero in {asset}")
            prev = entry.hash
        clean = {key: units for key, units in balances.items() if units != 0}
        _need(clean == self._balances, "the balances do not match the entries")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": LEDGER_SCHEMA,
            "head": self.head_hash(),
            "entries": [entry.body() | {"hash": entry.hash} for entry in self._entries],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], oracle: PriceOracle, clock: Callable[[], str]) -> "EscrowLedger":
        _need(isinstance(raw, Mapping) and raw.get("schema") == LEDGER_SCHEMA, f"not a {LEDGER_SCHEMA} file")
        ledger = cls(oracle, clock)
        for item in raw.get("entries", []):
            moves = tuple(Move(move["account"], move["asset"], move["units"]) for move in item["moves"])
            entry = Entry(
                seq=item["seq"],
                time=item["time"],
                kind=item["kind"],
                moves=moves,
                usd_micro=item["usd_micro"],
                quotes=tuple(dict(quote) for quote in item["quotes"]),
                ref=dict(item["ref"]),
                note=item["note"],
                prev=item["prev"],
                hash=item["hash"],
            )
            ledger._entries.append(entry)
            for move in moves:
                key = (move.account, move.asset)
                ledger._balances[key] = ledger._balances.get(key, 0) + move.units
            chain = entry.ref.get("chain")
            if isinstance(chain, Mapping) and "extrinsic_hash" in chain:
                ledger._seen_chain_refs.add(chain["extrinsic_hash"])
            if entry.kind == KIND_LOCK:
                ledger._job_payer[entry.ref["job_id"]] = (entry.ref["payer"], moves[0].asset)
            if entry.kind in (KIND_SETTLE, KIND_REFUND):
                ledger._job_closed.add(entry.ref["job_id"])
        ledger._balances = {key: units for key, units in ledger._balances.items() if units != 0}
        _need(raw.get("head") == ledger.head_hash(), "the file's head hash does not match its entries")
        ledger.verify()
        return ledger

    def save(self, path: str | os.PathLike[str]) -> None:
        """Write the ledger to a file in one step (write beside, then rename).
        DEFS r14: the write is DURABLE: the new file is flushed before the rename and the directory after it.
        DEFS r17: the save goes through the fence and the gate. A FENCED ledger is not written anywhere
        (CommitUncertain): its memory may be one entry behind its own file, and a save over that file would put the
        older book over the newer one. A path that is, or whose write path is, the existing file of a
        marketplace's other book is refused by that marketplace's gate (EscrowError) before anything is written.
        A failed write raises OSError, as before.
        DEFS r18: the target is a REAL path (path_alias_problem), as for a bind: a link, a path through a link or
        a write path (.tmp) that is a link is refused (EscrowError) before anything is written; and the gate
        refuses a path reserved by the marketplace's other book also while that book's file does not exist yet.
        A save to any other path is a COPY (an export): it is not a write of the bound ledger file, and it is
        allowed whatever the state of the two books."""
        with self._lock:
            self._fenced("save")
            alias = path_alias_problem(path)
            _need(alias is None, f"the ledger is not saved to this path: {alias}")
            target = Path(os.path.abspath(os.fspath(path)))
            refusal = self._gate_refusal("save", target)
            _need(refusal is None, f"the ledger is not saved to this path: {refusal}")
            self._write(target)

    def _write(self, target: Path) -> None:
        """DEFS r14 (M ledger durability): write beside, flush the file (fsync), rename, flush the directory (fsync).
        Raises OSError; the caller decides what a failure means.
        DEFS r15 (M1): a failure AFTER the rename is raised as _AfterRename (an OSError): the file holds the new
        book. Any other OSError came before the rename: the file is as it was.
        DEFS r18: EVERY write resolves its path again first (path_alias_problem). A bound path that has become a
        link since the bind, a link put into a folder above it, or a link at the write path (.tmp) is an OSError
        raised BEFORE anything is opened: for an entry that is a definite refusal (EscrowError, the entry is
        taken back, the file is untouched)."""
        alias = path_alias_problem(target)
        if alias is not None:
            raise OSError(errno.ELOOP, alias)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        # DEFS r18b (review V18 M2): the write path is made anew and exclusively (clear_write_path, then mode "x"). r18
        # opened whatever was there with "w": a second name of the book itself at <file>.tmp (a hard link) had the
        # book emptied before the rename, and a failure before the rename was then NOT "the file is as it was"
        clear_write_path(temporary)
        with open(temporary, "x", encoding="utf-8") as handle:
            handle.write(json.dumps(self.to_dict(), indent=1, sort_keys=True))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        try:
            folder = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        except OSError as exc:
            raise _AfterRename(exc.errno, exc.strerror or str(exc)) from None

    @classmethod
    def load(cls, path: str | os.PathLike[str], oracle: PriceOracle, clock: Callable[[], str],
             *, durable: bool = False) -> "EscrowLedger":
        """DEFS r14: durable=True binds the loaded ledger to its file (every later entry is on disk before its call
        returns). The default keeps the old contract: a ledger in memory that its caller saves.
        DEFS r17: durable=True also makes the book that was just read a DURABLE head before the ledger is bound to
        it: the file and its directory are flushed (fsync). A process that died between a rename and its
        directory flush leaves a file that reads well and that a power loss could still take back; the next
        entry, and every record the marketplace drops on the strength of this book, must not stand on that. A
        flush that fails refuses the load (EscrowError: no bound ledger; the file is untouched).
        DEFS r18: durable=True binds at the REAL path only, as persist_to does (path_alias_problem): a path that is
        a link or passes through one is refused before the file is read, and the binding is the real absolute
        path. A plain load (durable=False) binds nothing and reads whatever path it is given, as before.
        DEFS r18b (review V18 M2): durable=True binds EXACTLY the file it read. r18 checked the lexically normalised
        path, read the path as it was spelled, and bound the normalised one: with a ".." step after a linked
        folder those were two files. Now: a spelling with ".." is refused; ONE target (the real absolute path) is
        chosen before anything is opened; that target is opened once, without following a link, and the book is
        read from that open file, which is also the one that is flushed; and before the binding stands the name
        must still be a regular file that IS the file read (same device and inode) at its real path. Anything
        else refuses the load (EscrowError: no bound ledger, nothing written)."""
        if not durable:
            return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")), oracle, clock)
        spelling = path_spelling_problem(path)
        _need(spelling is None, f"no ledger is bound to this path: {spelling}")
        alias = path_alias_problem(path)
        _need(alias is None, f"no ledger is bound to this path: {alias}")
        target = Path(os.path.abspath(os.fspath(path)))
        opened = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))  # a missing file raises OSError, as before
        try:
            seen = os.fstat(opened)
            _need(stat.S_ISREG(seen.st_mode), "no ledger is bound to this path: it is not a regular file")
            with os.fdopen(os.dup(opened), "r", encoding="utf-8") as handle:
                text = handle.read()
            ledger = cls.from_dict(json.loads(text), oracle, clock)
            try:
                os.fsync(opened)
                folder = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(folder)
                finally:
                    os.close(folder)
            except OSError as exc:
                raise EscrowError("the ledger file could not be made durable at load (file and directory flush): "
                                  f"{exc.strerror or exc}; no ledger is bound") from None
            try:
                named = os.stat(target, follow_symlinks=False)
            except OSError:
                named = None
            _need(named is not None and stat.S_ISREG(named.st_mode)
                  and (named.st_dev, named.st_ino) == (seen.st_dev, seen.st_ino) and path_alias_problem(target) is None,
                  "the ledger file at this path is not the file that was read (it was replaced or moved while it was "
                  "loaded): no ledger is bound; load it again")
        finally:
            os.close(opened)
        ledger._path = target
        return ledger
