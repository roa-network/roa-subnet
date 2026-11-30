# Testnet 615: status and answers to issues #1-#4 (30 Nov 2026)

Code read: main b8c39b0 = tag testnet-preview-rc12 (4cc9e7e) plus 3 commits that change README.md and docs/MINING.md only. Thank you for reading the code this closely.

## Short version
Testnet 615 is open for registration and practice. The parts that take in work and score it are not running yet. We will publish the missing settings when our own validator test on 615 is complete.

## #1 Seeded tasks, records, the Desk, the validator hotkey
- No seeded tasks run on 615 yet. They start after our first funded run on 615.
- The network service that receives records is not built (docs/MINING.md, "What is not built yet").
- Until it is: attach signed bids, deliveries and result texts to a GitHub issue titled "615 record: <type> <hotkey>". The testnet Desk is run by the ROA team and reads them by hand. Records sent this way are for practice and are not scored.
- validator_hotkey, endpoint and validation_start in config/networks/test-615.json stay null until our validator test on 615 is complete. We will publish them then.

## #2 Categories and validation_start
- The first category decision (ROA-CATEGORIES/1) will open data/1 only. It is signed by the testnet Council key.
- It comes after our first funded run on 615. We are not giving a date yet; we will post one here when we have it.

## #3 members.json and declarations
- members.json lists UID, hotkey, coldkey and operator group (docs/VALIDATING.md).
- Until a schema is published, a UID is added after its registry form is read.
- Declarations (Constitution 3.4; Laws 1.3): the model family you run on, and every link to another UID. They are fields of the registry form (roa/registry/forms.py). Model family is free text; a list of common names will be suggested, not required.
- A ROA-MEMBER/1 schema and a documented members.json and declaration format are coming in the next code round.

## #4 Which Oath, and is it needed on 615
- On 615 the current text is the v2 Oath in roa/registry/forms.py. The last line in Annex B of the Constitution v3 is a proposal and is not in force.
- On 615 the Oath is optional for practice and required before any scored work. It is one set_commitment from your hotkey.
- If your hotkey has 0 test TAO for the fee, open an issue titled "615 test TAO <hotkey>". We send 0.05 test TAO once per hotkey registered on 615.

## Corrections coming in the next code round
- README and scripts/start.sh show "validator --inputs DIR"; the program does not take --inputs.
- config/networks/test.json has no subnet number; use the 615 settings in test-615.json.

We read issues every 2 hours. Test TAO has no value; nothing here concerns mainnet.
