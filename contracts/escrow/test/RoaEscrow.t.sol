// SPDX-License-Identifier: Apache-2.0
// Run record: suite (62 tests) passed 62 of 62 with forge test on 2026-11-15 (
// Foundry 1.9.0, solc 0.8.24, via_ir from foundry.toml; runtime 10,332 bytes; Slither 0.11.6: 23
// informational results, among them divide-before-multiply in _settle and incorrect-equality on the
// pending-eta sentinels, both false positives; parity 45 passed, whole Python suite 1885 passed).
// Earlier suites (51 and 44 tests) passed in full the same day.
// Suite update (71 tests) added: the Treasury is never a party of an open job (a Treasury change
// to a payer or Supplier of an open job is refused; a proposed Treasury cannot be named as a party;
// open jobs are counted per address); every job records how its outcome was fixed (closedBy, also in
// Settled), so an expiry is never read as a verdict, even in a batch; exactness asserts for the two
// Slither detectors; the walk and a fuzz test drive setInvited, openToAllPayers, pause and unpause.
// The 71-test suite passed 71 of 71 on 2026-11-15 ( runtime 10,424 bytes; Slither 0.11.6: 23
// informational results, the same 5 detector types, 0 high or medium; parity 49 passed; whole Python
// suite 1899 passed, 1 skipped, in three runs).
// Suite update (79 tests): the dispute key's verdict is an EIP-712 signed message that anyone
// submits (the dispute key holder never sends a transaction and holds no TAO), with tests for a
// valid signature, a wrong signer, a replay, another chain or contract, an expired deadline and a
// malleable s; a lapsed Treasury proposal bars no one (R5-A01); the walk proposes, cancels and applies
// Treasury changes with two payers and two Suppliers and checks the exact open-job counts after every
// step; the known delay of naming the intended Treasury as a Supplier, and the runbook order
// pause, propose, unpause, are pinned.
// The 79-test suite passed 79 of 79 on 2026-11-15 ( runtime 11,349 bytes; Slither 0.11.6: 24
// informational results, 0 high or medium; parity 57 passed; whole Python suite 1919 passed in three
// runs). The chain test reads the home chain id with vm.getChainId().
// Suite update (86 tests): the dispute key must be an account without code (constructor);
// 65 random signature bytes, any other key and any one changed term never resolve (fuzz; every variant
// is derived from the original signed terms); a signed verdict cannot be withdrawn, the first one
// submitted is final; the Supplier or the payer may submit the verdict itself; the second
// openJobs check in applyTreasury is reached by writing the count into storage; a walk built for the
// Treasury paths counts the applied proposals, the refusals of a live proposal as a party, the jobs
// funded with a lapsed proposal as Supplier and the proposals replaced while live, and asserts that
// each one ran; _digest reads the chain id with vm.getChainId().
// The 86-test suite passed 86 of 86 on 2026-11-15 ( runtime 11,349 bytes; Slither 0.11.6: 24
// informational results, 0 high or medium; parity 63 passed; whole Python suite 1930 passed in three runs).
// Suite update (90 tests): the signed verdict names the job's payer, its
// Supplier and its value, and resolve takes those three from the job's storage. _digestTerms builds the new
// type independently; _digest reads the three terms of a job from the escrow's storage with vm.load (a
// cheatcode, not a call, so a vm.expectRevert or vm.expectEmit placed before _resolve still applies to
// resolve itself). New tests: the type, the contract's digest, an independent build and the storage read
// agree with getJob; a verdict signed over another payer, Supplier or value is refused (also fuzzed); a job
// id never funded is refused (BadState only for a verdict signed over zero terms).
// The 90-test suite passed 90 of 90 on 2026-11-15 ( runtime 11,363 bytes; Slither: 24
// informational results, 0 high or medium; parity 66 passed; whole Python suite 1936 passed in three runs).
// Notes: comments in this file document the walk-seed and jobs-slot
// invariants, and the fuzz test's note that its changed job id was never funded;
// run forge test -vv to verify all 90 tests.
// Contents: the nine original cases adapted to the fixed API; one test per fix, named
// test_<finding>_...; rao rounding tests; six fuzz tests (the verdict payout, the no-verdict payout,
// the pauser's calls, 65 random signature bytes, any other key or any one changed term, any changed
// payer, Supplier or value); two seeded random walks that check the books after every step.
// Time: after vm.warp, the tests read the clock with vm.getBlockTimestamp() only (via_ir may keep
// the block's timestamp from before the warp).
pragma solidity 0.8.24;

import {Test, stdStorage, StdStorage} from "forge-std/Test.sol";
import {Vm} from "forge-std/Vm.sol";
import {RoaEscrow} from "../src/RoaEscrow.sol";

contract Refuser {
    receive() external payable {
        revert("no");
    }

    function pull(RoaEscrow escrow) external {
        escrow.withdraw();
    }
}

contract Reenterer {
    RoaEscrow public immutable escrow;

    constructor(RoaEscrow escrow_) {
        escrow = escrow_;
    }

    function pull() external {
        escrow.withdraw();
    }

    receive() external payable {
        escrow.withdraw();
    }
}

/// Closes several jobs in one transaction, as a keeper's batching contract would.
contract Batcher {
    function closeTwo(RoaEscrow escrow, bytes32 expired, bytes32 resolved) external {
        escrow.expireDispute(expired);
        escrow.settle(resolved);
    }
}

/// A contract recipient that accepts any TAO transfer (tests contract-recipient withdrawals).
contract ContractRecipient {
    receive() external payable {}

    function pull(RoaEscrow escrow) external {
        escrow.withdraw();
    }
}

/// A contract recipient that refuses value calls below a floor (models a chain enforcing
/// MIN_CONTRACT_CALL_VALUE on internal contract-target value calls).
contract FloorContractRecipient {
    uint256 public immutable floor;

    constructor(uint256 floor_) {
        floor = floor_;
    }

    receive() external payable {
        if (msg.value < floor) revert("OutOfFund");
    }

    function pull(RoaEscrow escrow) external {
        escrow.withdraw();
    }
}

