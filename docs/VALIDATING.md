# Validating guide (ROA v3)

This guide is for the person who operates the ROA validator, and for the owner who
oversees that person. It describes what the code does today.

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
- The **operator** is an independent, trusted third party: a different person from the
  owner. The operator runs the server and the software.
- The operator signs weights through a **Weights proxy** on the validator hotkey. A
  Weights proxy can set weights and nothing else: it cannot move funds, change stake,
  or change the subnet.
- The operator repays the owner's infrastructure costs each month, by day 10 of the
  following month.
- The owner oversees the operator (section 7) and can end the arrangement with one
  transaction: removing the proxy.

A warning for the owner. Never lock or stake the owner's alpha toward a hotkey that the
owner's coldkey does not own. Stake decides who holds the permit, and it can decide
more than that. The delegation here is a proxy on the owner's own hotkey, not stake on
somebody else's.

## 3. Keys: what is on the server and what never is

| Key | Where | Can do |
|---|---|---|
| Operator's proxy key | A file on the validator server, readable by its user only, named with `--key-path` for one run. Under the service unit, only the live drop-in (after the owner's GO) has systemd hand it to the program through the unit's own credential folder (`LoadCredential=`, `docs/DEPLOY.md` section 5); the shipped preview unit asks for no key | Set weights for the validator hotkey |
| Validator's record key ("desk") | The validator server | Sign verdicts, settlements and penalty decisions (records, not transactions) |
| Validator hotkey | **Not** on the validator server | Holds the permit |
| Owner's coldkey | **Never** on any server | Owns the subnet; sets the split; removes the proxy |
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
scripts/start.sh validator --network test --inputs ./data/test-615/inputs --day 2026-11-20
```

`--network test` reads `config/networks/test-615.json` (the ROA subnet on the testnet,
netuid 615). The script runs `python -m roa.economy validator`; `--inputs` and `--day` are
its options. `python -m roa.validator` is a different program: the older weight sender of
the earlier design. It reads a publish folder (`--publish-dir`) and takes no `--inputs`.
Run a command with `--help` before you rely on it.

This is a **dry run**: it reads the chain, computes the epoch, writes the evidence
file, and says what it would send. To really send:

```
scripts/start.sh validator --network test --inputs ./data/test-615/inputs --day 2026-11-20 \
    --live --key-path /path/to/operator-proxy-key
```

On mainnet (`--network finney`) a live write also needs `--i-understand-mainnet`, and
the chain's own genesis hash must be mainnet's.

Before the first run, fill in `config/networks/<network>.json`: `netuid`,
`validator_hotkey` (public address), `oversight_address` (public address) and, when
there is one, `treasury_uid`. The command says what is missing.

**The inputs folder** holds what the marketplace produced:

| File | Holds |
|---|---|
| `members.json` | the member list: one object per member with exactly `uid`, `hotkey`, `coldkey`, `key_type`, `operator_group`, `admitted_day` (section 4a) |
| `settled-jobs.json` | every settled job that may still count |
| `standing.json` | weight factors of members under a penalty (optional) |
| `emission.json` | `{"miner_row_usd_micro": ...}`: the dollar value of the epoch's miner emission (needed when there is open trade) |
| `funding-edges.json`, `rate-card.json`, `previous-evidence.json`, `version-key.json` | optional |

### 4a. The member list and the membership record (ROA-MEMBER/1)

`members.json` is a JSON list, one object per member, ordered by UID:

```
[
  {"uid": 12, "hotkey": "<hotkey address>", "coldkey": "<coldkey address>",
   "key_type": "sr25519", "operator_group": "", "admitted_day": "2026-12-01"}
]
```

Every object holds exactly these six names; any other name, or a missing one, is refused.
`operator_group` is the label the member declared (empty when none); members with the same
label are one party for the self-dealing rules. `admitted_day` is the validator's own fact:
the day it admitted the member.

A member states its membership in a **membership record**, signed by its hotkey under the
domain `ROA-MEMBER/1` (schema `roa.member-record/1`, `roa/economy/membership.py`). Signing a
record does NOT admit a UID: admission is the validator's decision, and today
`members.json` is prepared by the validator by hand. What exists is the format and a helper
that checks a signed record by hand: there is no intake that receives records, no store that
keeps them and no step that adds a member by itself (not built). A record (valid JSON; the
addresses are placeholders to replace):

```
{"schema": "roa.member-record/1", "netuid": 615, "uid": 12,
 "hotkey": "<hotkey address>", "coldkey": "<coldkey address>", "key_type": "sr25519",
 "operator_group": "",
 "declarations": {"model_family": "an open-weights model, run on my own machine",
                  "model_family_common": null, "linked_uids": [], "relationships": []},
 "signed_day": "2026-11-30"}
