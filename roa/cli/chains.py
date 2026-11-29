"""The chain a demo runs on.

Two drivers with the same methods:

- SimDriver    the simulation: roa.common.fakechain.FakeChain in this program's memory.
               It proves the Republic's own arithmetic and nothing about a real chain.
               It is complete and tested.
- LocalChain   the private chain in Docker. In this build only the parts that could be
               checked without Docker exist: the exact Docker command (loopback ports
               only, a fixed container name, the image by digest), start, stop, and the
               refusal to start an image that is not pinned. The chain steps (fund,
               register the subnet, set its values, grant the proxy, register citizens)
               are an OPEN ITEM: they must be written against the network software and
               run on a machine with Docker. checks.LOCAL_MODE_READY is False until then.

What the simulation models of the chain's rules, and how:

- one commitment slot per hotkey, only for a registered hotkey   FakeChain
- a weights call must come from a registered hotkey, directly or
  through a proxy of type Weights; the rate limit; sealed weights   FakeChain
- the Weights proxy type lets through weights calls only          call_through_proxy below
- who paid a hotkey's registration                                 coldkey_of below

The last two are this program's own model of a chain rule, written from the chain
source as it was read. They are labelled as simulated wherever they are
shown, and they prove nothing about the real chain (docs/14, section 3).
"""

from __future__ import annotations

import hashlib
import subprocess
from typing import Any, Callable, Optional, Sequence

from roa.cli import image
from roa.cli.errors import Missing, SafetyStop
from roa.common.config import WEIGHTS_PROXY_TYPE
from roa.common.fakechain import FakeChain

SIM_GENESIS = "0x" + hashlib.sha256(b"ROA demo simulation. No blockchain. No value.").hexdigest()
DEMO_NETUID = 2  # the first free subnet number on a fresh local chain [V8 in docs/14]
TEMPO = 360
OWNER_UID = 0

WEIGHTS_CALLS = frozenset(
    {
        ("SubtensorModule", "set_weights"),
        ("SubtensorModule", "set_mechanism_weights"),
        ("SubtensorModule", "commit_weights"),
        ("SubtensorModule", "commit_timelocked_weights"),
        ("SubtensorModule", "commit_timelocked_mechanism_weights"),
        ("SubtensorModule", "reveal_weights"),
    }
)
"""Calls the simulation lets through a proxy of type Weights. [A: the list on the real
chain is in its proxy filter and has not been read from a running node.]"""


class ChainRefused(Exception):
    """The chain refused a call. 'name' is the short reason the chain gives."""

    def __init__(self, name: str, detail: str = "") -> None:
        super().__init__(f"{name}: {detail}" if detail else name)
        self.name = name
        self.detail = detail


