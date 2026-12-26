# ROA v3 incentive mechanism, as built

> **Rule source.** The rules in force are the signed v4 finals published on roa.network
> (document set v4 final, approved by the Owner, 2026-12-16): document 09 (Incentive
> Mechanism Specification) and document 00 (Index and Canonical Numbers). Where this
> page and the signed v4 text differ, the signed text governs. This page describes what
> the code in this repository does; the signed text is the rule.

> **v3.1 alignment (2026-11-13, seat "v3.1 code align to docs").** The code now follows document 09
> (v3.1) and document 00. Where this page still describes the v3 pool model (floor/supply/demand
> pools 10/55/35, a member cap of 5% or 5 equal shares, a 30-day fade, the emission tax withheld
> from the whole row, a sampled half of items at 80% of the judge cap, the newcomer rules), the
> code no longer does that. What it does now: **lanes** (economy/contribution.py) - Lane A (open
> market: DC = kD x I x n x [q > 0], SP = kS x I x n x q; (kD, kS) = (0.25, 0.45) on Rail E,
> (0.10, 0.70) on Rail G; budget at most M x (1 - b - 1%)), Lane B (seeded: SP = r x q; budget
> b x M, b = 40% months 1-3 then -5 points a month to 10%), the Entrant lane (10% of Lane B,
> tasks <= USD 5, USD 10 a day per cluster), the alive floor (1 unit of 320,000 per active UID with
> a full role bond, <= 1% of M), Operator caps (Lane A 15%, waived below 20 Operators; Lane B
> max(5%, 1.5/n)), probation USD 50 a day, q = min(1, (m - 50)/40), te = 10% of the PAID credit,
> everything else burned; a job is credited once, when its 72-hour hold ends. Admission is the
> **Entrant** (economy/admission.py); judge panels follow the job's size (judges/panel.py); the
> escrow contract follows doc 17 s4.3 (contracts/escrow).

This paper describes what the code in this repository does. It is not a promise of any
return. Numbers marked "launch proposal" are proposals for the owner to confirm; they
live in one file (`roa/economy/params.py`) and are published with their hash.

