# Networks: local chain, testnet, mainnet

One configuration file per network, in `config/networks/`. A file holds public facts
only: a network name, a netuid, public addresses. It can hold no key, no seed and no
token: an unknown name in the file is refused, and no name for a secret exists. The
key file is named on the command line for one run (`--key-path`).

| Network | File | What it is |
|---|---|---|
| local | `config/networks/local.json` | A chain on this machine (`scripts/localnet_up.sh`). Fast blocks. For tests |
| test | `config/networks/test.json` | Generic public testnet template (`netuid` is `null`) |
| test-615 | `config/networks/test-615.json` | Public testnet subnet 615 (`netuid: 615`). Select with `--network test-615` |
| finney | `config/networks/finney.json` | Mainnet. Real value |

## The fields

| Field | Meaning |
|---|---|
| `network` | `local`, `test` or `finney` |
| `endpoint` | Chain RPC endpoint: only for `local` (`ws://127.0.0.1:9944`). `null` for test and finney: the SDK's own endpoint is used. A custom endpoint for mainnet is refused |
| `netuid` | The subnet's number. `null` until the subnet is registered (`615` in `test-615.json`) |
| `validator_hotkey` | The **public address** (SS58) of the validator hotkey. `null` in `test-615.json` until testnet 615 validator tests complete; malformed addresses are refused at load |
| `validator_endpoint` | Optional **public URL** of the validator service (`https://` or `wss://` on `test`/`finney`; `http://`, `https://`, `ws://` or `wss://` on `local`, with no embedded credentials, query or fragment). `null` in `test-615.json` until testnet 615 validator tests complete; malformed URLs are refused at load |
| `oversight_address` | The **public address** of the owner's oversight key. Must differ from the validator hotkey |
| `treasury_uid` | The UID that receives the emission tax. `null` = no emission tax is withheld |
| `expect_epoch_consensus` | `Null`. This build runs under Null consensus only |
| `expect_max_allowed_uids` | 2500 |
| `expect_commit_reveal` | Whether weights are committed and revealed later on this network |
| `allow_direct_hotkey` | `true` only on the local chain: the validator hotkey may sign its own weights there. Refused for finney |
| `params_file` | A published parameter file. `null` = the launch proposal in the code |
| `judge_schedule` | A judge schedule file. `null` = the shipped template |
| `data_dir` | Where evidence files are written |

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
   chain image is not pinned in this build; until it is, local mode
   refuses to start.
3. Testnet - the full sequence with test TAO, for at least one whole month of epochs
   and one monthly record.
4. Mainnet - only after the testnet month, the audits, and the owner's decisions.
