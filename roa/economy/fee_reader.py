"""RAIL-F (an owner ruling, #6921): the chain read of a Rail F Treasury fee.

Rail F is fee only: the buyer pays the supplier off-protocol, and the protocol only requires a
Treasury fee transfer (Balances transfer, e.g. balances.transfer_keep_alive) from the buyer's
coldkey to the CONFIGURED treasury_fee_address (network config). The buyer names the transfer
for a job as a claim (block number + extrinsic hash). This module:

    1. reads that block (SubstrateFeeSource, duck-typed over a sync SubstrateInterface) and
       finds the transfer by its extrinsic hash: the Balances.Transfer EVENT of that extrinsic
       (from, to, amount), ExtrinsicSuccess, and the block time (Timestamp.Now);
    2. checks it for the job (read_fee): sender = the buyer coldkey (the poster, or a member
       poster's coldkey), receiver = treasury_fee_address, block time inside the job window
       [posted_utc, settled_utc + FEE_GRACE_HOURS] (no end for an owed fee after a cancel),
       amount >= the fee due at the LOWER of the spot and the 7-day average TAO price with the
       2% tolerance (contribution.read_fee_transfer), and the tx
       hash recorded ONCE (FeeTxRegistry: the first job keeps it, no reuse);
    3. returns one fee evidence row (schema roa.rail-f-fee/1). A missing, short, late,
       misdirected or reused fee = ok false = the job counts for nobody.

Rail F FIX-5: the TAO/USD of a row is the price of its own payment block (the lower of the spot at the
block time and the average of the 7 days before), read from fixed public sources (roa.economy.tao_usd)
by the daily run, published per row, and read again by every verifier (verify_fee_row ->
public_price_problems): more than 5% off, or too few sources answering, and the row is refused.

The holder of the fee address (#6921: "interim-signer" or "entity", from the network file) is
recorded in every row. Nothing here holds keys or sends anything.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Mapping, Sequence

from roa.economy import contribution as C
from roa.economy import signed as S
from roa.economy.params import BP, RAIL_FEE, EconomyParams

#: [proposed] the fee may be paid from posting until 24 h after settlement (the 72 h hold
#: still runs before credit, so the read is done before the scoring day).
FEE_GRACE_HOURS = 24
TRANSFER_CALLS = ("transfer_keep_alive", "transfer_allow_death", "transfer")
#: G13 (G12-01/G12-03): the networks where a fee read needs a PERSISTED tx registry and a
#: claim signed by the buyer. A local chain and library tests may run without them.
STRICT_NETWORKS = ("test", "finney")
#: G13 FIX-3: the only network name that may read without a registry, a claim and a spot
#: price. Any other name (None, a misspelt or unknown name) is read as strict: fail closed.
OPEN_NETWORK = "local"


def _tx_key(tx_hash: Any) -> str:
    """G13 FIX-3: one form of a tx hash for reuse checks (lower case, 0x); a malformed hash is
    kept as its lower-case text so two spellings of one bad hash still meet."""
    try:
        return norm_tx(tx_hash)
    except FeeReadError:
        return str(tx_hash).lower()
FEE_CLAIM_SCHEMA = "roa.fee-claim/1"
_TX = re.compile(r"^0x[0-9a-f]{64}$")


class FeeReadError(ValueError):
    pass


@dataclass(frozen=True)
class FeeTransfer:
    tx_hash: str
    block: int
    block_utc: str
    sender: str
    receiver: str
    amount_rao: int
    success: bool


def norm_tx(tx_hash: Any) -> str:
    text = str(tx_hash or "").lower()
    if not text.startswith("0x"):
        text = "0x" + text
    if not _TX.match(text):
        raise FeeReadError("a tx hash is 0x + 64 hex characters")
    return text


def _utc(ms: int) -> str:
    return _dt.datetime.fromtimestamp(int(ms) / 1000, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plus_hours(utc: str, hours: int) -> str:
    when = _dt.datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ") + _dt.timedelta(hours=hours)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _value(item: Any) -> Any:
    if isinstance(item, (Mapping, list, tuple, str, int, bytes)) or item is None:
        return item
    return getattr(item, "value", item)


def _event_parts(raw: Any) -> tuple[Any, str, str, Any]:
    ev = _value(raw)
    if not isinstance(ev, Mapping):
        return None, "", "", None
    idx = ev.get("extrinsic_idx")
    inner = ev.get("event") if isinstance(ev.get("event"), Mapping) else ev
    module = inner.get("module_id") or inner.get("event_module") or ""
    name = inner.get("event_id") or inner.get("event_name") or ""
    return idx, str(module), str(name), inner.get("attributes")


def _transfer_attrs(attrs: Any) -> tuple[str, str, int] | None:
    try:
        if isinstance(attrs, Mapping):
            return str(attrs["from"]), str(attrs["to"]), int(attrs["amount"])
        if isinstance(attrs, (list, tuple)) and len(attrs) == 3:
            return str(attrs[0]), str(attrs[1]), int(attrs[2])
    except (KeyError, TypeError, ValueError):
        return None
    return None


def _ex_hash(raw: Any) -> str | None:
    ex = _value(raw)
    h = ex.get("extrinsic_hash") if isinstance(ex, Mapping) else getattr(raw, "extrinsic_hash", None)
    if isinstance(h, (bytes, bytearray)):
        h = "0x" + bytes(h).hex()
    return None if h is None else str(h).lower()


def parse_block_transfer(block: int, block_utc: str, extrinsics: Sequence[Any], events: Sequence[Any],
                         tx_hash: str) -> FeeTransfer | None:
    """The Balances transfer made by extrinsic tx_hash in this block, read from its EVENTS (the
    chain's own record of who paid whom how much), or None when the block has no such transfer."""
    want = norm_tx(tx_hash)
    index = None
    for i, raw in enumerate(extrinsics):
        h = _ex_hash(raw)
        if h is not None and h in (want, want[2:]):
            index = i
            ex = _value(raw)
            call = ex.get("call") if isinstance(ex, Mapping) else None
            # G13 (G12-06 review / G12-09 review): fail closed - a call that does not decode as a
            # mapping (batch, proxy, unknown shape) is never read as a fee transfer
            if not isinstance(call, Mapping) or (call.get("call_module") != "Balances"
                                                 or call.get("call_function") not in TRANSFER_CALLS):
                return None
            break
    if index is None:
        return None
    found = None
    transfers = 0
    success = False
    for raw in events:
        idx, module, name, attrs = _event_parts(raw)
        if idx != index:
            continue
        if module == "Balances" and name == "Transfer":
            transfers += 1
            if found is None:
                found = _transfer_attrs(attrs)
        if module == "System" and name == "ExtrinsicSuccess":
            success = True
    if found is None or transfers != 1:  # G13 (G12-09): exactly one Transfer event
        return None
    return FeeTransfer(want, int(block), block_utc, found[0], found[1], found[2], success)


class SubstrateFeeSource:
    """Reads one transfer from a chain through a sync SubstrateInterface-like object
    (get_block_hash, get_block, get_events, query)."""

    def __init__(self, substrate: Any) -> None:
        self._s = substrate

    def finalised_head(self) -> int | None:
        """Rail F FIX-2 (RF-03): the finalised block number, or None when the chain object cannot say."""
        head_hash = getattr(self._s, "get_chain_finalised_head", None)
        if not callable(head_hash):
            return None
        head = self._s.get_block_number(head_hash())
        return None if head is None else int(head)

    def transfer(self, block: int, tx_hash: str) -> FeeTransfer | None:
        # G13 (G12-09): only a FINALISED block is read (a block above the finalised head is not yet a fee)
        head_hash = getattr(self._s, "get_chain_finalised_head", None)
        if callable(head_hash):
            head = self._s.get_block_number(head_hash())
            if head is None or int(block) > int(head):
                return None
        block_hash = self._s.get_block_hash(int(block))
        if block_hash is None:
            return None
        got = self._s.get_block(block_hash=block_hash) or {}
        extrinsics = got.get("extrinsics") or []
        events = self._s.get_events(block_hash) or []
        now = _value(self._s.query("Timestamp", "Now", block_hash=block_hash))
        return parse_block_transfer(int(block), _utc(int(now)), extrinsics, events, tx_hash)


#: Rail F FIX-2 (RF-03): a fee block more than this many blocks below the finalised head is read
#: from the archive endpoint (a pruned node keeps the state of the last few hundred blocks only).
FEE_ARCHIVE_AFTER_BLOCKS = 256


class RoutedFeeSource:
    """Rail F FIX-2 (RF-03): reads a fee transfer from the weight-setting endpoint while the block is
    recent, and from an ARCHIVE endpoint when it is more than after_blocks below the finalised head
    (the fee is read days after it was paid; a pruned node no longer holds that state). The archive
    is opened only on the first old block. Each (block, tx) is read once per run (memo), so the
    re-read in run_epoch uses the same answer. An archive that cannot be opened is a FeeReadError
    (the caller treats it per row: not credited)."""

    def __init__(self, recent: Any, archive_open: Any = None, after_blocks: int = FEE_ARCHIVE_AFTER_BLOCKS) -> None:
        self._recent = recent
        self._archive_open = archive_open
        self._archive: Any = None
        self._archive_failed = False  # FIX-3: a failed open is remembered for the run (fail fast)
        self._after = int(after_blocks)
        self._memo: dict[tuple[int, str], Any] = {}

    def _head(self) -> int | None:
        reader = getattr(self._recent, "finalised_head", None)
        return reader() if callable(reader) else None

    def source_for(self, block: int) -> Any:
        if self._archive_open is None:
            return self._recent
        head = self._head()
        if head is None or int(head) - int(block) <= self._after:
            return self._recent
        if self._archive is None:
            if self._archive_failed:
                raise FeeReadError("the fee block is older than the recent window and the archive chain source could not be opened earlier in this run")
            self._archive = self._archive_open()
            if self._archive is None:
                self._archive_failed = True
                raise FeeReadError("the fee block is older than the recent window and no archive chain source could be opened")
        return self._archive

    def transfer(self, block: int, tx_hash: str) -> Any:
        key = (int(block), norm_tx(tx_hash))
        if key not in self._memo:
            self._memo[key] = self.source_for(key[0]).transfer(key[0], tx_hash)
        return self._memo[key]


class FeeTxRegistry:
    """tx hash -> job id, recorded once. A hash already recorded for another job is refused.
    Persisted to a JSON file when path is given (so a restart does not forget a used hash)."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self._path = None if path is None else os.fspath(path)
        self.persisted = self._path is not None  # G13: test/finney refuse a registry kept only in memory
        self._used: dict[str, str] = {}
        if self._path is not None and os.path.exists(self._path):
            with open(self._path, encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
                raise FeeReadError("the fee tx registry file is malformed")
            self._used = dict(raw)

    def owner(self, tx_hash: str) -> str | None:
        return self._used.get(norm_tx(tx_hash))

    def claim(self, tx_hash: str, job_id: str) -> str | None:
        """None when the hash is (now) this job's; a problem text when another job holds it."""
        key = norm_tx(tx_hash)
        held = self._used.get(key)
        if held is not None and held != job_id:
            return f"the fee transfer {key} is already used for job {held} (no reuse)"
        if held is None:
            # Rail F build: the file is written (and synced) BEFORE the hash is bound in memory, so a
            # failed write binds nothing and a retry writes again (a restart never frees a used hash).
            used = dict(self._used)
            used[key] = job_id
            if self._path is not None:
                tmp = self._path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(used, fh, sort_keys=True)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self._path)
            self._used = used
        return None


