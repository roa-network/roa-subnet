"""Register a miner hotkey by proof of work: no TAO needed (owner decision 2026-11-13, items J2 and 1).

The chain's own route, read on 2026-11-13 in the network's documents (guides/null-
consensus, "Registration without TAO") and in the installed SDK 11.3.2
(pow_registration.py; cli: subnets register --pow):

    btcli subnets register --netuid N --pow [--pow-workers K] [--pow-backend auto|gpu|cpu]
                           [--pow-device ID] [--pow-timeout S]
                           --network test|finney --wallet W --wallet-hotkey H
    (option names of the SDK 11.3.2 btcli: cli/globals.py --network/-n accepts a network
    name or a local endpoint, --wallet/-w, --wallet-hotkey/-H)

    - the subnet owner must have enabled it (hyperparameter network_pow_registration_allowed);
    - the work is bound to the netuid, a recent block hash, your hotkey and your coldkey,
      and the chain accepts it for 5 blocks after that block;
    - a direct, zero-tip proof-of-work registration pays no burn, no collateral, no fee;
    - work does not bypass pruning, immunity, ownership or the per-block registration
      limit;
    - each PoW admission raises the PoW difficulty (the shared burn_increase_mult) and the
      difficulty decays back over the shared burn_half_life; the subnet keeps a separate
      minimum difficulty, and an owner maximum cannot go below that minimum.

This program never signs, never holds a key and never moves a coin. It reads the chain
(read-only), says what it found, and prints - or, with --live, runs - the exact btcli
command. btcli then asks for YOUR wallet password on YOUR machine.

CPU ONLY (v3.1 fix pass, audit PK-1/S8). btcli's own default backend is "auto", which
takes a graphics card when one is found. This tool always asks for "--pow-backend cpu",
refuses "auto", "gpu" and "--pow-device", and runs btcli with no graphics device visible
(CUDA_VISIBLE_DEVICES, HIP_VISIBLE_DEVICES and ROCR_VISIBLE_DEVICES empty; OpenCL
vendor list pointed at a path that does not exist) at the lowest CPU priority (nice 19).
A miner who wants a graphics card can run btcli itself; this tool will not. Proof of work
is free of TAO, not free of compute, and a graphics card solves it faster than a CPU.

Once registered, a UID is a UID: no rule of the subnet knows or cares how it was
registered (economy/admission.py applies the same rules to both routes).
"""

from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence

from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58, public_key_of

POW_DOMAIN = b"subtensor-pow-register-v1"
MAX_WORK_AGE_BLOCKS = 5
U64_MAX = (1 << 64) - 1
BTCLI_BACKENDS = ("auto", "gpu", "cpu")  # what btcli offers
BACKENDS = ("cpu",)  # what this tool allows: CPU only (v3.1, PK-1)
DEFAULT_BACKEND = "cpu"
NETWORKS = ("local", "test", "finney")
POW_NICE = 19
#: The child environment: no graphics device is visible to btcli (v3.1, PK-1).
CPU_ONLY_ENV = {
    "CUDA_VISIBLE_DEVICES": "",
    "HIP_VISIBLE_DEVICES": "",
    "ROCR_VISIBLE_DEVICES": "",
    "OCL_ICD_VENDORS": "/nonexistent-roa-cpu-only",
    "OCL_ICD_FILENAMES": "",
}
MAX_WORKERS = 32
MAX_TIMEOUT_SECONDS = 3600


class PowError(RoaError):
    """A proof-of-work registration cannot be planned as asked."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise PowError(message)


# ---------------------------------------------------------------------------
# the work itself (the same bytes as the runtime; checked against the SDK in the tests)
# ---------------------------------------------------------------------------


def _keccak256(data: bytes) -> bytes:
    try:
        from Crypto.Hash import keccak  # pycryptodome

        digest = keccak.new(digest_bits=256)
        digest.update(data)
        return digest.digest()
    except ImportError:  # pragma: no cover - the SDK brings one of the two
        from eth_hash.auto import keccak as eth_keccak

        return bytes(eth_keccak(data))


def work_prefix(netuid: int, block_hash: str, hotkey: str, coldkey: str) -> bytes:
    """DOMAIN + netuid (u16, little-endian) + block hash + hotkey + coldkey (32 bytes each)."""
    _need(isinstance(netuid, int) and not isinstance(netuid, bool) and 0 < netuid < 65536, "PoW registration needs a non-root netuid 1..65535")
    _need(isinstance(block_hash, str), "the block hash is hex text")
    try:
        block = bytes.fromhex(block_hash.removeprefix("0x"))
    except ValueError:
        raise PowError("the block hash is not hex") from None
    _need(is_valid_ss58(hotkey) and is_valid_ss58(coldkey), "the hotkey and the coldkey must be valid addresses")
    hot, cold = public_key_of(hotkey), public_key_of(coldkey)
    _need(all(len(value) == 32 for value in (block, hot, cold)), "PoW needs a 32-byte block hash and 32-byte account keys")
    return POW_DOMAIN + netuid.to_bytes(2, "little") + block + hot + cold


def seal(prefix: bytes, nonce: int) -> bytes:
    """keccak256(sha256(prefix + nonce as u64 little-endian))."""
    _need(isinstance(nonce, int) and 0 <= nonce <= U64_MAX, "the nonce is a u64")
    return _keccak256(hashlib.sha256(prefix + nonce.to_bytes(8, "little")).digest())


def effective_difficulty(value: int | None, minimum: int | None, maximum: int | None) -> int:
    """The chain's bounds: never below the minimum (at least 1); the maximum cannot go below the minimum."""
    low = max(1, int(minimum or 1))
    high = max(low, int(maximum if maximum is not None else U64_MAX))
    return min(max(low, int(value or 1)), high)


