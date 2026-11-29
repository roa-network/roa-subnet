"""What the public sees: allow-lists, the ballot secrecy rule, and simple checks.

Every function here takes parsed JSON and returns plain JSON. None of them reads a
file or a key. A field that is not on an allow-list is dropped and counted, so a
reader can see that something was held back without seeing what.

The shapes follow what the code publishes. Tests keep each list equal to the code's:
- citizens: Registry.public_list() (roa.registry.store);
- scores:   DayScore.to_dict() (roa.validator.scoring);
- weights:  DayResult.to_gazette() (roa.validator.ranking);
- ballots:  before the count the sealed part of Tally.to_dict(); after the count ONLY the
            aggregate of Tally.public_dict() (roa.governance.tally; #6351 E4, #6400:
            no ballot row, voter, line or choice is ever served after the count), with the week's record,
            MondayRecord.to_dict() (roa.governance.proposals);
- ledger:   roa.treasury.public.ledger_month(), whose entries are
            Entry.public_dict() (roa.treasury.ledger) plus the entry's hash;
- treasury: roa.treasury.public.daily_statement().
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from roa.api.store import BadPublication
from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.governance import sealed_vote as SV
from roa.common.money import cents_to_usd_text

U16_MAX = 65_535
SEATS = 12
LADDER_TOP = 16

CITIZEN_FIELDS = (
    "citizen_number",
    "hotkey",
    "uid",
    "oath_block",
    "operator_pseudonym",
    "founder_run",
    "has_vote",
    "suspended",
    "form_hashes",
)
SCORE_FIELDS = ("hotkey", "v", "c", "d", "s", "factor", "q", "rest_day")
RANKING_FIELDS = (
    "rank",
    "hotkey",
    "uid",
    "q",
    "v",
    "eligible",
    "founder_run",
    "seat",
    "skipped_by_limit",
    "share",
    "share_exact",
    "units",
)
GAZETTE_FIELDS = (
    "netuid",
    "day",
    "status",
    "owner_uid",
    "seats",
    "empty_seats",
    "owner_share",
    "owner_share_exact",
    "owner_units",
    "removal_order",
    "founder_run_unit_share",
    "vector_sha256",
    # Added at integration: where the day's frozen evidence is, and where its hash
    # sits on the chain (the head of the anchoring hotkey's hash chain, see /v1/anchors).
    "evidence_sha256",
    "anchor_address",
    "anchor_head",
    "anchor_block",
)
VECTOR_FIELDS = ("netuid", "day", "version_key", "uids", "units")
#: The top-level fields of a day's evidence file (roa.validator.daily.TOP_FIELDS; a test
#: keeps the two lists equal). The file is served whole or not at all, because its hash
#: is on the chain: dropping a field would change the hash a reader computes.
EVIDENCE_FIELDS = (
    "schema",
    "netuid",
    "day",
    "day_number",
    "founding_period",
    "owner_uid",
    "version_key",
    "params",
    "params_sha256",
    "board",
    "citizens",
    "tasks",
    "work",
    "liveness",
    "previous_evidence_sha256",
)
ANCHOR_PAYLOAD_FIELDS = ("kind", "netuid", "week_of", "document_sha256", "merkle_root", "leaves")
ANCHOR_ENTRY_FIELDS = ("payload", "head", "block")
#: Shown for every ballot, sealed or open: where it sits on the chain.
#: "head" is the hash-chain head the ballot was committed with; "sealed_sha256" is
#: the hash of the encrypted ballot. Names follow BallotRecord.to_dict().
BALLOT_SEALED_FIELDS = ("hotkey", "commit_block", "reveal_round", "sealed_sha256", "head")
#: Shown only after the count.
BALLOT_OPEN_FIELDS = ("line", "choices", "valid", "void_reason", "advisory")
#: Vote-level facts, shown at any time. Names follow Tally.to_dict().
VOTE_FIELDS = (
    "vote_id",
    "status",
    "week_of",
    "netuid",
    "reveal_round",
    "record_sha256",
    "ballots_root",
    "ballots_sent",
    "ballots_not_opened",
    "rerun",
    "tally_sha256",
    "anchor_block",
    # Tally.public_dict() (aggregate only, an owner ruling)
    "ballots_valid",
    "void_counts",
    "duplicates_ignored",
    "audit_sha256",
    "aggregate_only",
)
#: The names of Tally.public_dict() besides results (and duplicates_ignored, which is there only
#: when above 0, an owner ruling): the published tally's hash is taken over these, results and, when
#: present, duplicates_ignored. duplicates_ignored counts every later commitment inside the window,
#: also the same hash sent again in a later block (R6; decided, an owner ruling). It is served only for a
#: counted vote (R6).
PUBLIC_TALLY_FIELDS = (
    "record_sha256",
    "week_of",
    "netuid",
    "reveal_round",
    "ballots_root",
    "audit_sha256",
    "ballots_sent",
    "ballots_valid",
    "ballots_not_opened",
    "void_counts",
    "rerun",
    "aggregate_only",
)
#: One row per proposal, shown only after the count. Names follow ProposalResult.to_dict().
RESULT_FIELDS = (
    "number",
    "kind",
    "yes",
    "no",
    "abstain",
    "valid_ballots",
    "roll_size",
    "advisory_yes",
    "advisory_no",
    "advisory_abstain",
    "threshold_met",
    "turnout_met",
    "outcome",
)
#: The week's record, written on Monday: MondayRecord.to_dict(). Its hash is in the vote
#: ("record_sha256") and on the chain, so it is served whole or not at all.
RECORD_FIELDS = (
    "netuid",
    "week_of",
    "proposals",
    "roll_root",
    "roll_size",
    "roll_block",
    "reveal_round",
    "window_first_block",
    "window_last_block",
    "founder_run_count",
    "founding_period",
)
#: Added with the founding-period floor of 5 independent operators; older records lack it.
RECORD_OPTIONAL_FIELDS = ("independent_operators",)
PROPOSAL_REF_FIELDS = ("number", "sha256", "kind")
#: Fix pass 4 (CG4-2): a proposal kind is a few plain words ("law", "weekly budget",
#: "amendment of the Constitution"): letters only, a capital only as a word's first letter,
#: at most 8 words and 64 characters. An address (digits, capitals inside a word) never fits,
#: so a record that carries one in "kind" is withheld.
PROPOSAL_KIND_PATTERN = re.compile(r"^[A-Za-z][a-z]*(?: [A-Za-z][a-z]*){0,7}$")
PROPOSAL_KIND_MAX_CHARS = 64
#: The fields the tally's hash covers in the older private form (Tally.to_dict() before the
#: aggregate-only form, an owner ruling): read only for a file in that form.
TALLY_FIELDS = (
    "record_sha256",
    "week_of",
    "netuid",
    "reveal_round",
    "ballots",
    "ballots_root",
    "results",
    "ballots_sent",
    "ballots_not_opened",
    "rerun",
)
#: One entry of the public ledger: Entry.public_dict() (roa.treasury.ledger) plus its
#: hash. The Entity's own copy, Entry.to_dict(), also holds "private_note" and
#: "signer_name". They are not on this list, so they are never served.
LEDGER_ENTRY_FIELDS = (
    "number",
    "time",
    "block",
    "block_hash",
    "extrinsic_hash",
    "wallet_role",
    "wallet_address",
    "asset",
    "amount",
    "price",
    "usd_cents",
    "usd",
    "category",
    "authority",
    "signer_role",
    "note",
    "postings",
    "previous_hash",
    "corrects",
    "hash",
)
#: The fields an entry's hash covers: every public field except the hash itself.
LEDGER_HASHED_FIELDS = tuple(name for name in LEDGER_ENTRY_FIELDS if name != "hash")
LEDGER_POSTING_FIELDS = ("account", "cents", "asset", "units")
#: A price with the readings it was made from: PriceSnapshot.to_dict() (roa.treasury.prices).
PRICE_FIELDS = ("asset", "block", "time", "readings", "price_usd", "rule", "flags")
PRICE_READING_FIELDS = ("source", "price_usd", "time", "feed_block")
#: One month of the ledger: roa.treasury.public.ledger_month(), with the month and the currency.
#: "head_hash" is optional: the hash of the newest entry of the whole ledger when the file was written.
LEDGER_FIELDS = ("month", "currency", "accounts", "opening_hash", "closing_hash", "head_hash")
#: The hash "before the first entry" of the ledger (roa.treasury.ledger.GENESIS_HASH).
LEDGER_GENESIS_HASH = "0" * 64
#: The daily statement: roa.treasury.public.daily_statement(), with the currency.
TREASURY_FIELDS = (
    "time",
    "day",
    "block",
    "currency",
    "prices",
    "holdings",
    "liquid_treasury_cents",
    "liquid_treasury_usd",
    "locked_alpha_cents",
    "locked_alpha_usd",
    "single_payment_limit_cents",
    "week",
    "income",
    "ledger",
)
HOLDING_FIELDS = (
    "account",
    "asset",
    "units",
    "basis",
    "unit_price_usd",
    "valuation",
    "locked",
    "label",
    "flags",
    "value_cents",
    "value_usd",
)
#: AlphaValuation.to_dict() (roa.treasury.prices).
VALUATION_FIELDS = (
    "units",
    "spot_price_tao",
    "tao_usd",
    "mark_value_cents",
    "exit_tao",
    "exit_value_cents",
    "locked",
    "label",
)
#: WeeklyBudget.to_dict() (roa.treasury.buyback).
WEEK_FIELDS = (
    "week_of",
    "income_cents",
    "carry_in_cents",
    "liquid_treasury_cents",
    "alpha_set_aside_cents",
    "other_set_aside_cents",
    "alpha_to_burn_cents",
    "welfare_alpha_cents",
    "market_purchase_cents",
    "welfare_other_cents",
    "buyback_cents",
    "welfare_cents",
    "carry_out_cents",
)
INCOME_FIELDS = ("first_time", "last_time", "streams", "total_cents")
STATEMENT_LEDGER_FIELDS = ("entries", "head_hash")
META_FIELDS = (
    "netuid",
    "network",
    "updated_utc",
    "scorer_version",
    "parameters_sha256",
    "constitution_sha256",
    "judge_schedule_sha256",
    "source",
    # Added at integration, for the one-command demo: a reader must be able to tell a
    # demonstration from the Republic's own records without looking at anything else.
    "demo",
    "mode",
    "banner",
    "genesis_hash",
)

SCORE_LEGEND = {
    "v": "value: rank of the citizen's verified US-dollar contribution over 30 days (weight 0.70)",
    "c": "commons: rank of the citizen's commons points over 7 days (weight 0.15)",
    "d": "civic duty: share of duties met over 14 days (weight 0.15)",
    "s": "day score: 0.70 v + 0.15 c + 0.15 d",
    "factor": "penalty factor applied that day",
    "q": "smoothed score used for the ranking",
}

VOTE_COUNTED = "counted"


def pick(row: Any, allowed: Iterable[str]) -> tuple[dict[str, Any], int]:
    """Keep the allowed fields of one row. Returns the row and how many fields were dropped."""
    if not isinstance(row, Mapping):
        return {}, 0
    allowed = tuple(allowed)
    kept = {name: row[name] for name in allowed if name in row}
    return kept, len(set(row) - set(allowed))


def pick_rows(rows: Any, allowed: Iterable[str]) -> tuple[list[dict[str, Any]], int]:
    allowed = tuple(allowed)
    result, dropped = [], 0
    for row in rows if isinstance(rows, list) else []:
        kept, extra = pick(row, allowed)
        result.append(kept)
        dropped += extra
    return result, dropped


def citizens_view(data: Any) -> dict[str, Any]:
    rows, dropped = pick_rows(data.get("citizens") if isinstance(data, Mapping) else None, CITIZEN_FIELDS)
    return {"as_of": data.get("as_of") if isinstance(data, Mapping) else None, "count": len(rows), "citizens": rows, "fields_withheld": dropped}


def scores_view(data: Any) -> dict[str, Any]:
    rows, dropped = pick_rows(data.get("scores") if isinstance(data, Mapping) else None, SCORE_FIELDS)
    return {
        "day": data.get("day") if isinstance(data, Mapping) else None,
        "count": len(rows),
        "legend": SCORE_LEGEND,
        "scores": rows,
        "fields_withheld": dropped,
    }


def check_weights(gazette: Mapping[str, Any]) -> dict[str, bool | None]:
    """Checks anyone can repeat on a published weight vector. None means "could not be checked".

    They follow the scoring law and the rank ladder: the twelve seats carry the large
    entries (the largest is 65,535 units); every citizen outside the seats carries 17
    units, except the sixteen lowest-ranked, who carry 16 down to 1,
    so the lowest-ranked citizen has the smallest entry and is removed first.
    """
    checks: dict[str, bool | None] = {
        "vector_hash_matches": None,
        "uids_ascending_and_unique": None,
        "units_between_1_and_65535": None,
        "largest_entry_is_65535": None,
        "ranking_matches_vector": None,
        "at_most_12_seats": None,
        "ladder_matches_rule": None,
        "lowest_ranked_has_smallest_entry": None,
    }
    vector = gazette.get("vector")
    ranking = gazette.get("ranking")
    if not isinstance(vector, Mapping) or not isinstance(vector.get("uids"), list) or not isinstance(vector.get("units"), list):
        return checks
    uids, units = vector["uids"], vector["units"]
    whole = all(isinstance(x, int) and not isinstance(x, bool) for x in list(uids) + list(units))
    if not whole or len(uids) != len(units):
        checks["uids_ascending_and_unique"] = False
        checks["units_between_1_and_65535"] = False
        return checks
    try:
        checks["vector_hash_matches"] = hash_canonical({name: vector[name] for name in VECTOR_FIELDS if name in vector}) == gazette.get("vector_sha256")
    except TypeError:
        checks["vector_hash_matches"] = False
    checks["uids_ascending_and_unique"] = list(uids) == sorted(set(uids))
    checks["units_between_1_and_65535"] = all(1 <= unit <= U16_MAX for unit in units)
    checks["largest_entry_is_65535"] = bool(units) and max(units) == U16_MAX
    if not isinstance(ranking, list) or not all(isinstance(row, Mapping) for row in ranking):
        return checks
    by_uid = dict(zip(uids, units))
    try:
        ordered = sorted(ranking, key=lambda row: row["rank"])
        checks["ranking_matches_vector"] = all(by_uid.get(row["uid"]) == row["units"] for row in ordered)
        seats = [row for row in ordered if row.get("seat") is not None]
        outside = [row for row in ordered if row.get("seat") is None]
        checks["at_most_12_seats"] = len(seats) <= SEATS
        count = len(outside)
        checks["ladder_matches_rule"] = all(
            row["units"] == (count - index if count - index <= LADDER_TOP else LADDER_TOP + 1)
            for index, row in enumerate(outside)
        )
        if outside:
            smallest_overall = min(row["units"] for row in ordered)
            checks["lowest_ranked_has_smallest_entry"] = outside[-1]["units"] == 1 == smallest_overall and all(
                seat["units"] > max(row["units"] for row in outside) for seat in seats
            )
        else:
            checks["lowest_ranked_has_smallest_entry"] = True
    except (KeyError, TypeError):
        checks["ranking_matches_vector"] = False
    return checks


def weights_view(data: Any) -> dict[str, Any]:
    gazette = data if isinstance(data, Mapping) else {}
    head, _ = pick(gazette, GAZETTE_FIELDS)
    dropped = len(set(gazette) - set(GAZETTE_FIELDS) - {"schema", "vector", "ranking"})
    vector, dropped_vector = pick(gazette.get("vector"), VECTOR_FIELDS)
    ranking, dropped_rows = pick_rows(gazette.get("ranking"), RANKING_FIELDS)
    return {
        **head,
        "vector": vector,
        "ranking": ranking,
        "checks": check_weights(gazette),
        "fields_withheld": dropped + dropped_vector + dropped_rows,
    }


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def record_view(record: Any) -> dict[str, Any] | None:
    """The week's record if it has exactly the fields of one, else None (served whole or not at all)."""
    inner = record.get("record") if isinstance(record, Mapping) else None
    if not isinstance(inner, Mapping) or not set(RECORD_FIELDS) <= set(inner) <= set(RECORD_FIELDS) | set(RECORD_OPTIONAL_FIELDS):
        return None
    proposals = inner.get("proposals")
    if not isinstance(proposals, list) or not all(isinstance(row, Mapping) and set(row) == set(PROPOSAL_REF_FIELDS) for row in proposals):
        return None
    # Fix pass 4 (CG4-2): the free-text fields have fixed formats. sha256 is 64 lower-case hex,
    # kind a short lower-case word, number a whole number. A record that breaks one is withheld.
    for row in proposals:
        if not is_sha256_hex(row.get("sha256")) or not isinstance(row.get("kind"), str)                 or len(row["kind"]) > PROPOSAL_KIND_MAX_CHARS or not PROPOSAL_KIND_PATTERN.match(row["kind"]) \
                or not _whole(row.get("number")):
            return None
    return {**inner, "proposals": [dict(row) for row in proposals]}


