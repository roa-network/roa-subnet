"""The ROA private local chain: one source for its pins (owner decision #6039 c, 2026-11-13).

Native subtensor v490 node binaries, taken from the pinned localnet image without Docker, run by the
systemd template unit roa-localchain@<mode> on the build host, bound to the loopback only. The fetch
script (scripts/localchain_fetch.sh), the unit (deploy/localchain/roa-localchain@.service), the checks
(scripts/localchain_check.sh) and the local-only btcli wrapper (scripts/roa_btcli_local.py) use these
values; tests/test_v31_localchain.py keeps them equal. Nothing here starts, stops or fetches anything.

Modes: fast (fast-runtime build, short tempos), real (non-fast build), exact (the non-fast build with the
mainnet v490 runtime wasm as genesis code, so the G1 ring runs mainnet v490 bytes).
"""

from __future__ import annotations

UNIT = "roa-localchain@"
MODES = ("fast", "real", "exact")
FOLDER = "/root/roa-localchain"
WALLETS = FOLDER + "/wallets"
BTCLI_HOME = FOLDER + "/btcli-home"
RPC_HOST = "127.0.0.1"
RPC_PORT = 19944
P2P_PORT = 30433
ENDPOINT = f"ws://{RPC_HOST}:{RPC_PORT}"
HTTP_ENDPOINT = f"http://{RPC_HOST}:{RPC_PORT}"
CHAIN = "dev"
RUNTIME_SPEC = 490
UPSTREAM_COMMIT = "d967d13588834f4f5aaa8ef4c8fc1a865d581462"
IMAGE_REPO = "raofoundation/subtensor-localnet"
IMAGE_TAG = "v490"
INDEX_DIGEST = "sha256:b97bef3b67315697276c7138becb86a79ad6f195771d41501ef403b6c9587259"
LAYER_FAST = "sha256:38a82a7d9b771b02029f45b3151bd9d45eaebb78c720e2280aa8cc8c5f2466a0"
LAYER_REAL = "sha256:35c0186e267b3274704dfe9bc32546672c41a233f2a6c8b18aac5bf51eeed495"
BIN_FAST_SHA256 = "983fdfa3e4aea4495fb202d2a896942c1479f5d19368584f25449397c213b258"
BIN_REAL_SHA256 = "de20bd78fe85ec29d34dd013d04a2bf2a772068bed16bed002a28f6d98c7a45c"
WASM_SHA256 = "8835b086e8ac4257205f4057c894dc54efe8ce9087e8f2e81e2bd1f643eb8aa8"
WASM_URL = "https://github.com/RaoFoundation/subtensor/releases/download/v490/subtensor.wasm"


def unit_name(mode: str) -> str:
    """The unit instance for a mode, e.g. roa-localchain@fast.service."""
    if mode not in MODES:
        raise ValueError("the local chain runs in one of the modes " + ", ".join(MODES))
    return f"{UNIT}{mode}.service"
