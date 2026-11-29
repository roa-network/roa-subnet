#!/usr/bin/env bash
# roa.network on the DEDICATED ROA Cloudflare account: print the plan (default) or --apply it.
#
#   roa.network        CNAME -> <site>.pages.dev, proxied (Cloudflare flattens the apex)  the website (web/)
#   www.roa.network    CNAME -> roa.network, proxied, plus a 301 to https://roa.network
#   app.roa.network    CNAME -> <app>.pages.dev, proxied (the site project until the app has its own build)
#   docs.roa.network   CNAME -> <docs>.pages.dev, proxied (the site project until the docs have their own build)
#   api.roa.network    A (and AAAA) -> the new ROA origin, proxied; the origin accepts Cloudflare only
#   zone settings      SSL "Full (strict)", Always Use HTTPS on, minimum TLS 1.2
#   Pages              the custom domains are attached to their Pages projects
#
# Order: every Pages project is checked first (a missing one stops the run before any
# write), and each Pages custom domain is attached BEFORE its CNAME is written: a CNAME
# to pages.dev without the attached domain answers 522.
#
# Settings (environment; none of them is secret):
#   ROA_ORIGIN_IPV4    public IPv4 of the new ROA origin server (required for --apply)
#   ROA_ORIGIN_IPV6    public IPv6 of the origin (optional)
#   ROA_PAGES_SITE, ROA_PAGES_APP, ROA_PAGES_DOCS   Pages project names
#                      (default roa-network for all three: one site build serves them all)
#   ROA_CF_ACCOUNT_ID, ROA_CF_TOKEN_FILE   only for --apply (see cf_common.sh)
# Usage: deploy/cloudflare/dns-plan.sh [--dry-run | --apply]
set -euo pipefail
CF_SCRIPT=dns-plan.sh
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=cf_common.sh
. "$HERE/cf_common.sh"
cf_usage() { sed -n '2,22p' "$HERE/dns-plan.sh"; }
cf_parse_args "$@"

ZONE=roa.network
origin4=${ROA_ORIGIN_IPV4:-203.0.113.10}   # documentation address: fine for a plan, refused by --apply
origin6=${ROA_ORIGIN_IPV6:-}
site=${ROA_PAGES_SITE:-roa-network}
app=${ROA_PAGES_APP:-$site}
docs=${ROA_PAGES_DOCS:-$site}

cf_is_ipv4 "$origin4" || cf_die "ROA_ORIGIN_IPV4 is not an IPv4 address"
if [[ -n $origin6 ]]; then
  cf_is_ipv6 "$origin6" || cf_die "ROA_ORIGIN_IPV6 is not an IPv6 address"
fi
for p in "$site" "$app" "$docs"; do
  cf_is_project "$p" || cf_die "Pages project names are lower-case letters, digits and hyphens"
done

if [[ $CF_APPLY == 1 ]]; then
  cf_is_public_ipv4 "$origin4" || cf_die "ROA_ORIGIN_IPV4 must be the public address of the new ROA origin (documentation, private, CGNAT and tailnet ranges are refused)"
  if [[ -n $origin6 ]]; then
    cf_is_public_ipv6 "$origin6" || cf_die "ROA_ORIGIN_IPV6 must be a public address"
  fi
  cf_begin_apply
else
  cf_note "DRY RUN: nothing is sent. The planned calls follow, one JSON object per line. Add --apply to send them."
fi

# 1. every Pages project exists (no write before this passes)
declare -A seen=()
for p in "$site" "$app" "$docs"; do
  [[ -n ${seen[$p]:-} ]] && continue
  seen[$p]=1
  cf_require_pages_project "$p"
done
# 2. each Pages domain is attached, then its CNAME is written
cf_ensure_pages_domain "$site" roa.network
cf_ensure_record "$ZONE" CNAME roa.network "$site.pages.dev" true
cf_ensure_record "$ZONE" CNAME www.roa.network roa.network true
cf_ensure_pages_domain "$app" app.roa.network
cf_ensure_record "$ZONE" CNAME app.roa.network "$app.pages.dev" true
cf_ensure_pages_domain "$docs" docs.roa.network
cf_ensure_record "$ZONE" CNAME docs.roa.network "$docs.pages.dev" true
# 3. the API origin and the zone settings
cf_ensure_record "$ZONE" A api.roa.network "$origin4" true
if [[ -n $origin6 ]]; then
  cf_ensure_record "$ZONE" AAAA api.roa.network "$origin6" true
fi
cf_ensure_setting "$ZONE" ssl '"strict"'
cf_ensure_setting "$ZONE" always_use_https '"on"'
cf_ensure_setting "$ZONE" min_tls_version '"1.2"'
cf_ensure_redirects "$ZONE" "[$(cf_redirect_rule roa_www_to_apex '(http.host eq \"www.roa.network\")' https://roa.network 'www.roa.network to roa.network')]"

if [[ $CF_APPLY == 1 ]]; then
  cf_note "done: roa.network matches the plan"
else
  cf_note "DRY RUN finished: $CF_STEP planned call(s), nothing sent"
fi
