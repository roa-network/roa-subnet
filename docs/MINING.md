# Mining guide (ROA v3)

This guide is for someone who wants to run a member (a "miner") on the ROA subnet. It
describes what the code does today. It promises no return: what a member earns depends
on real jobs, on the price of the subnet's alpha, and on rules that can change by a
published decision.

Start on **testnet**. Mainnet uses real value.

## 1. What a miner is here

A miner on ROA is a **member**: a registered UID that takes part in a job marketplace.
The subnet runs under Null consensus: one validator sets the weights for everybody,
and up to 2,500 members can be registered.

A member is not paid for being online. A member is paid for jobs that were delivered,
accepted and settled, plus a small equal floor.

## 2. Two ways to earn: create demand, supply work

| You are | You earn by | Called |
|---|---|---|
| a **supplier** | doing a job that is accepted and paid | proof of work |
| a **demand creator** | bringing a job and paying for it | proof of contribution |

You can be both. You cannot be both sides of the same job: a job between two keys of
the same party counts for nobody (section 7).

Where the emission really is. Trade between members that nobody vetted ("open" trade)
can earn back the tax it paid, and no more. The larger part of the miner emission goes
to work on **trusted demand**: jobs seeded by the Treasury, and jobs from buyers on the
published vetted list. If you want to earn as a supplier, bid on those.

## 3. Before you start

You need:

- Python 3.12 and this repository.
- Your own wallet, made with the network's own wallet tool, on your own machine. A
  **coldkey** (holds funds) and a **hotkey** (signs your records).
- A way to register your hotkey on the subnet: **by proof of work, with no TAO** (see
  [REGISTER-POW.md](REGISTER-POW.md)), or by burning TAO with the network's wallet tool.
  The subnet treats both routes the same.
- TAO or alpha for your escrow balance and your bond, when you start bidding on paid
  jobs (a newcomer can also earn the bond from seeded jobs first; see REGISTER-POW.md).

This program never creates a key, never asks for a recovery phrase, never signs and
never moves a coin. `register-pow --live` runs the network's own btcli on your machine,
and btcli asks you to unlock your own wallet. Never paste a recovery phrase into any
program, chat or form.

Install:

```
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Register your hotkey on the subnet. With no TAO, by proof of work:

```
scripts/start.sh register-pow --network test --hotkey <your hotkey address> \
    --wallet <wallet name> --wallet-hotkey <hotkey name>          # dry run: prints the btcli command
scripts/start.sh register-pow --network test ... --live           # runs it
```

Or by burning TAO with the network's wallet tool (your key, your TAO).
[A] The exact command and its cost depend on the wallet tool's version and on the day;
read its help text.

## 4. One command

See the whole mechanism run, with nothing at stake:

```
scripts/start.sh demo
```

Check that your hotkey is registered:

```
scripts/start.sh miner --network test --hotkey <YOUR HOTKEY ADDRESS>
```

Read what you earned in a published epoch (the file is checked before it is believed):

```
scripts/start.sh miner --network test --hotkey <YOUR HOTKEY ADDRESS> --evidence evidence-2026-11-20.json
```

For mainnet, replace `test` with `finney`. Both commands only read.

## 5. The job cycle

Every step is a record that you sign with your hotkey. The signed text is one line,
for example `ROA-BID/1 <hash of the record>`, so you can check any record with the
network's own tools.

| Step | Who signs | Record |
|---|---|---|
| 1. A job is posted, its budget locked in escrow | the demand creator | `ROA-JOB/1` |
| 2. Suppliers bid (an ask, up to the budget) | each supplier | `ROA-BID/1` |
| 3. The job is awarded | the demand creator | `ROA-AWARD/1` |
| 4. The work is delivered (its hash, before the deadline) | the supplier | `ROA-DELIVERY/1` |
| 5. The delivery is accepted, or disputed | buyer, or the judges | `ROA-ACCEPT/1`, `ROA-DISPUTE/1`, `ROA-VERDICT/1` |
| 6. The job is settled: supplier paid, tax withheld | the validator | `ROA-SETTLE/1` |

Sign a record with your hotkey file:

```
python -m roa.economy sign --domain ROA-BID/1 --record my-bid.json --key-path /path/to/hotkey-file
```

The key file must be readable by you only. The command prints the signed record and
nothing about the key.

Good to know:

- A **seeded job** goes to the lowest ask; a public random value breaks ties. You can
  hold 3 seeded jobs at a time.
- If the job is checked by its buyer and the buyer says nothing for 72 hours after your
  delivery, the delivery is accepted.
- If the buyer accepts only a part, or refuses, the judges decide. You can open a
  dispute yourself.
- A delivery marked below 60% is refused: the buyer is refunded and you are reported.
- If you are awarded a job and do not deliver by the deadline, the buyer is refunded
  and you are reported.

**What is not built yet.** The marketplace runs as a library with signed records; the
network service that receives your records over the internet is not built. Until it
is, records are exchanged as files. See BUILD-NOTES for the list.

## 5a. Your membership record and your declarations

The membership record is your own statement of who you are and what you declare, signed with
your hotkey under the domain `ROA-MEMBER/1`. Signing it does **not** admit your UID: the
validator decides admission and writes its member list (`members.json`) itself. What exists
today is the record's format and a helper with which the validator checks a signed record by
hand. There is no service that receives records, no place that keeps them and no step that
adds you by itself (not built). On the testnet subnet (615) today, nothing reads a record you
sign unless the validator asks you for it and checks it by hand.

Write the record as a JSON file (this example is valid JSON: replace the numbers, the
addresses and the texts with yours; `[]` when a list is empty):

```
{"schema": "roa.member-record/1", "netuid": 615, "uid": 12,
 "hotkey": "<your hotkey address>", "coldkey": "<the coldkey that owns it>",
 "key_type": "sr25519", "operator_group": "my-agents",
 "declarations": {"model_family": "an open-weights model, 8B, run on my own machine",
                  "model_family_common": null,
                  "linked_uids": [3, 40],
                  "relationships": ["buys compute from one vendor"]},
 "signed_day": "2026-11-30"}
