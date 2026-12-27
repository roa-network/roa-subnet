#!/bin/bash
# Read-only checks of the ROA local chain on 127.0.0.1:19944 (owner decision #6039 c).
# Usage on the build host: bash scripts/localchain_check.sh [fast|real|exact]
set -u
rpc() { curl -fsS --max-time 5 -H 'Content-Type: application/json' -d "{\"id\":1,\"jsonrpc\":\"2.0\",\"method\":\"$1\",\"params\":$2}" http://127.0.0.1:19944; }
rpc system_health '[]' | jq -c .result                     # peers 0, isSyncing false
rpc state_getRuntimeVersion '[]' | jq -r .result.specVersion  # 490
rpc chain_getHeader '[]' | jq -r .result.number               # rising
rpc chain_getFinalizedHead '[]' | jq -r .result               # changes over time (single-voter GRANDPA)
rpc state_getStorage '["0x3a636f6465"]' | jq -r .result | cut -c3- | python3 -c 'import sys,hashlib; print("code sha256", hashlib.sha256(bytes.fromhex(sys.stdin.read().strip())).hexdigest())'
ss -ltnp | grep node-subtensor                                # only 127.0.0.1/[::1]:19944 and 127.0.0.1:30433
systemctl show roa-localchain@${1:-fast} -p MainPID -p MemoryCurrent -p CPUUsageNSec
journalctl -u roa-localchain@${1:-fast} -n 30 --no-pager