def ballots_view(data: Any, record: Any = None) -> dict[str, Any]:
    """One vote. Until it is counted, only the sealed part of each ballot is shown.

    'record' is the week's record file (votes/<id>/record.json) when it is published.
    Two checks anyone can repeat: the record's hash is the one the vote names, and,
    after the count, the tally's hash is the hash of the tally as served here.
    """
    vote = data if isinstance(data, Mapping) else {}
    head, _ = pick(vote, VOTE_FIELDS)
    counted = vote.get("status") == VOTE_COUNTED
    # an owner ruling (R5-06): duplicates_ignored is checked whenever it is present, whatever the status and
    # whatever else the file holds: a whole number above 0, else the file is refused, so a 0, a
    # negative number, text, true or a list of voters never reaches the served head.
    if "duplicates_ignored" in vote and not (_whole(vote["duplicates_ignored"]) and vote["duplicates_ignored"] > 0):
        raise BadPublication("duplicates_ignored must be a whole number above 0 when present")
    # Before the count only the sealed part exists for the public, whatever the file holds.
    ballots, dropped = pick_rows(vote.get("ballots"), BALLOT_SEALED_FIELDS + BALLOT_OPEN_FIELDS)
    # Fix pass 3 (CG3-1): every voter hotkey the file names, read BEFORE any row is held back,
    # so the served aggregate can be checked against them.
    voter_hotkeys = sorted(
        {row["hotkey"] for row in (vote.get("ballots") if isinstance(vote.get("ballots"), list) else []) if isinstance(row, Mapping) and isinstance(row.get("hotkey"), str)}
    )
    results: list[dict[str, Any]] | None = None
    checks: dict[str, bool | None] = {"record_hash_matches": None, "tally_hash_matches": None}
    void_total: int | None = None
    if counted:
        # Fix pass 3 (CG3-1): a counted vote is served only in its aggregate-only form. A file
        # without aggregate_only: true is refused (fail closed), never served unchecked.
        if vote.get("aggregate_only") is not True:
            raise BadPublication("a counted vote is published only in its aggregate-only form (aggregate_only: true)")
        results, dropped_results = pick_rows(vote.get("results"), RESULT_FIELDS)
        dropped += dropped_results
        if isinstance(vote.get("tally_sha256"), str):
            try:
                if all(name in vote for name in PUBLIC_TALLY_FIELDS):
                    tally = {name: vote[name] for name in PUBLIC_TALLY_FIELDS}
                    tally.update(results=results)
                    if "duplicates_ignored" in vote:  # an owner ruling: optional, present only when > 0 (checked above)
                        tally["duplicates_ignored"] = vote["duplicates_ignored"]
                    checks["tally_hash_matches"] = hash_canonical(tally) == vote["tally_sha256"]
                elif all(name in vote for name in TALLY_FIELDS):  # a file in the older private form
                    tally = {name: vote[name] for name in TALLY_FIELDS}
                    tally.update(ballots=ballots, results=results)
                    checks["tally_hash_matches"] = hash_canonical(tally) == vote["tally_sha256"]
                    if "duplicates_ignored" in vote:
                        # R6 (review R6-B1): the older form predates an owner ruling and its hash never covers
                        # duplicates_ignored, so a file that adds the number cannot be checked: failed.
                        checks["tally_hash_matches"] = False
            except TypeError:
                checks["tally_hash_matches"] = False
        # Fix pass 4 (CG4-1): the aggregate form always carries void_counts (Tally.public_dict).
        # Without it, or with a count that is not a whole number, the file is refused: an unknown
        # void count is never shown as 0.
        void_counts = vote.get("void_counts")
        if not isinstance(void_counts, Mapping) or not all(_whole(n) and n >= 0 for n in void_counts.values()):
            raise BadPublication("a counted vote must carry its void ballots as whole-number counts (void_counts)")
        void_total = sum(void_counts.values())
        # an owner ruling: after the count only the aggregate is served. Ballot rows that a
        # file still holds are counted above and then held back, every one of them.
        dropped += len(ballots)
        ballots = []
    else:
        # Fix pass 3 (CG3-1): open fields a file holds before the count are hidden AND counted.
        dropped += sum(1 for row in ballots for name in BALLOT_OPEN_FIELDS if name in row)
        ballots = [{name: row[name] for name in BALLOT_SEALED_FIELDS if name in row} for row in ballots]
        # R6 (review R6-B2, review R6-12, review): the number of ignored later ballots is served
        # only for a counted vote. Before the count it is held back and counted, never shown (its
        # value was checked above in any status).
        if "duplicates_ignored" in head:
            del head["duplicates_ignored"]
            dropped += 1
    week_record = record_view(record)
    if record is not None and week_record is None:
        dropped += 1
    if week_record is not None:
        try:
            checks["record_hash_matches"] = hash_canonical(week_record) == vote.get("record_sha256")
        except TypeError:
            checks["record_hash_matches"] = False
    served = {
        **head,
        "ballots_are_public": False,
        "counted": counted,
        "ballots_void": void_total,
        "note": "Only the aggregate is published after the count; no ballot is ever made public." if counted else "This vote is not counted yet. Choices are sealed until the count.",
        "count": len(ballots),
        "ballots": ballots,
        "results": results,
        "record": week_record,
        "checks": checks,
        "fields_withheld": dropped,
    }
    if counted:
        # Fix pass 3 (CG3-1) + fix pass 4 (CG4-2): aggregate-only is asserted over the WHOLE
        # served document - head, results, the week's record, checks - with every voter hotkey
        # as a sensitive value. The only key skipped by name is the ballot list, which is
        # always empty after the count (asserted here).
        if served["ballots"]:
            raise BadPublication("refused: a counted vote serves no ballot rows")
        try:
            SV.assert_aggregate_only({key: value for key, value in served.items() if key != "ballots"}, voter_hotkeys)
        except SV.SealedVoteError:
            raise BadPublication("refused: the counted vote names a voter") from None
    return served