def buyer_coldkeys(job: Any, members: Any = None) -> set[str]:
    """The addresses that may pay the fee: the poster itself, and a member poster's coldkey."""
    out = {job.poster}
    member = members.get(job.poster) if members is not None else None
    if member is not None:
        out.add(member.coldkey)
    return out


def open_fee_claim(data: Any, job: Any, members: Any = None) -> dict[str, Any]:
    """G13 (review G12-02): a fee claim is a record signed by the buyer (the poster or a member
    poster's coldkey) in domain ROA-FEE-CLAIM/1 naming job_id, block and tx_hash. Only the buyer
    can bind its transfer to one of its jobs, so a third party cannot misbind it first.
    Returns the record; raises S.SignedError / FeeReadError when it does not hold."""
    signed = S.parse(data)
    if signed.signer not in buyer_coldkeys(job, members):
        raise FeeReadError("the fee claim is not signed by the job's buyer")
    record = S.open_signed(signed.to_dict(), S.DOMAIN_FEE_CLAIM, signer=signed.signer)
    if set(record) != {"schema", "job_id", "block", "tx_hash"} or record["schema"] != FEE_CLAIM_SCHEMA:
        raise FeeReadError(f"a fee claim holds exactly schema ({FEE_CLAIM_SCHEMA}), job_id, block, tx_hash")
    if record["job_id"] != job.job_id:
        raise FeeReadError("the fee claim names another job")
    if isinstance(record["block"], bool) or not isinstance(record["block"], int) or record["block"] < 0:
        raise FeeReadError("the fee claim block is a whole number")
    record["tx_hash"] = norm_tx(record["tx_hash"])
    record["signer"] = signed.signer
    return record


