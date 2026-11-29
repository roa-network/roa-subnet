#!/usr/bin/env bash
# roa.life -> roa.network (301) on the DEDICATED ROA Cloudflare account: plan (default) or --apply.
#
#   roa.life, www.roa.life   A 192.0.2.1 and AAAA 100::, proxied. These addresses are
#                            placeholders: no origin exists. Cloudflare answers every request
#                            with the redirect, which needs a proxied record to run.
#   redirect rule            http(s)://roa.life/<path>?<query> and www.roa.life
#                            -> https://roa.network/<path>?<query>, status 301
#   zone settings            Always Use HTTPS on, minimum TLS 1.2
#
# Settings (environment): ROA_CF_ACCOUNT_ID, ROA_CF_TOKEN_FILE, only for --apply (see cf_common.sh).
# Usage: deploy/cloudflare/roa-life-redirect.sh [--dry-run | --apply]
set -euo pipefail
CF_SCRIPT=roa-life-redirect.sh
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=cf_common.sh
. "$HERE/cf_common.sh"
cf_usage() { sed -n '2,13p' "$HERE/roa-life-redirect.sh"; }
cf_parse_args "$@"

ZONE=roa.life
if [[ $CF_APPLY == 1 ]]; then
  cf_begin_apply
else
  cf_note "DRY RUN: nothing is sent. The planned calls follow, one JSON object per line. Add --apply to send them."
fi

for host in roa.life www.roa.life; do
  cf_ensure_record "$ZONE" A "$host" 192.0.2.1 true
  cf_ensure_record "$ZONE" AAAA "$host" 100:: true
done
cf_ensure_setting "$ZONE" always_use_https '"on"'
cf_ensure_setting "$ZONE" min_tls_version '"1.2"'
cf_ensure_redirects "$ZONE" "[$(cf_redirect_rule roa_life_to_network '(http.host in {\"roa.life\" \"www.roa.life\"})' https://roa.network 'roa.life to roa.network')]"

if [[ $CF_APPLY == 1 ]]; then
  cf_note "done: roa.life redirects to roa.network"
else
  cf_note "DRY RUN finished: $CF_STEP planned call(s), nothing sent"
fi
