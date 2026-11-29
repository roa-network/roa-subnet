#!/usr/bin/env bash
# ROA dry run, Ring 1: start a private local Bittensor chain in Docker.
#
# What it does
#   Runs the official image ghcr.io/raofoundation/subtensor-localnet at a PINNED tag,
#   with the two node ports published on the loopback address only.
#
# What it never does
#   It touches no wallet and no key, registers nothing, and talks to no public chain.
#   The chain it starts is private and worthless: its test account "Alice" has a
#   public seed, which must never be used on any other chain.
#
# Usage
#   scripts/localnet_up.sh            start the chain
#   scripts/localnet_up.sh --print    only print the docker command (needs no docker)
#
# Settings (environment, all optional)
#   ROA_LOCALNET_TAG      image tag; default from scripts/localnet.lock (v490)
#   ROA_LOCALNET_DIGEST   image digest sha256:...; default from scripts/localnet.lock
#   ROA_LOCALNET_NAME     container name; default roa-localnet
#   ROA_LOCALNET_BLOCKS   fast (0.25 s blocks, default) or real (12 s blocks)
#   ROA_LOCALNET_VOLUME   name of a docker volume to keep the chain state; default none
#
# Source for the commands: Bittensor docs, guide "local development"
# (read 2026-11-12).
set -euo pipefail

IMAGE="ghcr.io/raofoundation/subtensor-localnet"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCK="$HERE/localnet.lock"

lock_value() {
  # Read KEY=VALUE from the lock file without running it as code.
  local key="$1"
  [ -f "$LOCK" ] || return 0
  grep -E "^${key}=" "$LOCK" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]' || true
}

TAG="${ROA_LOCALNET_TAG:-$(lock_value TAG)}"
DIGEST="${ROA_LOCALNET_DIGEST:-$(lock_value DIGEST)}"
NAME="${ROA_LOCALNET_NAME:-roa-localnet}"
BLOCKS="${ROA_LOCALNET_BLOCKS:-fast}"
VOLUME="${ROA_LOCALNET_VOLUME:-}"
PRINT_ONLY=0
[ "${1:-}" = "--print" ] && PRINT_ONLY=1

fail() { echo "localnet_up: $*" >&2; exit 2; }

# A moving tag (devnet, testnet, main, latest) can change from one day to the next.
# Only an immutable release tag or an exact commit is accepted.
if ! [[ "$TAG" =~ ^v[0-9]+$ || "$TAG" =~ ^sha-[0-9a-f]{7,40}$ ]]; then
  fail "refused: tag '$TAG' is not pinned. Use v<spec_version> (for example v490) or sha-<commit>."
fi
if [ -n "$DIGEST" ] && ! [[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  fail "refused: digest must look like sha256:<64 hex characters>."
fi
[[ "$NAME" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$ ]] || fail "refused: bad container name."
[ -z "$VOLUME" ] || [[ "$VOLUME" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$ ]] || fail "refused: bad volume name."

case "$BLOCKS" in
  fast) FAST_ARG="True" ;;
  real) FAST_ARG="False" ;;
  *) fail "ROA_LOCALNET_BLOCKS must be fast or real." ;;
esac

if [ -n "$DIGEST" ]; then
  REF="$IMAGE@$DIGEST"
else
  REF="$IMAGE:$TAG"
fi

# Ports on the loopback address only: this chain has a public test key with sudo.
CMD=(docker run -d --rm --name "$NAME" -p 127.0.0.1:9944:9944 -p 127.0.0.1:9945:9945)
if [ -n "$VOLUME" ]; then
  CMD+=(-v "$VOLUME:/tmp" "$REF" "$FAST_ARG" --no-purge)
elif [ "$BLOCKS" = "real" ]; then
  CMD+=("$REF" "$FAST_ARG")
else
  CMD+=("$REF")
fi

if [ "$PRINT_ONLY" -eq 1 ]; then
  printf '%q ' "${CMD[@]}"
  printf '\n'
  exit 0
fi

command -v docker >/dev/null 2>&1 || fail "docker is not installed on this machine."
if docker ps -a --format '{{.Names}}' | grep -Fxq "$NAME"; then
  fail "a container named '$NAME' already exists. Stop it first: scripts/localnet_down.sh"
fi
if [ -n "$VOLUME" ]; then
  docker volume inspect "$VOLUME" >/dev/null 2>&1 || docker volume create "$VOLUME" >/dev/null
fi

echo "localnet_up: pulling $REF"
docker pull "$REF"
PULLED="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$REF" | grep -F "$IMAGE@" | head -n 1 | cut -d@ -f2 || true)"
echo "localnet_up: image digest: ${PULLED:-unknown}"
if [ -n "$DIGEST" ] && [ "$PULLED" != "$DIGEST" ]; then
  fail "the pulled image has digest '$PULLED', not the pinned '$DIGEST'. Nothing was started."
fi
if [ -z "$DIGEST" ]; then
  echo "localnet_up: NOT PINNED BY DIGEST YET. Write this line into scripts/localnet.lock:"
  echo "    DIGEST=${PULLED:-<digest>}"
fi

"${CMD[@]}" >/dev/null
echo "localnet_up: container '$NAME' started; waiting for the node on 127.0.0.1:9944"
for _ in $(seq 1 90); do
  if (exec 3<>/dev/tcp/127.0.0.1/9944) 2>/dev/null; then
    exec 3>&- 3<&- || true
    echo "localnet_up: the node is up."
    echo "  endpoint       ws://127.0.0.1:9944   (network name: local)"
    echo "  blocks         $BLOCKS  (fast = 0.25 s: every clock on the chain runs 48 times faster)"
    echo "  stop           scripts/localnet_down.sh"
    echo "  reminder       the test account Alice has a PUBLIC seed. Never use it on another chain."
    exit 0
  fi
  sleep 1
done
echo "localnet_up: the node did not answer within 90 seconds. Last log lines:" >&2
docker logs --tail 30 "$NAME" >&2 || true
exit 1
