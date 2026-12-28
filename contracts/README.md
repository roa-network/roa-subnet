# ROA contracts (v3.1 build: PROPOSED, NOT DEPLOYED, NO OUTSIDE AUDIT)

Draft. Not for publication while it is a draft. It has been reviewed with static analysis (Slither) and Foundry tests; that is not an outside audit.

[A] = to be confirmed on the chain (local-chain trial deploy) or by an audit before any deployment.

## Status

- **Pass 1** (44 Foundry tests): built and tested on 2026-11-15 with Foundry 1.9.0,
  solc 0.8.24 and via_ir: 44 of 44 passed. Slither 0.11.6: 18 informational results, none open.
  Python model and parity test green with the whole Python suite (1869 passed).
- **Pass 2** (51 Foundry tests): built and tested on 2026-11-15 (Foundry 1.9.0, solc
  0.8.24, via_ir): forge test 51 of 51 passed; runtime 9,285 bytes; Slither 0.11.6: 23 informational
  results (timestamp comparisons, which the windows need; the complexity of `fund`; the low-level call
  in `withdraw`), none open; the parity test 36 passed and the whole Python suite 1876 passed. No critical or high findings open.
- **Pass 3** (62 Foundry tests): built and tested on 2026-11-15 (Foundry 1.9.0, solc
  0.8.24, via_ir): forge test 62 of 62 passed; runtime 10,332 bytes; Slither 0.11.6: 23 informational
  results, none open. Besides the classes of pass 2, two detector types appeared, both false
  positives: divide-before-multiply in `_settle` (the value is a whole rao and the share a multiple of
  25, so neither division leaves a rest; see the comment in `_settle`) and incorrect-equality on
  `pendingFeeEta == 0` / `pendingAmountsEta == 0` (zero is a sentinel only the contract writes; a live
  eta is at least 14 days ahead). The parity test 45 passed and the whole Python suite 1885 passed.
  One follow-up item noted (Treasury non-party check was enforced only when a job was funded), addressed in pass 4.
- **Pass 4** (71 Foundry tests): Treasury non-party invariant complete (the Treasury is never a party of an open job), each
  job records how its outcome was fixed (`closedBy`, also in `Settled`), exactness asserts for the two
  Slither detectors, the pauser's calls in the walk and a fuzz test, and documentation updates. Built and tested on 2026-11-15 (Foundry 1.9.0, solc 0.8.24, via_ir): forge
  test 71 of 71 passed; runtime 10,424 bytes; Slither 0.11.6: 23 informational results, 0 high or
  medium; the parity test 49 passed and the whole Python suite 1899 passed, in three runs. 
- **Pass 5** (79 Foundry tests): the dispute key's verdict is an EIP-712 signed message that anyone
  may submit, so the dispute key holder never sends a transaction and holds no TAO; a
  lapsed Treasury proposal no longer bars its address; the walk proposes, cancels and applies Treasury
  changes and checks the exact open-job counts after every step; the known delay of naming the intended
  Treasury as a Supplier is pinned by a test, and the runbook changes the Treasury only as pause,
  propose, unpause. Built and tested on 2026-11-15 (Foundry 1.9.0, solc 0.8.24,
  via_ir): forge test 79 of 79 passed; runtime 11,349 bytes; Slither 0.11.6: 24 informational results
  (the new one a timestamp comparison in `_isRole`, which the apply window needs), 0 high or medium;
  the parity test 57 passed and the whole Python suite 1919 passed, in three runs. 
- **Pass 6** (86 Foundry tests): the dispute key must be an account without code (the
  constructor refuses one that holds code, `DisputeKeyNotEoa`); the verdict operating rule below; tests for 65 random signature bytes, any other key or any one
  changed term, a verdict that cannot be withdrawn, a party that submits the verdict itself, the second
  open-jobs check of `applyTreasury`, and a walk that reaches every Treasury path; and documentation updates. Built and tested on 2026-11-15: forge test 86 of 86 passed; runtime
  11,349 bytes; Slither 0.11.6: 24 informational results, 0 high or medium; the parity test 63 passed
  and the whole Python suite 1930 passed, in three runs.
- **Pass 7** (90 Foundry tests): the signed verdict names the job's payer, its
  Supplier and its value (the `Verdict` type: jobId, payer, supplier, value, share, answeredSeen,
  deadline), so the holder's device shows who and how much before signing; `resolve` takes the three
  from the job's storage, so a verdict signed over other terms is refused (`NotDisputeKey`);
  `verdictDigest` takes seven arguments. Built and tested on 2026-11-15: forge
  test 90 of 90 passed; runtime 11,363 bytes; Slither: 24 informational results, 0 high or medium; the
  parity test 66 passed and the whole Python suite 1936 passed, in three runs. 
- **Pass 8** (text and tests only, no money-logic change): updated the holder procedure and
  signing-tool rules (operating rule 8 and deployment step 2 below), comments in the
  Foundry file, and one first-ballot test that an identical ballot sent twice in the same block counts
  once. No executable Solidity line and no type string changed:
  `src/RoaEscrow.sol` is byte-identical to pass 7.