def target(difficulty: int) -> int:
    _need(isinstance(difficulty, int) and difficulty >= 1, "difficulty is a whole number >= 1")
    return ((1 << 256) - 1) // difficulty


def meets(work: bytes, difficulty: int) -> bool:
    """The chain reads the 32-byte seal as a little-endian number."""
    return len(work) == 32 and int.from_bytes(work, "little") <= target(difficulty)


def check_work(netuid: int, block_hash: str, hotkey: str, coldkey: str, nonce: int, work_hex: str, difficulty: int) -> bool:
    """Re-check a solution offline (a debugging aid; the chain is the judge)."""
    work = seal(work_prefix(netuid, block_hash, hotkey, coldkey), nonce)
    return work.hex() == work_hex.removeprefix("0x").lower() and meets(work, difficulty)


def expected_seconds(difficulty: int, hashes_per_second: int) -> int:
    """About how long one solution takes: difficulty attempts on average."""
    _need(hashes_per_second > 0, "hashes per second must be positive")
    return -(-difficulty // hashes_per_second)


# ---------------------------------------------------------------------------
# what the chain says (read-only)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PowState:
    pow_allowed: bool
    burn_allowed: bool | None  # registration_allowed (burned route); None = not read
    difficulty: int
    min_difficulty: int
    max_difficulty: int
    registrations_this_block: int
    max_registrations_per_block: int
    block: int

    @property
    def effective(self) -> int:
        return effective_difficulty(self.difficulty, self.min_difficulty, self.max_difficulty)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pow_allowed": self.pow_allowed,
            "burn_allowed": self.burn_allowed,
            "difficulty": self.difficulty,
            "min_difficulty": self.min_difficulty,
            "max_difficulty": self.max_difficulty,
            "effective_difficulty": self.effective,
            "registrations_this_block": self.registrations_this_block,
            "max_registrations_per_block": self.max_registrations_per_block,
            "block": self.block,
        }


class PowReader(Protocol):
    def pow_state(self, netuid: int) -> PowState: ...

    def is_registered(self, netuid: int, hotkey: str) -> bool: ...


def preflight(reader: PowReader, netuid: int | None, hotkey: str, hashes_per_second: int = 2_000_000) -> dict[str, Any]:
    """Read-only checks before any work is done. {"ok": bool, "problems": [...], "facts": {...}}."""
    problems: list[str] = []
    if netuid is None:
        return {"ok": False, "problems": ["the subnet is not registered on this network yet (netuid is empty)"], "facts": {}}
    if not is_valid_ss58(hotkey):
        return {"ok": False, "problems": ["the hotkey is not a valid public address"], "facts": {}}
    state = reader.pow_state(netuid)
    facts: dict[str, Any] = state.to_dict()
    facts["expected_seconds_at_rate"] = expected_seconds(state.effective, hashes_per_second)
    facts["hashes_per_second_assumed"] = hashes_per_second
    if not state.pow_allowed:
        problems.append("proof-of-work registration is OFF on this subnet (network_pow_registration_allowed is false)")
    if reader.is_registered(netuid, hotkey):
        problems.append("this hotkey is already registered on the subnet: nothing to do")
    if state.max_registrations_per_block and state.registrations_this_block >= state.max_registrations_per_block:
        facts["note"] = "this block is full of registrations; btcli retries on the next blocks"
    return {"ok": not problems, "problems": problems, "facts": facts}