class SimDriver:
    """The simulation. Everything is in memory and is gone when the program ends."""

    mode = "sim"
    endpoint: Optional[str] = None

    def __init__(self, chain: Optional[FakeChain] = None) -> None:
        self.chain = chain if chain is not None else FakeChain(netuid=DEMO_NETUID, block=1, tempo=TEMPO, genesis=SIM_GENESIS)
        self.owner: Optional[str] = None
        self.coldkey_of: dict[str, str] = {}
        self.signed_calls = 0

    # -- life cycle ---------------------------------------------------------------

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    @property
    def backend(self) -> FakeChain:
        """The object the Republic's own code talks to (roa.common.chain.ChainBackend)."""
        return self.chain

    def genesis_hash(self) -> Optional[str]:
        return self.chain.genesis_hash()

    def block(self) -> int:
        return self.chain.current_block()

    def advance(self, blocks: int) -> int:
        return self.chain.advance(blocks)

    # -- founding -----------------------------------------------------------------

    def register_subnet(self, *, owner_address: str, owner_hotkey: str) -> int:
        """The owner creates the subnet; its hotkey takes the first UID."""
        self.owner = owner_address
        self.chain.register(OWNER_UID, owner_hotkey)
        self.coldkey_of[owner_hotkey] = owner_address
        self.signed_calls += 1
        return self.chain.netuid

    def settings(self) -> dict[str, Any]:
        """What the chain shows for the subnet's values after they were set."""
        shown = self.chain.weights_settings(self.chain.netuid)
        return {
            "tempo": self.chain.tempo,
            "weights_rate_limit_blocks": shown.rate_limit_blocks,
            "sealed_weights": shown.commit_reveal,
            "reveal_period_epochs": shown.reveal_period_epochs,
            "max_weight_limit": shown.max_weight_limit,
            "min_allowed_weights": shown.min_allowed_weights,
            "note": "simulated values; max_allowed_uids, immunity_period, the burn floor and Yuma3 are not modelled by the simulation",
        }

    def grant_weights_proxy(self, *, validator: Any, operator_address: str) -> None:
        """Signed by the validator hotkey: its only signed call in the demo."""
        self.chain.grant_weights_proxy(validator.ss58_address, operator_address)
        self.signed_calls += 1

    def proxies_of(self, address: str) -> list[tuple[str, str]]:
        return sorted(self.chain.proxies.get(address, set()))

    def call_through_proxy(self, *, delegate: str, real: str, module: str, function: str) -> None:
        """Ask the chain to run a call for 'real', signed by 'delegate'. Raises ChainRefused."""
        if (delegate, WEIGHTS_PROXY_TYPE) not in self.chain.proxies.get(real, set()):
            raise ChainRefused("NotProxy", "the signer holds no proxy for this account")
        if (module, function) not in WEIGHTS_CALLS:
            raise ChainRefused("CallFiltered", f"a proxy of type {WEIGHTS_PROXY_TYPE} cannot make the call {module}.{function}")
        return None

    def register_hotkey(self, *, payer_address: str, hotkey_address: str) -> int:
        """Register a hotkey on the subnet; the payer becomes its coldkey. Returns the UID."""
        uid = max(self.chain.uids) + 1 if self.chain.uids else OWNER_UID + 1
        self.chain.register(uid, hotkey_address)
        self.coldkey_of[hotkey_address] = payer_address
        self.signed_calls += 1
        return uid

    # -- reading back ---------------------------------------------------------------

    def weights_on_chain(self, validator_address: str) -> Optional[dict[str, Any]]:
        """The latest weights of the validator that the chain has opened by now."""
        now = self.chain.current_block()
        for call in reversed(self.chain.weight_calls):
            if call.get("origin") == validator_address and int(call.get("effective_block", call["block"])) <= now:
                return {
                    "uids": list(call["chain_uids"]),
                    "values": list(call["chain_values"]),
                    "block": call["block"],
                    "effective_block": call.get("effective_block", call["block"]),
                    "signer_address": call.get("signer_address"),
                }
        return None

    def journal(self) -> dict[str, Any]:
        """What the simulated chain recorded. No key is in it: only public addresses."""
        return {
            "mode": self.mode,
            "note": "SIMULATION. NO BLOCKCHAIN. This is the record of an in-memory stand-in.",
            "genesis_hash": self.chain.genesis_hash(),
            "netuid": self.chain.netuid,
            "block": self.chain.current_block(),
            "uids": {str(uid): hotkey for uid, hotkey in sorted(self.chain.uids.items())},
            "coldkey_of": dict(sorted(self.coldkey_of.items())),
            "proxies": {real: [list(item) for item in sorted(found)] for real, found in sorted(self.chain.proxies.items())},
            "commitment_calls": [
                {"hotkey": call["hotkey"], "block": call["block"], "info": call["info"]} for call in self.chain.commitment_calls
            ],
            "weight_calls": [
                {
                    "block": call["block"],
                    "effective_block": call.get("effective_block", call["block"]),
                    "origin": call.get("origin"),
                    "signer_address": call.get("signer_address"),
                    "function": call.get("call", {}).get("function"),
                    "chain_uids": list(call["chain_uids"]),
                    "chain_values": list(call["chain_values"]),
                    "version_key": call.get("version_key"),
                }
                for call in self.chain.weight_calls
            ],
        }