- **RAO-FLOOR-ADAPT** (98 Foundry tests, 72 Python parity tests; PROPOSED, NOT DEPLOYED, SCOPED RE-AUDIT REQUIRED):
  kept native `RAO = 1_000_000_000` (1e9 wei) and added `MIN_CONTRACT_CALL_VALUE = 500_000_000_000`
  (500 rao = 5e11 wei) to match the Bittensor EVM (testnet 945 / Finney 964) contract-target call
  value floor. Enforced across all payable transitions (`fund`, `postDeposit`, `reject`), with
  fund-time deposit/dispute invariants (`depositDue == 0 || depositDue >= MIN_CONTRACT_CALL_VALUE`,
  `disputeFee >= MIN_CONTRACT_CALL_VALUE`), safe amount governance in `constructor`, `proposeAmounts`
  and `applyAmounts` (`minDisputeFee` whole rao in `[500 rao, 1 TAO]`, `depositThreshold >= 24,999 rao`,
  `maxHeld == 0 || maxHeld >= 500 rao`), 35th error `BelowMinCallValue`, and EOA/contract-recipient
  withdrawal tests. Built and tested in lane with Foundry 1.5.1, solc 0.8.24 and via_ir: 98 of 98
  Foundry tests passed; runtime 11,546 bytes (`PUSH0` 136, `TLOAD`/`TSTORE`/`MCOPY` 0); Python
  parity test 72 of 72 passed. Slither and target-chain (945/964) lifecycle + scoped re-audit are
  required before any deployment.

## Which contract platform

The chain offers two, read in its own documents on 2026-11-13:

| | Bittensor EVM | ink! WASM contracts |
|---|---|---|
| Where documented | guides/evm (the main guide; "deploy a contract" walkthrough) | internals/wasm-contracts |
| Language | Solidity (Hardhat, Foundry or Remix artifacts) | ink! below 6.0 only (ink! 6 drops pallet-contracts) |
| Networks | chain id 964 mainnet, 945 testnet; the local chain's id [A: read with eth_chainId in the trial] | pallet-contracts on subtensor |
| Money | TAO is the native value (18 decimals in the EVM, 9 native) | native balance |
| Limits that matter here | precompiles in rao (e.g. balance transfer to an ss58 address) | a contract may dispatch only Proxy::proxy; 128 KB code |

**Choice: Solidity on the Bittensor EVM.** It is the documented, guided path; its
tooling is mature and widely audited; the escrow only needs native TAO, which the EVM
holds directly. The ink! route stays possible later (Solang compiles Solidity to WASM),
but nothing here needs it.

Sources (fetched 2026-11-13, UTC):
- https://www.bittensor.com/llms.mdx/docs/guides/evm/content.md (11:11:32Z)
- https://www.bittensor.com/llms.mdx/docs/internals/wasm-contracts/content.md (11:11:41Z)
- https://www.bittensor.com/llms.txt (11:10:42Z): index of the EVM guide, precompiles and WASM pages

## escrow/ - the Rail E job escrow

`escrow/src/RoaEscrow.sol` holds each job's TAO from funding to settlement under the rules of
document 17 section 4.3 (document 34 Part C is out of date until its companion edit). One contract holds many jobs; each job has one payer
and one Supplier.

### The job, step by step