def _as_fraction(value: Any) -> Fraction | None:
    """G13 FIX-3: a row's USD micro field (an int or a fraction text such as "49999999/10")."""
    try:
        return Fraction(str(value))
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _window_end(job: Any) -> str | None:
    """G13 (review G12-05): settled jobs end at settled_utc, cancelled ones at cancel_utc."""
    end = getattr(job, "settled_utc", None) or getattr(job, "cancel_utc", None)
    return None if end is None else str(end)


def read_fee(job: Any, transfer: FeeTransfer | None, *, tx_hash: str, treasury_fee_address: str | None,
             treasury_holder: str | None, params: EconomyParams, tao_prices_7d: Sequence[int],
             members: Any = None, registry: FeeTxRegistry | None = None, network: str | None = None,
             claim: Any = None, tao_spot_usd_micro: int | None = None, owed_fee: bool = False) -> dict[str, Any]:
    """One fee evidence row for a Rail F job (ok true = the job may count).

    G13: on every network other than "local" (test, finney, and any unknown or missing name)
    the read needs a persisted registry (review G12-01), a fee claim signed by the buyer that
    names this job, block and tx hash (review G12-02), and a spot TAO price: the TAO received is
    valued at the LOWER of spot and the 7-day average. owed_fee=True (a fee owed after a cancel)
    reads with no end to the window: an owed fee may be paid at any time."""
    problems: list[str] = []
    if network != OPEN_NETWORK:
        if network not in STRICT_NETWORKS:
            problems.append("unknown network name - read as strict (registry, signed claim and spot price required)")
        if registry is None or not registry.persisted:
            problems.append("no fee registry - REFUSED (a persisted fee tx registry is required on this network)")
        if claim is None:
            problems.append("no fee claim signed by the buyer - REFUSED")
        if tao_spot_usd_micro is None:
            problems.append("no spot TAO price - REFUSED (the fee is priced at the lower of spot and 7-day average)")
    if claim is not None:
        try:
            opened = open_fee_claim(claim, job, members)
            if opened["tx_hash"] != norm_tx(tx_hash) or (transfer is not None and opened["block"] != transfer.block):
                problems.append("the signed fee claim names another transfer")
        except (FeeReadError, S.SignedError) as exc:
            problems.append(f"the fee claim does not hold: {exc}")
    if getattr(job, "rail", None) != RAIL_FEE:
        problems.append("the job is not a Rail F job")
    try:
        key = norm_tx(tx_hash)
    except FeeReadError as exc:
        key = None
        problems.append(str(exc))
    if treasury_fee_address is None:
        problems.append("no treasury_fee_address is configured")
    if transfer is None:
        problems.append("no fee transfer was found on chain for this claim")
    else:
        if key is not None and transfer.tx_hash != key:
            problems.append("the transfer read is not the claimed one")
        if not transfer.success:
            problems.append("the fee transfer extrinsic did not succeed")
        if transfer.sender not in buyer_coldkeys(job, members):
            problems.append("the fee transfer is not from the buyer's coldkey")
        if transfer.receiver != treasury_fee_address:
            problems.append("the fee transfer does not go to the configured treasury_fee_address")
        start = getattr(job, "posted_utc", None)
        end = _window_end(job)
        if start is None:
            problems.append("the job has no posted time")
        elif owed_fee:
            if transfer.block_utc < start:
                problems.append("the fee transfer is outside the job window")
        elif end is None:
            problems.append("the job has no settled or cancel time: the fee window is not known yet")
        elif not (start <= transfer.block_utc <= _plus_hours(end, FEE_GRACE_HOURS)):
            problems.append("the fee transfer is outside the job window")
    base = C.read_fee_transfer(
        job_id=job.job_id, declared_value_usd_micro=job.gross_usd_micro, memo_job_id=job.job_id,
        received_rao=transfer.amount_rao if transfer is not None else 0, params=params,
        tao_prices_7d=list(tao_prices_7d), tao_spot_usd_micro=tao_spot_usd_micro,
    )
    if not problems and not base["problems"] and key is not None and registry is not None:
        why = registry.claim(key, job.job_id)  # recorded once, only for an otherwise good read
        if why:
            problems.append(why)
    all_problems = list(base["problems"]) + problems
    ok = not all_problems
    row = dict(base)
    row.update({
        "ok": ok,
        "problems": all_problems,
        "i_usd_micro": base["i_usd_micro"] if ok else "0",
        "tx_hash": key,
        "block": transfer.block if transfer is not None else None,
        "block_utc": transfer.block_utc if transfer is not None else None,
        "from": transfer.sender if transfer is not None else None,
        "to": transfer.receiver if transfer is not None else None,
        "amount_rao": transfer.amount_rao if transfer is not None else 0,
        "treasury_fee_address": treasury_fee_address,
        "treasury_holder": treasury_holder,  # an owner ruling: recorded in every fee evidence row
    })
    return row


