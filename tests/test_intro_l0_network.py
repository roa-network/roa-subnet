"""The register with the REAL network key check (sr25519 via bittensor sp_core).

Throwaway in-memory keys only (roa.common.testing.throwaway_keypair: seed from os.urandom).
Skipped where bittensor is not installed (an import-only shim marks itself ROA_IMPORT_SHIM).
"""

import os

import pytest

bittensor = pytest.importorskip("bittensor")
if getattr(bittensor, "ROA_IMPORT_SHIM", False):
    pytest.skip("import-only shim: no real sr25519 here", allow_module_level=True)

from roa.common.keys import sign_message, signature_to_hex, signer_key_type  # noqa: E402
from roa.common.testing import throwaway_keypair  # noqa: E402
from roa.economy.members import Member, Members  # noqa: E402
from roa.introduction.chain import ChainRead, HistoryRecord, MemberHistory  # noqa: E402
from roa.introduction.envelope import DOMAIN_INTRO_ACCEPT, DOMAIN_INTRO_CARD, NetworkVerifier, seal  # noqa: E402
from roa.introduction.errors import IntroError  # noqa: E402
from roa.introduction.params import IntroParams  # noqa: E402
from roa.introduction.records import build_acceptance, build_card  # noqa: E402
from roa.introduction.register import IntroductionRegister  # noqa: E402


def _seal(record, domain, kp):
    return seal(record, domain, signer=kp.ss58_address, key_type=signer_key_type(kp),
                sign=lambda m: signature_to_hex(sign_message(kp, m))).to_dict()


class _Clerk:
    """The Clerk's signer for this test: a throwaway in-memory keypair."""

    def __init__(self, kp):
        self._kp, self.address, self.key_type = kp, kp.ss58_address, signer_key_type(kp)

    def sign(self, message):
        return signature_to_hex(sign_message(self._kp, message))


def test_lodge_and_bind_with_real_sr25519_keys():
    clerk = _Clerk(throwaway_keypair())
    params = IntroParams(network_genesis="ab" * 32, clerk=clerk.address, clerk_key_type=clerk.key_type)
    reg = IntroductionRegister(params, NetworkVerifier(), clerk)
    a_hot, a_cold, n_hot, n_cold, other = (throwaway_keypair() for _ in range(5))
    members = Members([Member(1, a_hot.ss58_address, a_cold.ss58_address)])
    history = MemberHistory([HistoryRecord(a_hot.ss58_address, a_cold.ss58_address, "", 0)])
    blocks = {a_hot.ss58_address: 0}
    card = _seal(build_card(params, introducer=a_hot.ss58_address, introducer_coldkey=a_cold.ss58_address,
                            newcomer_hotkey=n_hot.ss58_address, card_id=os.urandom(16).hex(),
                            created_utc="2026-11-21T10:00:00Z"), DOMAIN_INTRO_CARD, a_hot)
    # a forged signature (other key) is refused by the real check
    forged = dict(card, signature=_seal({"x": 1}, DOMAIN_INTRO_CARD, other)["signature"])
    with pytest.raises(IntroError) as info:
        reg.lodge(forged, chain=ChainRead(10, "2026-11-21", blocks.get), members=members, member_history=history)
    assert info.value.code == "bad-signature"
    reg.lodge(card, chain=ChainRead(10, "2026-11-21", blocks.get), members=members, member_history=history)
    members.add(Member(2, n_hot.ss58_address, n_cold.ss58_address))
    history = MemberHistory([*history, HistoryRecord(n_hot.ss58_address, n_cold.ss58_address, "", 20)])
    blocks[n_hot.ss58_address] = 20
    acc = _seal(build_acceptance(params, newcomer_hotkey=n_hot.ss58_address, newcomer_coldkey=n_cold.ss58_address,
                                 introducer=a_hot.ss58_address, card_sha256=card["payload_sha256"],
                                 accepted_utc="2026-11-21T12:00:00Z"), DOMAIN_INTRO_ACCEPT, n_hot)
    binding = reg.bind(acc, chain=ChainRead(30, "2026-11-21", blocks.get, uid_of={a_hot.ss58_address: 1, n_hot.ss58_address: 2}.get), members=members, member_history=history)
    assert binding.newcomer_hotkey == n_hot.ss58_address
    reg.verify()
    # reload re-verifies both real sr25519 signatures; a flipped byte is refused
    data = reg.to_dict()
    IntroductionRegister.from_dict(data, NetworkVerifier(), params=params)
    sig = data["entries"][1]["data"]["acceptance"]["signature"]
    data["entries"][1]["data"]["acceptance"]["signature"] = sig[:-2] + ("00" if sig[-2:] != "00" else "11")
    from roa.introduction.register import _entry_hash
    e = data["entries"][1]
    e["hash"] = _entry_hash(e["seq"], e["kind"], e["day"], e["block"], e["data"], e["prev"])
    with pytest.raises(IntroError) as info:
        IntroductionRegister.from_dict(data, NetworkVerifier(), params=params)
    assert info.value.code == "clerk-unsigned"  # the rewritten entry no longer matches its real Clerk attestation