| Function | Who | What it does |
|---|---|---|
| `fund(ref, supplier, deliverBy)` | an invited payer (any payer once the contract is open to all), with the job value V | Opens the job. The job id is `jobIdOf(payer, ref)` = keccak256(abi.encode(payer, ref)), so another account cannot take or block a payer's reference; a reference is used once. V must be a whole rao of at least `MIN_CONTRACT_CALL_VALUE` (500 rao = 5e11 wei) and fit under the ceiling on everything held for running jobs. `deliverBy` must lie at least 24 hours and at most 90 days ahead: a shorter deadline would let a payer make an on-chain no-show to order against a Supplier. Neither the payer nor the Supplier may be the pauser, the Treasury key, the dispute key, the current Treasury address, a proposed Treasury address until its proposal's apply window ends, or the contract itself (`RoleAsParty`). The payer's and the Supplier's counts of open jobs (`openJobs`) each go up by one until the job is settled or refunded. The fee rate, the deposit due (0 or at least `MIN_CONTRACT_CALL_VALUE`), the dispute fee (at least `MIN_CONTRACT_CALL_VALUE`) and the Treasury address are fixed for the job at this moment; any sub-floor deposit or dispute fee is refused at funding (`BelowMinCallValue`). |
| `postDeposit(jobId)` | the Supplier | Only when V is above the deposit threshold: the Supplier posts exactly 2% of V, rounded down to a whole rao (always at least `MIN_CONTRACT_CALL_VALUE` = 500 rao under safe threshold governance, with no 2% clamping), by `deliverBy`. |
| `deliver(jobId, deliveryHash)` | the Supplier, by `deliverBy` (the deadline second included) | Records a non-zero hash of the delivery; needs the deposit if one is due. Starts the 72-hour review. |
| `accept(jobId)` | the payer, within the review | Sets the released share to 100%; anyone then calls `settle`. |
| (silence) | anyone calls `settle` after the review | Silence is acceptance: 100% is released. |
| `reject(jobId, payerShare)` | the payer, within the review | States the share the payer thinks fair (0, 25, 50 or 75%) and posts the dispute fee as a bond: 5% of V rounded down to a whole rao, never below the minimum dispute fee (which is at least `MIN_CONTRACT_CALL_VALUE` = 500 rao). Opens a 48-hour answer window and a 7-day dispute window. |
| `answer(jobId, supplierShare)` | the Supplier, within 48 hours, once | States 25, 50, 75 or 100%. A Supplier that does not answer counts as 100%. |
| `resolve(jobId, share, answeredSeen, deadline, signature)` | anyone (a relayer pays the fee), carrying a verdict the dispute key signed; within 7 days of the rejection, once | The dispute key holder signs the verdict as EIP-712 typed data `Verdict(jobId, payer, supplier, value, share, answeredSeen, deadline)` for this contract on this chain (`verdictDigest`, `domainSeparator`: name "RoaEscrow", version "1", chain id, contract address) and never sends a transaction. `resolve` reads the payer, the Supplier and the value from the job's storage, never from the caller, so a verdict signed over other terms is refused with `NotDisputeKey`; `value` is the job value V in wei only, without the deposit, the dispute bond or the dispute fee. Sets one released share: 0, 25, 50, 75 or 100%. Only after the Supplier has answered or its answer window has closed. `answeredSeen` states whether the key saw an answer when it read the job; if an answer has landed since (for example in the same block, ahead of the verdict), the verdict is refused with `AnswerChanged` and the holder signs again (the same share). Refused also after its deadline (`VerdictExpired`), with a signature that is not 65 bytes, has an s in the upper half (the malleable twin), a v other than 27 or 28 or recovers no address (`BadSignature`), and when the dispute key did not sign these terms for this contract and chain (`NotDisputeKey`). A signed verdict works once: the job then leaves `Disputed`, and a job id is never used again. `Resolved` records whether the Supplier had answered. The first valid verdict submitted is final. A verdict that was signed but is not on the chain by its deadline and within the dispute window does not exist for the contract: `expireDispute` applies. |
| `settle(jobId)` | anyone | Credits everyone in one call (below). `Settled` carries `closedBy`: `Accepted`, `Silence` or `Verdict` here. |
| `refundNoShow(jobId)` | anyone, after `deliverBy` with no delivery | The payer gets V and the Supplier's deposit (`Refunded`; the job records `closedBy = NoShow`). |
| `expireDispute(jobId)` | anyone, after the 7-day dispute window with no verdict | Releases the uncontested part: the smaller of the payer's stated share and the Supplier's (100 when it did not answer), settled like a verdict with the Treasury fee on the released part and the deposit back to the Supplier; the payer's bond goes back whole and no dispute fee is charged. Emits `DisputeExpired` and then `Settled`; the job and `Settled` record `closedBy = Expiry` under the job id: an expiry is never a verdict, also when several jobs are closed in one transaction. A payer that stated 0 gets V and its bond back (nothing was uncontested). |
| `withdraw()` | anyone with a credit | Sends the caller's credit in whole rao. The only function that sends money. Plain EOA recipients withdraw from 1 rao; if the target chain enforces `MIN_CONTRACT_CALL_VALUE` on internal calls to code-bearing recipients, a sub-floor contract withdrawal reverts cleanly (`SendFailed`) with credits preserved until accumulated credits reach 500 rao. |
| `setInvited(payer, on)`, `openToAllPayers()` | the pauser | Keeps the list of invited payers; opens the contract to all payers once and for good (there is no way back). Taking an invitation back stops new jobs of that payer only. |

**Operating rule for verdicts.** The dispute key holder only signs: the
holder never sends a transaction, holds no TAO and is never paid in crypto; the role is set out in a
written role letter. The signature fixes the job, its payer, its Supplier and its value, the share,
the flag and the deadline, so whoever submits it can change nothing.

1. *When to sign.* Only after the Supplier has answered or its answer window has closed, read at a
   finalised block: `answered` is true there, or that block's timestamp lies past `answerBy`. From then
   on the Supplier cannot change its answer, so handing the verdict to both parties at once gives
   neither a move against the other.
2. *The deadline.* At most 24 hours after signing, and at least 1 hour before the dispute window
   closes (`deadline <= disputeEnds - 1 hour`); the signing tool refuses anything else. When less time
   than that is left, no verdict is signed and the dispute expires (`expireDispute`: the smaller of
   the stated shares).
3. *Handing it over.* At the same time the holder hands the signed verdict (job id, payer, Supplier,
   value, share, flag, deadline, the 65-byte signature and the digest) to the payer, the Supplier and two relayers. Any of
   them may submit it and pays the fee. "Published verdict" means exactly this: handed to both
   parties.
4. *No published verdict means expiry.* The holder never signs without handing the verdict
   over at once. A signed verdict that was not handed to both parties is not a published verdict and
   counts as no verdict; a verdict that is not on the chain by its deadline and within the dispute
   window does not exist for the contract, and the dispute closes by `expireDispute`.
5. *The chain decides.* The result on the chain is final: the first valid verdict submitted within its
   deadline, or the expiry when none lands. Nothing off the chain changes it.
6. *One share per job.* A signed verdict cannot be withdrawn: until its deadline anyone who holds it can
   submit it. The holder never signs two different shares for one job. When a verdict must be signed
   again (it was refused, or the job was misread), the holder signs the same share, and only after the
   first verdict's deadline has passed, so that two verdicts are never valid at once.
7. *Refusals.* A refused verdict leaves no event on the chain (a revert keeps no log): the relayer and
   the holder record it in the panel's off-chain log, and the panel's share is not changed because of
   a late answer.