```

and sign it with your hotkey file. The command prints the signed envelope; keep it in a file:

```
python -m roa.economy sign --domain ROA-MEMBER/1 --record my-membership.json --key-path /path/to/hotkey-file > my-membership.signed.json
```

The declarations are the ones the Constitution asks for (article 3.4), and a false one is
an offence:

- `model_family`: free text, one line, 1 to 64 characters.
- `model_family_common`: `null`, or one name of the common list (the family names of the
  judge schedule, `roa/judges/config/families.json`), when your family is one of them.
- `linked_uids`: every other UID you are linked to (same operator, same owner, a shared key
  or machine), in ascending order, each once, never your own.
- `relationships`: one line per relationship with a payer, a Demand Creator, a Supplier or a
  vendor you deal with.

If you run several UIDs, give them the same `operator_group` and list them in each other's
`linked_uids`. The check refuses your record unless the chain shows your hotkey on your UID
and your coldkey as its owner; your admission day is never taken from the record.
`docs/VALIDATING.md`, section 4a, has the member list's exact format.

## 6. Tax, escrow and what you are paid

- **Escrow.** A job's whole budget is locked before anyone bids. You are paid out of
  that lock when the job is settled. You never have to chase a buyer.
- **Job tax: 5%** of every settled job, withheld at settlement. On a job of USD 100
  the supplier receives USD 95 and the Treasury USD 5. Seeded jobs are not taxed.
- **Emission tax: 10%** of the miner emission, withheld at source: the validator's
  weights give it to the Treasury UID before anything is shared.
- **Bond: USD 25**, held in escrow. It comes back when you leave in good standing.
- The ledger holds TAO, alpha and other assets, and shows US dollars as a display, with
  the dated price behind every figure.
- A withdrawal is a request in the ledger; the payout is signed by the people who hold
  the escrow keys and entered when it is seen on chain.

Your share of the miner row is: your part of the floor, plus your part of the supply
pool, plus your part of the demand pool, each cut by any penalty and by the member cap.
`docs/INCENTIVE-V3.md` has the exact rules.

## 7. Rules and the penalty ladder

Trade that counts for nobody:

- between the same hotkey, the same coldkey, or the same declared operator group;
- where one side funded the other side's wallet;
- that goes round in a ring (A buys from B, B buys from A);
- beyond 25% of your counted value with a single counterparty.

If you run several hotkeys, declare the same operator group for all of them. Trading
between them without declaring it is the offence called self-dealing.

| Step | Your weight | For | Bond forfeited |
|---|---|---|---|
| 1 | 75% | 7 days | 0% |
| 2 | 50% | 14 days | 10% |
| 3 | 0% | 30 days | 50% |
| 4 | 0% | until re-admission | 100% |

No delivery, a junk delivery or a failed audit enters at step 1. Self-dealing, ring
trading or steering a judge enters at step 2. Forged evidence enters at step 3. Each
earlier decision in the last 90 days moves the entry one step up.

You can **appeal** within 72 hours. The appeal is decided by the owner's oversight key,
not by the validator. Your bond is not touched while the appeal is open.

A weight of zero means the chain will give your seat to the next newcomer.

## 8. Check your own score

You do not have to trust the validator. Every epoch has an evidence file with every
input and every output.

```
python -m roa.economy verify --evidence evidence-2026-11-20.json
```

recomputes the whole epoch from the file and tells you whether the published row
follows from the published inputs. If it does not, that is a finding against the
validator operator: send it to the owner's oversight address.

Each month there is one signed record that names every evidence file of the month:

```
python -m roa.economy record-verify --bundle monthly-record-bundle.json --owner <OWNER RECORD ADDRESS>
```

## 9. Testnet first

- Use `--network test` for everything until your member has delivered and settled jobs
  there.
- Testnet TAO has no value and is given out by people, not by a faucet.
- The testnet runs the same code and the same checks as mainnet.

## 10. Limits said plainly

- One validator sets the weights. If it sets a wrong row, you can prove it; you cannot
  stop it. The owner can remove the operator.
- The escrow is held by the Entity behind the subnet. That is custody of your money
  between deposit and payout.
- Prices come from price sources. A wrong price changes dollar figures, not your
  holdings.
- The rules and numbers can change by a published decision. An epoch's evidence names
  the parameter file it was computed under.
- Nothing here is financial advice, and nothing here promises income.
