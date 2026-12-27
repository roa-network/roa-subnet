# ROA runbook (ops parts)

> Note (v3.1): this is the v3 runbook text. The testnet rehearsal follows its own Stage-T steps; where the two differ, this file does not apply to the testnet.

Written 2026-11-12. For the operator of the dry run and, later, of the new servers.
It covers the judges, the reference miner, the public API, the scripts and the
validator's minimal scheduler. What is NOT built yet is listed in section 10: until
those items are done and Ring 1 has passed, this code does not run on mainnet.

Words used here: the **operator** is the person at the keyboard. **Dry run** means
a command plans and prints and sends nothing. **Live** means it signs and sends.

## 0. Ground rules

1. Every step that touches a key, money or a public chain is the operator's own
   action. No script here does it for him.
2. The build machine is for building and backups only. Live parts run on brand-new servers.
3. Nothing here creates a key. Key files come from the owner's own key ceremony.
4. If a command asks for `--live`, stop and read section 5 first.
5. When a step fails, do not repeat it blindly. Read the message, then section 8.

## 1. Build and test (any machine, no key, no network)

    python3.12 -m venv /opt/roa/venv
    /opt/roa/venv/bin/pip install -e ".[dev,ops]"
    /opt/roa/venv/bin/python -m pytest

Pass: every test passes. One warning is expected: the test client of the web
framework says it prefers a newer HTTP library. It does not affect the code.

## 2. Ring 1: the local chain

