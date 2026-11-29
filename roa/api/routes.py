"""The read routes of the public interface, without any web framework.

Two servers answer the same routes:

- roa.api.public    the FastAPI service that runs on the Republic's server;
- roa.cli.gazette   the small standard-library server of the one-command demo, which
                    must run with the base dependencies only (docs/14).

Both call the functions below, so a route cannot mean one thing on the server and
another in the demo. The record routes are /v1/...: one published file each, through
its allow-list, with the file's hash. The six routes under /v1/site/ are the display
views the website reads (roa.api.site). Each function returns the JSON body of a 200
answer or raises:

    NotPublished     -> 404  {"detail": "not published"}
    BadPublication   -> 503  {"detail": "the published record is not in a form that can be served"}
    BadQuery         -> 422  (a query value outside what the route accepts)

'answer' turns a path and its query values into (status, body) for a server that has
no framework to do it.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

from roa import __version__
from roa.api import site, views
from roa.api.store import BadPublication, Document, NotPublished, PublishStore, refuse_bad_manifest
from roa.common.keys import is_valid_ss58

MAX_LEDGER_LIMIT = 500
MAX_LEDGER_OFFSET = 10_000_000
DEFAULT_LEDGER_LIMIT = 100
MAX_DAY_CHARS = 10
MAX_MONTH_CHARS = 7
MAX_VOTE_ID_CHARS = 64

NOT_PUBLISHED_BODY = {"detail": "not published"}
BAD_PUBLICATION_BODY = {"detail": "the published record is not in a form that can be served"}
READ_ONLY_BODY = {"detail": "this service is read-only"}


class BadQuery(ValueError):
    """A query value is missing or outside what the route accepts."""


def _source(document: Document) -> dict[str, Any]:
    return {"file": document.relative_path, "sha256": document.sha256, "manifest_ok": document.manifest_ok}


def envelope(kind: str, document: Document, body: Any, also: tuple[Document, ...] = ()) -> dict[str, Any]:
    """Wrap a view with where it came from, so a reader can check it.

    'also' are further published files the view drew on; they are named in "also_from".
    """
    wrapped = {"kind": kind, "source": _source(document), "data": body}
    if also:
        wrapped["also_from"] = [_source(other) for other in also]
    return wrapped


def _peek(read: Callable[[], Document]) -> Optional[Document]:
    """A second file for a cross-check. None when it is not published or cannot be served."""
    try:
        return refuse_bad_manifest(read())
    except (NotPublished, BadPublication):
        return None


def health(store: PublishStore) -> dict[str, Any]:
    return {"status": "ok"}


def meta(store: PublishStore) -> dict[str, Any]:
    document = refuse_bad_manifest(store.meta())
    body = views.meta_view(document.data)
    body["api_version"] = __version__
    body["days_published"] = len(store.days())
    return envelope("meta", document, body)


def citizens(store: PublishStore) -> dict[str, Any]:
    document = refuse_bad_manifest(store.citizens())
    return envelope("citizens", document, views.citizens_view(document.data))


def citizen(store: PublishStore, hotkey: str) -> dict[str, Any]:
    if not is_valid_ss58(hotkey):
        raise NotPublished("citizen")
    document = refuse_bad_manifest(store.citizens())
    for row in views.citizens_view(document.data)["citizens"]:
        if row.get("hotkey") == hotkey:
            return envelope("citizen", document, row)
    raise NotPublished("citizen")


def days(store: PublishStore) -> dict[str, Any]:
    listed = store.days()
    return {"kind": "days", "data": {"count": len(listed), "latest": listed[-1] if listed else None, "days": listed}}


def scores(store: PublishStore, day: Optional[str] = None) -> dict[str, Any]:
    document = refuse_bad_manifest(store.scores(day or store.latest_day()))
    return envelope("scores", document, views.scores_view(document.data))


def weights(store: PublishStore, day: Optional[str] = None) -> dict[str, Any]:
    document = refuse_bad_manifest(store.gazette(day or store.latest_day()))
    return envelope("weights", document, views.weights_view(document.data))


def evidence(store: PublishStore, day: Optional[str] = None) -> dict[str, Any]:
    """The day's frozen evidence file, whole. 'source.sha256' is the hash on the chain."""
    document = refuse_bad_manifest(store.evidence(day or store.latest_day()))
    if not views.evidence_ok(document.data):
        raise BadPublication("the evidence file does not have the published form")
    return envelope("evidence", document, document.data)


def anchors(store: PublishStore) -> dict[str, Any]:
    document = refuse_bad_manifest(store.anchors())
    return envelope("anchors", document, views.anchors_view(document.data))


def votes(store: PublishStore) -> dict[str, Any]:
    listed = store.votes()
    return {"kind": "votes", "data": {"count": len(listed), "votes": listed}}


def ballots(store: PublishStore, vote_id: str) -> dict[str, Any]:
    """One vote, with the week's record beside it when that is published."""
    document = refuse_bad_manifest(store.vote(vote_id))
    try:
        record = refuse_bad_manifest(store.vote_record(vote_id))
    except NotPublished:
        record = None
    body = views.ballots_view(document.data, None if record is None else record.data)
    return envelope("ballots", document, body, () if record is None else (record,))


def _opens_on_the_month_before(store: PublishStore, months: list[str], month: str, body: Mapping[str, Any]) -> Optional[bool]:
    """True when this month opens where the published month before it closed.

    None when there is no earlier month to compare with. Entry 1 opens on 64 zeros.
    """
    opening, first = body.get("opening_hash"), body.get("first_number")
    if first == 1:
        return opening == views.LEDGER_GENESIS_HASH
    earlier = [name for name in months if name < month]
    if not earlier or opening is None or first is None:
        return None
    before = _peek(lambda: store.ledger(earlier[-1]))
    entries = before.data.get("entries") if before is not None and isinstance(before.data, Mapping) else None
    if not isinstance(entries, list) or not entries or not isinstance(entries[-1], Mapping):
        return False
    return entries[-1].get("hash") == opening and entries[-1].get("number") == first - 1


