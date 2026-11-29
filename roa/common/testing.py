"""Helpers for tests and local simulations. Nothing here touches the disk or a network.

Keys made here exist only in memory, from random bytes that are never printed or
stored. They are throwaway keys for a fake chain. Never use them anywhere else.
"""

from __future__ import annotations

import os
from typing import Any

from bittensor import sp_core

from .config import NETWORK_LOCAL, Mode, Settings
from .guard import WriteGuard, WritePermit
from .keys import SR25519, key_type_code

#: Not a file. A marker that satisfies "a key path was given" in tests of the guard.
TEST_KEY_PATH = "memory://throwaway-test-key"


def throwaway_keypair(key_type: str = SR25519) -> Any:
    """A new in-memory key for one test."""
    return sp_core.Keypair.create_from_seed(os.urandom(32), crypto_type=key_type_code(key_type))


def live_test_settings(netuid: int = 7) -> Settings:
    """Live-mode settings for a fake or local chain. Never names mainnet."""
    return Settings(network=NETWORK_LOCAL, netuid=netuid, mode=Mode.LIVE, key_path=TEST_KEY_PATH)


def test_permit(chain: Any, action: str, netuid: int = 7) -> WritePermit:
    """A write permit for a fake chain, obtained through the real guard."""
    guard = WriteGuard(live_test_settings(netuid))
    return guard.check_write(action=action, chain_genesis_hash=chain.genesis_hash())


test_permit.__test__ = False  # not a test function, whatever its name
