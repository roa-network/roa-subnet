# shellcheck shell=bash
# Shared code for deploy/cloudflare/*.sh. Sourced by those scripts; never run on its own.
#
# What this file guarantees (tests: tests/test_secret_scan.py, section "Cloudflare"):
# - Dry run is the default. Nothing is sent unless --apply is given. A dry run needs no
#   token, no account id, no curl and no jq: it prints the planned API calls, one JSON
#   object per line, with {zone:<name>} and {account} in place of the real ids.
# - The API token is read from the file named by ROA_CF_TOKEN_FILE: an absolute path to a
#   regular file (not a symlink), mode 600 or 400, owned by the caller, outside the
#   repository. It is kept in a shell variable that is never exported and handed to curl on
#   standard input (curl --config -). It is never an argument, never in the environment of
#   a child process, never printed.
# - The token must belong to the DEDICATED ROA Cloudflare account: ROA_CF_ACCOUNT_ID must be
#   set, and every zone the token can see must be roa.network or roa.life in that account.
# - Before any write, every Pages project the plan names must exist, and a Pages custom
#   domain is attached before its CNAME is written (a CNAME without the attached domain
#   answers 522). The token must see exactly one account: ROA_CF_ACCOUNT_ID.
# - The run stops when shell tracing is on (bash -x would print the token).
# - Nothing existing is deleted or overwritten. A DNS record or redirect rule that differs
#   from the plan stops the run with "Nothing was changed". Zone settings (SSL mode, Always
#   Use HTTPS, minimum TLS) are set to the listed values.
# Docs read 2026-11-12 18:29Z: developers.cloudflare.com/api/resources/dns/subresources/records/methods/create/,
# .../rules/url-forwarding/single-redirects/create-api/, .../api/resources/pages/subresources/projects/subresources/domains/methods/create/
# Docs read 2026-11-12 20:31Z: developers.cloudflare.com/pages/configuration/custom-domains/ (CNAME before the
# domain is attached: 522), .../api/resources/pages/subresources/projects/methods/get/, .../api/resources/accounts/methods/list/

CF_API_BASE="https://api.cloudflare.com/client/v4"
CF_APPLY=0
CF_TOKEN=""
CF_ACCOUNT=""
CF_STEP=0
CF_TMP=""
CF_STATUS=""

cf_die() { printf '%s: %s\n' "${CF_SCRIPT:-cloudflare}" "$*" >&2; exit 2; }
cf_note() { printf '%s: %s\n' "${CF_SCRIPT:-cloudflare}" "$*" >&2; }

cf_repo_root() { (cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P); }

cf_parse_args() {
  CF_APPLY=0
  while (($#)); do
    case $1 in
      --apply) CF_APPLY=1 ;;
      --dry-run) CF_APPLY=0 ;;
      -h|--help) cf_usage; exit 0 ;;
      *) cf_die "unknown argument refused (not echoed). Options: --dry-run (default), --apply. The token is never an argument: set ROA_CF_TOKEN_FILE." ;;
    esac
    shift
  done
}

# --- input checks (all values end up inside JSON, so they are checked, not escaped) ---
cf_is_host() { [[ $1 =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ ]]; }
cf_is_project() { [[ $1 =~ ^[a-z0-9]([a-z0-9-]{0,56}[a-z0-9])?$ ]]; }
cf_is_ipv4() {
  local o='(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])'
  [[ $1 =~ ^$o\.$o\.$o\.$o$ ]]
}
cf_is_ipv6() { [[ $1 =~ ^[0-9a-fA-F:]+$ && $1 == *:*:* && ${#1} -le 39 ]]; }
cf_is_public_ipv4() {
  cf_is_ipv4 "$1" || return 1
  case $1 in
    0.*|10.*|127.*|169.254.*|192.168.*|192.0.0.*|192.0.2.*|198.51.100.*|203.0.113.*|198.1[89].*) return 1 ;;
    172.1[6-9].*|172.2[0-9].*|172.3[01].*) return 1 ;;
    100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*) return 1 ;;  # CGNAT and tailnets
    22[4-9].*|2[3-5][0-9].*) return 1 ;;
  esac
}
cf_is_public_ipv6() {
  cf_is_ipv6 "$1" || return 1
  case ${1,,} in
    ::1|fc*|fd*|fe8*|fe9*|fea*|feb*|2001:db8:*|2001:0db8:*|fd7a:115c:a1e0:*) return 1 ;;
  esac
}