def ledger(
    store: PublishStore,
    month: Optional[str] = None,
    offset: int = 0,
    limit: int = DEFAULT_LEDGER_LIMIT,
) -> dict[str, Any]:
    if month is None:
        months = store.ledger_months()
        if not months:
            raise NotPublished("ledger")
        month = months[-1]
    document = refuse_bad_manifest(store.ledger(month))
    body = views.ledger_view(document.data, offset=offset, limit=limit)
    body["months"] = store.ledger_months()
    body["checks"]["opens_on_the_month_before"] = _opens_on_the_month_before(store, body["months"], month, body)
    return envelope("ledger", document, body)


def _ledger_head_is_published(store: PublishStore, reference: Any) -> Optional[bool]:
    """True when the entry the statement names is in the published ledger with that hash.

    None when the published ledger does not reach that entry (yet).
    """
    if not isinstance(reference, Mapping):
        return None
    count, head = reference.get("entries"), reference.get("head_hash")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return None
    if count == 0:
        return head == views.LEDGER_GENESIS_HASH
    for month in reversed(store.ledger_months()[-3:]):
        document = _peek(lambda: store.ledger(month))
        entries = document.data.get("entries") if document is not None and isinstance(document.data, Mapping) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, Mapping) and entry.get("number") == count:
                return entry.get("hash") == head
    return None


def treasury(store: PublishStore) -> dict[str, Any]:
    """The Treasury's daily statement: holdings, the liquid treasury, the week's budget."""
    document = refuse_bad_manifest(store.treasury())
    body = views.treasury_view(document.data)
    body["checks"]["ledger_head_is_published"] = _ledger_head_is_published(store, body.get("ledger"))
    return envelope("treasury", document, body)


# -- for a server without a framework ------------------------------------------------


def _text(query: Mapping[str, str], name: str, limit: int, required: bool = False) -> Optional[str]:
    value = query.get(name)
    if value is None:
        if required:
            raise BadQuery(f"the query value {name} is required")
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise BadQuery(f"the query value {name} is longer than {limit} characters")
    return value


def _whole(query: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    value = query.get(name)
    if value is None:
        return default
    try:
        number = int(value, 10) if isinstance(value, str) else None
    except ValueError:
        number = None
    if number is None or not low <= number <= high:
        raise BadQuery(f"the query value {name} must be a whole number from {low} to {high}")
    return number


def _citizen_path(path: str) -> Optional[str]:
    prefix = "/v1/citizens/"
    if path.startswith(prefix) and "/" not in path[len(prefix):] and path[len(prefix):]:
        return path[len(prefix):]
    return None


PATHS: dict[str, Callable[[PublishStore, Mapping[str, str]], dict[str, Any]]] = {
    "/health": lambda store, query: health(store),
    "/v1/meta": lambda store, query: meta(store),
    "/v1/citizens": lambda store, query: citizens(store),
    "/v1/days": lambda store, query: days(store),
    "/v1/scores": lambda store, query: scores(store, _text(query, "day", MAX_DAY_CHARS)),
    "/v1/weights": lambda store, query: weights(store, _text(query, "day", MAX_DAY_CHARS)),
    "/v1/evidence": lambda store, query: evidence(store, _text(query, "day", MAX_DAY_CHARS)),
    "/v1/anchors": lambda store, query: anchors(store),
    "/v1/votes": lambda store, query: votes(store),
    "/v1/ballots": lambda store, query: ballots(store, _text(query, "vote_id", MAX_VOTE_ID_CHARS, required=True) or ""),
    "/v1/ledger": lambda store, query: ledger(
        store,
        _text(query, "month", MAX_MONTH_CHARS),
        _whole(query, "offset", 0, 0, MAX_LEDGER_OFFSET),
        _whole(query, "limit", DEFAULT_LEDGER_LIMIT, 1, MAX_LEDGER_LIMIT),
    ),
    "/v1/treasury": lambda store, query: treasury(store),
    "/v1/site/citizens": lambda store, query: site.citizens(store),
    "/v1/site/scores": lambda store, query: site.scores(store),
    "/v1/site/weights": lambda store, query: site.weights(store),
    "/v1/site/ballots": lambda store, query: site.ballots(store),
    "/v1/site/ledger": lambda store, query: site.ledger(store),
    "/v1/site/treasury": lambda store, query: site.treasury(store),
}
"""Every fixed path of the interface. /v1/citizens/{hotkey} is the one path with a part in it."""

SITE_PATHS = tuple(path for path in PATHS if path.startswith("/v1/site/"))
"""The six display views the website reads; its base address is "<this service>/v1/site"."""

ROUTE_PATHS = tuple(sorted([*PATHS, "/v1/citizens/{hotkey}"]))


def answer(store: PublishStore, path: str, query: Mapping[str, str]) -> tuple[int, dict[str, Any]]:
    """Status and JSON body for a GET of 'path' with the given query values."""
    handler = PATHS.get(path)
    hotkey = None if handler is not None else _citizen_path(path)
    if handler is None and hotkey is None:
        return 404, {"detail": "Not Found"}
    try:
        if handler is not None:
            return 200, handler(store, query)
        return 200, citizen(store, hotkey or "")
    except NotPublished:
        return 404, dict(NOT_PUBLISHED_BODY)
    except BadPublication:
        return 503, dict(BAD_PUBLICATION_BODY)
    except BadQuery as exc:
        return 422, {"detail": str(exc)}