class BittensorPowReader:
    """Reads the PoW state with the SDK's substrate connection. [A] The storage names follow
    the installed SDK 11.3.2 (pow_registration.py); not yet read against a live subnet."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend  # roa.economy.nullweights.BittensorNullBackend

    def _value(self, name: str, params: list) -> Any:
        raw = self._backend._query(name, params)
        return getattr(raw, "value", raw)

    def pow_state(self, netuid: int) -> PowState:
        netuid = int(netuid)
        try:  # [A] the burned route's switch; its storage name is not confirmed
            burn = self._value("NetworkRegistrationAllowed", [netuid])
        except Exception:
            burn = None
        return PowState(
            pow_allowed=bool(self._value("NetworkPowRegistrationAllowed", [netuid])),
            burn_allowed=None if burn is None else bool(burn),
            difficulty=int(self._value("Difficulty", [netuid]) or 1),
            min_difficulty=int(self._value("MinDifficulty", [netuid]) or 1),
            max_difficulty=int(self._value("MaxDifficulty", [netuid]) or U64_MAX),
            registrations_this_block=int(self._value("RegistrationsThisBlock", [netuid]) or 0),
            max_registrations_per_block=int(self._value("MaxRegistrationsPerBlock", [netuid]) or 0),
            block=int(self._backend.current_block()),
        )

    def is_registered(self, netuid: int, hotkey: str) -> bool:
        return hotkey in set(self._backend.uid_hotkeys(int(netuid)).values())


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def build_command(
    *,
    network: str,
    netuid: int,
    wallet: str,
    hotkey_name: str,
    workers: int = 4,
    backend: str = DEFAULT_BACKEND,
    device: int | None = None,
    timeout_seconds: int = 300,
    endpoint: str | None = None,
) -> list[str]:
    """The exact btcli command. It holds names only - never a key, never a password."""
    _need(network in NETWORKS, "network must be local, test or finney")
    _need(isinstance(netuid, int) and 0 < netuid < 65536, "netuid must be 1..65535")
    for label, name in (("wallet", wallet), ("hotkey", hotkey_name)):
        _need(isinstance(name, str) and bool(name) and len(name) <= 64, f"the {label} name is empty or too long")
        _need(all(char.isalnum() or char in "-_." for char in name), f"the {label} name may hold letters, digits, - _ . only")
    _need(1 <= workers <= MAX_WORKERS, f"workers must be 1..{MAX_WORKERS}")
    _need(
        backend in BACKENDS,
        "this tool runs proof of work on the CPU only (--pow-backend cpu); 'auto' and 'gpu' are refused",
    )
    _need(device is None, "this tool never selects a graphics device (--pow-device is refused): CPU only")
    _need(1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS, f"the timeout must be 1..{MAX_TIMEOUT_SECONDS} seconds")
    command = [
        "btcli", "subnets", "register",
        "--netuid", str(netuid),
        "--pow",
        "--pow-workers", str(workers),
        "--pow-backend", backend,
        "--pow-timeout", str(timeout_seconds),
        "--wallet", wallet,
        "--wallet-hotkey", hotkey_name,
    ]  # fmt: skip
    if network == "local":
        _need(endpoint is not None, "the local network needs its endpoint")
        command += ["--network", str(endpoint)]
    else:
        command += ["--network", network]
    return command


def command_text(command: Sequence[str]) -> str:
    return " ".join(shlex.quote(part) for part in command)


def _backend_of(command: Sequence[str]) -> str | None:
    """The value given to --pow-backend in a command, or None when it is missing."""
    parts = list(command)
    for index, part in enumerate(parts):
        if part == "--pow-backend" and index + 1 < len(parts):
            return parts[index + 1]
        if part.startswith("--pow-backend="):
            return part.split("=", 1)[1]
    return None


Runner = Callable[[Sequence[str]], int]


def pow_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment btcli runs in: a copy of 'base' (default: this process's) with every
    graphics device hidden (CPU_ONLY_ENV)."""
    env = dict(os.environ if base is None else base)
    env.update(CPU_ONLY_ENV)
    return env


def _lower_priority() -> None:  # pragma: no cover - runs in the child process
    os.nice(POW_NICE)


def _run(command: Sequence[str]) -> int:  # pragma: no cover - runs the user's own btcli
    return subprocess.run(list(command), check=False, env=pow_env(), preexec_fn=_lower_priority).returncode


def register(command: Sequence[str], live: bool, runner: Runner | None = None) -> dict[str, Any]:
    """Dry run: return the command. Live: run btcli (it prompts for the wallet password)."""
    _need(list(command[:3]) == ["btcli", "subnets", "register"] and "--pow" in command, "only a btcli proof-of-work registration may be run here")
    _need(
        "--pow-device" not in command and _backend_of(command) == DEFAULT_BACKEND,
        "only a CPU proof of work may be run here (--pow-backend cpu, no --pow-device)",
    )
    if not live:
        return {"ran": False, "command": command_text(command)}
    code = (runner or _run)(list(command))
    return {"ran": True, "command": command_text(command), "exit_code": int(code)}