8. *The signing tool.* It builds the typed data from the job read at a finalised block (job id, payer,
   Supplier and value from `getJob`) and refuses: a deadline outside rule 2; a job that rule 1 does not
   allow; a job whose state at that block is not `Disputed`; and any message with a zero payer, a zero
   Supplier or a zero value (a job id that the node or the contract does not know reads as zero terms:
   such a message is never offered for signing). It passes `value` and `deadline` to the device as
   decimal strings, never as JSON numbers (a number above 2^53 may be rounded, so the device would show,
   and the holder sign, another amount). It shows the value in TAO and in raw wei side by side, the wei
   digit-grouped (1 TAO = 10^18 wei; 10 TAO = 10,000,000,000,000,000,000 wei; V is a whole rao, so the
   TAO figure is exact to 9 decimals). It puts out 65 bytes r || s || v with s in the lower half and v
   of 27 or 28 (a device that gives v as 0 or 1 is corrected by adding 27; a 64-byte compact signature
   is refused). The device shows all seven fields before signing: job id, payer, Supplier, value (in
   wei), share, flag and deadline, and the domain's chain id and contract address.
   `value` is the job value V only (`getJob(jobId).value`, the value in `Funded`): the deposit, the
   dispute bond and the dispute fee are not in the signed message, and the dispute file states V on its
   own, in wei and in TAO (the tool may show the job's deposit, bond and dispute fee beside it, marked
   as not signed). The holder checks on the device: the chain id and the contract address against the
   key register; the payer and the Supplier, in full, against the dispute file; and the value in wei
   against the dispute file, digit for digit. The tool refuses a device that shows only a hash, and a
   device that truncates or abbreviates any field (an address, the value, the deadline, the chain id or
   the contract address): the holder signs nothing on such a device.
9. *A stolen dispute key* decides every open dispute on that contract, within the five shares, until
   each job ends (about 100 days at most). Response: pause new jobs, publish the key as compromised,
   deploy a new contract with a new key, and warn the payer and the Supplier of every open dispute


The dispute key holder works to a published response target, with alerts on day 2 and day 5 of every
dispute, so that a dispute rarely reaches its expiry.

### The money

- **Settlement.** Released = V x share. The Supplier gets the released part less the Treasury
  fee plus its deposit; the Treasury fee goes to the Treasury address recorded when the job was
  funded; the payer gets the unreleased part.
- **The Treasury fee.** 10% at launch, set at deployment between 5% and 15%. Every change stays
  between 5% and 15%; both bounds are constants in the code and cannot be moved. The rate changes
  by at most 2.5 points at a time, at most once every 90 days (the first change no earlier than 90
  days after deployment), after 14 days of notice on the chain, and never for a job already funded.
  A proposal of the current rate is refused.
- **The dispute fee after a verdict** is paid by the loser: the party whose stated share was further
  from the verdict. At equal distance it is split in half (a whole-rao fee halves exactly in wei).
  The payer's part comes out of its bond; the rest of the bond goes back to the payer. A losing
  Supplier pays out of what the job would pay it (the released part less the fee, plus its deposit)
  and never more: if that is less than its part of the dispute fee, the shortfall is not collected.
  The dispute fee goes to the Treasury address recorded for the job (document 00 lists dispute fees
  as a Treasury inflow, CN-TR8). With no verdict (`expireDispute`) no dispute fee is charged.
- **The minimum dispute fee** is a whole rao of at least `MIN_CONTRACT_CALL_VALUE` (500 rao =
  5e11 wei) and at most 1 TAO (`MAX_MIN_DISPUTE_FEE`, a constant): the holder of the Treasury key
  cannot lower the minimum below the contract-call floor or raise it above 1 TAO. The
  dispute fee of a job is the greater of that minimum and 5% of V, so a large job's dispute fee is
  above 1 TAO (10 TAO on a 200 TAO job), and on a very small job the minimum may exceed V.
- **Whole rao and contract-call floor.** TAO has 18 decimals in the EVM but moves on the chain in
  whole rao (`RAO = 10^9` wei), and Bittensor EVM (testnet 945 and Finney 964) refuses value-bearing
  calls to a contract/precompile target below `MIN_CONTRACT_CALL_VALUE = 500_000_000_000` wei
  (500 rao). The contract keeps native `RAO = 10^9` wei and enforces `MIN_CONTRACT_CALL_VALUE` on
  every payable transition (`fund`, `postDeposit`, `reject`) and via fund-time invariants
  (`depositDue == 0 || depositDue >= 500 rao`, `disputeFee >= 500 rao`). Safe amount governance
  requires `depositThreshold >= 24,999 rao` (`(MIN_CONTRACT_CALL_VALUE * BP) / DEPOSIT_BP - RAO`),
  so every whole-rao job above the threshold naturally clears 500 rao at exact 2% without clamping
  and with no unfundable dead zone; `minDisputeFee` must be a whole rao in `[500 rao, 1 TAO]`;
  `maxHeld` must be `0` (handover stop) or `>= 500 rao`. A credit may carry a part smaller than one
  rao (a 10% fee of an odd amount, or a quarter of an odd-rao job, for example): `withdraw()` sends
  the whole rao and the smaller rest stays credited, and still counted, until later credits make it
  a whole rao (for EOA recipients, a rest of less than one rao per address; after a job, fewer than
  3 rao in all). Plain EOA transfers are unaffected by the 500-rao contract-target floor, so an EOA
  can withdraw any credit `>= 1 rao`. For code-bearing contract recipients, target-chain testing
  confirms whether internal calls below 500 rao succeed or revert; if they fail on-chain, `withdraw()`
  reverts atomically (`SendFailed`) with all credits preserved until accumulated credits reach
  500 rao (a residue of up to `< 500 rao` per contract recipient). A rest that never becomes
  withdrawable stays in the contract for ever.