```

The helper accepts a record only when: it has this form; it is signed under
`ROA-MEMBER/1` by the record's own hotkey, with the key type the record names; it is for
this netuid; and the chain shows that hotkey on that UID. `membership.member_from_record`
then gives the member's row of `members.json`, and only when the validator also gives the
chain's coldkey of that UID and it is the record's coldkey: a row never carries a coldkey
nobody checked. The declarations (Constitution, article 3.4) are not columns of
`members.json`; they stay in the signed record (where the validator keeps those records is
not decided yet):

| Declaration | Form |
|---|---|
| `model_family` | free text, one line, 1 to 64 characters: the model family the agent runs on |
| `model_family_common` | `null`, or one name of the common list: the family names of the judge schedule (`roa/judges/config/families.json`) |
| `linked_uids` | every other UID this member is linked to, ascending, each once, never its own |
| `relationships` | one line (at most 200 characters) per relationship with a payer, a Demand Creator, a Supplier or a vendor |

How declared links and relationships feed the operator clusters of the Constitution
(article 3.3) is a rule of the mechanism, not of this format; today the self-dealing rules
use `operator_group`, the same coldkey and the funding trail.

**What is not built yet.** The service that keeps the marketplace running day and
night and writes these files, the reader that watches deposits on chain, and the
scheduler that runs the epoch every day are not built. Today the epoch is one command
on files. See BUILD-NOTES.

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

## 7. How the operator itself is checked

The owner's watcher recomputes every epoch from the published evidence and compares
three things: what the operator published, what the evidence gives when recomputed,
and what is really on chain.

| Finding | Severity |
|---|---|
| The published row cannot be recomputed from the published evidence | major |
| The weights on chain are not the published row | major |
| 6 or more epochs without weights | major |
| The operator holds a proxy wider than Weights | major |
| The infrastructure repayment is more than 30 days late | major |
| 2 to 5 epochs without weights | notice |
| The evidence was published after the weights were set | notice |
| The infrastructure repayment is late | notice |

Any major finding produces an **unsigned** instruction for the owner to remove the
operator's proxy. This program never signs it.

## 8. The split vector and the root baseline gate

The owner's target for the emission split is burn 0, recycle 0, owner 15%, validator
35%, miner 50%.

```
python -m roa.economy split --root-term <ROOT TERM> --alpha-issued <ALPHA ISSUED>
```

Two things the operator and the owner must both understand:

1. **The gate.** The validator part must stay strictly above the root baseline. On a
   new subnet the baseline is near 41%, so 35% is refused. The command prints the
   closest vector that can be set today and how much alpha must be issued before the
   target clears the gate.
2. **Root is paid off the top of the validator part.** The subnet's own validator
   side - the operator's side - receives only the validator part minus the baseline.
   Just after the target clears the gate, that is close to nothing. "Validator 35%"
   does not mean the operator's side receives 35%.

3. **The validator part is dividends by stake.** It is shared by every UID that has
   stake, in proportion to stake. The operator's side is paid for the stake on the
   validator hotkey, not for running the server.

The vector can be changed once per 50,400 blocks (about 7 days); a subnet's first
change is never rate-limited. Setting it is the owner's call, signed by the owner's
coldkey: `btcli subnets emission show` prints the live baseline and the allowed ranges,
and `btcli subnets emission set` makes the change.

One point is still open: the Null consensus guide says half of a Null epoch's budget
goes to validator dividends and half to miners. Whether a 35% / 50% vector really pays
35 to 50 under Null must be measured on testnet (see `docs/INCENTIVE-V3.md`, section 12).

## 9. The monthly signed record

One document per month pins everything by hash (see `docs/INCENTIVE-V3.md`, section
10). The owner signs it with the record key. The operator co-signs the same text: the
owner's signature says "this is the record"; the operator's says "this is what I ran".

Anyone checks it offline:

```
python -m roa.economy record-verify --bundle monthly-record-bundle.json \
    --owner <OWNER RECORD ADDRESS> --operator <OPERATOR ADDRESS>
```

## 10. Stop procedures

| Situation | What to do |
|---|---|
| The permit is held by another hotkey | Stop sending. Tell the owner. Do not retry |
| A wrong row was sent | Publish the finding. Send the corrected row in the next epoch. The owner decides about the proxy |
| The operator's key may be exposed | The owner removes the proxy (one transaction), then issues a new one to a new key |
| A price source fails | Settlements and bond forfeitures in that asset wait. Holdings are untouched |
| The judges' caps are reached | Items wait in the queue. No mark is invented |
| The operator leaves | The owner removes the proxy. The evidence files and the ledger stay public |
