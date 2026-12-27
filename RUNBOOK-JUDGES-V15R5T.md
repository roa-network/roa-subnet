# RUNBOOK - judges v15r5t: kept pay plans, the quality-gate floor, upgrades, rollback
Owner rulings referred to by the tests of this runbook: #11613 (gate floor), #10939 (b) (a lapsed decision is replaced once),
#12015 (the ledger-layout repair). Replaces RUNBOOK-JUDGES-V15R5S.md.
RELEASE RUNBOOK of the release: section 4 lists every Desk key and journal record the recent fix rounds add; section 8 says
how dispute verdicts get their five judges. Section 4b = the ledger-layout repair; section 8 = panel reader apart from the
Q2 reader, resume, judge identity change; section 8b = a damaged answer-store line; section 1 = the gate pre-check needs the
whole Desk copy and refuses any malformed record.
Keys in the Desk file: hold_pay_plan (in-force pay decision), hold_lapsed_pay_plan (lapsed pay decision replaced once).
"Can move money" = the start has the person-decision signer, OR names a network (local included), OR is live.

## 1. Quality gate (owner ruling #11613)
- A start that can move money runs at the published gate (5000 bp) or higher; it refuses a lower quality_gate_bp.
- A lower gate on such a network needs the owner's written approval for that network AND a reviewed code change. There is no runtime switch.
- Kept pay plans on such a start must name a gate of at least 5000 bp; a plan below is refused (HELD_PLAN_GATE_LOW).
- If that refusal appears: STOP. Report the job id and the decision hash to the owner. Do not lower the gate and do not edit the Desk file.
- Before changing the gate on any network: run gate_change_blockers(<Desk job lanes>, <new gate>, journal=<every record of the journal file>, old_gate_bp=<current gate>, desk_file=<the whole Desk file>) on copies of the Desk file AND the journal file taken at one quiesced moment (or Marketplace.gate_change_preflight(<new gate>) on the stopped-for-maintenance process). Every job it lists keeps the old setting until that job is closed. Change the gate only when the list is empty.
  desk_file is REQUIRED (no Desk copy = no answer) and ANY record that is not in its form (an envelope without its payload,
  a journal item that is neither a signed record nor a journal unit, a lane or Desk store of another kind) refuses the
  pre-check: STOP, report, never read it as 'no blocker'.
  A journal copy given as journal UNITS (the lines of the journal file) must be the whole file in its own form (every unit
  in order, each following the one before it), and the Desk copy must name a journal head that is a unit of that copy
  (`_journal_head`: the two copies of ONE moment). Otherwise the pre-check refuses. The Desk copy may lag the journal by any number of units: the code checks the common prefix (the Desk head is a unit of the copy), it does not bound the lag. A Desk copy holding only its job lanes
  cannot be told from a Desk file with nothing open when the journal is given as bare records: always copy the WHOLE Desk
  file and the journal FILE together.
- The list also names every job with a recorded mark between the two gates (journal verdicts, settlements, refunds, review timeouts, drawn results; open review / lock plans, pending copies, outbox items, finished-job markers): its credit or payout differs under the new gate, and replay recalculates credit. A CLOSED job in the list blocks the change for good on this build: STOP and bring the owner a reviewed migration plan (each closure keeps its gate); never change the gate past it. The lanes alone are refused.
- Lower gates stay possible only for test marketplaces that cannot move money.