- **The ceiling on the value held.** `fund` refuses a job that would take `held` above `maxHeld`.
  `held` counts everything held for running jobs: their values, deposits and dispute bonds,
  including finished jobs nobody has closed yet. A deposit or a dispute bond posted later on a funded
  job may take it above the ceiling, by at most that job's deposit (2% of V, clearing
  `MIN_CONTRACT_CALL_VALUE` whenever due) plus its dispute fee (5% of V, or the minimum dispute fee
  when that is larger); over all running jobs, by the sum of these. Where the minimum dispute fee
  governs many small jobs, that sum can be a multiple of the ceiling: with invited payers only, just
  known payers can do this. The ceiling is an admission check: it may be lowered to 0 (handover stop)
  or any value `>= MIN_CONTRACT_CALL_VALUE` (positive values below 500 rao are refused as unusable),
  and `held` may stand above it until jobs close. Credits not yet withdrawn are not counted, so the
  balance can stand well above the ceiling until the parties (the Treasury above all) withdraw. The
  ceiling is set at deployment and changed like the other amounts.
- **Books.** `held` is the money of jobs still running, `owed` the credits not yet withdrawn.
  The balance always equals `held + owed`, except for TAO sent to the contract without a call (on
  this chain also a plain transfer to the contract's mirror account), which stays there, owed to no
  one, and the existential-deposit seed [A]. `solvent()` checks that the balance covers `held + owed`.
- **Pull payments.** Each party withdraws its own credit; credits wait until their owner withdraws
  them. A party whose address refuses a plain transfer blocks no one else, but must use an address
  that can receive TAO.

### The keys

Four different addresses; the constructor refuses a zero address, a repeated address, the
contract's own address, or a dispute key that holds code (`DisputeKeyNotEoa`). The three keys can never be the payer or the Supplier of a job. The Treasury
address cannot be a party of a new job while it is the current Treasury, or a proposed one until the
proposal's apply window ends, and a Treasury
change to an address that is the payer or the Supplier of a job still open is refused (`RoleAsParty`
at `proposeTreasury` and again at `applyTreasury`): the current Treasury is never a party of an open
job (blocked). A former Treasury may be a party of new jobs.

| Address | Can do | Cannot do |
|---|---|---|
| The pauser | `pause()` / `unpause()`: stop and restart new jobs; `setInvited` / `openToAllPayers`: keep the list of invited payers and open the contract to all, once and for good | Touch any job already funded: deposits, deliveries, verdicts, settlements, refunds and withdrawals all continue while paused or after an invitation is taken back; be a job party |
| The Treasury key (CN-TR4) | Propose a new Treasury address (never the current one), a new fee rate, and the three amounts (deposit threshold >= 24,999 rao, minimum dispute fee whole rao in [500 rao, 1 TAO], ceiling 0 or >= 500 rao); every amounts proposal restates all three. Each applies only after 14 days of notice (a fee change also waits for the end of the 90 days since the last change), and only within the 7 days after that; anyone may then apply it. After those 7 days the proposal has lapsed and needs a fresh one. A new proposal replaces the pending one and restarts its notice. Withdraw a pending proposal (`cancelTreasury`, `cancelFee`, `cancelAmounts`); a withdrawal never moves the 90-day fee period, and it is certain only before the eta (from the eta anyone may apply first). A ceiling of 0 stops new jobs after the notice | Move or take any money; change a job already funded; take the fee above 15% or below 5%; set a minimum dispute fee below 500 rao or above 1 TAO, a deposit threshold below 24,999 rao, or a positive ceiling below 500 rao; name a role key, the current Treasury, the contract itself or a payer or Supplier of an open job as the Treasury; be a job party |
| The dispute key, held by the dispute key holder (one person, on a hardware key, named only by role) | Sign verdicts (EIP-712 messages that anyone may submit); per disputed job the first valid one submitted takes effect, once, and the holder never signs two shares for one job. The key is an account without code; it never sends a transaction and holds no TAO | Move money or choose a recipient; it has no power over a settlement or a refund beyond anyone's (anyone may call `settle` and the timeouts, and their outcome is fixed; a 0% verdict does return the whole value to the payer); act before the Supplier's answer window has closed (unless the Supplier has answered) or after the 7-day dispute window; be a job party |
| The Treasury | Receive the Treasury fee and the dispute fees of jobs funded while it was the Treasury; withdraw them | Anything else; be a party of a new job while it is the current Treasury, or a proposed one until the proposal's apply window ends; become the Treasury while it is a party of an open job |

The pauser, the Treasury key and the dispute key are fixed at deployment. A key handover replaces the
contract (decided): 14 days ahead, a ceiling of 0 is proposed and the old contract is paused; a new
contract is deployed with the new keys; the old one only finishes its funded jobs (a job funded before the pause
runs at most about 100 days: 90-day delivery, 72-hour review, 7-day dispute). After a replacement, the old Treasury key could
still propose a new ceiling that anyone could apply 14 days later, and the old pauser could unpause:
the key register retires the old keys or keeps them under the same custody, and the scorer credits
only the current address. That the dispute key is not the Owner's key, and that its holder gains
nothing from the Treasury's side of a verdict, is a rule of the key register, checked off the chain:
the contract sees four addresses only.

A Treasury change can no longer make a payer or a Supplier of a running job the Treasury: the contract
counts each address's open jobs and refuses the change. A proposed Treasury is barred as a party from
the proposal until the end of its apply window; a lapsed proposal bars no one (it can never be applied,
and a fresh proposal checks the open jobs again). Known and accepted: anyone able to fund can name the
intended Treasury address as a Supplier before it is proposed, and so delay the change until that job
closes (up to about 100 days for one job, and again with another job while new jobs are open); no money
is at risk. The Treasury runbook therefore changes the Treasury only as pause, propose, unpause, in that
order (test_R5_01_PauseProposeUnpauseLeavesNoGap; the delay itself is pinned by
test_R5_01_NamingTheIntendedTreasuryAsSupplierDelaysTheChange).

What the contract can NOT do, by construction: there is no owner, no admin, no upgrade, no
self-destruct, no delegatecall, no lending, staking or swapping, and no path that sends money
anywhere except to a job's payer, its Supplier and the Treasury recorded for that job.

### Events

`Funded` (job id, payer, Supplier, reference, Treasury, value, fee rate, deposit due, dispute fee,
deadline), `DepositPosted`, `Delivered`, `Accepted` (with `bySilence`), `Rejected`, `Answered`,
`Resolved` (share and whether the Supplier had answered; the account that submitted it is not recorded),
`DisputeExpired` (share, whether the Supplier had answered, bond returned), `Settled` (job id, payer,
Supplier, Treasury, value, share, how the outcome was fixed (`closedBy`: Accepted, Silence, Verdict or
Expiry), released, fee, what each side was credited, block), `Refunded` (a no-show: job id, payer, Supplier, amount),
`Withdrawn`, `PausedSet`, `InvitedSet`, `OpenedToAll`, and the proposals, withdrawals and changes of
the Treasury address (every address indexed), the fee rate and the amounts. `PausedSet` is emitted on
every call, also when nothing changes; monitors read `paused()`.

### What the scorer credits

The scorer credits work only from a `Settled` whose `closedBy` is `Accepted`, `Silence` or `Verdict`,
never `Expiry` (an expired dispute moves money but is not a verdict). The mark is per job: it is in
`Settled` itself (so a filter on the `Settled` topic alone is enough) and in `getJob(jobId).closedBy`,
so log order and batching do not matter. Credit also needs all of this: the job is keyed by (chain id, contract address, job id) and sits on the current contract
address; the job's reference (in `Funded`) is the posted job's reference, so that one posted job counts
at most once; the payer, the Supplier and the value match the posted job; and the Supplier is the one
the public draw chose. The contract checks none of this: it does not know the posted jobs or the draw.
A no-show counts against a Supplier only when the on-chain deadline matches the posted job's and the
`Funded` block time lies inside the posted funding window.

### Tests

- `escrow/test/RoaEscrow.t.sol` (98 tests): the nine original cases, one test or more per fix of
  review passes 1 to 7, rao rounding tests, 8 RAO-FLOOR-ADAPT tests (sub-floor/boundary `fund`,
  fund-time deposit/dispute invariants, safe amount governance, `postDeposit`/`reject` floor guards,
  EOA-recipient and accepting/floor-enforcing contract-recipient withdrawals), six fuzz tests (the
  verdict payout, the no-verdict payout, the pauser's calls, 65 random signature bytes, any other key
  or any one changed term, and any changed payer, Supplier or value), a seeded
  300-step random walk with two payers and two Suppliers that also calls `setInvited`,
  `openToAllPayers`, `pause`, `unpause` and the Treasury's propose, cancel and apply, and after every
  step checks the books, the credits, the exact open-job count of each party, and that neither the
  Treasury nor a proposal that can still be applied is a party of an open job; and a seeded 400-step
  Treasury walk that names the pending proposal as a Supplier half the time and asserts that
  each Treasury path ran: a proposal applied, a live proposal refused as a party, a job funded with a
  lapsed proposal as Supplier, and a proposal replaced while live. Every verdict in the tests is signed
  with `vm.sign` and submitted by a relayer or a party; the signed-verdict tests cover a valid
  signature, a wrong signer, a replay, another chain or contract, an expired deadline, a malleable s,
  random bytes, a changed term, two signed shares (the first submitted is final), a verdict signed over
  another payer, Supplier or value, and a job id never funded; they read a job's payer, Supplier and
  value for the digest from the escrow's storage with `vm.load` (slot 16, checked against `getJob`, so
  that an expected revert still applies to `resolve` itself). After `vm.warp`
  the tests read the clock with `vm.getBlockTimestamp()` and the chain id with `vm.getChainId()`
  (via_ir may keep old values). RAO-FLOOR-ADAPT's 98 tests passed 98 of 98 (see Status).
