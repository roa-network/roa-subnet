# Validating guide (ROA v4 final)

> **Rule source.** The rules in force are the signed v4 finals published on roa.network
> (document set v4 final, approved by the Owner, 2026-12-16): document 20 (Validating
> Guide) and document 00 (Index and Canonical Numbers, CN-VA21). Where this page and the
> signed v4 text differ, the signed text governs. This page describes the code and the
> roles as they stand after v4.

This guide is for the Republic's validator team and for the owner who oversees the
validator seat. It describes what the code does today.

## 1. One validator sets the weights (Null consensus)

ROA runs under Null consensus. Under Null:

- **One** registered UID holds the only validator permit: the UID with the highest
  stake weight. Nobody else can set weights. A self-weight does not get round it, and
  neither does owning the subnet.
- Miners are paid by that one validator's raw weights. There is no second validator to
  average with.
- An empty row pays every registered UID the same.
- Up to 2,500 UIDs, once the owner has raised `max_allowed_uids`.

So the validator here is not one voice among many. It is the mechanism. That is why
everything it computes is published before it acts, and why the key it signs with can
do one thing only.

## 2. Who runs it and under what terms

- The validator **hotkey** belongs to the owner. It is the hotkey the owner's stake
  sits on, so that it holds the permit.
- **The seat belongs to the Republic and is run by the Republic.** The Republic's own
  servers send the rows for the owner hotkey. There is no outside validator operator
  (CN-VA21): no third party signs ROA's weights.
- Each server has its own **weights-only key**, holding a Weights-only proxy on the
  validator hotkey. A weights-only key can set weights and nothing else: it cannot move
  funds, change stake, or change the subnet. The Owner can remove a server's key in one
  transaction.
- The **18% seat take** on the dividends of the stake behind the seat is moved every
  week, by a published rule, into a separate ROA **Validator wallet**, used for one
  purpose only: ROA's infrastructure (the validator and standby servers, the chain node,
  the public API and the other items on the published list). Every amount received,
  every sale and every bill paid is in the monthly Validator Statement (CN-VA21).
- A **standby server** at a second provider re-sends the last good row if no row has
  been sent for 3 tempos, or if a mismatch is open and the validator server has not
  answered within one hour.

A warning for the owner. Never lock or stake the owner's alpha toward a hotkey that the
owner's coldkey does not own. Stake decides who holds the permit, and it can decide
more than that. The delegation here is a weights-only proxy on the owner's own hotkey,
not stake on somebody else's.

## 3. Keys: what is on the server and what never is

| Key | Where | Can do |
|---|---|---|
| Server weights-only key | A file on the validator server, readable by its user only, named with `--key-path` for one run | Set weights for the validator hotkey, and nothing else |
| Validator's record key ("desk") | The validator server | Sign verdicts, settlements and penalty decisions (records, not transactions) |
| Validator hotkey | **Not** on the validator server | Holds the permit |
| Owner's coldkey | **Never** on any server | Owns the subnet; sets the split; removes a server's key |
| Owner's oversight key | With the owner | Decides appeals; signs the monthly record |
| Treasury and escrow keys | With their signers | Move funds, by unsigned instructions this code prints |

The program refuses to sign weights with the validator hotkey itself on mainnet. It
refuses a key file that other users can read. No configuration file can hold a key: an
unknown name in the file is refused, and no name for a secret exists.

## 4. One command

```
scripts/start.sh demo
```

runs one month of the whole mechanism in memory. Run it first.

One epoch on a network:

```
scripts/start.sh validator --network test --inputs ./data/test/inputs --day 2026-11-20
```

This is a **dry run**: it reads the chain, computes the epoch, writes the evidence
file, and says what it would send. To really send:

```
scripts/start.sh validator --network test --inputs ./data/test/inputs --day 2026-11-20 \
    --live --key-path /path/to/weights-only-key
```

On mainnet (`--network finney`) a live write also needs `--i-understand-mainnet`, and
the chain's own genesis hash must be mainnet's.

Before the first run, fill in `config/networks/<network>.json`: `netuid`,
`validator_hotkey` (public address), `oversight_address` (public address) and, when
there is one, `treasury_uid`. The command says what is missing.

**The inputs folder** holds what the marketplace produced:

| File | Holds |
|---|---|
| `members.json` | the member list (`uid`, `hotkey`, `coldkey`, `key_type`, `operator_group`, `admitted_day`); see `docs/MEMBERS.md` and `config/schemas/roa-member-v1.schema.json` |
| `settled-jobs.json` | every settled job that may still count |
| `standing.json` | weight factors of members under a penalty (optional) |
| `emission.json` | `{"miner_row_usd_micro": ...}`: the dollar value of the epoch's miner emission (needed when there is open trade) |
| `funding-edges.json`, `rate-card.json`, `previous-evidence.json`, `version-key.json` | optional |