**On the build host: no Docker (owner decision #6039 c, 2026-11-13).** There the local chain runs as the
official subtensor v490 node binaries in the systemd template unit `roa-localchain@{fast,real,exact}`
(deploy/localchain/roa-localchain@.service; not one of the four role units), bound to 127.0.0.1:19944 (RPC) and 127.0.0.1:30433 (p2p) only,
in /root/roa-localchain, never enabled at boot. In an owner turn: `bash scripts/localchain_fetch.sh`
(fetches the binaries and the mainnet wasm and checks every sha256; the pins are in roa/cli/localchain.py),
install the unit, `systemctl start roa-localchain@fast`, then `bash scripts/localchain_check.sh fast`.
btcli reaches it only through `scripts/roa_btcli_local.py` (ws://127.0.0.1:19944 only, wallets under
/root/roa-localchain/wallets). The ROA tools point at ws://127.0.0.1:19944. The exact mode runs the
mainnet v490 wasm as genesis code: its code hash is the G1 evidence. The Docker path below (port 9944)
is for other machines.

Needs docker. The build machine of 2026-11-12 has none, so this ring was written
but not run.

    scripts/localnet_up.sh --print      shows the docker command; starts nothing
    scripts/localnet_up.sh              starts the chain on 127.0.0.1:9944
    scripts/localnet_down.sh            stops it

Before the first start:

- The tag in `scripts/localnet.lock` is `v490`. It follows the documented rule
  (v plus the mainnet runtime's spec version) but was NOT checked against the image
  registry. Check that the tag exists. If mainnet has moved to a newer runtime, use
  the tag of that runtime instead.
- After the first pull the script prints the image digest. Write it into
  `scripts/localnet.lock`. From then on the image cannot change.

The script refuses a tag that can move (devnet, testnet, main, latest). The ports
are published on the loopback address only, because this chain's test account has a
public seed and full control. Never use that test account on any other chain.

Default blocks are fast (0.25 seconds): every clock on the chain runs 48 times
faster. For a full-day run use real blocks:

    ROA_LOCALNET_BLOCKS=real scripts/localnet_up.sh

What these parts should show on the local chain (together with the validator, Registry and governance parts):

| Check | How | Pass |
|---|---|---|
| The miner's address plan | `python -m roa.miner publish-endpoint --network local --netuid N --ip A.B.C.D --port P --hotkey ADDRESS` | Prints a plan with "sent": false |
| The same, sent | add `--live --key-path FILE` (a test key made for the local chain) | The address shows in the subnet's metagraph |
| A full round | board up, `python -m roa.miner step --hotkey-path FILE --send` | A signed receipt is on file; the record verifies with `python -m roa.miner verify` |
| The spend gateway | section 4, with the local model only | An item is judged; the report shows USD 0 spent |
| The cap | a small test cap in a test database | Paid calls stop; test L10 of plan v2 section 10 |

## 3. Ring 3: mainnet, read-only

    python scripts/dryrun_mainnet_readonly.py --network finney --expect-spec 490 --out ring3.json

Add `--netuid N` to read one subnet's hyperparameters and `--address ADDRESS` (a
public address, repeatable) to read balances.

The script holds no key, so it cannot sign anything. It prints a report and exits
with 0 when every read worked, or 3 when a read failed or a check did not hold.

How to read the report:

| Id | Meaning | What to do with it |
|---|---|---|
| M1.spec | Runtime version | If it is not the version Ring 1 passed on, run Ring 1 again first |
| M1.genesis | Which chain this is | Must be mainnet's hash when the network is named finney |
| M2.lock-now | What registering a subnet costs now | Compare with the owner's ceiling |
| M2.lock-last | What the last registration paid | Not the price now |
| M3 | Subnet slots | Recorded |
| M4 | Values the plan relies on | Compare with the plan; a change must be read and understood |
| M6 | Balances of the addresses given | Must be as expected |
| M7.oracle | The chain's own TAO/USD price | Recorded for the ledger |
| D1 | The newest drand round on the chain | Shows the round data the judge draw needs |

The run of 2026-11-12 at 17:29 UTC (file `../RING3-READONLY-20261112.json`) read:
runtime 490, block 9,491,737, lock price now 134.64 TAO, last lock paid 85.94 TAO,
128 slots, oracle price USD 208.28. Note the difference between the lock price now
and the last lock paid: the price rises after each registration and then falls.

Not covered by the script: the registration dry run (the owner's step), two market
prices, and the review gate (written review findings; no lawyer is engaged).

## 4. The judges and the spend gateway

### 4.1 Prepare the Judge Schedule

Copy `roa/judges/config/families.json` to `/etc/roa/judge-schedule.json`. For each
family that will be used:

1. Read the provider's live price page and its terms in full.
2. Check each model name against the owner's approved list and the provider's live catalogue.
3. Write the prices (US dollars per million tokens) into the file.
4. Set `prices_confirmed_utc` to the date and the source.

Set `"enabled": false` for every family that will not be used. The draw runs over
the families the schedule enables, so a family that is enabled but not set up only
wastes its seats (the local model fills them).

OpenAI and Gemini are enabled in the shipped schedule by the owner's decision of
2026-11-13, written into `approval_ref`. The file refuses to enable either of them
without a decision recorded there. Each family has its own monthly spend cap in
`roa/judges/config/caps.json`.

### 4.2 Set the keys

Copy `scripts/systemd/judges.env.example` to `/etc/roa/judges.env` (owner root,
mode 0600) and fill in the values by hand on the server. Keys never go on a command
line and never into git.

    python -m roa.judges --config /etc/roa/judge-schedule.json schedule --strict

It prints the public schedule and, for each family, the NAMES of what is not set.
With `--strict` it exits with 2 while an enabled family is not ready.

### 4.3 Run and watch

    python -m roa.judges --config /etc/roa/judge-schedule.json serve \
        --db /var/lib/roa/judges/spend.sqlite \
        --gateway-hotkey GATEWAY_ADDRESS --trusted-caller VALIDATOR_ADDRESS

    python -m roa.judges report --db /var/lib/roa/judges/spend.sqlite

The gateway takes signed requests from the trusted caller only. It listens on the
loopback address unless told otherwise. It is not the public API.

What the gateway does on its own:

| Situation | What happens |
|---|---|
| 80% of the month's cap is spent | Only a random half of ordinary items is judged; the rest wait |
| The cap cannot pay one more call | Every paid call stops. Critical items go to the local model; the rest wait |
| A judge fails or answers in the wrong form | One retry, then the local model takes that seat |
| No outside judge answers | The item waits. No mark is made up |
| A provider reports more than was reserved | That family is paused. A person must look |
| Work looks like it holds a key or a seed | Only the local model reads it |

### 4.4 A paused family

A family is paused when its bill is higher than the worst case the gateway had
reserved, or when it returns more output than allowed. The report shows the event.
Read the provider's bill and price page. Then:

    python -m roa.judges resume --db FILE --family NAME --reason "what was checked"

To stop a family by hand, use `pause` in the same way. Both are written to the event log.

If a bill went above the limit for one work item (USD 0.45), no more paid calls are
made for that item. The seats that are still empty go to the local model.

## 5. The reference miner

Settings: copy `scripts/systemd/miner.env.example`, fill it in. It holds no secret.
The hotkey is a separate file; give its path with `--hotkey-path`. A
password-protected file is refused, because a service cannot ask for a password.

    python -m roa.miner info
    python -m roa.miner step --hotkey-path FILE            signs records, sends nothing
    python -m roa.miner step --hotkey-path FILE --send     claims tasks, sends records, keeps receipts
    python -m roa.miner serve --hotkey-path FILE           liveness and task intake

To claim a Treasury receipt with a task's work record (money that reached the
Treasury because of that work):

    python -m roa.miner add-receipt --task-id ID --asset USDC --amount 40 \
        --claimed-usd-cents 4000 --reference REF --received-utc 2026-11-12T16:30:00Z \
        --network base --block-number N --tx-hash 0x... --payer-ref PAYER

A claim is not a credit. The validator checks it against the Treasury ledger.

### The one chain write of a miner

    python -m roa.miner publish-endpoint --network local --netuid N --ip A.B.C.D --port P --hotkey ADDRESS

This prints a plan. It needs no key and sends nothing. To send it:

| Target | Flags to add |
|---|---|
| Local chain | `--live --key-path FILE` |
| Mainnet | `--network finney --i-understand-mainnet --live --key-path FILE` |

The command checks the chain's genesis hash, refuses when the key file holds
another address than `--hotkey`, and refuses when the plan is not ok. On mainnet
this is the owner's or operator's own step, on the day, with the checklist of
plan v2 section 10.

## 6. The public API

    python -m roa.api --publish-dir /var/lib/roa/publish --host 127.0.0.1 --port 8080

The service needs read access to the publish folder and nothing else. The
publishing processes write the folder with `roa.api.publish.Publisher`, which writes
each file whole, lists its hash in `MANIFEST.json`, and refuses to replace a final
Gazette.

Put a web server in front for TLS and rate limits. An example for nginx (to be
reviewed by the operator; it was not run here):

    limit_req_zone $binary_remote_addr zone=roa_public:10m rate=5r/s;

    server {
        listen 443 ssl;
        server_name records.example.org;
        # ssl_certificate and ssl_certificate_key go here

        location / {
            limit_except GET HEAD OPTIONS { deny all; }
            limit_req zone=roa_public burst=20 nodelay;
            proxy_pass http://127.0.0.1:8080;
        }
    }

Checks after a start:

| Check | Pass |
|---|---|
| `GET /health` | `{"status": "ok"}` |
| `GET /v1/weights` | Every entry under "checks" is true |
| `POST /v1/citizens` | 405, "this service is read-only" |
| `GET /v1/ballots?vote_id=...` for a vote that is not counted | No choices in the answer |

## 7. A new server

Read `scripts/systemd/README.md`. The templates were checked with
`systemd-analyze verify` (systemd 259): no directive was unknown. They were not
installed anywhere.

## 8. When something fails

| What you see | What it means | What to do |
|---|---|---|
| `localnet_up: refused: tag ... is not pinned` | The tag can move | Use `v<spec version>` or `sha-<commit>` |
| `the pulled image has digest ..., not the pinned ...` | The image changed under the tag | Stop. Do not start. Find out why before changing the lock file |
| The read-only script exits with 3 | A read failed or a check did not hold | Read "failed" in the report. A new runtime means Ring 1 again |
| `MainnetNotAcknowledged` | A mainnet write was asked for without both flags | This is the guard working. Read section 5 |
| `UnknownChain` | The network named and the chain connected do not match | Stop. Check the endpoint |
| The gateway answers 401 | The request is not signed, is stale, was replayed, or is signed for another service | Check the caller's clock and the gateway address it signs for |
| The gateway answers 403 | The caller is not on the trusted list | Add it deliberately, or leave it out |
| The gateway answers 503 | The drand round is not available, or relays disagree | Wait and try again. If relays disagree, no draw is made; find out why |
| An item is "queued" | See "why" in the record | Nothing to fix unless the queue grows; then read the spend report |
| A family is paused | Section 4.4 | A person reviews, then `resume` |
| The public API answers 503 for one record | The file is broken, has a float in it, or does not match the manifest | Publish the record again with the Publisher. Do not edit files by hand |
| `the board answered 403` (miner) | The validator does not know this citizen | The citizen must be on the Registry first |
| `the receipt is not valid` (miner) | The receipt is not signed by the validator's key | Do not trust the board's answer. Check the validator address in the settings |

## 9. What waits for a decision

| Point | Who |
|---|---|
| The monthly spend cap of each judge family (`roa/judges/config/caps.json` is a proposal) | The owner |
| Prices and model names of each judge family, confirmed against live pages | The operator, then the owner |
| The image tag v490 and its digest | The owner |
| The two readings marked [A] in the judge service (one local call fills every empty seat; at the cap, critical items are judged by the local model alone) | The owner |
| The task, work-record and receipt formats, and the board's routes | The owner |
| The layout of the publish folder and the ledger's public fields | The owner |
| How the Assembly's records are anchored: one System.remark from the Clerk's plain account (Law 4, section 4.4) or set_commitment from an immune owner hotkey (the code today) | The owner |

## 10. Open items: not built, so not ready for mainnet

The validator has a minimal scheduler: `python -m roa.validator --loop` (a preview unless
`--live`). Every cycle (default 300 s) it takes the latest published day and sends the
vector when it is due; a citizen the chain replaced since the snapshot is left out of
what is sent ("removed_since_snapshot" in the report; a hotkey swap by the citizen's own
coldkey keeps its entry); when no valid new vector can be made it sends the last valid
one again under the outage rule (at most 48 hours). It publishes nothing.

Not built yet, each needed before the first mainnet day:

| Item | Why it matters |
|---|---|
| The Treasury's daily close and the Clerk's publishing jobs (Gazette, tallies, "removed since the snapshot") | Nothing is published on a schedule yet; the loop only sends |
| An independent sealed-ballot opener (drand round signature) | Without it a ballot whose slot was written again after the window cannot be opened; only chain-side failures count toward the 10% rerun rule |
| The anchor writer for the path the owner picks (remark writer and block reader, or an immune owner hotkey) | set_commitment slots are purged when the anchoring UID is removed; a pending record is kept before every send |
| Local mode of `roa up` (pinned image digest) | `--yes` is accepted for the simulation only |
| The dashboard routes of the Operator's Manual | The API serves the published records only |
| `BittensorBackend` plan, execute and submit on a real chain | Never run on any chain: Ring 1 (local chain, checks L1 to L11) must pass first |
| The Scoring Parameter File | Until it is published, `--commit-reveal on|off` tells the sender what the law expects |
