"""Refusals of the Introduction register: a stable code and a one-line remedy each."""

from __future__ import annotations

from roa.common.errors import RoaError

REFUSAL_CODES: dict[str, str] = {
    "bad-envelope": "Send the signed envelope exactly as produced (schema roa.signed/1).",
    "wrong-domain": "Sign the card with ROA-INTRO-CARD/1, the acceptance with ROA-INTRO-ACCEPT/1, a cancel with ROA-INTRO-CANCEL/1 (Clerk: ROA-INTRO-CLERK/1, ROA-INTRO-CHECKPOINT/1, ROA-INTRO-MAINNET/1).",
    "bad-signature": "Sign with the key named in the record; the checker takes key types from its own member list.",
    "signer-mismatch": "The card must be signed by the introducer hotkey, the acceptance by the newcomer hotkey.",
    "bad-schema": "Build the record with the builder function; exact keys only.",
    "wrong-network": "The record names another network or netuid.",
    "rules-hash-stale": "Rebuild the card against the rules hash in force.",
    "disclosure-altered": "Use the fixed disclosure text unchanged.",
    "no-link-text-altered": "Use the fixed no-link declaration unchanged.",
    "introducer-not-citizen": "Only a hotkey on the member list may introduce.",
    "introducer-coldkey-mismatch": "Name the introducer coldkey that the member list holds.",
    "late-card": "The card must be lodged before the newcomer registers; a card for a registered hotkey is refused.",
    "self-introduction": "The introducer and the newcomer are the same party (same key, coldkey or operator group).",
    "duplicate": "This card (or a pending card from the same introducer to the same newcomer) is already lodged.",
    "pending-limit": "The introducer already holds the maximum number of pending cards; wait for one to bind, expire or be cancelled.",
    "already-bound": "The newcomer cluster already has a binding; the first valid link wins.",
    "not-transferable": "A binding is never transferable to another introducer or newcomer.",
    "unknown-card": "No pending card has this hash (never lodged, cancelled, expired or already used).",
    "card-audience": "The acceptance must come from the newcomer hotkey named on the card.",
    "card-expired": "The card's life ended before this step; ask for a new card (before registering a new hotkey).",
    "not-registered": "The newcomer hotkey is not on the member list or its registration block is unknown.",
    "newcomer-coldkey-mismatch": "Name the coldkey the member list holds for the newcomer.",
    "too-late-after-registration": "The acceptance was filed after the deadline counted from the registration block.",
    "block-order": "Blocks must not go backwards in the register.",
    "rate-not-zero": "The share rate of the no-money layer is 0; any other value is refused.",
    "weak-card-id": "Make card_id from 16 random bytes (os.urandom); made-up ids are refused.",
    "history-missing": "The Clerk must pass the full member history (current and pruned members); without it nothing is filed.",
    "chain-read-missing": "The Clerk must pass its own finalized ChainRead; blocks never come from the filer.",
    "not-new-controller": "The newcomer's coldkey or operator group was already on the member list before the card; it is not a newcomer.",
    "clerk-unsigned": "Every chained entry must carry the Clerk's attestation (ROA-INTRO-CLERK/1) over exactly its fields.",
    "clerk-signer-missing": "Writes need the Clerk signer named in IntroParams (clerk, clerk_key_type).",
    "controller-conflict": "One coldkey is listed under two operator groups; the Clerk must fix the member list first.",
    "day-sealed": "That UTC day is closed (its day file is out); file on a later day.",
    "day-open": "A day file is written only after its UTC day has ended (chain day later than the file day).",
    "params-mismatch": "The file names other params than the ones the operator or reader pinned (Clerk key, params sha256).",
    "bad-checkpoint": "Every day file (empty days included) must carry the Clerk's signed checkpoint (ROA-INTRO-CHECKPOINT/1) over exactly that file.",
    "bad-seal": "The sealed-day watermark does not match the chained entries (an entry was added to a sealed day, or the seal head is wrong).",
    "not-durable": "A file or directory fsync failed; the step stopped. A file may already be visible under its final name but is not proven on disk: do not serve, move or announce it. Fix the disk, then re-run the same step for the same day on the same state file (never load another state).",
    "stage-not-private": "The mainnet export is written in a private stage folder outside the served folder (same file system) and only then moved in.",
    "bad-mainnet-public": "The mainnet public file must be the pinned Clerk's signed file (ROA-INTRO-MAINNET/1) for the pinned netuid, genesis and params sha256.",
    "bad-day-chain": "The daily files are missing, out of order, or do not chain (previous_sha256, head, counts, entries).",
}


class IntroError(RoaError):
    """A refusal with a stable code (see REFUSAL_CODES)."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in REFUSAL_CODES:
            raise ValueError(f"unknown refusal code {code!r}")
        self.code = code
        self.remedy = REFUSAL_CODES[code]
        super().__init__(f"{code}: {detail or self.remedy}")
