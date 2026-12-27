#!/bin/bash
# ROA local chain: official subtensor v490 node binaries WITHOUT Docker. Writes only /root/roa-localchain.
# Owner decision #6039 c (2026-11-13): native binaries, systemd unit roa-localchain@, build host, loopback only.
# Run on the build host in an owner turn only: bash scripts/localchain_fetch.sh  (pins: roa/cli/localchain.py)
set -euo pipefail
umask 077
REPO=raofoundation/subtensor-localnet
DEST=/root/roa-localchain
INDEX=sha256:b97bef3b67315697276c7138becb86a79ad6f195771d41501ef403b6c9587259
L_FAST=sha256:38a82a7d9b771b02029f45b3151bd9d45eaebb78c720e2280aa8cc8c5f2466a0
L_REAL=sha256:35c0186e267b3274704dfe9bc32546672c41a233f2a6c8b18aac5bf51eeed495
BIN_FAST=983fdfa3e4aea4495fb202d2a896942c1479f5d19368584f25449397c213b258
BIN_REAL=de20bd78fe85ec29d34dd013d04a2bf2a772068bed16bed002a28f6d98c7a45c
WASM=8835b086e8ac4257205f4057c894dc54efe8ce9087e8f2e81e2bd1f643eb8aa8
test ! -e "$DEST" || { echo "refused: $DEST exists"; exit 2; }
install -d -m 700 "$DEST" "$DEST/dl" "$DEST/bin" "$DEST/bin/fast" "$DEST/bin/real" "$DEST/bin/exact" "$DEST/wasm"
H=$(mktemp); trap 'rm -f "$H"' EXIT
TOKEN=$(curl -fsS --max-time 20 "https://ghcr.io/token?scope=repository:${REPO}:pull" | jq -r '.token')
printf 'Authorization: Bearer %s\n' "$TOKEN" > "$H"; unset TOKEN      # anonymous pull token, kept out of argv
GOT=$(curl -fsS --max-time 30 -D - -o /dev/null -H @"$H" -H 'Accept: application/vnd.oci.image.index.v1+json' \
  "https://ghcr.io/v2/${REPO}/manifests/v490" | tr -d '\r' | awk -F': ' 'tolower($1)=="docker-content-digest"{print $2}')
[ "$GOT" = "$INDEX" ] || { echo "refused: v490 points at $GOT, not $INDEX"; exit 3; }
for pair in "fast:$L_FAST" "real:$L_REAL"; do
  n=${pair%%:*}; d=${pair#*:}
  curl -fsSL --max-time 600 -o "$DEST/dl/$n.tgz" -H @"$H" "https://ghcr.io/v2/${REPO}/blobs/$d"
  echo "${d#sha256:}  $DEST/dl/$n.tgz" | sha256sum -c -
done
tar -xzf "$DEST/dl/fast.tgz" -C "$DEST/dl"     # layer holds only target/fast-runtime/release/node-subtensor
tar -xzf "$DEST/dl/real.tgz" -C "$DEST/dl"     # layer holds only target/non-fast-runtime/release/node-subtensor
install -m 700 "$DEST/dl/target/fast-runtime/release/node-subtensor" "$DEST/bin/fast/node-subtensor"
install -m 700 "$DEST/dl/target/non-fast-runtime/release/node-subtensor" "$DEST/bin/real/node-subtensor"
install -m 700 "$DEST/dl/target/non-fast-runtime/release/node-subtensor" "$DEST/bin/exact/node-subtensor"
printf '%s  %s\n' "$BIN_FAST" "$DEST/bin/fast/node-subtensor" "$BIN_REAL" "$DEST/bin/real/node-subtensor" "$BIN_REAL" "$DEST/bin/exact/node-subtensor" | sha256sum -c -
curl -fsSL --max-time 120 -o "$DEST/wasm/subtensor-v490.wasm" https://github.com/RaoFoundation/subtensor/releases/download/v490/subtensor.wasm
echo "$WASM  $DEST/wasm/subtensor-v490.wasm" | sha256sum -c -
printf 'SUBTENSOR_LOCALNET_RUNTIME_WASM=%s\n' "$DEST/wasm/subtensor-v490.wasm" > "$DEST/mode-exact.env"
rm -rf "$DEST/dl"
sha256sum "$DEST"/bin/*/node-subtensor "$DEST/wasm/subtensor-v490.wasm" > "$DEST/SHA256SUMS"
"$DEST/bin/fast/node-subtensor" --version
"$DEST/bin/real/node-subtensor" --help > "$DEST/help-v490.txt"
grep -cE -- '--(chain|one|force-authoring|base-path|rpc-port|listen-addr|no-mdns|reserved-only|no-telemetry|no-prometheus|unsafe-force-node-key-generation)\b' "$DEST/help-v490.txt"
