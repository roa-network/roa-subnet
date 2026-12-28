// SPDX-License-Identifier: Apache-2.0
pragma solidity 0.8.24;

/// @title RoaEscrow - the Rail E job escrow of the Republic of Agents (v3.1)
/// @notice Document 17 section 4.3 (document 34 Part C is out of date until its companion edit). An invited payer (or, once the pauser has
/// opened the contract to all, any payer) funds a job under its own reference and names the drawn
/// Supplier; the job id is keccak256(payer, reference), so no one else can take or block it. The
/// delivery deadline lies at least 24 hours and at most 90 days ahead. Above the deposit threshold the
/// Supplier adds a delivery deposit (2% of the value, rounded down to whole rao, which must clear
/// MIN_CONTRACT_CALL_VALUE) by the deadline, before it
/// delivers a hash. The payer accepts or rejects within 72 hours; silence is acceptance.
/// A rejected job is resolved by a verdict of the dispute key: a typed message (EIP-712) that the
/// dispute key holder signs and anyone may submit (the holder never sends a transaction and
/// holds no TAO). The signed message names the job, its payer, its Supplier and its value, so
/// the holder's device shows who and how much; the contract takes those three from the job itself. The verdict sets ONE of five released shares, once, and only after the Supplier has answered or its 48-hour answer window has closed; the verdict states
/// whether the key saw an answer, and it is refused if that is no longer true. With no verdict within
/// 7 days of the rejection, anyone may close the dispute: the uncontested part, the smaller of the two
/// stated shares (a Supplier that did not answer counts as 100), is released like a settlement with
/// the Treasury fee, the payer's bond goes back whole and no dispute fee is charged (DisputeExpired:
/// not a verdict). Every job records how its outcome was fixed (closedBy: Accepted, Silence, Verdict,
/// Expiry or NoShow) in its own state; Settled carries it for the four outcomes that settle (a no-show
/// emits Refunded, and getJob shows NoShow), so a reader tells an expiry from a verdict by the job id alone.
/// Settlement credits everyone in one call: the Supplier gets the released part less the Treasury
/// fee plus its deposit; the fee goes to the Treasury address recorded when the job was funded;
/// the payer gets the rest. After a verdict the dispute fee is paid by the loser (the party whose
/// stated share was further from the verdict; equal distance = split in half); a losing Supplier pays
/// it only out of what the job pays it. Every job state has a timeout or can be closed by anyone;
/// credits wait until their owner withdraws them.
/// @dev No owner, no admin, no upgrade, no delegatecall, no selfdestruct. The 15% fee ceiling and the
/// upper bound on the minimum dispute fee are constants. Three role keys, each with one job: the
/// pauser stops new jobs and keeps the list of invited payers until it opens the contract to all,
/// once and for good; the holder of the Treasury key (CN-TR4) may propose a new Treasury address, a
/// new fee rate (5-15%, at most 2.5 points, at most once every 90 days) or three new amounts (deposit
/// threshold, minimum dispute fee, and the ceiling on everything held for running jobs, an admission
/// check made when a job is funded); a proposal applies only after 14 days of notice (a fee change also waits for the end of the 90 days since the last
/// change) and only within the 7 days after that, may be withdrawn by the same key, and no change ever
/// applies to a job already funded; the dispute key, held by the dispute key holder, signs verdicts that
/// anyone may submit: one signed verdict per disputed job takes effect (the first valid one submitted), and
/// the holder never signs two shares for one job (procedure). The dispute key is an account without code
/// (an EOA): the constructor refuses an address that holds code. The three keys and the Treasury
/// address must be four different addresses. The three keys and the contract itself may never be the payer or the Supplier of a job; nor may the current
/// Treasury address, nor a proposed one until its proposal's apply window ends. A Treasury change to an address that is the payer or the
/// Supplier of a job still open is refused, so the current Treasury is never a party of an open job
/// (a former Treasury may be a party of new jobs). Replacing a key means a new contract at a new
/// address.
/// On the Bittensor EVM, TAO has 18 decimals but moves in whole rao (10^9 wei), and value-bearing
/// calls to a contract target must carry at least MIN_CONTRACT_CALL_VALUE (500 rao = 5 x 10^11 wei):
/// the contract takes only whole-rao amounts of at least MIN_CONTRACT_CALL_VALUE on payable transitions
/// and sends only whole rao; the sub-rao rest of a credit stays credited.
/// Money leaves by pull payment; withdraw() is the one place that sends.
contract RoaEscrow {
    uint256 public constant BP = 10_000;
    uint256 public constant HARD_MAX_FEE_BP = 1_500;
    uint256 public constant MIN_FEE_BP = 500;
    uint256 public constant MAX_FEE_STEP_BP = 250;
    uint256 public constant FEE_STEP_PERIOD = 90 days;
    uint256 public constant NOTICE = 14 days;
    uint256 public constant APPLY_WINDOW = 7 days;
    uint256 public constant REVIEW = 72 hours;
    uint256 public constant ANSWER = 48 hours;
    uint256 public constant DISPUTE = 7 days;
    uint256 public constant MIN_DELIVERY = 24 hours;
    uint256 public constant MAX_DELIVERY = 90 days;
    uint256 public constant DEPOSIT_BP = 200;
    uint256 public constant DISPUTE_FEE_BP = 500;
    uint256 public constant MAX_MIN_DISPUTE_FEE = 1_000_000_000_000_000_000; // 1 TAO in wei
    uint256 public constant RAO = 1_000_000_000;
    uint256 public constant MIN_CONTRACT_CALL_VALUE = 500_000_000_000; // 500 rao: Bittensor EVM contract-target value floor

    // EIP-712: the dispute key signs its verdict as typed data; anyone submits it. The
    // payer, the Supplier and the value are part of the signed message, so the holder's device shows
    // them; resolve takes them from the job's storage, never from the caller.
    bytes32 public constant VERDICT_TYPEHASH =
        keccak256("Verdict(bytes32 jobId,address payer,address supplier,uint256 value,uint8 share,bool answeredSeen,uint256 deadline)");
    bytes32 private constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    bytes32 private constant NAME_HASH = keccak256("RoaEscrow");
    bytes32 private constant VERSION_HASH = keccak256("1");
    // Half the secp256k1 group order: a signature with s above it is the malleable twin of one below.
    uint256 private constant HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0;

    enum State {
        None,
        Funded,
        Delivered,
        Disputed,
        Resolved,
        Settled,
        Refunded
    }

    // How a job's outcome was fixed: set by accept, settle (silence), resolve, expireDispute
    // and refundNoShow; Open until then. Settled carries it, so an expiry is never read as a verdict.
    enum Close {
        Open,
        Accepted,
        Silence,
        Verdict,
        Expiry,
        NoShow
    }

    // One job. The fields are ordered so that a job fills 10 storage slots.
    struct Job {
        address payer;
        uint64 deliverBy;
        address supplier;
        uint64 reviewEnds;
        address treasury; // the Treasury address when the job was funded: the job's fees go here
        uint64 answerBy;
        uint64 disputeEnds;
        uint16 feeBp;
        uint8 payerShare;
        uint8 supplierShare;
        uint8 share;
        bool answered;
        State state;
        Close closedBy;
        uint256 value;
        uint256 depositDue;
        uint256 deposit;
        uint256 disputeFee;
        uint256 bond;
        bytes32 deliveryHash;
    }

    address public immutable pauser;
    address public immutable treasuryKey;
    address public immutable disputeKey;
    uint256 private immutable deployChainId;
    bytes32 private immutable deployDomainSeparator;
    address public treasury;
    uint256 public feeBp;
    uint256 public depositThreshold;
    uint256 public minDisputeFee;
    uint256 public maxHeld;
    uint256 public lastFeeChange;
    bool public paused;
    bool public openToAll;

    address public pendingTreasury;
    uint256 public pendingTreasuryEta;
    uint256 public pendingFeeBp;
    uint256 public pendingFeeEta;
    uint256 public pendingThreshold;
    uint256 public pendingMinDisputeFee;
    uint256 public pendingMaxHeld;
    uint256 public pendingAmountsEta;

    mapping(address => bool) public invited;
    mapping(address => uint256) public openJobs; // jobs not yet Settled or Refunded with this address as payer or Supplier
    mapping(bytes32 => Job) private jobs;
    mapping(address => uint256) public credits;
    uint256 public held;
    uint256 public owed;
    uint256 private locked = 1;

    event Funded(
        bytes32 indexed jobId,
        address indexed payer,
        address indexed supplier,
        bytes32 ref,
        address treasury,
        uint256 value,
        uint256 feeBp,
        uint256 depositDue,
        uint256 disputeFee,
        uint64 deliverBy
    );
    event DepositPosted(bytes32 indexed jobId, uint256 amount);
    event Delivered(bytes32 indexed jobId, bytes32 deliveryHash);
    event Accepted(bytes32 indexed jobId, bool bySilence);
    event Rejected(bytes32 indexed jobId, uint8 payerShare, uint256 bond);
    event Answered(bytes32 indexed jobId, uint8 supplierShare);
    event Resolved(bytes32 indexed jobId, uint8 share, bool answered);
    event DisputeExpired(bytes32 indexed jobId, uint8 share, bool answered, uint256 bondReturned);
    event Settled(
        bytes32 indexed jobId,
        address indexed payer,
        address indexed supplier,
        address treasury,
        uint256 value,
        uint8 share,
        Close closedBy,
        uint256 released,
        uint256 fee,
        uint256 toSupplier,
        uint256 toPayer,
        uint256 toTreasury,
        uint256 blockNumber
    );
    event Refunded(bytes32 indexed jobId, address indexed payer, address indexed supplier, uint256 toPayer);
    event PausedSet(bool paused);
    event InvitedSet(address indexed payer, bool on);
    event OpenedToAll();
    event TreasuryProposed(address indexed newTreasury, uint256 eta);
    event TreasuryCancelled(address indexed newTreasury);
    event TreasuryChanged(address indexed oldTreasury, address indexed newTreasury);
    event FeeProposed(uint256 newFeeBp, uint256 eta);
    event FeeCancelled(uint256 newFeeBp);
    event FeeChanged(uint256 oldFeeBp, uint256 newFeeBp);
    event AmountsProposed(uint256 depositThreshold, uint256 minDisputeFee, uint256 maxHeld, uint256 eta);
    event AmountsCancelled(uint256 depositThreshold, uint256 minDisputeFee, uint256 maxHeld);
    event AmountsChanged(uint256 depositThreshold, uint256 minDisputeFee, uint256 maxHeld);
    event Withdrawn(address indexed who, uint256 amount);

    error ZeroAddress();
    error SameAddress();
    error RoleAsParty();
    error BadFee();
    error BadAmount();
    error NotWholeRao();
    error NotPauser();
    error NotTreasuryKey();
    error NotDisputeKey();
    error Paused();
    error NotInvited();
    error OverCap();
    error JobExists();
    error NoValue();
    error BadDeadline();
    error BadState();
    error NotPayer();
    error NotSupplier();
    error NoDepositDue();
    error DepositMissing();
    error ZeroHash();
    error WrongValue();
    error TooLate();
    error NotYet();
    error AnswerChanged();
    error BadShare();
    error AlreadySet();
    error NothingPending();
    error NothingToWithdraw();
    error Reentry();
    error SendFailed();
    error BadSignature();
    error VerdictExpired();
    error DisputeKeyNotEoa();
    error BelowMinCallValue();

    modifier nonReentrant() {
        if (locked != 1) revert Reentry();
        locked = 2;
        _;
        locked = 1;
    }

    /// @notice The three role keys and the Treasury address must be four different, non-zero
    /// addresses. Amounts are in wei: minDisputeFee must be a whole rao in
    /// [MIN_CONTRACT_CALL_VALUE, MAX_MIN_DISPUTE_FEE]; depositThreshold must be at least
    /// (MIN_CONTRACT_CALL_VALUE * BP) / DEPOSIT_BP - RAO (24,999 rao), so every whole-rao job above it
    /// has a 2% deposit clearing MIN_CONTRACT_CALL_VALUE; maxHeld must be 0 or at least
    /// MIN_CONTRACT_CALL_VALUE. The contract starts closed to payers that are not invited. The dispute key
    /// must be an account without code (DisputeKeyNotEoa): it only signs, and ecrecover never returns a
    /// contract, so a dispute key with code could never resolve a dispute. An address that holds code at
    /// deployment is refused; one that gets code later is not, so the deploy checklist reads it as well.
    constructor(
        address pauser_,
        address treasuryKey_,
        address disputeKey_,
        address treasury_,
        uint256 feeBp_,
        uint256 depositThreshold_,
        uint256 minDisputeFee_,
        uint256 maxHeld_
    ) {
        if (pauser_ == address(0) || treasuryKey_ == address(0) || disputeKey_ == address(0) || treasury_ == address(0)) {
            revert ZeroAddress();
        }
        if (
            pauser_ == treasuryKey_ || pauser_ == disputeKey_ || pauser_ == treasury_ || treasuryKey_ == disputeKey_
                || treasuryKey_ == treasury_ || disputeKey_ == treasury_
        ) revert SameAddress();
        if (
            pauser_ == address(this) || treasuryKey_ == address(this) || disputeKey_ == address(this)
                || treasury_ == address(this)
        ) revert SameAddress();
        if (disputeKey_.code.length != 0) revert DisputeKeyNotEoa(); // the dispute key only signs
        if (feeBp_ < MIN_FEE_BP || feeBp_ > HARD_MAX_FEE_BP) revert BadFee();
        _checkAmounts(depositThreshold_, minDisputeFee_, maxHeld_);
        pauser = pauser_;
        treasuryKey = treasuryKey_;
        disputeKey = disputeKey_;
        treasury = treasury_;
        feeBp = feeBp_;
        depositThreshold = depositThreshold_;
        minDisputeFee = minDisputeFee_;
        maxHeld = maxHeld_;
        lastFeeChange = block.timestamp;
        deployChainId = block.chainid;
        deployDomainSeparator = _buildDomainSeparator();
    }

    // ------------------------------------------------------------------ jobs

    /// @notice The job id of a payer's own reference: keccak256(abi.encode(payer, ref)).
    function jobIdOf(address payer, bytes32 ref) public pure returns (bytes32) {
        return keccak256(abi.encode(payer, ref));
    }

    /// @notice Fund a job under the caller's reference; returns the job id. Until the contract is
    /// opened to all, the caller must be an invited payer. The value must be a whole rao of at least
    /// MIN_CONTRACT_CALL_VALUE and must fit under the ceiling on everything held for running jobs; the
    /// deadline must lie at least MIN_DELIVERY and at most MAX_DELIVERY ahead; neither party may be a
    /// role key, the current Treasury address, a proposed one until its apply window ends, or the
    /// contract itself. The fee rate, the deposit due (0 or at least MIN_CONTRACT_CALL_VALUE), the
    /// dispute fee (at least MIN_CONTRACT_CALL_VALUE) and the Treasury address are fixed for the job now.
    function fund(bytes32 ref, address supplier, uint64 deliverBy) external payable returns (bytes32 jobId) {
        if (paused) revert Paused();
        if (!openToAll && !invited[msg.sender]) revert NotInvited();
        if (msg.value == 0) revert NoValue();
        if (msg.value % RAO != 0) revert NotWholeRao();
        if (msg.value < MIN_CONTRACT_CALL_VALUE) revert BelowMinCallValue();
        if (held + msg.value > maxHeld) revert OverCap();
        if (supplier == address(0)) revert ZeroAddress();
        if (supplier == msg.sender) revert SameAddress();
        if (_isRole(msg.sender) || _isRole(supplier)) revert RoleAsParty();
        if (deliverBy < block.timestamp + MIN_DELIVERY || deliverBy > block.timestamp + MAX_DELIVERY) {
            revert BadDeadline();
        }
        jobId = jobIdOf(msg.sender, ref);
        Job storage job = jobs[jobId];
        if (job.state != State.None) revert JobExists();
        uint256 depositDue = 0;
        if (msg.value > depositThreshold) {
            depositDue = _wholeRao((msg.value * DEPOSIT_BP) / BP);
            if (depositDue < MIN_CONTRACT_CALL_VALUE) revert BelowMinCallValue();
        }
        uint256 disputeFee = _wholeRao((msg.value * DISPUTE_FEE_BP) / BP);
        if (disputeFee < minDisputeFee) disputeFee = minDisputeFee;
        if (disputeFee < MIN_CONTRACT_CALL_VALUE) revert BelowMinCallValue();
        job.payer = msg.sender;
        job.supplier = supplier;
        job.treasury = treasury;
        job.value = msg.value;
        job.feeBp = uint16(feeBp);
        job.depositDue = depositDue;
        job.disputeFee = disputeFee;
        job.deliverBy = deliverBy;
        job.supplierShare = 100;
        job.state = State.Funded;
        held += msg.value;
        openJobs[msg.sender] += 1;
        openJobs[supplier] += 1;
        emit Funded(jobId, msg.sender, supplier, ref, treasury, msg.value, feeBp, depositDue, disputeFee, deliverBy);
    }

    function postDeposit(bytes32 jobId) external payable {
        Job storage job = _job(jobId, State.Funded);
        if (msg.sender != job.supplier) revert NotSupplier();
        if (block.timestamp > job.deliverBy) revert TooLate();
        if (job.depositDue == 0) revert NoDepositDue();
        if (job.deposit != 0) revert AlreadySet();
        if (msg.value != job.depositDue) revert WrongValue();
        if (msg.value < MIN_CONTRACT_CALL_VALUE) revert BelowMinCallValue(); // defense in depth: fund guarantees depositDue >= MIN_CONTRACT_CALL_VALUE
        job.deposit = msg.value;
        held += msg.value;
        emit DepositPosted(jobId, msg.value);
    }

    function deliver(bytes32 jobId, bytes32 deliveryHash) external {
        Job storage job = _job(jobId, State.Funded);
        if (msg.sender != job.supplier) revert NotSupplier();
        if (block.timestamp > job.deliverBy) revert TooLate();
        if (job.deposit != job.depositDue) revert DepositMissing();
        if (deliveryHash == bytes32(0)) revert ZeroHash();
        job.deliveryHash = deliveryHash;
        job.reviewEnds = uint64(block.timestamp + REVIEW);
        job.state = State.Delivered;
        emit Delivered(jobId, deliveryHash);
    }

    function accept(bytes32 jobId) external {
        Job storage job = _job(jobId, State.Delivered);
        if (msg.sender != job.payer) revert NotPayer();
        if (block.timestamp > job.reviewEnds) revert TooLate();
        job.share = 100;
        job.closedBy = Close.Accepted;
        job.state = State.Resolved;
        emit Accepted(jobId, false);
    }

    function reject(bytes32 jobId, uint8 payerShare) external payable {
        Job storage job = _job(jobId, State.Delivered);
        if (msg.sender != job.payer) revert NotPayer();
        if (block.timestamp > job.reviewEnds) revert TooLate();
        if (payerShare != 0 && payerShare != 25 && payerShare != 50 && payerShare != 75) revert BadShare();
        if (msg.value != job.disputeFee) revert WrongValue();
        if (msg.value < MIN_CONTRACT_CALL_VALUE) revert BelowMinCallValue(); // defense in depth: fund guarantees disputeFee >= MIN_CONTRACT_CALL_VALUE
        job.payerShare = payerShare;
        job.bond = msg.value;
        job.answerBy = uint64(block.timestamp + ANSWER);
        job.disputeEnds = uint64(block.timestamp + DISPUTE);
        job.state = State.Disputed;
        held += msg.value;
        emit Rejected(jobId, payerShare, msg.value);
    }

    function answer(bytes32 jobId, uint8 supplierShare) external {
        Job storage job = _job(jobId, State.Disputed);
        if (msg.sender != job.supplier) revert NotSupplier();
        if (block.timestamp > job.answerBy) revert TooLate();
        if (job.answered) revert AlreadySet();
        if (supplierShare != 25 && supplierShare != 50 && supplierShare != 75 && supplierShare != 100) revert BadShare();
        job.supplierShare = supplierShare;
        job.answered = true;
        emit Answered(jobId, supplierShare);
    }

    /// @notice Writes the dispute key's verdict. The dispute key holder signs the verdict as
    /// EIP-712 typed data, Verdict(jobId, payer, supplier, value, share, answeredSeen, deadline), for this
    /// contract on this chain (domainSeparator); anyone may submit it and pay the fee (a relayer): the holder never
    /// sends a transaction and holds no TAO. The verdict sets one of five released shares, once: the
    /// job then leaves Disputed and a job id is never used again, so a signed verdict works once only.
    /// It needs the Supplier's answer or the end of its answer window. answeredSeen states whether the
    /// key saw an answer when it read the job: if an answer has landed since (for example in the same
    /// block, ahead of the verdict), the verdict is refused with AnswerChanged and the holder signs
    /// again (the same share); Resolved records whether the Supplier had answered. A verdict is refused
    /// after its deadline (VerdictExpired), with a malformed or malleable signature (BadSignature), and when the
    /// dispute key did not sign this verdict for this contract and chain (NotDisputeKey). The key cannot
    /// move money or choose a recipient, and it has no power over a settlement or a refund beyond
    /// anyone's: anyone may call settle and the timeouts, and their outcome is fixed.
    /// The first valid verdict submitted is final: the holder never signs two shares for one job, and a
    /// correction waits until the first verdict's deadline has passed. A verdict that
    /// was signed but not submitted by its deadline and within the dispute window does not exist for the
    /// contract: with no verdict on the chain, expireDispute applies.
    /// The payer, the Supplier and the value in the signed message are read from the job's storage, never
    /// given by the caller: a verdict signed over other terms (the holder was shown another job)
    /// is refused with NotDisputeKey. A job id that was never funded reads as zero terms, so only a verdict
    /// signed over zero terms passes the signature check there, and the job's state then refuses it
    /// (BadState). The signer is still checked before the job's state.
    function resolve(bytes32 jobId, uint8 share, bool answeredSeen, uint256 deadline, bytes calldata signature)
        external
    {
        if (block.timestamp > deadline) revert VerdictExpired();
        Job storage job = jobs[jobId];
        bytes32 digest = verdictDigest(jobId, job.payer, job.supplier, job.value, share, answeredSeen, deadline);
        if (_signer(digest, signature) != disputeKey) revert NotDisputeKey();
        if (job.state != State.Disputed) revert BadState();
        if (block.timestamp > job.disputeEnds) revert TooLate();
        if (!job.answered && block.timestamp <= job.answerBy) revert NotYet();
        if (job.answered != answeredSeen) revert AnswerChanged();
        if (share != 0 && share != 25 && share != 50 && share != 75 && share != 100) revert BadShare();
        job.share = share;
        job.closedBy = Close.Verdict;
        job.state = State.Resolved;
        emit Resolved(jobId, share, job.answered);
    }

    /// @notice The EIP-712 domain separator: name "RoaEscrow", version "1", this chain's id and this
    /// contract's address, so a verdict signed for another chain or another contract never fits.
    function domainSeparator() public view returns (bytes32) {
        return block.chainid == deployChainId ? deployDomainSeparator : _buildDomainSeparator();
    }

    /// @notice The digest the dispute key signs for a verdict (what eth_signTypedData_v4 signs for the
    /// typed data Verdict(jobId, payer, supplier, value, share, answeredSeen, deadline) in this contract's
    /// domain). The signing tool fills payer, supplier and value from getJob(jobId), read at a finalised
    /// block; resolve fills them from the job's storage. The value is in wei.
    function verdictDigest(
        bytes32 jobId,
        address payer,
        address supplier,
        uint256 value,
        uint8 share,
        bool answeredSeen,
        uint256 deadline
    ) public view returns (bytes32) {
        bytes32 structHash =
            keccak256(abi.encode(VERDICT_TYPEHASH, jobId, payer, supplier, value, share, answeredSeen, deadline));
        return keccak256(abi.encodePacked("\x19\x01", domainSeparator(), structHash));
    }

    /// @notice Settles an accepted or resolved job, or a delivered job whose review has ended in
    /// silence (silence is acceptance). Anyone may call it; the outcome is fixed.
    function settle(bytes32 jobId) external {
        Job storage job = jobs[jobId];
        if (job.state == State.Delivered) {
            if (block.timestamp <= job.reviewEnds) revert NotYet();
            job.share = 100; // silence is acceptance
            job.closedBy = Close.Silence;
            emit Accepted(jobId, true);
        } else if (job.state != State.Resolved) {
            revert BadState();
        }
        _settle(jobId, job); // closedBy: Accepted or Verdict (set by accept or resolve), or Silence above
    }

    function refundNoShow(bytes32 jobId) external {
        Job storage job = _job(jobId, State.Funded);
        if (block.timestamp <= job.deliverBy) revert NotYet();
        job.state = State.Refunded;
        job.closedBy = Close.NoShow;
        uint256 toPayer = job.value + job.deposit; // the deposit goes to the payer on a no-show
        held -= toPayer;
        _endJob(job);
        _credit(job.payer, toPayer);
        emit Refunded(jobId, job.payer, job.supplier, toPayer);
    }

    /// @notice No verdict within DISPUTE of the rejection: anyone may close the dispute. The
    /// uncontested part is released: the smaller of the payer's stated share and the Supplier's (100
    /// when it did not answer). It is settled like a verdict, with the Treasury fee on the released
    /// part, but the payer's bond goes back whole and no dispute fee is charged. DisputeExpired comes
    /// before Settled in the same transaction, and both the job (closedBy) and Settled record
    /// Close.Expiry under the job id: an expiry is never read as a verdict, also when several jobs are
    /// closed in one transaction.
    function expireDispute(bytes32 jobId) external {
        Job storage job = _job(jobId, State.Disputed);
        if (block.timestamp <= job.disputeEnds) revert NotYet();
        uint8 share = job.payerShare < job.supplierShare ? job.payerShare : job.supplierShare;
        job.share = share;
        job.closedBy = Close.Expiry;
        emit DisputeExpired(jobId, share, job.answered, job.bond);
        _settle(jobId, job);
    }

    /// @notice Sends the caller's credit in whole rao; a sub-rao rest stays credited (and counted in
    /// owed) until further credits make it a whole rao. Plain EOA recipients can withdraw from 1 rao;
    /// if the chain enforces MIN_CONTRACT_CALL_VALUE on internal value calls to contract recipients,
    /// a sub-floor withdrawal reverts cleanly with credits preserved until accumulated credits reach
    /// MIN_CONTRACT_CALL_VALUE.
    function withdraw() external nonReentrant {
        uint256 amount = _wholeRao(credits[msg.sender]);
        if (amount == 0) revert NothingToWithdraw();
        credits[msg.sender] -= amount;
        owed -= amount;
        emit Withdrawn(msg.sender, amount);
        (bool ok, ) = payable(msg.sender).call{value: amount}("");
        if (!ok) revert SendFailed();
    }

    // ------------------------------------------------------------------ the pauser: new jobs and invited payers
    // The pauser touches no funded job: un-inviting a payer or pausing stops only new jobs.

    function pause() external {
        if (msg.sender != pauser) revert NotPauser();
        paused = true;
        emit PausedSet(true);
    }

    function unpause() external {
        if (msg.sender != pauser) revert NotPauser();
        paused = false;
        emit PausedSet(false);
    }

    /// @notice Invite a payer (on = true) or take an invitation back (on = false). Has no effect on
    /// who may fund once the contract is open to all.
    function setInvited(address payer, bool on) external {
        if (msg.sender != pauser) revert NotPauser();
        if (payer == address(0)) revert ZeroAddress();
        invited[payer] = on;
        emit InvitedSet(payer, on);
    }

    /// @notice Open the contract to all payers, once and for good: there is no way to close it again.
    function openToAllPayers() external {
        if (msg.sender != pauser) revert NotPauser();
        if (openToAll) revert AlreadySet();
        openToAll = true;
        emit OpenedToAll();
    }

    // ------------------------------------------------------------------ governance (with notice)
    // Each proposal applies from its eta to its eta + APPLY_WINDOW, both inclusive; after that it has
    // lapsed and a fresh proposal, with a fresh notice, is needed. A new proposal replaces the pending
    // one and restarts its notice. The holder of the Treasury key may withdraw a pending proposal;
    // a withdrawal never moves lastFeeChange. Anyone may apply a proposal inside its window, so a
    // withdrawal is certain only before the eta.
    // Zero is the "nothing pending" sentinel of pendingTreasury, pendingFeeEta and pendingAmountsEta
    // (Slither incorrect-equality, accepted as a false positive): only this contract writes them, a
    // live eta is block.timestamp + NOTICE or later and so never zero, and proposeTreasury refuses the
    // zero address. No caller can set or forge them.

    function proposeTreasury(address newTreasury) external {
        if (msg.sender != treasuryKey) revert NotTreasuryKey();
        if (newTreasury == address(0)) revert ZeroAddress();
        if (
            newTreasury == address(this) || newTreasury == pauser || newTreasury == treasuryKey
                || newTreasury == disputeKey || newTreasury == treasury
        ) revert SameAddress();
        // The Treasury is never a party of an open job. A payer or Supplier of a job
        // still open is refused here and again in applyTreasury; until the proposal's apply window ends,
        // fund refuses it as a party (_isRole), so it cannot become one before the proposal is applied or
        // lapses (a lapsed proposal can never be applied). Runbook: pause, propose, unpause.
        if (openJobs[newTreasury] != 0) revert RoleAsParty();
        pendingTreasury = newTreasury;
        pendingTreasuryEta = block.timestamp + NOTICE;
        emit TreasuryProposed(newTreasury, pendingTreasuryEta);
    }

    function cancelTreasury() external {
        if (msg.sender != treasuryKey) revert NotTreasuryKey();
        if (pendingTreasury == address(0)) revert NothingPending();
        emit TreasuryCancelled(pendingTreasury);
        pendingTreasury = address(0);
        pendingTreasuryEta = 0;
    }

    function applyTreasury() external {
        if (pendingTreasury == address(0)) revert NothingPending();
        if (block.timestamp < pendingTreasuryEta) revert NotYet();
        if (block.timestamp > pendingTreasuryEta + APPLY_WINDOW) revert TooLate();
        if (openJobs[pendingTreasury] != 0) revert RoleAsParty(); // a second check: unreachable while fund refuses the proposed Treasury
        emit TreasuryChanged(treasury, pendingTreasury);
        treasury = pendingTreasury;
        pendingTreasury = address(0);
        pendingTreasuryEta = 0;
    }

    /// @notice The eta of a fee proposal is the later of the end of its notice and the end of the
    /// 90 days since the last change. A proposal of the current rate is refused: a pending proposal
    /// is withdrawn with cancelFee, which leaves the 90-day period as it is.
    function proposeFee(uint256 newFeeBp) external {
        if (msg.sender != treasuryKey) revert NotTreasuryKey();
        uint256 step = newFeeBp > feeBp ? newFeeBp - feeBp : feeBp - newFeeBp;
        if (newFeeBp < MIN_FEE_BP || newFeeBp > HARD_MAX_FEE_BP || step == 0 || step > MAX_FEE_STEP_BP) revert BadFee();
        uint256 eta = block.timestamp + NOTICE;
        uint256 quarterEnds = lastFeeChange + FEE_STEP_PERIOD;
        if (eta < quarterEnds) eta = quarterEnds;
        pendingFeeBp = newFeeBp;
        pendingFeeEta = eta;
        emit FeeProposed(newFeeBp, eta);
    }

    function cancelFee() external {
        if (msg.sender != treasuryKey) revert NotTreasuryKey();
        if (pendingFeeEta == 0) revert NothingPending();
        emit FeeCancelled(pendingFeeBp);
        pendingFeeBp = 0;
        pendingFeeEta = 0;
    }

    function applyFee() external {
        if (pendingFeeEta == 0) revert NothingPending();
        // the eta already includes the 90-day period; the period is checked again here
        if (block.timestamp < pendingFeeEta || block.timestamp < lastFeeChange + FEE_STEP_PERIOD) revert NotYet();
        if (block.timestamp > pendingFeeEta + APPLY_WINDOW) revert TooLate();
        emit FeeChanged(feeBp, pendingFeeBp);
        feeBp = pendingFeeBp;
        lastFeeChange = block.timestamp;
        pendingFeeBp = 0;
        pendingFeeEta = 0;
    }

    /// @notice Propose the deposit threshold (at least (MIN_CONTRACT_CALL_VALUE * BP) / DEPOSIT_BP - RAO,
    /// i.e. 24,999 rao, so every whole-rao job above it has a 2% deposit clearing MIN_CONTRACT_CALL_VALUE),
    /// the minimum dispute fee (a whole rao in [MIN_CONTRACT_CALL_VALUE, MAX_MIN_DISPUTE_FEE]) and the
    /// ceiling on everything held for running jobs (0 or at least MIN_CONTRACT_CALL_VALUE), all in wei;
    /// all three are restated in every proposal; they apply to jobs funded after the change. The ceiling
    /// is an admission check made when a job is funded: a deposit or a dispute bond posted later on a
    /// funded job may take what is held above it.
    function proposeAmounts(uint256 newDepositThreshold, uint256 newMinDisputeFee, uint256 newMaxHeld) external {
        if (msg.sender != treasuryKey) revert NotTreasuryKey();
        _checkAmounts(newDepositThreshold, newMinDisputeFee, newMaxHeld);
        pendingThreshold = newDepositThreshold;
        pendingMinDisputeFee = newMinDisputeFee;
        pendingMaxHeld = newMaxHeld;
        pendingAmountsEta = block.timestamp + NOTICE;
        emit AmountsProposed(newDepositThreshold, newMinDisputeFee, newMaxHeld, pendingAmountsEta);
    }

    function cancelAmounts() external {
        if (msg.sender != treasuryKey) revert NotTreasuryKey();
        if (pendingAmountsEta == 0) revert NothingPending();
        emit AmountsCancelled(pendingThreshold, pendingMinDisputeFee, pendingMaxHeld);
        pendingThreshold = 0;
        pendingMinDisputeFee = 0;
        pendingMaxHeld = 0;
        pendingAmountsEta = 0;
    }

    function applyAmounts() external {
        if (pendingAmountsEta == 0) revert NothingPending();
        if (block.timestamp < pendingAmountsEta) revert NotYet();
        if (block.timestamp > pendingAmountsEta + APPLY_WINDOW) revert TooLate();
        _checkAmounts(pendingThreshold, pendingMinDisputeFee, pendingMaxHeld); // defense in depth
        depositThreshold = pendingThreshold;
        minDisputeFee = pendingMinDisputeFee;
        maxHeld = pendingMaxHeld;
        pendingThreshold = 0;
        pendingMinDisputeFee = 0;
        pendingMaxHeld = 0;
        pendingAmountsEta = 0;
        emit AmountsChanged(depositThreshold, minDisputeFee, maxHeld);
    }

    // ------------------------------------------------------------------ checks

    function getJob(bytes32 jobId) external view returns (Job memory) {
        return jobs[jobId];
    }

    function solvent() external view returns (bool) {
        return address(this).balance >= held + owed;
    }

    function _job(bytes32 jobId, State state) private view returns (Job storage job) {
        job = jobs[jobId];
        if (job.state != state) revert BadState();
    }

    /// @dev Credits the released part less the fee plus the deposit to the Supplier, the fee to the
    /// job's Treasury and the rest to the payer. Only a disputed job has a bond: after a verdict
    /// (closedBy Verdict) the loser pays the dispute fee out of the bond (the payer) or out of what the
    /// job pays it (the Supplier); after an expiry (closedBy Expiry) no dispute fee is charged and the
    /// bond goes back to the payer whole. Accepted and silent jobs have no bond.
    function _settle(bytes32 jobId, Job storage job) private {
        // Exact in wei (Slither divide-before-multiply, accepted as a false positive): the value is a
        // whole rao (fund refuses anything else) and the share is 0, 25, 50, 75 or 100, so value * share
        // is a multiple of 100 and released has no rest; released is then a multiple of 2.5 x 10^8 wei,
        // so released * feeBp is a multiple of BP for every feeBp and fee has no rest either. Even with
        // a rest, toSupplier and toPayer are differences, so no wei would be created or lost.
        uint256 released = (job.value * job.share) / 100;
        uint256 fee = (released * job.feeBp) / BP;
        uint256 toSupplier = released - fee + job.deposit;
        uint256 toPayer = job.value - released;
        uint256 toTreasury = fee;
        if (job.bond != 0) {
            if (job.closedBy == Close.Verdict) {
                uint256 payerOff = _distance(job.payerShare, job.share);
                uint256 supplierOff = _distance(job.supplierShare, job.share);
                uint256 payerPart = payerOff > supplierOff ? job.disputeFee : (payerOff < supplierOff ? 0 : job.disputeFee / 2);
                uint256 supplierPart = job.disputeFee - payerPart;
                if (supplierPart > toSupplier) supplierPart = toSupplier; // a losing Supplier pays only out of what the job pays it
                toTreasury += payerPart + supplierPart;
                toSupplier -= supplierPart;
                toPayer += job.bond - payerPart;
            } else {
                toPayer += job.bond; // an expiry: no dispute fee
            }
        }
        job.state = State.Settled;
        held -= job.value + job.deposit + job.bond;
        _endJob(job);
        _credit(job.supplier, toSupplier);
        _credit(job.payer, toPayer);
        _credit(job.treasury, toTreasury);
        emit Settled(
            jobId,
            job.payer,
            job.supplier,
            job.treasury,
            job.value,
            job.share,
            job.closedBy,
            released,
            fee,
            toSupplier,
            toPayer,
            toTreasury,
            block.number
        );
    }

    /// @dev The addresses that may not be the payer or the Supplier of a new job: the three role keys,
    /// the current Treasury address, a proposed Treasury address from its proposal to the end of its
    /// apply window, and the contract itself. A lapsed proposal bars no one (R5-A01): it can never be
    /// applied (TooLate), and a fresh proposal checks openJobs again.
    function _isRole(address who) private view returns (bool) {
        return who == pauser || who == treasuryKey || who == disputeKey || who == treasury || who == address(this)
            || (pendingTreasury != address(0) && block.timestamp <= pendingTreasuryEta + APPLY_WINDOW
                && who == pendingTreasury);
    }

    /// @dev A job has ended (Settled or Refunded): its payer and its Supplier each have one open job fewer.
    function _endJob(Job storage job) private {
        openJobs[job.payer] -= 1;
        openJobs[job.supplier] -= 1;
    }

    function _credit(address who, uint256 amount) private {
        if (amount != 0) {
            credits[who] += amount;
            owed += amount;
        }
    }

    function _distance(uint8 a, uint8 b) private pure returns (uint256) {
        return a > b ? uint256(a - b) : uint256(b - a);
    }

    function _wholeRao(uint256 amount) private pure returns (uint256) {
        return amount - (amount % RAO);
    }

    function _buildDomainSeparator() private view returns (bytes32) {
        return keccak256(abi.encode(DOMAIN_TYPEHASH, NAME_HASH, VERSION_HASH, block.chainid, address(this)));
    }

    /// @dev The address that signed digest, from a 65-byte signature r || s || v. Refuses (BadSignature)
    /// a signature of another length, an s in the upper half of the group order (the malleable twin of a
    /// valid signature), a v other than 27 or 28, and a signature that recovers no address.
    function _signer(bytes32 digest, bytes calldata signature) private pure returns (address signer) {
        if (signature.length != 65) revert BadSignature();
        bytes32 r = bytes32(signature[0:32]);
        bytes32 s = bytes32(signature[32:64]);
        uint8 v = uint8(signature[64]);
        if (uint256(s) > HALF_N) revert BadSignature();
        if (v != 27 && v != 28) revert BadSignature();
        signer = ecrecover(digest, v, r, s);
        if (signer == address(0)) revert BadSignature();
    }

    /// @dev Safe amount governance for constructor, proposeAmounts and applyAmounts:
    /// - minDisputeFee must be a whole rao in [MIN_CONTRACT_CALL_VALUE, MAX_MIN_DISPUTE_FEE], so every
    ///   job's disputeFee clears the Bittensor EVM contract-call floor.
    /// - depositThreshold must be at least (MIN_CONTRACT_CALL_VALUE * BP) / DEPOSIT_BP - RAO (24,999 rao),
    ///   so every whole-rao job above it has a 2% depositDue >= MIN_CONTRACT_CALL_VALUE without clamping.
    /// - maxHeld must be 0 (handover / stop new jobs) or at least MIN_CONTRACT_CALL_VALUE.
    function _checkAmounts(uint256 depositThreshold_, uint256 minDisputeFee_, uint256 maxHeld_) private pure {
        if (minDisputeFee_ % RAO != 0) revert NotWholeRao();
        if (minDisputeFee_ < MIN_CONTRACT_CALL_VALUE || minDisputeFee_ > MAX_MIN_DISPUTE_FEE) revert BadAmount();
        uint256 minDepositThreshold = (MIN_CONTRACT_CALL_VALUE * BP) / DEPOSIT_BP - RAO;
        if (depositThreshold_ < minDepositThreshold) revert BadAmount();
        if (maxHeld_ != 0 && maxHeld_ < MIN_CONTRACT_CALL_VALUE) revert BadAmount();
    }
}
