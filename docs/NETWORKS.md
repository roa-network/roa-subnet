# Networks: local chain, testnet, mainnet

One configuration file per network, in `config/networks/`. A file holds public facts
only: a network name, a netuid, public addresses. It can hold no key, no seed and no
token: an unknown name in the file is refused, and no name for a secret exists. The
key file is named on the command line for one run (`--key-path`).

| Network | File | What it is |
|---|---|---|
| local | `config/networks/local.json` | A chain on this machine (`scripts/localnet_up.sh`). Fast blocks. For tests |
| test | `config/networks/test-615.json` | The public testnet: the ROA subnet there, netuid 615. The same code and checks as mainnet |
| finney | `config/networks/finney.json` | Mainnet. Real value |

`scripts/start.sh --network test` reads `test-615.json`. `config/networks/test.json` is the
blank testnet template (no netuid yet); the script does not read it. A command that takes
`--config` reads the file it is given.

**Changed in the code round of 2026-11-30.** Before, `scripts/start.sh --network test` read
`config/networks/test.json`. If you filled in your own values there, the script now ignores
them: copy them into `config/networks/test-615.json`, or run the program directly with
`--config config/networks/test.json`. The direct commands (`python -m roa.economy ...
--config FILE`) did not change: they read only the file named. With `test-615.json` the
netuid (615) is filled in, so a command that stopped before at "netuid" now goes on to its
next check (for the validator: `validator_hotkey`; for a miner: its chain checks).

## The fields

| Field | Meaning |
|---|---|
| `network` | `local`, `test` or `finney` |
| `endpoint` | Only for `local` (`ws://127.0.0.1:9944`). `null` for test and finney: the SDK's own endpoint is used. A custom endpoint for mainnet is refused here; our own mainnet node is named in `runtime_read_endpoint` instead |
| `netuid` | The subnet's number. `null` until the subnet is registered |
| `validator_hotkey` | The **public address** of the validator hotkey |
| `oversight_address` | The **public address** of the owner's oversight key. Must differ from the validator hotkey |
| `treasury_uid` | The UID that receives the emission tax. `null` = no emission tax is withheld |
| `expect_epoch_consensus` | `Null`. This build runs under Null consensus only |
| `expect_max_allowed_uids` | 2500 |
| `expect_commit_reveal` | Whether weights are committed and revealed later on this network |
| `allow_direct_hotkey` | `true` only on the local chain: the validator hotkey may sign its own weights there. Refused for finney |
| `params_file` | A published parameter file. `null` = the launch proposal in the code |
| `judge_schedule` | A judge schedule file. `null` = the shipped template |
| `data_dir` | Where evidence files are written |
| `runtime_read_allowlist` | Optional. The nodes (`ws://` or `wss://` addresses) that `runtime_read_endpoint` may name. Absent or `null` = none |
| `runtime_read_endpoint` | Optional. A node of your own that the validator reads the chain's runtime version from (the check of the planned weights call is bound to that runtime). Must be one of `runtime_read_allowlist`, and the node must be on this network's chain. On local and test it is read only (plans and sends go through `endpoint` / the SDK's endpoint). On finney (since fix pass 4) it is also the node the validator plans and sends through, and only while it shows mainnet's genesis hash (pinned in the code), a readable runtime and, at a send, the runtime the planned call was checked at; otherwise nothing is sent. Absent or `null` on finney = the planned call cannot be read, so nothing is sent. The shipped files name none: the line to add on the server is in `docs/DEPLOY.md` section 5 item 6 |

## What must be true on the chain before the validator runs

These are the owner's steps, made with the owner's own keys. This program makes none
of them.

1. The subnet is registered and has a netuid.
2. Consensus is set to Null [V-SDK: the hyperparameter `epoch_consensus`, 0 = Yuma, 1 = Null].
3. `max_allowed_uids` is raised to 2,500 with `btcli hparams set --netuid <NETUID> --name max_allowed_uids --value 2500`
   [V-DOC: capacity under Null is floor(2500 / mechanism count)].
4. The validator hotkey is registered and holds the highest stake weight, so it holds the sole permit.
5. The operator's key holds a Weights proxy on the validator hotkey, and no other proxy.
6. The Treasury UID is registered under a coldkey that is **not** the owner's coldkey
   (miner emission to the owner's coldkey is burned by the chain [V-DOC]).
7. The emission split is set to what `python -m roa.economy split` proposes for the day.

The validator command checks points 2, 3 and 4 on every run and refuses to go on when
one of them does not hold.

## Safety, the same on every network

- Every command is a dry run unless `--live` is given.
- A live run needs `--key-path`. The file must be readable by its user only.
- A live run on mainnet also needs `--i-understand-mainnet`, the network must have
  been typed on the command line, and the chain's own genesis hash must be mainnet's.
  A permit to write lasts 60 seconds.
- On mainnet the row is signed by the operator's Weights proxy and by nothing else.

## Order of work

1. `scripts/start.sh demo` - the mechanism in memory.
2. The local chain - the same commands against a chain on this machine. [A] The local
   chain image is not pinned in this build (see BUILD-NOTES); until it is, local mode
   refuses to start.
3. Testnet - the full sequence with test TAO, for at least one whole month of epochs
   and one monthly record.
4. Mainnet - only after the testnet month, the audits, and the owner's decisions.
