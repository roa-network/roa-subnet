"""The six answers the website reads, built from the published records.

The website (web/app.js) reads six paths below one base
address: citizens, scores, weights, ballots, ledger and treasury. Each is a display
view: it joins several published files into the shape a page draws, over a window of
days. The records themselves are at /v1/...; these views are at /v1/site/..., so the
website's base address is "<this service>/v1/site". web/API-CONTRACT.md lists every
field and where it comes from.

Rules of this module

- A view is built only from what the allow-lists of roa.api.views let through. It
  cannot show a field the record routes would not show, and before a count it cannot
  show a choice.
- Only final Gazettes are used. A draft is at /v1/weights?day=...; the days left out
  are named in "draft_days".
- A figure the published records do not carry is left out, and "not_published" names
  it. Nothing is estimated.
- Numbers here are JSON numbers, because the pages draw them: US dollars with two
  decimals, shares between 0 and 1. They are made from the whole cents and the decimal
  text of the records. Nothing in these answers is hashed. To check a figure, take a
  file named in "sources" and read it at its /v1/ route.
- Like the rest of roa.api: read-only, no key, no connection to a chain.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Optional

from roa.api import views
from roa.api.store import BadPublication, Document, NotPublished, PublishStore, refuse_bad_manifest
from roa.common.config import MAINNET_GENESIS_HASH

WINDOW_DAYS = 30
MAX_WEEKS = 12
LEDGER_MONTHS = 2
MAX_LEDGER_ENTRIES = 500

LABEL_LIVE = "LIVE"
LABEL_REHEARSAL = "REHEARSAL"
LABEL_DEMO = "DEMO"
LABEL_SIMULATION = "SIMULATION"

#: The words of the tally that the website knows under another name.
OUTCOME_WORDS = {"keeper_decides": "to-keeper"}
ALPHA = "ALPHA"  # roa.treasury.prices.ASSET_ALPHA; a test keeps the two equal
BUDGET_RULE = (
    "Every unit that enters the Treasury is split at the next daily close: 50% to the Buyback account "
    "(alpha burned) and 50% to the Miner Welfare Fund (held; spent only by its own vote). There is no "
    "operations half (documents 12 and 13)."
)

CITIZENS_NOT_PUBLISHED = (
    "block",
    "capacity",
    "citizens[].name",
    "citizens[].self_funded",
    "citizens[].oath_day",
    "citizens[].registered_day",
    "citizens[].protected",
    "others",
    "former",
)
WEIGHTS_NOT_PUBLISHED = ("chain_match",)
BALLOTS_NOT_PUBLISHED = (
    "weeks[].ballot_day",
    "weeks[].count_day",
    "weeks[].measures[].title",
    "weeks[].measures[].summary",
    "weeks[].measures[].poll",
    "weeks[].measures[].in_force",
    "weeks[].measures[].keeper",
)
LEDGER_NOT_PUBLISHED = ("entries[].drand_round",)
TREASURY_NOT_PUBLISHED = ("vault_capacity_hint", "vault_series[].usd", "buybacks")

_EVERY_ENTRY = 10**9  # a page size no month reaches: the whole month
_DECIMAL = re.compile(r"^-?\d{1,30}(\.\d{1,30})?$")
_HASH = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def number(value: Any) -> Optional[float]:
    """A JSON number from a whole number or from decimal text. None for anything else."""
    if _whole(value):
        return value
    if isinstance(value, str) and _DECIMAL.match(value):
        return float(value) if "." in value else int(value)
    return None


def dollars(cents: Any) -> Optional[float]:
    """US dollars with two decimals from whole cents."""
    return cents / 100 if _whole(cents) else None


def _put(target: dict[str, Any], name: str, value: Any) -> None:
    """Set a field only when there is a value: a missing figure is left out, never filled."""
    if value is not None:
        target[name] = value


def _sha256(value: Any) -> Optional[str]:
    return "sha256:" + value if isinstance(value, str) and value else None


class _Sources:
    """The published files an answer was built from."""

    def __init__(self) -> None:
        self.documents: list[Document] = []

    def need(self, read: Callable[[], Document]) -> Document:
        document = refuse_bad_manifest(read())
        self.documents.append(document)
        return document

    def maybe(self, read: Callable[[], Document]) -> Optional[Document]:
        """A record that may not be published yet. A file that fails the manifest is still refused."""
        try:
            return self.need(read)
        except NotPublished:
            return None

    def finish(self, body: dict[str, Any], not_published: Any) -> dict[str, Any]:
        body["sources"] = [{"file": document.relative_path, "sha256": document.sha256} for document in self.documents]
        body["not_published"] = list(not_published)
        return body


def label(meta: Mapping[str, Any]) -> Optional[str]:
    """One of the four labels of the Dashboard Specification (rule R6), from the published meta record.

    The label follows the chain's first block, which the publishing side wrote into
    meta.json: LIVE only when it is the public network's. A simulation has no chain. A
    run of the one-command demo is DEMO whatever else it says. Any other chain is a
    REHEARSAL. With no first block on record there is no label, and the website prints
    UNLABELLED.
    """
    if meta.get("mode") == "sim":
        return LABEL_SIMULATION
    if meta.get("demo") is True:
        return LABEL_DEMO
    genesis = meta.get("genesis_hash")
    if not isinstance(genesis, str) or not _HASH.match(genesis):
        return None
    if genesis.lower().removeprefix("0x") == MAINNET_GENESIS_HASH.lower().removeprefix("0x"):
        return LABEL_LIVE
    return LABEL_REHEARSAL


def _ranking(document: Document) -> list[dict[str, Any]]:
    """The ranking rows of a Gazette, by rank, through the allow-list."""
    data = document.data if isinstance(document.data, Mapping) else {}
    rows, _ = views.pick_rows(data.get("ranking"), views.RANKING_FIELDS)
    rows = [row for row in rows if isinstance(row.get("hotkey"), str) and _whole(row.get("rank"))]
    return sorted(rows, key=lambda row: row["rank"])


def _final_days(store: PublishStore, sources: _Sources) -> tuple[list[tuple[str, Document]], list[str]]:
    """The last WINDOW_DAYS days whose Gazette is final, oldest first, and the draft days left out."""
    final: list[tuple[str, Document]] = []
    drafts: list[str] = []
    for day in store.days()[-(WINDOW_DAYS + 3) :]:
        try:
            document = refuse_bad_manifest(store.gazette(day))
        except NotPublished:
            continue  # the day has an evidence file and no Gazette yet
        if isinstance(document.data, Mapping) and document.data.get("status") == "final":
            final.append((day, document))
        else:
            drafts.append(day)
    final = final[-WINDOW_DAYS:]
    sources.documents.extend(document for _, document in final)
    return final, drafts


def _latest_final_day(store: PublishStore, sources: _Sources) -> tuple[Optional[str], list[str]]:
    """The newest day whose Gazette is final, and the newer days whose Gazette is still a draft."""
    drafts: list[str] = []
    for day in reversed(store.days()[-(WINDOW_DAYS + 3) :]):
        try:
            document = refuse_bad_manifest(store.gazette(day))
        except NotPublished:
            continue  # the day has an evidence file and no Gazette yet
        if isinstance(document.data, Mapping) and document.data.get("status") == "final":
            sources.documents.append(document)
            return day, sorted(drafts)
        drafts.append(day)
    return None, sorted(drafts)


# ----------------------------------------------------------------------------
# citizens
# ----------------------------------------------------------------------------


def citizens(store: PublishStore) -> dict[str, Any]:
    sources = _Sources()
    registry = views.citizens_view(sources.need(store.citizens).data)
    meta_document = sources.maybe(store.meta)
    meta = views.meta_view(meta_document.data) if meta_document is not None else {}
    day, drafts = _latest_final_day(store, sources)
    resting: set[str] = set()
    if day is not None:
        day_scores = sources.maybe(lambda: store.scores(day))
        if day_scores is not None:
            resting = {row.get("hotkey") for row in views.scores_view(day_scores.data)["scores"] if row.get("rest_day") is True}
    rows = []
    for row in registry["citizens"]:
        hotkey = row.get("hotkey")
        if not isinstance(hotkey, str):
            continue
        status = "suspended" if row.get("suspended") is True else ("rest" if hotkey in resting else "active")
        out: dict[str, Any] = {"hotkey": hotkey, "kind": "citizen", "status": status}
        for name, source in (
            ("uid", "uid"),
            ("citizen_number", "citizen_number"),
            ("operator", "operator_pseudonym"),
            ("founder_run", "founder_run"),
            ("has_vote", "has_vote"),
            ("oath_block", "oath_block"),
        ):
            _put(out, name, row.get(source))
        rows.append(out)
    body: dict[str, Any] = {"citizens": rows, "draft_days": drafts}
    _put(body, "label", label(meta))
    _put(body, "as_of", meta.get("updated_utc") or registry.get("as_of"))
    _put(body, "day", day)
    for name in ("netuid", "network", "banner"):
        _put(body, name, meta.get(name))
    missing = list(CITIZENS_NOT_PUBLISHED)
    if "label" not in body:
        missing.insert(0, "label")
    return sources.finish(body, missing)


# ----------------------------------------------------------------------------
# scores and weights
# ----------------------------------------------------------------------------


def scores(store: PublishStore) -> dict[str, Any]:
    sources = _Sources()
    final, drafts = _final_days(store, sources)
    count = len(final)
    history: dict[str, dict[str, list[Any]]] = {}
    for index, (_, document) in enumerate(final):
        for row in _ranking(document):
            entry = history.setdefault(row["hotkey"], {"q": [None] * count, "rank": [None] * count})
            entry["q"][index] = number(row.get("q"))
            entry["rank"][index] = row["rank"]
    latest: dict[str, dict[str, Any]] = {}
    if final:
        day, document = final[-1]
        day_scores = sources.maybe(lambda: store.scores(day))
        rows = views.scores_view(day_scores.data)["scores"] if day_scores is not None else []
        by_hotkey = {row.get("hotkey"): row for row in rows}
        for row in _ranking(document):
            score = by_hotkey.get(row["hotkey"], {})
            out: dict[str, Any] = {}
            for name in ("v", "c", "d", "s"):
                _put(out, name, number(score.get(name)))
            _put(out, "q", number(row.get("q")))
            out["rank"] = row["rank"]
            latest[row["hotkey"]] = out
    body = {"days": [day for day, _ in final], "latest": latest, "history": history, "draft_days": drafts}
    return sources.finish(body, ())


def weights(store: PublishStore) -> dict[str, Any]:
    sources = _Sources()
    final, drafts = _final_days(store, sources)
    body: dict[str, Any] = {"seats": [], "ladder": [], "history": [], "draft_days": drafts}
    if not final:
        return sources.finish(body, WEIGHTS_NOT_PUBLISHED)
    day, document = final[-1]
    gazette = views.weights_view(document.data)
    for row in _ranking(document):
        if _whole(row.get("seat")):
            seat: dict[str, Any] = {"seat": row["seat"], "hotkey": row["hotkey"]}
            _put(seat, "uid", row.get("uid"))
            _put(seat, "share", number(row.get("share")))
            _put(seat, "units", row.get("units"))
            body["seats"].append(seat)
        else:
            step: dict[str, Any] = {"hotkey": row["hotkey"]}
            _put(step, "uid", row.get("uid"))
            _put(step, "units", row.get("units"))
            body["ladder"].append(step)
    body["seats"].sort(key=lambda seat: seat["seat"])
    body["scored_day"] = day
    body["status"] = "final"
    _put(body, "vector_hash", _sha256(gazette.get("vector_sha256")))
    _put(body, "burned_share", number(gazette.get("owner_share")))
    _put(body, "founder_share", number(gazette.get("founder_run_unit_share")))
    body["checks"] = gazette["checks"]
    for history_day, history_document in final:
        seated = sorted((row for row in _ranking(history_document) if _whole(row.get("seat"))), key=lambda row: row["seat"])
        body["history"].append({"day": history_day, "seats": [row["hotkey"] for row in seated]})
    return sources.finish(body, WEIGHTS_NOT_PUBLISHED)


# ----------------------------------------------------------------------------
# ballots
# ----------------------------------------------------------------------------


def _week(view: Mapping[str, Any]) -> dict[str, Any]:
    counted = view.get("counted") is True  # an owner ruling: after the count only the aggregate is served
    record = view.get("record") if isinstance(view.get("record"), Mapping) else {}
    ballots = view.get("ballots") if isinstance(view.get("ballots"), list) else []
    results = view.get("results") if isinstance(view.get("results"), list) else []
    sealed = view.get("ballots_sent") if _whole(view.get("ballots_sent")) else len(ballots)
    # The phase reached, as far as the records show it: a sealed ballot on the chain
    # means the ballot day has come; a tally means the count is done.
    week: dict[str, Any] = {
        "id": view.get("vote_id"),
        "phase": "counted" if counted else ("ballot" if sealed else "published"),
        "sealed": sealed,
        "measures": [],
        "ballots": [],
    }
    _put(week, "monday", view.get("week_of"))
    _put(week, "drand_round", view.get("reveal_round"))
    _put(week, "record_hash", _sha256(view.get("record_sha256")))
    roll: dict[str, Any] = {}
    _put(roll, "size", record.get("roll_size"))
    _put(roll, "hash", record.get("roll_root"))
    _put(roll, "block", record.get("roll_block"))
    proposals = {row.get("number"): row for row in record.get("proposals", [])}
    if counted:
        if "size" not in roll and results:
            _put(roll, "size", results[0].get("roll_size"))
        # Fix pass 3 (CG3-1): an unknown void count is not 0. Without a whole number on file the
        # week carries no "void" and the site says it is not published.
        if _whole(view.get("ballots_void")):
            week["void"] = view["ballots_void"]
        _put(week, "tally_hash", _sha256(view.get("tally_sha256")))
        for result in results:
            if not _whole(result.get("number")):
                continue
            outcome = result.get("outcome")
            measure: dict[str, Any] = {"id": f"P{result['number']}", "number": result["number"]}
            _put(measure, "kind", result.get("kind"))
            _put(measure, "proposal_hash", _sha256(proposals.get(result["number"], {}).get("sha256")))
            measure["tally"] = {name: result.get(name) for name in ("yes", "no", "abstain")}
            _put(measure, "outcome", OUTCOME_WORDS.get(outcome, outcome))
            week["measures"].append(measure)
        for ballot in ballots:
            if not isinstance(ballot.get("hotkey"), str):
                continue
            row: dict[str, Any] = {"hotkey": ballot["hotkey"], "valid": ballot.get("valid") is True}
            _put(row, "text", ballot.get("line"))
            _put(row, "void_reason", ballot.get("void_reason"))
            week["ballots"].append(row)
    else:
        for number_, proposal in sorted((key, value) for key, value in proposals.items() if _whole(key)):
            measure = {"id": f"P{number_}", "number": number_, "outcome": "pending"}
            _put(measure, "kind", proposal.get("kind"))
            _put(measure, "proposal_hash", _sha256(proposal.get("sha256")))
            week["measures"].append(measure)
    if roll:
        week["roll"] = roll
    week["checks"] = view.get("checks")
    return week


def ballots(store: PublishStore) -> dict[str, Any]:
    sources = _Sources()
    weeks = []
    missing = list(BALLOTS_NOT_PUBLISHED)
    for vote_id in store.votes()[-MAX_WEEKS:]:
        vote = sources.maybe(lambda: store.vote(vote_id))
        if vote is None:
            continue
        record = sources.maybe(lambda: store.vote_record(vote_id))
        if record is None:
            missing.append(f"the week's record of {vote_id} (roll hash and block; the proposals before the count)")
        try:
            view = views.ballots_view(vote.data, None if record is None else record.data)
        except BadPublication:
            # Fix pass 3 (CG3-1): a counted vote that fails the aggregate-only check is not shown.
            missing.append(f"the vote {vote_id}: refused, it is not in aggregate-only form")
            continue
        week = _week(view)
        if week.get("phase") == "counted" and "void" not in week:
            missing.append(f"weeks[].void of {vote_id} (not on file: unknown, not 0)")
        weeks.append(week)
    weeks.sort(key=lambda week: (str(week.get("monday") or ""), str(week.get("id") or "")))
    return sources.finish({"weeks": weeks}, missing)


# ----------------------------------------------------------------------------
# ledger and treasury
# ----------------------------------------------------------------------------


def _postings(entry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    postings = entry.get("postings") if isinstance(entry.get("postings"), list) else []
    return [posting for posting in postings if _whole(posting.get("cents"))]


def direction(entry: Mapping[str, Any], accounts: Mapping[str, str]) -> str:
    """"in", "out" or "move", from the entry's own postings.

    Value that moves between two asset accounts (a transfer, or a swap with its fee)
    is a move. Otherwise income makes an entry "in" and an expense makes it "out"; a
    correction that takes income back is "out", one that takes an expense back is "in".
    """
    postings = _postings(entry)
    kinds = [(accounts.get(posting.get("account")), posting["cents"]) for posting in postings]
    if any(kind == "asset" and cents > 0 for kind, cents in kinds) and any(kind == "asset" and cents < 0 for kind, cents in kinds):
        return "move"
    net = -sum(cents for kind, cents in kinds if kind == "income") - sum(cents for kind, cents in kinds if kind == "expense")
    return "in" if net > 0 else ("out" if net < 0 else "move")


def alpha_received(entry: Mapping[str, Any], accounts: Mapping[str, str]) -> Optional[float]:
    """Alpha that came in against another asset in the same entry (a market purchase)."""
    held = [posting for posting in _postings(entry) if accounts.get(posting.get("account")) == "asset" and posting.get("asset")]
    paid = {posting["asset"] for posting in held if posting["cents"] < 0}
    if not paid or ALPHA in paid:
        return None
    for posting in held:
        if posting["cents"] > 0 and posting["asset"] == ALPHA:
            return number(posting.get("units"))
    return None


def _ledger_row(entry: Mapping[str, Any], accounts: Mapping[str, str]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    time = entry.get("time") if isinstance(entry.get("time"), str) else ""
    price = entry.get("price") if isinstance(entry.get("price"), Mapping) else {}
    _put(row, "id", f"L-{entry['number']:04d}" if _whole(entry.get("number")) else None)
    _put(row, "number", entry.get("number"))
    _put(row, "day", time[:10] or None)
    _put(row, "time", time[11:16] or None)
    row["dir"] = direction(entry, accounts)
    _put(row, "category", entry.get("category"))
    _put(row, "memo", entry.get("note"))
    _put(row, "asset", entry.get("asset"))
    _put(row, "amount", number(entry.get("amount")))
    _put(row, "rate_usd", number(price.get("price_usd")))
    _put(row, "usd", dollars(entry.get("usd_cents")))
    _put(row, "ref", entry.get("extrinsic_hash") or _sha256(entry.get("hash")))
    _put(row, "block", entry.get("block"))
    _put(row, "wallet", entry.get("wallet_address"))
    _put(row, "alpha_received", alpha_received(entry, accounts))
    _put(row, "corrects", entry.get("corrects"))
    return row


def _months(store: PublishStore, sources: _Sources, months: list[str]) -> list[dict[str, Any]]:
    """The allow-listed view of each named month that is published, oldest first."""
    result = []
    for month in months:
        document = sources.maybe(lambda: store.ledger(month))
        if document is not None:
            result.append(views.ledger_view(document.data, 0, _EVERY_ENTRY))
    return result


def ledger(store: PublishStore) -> dict[str, Any]:
    """The newest entries of the public ledger: the last two published months, oldest entry first."""
    sources = _Sources()
    rows: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}
    for month in _months(store, sources, store.ledger_months()[-LEDGER_MONTHS:]):
        accounts = month.get("accounts") if isinstance(month.get("accounts"), Mapping) else {}
        rows.extend(_ledger_row(entry, accounts) for entry in month["entries"])
        checks[str(month.get("month"))] = month["checks"]
    body = {"currency": "USD", "entries": rows[-MAX_LEDGER_ENTRIES:], "checks": checks}
    return sources.finish(body, LEDGER_NOT_PUBLISHED)


def _decimal(value: Any) -> Optional[Decimal]:
    if not isinstance(value, str) or not _DECIMAL.match(value):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def vault_series(store: PublishStore, sources: _Sources, statement: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Units in the locked reserve at the end of each of the last WINDOW_DAYS days.

    Worked back from the statement: the level it reports, less what each later ledger
    entry posted to a locked account. Empty when the published ledger does not run
    without a gap from before the window (or from entry 1) to the entry the statement
    counts, because then the walk could miss an entry.
    """
    holdings = statement.get("holdings") if isinstance(statement.get("holdings"), list) else []
    locked = [row for row in holdings if row.get("locked") is True and isinstance(row.get("account"), str)]
    position = statement.get("ledger", {}).get("entries") if isinstance(statement.get("ledger"), Mapping) else None
    try:
        last_day = date.fromisoformat(str(statement.get("day")))
    except ValueError:
        return []
    levels = [_decimal(row.get("units")) for row in locked]
    if not locked or not _whole(position) or any(level is None for level in levels):
        return []
    accounts = {row["account"] for row in locked}
    days = [(last_day - timedelta(days=back)).isoformat() for back in range(WINDOW_DAYS - 1, -1, -1)]
    # Every entry dated inside the window is filed in the window's first month or later.
    # One month older is read as well: it proves the run reaches back past the window.
    published = store.ledger_months()
    older = [month for month in published if month < days[0][:7]]
    months = _months(store, sources, older[-1:] + [month for month in published if month >= days[0][:7]])
    entries = [entry for month in months for entry in month["entries"]]
    entries = [entry for entry in entries if _whole(entry.get("number")) and entry["number"] <= position]
    numbers = [entry["number"] for entry in entries]
    if position:
        if not numbers or numbers != list(range(numbers[0], position + 1)):
            return []
        if numbers[0] != 1 and not (isinstance(months[0].get("month"), str) and months[0]["month"] < days[0][:7]):
            return []
    moved: dict[str, Decimal] = {}
    for entry in entries:
        day = str(entry.get("time"))[:10]
        for posting in entry.get("postings") if isinstance(entry.get("postings"), list) else []:
            if posting.get("account") in accounts and posting.get("asset") is not None:
                units = _decimal(posting.get("units"))
                if units is None:
                    return []
                moved[day] = moved.get(day, Decimal(0)) + units
    level = sum(levels, Decimal(0))
    series = []
    for day in reversed(days):
        series.append({"day": day, "alpha_locked": number(format(level, "f"))})
        level -= moved.get(day, Decimal(0))
    return list(reversed(series))


