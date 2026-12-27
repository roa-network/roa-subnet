"""Network profiles: local chain, testnet, mainnet.

One configuration file per network (config/networks/local.json, test.json, finney.json)
says where the validator and the miners connect and what they expect to find there. A
file holds public facts only: a network name, a netuid, public addresses. It can hold
no key, no seed and no token - an unknown name in the file is refused, and no name for
a secret exists.

The key file is named on the command line (or in ROA_KEY_PATH) for one run, and is
never written into a configuration file.

    local    a chain on this machine (scripts/localnet_up.sh). Fast blocks. For tests.
    test     the public testnet. The same code and the same checks as mainnet.
    finney   mainnet. A write needs --live, --key-path and --i-understand-mainnet, and
             the chain's own genesis hash must be mainnet's.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from roa.common.config import (
    KNOWN_NETWORKS,
    NETWORK_FINNEY,
    NETWORK_LOCAL,
    NETWORK_TEST,
    WEIGHTS_PROXY_TYPE,
    Mode,
    Settings,
)
from roa.common.errors import ConfigError
from roa.common.keys import ALLOWED_KEY_TYPES, SS58_FORMAT_GENERIC, is_valid_ss58, public_key_of, ss58_prefix
from roa.economy import tao_usd as TU

CONFIG_SCHEMA = "roa.network-config/1"
LOCAL_ENDPOINT = "ws://127.0.0.1:9944"


@dataclass(frozen=True)
class NetworkProfile:
    name: str
    mainnet: bool
    endpoint: str | None  # None = the SDK's own endpoint for the named network
    faucet: bool
    summary: str


PROFILES: dict[str, NetworkProfile] = {
    NETWORK_LOCAL: NetworkProfile(NETWORK_LOCAL, False, LOCAL_ENDPOINT, True, "a chain on this machine; fast blocks; for tests"),
    NETWORK_TEST: NetworkProfile(NETWORK_TEST, False, None, False, "the public testnet; test TAO is given out by people, not by a faucet"),
    NETWORK_FINNEY: NetworkProfile(NETWORK_FINNEY, True, None, False, "mainnet; real value; every write needs three explicit flags"),
}

#: The chain's weights commit-reveal setting the law expects on each network (None = either;
#: a local chain is set up by whoever runs it). Testnet ON: owner decision an owner ruling item 1.
#: Mainnet OFF: owner decision an owner ruling item 4 (2026-11-17), which supersedes an owner ruling item 1 for
#: mainnet only ("commit-reveal stays OFF on mainnet, C1/V3 run on testnet 615 only").
EXPECT_COMMIT_REVEAL: dict[str, bool | None] = {NETWORK_LOCAL: None, NETWORK_TEST: True, NETWORK_FINNEY: False}
COMMIT_REVEAL_RULE: dict[str, str] = {NETWORK_TEST: "#6387 item 1, testnet only", NETWORK_FINNEY: "#7257 item 4"}

_FIELDS = {
    "schema": str,
    "network": str,
    "endpoint": (str, type(None)),
    "netuid": (int, type(None)),
    "validator_hotkey": (str, type(None)),
    "treasury_uid": (int, type(None)),
    "burn_uid": (int, type(None)),
    "oversight_address": (str, type(None)),
    "expect_epoch_consensus": str,
    "expect_max_allowed_uids": int,
    "expect_commit_reveal": bool,
    "allow_direct_hotkey": bool,
    "params_file": (str, type(None)),
    "judge_schedule": (str, type(None)),
    "data_dir": str,
}
# v3.1: names a file MAY hold; when absent they take the safe default shown.
#   validation_start  null = burn-all: the whole miner row goes to the burn UID until a
#                     signed start record names its day (owner decision 2026-11-13 item 14;
#                     economy/validation_start.py). {day, record_sha256} once signed.
#   clerk_ss58        fix pass 6 (F6-B-4): the public address of the Clerk whose signature a
#                     near-copy finding must carry. null = not named yet (a near finding
#                     is then refused by a public rebuild). Written out only when set.
_OPTIONAL_FIELDS: dict[str, Any] = {
    "validation_start": None,
    "clerk_ss58": None,
    # GFIX3 (review GF2-02, review GF2-06): the public address of the validator's penalty record key
    # (the key that signs hold records). The daily run checks penalty-records.json against it.
    # null = not named yet (mainnet refuses a run with penalty records then).
    "penalty_record_key": None,
    # RAIL-F (an owner ruling): the public address that receives Rail F Treasury fees. null = Rail F is
    # refused on this network. local and test may name a test wallet here.
    "treasury_fee_address": None,
    # RAIL-F (an owner ruling + HARD RULE an owner ruling: never gate a mechanism on the Entity): who holds
    # the Treasury fee address, published in the network file: "interim-signer" or "entity".
    # Recorded in every fee evidence row; NEVER a reason to refuse Rail F.
    "treasury_holder": None,
    # G11 (an owner ruling): the testnet file carries a note for the operator until the test wallet's
    # address is filled into treasury_fee_address. Free text, never read as an address, never a
    # gate; Rail F stays refused on that network until treasury_fee_address itself is set.
    "treasury_fee_address_placeholder": None,
    # FIX ROUND 2 (alive-floor fix, cut-over): the first day of the rule floorfix/2 on this
    # network (YYYY-MM-DD). It is the reader's anchor: an earned day published under the old
    # floor rule is re-checked only when it lies before this day. null = this network has no
    # earned day under the old rule (such a file is then refused). Written out only when set.
    "invariant_rule_from_day": None,
    # FIX ROUND 4 (R1, an owner ruling): The owner's approval of the vetted-buyer independence rule. False = every
    # vetted record is refused on this network. Written out only when True.
    "vetted_record_rule_approved": False,
    # Rail F FIX-2 (RF-03): the ARCHIVE endpoint fee transfers older than fee_archive_after_blocks
    # are read from (the weight endpoint may be pruned). Absent = the network default below;
    # null = no archive (old blocks are read from the weight endpoint).
    "fee_archive_endpoint": None,
    "fee_archive_after_blocks": None,
    # Rail F FIX-5: the fixed public TAO/USD sources a fee is priced from and checked against (names
    # from roa.economy.tao_usd.SOURCE_NAMES, at least 2) and how many must answer and agree (at
    # least 2). Absent = coinbase, coingecko and kraken, 2 needed. Never a URL: the sources are fixed.
    "fee_price_sources": None,
    "fee_price_min_sources": None,
    # DEFS r18f (an owner ruling): the public address of the Council signer of this
    # network: the ONE address whose signed decision resolves a lock held for a person (Marketplace:
    # held_lock_signer). null = not named: a marketplace built from this file refuses to start, except on the
    # local test network. Written out only when set. A public address only, never a key.
    "held_lock_signer": None,
    # FIX-H N1/N2 (an owner ruling): the key type of that ONE Council signer (sr25519 or ed25519), given with it. A
    # funded start (hold_decision_settings) needs both; a file that names the signer without its key type still loads.
    "held_lock_signer_key_type": None,
    # DEFS r18f: a note that stands in the file until the real public address is filled into held_lock_signer (the
    # same use as treasury_fee_address_placeholder). Free text, never read as an address, never a gate: while
    # it stands, held_lock_signer is null and the start is refused as above. Refused in the mainnet file, and
    # beside a set held_lock_signer. Written out only when set.
    "held_lock_signer_placeholder": None,
    # FIX-H N1/N2 (an owner ruling): ONE Council-signer field. The judges' names below are LEGACY (read while files
    # migrate, never written): council_signer / council_signer_key_type / council_signer_placeholder fold into
    # held_lock_signer / held_lock_signer_key_type / held_lock_signer_placeholder. A file that gives both names must
    # give the SAME account (and the same key type, the same note): load refuses otherwise.
    # v15r5e (an owner ruling): the Council signer of THIS network: the one public address
    # (and its key type, sr25519 or ed25519) whose signature a person's decision on a HELD judges job must carry. A
    # public address only, never a key. Given together. null / absent = not named yet: a funded marketplace and a
    # market-wired judge gateway REFUSE to start on this network (NetworkConfig.hold_decision_settings). Never the
    # validator hotkey and never the penalty record key (the Desk never decides a hold). Written out only when set.
    "council_signer": None,
    "council_signer_key_type": None,
    # v15r5e: a note for the operator until the address is filled in (testnet / local only). Free text, never read as an
    # address, never a gate: the start stays refused on that network until council_signer itself is set.
    "council_signer_placeholder": None,
    # Code round 2026-11-30, fix pass 3: a node of our own the validator reads the chain's runtime spec version from
    # (the planned-call check binds its call table to it), on any network, mainnet included. Read only: plans and
    # sends still go through the SDK's endpoint. runtime_read_endpoint must be one of runtime_read_allowlist (ws:// or
    # wss:// addresses). null / absent = none (on finney the call is then not read and nothing is sent). The shipped
    # files name none: the operator fills in the node on the server. Written out only when set.
    # Fix pass 4: on finney this node is ALSO the one the validator plans and sends through (Settings.chain_endpoint),
    # gated in BittensorBackend.own_node_gate (mainnet's pinned genesis, a readable runtime, at send the runtime the
    # planned call was checked at). On local and test it stays read only. "endpoint" itself stays null for finney.
    "runtime_read_endpoint": None,
    "runtime_read_allowlist": None,
}

#: Rail F FIX-2 (RF-03): default archive endpoint per network when the file names none.
#: test: no default (set the testnet archive endpoint in the file); local: its own chain.
FEE_ARCHIVE_DEFAULTS: dict[str, str | None] = {
    NETWORK_LOCAL: None,
    NETWORK_TEST: None,
    NETWORK_FINNEY: "wss://archive.chain.opentensor.ai:443",
}
FEE_ARCHIVE_AFTER_BLOCKS_DEFAULT = 256

TREASURY_HOLDERS = ("interim-signer", "entity")

#: DEFS r18h (review V18G L3): the SS58 address format each network writes its addresses in (all three: generic 42)
SS58_FORMATS: dict[str, int] = {
    NETWORK_LOCAL: SS58_FORMAT_GENERIC,
    NETWORK_TEST: SS58_FORMAT_GENERIC,
    NETWORK_FINNEY: SS58_FORMAT_GENERIC,
}

#: v15r5e (an owner ruling): how the refusal of a funded start without the network's Council signer begins
COUNCIL_SIGNER_MISSING = "REFUSED: this network file names no Council signer"


def same_account(one: str | None, other: str | None) -> bool:
    """v15r5e (audit V15R5D review): are two addresses the SAME account (the same 32-byte public key)? Two texts of one
    key (another address format) are the same account. A text that is no address is the same only as itself."""
    if one is None or other is None:
        return False
    if one == other:
        return True
    if not (is_valid_ss58(one) and is_valid_ss58(other)):
        return False
    return public_key_of(one) == public_key_of(other)


def council_signer_problems(network: str | None, council_signer: str | None, council_signer_key_type: str | None,
                            desk_address: str | None = None) -> list[str]:
    """v15r5e (owner rulings #10795 JH1, #10868 (1), #10878; audit V15R5D review M-A / review High): [] when the Council
    signer of a network is fit for a funded start: a real address, its key type (sr25519 or ed25519), and not the
    Desk's own account. The same rule on local, test and finney; nothing here waits for the Entity (#6926: the
    interim signer of each network is the one the owner named)."""
    where = f" ({network})" if network else ""
    if council_signer is None or council_signer_key_type is None:
        return [f"{COUNCIL_SIGNER_MISSING}{where}: set council_signer (a public address) and council_signer_key_type "
                "(sr25519 or ed25519) in the network file; without them no funded marketplace and no market-wired "
                "judge gateway starts (owner ruling #10868)"]
    problems = []
    if not is_valid_ss58(council_signer):
        problems.append(f"REFUSED: council_signer{where} is not a valid address")
    if council_signer_key_type not in ALLOWED_KEY_TYPES:
        problems.append(f"REFUSED: council_signer_key_type{where} is sr25519 or ed25519")
    if desk_address is not None and same_account(council_signer, desk_address):
        problems.append(f"REFUSED: the Council signer{where} is the Desk's own account (the Desk never decides a hold)")
    return problems


def rail_f_problems(network: str | None, treasury_fee_address: str | None, treasury_holder: str | None) -> list[str]:
    """RAIL-F (#6917, #6921, HARD RULE #6926): [] when Rail F (fee only) may take jobs. The ONLY
    condition, the same on local, test and finney: a configured treasury_fee_address. The holder
    (interim-signer / entity) is recorded, never checked here; nothing waits for the Entity."""
    del network, treasury_holder  # same rule on every network; the holder never gates
    if treasury_fee_address is None or not is_valid_ss58(treasury_fee_address):
        return ["Rail F needs a configured treasury_fee_address (network config) - REFUSED"]
    return []


@dataclass(frozen=True)
class NetworkConfig:
    network: str
    endpoint: str | None
    netuid: int | None
    validator_hotkey: str | None
    treasury_uid: int | None
    burn_uid: int | None
    oversight_address: str | None
    expect_epoch_consensus: str
    expect_max_allowed_uids: int
    expect_commit_reveal: bool
    allow_direct_hotkey: bool
    params_file: str | None
    judge_schedule: str | None
    data_dir: str
    validation_start: Mapping[str, str] | None = None
    clerk_ss58: str | None = None  # fix pass 6 (F6-B-4): the Clerk who signs near-copy audit roots
    penalty_record_key: str | None = None  # GFIX3: the validator's penalty record key (public address)
    treasury_fee_address: str | None = None  # RAIL-F: where Rail F fees go (public address)
    treasury_holder: str | None = None  # RAIL-F an owner ruling: "interim-signer" | "entity" (published)
    invariant_rule_from_day: str | None = None  # FIX ROUND 2: the cut-over day of the rule floorfix/2
    vetted_record_rule_approved: bool = False  # FIX ROUND 4 (R1, an owner ruling): False = no vetted record is used
    fee_archive_endpoint: str | None = None  # Rail F FIX-2 (RF-03): archive for old fee blocks
    fee_archive_after_blocks: int = FEE_ARCHIVE_AFTER_BLOCKS_DEFAULT
    fee_price_sources: tuple[str, ...] = TU.DEFAULT_SOURCES  # Rail F FIX-5: public TAO/USD sources
    fee_price_min_sources: int = TU.DEFAULT_MIN_SOURCES
    held_lock_signer: str | None = None  # DEFS r18f (an owner ruling): the Council signer of this network (public address)
    held_lock_signer_placeholder: str | None = None  # DEFS r18f: a note until the address is filled in; never a signer
    held_lock_signer_key_type: str | None = None  # FIX-H N1/N2 (an owner ruling): the key type of the ONE Council signer
    runtime_read_endpoint: str | None = None  # fix pass 3: our own node for the runtime version read (read only)
    runtime_read_allowlist: tuple[str, ...] = ()  # fix pass 3: the nodes runtime_read_endpoint may name

    def held_lock_signer_problems(self, live: bool = False) -> list[str]:
        """DEFS r18f (owner rulings #10868 (1), #10916 (4), #10939 (c)): [] when a marketplace may be started from this
        file as far as the Council signer goes: the file names it, or this is the local test network (which
        starts without one). A placeholder note is not a signer.
        DEFS r18h (review V18G L4): the SAME rule as the marketplace constructor: the local exception holds only when
        the marketplace is not live (live=True: a live local start needs a signer too), and a named signer is
        written in the address format of its network (ss58_prefix). ADVISORY: the marketplace applies its own
        check at construction; the loader does not refuse on this list (test.json names no signer and loads)."""
        if self.held_lock_signer is None and (live or self.network != NETWORK_LOCAL):
            return ["the network file names no Council signer (held_lock_signer): start REFUSED"
                    + (" (a placeholder note stands in its place)" if self.held_lock_signer_placeholder else "")]
        if self.held_lock_signer is not None and ss58_prefix(self.held_lock_signer) != SS58_FORMATS.get(self.network):
            return ["the Council signer of the network file is not written in the address format of its network: "
                    "start REFUSED"]
        return []

    # FIX-H N1/N2 (an owner ruling): the judges' names read the ONE field (no second store of the signer)
    @property
    def council_signer(self) -> str | None:
        """v15r5e (#10868 (1)): who signs a person's decision on a held job = held_lock_signer (one field)."""
        return self.held_lock_signer

    @property
    def council_signer_key_type(self) -> str | None:
        """v15r5e: its key type = held_lock_signer_key_type (one field)."""
        return self.held_lock_signer_key_type

    def rail_f_problems(self) -> list[str]:
        """RAIL-F: [] when Rail F may take jobs on this network."""
        return rail_f_problems(self.network, self.treasury_fee_address, self.treasury_holder)

    def council_signer_problems(self, desk_address: str | None = None) -> list[str]:
        """v15r5e (#10868 (1)): [] when this network's Council signer is fit for a funded start."""
        return council_signer_problems(self.network, self.council_signer, self.council_signer_key_type, desk_address)

    def hold_decision_settings(self, desk_address: str | None = None) -> dict[str, str]:
        """v15r5e (an owner ruling; audit V15R5D review M-A / review High): the two settings a funded Marketplace
        takes from THIS network file: Marketplace(..., network=config.network, **config.hold_decision_settings(desk)).
        A file without a fit Council signer is REFUSED here (ConfigError), before any market store is opened."""
        problems = self.council_signer_problems(desk_address)
        if problems:
            raise ConfigError("; ".join(problems))
        assert self.council_signer is not None and self.council_signer_key_type is not None
        # FIX-H N1/N2: the decision signer IS the held-lock signer (one field of the file)
        return {"hold_decision_signer": self.council_signer, "hold_decision_key_type": self.council_signer_key_type}

    @property
    def profile(self) -> NetworkProfile:
        return PROFILES[self.network]

    def mode_for_day(self, day: str) -> tuple[bool, str | None]:
        """(burn_all, start_record_sha256) on this day. No validation_start = burn-all."""
        from roa.economy.validation_start import mode_for_day

        return mode_for_day(self.validation_start, day)

    def missing_for_validator(self) -> list[str]:
        """What must still be filled in before a validator can run on this network."""
        missing = []
        if self.netuid is None:
            missing.append("netuid (the subnet is not registered yet)")
        if self.validator_hotkey is None:
            missing.append("validator_hotkey (the public address of the validator hotkey)")
        if self.oversight_address is None:
            missing.append("oversight_address (the public address of the owner's oversight key)")
        return missing

    def settings(
        self,
        live: bool = False,
        key_path: str | None = None,
        i_understand_mainnet: bool = False,
        network_typed: bool = True,
    ) -> Settings:
        """The run settings for this network. Dry run unless live is asked for."""
        return Settings(
            network=self.network,
            network_explicit=network_typed,
            endpoint=self.endpoint,
            netuid=self.netuid,
            mode=Mode.LIVE if live else Mode.DRY_RUN,
            i_understand_mainnet=i_understand_mainnet,
            key_path=key_path,
            validator_hotkey_ss58=self.validator_hotkey,
            proxy_type=WEIGHTS_PROXY_TYPE,
            data_dir=self.data_dir,
            runtime_read_endpoint=self.runtime_read_endpoint,  # fix pass 3
            runtime_read_allowlist=tuple(self.runtime_read_allowlist),
        )

    def send_rules(self, **over: Any) -> Any:
        """The weight-send rules for this network: expect_commit_reveal comes from this file,
        never from the chain (#6400: a rule read from the chain would always match it)."""
        from roa.validator.weights import SendRules

        return SendRules(expect_commit_reveal=self.expect_commit_reveal, **over)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"schema": CONFIG_SCHEMA}
        for name in _FIELDS:
            if name != "schema":
                out[name] = getattr(self, name)
        out["validation_start"] = None if self.validation_start is None else dict(self.validation_start)
        if self.clerk_ss58 is not None:
            out["clerk_ss58"] = self.clerk_ss58  # fix pass 6: written only when set (older files round-trip unchanged)
        if self.penalty_record_key is not None:
            out["penalty_record_key"] = self.penalty_record_key  # GFIX3: written only when set
        if self.treasury_fee_address is not None:
            out["treasury_fee_address"] = self.treasury_fee_address  # RAIL-F: written only when set
        if self.treasury_holder is not None:
            out["treasury_holder"] = self.treasury_holder  # RAIL-F an owner ruling: written only when set
        if self.invariant_rule_from_day is not None:
            out["invariant_rule_from_day"] = self.invariant_rule_from_day  # FIX ROUND 2: written only when set
        if self.vetted_record_rule_approved:
            out["vetted_record_rule_approved"] = True  # FIX ROUND 4 (R1): written only when approved
        if self.fee_archive_endpoint != FEE_ARCHIVE_DEFAULTS.get(self.network):
            out["fee_archive_endpoint"] = self.fee_archive_endpoint  # FIX-2: written only when not the default
        if self.fee_archive_after_blocks != FEE_ARCHIVE_AFTER_BLOCKS_DEFAULT:
            out["fee_archive_after_blocks"] = self.fee_archive_after_blocks
        if tuple(self.fee_price_sources) != TU.DEFAULT_SOURCES:
            out["fee_price_sources"] = list(self.fee_price_sources)  # FIX-5: written only when not the default
        if self.fee_price_min_sources != TU.DEFAULT_MIN_SOURCES:
            out["fee_price_min_sources"] = self.fee_price_min_sources
        if self.held_lock_signer is not None:
            out["held_lock_signer"] = self.held_lock_signer  # DEFS r18f: written only when set
        if self.held_lock_signer_key_type is not None:
            out["held_lock_signer_key_type"] = self.held_lock_signer_key_type  # FIX-H N1/N2: written only when set
        if self.held_lock_signer_placeholder is not None:
            out["held_lock_signer_placeholder"] = self.held_lock_signer_placeholder  # DEFS r18f: written only when set
        # FIX-H N1/N2 (an owner ruling): the legacy council_signer* names are never written (the one field above carries them;
        # a legacy placeholder is written back under held_lock_signer_placeholder: NC-F6 r18f)
        if self.runtime_read_allowlist:
            out["runtime_read_allowlist"] = list(self.runtime_read_allowlist)  # fix pass 3: written only when set
        if self.runtime_read_endpoint is not None:
            out["runtime_read_endpoint"] = self.runtime_read_endpoint
        return out


def parse_config(raw: Any) -> NetworkConfig:
    """Read one network configuration. Unknown or missing names are refused."""
    if not isinstance(raw, Mapping):
        raise ConfigError("a network configuration must be an object")
    unknown = set(raw) - set(_FIELDS) - set(_OPTIONAL_FIELDS)
    if unknown:
        raise ConfigError(
            "unknown names in the network configuration: "
            + ", ".join(sorted(unknown))
            + ". A configuration file holds public facts only; keys are named on the command line"
        )
    missing = set(_FIELDS) - set(raw)
    if missing:
        raise ConfigError("the network configuration lacks: " + ", ".join(sorted(missing)))
    for name, kind in _FIELDS.items():
        value = raw[name]
        if isinstance(value, bool) and kind is not bool:
            raise ConfigError(f"{name} has the wrong type")
        if not isinstance(value, kind):
            raise ConfigError(f"{name} has the wrong type")
    if raw["schema"] != CONFIG_SCHEMA:
        raise ConfigError(f"the network configuration must say schema {CONFIG_SCHEMA}")
    network = raw["network"]
    if network not in KNOWN_NETWORKS or network not in PROFILES:
        raise ConfigError("network must be one of: " + ", ".join(sorted(PROFILES)))
    endpoint = raw["endpoint"]
    if network == NETWORK_FINNEY and endpoint is not None:
        raise ConfigError("mainnet is reached through the SDK's own endpoint; endpoint must be null for finney "
                          "(our own mainnet node is named in runtime_read_endpoint and listed in runtime_read_allowlist)")
    if network == NETWORK_LOCAL and endpoint is None:
        raise ConfigError("the local network needs its endpoint, for example " + LOCAL_ENDPOINT)
    if endpoint is not None and not endpoint.startswith(("ws://", "wss://")):
        raise ConfigError("endpoint must start with ws:// or wss://")
    netuid = raw["netuid"]
    if netuid is not None and not 0 < netuid <= 65535:
        raise ConfigError("netuid must be between 1 and 65535, or null until the subnet is registered")
    for name in ("validator_hotkey", "oversight_address"):
        if raw[name] is not None and not is_valid_ss58(raw[name]):
            raise ConfigError(f"{name} is not a valid address")
    if raw["validator_hotkey"] is not None and raw["validator_hotkey"] == raw["oversight_address"]:
        raise ConfigError("the validator hotkey and the owner's oversight key must be different keys")
    treasury_uid = raw["treasury_uid"]
    if treasury_uid is not None and not 0 <= treasury_uid <= 65535:
        raise ConfigError("treasury_uid must be between 0 and 65535, or null")
    burn_uid = raw["burn_uid"]
    if burn_uid is not None and not 0 <= burn_uid <= 65535:
        raise ConfigError("burn_uid must be between 0 and 65535, or null")
    if burn_uid is not None and burn_uid == treasury_uid:
        raise ConfigError("burn_uid and treasury_uid must be different UIDs")
    # Weights commit-reveal per network (EXPECT_COMMIT_REVEAL): ON for testnet 615 (an owner ruling
    # item 1), OFF for mainnet (an owner ruling item 4, which supersedes an owner ruling item 1 for mainnet only).
    # Fix pass 2 (an owner ruling) kept: the loader refuses the other value for test and finney, so a
    # mis-edited file fails at load instead of teaching the validator to expect the wrong
    # chain state. A local chain may say either. The validator still compares the chain with
    # the law before every send (validator/weights.py check_chain), with SendRules built from
    # this file (send_rules()). This is the chain's WEIGHTS setting only: Council and weekly
    # ballots use their own commit-reveal on the commitments pallet (governance/sealed_vote.py,
    # an owner ruling item 2) on every network, and are not switched by this field.
    expected_reveal = EXPECT_COMMIT_REVEAL[network]
    if expected_reveal is not None and raw["expect_commit_reveal"] is not expected_reveal:
        raise ConfigError(
            f"weight commit-reveal is {'on' if expected_reveal else 'off'} on {network} ({COMMIT_REVEAL_RULE[network]}): "
            f"expect_commit_reveal must be {'true' if expected_reveal else 'false'} for {network}"
        )
    if raw["expect_epoch_consensus"] != "Null":
        raise ConfigError("this build runs under Null consensus only: expect_epoch_consensus must be Null")
    if not 1 <= raw["expect_max_allowed_uids"] <= 2500:
        raise ConfigError("expect_max_allowed_uids must be between 1 and 2500")
    if network == NETWORK_FINNEY and raw["allow_direct_hotkey"]:
        raise ConfigError("on mainnet the operator signs with a Weights proxy only: allow_direct_hotkey must be false")
    if not raw["data_dir"].strip():
        raise ConfigError("data_dir is empty")
    from roa.economy.validation_start import ValidationStartError, parse_config_entry

    try:
        validation_start = parse_config_entry(raw.get("validation_start", _OPTIONAL_FIELDS["validation_start"]))
    except ValidationStartError as exc:
        raise ConfigError(str(exc)) from None
    # Fix pass 6 (F6-B-4): the Clerk's public address, when named, is a real address and is
    # never the validator's own hotkey (a validator cannot sign its own near-copy findings).
    clerk_ss58 = raw.get("clerk_ss58", _OPTIONAL_FIELDS["clerk_ss58"])
    if clerk_ss58 is not None and (not isinstance(clerk_ss58, str) or not is_valid_ss58(clerk_ss58)):
        raise ConfigError("clerk_ss58 is not a valid address")
    if clerk_ss58 is not None and clerk_ss58 == raw["validator_hotkey"]:
        raise ConfigError("the Clerk and the validator hotkey must be different keys")
    penalty_record_key = raw.get("penalty_record_key", _OPTIONAL_FIELDS["penalty_record_key"])
    if penalty_record_key is not None and (not isinstance(penalty_record_key, str) or not is_valid_ss58(penalty_record_key)):
        raise ConfigError("penalty_record_key is not a valid address")
    if penalty_record_key is not None and penalty_record_key == raw["oversight_address"]:
        raise ConfigError("the penalty record key and the owner's oversight key must be different keys")
    treasury_fee_address = raw.get("treasury_fee_address", _OPTIONAL_FIELDS["treasury_fee_address"])
    if treasury_fee_address is not None and (not isinstance(treasury_fee_address, str) or not is_valid_ss58(treasury_fee_address)):
        raise ConfigError("treasury_fee_address is not a valid address")
    if treasury_fee_address is not None and treasury_fee_address in (raw["validator_hotkey"], raw["oversight_address"]):
        raise ConfigError("the Treasury fee address is not the validator hotkey or the owner's oversight key")
    treasury_holder = raw.get("treasury_holder", _OPTIONAL_FIELDS["treasury_holder"])
    if treasury_holder is not None and treasury_holder not in TREASURY_HOLDERS:
        raise ConfigError("treasury_holder is interim-signer or entity, or null")
    placeholder = raw.get("treasury_fee_address_placeholder")
    if placeholder is not None and not isinstance(placeholder, str):
        raise ConfigError("treasury_fee_address_placeholder is a note (text) or null")
    if placeholder is not None and network == NETWORK_FINNEY:
        raise ConfigError("the mainnet file names its real treasury_fee_address; a placeholder is for testnet/local only")
    from roa.economy.params import is_day

    rule_from_day = raw.get("invariant_rule_from_day", _OPTIONAL_FIELDS["invariant_rule_from_day"])
    if rule_from_day is not None and not is_day(rule_from_day):
        raise ConfigError("invariant_rule_from_day is a day written YYYY-MM-DD, or null")
    approved = raw.get("vetted_record_rule_approved", _OPTIONAL_FIELDS["vetted_record_rule_approved"])
    if not isinstance(approved, bool):
        raise ConfigError("vetted_record_rule_approved is true or false")  # FIX ROUND 4 (R1)
    archive = raw.get("fee_archive_endpoint", FEE_ARCHIVE_DEFAULTS.get(network))
    if archive is not None and (not isinstance(archive, str) or not archive.startswith(("ws://", "wss://"))):
        raise ConfigError("fee_archive_endpoint must start with ws:// or wss://, or be null")
    after = raw.get("fee_archive_after_blocks")
    if after is None:
        after = FEE_ARCHIVE_AFTER_BLOCKS_DEFAULT
    if isinstance(after, bool) or not isinstance(after, int) or after < 1:
        raise ConfigError("fee_archive_after_blocks is a whole number of blocks, at least 1")
    price_sources = raw.get("fee_price_sources")
    price_sources = list(TU.DEFAULT_SOURCES) if price_sources is None else price_sources
    min_sources = raw.get("fee_price_min_sources")
    min_sources = TU.DEFAULT_MIN_SOURCES if min_sources is None else min_sources
    price_problems = TU.source_problems(price_sources, min_sources)  # Rail F FIX-5
    if price_problems:
        raise ConfigError("; ".join(price_problems))
    # DEFS r18f (an owner ruling): the Council signer of the network, a public address, or null.
    # The note that may stand in its place is text only, is refused in the mainnet file and beside a set signer
    held_signer = raw.get("held_lock_signer", _OPTIONAL_FIELDS["held_lock_signer"])
    if held_signer is not None and (not isinstance(held_signer, str) or not is_valid_ss58(held_signer)):
        raise ConfigError("held_lock_signer is not a valid address")
    held_key_type = raw.get("held_lock_signer_key_type", _OPTIONAL_FIELDS["held_lock_signer_key_type"])  # FIX-H N1/N2
    if held_key_type is not None and (not isinstance(held_key_type, str) or held_key_type not in ALLOWED_KEY_TYPES):
        raise ConfigError("held_lock_signer_key_type is sr25519 or ed25519")
    if held_key_type is not None and held_signer is None:
        raise ConfigError("held_lock_signer_key_type is given only with held_lock_signer")
    held_note = raw.get("held_lock_signer_placeholder", _OPTIONAL_FIELDS["held_lock_signer_placeholder"])
    if held_note is not None and (not isinstance(held_note, str) or not held_note.strip()):
        raise ConfigError("held_lock_signer_placeholder is a note (text) or null")
    # v15r5e (an owner ruling): the Council signer of this network. Address and key type go
    # together; a real address; a known key type; never one of the validator's own keys (the Desk never decides a hold).
    council_signer = raw.get("council_signer", _OPTIONAL_FIELDS["council_signer"])
    council_key_type = raw.get("council_signer_key_type", _OPTIONAL_FIELDS["council_signer_key_type"])
    if (council_signer is None) != (council_key_type is None):
        raise ConfigError("council_signer and council_signer_key_type are given together (or both null)")
    if council_signer is not None and (not isinstance(council_signer, str) or not is_valid_ss58(council_signer)):
        raise ConfigError("council_signer is not a valid address")
    if council_key_type is not None and (not isinstance(council_key_type, str) or council_key_type not in ALLOWED_KEY_TYPES):
        raise ConfigError("council_signer_key_type is sr25519 or ed25519")
    for name, other in (("validator hotkey", raw["validator_hotkey"]), ("penalty record key", penalty_record_key)):
        if council_signer is not None and same_account(council_signer, other):
            raise ConfigError(f"the Council signer and the {name} must be different keys (the Desk never decides a hold)")
    council_note = raw.get("council_signer_placeholder")
    if council_note is not None and not isinstance(council_note, str):
        raise ConfigError("council_signer_placeholder is a note (text) or null")
    if council_note is not None and network == NETWORK_FINNEY:
        raise ConfigError("the mainnet file names its real council_signer; a placeholder is for testnet/local only")
    # MERGE (stricter rule, kept while files migrate): the two names of the one Council signer may not point at two
    # accounts
    if held_signer is not None and council_signer is not None and not same_account(held_signer, council_signer):
        raise ConfigError("held_lock_signer and council_signer name the Council signer of one network: they must be "
                          "the same account")
    # FIX-H N1/N2 (an owner ruling): fold the legacy judges' names into the ONE field (held_lock_signer + key type +
    # placeholder). The defs spelling of the address wins when both are given (same account, checked above).
    if held_key_type is not None and council_key_type is not None and held_key_type != council_key_type:
        raise ConfigError("held_lock_signer_key_type and council_signer_key_type name the key type of one Council "
                          "signer: they must be the same")
    if council_note is not None and held_note is not None and council_note != held_note:
        raise ConfigError("held_lock_signer_placeholder and council_signer_placeholder are two notes for one Council "
                          "signer: give one")
    if held_signer is None:
        held_signer = council_signer
    if held_key_type is None:
        held_key_type = council_key_type
    if held_note is None:
        held_note = council_note
    if held_note is not None and not held_note.strip():
        raise ConfigError("held_lock_signer_placeholder is a note (text) or null")
    if held_note is not None and network == NETWORK_FINNEY:
        raise ConfigError("the mainnet file names its real held_lock_signer; a placeholder is for testnet/local only")
    if held_note is not None and held_signer is not None:
        raise ConfigError("held_lock_signer_placeholder stands only while held_lock_signer is null")
    # DEFS r18h (review V18G L3): the signer is written in the address format (SS58 prefix) of THIS network
    if held_signer is not None and ss58_prefix(held_signer) != SS58_FORMATS.get(network):
        raise ConfigError("held_lock_signer is not written in the address format (SS58 prefix) of this network")
    # v15r5e: never one of the validator's own keys (now for the ONE field, whichever name gave it)
    for name, other in (("validator hotkey", raw["validator_hotkey"]), ("penalty record key", penalty_record_key)):
        if held_signer is not None and same_account(held_signer, other):
            raise ConfigError(f"the Council signer and the {name} must be different keys (the Desk never decides a hold)")
    # Code round 2026-11-30, fix pass 3: our own node for the runtime version read, from an allow-list in this file
    read_allowlist = raw.get("runtime_read_allowlist", _OPTIONAL_FIELDS["runtime_read_allowlist"])
    read_allowlist = [] if read_allowlist is None else read_allowlist
    if not isinstance(read_allowlist, list) or any(
            not isinstance(item, str) or not item.startswith(("ws://", "wss://")) or item != item.strip()
            for item in read_allowlist):
        raise ConfigError("runtime_read_allowlist is a list of node addresses starting with ws:// or wss://, or null")
    if len(set(read_allowlist)) != len(read_allowlist):
        raise ConfigError("runtime_read_allowlist names a node twice")
    read_endpoint = raw.get("runtime_read_endpoint", _OPTIONAL_FIELDS["runtime_read_endpoint"])
    if read_endpoint is not None and (not isinstance(read_endpoint, str) or read_endpoint not in read_allowlist):
        raise ConfigError("runtime_read_endpoint must be one of the nodes in runtime_read_allowlist, or null")
    return NetworkConfig(
        **{name: raw[name] for name in _FIELDS if name != "schema"},
        invariant_rule_from_day=rule_from_day,
        vetted_record_rule_approved=approved,
        fee_archive_endpoint=archive,
        fee_archive_after_blocks=after,
        fee_price_sources=tuple(price_sources),
        fee_price_min_sources=min_sources,
        treasury_fee_address=treasury_fee_address,
        treasury_holder=treasury_holder,
        validation_start=validation_start,
        clerk_ss58=clerk_ss58,
        penalty_record_key=penalty_record_key,
        held_lock_signer=held_signer,
        held_lock_signer_placeholder=held_note,
        held_lock_signer_key_type=held_key_type,  # FIX-H N1/N2: the one field (legacy council_signer* folded in)
        runtime_read_endpoint=read_endpoint,  # fix pass 3
        runtime_read_allowlist=tuple(read_allowlist),
    )


def load_config(path: str | Path) -> NetworkConfig:
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"no network configuration at {target}") from None
    except ValueError:
        raise ConfigError(f"{target} is not JSON") from None
    return parse_config(raw)


# DEFS r18m (review V18L L2): the largest network file read (the shipped files are a few KiB)
NETWORK_FILE_MAX_BYTES = 1024 * 1024


class NetworkFileOutsideFolder(ConfigError):
    """DEFS r18m (review V18L M, review V18L M1): the real path of the network file is not directly in the folder the
    caller requires; raised BEFORE the file is opened."""


def _same_file(first: os.stat_result, second: os.stat_result) -> bool:
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def _read_capped(fd: int) -> bytes:
    parts: list[bytes] = []
    size = 0
    while size <= NETWORK_FILE_MAX_BYTES:
        part = os.read(fd, NETWORK_FILE_MAX_BYTES + 1 - size)
        if not part:
            break
        parts.append(part)
        size += len(part)
    if size > NETWORK_FILE_MAX_BYTES:
        raise ConfigError("the network file is too large")
    return b"".join(parts)


def _walk_folder(folder: str, dflags: int) -> int:
    """DEFS r18o (review V18N H): open the folder by walking from "/" one name at a time, each opened relative to the
    descriptor of its parent with O_NOFOLLOW and O_DIRECTORY. No name on the way (config, networks or any parent) can
    be a symlink at the moment it is opened, and nothing is reopened by path afterwards, so a swap between the check
    and the read cannot move the trusted folder. Any failure is a path-free ConfigError."""
    if not isinstance(folder, str) or not os.path.isabs(folder):
        raise ConfigError("the network file's folder is not an absolute path")
    parts = [p for p in folder.split(os.sep) if p]
    if any(p in (".", "..") for p in parts):
        raise ConfigError("the network file's folder is not a plain path")
    # DEFS r18p (review V18O M): a parent only needs SEARCH permission (--x), like normal path resolution. Parents
    # are opened with O_PATH (no read access needed; O_NOFOLLOW|O_DIRECTORY still refuse a symlink or a non-folder);
    # only the folder itself is opened with the full flags, so the returned descriptor can list and open files.
    o_path = getattr(os, "O_PATH", 0)
    step = ((dflags & ~getattr(os, "O_ACCMODE", 3)) | o_path) if o_path else dflags
    try:
        fd = os.open(os.sep, step if parts else dflags)
    except OSError:
        raise ConfigError("the network file's folder cannot be opened") from None
    try:
        for i, name in enumerate(parts):
            try:
                nxt = os.open(name, dflags if i == len(parts) - 1 else step, dir_fd=fd)
            except OSError:
                raise ConfigError("the network file's folder cannot be opened safely (a symlink or a moved folder)"
                                  ) from None
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_in_folder(real: str, folder: str, folder_identity: tuple[int, int] | None = None) -> tuple[int, os.stat_result]:
    """DEFS r18m (review V18L H, review V18L M1): open the file through a descriptor of its folder. DEFS r18o/r18p: the
    folder descriptor comes from _walk_folder (from "/" one name at a time relative to the parent's descriptor, parents
    with O_PATH, every name with O_NOFOLLOW|O_DIRECTORY; never reopened by path), then the file's own name is opened
    relative to that descriptor with O_NOFOLLOW, so neither can be a symlink at the moment of the open. The
    file must be on the folder's file system. Without dir_fd, O_NOFOLLOW or O_DIRECTORY the read is refused (fail
    closed, never a plain reopen)."""
    nofollow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if nofollow is None or directory is None or os.open not in os.supports_dir_fd:
        raise ConfigError("the network file cannot be read safely on this system")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    folder_fd = _walk_folder(folder, flags | nofollow | directory)
    try:
        # DEFS r18q (review V18P H): the folder reached by the walk must be the folder the caller approved (its device and
        # inode, taken in the same check as the approval), else another directory was put in its place
        if folder_identity is not None:
            got = os.fstat(folder_fd)
            if (got.st_dev, got.st_ino) != tuple(folder_identity):
                raise ConfigError("the network file changed while it was read")
        fd = os.open(os.path.basename(real), flags | nofollow | getattr(os, "O_NONBLOCK", 0), dir_fd=folder_fd)
        try:
            opened = os.fstat(fd)
            if opened.st_dev != os.fstat(folder_fd).st_dev:
                raise ConfigError("the network file is on another file system than its folder")
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(folder_fd)
    return fd, opened


def read_network_file(path: str | os.PathLike, *, folder: str | None = None,
                      folder_identity: tuple[int, int] | None = None) -> tuple[NetworkConfig, str, str]:
    """DEFS r18l (an owner ruling: "every start records the file real path + sha256"): the trusted loader of a
    marketplace start. The path is resolved to its real path first (every symlink followed), the bytes are read ONCE,
    and the configuration, the real path and the sha256 of exactly those bytes are returned. Refusals are ConfigError
    with a short text that never names the path.

    DEFS r18m (review V18L M1 and L1/L2, review V18L H/M, review V18L M1): what is recorded is what was read.
    - folder given (a live start: the repo's own config/networks folder, as a real path): a real path not directly in
      it is refused (NetworkFileOutsideFolder) BEFORE anything is opened or parsed; the file is then opened relative
      to a descriptor of that folder (_open_in_folder).
    - always: the file is opened with O_NOFOLLOW (a symlink put in the place of the checked real path is refused), it
      must be a regular file, and the descriptor's device and inode must equal those of the checked real path before
      and after the read, else "the network file changed while it was read".
    - at most NETWORK_FILE_MAX_BYTES are read; every OS error is a ConfigError without the path.
    Not covered: a bind mount of a file of the same file system over the checked name (needs root: the same trust as
    editing the file in place).
    DEFS r18n (review V18M M, review V18M L): a HARD LINK placed in the folder is accepted: making one needs write access to
    the trusted folder, the same trust as editing a shipped file there. Release identity is NOT proven here: before
    any paid action the operator checks the recorded sha256 against the release pin (an owner ruling).
    DEFS r18n (review V18M L): resolving the path and closing the descriptor are inside the path-free error mapping."""
    try:
        real = os.path.realpath(os.fspath(path))
    except Exception:  # noqa: BLE001 - any failure of the given path object is a path-free refusal
        raise ConfigError("the network file cannot be read") from None
    if folder is not None and os.path.dirname(real) != folder:
        raise NetworkFileOutsideFolder("the network file is outside the folder it must be read from")
    fd = None
    try:
        if folder is not None:
            fd, opened = _open_in_folder(real, folder, folder_identity)
        else:
            fd = os.open(real, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0))
            opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ConfigError("the network file is not a regular file")
        if not _same_file(opened, os.stat(real, follow_symlinks=False)):
            raise ConfigError("the network file changed while it was read")
        data = _read_capped(fd)
        if not _same_file(opened, os.stat(real, follow_symlinks=False)):
            raise ConfigError("the network file changed while it was read")
    except FileNotFoundError:
        raise ConfigError("no network configuration at the path given") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # O_NOFOLLOW met a symlink in the place of the checked real path
            raise ConfigError("the network file changed while it was read") from None
        raise ConfigError("the network file cannot be read") from None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:  # DEFS r18n (review V18M L): a close error never escapes with a path
                pass
    try:
        raw = json.loads(data.decode("utf-8"))
    except ValueError:  # also UnicodeDecodeError
        raise ConfigError("the network file is not JSON") from None
    return parse_config(raw), real, hashlib.sha256(data).hexdigest()


def require_evidence_of_network(evidence: Any, config: NetworkConfig) -> None:
    """FIX ROUND 6 (G2): an evidence file is read with the Clerk, the cut-over day and the #9370 switch of
    ONE network file only when it is a file of that network: its netuid must be the netuid of the network
    file. Another netuid, no netuid on either side, or a file that is not a mapping, is REFUSED (ConfigError)
    before the file is rebuilt, so the rules of one network are never lent to a file of another."""
    is_file = isinstance(evidence, Mapping)
    stated = evidence.get("netuid") if is_file else None
    if type(config.netuid) is not int or type(stated) is not int or stated != config.netuid:
        day = evidence.get("day") if is_file else None
        raise ConfigError(f"REFUSED: the evidence file (day {day}) is for netuid {stated}, and the network file "
                          f"({config.network}) is for netuid {config.netuid}: a file is checked only with its own network's file")


def default_config_path(network: str, root: str | Path = ".") -> Path:
    if network not in PROFILES:
        raise ConfigError("network must be one of: " + ", ".join(sorted(PROFILES)))
    return Path(root) / "config" / "networks" / f"{network}.json"