- `roa/contracts/escrow_model.py` and `tests/test_v31_contract_escrow.py` (Python model and parity
  test): the same 17 constants, the same 35 error names in the same order, the same `Close` names, the
  same EIP-712 type strings, the same rules (with a pure-Python secp256k1 recovery for the signed
  verdict), the model's own Treasury walk, EOA/contract-recipient withdrawal checks (with and without
  simulated chain floor), and a check that the Foundry file has 98 tests. RAO-FLOOR-ADAPT: 72 of 72
  passed in lane verification.
- `foundry.toml` pins the fuzz runs (256) and seed, so that a fuzz run can be repeated exactly.

### Deployment parameters

`new RoaEscrow(pauser, treasuryKey, disputeKey, treasury, feeBp, depositThreshold, minDisputeFee, maxHeld)`

- `feeBp`: 1000 (10%) at launch.
- `depositThreshold`: the deposit threshold in wei (`max(USD 100 equivalent, 24,999 rao)`, set and
  published; constructor refuses values below `24,999 rao` = `24,999,000,000,000` wei).
- `minDisputeFee`: the minimum dispute fee in wei, a whole rao in `[MIN_CONTRACT_CALL_VALUE, 1 TAO]`
  (`max(USD 1 equivalent, 500 rao)`).
- `maxHeld`: the ceiling on everything held for running jobs, in wei (`0` or `>= 500 rao`), raised
  in published steps.