Labels used below
- **[V-SDK]** read in the installed chain SDK (bittensor 11.3.2) on 2026-11-13.
- **[V-DOC]** read in the chain's public documentation on 2026-11-13: the Null consensus
  guide (https://www.bittensor.com/llms.mdx/docs/guides/null-consensus/content.md) and the
  emission weights page (https://www.bittensor.com/llms.mdx/docs/concepts/emission-weights/content.md).
- **[A]** an assumption that still has to be checked on a local chain or on testnet.

Try it first: `scripts/start.sh demo` runs one month of everything below in memory.

## 1. What the chain enforces and what this code enforces

ROA runs under **Null consensus**. That choice gives the subnet up to 2,500 members,
and it moves almost every rule off the chain.

| Rule | Who enforces it |
|---|---|
| One validator sets the weights: the registered UID with the highest stake weight [V-SDK][V-DOC] | The chain |
| Miners are paid by that validator's raw weights; an empty row pays every UID the same [V-DOC] | The chain |
| Up to 2,500 UIDs (after the owner raises `max_allowed_uids`) [V-SDK][V-DOC] | The chain |
| The emission split `[burn, recycle, owner, validator, miner]` and its limits [V-SDK] | The chain |
| A newcomer replaces the non-immune UID with the lowest emission [V-DOC] | The chain |
| Who earns how much inside the miner row | **This code** (the validator runs it) |
| The compulsory tax | **This code** |
| Penalties ("slashing") | **This code** |
| The Treasury's books | **This code** |
| Whether the validator did what it published | **Anyone**, with the evidence file |

Said plainly: **the chain does not check the validator under Null consensus.** There is
no second validator to disagree with it. What replaces that check here is publication:
every epoch's inputs and outputs are in one file, published before the weights are set,
and anyone can recompute the row from the file (`python -m roa.economy verify`).

The chain cannot slash a member's stake for breaking a subnet rule, and it holds no
treasury for a subnet. "Slashing" here means: a cut of weight, the loss of a bond held
in the escrow ledger, and in the end a weight of zero, which makes the chain prune the
seat. Nothing more is possible on-chain.

## 2. Members, slots and the floor

- A **member** is a registered UID whose hotkey has signed the membership record.
- Up to 2,500 members (launch proposal: the chain's maximum under Null).
- Every member in good standing receives an equal **floor** share. The reason is the
  chain's pruning rule: a UID with zero emission is the first to be replaced, so a
  member who had no job this month must not sit at zero.
- A registered UID that is not a member, or that is excluded, has weight zero.

## 3. The job marketplace and escrow

Demand is posted as a **job** with its whole budget locked in escrow. Suppliers bid.
The demand creator awards. The supplier delivers. The delivery is checked. The job is
settled out of its lock, with the job tax withheld.

Every step is a signed record (`ROA-JOB/1`, `ROA-BID/1`, `ROA-AWARD/1`,
`ROA-DELIVERY/1`, `ROA-ACCEPT/1`, `ROA-DISPUTE/1`, `ROA-VERDICT/1`, `ROA-SETTLE/1`).
A signature made for one purpose never passes as another.

**Three classes of demand**

| Class | Who posts | Paid from | Job tax | Counts as |
|---|---|---|---|---|
| seed | The Treasury's job desk (the owner seeds jobs) | The Treasury's seed budget | none | trusted demand |
| vetted | A buyer on the published list of vetted buyers | The buyer's escrow balance | yes | trusted demand |
| open | Any member, or any outside payer with money in escrow | The payer's escrow balance | yes | open demand |

- A seeded job is **awarded by a fixed rule**, not by choice: the lowest ask wins, and a
  public random value breaks ties. The owner cannot pick a favourite. One member can
  hold at most 3 seeded jobs at a time (launch proposal).
- **Internal or external demand is computed, not claimed.** A job posted by a member or
  by the job desk is internal. A job posted by anyone else is external. An outside payer
  may name one member as its referrer; that member is the demand creator of record.
- Related parties cannot trade: the same hotkey, the same coldkey, or the same declared
  operator group is refused at the bid.

**Three ways to check a delivery** (the job says which)

| Check | How |
|---|---|
| program | A published program gives pass or fail |
| judges | Model judges give a quality mark (section 9) |
| buyer | The buyer accepts. Silence for 72 hours is acceptance. A part acceptance or a dispute by either side goes to the judges |

A mark below the **quality gate** (60%, launch proposal) refuses the delivery: the
buyer is refunded, and the supplier is reported to policing.

**The escrow ledger** (`roa/economy/escrow.py`)

- Holds several assets at once: TAO, subnet alphas, other listed assets. Every amount
  is a whole number of the asset's smallest unit.
- **Shows US dollars only as a display.** Each entry stores the dated quote it was
  valued at. Holdings are re-valued at today's quote when a statement is made.
- No quote, no settlement: a job cannot be settled, taxed or slashed in an asset that
  has no trustworthy price at that moment. The holding itself is untouched.
- Entries are chained by hash. Changing an old entry changes every hash after it.
- **The code never moves a coin.** A deposit is entered after the transfer is seen on
  chain. A withdrawal is a request, then an unsigned instruction, then an entry after
  the signed transfer is seen on chain.

**A legal point, said plainly.** An escrow means somebody holds other people's money
between deposit and payout. That is custody. Whether the Entity may hold it, and under
which licence, is a question for the written review findings (question LQ-9; no lawyer is
engaged) before any real deposit is accepted. Until then the ledger is for the local chain and for testnet.

## 4. Proof of contribution and proof of work

Two ways to earn, beside the floor:

- **Proof of work** (suppliers). For each settled job: the counted value of the job in
  US dollars, times its quality mark.
- **Proof of contribution** (demand creators). For each settled job: the counted value
  of the job in US dollars. Seeded jobs give nobody demand credit, because the money is
  the Treasury's own.

A settled job counts for 30 days and fades in a straight line: in full on the day it
settles, half after 15 days, nothing after 30.

**How the miner row is shared** (launch proposal)

| Step | Share |
|---|---|
| 1. Emission tax to the Treasury UID (section 6) | 10% of the row |
| 2. Of the rest: floor pool, equal among members in good standing | 10% |
| 2. Of the rest: supply pool, by proof of work | 55% |
| 2. Of the rest: demand pool, by proof of contribution | 35% |

Then, in this order:

3. **The tax-backed ceiling (R7).** What a member earns from *open* trade is capped at
   1.0 times the tax that trade paid. What the ceiling takes off one member is shared
   out again among the others in the same pool.
4. **Penalty.** A member under a penalty keeps only the ladder's factor of its share.
5. **Member cap.** No member holds more than 5% of the row, or 5 equal shares,
   whichever is larger (so that a small first cohort is not capped to nothing).
6. **Unplaced emission** - what nobody earned - goes to the Treasury UID (published),
   or equally to the members, as the parameter file says.

All of this is computed with exact fractions of whole numbers. Two people who run it
on the same records get the same shares to the last digit.

## 5. Anti-self-dealing

Self-dealing is the first attack on a marketplace that pays for trade: one party buys
from itself to collect the reward on both sides. Seven rules decide how much of each
settled job **counts**. They never change what was paid.

| Rule | What it does |
|---|---|
| R1 related parties | Same hotkey, same coldkey or same declared operator group: the job counts for nobody |
| R2 funding trail | One side funded the other side's wallet: the job counts for nobody |
| R3 quality gate | A delivery marked below the gate counts for nobody |
| R4 rate ceiling | A job counts up to 3 times its kind's published rate |
| R5 rings | A buys from B and B buys from A, or A to B to C to A: the volume that goes round is netted out |
| R6 one counterparty | Open trade with one counterparty counts up to 25% of the member's whole counted value. A member needs four unrelated counterparties before all of its open trade counts |
| R7 tax-backed ceiling | Open trade can never earn more emission than the tax it paid (times 1.0) |

R5 and R6 do not apply to seeded and vetted demand: there the payer is known not to be
the supplier.

**Why R7 exists.** Rules R1 to R6 detect. They can be beaten by a party with separate
keys, separate funding and patience. R7 does not detect anything: it makes the attack
pointless. A party that trades with itself pays the job tax to the Treasury and can
earn back, at most, that tax. In the demo, two keys trade USD 20,000 with each other,
pay USD 1,000 in tax, and earn about USD 61 of emission on the day - never more than
USD 1,000 over the whole window.

**What R7 costs honest members.** Honest open trade is under the same ceiling: it earns
back its tax at most. The emission that makes mining worth doing therefore comes from
**trusted demand**: seeded jobs and vetted buyers. This is a deliberate trade:
self-dealing cannot profit, and in exchange the size of the trusted demand decides how
much of the miner row reaches members.

**What these rules cannot see.** Two parties with separate keys and no ring between
them who agree in private, inside the vetted class. A vetted buyer who colludes with a
supplier is paid without a ceiling. The defence there is who is vetted, by what
published rule, and the random audits of buyer-accepted jobs by the judges. That list
is the Entity's responsibility; it is published with every monthly record.

**R2 needs data this build does not collect.** The funding edges come from a chain
reader that is not built yet. Until it is, R2 is a rule without eyes.

**R7 needs a price.** It compares emission with tax in US dollars, so it needs the
dollar value of the epoch's miner emission. The computation refuses to guess when that
figure is missing.

## 6. Tax and Treasury

Two taxes, both taken **before** the taxed party is paid:

| Tax | Rate (launch proposal) | How it is collected |
|---|---|---|
| Job tax | 5% of every settled job | Withheld from the job's escrow lock at settlement. Seeded jobs are not taxed |
| Emission tax | 10% of the miner row | Withheld at source: the validator's weights give it to the Treasury UID |

- The emission tax needs a **Treasury UID whose coldkey is not the subnet owner's
  coldkey**. Miner emission paid to the owner's own coldkey is burned by the chain
  [V-DOC]. Without a Treasury UID the emission tax is zero, and the evidence says so.
- The Treasury keeps two things: the subnet's own alpha (the owner's share of emission
  and the emission tax) and TAO (taxes and fees). Anything else is queued for
  conversion to TAO. The queue is a list of **unsigned** instructions; the people who
  hold the Treasury keys sign.
- The Treasury's statement shows income by source, spending by category, swaps with the
  value lost in them, and holdings - in US dollars, with the quote behind each figure.

## 7. Penalty ladder

| Step | Weight | For | Bond forfeited |
|---|---|---|---|
| 1 | 75% | 7 days | 0% |
| 2 | 50% | 14 days | 10% |
| 3 | 0% | 30 days | 50% |
| 4 | 0% | until re-admission | 100% |

- A minor offence (no delivery, junk delivery, failed audit, liveness) enters at step 1.
  A major one (self-dealing, ring trading, steering a judge) enters at step 2. A severe
  one (forged evidence) enters at step 3.
- Each earlier decision against the same member in the last 90 days moves the entry
  one step up.
- Every decision is a signed record with the hash of its evidence.
- **Appeal.** A member may appeal within 72 hours. The appeal is decided by the owner's
  oversight key, not by the validator who made the decision. The weight cut starts at
  once and can be undone; the bond is touched only after the appeal window has closed
  without an appeal, or after an appeal was refused.
- The bond is a deposit in the escrow ledger (USD 25, launch proposal). A forfeited
  share goes to the Treasury, with the decision's hash in the entry.

## 8. The weight vector

- One row of raw u16 weights [V-SDK: `raw_u16` is accepted on Null subnets only]. The
  largest share gets 65,535 units; every other share is scaled to it.
- A member whose share is above zero never gets fewer than one unit.
- The Treasury UID is in the row with its share (emission tax plus unplaced emission).
- Before anything is signed, the sender checks: the subnet runs Null; **our** validator
  hotkey holds the sole permit; the row fits the chain's limits. If another hotkey
  holds the permit, nothing is sent: its stake has overtaken ours, and that is an alarm
  for the owner.
- The row is signed by the operator's **Weights proxy**, never by a key that can move
  funds. On mainnet nothing else is accepted.

## 9. Judges

- Nine families: Claude, OpenAI, Gemini, z.ai, DeepSeek, MiniMax, Kimi, Qwen, and the
  local GLM-5.3-Flash. Tier S or tier A is drawn per seat.
- Which family judges is drawn from a public random value. Neither the validator nor
  the supplier can choose the judge.
- **Single route** (jobs up to USD 20; audits): one drawn outside judge, and the local
  model as a free second opinion. If the two disagree by more than 20 points, or the
  outside judge is silent, three judges decide.
- **Panel route** (jobs above USD 20; seeded jobs; disputes): three judges from three
  families; the median counts. A dispute uses tier S on every seat.
- **Spend caps.** One cap per family per month - one per API key (`roa/judges/config/caps.json`,
  a proposal that adds up to USD 300). A family at its cap is left out of the draw. The
  service's own caps per call, per item, per day and per month still apply.
- Anything that is not public data is read by the local model only.
- No mark is ever invented. When nobody can answer inside the caps, the item waits.

## 10. The monthly signed record

One document per month, signed by the owner's record key and co-signed by the operator,
pins by hash: the parameters and the split in force, every epoch's evidence and row,
the head of the escrow ledger, the Treasury's statement, the penalty decisions, the
judges' spend, the owner's review of the operator and the operator's repayment, and
the record of the month before.

This replaces the daily on-chain anchor of the earlier design. Between two month-ends
nothing on chain pins the daily files; each daily file names the one before it, and
the month's record names them all. The record's hash may be written to the chain once a
month; the instruction for that is produced unsigned.

## 11. Parameters (launch proposal)

`python -m roa.economy params` prints the file and its hash.

| Parameter | Value |
|---|---|
| Members (UIDs) | up to 2,500 |
| Emission tax | 10% of the miner row |
| Floor / supply / demand pools | 10% / 55% / 35% of the rest |
| Member cap | 5% of the row, or 5 equal shares |
| Unplaced emission | to the Treasury UID |
| Window | 30 days, straight-line fade |
| Job tax | 5% |
| Quality gate | 60% |
| Smallest / largest job | USD 1 / USD 100,000 |
| Silence is acceptance after | 72 hours |
| Seeded jobs held by one member | 3 |
| Tax-backed ceiling for open trade | 1.0 times the tax paid |
| One counterparty | 25% of counted value |
| Rings netted | length 2 and 3 |
| Rate ceiling | 3 times the kind's rate |
| Member bond | USD 25 |
| Penalty lookback / appeal window | 90 days / 72 hours |
| Emission split target | burn 0, recycle 0, owner 15%, validator 35%, miner 50% |
| Margin above the root baseline | 0.50 points |
| Single-judge limit / audit sample | USD 20 / 10% |
| Operator repayment due | day 10 of the following month |

## 12. The emission split and what "validator 35%" means

The owner's target is `[0, 0, 0.15, 0.35, 0.50]`. Two chain facts decide when it can be
set and what it pays [V-SDK, `emission_weights.py`]:

1. **The gate.** The validator part must stay strictly above the *root baseline*
   `r = V0 * x / (x + A)`, where V0 is about 41%, x is root TAO times the global TAO
   weight, and A is the alpha the subnet has issued. A new subnet has little alpha, so
   r starts near 41% and falls. A vector with the validator part at or below r is
   refused. The target cannot be set on day one.
2. **Root is paid off the top.** Root validators receive r out of the validator part,
   every block. The subnet's own validator side receives only what is left: the
   validator part minus r. With 35% and a baseline just under 35%, the subnet's own
   validator side is paid almost nothing.

3. **The validator part is dividends by stake.** It is paid to every UID that has
   stake, in proportion to stake - not to the operator alone [V-DOC].

`python -m roa.economy split --root-term X --alpha-issued A` computes, for the day:
whether the target can be set, the closest vector that can, and what the subnet's own
validator side would really be paid. It only computes; the owner signs.

**An open chain point [A].** The Null consensus guide says that inside a Null epoch,
with positive stake, *half* of the epoch budget goes to validator dividends and the
miner budget receives the other half. The emission weights page says the validator
and miner parts follow the five-part vector. How the two sentences combine - whether
a 35% / 50% vector really pays validators and miners 35 to 50 under Null - was not
measured in this build. It must be measured on testnet before the target is relied on.

## 13. What is not solved

- The validator is one party. Publication lets anyone see a wrong row; it does not stop
  one from being set. The remedy is the owner removing the operator's proxy.
- The escrow is custody (section 3).
- Vetted demand is trusted without a ceiling (section 5).
- The funding-trail rule has no data source yet (section 5).
- The dollar value of the miner emission is an input from a price source; a wrong
  price loosens or tightens the tax-backed ceiling.


## 14. v3.1: registration by proof of work, burn before validation, anti-flood rules

Owner decisions of 2026-11-13. Code: economy/validation_start.py, economy/admission.py,
miner/register_pow.py, economy/mission.py.

**Registration by proof of work (no TAO).** Miners may register with
`btcli subnets register --pow` (one command: `scripts/start.sh register-pow`; see
docs/REGISTER-POW.md). The subnet owner turns it on with the hyperparameter
`network_pow_registration_allowed`. The validator treats a UID registered by proof of
work and a UID registered by burning TAO **the same**: no input to scoring, pay, draws,
limits or penalties carries the route; only the weekly admission report counts it.

**100% of the miner emission is burned until validation starts.** The emission vector
cannot do this (the chain keeps the miner slot at 0.33 or more), so the weight row does:
until the day of a signed validation-start record (two different keys), the row is one
entry - the burn UID. An empty row is never set (the chain would pay every registered
UID equally). Launch order [A]: register the burn UID, set the burn row and read it back,
only then enable proof-of-work registration.

**Owner emission is never sold for personal gain or income.** It lands in the mission
account only and leaves only to the seed budget (seeded tasks paid in alpha), as a spend on
a listed mission purpose, as a burn, or as a mission conversion. A conversion (sale/swap) is
allowed only for the subnet's vision, mission and mechanism: it must carry a purpose code from
the published list (mission:infrastructure, judges, verifiers, seeding, pr, treasury), stay
within the owner side of the one shared monthly sales cap (a pool-impact limit for all of
the subnet's own sales: Welfare conversions have the first claim and the owner side uses
only what they leave; no fixed split; set in config, 0 = none; the Welfare-first remainder
is not computed in code yet), and is recorded in
the public mission ledger and the monthly record. Nothing, in alpha or proceeds, is ever paid
to the owner or anyone linked to the owner.

**Anti-flood rules (same for every UID):**

| Rule | What it says |
|---|---|
| AF1 | Registration earns nothing: before validation the row is burned; after, pay follows judged work. |
| AF2 | The floor pool goes only to members with a full posted bond AND an accepted job in the last 7 days (the validator reads bonds.json; mainnet refuses an earned epoch without it). |
| AF3 | Newcomers (under 3 accepted jobs or 14 days) hold 1 award at a time, no job above USD 25. |
| AF4 | No full bond: seeded tasks only; half of each seeded payout is kept toward the bond until it is full. |
| AF5 | 20 bids and 10 postings a day per member. |
| AF6 | Seeded draws: one place per coldkey cluster. |
| AF7 | Seeded draws need a known-answer qualification passed in the last 30 days. |
| AF8 | Chain levers, published: PoW minimum difficulty, the shared bump and half-life, per-block limit, immunity, the owner's immune UIDs. Zero-earning UIDs are pruned first. |
| AF9 | A weekly admission report counts registrations by route and idle newcomers. A flood is answered by one published change to the chain levers, never by a rule aimed at one route or one UID. |

[A] AF3-AF7 are decision functions in economy/admission.py; they are enforced where the
marketplace service applies them (not yet built). AF2 is enforced in the epoch pipeline.