# -- the local private chain (Docker) ------------------------------------------------

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=600, check=False)


def docker_run_argv(*, digest: str = "", name: str = image.CONTAINER_NAME, real_blocks: bool = False, volume: str = "") -> list[str]:
    """The exact command that starts the private chain.

    Both ports are published on 127.0.0.1 only (rule S1). The image is named by
    digest (rule S10); an image that is not pinned is refused here, before Docker
    is asked for anything.
    """
    if not image.pinned(digest):
        raise Missing(
            "the chain image is not pinned by digest, so local mode will not start it (rule S10). "
            "See roa/cli/image.py for how to pin it."
        )
    argv = ["docker", "run", "-d", "--rm", "--name", name]
    for port in image.CHAIN_PORTS:
        argv += ["-p", f"127.0.0.1:{port}:{port}"]
    if volume:
        argv += ["-v", f"{volume}:/data"]
    argv.append(image.reference(digest))
    if real_blocks:
        argv.append("False")  # the image's own switch for 12-second blocks [V8 in docs/14]
    return argv


def docker_stop_argv(name: str = image.CONTAINER_NAME) -> list[str]:
    return ["docker", "stop", name]


def docker_ps_argv(name: str = image.CONTAINER_NAME) -> list[str]:
    return ["docker", "ps", "--filter", f"name=^{name}$", "--format", "{{.Names}}"]


class LocalChain:
    """The private chain in a Docker container. Start and stop only (see the module text)."""

    mode = "local"
    endpoint = image.CHAIN_ENDPOINT

    def __init__(self, *, digest: str = "", real_blocks: bool = False, volume: str = "", runner: Runner = _run) -> None:
        self.digest = digest
        self.real_blocks = real_blocks
        self.volume = volume
        self._run = runner

    def running(self) -> bool:
        done = self._run(docker_ps_argv())
        return done.returncode == 0 and image.CONTAINER_NAME in done.stdout.split()

    def start(self) -> bool:
        """Start the container unless it already runs (rule S12). True when it was started now."""
        argv = docker_run_argv(digest=self.digest, real_blocks=self.real_blocks, volume=self.volume)
        if self.running():
            return False
        done = self._run(argv)
        if done.returncode != 0:
            raise Missing("Docker could not start the private chain: " + (done.stderr.strip() or "no reason given"))
        return True

    def stop(self) -> bool:
        """Stop and remove the container that this program started. True when one was running."""
        if not self.running():
            return False
        self._run(docker_stop_argv())
        return True

    def found(self) -> None:
        raise Missing(
            "the chain steps of local mode are not in this build: they must be run once against a local chain "
            "before they are released. Use the simulation (--mode sim)."
        )


def prove_private(genesis: Optional[str], endpoint: Optional[str] = None) -> str:
    """Step 2 and rule S2: the chain is not the public network. Returns the block-0 hash.

    Raises SafetyStop when the hash cannot be read or is the public network's. This is
    called before any key is made and before any signed call.
    """
    from roa.cli.checks import names_this_machine
    from roa.common.guard import genesis_bytes, is_mainnet_genesis

    if endpoint is not None and not names_this_machine(endpoint):
        raise SafetyStop(f"the chain address {endpoint!r} is not on this machine; the command stops", "S1")
    if not isinstance(genesis, str) or not genesis.strip():
        raise SafetyStop("the block-0 hash of the chain could not be read, so the chain cannot be proven private; the command stops", "S2")
    if genesis_bytes(genesis) is None:
        raise SafetyStop("the block-0 hash of the chain is not a 32-byte hash written as 0x and 64 hex digits, so the chain cannot be proven private; the command stops", "S2")
    if is_mainnet_genesis(genesis):
        raise SafetyStop("this node is the public Bittensor network (its block-0 hash is the public network's); the command stops before anything is signed", "S2")
    return genesis