- The four addresses are EVM (H160) accounts. [A] how each is held and signs on the Bittensor EVM is
  confirmed in the local-chain trial. The dispute key only signs typed data; it never sends a
  transaction and its address holds no TAO.
- The dispute key must be an account without code (an EOA): the key only signs, and `ecrecover` never
  returns a contract, so a dispute key with code could never resolve a dispute. The constructor refuses
  an address that holds code at deployment (`DisputeKeyNotEoa`). The check cannot see the future: an
  address with no code yet (for example the planned address of a contract not yet deployed) passes, so
  the deploy checklist reads `eth_getCode(disputeKey)` = `0x` just before deploying, and the trial
  resolves one verdict signed by the real device type. [A] Whether the Bittensor EVM lets an account
  that has a key also carry code (EIP-7702 delegation): if it does, such a key is refused at deployment,
  and the key register forbids delegating the dispute key.
- After deployment the contract accepts jobs only from invited payers: the pauser invites the seeded
  and invited payers (each `InvitedSet` published) and calls `openToAllPayers` only under the runbook
  rule below (published decision, public notice, alert).
- Fixed in the code: the 24-hour to 90-day delivery deadline, 72-hour review, 48-hour answer window,
  7-day dispute window, 14-day notice, 7-day apply window and the 1 TAO bound on the minimum dispute
  fee.

### Before any deployment (the owner's steps; no agent deploys, signs or funds)

1. `forge build`, `forge build --sizes` and `forge test -vv` with solc 0.8.24 and via_ir; Slither; the model
   and parity tests green, all on this version (pass 7 ran green on 2026-11-15, see Status; pass
   8 is text and tests only); the review of pass 7 is complete (
   the contract READY for the local-chain trial).
2. A trial deploy on a private local chain only: [A] the EVM version the chain runs (scan the runtime
   bytecode for PUSH0 0x5f, TLOAD 0x5c, TSTORE 0x5d and MCOPY 0x5e), every function called once
   (getJob included), the key model (the Treasury's H160 can sign `withdraw`; the dispute key's hardware
   wallet signs the EIP-712 `Verdict` typed data (eth_signTypedData_v4) for the local chain id and the
   contract address, showing job id, payer, Supplier, value, share, flag and deadline before signing, not a bare hash, and holds
   no TAO; a relayer account submits `resolve(bytes32,uint8,bool,uint256,bytes)` and the verdict
   digest the wallet signed matches `verdictDigest`), eth_chainId, and the existential deposit: a
   job below the existential deposit funded into an empty contract account; a withdrawal below it to
   an empty account (expect `SendFailed` with the credit kept, or record what happens); the last withdrawal
   that would take the contract's mirror account below the existential deposit, with and without the
   seed (replay test_O1_WithdrawSendsWholeRaoAndKeepsTheRest on the chain; record balance, owed and
   `solvent()`); a sub-rao value sent straight to `fund` (expect `NotWholeRao`, or a refusal by the
   chain before the EVM runs: record which). The deployment seeds the contract's mirror account with
   the existential deposit in every case (stranded on purpose), and checks after deployment that the
   balance covers `held + owed` plus the existential deposit.
   The trial uses a throwaway dispute key (never the production dispute key) and a chain id that is
   not mainnet's (964) or testnet's (945), so that no verdict signed in the trial can ever fit a real
   contract. The trial log records the chain id read with eth_chainId, the deployer address and its
   nonce, and the contract address. The trial also confirms that the ecrecover precompile (0x01)
   answers as on Ethereum, that `eth_getCode(disputeKey)` is `0x`, and that the relayer tool corrects
   a v of 0 or 1 and refuses a 64-byte signature.
   Before every deployment (trial, testnet, mainnet): eth_chainId is read from the node, the pair (chain
   id, contract address) is new for the dispute key (no verdict was ever signed for it), and
   `eth_getCode(disputeKey)` is `0x`.
   Holder display: the payer, the Supplier and the value are
   in the signed message, and `resolve` builds them from the contract's storage, so the device shows who
   and how much. The trial confirms that the holder's device renders all seven fields of the `Verdict`
   type before signing (both addresses in full, the value in wei) and the domain's chain id and contract
   address, and that the digest it signed matches
   `verdictDigest(jobId, payer, supplier, value, share, answeredSeen, deadline)` with the job's own
   terms. Signing-tool cases of the trial (rule 8; round 7): one job whose value is not round (for
   example 100 TAO + 37 rao) and one whose value has 20 digits in wei (10 TAO or more), with `value` and
   `deadline` passed as decimal strings, the device's rendering of every field recorded and the digest
   compared with `verdictDigest`; the tool shows each value in TAO and in raw wei; the tool refuses a
   job that is not `Disputed`, a job id the node does not know (zero terms) and a device that truncates
   or abbreviates any field; the holder checks the chain id and the contract address on the device
   against the key register. [A] whether the chosen device renders EIP-712 typed data in full; if it
   does not, another device is chosen (a bare hash is never signed).
3. The conditions of document 17: the review's findings on holding payers' money and on screening
   payers (LQ-9, LQ-10). Decided: the escrow rail does not wait for the Entity, but opens only after a
   triple check, internal review and an outside audit (document 17 section 10)
   to finalize it. Document 34 keeps its key-handover condition and its condition that a qualified
   UAE lawyer confirms the governing law in writing before the rail opens.
