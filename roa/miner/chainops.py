"""The one chain write a miner makes: publishing its address (the ServeAxon intent).

A validator finds a citizen's service through the address the citizen has published
on the chain. The Bittensor SDK names the write for this the ServeAxon intent; it is
signed by the hotkey and stores an IP address and a port for one subnet. It starts
no server and moves no money.

Checked against the installed package (bittensor 11.3.2):
- bt.ServeAxon(netuid, ip, port, protocol=4, version=1), signed by the hotkey;
- client.plan(intent, signer, policy=...) builds and checks the call without signing;
- client.execute(intent, signer, policy=..., wait_for_inclusion, wait_for_finalization).

The default is plan_serve_endpoint(): it needs an ADDRESS only (no key) and sends
nothing. serve_endpoint() signs and sends, and only with a write permit from the
shared write guard: live mode, a key path given by the operator, and for mainnet the
flags --network finney and --i-understand-mainnet. The helper functions of the SDK
that open their own connection (they default to mainnet) are never used.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from roa.common.errors import ConfigError
from roa.common.guard import WritePermit, require_permit
from roa.common.keys import PublicSigner

ACTION_SERVE_AXON = "serve_axon"


def _checked(netuid: int, ip: str, port: int) -> tuple[int, str, int]:
    if isinstance(netuid, bool) or not isinstance(netuid, int) or not 0 <= netuid <= 65535:
        raise ConfigError("netuid must be between 0 and 65535")
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        raise ConfigError("the address to publish must be an IP address") from None
    if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_link_local:
        raise ConfigError("the address to publish must be reachable by validators (not loopback, not 0.0.0.0)")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError("the port must be between 1 and 65535")
    return netuid, str(address), port


def _intent(netuid: int, ip: str, port: int) -> Any:
    import bittensor as bt

    return bt.ServeAxon(netuid=netuid, ip=ip, port=port)


def _policy(netuid: int) -> Any:
    import bittensor as bt

    # Only this subnet, and nothing that spends.
    return bt.Policy(allowed_netuids=[netuid], max_spend_tao=0)


def plan_serve_endpoint(client: Any, *, netuid: int, ip: str, port: int, hotkey_ss58: str) -> dict[str, Any]:
    """Dry run: what would be sent, checked by the SDK, with no key and no transaction."""
    netuid, ip, port = _checked(netuid, ip, port)
    plan = client.plan(_intent(netuid, ip, port), PublicSigner(hotkey_ss58), policy=_policy(netuid))
    report = dict(plan.to_dict())
    report["ok"] = bool(plan.ok)
    report["action"] = ACTION_SERVE_AXON
    report["sent"] = False
    return report


def serve_endpoint(client: Any, permit: WritePermit, signer: Any, *, netuid: int, ip: str, port: int) -> dict[str, Any]:
    """Sign and send. Needs a permit for the action "serve_axon" from the write guard."""
    require_permit(permit, ACTION_SERVE_AXON)
    netuid, ip, port = _checked(netuid, ip, port)
    result = client.execute(
        _intent(netuid, ip, port),
        signer,
        policy=_policy(netuid),
        wait_for_inclusion=True,
        wait_for_finalization=True,
    )
    return {
        "action": ACTION_SERVE_AXON,
        "sent": True,
        "success": bool(getattr(result, "success", False)),
        "message": getattr(result, "message", None),
        "block_hash": getattr(result, "block_hash", None),
        "extrinsic_id": getattr(result, "extrinsic_id", None),
        "error": str(getattr(result, "error", None)) if getattr(result, "error", None) else None,
    }
