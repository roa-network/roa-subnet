#!/usr/bin/env bash
# ROA dry run: stop the private local chain started by scripts/localnet_up.sh.
#
# Usage
#   scripts/localnet_down.sh                           stop the container
#   scripts/localnet_down.sh --remove-volume NAME --yes
#                                                      stop it and delete the named state volume
#
# It only ever touches the container named ROA_LOCALNET_NAME (default roa-localnet)
# and, when asked twice (--remove-volume and --yes), one named docker volume.
set -euo pipefail

NAME="${ROA_LOCALNET_NAME:-roa-localnet}"
VOLUME=""
YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --remove-volume) VOLUME="${2:-}"; shift 2 ;;
    --yes) YES=1; shift ;;
    *) echo "localnet_down: unknown argument '$1'" >&2; exit 2 ;;
  esac
done
[[ "$NAME" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$ ]] || { echo "localnet_down: bad container name" >&2; exit 2; }
command -v docker >/dev/null 2>&1 || { echo "localnet_down: docker is not installed on this machine." >&2; exit 2; }

if docker ps -a --format '{{.Names}}' | grep -Fxq "$NAME"; then
  docker stop "$NAME" >/dev/null
  echo "localnet_down: container '$NAME' stopped."
else
  echo "localnet_down: no container named '$NAME'."
fi

if [ -n "$VOLUME" ]; then
  [[ "$VOLUME" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$ ]] || { echo "localnet_down: bad volume name" >&2; exit 2; }
  if [ "$YES" -ne 1 ]; then
    echo "localnet_down: to delete the volume '$VOLUME' add --yes. Nothing was deleted." >&2
    exit 2
  fi
  docker volume rm "$VOLUME" >/dev/null
  echo "localnet_down: volume '$VOLUME' deleted."
fi
