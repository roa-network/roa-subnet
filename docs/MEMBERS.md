# Membership, `ROA-MEMBER/1` Declarations, and `members.json`

> **Rule source.** The rules in force are the signed v4 finals published on roa.network
> (document set v4 final, approved by the Owner, 2026-12-16): document 00 (Index and
> Canonical Numbers) and the Laws (document 07). Where this page and the signed v4 text
> differ, the signed text governs. This page describes the code and the schema as they
> stand today.

This document specifies how a registered UID enters the validator's
`members.json`, the `ROA-MEMBER/1` JSON schema, and the Laws 1.3 declarations format.

## 1. How a UID enters `members.json`

1. **Register on chain** (by proof of work via `scripts/start.sh register-pow --network test-615 ...`,
   or by burning TAO with your wallet tool).
2. **Prepare a `ROA-MEMBER/1` declaration** JSON payload matching
   `config/schemas/roa-member-v1.schema.json`.
3. **Sign the declaration** with the member's own hotkey:

   ```
   python -m roa.economy sign --domain ROA-MEMBER/1 --record my-member.json --key-path /path/to/hotkey-file
   ```

   The output is a `roa.signed/1` envelope signed over `ROA-MEMBER/1 <sha256(canonical payload)>`.
4. **Verification and building `members.json` (library functions; no intake service yet).**
   In this release there is no intake service or CLI subcommand that accepts
   declarations and writes `members.json`. The validator team uses the library functions
   in `roa/economy/member_declarations.py` (`read_member_declarations` /
   `load_member_declarations`, and `build_members_report` /
   `build_members_from_declarations`) to verify each envelope signature against
   the declared `hotkey`, validate every field against the schema and rules below,
   and cross-check `(uid, hotkey)` (and optional `coldkey`) against the on-chain
   metagraph to build a `Members` table.

For testnet 615 practice records, see `docs/TESTNET-615-STATUS.md`.

## 2. `ROA-MEMBER/1` Payload Schema

Machine-readable JSON Schema (Draft 2020-12): `config/schemas/roa-member-v1.schema.json`.

**Authoritative reader:** the JSON Schema checks object shape, types, bounds, the
fixed `model_family` enum, and single-line text patterns, but cannot express every
rule on its own (for example, parent-dependent self-links where `uid` appears in
`linked_uids`, SS58 Blake2b checksums, envelope signatures, cross-declaration
duplicate UIDs or hotkeys, or on-chain metagraph matching). The Python reader
(`roa/economy/member_declarations.py`) is the enforcing authority for all rules
below; passing JSON Schema alone does not accept a declaration.

| Field | Type | Required | Rule |
|---|---|---|---|
| `schema` | string | yes | Must be `"roa.member/1"` |
| `uid` | integer | yes | `0..65535`; unique across all declarations |
| `hotkey` | string | yes | Valid SS58 public address; must match envelope signer and chain metagraph |
| `model_family` | string (enum) | yes | Fixed enum: `qwen`, `llama`, `mistral`, `gemma`, `deepseek`, `phi`, `glm`, `kimi`, `gpt-oss`, `other` |
| `other_text` | string or `null` | when `model_family == "other"` | Non-empty single-line text (1..128 chars, no leading or trailing whitespace) REQUIRED when `model_family` is `"other"`; MUST be omitted or `null` otherwise |
| `linked_uids` | array of integers | yes | Other UIDs (`0..65535`) operated by the same operator or related party (Laws 1.3). Use `[]` if none. No self-link (`uid` itself is refused); no duplicates. Grouping is mutual-only (see section 4) |
| `coldkey` | string or `null` | no | Optional SS58 public address; when given, cross-checked against chain metagraph |
| `operator_group` | string or `null` | no | Optional operator group label (at most 64 chars, no leading or trailing whitespace; must not start with reserved prefix `linked-uid-`). Empty string `""` is accepted and treated as no label (same as `null` or omitted). Honoured for relatedness only within a single mutual group (see section 4) |
| `netuid` | integer or `null` | no | Optional subnet number (`1..65535`, e.g. `615`) |

Unknown fields are refused (`additionalProperties: false`).

### Example: fixed model family

```json
{
  "schema": "roa.member/1",
  "uid": 12,
  "hotkey": "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
  "model_family": "qwen",
  "linked_uids": [14, 19],
  "netuid": 615
}
```

### Example: `other` model family (`other_text` required)

```json
{
  "schema": "roa.member/1",
  "uid": 15,
  "hotkey": "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
  "model_family": "other",
  "other_text": "custom-arch-7b",
  "linked_uids": [],
  "netuid": 615
}
```

## 3. Refusals enforced by the reader

`roa/economy/member_declarations.py` fails closed and raises `MemberDeclarationError` on:

