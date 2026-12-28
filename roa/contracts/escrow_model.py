"""A Python model of contracts/escrow/src/RoaEscrow.sol (v3.1: document 17 section 4.3;
document 34 Part C is out of date until its companion edit). The parity tests (tests/test_v31_contract_escrow.py) check that the two
agree on every number, error name and rule; the Foundry tests run the contract itself.

What the contract does, said plainly (doc 17 s4.3):

    fund        an invited payer (any payer once the pauser has opened the contract to all) funds a
                job under its own reference and names the drawn Supplier. The job id is
                keccak256(abi.encode(payer, ref)), so no one else can take or block it. The value
                must be a whole rao (10^9 wei) of at least MIN_CONTRACT_CALL_VALUE (500 rao = 5e11
                wei, the Bittensor EVM contract-target call floor) and must fit under the ceiling on
                everything held for running jobs (max_held: values, deposits and bonds; an admission
                check made at funding, so a deposit or a bond posted later may take held above it);
                the deadline lies at least MIN_DELIVERY (24 hours) and at most MAX_DELIVERY (90 days)
                ahead; neither party may be a role key, the current Treasury, a proposed one until
                its apply window ends, or the contract itself. Each party's count of open jobs
                (open_jobs) goes up by one until the job is Settled or Refunded. The fee rate, the
                deposit due (0 or >= MIN_CONTRACT_CALL_VALUE), the dispute fee (>=
                MIN_CONTRACT_CALL_VALUE) and the Treasury address are fixed for the job now: a later
                change never applies to it.
    deposit     above the deposit threshold the Supplier adds a delivery deposit of 2% of V,
                rounded down to a whole rao (which must clear MIN_CONTRACT_CALL_VALUE), by the
                deadline and before it may deliver (CN-JB15).
    deliver     the Supplier posts a non-zero delivery hash by the deadline.
    the payer accepts, or rejects with its stated share (0/25/50/75%)
                and a bond equal to the dispute fee (5% of V rounded down to a whole rao, at
                least the minimum, which is a whole rao in [MIN_CONTRACT_CALL_VALUE,
                MAX_MIN_DISPUTE_FEE]); silence is acceptance.
    dispute     the Supplier may state its share (25-100%) within 48 hours (default 100%). The
                dispute key (held by the dispute key holder) signs ONE released share (0/25/50/75/100%)
                as an EIP-712 typed message that anyone may submit (the holder never sends a
                transaction and holds no TAO); it applies once (the job leaves Disputed; a job id is
                never reused), before its deadline, within 7 days, and only after the Supplier has answered or its answer window
                has closed; the verdict states whether the key saw an answer (answered_seen) and is
                refused (AnswerChanged) if that is no longer true. The key cannot move money or
                choose a recipient; anyone may call the timeouts and settle, whose outcome is fixed;
                the key may never be a job party. The first valid verdict submitted is final (the
                holder never signs two shares for one job). The dispute key is an account
                without code: the constructor refuses one that holds code (DisputeKeyNotEoa; the
                model is told which addresses hold code with has_code). The signed message also
                names the job's payer, Supplier and value, so the holder's device shows who
                and how much; resolve takes them from the job, never from the caller (a job id never
                funded reads as zero terms).
    settle      one call: the Supplier gets the released part less the Treasury fee plus its
                deposit; the fee goes to the Treasury address recorded for the job; the payer gets
                the rest. After a verdict the dispute fee is paid by the loser (equal distance = split
                in half); a losing Supplier pays it only out of what the job pays it.
    timeouts    no delivery by the deadline = the payer takes V and the Supplier's deposit
                (no-show). No verdict within 7 days of the rejection = anyone closes the dispute:
                the smaller of the two stated shares (no answer = 100) is released like a settlement
                with the Treasury fee, the bond goes back whole, no dispute fee (DisputeExpired: not
                a verdict). Every job records how its outcome was fixed (closed_by: Accepted, Silence,
                Verdict, Expiry, NoShow; Open until then), as the contract's Close enum.
    governance  the holder of the Treasury key (CN-TR4) may propose a new Treasury address (never
                the current one, never a payer or Supplier of an open job: RoleAsParty, checked again
                when it is applied), a new fee rate (5-15%, at most 2.5 points, never the current rate,
                at most once every 90 days) and three amounts in wei (deposit threshold, minimum
                dispute fee, max_held). Each proposal applies from its eta (14 days of notice; for
                the fee, the later of that and the end of the 90 days since the last change) to its
                eta + APPLY_WINDOW (7 days); after that it has lapsed. A new proposal replaces the
                pending one; the same key may withdraw a pending proposal, which never moves the fee
                period. The pauser stops NEW jobs and keeps the invited-payer list until it opens the
                contract to all, once and for good. The three keys and the Treasury are four
                different addresses. No owner, no admin, no upgrade; the 15% ceiling and the bound
                on the minimum dispute fee are constants.

All money leaves by pull payment (credits, withdraw); withdraw sends whole rao only and the
sub-rao rest of a credit stays credited (and counted in owed).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

BP = 10_000
HARD_MAX_FEE_BP = 1_500  # the Constitution's ceiling (CN-TX1): never above 15%
MIN_FEE_BP = 500  # the Constitution's floor: 5%
MAX_FEE_STEP_BP = 250  # at most 2.5 points per change...
FEE_STEP_PERIOD = 90 * 86_400  # ...and at most one change a quarter
NOTICE = 14 * 86_400  # every governance change waits 14 days on chain...
APPLY_WINDOW = 7 * 86_400  # ...and lapses 7 days after it becomes applicable
REVIEW = 72 * 3_600  # the payer's review window
ANSWER = 48 * 3_600  # the Supplier's answer window in a dispute
DISPUTE = 7 * 86_400  # a dispute is resolved within 7 days
MIN_DELIVERY = 24 * 3_600  # a delivery deadline lies at least 24 hours ahead...
MAX_DELIVERY = 90 * 86_400  # ...and at most 90 days ahead
DEPOSIT_BP = 200  # the delivery deposit: 2% of V, above the threshold
DISPUTE_FEE_BP = 500  # the dispute fee: 5% of V, at least the minimum
MAX_MIN_DISPUTE_FEE = 10**18  # the minimum dispute fee is at most 1 TAO (a constant)
RAO = 1_000_000_000  # TAO moves in whole rao (10^9 wei) on the Bittensor EVM
MIN_CONTRACT_CALL_VALUE = 500_000_000_000  # 500 rao: Bittensor EVM contract-target value floor
SHARES = (0, 25, 50, 75, 100)
PAYER_SHARES = (0, 25, 50, 75)
SUPPLIER_SHARES = (25, 50, 75, 100)
ZERO = "0x" + "00" * 20
ZERO_HASH = "0x" + "00" * 32
ESCROW = "0x" + "e5" * 20  # the model's own address (address(this))
CHAIN_ID = 31_337  # the model's default chain id (a local Foundry or anvil chain)
# EIP-712: the dispute key signs its verdict as typed data and anyone submits it
# the payer, the Supplier and the value are part of the signed message
VERDICT_TYPE = ("Verdict(bytes32 jobId,address payer,address supplier,uint256 value,uint8 share,bool answeredSeen,"
                "uint256 deadline)")
DOMAIN_TYPE = "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
DOMAIN_NAME = "RoaEscrow"
DOMAIN_VERSION = "1"
# secp256k1, for the model's ecrecover
SECP_P = 2**256 - 2**32 - 977
SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
SECP_G = (
    0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
    0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8,
)
HALF_N = SECP_N // 2  # an s above it is the malleable twin of a valid signature: refused

NONE, FUNDED, DELIVERED, DISPUTED, RESOLVED, SETTLED, REFUNDED = range(7)
LIVE = (FUNDED, DELIVERED, DISPUTED, RESOLVED)
OPEN, ACCEPTED, SILENCE, VERDICT, EXPIRY, NO_SHOW = range(6)  # the contract's enum Close
CLOSE = ("Open", "Accepted", "Silence", "Verdict", "Expiry", "NoShow")

FUNCTIONS = (
    "jobIdOf", "fund", "postDeposit", "deliver", "accept", "reject", "answer", "resolve", "settle", "refundNoShow",
    "expireDispute", "withdraw", "pause", "unpause", "setInvited", "openToAllPayers", "proposeTreasury", "cancelTreasury", "applyTreasury",
    "proposeFee", "cancelFee", "applyFee", "proposeAmounts", "cancelAmounts", "applyAmounts", "getJob", "solvent",
    "domainSeparator", "verdictDigest",
)  # fmt: skip
ERRORS = (
    "ZeroAddress", "SameAddress", "RoleAsParty", "BadFee", "BadAmount", "NotWholeRao", "NotPauser", "NotTreasuryKey",
    "NotDisputeKey", "Paused", "NotInvited", "OverCap", "JobExists", "NoValue", "BadDeadline", "BadState", "NotPayer", "NotSupplier",
    "NoDepositDue", "DepositMissing", "ZeroHash", "WrongValue", "TooLate", "NotYet", "AnswerChanged", "BadShare",
    "AlreadySet", "NothingPending", "NothingToWithdraw", "Reentry", "SendFailed", "BadSignature", "VerdictExpired",
    "DisputeKeyNotEoa", "BelowMinCallValue",
)  # fmt: skip


class Revert(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _need(condition: bool, name: str) -> None:
    if not condition:
        raise Revert(name)


# ---------------------------------------------------------------------- keccak256 (pure Python, no deps)

_RC = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000, 0x000000000000808B,
    0x0000000080000001, 0x8000000080008081, 0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
    0x0000000080008009, 0x000000008000000A, 0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
    0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)  # fmt: skip
_ROT = ((0, 36, 3, 41, 18), (1, 44, 10, 45, 2), (62, 6, 43, 15, 61), (28, 55, 25, 21, 56), (27, 20, 39, 8, 14))
_MASK = (1 << 64) - 1


def _rol(value: int, shift: int) -> int:
    shift %= 64
    return ((value << shift) | (value >> (64 - shift))) & _MASK if shift else value


def _keccak_f(a: list[list[int]]) -> None:
    for rc in _RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                a[x][y] ^= d[x]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rol(a[x][y], _ROT[x][y])
        for x in range(5):
            for y in range(5):
                a[x][y] = b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y])
        a[0][0] ^= rc


def keccak256(data: bytes) -> bytes:
    """Ethereum keccak256 (the original Keccak padding 0x01, not NIST SHA3-256)."""
    rate = 136
    padded = bytearray(data) + b"\x01" + b"\x00" * ((-len(data) - 1) % rate)
    padded[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for start in range(0, len(padded), rate):
        block = padded[start : start + rate]
        for i in range(rate // 8):
            a[i % 5][i // 5] ^= int.from_bytes(block[8 * i : 8 * i + 8], "little")
        _keccak_f(a)
    return b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))


def _hex_bytes(value: str, size: int) -> bytes:
    raw = bytes.fromhex(value[2:] if value.startswith("0x") else value)
    if len(raw) != size:
        raise ValueError(f"expected {size} bytes, got {len(raw)}")
    return raw


def job_id_of(payer: str, ref: str) -> str:
    """keccak256(abi.encode(address payer, bytes32 ref)) as 0x-hex: the contract's jobIdOf."""
    encoded = b"\x00" * 12 + _hex_bytes(payer, 20) + _hex_bytes(ref, 32)
    return "0x" + keccak256(encoded).hex()


