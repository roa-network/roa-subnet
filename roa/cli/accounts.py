"""The demo accounts (docs/14, step 3 and rules S3 to S5).

They are derived from the public development account that every local chain funds:
anyone can derive the same keys, so they are worthless anywhere else. They exist in
memory only. Only their public addresses are ever written to disk. No recovery phrase
is shown, asked for or stored, and there is no seed or phrase in this file: the
derivation path starts at the development account's public name.

Rule S5: nothing here runs before the user has answered yes. 'made_count' lets a test
prove it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DEV_ACCOUNT = "//Alice"
"""The public name of the development account that a local chain funds at block 0."""

PATH = DEV_ACCOUNT + "//roa-demo//"

ROLES = ("funding", "owner", "validator", "operator", "citizens", "clerk")

ROLE_NOTES = {
    "funding": "pays the others; the chain's own pre-funded development account",
    "owner": "creates the demo subnet; stands for the Keeper's cold key",
    "validator": "the owner's hotkey; signs only the grant and removal of the operator's key",
    "operator": "sends weights through a weights-only proxy, and signs task offers and receipts; stands for the Validator Operator's key",
    "citizens": "pays the citizens' registrations; never the owner account",
    "clerk": "writes the evidence hash on the chain; stands for the Clerk's account",
}

_made = 0


def made_count() -> int:
    """How many demo keys this process has made so far."""
    return _made


def _derive(path: str) -> Any:
    from bittensor.sp_core import Keypair  # imported here: no key code runs before the yes

    global _made
    _made += 1
    return Keypair.create_from_uri(path)


@dataclass(frozen=True)
class DemoAccounts:
    """Every key of the demo, held in memory."""

    roles: dict[str, Any]
    citizens: tuple[Any, ...]

    @classmethod
    def make(cls, citizens: int) -> "DemoAccounts":
        """Make the demo keys. Call this only after the user has said yes (rule S5)."""
        if isinstance(citizens, bool) or not isinstance(citizens, int) or citizens < 1:
            raise ValueError("the number of citizens must be a whole number, at least 1")
        roles = {"funding": _derive(DEV_ACCOUNT)}
        for role in ROLES[1:]:
            roles[role] = _derive(PATH + role)
        return cls(roles=roles, citizens=tuple(_derive(f"{PATH}citizen//{number}") for number in range(1, citizens + 1)))

    def __getitem__(self, role: str) -> Any:
        return self.roles[role]

    def address(self, role: str) -> str:
        return self.roles[role].ss58_address

    @property
    def count(self) -> int:
        return len(self.roles) + len(self.citizens)

    def public(self) -> dict[str, Any]:
        """What may be written to disk: public addresses only."""
        return {
            "note": "Public addresses of the demo accounts. The keys exist in memory only and are worthless outside this demo.",
            "roles": {role: {"address": key.ss58_address, "stands_for": ROLE_NOTES[role]} for role, key in self.roles.items()},
            "citizens": [{"number": index + 1, "address": key.ss58_address} for index, key in enumerate(self.citizens)],
        }


def planned_count(citizens: int) -> int:
    """How many keys the plan announces, before any of them exists."""
    return len(ROLES) + citizens