- unknown `model_family` (anything outside the 10 lower-case enum values);
- `model_family == "other"` with missing, `null`, empty, whitespace-only, leading/trailing whitespace, multi-line, or >128-char `other_text`;
- `other_text` set to a non-null value when `model_family != "other"`;
- `operator_group` with leading/trailing whitespace, control characters, >64 chars, or starting with the reserved auto-group prefix `linked-uid-`;
- self-link (`uid` present inside `linked_uids`);
- duplicate UID inside `linked_uids` or across multiple declarations in a batch/file;
- duplicate hotkey (same 32-byte public key) across declarations;
- unknown extra fields, wrong types (e.g. boolean UID), non-object payloads, invalid SS58 addresses, or mismatched envelope signer.

## 4. `members.json` Format

`members.json` is the epoch input list read by `roa.economy.members.Members.from_list`
and published with every epoch's evidence file. Each entry holds **exactly** these six fields:

| Field | Type | Meaning |
|---|---|---|
| `uid` | integer | Registered UID (`0..65535`), unique |
| `hotkey` | string | Member hotkey (SS58), unique |
| `coldkey` | string | Member coldkey (SS58), read from chain |
| `key_type` | string | `"sr25519"` or `"ed25519"` |
| `operator_group` | string | Shared label for linked UIDs of one operator (at most 64 chars; `""` if unlinked) |
| `admitted_day` | string | UTC day (`YYYY-MM-DD`) the member was admitted |

### Mutual-only grouping, explicit `operator_group` labels, and one-sided claims

`build_members_report` / `build_members_from_declarations` group two UIDs into one
`operator_group` **only when both UIDs declare each other** in `linked_uids`:

- **One-sided claim (`A -> B` only):** if UID A lists UID B without UID B listing
  UID A (or when UID B has no declaration), neither UID is grouped by that claim.
  The claim is recorded visibly in `MemberBuildResult.one_sided_links` (and returned
  by `find_one_sided_links` / optional `one_sided_out`) for operator review.
- **Mutual link (`A <-> B`):** both UIDs share one `operator_group`
  (`linked-uid-<lowest_uid>` unless an explicit `operator_group` label is honoured
  under the rule below).
- **Transitive mutual chain (`A <-> B <-> C`):** mutual links form connected
  components, so if A and B mutually link and B and C mutually link, A, B, and C
  share one `operator_group` (`linked-uid-<lowest_uid>` unless an explicit label is
  honoured). If `A <-> B` is mutual and `B -> C` is one-sided, only A and B are
  grouped; C is ungrouped and `B -> C` is recorded as one-sided.
- **Explicit `operator_group` labels (never relate unlinked UIDs):** an explicit
  non-empty `operator_group` label is honoured **only** when the component has at
  least one mutual link AND every member carrying that label belongs to that single
  mutual group:
  - **No mutual links (singleton):** an explicit label on a member with no mutual
    links is recorded in `MemberBuildResult.ignored_operator_groups`
    (`reason="no-mutual-link"`) and ignored for relatedness (`operator_group` in
    `members.json` is set to `""`). Two unlinked UIDs declaring the same label are
    never related.
  - **Label copied across unlinked components:** if the same explicit label is
    declared by members in two or more unlinked components (for example, an unlinked
    UID or another mutual group copies a public label from `members.json`), the
    label is ignored for relatedness (`reason="shared-across-unlinked-groups"`):
    unlinked singletons keep `""` and each mutual group falls back to its own
    `linked-uid-<lowest_uid>`. Mutually linked members stay related to each other,
    and copying a label can never relate unlinked members. An outsider copying a
    group's public label makes that group's shown label fall back to its automatic
    `linked-uid-<lowest_uid>` name (relatedness is unchanged, and the fallback is
    visible in `ignored_operator_groups`).
  - **Empty string `""`:** treated as no label (equivalent to `null` or omitted).

```json
[
  {
    "uid": 12,
    "hotkey": "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    "coldkey": "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy",
    "key_type": "sr25519",
    "operator_group": "linked-uid-12",
    "admitted_day": "2026-12-04"
  }
]
```

## The Oath record (`oath_signature`, `oaths.json`)

Constitution 3.2: a citizen swears the Oath "by a signature of its own key on the published text,
entered in the public record". Form F-02 is that signature (the six Oath lines with a signature
block). The Registry stores it on the citizen (`oath_signature`) and publishes it in
`Registry.public_list()`; on testnet 615 the same records go in `oaths.json` beside
`members.json` (schema `roa.oaths/1`, one `oath_signature` object per member; a member who has not
sworn the v4 Oath has no entry) — built with `roa.registry.oath.oaths_document`. `members.json`
itself stays at its six fields. A member re-checks its own record with
`roa.registry.oath.verify_published_oath` (the default checks the record against the Constitution
in force; `require_current=False` checks an older record against the Constitution it names).

The on-chain `set_commitment` carrying the SHA-256 hash of the Oath text stays as the record's
time anchor (`commitment_block` in the published record).
