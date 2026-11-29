# deploy/cloudflare: DNS and redirects for a DEDICATED Cloudflare account

Two scripts, both **dry run by default**. A dry run needs no token, no account id, no
curl and no jq. It prints the planned API calls, one JSON object per line, with
`{zone:<name>}` and `{account}` in place of the real ids.

| Script | What it plans |
|---|---|
| `dns-plan.sh` | roa.network: checks that every Pages project exists first; then apex and www (website on Pages; www 301 to the apex), app, docs (Pages: each custom domain attached BEFORE its CNAME), api (the new origin, proxied); zone SSL "Full (strict)", Always Use HTTPS, TLS 1.2 minimum |
| `roa-life-redirect.sh` | roa.life and www.roa.life: proxied placeholder records and one 301 rule to https://roa.network, path and query kept |
| `cf_common.sh` | shared code (sourced, never run) |

## The account

Use a Cloudflare account made for ROA only: never an account used for anything else, never
an account that holds another zone. `--apply` checks this: every zone the token can see must
be roa.network or roa.life inside the account named by `ROA_CF_ACCOUNT_ID`, and the token must
see exactly that one account, or nothing is sent.

Token (made by the account owner in that account's dashboard): an account API token limited
to the zones roa.network and roa.life, with Zone DNS Edit, Zone Settings Edit, Dynamic URL
Redirects Edit (Single Redirects), account Cloudflare Pages Edit, and read access to its own
account (Account Settings Read: the script lists the accounts the token can see). Nothing more.
[A] the exact name of the read permission is checked in the dashboard when the token is made;
if the list call is refused, `--apply` stops before any write.

## The token file

    install -d -m 700 ~/.config/roa && install -m 600 /dev/null ~/.config/roa/cf-token   # outside the repo
    # paste the token as the only line, with an editor (never with echo on a command line)
    export ROA_CF_TOKEN_FILE=$HOME/.config/roa/cf-token
    export ROA_CF_ACCOUNT_ID=<32 hex characters>

The scripts refuse a token file that is missing, a symlink, not mode 600/400, owned by
someone else, inside the repository, or whose first line is not a token. The token is
handed to curl on standard input (`curl --config -`). It is never an argument, never
exported, never printed. Any argument other than `--dry-run` / `--apply` / `--help` is
refused without being echoed, so a token pasted by mistake does not land in a log. A run
under shell tracing (`bash -x`) is refused, because tracing would print the token.

## Running

    deploy/cloudflare/dns-plan.sh                  # plan only
    ROA_ORIGIN_IPV4=<origin> deploy/cloudflare/dns-plan.sh --apply
    deploy/cloudflare/roa-life-redirect.sh         # plan only
    deploy/cloudflare/roa-life-redirect.sh --apply

`--apply` never deletes or overwrites: an existing record or redirect rule that differs
from the plan stops the run with "Nothing was changed". Running it twice is safe. A missing
Pages project stops the run before the first write, so no CNAME is left pointing nowhere.

## Facts and assumptions

- [V] DNS records: `POST /zones/{zone_id}/dns_records`, Bearer token (developers.cloudflare.com, API reference "Create DNS Record", read 2026-11-12 18:29Z).
- [V] Single Redirects live in the zone entry point ruleset of phase `http_request_dynamic_redirect`; `ref` keeps a rule's id stable; the hostname must be proxied (developers.cloudflare.com/rules/url-forwarding/single-redirects/create-api/, read 2026-11-12 18:29Z).
- [V] Pages custom domains: `POST /accounts/{account_id}/pages/projects/{project_name}/domains`; an apex domain must be a zone in the same account (Pages "Custom domains" page, updated 2026-11-11, read 2026-11-12 18:29Z).
- [V] A CNAME to a Pages site written before the domain is attached to the project answers 522 (Pages "Custom domains" page, read 2026-11-12 20:31Z); a project is read with `GET /accounts/{account_id}/pages/projects/{project_name}` and the token's accounts with `GET /accounts` (API reference, read 2026-11-12 20:31Z).
- [A] `http.host in {"a" "b"}` is accepted by the rules language as written; check with the first dry run against the dashboard's expression editor.
- [A] 192.0.2.1 / 100:: as placeholder targets for a redirect-only hostname follows Cloudflare's usual advice; not re-read today.
- [A] Which hosts are Pages and which are the origin (app and docs on Pages, api on the origin) is a reading of the plan.