def treasury(store: PublishStore) -> dict[str, Any]:
    sources = _Sources()
    body: dict[str, Any] = {"currency": "USD", "holdings": [], "vault_series": []}
    document = sources.maybe(store.treasury)
    if document is None:
        return sources.finish(body, ("the daily statement",) + TREASURY_NOT_PUBLISHED)
    statement = views.treasury_view(document.data)
    _put(body, "as_of", statement.get("time"))
    _put(body, "block", statement.get("block"))
    for row in statement["holdings"]:
        holding: dict[str, Any] = {"locked": row.get("locked") is True}
        _put(holding, "asset", row.get("asset"))
        _put(holding, "label", row.get("label"))
        _put(holding, "amount", number(row.get("units")))
        _put(holding, "usd", dollars(row.get("value_cents")))
        _put(holding, "account", row.get("account"))
        _put(holding, "basis", row.get("basis"))
        body["holdings"].append(holding)
    _put(body, "liquid_usd", dollars(statement.get("liquid_treasury_cents")))
    _put(body, "locked_usd", dollars(statement.get("locked_alpha_cents")))
    _put(body, "single_payment_limit_usd", dollars(statement.get("single_payment_limit_cents")))
    missing = list(TREASURY_NOT_PUBLISHED)
    week = statement.get("week")
    if isinstance(week, Mapping):
        set_aside = [week.get("alpha_set_aside_cents"), week.get("other_set_aside_cents")]
        budget = sum(set_aside) if all(_whole(value) for value in set_aside) else None
        out: dict[str, Any] = {"rule": BUDGET_RULE}
        _put(out, "id", week.get("week_of"))
        _put(out, "monday", week.get("week_of"))
        _put(out, "budget_usd", dollars(budget))
        _put(out, "buyback_usd", dollars(week.get("buyback_cents")))
        _put(out, "welfare_usd", dollars(week.get("welfare_cents")))
        _put(out, "carry_out_usd", dollars(week.get("carry_out_cents")))
        body["week"] = out
        parts = [week.get("buyback_cents"), week.get("welfare_cents")]
        if budget and all(_whole(value) for value in parts) and sum(parts) == budget:
            body["split"] = {"buyback": round(parts[0] / budget, 6), "welfare": round(parts[1] / budget, 6)}
    else:
        missing.insert(0, "week (the week's budget is not set yet)")
    body["vault_series"] = vault_series(store, sources, statement)
    if not body["vault_series"]:
        missing.insert(0, "vault_series (no locked reserve, or the published ledger does not reach back far enough)")
    body["checks"] = statement["checks"]
    return sources.finish(body, missing)