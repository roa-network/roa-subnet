#!/usr/bin/env bash
# ROA secret scan. Run it before every commit and before anything leaves the build machine.
#
# Refuses: PEM blocks (private keys and certificates), recovery phrases (mnemonics),
# wallet key-file fields, API tokens of the common providers, credentials in URLs,
# key/wallet/.env file names, and host or IP names from a deny list kept OUTSIDE the repo.
#
# Usage: scripts/secret_scan.sh [--no-denylist | --push] [PATH ...]
#   --push: the scan before anything leaves the build machine. The deny list (owner, host
#     and IP names, kept outside the repo) is then required; --no-denylist is refused.
#   PATH defaults to the repository root (the folder above scripts/).
#   ROA_SCAN_DENYLIST=/absolute/path/outside/the/repo   one grep -E pattern per line
#     (see scripts/secret_patterns.example). Required unless --no-denylist is given.
# Exit: 0 clean, 1 findings, 2 usage or setup error.
# The output names the file, the line and the rule. It never prints the matched text.
# A token-like test value under a tests/ folder may carry the marker "roa-scan: allow";
# the marker never silences PEM blocks, phrases, key-file fields, bare tokens, file names
# or the deny list, and is ignored outside tests/.
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/.." && pwd -P)

die() { printf 'secret_scan: %s\n' "$*" >&2; exit 2; }
inside() { [[ $1 == "$2" || $1 == "$2"/* ]]; }

use_denylist=1
push=0
args=()
while (($#)); do
  case $1 in
    --no-denylist) use_denylist=0 ;;
    --push) push=1 ;;
    -h|--help) sed -n '2,17p' "${BASH_SOURCE[0]}"; exit 0 ;;
    --) shift; args+=("$@"); break ;;
    -*) die "unknown option (see --help)" ;;
    *) args+=("$1") ;;
  esac
  shift
done
((${#args[@]})) || args=("$REPO_ROOT")
((push == 0 || use_denylist == 1)) || die "a push scan needs the deny list: --no-denylist is refused with --push"

roots=()
for p in "${args[@]}"; do
  [[ -e $p || -L $p ]] || die "no such path: $p"
  roots+=("$(readlink -f -- "$p")")
done

TMP=$(mktemp -d)
trap 'rm -rf -- "$TMP"' EXIT

# --- the deny list (host and IP names; kept outside the repo) -----------------
if ((use_denylist)); then
  dl=${ROA_SCAN_DENYLIST:-}
  [[ -n $dl ]] || die "ROA_SCAN_DENYLIST is not set. Point it at the host/IP deny list kept outside the repo, or pass --no-denylist to run only the generic checks."
  [[ $dl == /* ]] || die "ROA_SCAN_DENYLIST must be an absolute path"
  [[ -f $dl && ! -L $dl && -r $dl ]] || die "the deny list is not a readable regular file"
  dl_real=$(readlink -f -- "$dl")
  ! inside "$dl_real" "$REPO_ROOT" || die "the deny list is inside the repository. Keep it outside, so the repo carries no host names."
  for r in "${roots[@]}"; do
    ! inside "$dl_real" "$r" || die "the deny list is inside a scanned path"
  done
  grep -v -E '^[[:space:]]*(#|$)' -- "$dl" > "$TMP/deny" || true
  [[ -s $TMP/deny ]] || die "the deny list has no patterns"
  rc=0
  grep -E -f "$TMP/deny" /dev/null > /dev/null 2>&1 || rc=$?
  ((rc <= 1)) || die "the deny list has a pattern grep -E cannot read (patterns not printed)"
fi

# --- the files ----------------------------------------------------------------
files=()
while IFS= read -r -d '' f; do
  files+=("$f")
done < <(
  for r in "${roots[@]}"; do
    if [[ -d $r && ! -L $r ]]; then
      find "$r" \( -name .git -o -name __pycache__ -o -name .pytest_cache -o -name .mypy_cache \
        -o -name node_modules -o -name .venv -o -name venv -o -name .wrangler \) -prune \
        -o \( -type f -o -type l \) -print0
    else
      printf '%s\0' "$r"
    fi
  done
)
if ((${#files[@]} == 0)); then
  printf 'secret_scan: nothing to scan\n'
  exit 0
fi

findings=0
report() { # file line rule
  findings=$((findings + 1))
  printf '%s:%s: %s\n' "$1" "$2" "$3"
}

# --- file names -----------------------------------------------------------------
regular=()
for f in "${files[@]}"; do
  base=${f##*/}
  lower=${base,,}
  case $lower in
    .env.example|.env.sample|.env.template|*.env.example|*.env.sample) ;;
    .env|.env.*|*.env) report "$f" 0 "env-file (an environment file may hold secrets; commit a *.env.example with names only)" ;;
  esac
  case $lower in
    *.pem|*.key|*.p12|*.pfx|*.jks|*.keystore|*.ppk|*.hotkey|*.coldkey|*.asc|*.gpg) report "$f" 0 "key-file name" ;;
    id_rsa|id_dsa|id_ecdsa|id_ed25519|id_ecdsa_sk|id_ed25519_sk) report "$f" 0 "ssh private key file name" ;;
    coldkey|.netrc|.pgpass|.git-credentials) report "$f" 0 "wallet or credential file name" ;;
    *.token|*cf-token*|*cf_token*) report "$f" 0 "token file name (tokens live outside the repo)" ;;
    scan-denylist*) report "$f" 0 "deny list file name (the deny list lives outside the repo)" ;;
    *.sqlite|*.sqlite3|*.db) report "$f" 0 "database file name (local state is never committed)" ;;
  esac
  case /$f/ in
    */hotkeys/*|*/.bittensor/*) report "$f" 0 "wallet folder (hotkeys/ or .bittensor/)" ;;
  esac
  if [[ -f $f && ! -L $f ]]; then
    regular+=("$f")
  fi
done

if [[ -s $TMP/deny ]]; then
  printf '%s\n' "${files[@]}" > "$TMP/names"
  while IFS= read -r hit; do
    report "${files[$((${hit%%:*} - 1))]}" 0 "deny list (file name; pattern not printed)"
  done < <(grep -n -E -f "$TMP/deny" "$TMP/names" || true)
fi

if ((${#regular[@]} == 0)); then
  if ((findings)); then
    printf 'secret_scan: %d finding(s)\n' "$findings" >&2
    exit 1
  fi
  printf 'secret_scan: clean (no regular files)\n'
  exit 0
fi

# --- file contents ----------------------------------------------------------------
# Each rule: name | grep flags | pattern | may the allow marker silence it (1/0).
# The patterns are written so that their own text does not match them.
Q="[\"']"
RULES=(
  "pem-block (private key or certificate)|-E|-----BEGIN [A-Z0-9 ]+-----|0"
  "wallet key-file field|-E|\"(secretPhrase|secretSeed|privateKey|private_key|mnemonic)\"[[:space:]]*:[[:space:]]*\"[^\"]{8,}|0"
  "hex private key or seed|-iE|(private[_ -]?key|priv[_ -]?key|secret[_ -]?seed|seed[_ -]?hex)${Q}?[[:space:]]*[:=][[:space:]]*${Q}?(0x)?[0-9a-f]{64}|0"
  "recovery phrase (assignment)|-iE|(mnemonic|seed[_ -]?phrase|recovery[_ -]?phrase|secret[_ -]?phrase)${Q}?[[:space:]]*[:=][[:space:]]*${Q}?[a-z]{3,8}( [a-z]{3,8}){11,23}|0"
  "recovery phrase (12 to 24 words on a line)|-E|^[[:space:]]*${Q}?[a-z]{3,8}( [a-z]{3,8}){11,23}${Q}?[[:space:],]*$|0"
  "api token (sk- key)|-E|(^|[^A-Za-z0-9_-])sk-(ant-|proj-|live-|or-)?[A-Za-z0-9_-]{24,}|1"
  "api token (GitHub)|-E|(^|[^A-Za-z0-9_])(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})|1"
  "api token (AWS access key id)|-E|(^|[^A-Za-z0-9])(AKIA|ASIA)[0-9A-Z]{16}([^A-Za-z0-9]|$)|1"
  "api token (Slack)|-E|(^|[^A-Za-z0-9])xox[abposr]-[A-Za-z0-9-]{10,}|1"
  "api token (Google)|-E|(^|[^A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}|1"
  "api token (GitLab)|-E|(^|[^A-Za-z0-9_-])glpat-[A-Za-z0-9_-]{20,}|1"
  "api token (Stripe)|-E|(^|[^A-Za-z0-9_])(sk|rk)_(live|test)_[A-Za-z0-9]{16,}|1"
  "api token (Hugging Face)|-E|(^|[^A-Za-z0-9_])hf_[A-Za-z0-9]{30,}|1"
  "bot token (Telegram)|-E|(^|[^0-9])[0-9]{8,10}:[A-Za-z0-9_-]{35}([^A-Za-z0-9_-]|$)|1"
  "authorization header with a value|-E|[Aa]uthorization:[[:space:]]*(Bearer|Basic|token)[[:space:]]+[A-Za-z0-9._~+/=-]{20,}|1"
  "credentials in a URL|-E|[a-z][a-z0-9+.-]*://[^/[:space:]:@\"'<>{}]+:[^/[:space:]@\"'<>{}]{6,}@|1"
)

for rule in "${RULES[@]}"; do
  name=${rule%%|*}
  rest=${rule#*|}
  flags=${rest%%|*}
  rest=${rest#*|}
  allow=${rest##*|}
  pat=${rest%|*}
  rc=0
  grep -nIHZ "$flags" -e "$pat" -- "${regular[@]}" > "$TMP/hits" || rc=$?
  ((rc <= 1)) || die "grep failed while scanning (rule: $name)"
  while IFS= read -r -d '' f && IFS= read -r rest; do
    line=${rest%%:*}
    text=${rest#*:}
    if [[ $allow == 1 && $text == *"roa-scan: allow"* && $f == */tests/* ]]; then
      continue
    fi
    report "$f" "$line" "$name"
  done < "$TMP/hits"
done

# A generic "secret = '<value>'" rule. A value counts only if it has a letter and a digit
# and no placeholder look, so names of variables and empty examples pass.
assign='(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|api[_-]?token|bearer[_-]?token|secret[_-]?key|client[_-]?secret|private[_-]?token|password|passwd|secret|token)["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"'][^"'"'"'[:space:]]{20,}["'"'"']'
rc=0
grep -nIHZ -i -E -e "$assign" -- "${regular[@]}" > "$TMP/assign" || rc=$?
((rc <= 1)) || die "grep failed while scanning (rule: secret assignment)"
while IFS= read -r -d '' f && IFS= read -r rest; do
  line=${rest%%:*}
  text=${rest#*:}
  [[ $text == *"roa-scan: allow"* && $f == */tests/* ]] && continue
  hit=0
  while IFS= read -r m; do
    v=${m%[\"\']}
    v=${v##*[\"\']}
    [[ $v =~ [0-9] && $v =~ [A-Za-z] ]] || continue
    [[ $v == \$* || $v == *'{'* || $v == *'<'* ]] && continue
    case ${v,,} in *example*|*placeholder*|*changeme*|*xxxx*|*your*|*dummy*|*redacted*) continue ;; esac
    hit=1
  done < <(grep -o -i -E -e "$assign" <<< "$text" || true)
  ((hit == 0)) || report "$f" "$line" "secret assignment with a value"
done < "$TMP/assign"

# A bare token alone on a line: 40 characters of letters, digits, _ and - that mix upper
# case, lower case and digits (the shape of a Cloudflare API token). Hex hashes do not mix
# cases, so they pass. The allow marker does not silence it.
rc=0
grep -nIHZ -E -e '^[[:space:]]*[A-Za-z0-9_-]{40}[[:space:]]*$' -- "${regular[@]}" > "$TMP/bare" || rc=$?
((rc <= 1)) || die "grep failed while scanning (rule: bare token)"
while IFS= read -r -d '' f && IFS= read -r rest; do
  v=${rest#*:}
  v=${v//[[:space:]]/}
  [[ $v =~ [A-Z] && $v =~ [a-z] && $v =~ [0-9] ]] || continue
  report "$f" "${rest%%:*}" "bare token alone on a line"
done < "$TMP/bare"

# --- the deny list on contents ------------------------------------------------------
if [[ -s $TMP/deny ]]; then
  rc=0
  grep -nIHZ -E -f "$TMP/deny" -- "${regular[@]}" > "$TMP/denyhits" || rc=$?
  ((rc <= 1)) || die "grep failed while scanning (deny list)"
  while IFS= read -r -d '' f && IFS= read -r rest; do
    report "$f" "${rest%%:*}" "deny list (pattern not printed)"
  done < "$TMP/denyhits"
fi

if ((findings)); then
  printf 'secret_scan: %d finding(s). Nothing from the matched lines was printed.\n' "$findings" >&2
  exit 1
fi
if ((use_denylist)); then dmode=on; else dmode=off; fi
printf 'secret_scan: clean (%d files, deny list %s)\n' "${#files[@]}" "$dmode"