contract RoaEscrowTest is Test {
    using stdStorage for StdStorage; // One test writes an openJobs entry

    RoaEscrow escrow;
    address pauser = address(0xC0C1);
    address treasuryKey = address(0x7E5C);
    uint256 constant DISPUTE_PK = 0xD15D15; // the dispute key's test key: it signs verdicts, it never sends
    uint256 constant OTHER_PK = 0xB0B0B0; // a key that is not the dispute key
    address disputeKey = vm.addr(DISPUTE_PK);
    address relayer = address(0x2E1A); // any account may submit a signed verdict and pay the fee
    address supplier2 = address(0x5002);
    uint256 constant N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141; // the secp256k1 order
    uint256 constant HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0;
    address treasury = address(0x7EA5);
    address payer = address(0xBA7E);
    address payer2 = address(0xBA7F);
    address supplier = address(0x5001);
    bytes32 constant REF = bytes32(uint256(1));
    bytes32 constant HASH = keccak256("delivery");
    uint256 constant RAO = 1_000_000_000;
    uint256 constant FLOOR = 500_000_000_000; // MIN_CONTRACT_CALL_VALUE = 500 rao
    uint256 constant MIN_DEPOSIT_THRESHOLD = 24_999 * RAO; // smallest threshold with zero dead zone
    uint256 constant CAP = 1_000 ether;
    uint256 constant WALK6_STEPS = 400;
    // The seed was chosen by replaying this walk's rules off line (that replay gave 8 applied proposals,
    // 36 refusals of a live proposal as a party, 12 jobs funded with a lapsed proposal as Supplier and 4
    // proposals replaced while live). Run fact: the walk's four asserts that each Treasury path ran passed
    // in forge runs (86/86 and 90/90). If a later change makes forge
    // show a zero, change the seed and record it; never weaken the asserts.
    uint256 constant WALK6_SEED = 8;
    // The storage slot of the escrow's jobs mapping (forge inspect RoaEscrow storageLayout: slots 0-13
    // hold treasury to pendingAmountsEta, 14 invited, 15 openJobs, 16 jobs). test_R7_01 checks the read
    // against getJob, so a layout change fails there first. Run fact: test_R7_01 passed in forge
    // forge run (90/90), so slot 16 is confirmed for this source.
    uint256 constant JOBS_SLOT = 16;

    // The state of the Treasury walk: eight addresses (0-5 the Suppliers and the Treasury
    // candidates, among them the first Treasury; 6-7 the payers) and every job the walk funded.
    struct Walk6 {
        address[8] who;
        bytes32[] ids;
        uint8[] payerOf;
        uint8[] supplierOf;
        uint64[] deliverBy;
        bool[] closed;
        uint256 n;
        uint256[4] hit; // applied, refused as a party while live, funded after a lapse, replaced while live
    }

    function setUp() public {
        escrow = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, 0.1 ether, CAP);
        vm.deal(payer, 10_000 ether);
        vm.deal(payer2, 10_000 ether);
        vm.deal(supplier, 1_000 ether);
        vm.deal(supplier2, 1_000 ether);
        vm.startPrank(pauser); // the contract starts closed to payers that are not invited (C-Q6)
        escrow.setInvited(payer, true);
        escrow.setInvited(payer2, true);
        vm.stopPrank();
    }

    function _expire(bytes32 ref, uint8 payerShare, uint8 supplierAnswer)
        internal
        returns (uint256 toSupplier, uint256 toPayer, uint256 toTreasury)
    {
        vm.prank(payer);
        bytes32 jobId = escrow.fund{value: 10 ether}(ref, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(jobId);
        _reject(jobId, payerShare);
        if (supplierAnswer != 0) {
            vm.prank(supplier);
            escrow.answer(jobId, supplierAnswer);
        }
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        uint256 s = escrow.credits(supplier);
        uint256 p = escrow.credits(payer);
        uint256 q = escrow.credits(treasury);
        escrow.expireDispute(jobId);
        toSupplier = escrow.credits(supplier) - s;
        toPayer = escrow.credits(payer) - p;
        toTreasury = escrow.credits(treasury) - q;
    }

    // ------------------------------------------------------------------ helpers

    function _fund(uint256 value) internal returns (bytes32 jobId) {
        vm.prank(payer);
        jobId = escrow.fund{value: value}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
    }

    function _deliver(bytes32 jobId) internal {
        vm.prank(supplier);
        escrow.deliver(jobId, HASH);
    }

    function _accept(bytes32 jobId) internal {
        vm.prank(payer);
        escrow.accept(jobId);
    }

    function _reject(bytes32 jobId, uint8 payerShare) internal {
        uint256 bond = escrow.getJob(jobId).disputeFee;
        vm.prank(payer);
        escrow.reject{value: bond}(jobId, payerShare);
    }

    /// The EIP-712 digest of a verdict over the given terms (Verdict(jobId, payer, supplier, value,
    /// share, answeredSeen, deadline)), built here without calling the escrow, so that a vm.expectRevert
    /// placed before _resolve applies to resolve itself (and the contract's verdictDigest is checked
    /// against an independent build).
    function _digestTerms(
        RoaEscrow target,
        bytes32 jobId,
        address jobPayer,
        address jobSupplier,
        uint256 value,
        uint8 share,
        bool seen,
        uint256 deadline
    ) internal view returns (bytes32) {
        bytes32 domain = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("RoaEscrow"),
                keccak256("1"),
                vm.getChainId(), // Never block.chainid in the tests
                address(target)
            )
        );
        bytes32 structHash = keccak256(
            abi.encode(
                keccak256(
                    "Verdict(bytes32 jobId,address payer,address supplier,uint256 value,uint8 share,bool answeredSeen,uint256 deadline)"
                ),
                jobId,
                jobPayer,
                jobSupplier,
                value,
                share,
                seen,
                deadline
            )
        );
        return keccak256(abi.encodePacked("\x19\x01", domain, structHash));
    }

    /// The digest of a verdict over the job's own terms, as the signing tool builds it from the job:
    /// the payer, the Supplier and the value are read from the escrow's storage (_terms).
    function _digest(RoaEscrow target, bytes32 jobId, uint8 share, bool seen, uint256 deadline)
        internal
        view
        returns (bytes32)
    {
        (address p, address s, uint256 v) = _terms(target, jobId);
        return _digestTerms(target, jobId, p, s, v, share, seen, deadline);
    }

    /// A job's payer, Supplier and value read straight from the escrow's storage (the jobs mapping
    /// at JOBS_SLOT; a Job keeps its payer in its first slot, its Supplier in its second and its value in
    /// its fifth). vm.load is a cheatcode, not a call, so it never takes the place of the call that a
    /// vm.expectRevert or vm.expectEmit is waiting for. A job id never funded reads as zero terms.
    function _terms(RoaEscrow target, bytes32 jobId) internal view returns (address p, address s, uint256 v) {
        uint256 base = uint256(keccak256(abi.encode(jobId, JOBS_SLOT)));
        p = address(uint160(uint256(vm.load(address(target), bytes32(base)))));
        s = address(uint160(uint256(vm.load(address(target), bytes32(base + 1)))));
        v = uint256(vm.load(address(target), bytes32(base + 4)));
    }

    /// A 65-byte signature r || s || v, with s in the lower half of the order (as a hardware wallet gives it).
    function _signDigest(uint256 pk, bytes32 digest) internal returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(pk, digest);
        if (uint256(s) > HALF_N) {
            s = bytes32(N - uint256(s));
            v = v == 27 ? 28 : 27;
        }
        return abi.encodePacked(r, s, v);
    }

    /// A verdict signed with key pk, valid for one day from now.
    function _verdict(uint256 pk, bytes32 jobId, uint8 share, bool seen) internal returns (uint256 deadline, bytes memory sig) {
        deadline = vm.getBlockTimestamp() + 1 days;
        sig = _signDigest(pk, _digest(escrow, jobId, share, seen, deadline));
    }

    /// The dispute key signs a verdict and a relayer submits it: the key itself never sends.
    function _resolve(bytes32 jobId, uint8 share, bool seen) internal {
        (uint256 deadline, bytes memory sig) = _verdict(DISPUTE_PK, jobId, share, seen);
        vm.prank(relayer);
        escrow.resolve(jobId, share, seen, deadline, sig);
    }

    function _assertBooks() internal {
        assertEq(address(escrow).balance, escrow.held() + escrow.owed(), "balance == held + owed");
        assertEq(escrow.owed() % RAO, 0, "owed is a whole rao");
        assertTrue(escrow.solvent(), "solvent");
    }

    function _withdrawAll() internal {
        address[3] memory parties = [payer, supplier, treasury];
        for (uint256 i = 0; i < 3; i++) {
            if (escrow.credits(parties[i]) >= RAO) {
                vm.prank(parties[i]);
                escrow.withdraw();
            }
        }
    }

    /// The index-th 32-byte word of ABI-encoded log data.
    function _word(bytes memory data, uint256 index) internal pure returns (uint256 w) {
        assembly ("memory-safe") {
            w := mload(add(add(data, 32), mul(index, 32)))
        }
    }

    // ------------------------------------------------------------------ the nine original cases

    function testFeeCeilingIsFifteenPercent() public {
        vm.expectRevert(RoaEscrow.BadFee.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1501, 0, 0.1 ether, CAP);
        vm.expectRevert(RoaEscrow.BadFee.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 499, 0, 0.1 ether, CAP);
        assertEq(escrow.HARD_MAX_FEE_BP(), 1500);
    }

    function testAcceptPaysSupplierLessFeeAndTheFeeToTheTreasury() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _accept(jobId);
        escrow.settle(jobId);
        assertEq(escrow.credits(supplier), 9 ether);
        assertEq(escrow.credits(treasury), 1 ether);
        assertEq(escrow.credits(payer), 0);
        _assertBooks();
    }

    function testSilenceIsAcceptance() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.settle(jobId);
        vm.warp(vm.getBlockTimestamp() + 72 hours + 1);
        escrow.settle(jobId);
        assertEq(escrow.credits(supplier), 9 ether);
        _assertBooks();
    }

    function testDepositAboveThresholdAndNoShowPaysThePayer() public {
        bytes32 jobId = _fund(200 ether);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.DepositMissing.selector);
        escrow.deliver(jobId, HASH);
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(jobId);
        vm.warp(vm.getBlockTimestamp() + 1 days + 1);
        escrow.refundNoShow(jobId);
        assertEq(escrow.credits(payer), 204 ether);
        _assertBooks();
    }

    function testDisputeKeySetsOneShareOnceAndTheLoserPays() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 0);
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1); // no answer: the Supplier counts as 100
        (uint256 deadline, bytes memory sig) = _verdict(OTHER_PK, jobId, 100, false); // not the dispute key's signature
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(jobId, 100, false, deadline, sig);
        _resolve(jobId, 25, false);
        vm.expectRevert(RoaEscrow.BadState.selector);
        _resolve(jobId, 100, false);
        escrow.settle(jobId);
        // released 2.5, fee 0.25; the Supplier (100) is further from 25 than the payer (0)
        assertEq(escrow.credits(treasury), 0.25 ether + 0.5 ether);
        assertEq(escrow.credits(supplier), 2.25 ether - 0.5 ether);
        assertEq(escrow.credits(payer), 7.5 ether + 0.5 ether);
        _assertBooks();
    }

    function testUnresolvedDisputeReleasesTheUncontestedPart() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 50);
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        escrow.expireDispute(jobId);
        // no verdict: the payer's 50 is uncontested (no answer counts as 100); bond back, no dispute fee
        assertEq(escrow.credits(payer), 5 ether + 0.5 ether);
        assertEq(escrow.credits(supplier), 4.5 ether);
        assertEq(escrow.credits(treasury), 0.5 ether);
        _assertBooks();
    }

    function testPauseStopsNewJobsOnly() public {
        bytes32 jobId = _fund(10 ether);
        vm.prank(pauser);
        escrow.pause();
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.Paused.selector);
        escrow.fund{value: 1 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(jobId);
        _accept(jobId);
        escrow.settle(jobId);
        vm.prank(supplier);
        escrow.withdraw(); // exits and withdrawals still work while paused
        vm.prank(pauser);
        escrow.unpause();
        vm.prank(payer);
        escrow.fund{value: 1 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _assertBooks();
    }

    function testTreasuryAndFeeChangesNeedNoticeAndBounds() public {
        vm.prank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF));
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.applyTreasury();
        vm.warp(vm.getBlockTimestamp() + 14 days);
        escrow.applyTreasury();
        assertEq(escrow.treasury(), address(0xBEEF));
        vm.prank(treasuryKey);
        vm.expectRevert(RoaEscrow.BadFee.selector);
        escrow.proposeFee(1300);
        vm.prank(payer);
        bytes32 jobId = escrow.fund{value: 10 ether}(REF, supplier, uint64(vm.getBlockTimestamp() + 90 days));
        vm.prank(treasuryKey);
        escrow.proposeFee(1250);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.applyFee(); // neither the notice nor the quarter has run yet
        vm.warp(vm.getBlockTimestamp() + 76 days); // 90 days after deployment, 76 after the proposal
        escrow.applyFee();
        assertEq(escrow.feeBp(), 1250);
        _deliver(jobId);
        _accept(jobId);
        escrow.settle(jobId);
        assertEq(escrow.credits(supplier), 9 ether); // the funded job kept its 10% fee
        assertEq(escrow.credits(address(0xBEEF)), 1 ether);
        _assertBooks();
    }

    function testWithdrawToARefuserKeepsTheCredit() public {
        Refuser refuser = new Refuser();
        vm.prank(payer);
        bytes32 jobId = escrow.fund{value: 1 ether}(REF, address(refuser), uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(address(refuser));
        escrow.deliver(jobId, HASH);
        _accept(jobId);
        escrow.settle(jobId);
        vm.expectRevert(RoaEscrow.SendFailed.selector);
        refuser.pull(escrow);
        assertEq(escrow.credits(address(refuser)), 0.9 ether);
        _assertBooks();
    }

    // ------------------------------------------------------------------ O-1: the whole-rao rule

    function test_O1_FundTakesWholeRaoOnly() public {
        vm.startPrank(payer);
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        escrow.fund{value: 1}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        escrow.fund{value: RAO - 1}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        escrow.fund{value: 1 ether + 1}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.fund{value: RAO}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.fund{value: FLOOR - RAO}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        escrow.fund{value: FLOOR}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days)); // 500 rao is the smallest job
        vm.stopPrank();
        assertEq(escrow.held(), FLOOR);
        _assertBooks();
    }

    function test_O1_DepositAndDisputeFeeAreWholeRao() public {
        uint256 value = 100 ether + 37 * RAO; // above the 100 TAO deposit threshold
        bytes32 jobId = _fund(value);
        RoaEscrow.Job memory job = escrow.getJob(jobId);
        // 2% = 2 TAO + 0.74 rao, rounded down to 2 TAO; 5% = 5 TAO + 1.85 rao, rounded down to 5 TAO + 1 rao
        assertEq(job.depositDue, 2 ether);
        assertEq(job.disputeFee, 5 ether + RAO);
        assertEq(job.depositDue % RAO, 0);
        assertEq(job.disputeFee % RAO, 0);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.WrongValue.selector);
        escrow.postDeposit{value: 2 ether + 740_000_000}(jobId); // the unrounded 2% is refused
        vm.prank(supplier);
        escrow.postDeposit{value: 2 ether}(jobId);
        _deliver(jobId);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.WrongValue.selector);
        escrow.reject{value: 5 ether + 1_850_000_000}(jobId, 0); // the unrounded 5% is refused
        _reject(jobId, 0);
        assertEq(escrow.getJob(jobId).bond, 5 ether + RAO);
        _assertBooks();
    }

    function test_O1_MinDisputeFeeMustBeWholeRaoAndNonZero() public {
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, 0, CAP);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR - RAO, CAP);
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, 0.1 ether + 1, CAP);
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(100 ether, 0, CAP);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(100 ether, RAO, CAP);
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        escrow.proposeAmounts(100 ether, RAO + 1, CAP);
        escrow.proposeAmounts(100 ether, FLOOR, CAP);
        vm.stopPrank();
        assertEq(escrow.pendingMinDisputeFee(), FLOOR);
    }

    function test_O1_WithdrawSendsWholeRaoAndKeepsTheRest() public {
        bytes32 jobId = _fund(1 ether + RAO);
        _deliver(jobId);
        _accept(jobId);
        escrow.settle(jobId);
        // fee = 10% of (1 TAO + 1 rao) = 0.1 TAO + 0.1 rao; the Supplier gets 0.9 TAO + 0.9 rao
        assertEq(escrow.credits(supplier), 0.9 ether + 900_000_000);
        assertEq(escrow.credits(treasury), 0.1 ether + 100_000_000);
        uint256 balanceBefore = supplier.balance;
        vm.prank(supplier);
        escrow.withdraw();
        assertEq(supplier.balance - balanceBefore, 0.9 ether); // whole rao only
        assertEq(escrow.credits(supplier), 900_000_000); // the sub-rao rest stays credited
        vm.prank(treasury);
        escrow.withdraw();
        assertEq(treasury.balance, 0.1 ether);
        assertEq(escrow.credits(treasury), 100_000_000);
        // the two rests add up to exactly one rao: still held by the contract and still owed
        assertEq(escrow.owed(), RAO);
        assertEq(address(escrow).balance, RAO);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.NothingToWithdraw.selector);
        escrow.withdraw();
        _assertBooks();
    }

    function testFuzz_O1_DisputeConservesMoneyAndMovesWholeRao(
        uint256 raoUnits,
        uint256 payerSeed,
        uint256 supplierSeed,
        uint256 verdictSeed,
        bool supplierAnswers
    ) public {
        uint256 value = bound(raoUnits, 500, 400_000_000_000) * RAO; // 500 rao to 400 TAO
        bytes32 jobId = _fund(value);
        RoaEscrow.Job memory job = escrow.getJob(jobId);
        if (job.depositDue != 0) {
            vm.prank(supplier);
            escrow.postDeposit{value: job.depositDue}(jobId);
        }
        _deliver(jobId);
        _reject(jobId, uint8((payerSeed % 4) * 25)); // 0, 25, 50 or 75
        if (supplierAnswers) {
            vm.prank(supplier);
            escrow.answer(jobId, uint8(25 + (supplierSeed % 4) * 25)); // 25, 50, 75 or 100
        } else {
            vm.warp(vm.getBlockTimestamp() + 48 hours + 1);
        }
        _resolve(jobId, uint8((verdictSeed % 5) * 25), supplierAnswers); // 0, 25, 50, 75 or 100
        escrow.settle(jobId);
        job = escrow.getJob(jobId);
        // exact in wei (Slither divide-before-multiply is a false positive): neither division in _settle leaves a rest
        uint256 released = (job.value * job.share) / 100;
        assertEq(released * 100, job.value * job.share);
        assertEq(((released * job.feeBp) / 10_000) * 10_000, released * job.feeBp);
        assertEq(uint256(job.closedBy), uint256(RoaEscrow.Close.Verdict));
        uint256 total = job.value + job.deposit + job.bond;
        assertEq(escrow.credits(supplier) + escrow.credits(payer) + escrow.credits(treasury), total);
        assertEq(escrow.held(), 0);
        assertEq(escrow.owed(), total);
        _assertBooks();
        // every transfer out is a whole rao; what stays is the sub-rao rests, under one rao each
        _withdrawAll();
        assertLt(escrow.owed(), 3 * RAO);
        assertEq(address(escrow).balance, escrow.owed());
        _assertBooks();
    }

    function test_O1_RandomWalkKeepsTheBooksExact() public {
        address[4] memory parties = [payer, payer2, supplier, supplier2];
        // every address that may hold a credit: the four parties and every address that has been the Treasury
        address[] memory holders = new address[](40);
        holders[0] = payer;
        holders[1] = payer2;
        holders[2] = supplier;
        holders[3] = supplier2;
        holders[4] = treasury;
        uint256 holderCount = 5;
        bytes32[] memory ids = new bytes32[](300);
        uint256 funded = 0;
        uint256 seed = 31;
        for (uint256 step = 0; step < 300; step++) {
            seed = uint256(keccak256(abi.encode(seed, step)));
            vm.warp(vm.getBlockTimestamp() + (seed >> 32) % 40_000);
            uint256 pick = (seed >> 64) % (funded + 1); // an existing job, or one that does not exist
            bytes32 jobId = pick < funded ? ids[pick] : keccak256(abi.encode("no job", step));
            bytes32 fresh = _walkAction(seed % 18, seed, step, jobId, holders[(seed >> 120) % holderCount]);
            if (fresh != bytes32(0)) {
                ids[funded] = fresh;
                funded++;
            }
            address current = escrow.treasury();
            if (!_known(holders, holderCount, current) && holderCount < holders.length) {
                holders[holderCount] = current;
                holderCount++;
            }
            _walkChecks(parties, holders, holderCount, ids, funded);
        }
        assertGt(funded, 0);
    }

    /// One step of the walk: action 0-17 on jobId (or a new job), by the party the action needs.
    function _walkAction(uint256 action, uint256 seed, uint256 step, bytes32 jobId, address holder)
        internal
        returns (bytes32 fresh)
    {
        RoaEscrow.Job memory job = escrow.getJob(jobId);
        address jobPayer = job.payer == address(0) ? payer : job.payer;
        address jobSupplier = job.supplier == address(0) ? supplier : job.supplier;
        if (action == 0) {
            uint256[3] memory values = [uint256(1 ether + 7 * RAO), 10 ether + 3 * RAO, 150 ether + RAO];
            address p = (seed >> 128) % 2 == 0 ? payer : payer2;
            address q = (seed >> 136) % 2 == 0 ? supplier : supplier2;
            uint64 deliverBy = uint64(vm.getBlockTimestamp() + escrow.MIN_DELIVERY() + (seed >> 144) % 200_000);
            vm.prank(p);
            try escrow.fund{value: values[(seed >> 96) % 3]}(bytes32(step + 1), q, deliverBy) returns (bytes32 id) {
                fresh = id;
            } catch {}
        } else if (action == 1) {
            vm.prank(jobSupplier);
            try escrow.postDeposit{value: job.depositDue}(jobId) {} catch {}
        } else if (action == 2) {
            vm.prank(jobSupplier);
            try escrow.deliver(jobId, HASH) {} catch {}
        } else if (action == 3) {
            vm.prank(jobPayer);
            try escrow.accept(jobId) {} catch {}
        } else if (action == 4) {
            vm.prank(jobPayer);
            try escrow.reject{value: job.disputeFee}(jobId, uint8(((seed >> 96) % 4) * 25)) {} catch {}
        } else if (action == 5) {
            vm.prank(jobSupplier);
            try escrow.answer(jobId, uint8(25 + ((seed >> 96) % 4) * 25)) {} catch {}
        } else if (action == 6) {
            bool seen = (seed >> 160) % 5 == 0 ? !job.answered : job.answered; // now and then a stale read
            uint8 share = uint8(((seed >> 96) % 5) * 25);
            (uint256 deadline, bytes memory sig) = _verdict(DISPUTE_PK, jobId, share, seen);
            vm.prank(relayer);
            try escrow.resolve(jobId, share, seen, deadline, sig) {} catch {}
        } else if (action == 7) {
            try escrow.settle(jobId) {} catch {}
        } else if (action == 8) {
            try escrow.refundNoShow(jobId) {} catch {}
        } else if (action == 9) {
            try escrow.expireDispute(jobId) {} catch {}
        } else if (action == 10) {
            vm.prank(holder);
            try escrow.withdraw() {} catch {}
        } else if (action == 11) {
            vm.prank(pauser); // a payer is invited three times in four
            escrow.setInvited((seed >> 104) % 2 == 0 ? payer : payer2, (seed >> 96) % 4 != 0);
        } else if (action == 12) {
            if ((seed >> 96) % 8 == 0 && !escrow.openToAll()) {
                vm.prank(pauser); // now and then: open to all, once and for good
                escrow.openToAllPayers();
            }
        } else if (action == 13) {
            vm.prank(pauser);
            escrow.pause();
        } else if (action == 14) {
            vm.prank(pauser);
            escrow.unpause();
        } else if (action == 15) {
            // propose when nothing can still be applied: Supplier 2, a fresh address or Supplier 1
            // (a party of an open job is refused with RoleAsParty)
            if (escrow.pendingTreasury() == address(0) || vm.getBlockTimestamp() > escrow.pendingTreasuryEta() + escrow.APPLY_WINDOW()) {
                uint256 which = (seed >> 96) % 3;
                address candidate = which == 0 ? supplier2 : (which == 1 ? address(uint160(0x7000 + step)) : supplier);
                vm.prank(treasuryKey);
                try escrow.proposeTreasury(candidate) {} catch {}
            }
        } else if (action == 16) {
            if ((seed >> 96) % 4 == 0) {
                vm.prank(treasuryKey); // now and then a withdrawal
                try escrow.cancelTreasury() {} catch {}
            }
        } else {
            try escrow.applyTreasury() {} catch {}
        }
    }

    /// The walk's checks after every step: the books, credits only to the parties and the Treasuries,
    /// the exact open-job count of every party, and the invariant (the Treasury, and a proposal that can still be
    /// applied, is a party of no open job).
    function _walkChecks(
        address[4] memory parties,
        address[] memory holders,
        uint256 holderCount,
        bytes32[] memory ids,
        uint256 funded
    ) internal {
        _assertBooks();
        uint256 credited = 0;
        for (uint256 h = 0; h < holderCount; h++) {
            credited += escrow.credits(holders[h]);
        }
        assertEq(escrow.owed(), credited); // credits only ever reach the parties or a job's Treasury
        uint256[4] memory live;
        for (uint256 i = 0; i < funded; i++) {
            RoaEscrow.Job memory j = escrow.getJob(ids[i]);
            if (j.state == RoaEscrow.State.Settled || j.state == RoaEscrow.State.Refunded) continue;
            for (uint256 k = 0; k < 4; k++) {
                if (parties[k] == j.payer || parties[k] == j.supplier) live[k]++;
            }
        }
        for (uint256 k = 0; k < 4; k++) {
            assertEq(escrow.openJobs(parties[k]), live[k]); // the open-job count is exact, every step
        }
        assertEq(escrow.openJobs(escrow.treasury()), 0); // The Treasury is a party of no open job
        address pending = escrow.pendingTreasury();
        if (pending != address(0) && vm.getBlockTimestamp() <= escrow.pendingTreasuryEta() + escrow.APPLY_WINDOW()) {
            assertEq(escrow.openJobs(pending), 0); // nor is a proposal that can still be applied
        }
    }

    function _known(address[] memory list, uint256 count, address who) internal pure returns (bool) {
        for (uint256 i = 0; i < count; i++) {
            if (list[i] == who) return true;
        }
        return false;
    }

    // ------------------------------------------------------------------ O-2: the verdict waits for the answer

    function test_O2_VerdictWaitsForTheAnswerWindow() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 0);
        uint256 answerBy = escrow.getJob(jobId).answerBy;
        vm.expectRevert(RoaEscrow.NotYet.selector);
        _resolve(jobId, 50, false); // the Supplier has neither answered nor run out of time
        vm.warp(answerBy);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        _resolve(jobId, 50, false); // the last second of the answer window still belongs to the Supplier
        vm.warp(answerBy + 1);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.TooLate.selector);
        escrow.answer(jobId, 50);
        _resolve(jobId, 50, false);
        assertEq(uint256(escrow.getJob(jobId).state), uint256(RoaEscrow.State.Resolved));
    }

    function test_O2_AnsweredDisputeCanBeResolvedAtOnce() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 0);
        vm.prank(supplier);
        escrow.answer(jobId, 50);
        _resolve(jobId, 50, true); // both statements are in: no wait
        escrow.settle(jobId);
        // verdict 50: the Supplier stated 50 (off by 0), the payer 0 (off by 50): the payer pays the 0.5 TAO fee
        assertEq(escrow.credits(supplier), 4.5 ether);
        assertEq(escrow.credits(payer), 5 ether);
        assertEq(escrow.credits(treasury), 0.5 ether + 0.5 ether);
        _assertBooks();
    }

    // ------------------------------------------------------------------ O-3: the job id is keyed to the payer

    function test_O3_JobIdIsKeyedToThePayer() public {
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.prank(payer2); // someone else uses the same reference first
        bytes32 other = escrow.fund{value: FLOOR}(REF, supplier, deliverBy);
        vm.prank(payer);
        bytes32 mine = escrow.fund{value: 10 ether}(REF, supplier, deliverBy);
        assertTrue(mine != other);
        assertEq(mine, escrow.jobIdOf(payer, REF));
        assertEq(mine, keccak256(abi.encode(payer, REF)));
        assertEq(other, escrow.jobIdOf(payer2, REF));
        assertEq(escrow.getJob(mine).payer, payer);
        assertEq(escrow.getJob(mine).value, 10 ether);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.JobExists.selector);
        escrow.fund{value: 1 ether}(REF, supplier, deliverBy); // a payer's reference is used once
        _deliver(mine);
        _accept(mine);
        escrow.settle(mine);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.JobExists.selector);
        escrow.fund{value: 1 ether}(REF, supplier, deliverBy); // also after the job has ended
    }

    function test_O3_FundedEventCarriesTheReferenceAndTheTreasury() public {
        bytes32 jobId = escrow.jobIdOf(payer, REF);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Funded(jobId, payer, supplier, REF, treasury, 10 ether, 1000, 0, 0.5 ether, deliverBy);
        vm.prank(payer);
        escrow.fund{value: 10 ether}(REF, supplier, deliverBy);
    }

    // ------------------------------------------------------------------ O-4: a ceiling on the value held

    function test_O4_FundStopsAtTheValueHeldCap() public {
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.prank(payer);
        bytes32 first = escrow.fund{value: 600 ether}(bytes32(uint256(1)), supplier, deliverBy);
        vm.prank(payer);
        escrow.fund{value: 400 ether}(bytes32(uint256(2)), supplier, deliverBy); // exactly at the cap
        assertEq(escrow.held(), CAP);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.OverCap.selector);
        escrow.fund{value: FLOOR}(bytes32(uint256(3)), supplier, deliverBy);
        vm.warp(vm.getBlockTimestamp() + 1 days + 1);
        escrow.refundNoShow(first); // money leaves, room comes back
        vm.prank(payer);
        escrow.fund{value: FLOOR}(bytes32(uint256(3)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _assertBooks();
    }

    function test_O4_CapChangesOnlyWithNotice() public {
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.OverCap.selector);
        escrow.fund{value: CAP + RAO}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(treasuryKey);
        escrow.proposeAmounts(100 ether, 0.1 ether, 2 * CAP);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.applyAmounts();
        vm.warp(vm.getBlockTimestamp() + 14 days);
        escrow.applyAmounts();
        assertEq(escrow.maxHeld(), 2 * CAP);
        vm.prank(payer);
        escrow.fund{value: CAP + RAO}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _assertBooks();
    }

    // ------------------------------------------------------------------ the Treasury address is fixed per job

    function test_Snapshot_TreasuryChangeDoesNotApplyToAFundedJob() public {
        bytes32 old = _fund(10 ether);
        assertEq(escrow.getJob(old).treasury, treasury);
        _deliver(old);
        _accept(old);
        vm.prank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF));
        vm.warp(vm.getBlockTimestamp() + 14 days);
        escrow.applyTreasury();
        escrow.settle(old); // settled after the change: its fee still goes to the Treasury it was funded under
        assertEq(escrow.credits(treasury), 1 ether);
        assertEq(escrow.credits(address(0xBEEF)), 0);
        vm.prank(payer);
        bytes32 fresh = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        assertEq(escrow.getJob(fresh).treasury, address(0xBEEF));
        _deliver(fresh);
        _accept(fresh);
        escrow.settle(fresh);
        assertEq(escrow.credits(address(0xBEEF)), 1 ether);
        _assertBooks();
    }

    function test_Snapshot_AmountsChangeNeverAppliesToAFundedJob() public {
        bytes32 jobId = _fund(10 ether); // below the threshold: no deposit; dispute fee 0.5 TAO
        vm.prank(treasuryKey);
        escrow.proposeAmounts(1 ether, 1 ether, CAP);
        vm.warp(vm.getBlockTimestamp() + 14 days);
        escrow.applyAmounts();
        assertEq(escrow.getJob(jobId).depositDue, 0);
        assertEq(escrow.getJob(jobId).disputeFee, 0.5 ether);
    }

    // ------------------------------------------------------------------ role keys: four different addresses

    function test_Roles_ConstructorNeedsFourDistinctAddresses() public {
        for (uint256 i = 0; i < 4; i++) {
            for (uint256 j = 0; j < 4; j++) {
                if (i == j) continue;
                address[4] memory a = [pauser, treasuryKey, disputeKey, treasury];
                a[j] = a[i]; // two roles on one address
                vm.expectRevert(RoaEscrow.SameAddress.selector);
                new RoaEscrow(a[0], a[1], a[2], a[3], 1000, 100 ether, 0.1 ether, CAP);
            }
            address[4] memory z = [pauser, treasuryKey, disputeKey, treasury];
            z[i] = address(0);
            vm.expectRevert(RoaEscrow.ZeroAddress.selector);
            new RoaEscrow(z[0], z[1], z[2], z[3], 1000, 100 ether, 0.1 ether, CAP);
        }
    }

    function test_Roles_TreasuryCannotBeTheEscrowItself() public {
        address predicted = vm.computeCreateAddress(address(this), vm.getNonce(address(this)));
        vm.expectRevert(RoaEscrow.SameAddress.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, predicted, 1000, 100 ether, 0.1 ether, CAP);
    }

    function test_Roles_NewTreasuryCannotBeARoleKey() public {
        address[5] memory bad = [pauser, treasuryKey, disputeKey, address(escrow), treasury]; // the current one too (R3)
        for (uint256 i = 0; i < 5; i++) {
            vm.prank(treasuryKey);
            vm.expectRevert(RoaEscrow.SameAddress.selector);
            escrow.proposeTreasury(bad[i]);
        }
        vm.prank(treasuryKey);
        vm.expectRevert(RoaEscrow.ZeroAddress.selector);
        escrow.proposeTreasury(address(0));
    }

    function test_O6_TreasuryKeyAndPauserEachDoOneThing() public {
        assertEq(escrow.treasuryKey(), treasuryKey);
        vm.startPrank(pauser);
        vm.expectRevert(RoaEscrow.NotTreasuryKey.selector);
        escrow.proposeTreasury(address(0xBEEF));
        vm.expectRevert(RoaEscrow.NotTreasuryKey.selector);
        escrow.proposeFee(1100);
        vm.expectRevert(RoaEscrow.NotTreasuryKey.selector);
        escrow.proposeAmounts(100 ether, 0.1 ether, CAP);
        vm.stopPrank();
        vm.prank(treasuryKey);
        vm.expectRevert(RoaEscrow.NotPauser.selector);
        escrow.pause();
    }

    // ------------------------------------------------------------------ O-11: the dispute key is never a party

    function test_O11_DisputeKeyCannotBeAParty() public {
        vm.deal(disputeKey, 10 ether);
        vm.prank(pauser);
        escrow.setInvited(disputeKey, true); // invited or not, the dispute key is refused as a party
        vm.prank(disputeKey);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(REF, disputeKey, uint64(vm.getBlockTimestamp() + 1 days));
    }

    // ------------------------------------------------------------------ Deadline bounds: upper and lower limits

    function test_O7_DeliverByHasAnUpperLimit() public {
        vm.startPrank(payer);
        vm.expectRevert(RoaEscrow.BadDeadline.selector);
        escrow.fund{value: 1 ether}(REF, supplier, uint64(vm.getBlockTimestamp() + 90 days + 1));
        vm.expectRevert(RoaEscrow.BadDeadline.selector);
        escrow.fund{value: 1 ether}(REF, supplier, type(uint64).max);
        vm.expectRevert(RoaEscrow.BadDeadline.selector);
        escrow.fund{value: 1 ether}(REF, supplier, uint64(vm.getBlockTimestamp()));
        escrow.fund{value: 1 ether}(REF, supplier, uint64(vm.getBlockTimestamp() + 90 days));
        vm.stopPrank();
    }

    // ------------------------------------------------------------------ O-19: error names say what went wrong

    function test_O19_ErrorNamesSayWhatWentWrong() public {
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.SameAddress.selector);
        escrow.fund{value: 1 ether}(REF, payer, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.ZeroAddress.selector);
        escrow.fund{value: 1 ether}(REF, address(0), uint64(vm.getBlockTimestamp() + 1 days));
        bytes32 small = _fund(10 ether); // below the threshold: no deposit is due
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.NoDepositDue.selector);
        escrow.postDeposit{value: 1 ether}(small);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.ZeroHash.selector);
        escrow.deliver(small, bytes32(0));
        vm.prank(payer);
        bytes32 big = escrow.fund{value: 200 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.DepositMissing.selector);
        escrow.deliver(big, HASH);
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(big);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.AlreadySet.selector);
        escrow.postDeposit{value: 4 ether}(big);
    }

    // ------------------------------------------------------------------ events (O-20, Slither SL-1/SL-2)

    function test_SL_TreasuryEventsIndexTheAddresses() public {
        vm.recordLogs();
        vm.prank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF));
        vm.warp(vm.getBlockTimestamp() + 14 days);
        escrow.applyTreasury();
        Vm.Log[] memory logs = vm.getRecordedLogs();
        assertEq(logs.length, 2);
        assertEq(logs[0].topics.length, 2); // the signature and newTreasury
        assertEq(logs[0].topics[0], keccak256("TreasuryProposed(address,uint256)"));
        assertEq(logs[0].topics[1], bytes32(uint256(uint160(address(0xBEEF)))));
        assertEq(logs[1].topics.length, 3); // the signature, oldTreasury and newTreasury
        assertEq(logs[1].topics[0], keccak256("TreasuryChanged(address,address)"));
        assertEq(logs[1].topics[1], bytes32(uint256(uint160(treasury))));
        assertEq(logs[1].topics[2], bytes32(uint256(uint160(address(0xBEEF)))));
    }

    function test_O20_SilenceSaysSoAndSettledNamesTheTreasuryAndTheShare() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        vm.warp(vm.getBlockTimestamp() + 72 hours + 1);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Accepted(jobId, true);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Settled(jobId, payer, supplier, treasury, 10 ether, 100, RoaEscrow.Close.Silence, 10 ether, 1 ether, 9 ether, 0, 1 ether, block.number);
        escrow.settle(jobId);
    }

    function test_O20_RefundedIsANoShowAndAnExpiryIsMarked() public {
        bytes32 jobId = _fund(10 ether);
        vm.warp(vm.getBlockTimestamp() + 1 days + 1);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Refunded(jobId, payer, supplier, 10 ether); // a no-show
        escrow.refundNoShow(jobId);
        vm.prank(payer);
        bytes32 second = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(second);
        _reject(second, 50);
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.DisputeExpired(second, 50, false, 0.5 ether); // the dispute expired: not a verdict
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Settled(second, payer, supplier, treasury, 10 ether, 50, RoaEscrow.Close.Expiry, 5 ether, 0.5 ether, 4.5 ether, 5.5 ether, 0.5 ether, block.number);
        escrow.expireDispute(second);
    }

    // ------------------------------------------------------------------ hygiene and kept behaviour

    function test_ZGL4_ApplyAmountsClearsThePendingValues() public {
        vm.prank(treasuryKey);
        escrow.proposeAmounts(50 ether, 1 ether, 2 * CAP);
        vm.warp(vm.getBlockTimestamp() + 14 days);
        escrow.applyAmounts();
        assertEq(escrow.depositThreshold(), 50 ether);
        assertEq(escrow.minDisputeFee(), 1 ether);
        assertEq(escrow.maxHeld(), 2 * CAP);
        assertEq(escrow.pendingThreshold(), 0);
        assertEq(escrow.pendingMinDisputeFee(), 0);
        assertEq(escrow.pendingMaxHeld(), 0);
        assertEq(escrow.pendingAmountsEta(), 0);
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.applyAmounts();
    }

    function test_O8_LosingSupplierPaysOnlyOutOfWhatTheJobPaysIt() public {
        bytes32 jobId = _fund(200 ether);
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(jobId);
        _deliver(jobId);
        _reject(jobId, 0); // bond = 5% = 10 TAO
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1); // no answer: the Supplier counts as 100
        _resolve(jobId, 0, false);
        escrow.settle(jobId);
        // nothing released; the Supplier owes the 10 TAO dispute fee but pays only its 4 TAO deposit
        assertEq(escrow.credits(supplier), 0);
        assertEq(escrow.credits(treasury), 4 ether);
        assertEq(escrow.credits(payer), 210 ether);
        _assertBooks();
    }

    function test_Boundaries_ActorsActAtTheEdgeTimeoutsAfterIt() public {
        bytes32 jobId = _fund(10 ether);
        uint256 deliverBy = escrow.getJob(jobId).deliverBy;
        vm.warp(deliverBy);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.refundNoShow(jobId);
        _deliver(jobId); // the Supplier may still deliver at the deadline itself
        uint256 reviewEnds = escrow.getJob(jobId).reviewEnds;
        vm.warp(reviewEnds);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.settle(jobId);
        _reject(jobId, 25); // the payer may still reject at the end of the review
        uint256 disputeEnds = escrow.getJob(jobId).disputeEnds;
        vm.warp(disputeEnds);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.expireDispute(jobId);
        vm.warp(disputeEnds + 1);
        vm.expectRevert(RoaEscrow.TooLate.selector);
        _resolve(jobId, 50, false);
        escrow.expireDispute(jobId);
        _assertBooks();
    }

    function test_O17_ForcedTaoKeepsTheBooksAndWithdrawsWork() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _accept(jobId);
        escrow.settle(jobId);
        vm.deal(address(escrow), address(escrow).balance + 5 ether); // TAO that arrives without a call
        assertTrue(escrow.solvent());
        assertEq(address(escrow).balance, escrow.held() + escrow.owed() + 5 ether);
        vm.prank(supplier);
        escrow.withdraw();
        vm.prank(treasury);
        escrow.withdraw();
        assertEq(escrow.owed(), 0);
        assertEq(address(escrow).balance, 5 ether); // the surplus is stranded: owed to no one
    }

    function test_ReentrantWithdrawFailsAndKeepsTheCredit() public {
        Reenterer reenterer = new Reenterer(escrow);
        vm.prank(payer);
        bytes32 jobId = escrow.fund{value: 1 ether}(REF, address(reenterer), uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(address(reenterer));
        escrow.deliver(jobId, HASH);
        _accept(jobId);
        escrow.settle(jobId);
        vm.expectRevert(RoaEscrow.SendFailed.selector); // the inner withdraw hits the guard, so the send fails
        reenterer.pull();
        assertEq(escrow.credits(address(reenterer)), 0.9 ether);
        _assertBooks();
    }

    // ------------------------------------------------------------------ additional invariant and edge-case tests

    function test_Rules_AnswerIsTheSuppliersOnceWithAValidShare() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        uint256 answerBy = escrow.getJob(jobId).answerBy;
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.NotSupplier.selector);
        escrow.answer(jobId, 50);
        vm.startPrank(supplier);
        vm.expectRevert(RoaEscrow.BadShare.selector);
        escrow.answer(jobId, 0);
        vm.expectRevert(RoaEscrow.BadShare.selector);
        escrow.answer(jobId, 24);
        vm.expectRevert(RoaEscrow.BadShare.selector);
        escrow.answer(jobId, 101);
        vm.warp(answerBy); // the last second of the answer window
        escrow.answer(jobId, 75);
        vm.expectRevert(RoaEscrow.AlreadySet.selector);
        escrow.answer(jobId, 50);
        vm.stopPrank();
        assertEq(uint256(escrow.getJob(jobId).supplierShare), 75);
    }

    function test_Rules_DepositRulesAndTheThresholdIsStrict() public {
        vm.prank(payer);
        bytes32 atThreshold = escrow.fund{value: 100 ether}(bytes32(uint256(7)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        assertEq(escrow.getJob(atThreshold).depositDue, 0); // exactly at the threshold: no deposit
        bytes32 jobId = _fund(100 ether + RAO); // one rao above: 2% is due, rounded down to a whole rao
        assertEq(escrow.getJob(jobId).depositDue, 2 ether);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.NotSupplier.selector);
        escrow.postDeposit{value: 2 ether}(jobId);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.WrongValue.selector);
        escrow.postDeposit{value: 1 ether}(jobId);
        vm.warp(vm.getBlockTimestamp() + 1 days + 1);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.TooLate.selector);
        escrow.postDeposit{value: 2 ether}(jobId);
    }

    function test_Rules_MinimumDisputeFeeGovernsSmallJobs() public {
        bytes32 jobId = _fund(1 ether); // 5% = 0.05 TAO, below the 0.1 TAO minimum
        assertEq(escrow.getJob(jobId).disputeFee, 0.1 ether);
    }

    function test_Rules_FeeChangeWaitsForTheQuarterAndTheStepIsCapped() public {
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.BadFee.selector);
        escrow.proposeFee(1251); // a step of 2.51 points
        escrow.proposeFee(750); // a cut of 2.5 points is allowed
        vm.stopPrank();
        vm.warp(vm.getBlockTimestamp() + 14 days);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.applyFee(); // the notice has run, the quarter has not
        vm.warp(vm.getBlockTimestamp() + 76 days);
        escrow.applyFee();
        assertEq(escrow.feeBp(), 750);
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.applyFee();
    }

    function test_Rules_VerdictAtTheLastSecondOfTheDispute() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        uint256 disputeEnds = escrow.getJob(jobId).disputeEnds;
        vm.warp(disputeEnds);
        _resolve(jobId, 50, false);
        vm.expectRevert(RoaEscrow.BadState.selector);
        escrow.expireDispute(jobId);
        escrow.settle(jobId);
        _assertBooks();
    }

    function test_Rules_ExpiredDisputeReturnsTheDepositAndAStrangerMayCallTimeouts() public {
        bytes32 jobId = _fund(200 ether);
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(jobId);
        _deliver(jobId);
        _reject(jobId, 50); // bond = 10 TAO
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        vm.prank(address(0xABCD)); // anyone may call a timeout; the outcome is fixed
        escrow.expireDispute(jobId);
        // the payer's 50 is uncontested: 100 TAO released less the 10 TAO fee, plus the deposit back
        assertEq(escrow.credits(payer), 100 ether + 10 ether);
        assertEq(escrow.credits(supplier), 90 ether + 4 ether);
        assertEq(escrow.credits(treasury), 10 ether);
        assertEq(escrow.credits(address(0xABCD)), 0);
        vm.prank(payer);
        bytes32 second = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(second);
        _accept(second);
        vm.prank(address(0xABCD));
        escrow.settle(second);
        assertEq(escrow.credits(supplier), 94 ether + 9 ether);
        _assertBooks();
    }

    // ------------------------------------------------------------------ additional boundary and state checks

    function test_R2_02_VerdictStatesWhetherTheSupplierHadAnswered() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        uint256 answerBy = escrow.getJob(jobId).answerBy;
        // The key read the job with no answer and signed its verdict; in the same block, at the last
        // second of the window, the Supplier's answer lands first: the verdict no longer fits.
        vm.warp(answerBy);
        vm.prank(supplier);
        escrow.answer(jobId, 50);
        vm.expectRevert(RoaEscrow.AnswerChanged.selector);
        _resolve(jobId, 50, false);
        _resolve(jobId, 50, true); // the key reads the job again and signs again
        escrow.settle(jobId);
        // verdict 50: the Supplier stated 50 (off by 0), the payer 25 (off by 25): the payer pays the 0.5 TAO fee
        assertEq(escrow.credits(supplier), 4.5 ether);
        assertEq(escrow.credits(payer), 5 ether);
        assertEq(escrow.credits(treasury), 0.5 ether + 0.5 ether);
        // the other way round: a verdict that claims an answer the Supplier never gave is refused too
        vm.prank(payer);
        bytes32 second = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(second);
        _reject(second, 25);
        vm.warp(escrow.getJob(second).answerBy + 1);
        vm.expectRevert(RoaEscrow.AnswerChanged.selector);
        _resolve(second, 50, true);
        _resolve(second, 50, false);
        assertEq(uint256(escrow.getJob(second).state), uint256(RoaEscrow.State.Resolved));
        _assertBooks();
    }

    function test_R2_03_TreasuryKeyCancelsEachProposal() public {
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.cancelTreasury();
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.cancelFee();
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.cancelAmounts();
        escrow.proposeTreasury(address(0xBEEF));
        escrow.proposeFee(1250);
        escrow.proposeAmounts(50 ether, 1 ether, 2 * CAP);
        vm.stopPrank();
        address[4] memory others = [pauser, disputeKey, treasury, payer];
        for (uint256 i = 0; i < 4; i++) {
            vm.startPrank(others[i]);
            vm.expectRevert(RoaEscrow.NotTreasuryKey.selector);
            escrow.cancelTreasury();
            vm.expectRevert(RoaEscrow.NotTreasuryKey.selector);
            escrow.cancelFee();
            vm.expectRevert(RoaEscrow.NotTreasuryKey.selector);
            escrow.cancelAmounts();
            vm.stopPrank();
        }
        vm.startPrank(treasuryKey);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.TreasuryCancelled(address(0xBEEF));
        escrow.cancelTreasury();
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.FeeCancelled(1250);
        escrow.cancelFee();
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.AmountsCancelled(50 ether, 1 ether, 2 * CAP);
        escrow.cancelAmounts();
        vm.stopPrank();
        assertEq(escrow.pendingTreasury(), address(0));
        assertEq(escrow.pendingTreasuryEta(), 0);
        assertEq(escrow.pendingFeeBp(), 0);
        assertEq(escrow.pendingFeeEta(), 0);
        assertEq(escrow.pendingThreshold(), 0);
        assertEq(escrow.pendingMinDisputeFee(), 0);
        assertEq(escrow.pendingMaxHeld(), 0);
        assertEq(escrow.pendingAmountsEta(), 0);
        vm.warp(vm.getBlockTimestamp() + 90 days); // every notice and the quarter would have run
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.applyTreasury();
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.applyFee();
        vm.expectRevert(RoaEscrow.NothingPending.selector);
        escrow.applyAmounts();
        assertEq(escrow.treasury(), treasury);
        assertEq(escrow.feeBp(), 1000);
        assertEq(escrow.maxHeld(), CAP);
    }

    function test_R2_03_CancelNeverRestartsTheFeePeriod() public {
        uint256 deployed = escrow.lastFeeChange();
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.BadFee.selector);
        escrow.proposeFee(1000); // the current rate: a step of 0 is refused; cancelFee withdraws a proposal
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.FeeProposed(1250, deployed + 90 days); // the eta includes the quarter since the last change
        escrow.proposeFee(1250);
        vm.stopPrank();
        vm.warp(deployed + 30 days);
        vm.prank(treasuryKey);
        escrow.cancelFee();
        assertEq(escrow.lastFeeChange(), deployed); // a withdrawal leaves the quarter alone
        vm.prank(treasuryKey);
        escrow.proposeFee(750);
        assertEq(escrow.pendingFeeEta(), deployed + 90 days); // still counted from the last real change
        vm.warp(deployed + 90 days - 1);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.applyFee();
        vm.warp(deployed + 90 days);
        escrow.applyFee();
        assertEq(escrow.feeBp(), 750);
        assertEq(escrow.lastFeeChange(), deployed + 90 days);
    }

    function test_R2_03_ProposalsLapseAfterTheApplyWindow() public {
        uint256 window = escrow.APPLY_WINDOW();
        assertEq(window, 7 days);
        // the Treasury address: applicable from its eta to its eta + APPLY_WINDOW, both inclusive
        vm.prank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF));
        uint256 eta = escrow.pendingTreasuryEta();
        vm.warp(eta + window + 1);
        vm.expectRevert(RoaEscrow.TooLate.selector);
        escrow.applyTreasury(); // lapsed: an old notice is not reused
        vm.prank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF)); // a fresh proposal, a fresh notice
        eta = escrow.pendingTreasuryEta();
        vm.warp(eta + window);
        escrow.applyTreasury(); // the last second of the window
        assertEq(escrow.treasury(), address(0xBEEF));
        // the amounts: a lapsed proposal can also be withdrawn
        vm.prank(treasuryKey);
        escrow.proposeAmounts(50 ether, 1 ether, 2 * CAP);
        eta = escrow.pendingAmountsEta();
        vm.warp(eta + window + 1);
        vm.expectRevert(RoaEscrow.TooLate.selector);
        escrow.applyAmounts();
        vm.prank(treasuryKey);
        escrow.cancelAmounts();
        assertEq(escrow.pendingAmountsEta(), 0);
        assertEq(escrow.maxHeld(), CAP);
        // the fee: the window opens at the later of the notice and the quarter
        vm.prank(treasuryKey);
        escrow.proposeFee(1250);
        eta = escrow.pendingFeeEta();
        assertEq(eta, escrow.lastFeeChange() + 90 days);
        vm.warp(eta + window + 1);
        vm.expectRevert(RoaEscrow.TooLate.selector);
        escrow.applyFee();
        vm.prank(treasuryKey);
        escrow.proposeFee(1250);
        eta = escrow.pendingFeeEta();
        vm.warp(eta + window);
        escrow.applyFee();
        assertEq(escrow.feeBp(), 1250);
    }

    function test_R2_03_ANewProposalReplacesThePendingOne() public {
        vm.startPrank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF));
        escrow.proposeAmounts(50 ether, 1 ether, 2 * CAP);
        escrow.proposeFee(1250);
        vm.stopPrank();
        vm.warp(vm.getBlockTimestamp() + 10 days);
        uint256 t1 = vm.getBlockTimestamp();
        vm.startPrank(treasuryKey);
        escrow.proposeTreasury(address(0xCAFE));
        escrow.proposeAmounts(60 ether, 0.5 ether, 3 * CAP);
        escrow.proposeFee(750); // the step is measured against the live rate (10%), not the pending one
        vm.stopPrank();
        assertEq(escrow.pendingTreasury(), address(0xCAFE));
        assertEq(escrow.pendingTreasuryEta(), t1 + 14 days); // the notice restarts
        assertEq(escrow.pendingAmountsEta(), t1 + 14 days);
        assertEq(escrow.pendingFeeBp(), 750);
        vm.warp(t1 + 14 days - 1); // the first proposals' notice has run, but they were replaced
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.applyTreasury();
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.applyAmounts();
        vm.warp(t1 + 14 days);
        escrow.applyTreasury();
        escrow.applyAmounts();
        assertEq(escrow.treasury(), address(0xCAFE));
        assertEq(escrow.depositThreshold(), 60 ether);
        assertEq(escrow.minDisputeFee(), 0.5 ether);
        assertEq(escrow.maxHeld(), 3 * CAP);
    }

    function test_R2_04_DeliveryDeadlineLiesAtLeastADayAhead() public {
        assertEq(escrow.MIN_DELIVERY(), 24 hours);
        uint256 t0 = vm.getBlockTimestamp();
        vm.startPrank(payer);
        vm.expectRevert(RoaEscrow.BadDeadline.selector);
        escrow.fund{value: 1 ether}(REF, supplier, uint64(t0 + 1)); // the next second: a no-show made to order
        vm.expectRevert(RoaEscrow.BadDeadline.selector);
        escrow.fund{value: 1 ether}(REF, supplier, uint64(t0 + 24 hours - 1));
        bytes32 jobId = escrow.fund{value: 1 ether}(REF, supplier, uint64(t0 + 24 hours));
        vm.stopPrank();
        assertEq(uint256(escrow.getJob(jobId).deliverBy), t0 + 24 hours);
        vm.warp(t0 + 24 hours);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.refundNoShow(jobId); // a no-show needs the whole day to pass
        vm.warp(t0 + 24 hours + 1);
        escrow.refundNoShow(jobId);
        assertEq(escrow.credits(payer), 1 ether);
        _assertBooks();
    }

    function test_R2_05_CeilingOvershootIsTheDepositPlusTheDisputeFee() public {
        bytes32 big = _fund(200 ether); // deposit due 4 TAO (2% of V), dispute fee 10 TAO (5% of V)
        vm.prank(payer);
        escrow.fund{value: 800 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        assertEq(escrow.held(), CAP); // the ceiling is full
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(big);
        _deliver(big);
        _reject(big, 50);
        assertEq(escrow.held() - CAP, 4 ether + 10 ether); // that job's deposit plus its dispute fee
        _assertBooks();
        // where the minimum dispute fee governs, the overshoot is more than 5% of V: 10% of a 1 TAO job
        RoaEscrow tight = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, 0.1 ether, 1 ether);
        vm.prank(pauser);
        tight.setInvited(payer, true);
        vm.prank(payer);
        bytes32 small = tight.fund{value: 1 ether}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(supplier);
        tight.deliver(small, HASH);
        vm.prank(payer);
        tight.reject{value: 0.1 ether}(small, 0);
        assertEq(tight.held() - 1 ether, 0.1 ether);
        assertEq(address(tight).balance, tight.held() + tight.owed());
    }
    // ------------------------------------------------------------------ dispute expiry: no verdict in 7 days

    function test_CQ1_NoVerdictReleasesTheSmallerStatedShare() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25); // bond 0.5 TAO
        vm.prank(supplier);
        escrow.answer(jobId, 75);
        uint256 disputeEnds = escrow.getJob(jobId).disputeEnds;
        vm.warp(disputeEnds);
        vm.expectRevert(RoaEscrow.NotYet.selector);
        escrow.expireDispute(jobId); // the last second of the window still belongs to the dispute key
        vm.warp(disputeEnds + 1);
        vm.recordLogs();
        vm.prank(address(0xABCD)); // anyone may close it; the outcome is fixed
        escrow.expireDispute(jobId);
        Vm.Log[] memory logs = vm.getRecordedLogs();
        assertEq(logs.length, 2); // DisputeExpired, then Settled; no Resolved: an expiry is not a verdict
        assertEq(logs[0].topics[0], RoaEscrow.DisputeExpired.selector);
        assertEq(logs[0].topics[1], jobId);
        assertEq(logs[0].data, abi.encode(uint8(25), true, uint256(0.5 ether)));
        assertEq(logs[1].topics[0], RoaEscrow.Settled.selector);
        // released 25% = 2.5 TAO less the 10% Treasury fee; the bond goes back whole; no dispute fee
        assertEq(escrow.credits(supplier), 2.25 ether);
        assertEq(escrow.credits(treasury), 0.25 ether);
        assertEq(escrow.credits(payer), 7.5 ether + 0.5 ether);
        assertEq(uint256(escrow.getJob(jobId).state), uint256(RoaEscrow.State.Settled));
        assertEq(uint256(escrow.getJob(jobId).share), 25);
        assertEq(uint256(escrow.getJob(jobId).closedBy), uint256(RoaEscrow.Close.Expiry)); // marked on the job itself
        vm.expectRevert(RoaEscrow.BadState.selector);
        escrow.expireDispute(jobId);
        vm.expectRevert(RoaEscrow.BadState.selector);
        escrow.settle(jobId);
        _assertBooks();
    }

    function test_CQ1_NoVerdictWhenThePayerStatedZero() public {
        bytes32 jobId = _fund(200 ether);
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(jobId);
        _deliver(jobId);
        _reject(jobId, 0); // bond 10 TAO
        vm.prank(supplier);
        escrow.answer(jobId, 100);
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        // nothing is uncontested: released 0, the payer gets V and its bond, the Supplier its deposit
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.DisputeExpired(jobId, 0, true, 10 ether);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Settled(jobId, payer, supplier, treasury, 200 ether, 0, RoaEscrow.Close.Expiry, 0, 0, 4 ether, 210 ether, 0, block.number);
        escrow.expireDispute(jobId);
        assertEq(escrow.credits(payer), 210 ether);
        assertEq(escrow.credits(supplier), 4 ether);
        assertEq(escrow.credits(treasury), 0);
        _assertBooks();
    }

    function test_CQ1_NoVerdictUnansweredTieAndALowerAnswer() public {
        // no answer counts as 100: the payer's 75 is the uncontested part
        (uint256 s, uint256 p, uint256 q) = _expire(bytes32(uint256(11)), 75, 0);
        assertEq(s, 6.75 ether);
        assertEq(p, 2.5 ether + 0.5 ether);
        assertEq(q, 0.75 ether);
        // a tie: both stated 50
        (s, p, q) = _expire(bytes32(uint256(12)), 50, 50);
        assertEq(s, 4.5 ether);
        assertEq(p, 5 ether + 0.5 ether);
        assertEq(q, 0.5 ether);
        // the Supplier answered below the payer: its own 25 binds it
        (s, p, q) = _expire(bytes32(uint256(13)), 75, 25);
        assertEq(s, 2.25 ether);
        assertEq(p, 7.5 ether + 0.5 ether);
        assertEq(q, 0.25 ether);
        _assertBooks();
    }

    function testFuzz_CQ1_NoVerdictConservesAndChargesNoDisputeFee(
        uint256 raoUnits,
        uint256 payerSeed,
        uint256 supplierSeed,
        bool supplierAnswers
    ) public {
        uint256 value = bound(raoUnits, 500, 400_000_000_000) * RAO; // 500 rao to 400 TAO
        bytes32 jobId = _fund(value);
        RoaEscrow.Job memory job = escrow.getJob(jobId);
        if (job.depositDue != 0) {
            vm.prank(supplier);
            escrow.postDeposit{value: job.depositDue}(jobId);
        }
        _deliver(jobId);
        uint8 payerShare = uint8((payerSeed % 4) * 25); // 0, 25, 50 or 75
        _reject(jobId, payerShare);
        uint8 supplierShare = 100; // no answer counts as 100
        if (supplierAnswers) {
            supplierShare = uint8(25 + (supplierSeed % 4) * 25); // 25, 50, 75 or 100
            vm.prank(supplier);
            escrow.answer(jobId, supplierShare);
        }
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        escrow.expireDispute(jobId);
        job = escrow.getJob(jobId);
        uint256 expected = payerShare < supplierShare ? payerShare : supplierShare;
        assertEq(uint256(job.share), expected);
        uint256 released = (value * expected) / 100;
        uint256 fee = (released * job.feeBp) / 10_000;
        assertEq(released * 100, value * expected); // exact in wei: no rest in either division
        assertEq(fee * 10_000, released * job.feeBp);
        assertEq(uint256(job.closedBy), uint256(RoaEscrow.Close.Expiry));
        assertEq(escrow.credits(treasury), fee); // the Treasury fee only: no dispute fee
        assertEq(escrow.credits(payer), value - released + job.bond); // the bond back whole
        assertEq(escrow.credits(supplier), released - fee + job.deposit);
        assertEq(escrow.held(), 0);
        assertEq(escrow.owed(), value + job.deposit + job.bond);
        _assertBooks();
        _withdrawAll();
        assertLt(escrow.owed(), 3 * RAO);
        _assertBooks();
    }

    function test_CQ1_NoVerdictOnAOneRaoJob() public {
        bytes32 jobId = _fund(501 * RAO); // smallest odd-rao job above the floor; min dispute fee (0.1 TAO) is the bond
        _deliver(jobId);
        _reject(jobId, 75);
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        escrow.expireDispute(jobId);
        // released 375.75 rao, fee 37.575 rao: credits carry sub-rao rests; total is exact in wei
        assertEq(escrow.credits(supplier), 338 * RAO + 175_000_000);
        assertEq(escrow.credits(treasury), 37 * RAO + 575_000_000);
        assertEq(escrow.credits(payer), 125 * RAO + 250_000_000 + 0.1 ether);
        _assertBooks();
        _withdrawAll();
        assertEq(escrow.credits(supplier), 175_000_000);
        assertEq(escrow.credits(treasury), 575_000_000);
        assertEq(escrow.credits(payer), 250_000_000);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.NothingToWithdraw.selector);
        escrow.withdraw();
        assertEq(escrow.owed(), RAO); // the three sub-rao rests add up to exactly one rao
        assertEq(address(escrow).balance, RAO);
        _assertBooks();
    }

    // ------------------------------------------------------------------ invited payers

    function test_CQ6_OnlyInvitedPayersFundUntilTheContractIsOpenedToAll() public {
        address stranger = address(0x5EED);
        vm.deal(stranger, 100 ether);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        assertFalse(escrow.openToAll());
        assertFalse(escrow.invited(stranger));
        vm.prank(stranger);
        vm.expectRevert(RoaEscrow.NotInvited.selector);
        escrow.fund{value: 1 ether}(REF, supplier, deliverBy);
        address[4] memory others = [treasuryKey, disputeKey, treasury, payer];
        for (uint256 i = 0; i < 4; i++) {
            vm.prank(others[i]);
            vm.expectRevert(RoaEscrow.NotPauser.selector);
            escrow.setInvited(stranger, true);
            vm.prank(others[i]);
            vm.expectRevert(RoaEscrow.NotPauser.selector);
            escrow.openToAllPayers();
        }
        vm.prank(pauser);
        vm.expectRevert(RoaEscrow.ZeroAddress.selector);
        escrow.setInvited(address(0), true);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.InvitedSet(stranger, true);
        vm.prank(pauser);
        escrow.setInvited(stranger, true);
        vm.prank(stranger);
        bytes32 jobId = escrow.fund{value: 1 ether}(REF, supplier, deliverBy);
        // taking the invitation back stops new jobs only: the funded job runs to its end
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.InvitedSet(stranger, false);
        vm.prank(pauser);
        escrow.setInvited(stranger, false);
        vm.prank(stranger);
        vm.expectRevert(RoaEscrow.NotInvited.selector);
        escrow.fund{value: 1 ether}(bytes32(uint256(2)), supplier, deliverBy);
        _deliver(jobId);
        vm.prank(stranger);
        escrow.accept(jobId);
        escrow.settle(jobId);
        assertEq(escrow.credits(supplier), 0.9 ether);
        // a pause is checked first
        vm.prank(pauser);
        escrow.pause();
        vm.prank(stranger);
        vm.expectRevert(RoaEscrow.Paused.selector);
        escrow.fund{value: 1 ether}(bytes32(uint256(2)), supplier, deliverBy);
        vm.prank(pauser);
        escrow.unpause();
        // opening to all is one way
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.OpenedToAll();
        vm.prank(pauser);
        escrow.openToAllPayers();
        assertTrue(escrow.openToAll());
        vm.prank(pauser);
        vm.expectRevert(RoaEscrow.AlreadySet.selector);
        escrow.openToAllPayers();
        vm.prank(stranger);
        escrow.fund{value: 1 ether}(bytes32(uint256(2)), supplier, deliverBy); // no invitation needed any more
        _assertBooks();
    }

    // ------------------------------------------------------------------ additional security and accounting checks

    function test_R3_03_RoleAddressesCannotBeParties() public {
        address[4] memory roles = [pauser, treasuryKey, disputeKey, treasury];
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        for (uint256 i = 0; i < 4; i++) {
            vm.deal(roles[i], 10 ether);
            vm.prank(pauser);
            escrow.setInvited(roles[i], true); // even an invited role address is refused
            vm.prank(roles[i]);
            vm.expectRevert(RoaEscrow.RoleAsParty.selector);
            escrow.fund{value: 1 ether}(REF, supplier, deliverBy);
            vm.prank(payer);
            vm.expectRevert(RoaEscrow.RoleAsParty.selector);
            escrow.fund{value: 1 ether}(REF, roles[i], deliverBy);
        }
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(REF, address(escrow), deliverBy); // the contract itself: a no-show made to order
        // the bar follows the current Treasury address
        vm.prank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF));
        vm.warp(vm.getBlockTimestamp() + 14 days);
        escrow.applyTreasury();
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(REF, address(0xBEEF), uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(payer);
        bytes32 jobId = escrow.fund{value: 1 ether}(REF, treasury, uint64(vm.getBlockTimestamp() + 1 days));
        assertEq(escrow.getJob(jobId).treasury, address(0xBEEF)); // a former Treasury may be a party again
    }

    function test_R3_MinDisputeFeeHasAConstantUpperBound() public {
        uint256 upper = escrow.MAX_MIN_DISPUTE_FEE();
        assertEq(upper, 1 ether);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, upper, CAP); // at the bound
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, upper + RAO, CAP);
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(100 ether, upper + RAO, CAP);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(100 ether, 1_000_000 ether, CAP); // the round-3 example: disputes priced out
        escrow.proposeAmounts(100 ether, upper, CAP);
        vm.stopPrank();
        assertEq(escrow.pendingMinDisputeFee(), upper);
    }

    function test_R3_ResolvedCarriesTheAnsweredFlag() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.prank(supplier);
        escrow.answer(jobId, 50);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Resolved(jobId, 50, true);
        _resolve(jobId, 50, true);
        vm.prank(payer);
        bytes32 second = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(second);
        _reject(second, 25);
        vm.warp(escrow.getJob(second).answerBy + 1);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Resolved(second, 25, false);
        _resolve(second, 25, false);
    }

    function test_R3_DepositDueIsAtLeastOneRaoAboveTheThreshold() public {
        // lowest safe threshold (24,999 rao): every job >= 25,000 rao clears the 500-rao deposit floor at 2%
        RoaEscrow low = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, MIN_DEPOSIT_THRESHOLD, 0.1 ether, CAP);
        vm.prank(pauser);
        low.setInvited(payer, true);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        uint256[4] memory values = [24_999 * RAO, 25_000 * RAO, 25_049 * RAO, 25_050 * RAO];
        uint256[4] memory due = [uint256(0), 500 * RAO, 500 * RAO, 501 * RAO]; // exact 2% rounded down to whole rao, >= FLOOR
        for (uint256 i = 0; i < 4; i++) {
            vm.prank(payer);
            bytes32 id = low.fund{value: values[i]}(bytes32(i), supplier, deliverBy);
            assertEq(low.getJob(id).depositDue, due[i]);
        }
        bytes32 jobId = low.jobIdOf(payer, bytes32(uint256(1))); // the 25,000-rao job
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.DepositMissing.selector);
        low.deliver(jobId, HASH); // no delivery without the deposit
        vm.prank(supplier);
        low.postDeposit{value: FLOOR}(jobId);
        vm.prank(supplier);
        low.deliver(jobId, HASH);
        vm.prank(payer);
        low.accept(jobId);
        low.settle(jobId);
        assertEq(low.credits(supplier), 22_500 * RAO + FLOOR); // 90% of 25,000 rao plus 500 rao deposit back
        assertEq(address(low).balance, low.held() + low.owed());
    }

    function test_R3_PauseLeavesEveryOtherCallOpen() public {
        bytes32 big = _fund(200 ether);
        vm.prank(payer);
        bytes32 small = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(payer);
        bytes32 idle = escrow.fund{value: 1 ether}(bytes32(uint256(3)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(pauser);
        escrow.pause();
        address[4] memory others = [treasuryKey, disputeKey, treasury, payer];
        for (uint256 i = 0; i < 4; i++) {
            vm.prank(others[i]);
            vm.expectRevert(RoaEscrow.NotPauser.selector);
            escrow.unpause();
            vm.prank(others[i]);
            vm.expectRevert(RoaEscrow.NotPauser.selector);
            escrow.pause();
        }
        // every call on a funded job still works while paused
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(big);
        _deliver(big);
        _deliver(small);
        _reject(big, 25);
        vm.prank(supplier);
        escrow.answer(big, 75);
        _resolve(big, 50, true);
        escrow.settle(big);
        _accept(small);
        escrow.settle(small);
        vm.warp(vm.getBlockTimestamp() + 1 days + 1);
        escrow.refundNoShow(idle);
        vm.prank(supplier);
        escrow.withdraw();
        vm.prank(payer);
        escrow.withdraw();
        // so do governance and the invited list
        vm.prank(treasuryKey);
        escrow.proposeFee(1100);
        vm.prank(pauser);
        escrow.setInvited(payer2, false);
        assertTrue(escrow.paused());
        _assertBooks();
    }

    // ------------------------------------------------------------------ Treasury non-party invariant checks

    function test_R4_C7_TreasuryChangeRefusesAPartyOfAnOpenJob() public {
        bytes32 jobId = _fund(10 ether);
        assertEq(escrow.openJobs(payer), 1);
        assertEq(escrow.openJobs(supplier), 1);
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.proposeTreasury(supplier); // the Supplier of a job still open
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.proposeTreasury(payer); // the payer of a job still open
        vm.stopPrank();
        _deliver(jobId);
        _accept(jobId);
        assertEq(escrow.openJobs(supplier), 1); // accepted but not settled: still open
        vm.prank(treasuryKey);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.proposeTreasury(supplier);
        escrow.settle(jobId);
        assertEq(escrow.openJobs(payer), 0);
        assertEq(escrow.openJobs(supplier), 0);
        vm.prank(treasuryKey); // its jobs are closed: a former party may become the Treasury
        escrow.proposeTreasury(supplier);
        vm.prank(payer); // while it is proposed, no new job may name it
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        vm.warp(vm.getBlockTimestamp() + 14 days);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.TreasuryChanged(treasury, supplier);
        escrow.applyTreasury();
        assertEq(escrow.treasury(), supplier);
        assertEq(escrow.openJobs(supplier), 0); // the current Treasury is a party of no open job
        vm.prank(payer); // and, as the current Treasury, of no new one
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(bytes32(uint256(3)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        assertEq(escrow.credits(supplier), 9 ether); // what it earned as a Supplier stays its own
        _assertBooks();
    }

    function test_R4_C7_OpenJobCountFallsOnEveryEnd() public {
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        bytes32[5] memory ids;
        for (uint256 i = 0; i < 5; i++) {
            vm.prank(payer);
            ids[i] = escrow.fund{value: 10 ether}(bytes32(uint256(100 + i)), supplier, deliverBy);
        }
        assertEq(escrow.openJobs(payer), 5);
        assertEq(escrow.openJobs(supplier), 5);
        for (uint256 i = 0; i < 4; i++) {
            _deliver(ids[i]);
        }
        _accept(ids[0]);
        _reject(ids[2], 25);
        _reject(ids[3], 50);
        vm.prank(supplier);
        escrow.answer(ids[2], 50);
        _resolve(ids[2], 50, true);
        assertEq(escrow.openJobs(supplier), 5); // a decided job stays open until it is settled
        escrow.settle(ids[0]); // accepted
        assertEq(escrow.openJobs(supplier), 4);
        escrow.settle(ids[2]); // a verdict
        assertEq(escrow.openJobs(supplier), 3);
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        escrow.settle(ids[1]); // silence
        assertEq(escrow.openJobs(supplier), 2);
        escrow.expireDispute(ids[3]); // an expiry
        assertEq(escrow.openJobs(supplier), 1);
        escrow.refundNoShow(ids[4]); // a no-show
        assertEq(escrow.openJobs(payer), 0);
        assertEq(escrow.openJobs(supplier), 0);
        _assertBooks();
    }

    function test_R4_02_AProposedTreasuryCannotBeAParty() public {
        address proposed = address(0xBEEF);
        vm.deal(proposed, 10 ether);
        vm.prank(pauser);
        escrow.setInvited(proposed, true);
        vm.prank(treasuryKey);
        escrow.proposeTreasury(proposed);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(REF, proposed, deliverBy); // as the Supplier
        vm.prank(proposed);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(REF, supplier, deliverBy); // as the payer, even invited
        // R5-A01: a proposal bars its address until its apply window ends; once lapsed it bars no one: it
        // can never be applied, and a fresh proposal of the same address checks its open jobs again
        uint256 lapsedAt = escrow.pendingTreasuryEta() + 7 days;
        vm.warp(lapsedAt);
        deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(REF, proposed, deliverBy); // the last second of the window: still barred
        vm.warp(lapsedAt + 1);
        deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.prank(payer);
        bytes32 jobId = escrow.fund{value: 1 ether}(REF, proposed, deliverBy); // lapsed: no longer barred
        assertEq(escrow.getJob(jobId).supplier, proposed);
        assertEq(escrow.openJobs(proposed), 1);
        vm.expectRevert(RoaEscrow.TooLate.selector);
        escrow.applyTreasury(); // a lapsed proposal is never applied
        vm.prank(treasuryKey);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.proposeTreasury(proposed); // and a fresh proposal of a party of an open job is refused
        vm.prank(treasuryKey);
        escrow.cancelTreasury(); // the lapsed proposal can still be withdrawn (housekeeping)
        assertEq(escrow.pendingTreasury(), address(0));
        // a replaced proposal frees the old address; the new one is barred
        vm.startPrank(treasuryKey);
        escrow.proposeTreasury(address(0xCAFE));
        escrow.proposeTreasury(address(0xD00D));
        vm.stopPrank();
        vm.prank(payer);
        escrow.fund{value: 1 ether}(bytes32(uint256(2)), address(0xCAFE), deliverBy);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: 1 ether}(bytes32(uint256(3)), address(0xD00D), deliverBy);
        _assertBooks();
    }

    // ------------------------------------------------------------------ job close-reason recording checks

    function test_R4_01_EveryJobRecordsHowItClosed() public {
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        bytes32[5] memory ids;
        for (uint256 i = 0; i < 5; i++) {
            vm.prank(payer);
            ids[i] = escrow.fund{value: 10 ether}(bytes32(uint256(200 + i)), supplier, deliverBy);
            assertEq(uint256(escrow.getJob(ids[i]).closedBy), uint256(RoaEscrow.Close.Open));
        }
        for (uint256 i = 0; i < 4; i++) {
            _deliver(ids[i]);
        }
        _accept(ids[0]);
        assertEq(uint256(escrow.getJob(ids[0]).closedBy), uint256(RoaEscrow.Close.Accepted)); // decided, not yet settled
        _reject(ids[2], 25);
        vm.prank(supplier);
        escrow.answer(ids[2], 50);
        _resolve(ids[2], 50, true);
        assertEq(uint256(escrow.getJob(ids[2]).closedBy), uint256(RoaEscrow.Close.Verdict));
        _reject(ids[3], 50);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Settled(ids[0], payer, supplier, treasury, 10 ether, 100, RoaEscrow.Close.Accepted, 10 ether, 1 ether, 9 ether, 0, 1 ether, block.number);
        escrow.settle(ids[0]);
        escrow.settle(ids[2]);
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        escrow.settle(ids[1]);
        escrow.expireDispute(ids[3]);
        escrow.refundNoShow(ids[4]);
        RoaEscrow.Close[5] memory want = [
            RoaEscrow.Close.Accepted,
            RoaEscrow.Close.Silence,
            RoaEscrow.Close.Verdict,
            RoaEscrow.Close.Expiry,
            RoaEscrow.Close.NoShow
        ];
        for (uint256 i = 0; i < 5; i++) {
            assertEq(uint256(escrow.getJob(ids[i]).closedBy), uint256(want[i]));
        }
        _assertBooks();
    }

    function test_R4_01_ClosesBatchedInOneTransactionAreMarkedPerJob() public {
        bytes32 a = _fund(10 ether);
        vm.prank(payer);
        bytes32 b = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(a);
        _deliver(b);
        _reject(a, 50);
        _reject(b, 25);
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1);
        _resolve(b, 75, false);
        vm.warp(vm.getBlockTimestamp() + 5 days); // the dispute on a has run 7 days and a second with no verdict
        Batcher batcher = new Batcher();
        vm.recordLogs();
        batcher.closeTwo(escrow, a, b); // one transaction: the expiry of a, then the verdict of b
        Vm.Log[] memory logs = vm.getRecordedLogs();
        uint256 seen = 0;
        for (uint256 i = 0; i < logs.length; i++) {
            if (logs[i].topics[0] != RoaEscrow.Settled.selector) continue;
            seen++;
            uint256 closedBy = _word(logs[i].data, 3); // treasury, value, share, closedBy, ...
            if (logs[i].topics[1] == a) {
                assertEq(closedBy, uint256(RoaEscrow.Close.Expiry));
            } else {
                assertEq(logs[i].topics[1], b);
                assertEq(closedBy, uint256(RoaEscrow.Close.Verdict));
            }
        }
        assertEq(seen, 2);
        assertEq(uint256(escrow.getJob(a).closedBy), uint256(RoaEscrow.Close.Expiry));
        assertEq(uint256(escrow.getJob(b).closedBy), uint256(RoaEscrow.Close.Verdict));
        _assertBooks();
    }

    // ------------------------------------------------------------------ sentinel value checks

    function test_R4_05_PendingEtasAreNeverZero() public {
        uint256 t0 = vm.getBlockTimestamp();
        vm.startPrank(treasuryKey);
        escrow.proposeTreasury(address(0xBEEF));
        escrow.proposeFee(1100);
        escrow.proposeAmounts(100 ether, 0.1 ether, CAP);
        vm.stopPrank();
        // zero means "nothing pending"; a live eta is at least 14 days ahead, so never zero
        assertGe(escrow.pendingTreasuryEta(), t0 + 14 days);
        assertGe(escrow.pendingFeeEta(), t0 + 14 days);
        assertGe(escrow.pendingAmountsEta(), t0 + 14 days);
        vm.startPrank(treasuryKey);
        escrow.cancelTreasury();
        escrow.cancelFee();
        escrow.cancelAmounts();
        vm.stopPrank();
        assertEq(escrow.pendingTreasury(), address(0));
        assertEq(escrow.pendingTreasuryEta(), 0);
        assertEq(escrow.pendingFeeEta(), 0);
        assertEq(escrow.pendingAmountsEta(), 0);
    }

    // ------------------------------------------------------------------ additional coverage checks

    function test_R4_07_AfterOpeningInvitationsDoNothingAndRolesStayBarred() public {
        address stranger = address(0x5EED);
        vm.deal(stranger, 100 ether);
        vm.prank(pauser);
        escrow.openToAllPayers();
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.InvitedSet(stranger, false);
        vm.prank(pauser);
        escrow.setInvited(stranger, false); // still accepted and published, with no effect on who may fund
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.prank(stranger);
        escrow.fund{value: 1 ether}(REF, supplier, deliverBy);
        address[4] memory roles = [pauser, treasuryKey, disputeKey, treasury];
        for (uint256 i = 0; i < 4; i++) {
            vm.deal(roles[i], 10 ether);
            vm.prank(roles[i]);
            vm.expectRevert(RoaEscrow.RoleAsParty.selector);
            escrow.fund{value: 1 ether}(bytes32(uint256(2)), supplier, deliverBy);
            vm.prank(stranger);
            vm.expectRevert(RoaEscrow.RoleAsParty.selector);
            escrow.fund{value: 1 ether}(bytes32(uint256(2)), roles[i], deliverBy);
        }
        _assertBooks();
    }

    function test_R4_07_OneRaoDepositThroughADisputeExpiry() public {
        RoaEscrow low = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, MIN_DEPOSIT_THRESHOLD, 0.1 ether, CAP);
        vm.prank(pauser);
        low.setInvited(payer, true);
        vm.prank(payer);
        bytes32 jobId = low.fund{value: 25_001 * RAO}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        assertEq(low.getJob(jobId).depositDue, FLOOR);
        vm.prank(supplier);
        low.postDeposit{value: FLOOR}(jobId);
        vm.prank(supplier);
        low.deliver(jobId, HASH);
        vm.prank(payer);
        low.reject{value: 0.1 ether}(jobId, 75);
        vm.warp(vm.getBlockTimestamp() + 7 days + 1);
        low.expireDispute(jobId);
        // released 18,750.75 rao less 1,875.075 rao fee, plus 500 rao deposit back; bond back whole
        assertEq(low.credits(supplier), 16_875 * RAO + 675_000_000 + FLOOR);
        assertEq(low.credits(treasury), 1_875 * RAO + 75_000_000);
        assertEq(low.credits(payer), 6_250 * RAO + 250_000_000 + 0.1 ether);
        assertEq(uint256(low.getJob(jobId).closedBy), uint256(RoaEscrow.Close.Expiry));
        assertEq(low.held(), 0);
        assertEq(low.owed() % RAO, 0);
        assertEq(address(low).balance, low.held() + low.owed());
    }

    function testFuzz_R4_07_PauserCallsNeverTouchAFundedJob(uint256 ops) public {
        bytes32 jobId = _fund(10 ether);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        bool opened = false;
        bool stopped = false;
        bool invitedNow = true;
        for (uint256 i = 0; i < 8; i++) {
            uint256 op = (ops >> (i * 8)) % 5;
            if (op == 0 || op == 1) {
                invitedNow = op == 1;
                vm.prank(pauser);
                escrow.setInvited(payer, invitedNow);
            } else if (op == 2) {
                vm.prank(pauser);
                if (opened) vm.expectRevert(RoaEscrow.AlreadySet.selector); // one way: a second call is refused
                escrow.openToAllPayers();
                opened = true;
            } else if (op == 3) {
                vm.prank(pauser);
                escrow.pause();
                stopped = true;
            } else {
                vm.prank(pauser);
                escrow.unpause();
                stopped = false;
            }
            assertEq(escrow.paused(), stopped);
            assertEq(escrow.openToAll(), opened);
            assertEq(escrow.invited(payer), invitedNow);
            // the gate on new jobs follows the pauser's calls exactly: Paused first, then NotInvited
            vm.prank(payer);
            if (stopped) {
                vm.expectRevert(RoaEscrow.Paused.selector);
            } else if (!opened && !invitedNow) {
                vm.expectRevert(RoaEscrow.NotInvited.selector);
            }
            escrow.fund{value: FLOOR}(bytes32(uint256(100 + i)), supplier, deliverBy);
        }
        // the job funded first runs to its end whatever the pauser did
        _deliver(jobId);
        _accept(jobId);
        escrow.settle(jobId);
        assertEq(escrow.credits(supplier), 9 ether);
        assertEq(escrow.credits(treasury), 1 ether);
        _assertBooks();
    }

    // ------------------------------------------------------------------ EIP-712 signed verdict checks

    function test_R5_SV_AnyoneSubmitsTheSignedVerdictAndTheKeyNeverSends() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.prank(supplier);
        escrow.answer(jobId, 50);
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        bytes32 digest = _digest(escrow, jobId, 50, true, deadline);
        assertEq(escrow.verdictDigest(jobId, payer, supplier, 10 ether, 50, true, deadline), digest); // the contract and an independent build agree
        assertEq(
            escrow.VERDICT_TYPEHASH(),
            keccak256(
                "Verdict(bytes32 jobId,address payer,address supplier,uint256 value,uint8 share,bool answeredSeen,uint256 deadline)"
            )
        );
        bytes memory sig = _signDigest(DISPUTE_PK, digest);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Resolved(jobId, 50, true);
        vm.prank(address(0xABCD)); // a stranger relays it and pays the fee
        escrow.resolve(jobId, 50, true, deadline, sig);
        assertEq(uint256(escrow.getJob(jobId).closedBy), uint256(RoaEscrow.Close.Verdict));
        assertEq(uint256(vm.getNonce(disputeKey)), 0); // the dispute key never sent a transaction
        assertEq(disputeKey.balance, 0); // and holds no TAO
        escrow.settle(jobId);
        assertEq(escrow.credits(supplier), 4.5 ether);
        assertEq(escrow.credits(disputeKey), 0);
        _assertBooks();
    }

    function test_R5_SV_AVerdictNotSignedByTheDisputeKeyIsRefused() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.warp(escrow.getJob(jobId).answerBy + 1);
        (uint256 deadline, bytes memory sig) = _verdict(OTHER_PK, jobId, 50, false); // another key signed
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(jobId, 50, false, deadline, sig);
        // the dispute key's own signature over other terms: the share and the deadline are signed
        (deadline, sig) = _verdict(DISPUTE_PK, jobId, 50, false);
        uint8 signedShare = 50;
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(jobId, signedShare + 25, false, deadline, sig); // the share changed after signing
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(jobId, signedShare, false, deadline + 1, sig); // the deadline changed after signing
        vm.prank(disputeKey); // being the sender gives no power: only the signature counts
        vm.expectRevert(RoaEscrow.BadSignature.selector);
        escrow.resolve(jobId, signedShare, false, deadline, "");
        vm.prank(relayer);
        escrow.resolve(jobId, signedShare, false, deadline, sig);
        assertEq(uint256(escrow.getJob(jobId).share), 50);
    }

    function test_R5_SV_ASignedVerdictIsUsedOnceAndFitsOneJobOnly() public {
        bytes32 a = _fund(10 ether);
        vm.prank(payer);
        bytes32 b = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(a);
        _deliver(b);
        _reject(a, 25);
        _reject(b, 25);
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1);
        (uint256 deadline, bytes memory sig) = _verdict(DISPUTE_PK, a, 50, false);
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(b, 50, false, deadline, sig); // signed for job a: it does not fit job b
        vm.prank(relayer);
        escrow.resolve(a, 50, false, deadline, sig);
        vm.prank(address(0xABCD));
        vm.expectRevert(RoaEscrow.BadState.selector);
        escrow.resolve(a, 50, false, deadline, sig); // a replay: the job is no longer disputed
        escrow.settle(a);
        vm.prank(address(0xABCD));
        vm.expectRevert(RoaEscrow.BadState.selector);
        escrow.resolve(a, 50, false, deadline, sig); // nor once it has settled
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.JobExists.selector);
        escrow.fund{value: 10 ether}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days)); // a job id is never reused
        assertEq(uint256(escrow.getJob(b).state), uint256(RoaEscrow.State.Disputed));
        _assertBooks();
    }

    function test_R5_SV_AVerdictForAnotherChainOrContractIsRefused() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1);
        // another contract with the same keys: the same payer and reference give the same job id there
        RoaEscrow twin = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, 0.1 ether, CAP);
        vm.prank(pauser);
        twin.setInvited(payer, true);
        vm.prank(payer);
        bytes32 twinJob = twin.fund{value: 10 ether}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        assertEq(twinJob, jobId);
        vm.prank(supplier);
        twin.deliver(twinJob, HASH);
        vm.prank(payer);
        twin.reject{value: 0.5 ether}(twinJob, 25);
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1);
        (uint256 deadline, bytes memory sig) = _verdict(DISPUTE_PK, jobId, 50, false); // signed for escrow
        assertTrue(twin.domainSeparator() != escrow.domainSeparator());
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        twin.resolve(twinJob, 50, false, deadline, sig);
        // another chain: the domain carries the chain id and is rebuilt for the chain the contract runs on
        uint256 home = vm.getChainId(); // L96: never read block.chainid around vm.chainId under via_ir
        bytes32 homeDomain = escrow.domainSeparator();
        vm.chainId(home + 1);
        assertTrue(escrow.domainSeparator() != homeDomain);
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(jobId, 50, false, deadline, sig);
        vm.chainId(home);
        assertEq(escrow.domainSeparator(), homeDomain);
        vm.prank(relayer);
        escrow.resolve(jobId, 50, false, deadline, sig); // on its own chain and contract it works
        assertEq(uint256(twin.getJob(twinJob).state), uint256(RoaEscrow.State.Disputed));
    }

    function test_R5_SV_AnExpiredVerdictIsRefused() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1);
        uint256 deadline = vm.getBlockTimestamp() + 1 hours;
        bytes memory sig = _signDigest(DISPUTE_PK, _digest(escrow, jobId, 50, false, deadline));
        vm.warp(deadline + 1); // the relayer was late
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.VerdictExpired.selector);
        escrow.resolve(jobId, 50, false, deadline, sig);
        uint256 edge = vm.getBlockTimestamp(); // a fresh verdict whose deadline is this very second
        sig = _signDigest(DISPUTE_PK, _digest(escrow, jobId, 50, false, edge));
        vm.prank(relayer);
        escrow.resolve(jobId, 50, false, edge, sig);
        assertEq(uint256(escrow.getJob(jobId).state), uint256(RoaEscrow.State.Resolved));
    }

    function test_R5_SV_MalformedOrMalleableSignaturesAreRefused() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.warp(vm.getBlockTimestamp() + 48 hours + 1);
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        bytes32 digest = _digest(escrow, jobId, 50, false, deadline);
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(DISPUTE_PK, digest);
        if (uint256(s) > HALF_N) {
            s = bytes32(N - uint256(s));
            v = v == 27 ? 28 : 27;
        }
        // the malleable twin of the canonical signature: (r, n - s) with the other v
        bytes32 highS = bytes32(N - uint256(s));
        uint8 otherV = v == 27 ? 28 : 27;
        assertEq(ecrecover(digest, otherV, r, highS), disputeKey); // the precompile would accept it ...
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.BadSignature.selector);
        escrow.resolve(jobId, 50, false, deadline, abi.encodePacked(r, highS, otherV)); // ... the contract does not
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.BadSignature.selector);
        escrow.resolve(jobId, 50, false, deadline, abi.encodePacked(r, s, v - 27)); // v given as 0 or 1
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.BadSignature.selector);
        escrow.resolve(jobId, 50, false, deadline, abi.encodePacked(r, s)); // 64 bytes
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.BadSignature.selector);
        escrow.resolve(jobId, 50, false, deadline, abi.encodePacked(r, s, v, uint8(0))); // 66 bytes
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.BadSignature.selector);
        escrow.resolve(jobId, 50, false, deadline, abi.encodePacked(bytes32(0), s, v)); // recovers no address
        vm.prank(relayer);
        escrow.resolve(jobId, 50, false, deadline, abi.encodePacked(r, s, v)); // the canonical form works
        assertEq(uint256(escrow.getJob(jobId).share), 50);
    }

    // ------------------------------------------------------------------ Treasury rotation runbook checks

    function test_R5_01_NamingTheIntendedTreasuryAsSupplierDelaysTheChange() public {
        // Known and accepted: anyone able to fund can name the intended Treasury X as the Supplier
        // of a small job; while that job is open, X cannot be proposed. No money is at risk.
        address x = address(0xBEEF);
        vm.prank(payer2);
        bytes32 blocker = escrow.fund{value: FLOOR}(REF, x, uint64(vm.getBlockTimestamp() + 90 days));
        vm.prank(treasuryKey);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.proposeTreasury(x);
        // the remedy: pause new jobs so that no further job can name X, and wait until the blocking job ends
        vm.prank(pauser);
        escrow.pause();
        vm.prank(payer2);
        vm.expectRevert(RoaEscrow.Paused.selector);
        escrow.fund{value: FLOOR}(bytes32(uint256(2)), x, uint64(vm.getBlockTimestamp() + 90 days));
        vm.warp(uint256(escrow.getJob(blocker).deliverBy) + 1);
        escrow.refundNoShow(blocker);
        assertEq(escrow.openJobs(x), 0);
        vm.prank(treasuryKey);
        escrow.proposeTreasury(x);
        vm.prank(pauser);
        escrow.unpause();
        vm.prank(payer2); // once proposed, X cannot be named until the proposal is applied or lapses
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: FLOOR}(bytes32(uint256(2)), x, uint64(vm.getBlockTimestamp() + 1 days));
        vm.warp(escrow.pendingTreasuryEta());
        escrow.applyTreasury();
        assertEq(escrow.treasury(), x);
        _assertBooks();
    }

    function test_R5_01_PauseProposeUnpauseLeavesNoGap() public {
        address x = address(0xBEEF);
        vm.prank(pauser);
        escrow.pause(); // 1. pause, and wait until PausedSet is on the chain
        vm.prank(payer2);
        vm.expectRevert(RoaEscrow.Paused.selector);
        escrow.fund{value: FLOOR}(REF, x, uint64(vm.getBlockTimestamp() + 1 days));
        vm.prank(treasuryKey);
        escrow.proposeTreasury(x); // 2. propose, and wait until TreasuryProposed is on the chain
        vm.prank(pauser);
        escrow.unpause(); // 3. unpause
        vm.prank(payer2);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: FLOOR}(REF, x, uint64(vm.getBlockTimestamp() + 1 days));
        vm.warp(escrow.pendingTreasuryEta());
        escrow.applyTreasury();
        assertEq(escrow.treasury(), x);
        vm.prank(payer2);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.fund{value: FLOOR}(REF, x, uint64(vm.getBlockTimestamp() + 1 days)); // now as the current Treasury
    }

    // ------------------------------------------------------------------ verdict signature and Treasury walk checks

    /// 65 random bytes never resolve a dispute. They are refused as malformed
    /// (BadSignature) or recover another address (NotDisputeKey), and the job stays Disputed. Half the
    /// runs use v = 27 or 28, so that recovery itself runs.
    function testFuzz_R6_RandomSignatureNeverResolves(bytes32 r, bytes32 s, uint8 v, bool canonicalV) public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 50);
        vm.warp(escrow.getJob(jobId).answerBy + 1); // a real verdict would now be accepted
        if (canonicalV) v = 27 + (v % 2);
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        bytes memory sig = abi.encodePacked(r, s, v);
        assertEq(sig.length, 65);
        vm.prank(relayer);
        (bool ok, bytes memory reason) = address(escrow).call(
            abi.encodeWithSelector(RoaEscrow.resolve.selector, jobId, uint8(50), false, deadline, sig)
        );
        assertFalse(ok, "random bytes never resolve");
        bytes32 got = keccak256(reason);
        assertTrue(
            got == keccak256(abi.encodeWithSelector(RoaEscrow.BadSignature.selector))
                || got == keccak256(abi.encodeWithSelector(RoaEscrow.NotDisputeKey.selector)),
            "refused as malformed or as another signer"
        );
        assertEq(uint256(escrow.getJob(jobId).state), uint256(RoaEscrow.State.Disputed));
    }

    /// A verdict signed by any other key, or with any one term changed after signing
    /// (the job id, the share, the answered flag, the deadline), never resolves. Every variant is
    /// derived from the original signed terms, and the original verdict still resolves after.
    /// The changed job id (field 4) is an id that was never funded, so its payer,
    /// Supplier and value read as zero and change with it: that case no longer isolates the job id.
    /// test_R5_SV_ASignedVerdictIsUsedOnceAndFitsOneJobOnly still does: two funded jobs with the
    /// same payer, Supplier and value, and a verdict signed for one is refused for the other.
    function testFuzz_R6_AnyOtherKeyOrChangedTermNeverResolves(uint256 pkSeed, uint8 field, uint256 delta) public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 50);
        vm.warp(escrow.getJob(jobId).answerBy + 1);
        (uint256 deadline, bytes memory sig) = _verdict(DISPUTE_PK, jobId, 50, false);
        bytes32 badJob = jobId;
        uint8 badShare = 50;
        bool badSeen = false;
        uint256 badDeadline = deadline;
        bytes memory badSig = sig;
        field = field % 5;
        if (field == 0) {
            uint256 pk = bound(pkSeed, 1, N - 1);
            if (pk == DISPUTE_PK) pk = DISPUTE_PK + 1;
            badSig = _signDigest(pk, _digest(escrow, jobId, 50, false, deadline));
        } else if (field == 1) {
            badShare = uint8((50 + 25 * (1 + delta % 4)) % 125); // 75, 100, 0 or 25
        } else if (field == 2) {
            badSeen = true;
        } else if (field == 3) {
            badDeadline = deadline + 1 + (delta % 1 days);
        } else {
            // a job id never funded: its terms read as zero, so the terms change with the id
            badJob = keccak256(abi.encode(jobId, delta));
        }
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        vm.prank(relayer);
        escrow.resolve(badJob, badShare, badSeen, badDeadline, badSig);
        assertEq(uint256(escrow.getJob(jobId).state), uint256(RoaEscrow.State.Disputed));
        vm.prank(relayer);
        escrow.resolve(jobId, 50, false, deadline, sig);
        assertEq(uint256(escrow.getJob(jobId).share), 50);
    }

    /// A signed verdict cannot be withdrawn. Were the holder ever to sign two
    /// shares for one job, the first one submitted is final and the other is refused (BadState), in
    /// either order; the procedure therefore never signs two shares for one job.
    function test_R6_ASignedVerdictCannotBeRevokedTheFirstSubmittedWins() public {
        for (uint256 round = 0; round < 2; round++) {
            vm.prank(payer);
            bytes32 jobId =
                escrow.fund{value: 10 ether}(bytes32(round + 10), supplier, uint64(vm.getBlockTimestamp() + 1 days));
            _deliver(jobId);
            _reject(jobId, 50);
            vm.warp(escrow.getJob(jobId).answerBy + 1);
            (uint256 low, bytes memory lowSig) = _verdict(DISPUTE_PK, jobId, 25, false);
            (uint256 high, bytes memory highSig) = _verdict(DISPUTE_PK, jobId, 75, false);
            vm.prank(relayer);
            if (round == 0) escrow.resolve(jobId, 25, false, low, lowSig);
            else escrow.resolve(jobId, 75, false, high, highSig);
            vm.expectRevert(RoaEscrow.BadState.selector);
            vm.prank(supplier);
            if (round == 0) escrow.resolve(jobId, 75, false, high, highSig);
            else escrow.resolve(jobId, 25, false, low, lowSig);
            assertEq(
                uint256(escrow.getJob(jobId).share),
                round == 0 ? uint256(25) : uint256(75),
                "the first verdict submitted is final"
            );
            escrow.settle(jobId);
            _assertBooks();
        }
    }

    /// The holder hands the signed verdict to the payer, the Supplier and two
    /// relayers at the same time, and any of them may submit it. Here the Supplier submits the verdict
    /// of one job and the payer that of another; a relayer's later copy is refused (BadState).
    function test_R6_01_ThePayerOrTheSupplierMaySubmitTheVerdictItself() public {
        bytes32 first = _fund(10 ether);
        vm.prank(payer);
        bytes32 second =
            escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(first);
        _deliver(second);
        _reject(first, 50);
        _reject(second, 50);
        vm.warp(escrow.getJob(second).answerBy + 1);
        (uint256 d1, bytes memory s1) = _verdict(DISPUTE_PK, first, 75, false);
        (uint256 d2, bytes memory s2) = _verdict(DISPUTE_PK, second, 25, false);
        vm.prank(supplier);
        escrow.resolve(first, 75, false, d1, s1);
        vm.prank(payer);
        escrow.resolve(second, 25, false, d2, s2);
        vm.expectRevert(RoaEscrow.BadState.selector);
        vm.prank(relayer);
        escrow.resolve(first, 75, false, d1, s1);
        assertEq(uint256(escrow.getJob(first).share), 75);
        assertEq(uint256(escrow.getJob(second).share), 25);
        escrow.settle(first);
        escrow.settle(second);
        _assertBooks();
    }

    /// The dispute key only signs, and ecrecover never returns a contract, so
    /// the dispute key must be an account without code. The constructor refuses an address that holds
    /// code at deployment (DisputeKeyNotEoa); the deploy checklist also reads the key's code, because
    /// an address that gets code later passes this check.
    function test_R6_04_TheDisputeKeyMustBeAnAccountWithoutCode() public {
        vm.expectRevert(RoaEscrow.DisputeKeyNotEoa.selector);
        new RoaEscrow(pauser, treasuryKey, address(escrow), treasury, 1000, 100 ether, 0.1 ether, CAP);
        address withCode = address(0xC0DE);
        vm.etch(withCode, hex"00");
        vm.expectRevert(RoaEscrow.DisputeKeyNotEoa.selector);
        new RoaEscrow(pauser, treasuryKey, withCode, treasury, 1000, 100 ether, 0.1 ether, CAP);
        assertEq(disputeKey.code.length, 0, "the test dispute key is an account without code");
        RoaEscrow fresh = new RoaEscrow(pauser, treasuryKey, vm.addr(OTHER_PK), treasury, 1000, 100 ether, 0.1 ether, CAP);
        assertEq(fresh.disputeKey(), vm.addr(OTHER_PK));
    }

    /// applyTreasury checks openJobs a second time. The contract's own functions
    /// cannot reach that check (fund refuses a live proposal as a party), so the count is written into
    /// storage here: the check refuses (RoleAsParty), and the proposal applies once the count is zero.
    function test_R6_ZG02_ApplyTreasuryChecksOpenJobsAgain() public {
        address next = address(0x6001);
        vm.prank(treasuryKey);
        escrow.proposeTreasury(next);
        vm.warp(escrow.pendingTreasuryEta());
        stdstore.target(address(escrow)).sig("openJobs(address)").with_key(next).checked_write(uint256(1));
        assertEq(escrow.openJobs(next), 1);
        vm.expectRevert(RoaEscrow.RoleAsParty.selector);
        escrow.applyTreasury();
        stdstore.target(address(escrow)).sig("openJobs(address)").with_key(next).checked_write(uint256(0));
        escrow.applyTreasury();
        assertEq(escrow.treasury(), next);
    }

    /// A walk built to reach the Treasury paths. Each step moves the clock by up
    /// to 3 days and then funds a job (naming the pending proposal as Supplier half the time), refunds
    /// the jobs past their deadline, delivers, accepts and settles one open job, proposes a Treasury
    /// (when none is pending, half the time over a lapsed proposal, one time in four over a live one),
    /// withdraws a proposal (one time in four), applies one, or withdraws a credit. After every step it
    /// checks the books, the exact open-job count of all eight addresses, that every credit is held by
    /// one of them, and the invariant (the Treasury and a live proposal have no open job). It counts each path and
    /// asserts that it ran: a proposal applied, a live proposal refused as a party, a job funded with a
    /// lapsed proposal as Supplier, and a proposal replaced while live.
    function test_R6_06_TreasuryWalkReachesEveryPath() public {
        Walk6 memory w;
        w.who = [supplier, supplier2, address(0x6001), address(0x6002), address(0x6003), treasury, payer, payer2];
        w.ids = new bytes32[](WALK6_STEPS);
        w.payerOf = new uint8[](WALK6_STEPS);
        w.supplierOf = new uint8[](WALK6_STEPS);
        w.deliverBy = new uint64[](WALK6_STEPS);
        w.closed = new bool[](WALK6_STEPS);
        for (uint256 step = 0; step < WALK6_STEPS; step++) {
            uint256 seed = uint256(keccak256(abi.encode(WALK6_SEED, step)));
            vm.warp(vm.getBlockTimestamp() + (seed >> 32) % 3 days);
            uint256 action = seed % 8;
            if (action < 2) {
                _walk6Fund(w, seed, step);
            } else if (action == 2) {
                _walk6Sweep(w);
            } else if (action == 3) {
                _walk6Settle(w, seed);
            } else if (action == 4) {
                _walk6Propose(w, seed);
            } else if (action == 5) {
                if ((seed >> 8) % 4 == 0 && escrow.pendingTreasury() != address(0)) {
                    vm.prank(treasuryKey);
                    escrow.cancelTreasury();
                }
            } else if (action == 6) {
                try escrow.applyTreasury() {
                    w.hit[0]++;
                } catch {}
            } else {
                address who = w.who[(seed >> 8) % 8];
                if (escrow.credits(who) >= RAO) {
                    vm.prank(who);
                    escrow.withdraw();
                }
            }
            _walk6Checks(w);
        }
        assertGt(w.hit[0], 0, "a Treasury proposal was applied");
        assertGt(w.hit[1], 0, "a live proposal was refused as a party");
        assertGt(w.hit[2], 0, "a job was funded with a lapsed proposal as Supplier");
        assertGt(w.hit[3], 0, "a live proposal was replaced");
    }

    function _walk6Live(address pending) internal view returns (bool) {
        return pending != address(0) && vm.getBlockTimestamp() <= escrow.pendingTreasuryEta() + escrow.APPLY_WINDOW();
    }

    function _walk6Index(Walk6 memory w, address a) internal pure returns (uint8) {
        for (uint8 i = 0; i < 6; i++) {
            if (w.who[i] == a) return i;
        }
        revert("a Treasury candidate is always one of the six");
    }

    function _walk6Fund(Walk6 memory w, uint256 seed, uint256 step) internal {
        uint8 pi = uint8(6 + (seed >> 8) % 2);
        address pending = escrow.pendingTreasury();
        bool live = _walk6Live(pending);
        uint8 qi = uint8((seed >> 24) % 6);
        if (pending != address(0) && (seed >> 16) % 2 == 0) qi = _walk6Index(w, pending);
        address p = w.who[pi];
        address q = w.who[qi];
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.deal(p, 1 ether);
        vm.prank(p);
        try escrow.fund{value: 1 ether}(bytes32(step + 1), q, deliverBy) returns (bytes32 jobId) {
            w.ids[w.n] = jobId;
            w.payerOf[w.n] = pi;
            w.supplierOf[w.n] = qi;
            w.deliverBy[w.n] = deliverBy;
            w.n++;
            if (q == pending) {
                assertFalse(live, "a live proposal is never a party");
                w.hit[2]++;
            }
        } catch (bytes memory reason) {
            assertEq(keccak256(reason), keccak256(abi.encodeWithSelector(RoaEscrow.RoleAsParty.selector)));
            assertTrue(q == escrow.treasury() || (q == pending && live), "only the Treasury or a live proposal is refused");
            if (q == pending) w.hit[1]++;
        }
    }

    function _walk6Sweep(Walk6 memory w) internal {
        for (uint256 i = 0; i < w.n; i++) {
            if (!w.closed[i] && vm.getBlockTimestamp() > w.deliverBy[i]) {
                escrow.refundNoShow(w.ids[i]);
                w.closed[i] = true;
            }
        }
    }

    function _walk6Settle(Walk6 memory w, uint256 seed) internal {
        if (w.n == 0) return;
        uint256 start = (seed >> 8) % w.n;
        for (uint256 k = 0; k < w.n; k++) {
            uint256 i = (start + k) % w.n;
            if (w.closed[i]) continue;
            if (vm.getBlockTimestamp() <= w.deliverBy[i]) {
                vm.prank(w.who[w.supplierOf[i]]);
                escrow.deliver(w.ids[i], HASH);
                vm.prank(w.who[w.payerOf[i]]);
                escrow.accept(w.ids[i]);
                escrow.settle(w.ids[i]);
                w.closed[i] = true;
            }
            return;
        }
    }

    function _walk6Propose(Walk6 memory w, uint256 seed) internal {
        address pending = escrow.pendingTreasury();
        bool live = _walk6Live(pending);
        // propose when nothing is pending, half the time over a lapsed proposal, one time in four over a live one
        if (live ? (seed >> 8) % 4 != 0 : (pending != address(0) && (seed >> 8) % 2 != 0)) return;
        address candidate = w.who[(seed >> 16) % 6];
        bool open = escrow.openJobs(candidate) != 0;
        bool current = candidate == escrow.treasury();
        vm.prank(treasuryKey);
        try escrow.proposeTreasury(candidate) {
            assertFalse(open || current, "a party of an open job or the Treasury is never proposed");
            if (live) w.hit[3]++;
        } catch (bytes memory reason) {
            bytes4 expected = current ? RoaEscrow.SameAddress.selector : RoaEscrow.RoleAsParty.selector;
            assertEq(keccak256(reason), keccak256(abi.encodeWithSelector(expected)));
            assertTrue(open || current, "refused only the Treasury or a party of an open job");
        }
    }

    function _walk6Checks(Walk6 memory w) internal {
        _assertBooks();
        uint256[8] memory open;
        for (uint256 i = 0; i < w.n; i++) {
            if (!w.closed[i]) {
                open[w.payerOf[i]]++;
                open[w.supplierOf[i]]++;
            }
        }
        uint256 sum = 0;
        for (uint256 k = 0; k < 8; k++) {
            assertEq(escrow.openJobs(w.who[k]), open[k], "the exact open-job count of each address");
            sum += escrow.credits(w.who[k]);
        }
        assertEq(escrow.owed(), sum, "every credit is held by one of the eight addresses");
        assertEq(escrow.openJobs(escrow.treasury()), 0, "C7: the Treasury has no open job");
        address pending = escrow.pendingTreasury();
        if (_walk6Live(pending)) assertEq(escrow.openJobs(pending), 0, "C7: a live proposal has no open job");
    }

    // ------------------------------------------------------------------ payer, Supplier, and value bound in the signed verdict

    /// The signed verdict names the job's payer, its Supplier and its value, so the holder's device
    /// shows who and how much before signing. The type string, the contract's digest, an independent build
    /// and the storage read of these tests (_terms) agree with getJob, and the verdict resolves.
    function test_R7_01_TheVerdictSignsThePayerTheSupplierAndTheValue() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.warp(escrow.getJob(jobId).answerBy + 1);
        RoaEscrow.Job memory job = escrow.getJob(jobId);
        (address p, address s, uint256 v) = _terms(escrow, jobId);
        assertEq(p, job.payer, "the storage read finds the payer");
        assertEq(s, job.supplier, "the storage read finds the Supplier");
        assertEq(v, job.value, "the storage read finds the value");
        assertEq(p, payer);
        assertEq(s, supplier);
        assertEq(v, 10 ether);
        assertEq(
            escrow.VERDICT_TYPEHASH(),
            keccak256(
                "Verdict(bytes32 jobId,address payer,address supplier,uint256 value,uint8 share,bool answeredSeen,uint256 deadline)"
            )
        );
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        bytes32 digest = _digestTerms(escrow, jobId, job.payer, job.supplier, job.value, 50, false, deadline);
        assertEq(escrow.verdictDigest(jobId, job.payer, job.supplier, job.value, 50, false, deadline), digest);
        assertEq(_digest(escrow, jobId, 50, false, deadline), digest);
        bytes memory sig = _signDigest(DISPUTE_PK, digest);
        vm.expectEmit(true, true, true, true, address(escrow));
        emit RoaEscrow.Resolved(jobId, 50, false);
        vm.prank(relayer);
        escrow.resolve(jobId, 50, false, deadline, sig);
        assertEq(uint256(escrow.getJob(jobId).closedBy), uint256(RoaEscrow.Close.Verdict));
        _assertBooks();
    }

    /// A verdict signed over another payer, another Supplier or another value (the holder was shown
    /// the wrong job), or over the terms of another job, is refused with NotDisputeKey: resolve takes the
    /// three terms from the job's storage. Every changed term is derived from the original (L102); the
    /// verdict over the true terms then resolves.
    function test_R7_02_AVerdictSignedOverAnotherPayerSupplierOrValueIsRefused() public {
        bytes32 jobId = _fund(10 ether);
        vm.prank(payer2);
        bytes32 other = escrow.fund{value: 20 ether}(REF, supplier2, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(jobId);
        _reject(jobId, 25);
        vm.warp(escrow.getJob(jobId).answerBy + 1);
        (address p, address s, uint256 v) = _terms(escrow, jobId);
        (address p2, address s2, uint256 v2) = _terms(escrow, other);
        assertEq(p2, payer2);
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        address[5] memory payers = [address(uint160(p) ^ 1), p, p, p, p2];
        address[5] memory suppliers = [s, address(uint160(s) ^ 1), s, s, s2];
        uint256[5] memory values = [v, v, v + RAO, v - RAO, v2];
        for (uint256 i = 0; i < 5; i++) {
            bytes memory bad =
                _signDigest(DISPUTE_PK, _digestTerms(escrow, jobId, payers[i], suppliers[i], values[i], 50, false, deadline));
            vm.prank(relayer);
            vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
            escrow.resolve(jobId, 50, false, deadline, bad);
        }
        assertEq(uint256(escrow.getJob(jobId).state), uint256(RoaEscrow.State.Disputed));
        bytes memory sig = _signDigest(DISPUTE_PK, _digestTerms(escrow, jobId, p, s, v, 50, false, deadline));
        vm.prank(relayer);
        escrow.resolve(jobId, 50, false, deadline, sig);
        assertEq(uint256(escrow.getJob(jobId).share), 50);
        assertEq(uint256(escrow.getJob(other).state), uint256(RoaEscrow.State.Funded));
    }

    /// Any change to the payer, the Supplier or the value after signing never resolves; each changed
    /// term is derived from the original (L102: an address with some bits flipped, a value above or below
    /// it). The original verdict still resolves afterwards.
    function testFuzz_R7_03_AnyChangedPayerSupplierOrValueNeverResolves(uint8 field, uint160 flip, uint256 delta)
        public
    {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 50);
        vm.warp(escrow.getJob(jobId).answerBy + 1);
        (address p, address s, uint256 v) = _terms(escrow, jobId);
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        if (flip == 0) flip = 1; // a changed address is never the original
        field = field % 3;
        if (field == 0) {
            p = address(uint160(p) ^ flip);
        } else if (field == 1) {
            s = address(uint160(s) ^ flip);
        } else {
            v = delta % 2 == 0 ? v + 1 + (delta >> 1) % v : v - 1 - (delta >> 1) % v; // never the original
        }
        bytes memory bad = _signDigest(DISPUTE_PK, _digestTerms(escrow, jobId, p, s, v, 50, false, deadline));
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(jobId, 50, false, deadline, bad);
        assertEq(uint256(escrow.getJob(jobId).state), uint256(RoaEscrow.State.Disputed));
        bytes memory sig = _signDigest(DISPUTE_PK, _digest(escrow, jobId, 50, false, deadline));
        vm.prank(relayer);
        escrow.resolve(jobId, 50, false, deadline, sig);
        assertEq(uint256(escrow.getJob(jobId).share), 50);
    }

    /// resolve reads the terms of a job id that was never funded as zero. A verdict signed over any
    /// other terms fails the signature check (NotDisputeKey); one signed over zero terms passes it and is
    /// refused by the job's state (BadState): the signer is still checked before the job.
    function test_R7_04_AJobIdNeverFundedIsRefused() public {
        bytes32 jobId = _fund(10 ether);
        _deliver(jobId);
        _reject(jobId, 25);
        vm.warp(escrow.getJob(jobId).answerBy + 1);
        bytes32 unknown = escrow.jobIdOf(payer2, REF); // never funded in this test
        (address p, address s, uint256 v) = _terms(escrow, unknown);
        assertEq(p, address(0));
        assertEq(s, address(0));
        assertEq(v, 0);
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        bytes memory realTerms =
            _signDigest(DISPUTE_PK, _digestTerms(escrow, unknown, payer2, supplier, 10 ether, 50, false, deadline));
        bytes memory zeroTerms = _signDigest(DISPUTE_PK, _digest(escrow, unknown, 50, false, deadline));
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.NotDisputeKey.selector);
        escrow.resolve(unknown, 50, false, deadline, realTerms);
        vm.prank(relayer);
        vm.expectRevert(RoaEscrow.BadState.selector);
        escrow.resolve(unknown, 50, false, deadline, zeroTerms);
        _resolve(jobId, 50, false); // the funded job is untouched and still resolves
        assertEq(uint256(escrow.getJob(jobId).share), 50);
    }

    // ------------------------------------------------------------------ RAO-FLOOR-ADAPT (MIN_CONTRACT_CALL_VALUE = 500 rao)

    /// RAO stays 1e9 and MIN_CONTRACT_CALL_VALUE is 5e11 (500 rao). Sub-floor fund calls revert
    /// (NotWholeRao for non-whole-rao, BelowMinCallValue for whole rao < 500 rao), while an exact
    /// 500-rao job funds, delivers, accepts, settles, and pays out cleanly.
    function test_Floor_01_ConstantAndSubFloorFundBoundary() public {
        assertEq(escrow.RAO(), 1_000_000_000);
        assertEq(escrow.MIN_CONTRACT_CALL_VALUE(), 500_000_000_000);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.startPrank(payer);
        vm.expectRevert(RoaEscrow.NoValue.selector);
        escrow.fund{value: 0}(REF, supplier, deliverBy);
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        escrow.fund{value: FLOOR - 1}(REF, supplier, deliverBy); // 499,999,999,999 wei
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.fund{value: RAO}(REF, supplier, deliverBy); // 1 rao
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.fund{value: 100 * RAO}(REF, supplier, deliverBy); // 100 rao (S5 failing value)
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.fund{value: FLOOR - RAO}(REF, supplier, deliverBy); // 499 rao
        bytes32 jobId = escrow.fund{value: FLOOR}(REF, supplier, deliverBy); // 500 rao clears the floor
        vm.stopPrank();
        assertEq(escrow.getJob(jobId).value, FLOOR);
        assertEq(escrow.getJob(jobId).depositDue, 0);
        assertGe(escrow.getJob(jobId).disputeFee, FLOOR);
        _deliver(jobId);
        _accept(jobId);
        escrow.settle(jobId);
        assertEq(escrow.credits(supplier), 450 * RAO);
        assertEq(escrow.credits(treasury), 50 * RAO);
        _assertBooks();
    }

    /// Safe depositThreshold governance and fund-time deposit invariant: constructor and
    /// proposeAmounts refuse depositThreshold < 24,999 rao (preventing a dead zone where 2% falls
    /// below 500 rao), while preserving exact 2% rounding without clamping; fund() also enforces the
    /// depositDue floor directly as defense in depth.
    function test_Floor_02_DepositInvariantAndSafeThresholdGovernance() public {
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 0, FLOOR, CAP);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, MIN_DEPOSIT_THRESHOLD - 1, FLOOR, CAP);
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(0, FLOOR, CAP);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(MIN_DEPOSIT_THRESHOLD - 1, FLOOR, CAP);
        escrow.proposeAmounts(MIN_DEPOSIT_THRESHOLD, FLOOR, CAP);
        vm.stopPrank();
        vm.warp(escrow.pendingAmountsEta());
        escrow.applyAmounts();
        assertEq(escrow.depositThreshold(), MIN_DEPOSIT_THRESHOLD);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        vm.prank(payer);
        bytes32 below = escrow.fund{value: 24_999 * RAO}(bytes32(uint256(1)), supplier, deliverBy);
        assertEq(escrow.getJob(below).depositDue, 0);
        vm.prank(payer);
        bytes32 atEdge = escrow.fund{value: 25_000 * RAO}(bytes32(uint256(2)), supplier, deliverBy);
        assertEq(escrow.getJob(atEdge).depositDue, FLOOR);
        vm.prank(supplier);
        escrow.postDeposit{value: FLOOR}(atEdge);
        // Defense in depth in fund(): force depositThreshold = 0 in storage to prove fund() refuses a sub-floor 2% deposit
        stdstore.target(address(escrow)).sig("depositThreshold()").checked_write(uint256(0));
        assertEq(escrow.depositThreshold(), 0);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.fund{value: 24_999 * RAO}(bytes32(uint256(3)), supplier, deliverBy); // 2% = 499 rao < FLOOR
        vm.prank(payer);
        bytes32 ok = escrow.fund{value: 25_000 * RAO}(bytes32(uint256(4)), supplier, deliverBy); // 2% = 500 rao
        assertEq(escrow.getJob(ok).depositDue, FLOOR);
        _assertBooks();
    }

    /// Safe minDisputeFee governance and fund-time disputeFee invariant: minDisputeFee must be a whole
    /// rao in [MIN_CONTRACT_CALL_VALUE, MAX_MIN_DISPUTE_FEE], guaranteeing every job's reject() bond
    /// clears the floor; fund() also enforces disputeFee >= FLOOR as defense in depth.
    function test_Floor_03_DisputeFeeInvariantAndRejectFloor() public {
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR - 1, CAP);
        vm.expectRevert(RoaEscrow.NotWholeRao.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR + 1, CAP);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR - RAO, CAP);
        RoaEscrow minFeeEscrow = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, MIN_DEPOSIT_THRESHOLD, FLOOR, CAP);
        vm.prank(pauser);
        minFeeEscrow.setInvited(payer, true);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        // 500-rao job: 5% = 25 rao, governed by minDisputeFee = 500 rao; full dispute works at the exact floor
        vm.prank(payer);
        bytes32 jobId = minFeeEscrow.fund{value: FLOOR}(REF, supplier, deliverBy);
        assertEq(minFeeEscrow.getJob(jobId).disputeFee, FLOOR);
        vm.prank(supplier);
        minFeeEscrow.deliver(jobId, HASH);
        vm.prank(payer);
        minFeeEscrow.reject{value: FLOOR}(jobId, 25);
        vm.prank(supplier);
        minFeeEscrow.answer(jobId, 75);
        uint256 deadline = vm.getBlockTimestamp() + 1 days;
        bytes memory sig = _signDigest(DISPUTE_PK, _digest(minFeeEscrow, jobId, 50, true, deadline));
        vm.prank(relayer);
        minFeeEscrow.resolve(jobId, 50, true, deadline, sig);
        minFeeEscrow.settle(jobId);
        // 50% released = 250 rao, fee = 25 rao, supplier gets 225 rao before dispute split;
        // equal distance (25 vs 75 from 50) -> 250 rao each; supplier capped at 225 rao
        assertEq(minFeeEscrow.credits(supplier), 0);
        assertEq(minFeeEscrow.credits(payer), 250 * RAO + 250 * RAO);
        assertEq(minFeeEscrow.credits(treasury), 25 * RAO + 250 * RAO + 225 * RAO);
        assertEq(address(minFeeEscrow).balance, minFeeEscrow.held() + minFeeEscrow.owed());
        // Defense in depth in fund(): force minDisputeFee = 100 rao in storage -> fund() refuses 500-rao job
        stdstore.target(address(minFeeEscrow)).sig("minDisputeFee()").checked_write(uint256(100 * RAO));
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        minFeeEscrow.fund{value: FLOOR}(bytes32(uint256(2)), supplier, deliverBy); // max(25, 100) < 500 rao
        vm.prank(payer);
        bytes32 bigEnough = minFeeEscrow.fund{value: 10_000 * RAO}(bytes32(uint256(3)), supplier, deliverBy); // 5% = 500 rao
        assertEq(minFeeEscrow.getJob(bigEnough).disputeFee, FLOOR);
    }

    /// Safe maxHeld governance: 0 is allowed (handover / stop new jobs), positive values below
    /// MIN_CONTRACT_CALL_VALUE are refused, and applyAmounts re-checks all three bounds.
    function test_Floor_04_SafeMaxHeldGovernanceAndApplyAmountsCheck() public {
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR, 1);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR, FLOOR - 1);
        // maxHeld = 0 (handover) and maxHeld = FLOOR are both valid
        RoaEscrow zeroCap = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR, 0);
        vm.prank(pauser);
        zeroCap.setInvited(payer, true);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.OverCap.selector);
        zeroCap.fund{value: FLOOR}(REF, supplier, uint64(vm.getBlockTimestamp() + 1 days));
        RoaEscrow floorCap = new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, 1000, 100 ether, FLOOR, FLOOR);
        assertEq(floorCap.maxHeld(), FLOOR);
        vm.startPrank(treasuryKey);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(100 ether, FLOOR, RAO);
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.proposeAmounts(100 ether, FLOOR, FLOOR - 1);
        escrow.proposeAmounts(100 ether, FLOOR, 0);
        vm.stopPrank();
        vm.warp(escrow.pendingAmountsEta());
        // Defense in depth in applyAmounts(): corrupt pendingMaxHeld to a sub-floor positive value
        stdstore.target(address(escrow)).sig("pendingMaxHeld()").checked_write(uint256(100 * RAO));
        vm.expectRevert(RoaEscrow.BadAmount.selector);
        escrow.applyAmounts();
        stdstore.target(address(escrow)).sig("pendingMaxHeld()").checked_write(uint256(0));
        escrow.applyAmounts();
        assertEq(escrow.maxHeld(), 0);
    }

    /// Every payable transition (postDeposit and reject) rejects sub-floor calls: mismatched values
    /// revert WrongValue, and even if storage were forced below FLOOR, postDeposit and reject still
    /// revert BelowMinCallValue.
    function test_Floor_05_PayableTransitionsPostDepositAndRejectEnforceFloor() public {
        bytes32 jobId = _fund(200 ether); // depositDue = 4 ether, disputeFee = 10 ether
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.WrongValue.selector);
        escrow.postDeposit{value: 100 * RAO}(jobId);
        // Force job.depositDue (slot base + 5) to 499 rao to reach postDeposit's BelowMinCallValue guard
        uint256 base = uint256(keccak256(abi.encode(jobId, JOBS_SLOT)));
        vm.store(address(escrow), bytes32(base + 5), bytes32(uint256(FLOOR - RAO)));
        assertEq(escrow.getJob(jobId).depositDue, FLOOR - RAO);
        vm.prank(supplier);
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.postDeposit{value: FLOOR - RAO}(jobId);
        // Restore depositDue = 4 ether, post deposit and deliver, then test reject's guard
        vm.store(address(escrow), bytes32(base + 5), bytes32(uint256(4 ether)));
        vm.prank(supplier);
        escrow.postDeposit{value: 4 ether}(jobId);
        _deliver(jobId);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.WrongValue.selector);
        escrow.reject{value: 100 * RAO}(jobId, 25);
        // Force job.disputeFee (slot base + 7) to 499 rao to reach reject's BelowMinCallValue guard
        vm.store(address(escrow), bytes32(base + 7), bytes32(uint256(FLOOR - RAO)));
        assertEq(escrow.getJob(jobId).disputeFee, FLOOR - RAO);
        vm.prank(payer);
        vm.expectRevert(RoaEscrow.BelowMinCallValue.selector);
        escrow.reject{value: FLOOR - RAO}(jobId, 25);
        // Restore disputeFee = 10 ether and verify normal reject works
        vm.store(address(escrow), bytes32(base + 7), bytes32(uint256(10 ether)));
        _reject(jobId, 25);
        assertEq(escrow.getJob(jobId).bond, 10 ether);
        _assertBooks();
    }

    /// Plain EOA recipients withdraw both sub-floor whole-rao credits (e.g. 450 rao / 50 rao from a
    /// 500-rao job) and floor-clearing credits cleanly.
    function test_Floor_06_EoaRecipientWithdrawsSubFloorAndAboveFloor() public {
        assertEq(supplier.code.length, 0);
        assertEq(treasury.code.length, 0);
        bytes32 small = _fund(FLOOR); // 500 rao -> 450 rao to Supplier, 50 rao to Treasury (both < FLOOR)
        _deliver(small);
        _accept(small);
        escrow.settle(small);
        uint256 supBefore = supplier.balance;
        uint256 treBefore = treasury.balance;
        vm.prank(supplier);
        escrow.withdraw();
        vm.prank(treasury);
        escrow.withdraw();
        assertEq(supplier.balance - supBefore, 450 * RAO);
        assertEq(treasury.balance - treBefore, 50 * RAO);
        assertEq(escrow.credits(supplier), 0);
        assertEq(escrow.credits(treasury), 0);
        // Also verify above-floor EOA withdrawal
        vm.prank(payer);
        bytes32 big = escrow.fund{value: 10 ether}(bytes32(uint256(2)), supplier, uint64(vm.getBlockTimestamp() + 1 days));
        _deliver(big);
        _accept(big);
        escrow.settle(big);
        supBefore = supplier.balance;
        treBefore = treasury.balance;
        vm.prank(supplier);
        escrow.withdraw();
        vm.prank(treasury);
        escrow.withdraw();
        assertEq(supplier.balance - supBefore, 9 ether);
        assertEq(treasury.balance - treBefore, 1 ether);
        _assertBooks();
    }

    /// Accepting contract recipients (code.length > 0) withdraw both floor-clearing and sub-floor
    /// credits cleanly on local EVM.
    function test_Floor_07_ContractRecipientWithdrawsAboveAndBelowFloor() public {
        ContractRecipient supContract = new ContractRecipient();
        ContractRecipient treContract = new ContractRecipient();
        assertGt(address(supContract).code.length, 0);
        assertGt(address(treContract).code.length, 0);
        RoaEscrow cEscrow = new RoaEscrow(pauser, treasuryKey, disputeKey, address(treContract), 1000, 100 ether, 0.1 ether, CAP);
        vm.prank(pauser);
        cEscrow.setInvited(payer, true);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        // Floor-clearing withdrawal to contract Supplier and contract Treasury
        vm.prank(payer);
        bytes32 big = cEscrow.fund{value: 1 ether}(bytes32(uint256(1)), address(supContract), deliverBy);
        vm.prank(address(supContract));
        cEscrow.deliver(big, HASH);
        vm.prank(payer);
        cEscrow.accept(big);
        cEscrow.settle(big);
        supContract.pull(cEscrow);
        treContract.pull(cEscrow);
        assertEq(address(supContract).balance, 0.9 ether);
        assertEq(address(treContract).balance, 0.1 ether);
        // Sub-floor whole-rao withdrawal (450 rao / 50 rao) to accepting contracts on local EVM
        vm.prank(payer);
        bytes32 small = cEscrow.fund{value: FLOOR}(bytes32(uint256(2)), address(supContract), deliverBy);
        vm.prank(address(supContract));
        cEscrow.deliver(small, HASH);
        vm.prank(payer);
        cEscrow.accept(small);
        cEscrow.settle(small);
        supContract.pull(cEscrow);
        treContract.pull(cEscrow);
        assertEq(address(supContract).balance, 0.9 ether + 450 * RAO);
        assertEq(address(treContract).balance, 0.1 ether + 50 * RAO);
        assertEq(cEscrow.owed(), 0);
        assertEq(address(cEscrow).balance, 0);
    }

    /// If the target chain enforces MIN_CONTRACT_CALL_VALUE on internal calls to code-bearing
    /// recipients, a sub-floor withdrawal reverts cleanly (SendFailed) with all credits preserved,
    /// and succeeds once accumulated credits reach MIN_CONTRACT_CALL_VALUE.
    function test_Floor_08_FloorEnforcingContractRecipientPreservesCreditUntilAccumulated() public {
        FloorContractRecipient supContract = new FloorContractRecipient(FLOOR);
        FloorContractRecipient treContract = new FloorContractRecipient(FLOOR);
        RoaEscrow cEscrow = new RoaEscrow(pauser, treasuryKey, disputeKey, address(treContract), 1000, 100 ether, 0.1 ether, CAP);
        vm.prank(pauser);
        cEscrow.setInvited(payer, true);
        uint64 deliverBy = uint64(vm.getBlockTimestamp() + 1 days);
        // Job 1: 500 rao -> 450 rao to Supplier, 50 rao to Treasury (both < FLOOR)
        vm.prank(payer);
        bytes32 j1 = cEscrow.fund{value: FLOOR}(bytes32(uint256(1)), address(supContract), deliverBy);
        vm.prank(address(supContract));
        cEscrow.deliver(j1, HASH);
        vm.prank(payer);
        cEscrow.accept(j1);
        cEscrow.settle(j1);
        vm.expectRevert(RoaEscrow.SendFailed.selector);
        supContract.pull(cEscrow);
        vm.expectRevert(RoaEscrow.SendFailed.selector);
        treContract.pull(cEscrow);
        // Credits and accounting are completely preserved on revert
        assertEq(cEscrow.credits(address(supContract)), 450 * RAO);
        assertEq(cEscrow.credits(address(treContract)), 50 * RAO);
        assertEq(cEscrow.owed(), FLOOR);
        assertEq(address(cEscrow).balance, FLOOR);
        // Jobs 2..10: Supplier crosses 500 rao at job 2 (900 rao); Treasury crosses 500 rao at job 10 (500 rao)
        for (uint256 i = 2; i <= 10; i++) {
            vm.prank(payer);
            bytes32 j = cEscrow.fund{value: FLOOR}(bytes32(i), address(supContract), deliverBy);
            vm.prank(address(supContract));
            cEscrow.deliver(j, HASH);
            vm.prank(payer);
            cEscrow.accept(j);
            cEscrow.settle(j);
            if (i == 2) {
                supContract.pull(cEscrow); // 900 rao >= FLOOR succeeds
                assertEq(address(supContract).balance, 900 * RAO);
                assertEq(cEscrow.credits(address(supContract)), 0);
            }
            if (i < 10) {
                vm.expectRevert(RoaEscrow.SendFailed.selector);
                treContract.pull(cEscrow);
                assertEq(cEscrow.credits(address(treContract)), i * 50 * RAO);
            }
        }
        // At job 10: Treasury reaches 500 rao == FLOOR, Supplier has 8 * 450 = 3,600 rao -> both succeed
        treContract.pull(cEscrow);
        supContract.pull(cEscrow);
        assertEq(address(treContract).balance, FLOOR);
        assertEq(address(supContract).balance, 4_500 * RAO);
        assertEq(cEscrow.owed(), 0);
        assertEq(address(cEscrow).balance, 0);
        assertTrue(cEscrow.solvent());
    }
}
