"""v3.1 escrow contract, (the specification C4 + C17; doc 17 section 4.3, doc 34 Part C;
contracts-audit the specificationthe specification, the specification, the specification, the specification, the specification, the specification and the specification).

The four differences of doc 34 Part C stay closed: (1) the Treasury address, the fee rate and the
amounts change only through the holder of the Treasury key (CN-TR4) with 14 days of notice, and the
pauser stops new jobs and keeps the invited-payer list only; (2) the dispute key sets one released
share once, after the Supplier's answer or its window, and nothing else; (3) the hard fee ceiling is
15%; (4) the delivery deposit, the dispute fee (paid by the loser after a verdict) and the five
released shares are in. added: whole rao in and out, job ids keyed to the payer, a ceiling
on the value held, a 90-day delivery limit, the Treasury recorded per job, four distinct role
addresses. added: the verdict states whether the key saw an answer (AnswerChanged),
proposals can be withdrawn and lapse, a fee proposal of the current rate is refused, a delivery
deadline lies at least 24 hours ahead. adds (and the round-3 audits):
no verdict in 7 days releases the smaller stated share (bond back, no dispute fee, DisputeExpired),
invited payers until the pauser opens the contract to all (NotInvited), no role address, current
Treasury or the contract itself as a party, a constant upper bound on the minimum dispute fee, a
deposit of at least one rao above the threshold, Resolved carries the answered flag, a new Treasury
must differ from the current one, and the 31 error names. adds (and the
round-4 audits): the Treasury is never a party of an open job (open jobs counted per address; a Treasury
change to a party of an open job and a proposed Treasury as a party are refused with RoleAsParty), and
every job records how its outcome was fixed (closedBy: Open, Accepted, Silence, Verdict, Expiry, NoShow),
also in Settled, so an expiry is never read as a verdict. adds (and the
round-5 audits): the dispute key's verdict is an EIP-712 signed message that anyone submits (the dispute
key holder never sends a transaction and holds no TAO; deadline, low s, chain id and contract address
in the domain, once per job), and a lapsed Treasury proposal bars no one. adds (owner
decisions and the round-6 audits): the dispute key must be an account without code
(DisputeKeyNotEoa, the 34th error), and tests that random signature bytes, any other key and any changed
term never resolve, that the first verdict submitted is final, that a party may submit the verdict
itself, and a walk that reaches every Treasury path. adds: the signed
verdict names the job's payer, Supplier and value (a new Verdict type string), which resolve takes from
the job, so a verdict signed over other terms or for a job id never funded is refused.

The Solidity source is parsed for its numbers, errors and shape; the rules are run on the model.
Status: 's Foundry suite ran 90/90 with forge on 2026-11-15 (runtime 11,363 bytes;
Slither: 24 informational, 0 high or medium), and this file's pass-7 version passed (66 here; whole
Python suite 1936 passed, three runs). is text and tests only: in this file only this
docstring and one comment changed (66 cases, no rule, number or type string changed); the Foundry
file changed in comments only (90 tests). is NOT RUN [A]: the test suite runs both first.
"""

from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

from roa.contracts import escrow_model as M

ROOT = Path(__file__).resolve().parents[1]
SOL = ROOT / "contracts" / "escrow" / "src" / "RoaEscrow.sol"
FOUNDRY = ROOT / "contracts" / "escrow" / "test" / "RoaEscrow.t.sol"
UNIT = {"": 1, "days": 86_400, "hours": 3_600}
E = 10**18
R = M.RAO
F = M.MIN_CONTRACT_CALL_VALUE
MIN_THRESH = 24_999 * R
T0 = 1_000_000
DAY = 86_400


def _addr(n: int) -> str:
    return "0x" + f"{n:040x}"


def _ref(n: int) -> str:
    return "0x" + f"{n:064x}"


PAUSER, TKEY, TREASURY = _addr(0xA1), _addr(0xA2), _addr(0xA4)
DISPUTE_PK, OTHER_PK = 0xD15D15, 0xB0B0B0  # test keys only: the dispute key signs verdicts, it never sends
KEY = M.address_of(DISPUTE_PK)
PAYER, SUP, PAYER2, SUP2, NEW_TREASURY, ANYONE = _addr(0xB1), _addr(0xC1), _addr(0xB2), _addr(0xC2), _addr(0xA5), _addr(0xFF)
HASH = "0x" + "ab" * 32


def _source() -> str:
    return SOL.read_text(encoding="utf-8")