## 2. Missing kept plan
- A start that can move money refuses a lapsed PAY decision with no kept plan (HELD_LAPSED_PLAN_MISSING). This includes a start with only the signer, and the named local network.
- The old fallback (judge by this start's parameters) exists only for marketplaces with no signer, no network and not live (they move no money).
- If a real network refuses for this reason: stop. Do not edit the Desk file. Bring the job id and the decision hashes to the owner.

## 3. Before any upgrade (required)
- Stop the service. Copy the market's files together (one quiesced moment). Record sha256 of each copy and check the copies against the originals. The files per supported mode:
  - three-file mode (journal): the Desk file, the journal file, the escrow ledger file;
  - two-file mode (no journal; funded only with a durable ledger): the Desk file and the escrow ledger file;
  - in either mode, when dispute verdicts are given through the panel path (section 8): the panel answer store file too.
  Every backup and every restore takes ALL the files of its mode together.
- On a scratch copy, with no production credentials and no network access for payments, start the NEW code on those copies of the current testnet 615 files and of the mainnet files. Record that the start replays with no HELD_LAPSED_PLAN_MISSING, HELD_PLAN_NOT_PAY, HELD_PLAN_GATE_LOW or gate-floor refusal. Any refusal = do not upgrade; report.
- If the replay finds a legacy case (a lapsed pay without its kept plan, a plan below 5000 bp, a plan beside a decision that is not a pay): keep v15r5t (or later) INACTIVE, get an owner-approved resolution for each job, then take FRESH copies and repeat the scratch replay.
- Never change quality_gate_bp or seed_draw_shares_bp in the same start as a code upgrade.

## 4. Rollback per key
| Key present in the Desk file | Oldest code that reads it | Rollback to older code |
|---|---|---|
| hold_pay_plan | v15r5h | abort; restore the matching pre-upgrade backup of all the files (section 3) |
| hold_lapsed_pay_plan | v15r5o | abort; restore the matching pre-upgrade backup of all the files (section 3) |
| _answer_intake (Desk intake receipts) | CANDIDATE-RELEASE-2 (RC1 and older read it as a malformed day) | abort; restore the matching pre-upgrade backup of all the files |
| person_decision (in a `_review_due` entry: the person's decision a staged plan executes) | CANDIDATE-RELEASE-3 (RC2 and older refuse the entry: unknown key) | abort; restore the matching pre-upgrade backup of all the files |
| person_decision_proof (in a `_review_due` entry, beside person_decision: the person's signed decision + hold-id inputs; the entry's decision_sha256 covers both) | CANDIDATE-RELEASE-4 (RC3 and older refuse the entry: unknown key) | abort; restore the matching pre-upgrade backup of all the files. Never strip the key: an entry without it no longer matches its own hash and an RC3-staged entry with a binding but no proof moves nothing on this build |
| person_decision_proof.movement (inside the proof: this Desk's own signed statement, domain `ROA-RECOVERY-MOVEMENT/1`, of the exact movement, payee, units, tax, split rows, lock and wait of a staged person decision) | CANDIDATE-RELEASE-6 (RC5 and older refuse the entry: the proof holds an unknown key) | abort; restore the matching pre-upgrade backup of all the files. Never strip it: an entry without it no longer matches its own hash, and an RC5-staged entry (proof without the statement) moves nothing on a no-journal restart of this build (held, a person must review) |
| stage_class (in a `_review_due` entry staged WITHOUT a person's decision, or a verdict's ordinary entry: this Desk's own signed classification, domain `ROA-RECOVERY-STAGE/1`, "no person decision" + job, kind, due time, decided flag, outcome, plan hash, payer, open lock, and from CANDIDATE-RELEASE-7 fix AE1 the entry's phase) | the release after CANDIDATE-RELEASE-6 (RC6 and older refuse the entry: unknown key) | abort; restore the matching pre-upgrade backup of all the files. Never strip it: a plan without it moves nothing on a restart that has no live job (held, a person must review). An RC6-staged ordinary plan has none, and a CANDIDATE-RELEASE-7 statement has no phase: after the upgrade both are held on such a restart; a person reviews them (a start with the journal, where the job is live again, finishes them as before) |
- Journal records that older code refuses: `roa.answer-intake/1` and `roa.dispute-intake/1` (the Desk's intake receipt, journaled right after a review-opening answer) and a `roa.refund/1` record carrying `refusal_sha256` (the refund that closes a Rail F payer refusal). Oldest code that reads them: CANDIDATE-RELEASE-3. A journal holding any of them never goes back to CANDIDATE-RELEASE-2 or older: abort; restore the matching pre-upgrade backup of all the files (same rule as the keys above).

| Journal record / field | What it is | Oldest code that reads it | Rollback to older code |
|---|---|---|---|
| `roa.answer-intake/1`, `roa.dispute-intake/1` | the Desk's intake receipt in the SAME unit as the review-opening answer (a file start STOPS on the two in separate units, ANSWER_INTAKE_SPLIT) | CANDIDATE-RELEASE-3 | abort; restore the matching pre-upgrade backup of all the files |
| `roa.refund/1` with `refusal_sha256` | the refund that closes a Rail F payer refusal | CANDIDATE-RELEASE-3 | abort; restore the matching pre-upgrade backup of all the files |
| `roa.review-timeout/1` | the Desk's record that a marked seeded review timed out with no upheld appeal, journaled before its money | CANDIDATE-RELEASE-3 (RC2 refuses the schema) | abort; restore the matching pre-upgrade backup of all the files |
| `panel_sha256` + `panel_answers` on `roa.verdict/1` (dispute, appeal, reopened, seeded review mark) and on `roa.part-dispute-late-verdict/1` | the five senior judges who gave the verdict | CANDIDATE-RELEASE-3 (RC2 refuses the fields) | abort; restore the matching pre-upgrade backup of all the files |
| `panel_sha256` of a verdict given after a PART_REOPEN (binding names the reopen record) | a reopened part dispute is a fresh judging | CANDIDATE-RELEASE-4 (RC3 computes the old binding and STOPS on it) | abort; restore the matching pre-upgrade backup of all the files |
| `roa.refund/1` reason `refused` of a seeded task with drawn results at accepted share 0 | the live split refund of a refused / below-gate / failed-appeal / timed-out seeded task | CANDIDATE-RELEASE-4 (RC3 STOPS on it at every start) | abort; restore the matching pre-upgrade backup of all the files |
- FORWARD stop: a journal written by RC2 or older that holds a dispute / appeal verdict WITHOUT `panel_sha256` + `panel_answers` STOPS RC3 and this build. Pre-upgrade check (section 3, on the scratch copy): list every `roa.verdict/1` and `roa.part-dispute-late-verdict/1` record of a disputed / appealed / held job and confirm each carries both keys; any record without them = do not upgrade, report to the owner (no such journal is known outside test runs).
- Never strip a key and never fall back to different rules to make a start pass.
- A straight restore is allowed ONLY after confirming that since the backup snapshot there was no payment, no refund, and no durable job or decision change (compare the journal, the escrow ledger and the chain transfers after the snapshot time). Otherwise: STOP, keep the current files, reconcile them with the payment records, and restore or restart only with the owner's GO for that exact step.

- An RC3 Desk file that still holds a plan staged for a person's decision that has since lapsed and been replaced: this build takes that stale stage out with the replacement (lock still open) or refuses (a person reviews). This holds for a part-dispute REOPEN too (refused when the kept stage is not the lapsed decision this one replaces). Do not edit the Desk file by hand.

## 4b. Start refused: ledger file in another layout (one book of record; repair ruled in #12015)
Use this ONLY when the start (or the check before a ledger entry) stops with LEDGER_FILE_OTHER_FORM: "the escrow ledger file
holds this very book, but not in the form the ledger writes". The old one-step repair (start again with
`EscrowLedger.load(<file>, durable=True)`, which binds the file as it is) is refused by this build and is never used.
This procedure is tested for the three-file set-up only. A two-file (no journal) marketplace: HOLD AND REPORT, take no repair
steps from this text. On a funded network, bring it to the owner as its own GO.
1. STOP. Leave the service stopped. Do not edit, reformat or re-save any of the files. Copy the exact stop message.
2. Check the message is the LAYOUT one. A BOOK mismatch (LEDGER_BOOK_MISMATCH: "is not the one in its ledger file", "its
   head or length differ", "entry N is another entry", "other book fields") is NOT this procedure: stop and bring the
   message, the job ids and the file sha256 to the owner.
3. Funded network (testnet 615 paid runs, mainnet): get the owner's GO for this exact repair first (section 5).
4. Back up the Desk file, the journal, the escrow ledger file and the panel answer store together (one quiesced moment,
   section 3); record the sha256 of each copy and check the copies against the originals.
5. On the backup copy: read the ledger with `EscrowLedger.load(<copy>, durable=False)` and confirm its `to_dict()` equals
   the copy's parsed JSON (same head, same number of entries, every entry the same). Record the head and the entry count.
   Any difference = step 2 (a book problem): stop and report.
6. Move the ledger file ASIDE (rename it, same folder, e.g. `<ledger>.layout-<UTC time>`). Keep it; never delete it.
   The ledger path is now empty.
7. Start the marketplace with the same three paths, handing in the ledger read from the moved-aside file with
   `EscrowLedger.load(<moved-aside file>, durable=False)`. The start replays the journal against that book (any
   refusal = stop) and then writes the ledger file itself, in the ledger's own form (persist_to). Nothing else changes.
8. Verify before any job runs: the new ledger file parses to exactly the book of step 5 (same head, same count, every
   entry the same); a second plain start (service restart) runs with no LEDGER_FILE_OTHER_FORM and no other stop; record
   the new sha256 beside the old one and the moved-aside file's name in the daily check (section 6).
9. If any step fails: stop the service, restore the four backed-up files of step 4 together, and report to the owner.
   Never bind the old file with `durable=True`, never hand-edit the ledger, never strip a key to make a start pass.

## 5. Funded networks
- Any change, rollback or restore on a funded network (testnet 615 paid runs, mainnet) needs the owner's GO for that exact step.
- A funded marketplace with a Desk file and a durable escrow ledger but NO journal file (and one with a journal but no
  ledger path) checks the ledger file the ledger is bound to as the three-file start does: at start (a changed or
  other-form file is a structural problem: the funded start is refused) and right before every ledger entry (the
  marketplace STOPS, nothing is written). The repair of a layout-only difference is section 4b (its two-file note); there
  is no verified two-file repair of anything else: a book difference is never repaired here: stop, hold, report.
- On a restart WITHOUT the journal, a staged person's pay/refund decision moves money only when this Desk's signed
  movement statement agrees with the staged movement, the open lock and the live rules, and (held judges) only from
  max(verdict time, notice time) + 72 h, and never earlier than the wait end its binding names (a different wait end is a
  mismatch: held). Anything else is held for a person (listed every tick).
- A change of the job tax between the staging of a person's decision and a no-journal restart holds that decision for a
  person (the live rules give another tax than the signed one). Only a staged pay decision is held by it: a whole-refund decision moves no tax and is not checked for it (`_movement_by_live_rules` returns the refund first).
- On a restart where the job is not live (no journal, or a journal that does not hold it), ANY staged plan with an open
  lock moves money only when it is classified by a signature: a person's decision by its binding, proof and movement
  statement, an ordinary plan by this Desk's `stage_class` statement. A staged plan with neither is held for a person
  (listed every tick, noted at every start).

## 6. Daily check (production validator)
- Each day: list held jobs, their decision hashes, kept plan gates, and every replaced decision (#10939 (b): replaced ONCE). Check each replacement's signed replaces_sha256 against the report. Any refusal at start = stop and report.

## 7. Limits
- The Desk file is not signed. The checks bound what an edit can do (fixed 5000 bp floor on money-moving starts, plan matches the signed records, plan only beside a pay); they do not prove who wrote the file. Release identity is checked by the sha256 pin before paid action.
- The Desk-signed statements (the movement statement of a person's decision, the classification of an ordinary staged plan) protect against edits of the Desk file by anyone WITHOUT the Desk key; they are not independent evidence against the holder of the Desk key.
- Review entries that carry a plan, an outcome, a phase, a classification or a decided verdict are signed (AE1: this Desk's `stage_class` on every ordinary staged or decided entry). A plain review deadline with none of these is not signed and keeps the Q3 refund (the unsigned-Desk limit above).
- A closed job's lane (with its kept plans) is removed from the Desk file when the job closes (market.py job-lane pops at close).

## 8. Dispute verdicts need their five judges
- Every dispute verdict, appeal verdict, verdict on a reopened task, seeded review mark and late verdict on a held part dispute names the FIVE tier-S judges who gave it (`panel_answers`). Without them the marketplace refuses the verdict (fail closed); there is no switch.
- The supported path (an in-process adapter; it is NOT yet wired to the network runner - wiring is a later round): `JudgeItem.for_market_job(market, job_id, ...)` -> `JudgeService.judge(item, pulse of the job's round)` -> `roa.judges.market_verdict.give_panel_verdict(market, job_id, result, judges, store)`. It checks the result is THIS judging's 5 tier-S panel (drawn seats only, five families, the job's round and phase, mark = median), signs one answer per seat with that family's tier-S judge key (domain `ROA-PANEL-ANSWER/1`), publishes the five to the answer store file, then calls `verdict(..., panel_answers=...)`.
- A dispute / appeal item needs the LIVE job (its delivery, phase, round and reopen record): after a restart with the journal the job is live again (replay). After a Desk-only restart (no journal, no live job) building a disputed or appealed item is refused (MarketError 'unknown job'): the job can then only fall to the timeout / hold rules. Report it; never build the binding by hand.
- Binding recipe (do not compute it by hand: `Marketplace.panel_binding_of(job_id)` gives it): hash of {netuid, job_id, delivery_sha256, drand_round = the first quicknet round after the job's deadline, phase = "appeal" once appealed else "dispute"}, plus `reopen_sha256` = the PART_REOPEN record in force for a part dispute the person reopened (a reopen is a fresh judging; earlier answers never pass).
- Configuration of the marketplace: `appeal_judges` = `PanelJudges.authorised()` = the addresses of the tier-S judge identities; this list is the authorised tier-S list for DISPUTES AND APPEALS (not only appeals). `panel_answer_of` = `PanelAnswerStore(<answer store file>, judges).answer_of` (its own setting). `appeal_answer_of` stays the reader of the Q2 seeded-refusal appeal answers (judge, job, appeal_sha256); never configure the panel answer store there (every Q2 appeal would be refused). `give_panel_verdict` checks these settings (Marketplace.panel_settings_problem) BEFORE it signs or writes any answer, and refuses `appeal_answers` / `appeal_sha256` (a Q2 appeal verdict is given with its appeal judges' own answers).
- A verdict the marketplace refused AFTER the five answers were published (a pending copy, a failed Desk save, a restart): give it again with `resume_panel_verdict(market, job_id, judges, store)` - from the stored answers (same judging record, five current identities, mark = median). A fresh panel result for the same judging is refused before signing (one answer per judging: the marks are never drawn twice), and the store itself refuses an answer that names another judging record for the same judging. A verdict the market can no longer take (its due time passed) falls to the timeout / hold rules as before.
- Judge identity change (rotation or removal): list the old identity in `PanelJudges(..., retired=[...])` (read-only: its stored answers still verify; it signs nothing new) and put the new one in the current list and in `appeal_judges`. Later publications and verdicts of other jobs are not affected. A job whose stored answers name a retired identity cannot be resumed (the authorised list decides): it falls to the timeout / hold rules; report it.
- Daily check: `PanelAnswerStore.problems()` lists damaged lines, an unfinished last line (also one whose text parses) and answer lines whose signature does not hold (section 8b).
- The panel result must have been judged under the market binding of THIS judging: `JudgeItem.for_market_job` takes `panel_binding_of(job_id)` at judging input (kept read-only), and the judges' service FINALIZES the result when the judging completes (its record with that binding and the record hash are fixed; the binding cannot be set again). Signing asks the finalized record: a result that is not finalized, a result changed after its judging, or a finalized record judged before a reopen or an appeal, for another delivery, or built without the market path is refused before anything is signed: judge the job again. Finalization needs the judging service's private capability (`JudgeService.judge` holds it; `ItemResult.finalize_judging` refuses any other caller, and `finalized_record()` gives a record only when the service made it): an in-process capability, not a cryptographic boundary. The job facts and the binding are read twice and must agree before an item is built. Limit: the finalized record lives in the judging process; a result handed across processes must be read from an authoritative store (no such route exists in this build).
- `resume_panel_verdict` syncs the answer file and its folder before it asks for the verdict (a failed sync refuses; try again once the disk is sound), and refuses when the store file at its path is not the file the answers were read from (replaced in between). The answer store path must not be a link, must be spelled without "..", and must not be (by name or by file identity, e.g. a hard link) the Desk file, the journal, the marketplace's ledger path or the file the escrow ledger is bound to, or any of their write / lock paths; `publish()` checks the opened file again before it writes, reads the lines through the descriptor it appends with, and refuses cleanly when a market file cannot be checked. Market stores are written only through `give_panel_verdict` (it hands `publish()` the list of market files).
- The answer store file sits beside the market files, is append-only (one signed answer per judge per judging), and is backed up with them at every quiesced copy (section 3). Never edit it. Losing it does not change kept verdicts (replay checks the rows signed into the record) but refuses every verdict whose answers are not in it yet.
- The judging host holds one signing key per tier-S judge identity (outside the repository, like the Desk key). Limit: these signatures bind each seat's mark to the judging record and show the store was not edited after signing; they do not prove five different people judged.
- If the 615 validation run leaves disputes out, record that in the published testnet records.

## 8b. Damaged line in the panel answer store
A line that is not a signed panel answer (an unfinished last line after a crash in the middle of a write - also one whose
text parses -, or garbage) refuses every read and publication of the job it belongs to (the job its text names, else the
job of the answer line just before it) with "the panel answer store is damaged at line N (job X)". Other jobs go on. The
store never removes a line itself. An unfinished last line is never sealed: while it exists, every publication of any job is refused with nothing written (it stays a damaged line until a person repairs it). Reads of the other jobs are not affected.
Replacing the store file (step 5) is done ONLY with every writer and reader of the store stopped (all verdict calls of all
jobs paused, and the marketplace not reading it): a copy put in place while another job appends would lose that append.
1. Stop the judging host's verdict calls for ALL jobs (the repair replaces the shared file). Read `PanelAnswerStore.problems()`.
2. Funded network: the owner's GO for this exact repair first (section 5).
3. Back up the answer store with the market files (section 3); record the sha256 of each copy.
4. On the copy: check that the damaged line is no verdict's evidence - no `roa.verdict/1` / `roa.part-dispute-late-verdict/1`
   record of job X in the journal names a `panel_sha256` whose five answers are not all intact elsewhere in the store.
5. Write the repaired store as a NEW file: every line of the old one, in order, without the damaged line only (nothing
   else changed); move the old file aside (keep it) and put the new file at the store's path.
6. Verify: `problems()` is empty; `answer_of` reads every answer of every verdict in the journal; record both sha256.
7. Job X then gets its verdict with `resume_panel_verdict` (its five answers intact), or `give_panel_verdict` (no answer
   of this judging left, or the SAME panel result - same judging record - fills the missing ones). Some answers left from
   a panel result that is lost: the job falls to the timeout / hold rules; report it. If step 4 fails: stop and report to
   the owner; never edit a signed answer line.