**What is not built yet.** The service that keeps the marketplace running day and
night and writes these files, the reader that watches deposits on chain, and the
scheduler that runs the epoch every day are not built. Today the epoch is one command
on files.

## 5. The epoch

In this order, every time:

1. **Read the chain.** Consensus mode, who holds the permit, who is registered.
2. **Refuse early.** If the subnet is not on Null, or our hotkey does not hold the
   sole permit, stop. Nothing is computed, nothing is sent. If another hotkey holds the
   permit, its stake has overtaken ours: tell the owner. Do not retry.
3. **Compute.** Settled jobs, what counts, scores, shares, the row.
4. **Publish the evidence file.** It is written before any weight is sent.
5. **Send the row** through the Weights proxy (live runs only).

The same inputs always give the same file, to the last byte.

## 6. Policing: the penalty ladder

The chain cannot slash a member for breaking a subnet rule. The validator can do three
things: cut a member's weight, forfeit a share of the member's bond in the escrow
ledger, and leave a member at zero, which makes the chain prune the seat.

| Step | Weight | For | Bond forfeited |
|---|---|---|---|
| 1 | 75% | 7 days | 0% |
| 2 | 50% | 14 days | 10% |
| 3 | 0% | 30 days | 50% |
| 4 | 0% | until re-admission | 100% |

- The marketplace reports incidents (no delivery, junk delivery, failed audit). The
  anti-self-dealing rules name suspects. The validator **decides**, and every decision
  is a signed record with the hash of its evidence.
- A minor offence enters at step 1, a major one at step 2, a severe one at step 3. Each
  earlier decision in the last 90 days moves the entry one step up.
- The weight cut starts at once. The bond is forfeited only after the 72-hour appeal
  window has closed without an appeal, or after an appeal was refused.
- **The validator does not decide appeals.** The owner's oversight key does.

## 7. How the validator seat is checked

The owner's watcher recomputes every epoch from the published evidence and compares
three things: what the validator published, what the evidence gives when recomputed,
and what is really on chain.

| Finding | Severity |
|---|---|
| The published row cannot be recomputed from the published evidence | major |
| The weights on chain are not the published row | major |
| 6 or more epochs without weights | major |
| A server key holds a proxy wider than Weights | major |
| A Validator wallet payment is more than 30 days late | major |
| 2 to 5 epochs without weights | notice |
| The evidence was published after the weights were set | notice |
| A Validator wallet payment is late | notice |

Any major finding produces an **unsigned** instruction for the owner to remove that
server's weights-only key. This program never signs it.

## 8. The split vector and the root baseline gate

The owner's target for the emission split is burn 0, recycle 0, owner 15%, validator
35%, miner 50%.

```
python -m roa.economy split --root-term <ROOT TERM> --alpha-issued <ALPHA ISSUED>
```

Two things the validator team and the owner must both understand:

1. **The gate.** The validator part must stay strictly above the root baseline. On a
   new subnet the baseline is near 41%, so 35% is refused. The command prints the
   closest vector that can be set today and how much alpha must be issued before the
   target clears the gate.
2. **Root is paid off the top of the validator part.** The subnet's own validator
   side receives only the validator part minus the baseline. Just after the target
   clears the gate, that is close to nothing. "Validator 35%" does not mean the
   validator side receives 35%.

3. **The validator part is dividends by stake.** It is shared by every UID that has
   stake, in proportion to stake. The seat is paid for the stake on the validator
   hotkey, not for running the server.

The vector can be changed once per 50,400 blocks (about 7 days); a subnet's first
change is never rate-limited. Setting it is the owner's call, signed by the owner's
coldkey: `btcli subnets emission show` prints the live baseline and the allowed ranges,
and `btcli subnets emission set` makes the change.

One point is still open: the Null consensus guide says half of a Null epoch's budget
goes to validator dividends and half to miners. Whether a 35% / 50% vector really pays
35 to 50 under Null must be measured on testnet (see `docs/INCENTIVE-V3.md`, section 12).

## 9. The monthly signed record

One document per month pins everything by hash (see `docs/INCENTIVE-V3.md`, section
10). The owner signs it with the record key. The validator team co-signs the same text:
the owner's signature says "this is the record"; the validator team's says "this is
what we ran".

Anyone checks it offline:

```
python -m roa.economy record-verify --bundle monthly-record-bundle.json \
    --owner <OWNER RECORD ADDRESS> --operator <VALIDATOR RECORD ADDRESS>
```

## 10. Stop procedures

| Situation | What to do |
|---|---|
| The permit is held by another hotkey | Stop sending. Tell the owner. Do not retry |
| A wrong row was sent | Publish the finding. Send the corrected row in the next epoch. The owner decides about the server key |
| A server key may be exposed | The owner removes that key (one transaction), then issues a new one to a new key |
| A price source fails | Settlements and bond forfeitures in that asset wait. Holdings are untouched |
| The judges' caps are reached | Items wait in the queue. No mark is invented |
| The validator team changes | The owner removes the server keys. The evidence files and the ledger stay public |
