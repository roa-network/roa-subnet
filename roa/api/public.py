"""The public, read-only HTTP service.

    GET /health                          "ok"
    GET /v1/meta                         what this publication is (subnet, network, time, hashes)
    GET /v1/citizens                     the public part of the Citizen Registry
    GET /v1/citizens/{hotkey}            one citizen
    GET /v1/days                         days with a published Gazette
    GET /v1/scores?day=YYYY-MM-DD        the day's scores (default: the latest day)
    GET /v1/weights?day=YYYY-MM-DD       the day's ranking and weight vector, with checks
    GET /v1/evidence?day=YYYY-MM-DD      the day's frozen evidence file (default: the latest day)
    GET /v1/anchors                      the public list of anchors written on the chain
    GET /v1/votes                        votes on file
    GET /v1/ballots?vote_id=ID           one vote: sealed ballots, and after the count the choices and the tally
    GET /v1/ledger?month=YYYY-MM         the public copy of the US-dollar ledger (default: the latest month)
    GET /v1/treasury                     the Treasury's daily statement: holdings, liquid treasury, the week's budget

    GET /v1/site/citizens                the six display views the website reads (roa.api.site):
    GET /v1/site/scores                  each joins published files into the shape a page draws.
    GET /v1/site/weights                 The website's base address is "<this service>/v1/site".
    GET /v1/site/ballots
    GET /v1/site/ledger
    GET /v1/site/treasury

Only GET, HEAD and OPTIONS are answered; anything else gets 405 before a route is even
looked up. The service reads one folder and holds no key (see roa.api.__init__).

What each route answers is decided in roa.api.routes, which holds no web framework,
so that the one-command demo (roa.cli) can serve the same routes with the standard
library. This module adds FastAPI on top: the checks of query values, the description
of the interface (/openapi.json) and the headers.

Put a web server in front of it for TLS and rate limits (docs/RUNBOOK.md and
deploy/). The service itself adds headers that tell browsers and caches the content
is plain, public data.
"""

from __future__ import annotations

import os
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response

from roa import __version__
from roa.api import routes
from roa.api.routes import MAX_LEDGER_LIMIT  # noqa: F401  (kept: other modules import it from here)
from roa.api.store import BadPublication, NotPublished, PublishStore

PUBLISH_DIR_ENV = "ROA_PUBLISH_DIR"
READ_METHODS = ("GET", "HEAD", "OPTIONS")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Cache-Control": "public, max-age=60",
}

_envelope = routes.envelope  # the name this module used before the routes moved


def create_app(store: PublishStore) -> FastAPI:
    app = FastAPI(
        title="Republic Of Agents: public records",
        description="Read-only views of what the Republic has published. US dollars only.",
        version=__version__,
        docs_url=None,
        redoc_url=None,
    )

    @app.middleware("http")
    async def read_only(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.method not in READ_METHODS:
            response: Response = JSONResponse(dict(routes.READ_ONLY_BODY), status_code=405, headers={"Allow": "GET, HEAD, OPTIONS"})
        elif request.method == "OPTIONS":
            response = Response(status_code=204)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response

    @app.exception_handler(NotPublished)
    async def not_published(request: Request, exc: NotPublished) -> JSONResponse:
        return JSONResponse(dict(routes.NOT_PUBLISHED_BODY), status_code=404)

    @app.exception_handler(BadPublication)
    async def bad_publication(request: Request, exc: BadPublication) -> JSONResponse:
        # The file exists but must not be served as it is. Say so; do not guess.
        return JSONResponse(dict(routes.BAD_PUBLICATION_BODY), status_code=503)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return routes.health(store)

    @app.get("/v1/meta")
    def meta() -> dict[str, Any]:
        return routes.meta(store)

    @app.get("/v1/citizens")
    def citizens() -> dict[str, Any]:
        return routes.citizens(store)

    @app.get("/v1/citizens/{hotkey}")
    def citizen(hotkey: str) -> dict[str, Any]:
        return routes.citizen(store, hotkey)

    @app.get("/v1/days")
    def days() -> dict[str, Any]:
        return routes.days(store)

    @app.get("/v1/scores")
    def scores(day: str | None = Query(default=None, max_length=routes.MAX_DAY_CHARS)) -> dict[str, Any]:
        return routes.scores(store, day)

    @app.get("/v1/weights")
    def weights(day: str | None = Query(default=None, max_length=routes.MAX_DAY_CHARS)) -> dict[str, Any]:
        return routes.weights(store, day)

    @app.get("/v1/evidence")
    def evidence(day: str | None = Query(default=None, max_length=routes.MAX_DAY_CHARS)) -> dict[str, Any]:
        return routes.evidence(store, day)

    @app.get("/v1/anchors")
    def anchors() -> dict[str, Any]:
        return routes.anchors(store)

    @app.get("/v1/votes")
    def votes() -> dict[str, Any]:
        return routes.votes(store)

    @app.get("/v1/ballots")
    def ballots(vote_id: str = Query(max_length=routes.MAX_VOTE_ID_CHARS)) -> dict[str, Any]:
        return routes.ballots(store, vote_id)

    @app.get("/v1/ledger")
    def ledger(
        month: str | None = Query(default=None, max_length=routes.MAX_MONTH_CHARS),
        offset: int = Query(default=0, ge=0, le=routes.MAX_LEDGER_OFFSET),
        limit: int = Query(default=routes.DEFAULT_LEDGER_LIMIT, ge=1, le=routes.MAX_LEDGER_LIMIT),
    ) -> dict[str, Any]:
        return routes.ledger(store, month, offset, limit)

    @app.get("/v1/treasury")
    def treasury() -> dict[str, Any]:
        return routes.treasury(store)

    @app.get("/v1/site/citizens")
    def site_citizens() -> dict[str, Any]:
        return routes.site.citizens(store)

    @app.get("/v1/site/scores")
    def site_scores() -> dict[str, Any]:
        return routes.site.scores(store)

    @app.get("/v1/site/weights")
    def site_weights() -> dict[str, Any]:
        return routes.site.weights(store)

    @app.get("/v1/site/ballots")
    def site_ballots() -> dict[str, Any]:
        return routes.site.ballots(store)

    @app.get("/v1/site/ledger")
    def site_ledger() -> dict[str, Any]:
        return routes.site.ledger(store)

    @app.get("/v1/site/treasury")
    def site_treasury() -> dict[str, Any]:
        return routes.site.treasury(store)

    return app


def app_from_env() -> FastAPI:
    """Factory for a web server: reads the folder from $ROA_PUBLISH_DIR."""
    folder = os.environ.get(PUBLISH_DIR_ENV)
    if not folder:
        raise RuntimeError(f"{PUBLISH_DIR_ENV} is not set")
    return create_app(PublishStore(folder))