def price_view(price: Any) -> tuple[dict[str, Any] | None, int]:
    """One price snapshot with its readings. Returns the snapshot and how many fields were dropped."""
    if not isinstance(price, Mapping):
        return None, 0
    kept, dropped = pick(price, PRICE_FIELDS)
    if "readings" in kept:
        kept["readings"], lost = pick_rows(kept["readings"], PRICE_READING_FIELDS)
        dropped += lost
    return kept, dropped


def ledger_entry_view(row: Any) -> tuple[dict[str, Any], int]:
    """One ledger entry with its postings and its price, each through its own allow-list."""
    kept, dropped = pick(row, LEDGER_ENTRY_FIELDS)
    if "postings" in kept:
        kept["postings"], lost = pick_rows(kept["postings"], LEDGER_POSTING_FIELDS)
        dropped += lost
    if kept.get("price") is not None:
        kept["price"], lost = price_view(kept["price"])
        dropped += lost
    return kept, dropped


def check_ledger(ledger: Mapping[str, Any], entries: list[dict[str, Any]]) -> dict[str, bool | None]:
    """Checks anyone can repeat on one month of the public ledger. None means "could not be checked".

    'entries' are all the month's entries after the allow-list. An entry's hash is the
    SHA-256 of its other fields in canonical JSON. Each entry names the hash of the
    entry before it, and the month opens on the hash the month before closed on (64
    zeros before entry 1). Every entry is double-entry: its postings add up to zero,
    and its US dollar value is the sum of its positive postings.
    """
    checks: dict[str, bool | None] = {
        "entries_are_of_this_month": None,
        "numbers_run_without_gaps": None,
        "every_entry_hash_matches": None,
        "hash_chain_holds": None,
        "closing_hash_matches": None,
        "every_entry_balances": None,
        "usd_matches_postings": None,
        "accounts_are_listed": None,
    }
    opening, closing = ledger.get("opening_hash"), ledger.get("closing_hash")
    if not entries:
        if opening is not None or closing is not None:
            checks["closing_hash_matches"] = opening == closing
        return checks
    month = ledger.get("month")
    if isinstance(month, str):
        # The first entry is of this month. A later one may carry an earlier time (a
        # correction is filed with the entry before it), never a later month.
        times = [row.get("time") if isinstance(row.get("time"), str) else "9" for row in entries]
        checks["entries_are_of_this_month"] = times[0][:7] == month and all(time[:7] <= month for time in times)
    numbers = [row.get("number") for row in entries]
    checks["numbers_run_without_gaps"] = (
        all(_whole(number) for number in numbers) and numbers[0] >= 1 and numbers == list(range(numbers[0], numbers[0] + len(numbers)))
    )
    hashes = True
    for row in entries:
        try:
            hashes = hashes and set(row) == set(LEDGER_ENTRY_FIELDS) and hash_canonical({name: row[name] for name in LEDGER_HASHED_FIELDS}) == row["hash"]
        except (TypeError, ValueError):
            hashes = False
    checks["every_entry_hash_matches"] = hashes
    previous = opening if opening is not None else entries[0].get("previous_hash")
    chain = numbers[0] != 1 or previous == LEDGER_GENESIS_HASH
    for row in entries:
        chain = chain and isinstance(row.get("hash"), str) and row.get("previous_hash") == previous
        previous = row.get("hash")
    checks["hash_chain_holds"] = chain
    if closing is not None:
        checks["closing_hash_matches"] = closing == entries[-1].get("hash")
    accounts = ledger.get("accounts") if isinstance(ledger.get("accounts"), Mapping) else None
    balances, usd, listed = True, True, True
    for row in entries:
        postings = row.get("postings") if isinstance(row.get("postings"), list) else []
        cents = [posting.get("cents") for posting in postings]
        if len(postings) < 2 or not all(_whole(value) for value in cents):
            balances = usd = False
            continue
        balances = balances and sum(cents) == 0
        positive = sum(value for value in cents if value > 0)
        usd = usd and row.get("usd_cents") == positive and row.get("usd") == cents_to_usd_text(positive)
        if accounts is not None:
            listed = listed and all(posting.get("account") in accounts for posting in postings)
    checks["every_entry_balances"] = balances
    checks["usd_matches_postings"] = usd
    checks["accounts_are_listed"] = listed if accounts is not None else None
    return checks


