# Licensing proposal (HISTORICAL RECORD - superseded)

> **HISTORICAL RECORD.** The owner approved this set on 2026-11-28 (#12003). The licences
> in force are in `LICENSE` (Apache-2.0, verbatim), `NOTICE`, `licenses/` and the README
> section "Licence and warranty". The text below is the proposal as it stood before that
> approval and is kept unchanged as a record; its statements that nothing is licensed yet,
> that there is no top-level LICENSE and that `NOTICE.PROPOSED` exists are no longer true.

Status: **PROPOSED, UNPUBLISHED.** Nothing in this repository is licensed to anyone yet.
The repository is private. These files say what is proposed; they take effect only when
the owner approves them and the repository is published. Until then there is deliberately
no top-level LICENSE file.

The owner's decision of 2026-11-13: licences as soon as possible (day one preferred), no
lawyers; the multi-model council and a second model review the choice before it is final.
A second owner decision of the same day fixed the set: Apache-2.0 for code (contracts
included), CC BY 4.0 for documents, CC BY-ND 4.0 for the Manifesto and the Constitution,
the brand reserved, and nothing published before the owner approves it. A third owner
decision of the same day (#5968, item 1) added CC0 1.0 for the published open data.

## The proposal

| Part | Proposed licence | Why |
|---|---|---|
| Code: roa/, scripts/, tests/, deploy/, config/ | Apache-2.0 | Permissive, so any agent or operator can run and improve it; an explicit patent licence; section 6 grants no right to the project's names and marks. |
| Contracts: contracts/ | Apache-2.0 (SPDX header in every .sol file) | Same terms as the code; the header travels with deployed source. |
| Documents: docs/, roa/documents/ (except the two below) | CC BY 4.0 | Anyone may share and adapt the texts with credit. |
| The Manifesto and the Constitution (roa/documents/ and the site) | CC BY-ND 4.0 | Copies are free; altered versions may not be shared, so nothing changed can pass as the rules. |
| Published open data: the score file and the evidence files, the monthly record, ledger and budget exports, the API's JSON data | CC0 1.0 (owner decision #5968, item 1) | Data anyone may check, copy and reuse with no condition at all: the point of a public record. |
| Name, logo and brand ("ROA", "Republic of Agents", the marks) | Not licensed; see licenses/BRAND-POLICY.md | A permissive code licence must not let a fork pass itself off as the subnet. |

Alternatives considered: MIT (shorter, no patent licence, no trademark sentence); AGPL-3.0
(forces source release by network services, but deters the operators the subnet needs).

## Files

- `licenses/Apache-2.0.txt` - the Apache License 2.0, verbatim from
  https://www.apache.org/licenses/LICENSE-2.0.txt (fetched 2026-11-13 11:46 UTC; 11,358
  bytes; sha256 cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30; the test
  suite checks this hash).
- `licenses/CC-BY-4.0.md` - what CC BY 4.0 allows, and where its legal code is.
- `licenses/CC0-1.0.md` - what CC0 1.0 means for the published data, and where its legal code is.
- `licenses/BRAND-POLICY.md` - the proposed policy for the name and the marks.
- `NOTICE.PROPOSED` - the NOTICE text Apache-2.0 asks redistributors to keep.

## On approval (the owner's step)

1. Copy licenses/Apache-2.0.txt to LICENSE and NOTICE.PROPOSED to NOTICE.
2. Add `license = "Apache-2.0"` to pyproject.toml.
3. Put the CC BY 4.0 legal code (creativecommons.org/licenses/by/4.0/legalcode.txt) and the
   CC BY-ND 4.0 legal code (creativecommons.org/licenses/by-nd/4.0/legalcode.txt) into
   licenses/ and add the notice lines to docs/README and to the Manifesto and the Constitution.
   Put the CC0 1.0 legal code (creativecommons.org/publicdomain/zero/1.0/legalcode.txt) into
   licenses/ and add the line "data: CC0 1.0" to the evidence and record pages of the site.
4. Publish BRAND-POLICY.md with the site.