def reused_tx_jobs(rows: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Rebuild-side: job ids whose OK rows share one tx hash (all of them count for nobody).

    G13 (review G12-01): only rows with ok true count here. A failed row that names another
    job's public tx hash harms nobody (it is already zero), so a rival cannot zero an honest
    job by filing a bad claim with its hash."""
    seen: dict[str, list[str]] = {}
    for job_id, row in rows.items():
        if not isinstance(row, Mapping) or row.get("ok") is not True:
            continue
        tx = row.get("tx_hash")
        if tx:
            seen.setdefault(_tx_key(tx), []).append(job_id)  # G13 FIX-3: one case / 0x form
    return sorted(j for jobs in seen.values() if len(jobs) > 1 for j in jobs)


def reused_tx_across_days(days: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> list[tuple[str, str]]:
    """G13 (review G12-01, review G12-03b): check over the published fee rows of many days
    ({day: {job_id: row}}); pipeline.check_chain_of_days calls it for a chain of evidence files. A tx hash credited (ok true) in more than one job, on any days,
    is refused for every job after the first one (by day, then job id). Returns (day, job_id)
    pairs that must count for nobody."""
    first: dict[str, tuple[str, str]] = {}
    out: list[tuple[str, str]] = []
    for day in sorted(days):
        for job_id in sorted(days[day]):
            row = days[day][job_id]
            if not isinstance(row, Mapping) or row.get("ok") is not True or not row.get("tx_hash"):
                continue
            tx = _tx_key(row["tx_hash"])  # G13 FIX-3: one case / 0x form
            if tx in first and first[tx][1] != job_id:
                out.append((day, job_id))
            else:
                first.setdefault(tx, (day, job_id))
    return out


def amount_problems(row: Mapping[str, Any], fee_due_usd_micro: Any = None) -> list[str]:
    """G13 FIX-3 (review G13-05): recompute that the TAO received (amount_rao x price_usd_micro)
    covers the fee due (with the 2% tolerance). Rail F build (review G13R2-02): when the caller
    gives fee_due_usd_micro (the job's fee, or the saved owed fee) the amount is checked against
    the HIGHER of that and the row's own fee due, so a row that types a small fee due gains nothing."""
    try:
        amount = row["amount_rao"]
        price = row["price_usd_micro"]
        due = _as_fraction(row["fee_due_usd_micro"])
    except KeyError:
        return ["the row does not publish its amount, price and fee due"]
    if fee_due_usd_micro is not None and due is not None:
        wanted = _as_fraction(fee_due_usd_micro)
        if wanted is None:
            return ["the fee due given for the check is malformed"]
        due = max(due, wanted)
    if (isinstance(amount, bool) or not isinstance(amount, int) or amount < 0 or isinstance(price, bool)
            or not isinstance(price, int) or price <= 0 or due is None or due <= 0):
        return ["the row's amount, price or fee due is malformed"]
    got = Fraction(amount * price, 10**9)
    if got * BP < due * (BP - C.RAIL_F_PRICE_TOLERANCE_BP):
        return ["the row's TAO amount does not cover the fee due at its own price"]
    return []


def row_problems(row: Mapping[str, Any], treasury_fee_address: str | None, fee_due_usd_micro: int | None = None,
                 window: tuple[str, str | None] | None = None, *, buyers: Any = None) -> list[str]:
    """G13 (review G12-03c): re-check an ok row's own published fields (pure data, no chain):
    it goes to the network file's treasury_fee_address, the row's address is that address,
    the credit is not above the fee due, and the block time is inside the job window.
    G13 FIX-3: the credit is read as a Fraction (a fee need not be a whole micro-USD); the TAO
    amount must cover the fee at the row's own price; when buyers is given the sender must be one
    of them; a window whose end is None has no end (an owed fee may be paid at any time)."""
    problems: list[str] = []
    if row.get("ok") is not True:
        return problems
    if treasury_fee_address is None or row.get("to") != treasury_fee_address or row.get("treasury_fee_address") != treasury_fee_address:
        problems.append("the row's fee receiver is not the network's treasury_fee_address")
    credit = _as_fraction(row.get("i_usd_micro") or 0)
    if credit is None or credit < 0:
        credit = Fraction(-1)
        problems.append("the row's credit is not a number")
    if fee_due_usd_micro is not None and credit > Fraction(str(fee_due_usd_micro)):
        problems.append("the row credits more than the job's fee")
    # FIX ROUND 2 (an owner ruling D-F2): the credit is never above the value received (amount x the row's price)
    amount, price = row.get("amount_rao"), row.get("price_usd_micro")
    if (isinstance(amount, int) and not isinstance(amount, bool) and isinstance(price, int) and not isinstance(price, bool)
            and amount >= 0 and price > 0 and credit > Fraction(amount * price, 10**9)):
        problems.append("the row credits more than the value the Treasury received")
    row_due = _as_fraction(row.get("fee_due_usd_micro"))
    if fee_due_usd_micro is not None and (row_due is None or row_due < Fraction(str(fee_due_usd_micro))):
        problems.append("the row's fee due is below the job's fee")  # Rail F build (review G13R2-02)
    if window is not None:
        stamp = row.get("block_utc")
        end_ok = window[1] is None or (isinstance(stamp, str) and stamp <= _plus_hours(window[1], FEE_GRACE_HOURS))
        if not isinstance(stamp, str) or stamp < window[0] or not end_ok:
            problems.append("the row's block time is outside the job window")
    if buyers is not None and row.get("from") not in set(buyers):
        problems.append("the row's sender is not the job's buyer")
    problems += amount_problems(row, fee_due_usd_micro)
    if not row.get("tx_hash") or row.get("block") is None:
        problems.append("the row has no block and tx hash to check on chain")
    return problems


def verify_row_on_chain(row: Mapping[str, Any], source: Any, *, buyers: Any, fee_due_usd_micro: Any = None) -> list[str]:
    """G13 (review G12-02): re-read an ok row's (block, tx_hash) from the chain and compare sender,
    receiver, amount, success and block time with the row. [] = it holds. Rail F build: called for
    every ok row by verify_fee_row, which pipeline.run_epoch runs (daily run and rebuild).
    G13 FIX-3 (review G13-05): also the sender must be one of buyers (the job's buyer coldkeys;
    required) and the amount must cover the fee due."""
    if row.get("ok") is not True:
        return []
    pre: list[str] = []
    if buyers is None or row.get("from") not in set(buyers):
        pre.append("the row's sender is not the job's buyer")
    pre += amount_problems(row, fee_due_usd_micro)
    if pre:
        return pre
    try:
        got = source.transfer(int(row["block"]), str(row["tx_hash"]))
    except Exception as exc:  # Rail F FIX-2 (RF-02/RF-03): any read error = the row does not hold
        return [f"the row cannot be re-read from the chain ({type(exc).__name__})"]
    if got is None:
        return ["the claimed fee transfer is not on chain"]
    problems = []
    for field, value in (("from", got.sender), ("to", got.receiver), ("amount_rao", got.amount_rao),
                         ("block_utc", got.block_utc)):
        if row.get(field) != value:
            problems.append(f"the row's {field} does not match the chain")
    if not got.success:
        problems.append("the fee transfer extrinsic did not succeed on chain")
    return problems


# ---------------------------------------------------------------------------------------------
# Rail F build: the full check of a published fee row (daily run AND rebuild; pipeline.run_epoch)
# ---------------------------------------------------------------------------------------------

#: Rail F FIX-5: the published TAO/USD of ONE fee row (inputs.fee_prices[job_id]), dated by the row's
#: own payment block (block_utc, the chain's block time, re-read on chain):
#:   {"asset": "tao", "readings": [{"day": YYYY-MM-DD, "usd_micro": n} x 7: the 7 UTC days before the payment
#:    day, oldest first, each the price at the end of that day], "spot": {"utc": block_utc, "usd_micro": n}}
TAO_PRICE_FIELDS = ("asset", "readings", "spot")
#: Rail F FIX-5: a published spot or 7-day average more than this far (5%) from the verifier's own reading
#: of the fixed public TAO/USD sources (roa.economy.tao_usd) is refused
PUBLISHED_PRICE_MAX_DEVIATION_BP = 500


def tao_prices_for_payment(prices: Any, payment_utc: Any) -> tuple[list[int], int | None, list[str]]:
    """(the 7 daily values, the spot, problems) of one fee row's published TAO/USD. Rail F FIX-5: a
    fee is priced at its OWN payment block, never at the scoring day: the readings are the 7
    consecutive UTC days ending the day before the payment day (asset "tao"), the spot is dated at
    the payment block time itself (spot.utc == the row's block_utc). Required on every network."""
    from roa.economy.params import price_7d_from_readings

    if not isinstance(prices, Mapping) or set(prices) != set(TAO_PRICE_FIELDS):
        return [], None, ["the row's TAO prices are {asset: tao, readings: [7 dated readings], spot: {utc, usd_micro}}"]
    try:
        paid = _dt.datetime.strptime(str(payment_utc), "%Y-%m-%dT%H:%M:%SZ").date()
    except ValueError:
        return [], None, ["the row has no payment block time to date its TAO prices"]
    try:
        price_7d_from_readings(prices["readings"], asset=prices["asset"], want_asset="tao", fix_day=paid.isoformat())
        if prices["readings"][-1]["day"] != (paid - _dt.timedelta(days=1)).isoformat():
            raise ValueError("the readings end the day before the payment day")
        values = [int(r["usd_micro"]) for r in prices["readings"]]
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        return [], None, [f"the TAO readings do not hold: {exc}"]
    spot_raw = prices["spot"]
    ok_shape = isinstance(spot_raw, Mapping) and set(spot_raw) == {"utc", "usd_micro"}
    value = spot_raw.get("usd_micro") if ok_shape else None
    if not ok_shape or spot_raw.get("utc") != payment_utc or isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return values, None, ["the spot TAO price is {utc (the payment block time), usd_micro > 0}"]
    return values, value, []


def _off(published: int, own: int) -> bool:
    return abs(published - own) * BP > PUBLISHED_PRICE_MAX_DEVIATION_BP * own


#: Rail F FIX-7 (review RAILF6 M2): the TAO paid must ALSO cover the fee at the verifier's OWN public price
#: (lower of its spot and 7-day average, same 2% tolerance), so the 5% band is verification noise, never a
#: discount a payer can aim for by publishing a price up to 5% high
OWN_PRICE_COVERAGE_CHECK = True


def public_price_problems(prices: Mapping[str, Any], payment_utc: str, price_reader: Any, network: str | None, *,
                          amount_rao: Any = None, fee_due_usd_micro: Any = None) -> list[str]:
    """Rail F FIX-5 (the self-attested price finding: the fee's price was the file's own word): the verifier reads TAO/USD ITSELF from
    the fixed public sources (price_reader: roa.economy.tao_usd.TaoUsdReader built from the reader's
    own network file) at the row's payment block, and refuses the row when the published spot or the
    published 7-day average is more than 5% from its own. When the sources cannot give a price, the
    row is refused too (fail closed): the published number is never trusted. On local the check runs
    when a reader is given; on test and finney a reader is required. prices must already hold
    (tao_prices_for_payment)."""
    from roa.economy import tao_usd as TU
    from roa.economy.oracle import usd_text
    from roa.economy.params import price_7d_avg

    if price_reader is None:
        if network == OPEN_NETWORK:
            return []
        return ["no public TAO/USD price reader to check the row's prices - REFUSED on this network"]
    try:
        own = price_reader.dated(payment_utc)
        own_spot = int(own["spot"]["usd_micro"])
        own_avg = price_7d_avg([int(r["usd_micro"]) for r in own["readings"]])
    except Exception as exc:  # any failed read = too few sources: never fall back on the published number
        why = str(exc) if isinstance(exc, (TU.PriceSourcesUnavailable, TU.PriceSourceError)) else type(exc).__name__
        if TU.OUTAGE not in why:  # FIX-6: an outage is always named as one (retry later)
            why = f"{TU.OUTAGE}: {why}"
        return [f"the TAO/USD price could not be read from enough public sources ({why}): not credited"]
    published_spot = int(prices["spot"]["usd_micro"])
    published_avg = price_7d_avg([int(r["usd_micro"]) for r in prices["readings"]])
    limit = f"{PUBLISHED_PRICE_MAX_DEVIATION_BP / 100:g}%"
    problems = []
    if _off(published_spot, own_spot):
        problems.append(f"the published TAO/USD at the payment block (USD {usd_text(published_spot)}) is more than {limit} "
                        f"from the public sources' (USD {usd_text(own_spot)}) - REFUSED (price mismatch: possible forgery, not an outage)")
    if _off(published_avg, own_avg):
        problems.append(f"the published 7-day TAO/USD average (USD {usd_text(published_avg)}) is more than {limit} "
                        f"from the public sources' (USD {usd_text(own_avg)}) - REFUSED (price mismatch: possible forgery, not an outage)")
    if OWN_PRICE_COVERAGE_CHECK and fee_due_usd_micro is not None \
            and isinstance(amount_rao, int) and not isinstance(amount_rao, bool) and amount_rao >= 0:
        from roa.economy.contribution import RAIL_F_PRICE_TOLERANCE_BP

        own_low = min(own_spot, own_avg)
        got = Fraction(amount_rao * own_low, 10**9)
        due = Fraction(fee_due_usd_micro)
        if got * BP < due * (BP - RAIL_F_PRICE_TOLERANCE_BP):
            problems.append(f"the TAO paid does not cover the fee at the public sources' own price (USD {usd_text(own_low)}) "
                            "- REFUSED (FIX-7: a published price inside the 5% band is never a discount)")
    return problems


#: the row fields that are re-derived from the chain amount and the published prices
_DERIVED_FIELDS = ("schema", "job_id", "declared_value_usd_micro", "rail", "fee_due_usd_micro", "received_usd_micro",
                   "i_usd_micro", "price_usd_micro", "price_source", "price_readings_7d")


def verify_fee_row(job: Any, row: Any, *, network: str | None, treasury_fee_address: str | None, members: Any,
                   params: EconomyParams, prices: Any, source: Any = None,
                   prior_txs: Mapping[str, str] | None = None, price_reader: Any = None) -> list[str]:
    """Rail F build (review H-2, review G13R2-02, review M-1; FIX-5: the self-attested price): the full re-check of ONE published fee row.
    [] = the row may credit its job. A row with ok false credits nothing and needs no check.
    For an ok row every one of these must hold:
      - the network is local, test or finney (anything else is refused);
      - row_problems: receiver = the network's treasury_fee_address (given by the reader, never
        taken from the row), sender = the job's buyer coldkey, block time in the job window, credit
        not above the job's fee, the row's fee due not below it, TAO x price covers the job's fee;
      - the price, the fee due, the credit and the price source are RE-DERIVED here from the row's
        amount and its OWN published TAO/USD, prices[job_id] (FIX-5: the 7 UTC days before the
        payment day and the spot at the payment block, tao_prices_for_payment;
        contribution.read_fee_transfer) and must equal the row's own (a typed price, fee due or
        credit is refused);
      - FIX-5 (public_price_problems): that published spot and 7-day average are within 5% of the
        verifier's OWN reading of the fixed public TAO/USD sources (price_reader, from the reader's
        own network file); no reader on test or finney, or too few sources answering = refused (the
        published number is never trusted);
      - verify_row_on_chain against source: the transfer is on chain as published. On test and
        finney a source is required; on local it is used when given;
      - the tx hash is not held by another job in prior_txs (hash -> job id of earlier days;
        case-normalised).
    """
    if not isinstance(row, Mapping) or row.get("job_id") != getattr(job, "job_id", None):
        return ["the fee row does not name its own job"]
    if row.get("ok") is not True:
        return []
    problems: list[str] = []
    if network not in STRICT_NETWORKS + (OPEN_NETWORK,):
        problems.append("a fee row needs the network name (local, test or finney) in the evidence")
    if getattr(job, "rail", None) != RAIL_FEE:
        problems.append("the job is not a Rail F job")
    if treasury_fee_address is None:
        problems.append("no treasury_fee_address is given for the check")
    fee_due = Fraction(job.gross_usd_micro * params.job_tax_bp, BP)
    start = getattr(job, "posted_utc", None)
    end = _window_end(job)
    if start is None or end is None:
        problems.append("the job has no posted and settled time: the fee window is not known")
    buyers = buyer_coldkeys(job, members)
    problems += row_problems(row, treasury_fee_address, fee_due_usd_micro=_fraction_str(fee_due),
                             window=(start or "", end) if start is not None and end is not None else None,
                             buyers=buyers)
    row_prices = prices.get(job.job_id) if isinstance(prices, Mapping) else None
    values, spot, price_problems = tao_prices_for_payment(row_prices, row.get("block_utc"))
    problems += price_problems
    if not price_problems:
        amount = row.get("amount_rao")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            problems.append("the row's TAO amount is malformed")
        else:
            again = C.read_fee_transfer(
                job_id=job.job_id, declared_value_usd_micro=job.gross_usd_micro, memo_job_id=job.job_id,
                received_rao=amount, params=params, tao_prices_7d=values, tao_spot_usd_micro=spot,
            )
            if not again["ok"]:
                problems.append("the fee does not hold at the row's published TAO prices: " + "; ".join(again["problems"]))
            for name in _DERIVED_FIELDS:
                if again.get(name) != row.get(name):
                    problems.append(f"the row's {name} is not what its amount and its published TAO prices give")
        # FIX-5 (the self-attested price): the published prices themselves must match the fixed public sources
        problems += public_price_problems(row_prices, row["block_utc"], price_reader, network,
                                          amount_rao=row.get("amount_rao"), fee_due_usd_micro=fee_due)
    if source is None:
        if network != OPEN_NETWORK:
            problems.append("no chain source to re-read the fee transfer - REFUSED on this network")
    else:
        problems += verify_row_on_chain(row, source, buyers=buyers, fee_due_usd_micro=_fraction_str(fee_due))
    if prior_txs and row.get("tx_hash"):
        held = {_tx_key(k): v for k, v in prior_txs.items()}.get(_tx_key(row["tx_hash"]))
        if held is not None and held != job.job_id:
            problems.append(f"the fee transfer was already credited to job {held} on an earlier day (no reuse)")
    return list(dict.fromkeys(problems))


def _fraction_str(value: Fraction) -> str:
    return str(value)


def refused_row(row: Mapping[str, Any], problems: Sequence[str]) -> dict[str, Any]:
    """The daily run's form of a row that failed verify_fee_row: ok false, credit 0, the reasons
    listed (the job then counts for nobody; the day itself still runs)."""
    out = dict(row)
    out.update({"ok": False, "i_usd_micro": "0", "problems": list(row.get("problems") or []) + list(problems)})
    return out