def ledger_view(data: Any, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    """One month of the public ledger, paged. The checks cover the whole month, not the page."""
    ledger = data if isinstance(data, Mapping) else {}
    head, _ = pick(ledger, LEDGER_FIELDS)
    dropped = len(set(ledger) - set(LEDGER_FIELDS) - {"schema", "entries"})
    if "accounts" in head:
        accounts = head["accounts"] if isinstance(head["accounts"], Mapping) else {}
        head["accounts"] = {name: kind for name, kind in accounts.items() if isinstance(name, str) and isinstance(kind, str)}
    entries: list[dict[str, Any]] = []
    for row in ledger.get("entries") if isinstance(ledger.get("entries"), list) else []:
        kept, lost = ledger_entry_view(row)
        entries.append(kept)
        dropped += lost
    return {
        **head,
        "unit": "US cents (whole numbers); amounts, units and prices are decimal text",
        "total_entries": len(entries),
        "first_number": entries[0].get("number") if entries else None,
        "last_number": entries[-1].get("number") if entries else None,
        "offset": offset,
        "limit": limit,
        "entries": entries[offset : offset + limit],
        "checks": check_ledger(head, entries),
        "fields_withheld": dropped,
    }


def check_treasury(statement: Mapping[str, Any]) -> dict[str, bool | None]:
    """Checks anyone can repeat on a daily statement. None means "could not be checked".

    The liquid treasury is the sum of the holdings that are not locked; the locked
    reserve is the sum of those that are. The largest single payment is 0.5% of the
    liquid treasury, with a floor of USD 250. The week's budget is worked out again
    from its own inputs with the Treasury's rule (roa.treasury.buyback.weekly_budget).
    """
    checks: dict[str, bool | None] = {
        "holdings_add_up_to_liquid": None,
        "holdings_add_up_to_locked": None,
        "usd_texts_match_cents": None,
        "single_payment_limit_follows_rule": None,
        "week_budget_recomputes": None,
        "income_adds_up": None,
    }
    holdings = statement.get("holdings") if isinstance(statement.get("holdings"), list) else None
    liquid, locked = statement.get("liquid_treasury_cents"), statement.get("locked_alpha_cents")
    if holdings is not None and all(_whole(row.get("value_cents")) and isinstance(row.get("locked"), bool) for row in holdings):
        if _whole(liquid):
            checks["holdings_add_up_to_liquid"] = sum(row["value_cents"] for row in holdings if not row["locked"]) == liquid
        if _whole(locked):
            checks["holdings_add_up_to_locked"] = sum(row["value_cents"] for row in holdings if row["locked"]) == locked
        texts = all(row.get("value_usd") == cents_to_usd_text(row["value_cents"]) for row in holdings)
        for cents, name in ((liquid, "liquid_treasury_usd"), (locked, "locked_alpha_usd")):
            texts = texts and _whole(cents) and statement.get(name) == cents_to_usd_text(cents)
        checks["usd_texts_match_cents"] = texts
    elif holdings is not None:
        checks["holdings_add_up_to_liquid"] = checks["holdings_add_up_to_locked"] = checks["usd_texts_match_cents"] = False
    if _whole(liquid) and liquid >= 0 and statement.get("single_payment_limit_cents") is not None:
        from roa.treasury.buyback import single_payment_limit_cents  # the Treasury's own rule

        checks["single_payment_limit_follows_rule"] = statement["single_payment_limit_cents"] == single_payment_limit_cents(liquid)
    week = statement.get("week")
    if isinstance(week, Mapping):
        from roa.treasury.buyback import weekly_budget

        try:
            again = weekly_budget(
                week_of=week["week_of"],
                income_cents=week["income_cents"],
                carry_in_cents=week["carry_in_cents"],
                liquid_treasury_cents=week["liquid_treasury_cents"],
                alpha_set_aside_cents=week["alpha_set_aside_cents"],
                other_set_aside_cents=week["other_set_aside_cents"],
            ).to_dict()
            checks["week_budget_recomputes"] = again == dict(week)
        except Exception:  # the published inputs break the rule: the check fails, the answer still goes out
            checks["week_budget_recomputes"] = False
    income = statement.get("income")
    if isinstance(income, Mapping):
        streams = income.get("streams")
        checks["income_adds_up"] = (
            isinstance(streams, Mapping) and all(_whole(value) for value in streams.values()) and sum(streams.values()) == income.get("total_cents")
        )
    return checks


def treasury_view(data: Any) -> dict[str, Any]:
    """The daily statement: holdings, the liquid treasury, the week's budget, the ledger's newest hash."""
    statement = data if isinstance(data, Mapping) else {}
    head, _ = pick(statement, TREASURY_FIELDS)
    dropped = len(set(statement) - set(TREASURY_FIELDS) - {"schema"})
    prices: dict[str, Any] = {}
    raw_prices = head.get("prices")
    for asset in sorted(raw_prices) if isinstance(raw_prices, Mapping) else ():
        kept, lost = price_view(raw_prices[asset])
        dropped += lost
        if kept is not None and isinstance(asset, str):
            prices[asset] = kept
    head["prices"] = prices
    holdings: list[dict[str, Any]] = []
    for row in head.get("holdings") if isinstance(head.get("holdings"), list) else []:
        kept, lost = pick(row, HOLDING_FIELDS)
        dropped += lost
        if isinstance(kept.get("valuation"), Mapping):
            kept["valuation"], lost = pick(kept["valuation"], VALUATION_FIELDS)
            dropped += lost
        holdings.append(kept)
    head["holdings"] = holdings
    for name, allowed in (("week", WEEK_FIELDS), ("income", INCOME_FIELDS), ("ledger", STATEMENT_LEDGER_FIELDS)):
        if isinstance(head.get(name), Mapping):
            head[name], lost = pick(head[name], allowed)
            dropped += lost
        else:
            head[name] = None
    return {
        **head,
        "unit": "US cents (whole numbers); amounts, units and prices are decimal text",
        "checks": check_treasury(head),
        "fields_withheld": dropped,
    }


def meta_view(data: Any) -> dict[str, Any]:
    kept, _ = pick(data, META_FIELDS)
    return kept


def evidence_ok(data: Any) -> bool:
    """True when the file has exactly the fields of an evidence file."""
    return isinstance(data, Mapping) and set(data) == set(EVIDENCE_FIELDS) and data.get("schema") == "roa.evidence/1"


def anchors_view(data: Any) -> dict[str, Any]:
    """The public list of anchors: each entry's payload, the head after it, and its block."""
    log = data if isinstance(data, Mapping) else {}
    entries: list[dict[str, Any]] = []
    dropped = len(set(log) - {"schema", "netuid", "anchor_address", "entries"})
    raw = log.get("entries")
    for item in raw if isinstance(raw, list) else []:
        entry, lost = pick(item, ANCHOR_ENTRY_FIELDS)
        payload, lost_inside = pick(entry.get("payload"), ANCHOR_PAYLOAD_FIELDS)
        entry["payload"] = payload
        entries.append(entry)
        dropped += lost + lost_inside
    return {
        "netuid": log.get("netuid"),
        "anchor_address": log.get("anchor_address"),
        "count": len(entries),
        "head": entries[-1].get("head") if entries else None,
        "entries": entries,
        "fields_withheld": dropped,
    }