def _model(invite: bool = True, **over) -> M.EscrowModel:
    kw = dict(fee_bp=1000, deposit_threshold=100 * E, min_dispute_fee=E // 10, max_held=10_000 * E, now=T0)
    kw.update(over)
    model = M.EscrowModel(PAUSER, TKEY, KEY, TREASURY, **kw)
    if invite:  # the contract starts closed to payers that are not invited (C-Q6)
        for payer in (PAYER, PAYER2):
            model.set_invited(PAUSER, payer, True)
    return model


def _delivered(model: M.EscrowModel, value: int = 10 * E, ref: int = 1, payer: str = PAYER, sup: str = SUP) -> str:
    job = model.fund(payer, _ref(ref), sup, T0 + DAY, value, T0)
    if model.jobs[job].deposit_due:
        model.post_deposit(sup, job, model.jobs[job].deposit_due, T0)
    model.deliver(sup, job, HASH, T0)
    return job


def _sign(private_key: int, digest: bytes) -> bytes:
    """A 65-byte signature r || s || v with s in the lower half (tests only; a deterministic nonce)."""
    z = int.from_bytes(digest, "big")
    k = int.from_bytes(M.keccak256(private_key.to_bytes(32, "big") + digest), "big") % (M.SECP_N - 1) + 1
    point = M.point_mul(k)
    assert point is not None
    r = point[0] % M.SECP_N
    s = pow(k, -1, M.SECP_N) * (z + r * private_key) % M.SECP_N
    recid = point[1] & 1
    if s > M.HALF_N:
        s, recid = M.SECP_N - s, recid ^ 1
    return r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([27 + recid])


def _resolve(model: M.EscrowModel, job: str, share: int, seen: bool, now: int, pk: int = DISPUTE_PK,
             deadline: int | None = None, sender: str = ANYONE) -> None:  # fmt: skip
    """The dispute key signs the verdict; anyone (a relayer) submits it."""
    deadline = now + DAY if deadline is None else deadline
    model.resolve(sender, job, share, seen, deadline, _sign(pk, model.verdict_digest(job, share, seen, deadline)), now)


# ---------------------------------------------------------------------- the source and the model agree


def test_contract_numbers_match_the_model_and_the_papers() -> None:
    found = {name: int(number.replace("_", "")) * UNIT[unit] for name, number, unit in re.findall(r"constant (\w+) = ([0-9_]+)\s*(days|hours)?;", _source())}
    names = ("BP", "HARD_MAX_FEE_BP", "MIN_FEE_BP", "MAX_FEE_STEP_BP", "FEE_STEP_PERIOD", "NOTICE", "APPLY_WINDOW", "REVIEW",
             "ANSWER", "DISPUTE", "MIN_DELIVERY", "MAX_DELIVERY", "DEPOSIT_BP", "DISPUTE_FEE_BP", "MAX_MIN_DISPUTE_FEE", "RAO",
             "MIN_CONTRACT_CALL_VALUE")  # fmt: skip
    assert set(found) == set(names)  # 17 constants, no more, no fewer
    for name in names:
        assert found[name] == getattr(M, name), name
    assert (M.HARD_MAX_FEE_BP, M.MIN_FEE_BP, M.MAX_FEE_STEP_BP) == (1500, 500, 250)  # C17: 15% ceiling, 5-15%, 2.5 points
    assert (M.NOTICE, M.APPLY_WINDOW, M.REVIEW, M.ANSWER, M.DISPUTE) == (14 * DAY, 7 * DAY, 72 * 3_600, 48 * 3_600, 7 * DAY)
    assert (M.MIN_DELIVERY, M.MAX_DELIVERY, M.RAO, M.MIN_CONTRACT_CALL_VALUE) == (DAY, 90 * DAY, 10**9, 500 * 10**9)
    assert (M.DEPOSIT_BP, M.DISPUTE_FEE_BP, M.SHARES) == (200, 500, (0, 25, 50, 75, 100))
    assert M.MAX_MIN_DISPUTE_FEE == 10**18  # the minimum dispute fee is at most 1 TAO


def test_contract_shape_no_owner_no_upgrade_one_send() -> None:
    text = _source()
    assert text.startswith("// SPDX-License-Identifier: Apache-2.0")  # the licence rule (test_v31_licences)
    source = "\n".join(line for line in text.splitlines() if not line.strip().startswith(("//", "///")))  # code only
    assert "pragma solidity 0.8.24;" in source
    functions = set(re.findall(r"function (\w+)\(", source))
    assert set(M.FUNCTIONS) <= functions
    errors = re.findall(r"error (\w+)\(\);", source)
    assert len(errors) == 35 and tuple(errors) == M.ERRORS  # same names, same order
    for banned in ("selfdestruct", "delegatecall", "onlyOwner", "owner()", "upgradeTo", "initialize(", "multisig", "treasurySafe", "NotSafe"):
        assert banned not in source, banned
    assert source.count(".call{value:") == 1 and "function withdraw() external nonReentrant" in source
    assert "keccak256(abi.encode(payer, ref))" in source  # the job id derivation the model mirrors
    assert "function resolve(bytes32 jobId, uint8 share, bool answeredSeen, uint256 deadline, bytes calldata signature)" in source
    assert "msg.sender != disputeKey" not in source and "msg.sender == disputeKey" not in source  # the key never sends
    assert "if (!openToAll && !invited[msg.sender]) revert NotInvited();" in source  # right after the pause check
    assert "event Resolved(bytes32 indexed jobId, uint8 share, bool answered);" in source
    assert "event DisputeExpired(bytes32 indexed jobId, uint8 share, bool answered, uint256 bondReturned);" in source
    assert source.count("_settle(jobId, job);") == 2  # settle and expireDispute share one _settle
    assert "if (job.closedBy == Close.Verdict) {" in source  # only a verdict charges the dispute fee
    closes = re.search(r"enum Close \{([^}]*)\}", source)
    assert closes is not None and tuple(name.strip() for name in closes.group(1).split(",")) == M.CLOSE
    settled = re.search(r"event Settled\((.*?)\);", source, re.S)
    assert settled is not None and re.search(r"uint8 share,\s*Close closedBy,", settled.group(1))  # Settled carries closedBy
    assert "mapping(address => uint256) public openJobs;" in source
    assert source.count("revert RoleAsParty();") == 3  # fund, proposeTreasury, applyTreasury (C7 complete)
    assert re.search(r"\|\| \(pendingTreasury != address\(0\) && block\.timestamp <= pendingTreasuryEta \+ APPLY_WINDOW\s+&& who == pendingTreasury\)", source)  # pending Treasury role check
    foundry = FOUNDRY.read_text(encoding="utf-8")
    assert foundry.startswith("// SPDX-License-Identifier: Apache-2.0")  # the licence rule covers the tests too
    assert len(re.findall(r"function test\w*\(", foundry)) == 98  # 98 Foundry escrow tests
    assert "block.timestamp" not in foundry  # after vm.warp the tests read vm.getBlockTimestamp() (via_ir)
    assert foundry.count("assertGt(w.hit[") == 4  # the Treasury walk asserts that each path ran
    assert "vm.getChainId(), // Never block.chainid" in foundry and "uint256 home = vm.getChainId();" in foundry  # the digest and the chain test
    assert "uint256 constant JOBS_SLOT = 16;" in foundry and foundry.count("vm.load(address(target)") == 3  # the terms


def test_keccak_and_the_job_id_derivation() -> None:
    assert M.keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert M.keccak256(b"abc").hex() == "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"
    assert len(M.keccak256(b"x" * 300)) == 32  # more than one 136-byte block
    model = _model()
    job = model.fund(PAYER, _ref(7), SUP, T0 + DAY, E, T0)
    assert job == M.job_id_of(PAYER, _ref(7)) == model.job_id_of(PAYER.upper().replace("0X", "0x"), _ref(7))
    assert job != M.job_id_of(PAYER2, _ref(7))
    assert model.get_job(job) is not None and model.get_job(job).treasury == TREASURY


# ---------------------------------------------------------------------- constructor and roles


def test_constructor_needs_four_distinct_addresses_a_fee_in_bounds_and_a_whole_rao_minimum() -> None:
    roles = [PAUSER, TKEY, KEY, TREASURY]
    for i in range(4):
        zero = list(roles)
        zero[i] = M.ZERO
        with pytest.raises(M.Revert, match="ZeroAddress"):
            M.EscrowModel(*zero, 1000, 0, E, E)
        for j in range(4):
            if i != j:
                same = list(roles)
                same[j] = same[i]
                with pytest.raises(M.Revert, match="SameAddress"):
                    M.EscrowModel(*same, 1000, 0, E, E)
        own = list(roles)
        own[i] = M.ESCROW
        with pytest.raises(M.Revert, match="SameAddress"):
            M.EscrowModel(*own, 1000, 0, E, E)
    for bad in (499, 1501):
        with pytest.raises(M.Revert, match="BadFee"):
            _model(fee_bp=bad)
    with pytest.raises(M.Revert, match="BadAmount"):
        _model(min_dispute_fee=0)
    with pytest.raises(M.Revert, match="BadAmount"):
        _model(min_dispute_fee=F - R)
    with pytest.raises(M.Revert, match="NotWholeRao"):
        _model(min_dispute_fee=E // 10 + 1)
    with pytest.raises(M.Revert, match="NotWholeRao"):
        _model(min_dispute_fee=F - 1)
    with pytest.raises(M.Revert, match="BadAmount"):
        _model(min_dispute_fee=M.MAX_MIN_DISPUTE_FEE + R)  # the constant upper bound
    with pytest.raises(M.Revert, match="BadAmount"):
        _model(deposit_threshold=0)
    with pytest.raises(M.Revert, match="BadAmount"):
        _model(deposit_threshold=MIN_THRESH - 1)
    with pytest.raises(M.Revert, match="BadAmount"):
        _model(max_held=1)
    with pytest.raises(M.Revert, match="BadAmount"):
        _model(max_held=F - 1)
    _model(min_dispute_fee=M.MAX_MIN_DISPUTE_FEE)
    _model(fee_bp=500)
    _model(fee_bp=1500, deposit_threshold=MIN_THRESH, min_dispute_fee=F, max_held=0)


def test_role_addresses_can_never_be_parties() -> None:
    model = _model()
    for role in (PAUSER, TKEY, KEY, TREASURY):
        model.set_invited(PAUSER, role, True)  # invited or not, a role address is refused
        with pytest.raises(M.Revert, match="RoleAsParty"):
            model.fund(role, _ref(1), SUP, T0 + DAY, E, T0)
        with pytest.raises(M.Revert, match="RoleAsParty"):
            model.fund(PAYER, _ref(1), role, T0 + DAY, E, T0)
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(PAYER, _ref(1), M.ESCROW, T0 + DAY, E, T0)  # the contract itself: a no-show made to order
    with pytest.raises(M.Revert, match="SameAddress"):
        model.fund(PAYER, _ref(1), PAYER, T0 + DAY, E, T0)
    with pytest.raises(M.Revert, match="ZeroAddress"):
        model.fund(PAYER, _ref(1), M.ZERO, T0 + DAY, E, T0)
    model.propose_treasury(TKEY, NEW_TREASURY, T0)
    model.apply_treasury(ANYONE, T0 + M.NOTICE)  # the bar follows the current Treasury address
    later = T0 + M.NOTICE
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(PAYER, _ref(1), NEW_TREASURY, later + DAY, E, later)
    job = model.fund(PAYER, _ref(1), TREASURY, later + DAY, E, later)  # a former Treasury may be a party again
    assert model.jobs[job].treasury == NEW_TREASURY


def test_treasury_key_and_pauser_each_do_one_thing() -> None:
    model = _model()
    for who in (PAUSER, KEY, TREASURY, PAYER):
        with pytest.raises(M.Revert, match="NotTreasuryKey"):
            model.propose_treasury(who, NEW_TREASURY, T0)
        with pytest.raises(M.Revert, match="NotTreasuryKey"):
            model.propose_fee(who, 1100, T0)
        with pytest.raises(M.Revert, match="NotTreasuryKey"):
            model.propose_amounts(who, 0, E, E, T0)
        for cancel in (model.cancel_treasury, model.cancel_fee, model.cancel_amounts):
            with pytest.raises(M.Revert, match="NotTreasuryKey"):
                cancel(who)
    for who in (TKEY, KEY, TREASURY, PAYER):
        with pytest.raises(M.Revert, match="NotPauser"):
            model.pause(who)
        with pytest.raises(M.Revert, match="NotPauser"):
            model.unpause(who)
        with pytest.raises(M.Revert, match="NotPauser"):
            model.set_invited(who, ANYONE, True)
        with pytest.raises(M.Revert, match="NotPauser"):
            model.open_to_all_payers(who)
    with pytest.raises(M.Revert, match="ZeroAddress"):
        model.propose_treasury(TKEY, M.ZERO, T0)
    for role in (M.ESCROW, PAUSER, TKEY, KEY, TREASURY):  # the current Treasury too (round 3)
        with pytest.raises(M.Revert, match="SameAddress"):
            model.propose_treasury(TKEY, role, T0)
    for apply in (model.apply_treasury, model.apply_fee, model.apply_amounts):
        with pytest.raises(M.Revert, match="NothingPending"):
            apply(ANYONE, T0)


# ---------------------------------------------------------------------- fund rules


def test_fund_takes_whole_rao_under_the_cap_with_a_deadline_between_a_day_and_90_days() -> None:
    model = _model(max_held=10 * E)
    with pytest.raises(M.Revert, match="NoValue"):
        model.fund(PAYER, _ref(1), SUP, T0 + DAY, 0, T0)
    with pytest.raises(M.Revert, match="NotWholeRao"):
        model.fund(PAYER, _ref(1), SUP, T0 + DAY, E + 1, T0)
    with pytest.raises(M.Revert, match="BelowMinCallValue"):
        model.fund(PAYER, _ref(1), SUP, T0 + DAY, R, T0)
    with pytest.raises(M.Revert, match="BelowMinCallValue"):
        model.fund(PAYER, _ref(1), SUP, T0 + DAY, F - R, T0)
    with pytest.raises(M.Revert, match="OverCap"):
        model.fund(PAYER, _ref(1), SUP, T0 + DAY, 10 * E + R, T0)
    for bad in (T0, T0 + 1, T0 + M.MIN_DELIVERY - 1, T0 + M.MAX_DELIVERY + 1):
        with pytest.raises(M.Revert, match="BadDeadline"):
            model.fund(PAYER, _ref(1), SUP, bad, E, T0)
    model.fund(PAYER, _ref(1), SUP, T0 + M.MAX_DELIVERY, 10 * E, T0)  # exactly at the cap and the limit
    with pytest.raises(M.Revert, match="OverCap"):
        model.fund(PAYER, _ref(2), SUP, T0 + DAY, F, T0)
    model.pause(PAUSER)
    with pytest.raises(M.Revert, match="Paused"):
        model.fund(PAYER, _ref(2), SUP, T0 + DAY, 0, T0)  # Paused is checked first
    model.unpause(PAUSER)
    with pytest.raises(M.Revert, match="NotInvited"):
        model.fund(ANYONE, _ref(2), SUP, T0 + DAY, 0, T0)  # then the invitation, before the value


def test_delivery_deadline_lies_at_least_a_day_ahead() -> None:
    model = _model()
    job = model.fund(PAYER, _ref(1), SUP, T0 + M.MIN_DELIVERY, E, T0)  # exactly a day ahead is allowed
    assert model.jobs[job].deliver_by == T0 + M.MIN_DELIVERY
    with pytest.raises(M.Revert, match="NotYet"):
        model.refund_no_show(ANYONE, job, T0 + M.MIN_DELIVERY)  # a no-show needs the whole day to pass
    model.refund_no_show(ANYONE, job, T0 + M.MIN_DELIVERY + 1)
    assert model.credits == {PAYER: E} and model.books_exact()


def test_job_id_is_keyed_to_the_payer() -> None:
    model = _model()
    a = model.fund(PAYER, _ref(1), SUP, T0 + DAY, E, T0)
    b = model.fund(PAYER2, _ref(1), SUP, T0 + DAY, E, T0)  # another payer cannot take or block the same reference
    assert a != b and model.jobs[a].payer == PAYER and model.jobs[b].payer == PAYER2
    with pytest.raises(M.Revert, match="JobExists"):
        model.fund(PAYER, _ref(1), SUP2, T0 + DAY, E, T0)


def test_deposit_and_dispute_fee_are_whole_rao() -> None:
    model = _model()
    job = model.fund(PAYER, _ref(1), SUP, T0 + DAY, 100 * E + 37 * R, T0)
    assert model.jobs[job].deposit_due == 2 * E  # 2% = 2 TAO + 0.74 rao -> 2 TAO
    assert model.jobs[job].dispute_fee == 5 * E + R  # 5% = 5 TAO + 1.85 rao -> 5 TAO + 1 rao
    with pytest.raises(M.Revert, match="WrongValue"):
        model.post_deposit(SUP, job, 2 * E + 74 * R // 100, T0)
    small = model.fund(PAYER, _ref(2), SUP, T0 + DAY, F, T0)
    assert model.jobs[small].deposit_due == 0 and model.jobs[small].dispute_fee == E // 10  # the minimum governs


def test_deposit_rules_and_the_threshold_is_strict() -> None:
    model = _model()
    at = model.fund(PAYER, _ref(1), SUP, T0 + DAY, 100 * E, T0)
    with pytest.raises(M.Revert, match="NoDepositDue"):
        model.post_deposit(SUP, at, 2 * E, T0)
    above = model.fund(PAYER, _ref(2), SUP, T0 + DAY, 100 * E + R, T0)
    with pytest.raises(M.Revert, match="NotSupplier"):
        model.post_deposit(PAYER, above, model.jobs[above].deposit_due, T0)
    with pytest.raises(M.Revert, match="WrongValue"):
        model.post_deposit(SUP, above, 1, T0)
    with pytest.raises(M.Revert, match="DepositMissing"):
        model.deliver(SUP, above, HASH, T0)
    model.post_deposit(SUP, above, model.jobs[above].deposit_due, T0)
    with pytest.raises(M.Revert, match="AlreadySet"):
        model.post_deposit(SUP, above, model.jobs[above].deposit_due, T0)
    with pytest.raises(M.Revert, match="ZeroHash"):
        model.deliver(SUP, above, M.ZERO_HASH, T0)
    with pytest.raises(M.Revert, match="TooLate"):
        model.deliver(SUP, above, HASH, T0 + DAY + 1)
    model.deliver(SUP, above, HASH, T0 + DAY)  # at the deadline is in time
    assert model.books_exact()


def test_ceiling_overshoot_is_the_deposit_plus_the_dispute_fee() -> None:
    model = _model(max_held=1_000 * E)
    big = model.fund(PAYER, _ref(1), SUP, T0 + DAY, 200 * E, T0)  # deposit due 4 TAO, dispute fee 10 TAO
    model.fund(PAYER, _ref(2), SUP, T0 + DAY, 800 * E, T0)
    assert model.held == model.max_held  # the ceiling is full
    model.post_deposit(SUP, big, 4 * E, T0)
    model.deliver(SUP, big, HASH, T0)
    model.reject(PAYER, big, 50, 10 * E, T0 + 1)
    assert model.held - model.max_held == 4 * E + 10 * E  # that job's deposit plus its dispute fee
    tight = _model(max_held=E)
    small = tight.fund(PAYER, _ref(1), SUP, T0 + DAY, E, T0)
    tight.deliver(SUP, small, HASH, T0)
    tight.reject(PAYER, small, 0, E // 10, T0 + 1)
    assert tight.held - tight.max_held == E // 10  # the minimum dispute fee governs: 10% of a 1 TAO job
    assert model.books_exact() and tight.books_exact()


# ---------------------------------------------------------------------- the money paths


def test_accept_and_silence_pay_supplier_less_fee_and_fee_to_treasury() -> None:
    model = _model()
    job = _delivered(model)
    model.accept(PAYER, job, T0 + 10)
    assert model.settle(ANYONE, job, T0 + 11) == {"supplier": 9 * E, "payer": 0, "treasury": E, "released": 10 * E, "fee": E,
                                                  "share": 100, "closed_by": M.ACCEPTED, "by_silence": 0}  # fmt: skip
    quiet = _model()
    job = _delivered(quiet)
    with pytest.raises(M.Revert, match="NotYet"):
        quiet.settle(ANYONE, job, T0 + M.REVIEW)
    assert quiet.settle(ANYONE, job, T0 + M.REVIEW + 1)["by_silence"] == 1  # silence is acceptance
    assert quiet.credits[SUP] == 9 * E and quiet.books_exact() and model.books_exact()
    with pytest.raises(M.Revert, match="BadState"):
        quiet.settle(ANYONE, job, T0 + M.REVIEW + 2)
    with pytest.raises(M.Revert, match="BadState"):
        quiet.settle(ANYONE, _ref(99), T0)


def test_deposit_above_threshold_and_no_show() -> None:
    model = _model()
    job = model.fund(PAYER, _ref(1), SUP, T0 + DAY, 200 * E, T0)
    model.post_deposit(SUP, job, 4 * E, T0)
    with pytest.raises(M.Revert, match="NotYet"):
        model.refund_no_show(ANYONE, job, T0 + DAY)
    model.refund_no_show(ANYONE, job, T0 + DAY + 1)
    assert model.credits == {PAYER: 204 * E} and model.held == 0 and model.books_exact()


@pytest.mark.parametrize(
    "payer_share, supplier_share, verdict, payer_part",
    [(0, 100, 25, 0), (75, 50, 0, 1), (0, 50, 25, "half"), (50, 100, 100, 1)],
)
def test_the_loser_pays_the_dispute_fee(payer_share, supplier_share, verdict, payer_part) -> None:
    model = _model()
    job = _delivered(model)
    fee = model.jobs[job].dispute_fee
    assert fee == E // 2  # 5% of V, above the minimum
    model.reject(PAYER, job, payer_share, fee, T0 + 10)
    if supplier_share != 100:
        model.answer(SUP, job, supplier_share, T0 + 20)
        _resolve(model, job, verdict, True, T0 + 30)  # answered: the verdict may come at once
    else:
        _resolve(model, job, verdict, False, T0 + 10 + M.ANSWER + 1)  # unanswered: after the answer window
    out = model.settle(ANYONE, job, T0 + M.ANSWER + 100)
    released = 10 * E * verdict // 100
    paid_by_payer = {0: 0, 1: fee, "half": fee // 2}[payer_part]
    assert out["payer"] == 10 * E - released + fee - paid_by_payer
    assert out["treasury"] == released // 10 + fee  # the Treasury fee plus the whole dispute fee
    assert model.books_exact()


def test_verdict_waits_for_the_answer_window() -> None:
    model = _model()
    job = _delivered(model)
    model.reject(PAYER, job, 0, model.jobs[job].dispute_fee, T0 + 1)
    for at in (T0 + 2, T0 + 1 + M.ANSWER):
        with pytest.raises(M.Revert, match="NotYet"):
            _resolve(model, job, 50, False, at)
    with pytest.raises(M.Revert, match="TooLate"):
        model.answer(SUP, job, 50, T0 + 1 + M.ANSWER + 1)
    _resolve(model, job, 50, False, T0 + 1 + M.ANSWER + 1)
    answered = _model()
    job = _delivered(answered)
    answered.reject(PAYER, job, 0, answered.jobs[job].dispute_fee, T0 + 1)
    answered.answer(SUP, job, 75, T0 + 2)
    with pytest.raises(M.Revert, match="AlreadySet"):
        answered.answer(SUP, job, 50, T0 + 3)
    _resolve(answered, job, 75, True, T0 + 3)


def test_verdict_states_whether_the_supplier_had_answered() -> None:
    model = _model()
    job = _delivered(model)
    model.reject(PAYER, job, 25, model.jobs[job].dispute_fee, T0 + 1)
    answer_by = model.jobs[job].answer_by
    model.answer(SUP, job, 50, answer_by)  # lands first, at the last second of the window
    with pytest.raises(M.Revert, match="AnswerChanged"):
        _resolve(model, job, 50, False, answer_by)  # the key read the job before the answer
    _resolve(model, job, 50, True, answer_by)  # read again, sent again
    out = model.settle(ANYONE, job, answer_by)
    assert (out["supplier"], out["payer"], out["treasury"]) == (45 * E // 10, 5 * E, E)  # the payer (25) lost
    quiet = _model()
    job = _delivered(quiet)
    quiet.reject(PAYER, job, 25, quiet.jobs[job].dispute_fee, T0 + 1)
    after = quiet.jobs[job].answer_by + 1
    with pytest.raises(M.Revert, match="AnswerChanged"):
        _resolve(quiet, job, 50, True, after)  # the Supplier never answered
    _resolve(quiet, job, 50, False, after)
    assert model.books_exact() and quiet.books_exact()


def test_verdict_at_the_last_second_of_the_dispute() -> None:
    model = _model()
    job = _delivered(model)
    model.reject(PAYER, job, 25, model.jobs[job].dispute_fee, T0 + 1)
    with pytest.raises(M.Revert, match="NotYet"):
        model.expire_dispute(ANYONE, job, T0 + 1 + M.DISPUTE)
    _resolve(model, job, 25, False, T0 + 1 + M.DISPUTE)
    model.settle(ANYONE, job, T0 + 1 + M.DISPUTE)
    assert model.books_exact()


def test_dispute_key_sets_one_share_once_and_nothing_else() -> None:
    model = _model()
    job = _delivered(model)
    model.reject(PAYER, job, 0, model.jobs[job].dispute_fee, T0 + 1)
    after = T0 + 1 + M.ANSWER + 1
    for who in (PAYER, SUP, TKEY, PAUSER, TREASURY, KEY):  # being the sender gives no power: the signature decides
        with pytest.raises(M.Revert, match="NotDisputeKey"):
            _resolve(model, job, 100, False, after, pk=OTHER_PK, sender=who)
    with pytest.raises(M.Revert, match="BadShare"):
        _resolve(model, job, 60, False, after)
    _resolve(model, job, 50, False, after)
    with pytest.raises(M.Revert, match="BadState"):
        _resolve(model, job, 100, False, after + 1)
    assert not hasattr(model, "refund") and not hasattr(model, "settle_split")  # the v3 desk powers are gone


def test_answer_is_the_suppliers_once_with_a_valid_share() -> None:
    model = _model()
    job = _delivered(model)
    with pytest.raises(M.Revert, match="BadShare"):
        model.reject(PAYER, job, 100, model.jobs[job].dispute_fee, T0 + 1)
    with pytest.raises(M.Revert, match="WrongValue"):
        model.reject(PAYER, job, 0, model.jobs[job].dispute_fee - R, T0 + 1)
    with pytest.raises(M.Revert, match="NotPayer"):
        model.reject(SUP, job, 0, model.jobs[job].dispute_fee, T0 + 1)
    model.reject(PAYER, job, 0, model.jobs[job].dispute_fee, T0 + 1)
    with pytest.raises(M.Revert, match="NotSupplier"):
        model.answer(PAYER, job, 50, T0 + 2)
    with pytest.raises(M.Revert, match="BadShare"):
        model.answer(SUP, job, 0, T0 + 2)


def test_no_verdict_releases_the_uncontested_part_and_returns_the_deposit() -> None:
    model = _model()
    job = _delivered(model, value=200 * E)
    model.reject(PAYER, job, 50, model.jobs[job].dispute_fee, T0 + 1)
    with pytest.raises(M.Revert, match="NotYet"):
        model.expire_dispute(ANYONE, job, T0 + 1 + M.DISPUTE)  # the last second belongs to the dispute key
    with pytest.raises(M.Revert, match="TooLate"):
        _resolve(model, job, 50, False, T0 + 1 + M.DISPUTE + 1)
    out = model.expire_dispute(ANYONE, job, T0 + 1 + M.DISPUTE + 1)  # a stranger may call the timeout
    assert out == {"supplier": 94 * E, "payer": 110 * E, "treasury": 10 * E, "released": 100 * E, "fee": 10 * E,
                   "share": 50, "closed_by": M.EXPIRY, "expired": 1}  # fmt: skip
    assert model.credits == {PAYER: 110 * E, SUP: 94 * E, TREASURY: 10 * E} and model.books_exact()
    with pytest.raises(M.Revert, match="BadState"):
        model.expire_dispute(ANYONE, job, T0 + 1 + M.DISPUTE + 2)


@pytest.mark.parametrize(
    "payer_share, answer, share",
    [(0, None, 0), (0, 100, 0), (75, None, 75), (50, 50, 50), (75, 25, 25), (25, 100, 25)],
)
def test_no_verdict_releases_the_smaller_stated_share(payer_share, answer, share) -> None:
    model = _model()
    job = _delivered(model)
    bond = model.jobs[job].dispute_fee
    model.reject(PAYER, job, payer_share, bond, T0 + 1)
    if answer is not None:
        model.answer(SUP, job, answer, T0 + 2)
    out = model.expire_dispute(ANYONE, job, T0 + 1 + M.DISPUTE + 1)
    released = 10 * E * share // 100
    assert out["share"] == share and out["released"] == released
    assert out["treasury"] == released // 10  # the Treasury fee only: no dispute fee
    assert out["payer"] == 10 * E - released + bond  # the bond back whole
    assert out["supplier"] == released - released // 10
    assert model.jobs[job].state == M.SETTLED and model.held == 0 and model.books_exact()


def test_no_verdict_on_odd_rao_jobs_keeps_the_books_exact() -> None:
    model = _model()
    for i, value in enumerate((501 * R, 503 * R, 521 * R, 1007 * R)):
        job = model.fund(PAYER, _ref(100 + i), SUP, T0 + DAY, value, T0)
        model.deliver(SUP, job, HASH, T0)
        model.reject(PAYER, job, 75, model.jobs[job].dispute_fee, T0 + 1)
        out = model.expire_dispute(ANYONE, job, T0 + 1 + M.DISPUTE + 1)
        assert out["supplier"] + out["payer"] + out["treasury"] == value + model.jobs[job].bond
    assert model.held == 0 and model.owed % R == 0 and model.books_exact()
    for who in (PAYER, SUP, TREASURY):
        try:
            model.withdraw(who)
        except M.Revert as error:
            assert error.name == "NothingToWithdraw"
    assert model.owed < 3 * R and model.books_exact()  # only sub-rao rests stay


def test_only_invited_payers_fund_until_the_contract_is_opened_to_all() -> None:
    model = _model()
    stranger = _addr(0xD1)
    with pytest.raises(M.Revert, match="NotInvited"):
        model.fund(stranger, _ref(1), SUP, T0 + DAY, E, T0)
    with pytest.raises(M.Revert, match="ZeroAddress"):
        model.set_invited(PAUSER, M.ZERO, True)
    model.set_invited(PAUSER, stranger, True)
    job = model.fund(stranger, _ref(1), SUP, T0 + DAY, E, T0)
    model.set_invited(PAUSER, stranger, False)  # stops new jobs only: the funded job runs to its end
    with pytest.raises(M.Revert, match="NotInvited"):
        model.fund(stranger, _ref(2), SUP, T0 + DAY, E, T0)
    model.deliver(SUP, job, HASH, T0)
    model.accept(stranger, job, T0 + 1)
    model.settle(ANYONE, job, T0 + 2)
    model.pause(PAUSER)
    with pytest.raises(M.Revert, match="Paused"):
        model.fund(stranger, _ref(2), SUP, T0 + DAY, E, T0)  # Paused is checked first
    model.unpause(PAUSER)
    model.open_to_all_payers(PAUSER)
    with pytest.raises(M.Revert, match="AlreadySet"):
        model.open_to_all_payers(PAUSER)  # one way: there is no closing again
    model.fund(stranger, _ref(2), SUP, T0 + DAY, E, T0)
    assert model.open_to_all and model.credits[SUP] == 9 * E // 10 and model.books_exact()


def test_deposit_due_is_at_least_one_rao_above_the_threshold() -> None:
    model = _model(deposit_threshold=MIN_THRESH)  # lowest safe threshold (24,999 rao)
    for i, (value, due) in enumerate(((24_999 * R, 0), (25_000 * R, 500 * R), (25_049 * R, 500 * R), (25_050 * R, 501 * R))):
        job = model.fund(PAYER, _ref(i), SUP, T0 + DAY, value, T0)
        assert model.jobs[job].deposit_due == due  # exact 2% rounded down to whole rao, always >= 500 rao
    job = M.job_id_of(PAYER, _ref(1))
    with pytest.raises(M.Revert, match="DepositMissing"):
        model.deliver(SUP, job, HASH, T0)
    model.post_deposit(SUP, job, F, T0)
    model.deliver(SUP, job, HASH, T0)
    model.accept(PAYER, job, T0 + 1)
    assert model.settle(ANYONE, job, T0 + 2)["supplier"] == 22_500 * R + F and model.books_exact()


def test_losing_supplier_pays_only_out_of_what_the_job_pays_it() -> None:
    model = _model()
    job = _delivered(model, value=R * 1000)  # tiny job: the minimum dispute fee governs, no deposit
    fee = model.jobs[job].dispute_fee
    assert fee == E // 10
    model.reject(PAYER, job, 0, fee, T0 + 1)
    _resolve(model, job, 0, False, T0 + 1 + M.ANSWER + 1)  # the Supplier (default 100) loses, the job pays it nothing
    out = model.settle(ANYONE, job, T0 + 1 + M.ANSWER + 2)
    assert out == {"supplier": 0, "payer": R * 1000 + fee, "treasury": 0, "released": 0, "fee": 0, "share": 0, "closed_by": M.VERDICT,
                   "by_silence": 0}  # fmt: skip
    assert SUP not in model.credits and model.books_exact()


def test_pause_stops_new_jobs_only_and_only_the_pauser_pauses() -> None:
    model = _model()
    job = _delivered(model)
    model.pause(PAUSER)
    with pytest.raises(M.Revert, match="Paused"):
        model.fund(PAYER, _ref(2), SUP, T0 + DAY, E, T0)
    model.accept(PAYER, job, T0 + 5)
    model.settle(ANYONE, job, T0 + 6)  # a funded job runs to its end
    model.unpause(PAUSER)
    model.fund(PAYER, _ref(2), SUP, T0 + DAY, E, T0)


# ---------------------------------------------------------------------- governance and snapshots


def test_treasury_and_fee_changes_need_notice_bounds_and_a_quarter_and_never_touch_a_funded_job() -> None:
    model = _model()
    old = model.fund(PAYER, _ref(1), SUP, T0 + M.FEE_STEP_PERIOD, 10 * E, T0)  # funded at 10%, old Treasury
    model.propose_treasury(TKEY, NEW_TREASURY, T0)
    with pytest.raises(M.Revert, match="NotYet"):
        model.apply_treasury(ANYONE, T0 + M.NOTICE - 1)
    model.apply_treasury(ANYONE, T0 + M.NOTICE)
    assert model.treasury == NEW_TREASURY and model.pending_treasury is None
    with pytest.raises(M.Revert, match="BadFee"):
        model.propose_fee(TKEY, 1300, T0)  # more than 2.5 points
    model.propose_fee(TKEY, 1250, T0)
    assert model.pending_fee == (1250, T0 + M.FEE_STEP_PERIOD)  # the eta includes the quarter
    with pytest.raises(M.Revert, match="NotYet"):
        model.apply_fee(ANYONE, T0 + M.NOTICE)  # notice served, but not a quarter since the last change
    model.apply_fee(ANYONE, T0 + M.FEE_STEP_PERIOD)
    assert model.fee_bp == 1250
    model.deliver(SUP, old, HASH, T0 + M.FEE_STEP_PERIOD)
    model.accept(PAYER, old, T0 + M.FEE_STEP_PERIOD + 1)
    out = model.settle(ANYONE, old, T0 + M.FEE_STEP_PERIOD + 2)
    assert out["fee"] == E and model.credits[TREASURY] == E and NEW_TREASURY not in model.credits  # the snapshot
    new = _delivered(model, ref=2)
    model.accept(PAYER, new, T0 + 1)
    model.settle(ANYONE, new, T0 + 2)
    assert model.credits[NEW_TREASURY] == 10 * E * 1250 // M.BP and model.books_exact()


def test_amounts_change_with_notice_clear_their_pending_values_and_never_touch_a_funded_job() -> None:
    model = _model(max_held=20 * E)
    funded = model.fund(PAYER, _ref(1), SUP, T0 + DAY, 10 * E, T0)
    with pytest.raises(M.Revert, match="BadAmount"):
        model.propose_amounts(TKEY, 50 * E, 0, 30 * E, T0)
    with pytest.raises(M.Revert, match="BadAmount"):
        model.propose_amounts(TKEY, 50 * E, F - R, 30 * E, T0)  # below the contract-call floor
    with pytest.raises(M.Revert, match="NotWholeRao"):
        model.propose_amounts(TKEY, 50 * E, R + 1, 30 * E, T0)  # under the 1 TAO cap, not whole rao
    with pytest.raises(M.Revert, match="BadAmount"):
        model.propose_amounts(TKEY, 50 * E, M.MAX_MIN_DISPUTE_FEE + R, 30 * E, T0)  # the constant upper bound
    with pytest.raises(M.Revert, match="BadAmount"):
        model.propose_amounts(TKEY, MIN_THRESH - 1, F, 30 * E, T0)  # threshold below safe floor
    with pytest.raises(M.Revert, match="BadAmount"):
        model.propose_amounts(TKEY, 50 * E, F, F - 1, T0)  # positive maxHeld below floor
    model.propose_amounts(TKEY, 5 * E, E, 30 * E, T0)
    with pytest.raises(M.Revert, match="NotYet"):
        model.apply_amounts(ANYONE, T0 + M.NOTICE - 1)
    with pytest.raises(M.Revert, match="OverCap"):
        model.fund(PAYER, _ref(2), SUP, T0 + DAY, 15 * E, T0)
    model.apply_amounts(ANYONE, T0 + M.NOTICE)
    assert (model.deposit_threshold, model.min_dispute_fee, model.max_held) == (5 * E, E, 30 * E)
    assert model.pending_amounts is None
    with pytest.raises(M.Revert, match="NothingPending"):
        model.apply_amounts(ANYONE, T0 + M.NOTICE + 1)
    assert (model.jobs[funded].deposit_due, model.jobs[funded].dispute_fee) == (0, E // 2)  # unchanged
    later = model.fund(PAYER, _ref(2), SUP, T0 + M.NOTICE + DAY, 15 * E, T0 + M.NOTICE)
    assert (model.jobs[later].deposit_due, model.jobs[later].dispute_fee) == (3 * E // 10, E)


def test_treasury_key_cancels_each_proposal() -> None:
    model = _model()
    for cancel in (model.cancel_treasury, model.cancel_fee, model.cancel_amounts):
        with pytest.raises(M.Revert, match="NothingPending"):
            cancel(TKEY)
    model.propose_treasury(TKEY, NEW_TREASURY, T0)
    model.propose_fee(TKEY, 1250, T0)
    model.propose_amounts(TKEY, 50 * E, E, 20_000 * E, T0)
    for cancel in (model.cancel_treasury, model.cancel_fee, model.cancel_amounts):
        cancel(TKEY)
    assert model.pending_treasury is None and model.pending_fee is None and model.pending_amounts is None
    for apply in (model.apply_treasury, model.apply_fee, model.apply_amounts):
        with pytest.raises(M.Revert, match="NothingPending"):
            apply(ANYONE, T0 + M.FEE_STEP_PERIOD)  # every notice and the quarter would have run
    assert (model.treasury, model.fee_bp, model.max_held) == (TREASURY, 1000, 10_000 * E)


def test_cancel_never_restarts_the_fee_period_and_a_no_op_fee_is_refused() -> None:
    model = _model()
    with pytest.raises(M.Revert, match="BadFee"):
        model.propose_fee(TKEY, 1000, T0)  # the current rate: a step of 0
    model.propose_fee(TKEY, 1250, T0)
    assert model.pending_fee == (1250, T0 + M.FEE_STEP_PERIOD)
    model.cancel_fee(TKEY)
    assert model.last_fee_change == T0  # a withdrawal leaves the quarter alone
    model.propose_fee(TKEY, 750, T0 + 30 * DAY)
    assert model.pending_fee == (750, T0 + M.FEE_STEP_PERIOD)  # still counted from the last real change
    with pytest.raises(M.Revert, match="NotYet"):
        model.apply_fee(ANYONE, T0 + M.FEE_STEP_PERIOD - 1)
    model.apply_fee(ANYONE, T0 + M.FEE_STEP_PERIOD)
    assert (model.fee_bp, model.last_fee_change) == (750, T0 + M.FEE_STEP_PERIOD)


def test_proposals_lapse_after_the_apply_window() -> None:
    model = _model()
    window = M.APPLY_WINDOW
    model.propose_treasury(TKEY, NEW_TREASURY, T0)
    eta = T0 + M.NOTICE
    with pytest.raises(M.Revert, match="TooLate"):
        model.apply_treasury(ANYONE, eta + window + 1)  # lapsed: an old notice is not reused
    now = eta + window + 1
    model.propose_treasury(TKEY, NEW_TREASURY, now)  # a fresh proposal, a fresh notice
    eta = now + M.NOTICE
    model.apply_treasury(ANYONE, eta + window)  # the last second of the window
    assert model.treasury == NEW_TREASURY
    now = eta + window
    model.propose_amounts(TKEY, 50 * E, E, 20_000 * E, now)
    with pytest.raises(M.Revert, match="TooLate"):
        model.apply_amounts(ANYONE, now + M.NOTICE + window + 1)
    model.cancel_amounts(TKEY)  # a lapsed proposal can also be withdrawn
    assert model.pending_amounts is None and model.max_held == 10_000 * E
    now = now + M.NOTICE + window + 1
    model.propose_fee(TKEY, 1250, now)
    eta = max(now + M.NOTICE, T0 + M.FEE_STEP_PERIOD)  # the later of the notice and the quarter
    assert model.pending_fee == (1250, eta)
    with pytest.raises(M.Revert, match="TooLate"):
        model.apply_fee(ANYONE, eta + window + 1)
    now = eta + window + 1
    model.propose_fee(TKEY, 1250, now)
    eta = now + M.NOTICE
    model.apply_fee(ANYONE, eta + window)
    assert model.fee_bp == 1250 and model.last_fee_change == eta + window


def test_a_new_proposal_replaces_the_pending_one_and_restarts_its_notice() -> None:
    model = _model()
    model.propose_treasury(TKEY, NEW_TREASURY, T0)
    model.propose_amounts(TKEY, 50 * E, E, 20_000 * E, T0)
    model.propose_fee(TKEY, 1250, T0)
    later = T0 + 10 * DAY
    other = _addr(0xA6)
    model.propose_treasury(TKEY, other, later)
    model.propose_amounts(TKEY, 60 * E, E // 2, 30_000 * E, later)
    model.propose_fee(TKEY, 750, later)  # the step is measured against the live rate (10%), not the pending one
    assert model.pending_treasury == (other, later + M.NOTICE)
    assert model.pending_amounts == (60 * E, E // 2, 30_000 * E, later + M.NOTICE)
    assert model.pending_fee == (750, T0 + M.FEE_STEP_PERIOD)
    with pytest.raises(M.Revert, match="NotYet"):
        model.apply_treasury(ANYONE, later + M.NOTICE - 1)  # the first notice has run, but it was replaced
    with pytest.raises(M.Revert, match="NotYet"):
        model.apply_amounts(ANYONE, later + M.NOTICE - 1)
    model.apply_treasury(ANYONE, later + M.NOTICE)
    model.apply_amounts(ANYONE, later + M.NOTICE)
    assert model.treasury == other
    assert (model.deposit_threshold, model.min_dispute_fee, model.max_held) == (60 * E, E // 2, 30_000 * E)


# ---------------------------------------------------------------------- withdraw and the books


def test_withdraw_sends_whole_rao_and_keeps_the_rest() -> None:
    model = _model()
    job = _delivered(model, value=E + R)
    model.accept(PAYER, job, T0 + 1)
    model.settle(ANYONE, job, T0 + 2)
    assert model.credits[SUP] == 9 * E // 10 + 9 * R // 10  # 0.9 TAO + 0.9 rao
    assert model.withdraw(SUP) == 9 * E // 10
    assert model.withdraw(TREASURY) == E // 10
    assert model.credits[SUP] == 9 * R // 10 and model.credits[TREASURY] == R // 10
    assert model.owed == model.balance == R and model.books_exact()
    for who in (SUP, TREASURY, PAYER):
        with pytest.raises(M.Revert, match="NothingToWithdraw"):
            model.withdraw(who)


def test_withdraw_to_a_refuser_keeps_the_credit() -> None:
    model = _model()
    job = _delivered(model)
    model.accept(PAYER, job, T0 + 1)
    model.settle(ANYONE, job, T0 + 2)
    with pytest.raises(M.Revert, match="SendFailed"):
        model.withdraw(SUP, accept=False)
    assert model.credits[SUP] == 9 * E and model.books_exact()
    assert model.withdraw(SUP) == 9 * E and model.credits[SUP] == 0 and model.books_exact()


def test_forced_tao_keeps_the_books_and_withdraws_work() -> None:
    model = _model()
    job = _delivered(model)
    model.force_send(3 * R)
    assert model.solvent() and not model.books_exact()  # a surplus owed to no one
    model.accept(PAYER, job, T0 + 1)
    model.settle(ANYONE, job, T0 + 2)
    model.withdraw(SUP)
    model.withdraw(TREASURY)
    assert model.solvent() and model.balance == 3 * R and model.held == model.owed == 0


def test_random_walk_keeps_the_books_exact_and_never_pays_a_stranger() -> None:
    rng = random.Random(31)
    model = _model(max_held=500 * E, fee_bp=1000)
    payers, suppliers = (PAYER, PAYER2), (SUP, SUP2)
    treasuries = {TREASURY}
    jobs: list[str] = []
    now = T0
    values = (F, 1000 * R + 7 * R, E, 10 * E + 3 * R, 100 * E + 37 * R, 150 * E)
    for step in range(600):
        now += rng.randint(0, 40_000)
        job = rng.choice(jobs) if jobs and rng.random() < 0.9 else _ref(rng.randint(10_000, 10_010))
        info = model.jobs.get(job)
        payer = info.payer if info else rng.choice(payers)
        sup = info.supplier if info else rng.choice(suppliers)
        action = rng.choice(["fund", "fund", "deposit", "deliver", "accept", "reject", "answer", "resolve", "settle",
                             "noshow", "expire", "withdraw", "pause", "unpause", "invite", "treasury", "fee", "amounts"])  # fmt: skip
        try:
            if action == "fund":
                p = rng.choice(payers)
                deadline = now + rng.randint(M.MIN_DELIVERY, M.MIN_DELIVERY + M.MAX_DELIVERY // 40)
                jobs.append(model.fund(p, _ref(rng.randint(0, 40)), rng.choice(suppliers), deadline, rng.choice(values), now))
            elif action == "deposit":
                model.post_deposit(sup, job, info.deposit_due if info else R, now)
            elif action == "deliver":
                model.deliver(sup, job, HASH, now)
            elif action == "accept":
                model.accept(payer, job, now)
            elif action == "reject":
                model.reject(payer, job, rng.choice(M.PAYER_SHARES), info.dispute_fee if info else R, now)
            elif action == "answer":
                model.answer(sup, job, rng.choice(M.SUPPLIER_SHARES), now)
            elif action == "resolve":
                seen = info.answered if info else False
                if rng.random() < 0.2:
                    seen = not seen  # now and then a stale read: AnswerChanged
                _resolve(model, job, rng.choice(M.SHARES), seen, now)
            elif action == "settle":
                model.settle(ANYONE, job, now)
            elif action == "noshow":
                model.refund_no_show(ANYONE, job, now)
            elif action == "expire":
                model.expire_dispute(ANYONE, job, now)
            elif action == "withdraw":
                model.withdraw(rng.choice(payers + suppliers + tuple(sorted(treasuries))), accept=rng.random() < 0.9)
            elif action == "pause":
                model.pause(PAUSER)
            elif action == "unpause":
                model.unpause(PAUSER)
            elif action == "invite":
                if rng.random() < 0.03:
                    model.open_to_all_payers(PAUSER)  # one way; AlreadySet after the first time
                else:
                    model.set_invited(PAUSER, PAYER2, rng.random() < 0.7)
            elif action == "treasury":
                lapsed = model.pending_treasury is not None and model.pending_treasury_bars(now) is None
                if model.pending_treasury is None or (lapsed and rng.random() < 0.5):
                    model.propose_treasury(TKEY, rng.choice((TREASURY, NEW_TREASURY, SUP2)), now)  # SUP2: refused while a party
                elif rng.random() < 0.2:
                    model.cancel_treasury(TKEY)
                else:
                    model.apply_treasury(ANYONE, now)
                    treasuries.add(model.treasury)
            elif action == "fee":
                if model.pending_fee is None:
                    model.propose_fee(TKEY, max(M.MIN_FEE_BP, min(M.HARD_MAX_FEE_BP, model.fee_bp + rng.choice((-250, 250)))), now)
                elif rng.random() < 0.2:
                    model.cancel_fee(TKEY)
                else:
                    model.apply_fee(ANYONE, now)
            else:
                if model.pending_amounts is None:
                    model.propose_amounts(TKEY, rng.choice((MIN_THRESH, 50 * E, 100 * E)), rng.choice((E // 10, F)), rng.choice((200 * E, 500 * E)), now)
                elif rng.random() < 0.2:
                    model.cancel_amounts(TKEY)
                else:
                    model.apply_amounts(ANYONE, now)
        except M.Revert as error:
            assert error.name in M.ERRORS, error.name
        assert model.books_exact() and model.solvent(), step
        assert set(model.credits) <= set(payers) | set(suppliers) | treasuries, step
        assert all(job.treasury in treasuries for job in model.jobs.values())
        assert all(v % R == 0 for v in (model.balance,))  # value moves in whole rao only
        assert model.treasury_is_no_party(), step  # C7 complete: the Treasury is never a party of a live job
        barred = model.pending_treasury_bars(now)  # a proposal that can still be applied names no party
        assert barred is None or model.open_jobs.get(barred, 0) == 0, step
        for j in model.jobs.values():  # every job records how its outcome was fixed
            if j.state in (M.FUNDED, M.DELIVERED, M.DISPUTED):
                assert j.closed_by == M.OPEN, step
            elif j.state == M.RESOLVED:
                assert j.closed_by in (M.ACCEPTED, M.VERDICT), step
            elif j.state == M.SETTLED:
                assert j.closed_by in (M.ACCEPTED, M.SILENCE, M.VERDICT, M.EXPIRY), step
            else:
                assert j.state == M.REFUNDED and j.closed_by == M.NO_SHOW, step


# ---------------------------------------------------------------------- (round-4 audits)


def test_a_treasury_change_never_makes_a_party_of_an_open_job_the_treasury() -> None:
    model = _model()
    job = _delivered(model)
    assert model.open_jobs == {PAYER: 1, SUP: 1}
    for party in (PAYER, SUP):
        with pytest.raises(M.Revert, match="RoleAsParty"):
            model.propose_treasury(TKEY, party, T0)  # a payer or Supplier of an open job
    model.accept(PAYER, job, T0 + 1)
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.propose_treasury(TKEY, SUP, T0 + 1)  # decided but not settled: still open
    model.settle(ANYONE, job, T0 + 2)
    assert model.open_jobs == {}
    model.propose_treasury(TKEY, SUP, T0 + 2)  # its jobs are closed: it may become the Treasury
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(PAYER, _ref(2), SUP, T0 + 2 + DAY, E, T0 + 2)  # a proposed Treasury is no party of a new job
    model.open_jobs[SUP] = 1  # the second check in apply_treasury, unreachable through the calls: forced by hand
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.apply_treasury(ANYONE, T0 + 2 + M.NOTICE)
    del model.open_jobs[SUP]
    model.apply_treasury(ANYONE, T0 + 2 + M.NOTICE)
    assert model.treasury == SUP and model.credits[SUP] == 9 * E and model.treasury_is_no_party() and model.books_exact()


def test_a_proposed_treasury_cannot_be_named_as_a_party() -> None:
    model = _model()
    model.set_invited(PAUSER, NEW_TREASURY, True)
    model.propose_treasury(TKEY, NEW_TREASURY, T0)
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(PAYER, _ref(1), NEW_TREASURY, T0 + DAY, E, T0)  # as the Supplier
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(NEW_TREASURY, _ref(1), SUP, T0 + DAY, E, T0)  # as the payer, even invited
    window_end = T0 + M.NOTICE + M.APPLY_WINDOW
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(PAYER, _ref(1), NEW_TREASURY, window_end + DAY, E, window_end)  # the last second of the window
    lapsed = window_end + 1
    model.fund(PAYER, _ref(1), NEW_TREASURY, lapsed + DAY, E, lapsed)  # lapsed: it bars no one
    assert model.open_jobs[NEW_TREASURY] == 1 and model.pending_treasury_bars(lapsed) is None
    with pytest.raises(M.Revert, match="TooLate"):
        model.apply_treasury(ANYONE, lapsed)  # a lapsed proposal is never applied
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.propose_treasury(TKEY, NEW_TREASURY, lapsed)  # a fresh proposal checks its open jobs again
    model.cancel_treasury(TKEY)
    other, third = _addr(0xA6), _addr(0xA7)
    model.propose_treasury(TKEY, other, lapsed)
    model.propose_treasury(TKEY, third, lapsed)  # the replaced proposal frees the first address
    model.fund(PAYER, _ref(2), other, lapsed + DAY, E, lapsed)
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(PAYER, _ref(3), third, lapsed + DAY, E, lapsed)
    assert model.treasury == TREASURY and model.books_exact()


def test_every_job_records_how_it_closed() -> None:
    model = _model()
    ids = [model.fund(PAYER, _ref(200 + i), SUP, T0 + DAY, 10 * E, T0) for i in range(5)]
    assert all(model.jobs[j].closed_by == M.OPEN for j in ids)
    for j in ids[:4]:
        model.deliver(SUP, j, HASH, T0)
    model.accept(PAYER, ids[0], T0 + 1)
    model.reject(PAYER, ids[2], 25, model.jobs[ids[2]].dispute_fee, T0 + 1)
    model.answer(SUP, ids[2], 50, T0 + 2)
    _resolve(model, ids[2], 50, True, T0 + 3)
    model.reject(PAYER, ids[3], 50, model.jobs[ids[3]].dispute_fee, T0 + 1)
    assert (model.jobs[ids[0]].closed_by, model.jobs[ids[2]].closed_by) == (M.ACCEPTED, M.VERDICT)  # decided, not settled
    assert model.open_jobs == {PAYER: 5, SUP: 5}
    later = T0 + 1 + M.DISPUTE + 1
    outs = [model.settle(ANYONE, ids[0], later), model.settle(ANYONE, ids[1], later), model.settle(ANYONE, ids[2], later),
            model.expire_dispute(ANYONE, ids[3], later)]  # fmt: skip
    model.refund_no_show(ANYONE, ids[4], later)
    assert [o["closed_by"] for o in outs] == [M.ACCEPTED, M.SILENCE, M.VERDICT, M.EXPIRY]
    assert [model.jobs[j].closed_by for j in ids] == [M.ACCEPTED, M.SILENCE, M.VERDICT, M.EXPIRY, M.NO_SHOW]
    assert model.open_jobs == {} and model.books_exact()


def test_pauser_calls_never_touch_a_funded_job() -> None:
    rng = random.Random(6509)
    for _ in range(50):
        model = _model()
        job = _delivered(model)
        opened, stopped, invited = False, False, True
        for i in range(8):
            op = rng.randrange(5)
            if op in (0, 1):
                invited = op == 1
                model.set_invited(PAUSER, PAYER, invited)
            elif op == 2:
                if opened:
                    with pytest.raises(M.Revert, match="AlreadySet"):
                        model.open_to_all_payers(PAUSER)  # one way: a second call is refused
                else:
                    model.open_to_all_payers(PAUSER)
                opened = True
            elif op == 3:
                model.pause(PAUSER)
                stopped = True
            else:
                model.unpause(PAUSER)
                stopped = False
            expected = "Paused" if stopped else ("NotInvited" if not (opened or invited) else None)
            try:
                model.fund(PAYER, _ref(100 + i), SUP, T0 + DAY, F, T0)
                got = None
            except M.Revert as error:
                got = error.name
            assert got == expected  # the gate on new jobs follows the pauser's calls exactly
        model.accept(PAYER, job, T0 + 1)
        assert model.settle(ANYONE, job, T0 + 2)["supplier"] == 9 * E and model.books_exact()


# ---------------------------------------------------------------------- (round-5 audits)


def _disputed(model: M.EscrowModel, ref: int = 1) -> str:
    job = _delivered(model, ref=ref)
    model.reject(PAYER, job, 25, model.jobs[job].dispute_fee, T0 + 1)
    return job


def test_the_signed_verdict_matches_the_contracts_typed_data() -> None:
    source = _source()
    assert re.findall(r'keccak256\("(Verdict\([^"]*\))"\)', source) == [M.VERDICT_TYPE]
    assert re.findall(r'keccak256\("(EIP712Domain\([^"]*\))"\)', source) == [M.DOMAIN_TYPE]
    assert f'keccak256("{M.DOMAIN_NAME}")' in source and f'keccak256("{M.DOMAIN_VERSION}")' in source
    assert "0x" + format(M.HALF_N, "X") in source and M.HALF_N == M.SECP_N // 2
    assert "if (uint256(s) > HALF_N) revert BadSignature();" in source and "if (v != 27 && v != 28) revert BadSignature();" in source
    assert "if (signature.length != 65) revert BadSignature();" in source
    assert "if (block.timestamp > deadline) revert VerdictExpired();" in source
    assert 'keccak256(abi.encodePacked("\\x19\\x01", domainSeparator(), structHash))' in source
    assert M.address_of(1) == "0x7e5f4552091a69125d5dfcb7b8c2659029395bdf"  # the well-known address of key 1
    digest = M.keccak256(b"roa")
    sig = _sign(DISPUTE_PK, digest)
    assert M.ecrecover(digest, sig[64], int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:64], "big")) == KEY


def test_anyone_submits_a_verdict_the_dispute_key_signed() -> None:
    model = _model()
    job = _disputed(model)
    after = T0 + 1 + M.ANSWER + 1
    _resolve(model, job, 50, False, after, sender=ANYONE)  # a relayer submits it; the key never sends
    assert model.jobs[job].share == 50 and model.jobs[job].closed_by == M.VERDICT
    model.settle(PAYER, job, after)
    assert KEY not in model.credits and model.books_exact()


def test_a_verdict_not_signed_by_the_dispute_key_is_refused() -> None:
    model = _model()
    job = _disputed(model)
    after = T0 + 1 + M.ANSWER + 1
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        _resolve(model, job, 50, False, after, pk=OTHER_PK)
    deadline = after + DAY
    signed_share = 50
    sig = _sign(DISPUTE_PK, model.verdict_digest(job, signed_share, False, deadline))
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        model.resolve(ANYONE, job, signed_share + 25, False, deadline, sig, after)  # the share changed after signing
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        model.resolve(ANYONE, job, signed_share, True, deadline, sig, after)  # the flag changed after signing
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        model.resolve(ANYONE, job, signed_share, False, deadline + 1, sig, after)  # the deadline changed after signing
    model.resolve(ANYONE, job, signed_share, False, deadline, sig, after)
    assert model.jobs[job].share == 50


def test_a_signed_verdict_is_used_once_and_fits_one_job_only() -> None:
    model = _model()
    a, b = _disputed(model, ref=1), _disputed(model, ref=2)
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    sig = _sign(DISPUTE_PK, model.verdict_digest(a, 50, False, deadline))
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        model.resolve(ANYONE, b, 50, False, deadline, sig, after)  # signed for job a: it does not fit job b
    model.resolve(ANYONE, a, 50, False, deadline, sig, after)
    with pytest.raises(M.Revert, match="BadState"):
        model.resolve(PAYER, a, 50, False, deadline, sig, after)  # a replay: the job is no longer disputed
    model.settle(ANYONE, a, after)
    with pytest.raises(M.Revert, match="BadState"):
        model.resolve(PAYER, a, 50, False, deadline, sig, after)  # nor once it has settled
    with pytest.raises(M.Revert, match="JobExists"):
        model.fund(PAYER, _ref(1), SUP, after + DAY, E, after)  # a job id is never used again
    assert model.jobs[b].state == M.DISPUTED and model.books_exact()


def test_a_verdict_for_another_chain_or_contract_is_refused() -> None:
    model = _model()
    twin = _model(address="0x" + "e6" * 20)
    job, twin_job = _disputed(model), _disputed(twin)
    assert job == twin_job  # the same payer and reference give the same job id in both
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    sig = _sign(DISPUTE_PK, model.verdict_digest(job, 50, False, deadline))
    assert twin.domain_separator() != model.domain_separator()
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        twin.resolve(ANYONE, twin_job, 50, False, deadline, sig, after)
    home = model.chain_id
    model.chain_id = home + 1  # the same contract on another chain
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        model.resolve(ANYONE, job, 50, False, deadline, sig, after)
    model.chain_id = home
    model.resolve(ANYONE, job, 50, False, deadline, sig, after)
    assert twin.jobs[twin_job].state == M.DISPUTED


def test_an_expired_verdict_is_refused() -> None:
    model = _model()
    job = _disputed(model)
    after = T0 + 1 + M.ANSWER + 1
    with pytest.raises(M.Revert, match="VerdictExpired"):
        _resolve(model, job, 50, False, after, deadline=after - 1)
    _resolve(model, job, 50, False, after, deadline=after)  # the deadline second itself still counts
    assert model.jobs[job].state == M.RESOLVED


def test_malformed_or_malleable_signatures_are_refused() -> None:
    model = _model()
    job = _disputed(model)
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    digest = model.verdict_digest(job, 50, False, deadline)
    sig = _sign(DISPUTE_PK, digest)
    r, s, v = sig[:32], int.from_bytes(sig[32:64], "big"), sig[64]
    malleable = r + (M.SECP_N - s).to_bytes(32, "big") + bytes([55 - v])  # (r, n - s) with the other v
    assert M.ecrecover(digest, 55 - v, int.from_bytes(r, "big"), M.SECP_N - s) == KEY  # the precompile accepts it
    for bad in (malleable, sig[:64] + bytes([v - 27]), sig[:64], sig + b"\x00", bytes(32) + sig[32:]):
        with pytest.raises(M.Revert, match="BadSignature"):
            model.resolve(ANYONE, job, 50, False, deadline, bad, after)
    model.resolve(ANYONE, job, 50, False, deadline, sig, after)
    assert model.jobs[job].share == 50


def test_naming_the_intended_treasury_as_a_supplier_delays_the_change() -> None:
    """Known and accepted: the runbook changes the Treasury as pause, propose, unpause."""
    model = _model()
    blocker = model.fund(PAYER2, _ref(1), NEW_TREASURY, T0 + M.MAX_DELIVERY, F, T0)
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.propose_treasury(TKEY, NEW_TREASURY, T0)
    model.pause(PAUSER)
    with pytest.raises(M.Revert, match="Paused"):
        model.fund(PAYER2, _ref(2), NEW_TREASURY, T0 + DAY, F, T0)
    end = T0 + M.MAX_DELIVERY + 1
    model.refund_no_show(ANYONE, blocker, end)
    model.propose_treasury(TKEY, NEW_TREASURY, end)
    model.unpause(PAUSER)
    with pytest.raises(M.Revert, match="RoleAsParty"):
        model.fund(PAYER2, _ref(2), NEW_TREASURY, end + DAY, F, end)
    model.apply_treasury(ANYONE, end + M.NOTICE)
    assert model.treasury == NEW_TREASURY and model.books_exact()


# ---------------------------------------------------------------------- (round-6 audits)


def test_the_dispute_key_must_be_an_account_without_code() -> None:
    """R6 (both audits): the dispute key only signs and ecrecover never returns a contract, so the
    constructor refuses a dispute key that holds code (DisputeKeyNotEoa)."""
    source = _source()
    assert "if (disputeKey_.code.length != 0) revert DisputeKeyNotEoa();" in source
    with pytest.raises(M.Revert, match="DisputeKeyNotEoa"):
        _model(has_code={KEY})
    with pytest.raises(M.Revert, match="DisputeKeyNotEoa"):
        _model(has_code=(KEY.upper().replace("0X", "0x"),))  # the same address in other letters
    model = _model(has_code={PAUSER, TREASURY})  # only the dispute key must be without code
    assert model.dispute_key == KEY


def test_random_signatures_never_resolve() -> None:
    """R6 (both audits): 65 random bytes are refused as malformed (BadSignature) or as another signer
    (NotDisputeKey); half the cases use v = 27 or 28 so that recovery itself runs."""
    rng = random.Random(65)
    model = _model()
    job = _disputed(model)
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    names = set()
    for i in range(80):  # both refusals are reached with near certainty (about 40 cases with v = 27 or 28)
        raw = bytearray(rng.randbytes(65))
        if i % 2:
            raw[64] = 27 + raw[64] % 2
        with pytest.raises(M.Revert) as error:
            model.resolve(ANYONE, job, 50, False, deadline, bytes(raw), after)
        assert error.value.name in ("BadSignature", "NotDisputeKey")
        names.add(error.value.name)
    assert names == {"BadSignature", "NotDisputeKey"}  # both refusals were reached
    assert model.jobs[job].state == M.DISPUTED


def test_any_other_key_or_changed_term_never_resolves() -> None:
    """R6: any other key, or any one term changed after signing (job id, share, flag,
    deadline), never resolves; every variant is derived from the original signed terms (L102)."""
    rng = random.Random(7)
    model = _model()
    job = _disputed(model)
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    sig = _sign(DISPUTE_PK, model.verdict_digest(job, 50, False, deadline))
    variants = []
    for _ in range(4):
        pk = rng.randrange(1, M.SECP_N)
        pk = pk + 1 if pk == DISPUTE_PK else pk
        variants.append((job, 50, False, deadline, _sign(pk, model.verdict_digest(job, 50, False, deadline))))
    for delta in range(1, 5):
        variants.append((job, (50 + 25 * delta) % 125, False, deadline, sig))  # 75, 100, 0, 25
        variants.append((job, 50, False, deadline + rng.randrange(1, DAY), sig))
        variants.append(("0x" + M.keccak256(bytes.fromhex(job[2:]) + bytes([delta])).hex(), 50, False, deadline, sig))
    variants.append((job, 50, True, deadline, sig))
    for variant in variants:
        with pytest.raises(M.Revert, match="NotDisputeKey"):
            model.resolve(ANYONE, *variant, after)
    assert model.jobs[job].state == M.DISPUTED
    model.resolve(ANYONE, job, 50, False, deadline, sig, after)  # the original terms still resolve
    assert model.jobs[job].share == 50


def test_a_signed_verdict_cannot_be_revoked_the_first_submitted_wins() -> None:
    """R6: of two shares signed for one job, the first one submitted is final and
    the other is refused (BadState), in either order; the procedure never signs two shares for a job."""
    for first, second in ((25, 75), (75, 25)):
        model = _model()
        job = _disputed(model)
        after = T0 + 1 + M.ANSWER + 1
        deadline = after + DAY
        sigs = {share: _sign(DISPUTE_PK, model.verdict_digest(job, share, False, deadline)) for share in (25, 75)}
        model.resolve(ANYONE, job, first, False, deadline, sigs[first], after)
        with pytest.raises(M.Revert, match="BadState"):
            model.resolve(SUP, job, second, False, deadline, sigs[second], after)
        assert model.jobs[job].share == first
        model.settle(ANYONE, job, after)
        assert model.books_exact()


def test_the_payer_or_the_supplier_may_submit_the_verdict_itself() -> None:
    """R6: the signed verdict goes to the payer, the Supplier and two relayers at
    the same time; any of them may submit it, and a later copy is refused (BadState)."""
    model = _model()
    a, b = _disputed(model, ref=1), _disputed(model, ref=2)
    after = T0 + 1 + M.ANSWER + 1
    _resolve(model, a, 75, False, after, sender=SUP)
    _resolve(model, b, 25, False, after, sender=PAYER)
    with pytest.raises(M.Revert, match="BadState"):
        _resolve(model, a, 75, False, after, sender=ANYONE)
    assert (model.jobs[a].share, model.jobs[b].share) == (75, 25)
    model.settle(ANYONE, a, after)
    model.settle(ANYONE, b, after)
    assert model.books_exact()


def test_treasury_walk_reaches_every_path() -> None:
    """The Foundry walk test_R6_06_TreasuryWalkReachesEveryPath on the model, with
    its own random numbers. Every step checks the books, the exact open-job count of each address and
    C7; at the end each Treasury path must have run: a proposal applied, a live proposal refused as a
    party, a job funded with a lapsed proposal as Supplier, and a proposal replaced while live."""
    rng = random.Random(6)
    model = _model()
    pool = (SUP, SUP2, _addr(0x6001), _addr(0x6002), _addr(0x6003), TREASURY)  # Suppliers and Treasury candidates
    payers = (PAYER, PAYER2)
    jobs: list[tuple[str, int]] = []  # (job id, delivery deadline)
    hit = {"applied": 0, "refused while live": 0, "funded after a lapse": 0, "replaced while live": 0}
    now = T0
    for step in range(1500):
        now += rng.randrange(3 * DAY)
        action = rng.randrange(8)
        pending = model.pending_treasury[0] if model.pending_treasury is not None else None
        live = model.pending_treasury_bars(now) is not None
        if action < 2:
            q = pending if pending is not None and rng.random() < 0.5 else rng.choice(pool)
            try:
                jobs.append((model.fund(rng.choice(payers), _ref(step + 1), q, now + DAY, E, now), now + DAY))
                if q == pending:
                    assert not live, step
                    hit["funded after a lapse"] += 1
            except M.Revert as error:
                assert error.name == "RoleAsParty" and (q == model.treasury or (q == pending and live)), step
                if q == pending:
                    hit["refused while live"] += 1
        elif action == 2:
            for job, deliver_by in jobs:
                if model.jobs[job].state == M.FUNDED and now > deliver_by:
                    model.refund_no_show(ANYONE, job, now)
        elif action == 3:
            open_jobs = [(job, by) for job, by in jobs if model.jobs[job].state == M.FUNDED]
            if open_jobs:
                job, deliver_by = rng.choice(open_jobs)
                if now <= deliver_by:
                    model.deliver(model.jobs[job].supplier, job, HASH, now)
                    model.accept(model.jobs[job].payer, job, now)
                    model.settle(ANYONE, job, now)
        elif action == 4:
            if pending is None or (not live and rng.random() < 0.5) or (live and rng.random() < 0.25):
                candidate = rng.choice(pool)
                try:
                    model.propose_treasury(TKEY, candidate, now)
                    if live:
                        hit["replaced while live"] += 1
                except M.Revert as error:
                    assert error.name == ("SameAddress" if candidate == model.treasury else "RoleAsParty"), step
        elif action == 5:
            if pending is not None and rng.random() < 0.25:
                model.cancel_treasury(TKEY)
        elif action == 6:
            try:
                model.apply_treasury(ANYONE, now)
                hit["applied"] += 1
            except M.Revert as error:
                assert error.name in ("NothingPending", "NotYet", "TooLate"), step  # never RoleAsParty (C7)
        else:
            who = rng.choice(pool + payers)
            if model.credits.get(who, 0) >= R:
                model.withdraw(who)
        assert model.books_exact() and model.solvent(), step
        assert set(model.credits) <= set(pool) | set(payers), step
        assert model.treasury_is_no_party(), step
        barred = model.pending_treasury_bars(now)
        assert barred is None or model.open_jobs.get(barred, 0) == 0, step
        for who in pool + payers:
            count = sum(1 for job, _ in jobs if model.jobs[job].state == M.FUNDED and who in (model.jobs[job].payer, model.jobs[job].supplier))
            assert model.open_jobs.get(who, 0) == count, step
    assert all(n > 0 for n in hit.values()), hit

# ----------------------------------------------------------------------


def _address_word(address: str) -> bytes:
    return bytes(12) + bytes.fromhex(address[2:])


def test_the_verdict_signs_the_payer_the_supplier_and_the_value() -> None:
    """the signed message names the job's payer, Supplier and value (so the holder's device shows
    who and how much); resolve takes them from the job, never from the caller."""
    assert M.VERDICT_TYPE == ("Verdict(bytes32 jobId,address payer,address supplier,uint256 value,uint8 share,"
                              "bool answeredSeen,uint256 deadline)")  # fmt: skip
    source = _source()
    assert "bytes32 digest = verdictDigest(jobId, job.payer, job.supplier, job.value, share, answeredSeen, deadline);" in source
    assert "if (job.state != State.Disputed) revert BadState();" in source  # the job's state after the signer
    model = _model()
    job = _disputed(model)
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    assert model.job_terms(job) == (PAYER, SUP, 10 * E)
    struct = M.keccak256(M.keccak256(M.VERDICT_TYPE.encode()) + bytes.fromhex(job[2:]) + _address_word(PAYER)
                         + _address_word(SUP) + (10 * E).to_bytes(32, "big") + (50).to_bytes(32, "big") + bytes(32)
                         + deadline.to_bytes(32, "big"))  # fmt: skip
    expected = M.keccak256(b"\x19\x01" + model.domain_separator() + struct)
    assert model.verdict_digest(job, 50, False, deadline) == expected  # an independent build of the struct
    assert model.verdict_digest(job, 50, False, deadline, terms=(PAYER, SUP, 10 * E)) == expected
    assert model.job_terms(_ref(99)) == (M.ZERO, M.ZERO, 0)  # a job id never funded reads as zero terms
    _resolve(model, job, 50, False, after)
    assert model.jobs[job].share == 50 and model.jobs[job].closed_by == M.VERDICT


def test_a_verdict_signed_over_another_payer_supplier_or_value_is_refused() -> None:
    """a verdict signed over another payer, another Supplier or another value (the holder was
    shown the wrong job), or over the terms of another job, is refused (NotDisputeKey); every changed
    term is derived from the original (L102). The verdict over the true terms then resolves."""
    model = _model()
    job = _disputed(model)
    other = model.fund(PAYER2, _ref(1), SUP2, T0 + DAY, 20 * E, T0)
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    payer, sup, value = model.job_terms(job)
    variants = [(_addr(int(payer, 16) ^ 1), sup, value), (payer, _addr(int(sup, 16) ^ 1), value), (payer, sup, value + R),
                (payer, sup, value - R), model.job_terms(other)]  # fmt: skip
    rng = random.Random(6566)
    for _ in range(9):  # any other change: an address with some bits flipped, a value above or below
        field, flip = rng.randrange(3), rng.randrange(1, 2**160)
        terms = [payer, sup, value]
        if field < 2:
            terms[field] = _addr(int(terms[field], 16) ^ flip)
        else:
            terms[2] = value + rng.choice((-1, 1)) * rng.randrange(1, value)
        variants.append(tuple(terms))
    for terms in variants:
        assert terms != (payer, sup, value)
        sig = _sign(DISPUTE_PK, model.verdict_digest(job, 50, False, deadline, terms=terms))
        with pytest.raises(M.Revert, match="NotDisputeKey"):
            model.resolve(ANYONE, job, 50, False, deadline, sig, after)
    assert model.jobs[job].state == M.DISPUTED
    model.resolve(ANYONE, job, 50, False, deadline, _sign(DISPUTE_PK, model.verdict_digest(job, 50, False, deadline)), after)
    assert model.jobs[job].share == 50 and model.jobs[other].state == M.FUNDED and model.books_exact()


def test_a_verdict_for_a_job_id_never_funded_is_refused() -> None:
    """resolve reads a job id that was never funded as zero terms: a verdict signed over other
    terms fails the signature check (NotDisputeKey); one signed over zero terms passes it and is refused
    by the job's state (BadState). The signer is checked before the job, as in the contract."""
    model = _model()
    unknown = M.job_id_of(PAYER2, _ref(1))
    after = T0 + 1 + M.ANSWER + 1
    deadline = after + DAY
    real = _sign(DISPUTE_PK, model.verdict_digest(unknown, 50, False, deadline, terms=(PAYER2, SUP, 10 * E)))
    with pytest.raises(M.Revert, match="NotDisputeKey"):
        model.resolve(ANYONE, unknown, 50, False, deadline, real, after)
    zero = _sign(DISPUTE_PK, model.verdict_digest(unknown, 50, False, deadline))
    with pytest.raises(M.Revert, match="BadState"):
        model.resolve(ANYONE, unknown, 50, False, deadline, zero, after)


# ---------------------------------------------------------------------- RAO-FLOOR-ADAPT


def test_sub_floor_fund_reverts_and_floor_clears() -> None:
    model = _model()
    with pytest.raises(M.Revert, match="NoValue"):
        model.fund(PAYER, _ref(1), SUP, T0 + DAY, 0, T0)
    with pytest.raises(M.Revert, match="NotWholeRao"):
        model.fund(PAYER, _ref(1), SUP, T0 + DAY, F - 1, T0)  # 499,999,999,999 wei
    for sub in (R, 100 * R, F - R):
        with pytest.raises(M.Revert, match="BelowMinCallValue"):
            model.fund(PAYER, _ref(1), SUP, T0 + DAY, sub, T0)
    job = model.fund(PAYER, _ref(1), SUP, T0 + DAY, F, T0)
    assert model.jobs[job].value == F and model.jobs[job].deposit_due == 0
    model.deliver(SUP, job, HASH, T0)
    model.accept(PAYER, job, T0 + 1)
    model.settle(ANYONE, job, T0 + 2)
    assert model.credits == {SUP: 450 * R, TREASURY: 50 * R} and model.books_exact()


def test_fund_time_deposit_invariant_and_safe_threshold_governance() -> None:
    for bad in (0, 100 * R, MIN_THRESH - 1):
        with pytest.raises(M.Revert, match="BadAmount"):
            _model(deposit_threshold=bad)
    model = _model(deposit_threshold=MIN_THRESH, min_dispute_fee=F)
    below = model.fund(PAYER, _ref(1), SUP, T0 + DAY, 24_999 * R, T0)
    assert model.jobs[below].deposit_due == 0
    edge = model.fund(PAYER, _ref(2), SUP, T0 + DAY, 25_000 * R, T0)
    assert model.jobs[edge].deposit_due == F
    model.post_deposit(SUP, edge, F, T0)
    # Defense in depth in fund(): forcing deposit_threshold below safe floor still blocks sub-floor 2% deposits
    model.deposit_threshold = 0
    with pytest.raises(M.Revert, match="BelowMinCallValue"):
        model.fund(PAYER, _ref(3), SUP, T0 + DAY, 24_999 * R, T0)
    ok = model.fund(PAYER, _ref(4), SUP, T0 + DAY, 25_000 * R, T0)
    assert model.jobs[ok].deposit_due == F and model.books_exact()


def test_fund_time_dispute_fee_invariant_and_safe_min_fee_governance() -> None:
    for bad in (0, R, 100 * R, F - R, M.MAX_MIN_DISPUTE_FEE + R):
        with pytest.raises(M.Revert, match="BadAmount"):
            _model(min_dispute_fee=bad)
    for bad in (F - 1, F + 1):
        with pytest.raises(M.Revert, match="NotWholeRao"):
            _model(min_dispute_fee=bad)
    model = _model(deposit_threshold=MIN_THRESH, min_dispute_fee=F)
    job = model.fund(PAYER, _ref(1), SUP, T0 + DAY, F, T0)
    assert model.jobs[job].dispute_fee == F
    model.deliver(SUP, job, HASH, T0)
    model.reject(PAYER, job, 25, F, T0 + 1)
    model.answer(SUP, job, 75, T0 + 2)
    _resolve(model, job, 50, True, T0 + 3)
    model.settle(ANYONE, job, T0 + 4)
    assert model.books_exact()
    # Defense in depth in fund(): forcing min_dispute_fee below F blocks sub-floor disputeFee
    model.min_dispute_fee = 100 * R
    with pytest.raises(M.Revert, match="BelowMinCallValue"):
        model.fund(PAYER, _ref(2), SUP, T0 + DAY, F, T0)
    big = model.fund(PAYER, _ref(3), SUP, T0 + DAY, 10_000 * R, T0)
    assert model.jobs[big].dispute_fee == F and model.books_exact()


def test_safe_max_held_governance_and_apply_amounts_recheck() -> None:
    for bad in (1, R, F - 1):
        with pytest.raises(M.Revert, match="BadAmount"):
            _model(max_held=bad)
    zero_cap = _model(max_held=0)
    with pytest.raises(M.Revert, match="OverCap"):
        zero_cap.fund(PAYER, _ref(1), SUP, T0 + DAY, F, T0)
    model = _model()
    model.propose_amounts(TKEY, MIN_THRESH, F, 0, T0)
    # Defense in depth in apply_amounts(): corrupted pending amounts revert
    model.pending_amounts = (MIN_THRESH, F, 100 * R, T0 + M.NOTICE)
    with pytest.raises(M.Revert, match="BadAmount"):
        model.apply_amounts(ANYONE, T0 + M.NOTICE)
    model.pending_amounts = (MIN_THRESH, F, 0, T0 + M.NOTICE)
    model.apply_amounts(ANYONE, T0 + M.NOTICE)
    assert model.max_held == 0


def test_post_deposit_and_reject_enforce_floor() -> None:
    model = _model()
    job = model.fund(PAYER, _ref(1), SUP, T0 + DAY, 200 * E, T0)
    with pytest.raises(M.Revert, match="WrongValue"):
        model.post_deposit(SUP, job, 100 * R, T0)
    model.jobs[job].deposit_due = F - R  # defense in depth
    with pytest.raises(M.Revert, match="BelowMinCallValue"):
        model.post_deposit(SUP, job, F - R, T0)
    model.jobs[job].deposit_due = 4 * E
    model.post_deposit(SUP, job, 4 * E, T0)
    model.deliver(SUP, job, HASH, T0)
    with pytest.raises(M.Revert, match="WrongValue"):
        model.reject(PAYER, job, 25, 100 * R, T0 + 1)
    model.jobs[job].dispute_fee = F - R  # defense in depth
    with pytest.raises(M.Revert, match="BelowMinCallValue"):
        model.reject(PAYER, job, 25, F - R, T0 + 1)
    model.jobs[job].dispute_fee = 10 * E
    model.reject(PAYER, job, 25, 10 * E, T0 + 1)
    assert model.books_exact()


def test_eoa_and_contract_recipient_withdrawals_with_and_without_chain_floor() -> None:
    # EOA recipients withdraw sub-floor whole-rao credits even when contract_floor=True
    eoa_model = _model()
    job = _delivered(eoa_model, value=F)
    eoa_model.accept(PAYER, job, T0 + 1)
    eoa_model.settle(ANYONE, job, T0 + 2)
    assert eoa_model.withdraw(SUP, contract_floor=True) == 450 * R
    assert eoa_model.withdraw(TREASURY, contract_floor=True) == 50 * R
    assert eoa_model.owed == 0 and eoa_model.books_exact()

    # Accepting contract recipients withdraw above-floor and sub-floor on local EVM (contract_floor=False)
    c_model = _model(has_code=(SUP, TREASURY))
    big = _delivered(c_model, value=E, ref=1)
    c_model.accept(PAYER, big, T0 + 1)
    c_model.settle(ANYONE, big, T0 + 2)
    assert c_model.withdraw(SUP, contract_floor=True) == 9 * E // 10
    assert c_model.withdraw(TREASURY, contract_floor=True) == E // 10
    small = _delivered(c_model, value=F, ref=2)
    c_model.accept(PAYER, small, T0 + 1)
    c_model.settle(ANYONE, small, T0 + 2)
    assert c_model.withdraw(SUP, contract_floor=False) == 450 * R
    assert c_model.withdraw(TREASURY, contract_floor=False) == 50 * R

    # Under contract_floor=True, sub-floor contract withdrawals revert SendFailed preserving credits
    # until accumulated credits reach MIN_CONTRACT_CALL_VALUE
    f_model = _model(has_code=(SUP, TREASURY))
    for i in range(1, 11):
        j = _delivered(f_model, value=F, ref=i)
        f_model.accept(PAYER, j, T0 + 1)
        f_model.settle(ANYONE, j, T0 + 2)
        if i == 1:
            with pytest.raises(M.Revert, match="SendFailed"):
                f_model.withdraw(SUP, contract_floor=True)
            assert f_model.credits[SUP] == 450 * R
        if i == 2:
            assert f_model.withdraw(SUP, contract_floor=True) == 900 * R
        if i < 10:
            with pytest.raises(M.Revert, match="SendFailed"):
                f_model.withdraw(TREASURY, contract_floor=True)
            assert f_model.credits[TREASURY] == i * 50 * R
    assert f_model.withdraw(TREASURY, contract_floor=True) == F
    assert f_model.withdraw(SUP, contract_floor=True) == 3_600 * R
    assert f_model.owed == 0 and f_model.books_exact()
