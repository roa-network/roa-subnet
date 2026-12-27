#!/usr/bin/env bash
# ROA v3: one command to start.
#
#   scripts/start.sh demo
#       One month of the mechanism in memory. Needs no network, no key, no coin.
#   scripts/start.sh miner --network local|test|finney --hotkey ADDRESS [--evidence FILE]
#       Is my hotkey registered, and what did I earn in a published epoch?
#   scripts/start.sh validator --network local|test|finney --inputs DIR --day YYYY-MM-DD
#                              [--live --key-path FILE] [--i-understand-mainnet]
#       One epoch of version 3 (python -m roa.economy validator): chain checks, evidence
#       file, weights. --inputs is the folder with members.json and settled-jobs.json.
#       This is not "python -m roa.validator": that is the older weight sender, which reads
#       a publish folder (--publish-dir) and takes no --inputs.
#   scripts/start.sh register-pow --network test|finney --hotkey ADDRESS --wallet NAME
#                                 --wallet-hotkey NAME [--live] [--i-understand-mainnet]
#       Register a miner by proof of work: no TAO needed. A dry run prints the btcli command.
#   scripts/start.sh check
#       The test suite.
#
# Networks: local reads config/networks/local.json, finney reads finney.json, and test
# reads test-615.json: the ROA subnet on the testnet (netuid 615).
# What it does: finds Python 3.12 with the package, takes that network file, and runs
# "python -m roa.economy <role> --config <file> ...". Nothing else.
#
# It holds no key and no address. A key file is named with --key-path for one run only.
# Every run is a dry run unless --live is given. A live write on mainnet also needs
# --i-understand-mainnet, and the chain itself must be mainnet.
# Exit: 0 done, 1 error, 2 usage or refused by a safety rule.
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_ROOT=$(cd -- "$SCRIPT_DIR/.." && pwd -P)

usage() { sed -n '2,27p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
die() { printf 'start.sh: %s\n' "$*" >&2; exit 2; }

find_python() {
  if [[ -n "${ROA_PYTHON:-}" ]]; then printf '%s' "$ROA_PYTHON"; return; fi
  if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then printf '%s' "$REPO_ROOT/.venv/bin/python"; return; fi
  if command -v python3.12 >/dev/null 2>&1; then command -v python3.12; return; fi
  die "Python 3.12 was not found. Install it, then: python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
}

(($# >= 1)) || { usage >&2; exit 2; }
role=$1
shift

case $role in
  -h|--help|help) usage; exit 0 ;;
  demo|check|miner|validator|register-pow) ;;
  *) die "unknown role '$role' (use demo, miner, validator, register-pow or check)" ;;
esac

PYTHON=$(find_python)
cd "$REPO_ROOT"
if ! "$PYTHON" -c 'import roa.economy' >/dev/null 2>&1; then
  die "the package is not installed for $PYTHON. Run: python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
fi

if [[ $role == demo ]]; then
  exec "$PYTHON" -m roa.economy demo "$@"
fi

if [[ $role == check ]]; then
  # The tests need no network. Proxy settings of the shell are not passed on.
  exec env -u HTTPS_PROXY -u HTTP_PROXY -u ALL_PROXY -u https_proxy -u http_proxy -u all_proxy "$PYTHON" -m pytest -q "$@"
fi

network=""
rest=()
while (($#)); do
  case $1 in
    --network)
      (($# >= 2)) || die "--network needs a name: local, test or finney"
      network=$2
      shift 2
      ;;
    --network=*)
      network=${1#--network=}
      shift
      ;;
    --config|--config=*|--network-typed)
      die "the configuration file follows from --network; do not pass $1"
      ;;
    *)
      rest+=("$1")
      shift
      ;;
  esac
done

case $network in
  local|test|finney) ;;
  "") die "say which network: --network local, --network test or --network finney" ;;
  *) die "unknown network '$network' (use local, test or finney)" ;;
esac

# The testnet is the ROA subnet on the testnet (netuid 615): its settings are test-615.json.
# test.json stays the blank testnet template (no netuid) and is not read by this script.
config_name=$network
if [[ $network == test ]]; then
  config_name=test-615
fi
config="$REPO_ROOT/config/networks/$config_name.json"
[[ -f $config ]] || die "no configuration file at config/networks/$config_name.json"

if [[ $network == finney ]]; then
  printf 'start.sh: MAINNET. This run is a dry run unless --live, --key-path and --i-understand-mainnet are all given.\n' >&2
fi

exec "$PYTHON" -m roa.economy "$role" --config "$config" --network-typed "${rest[@]}"