# ---------------------------------------------------------------------- secp256k1 and EIP-712 (pure Python, no deps)

def _point_add(p1: tuple[int, int] | None, p2: tuple[int, int] | None) -> tuple[int, int] | None:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    (x1, y1), (x2, y2) = p1, p2
    if x1 == x2:
        if (y1 + y2) % SECP_P == 0:
            return None
        slope = 3 * x1 * x1 * pow(2 * y1, -1, SECP_P) % SECP_P
    else:
        slope = (y2 - y1) * pow(x2 - x1, -1, SECP_P) % SECP_P
    x3 = (slope * slope - x1 - x2) % SECP_P
    return x3, (slope * (x1 - x3) - y1) % SECP_P


def point_mul(k: int, point: tuple[int, int] | None = SECP_G) -> tuple[int, int] | None:
    result: tuple[int, int] | None = None
    addend = point
    while k:
        if k & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    return result


def address_of_point(point: tuple[int, int] | None) -> str:
    assert point is not None
    x, y = point
    return "0x" + keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[12:].hex()


def address_of(private_key: int) -> str:
    """The address of a private key (tests only: the model never holds a real key)."""
    return address_of_point(point_mul(private_key))


def ecrecover(digest: bytes, v: int, r: int, s: int) -> str:
    """The EVM's ecrecover: the signer's address, or ZERO when the signature recovers none. Like the
    precompile it accepts an s in the upper half; the contract refuses that itself (HALF_N)."""
    if v not in (27, 28) or not (0 < r < SECP_N and 0 < s < SECP_N):
        return ZERO
    y_squared = (pow(r, 3, SECP_P) + 7) % SECP_P
    y = pow(y_squared, (SECP_P + 1) // 4, SECP_P)
    if y * y % SECP_P != y_squared:
        return ZERO
    if y % 2 != v - 27:
        y = SECP_P - y
    z = int.from_bytes(digest, "big")
    r_inv = pow(r, -1, SECP_N)
    q = _point_add(point_mul(-z * r_inv % SECP_N), point_mul(s * r_inv % SECP_N, (r, y)))
    return ZERO if q is None else address_of_point(q)


def _word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def domain_separator(chain_id: int, verifying_contract: str) -> bytes:
    """keccak256(abi.encode(DOMAIN_TYPEHASH, keccak256(name), keccak256(version), chainId, contract))."""
    return keccak256(keccak256(DOMAIN_TYPE.encode()) + keccak256(DOMAIN_NAME.encode()) + keccak256(DOMAIN_VERSION.encode())
                     + _word(chain_id) + b"\x00" * 12 + _hex_bytes(verifying_contract, 20))  # fmt: skip


def verdict_digest(job_id: str, payer: str, supplier: str, value: int, share: int, answered_seen: bool, deadline: int,
                   chain_id: int, verifying_contract: str) -> bytes:  # fmt: skip
    """The EIP-712 digest the dispute key signs: the contract's verdictDigest (the job's payer,
    Supplier and value are part of the signed message; each address is one 32-byte word)."""
    struct_hash = keccak256(keccak256(VERDICT_TYPE.encode()) + _hex_bytes(job_id, 32) + b"\x00" * 12 + _hex_bytes(payer, 20)
                            + b"\x00" * 12 + _hex_bytes(supplier, 20) + _word(value) + _word(share)
                            + _word(int(answered_seen)) + _word(deadline))  # fmt: skip
    return keccak256(b"\x19\x01" + domain_separator(chain_id, verifying_contract) + struct_hash)


def whole_rao(amount: int) -> int:
    return amount - amount % RAO


def _norm(address: str) -> str:
    return address.lower()


@dataclass
class Job:
    payer: str
    supplier: str
    treasury: str  # the Treasury address when the job was funded: the job's fees go here
    value: int
    fee_bp: int
    deposit_due: int
    dispute_fee: int
    deliver_by: int
    deposit: int = 0
    review_ends: int = 0
    answer_by: int = 0
    dispute_ends: int = 0
    delivery_hash: str = ZERO_HASH
    payer_share: int = 0
    supplier_share: int = 100
    answered: bool = False
    bond: int = 0
    share: int = 0
    state: int = FUNDED
    closed_by: int = OPEN  # how the outcome was fixed (the contract's closedBy)


class EscrowModel:
    def __init__(self, pauser: str, treasury_key: str, dispute_key: str, treasury: str, fee_bp: int,
                 deposit_threshold: int, min_dispute_fee: int, max_held: int, now: int = 0,
                 address: str = ESCROW, chain_id: int = CHAIN_ID, has_code: Iterable[str] = ()) -> None:  # fmt: skip
        roles = tuple(map(_norm, (pauser, treasury_key, dispute_key, treasury)))
        self.address = _norm(address)
        self.chain_id = chain_id  # block.chainid: the domain is built for the chain the model runs on
        _need(all(r != ZERO for r in roles), "ZeroAddress")
        _need(len(set(roles)) == 4, "SameAddress")
        _need(self.address not in roles, "SameAddress")
        # R6: the dispute key only signs and ecrecover never returns a contract, so an address that
        # holds code at deployment is refused (the contract reads disputeKey_.code.length)
        self.has_code: set[str] = {_norm(a) for a in has_code}
        _need(roles[2] not in self.has_code, "DisputeKeyNotEoa")
        _need(MIN_FEE_BP <= fee_bp <= HARD_MAX_FEE_BP, "BadFee")
        self._check_amounts(deposit_threshold, min_dispute_fee, max_held)
        self.pauser, self.treasury_key, self.dispute_key, self.treasury = roles
        self.fee_bp = fee_bp
        self.deposit_threshold, self.min_dispute_fee, self.max_held = deposit_threshold, min_dispute_fee, max_held
        self.last_fee_change = now
        self.paused = False
        self.open_to_all = False  # closed to payers that are not invited until the pauser opens it
        self.invited: set[str] = set()
        self.pending_treasury: tuple[str, int] | None = None  # (address, eta)
        self.pending_fee: tuple[int, int] | None = None  # (fee_bp, eta)
        self.pending_amounts: tuple[int, int, int, int] | None = None  # (threshold, min fee, max_held, eta)
        self.jobs: dict[str, Job] = {}
        self.open_jobs: dict[str, int] = {}  # the contract's openJobs (zero entries are dropped)
        self.credits: dict[str, int] = {}
        self.held = 0
        self.owed = 0
        self.balance = 0

    # ------------------------------------------------------------------ jobs

    def job_id_of(self, payer: str, ref: str) -> str:
        return job_id_of(_norm(payer), ref)

    def fund(self, sender: str, ref: str, supplier: str, deliver_by: int, value: int, now: int) -> str:
        """Same check order as RoaEscrow.fund; returns the job id."""
        sender, supplier = _norm(sender), _norm(supplier)
        _need(not self.paused, "Paused")
        _need(self.open_to_all or sender in self.invited, "NotInvited")
        _need(value != 0, "NoValue")
        _need(value % RAO == 0, "NotWholeRao")
        _need(value >= MIN_CONTRACT_CALL_VALUE, "BelowMinCallValue")
        _need(self.held + value <= self.max_held, "OverCap")
        _need(supplier != ZERO, "ZeroAddress")
        _need(supplier != sender, "SameAddress")
        roles = (self.pauser, self.treasury_key, self.dispute_key, self.treasury, self.address)
        if self.pending_treasury is not None and now <= self.pending_treasury[1] + APPLY_WINDOW:
            roles += (self.pending_treasury[0],)  # a proposed Treasury, until its apply window ends
        _need(sender not in roles and supplier not in roles, "RoleAsParty")
        _need(now + MIN_DELIVERY <= deliver_by <= now + MAX_DELIVERY, "BadDeadline")
        job_id = job_id_of(sender, ref)
        _need(job_id not in self.jobs, "JobExists")
        deposit_due = 0
        if value > self.deposit_threshold:
            deposit_due = whole_rao(value * DEPOSIT_BP // BP)
            _need(deposit_due >= MIN_CONTRACT_CALL_VALUE, "BelowMinCallValue")
        dispute_fee = max(whole_rao(value * DISPUTE_FEE_BP // BP), self.min_dispute_fee)
        _need(dispute_fee >= MIN_CONTRACT_CALL_VALUE, "BelowMinCallValue")
        self.jobs[job_id] = Job(sender, supplier, self.treasury, value, self.fee_bp, deposit_due, dispute_fee, deliver_by)
        for who in (sender, supplier):
            self.open_jobs[who] = self.open_jobs.get(who, 0) + 1
        self.held += value
        self.balance += value
        return job_id

    def post_deposit(self, sender: str, job_id: str, value: int, now: int) -> None:
        job = self._job(job_id, FUNDED)
        _need(_norm(sender) == job.supplier, "NotSupplier")
        _need(now <= job.deliver_by, "TooLate")
        _need(job.deposit_due != 0, "NoDepositDue")
        _need(job.deposit == 0, "AlreadySet")
        _need(value == job.deposit_due, "WrongValue")
        _need(value >= MIN_CONTRACT_CALL_VALUE, "BelowMinCallValue")
        job.deposit = value
        self.held += value
        self.balance += value

    def deliver(self, sender: str, job_id: str, delivery_hash: str, now: int) -> None:
        job = self._job(job_id, FUNDED)
        _need(_norm(sender) == job.supplier, "NotSupplier")
        _need(now <= job.deliver_by, "TooLate")
        _need(job.deposit == job.deposit_due, "DepositMissing")
        _need(int(delivery_hash, 16) != 0, "ZeroHash")
        job.delivery_hash, job.review_ends, job.state = delivery_hash, now + REVIEW, DELIVERED

    def accept(self, sender: str, job_id: str, now: int) -> None:
        job = self._job(job_id, DELIVERED)
        _need(_norm(sender) == job.payer, "NotPayer")
        _need(now <= job.review_ends, "TooLate")
        job.share, job.closed_by, job.state = 100, ACCEPTED, RESOLVED

    def reject(self, sender: str, job_id: str, payer_share: int, value: int, now: int) -> None:
        job = self._job(job_id, DELIVERED)
        _need(_norm(sender) == job.payer, "NotPayer")
        _need(now <= job.review_ends, "TooLate")
        _need(payer_share in PAYER_SHARES, "BadShare")
        _need(value == job.dispute_fee, "WrongValue")
        _need(value >= MIN_CONTRACT_CALL_VALUE, "BelowMinCallValue")
        job.payer_share, job.bond = payer_share, value
        job.answer_by, job.dispute_ends, job.state = now + ANSWER, now + DISPUTE, DISPUTED
        self.held += value
        self.balance += value

    def answer(self, sender: str, job_id: str, supplier_share: int, now: int) -> None:
        job = self._job(job_id, DISPUTED)
        _need(_norm(sender) == job.supplier, "NotSupplier")
        _need(now <= job.answer_by, "TooLate")
        _need(not job.answered, "AlreadySet")
        _need(supplier_share in SUPPLIER_SHARES, "BadShare")
        job.supplier_share, job.answered = supplier_share, True

    def resolve(self, sender: str, job_id: str, share: int, answered_seen: bool, deadline: int, signature: bytes,
                now: int) -> None:  # fmt: skip
        """The dispute key's verdict: signed as EIP-712 typed data, submitted by anyone (sender is
        not checked: the key holder never sends). Same check order as RoaEscrow.resolve: the deadline,
        the signature's form, its signer (over the job's stored payer, Supplier and value,: never
        the caller's), then the job's state. A job id never funded reads as zero terms. One of five released shares, once, after the
        answer or its window; answered_seen is what the key saw, and an answer that landed since
        refuses the verdict."""
        _need(now <= deadline, "VerdictExpired")
        digest = self.verdict_digest(job_id, share, answered_seen, deadline)  # the terms from the job
        _need(self._signer(digest, signature) == self.dispute_key, "NotDisputeKey")
        job = self._job(job_id, DISPUTED)
        _need(now <= job.dispute_ends, "TooLate")
        _need(job.answered or now > job.answer_by, "NotYet")
        _need(job.answered == answered_seen, "AnswerChanged")
        _need(share in SHARES, "BadShare")
        job.share, job.closed_by, job.state = share, VERDICT, RESOLVED

    def settle(self, sender: str, job_id: str, now: int) -> dict[str, int]:
        job = self.jobs.get(job_id)
        state = job.state if job is not None else NONE
        by_silence = False
        if state == DELIVERED:
            assert job is not None
            _need(now > job.review_ends, "NotYet")
            job.share, job.closed_by = 100, SILENCE  # silence is acceptance
            by_silence = True
        else:
            _need(state == RESOLVED, "BadState")
        assert job is not None
        out = self._settle(job)
        out["by_silence"] = int(by_silence)
        return out

    def refund_no_show(self, sender: str, job_id: str, now: int) -> None:
        job = self._job(job_id, FUNDED)
        _need(now > job.deliver_by, "NotYet")
        job.state, job.closed_by = REFUNDED, NO_SHOW
        to_payer = job.value + job.deposit  # the deposit goes to the payer on a no-show
        self.held -= to_payer
        self._end_job(job)
        self._credit(job.payer, to_payer)

    def expire_dispute(self, sender: str, job_id: str, now: int) -> dict[str, int]:
        """No verdict within DISPUTE: the smaller stated share (an unanswered Supplier counts as 100)
        is released like a settlement with the Treasury fee; the bond goes back whole; no dispute fee.
        The contract emits DisputeExpired before Settled and records closedBy = Expiry on the job and
        in Settled: an expiry is never a verdict."""
        job = self._job(job_id, DISPUTED)
        _need(now > job.dispute_ends, "NotYet")
        job.share = min(job.payer_share, job.supplier_share)
        job.closed_by = EXPIRY
        out = self._settle(job)
        out["expired"] = 1
        return out

    def withdraw(self, sender: str, accept: bool = True, contract_floor: bool = False) -> int:
        """Sends whole rao; the sub-rao rest stays credited. accept=False = a receiver that refuses
        (the whole call reverts with SendFailed and nothing changes). contract_floor=True models a
        chain where internal value calls to a code-bearing recipient below MIN_CONTRACT_CALL_VALUE
        fail (reverting with SendFailed with credits preserved); EOA recipients are unaffected."""
        sender = _norm(sender)
        amount = whole_rao(self.credits.get(sender, 0))
        _need(amount != 0, "NothingToWithdraw")
        if contract_floor and sender in self.has_code:
            _need(amount >= MIN_CONTRACT_CALL_VALUE, "SendFailed")
        _need(accept, "SendFailed")
        self.credits[sender] -= amount
        self.owed -= amount
        self.balance -= amount
        return amount

    def force_send(self, amount: int) -> None:
        """TAO that arrives without a call (forced): a surplus owed to no one."""
        self.balance += amount

    # ------------------------------------------------------------------ governance
    # A proposal applies from its eta to eta + APPLY_WINDOW, both inclusive (TooLate after that).

    def pause(self, sender: str) -> None:
        _need(_norm(sender) == self.pauser, "NotPauser")
        self.paused = True

    def unpause(self, sender: str) -> None:
        _need(_norm(sender) == self.pauser, "NotPauser")
        self.paused = False

    def set_invited(self, sender: str, payer: str, on: bool) -> None:
        _need(_norm(sender) == self.pauser, "NotPauser")
        payer = _norm(payer)
        _need(payer != ZERO, "ZeroAddress")
        if on:
            self.invited.add(payer)
        else:
            self.invited.discard(payer)  # stops new jobs only: a funded job runs to its end

    def open_to_all_payers(self, sender: str) -> None:
        """One way: there is no way to close the contract to payers again."""
        _need(_norm(sender) == self.pauser, "NotPauser")
        _need(not self.open_to_all, "AlreadySet")
        self.open_to_all = True

    def propose_treasury(self, sender: str, new: str, now: int) -> None:
        _need(_norm(sender) == self.treasury_key, "NotTreasuryKey")
        new = _norm(new)
        _need(new != ZERO, "ZeroAddress")
        _need(new not in (self.address, self.pauser, self.treasury_key, self.dispute_key, self.treasury), "SameAddress")
        _need(self.open_jobs.get(new, 0) == 0, "RoleAsParty")  # C7: never a party of an open job (final)
        self.pending_treasury = (new, now + NOTICE)

    def cancel_treasury(self, sender: str) -> None:
        _need(_norm(sender) == self.treasury_key, "NotTreasuryKey")
        _need(self.pending_treasury is not None, "NothingPending")
        self.pending_treasury = None

    def apply_treasury(self, sender: str, now: int) -> None:
        _need(self.pending_treasury is not None, "NothingPending")
        assert self.pending_treasury is not None
        new, eta = self.pending_treasury
        _need(now >= eta, "NotYet")
        _need(now <= eta + APPLY_WINDOW, "TooLate")
        _need(self.open_jobs.get(new, 0) == 0, "RoleAsParty")  # the second check (unreachable while fund refuses it)
        self.treasury, self.pending_treasury = new, None

    def propose_fee(self, sender: str, new_bp: int, now: int) -> None:
        """The eta is the later of the end of the notice and the end of the quarter since the last
        change. The current rate (a step of 0) is refused: cancel_fee withdraws a proposal."""
        _need(_norm(sender) == self.treasury_key, "NotTreasuryKey")
        step = abs(new_bp - self.fee_bp)
        _need(MIN_FEE_BP <= new_bp <= HARD_MAX_FEE_BP and 0 < step <= MAX_FEE_STEP_BP, "BadFee")
        self.pending_fee = (new_bp, max(now + NOTICE, self.last_fee_change + FEE_STEP_PERIOD))

    def cancel_fee(self, sender: str) -> None:
        _need(_norm(sender) == self.treasury_key, "NotTreasuryKey")
        _need(self.pending_fee is not None, "NothingPending")
        self.pending_fee = None  # last_fee_change is left as it is: a withdrawal never moves the quarter

    def apply_fee(self, sender: str, now: int) -> None:
        _need(self.pending_fee is not None, "NothingPending")
        assert self.pending_fee is not None
        new_bp, eta = self.pending_fee
        _need(now >= eta and now >= self.last_fee_change + FEE_STEP_PERIOD, "NotYet")
        _need(now <= eta + APPLY_WINDOW, "TooLate")
        self.fee_bp, self.last_fee_change, self.pending_fee = new_bp, now, None

    def propose_amounts(self, sender: str, deposit_threshold: int, min_dispute_fee: int, max_held: int, now: int) -> None:
        _need(_norm(sender) == self.treasury_key, "NotTreasuryKey")
        self._check_amounts(deposit_threshold, min_dispute_fee, max_held)
        self.pending_amounts = (deposit_threshold, min_dispute_fee, max_held, now + NOTICE)

    def cancel_amounts(self, sender: str) -> None:
        _need(_norm(sender) == self.treasury_key, "NotTreasuryKey")
        _need(self.pending_amounts is not None, "NothingPending")
        self.pending_amounts = None

    def apply_amounts(self, sender: str, now: int) -> None:
        _need(self.pending_amounts is not None, "NothingPending")
        assert self.pending_amounts is not None
        threshold, min_fee, max_held, eta = self.pending_amounts
        _need(now >= eta, "NotYet")
        _need(now <= eta + APPLY_WINDOW, "TooLate")
        self._check_amounts(threshold, min_fee, max_held)
        self.deposit_threshold, self.min_dispute_fee, self.max_held = threshold, min_fee, max_held
        self.pending_amounts = None  # the pending values are cleared

    def domain_separator(self) -> bytes:
        return domain_separator(self.chain_id, self.address)

    def job_terms(self, job_id: str) -> tuple[str, str, int]:
        """(payer, Supplier, value) of a job as the contract reads them from storage; a job id
        that was never funded reads as zero terms (the zero address twice and 0)."""
        job = self.jobs.get(job_id)
        return (job.payer, job.supplier, job.value) if job is not None else (ZERO, ZERO, 0)

    def verdict_digest(self, job_id: str, share: int, answered_seen: bool, deadline: int,
                       terms: tuple[str, str, int] | None = None) -> bytes:  # fmt: skip
        """The contract's verdictDigest over the job's own terms (job_terms: as resolve builds it, and as
        the signing tool builds it from getJob). terms=(payer, supplier, value) replaces them (tests: a
        holder shown another job)."""
        payer, supplier, value = self.job_terms(job_id) if terms is None else terms
        return verdict_digest(job_id, _norm(payer), _norm(supplier), value, share, answered_seen, deadline, self.chain_id,
                              self.address)  # fmt: skip

    @staticmethod
    def _signer(digest: bytes, signature: bytes) -> str:
        """The contract's _signer: 65 bytes r || s || v, s in the lower half, v 27 or 28, an address."""
        _need(len(signature) == 65, "BadSignature")
        r, s, v = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:64], "big"), signature[64]
        _need(s <= HALF_N, "BadSignature")
        _need(v in (27, 28), "BadSignature")
        signer = ecrecover(digest, v, r, s)
        _need(signer != ZERO, "BadSignature")
        return signer

    # ------------------------------------------------------------------ checks

    def get_job(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def solvent(self) -> bool:
        """As the contract: balance >= held + owed (forced TAO may make the balance larger)."""
        return self.balance >= self.held + self.owed

    def books_exact(self) -> bool:
        """The tests' exact books: balance == held + owed, held == the live jobs, owed == the credits,
        and open_jobs == each address's count of live jobs as payer or Supplier."""
        live = sum(j.value + j.deposit + j.bond for j in self.jobs.values() if j.state in LIVE)
        parties = Counter(who for j in self.jobs.values() if j.state in LIVE for who in (j.payer, j.supplier))
        return (self.balance == self.held + self.owed and self.held == live and self.owed == sum(self.credits.values())
                and dict(parties) == self.open_jobs)  # fmt: skip

    def pending_treasury_bars(self, now: int) -> str | None:
        """The proposed Treasury address while it is barred as a party (until its apply window ends)."""
        if self.pending_treasury is not None and now <= self.pending_treasury[1] + APPLY_WINDOW:
            return self.pending_treasury[0]
        return None

    def treasury_is_no_party(self) -> bool:
        """C7 complete: the current Treasury is the payer or the Supplier of no live job."""
        return all(self.treasury not in (j.payer, j.supplier) for j in self.jobs.values() if j.state in LIVE)

    @staticmethod
    def _check_amounts(deposit_threshold: int, min_dispute_fee: int, max_held: int) -> None:
        _need(min_dispute_fee % RAO == 0, "NotWholeRao")
        _need(MIN_CONTRACT_CALL_VALUE <= min_dispute_fee <= MAX_MIN_DISPUTE_FEE, "BadAmount")
        min_deposit_threshold = MIN_CONTRACT_CALL_VALUE * BP // DEPOSIT_BP - RAO
        _need(deposit_threshold >= min_deposit_threshold, "BadAmount")
        _need(max_held == 0 or max_held >= MIN_CONTRACT_CALL_VALUE, "BadAmount")

    def _job(self, job_id: str, state: int) -> Job:
        job = self.jobs.get(job_id)
        _need(job is not None and job.state == state, "BadState")
        assert job is not None
        return job

    def _settle(self, job: Job) -> dict[str, int]:
        """The contract's _settle. Only a disputed job has a bond: after a verdict (closed_by VERDICT)
        the loser pays the dispute fee; after an expiry (closed_by EXPIRY) the bond goes back to the
        payer whole and no dispute fee is charged."""
        released = job.value * job.share // 100
        fee = released * job.fee_bp // BP
        to_supplier = released - fee + job.deposit
        to_payer = job.value - released
        to_treasury = fee
        if job.bond:
            if job.closed_by == VERDICT:
                payer_off = abs(job.payer_share - job.share)
                supplier_off = abs(job.supplier_share - job.share)
                payer_part = job.dispute_fee if payer_off > supplier_off else 0 if payer_off < supplier_off else job.dispute_fee // 2
                supplier_part = min(job.dispute_fee - payer_part, to_supplier)  # only out of what the job pays it
                to_treasury += payer_part + supplier_part
                to_supplier -= supplier_part
                to_payer += job.bond - payer_part
            else:
                to_payer += job.bond  # an expiry: no dispute fee
        job.state = SETTLED
        self.held -= job.value + job.deposit + job.bond
        self._end_job(job)
        self._credit(job.supplier, to_supplier)
        self._credit(job.payer, to_payer)
        self._credit(job.treasury, to_treasury)
        return {"supplier": to_supplier, "payer": to_payer, "treasury": to_treasury, "released": released,
                "fee": fee, "share": job.share, "closed_by": job.closed_by}  # fmt: skip

    def _end_job(self, job: Job) -> None:
        """A job has ended (Settled or Refunded): its payer and its Supplier each have one open job fewer."""
        for who in (job.payer, job.supplier):
            self.open_jobs[who] -= 1
            if not self.open_jobs[who]:
                del self.open_jobs[who]

    def _credit(self, who: str, amount: int) -> None:
        if amount:
            self.credits[who] = self.credits.get(who, 0) + amount
            self.owed += amount