# --- the token and the account --------------------------------------------------
# Shell tracing would print every expanded command, the token included.
cf_refuse_tracing() {
  case $- in
    *x*) cf_die "shell tracing is on (bash -x or xtrace): it would print the token. Run the script without it. Nothing was sent." ;;
  esac
}

cf_load_token() {
  cf_refuse_tracing
  local f=${ROA_CF_TOKEN_FILE:-} mode owner size repo real
  [[ -n $f ]] || cf_die "ROA_CF_TOKEN_FILE is not set (absolute path to a mode-600 file that holds the token)"
  [[ $f == /* ]] || cf_die "ROA_CF_TOKEN_FILE must be an absolute path"
  [[ ! -L $f ]] || cf_die "the token file must not be a symlink"
  [[ -f $f ]] || cf_die "the token file does not exist or is not a regular file"
  mode=$(stat -c '%a' -- "$f")
  owner=$(stat -c '%u' -- "$f")
  size=$(stat -c '%s' -- "$f")
  [[ $mode == 600 || $mode == 400 ]] || cf_die "the token file has mode $mode; it must be 600 (chmod 600 on the file)"
  [[ $owner == "$(id -u)" ]] || cf_die "the token file must be owned by the user who runs this script"
  ((size > 0 && size < 1024)) || cf_die "the token file is empty or too large"
  repo=$(cf_repo_root)
  real=$(readlink -f -- "$f")
  [[ $real != "$repo" && $real != "$repo"/* ]] || cf_die "the token file is inside the repository; keep it outside"
  IFS= read -r CF_TOKEN < "$f" || true
  CF_TOKEN=${CF_TOKEN%$'\r'}
  if [[ ! $CF_TOKEN =~ ^[A-Za-z0-9_-]{20,200}$ ]]; then
    CF_TOKEN=""
    cf_die "the first line of the token file is not a Cloudflare API token"
  fi
}

cf_begin_apply() {
  cf_refuse_tracing
  command -v curl > /dev/null || cf_die "curl is needed for --apply"
  command -v jq > /dev/null || cf_die "jq is needed for --apply"
  CF_ACCOUNT=${ROA_CF_ACCOUNT_ID:-}
  [[ $CF_ACCOUNT =~ ^[0-9a-f]{32}$ ]] || cf_die "ROA_CF_ACCOUNT_ID must be the 32-character id of the dedicated ROA account"
  cf_load_token
  CF_TMP=$(mktemp -d)
  trap 'rm -rf -- "$CF_TMP"' EXIT
  cf_check_dedicated_account
}

# One API call. The body goes to $CF_TMP/body, the HTTP status to CF_STATUS.
cf_api() {
  local method=$1 path=$2 body=${3-}
  cf_refuse_tracing
  [[ $CF_APPLY == 1 && -n $CF_TOKEN && -n $CF_TMP ]] || cf_die "internal error: API call outside --apply"
  local args=(--silent --show-error --proto '=https' --tlsv1.2 --max-time 30
    --request "$method" --header 'Content-Type: application/json'
    --output "$CF_TMP/body" --write-out '%{http_code}')
  if [[ -n $body ]]; then
    args+=(--data-binary "$body")
  fi
  # The token reaches curl on standard input only (printf is a shell builtin: no argv).
  CF_STATUS=$(printf 'header = "Authorization: Bearer %s"\n' "$CF_TOKEN" | curl --config - "${args[@]}" "$CF_API_BASE$path") \
    || cf_die "the request $method $path did not complete"
}
cf_ok() { [[ $CF_STATUS == 2?? ]] && jq -e '.success == true' "$CF_TMP/body" > /dev/null 2>&1; }
cf_fail() {
  local errs
  errs=$(jq -c '[.errors[]? | {code, message}]' "$CF_TMP/body" 2> /dev/null || echo unreadable)
  cf_die "$1 failed: HTTP $CF_STATUS, errors $errs. Nothing more was sent."
}

cf_check_dedicated_account() {
  cf_api GET "/zones?per_page=50"
  cf_ok || cf_fail "listing the zones this token can see"
  local total bad
  total=$(jq '.result_info.total_count // (.result | length)' "$CF_TMP/body")
  ((total <= 50)) || cf_die "the token can see $total zones: this is not the dedicated ROA account"
  bad=$(jq --arg a "$CF_ACCOUNT" '[.result[] | select(.account.id != $a or ((.name == "roa.network" or .name == "roa.life") | not))] | length' "$CF_TMP/body")
  [[ $bad == 0 ]] || cf_die "the token can see $bad zone(s) outside roa.network/roa.life or outside ROA_CF_ACCOUNT_ID. Use a token of the dedicated ROA account, scoped to those two zones. Nothing was changed."
  cp -- "$CF_TMP/body" "$CF_TMP/zones.json"
  # A token that sees no zone yet, or a second account, must not pass: list the accounts too.
  local accounts
  cf_api GET "/accounts?per_page=50"
  cf_ok || cf_fail "listing the accounts this token can see (the token needs to read its own account)"
  accounts=$(jq -r '[.result[]?.id] | join(" ")' "$CF_TMP/body")
  [[ $accounts == "$CF_ACCOUNT" ]] || cf_die "the token must see exactly one account, ROA_CF_ACCOUNT_ID; it sees another set. Use a token of the dedicated ROA account only. Nothing was changed."
}

# A Pages project must exist before anything that points at it is written.
cf_require_pages_project() { # PROJECT
  local project=$1
  cf_is_project "$project" || cf_die "bad Pages project in the plan"
  if [[ $CF_APPLY != 1 ]]; then
    cf_plan GET "/accounts/{account}/pages/projects/$project"
    return 0
  fi
  cf_api GET "/accounts/$CF_ACCOUNT/pages/projects/$project"
  [[ $CF_STATUS != 404 ]] || cf_die "Pages project $project does not exist yet. Deploy it first (deploy/pages/README.md). Nothing was changed."
  cf_ok || cf_fail "reading Pages project $project"
}

cf_zone_id() {
  local id
  id=$(jq -r --arg n "$1" '.result[] | select(.name == $n) | .id' "$CF_TMP/zones.json")
  [[ $id =~ ^[0-9a-f]{32}$ ]] || cf_die "zone $1 is not in the dedicated account yet. Add it in the dashboard first (the registrar's nameserver change is the domain owner's step)."
  printf '%s' "$id"
}

# --- planning ---------------------------------------------------------------------
cf_plan() { # METHOD PATH [BODY]
  CF_STEP=$((CF_STEP + 1))
  if [[ -n ${3-} ]]; then
    printf '{"step":%d,"method":"%s","path":"%s","body":%s}\n' "$CF_STEP" "$1" "$2" "$3"
  else
    printf '{"step":%d,"method":"%s","path":"%s"}\n' "$CF_STEP" "$1" "$2"
  fi
}

# DNS record: create it, or leave it if identical, or stop if it differs.
cf_ensure_record() { # ZONE TYPE NAME CONTENT PROXIED(true|false)
  local zone=$1 type=$2 name=$3 content=$4 proxied=$5 body zid n same
  cf_is_host "$zone" && cf_is_host "$name" || cf_die "bad host name in the plan"
  [[ $type =~ ^(A|AAAA|CNAME)$ && $proxied =~ ^(true|false)$ ]] || cf_die "bad record type in the plan"
  body=$(printf '{"type":"%s","name":"%s","content":"%s","proxied":%s,"ttl":1,"comment":"roa deploy/cloudflare"}' "$type" "$name" "$content" "$proxied")
  if [[ $CF_APPLY != 1 ]]; then
    cf_plan POST "/zones/{zone:$zone}/dns_records" "$body"
    return 0
  fi
  zid=$(cf_zone_id "$zone")
  cf_api GET "/zones/$zid/dns_records?type=$type&name=$name"
  cf_ok || cf_fail "reading $type $name"
  n=$(jq '.result | length' "$CF_TMP/body")
  if [[ $n == 0 ]]; then
    cf_api POST "/zones/$zid/dns_records" "$body"
    cf_ok || cf_fail "creating $type $name"
    cf_note "created $type $name"
    return 0
  fi
  same=$(jq --arg c "$content" --argjson p "$proxied" '[.result[] | select((.content | ascii_downcase) == ($c | ascii_downcase) and .proxied == $p)] | length' "$CF_TMP/body")
  if ((same >= 1)); then
    cf_note "unchanged $type $name"
  else
    cf_die "$type $name already exists with other content or another proxy setting. Nothing was changed. Fix it by hand in the dashboard, then run again."
  fi
}

# Zone setting: PATCH only when the value differs.
cf_ensure_setting() { # ZONE SETTING VALUE_JSON
  local zone=$1 setting=$2 value=$3 zid now
  [[ $setting =~ ^[a-z_]+$ ]] || cf_die "bad setting name in the plan"
  if [[ $CF_APPLY != 1 ]]; then
    cf_plan PATCH "/zones/{zone:$zone}/settings/$setting" "{\"value\":$value}"
    return 0
  fi
  zid=$(cf_zone_id "$zone")
  cf_api GET "/zones/$zid/settings/$setting"
  cf_ok || cf_fail "reading setting $setting"
  now=$(jq -c '.result.value' "$CF_TMP/body")
  if [[ $now == "$value" ]]; then
    cf_note "unchanged setting $setting"
    return 0
  fi
  cf_api PATCH "/zones/$zid/settings/$setting" "{\"value\":$value}"
  cf_ok || cf_fail "setting $setting"
  cf_note "set $setting to $value (was $now)"
}

# One Single Redirect rule (Rulesets API, phase http_request_dynamic_redirect), 301,
# path and query string kept. EXPR must already have its quotes escaped for JSON.
cf_redirect_rule() { # REF EXPR TARGET_ORIGIN DESCRIPTION
  [[ $1 =~ ^roa_[a-z0-9_]+$ ]] || cf_die "redirect rule refs start with roa_"
  [[ $3 =~ ^https://[a-z0-9.-]+$ ]] || cf_die "bad redirect target"
  printf '{"ref":"%s","description":"%s","expression":"%s","action":"redirect","action_parameters":{"from_value":{"status_code":301,"target_url":{"expression":"concat(\\"%s\\", http.request.uri.path)"},"preserve_query_string":true}}}' "$1" "$4" "$2" "$3"
}

# The redirect phase of a zone: create it, replace it only if every rule in it is ours
# (ref starts with roa_), otherwise stop.
cf_ensure_redirects() { # ZONE RULES_JSON_ARRAY
  local zone=$1 rules=$2 zid foreign same phase=http_request_dynamic_redirect
  if [[ $CF_APPLY != 1 ]]; then
    cf_plan PUT "/zones/{zone:$zone}/rulesets/phases/$phase/entrypoint" "{\"rules\":$rules}"
    return 0
  fi
  zid=$(cf_zone_id "$zone")
  cf_api GET "/zones/$zid/rulesets/phases/$phase/entrypoint"
  if [[ $CF_STATUS == 404 ]]; then
    cf_api POST "/zones/$zid/rulesets" "{\"name\":\"roa redirects\",\"kind\":\"zone\",\"phase\":\"$phase\",\"rules\":$rules}"
    cf_ok || cf_fail "creating the redirect rules of $zone"
    cf_note "created the redirect rules of $zone"
    return 0
  fi
  cf_ok || cf_fail "reading the redirect rules of $zone"
  foreign=$(jq '[.result.rules[]? | select((.ref // "") | startswith("roa_") | not)] | length' "$CF_TMP/body")
  [[ $foreign == 0 ]] || cf_die "the redirect rules of $zone hold $foreign rule(s) not made by these scripts. Nothing was changed."
  same=$(jq --argjson want "$rules" '[.result.rules[]? | {ref, expression, action, action_parameters}] == ($want | map({ref, expression, action, action_parameters}))' "$CF_TMP/body")
  if [[ $same == true ]]; then
    cf_note "unchanged redirect rules of $zone"
    return 0
  fi
  cf_api PUT "/zones/$zid/rulesets/phases/$phase/entrypoint" "{\"rules\":$rules}"
  cf_ok || cf_fail "writing the redirect rules of $zone"
  cf_note "wrote the redirect rules of $zone"
}

# A custom domain on a Pages project. The project must exist (deploy/pages/README.md).
cf_ensure_pages_domain() { # PROJECT HOST
  local project=$1 host=$2 have
  cf_is_project "$project" && cf_is_host "$host" || cf_die "bad Pages project or host in the plan"
  if [[ $CF_APPLY != 1 ]]; then
    cf_plan POST "/accounts/{account}/pages/projects/$project/domains" "{\"name\":\"$host\"}"
    return 0
  fi
  cf_api GET "/accounts/$CF_ACCOUNT/pages/projects/$project/domains"
  [[ $CF_STATUS != 404 ]] || cf_die "Pages project $project does not exist yet. Deploy it first (deploy/pages/README.md). Nothing more was sent."
  cf_ok || cf_fail "reading the domains of Pages project $project"
  have=$(jq --arg h "$host" '[.result[]? | select(.name == $h)] | length' "$CF_TMP/body")
  if ((have >= 1)); then
    cf_note "unchanged Pages domain $host on $project"
    return 0
  fi
  cf_api POST "/accounts/$CF_ACCOUNT/pages/projects/$project/domains" "{\"name\":\"$host\"}"
  cf_ok || cf_fail "adding $host to Pages project $project"
  cf_note "added Pages domain $host to $project"
}