4. Testnet (chain 945) only after a new decision: deploy with the published addresses and amounts,
   invite the test payers, run full job cycles — including sub-floor rejection (`< 500 rao`), exact
   500-rao funding, a deposit-bearing job (`>= 25,000 rao` with `>= 500 rao` `postDeposit`), a
   dispute (`reject` with `>= 500 rao` bond, `answer`, EIP-712 `resolve`, `settle`), and withdrawals
   to both funded EOA recipients (sub-floor `< 500 rao` and above-floor `>= 500 rao`) and funded
   code-bearing contract recipients (sub-floor `< 500 rao` and above-floor `>= 500 rao`, confirming
   whether internal calls enforce the floor and verifying credit preservation on revert) — then
   complete scoped re-audit and publish the address and the bytecode hash (only the hash of the
   bytecode that passed the trial and re-audit).
5. Mainnet (chain 964) only on the owner's separate GO after testnet 945 lifecycle and scoped re-audit.

### Runbook notes

These are operating rules, kept by people and monitors; the contract does not enforce them.

- **The ceiling.** Only invited payers can occupy it until the contract is opened to all; an invited
  payer that occupies it is known. Remedies: take the invitation back (stops its new jobs only),
  pause new jobs (fast), raise the ceiling with 14 days of notice (slow), or deploy a new contract.
- **Closing finished jobs.** `held` falls only when someone calls `settle`, `refundNoShow` or
  `expireDispute`: a keeper calls the due ones daily, so that finished jobs do not fill the ceiling.
- **Credits.** The Treasury withdraws on a schedule and the contract's balance is monitored: the
  ceiling bounds running jobs, not the balance.
- **Verdicts.** The operating rule above: the holder only signs, holds no TAO, is
  never paid in crypto, and has a written role letter; signs only after the Supplier answered or its
  answer window closed, read at a finalised block; a deadline at most 24 hours after signing and at
  least 1 hour before the dispute window closes; the signed verdict handed at the same time to the
  payer, the Supplier and two relayers, any of whom may submit it; a signed verdict not handed to both
  parties is no published verdict and the dispute expires; the result on the chain is final; never two
  different shares for one job; refusals logged off the chain; a response target with alerts on day 2
  and day 5.
- **Relayers.** The first relayer submits each signed verdict at once and pays the fee from its own
  account; if it fails, the second relayer, a party or any account submits the same signature before
  its deadline. A monitor alerts when a signed verdict is not on the chain within an hour; the deadline
  rule leaves at least that hour before the dispute window closes.
- **Proposals.** A withdrawal is certain only before the eta; after it the remedy is a pause (for the
  ceiling) or a reverse proposal with fresh notice. A lapsed proposal stays readable in the pending
  slots (it can no longer be applied, and a lapsed Treasury proposal no longer bars its address):
  monitors compare the eta plus 7 days, and the Treasury key cancels it as housekeeping. An
  amounts proposal restates all three amounts: the Council decision states all three, and a monitor
  compares `AmountsProposed` with the live values and the decision during the notice.
- **Funding near a change.** A job takes the terms in force when it is funded, and anyone may apply a
  pending change at its eta: the payer's client does not fund within a day of a pending eta, or reads
  the terms again in the same block range.
- **Opening to all payers.** `openToAllPayers` is one call, with no notice on the chain, and cannot be
  undone. The pauser key signs it only after a published decision that states the dispute capacity
  (how many open disputes the dispute key holder can decide within 7 days) and after a public notice
  of the date; the monitor alerts on `OpenedToAll` at once, and an `OpenedToAll` without a matching
  published decision is treated as a stolen or misused pauser key (pause, ceiling of 0 with notice,
  replace the contract).
- **Open-dispute monitor.** A monitor counts open disputes (`Rejected` without a later `Resolved` or
  `DisputeExpired` for the same job id) and alerts on day 2 and day 5 of each. Above the published
  number the pauser stops new jobs until the count falls. The expiry rate (expired disputes against
  all disputes) is published with the monthly figures: under the decided no-verdict rule a payer that
  states 0 pays nothing if no verdict comes in 7 days, so the response target is what protects
  Suppliers. A chain halt or the holder's absence past a dispute's 7 days lets it expire: both are trial
  cases.
- **Dispute-key backup.** The dispute key is fixed at deployment, so a lost key leaves every dispute to
  expire until the contract is replaced. A sealed backup of the same key is kept under the same role
  (one holder, by role), recorded in the key register with its custody and the check of the seal;
  restoring it is a key-register event. It is a copy of the one key, never a second signer.
- **Dispute-key compromise.** A stolen dispute key decides every open dispute on that contract, within
  the five shares, until each job ends (about 100 days at most). Response: pause new jobs, publish the
  key as compromised, deploy a new contract with a new key, and warn the payer and the Supplier of every
  open dispute.
- **Treasury changes.** Only as pause, propose, unpause, in that order: the pauser pauses and waits
  until `PausedSet` is on the chain; the Treasury key proposes and waits until `TreasuryProposed` is on
  the chain; the pauser unpauses. From the proposal to the end of its apply window no job can name the
  proposed address. Known and accepted: before the pause, anyone able to fund could already
  have named the intended address as a Supplier; then the proposal is refused with `RoleAsParty`, the
  contract stays paused for new jobs, and the address is proposed again once its jobs have closed
  (`openJobs` is 0), or another address is chosen. A lapsed proposal bars no one: the Treasury key
  cancels it as housekeeping and proposes again under the same order.

Licence: Apache-2.0 proposed (see LICENSING-PROPOSAL.md); unpublished until the owner approves.
