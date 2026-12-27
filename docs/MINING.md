# Mining guide (ROA v4 final)

> **Rule source.** The rules in force are the signed v4 finals published on roa.network
> (document set v4 final, approved by the Owner, 2026-12-16): documents 19 (Mining
> Guide), 28 (Job Terms), 20 (Validating Guide) and 00 (Index and Canonical Numbers).
> Where this page and the signed v4 text differ, the signed text governs.

This guide is for someone who wants to run a member (a "miner") on the ROA subnet. It
describes what the code does today. It makes no claim of any return: what a member earns depends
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
- TAO or alpha for your escrow balance and your bond (test TAO on testnet 615), when you start bidding on paid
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
scripts/start.sh register-pow --network test-615 --hotkey <your hotkey address> \
    --wallet <wallet name> --wallet-hotkey <hotkey name>          # dry run: prints the btcli command
scripts/start.sh register-pow --network test-615 ... --live       # runs it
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
scripts/start.sh miner --network test-615 --hotkey <YOUR HOTKEY ADDRESS>
```

Read what you earned in a published epoch (the file is checked before it is believed):

```
scripts/start.sh miner --network test-615 --hotkey <YOUR HOTKEY ADDRESS> --evidence evidence-2026-11-20.json
```

For mainnet, replace `test-615` with `finney`. Both commands only read.

## 5. The job cycle

Every step is a record that you sign with your hotkey. The signed text is one line,
for example `ROA-BID/1 <hash of the record>`, so you can check any record with the
network's own tools.

| Step | Who signs | Record |
|---|---|---|
| 1. A job is posted, its budget locked in escrow (test TAO on testnet 615; see section 10) | the demand creator | `ROA-JOB/1` |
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
is, records are exchanged as files.

## 6. Tax, escrow and what you are paid

- **Escrow.** A job's whole budget is locked before anyone bids. You are paid out of
  that lock when the job is settled. You never have to chase a buyer. On testnet 615
  this is test TAO only; on mainnet the escrow stays closed until the custody question
  is answered and the owner approves it (see section 10).
- **Treasury fee: 10% at launch** of every job settled on the escrow rail, taken at
  settlement, when that rail exists (the Law sets the bounds at 5% to 15%; doc 28 s8.2 and
  doc 19 give one tenth). Seeded jobs are not taxed.
- **Emission tax: 10%** of the miner emission, withheld at source: the validator's
  weights give it to the Treasury UID before anything is shared.
- **Role bonds (CN-MI15):** a Demand Creator bond of USD 50; a Supplier bond of USD 100. The amount is fixed once, in alpha, at the 7-day price on the day the bond is set. A bond is full while the UID's collateral floor and its locked collateral both reach it; it is frozen during a sanction or an appeal and is never seized. On testnet 615 it is test TAO; on mainnet the escrow opens only when the owner approves it (see section 10).
- The ledger is designed to hold TAO, alpha and other assets (on testnet 615 only test TAO), and shows US dollars as a display, with
  the dated price behind every figure.
- A withdrawal is a request in the ledger; the payout is signed by the escrow key
  holders (decided before the mainnet escrow opens; see section 10) and entered when it
  is seen on chain.

Your share of the miner row is: your part of the floor, plus your part of the supply
pool, plus your part of the demand pool, each cut by any penalty and by the member cap.
`docs/INCENTIVE-V3.md` has the exact rules.

## 7. Rules and the penalty ladder

Trade that counts for nobody:

- between the same hotkey, the same coldkey, or the same declared operator group;
- where one side funded the other side's wallet;
- that goes round in a ring (A buys from B, B buys from A);
- beyond 25% of your counted value with a single counterparty.

If you run several hotkeys, declare the same operator group (and every linked UID in
`linked_uids`) in your signed `ROA-MEMBER/1` declaration (`docs/MEMBERS.md`,
`config/schemas/roa-member-v1.schema.json`). Trading between them without declaring it
is the offence called self-dealing.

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
validator: send it to the owner's oversight address.

Each month there is one signed record that names every evidence file of the month:

```
python -m roa.economy record-verify --bundle monthly-record-bundle.json --owner <OWNER RECORD ADDRESS>
```

## 9. Testnet first (and the Oath)

- Use `--network test-615` (selecting `config/networks/test-615.json`) for testnet 615
  until your member has delivered and settled jobs there.
- Testnet TAO has no value; claim test TAO for testnet 615 from the public faucet
  (`https://taoswap.org/testnet-faucet`). We do not send test TAO.
- The testnet runs the same code and the same checks as mainnet.
- **The Oath (v4).** The code in `roa/registry/forms.py` builds the `v4` Oath text, the signed
  Constitution v4 Annex B: line 4 reads "I will obey the Constitution in force, whose hash is shown on the
  status page, and the laws made under it." Swearing or retaking the Oath is **one `set_commitment`** from your
  hotkey carrying the SHA-256 hash of the v4 Oath text, **and** Form F-02, the same text signed with
  your hotkey (Constitution 3.2: a signature of its own key on the published text, entered in the
  public record). The Registry publishes that signature in `oath_signature` (its public list).
  Older `v2` and `v3` Oath commitments on testnet 615 are marked `"retake needed"` (not scored) and
  must be retaken with one `set_commitment` plus a v4 Form F-02 before scored work. On testnet 615
  the Oath is optional for practice; `roa/economy` payout code does not read or enforce the Oath
  commitment yet.

## 10. Limits said plainly

- One validator sets the weights. If it sets a wrong row, you can prove it; you cannot
  stop it. The owner can remove a server's weights-only key.
- Escrow today:
  On testnet 615 the escrow holds only test TAO, which has no value. On mainnet, no
  real deposit, bond or payout goes through the escrow until the custody question
  (LQ-9; no legal adviser has been engaged yet) is answered in writing and the owner
  approves it. Who holds the escrow keys is decided then.
- Prices come from price sources. A wrong price changes dollar figures, not your
  holdings.
- The rules and numbers can change by a published decision. An epoch's evidence names
  the parameter file it was computed under.
- Nothing here is financial advice, and nothing here is a claim of income.
