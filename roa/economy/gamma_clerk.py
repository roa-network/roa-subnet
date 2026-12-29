"""Gamma Clerk for ROA Seller Rail G (G-B2, plan PLAN-FINAL-v2 1.3-1.6, an owner ruling/#10155/#10177/#10219).

The Clerk is READ-ONLY on chain: it sends no transaction, holds no key and reads
the chain only through an injectable ChainReader (a fake chain in tests).

Units: gamma and alpha are whole base units (1 gamma = GAMMA = 10**9 units).
1 gamma = USD 1 of job value V (list price), so USD amounts on the gamma side
use the same base unit.  Judge cash costs are micro-USD (USD 1 = 10**6).
All division rounds down; dust is never credited.

R13 update (papers frozen at R13; rulings after R8, after R9 and the G5 correction):
time is whole seconds given by the caller (the Clerk has no clock of its own).
- A settlement is a mark in the ledger.  The credit is entered later (score entry)
  and its hold closes 72 h after the LATER of the two; payout only after the close.
  There is no exception for any role or any first amount.
- Rail G refusal: 24 h clock from the filing.  No verdict by then: the accepted part
  settles in the ledger, the rest returns, the lock is released, co-results get 0.
- Verdict: the accepted part is settled at once; the refused part is held for the
  72 h appeal window and is then settled in ONE STEP with refund, fee and locks.
- Appeal: a request equal to the verdict's share or on the wrong side of it is
  refused at filing (no lock, no draw, the one appeal not used).  5 valid votes from
  5 families inside [verdict share, request], median of 5, upheld only if the median
  moved; a moved median also needs 5 valid marks, one per counted judge; one
  replacement draw; otherwise no decision in time: lock returned, verdict stands.
- A mark waits at most 168 h from the filing of the refusal (co-results: from a plain
  acceptance); a mark received later changes nothing.
- A verdict recovered after a crash or restart: its 72 h appeal window starts when
  both parties have been notified after the restart; the disputed part is held until
  that window has closed.
- Payout: only after the hold has closed, in 20 equal parts over the next 20 tempos;
  what a division leaves is rounded down and never paid out.

R13b (an owner ruling, plan v4 Clerk gate G1.1):
- An appeal filed at EXACTLY the 72-hour mark is LATE: the deadline instant itself is
  out of time.  In time means filed before start + 72 h.
- If a recovered appeal window (from notice) would run past the refusal-filing + 168 h
  cutoff, the job is HELD for a person to decide: no new payout and no new refund
  while it is held.  Neither clock is changed by the Clerk.
- A finalized spend above the indexed balance earns no credit, at any service; a spend
  at a service that is not on the publisher list is written to the quarantine journal;
  a deposit closed with gamma still indexed is frozen and quarantined, never written
  off as dust.  The journal is keyed by the event (block hash + index), written once.

R13d (owner rulings #10677, #10708, #10833, #11100):
- rebuild() replays on a SEPARATE copy and commits in one assignment only after a
  gap-free replay with no exception and a checkpoint that reconciles; every payer of a
  still-quarantined over-index spend or nonzero close stays frozen.
- While a job is HELD for a person the WHOLE job is frozen (an owner ruling): no
  co-result settles, no part is released for payout and no new payout instalment is
  named; instalments already reported before the hold stay as recorded.
- The hold is dated at the Clerk's own transition time; a person's decision dated
  before it is refused.  A missing second notice that can no longer fit the 72 h window
  before the cutoff also puts the job on hold, and later notices never clear a hold.
- Persisted state carries a version; a snapshot of another version is refused.
- A quarantine release first reconciles every credited spend, event by event, with the
  pinned replay; any difference is an incident and nothing changes.

R13e (owner rulings #11136/#11204, #11100, #10708, #10677, #10833, #11028, #11146):
- A person's decision on a held job is a SIGNED record, verified before anything moves
  (#11136/#11204).  The signed bytes (person_decision_payload) bind the network, the job, the
  decision, the hold (its time, reason and cutoff), the held amount, the record id and
  the signing time.  The signature is sr25519 (#10833 J13) by one of a configured list of
  decider addresses, checked by an injected verifier: the Clerk holds no key.  A record
  id is used once; a replay must carry the same record, which is kept on the job and
  verified again (also at startup when a verifier is configured).
- A hold is never re-opened: once a job was held, a later notice is kept as a record
  only; it sets no appeal window and never re-holds a decided job.
- enter_score is refused while the job is held (#11100: the whole job is frozen).
- The payout instalments that stay named while a job is held are fixed AT THE HOLD from
  the release time and the tempo length, not from how often payout_due was asked.
  payout_due is a pure query again.
- rebuild() reconciles every credited spend with its own clean replay (payer, service,
  gamma, backing); any difference is an incident and nothing is committed.  A ledger
  write during the rebuild also stops the commit.
- A recovered verdict whose missing notice can no longer fit the window is put on hold
  by every path that would move the job (close, appeal, co-result, score entry, payout
  release), and by sweep_notice_holds(now) for a runner.
- Optional injected clock; write times of the notice and hold steps never go back
  per job.  Optional second own reader (#10833 J5): any disagreement is an incident.

R13f (owner rulings #11136/#11204, #11100, #10708, #10677, #10833, #11028, #11146):
- The five moving paths (enter_score, settle_co_result, file_appeal, release_payout,
  close_dispute) take their time from the injected clock when one is set, and refuse a
  time before the job's last write (notice, hold or decision) before anything else.
- Stored person decisions are verified again at startup against the current AND the
  former decider lists (both injected, never in state); only a current decider signs a
  new record.  A ledger that holds a decision refuses to start without a verifier.  The
  record-id index must match the stored decisions one to one, and every hold that has
  ended must carry its decision.
- The signed bytes also bind a digest of the job and verdict inputs (intent, accepted
  part, lead value and backing, verdict record, held backing) and the enable block.
  A signature is lower-case hex of 64 bytes.
- payout_due(..., now) or a configured clock: a job whose missing notice can no longer
  fit is reported as held, capped as at a hold at that time; nothing is written.
- Every ledger writer runs under one write lock and never mutates a published state;
  rebuild() replays outside the lock and publishes under it only if no write came in.
- strict=True (production) requires two readers, a clock and a decision verifier with
  a decider list.

R13g (owner rulings #11217, #11136/#11204, #11028, #11100, #10708):
- A stored person decision that fails its check at startup (signature, signer, encoding,
  signing time or record shape) is STRUCTURAL: the Clerk does not start (ClerkIncident)
  until a person repairs it (#11217, the R13e behaviour).  There is no per-job freeze for
  a failing stored record.  The former-decider list stays.
- A settlement that names a decision record must have that stored decision on its job.
- With a clock, every successful moving path advances the job's commit time; a later
  moving path at an earlier clock time is refused.
- A missing-notice hold (written or reported by payout_due) caps the instalments at the
  first instant the missing notice could no longer fit, not at the time it was noticed;
  with a time known, payout_due never names more tempos than have elapsed since release.
- strict also refuses the same reader object twice and a clock or verifier that is not
  callable.

R13h (owner rulings #11217, #11136/#11204, #10833, #10708, #11100):
- The state format is gamma-clerk-r13h.  An R13f/R13g snapshot is refused at startup: a
  missing-notice hold written there may carry an instalment cap counted to the hold's
  transition time, and its pre-hold write time is no longer in the state, so the cap
  cannot be recomputed from trusted evidence.  A person reconciles such a job.
- The one-notice missing-notice hold (notify_verdict) caps the instalments at the same
  fixed instant as every other missing-notice hold.
- notify_verdict refuses a time before the job's last moving write (commit_hw) too.
- The same reader object is refused as peer_reader in every mode.  strict also runs a
  start-up self-test: the clock gives a plausible UTC epoch second twice without going
  back, the verifier accepts a known-good test vector and refuses it with a changed
  signature and with changed bytes, and the two readers name different endpoints.
- Stored decisions with no verifier configured are a structural incident (#11217).
- A settlement that is not a record (dict) is an incident (bad-settlement).

R13i (owner rulings #11217, #11136/#11204, #10833, #10766):
- The strict self-test vector is (address, a second different address, bytes, 64-byte
  signature): the verifier must also refuse the known-good signature under the second
  address and under a changed address, so a verifier that ignores the address does not
  pass.  Each reader must answer a first read (genesis, finalized number) and the two
  genesis hashes must agree (a disagreement is an incident, #10833 J5).  Endpoints are
  compared without spaces or a trailing '/'.  The self-test is a sanity check, not proof
  of adapter provenance or physical independence: the paid-run runner gate stays blocking.
- A snapshot with stored decisions and no callable verifier or no decider list is a
  structural incident in strict mode too (#11217), before any generic set-up refusal.
- The state format is unchanged (gamma-clerk-r13h).
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import re
import threading
from dataclasses import dataclass
from typing import Any, Protocol

GAMMA = 10**9
MICRO_USD = 10**6
NETUID = 57

# G-BURN: emission credit <= floor(0.80 x B(job))
BURN_CAP_NUM, BURN_CAP_DEN = 80, 100
TREASURY_NUM, TREASURY_DEN = 10, 100
# G-CASH sub-caps (an owner ruling item 3), micro-USD
SUBCAP_DAY = 5 * MICRO_USD
SUBCAP_MONTH_ONE = 60 * MICRO_USD
SUBCAP_PAYER_DAY = 2 * MICRO_USD
MONTH_ONE_DAYS = 30
# Dispute fee lock (an owner ruling): max(USD 1, 5% of V), in service credit
DISPUTE_MIN = 1 * GAMMA
DISPUTE_PCT_NUM, DISPUTE_PCT_DEN = 5, 100

# R13 clocks, in seconds
HOUR = 3600
DISPUTE_CLOCK = 24 * HOUR  # Rail G: verdict within 24 h of the filing of the refusal
APPEAL_WINDOW = 72 * HOUR  # appeal within 72 h of the verdict
HOLD = 72 * HOUR  # Verifier hold: closes 72 h after the later of settlement and score entry
MARK_WAIT = 168 * HOUR  # a mark waits at most 7 days (168 elapsed hours), cutoff included
SHARES = (0, 25, 50, 75, 100)
APPEAL_JUDGES = 5
APPEAL_UPHOLD_MIN = 3
PASS_MARK = 50  # a median or a co-result mark of 50 or below gives credit 0
PAYOUT_TEMPOS = 20  # a credit is paid in 20 equal parts over the 20 tempos after its hold ends

EV_MINT = "GammaMinted"
EV_EMIT = "GammaEmissionMinted"
EV_MOVE = "GammaMoved"
EV_SPENT = "GammaSpent"
EV_CLOSED = "GammaDepositClosed"
EV_REMOVED = "NetworkRemoved"

HELD_FOR_PERSON = "HELD_FOR_PERSON"  # job state under an owner ruling O-G1b
STATE_VERSION = "gamma-clerk-r13h"  # persisted state format (R13h: fixed missing-notice caps)
# R13h strict self-test: a plausible clock reading, in UTC epoch seconds (2024-01-01 .. 2100-01-01)
CLOCK_MIN, CLOCK_MAX = 1_704_067_200, 4_102_444_800
TEMPO_SECONDS = 360 * 12  # one tempo of 360 blocks of 12 s; set per network at construction
PERSON_DOMAIN = "ROA-GAMMA-PERSON-DECISION/2"
SIG_HEX = re.compile(r"[0-9a-f]{128}")  # an sr25519 signature: 64 bytes, lower-case hex
PERSON_DECISIONS = ("verdict_stands",)
Q_OVER, Q_NOT_LISTED, Q_CLOSE = "spend-over-index", "spend-not-allowlisted", "close-nonzero"

# Release 605 protocol "mining" service guard (opentensor/subtensor @3b0401d066,
# pallets/subtensor/src/subnets/gamma.rs:get_mining_gamma_service_account_id &
# record_mining_gamma_burn; runtime/src/lib.rs: SubtensorPalletId, SS58Prefix).
_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
SS58_PREFIX = 42  # generic Substrate / Bittensor SS58 prefix (runtime/src/lib.rs: SS58Prefix)
SUBTENSOR_PALLET_ID = b"subtensr"  # runtime/src/lib.rs: SubtensorPalletId = PalletId(*b"subtensr")
PROTOCOL_MINING_SUB_ACCOUNT = b"mining"  # gamma.rs: into_sub_account_truncating(b"mining")
_PALLET_TYPE_ID = b"modl"  # frame_support::PalletId TypeId::TYPE_ID


def _b58encode(data: bytes) -> str:
    num = int.from_bytes(data, "big")
    out: list[str] = []
    while num:
        num, rem = divmod(num, 58)
        out.append(_BASE58[rem])
    lead = len(data) - len(data.lstrip(b"\x00"))
    return "1" * lead + "".join(reversed(out))


def _b58decode(text: Any) -> bytes | None:
    if not isinstance(text, str) or not text or len(text) > 64:
        return None
    num = 0
    for ch in text:
        digit = _BASE58.find(ch)
        if digit < 0:
            return None
        num = num * 58 + digit
    lead = len(text) - len(text.lstrip("1"))
    body = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    return b"\x00" * lead + body


def _derive_pallet_sub_account_id(
    pallet_id: bytes = SUBTENSOR_PALLET_ID,
    sub: bytes = PROTOCOL_MINING_SUB_ACCOUNT,
) -> bytes:
    """Derive a 32-byte Substrate AccountId32 identically to FRAME
    `PalletId(pallet_id).into_sub_account_truncating(sub)`.

    In `sp_runtime::traits::AccountIdConversion`, `try_into_sub_account` SCALE-encodes
    `(PalletId::TYPE_ID, pallet_id, sub)` — where `TYPE_ID = b"modl"` (4 bytes),
    `pallet_id` is `[u8; 8]`, and fixed byte-array literals such as `b"mining"`
    (`&[u8; 6]`) SCALE-encode as raw bytes with no compact length prefix — then decodes
    `AccountId32` via `TrailingZeroInput` (no hashing; truncated/zero-padded to 32 bytes).
    """
    if len(pallet_id) != 8:
        raise ValueError("Substrate PalletId must be exactly 8 bytes")
    return (_PALLET_TYPE_ID + pallet_id + sub)[:32].ljust(32, b"\x00")


def _ss58_encode_account_id(account_id: bytes, prefix: int = SS58_PREFIX) -> str:
    """SS58-encode a 32-byte AccountId32 using pure Python (hashlib blake2b-512)."""
    if len(account_id) != 32:
        raise ValueError("AccountId32 must be exactly 32 bytes")
    if not (0 <= prefix < 16384):
        raise ValueError("SS58 prefix out of range")
    if prefix < 64:
        pre = bytes([prefix])
    else:
        pre = bytes([((prefix & 0x00FC) >> 2) | 0x40, (prefix >> 8) | ((prefix & 0x0003) << 6)])
    payload = pre + account_id
    checksum = hashlib.blake2b(b"SS58PRE" + payload, digest_size=64).digest()[:2]
    return _b58encode(payload + checksum)


def _ss58_decode_account_id(address: Any) -> bytes | None:
    """Decode a valid SS58 account address to its raw 32-byte AccountId32, or None."""
    raw = _b58decode(address)
    if not raw:
        return None
    first = raw[0]
    if first < 64:
        size = 1
    elif first < 128 and len(raw) > 1:
        size = 2
    else:
        return None
    if len(raw) != size + 32 + 2:
        return None
    check = hashlib.blake2b(b"SS58PRE" + raw[:-2], digest_size=64).digest()[:2]
    return raw[size:-2] if check == raw[-2:] else None


PROTOCOL_MINING_ACCOUNT_ID: bytes = _derive_pallet_sub_account_id()
PROTOCOL_MINING_SERVICE_SS58: str = _ss58_encode_account_id(
    PROTOCOL_MINING_ACCOUNT_ID, SS58_PREFIX
)


def _is_protocol_mining_service(service: str) -> bool:
    """True iff `service` is the Release-605 protocol mining gamma service account.

    Derivation: `SubtensorPalletId::into_sub_account_truncating(b"mining")`
    (`b"modl" + b"subtensr" + b"mining"` right-padded with zero bytes to 32 bytes,
    SS58-encoded with prefix 42).  We compare the validated 32-byte AccountId32 so
    any valid SS58 prefix encoding of the exact same protocol account matches, while
    any invalid, non-SS58 or different account returns False (fail-closed).

    Unpaired `GammaSpent` policy (documented decision):
    - Paired case (same-block `GammaMinted` followed by `GammaSpent` at this service
      for the same `(netuid, hotkey, gamma)`): ignore BOTH events — no deposits change
      (avoiding both Q_NOT_LISTED/flag noise and alpha-backing dilution on existing
      deposits), no quarantine, no flag, no freeze, no `spent_idx`/`spends` entry.
    - Unpaired `GammaSpent` at this service (no matching mint in the block, e.g.
      partial delivery or window boundary): ALSO skip (no deposits change, no
      quarantine, no flag, no freeze).  Justification: this service is a known
      deterministic protocol system account (`modl*`), never an ROA publisher; on
      chain, `record_mining_gamma_burn` never mutates `GammaDeposits` and only emits
      best-effort accounting of an already-burned registration/commitment fee, never
      an ROA publisher credit.  Freezing the payer on an unpaired mining spend would
      therefore be a false positive.  The owner's fail-closed rule applies to unknown
      and non-protocol services, which still quarantine, flag, and freeze on
      over-balance exactly as before.
    """
    if not isinstance(service, str) or not service:
        return False
    if service == PROTOCOL_MINING_SERVICE_SS58:
        return True
    return _ss58_decode_account_id(service) == PROTOCOL_MINING_ACCOUNT_ID


def _protocol_mining_skip_keys(pending: list[tuple[str, dict]], net: int) -> set[str]:
    """Return event keys in `pending` (already index-sorted and deduplicated) to skip
    under the Release-605 protocol mining guard.

    Each `GammaSpent` whose `service` matches `_is_protocol_mining_service` is skipped.
    If an unmatched preceding `GammaMinted` in the same block matches `(netuid, hotkey,
    gamma)` (with `daily_spend_cap is None` when present, and matching `phase` when both
    events carry one), the closest preceding match (LIFO) is also skipped as its pair.
    An intervening non-mining spend, move or close on the same hotkey clears earlier
    candidate mints so a mining spend cannot pair across an already-consumed deposit.
    """
    skip: set[str] = set()
    open_mints: dict[tuple[str, int], list[tuple[str, Any]]] = {}
    for key, ev in pending:
        name = ev.get("name")
        f = ev.get("fields")
        if not isinstance(f, dict) or f.get("netuid") != net:
            continue
        if name == EV_MINT:
            hk = f.get("hotkey")
            gamma = f.get("gamma")
            if isinstance(hk, str) and gamma is not None and f.get("daily_spend_cap") is None:
                try:
                    g = int(gamma)
                except (TypeError, ValueError):
                    continue
                open_mints.setdefault((hk, g), []).append((key, ev.get("phase")))
        elif name == EV_SPENT:
            svc = f.get("service")
            hk = f.get("hotkey")
            amt = f.get("amount")
            if _is_protocol_mining_service(svc):
                skip.add(key)
                if isinstance(hk, str) and amt is not None:
                    try:
                        g = int(amt)
                    except (TypeError, ValueError):
                        continue
                    stack = open_mints.get((hk, g))
                    if stack:
                        sp_phase = ev.get("phase")
                        for i in range(len(stack) - 1, -1, -1):
                            m_key, m_phase = stack[i]
                            if m_phase is not None and sp_phase is not None and m_phase != sp_phase:
                                continue
                            skip.add(m_key)
                            del stack[i]
                            break
            elif isinstance(hk, str):
                for k in [k for k in open_mints if k[0] == hk]:
                    del open_mints[k]
        elif name == EV_MOVE:
            origin = f.get("origin")
            if isinstance(origin, str):
                for k in [k for k in open_mints if k[0] == origin]:
                    del open_mints[k]
        elif name == EV_CLOSED:
            hk = f.get("hotkey")
            if isinstance(hk, str):
                for k in [k for k in open_mints if k[0] == hk]:
                    del open_mints[k]
    return skip


class ClerkError(Exception):
    """Refused operation (never a chain action)."""


class ClerkIncident(ClerkError):
    """Refused and to be raised as an incident: the ledger and the index disagree."""


class ChainReader(Protocol):
    """Read-only chain access.  Every method reads FINALIZED state only."""

    def genesis_hash(self) -> str: ...
    def finalized_number(self) -> int: ...
    def finalized_hash(self, number: int) -> str | None: ...
    def events(self, block_hash: str) -> list[dict] | None: ...
    def subnet_counter(self, block_hash: str, netuid: int) -> int: ...
    def deposit_balance(self, block_hash: str, netuid: int, hotkey: str) -> int: ...
    def spent_total(self, block_hash: str, netuid: int, service: str, payer: str) -> int: ...


def person_decision_payload(genesis: str, netuid: int, job_id: str, decision: str,
                            hold: dict, held_credit: int, verdict_share: int,
                            record_id: str, signer: str, signed_at: int,
                            job_digest: str = "") -> bytes:
    """The exact bytes a decider signs for a person's decision on a held job (#11136/#11204).

    Canonical JSON (sorted keys, no spaces).  It binds the network (genesis, netuid),
    the job, the decision, the hold instance (since, reason, cutoff), the held amount
    and the verdict share it decides on, the record id, the signer and the signing time.
    R13f: job_digest binds the job and verdict inputs the decision settles on.
    The payer and the co-result parts are bound through the intent hash in the digest.
    """
    body = {"domain": PERSON_DOMAIN, "genesis": genesis, "netuid": netuid, "job_id": job_id,
            "decision": decision, "hold_since": hold["since"], "hold_reason": hold["reason"],
            "hold_cutoff": hold["cutoff"], "held_credit": held_credit,
            "verdict_share": verdict_share, "record_id": record_id, "signer": signer,
            "signed_at": signed_at, "job_digest": job_digest}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


class TwoReaders:
    """Two independent own readers of the same chain (#10833 J5).

    Every read is asked of both.  Any disagreement on genesis, a finalized hash, a
    block's events, the subnet counter, a deposit balance or a spent total raises
    ClerkIncident: nothing is applied or credited from disputed evidence.  The
    finalized head is the lower of the two.  A block one reader cannot give yet is a
    gap (sync stops), not an incident.
    """

    def __init__(self, a: "ChainReader", b: "ChainReader") -> None:
        self.a, self.b = a, b

    @staticmethod
    def _same(what: str, x: Any, y: Any) -> Any:
        if x != y:
            raise ClerkIncident(f"incident: the two readers disagree on {what}")
        return x

    def genesis_hash(self) -> str:
        return self._same("genesis", self.a.genesis_hash(), self.b.genesis_hash())

    def finalized_number(self) -> int:
        return min(self.a.finalized_number(), self.b.finalized_number())

    def finalized_hash(self, number: int) -> str | None:
        x, y = self.a.finalized_hash(number), self.b.finalized_hash(number)
        if x is None or y is None:
            return None
        return self._same(f"block hash {number}", x, y)

    def events(self, block_hash: str) -> list[dict] | None:
        x, y = self.a.events(block_hash), self.b.events(block_hash)
        if x is None or y is None:
            return None
        canon = lambda evs: json.dumps(sorted(evs, key=lambda e: e.get("index", 0)),  # noqa: E731
                                       sort_keys=True, default=str)
        self._same(f"events of {block_hash}", canon(x), canon(y))
        return x

    def subnet_counter(self, block_hash: str, netuid: int) -> int:
        return self._same("subnet counter", self.a.subnet_counter(block_hash, netuid),
                          self.b.subnet_counter(block_hash, netuid))

    def deposit_balance(self, block_hash: str, netuid: int, hotkey: str) -> int:
        return self._same(f"deposit of {hotkey}", self.a.deposit_balance(block_hash, netuid, hotkey),
                          self.b.deposit_balance(block_hash, netuid, hotkey))

    def spent_total(self, block_hash: str, netuid: int, service: str, payer: str) -> int:
        return self._same(f"spent {service}|{payer}",
                          self.a.spent_total(block_hash, netuid, service, payer),
                          self.b.spent_total(block_hash, netuid, service, payer))


def _floor_mul(a: int, num: int, den: int) -> int:
    if den <= 0:
        return 0
    return (a * num) // den


def _intent_hash(intent: dict) -> str:
    return hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class JobIntent:
    job_id: str
    payer: str
    value: int  # V in gamma units
    judge_fee: int  # T3 taken in gamma (used up, adds 0 to I)
    judge_cost_worst: int  # micro-USD worst case judge cash for this job
    terms_version: str = "v1"
    # Seeded job with more than one drawn Supplier: the parts of V of the OTHER drawn
    # Suppliers (co-results), as posted.  The lead's part is V minus their sum.
    co_parts: tuple = ()

    def as_dict(self) -> dict:
        d = {"job_id": self.job_id, "payer": self.payer, "value": self.value,
             "judge_fee": self.judge_fee, "judge_cost_worst": self.judge_cost_worst,
             "terms_version": self.terms_version, "rail": "G"}
        if self.co_parts:
            d["co_parts"] = [int(x) for x in self.co_parts]
        return d


def _write_lock(obj: Any) -> Any:
    """The clerk's one write lock (re-entrant; made on first use for a scratch clerk)."""
    lk = obj.__dict__.get("_wlock")
    if lk is None:
        lk = obj.__dict__.setdefault("_wlock", threading.RLock())
    return lk


def _writer(fn: Any) -> Any:
    """R13f: a ledger writer runs whole under the write lock, so rebuild() can publish
    with a compare-and-swap that no other write can interleave with."""
    @functools.wraps(fn)
    def run(self: Any, *a: Any, **k: Any) -> Any:
        with _write_lock(self):
            return fn(self, *a, **k)
    return run


def _address_list(value: Any, what: str) -> tuple:
    """A list of addresses: never a bare string (that would split into characters)."""
    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        raise ClerkError(f"bad {what}: a list of non-empty address strings")
    try:
        value = tuple(value)  # R13g (review L1): read once, so a generator is not consumed twice
    except TypeError:
        raise ClerkError(f"bad {what}: a list of non-empty address strings") from None
    if not all(type(d) is str and d.strip() for d in value):
        raise ClerkError(f"bad {what}: a list of non-empty address strings")
    return value


def _endpoint_key(value: Any) -> str | None:
    """R13i (review L1, review L1): an endpoint compared without surrounding spaces or a
    trailing '/', so 'ws://x:9944' and 'ws://x:9944/ ' are one endpoint."""
    if type(value) is not str:
        return None
    key = value.strip().rstrip("/").strip()
    return key or None


def _stored_decision_jobs(state: Any) -> list:
    """R13i (review M): the job ids of a snapshot that carry a stored person decision, read
    without building a ledger (a malformed entry is skipped here; the full startup
    checks still classify it)."""
    jobs = state.get("jobs") if isinstance(state, dict) else None
    if not isinstance(jobs, dict):
        return []
    out = []
    for jid, j in sorted(jobs.items(), key=lambda kv: str(kv[0])):
        h = j.get("held_for_person") if isinstance(j, dict) else None
        if isinstance(h, dict) and h.get("decision") is not None:
            out.append(jid)
    return out


def _strict_self_test(reader: Any, peer_reader: Any, clock: Any, verifier: Any,
                      vector: Any) -> None:
    """Perform start-up configuration and known-answer sanity checks.  This does not
    establish adapter provenance or physical reader independence; those remain blocking
    runner/integration checks (R13i, review L; review H).

    - R13h (review M1): the two readers are distinct objects that name different, non-empty
      endpoints (reader.endpoint, compared without spaces or a trailing '/', R13i), so one
      node is not counted twice by name (#10833 J5);
    - R13i (review H): each reader answers a read now: genesis_hash() a non-empty str and
      finalized_number() an int >= 0; the two genesis hashes must be the same, else
      ClerkIncident ("two-reader disagreement = incident", #10833 J5);
    - the clock returns an int UTC epoch second inside [CLOCK_MIN, CLOCK_MAX] twice, and
      the second reading is not before the first (a frozen clock cannot be told apart
      at start: the runner gate checks time against a trusted reference);
    - the verifier accepts the known-good vector (address, other_address, payload bytes,
      64 signature bytes) and refuses it with one signature byte changed, with one
      payload byte added, and (R13i, review M1) under other_address and under a changed
      address: a verifier that ignores the address is refused.  Only a result that is
      exactly True counts as yes.  The vector is public test data: no key is given to
      the Clerk (#10833 J13).
    Any failure or exception is a ClerkError: the Clerk does not start.
    """
    ea, eb = _endpoint_key(getattr(reader, "endpoint", None)), \
        _endpoint_key(getattr(peer_reader, "endpoint", None))
    if peer_reader is reader or ea is None or eb is None or ea == eb:
        raise ClerkError("strict self-test: two readers with different endpoints are required")
    try:
        ga, gb = reader.genesis_hash(), peer_reader.genesis_hash()
        na, nb = reader.finalized_number(), peer_reader.finalized_number()
    except ClerkError:
        raise
    except Exception:  # noqa: BLE001 - a reader that cannot read is not configured
        raise ClerkError("strict self-test: a reader failed its first read") from None
    if type(ga) is not str or type(gb) is not str or not ga.strip() or not gb.strip() \
            or type(na) is not int or type(nb) is not int or na < 0 or nb < 0:
        raise ClerkError("strict self-test: a reader failed its first read")
    if ga != gb:
        raise ClerkIncident("incident: the two readers disagree on genesis at start")
    try:
        t1, t2 = clock(), clock()
    except Exception:  # noqa: BLE001 - a clock that raises is not a clock
        raise ClerkError("strict self-test: the clock raised") from None
    if type(t1) is not int or type(t2) is not int or not CLOCK_MIN <= t1 <= t2 <= CLOCK_MAX:
        raise ClerkError("strict self-test: the clock does not give a plausible UTC time")
    if not (isinstance(vector, tuple) and len(vector) == 4
            and type(vector[0]) is str and vector[0].strip()
            and type(vector[1]) is str and vector[1].strip() and vector[1] != vector[0]
            and type(vector[2]) is bytes
            and type(vector[3]) is bytes and len(vector[3]) == 64):
        raise ClerkError("strict self-test: a verifier test vector (address, a second "
                         "different address, bytes, 64-byte signature) is required")
    addr, other_addr, payload, sig = vector

    def says_yes(a: str, m: bytes, s: bytes) -> bool:
        try:
            return verifier(a, m, s) is True
        except Exception:  # noqa: BLE001 - an exception is a refusal
            return False
    bad_sig = bytes([sig[0] ^ 1]) + sig[1:]
    bad_addr = addr[:-1] + ("y" if addr[-1] != "y" else "z")
    if not says_yes(addr, payload, sig):
        raise ClerkError("strict self-test: the verifier refuses its known-good vector")
    if says_yes(addr, payload, bad_sig) or says_yes(addr, payload + b"\x00", sig):
        raise ClerkError("strict self-test: the verifier accepts a bad signature")
    if says_yes(other_addr, payload, sig) or says_yes(bad_addr, payload, sig):
        # R13i (review M1): the signature must be bound to the address it is checked for
        raise ClerkError("strict self-test: the verifier does not bind the signature "
                         "to the address")


class GammaClerk:
    def __init__(self, reader: ChainReader, publishers: list[str], enable_block: int,
                 netuid: int = NETUID, state: dict | None = None,
                 decision_verifier: Any = None, deciders: Any = (),
                 peer_reader: ChainReader | None = None, clock: Any = None,
                 tempo_seconds: int = TEMPO_SECONDS, former_deciders: Any = (),
                 strict: bool = False, verifier_vector: Any = None) -> None:
        # R13e: peer_reader = a second own reader (an owner ruling); decision_verifier(address,
        # payload_bytes, signature_bytes) -> bool checks an sr25519 signature outside the
        # Clerk (an owner ruling), and deciders is the configured list of decider addresses
        # (an owner ruling); clock() -> int is an optional trusted time source.  None of them is
        # kept in the persisted state, so a state edit cannot add a decider.
        if peer_reader is not None and peer_reader is reader:
            # R13h (review L1): one reader object twice is one reader, in every mode
            raise ClerkError("peer_reader is the same reader object: two readers are required")
        if state is not None and _stored_decision_jobs(state) and (
                not callable(decision_verifier)
                or not (_address_list(deciders, "decider list")
                        or _address_list(former_deciders, "former decider list"))):
            # R13i (review M): a stored decision that cannot be checked is structural (an owner ruling),
            # in strict and in non-strict mode alike, before any generic set-up refusal
            raise ClerkIncident("incident: stored person decisions need a verifier and "
                                "a decider list: refused at startup")
        self.reader = TwoReaders(reader, peer_reader) if peer_reader is not None else reader
        self.decision_verifier = decision_verifier
        # R13f: former_deciders verify STORED records only (rotation, handover); a new
        # record needs a current decider.  Neither list is kept in state.
        self.deciders = _address_list(deciders, "decider list")
        self.former_deciders = _address_list(former_deciders, "former decider list")
        self.clock = clock
        self._wlock = threading.RLock()
        self._moving_t = None  # R13g: the clock time of the moving path now running
        if decision_verifier is not None and not self.deciders:
            raise ClerkError("a decision verifier needs a decider list")
        if strict and (peer_reader is None or clock is None or decision_verifier is None):
            raise ClerkError("strict: two own readers, a clock and a decision verifier "
                             "with its decider list are required")
        if strict and (not callable(clock) or not callable(decision_verifier)):
            # R13g (review M3): a clock or verifier that cannot be called is not configured;
            # the same reader twice is refused above in every mode (R13i, review L3)
            raise ClerkError("strict: two different readers and a callable clock and "
                             "decision verifier are required")
        if strict:
            _strict_self_test(reader, peer_reader, clock, decision_verifier, verifier_vector)
        if state is not None:
            # R13d: a snapshot of another format (one written before the quarantine
            # journal and the R13d holds, or a later one) is refused at startup; it is
            # never silently turned into a usable ledger
            # R13h (review H1): R13f/R13g snapshots are refused too; a missing-notice hold
            # written there may carry a cap counted to the hold time (see module notes)
            if not isinstance(state, dict) or state.get("state_version") != STATE_VERSION \
                    or not isinstance(state.get("quarantine"), dict):
                raise ClerkError("persisted state is not of this version "
                                 "(an older or other snapshot): refused at startup; a person "
                                 "reconciles any held job before a new snapshot is made")
            self.s = copy.deepcopy(state)
            for k, v in (("open_fees", {}), ("cancelled_credit", 0), ("cancelled_backing", 0),
                         ("rounding_alpha", 0), ("payout_leftover_alpha", 0),
                         ("quarantine", {}), ("flagged_hotkeys", {}), ("person_records", {}),
                         ("tempo_seconds", TEMPO_SECONDS), ("protocol_mining_skipped", 0)):
                self.s.setdefault(k, v)
            for j in self.s["jobs"].values():  # a job stored before R13
                for k, v in (("lead_value", j["value"]), ("lead_backing", j["backing"]),
                             ("co", []), ("held_c", 0), ("held_b", 0), ("parts", {}),
                             ("lock_free", 0), ("lock_job", 0), ("accepted", None),
                             ("accepted_at", None), ("filed_at", None), ("verdict", None),
                             ("appeal", None)):
                    j.setdefault(k, v)
            ts = self.s["tempo_seconds"]
            if type(ts) is not int or ts <= 0:
                raise ClerkError("bad tempo length in the persisted state")
            # R13f: the record-id index and the stored decisions match one to one, and
            # every hold that has ended carries its decision
            issues = self._person_index_issues()
            if issues:
                raise ClerkIncident(f"incident: person decision records out of step: {issues}")
            if any((j.get("held_for_person") or {}).get("decision") is not None
                   for j in self.s["jobs"].values()):
                if self.decision_verifier is None:
                    # R13h (review M1): a stored decision that cannot be checked is structural
                    raise ClerkIncident("incident: stored person decisions need a verifier and "
                                        "a decider list: refused at startup")
                # every stored person decision is verified again at startup (R13e), on the
                # current and the former decider lists (R13f).  Owner ruling: "a
                # stored gamma person decision that fails its signature check at Clerk
                # start is STRUCTURAL -> the Clerk stops with an incident until a person
                # repairs it (R13e behaviour; an owner ruling); NOT a per-job freeze."
                bad = self.verify_person_records()
                if bad:
                    raise ClerkIncident("incident: stored person decision(s) fail verification "
                                        f"at startup: {bad}; the Clerk stops until a person "
                                        "repairs the record(s)")
            return
        if type(tempo_seconds) is not int or tempo_seconds <= 0:
            raise ClerkError("bad tempo length")
        self.s: dict[str, Any] = {
            "state_version": STATE_VERSION,
            "netuid": netuid,
            "genesis": self.reader.genesis_hash(),
            "tempo_seconds": tempo_seconds,
            # record id -> {"job_id", "hold_since"}: a signed decision record is used once
            "person_records": {},
            "publishers": sorted(set(publishers)),  # all current + former
            "enable_block": enable_block,
            "next_block": enable_block,
            "counter": None,
            "frozen_all": None,  # reason string or None
            "frozen_hotkeys": {},  # hotkey -> reason
            "applied": [],  # list of "hash:index" keys (set semantics)
            "deposits": {},  # hotkey -> {"g":int,"a":int}
            "spent_idx": {},  # "pub|payer" -> cumulative gamma
            "dust_alpha": 0,
            "accounts": {},  # payer -> {"c":int,"b":int}  pooled credit + backing
            "spends": {},  # "hash:index" -> {payer, gamma, backing}
            "jobs": {},
            "queue": [],
            "judge_day": {},  # day -> micro-USD
            "judge_payer_day": {},  # "payer|day" -> micro-USD
            "judge_month_one": 0,
            "start_day": None,
            "checkpoint": None,
            "treasury_alpha": 0,
            "open_fees": {},  # payer -> fee a lost lock did not cover (a record, never a negative balance)
            "cancelled_credit": 0,  # lost locks: to nobody, never Treasury income
            "cancelled_backing": 0,
            "rounding_alpha": 0,  # backing left by rounding: behind no part, never paid out
            "payout_leftover_alpha": 0,  # credit left by the 20-part division: never paid out
            # quarantine journal: event id ("hash:index") -> record; written once per event,
            # never deleted, kept through a restart and through rebuild()
            "quarantine": {},
            "flagged_hotkeys": {},  # hotkey -> first reason (a flag is not a freeze)
            "protocol_mining_skipped": 0,  # Release-605 protocol mining events skipped by guard
        }

    # ------------------------------------------------------------------ admin
    def add_publisher(self, hotkey: str) -> None:
        """List a new hotkey BEFORE a swap; former ones stay readable forever."""
        if hotkey not in self.s["publishers"]:
            s = copy.deepcopy(self.s)  # a new state object: a rebuild in progress sees the write
            s["publishers"] = sorted(self.s["publishers"] + [hotkey])
            self.s = s

    def state(self) -> dict:
        return copy.deepcopy(self.s)

    @property
    def frozen(self) -> str | None:
        return self.s["frozen_all"]

    def _freeze_hk(self, s: dict, hk: str, why: str) -> None:
        s["frozen_hotkeys"].setdefault(hk, why)

    @staticmethod
    def _quarantine(s: dict, key: str, kind: str, ev: dict, n: int, h: str, hotkey: str,
                    service: str | None, gamma: int, indexed: int, backing: int,
                    allowlisted: bool) -> None:
        """Write one record to the quarantine journal: once per event id, never changed here.

        gamma: the amount on the finalized event (for a close: the gamma still indexed).
        indexed: the indexed gamma balance just before the event.  backing: the alpha
        that left the index with it; it is held on this record, it is nobody's credit
        and it is not dust.
        """
        if key in s["quarantine"]:
            return
        s["quarantine"][key] = {
            "event_id": key, "kind": kind, "state": "QUARANTINED", "payer": hotkey,
            "service": service, "gamma": gamma, "indexed_gamma": indexed, "backing": backing,
            "allowlisted": allowlisted, "block": n, "block_hash": h, "index": ev["index"],
            "phase": ev.get("phase"), "event": ev["name"], "credit": 0}

    def quarantine_journal(self) -> list:
        return [copy.deepcopy(q) for q in self.s["quarantine"].values()]

    # ------------------------------------------------------------------ index
    def sync(self) -> dict:
        """Index every finalized block from next_block to the finalized head, gap-free.

        Each block is applied in its own durable step (copy -> apply -> commit), so a
        crash mid-block leaves the previous committed state.  Stops on a gap.
        """
        report = {"blocks": 0, "stopped": None,
                  "protocol_mining_skipped": self.s.get("protocol_mining_skipped", 0)}
        if self.s["frozen_all"]:
            report["stopped"] = "frozen:" + self.s["frozen_all"]
            return report
        if self.reader.genesis_hash() != self.s["genesis"]:
            self.s = dict(self.s, frozen_all="genesis-changed")  # R13f: a new state object
            report["stopped"] = "genesis-changed"
            return report
        head = self.reader.finalized_number()
        while self.s["next_block"] <= head:
            n = self.s["next_block"]
            h = self.reader.finalized_hash(n)
            evs = self.reader.events(h) if h else None
            if h is None or evs is None:
                report["stopped"] = f"gap:{n}"  # missing block = stop, never skip
                if self.s.get("index_gap") != n:
                    self.s = dict(self.s, index_gap=n)  # R13f: a new state object
                break
            s = copy.deepcopy(self.s)
            self._apply_block(s, n, h, evs)
            s["next_block"] = n + 1
            self.s = s  # commit
            report["blocks"] += 1
            if s["frozen_all"]:
                report["stopped"] = "frozen:" + s["frozen_all"]
                break
        report["protocol_mining_skipped"] = self.s.get("protocol_mining_skipped", 0)
        return report

    def _apply_block(self, s: dict, n: int, h: str, evs: list[dict]) -> None:
        applied = set(s["applied"])
        net = s["netuid"]
        pubs = set(s["publishers"])
        removal = False
        pending: list[tuple[str, dict]] = []
        seen_in_block: set[str] = set()
        for ev in sorted(evs, key=lambda e: e["index"]):
            key = f"{h}:{ev['index']}"
            if key in applied or key in seen_in_block:
                continue  # double delivery: applied once
            seen_in_block.add(key)
            pending.append((key, ev))
        skip_mining = _protocol_mining_skip_keys(pending, net)
        for key, ev in pending:
            applied.add(key)
            if key in skip_mining:
                s["protocol_mining_skipped"] = s.get("protocol_mining_skipped", 0) + 1
                continue
            name, f = ev["name"], ev.get("fields", {})
            if name == EV_REMOVED and f.get("netuid") == net:
                removal = True
                continue
            if f.get("netuid") != net:
                continue
            deps = s["deposits"]
            if name in (EV_MINT, EV_EMIT):
                d = deps.setdefault(f["hotkey"], {"g": 0, "a": 0})
                d["g"] += int(f["gamma"]); d["a"] += int(f["alpha"])
            elif name == EV_MOVE:
                src = deps.setdefault(f["origin"], {"g": 0, "a": 0})
                m = int(f["amount"])
                if m > src["g"]:
                    self._freeze_hk(s, f["origin"], f"move-over-balance@{n}")
                    m = src["g"]
                b = _floor_mul(src["a"], m, src["g"]) if src["g"] else 0
                src["g"] -= m; src["a"] -= b
                dst = deps.setdefault(f["destination"], {"g": 0, "a": 0})
                dst["g"] += m; dst["a"] += b
            elif name == EV_SPENT:
                payer, svc, g = f["hotkey"], f["service"], int(f["amount"])
                d = deps.setdefault(payer, {"g": 0, "a": 0})
                had = d["g"]
                over = g > had
                b = _floor_mul(d["a"], min(g, had), had) if had else 0
                d["g"] = max(0, had - g); d["a"] -= b
                listed = svc in pubs
                if listed:
                    # the chain's own counter of spends at a listed service (reconciled
                    # at the checkpoint): what was observed, credited or not
                    k = f"{svc}|{payer}"
                    s["spent_idx"][k] = s["spent_idx"].get(k, 0) + g
                known = key in s["spends"]  # credited before (a rebuild replays the index)
                q = s["quarantine"].get(key)
                if over:
                    # more was spent than the index holds: the index does not explain this
                    # payer.  Frozen, written to the journal, NO credit, listed service or not.
                    self._freeze_hk(s, payer, f"spend-over-balance@{n}")
                    # written even when the spend was credited before (a later replay that
                    # sees it over the index): never a freeze without a record (R13d)
                    self._quarantine(s, key, Q_OVER, ev, n, h, payer, svc, g, had, b, listed)
                elif q is not None and q["state"] == "QUARANTINED":
                    # a quarantined event met again (rebuild): still no credit, payer
                    # frozen or flagged as before; only release_quarantine ends it
                    if q["kind"] == Q_OVER:
                        self._freeze_hk(s, payer, f"quarantined-spend@{q['block']}")
                    else:
                        s["flagged_hotkeys"].setdefault(payer, f"{q['kind']}@{q['block']}")
                elif not listed:
                    # a finalized spend at a service that is not on the publisher list:
                    # the credit is destroyed on chain and earns nothing here; journal + flag
                    if not known:
                        self._quarantine(s, key, Q_NOT_LISTED, ev, n, h, payer, svc, g, had, b, False)
                        s["flagged_hotkeys"].setdefault(payer, f"{Q_NOT_LISTED}@{n}")
                elif not known:
                    s["spends"][key] = {"payer": payer, "service": svc, "gamma": g,
                                        "backing": b, "block": n}
                    # new service credit clears an open fee of that payer first
                    self._add_credit(s, payer, g, b, clear_fee=True)
                else:
                    # R13e: a credited spend met again (only rebuild() replays from the
                    # enable block, on a clean index): the credited figures must be the
                    # replay's own, event by event; a difference is noted for rebuild()
                    old = s["spends"][key]
                    if (old.get("payer"), old.get("service"), old.get("gamma"), old.get("backing")) \
                            != (payer, svc, g, b):
                        s.setdefault("_replay_diff", []).append(key)
            elif name == EV_CLOSED:
                hk = f["hotkey"]
                d = deps.pop(hk, None)
                q = s["quarantine"].get(key)
                if d and d["g"] > 0:
                    # the chain closes a deposit only at zero: gamma still indexed means the
                    # index is not explained.  Frozen + journal with what was indexed; the
                    # backing stays on the record and is never written off as dust.
                    self._freeze_hk(s, hk, f"close-nonzero@{n}")
                    self._quarantine(s, key, Q_CLOSE, ev, n, h, hk, None, d["g"], d["g"], d["a"], False)
                elif q is not None and q["state"] == "QUARANTINED":
                    # a quarantined close met again (rebuild), now at zero: the record stays
                    # and the payer stays frozen, as on the spend path; only a person ends it
                    self._freeze_hk(s, hk, f"quarantined-close@{q['block']}")
                    if d:
                        s["dust_alpha"] += d["a"]
                elif d:
                    s["dust_alpha"] += d["a"]  # a zero close: only the rounding left of the backing
        s["applied"] = sorted(applied)
        if removal:
            # credits of this block's GammaSpent are kept; incarnation frozen for good
            s["frozen_all"] = f"network-removed@{n}"

    # -------------------------------------------------------------- reconcile
    def checkpoint(self) -> dict:
        """Reconcile the index against chain state at the last indexed finalized block."""
        n = self.s["next_block"] - 1
        if n < self.s["enable_block"]:
            return {"ok": True, "block": None,
                    "protocol_mining_skipped": self.s.get("protocol_mining_skipped", 0)}
        h = self.reader.finalized_hash(n)
        if h is None:
            return {"ok": False, "block": n, "bad": ["gap"]}  # nothing to reconcile against
        net = self.s["netuid"]
        s = copy.deepcopy(self.s)
        bad: list[str] = []
        ctr = self.reader.subnet_counter(h, net)
        if s["counter"] is None:
            s["counter"] = ctr
        elif ctr != s["counter"]:
            s["frozen_all"] = s["frozen_all"] or "subnet-counter-changed"
            bad.append("counter")
        for hk, d in s["deposits"].items():
            if self.reader.deposit_balance(h, net, hk) != d["g"]:
                self._freeze_hk(s, hk, f"deposit-mismatch@{n}"); bad.append(hk)
        prev = (s["checkpoint"] or {}).get("totals", {})
        totals = {}
        for pub in s["publishers"]:
            for k, v in s["spent_idx"].items():
                if not k.startswith(pub + "|"):
                    continue
                payer = k.split("|", 1)[1]
                chain = self.reader.spent_total(h, net, pub, payer)
                totals[k] = chain
                if chain != v:
                    self._freeze_hk(s, payer, f"spent-mismatch@{n}"); bad.append(k)
                if chain < prev.get(k, 0):
                    self._freeze_hk(s, payer, f"total-shrank@{n}"); bad.append(k)
        s["checkpoint"] = {"block": n, "hash": h, "genesis": s["genesis"],
                           "counter": ctr, "totals": totals}
        self.s = s
        return {"ok": not bad, "block": n, "bad": bad,
                "protocol_mining_skipped": s.get("protocol_mining_skipped", 0)}

    def rebuild(self) -> dict:
        """Rebuild the index from the enable block (frozen hotkeys clear only if it reconciles).

        Ledger state (jobs, reservations) is kept; credit from spends already in
        'spends' is never added twice because spends are keyed by block hash + index.
        R13e: a credited spend whose payer, service, gamma or backing differ from the
        clean replay raises ClerkIncident and nothing is committed.  Single writer: a
        ledger write while the replay runs stops the commit ("ledger-written-during-
        rebuild"); call it again.
        """
        # R13d: the replay runs on a SEPARATE clerk over a deep copy of the state; nothing
        # is assigned to self.s while it runs.  A reader exception propagates with the
        # live state untouched.  The result is committed in ONE assignment, and only if
        # the replay stopped on nothing, reached the indexed block and reconciles.
        # R13e: single writer.  Every ledger write commits a NEW state object, so the
        # identity of self.s at the start is the generation this rebuild is based on; a
        # write in between (another caller) stops the commit instead of being lost.
        base = self.s
        s = copy.deepcopy(self.s)
        s.update({"next_block": s["enable_block"], "applied": [], "deposits": {},
                  "spent_idx": {}, "dust_alpha": 0, "frozen_hotkeys": {},
                  "protocol_mining_skipped": 0})
        s.pop("_replay_diff", None)
        if s["frozen_all"] and not s["frozen_all"].startswith("network-removed"):
            s["frozen_all"] = None
        work = GammaClerk.__new__(GammaClerk)
        work.reader = self.reader
        work.decision_verifier, work.deciders, work.clock = None, (), None
        work.former_deciders, work._moving_t = (), None
        work._wlock = threading.RLock()
        work.s = s
        rep = work.sync()
        # R13f (review L1): the replay's difference list is taken out of the scratch state
        # before the checkpoint, so it is never part of anything the checkpoint reads
        diff = work.s.pop("_replay_diff", None)
        out = {"sync": rep, "checkpoint": None, "committed": False}
        if rep["stopped"]:
            return out
        if work.s["next_block"] < self.s["next_block"]:
            out["sync"] = dict(rep, stopped="replay-behind-index")
            return out
        cp = work.checkpoint()
        out["checkpoint"] = cp
        if not cp["ok"]:
            return out
        # R13e (audit H2): every credited spend must carry the clean replay's own payer,
        # service, gamma and backing; otherwise the ledger's backing is not the chain's.
        # Incident: nothing committed, nothing rewritten (backing may already be in jobs).
        if diff:
            raise ClerkIncident("incident: credited spends differ from the clean replay "
                                f"({len(diff)} event(s), first {diff[0]}): nothing committed")
        # sync re-credits only spends not seen before; accounts never fall for known ones
        for k, v in self.s["accounts"].items():
            w = work.s["accounts"].get(k, {"c": 0, "b": 0})
            if w["c"] < v["c"] or w["b"] < v["b"]:
                out["sync"] = dict(rep, stopped="credit-fell")
                return out
        # R13f (audit H3): compare-and-swap under the write lock.  Every writer holds the
        # lock for its whole call and never mutates a published state, so nothing can
        # land between this check and the assignment.
        with _write_lock(self):
            if self.s is not base:
                out["sync"] = dict(rep, stopped="ledger-written-during-rebuild")
                return out
            self._refreeze_quarantined(work.s)
            self.s = work.s  # commit: one assignment
        out["committed"] = True
        return out

    def _refreeze_quarantined(self, s: dict) -> None:
        """Every payer of a still-QUARANTINED over-index spend or nonzero close stays frozen."""
        for q in s["quarantine"].values():
            if q["state"] == "QUARANTINED" and q["kind"] in (Q_OVER, Q_CLOSE):
                self._freeze_hk(s, q["payer"], f"quarantined-{q['kind']}@{q['block']}")

    def release_quarantine(self, event_id: str) -> dict:
        """Release one quarantined spend: only after a full replay, once, by its event id.

        Only a spend at a listed service that was quarantined as over the index can
        ever earn credit.  It is released only if a clean index, rebuilt in a scratch
        copy from the enable block to the same finalized block (every mint, move,
        spend and close replayed), (1) stops on no gap and no freeze, (2) reconciles
        with the chain at the checkpoint and (3) shows this very event inside the
        balance.  The credit and the backing are the ones of that replay.  Anything
        else: refused, the record stays quarantined.  A repeat adds nothing.
        The payer stays frozen here; rebuild() clears a freeze only if it reconciles.
        The reader gives gamma balances and spent totals, so that is what reconciles;
        the backing is the replayed figure.  A Q_NOT_LISTED record elsewhere in the
        journal does not by itself stop the scratch replay: the scratch index journals
        it again and it never earns credit.
        """
        q0 = self.s["quarantine"].get(event_id)
        if q0 is None:
            raise ClerkError("unknown quarantine record")
        if q0["state"] == "RELEASED":
            return dict(copy.deepcopy(q0), replay=True)
        if q0["kind"] != Q_OVER or not q0["allowlisted"]:
            raise ClerkError("this record never earns credit: not a spend at a listed service")
        if self.s["frozen_all"]:
            raise ClerkError("frozen: " + self.s["frozen_all"])
        if event_id in self.s["spends"]:
            raise ClerkError("this spend is already credited")
        scratch = GammaClerk(self.reader, list(self.s["publishers"]), self.s["enable_block"],
                             self.s["netuid"])
        if scratch.s["genesis"] != self.s["genesis"]:
            raise ClerkError("genesis changed: no release")
        rep = scratch.sync()
        if rep["stopped"] or scratch.s["next_block"] != self.s["next_block"]:
            raise ClerkError("no full replay to the indexed finalized block: no release")
        cp = scratch.checkpoint()
        if not cp["ok"] or scratch.s["frozen_all"] or scratch.s["frozen_hotkeys"]:
            raise ClerkError("the replayed index does not reconcile with the chain: no release")
        if self.s["counter"] is not None and scratch.s["counter"] != self.s["counter"]:
            raise ClerkError("subnet counter changed: no release")
        sp = scratch.s["spends"].get(event_id)
        if sp is None or event_id in scratch.s["quarantine"] or sp["gamma"] != q0["gamma"] \
                or sp["payer"] != q0["payer"] or sp["service"] != q0["service"]:
            raise ClerkError("the full replay does not show this spend inside the balance: "
                             "it stays quarantined")
        # R13d: every spend already credited must carry, event by event, the same payer,
        # service, gamma and backing as in the pinned replay; otherwise the backing of the
        # existing ledger is not the chain's and a release could add backing twice
        diff = []
        for k, old in sorted(self.s["spends"].items()):
            new = scratch.s["spends"].get(k)
            if new is None or any(old.get(f) != new.get(f)
                                  for f in ("payer", "service", "gamma", "backing")):
                diff.append(k)
        if diff:
            raise ClerkIncident("incident: credited spends differ from the pinned replay "
                                f"({len(diff)} event(s), first {diff[0]}): nothing released")
        s = copy.deepcopy(self.s)
        s["spends"][event_id] = dict(sp)
        self._add_credit(s, sp["payer"], sp["gamma"], sp["backing"], clear_fee=True)
        q = s["quarantine"][event_id]
        q.update({"state": "RELEASED", "credit": sp["gamma"], "released_backing": sp["backing"],
                  "released_at_block": s["next_block"] - 1})
        self.s = s
        return dict(copy.deepcopy(q), replay=False)

    # ------------------------------------------------------------------ ledger
    def balance(self, payer: str) -> dict:
        a = self.s["accounts"].get(payer, {"c": 0, "b": 0})
        return {"credit": a["c"], "backing": a["b"]}

    def _usable(self, payer: str) -> None:
        if self.s["frozen_all"]:
            raise ClerkError("intake frozen: " + self.s["frozen_all"])
        if payer in self.s["frozen_hotkeys"]:
            raise ClerkError("payer frozen: " + self.s["frozen_hotkeys"][payer])

    @staticmethod
    def _take(acc: dict, amount: int) -> int:
        """Take amount of pooled credit; return the backing that leaves with it."""
        if amount > acc["c"]:
            raise ClerkError("insufficient credit")
        b = _floor_mul(acc["b"], amount, acc["c"]) if acc["c"] else 0
        acc["c"] -= amount; acc["b"] -= b
        return b

    def reserve(self, intent: JobIntent, day: int) -> dict:
        """Reserve V + judge fee from finalized credit with proven backing (idempotent)."""
        ih = _intent_hash(intent.as_dict())
        jobs = self.s["jobs"]
        if intent.job_id in jobs:
            j = jobs[intent.job_id]
            if j["intent_hash"] != ih:
                raise ClerkError("job id reused with a changed intent")
            return {"job_id": intent.job_id, "state": j["state"], "ceiling": j["ceiling"],
                    "replay": True}
        self._usable(intent.payer)
        if self.s["open_fees"].get(intent.payer):
            raise ClerkError("open fee not cleared: no new job for this payer")
        if intent.value <= 0 or intent.judge_fee < 0:
            raise ClerkError("bad amounts")
        co_vals = [int(x) for x in intent.co_parts]
        if any(x <= 0 for x in co_vals) or sum(co_vals) >= intent.value:
            raise ClerkError("bad parts: each part above 0 and a lead part above 0")
        s = copy.deepcopy(self.s)
        acc = s["accounts"].get(intent.payer)
        if not acc or acc["c"] < intent.value + intent.judge_fee:
            raise ClerkError("insufficient credit")
        fee_b = self._take(acc, intent.judge_fee)
        vb = self._take(acc, intent.value)
        if vb <= 0:
            raise ClerkError("unproven credit: no burn backing for job value")
        ceiling = _floor_mul(vb, BURN_CAP_NUM, BURN_CAP_DEN)
        # parts of a seeded job: each backing is its own portion of B, rounded down;
        # what the rounding leaves is behind no part
        lead_v = intent.value - sum(co_vals)
        lead_b = _floor_mul(vb, lead_v, intent.value) if co_vals else vb
        co = [{"value": x, "backing": _floor_mul(vb, x, intent.value), "state": "HELD"}
              for x in co_vals]
        s["rounding_alpha"] += vb - lead_b - sum(c["backing"] for c in co)
        job = {"intent": intent.as_dict(), "intent_hash": ih, "payer": intent.payer,
               "value": intent.value, "backing": vb, "ceiling": ceiling,
               "fee": intent.judge_fee, "fee_backing": fee_b,
               "judge_cost": intent.judge_cost_worst, "state": "RESERVED",
               "settled": False, "lock": 0, "lock_backing": 0, "lock_free": 0, "lock_job": 0,
               "lead_value": lead_v, "lead_backing": lead_b, "co": co,
               "held_c": 0, "held_b": 0, "parts": {}, "accepted": None,
               "accepted_at": None, "filed_at": None, "verdict": None, "appeal": None}
        s["jobs"][intent.job_id] = job
        # R13f: admitted or queued on the copy, then published (no in-place write)
        self._admit_or_queue(intent.job_id, day, s)
        self.s = s
        j = self.s["jobs"][intent.job_id]
        return {"job_id": intent.job_id, "state": j["state"], "ceiling": j["ceiling"], "replay": False}

    def _judge_room(self, payer: str, cost: int, day: int, s: dict | None = None) -> bool:
        s = self.s if s is None else s
        if s["start_day"] is None:
            s["start_day"] = day
        if s["judge_day"].get(str(day), 0) + cost > SUBCAP_DAY:
            return False
        if s["judge_payer_day"].get(f"{payer}|{day}", 0) + cost > SUBCAP_PAYER_DAY:
            return False
        if day - s["start_day"] < MONTH_ONE_DAYS and s["judge_month_one"] + cost > SUBCAP_MONTH_ONE:
            return False
        return True

    def _admit_or_queue(self, job_id: str, day: int, s: dict | None = None) -> None:
        s = self.s if s is None else s
        j = s["jobs"][job_id]
        if not s["queue"] and self._judge_room(j["payer"], j["judge_cost"], day, s):
            self._book(j, day, s)
            j["state"] = "POSTED"
        else:
            j["state"] = "QUEUED"  # never rejected after the burn
            s["queue"].append(job_id)

    def _book(self, j: dict, day: int, s: dict | None = None) -> None:
        s = self.s if s is None else s
        c = j["judge_cost"]
        s["judge_day"][str(day)] = s["judge_day"].get(str(day), 0) + c
        k = f"{j['payer']}|{day}"
        s["judge_payer_day"][k] = s["judge_payer_day"].get(k, 0) + c
        if day - s["start_day"] < MONTH_ONE_DAYS:
            s["judge_month_one"] += c
        j["booked_day"] = day

    def run_queue(self, day: int) -> list[str]:
        """Admit queued jobs FIFO; a job that does not fit stays queued (payer cap may skip)."""
        admitted, rest = [], []
        s = copy.deepcopy(self.s)  # R13f: never a write into the published state
        for jid in s["queue"]:
            j = s["jobs"][jid]
            if self._judge_room(j["payer"], j["judge_cost"], day, s):
                self._book(j, day, s); j["state"] = "POSTED"; admitted.append(jid)
            else:
                rest.append(jid)
        s["queue"] = rest
        self.s = s  # a new state object: a rebuild sees the write
        return admitted


    # ------------------------------------------------------------ credit moves
    @staticmethod
    def _add_credit(s: dict, payer: str, c: int, b: int, clear_fee: bool = False) -> None:
        """Add service credit with its backing.

        A refund or new service credit (clear_fee) first cancels an open fee of that
        payer; a returned lock does not.  What is cancelled goes to nobody.
        """
        if clear_fee and c > 0:
            owed = s["open_fees"].get(payer, 0)
            if owed:
                take = min(owed, c)
                tb = _floor_mul(b, take, c)
                c -= take; b -= tb
                s["cancelled_credit"] += take; s["cancelled_backing"] += tb
                if owed > take:
                    s["open_fees"][payer] = owed - take
                else:
                    del s["open_fees"][payer]
        acc = s["accounts"].setdefault(payer, {"c": 0, "b": 0})
        acc["c"] += c; acc["b"] += b

    @staticmethod
    def _cancel(s: dict, c: int, b: int) -> None:
        """A lost lock: no cash and no credit of any kind to anyone, never Treasury income."""
        s["cancelled_credit"] += c; s["cancelled_backing"] += b

    @staticmethod
    def _new_part(j: dict, name: str, value: int, backing: int, now: int) -> dict:
        """Mark a part of the job as settled in the ledger.  No credit is entered or paid here."""
        p = {"part": name, "value": value, "backing": backing,
             "cap": _floor_mul(backing, BURN_CAP_NUM, BURN_CAP_DEN),
             "settled_at": now, "entered_at": None, "hold_closes": None, "basis": None,
             "slices": [], "gross_alpha": 0, "treasury_alpha": 0, "supplier_alpha": 0,
             "payout_released": False, "payout_released_at": None}
        j["parts"][name] = p
        return p

    def open_fee(self, payer: str) -> int:
        return self.s["open_fees"].get(payer, 0)

    def _job(self, job_id: str) -> dict:
        if job_id not in self.s["jobs"]:
            raise ClerkError("unknown job")
        return self.s["jobs"][job_id]

    @staticmethod
    def _panel(j: dict, at: int | None = None) -> tuple:
        """The panel's own share and median mark on the record that stands.

        at None: the record as it stands now (the appeal panel's if the appeal was
        upheld).  at given: the record that stood at that moment: an appeal decision
        replaces the verdict only if it is dated at or before it (the Date line of
        the decision; exact equality is in time).
        """
        v, a = j["verdict"], j["appeal"]
        if v is None:
            return None, None
        if a and a["state"] == "UPHELD":
            dated = a.get("dated", a.get("ended_at"))
            if at is None or (type(dated) is int and dated <= at):
                return a["share"], a["median_mark"]
        return v["share"], v["median_mark"]

    # --------------------------------------------------------------- settlement
    def settle(self, job_id: str, accepted: int, policy_alpha: int | None = None,
               now: int = 0) -> dict:
        """Plain acceptance (no refusal): settle the accepted part in the ledger, once.

        The rest of the lead's part returns as service credit with its backing.  To
        settle is to mark the ledger.  With policy_alpha given, the credit is entered
        in the score at the same moment (enter_score); with None it is entered later.
        Either way the 72 h hold applies in full.  Co-results of a seeded job stay
        held for their own marks (settle_co_result).
        """
        j0 = self._job(job_id)
        if j0["settled"]:
            return dict(copy.deepcopy(j0["settlement"]), replay=True)
        if j0["state"] != "POSTED":
            raise ClerkError(f"job not settleable in state {j0['state']}")
        lead = j0["lead_value"]
        if type(accepted) is not int or not 0 <= accepted <= lead:
            raise ClerkError("paid share out of range")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        ab = _floor_mul(j["lead_backing"], accepted, lead)
        p = self._new_part(j, "accepted", accepted, ab, now)
        refund_c, refund_b = lead - accepted, j["lead_backing"] - ab
        self._add_credit(s, j["payer"], refund_c, refund_b, clear_fee=True)
        j["accepted"] = accepted; j["accepted_at"] = now
        j["settlement"] = {
            "job_id": job_id, "outcome": "accepted", "paid_value": accepted,
            "paid_backing": ab, "cap": p["cap"], "gross_alpha": 0, "treasury_alpha": 0,
            "supplier_alpha": 0, "refund_credit": refund_c, "lock_cancelled": 0,
            "fee_used": j["fee"], "fee_adds_to_I": 0, "settled_at": now, "hold_closes": None}
        j["settled"] = True; j["state"] = "SETTLED"
        self.s = s
        if policy_alpha is not None:
            e = self.enter_score(job_id, "accepted", now, policy_alpha)
            st = self.s["jobs"][job_id]["settlement"]
            for k in ("gross_alpha", "treasury_alpha", "supplier_alpha", "hold_closes"):
                st[k] = e[k]
        return dict(copy.deepcopy(self.s["jobs"][job_id]["settlement"]), replay=False)

    def enter_score(self, job_id: str, part: str, now: int, policy_alpha: int,
                    policy_unreleased: int = 0, basis: str = "mark",
                    mark_at: int | None = None) -> dict:
        """Score entry of a part already settled in the ledger: once, never changed.

        policy_alpha is the credit by the ordinary rules, in alpha at the price of
        this day, for the slice a panel released (or for the whole part where no
        verdict was written).  policy_unreleased is the same figure for a slice the
        payer accepted that the panel did not release.  Each slice is clamped under
        the cap of its own backing; no slice uses room that another leaves.

        basis "mark": the mark of the work arrived.  After a refusal it must have
        been received at or before filing + 168 h (mark_at, the Clerk's receipt time).
        basis "day7": filing + 168 h has passed without the mark.  A released slice is
        then counted on the panel's own median mark from the record (50 or below gives
        0; a factor of 1 is never put in its place by the Clerk); the caller counts
        an unreleased or unjudged slice at factor 1.
        The hold closes 72 h after the later of the ledger settlement and this entry.
        """
        j0 = self._job(job_id)
        if part not in j0["parts"]:
            raise ClerkError("part not settled in the ledger")
        p0 = j0["parts"][part]
        if p0["entered_at"] is not None:
            return dict(copy.deepcopy(p0), replay=True)
        if part not in ("accepted", "disputed"):
            raise ClerkError("a co-result is entered by settle_co_result")
        now = self._moving_now(j0, now)
        if self._hold_if_late(job_id, now):
            raise ClerkError("job now held for a person (missing notice past the cutoff): "
                             "no score entry")
        if j0["state"] == HELD_FOR_PERSON:
            # R13e (an owner ruling, whole job frozen): no score, no Treasury share and
            # no hold close is written while a person has yet to rule; an entry made
            # before the hold is the replay above
            raise ClerkError("job held for a person to decide: no score entry")
        if type(now) is not int or now < p0["settled_at"]:
            raise ClerkError("score entry before the ledger settlement")
        anchor = j0["filed_at"]
        if basis == "mark":
            if anchor is not None:
                if type(mark_at) is not int:
                    raise ClerkError("receipt time of the mark needed after a refusal")
                if mark_at > anchor + MARK_WAIT:
                    raise ClerkError("a mark received after filing + 168 h changes nothing")
            if mark_at is not None and mark_at > now:
                raise ClerkError("mark received after the entry")
        elif basis == "day7":
            if anchor is None:
                raise ClerkError("no 7-day cutoff on this part")
            if now <= anchor + MARK_WAIT:
                raise ClerkError("filing + 168 h not passed: the mark is still waited for")
        else:
            raise ClerkError("unknown basis")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        p = j["parts"][part]
        # The part settled at the verdict, counted on a stand-in: the record that stood at
        # the end of day 7 (filing + 168 h) says how much of it was released and gives the
        # median; an appeal decision dated after that moment does not change this entry.
        # Every other entry reads the record that stands when the credit is entered.
        stand = anchor + MARK_WAIT if (part == "accepted" and basis == "day7") else None
        share, median = self._panel(j, stand)
        value, backing = p["value"], p["backing"]
        if part == "disputed":
            plan = [("released", value, policy_alpha)]
        elif share is None:
            plan = [("accepted", value, policy_alpha)]
        else:
            rel = min(value, _floor_mul(j["lead_value"], share, 100))
            plan = [("released", rel, policy_alpha), ("unreleased", value - rel, policy_unreleased)]
        gross, used_b = 0, 0
        for name, v, pol in plan:
            if v <= 0:
                continue
            sb = _floor_mul(backing, v, value)
            cap = _floor_mul(sb, BURN_CAP_NUM, BURN_CAP_DEN)
            g = min(max(0, int(pol)), cap)
            if basis == "day7" and name == "released":
                if type(median) is not int:
                    raise ClerkError("the record carries no median mark for the released share")
                if median <= PASS_MARK:
                    g = 0
            p["slices"].append({"slice": name, "value": v, "backing": sb, "cap": cap, "gross_alpha": g})
            gross += g; used_b += sb
        s["rounding_alpha"] += backing - used_b if p["slices"] else 0
        treasury = _floor_mul(gross, TREASURY_NUM, TREASURY_DEN)
        s["treasury_alpha"] += treasury
        p.update({"gross_alpha": gross, "treasury_alpha": treasury,
                  "supplier_alpha": gross - treasury, "basis": basis, "entered_at": now,
                  "hold_closes": max(p["settled_at"], now) + HOLD})
        self.s = s
        return dict(copy.deepcopy(p), replay=False)

    def hold_status(self, job_id: str, part: str) -> dict:
        j = self._job(job_id)
        if part not in j["parts"]:
            raise ClerkError("part not settled in the ledger")
        p = j["parts"][part]
        return {"opens": p["settled_at"], "entered_at": p["entered_at"],
                "closes": p["hold_closes"], "payout_released": p["payout_released"]}

    def release_payout(self, job_id: str, part: str, now: int) -> dict:
        """Mark a credit as eligible for payout: only after its hold has closed.

        Every credit passes the full hold: there is no role, no first amount and no
        argument that shortens it.  Without a score entry the close is not yet known.
        """
        j0 = self._job(job_id)
        if part not in j0["parts"]:
            raise ClerkError("part not settled in the ledger")
        p0 = j0["parts"][part]
        if p0["payout_released"]:
            return dict(copy.deepcopy(p0), replay=True)
        now = self._moving_now(j0, now)
        if self._hold_if_late(job_id, now):
            raise ClerkError("job now held for a person (missing notice past the cutoff): "
                             "no new payout")
        if j0["state"] == HELD_FOR_PERSON:
            # an owner ruling O-G1b + an owner ruling: the WHOLE job is frozen while held, every
            # part included (co-results too); a payout released BEFORE the hold keeps its
            # record (the replay above) and is not reopened
            raise ClerkError("job held for a person to decide: no new payout")
        if p0["entered_at"] is None or p0["hold_closes"] is None:
            raise ClerkError("hold open: no score entry yet")
        if type(now) is not int or now < p0["hold_closes"]:
            raise ClerkError("hold open: 72 h after the later of settlement and score entry")
        s = copy.deepcopy(self.s)
        p = s["jobs"][job_id]["parts"][part]
        p["payout_released"] = True; p["payout_released_at"] = now
        # paid in 20 equal parts over the next 20 tempos; what the division leaves is
        # rounded down and never paid out, to anyone
        per = p["supplier_alpha"] // PAYOUT_TEMPOS
        left = p["supplier_alpha"] - per * PAYOUT_TEMPOS
        p["payout_per_tempo"] = per; p["payout_tempos"] = PAYOUT_TEMPOS
        p["payout_total"] = per * PAYOUT_TEMPOS; p["payout_leftover"] = left
        s["payout_leftover_alpha"] = s.get("payout_leftover_alpha", 0) + left
        self.s = s
        return dict(copy.deepcopy(p), replay=False)

    def payout_due(self, job_id: str, part: str, tempos_after_close: int,
                   now: int | None = None) -> dict:
        """What of a released credit is due after n whole tempos since its release: n of the
        20 equal parts, never more than the 20.  Nothing is due before release_payout.

        The Clerk pays nothing itself (it has no key): this is the figure for the
        weight row.  The leftover of the division is in none of the parts.
        R13e: a pure query.  While the job is held (an owner ruling) no instalment
        beyond those that had come due AT THE HOLD is named; that count is written on
        the part when the hold starts, from the release time and the tempo length.
        The payout consumer still checks the hold and pays each instalment once.
        R13f: with now given (or a configured clock), a job whose missing notice can no
        longer fit is reported as held (the hold itself is written by the next moving
        path or sweep_notice_holds); still a query.
        R13g (review H2): that cap is fixed at the first instant the notice could no longer
        fit (_notice_cap_at), the same instant the written hold uses, so repeated reads
        never grow it; and with a time known, no more tempos are named than have elapsed
        since the release.
        """
        j = self._job(job_id)
        if part not in j["parts"]:
            raise ClerkError("part not settled in the ledger")
        p = j["parts"][part]
        if not p["payout_released"]:
            raise ClerkError("hold open: nothing is due before the payout is released")
        if type(tempos_after_close) is not int or tempos_after_close < 0:
            raise ClerkError("bad tempo count")
        n = min(tempos_after_close, PAYOUT_TEMPOS)
        held = j["state"] == HELD_FOR_PERSON
        cap = p.get("tempos_at_hold", 0)
        tempo = self.s.get("tempo_seconds", TEMPO_SECONDS)
        if now is not None or self.clock is not None:
            t = self._clock_now(now)
            if type(t) is not int:
                raise ClerkError("bad time")
            n = min(n, max(0, t - p["payout_released_at"]) // tempo)
            if not held and self._late(j, t):
                held = True
                cap = min(PAYOUT_TEMPOS, max(0, self._notice_cap_at(j, t)
                                             - p["payout_released_at"]) // tempo)
        if held:
            # an owner ruling: no NEW instalment while the job is held; those that had
            # come due by the hold (fixed when the hold started) stay as they were
            n = min(n, cap)
        return {"tempos_paid": n, "due": p["payout_per_tempo"] * n,
                "per_tempo": p["payout_per_tempo"], "total": p["payout_total"],
                "leftover_never_paid": p["payout_leftover"], "held_for_person": held}

    # ------------------------------------------------------------------ dispute
    @staticmethod
    def dispute_fee(value: int) -> int:
        return max(DISPUTE_MIN, _floor_mul(value, DISPUTE_PCT_NUM, DISPUTE_PCT_DEN))

    def open_dispute(self, job_id: str, accepted: int, now: int = 0) -> dict:
        """The payer files a refusal at `now`: the 24 h clock starts.

        Lock max(USD 1, 5% of V) of the payer's free service credit; the missing part
        of it is placed on the refused part of the job's own service credit, never on
        more than that part.  On a seeded job every share is a share of the lead's part.
        """
        j0 = self._job(job_id)
        if j0["filed_at"] is not None:
            return {"lock": j0["lock"], "lock_free": j0["lock_free"], "lock_job": j0["lock_job"],
                    "from_refund": j0["lock_free"] < j0["lock"], "replay": True}
        if j0["state"] != "POSTED":
            raise ClerkError("only a posted job can be disputed")
        lead = j0["lead_value"]
        if type(accepted) is not int or not 0 <= accepted <= lead:
            raise ClerkError("accepted part out of range")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        fee = self.dispute_fee(j["value"])
        acc = s["accounts"].setdefault(j["payer"], {"c": 0, "b": 0})
        free = min(fee, acc["c"])
        j["lock_backing"] = self._take(acc, free) if free else 0
        j["lock_free"] = free
        j["lock_job"] = min(fee - free, lead - accepted)
        j["lock"] = fee; j["accepted"] = accepted; j["filed_at"] = now; j["state"] = "DISPUTED"
        self.s = s
        return {"lock": fee, "lock_free": free, "lock_job": j["lock_job"],
                "from_refund": free < fee, "replay": False}

    def timeout_dispute(self, job_id: str, now: int) -> dict:
        """No verdict within 24 h of the filing: the accepted part settles in the ledger.

        The rest returns to the payer with its backing; unjudged, it creates no
        credit.  The dispute-fee lock is released, nobody pays a fee, nothing is
        withheld.  On a seeded job only the lead is credited: every co-result's part
        returns to the Desk.  A timeout cannot be appealed.
        """
        j0 = self._job(job_id)
        if j0["settled"]:
            return dict(copy.deepcopy(j0["settlement"]), replay=True)
        if j0["state"] != "DISPUTED" or j0["verdict"] is not None:
            raise ClerkError("no unjudged refusal on this job")
        if type(now) is not int or now <= j0["filed_at"] + DISPUTE_CLOCK:
            raise ClerkError("the 24-hour clock is still running")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        lead, accepted, payer = j["lead_value"], j["accepted"], j["payer"]
        ab = _floor_mul(j["lead_backing"], accepted, lead)
        p = self._new_part(j, "accepted", accepted, ab, now)
        refund_c, refund_b = lead - accepted, j["lead_backing"] - ab
        for c in j["co"]:
            if c["state"] == "HELD":
                c["state"] = "RETURNED"
                refund_c += c["value"]; refund_b += c["backing"]
        self._add_credit(s, payer, refund_c, refund_b, clear_fee=True)
        self._add_credit(s, payer, j["lock_free"], j["lock_backing"])  # lock released whole
        j["settlement"] = {
            "job_id": job_id, "outcome": "timeout", "paid_value": accepted, "paid_backing": ab,
            "cap": p["cap"], "refund_credit": refund_c, "lock_cancelled": 0, "open_fee": 0,
            "supplier_withheld": 0, "loser": "none", "fee_used": j["fee"], "fee_adds_to_I": 0,
            "settled_at": now, "appealable": False}
        j["settled"] = True; j["state"] = "SETTLED"
        self.s = s
        return dict(copy.deepcopy(j["settlement"]), replay=False)

    @staticmethod
    def _appeal_base(v: dict) -> int | None:
        """The moment the 72 h of the appeal window run from.

        A verdict written in the ordinary way: its own time.  A verdict recovered
        after a crash or restart: the moment BOTH parties have been notified after
        the restart (the later of the two notices); None until both are on record.
        """
        return v["appeal_base"] if "appeal_base" in v else v["at"]

    def record_verdict(self, job_id: str, share: int, now: int, supplier_stated: int = 100,
                       median_mark: int | None = None, signed_at: int | None = None) -> dict:
        """A dispute panel verdict within the 24 h: 0, 25, 50, 75 or 100% of the lead's part.

        Step 1: the part the payer accepted is settled in the ledger now, whatever the
        share, and is final.  The refused part is held: no refund, no credit, and the
        locks stay locked until the appeal window has passed or an appeal has ended.
        supplier_stated: the Supplier's stated share (100 when it did not answer).
        median_mark: the panel's own median mark of the work, as on the verdict record.
        signed_at: only for a verdict RECOVERED after a crash or restart: the time on
        the signed verdict, which must itself lie within the 24 h; `now` is then the
        later moment the Clerk writes it.  For a recovered verdict the 72 h of the
        appeal window do not run from signed_at: they start when both parties have
        been notified after the restart (notify_verdict), and the disputed part
        stays held until that window has closed.  The Clerk does not check the
        signature; the caller gives a verdict it has verified.
        """
        j0 = self._job(job_id)
        if j0["verdict"] is not None:
            if j0["verdict"]["share"] != share:
                raise ClerkError("a verdict is already written for this job")
            base = self._appeal_base(j0["verdict"])
            held = j0["state"] == HELD_FOR_PERSON
            if held:
                base = None  # held for a person: the Clerk names no end of a window
            return {"panel_share": share, "accepted_part": j0["accepted"],
                    "appeal_until": None if base is None else base + APPEAL_WINDOW,
                    "recovered": bool(j0["verdict"].get("recovered")),
                    "held_for_person": held, "replay": True}
        if j0["state"] != "DISPUTED":
            raise ClerkError("job not disputed")
        if type(share) is not int or share not in SHARES:
            raise ClerkError("a verdict share is 0, 25, 50, 75 or 100")
        if type(supplier_stated) is not int or not 0 <= supplier_stated <= 100:
            raise ClerkError("bad stated share")
        if median_mark is not None and (type(median_mark) is not int or not 0 <= median_mark <= 100):
            raise ClerkError("bad median mark")
        if type(now) is not int or now < j0["filed_at"]:
            raise ClerkError("verdict before the filing")
        recovered = signed_at is not None
        if recovered and (type(signed_at) is not int or signed_at < j0["filed_at"] or signed_at > now):
            raise ClerkError("bad time on the recovered verdict")
        # the 24 h are measured on the verdict's own time: `now` for an ordinary
        # verdict, the signed time for a recovered one (written later, after the restart)
        v_at = signed_at if recovered else now
        if v_at > j0["filed_at"] + DISPUTE_CLOCK:
            raise ClerkError("no verdict within 24 hours: the timeout applies")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        lead, accepted = j["lead_value"], j["accepted"]
        ab = _floor_mul(j["lead_backing"], accepted, lead)
        self._new_part(j, "accepted", accepted, ab, now)  # the ledger is marked now, never back-dated
        j["held_c"] = lead - accepted; j["held_b"] = j["lead_backing"] - ab
        j["verdict"] = {"share": share, "at": v_at, "median_mark": median_mark,
                        "supplier_stated": supplier_stated, "recorded_at": now,
                        "recovered": recovered, "notice": {},
                        "appeal_base": None if recovered else v_at}
        j["state"] = "VERDICT"
        self.s = s
        return {"panel_share": share, "accepted_part": accepted, "held": j["held_c"],
                "appeal_until": None if recovered else v_at + APPEAL_WINDOW,
                "recovered": recovered, "held_for_person": False, "replay": False}

    def notify_verdict(self, job_id: str, party: str, at: int, now: int | None = None) -> dict:
        """Record that a party was notified of a RECOVERED verdict after the restart.

        Once both the payer and the Supplier are on record, the 72 h of the appeal
        window start at the later of the two notices.  A notice is recorded once and
        never moved.  An ordinary verdict needs no notice: its window runs from the
        verdict itself.  at: when the notice reached the party.  now: the Clerk's own
        time of writing it (default: at); a notice is never after its writing.
        A hold is dated at the Clerk's own time of the transition, never earlier than
        the later notice (R13d).  A notice recorded while the job is held for a person
        is kept as a record and never clears the hold.
        R13e: once the job has been held (open or already decided), a later notice is a
        record only: it sets no appeal base and no window, changes no state and never
        re-holds the job.  With a configured clock, now is the clock's time.  Without
        one, an omitted now is the later of at and the job's last write time; a given
        now earlier than that last write time is refused.
        R13i (review L): three times are kept apart.  at is the notice EVIDENCE time (when the
        notice reached the party; it may be before the job's last write, and it is never
        clamped to it without a ruling).  now is the WRITE time of this record; it is
        never before the job's last write (write_hw or the last moving write, commit_hw;
        equal is allowed).  A party already on record is a replay: it returns the stored
        notice, writes nothing and moves no appeal base, whatever the time.
        """
        j0 = self._job(job_id)
        v0 = j0["verdict"]
        if v0 is None:
            raise ClerkError("no verdict on this job")
        if not v0.get("recovered"):
            raise ClerkError("not a recovered verdict: its appeal window runs from the verdict")
        if party not in ("payer", "supplier"):
            raise ClerkError("a notice is to the payer or to the Supplier")
        open_hold = j0["state"] == HELD_FOR_PERSON
        was_held = j0.get("held_for_person") is not None  # open or already decided (R13e)
        if party in v0["notice"]:
            # a duplicate notice, or one repeated after a reboot: nothing moves, and a job
            # held for a person stays held
            base = v0["appeal_base"]
            return {"party": party, "at": v0["notice"][party], "appeal_base": base,
                    "appeal_until": None if base is None or open_hold else base + APPEAL_WINDOW,
                    "held_for_person": open_hold, "replay": True}
        if type(at) is not int or at < v0["recorded_at"]:
            raise ClerkError("a notice of a recovered verdict comes after the restart")
        # R13h (review L1): the last moving write (commit_hw) counts as a write here too
        hw = max(j0.get("write_hw", 0), j0.get("commit_hw", 0))
        now = self._clock_now(now)
        if now is None:
            now = max(at, hw)
        if type(now) is not int or now < at:
            raise ClerkError("a notice is recorded at or after it was given")
        if now < hw:
            raise ClerkError("write time before the job's last write: refused")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        j["write_hw"] = now
        v = j["verdict"]
        v["notice"][party] = at
        cutoff = j["filed_at"] + MARK_WAIT
        held = open_hold
        if was_held:
            # R13e: a notice after a hold (open or decided) is evidence only
            v.setdefault("notice_after_hold", {})[party] = {"at": at, "written": now}
            self.s = s
            return {"party": party, "at": at, "appeal_base": v["appeal_base"],
                    "appeal_until": None, "held_for_person": open_hold, "replay": False}
        if "payer" in v["notice"] and "supplier" in v["notice"]:
            v["appeal_base"] = max(v["notice"]["payer"], v["notice"]["supplier"])
            # an owner ruling O-G1b: "if a recovered appeal window (an owner ruling, from notice) would
            # run past the refusal-filing + 168 h appeal cutoff, the job is HELD for a
            # person to decide - no payout and no refund until then."  Past means after
            # the cutoff; a window that ends at the cutoff itself is an ordinary window.
            # Neither clock is moved: the window is not cut short, the cutoff not extended.
            if not open_hold and v["appeal_base"] + APPEAL_WINDOW > cutoff:
                self._hold(j, max(now, v["appeal_base"]), v["appeal_base"], cutoff,
                           "window-past-cutoff")
                held = True
        elif not open_hold and now + APPEAL_WINDOW > cutoff:
            # one notice only, and a full window from any later notice can no longer end
            # by the cutoff: held for a person now (R13d)
            # R13h (review M1): the cap is the fixed first-impossible instant, as in
            # _hold_if_late; j0 still carries the write time before this notice
            self._hold(j, now, None, cutoff, "notice-pair-missing",
                       cap_at=self._notice_cap_at(j0, now))
            held = True
        base = v["appeal_base"]
        self.s = s
        return {"party": party, "at": at, "appeal_base": base,
                "appeal_until": None if base is None or held else base + APPEAL_WINDOW,
                "held_for_person": held, "replay": False}

    def _clock_now(self, now: int | None) -> int | None:
        """The trusted time: the injected clock if configured (a given now must equal it)."""
        if self.clock is None:
            return now
        t = self.clock()
        if type(t) is not int:
            raise ClerkError("bad clock")
        if now is not None and now != t:
            raise ClerkError("the time of this step is the Clerk's clock, not the caller's")
        return t

    def _hold(self, j: dict, since: int, base: int | None, cutoff: int, reason: str,
              cap_at: int | None = None) -> None:
        """Put the job on hold for a person, dated at the Clerk's own transition time.

        R13e: a job is held once; the instalments that had come due on every released
        part by the hold are fixed here (release time + whole tempos), so what stays
        named while held does not depend on how often payout_due was asked.
        R13g: cap_at (at most since) is the instant those instalments are counted to;
        a missing-notice hold counts to the first instant the notice could not fit.
        """
        if j.get("held_for_person") is not None:
            raise ClerkError("a job is held for a person once")
        tempo = self.s.get("tempo_seconds", TEMPO_SECONDS)
        at = since if cap_at is None else min(since, cap_at)
        for p in j["parts"].values():
            if p.get("payout_released"):
                done = max(0, at - p["payout_released_at"]) // tempo
                p["tempos_at_hold"] = min(PAYOUT_TEMPOS, done)
        j["state"] = HELD_FOR_PERSON
        j["write_hw"] = max(j.get("write_hw", 0), since)
        j["held_for_person"] = {"since": since, "appeal_base": base,
                                "window_end": None if base is None else base + APPEAL_WINDOW,
                                "cutoff": cutoff, "reason": reason, "decision": None}

    def _moving_now(self, j0: dict, now: Any) -> int:
        """R13f (audit M1): the time of a moving path.  The injected clock when one is set
        (a different caller time is refused); never before the job's last write (notice,
        hold or decision).  Checked before the missing-notice hold and before any write."""
        now = self._clock_now(now)
        if type(now) is not int:
            raise ClerkError("bad time")
        # R13g (review M1): commit_hw is the clock time of the job's last moving write
        if now < max(j0.get("write_hw", 0), j0.get("commit_hw", 0)):
            raise ClerkError("write time before the job's last write: refused")
        self._moving_t = now
        return now

    @staticmethod
    def _notice_cap_at(j0: dict, now: int) -> int:
        """R13g (review H2): the instant a missing-notice hold counts instalments to: the first
        whole second at which a notice could no longer fit a full window before the
        cutoff (filing + 168 h - 72 h + 1; exactly fitting is still in time, #10708), or
        the job's last write if later, never after now."""
        first = j0["filed_at"] + MARK_WAIT - APPEAL_WINDOW + 1
        return min(now, max(first, j0.get("write_hw", 0)))

    @staticmethod
    def _late(j0: dict, now: Any) -> bool:
        """A recovered verdict still missing a notice, at a time when no later notice can
        fit a full window before the cutoff (strict: now + 72 h past filing + 168 h)."""
        v0 = j0["verdict"]
        if j0["state"] != "VERDICT" or v0 is None or not v0.get("recovered") \
                or v0["appeal_base"] is not None or j0.get("held_for_person") is not None:
            return False
        if type(now) is not int or now < v0["recorded_at"]:
            return False
        return now + APPEAL_WINDOW > j0["filed_at"] + MARK_WAIT

    def _hold_if_late(self, job_id: str, now: Any) -> bool:
        """R13e (audit M4): a recovered verdict still missing a notice, at a time when no
        later notice can fit a full window before the cutoff, is put on hold here by any
        path that would move the job.  Commits the hold and returns True; else False.
        The callers pass a time already taken from the clock (R13f)."""
        j0 = self._job(job_id)
        if not self._late(j0, now):
            return False
        cutoff = j0["filed_at"] + MARK_WAIT
        s = copy.deepcopy(self.s)
        self._hold(s["jobs"][job_id], max(now, j0.get("write_hw", 0)), None, cutoff,
                   "notice-pair-missing", cap_at=self._notice_cap_at(j0, now))
        self.s = s
        return True

    def sweep_notice_holds(self, now: int | None = None) -> list:
        """For the runner, every tick and after a restart: hold every recovered verdict
        whose missing notice can no longer fit (an owner ruling O-G1b).  Returns the
        job ids put on hold now."""
        now = self._clock_now(now)
        if type(now) is not int:
            raise ClerkError("bad time")
        return [jid for jid in sorted(self.s["jobs"]) if self._hold_if_late(jid, now)]

    def hold_if_notice_late(self, job_id: str, now: int) -> dict:
        """A recovered verdict without both notices: once now + 72 h is past the
        refusal-filing + 168 h cutoff, no window from notice can fit, and the job is
        HELD for a person (an owner ruling O-G1b), dated now.  Otherwise nothing."""
        j0 = self._job(job_id)
        if j0["state"] == HELD_FOR_PERSON:
            return {"held_for_person": True, "since": j0["held_for_person"]["since"],
                    "replay": True}
        now = self._clock_now(now)
        v0 = j0["verdict"]
        if j0["state"] != "VERDICT" or v0 is None or not v0.get("recovered") \
                or v0["appeal_base"] is not None or j0.get("held_for_person") is not None:
            return {"held_for_person": False, "since": None, "replay": False}
        if type(now) is not int or now < v0["recorded_at"]:
            raise ClerkError("bad time")
        if now < max(j0.get("write_hw", 0), j0.get("commit_hw", 0)):
            raise ClerkError("write time before the job's last write: refused")
        if not self._hold_if_late(job_id, now):
            return {"held_for_person": False, "since": None, "replay": False}
        return {"held_for_person": True, "since": self.s["jobs"][job_id]["held_for_person"]["since"],
                "replay": False}

    _RECORD_FIELDS = ("record_id", "decision", "signer", "signed_at", "signature")

    def _job_digest(self, j: dict) -> str:
        """R13f (audit M1, review): sha256 over the job and verdict inputs the decision settles
        on.  The held backing is pinned at the decision, as the held credit is."""
        hold, v = j["held_for_person"], j["verdict"]
        body = {"enable_block": self.s["enable_block"], "intent_hash": j["intent_hash"],
                "accepted": j["accepted"], "lead_value": j["lead_value"],
                "lead_backing": j["lead_backing"], "filed_at": j["filed_at"],
                "held_backing": hold.get("held_backing", j["held_b"]),
                "verdict": {k: v.get(k) for k in ("share", "at", "median_mark",
                                                  "supplier_stated", "recorded_at", "recovered")}}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"))
                              .encode()).hexdigest()

    def _person_payload(self, job_id: str, j: dict, rec: dict) -> bytes:
        hold = j["held_for_person"]
        held_credit = hold.get("held_credit", j["held_c"])
        return person_decision_payload(self.s["genesis"], self.s["netuid"], job_id,
                                       rec["decision"], hold, held_credit, j["verdict"]["share"],
                                       rec["record_id"], rec["signer"], rec["signed_at"],
                                       job_digest=self._job_digest(j))

    def _verify_record(self, job_id: str, j: dict, rec: dict, stored: bool = False) -> bool:
        """True only if a decider's signature over the bound bytes verifies.

        A new record: a CURRENT decider.  A stored record (startup, replay): a current or
        a former decider (R13f), so a rotation or a handover never stops the Clerk.
        """
        allowed = self.deciders + (self.former_deciders if stored else ())
        if self.decision_verifier is None or rec.get("signer") not in allowed:
            return False
        sig_hex = rec.get("signature")
        if type(sig_hex) is not str or not SIG_HEX.fullmatch(sig_hex):
            return False  # R13f: one canonical encoding only
        try:
            return self.decision_verifier(rec["signer"], self._person_payload(job_id, j, rec),
                                          bytes.fromhex(sig_hex)) is True
        except Exception:  # noqa: BLE001 - a verifier failure is a refusal, never a pass
            return False

    def verify_person_records(self) -> list:
        """Verify again every stored person decision; returns the job ids that fail."""
        bad = []
        for jid, j in sorted(self.s["jobs"].items()):
            d = (j.get("held_for_person") or {}).get("decision")
            if d is not None and not self._verify_record(jid, j, d, stored=True):
                bad.append(jid)
        return bad

    def _person_index_issues(self) -> list:
        """R13f (audit H1, review; L6, review): the stored decisions, the holds and the
        record-id index must agree one to one.  Returns what is out of step."""
        issues, expect = [], {}
        for jid, j in sorted(self.s["jobs"].items()):
            h = j.get("held_for_person")
            st = j.get("settlement")
            if st is not None and type(st) is not dict:
                # R13h (review L3): never skipped silently
                issues.append(f"{jid}:bad-settlement")
                continue  # R13i (review L4): the incident stops the Clerk; no further checks needed
            named = st.get("decision_record") if type(st) is dict else None
            if h is None:
                # R13g (review H1): a settlement made by a person's decision names its record;
                # the hold and the decision it names cannot be dropped from the state
                if named is not None:
                    issues.append(f"{jid}:settled-by-a-missing-decision")
                continue
            # R13g (review L1): a malformed hold or record is an incident, not a crash
            if type(h) is not dict or type(h.get("since")) is not int:
                issues.append(f"{jid}:bad-hold")
                continue
            d = h.get("decision")
            if d is None:
                if j["state"] != HELD_FOR_PERSON:
                    issues.append(f"{jid}:hold-ended-without-decision")
                continue
            if j["state"] == HELD_FOR_PERSON or not j.get("settled"):
                issues.append(f"{jid}:decided-but-not-settled")
            if type(d) is not dict or any(k not in d for k in self._RECORD_FIELDS) \
                    or type(d["signed_at"]) is not int or type(d.get("recorded_at")) is not int \
                    or not h["since"] <= d["signed_at"] <= d["recorded_at"]:
                issues.append(f"{jid}:bad-record")
                continue
            if type(d["record_id"]) is not str or not d["record_id"].strip():
                issues.append(f"{jid}:bad-record")
                continue
            if named != d["record_id"]:
                issues.append(f"{jid}:settlement-names-another-record")
            if d["record_id"] in expect:
                issues.append(f"{jid}:record-id-twice")
            expect[d["record_id"]] = {"job_id": jid, "hold_since": h["since"]}
        if expect != self.s["person_records"]:
            issues.append("record-index-mismatch")
        return issues

    def decision_bytes(self, job_id: str, decision: str, record_id: str, signer: str,
                       signed_at: int) -> bytes:
        """The bytes a decider signs for the job's CURRENT hold (to be signed off the Clerk)."""
        j = self._job(job_id)
        if j["state"] != HELD_FOR_PERSON:
            raise ClerkError("job not held for a person")
        return self._person_payload(job_id, j, {"decision": decision, "record_id": record_id,
                                                "signer": signer, "signed_at": signed_at})

    def record_person_decision(self, job_id: str, record: dict, now: int | None = None) -> dict:
        """The only way out of HELD_FOR_PERSON: a SIGNED decision record of a person
        (#11136/#11204).

        record = {"record_id", "decision", "signer", "signed_at", "signature" (hex)}.
        The signed bytes are person_decision_payload(...) for THIS job and THIS hold.
        The Clerk verifies, it holds no key: the signer must be one of the configured
        decider addresses and the injected verifier must accept the sr25519 signature
        (#10833 J13).  signed_at lies between the hold's start and now.  A record id is
        used once, for one job and one hold.  Anything else is refused and nothing
        changes.  The one decision the Clerk carries out is "verdict_stands": the
        disputed part is then settled in ONE STEP on the verdict as written.  The record
        is kept on the job; a replay must bring the same record and is verified again.
        """
        j0 = self._job(job_id)
        if type(record) is not dict or any(k not in record for k in self._RECORD_FIELDS):
            raise ClerkError("a person's decision is a signed record: "
                             + ", ".join(self._RECORD_FIELDS))
        rec = {k: record[k] for k in self._RECORD_FIELDS}
        if any(type(rec[k]) is not str or not rec[k].strip()
               for k in ("record_id", "decision", "signer", "signature")) \
                or type(rec["signed_at"]) is not int:
            raise ClerkError("bad decision record")
        used = self.s["person_records"].get(rec["record_id"])
        if j0["state"] != HELD_FOR_PERSON:
            d = (j0.get("held_for_person") or {}).get("decision")
            if j0["settled"] and d is not None:
                if {k: d.get(k) for k in self._RECORD_FIELDS} != rec:
                    raise ClerkError("job already decided by another record")
                if not self._verify_record(job_id, j0, d, stored=True):
                    raise ClerkIncident("incident: the stored decision record fails verification")
                return dict(copy.deepcopy(j0["settlement"]), replay=True)
            raise ClerkError("job not held for a person")
        if used is not None:
            raise ClerkError("decision record id already used: refused")
        if rec["decision"] not in PERSON_DECISIONS:
            raise ClerkError("unknown decision: the Clerk carries out 'verdict_stands' only")
        if self.decision_verifier is None or not self.deciders:
            raise ClerkError("no decision verifier or decider list configured: refused")
        if rec["signer"] not in self.deciders:
            raise ClerkError("the signer is not a configured decider")
        now = self._clock_now(now)
        since = j0["held_for_person"]["since"]
        if type(now) is not int or now < since:
            raise ClerkError("a person's decision dated before the hold is refused")
        if now < max(j0.get("write_hw", 0), j0.get("commit_hw", 0)):
            raise ClerkError("write time before the job's last write: refused")
        if rec["signed_at"] < since or rec["signed_at"] > now:
            raise ClerkError("a decision signed before the hold or after its recording is refused")
        if not self._verify_record(job_id, j0, rec):
            raise ClerkError("the decision record does not verify for this job and this hold")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        j["held_for_person"]["held_credit"] = j["held_c"]  # the figure signed over, kept
        j["held_for_person"]["held_backing"] = j["held_b"]  # R13f: bound by the job digest
        j["held_for_person"]["decision"] = dict(rec, recorded_at=now)
        j["write_hw"] = max(j.get("write_hw", 0), now)
        s["person_records"][rec["record_id"]] = {"job_id": job_id, "hold_since": since}
        st = self._settle_disputed(s, j, now)
        st["person_decision"] = rec["decision"]
        st["decision_record"] = rec["record_id"]
        self.s = s
        return dict(copy.deepcopy(st), replay=False)

    # ------------------------------------------------------------------- appeal
    def file_appeal(self, job_id: str, party: str, request: int, now: int, deadline: int) -> dict:
        """One appeal per job, by the payer or the Supplier, within 72 h of the verdict.

        A request equal to the verdict's share, or on the wrong side of it, is refused
        at filing: before any lock, before any judge draw, and the one appeal is not
        used (the ledger is left exactly as it was).  A Supplier's request must be
        above the verdict's share, a payer's below it.
        deadline: the end of the time the published dispute procedure sets.
        """
        j0 = self._job(job_id)
        v = j0["verdict"]
        if v is None:
            raise ClerkError("a timeout or an unjudged refusal cannot be appealed")
        if party not in ("payer", "supplier"):
            raise ClerkError("only the payer or the Supplier of the job may appeal")
        if type(request) is not int or request not in SHARES:
            raise ClerkError("an appeal request is 0, 25, 50, 75 or 100")
        if (party == "supplier" and request <= v["share"]) or \
                (party == "payer" and request >= v["share"]):
            raise ClerkError("appeal refused at filing: the request is not strictly on the "
                             "appellant's side of the verdict's share")
        if j0["appeal"] is not None:
            raise ClerkError("one appeal per job in all")
        now = self._moving_now(j0, now)
        if self._hold_if_late(job_id, now):
            raise ClerkError("job now held for a person (missing notice past the cutoff): "
                             "no appeal is opened by the Clerk")
        if j0["state"] == HELD_FOR_PERSON:
            raise ClerkError("job held for a person to decide: no appeal is opened by the Clerk")
        if j0["state"] != "VERDICT":
            raise ClerkError("the disputed part is already settled")
        base = self._appeal_base(v)
        if base is None:
            raise ClerkError("recovered verdict: the appeal window starts when both parties "
                             "have been notified after the restart")
        # an owner ruling O-G1a: "an appeal filed at EXACTLY the 72-hour mark is LATE (deadline
        # instant itself is out of time)".  In time: base <= now < base + 72 h.
        if type(now) is not int or now < base or now >= base + APPEAL_WINDOW:
            raise ClerkError("outside the 72 hours of the appeal window")
        if type(deadline) is not int or deadline <= now:
            raise ClerkError("bad appeal deadline")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        free = fb = on_job = 0
        if party == "payer":
            amount = self.dispute_fee(j["value"])
            acc = s["accounts"].setdefault(j["payer"], {"c": 0, "b": 0})
            free = min(amount, acc["c"])
            fb = self._take(acc, free) if free else 0
            # never the same service credit twice: only what the dispute-fee lock does not hold
            on_job = min(amount - free, j["held_c"] - j["lock_job"])
        else:
            # the Supplier locks nothing at filing; owed only if the appeal is lost
            amount = self.dispute_fee(j["lead_value"])
        j["appeal"] = {"party": party, "request": request, "filed_at": now, "deadline": deadline,
                       "amount": amount, "lock_free": free, "lock_backing": fb, "lock_job": on_job,
                       "panel": [], "redraw_used": False, "state": "OPEN", "share": None,
                       "median_mark": None, "votes": [], "upholding": None}
        j["state"] = "APPEAL"
        self.s = s
        return {"amount": amount, "lock_free": free, "lock_job": on_job,
                "uncovered": amount - free - on_job if party == "payer" else 0,
                "deadline": deadline, "replay": False}

    @staticmethod
    def _check_panel(judges: list) -> list:
        out = [{"judge": str(x["judge"]), "family": str(x["family"])} for x in judges]
        if len(out) != APPEAL_JUDGES:
            raise ClerkError("an appeal panel is 5 judges")
        if len({x["judge"] for x in out}) != APPEAL_JUDGES or \
                len({x["family"] for x in out}) != APPEAL_JUDGES:
            raise ClerkError("5 different judges from 5 different model families")
        return out

    def _open_appeal(self, job_id: str, now: int) -> dict:
        j0 = self._job(job_id)
        a = j0["appeal"]
        if j0["state"] != "APPEAL" or a is None or a["state"] != "OPEN":
            raise ClerkError("no open appeal on this job")
        if type(now) is not int or now < a["filed_at"]:
            raise ClerkError("bad time")
        return a

    def seat_appeal_panel(self, job_id: str, judges: list, now: int) -> dict:
        """Record the drawn panel (the draw itself is public randomness, not the Clerk's)."""
        a0 = self._open_appeal(job_id, now)
        if a0["panel"]:
            raise ClerkError("panel already seated: use the one replacement draw")
        if now > a0["deadline"]:
            raise ClerkError("after the deadline")
        panel = self._check_panel(judges)
        s = copy.deepcopy(self.s)
        s["jobs"][job_id]["appeal"]["panel"] = panel
        self.s = s
        return {"panel": copy.deepcopy(panel)}

    def redraw_appeal_panel(self, job_id: str, replaced: list, new_judges: list, now: int) -> dict:
        """The ONE replacement draw: replaced seats leave, the new ones sit; never a second."""
        a0 = self._open_appeal(job_id, now)
        if not a0["panel"]:
            raise ClerkError("no panel seated")
        if a0["redraw_used"]:
            raise ClerkError("one replacement draw only")
        if now > a0["deadline"]:
            raise ClerkError("after the deadline")
        old = {x["judge"] for x in a0["panel"]}
        out = {str(x) for x in replaced}
        if not out or not out <= old or len(out) != len(new_judges):
            raise ClerkError("bad replacement")
        if any(str(x["judge"]) in old for x in new_judges):
            raise ClerkError("a replacement is a newly drawn judge")
        panel = self._check_panel([x for x in a0["panel"] if x["judge"] not in out] + list(new_judges))
        s = copy.deepcopy(self.s)
        a = s["jobs"][job_id]["appeal"]
        a["panel"] = panel; a["redraw_used"] = True
        self.s = s
        return {"panel": copy.deepcopy(panel)}

    def decide_appeal(self, job_id: str, votes: list, now: int, dated: int | None = None) -> dict:
        """Count the appeal and settle the disputed part in ONE STEP.

        votes: [{"judge", "share", "at", "mark", "mark_at"}]; "at" and "mark_at" are
        the Clerk's receipt times.  A vote is valid only if it comes from a seated
        judge, is one of the five shares, lies between the verdict's share and the
        request (both included) and was received by the deadline; one vote per judge.
        Fewer than 5 valid votes after the deadline, or a moved median without 5
        valid marks (one per counted judge, by the deadline): no decision in time,
        the appeal lock is returned and the verdict stands.  No partial median.
        The share is the median of the 5; the appeal is upheld only if that median
        has moved from the verdict's share (which takes at least 3 of the 5).
        dated: the Date line of the decision record (default: now, the Clerk's
        receipt).  It is never after the receipt; it says which record stood at the
        end of day 7 for a credit that is counted on a stand-in (enter_score).
        """
        j0 = self._job(job_id)
        if j0["settled"] and j0["appeal"] is not None:
            return dict(copy.deepcopy(j0["settlement"]), replay=True)
        a0 = self._open_appeal(job_id, now)
        if dated is None:
            dated = now
        if type(dated) is not int or dated < a0["filed_at"] or dated > now:
            raise ClerkError("bad date of the decision: between the filing and its receipt")
        v = j0["verdict"]
        lo, hi = sorted((v["share"], a0["request"]))
        seats = {x["judge"] for x in a0["panel"]}
        valid: dict = {}
        for vt in votes:
            jd, sh, at = str(vt.get("judge")), vt.get("share"), vt.get("at")
            if jd not in seats or jd in valid:
                continue
            if type(sh) is not int or sh not in SHARES or not lo <= sh <= hi:
                continue
            if type(at) is not int or at > a0["deadline"] or at < a0["filed_at"]:
                continue
            mark, mark_at = vt.get("mark"), vt.get("mark_at", at)
            mark_ok = (type(mark) is int and 0 <= mark <= 100 and type(mark_at) is int
                       and a0["filed_at"] <= mark_at <= a0["deadline"])
            valid[jd] = {"judge": jd, "share": sh, "at": at, "mark": mark if mark_ok else None}
        counted = [valid[k] for k in sorted(valid)]
        outcome, share, median_mark, upholding = "NO_DECISION", None, None, None
        if len(counted) == APPEAL_JUDGES:
            shares = sorted(x["share"] for x in counted)
            median = shares[APPEAL_JUDGES // 2]
            upholding = sum(1 for x in shares if x != v["share"])
            if median == v["share"]:
                outcome = "LOST"  # a decision came and fewer than 3 of the 5 uphold it
            elif all(x["mark"] is not None for x in counted):
                # the median moved: it lies between the verdict's share and the request,
                # so it moved only towards the request, never away from it or beyond it
                if upholding < APPEAL_UPHOLD_MIN or not lo <= median <= hi:
                    raise ClerkError("appeal count is inconsistent")
                outcome, share = "UPHELD", median
                median_mark = sorted(x["mark"] for x in counted)[APPEAL_JUDGES // 2]
            elif now <= a0["deadline"]:
                raise ClerkError("not decided yet: a moved median needs 5 valid marks")
        elif now <= a0["deadline"]:
            raise ClerkError("not decided yet: fewer than 5 valid votes")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        a = j["appeal"]
        a.update({"state": outcome, "share": share, "median_mark": median_mark,
                  "votes": counted, "upholding": upholding, "ended_at": now,
                  "dated": dated})
        st = self._settle_disputed(s, j, now)
        self.s = s
        return dict(copy.deepcopy(st), replay=False)

    def close_dispute(self, job_id: str, now: int) -> dict:
        """No appeal in the 72 h of the appeal window: settle the disputed part in ONE STEP.

        The window runs from the verdict or, for a recovered verdict, from the moment
        both parties were notified after the restart; until then nothing is settled.
        """
        j0 = self._job(job_id)
        if j0["settled"]:
            return dict(copy.deepcopy(j0["settlement"]), replay=True)
        if j0["state"] == "APPEAL":
            raise ClerkError("an appeal is open: it ends by a decision or by the end of its time")
        now = self._moving_now(j0, now)
        if self._hold_if_late(job_id, now):
            raise ClerkError("job now held for a person (missing notice past the cutoff): "
                             "no refund, no settlement")
        if j0["state"] == HELD_FOR_PERSON:
            # an owner ruling O-G1b: no refund and no settlement of the held part at any clock's end
            raise ClerkError("job held for a person to decide: no refund, no settlement")
        if j0["state"] != "VERDICT":
            raise ClerkError("no verdict waiting on this job")
        base = self._appeal_base(j0["verdict"])
        if base is None:
            raise ClerkError("recovered verdict: both parties are not yet notified; "
                             "the disputed part stays held")
        # the window is closed from the 72-hour mark itself (an owner ruling O-G1a: an appeal at
        # that instant is already late), so the disputed part may be settled from it
        if type(now) is not int or now < base + APPEAL_WINDOW:
            raise ClerkError("the 72 hours of the appeal window have not passed")
        s = copy.deepcopy(self.s)
        st = self._settle_disputed(s, s["jobs"][job_id], now)
        self.s = s
        return dict(copy.deepcopy(st), replay=False)

    def _settle_disputed(self, s: dict, j: dict, now: int) -> dict:
        """ONE STEP: ledger settlement of the disputed part, refund, dispute fee, every lock.

        To settle is to mark the ledger: no credit is entered or paid here.  The
        share is recorded as voted; only what is used has the accepted part as its
        minimum.  The fee is counted on the share the panel itself set, against the
        shares the two parties stated in the dispute; the appeal request is not counted.
        """
        v, a = j["verdict"], j["appeal"]
        lead, accepted, payer = j["lead_value"], j["accepted"], j["payer"]
        share, _ = self._panel(j)
        share_amt = _floor_mul(lead, share, 100)
        used2 = max(0, share_amt - accepted)  # what the final verdict releases beyond the accepted part
        hc, hb = j["held_c"], j["held_b"]
        db = _floor_mul(hb, used2, hc) if hc else 0
        self._new_part(j, "disputed", used2, db, now)
        refund_c, refund_b = hc - used2, hb - db
        cancelled = open_fee = withheld = 0

        def lose_lock(amount: int, free: int, free_b: int) -> None:
            # a lost lock: the locked free credit is cancelled; the rest is cancelled out of
            # what returns to the payer, as far as that reaches; what is left is an open fee
            nonlocal refund_c, refund_b, cancelled, open_fee
            self._cancel(s, free, free_b)
            rest = amount - free
            take = min(rest, refund_c)
            tb = _floor_mul(refund_b, take, refund_c) if refund_c else 0
            refund_c -= take; refund_b -= tb
            self._cancel(s, take, tb)
            cancelled += free + take; open_fee += rest - take

        d_payer = abs(accepted * 100 - share * lead)
        d_supplier = abs(v["supplier_stated"] * lead - share * lead)
        if d_payer > d_supplier:
            loser = "payer"
            lose_lock(j["lock"], j["lock_free"], j["lock_backing"])  # dispute fee first
        else:
            loser = "supplier" if d_supplier > d_payer else "none"  # equal distance: neither pays
            self._add_credit(s, payer, j["lock_free"], j["lock_backing"])
            if loser == "supplier":
                withheld += self.dispute_fee(lead)
        if a is not None:
            if a["state"] == "LOST" and a["party"] == "payer":
                lose_lock(a["amount"], a["lock_free"], a["lock_backing"])  # appeal lock second
            elif a["state"] == "LOST":
                withheld += a["amount"]
            else:  # upheld, or no decision in time: returned whole, nothing withheld
                self._add_credit(s, payer, a["lock_free"], a["lock_backing"])
        self._add_credit(s, payer, refund_c, refund_b, clear_fee=True)
        if open_fee:
            s["open_fees"][payer] = s["open_fees"].get(payer, 0) + open_fee
        j["held_c"] = 0; j["held_b"] = 0
        j["settlement"] = {
            "job_id": j["intent"]["job_id"], "outcome": "verdict", "accepted_part": accepted,
            "panel_share": share, "verdict_share": v["share"],
            "used_part": max(accepted, share_amt), "paid_value": max(accepted, share_amt),
            "disputed_paid": used2, "paid_backing": j["parts"]["accepted"]["backing"] + db,
            "refund_credit": refund_c, "loser": loser, "lock_cancelled": cancelled,
            "open_fee": open_fee, "supplier_withheld": withheld,
            "appeal": a["state"] if a is not None else None,
            "fee_used": j["fee"], "fee_adds_to_I": 0, "settled_at": now}
        j["settled"] = True; j["state"] = "SETTLED"
        return j["settlement"]

    # --------------------------------------------------------------- co-results
    def settle_co_result(self, job_id: str, index: int, now: int, mark: int | None = None,
                         mark_at: int | None = None, policy_alpha: int = 0) -> dict:
        """One co-result of a seeded job, once, on its own part and its own mark.

        Paid only if its own mark is above 50 and its credit, clamped under the cap of
        its own backing and rounded down, is above 0: the Desk's service credit for
        the part is then used up.  Otherwise the part returns to the Desk and creates
        no credit.  The mark is waited for at most 168 h: from the filing of a judged
        refusal, or from a plain acceptance.  A mark received later changes nothing.
        It does not wait for an appeal of the lead's verdict, but it does wait while the
        job is HELD for a person (an owner ruling) and resumes after the decision.
        """
        j0 = self._job(job_id)
        if type(index) is not int or not 0 <= index < len(j0["co"]):
            raise ClerkError("unknown co-result")
        if j0["co"][index]["state"] != "HELD":
            return dict(copy.deepcopy(j0["co"][index]), replay=True)
        now = self._moving_now(j0, now)
        if self._hold_if_late(job_id, now):
            raise ClerkError("job now held for a person (missing notice past the cutoff): "
                             "no co-result is settled")
        j0 = self._job(job_id)
        if j0["state"] == HELD_FOR_PERSON:
            # an owner ruling: the whole job freezes while held, co-results included:
            # no payout, no refund, no co-result settled until a person decides
            raise ClerkError("job held for a person to decide: no co-result is settled")
        if j0["verdict"] is not None:
            anchor = j0["filed_at"]
        elif j0["accepted_at"] is not None:
            anchor = j0["accepted_at"]
        else:
            raise ClerkError("a co-result waits for an acceptance or a judged refusal")
        cutoff = anchor + MARK_WAIT
        if type(now) is not int or now < anchor:
            raise ClerkError("bad time")
        if mark is None:
            if now <= cutoff:
                raise ClerkError("the co-result's mark is still inside its 7 days")
        else:
            if type(mark) is not int or not 0 <= mark <= 100:
                raise ClerkError("bad mark")
            if type(mark_at) is not int or mark_at > cutoff or mark_at > now:
                raise ClerkError("a mark received after its 168 h changes nothing")
        s = copy.deepcopy(self.s)
        j = s["jobs"][job_id]
        c = j["co"][index]
        cap = _floor_mul(c["backing"], BURN_CAP_NUM, BURN_CAP_DEN)
        gross = min(max(0, int(policy_alpha)), cap) if mark is not None and mark > PASS_MARK else 0
        if gross > 0:
            p = self._new_part(j, f"co{index + 1}", c["value"], c["backing"], now)
            treasury = _floor_mul(gross, TREASURY_NUM, TREASURY_DEN)
            s["treasury_alpha"] += treasury
            p.update({"gross_alpha": gross, "treasury_alpha": treasury,
                      "supplier_alpha": gross - treasury, "basis": "mark", "entered_at": now,
                      "hold_closes": now + HOLD,
                      "slices": [{"slice": "co", "value": c["value"], "backing": c["backing"],
                                  "cap": cap, "gross_alpha": gross}]})
            c["state"] = "USED"
        else:
            self._add_credit(s, j["payer"], c["value"], c["backing"], clear_fee=True)
            c["state"] = "RETURNED"
        c.update({"mark": mark, "decided_at": now, "gross_alpha": gross})
        self.s = s
        return dict(copy.deepcopy(c), replay=False)


def _moving(fn: Any) -> Any:
    """R13g (review M1): after a moving path returns, with a clock set, the job's commit_hw
    is advanced to the clock time the path ran at (a new state object).  Without a clock
    the caller's time is evidence time (a co-result mark may predate the lead's score
    entry), so nothing is advanced; commit_hw is checked in every case.
    Any call that returns normally after taking its time advances commit_hw, also one
    that only put the job on hold or was a replay (review L2): the clock was read then.
    R13h (review L4): job_id may be given by position or by keyword."""
    @functools.wraps(fn)
    def run(self: Any, *a: Any, **k: Any) -> Any:
        job_id = a[0] if a else k.get("job_id")
        outer, self._moving_t = getattr(self, "_moving_t", None), None
        try:
            r = fn(self, *a, **k)
            t = self._moving_t
            j = self.s["jobs"].get(job_id)
            if t is not None and self.clock is not None and j is not None \
                    and j.get("commit_hw", 0) < t:
                s = copy.deepcopy(self.s)
                s["jobs"][job_id]["commit_hw"] = t
                self.s = s
            return r
        finally:
            self._moving_t = outer
    return run


for _name in ("enter_score", "release_payout", "file_appeal", "close_dispute",
              "settle_co_result"):
    setattr(GammaClerk, _name, _moving(getattr(GammaClerk, _name)))

# R13f (audit H3, review): every ledger writer holds the one write lock for its whole call.
# rebuild() is not wrapped: it replays outside the lock and publishes under it.
for _name in ("add_publisher", "sync", "checkpoint", "release_quarantine", "reserve",
              "run_queue", "settle", "enter_score", "release_payout", "open_dispute",
              "timeout_dispute", "record_verdict", "notify_verdict", "sweep_notice_holds",
              "hold_if_notice_late", "record_person_decision", "file_appeal",
              "seat_appeal_panel", "redraw_appeal_panel", "decide_appeal", "close_dispute",
              "settle_co_result"):
    setattr(GammaClerk, _name, _writer(getattr(GammaClerk, _name)))
del _name
