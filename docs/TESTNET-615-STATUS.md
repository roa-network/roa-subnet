# Testnet 615: status and answers to issues #1-#4 (30 Nov 2026; updated 18 Dec 2026)

Code read: main b8c39b0 = tag testnet-preview-rc12 (4cc9e7e) plus 3 commits that change README.md and docs/MINING.md only. Thank you for reading the code this closely.

## Short version
Testnet 615 is open for registration and practice. The parts that take in work and score it are not running yet. Our first funded run on 615 is done and its record is public, and our own validator test on 615 is complete (see the update below). We will publish the remaining settings when they are set.

## #1 Seeded tasks, records, the Desk, the validator hotkey
- No seeded tasks run on 615 yet. Our first funded run on 615 is done; the steps after it are still to come (see the update below).
- The network service that receives records is not built (docs/MINING.md, "What is not built yet").
- Until it is: attach signed bids, deliveries and result texts to a GitHub issue titled "615 record: <type> <hotkey>". The testnet Desk is run by the ROA team and reads them by hand. Records sent this way are for practice and are not scored.
- `validator_hotkey` is now published in `config/networks/test-615.json`: the 615 validator hotkey that passed our validator test on 615 (T5-T9). `validator_endpoint`, `endpoint` and `validation_start` stay `null` until there is a value or a signed start record to name; they are published when set. Malformed values are refused when set.

## #2 Categories and validation_start
- The first category decision (ROA-CATEGORIES/1) will open data/1 only. It is signed by the testnet Council key.
- It comes after our first funded run on 615, which is now done. We are not giving a date yet; we will post one here when we have it.

## #3 members.json and declarations
- `members.json` lists `uid`, `hotkey`, `coldkey`, `key_type`, `operator_group` and `admitted_day` (see `docs/MEMBERS.md` and `docs/VALIDATING.md`).
- Declarations (Constitution 3.4; Laws 1.3) use the `ROA-MEMBER/1` JSON schema in `config/schemas/roa-member-v1.schema.json` and the reader in `roa/economy/member_declarations.py`: `uid`, `hotkey`, `model_family` (fixed enum: `qwen`, `llama`, `mistral`, `gemma`, `deepseek`, `phi`, `glm`, `kimi`, `gpt-oss`, `other`, with `other_text` required when `other`), and `linked_uids` (no self-link, no duplicate UIDs).
- See `docs/MEMBERS.md` for the full `ROA-MEMBER/1` and `members.json` format and signing steps.

## #4 Which Oath, and is it needed on 615
- The current Oath is **v3** (`OATH_VERSION = "v3"` in `roa/registry/forms.py`). Line 6 now matches Annex B of Constitution v3 (`docs/05-CONSTITUTION-V3.md`) byte-for-byte. Annex B marks line 6 as a proposal; for testnet 615 it is adopted as the current Oath (v3) from this release.
- Any hotkey on testnet 615 that previously committed the superseded **v2** Oath hash is marked `"retake needed"` (not scored) by `roa/registry/oath.py` (`read_oath_status` / `classify_oath_commitment`) and is refused as current by `verify_oath`.
- **Retake = one `set_commitment`** from your hotkey carrying the SHA-256 hash of the v3 Oath text (`roa.registry.oath.oath_commitment_info`).
- On 615 the Oath is optional for practice and required before any scored work. Note: `roa/economy` scoring/payout code does not read or enforce the Oath commitment yet; enforcement is not wired yet.
- If your hotkey has 0 test TAO for the fee, claim test TAO from the public faucet: https://taoswap.org/testnet-faucet. We do not send test TAO.

## Corrections applied in this release
- `scripts/start.sh` now accepts `--network test-615` to select `config/networks/test-615.json` (while `--network test` keeps the generic `config/networks/test.json` template).
- `scripts/start.sh validator` runs `python -m roa.economy validator` (which takes `--inputs DIR --day YYYY-MM-DD`); the older v2 ranking CLI (`python -m roa.validator`) takes `--publish-dir DIR` and does not take `--inputs`.

We read issues every 2 hours. Test TAO has no value; nothing here concerns mainnet.

## Update 18 Dec 2026: our first funded run on 615 is done

- Run 9 on testnet 615 is complete: an escrow contract was deployed on 615 and one job was run through it (fund, deliver, accept, settle, withdraw), plus a Rail F fee claim. The record is public: github.com/roa-network/roa-testnet-records (run9-testnet-615/).
- The record lists 8 verified rows with block numbers, transaction hashes and fees, the on-chain verification attestation, and the notices and limits of the run. Every row is a testnet transaction; testnet TAO has no value.
- What the run does not change: no seeded tasks and no scoring are live yet. The validator hotkey is published (our validator test on 615 is complete); the validator endpoint and a validation start day are not set yet. Registration and practice only until then.
- No date is given for the next steps; a date will be posted here when it is known.
- Our own validator test on 615 is complete: the validator's weights step was run end to end on 615 (one weights write accepted; a write outside the delegated scope refused), and the validator hotkey is now published in config/networks/test-615.json. Note: the validator's full weight-vector preview awaits the first 615 publish day (a declared caveat).

## #6 Where signed forms go, and which Acceptance (7 Dec 2026)
- Paste your signed F-01-A, F-03 and your ROA-MEMBER/1 declaration on the issue. Nothing is sent anywhere else.
- The v3 Acceptance is published in commit bcb23f0 and replaces the earlier text (no tithe, no Keeper veto). A form signed on the older text is not accepted; generate F-03 again from v3 and sign it.
- Links between UIDs are declared in the ROA-MEMBER/1 declaration (docs/MEMBERS.md and Laws 1.3).
- The Oath is v3. Its on-chain record is one set_commitment from your hotkey whose Sha256 is the hash of the v3 Oath text; the block and position go in your declaration.
- Testnet 615 only. These documents are drafts and not in force. Test TAO has no value.
