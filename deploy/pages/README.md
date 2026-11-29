# deploy/pages: the ROA site on Cloudflare Pages (dedicated account)

The site is the ROA web folder `web/` (plain HTML, CSS and JavaScript, no build step;
see its README). It is published to Cloudflare Pages in the DEDICATED ROA account, never
in an account used for anything else. Nothing here has been run: no project exists yet.

## Hosts

| Host | Pages project (default name) | Notes |
|---|---|---|
| roa.network | `roa-network` | the site |
| www.roa.network | none | 301 to roa.network (redirect rule from `deploy/cloudflare/dns-plan.sh`) |
| app.roa.network | `roa-network` | the dashboard (same build until it has its own) |
| docs.roa.network | `roa-network` | the document reader (same build until it has its own) |
| api.roa.network | not Pages | the origin server, behind Caddy (`deploy/origin/`) |

Today `web/` is ONE site that holds the dashboard and the document reader, so
`deploy/cloudflare/dns-plan.sh` points all three hosts at the one project `roa-network`
by default (a Pages project can carry several custom domains). If app or docs get builds
of their own later, create those projects first and set `ROA_PAGES_APP` / `ROA_PAGES_DOCS`.

## Publish set (from web/README.md, section 3)

Everything in `web/` EXCEPT `tools/`, the three notes (`README.md`, `API-CONTRACT.md`,
`SCREENS.md`) and every file or folder whose name starts with an underscore (`_preview/`).
Make the staging copy outside the repo, then:

1. In the staging copy set `window.ROA_API_URL = "https://api.roa.network/v1/site"` in
   `config.js` only when the live API is up (the site's reads live under `/v1/site`);
   empty keeps DEMO mode, which the site labels itself.
2. Add a `_headers` file to the staging copy (Pages reads it; [V] Pages docs "Headers"):

       /*
         Content-Security-Policy: default-src 'self'; connect-src 'self' https://api.roa.network; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'
         X-Content-Type-Options: nosniff
         Referrer-Policy: no-referrer
         Permissions-Policy: camera=(), microphone=(), geolocation=()

   [A] check the policy in a real browser first: the site was never opened in one
   (web/README.md section 5) and inline styles on canvases may need `'unsafe-inline'`.
3. Run `scripts/secret_scan.sh` on the staging copy (with the deny list) and `node tools/check.js`
   in `web/` with `ROA_FORBIDDEN` set from outside. Both must be clean.

## Upload (a manual step of the account owner)

The only path for now, with no token at all: dashboard of the dedicated account, Workers &
Pages, Create, Pages, "Upload assets", project name `roa-network`, drop the staging folder.

A command-line upload (Wrangler) is not described here on purpose: it needs the API token in
a process environment and a pinned tool chain. Add it only after a review of its own.

Do NOT connect a Git provider to the Pages project: it links a GitHub identity to the
dedicated account and gives Cloudflare read access to the repository.

## After the first upload

Run `deploy/cloudflare/dns-plan.sh --apply`. It first checks that every Pages project it
names exists (a missing one stops the run before any write), then for each host attaches the
custom domain (POST /accounts/{account_id}/pages/projects/{project}/domains) BEFORE it writes
the CNAME: a CNAME to pages.dev without the attached domain answers 522 (Pages "Custom
domains" page, read 2026-11-12 20:31Z).
[V] An apex custom domain on Pages requires the zone to be on the same Cloudflare account
(Pages "Custom domains" page, updated 2026-11-11, read 2026-11-12 18:29Z).

Checks: `curl -sI https://roa.network` answers 200 with `server: cloudflare`;
`curl -sI https://www.roa.network/x?y=1` answers 301 to `https://roa.network/x?y=1`;
`curl -sI https://roa.life/` answers 301 to `https://roa.network/`.

## Open points

- [A] The site reads `/citizens /scores /weights /ballots /ledger /treasury` under
  `ROA_API_URL` (web/API-CONTRACT.md); roa.api serves them under `/v1/site/...`
  (docs/RUNBOOK.md). Every route must be checked on both sides before go-live.
- CORS is set by the API only (`Access-Control-Allow-Origin: *` on public GETs); the
  Caddyfile adds no CORS header, so all ROA hosts can read the API.
