#!/usr/bin/env bash
# Fetch Cloudflare's published IP ranges and write the two Caddy include files that let
# only Cloudflare reach the ROA origin (see deploy/origin/Caddyfile).
#
# Sources (official): https://www.cloudflare.com/ips-v4  https://www.cloudflare.com/ips-v6
# Refuses to write when a list looks wrong: a line that is not a CIDR range, a prefix wider
# than /8 (IPv4) or /12 (IPv6), or fewer than 10 IPv4 / 5 IPv6 ranges. Writes atomically and
# keeps the previous files as *.prev. With --reload it runs "caddy validate" first, puts the
# previous files back if that fails, and only then reloads Caddy.
#
# Usage: update-cf-ips.sh [--print] [--reload]
#   --print    print the two files and write nothing
#   --reload   after writing: caddy validate, then systemctl reload caddy
# Settings: ROA_CADDY_CF_DIR (default /etc/caddy/cloudflare), ROA_CADDYFILE (default /etc/caddy/Caddyfile)
# Runs weekly from a timer or cron installed by hand on the server; needs no secret.
set -euo pipefail
export LC_ALL=C

die() { printf 'update-cf-ips: %s\n' "$*" >&2; exit 2; }

out_dir=${ROA_CADDY_CF_DIR:-/etc/caddy/cloudflare}
caddyfile=${ROA_CADDYFILE:-/etc/caddy/Caddyfile}
print=0
reload=0
while (($#)); do
  case $1 in
    --print) print=1 ;;
    --reload) reload=1 ;;
    -h|--help) sed -n '2,17p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) die "unknown argument" ;;
  esac
  shift
done
[[ $out_dir == /* ]] || die "ROA_CADDY_CF_DIR must be an absolute path"

fetch() {
  curl --silent --show-error --fail --proto '=https' --tlsv1.2 --max-time 20 "$1"
}

v4_raw=$(fetch https://www.cloudflare.com/ips-v4) || die "could not fetch the IPv4 list; nothing was written"
v6_raw=$(fetch https://www.cloudflare.com/ips-v6) || die "could not fetch the IPv6 list; nothing was written"

oct='(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])'
v4=()
while IFS= read -r line; do
  line=${line%$'\r'}
  [[ -z $line ]] && continue
  [[ $line =~ ^$oct\.$oct\.$oct\.$oct/([0-9]{1,2})$ ]] || die "the IPv4 list has a line that is not a range; nothing was written"
  bits=${BASH_REMATCH[5]}
  ((bits >= 8 && bits <= 32)) || die "the IPv4 list has a range wider than /8; nothing was written"
  v4+=("$line")
done <<< "$v4_raw"
v6=()
while IFS= read -r line; do
  line=${line%$'\r'}
  [[ -z $line ]] && continue
  [[ $line =~ ^[0-9a-f]{1,4}(:[0-9a-f]{0,4}){1,7}/([0-9]{1,3})$ ]] || die "the IPv6 list has a line that is not a range; nothing was written"
  bits=${BASH_REMATCH[2]}
  ((bits >= 12 && bits <= 128)) || die "the IPv6 list has a range wider than /12; nothing was written"
  v6+=("$line")
done <<< "$v6_raw"
((${#v4[@]} >= 10)) || die "the IPv4 list has only ${#v4[@]} ranges (expected 10 or more); nothing was written"
((${#v6[@]} >= 5)) || die "the IPv6 list has only ${#v6[@]} ranges (expected 5 or more); nothing was written"

ranges="${v4[*]} ${v6[*]}"
stamp=$(date -u +%Y-%m-%dT%H:%M:%SZ)
head="# Written by deploy/origin/update-cf-ips.sh at $stamp from https://www.cloudflare.com/ips-v4 and ips-v6 (${#v4[@]} + ${#v6[@]} ranges). Do not edit."
remote="$head
@cloudflare remote_ip $ranges"
trusted="$head
trusted_proxies static $ranges"

if ((print)); then
  printf '# --- remote.caddy ---\n%s\n# --- trusted.caddy ---\n%s\n' "$remote" "$trusted"
  exit 0
fi

mkdir -p -- "$out_dir"
put() { # name content
  local tmp
  tmp=$(mktemp "$out_dir/.$1.XXXXXX")
  printf '%s\n' "$2" > "$tmp"
  chmod 0644 "$tmp"
  if [[ -f $out_dir/$1 ]]; then
    cp -p -- "$out_dir/$1" "$out_dir/$1.prev"
  fi
  mv -f -- "$tmp" "$out_dir/$1"
}
put remote.caddy "$remote"
put trusted.caddy "$trusted"
printf 'update-cf-ips: wrote %s/remote.caddy and trusted.caddy (%d IPv4 + %d IPv6 ranges)\n' "$out_dir" "${#v4[@]}" "${#v6[@]}"

if ((reload)); then
  if ! caddy validate --config "$caddyfile" --adapter caddyfile > /dev/null; then
    for f in remote.caddy trusted.caddy; do
      if [[ -f $out_dir/$f.prev ]]; then
        cp -p -- "$out_dir/$f.prev" "$out_dir/$f"
      fi
    done
    die "caddy validate failed; the previous files were put back and Caddy was not reloaded"
  fi
  systemctl reload caddy
  printf 'update-cf-ips: caddy reloaded\n'
fi
