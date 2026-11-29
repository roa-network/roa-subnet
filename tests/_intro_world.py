"""A small world for the register tests: params, a register, keys made inside the test.

The World plays the Clerk: it holds the member list, the member history and the chain
facts (registration blocks), and builds the ChainRead passed to every call.
"""

from __future__ import annotations

import json
import os

from roa.introduction.chain import ChainRead, HistoryRecord, MemberHistory
from roa.introduction.report import mainnet_reader_pin, reader_pin
from roa.introduction.envelope import DOMAIN_INTRO_ACCEPT, DOMAIN_INTRO_CANCEL, DOMAIN_INTRO_CARD, DOMAIN_INTRO_CLERK, seal
from roa.introduction.params import IntroParams
from roa.introduction.records import build_acceptance, build_cancel, build_card
from roa.introduction.register import GENESIS_PREV, IntroductionRegister, _entry_hash, clerk_body

from _intro_util import FakeMember, FakeMembers, TestKey, TestVerifier, coldkey_address

GENESIS = "ab" * 32
DAY = "2026-11-21"


class World:
    def __init__(self, **param_overrides):
        self.clerk = TestKey()  # the Clerk's throwaway key, in memory for this test only
        self.params = IntroParams(network_genesis=GENESIS, clerk=self.clerk.address, clerk_key_type="ed25519",
                                  **param_overrides)
        self.register = IntroductionRegister(self.params, TestVerifier(), self.clerk)
        self.members = FakeMembers()
        self.records: list[HistoryRecord] = []
        self.reg_block: dict[str, int] = {}
        self._uid = 0

    @property
    def history(self) -> MemberHistory:
        return MemberHistory(self.records)

    def chain(self, block, day=DAY):
        return ChainRead(block=block, day=day, registration_block_of=self.reg_block.get, uid_of=self.uid_of)

    def uid_of(self, hotkey):
        member = self.members.get(hotkey)
        return None if member is None else member.uid

    def load(self, data, verifier=None, clerk=None):
        """Reload a state file under this world's configured params (never the file's own)."""
        return IntroductionRegister.from_dict(data, verifier or TestVerifier(), clerk, params=self.params)

    def pin(self, through_day, files):
        """What a reader pins for check_day_file_chain (the Clerk's daily pin): Clerk address,
        params sha256, the day the series must reach and that day's file sha256. The sha256 is
        taken from `files` (the Clerk's own series in the passing tests); a day not in `files`
        gets a placeholder (those tests are refused earlier, on the day)."""
        sha = next((f["sha256"] for f in files if isinstance(f, dict) and f.get("day") == through_day), "0" * 64)
        return reader_pin(self.params, through_day, sha)

    def mainnet_pin(self):
        """What a mainnet reader pins for check_mainnet_public (published beside the file)."""
        return mainnet_reader_pin(self.params)

    def reattest(self, entries, start, *, clerk=None, attest=True):
        """Re-chain stored entries from `start` (a test of a writer that HOLDS the Clerk key,
        or, with attest=False, of one that does not: the old attestation is kept)."""
        prev = entries[start - 1]["hash"] if start else GENESIS_PREV
        key = clerk or self.clerk
        for e in entries[start:]:
            e["prev"] = prev
            if attest:
                body = {k: v for k, v in e["data"].items() if k != "clerk"}
                e["data"] = {**body, "clerk": seal(clerk_body(self.params, e["seq"], e["kind"], e["day"], e["block"],
                                                              prev, body), DOMAIN_INTRO_CLERK, signer=key.address,
                                                   key_type="ed25519", sign=key.sign).to_dict()}
            e["hash"] = _entry_hash(e["seq"], e["kind"], e["day"], e["block"], e["data"], prev)
            prev = e["hash"]

    def citizen(self, coldkey=None, group="", key=None, block=0):
        key = key or TestKey()
        self._uid += 1
        cold = coldkey or coldkey_address()
        self.members.add(FakeMember(self._uid, key.address, cold, "ed25519", group))
        self.reg_block[key.address] = block
        self.records.append(HistoryRecord(key.address, cold, group, block))
        return key

    def pruned(self, hotkey, coldkey=None, group="", first_block=0):
        """A hotkey that was on the member list once and is gone now."""
        self.records.append(HistoryRecord(hotkey, coldkey or coldkey_address(), group, first_block))

    def register_on_chain(self, key, block, coldkey=None, group=""):
        """The newcomer's on-chain registration (BlockAtRegistration = block)."""
        self._uid += 1
        cold = coldkey or coldkey_address()
        self.members.add(FakeMember(self._uid, key.address, cold, "ed25519", group))
        self.reg_block[key.address] = block
        self.records.append(HistoryRecord(key.address, cold, group, block))
        return cold

    def coldkey_of(self, key):
        return self.members.get(key.address).coldkey

    def card(self, introducer, newcomer_address, *, signer=None, domain=DOMAIN_INTRO_CARD, mutate=None,
             introducer_coldkey=None, card_id=None):
        record = build_card(self.params, introducer=introducer.address,
                            introducer_coldkey=introducer_coldkey or self.coldkey_of(introducer),
                            newcomer_hotkey=newcomer_address, card_id=card_id or os.urandom(16).hex(),
                            created_utc="2026-11-21T10:00:00Z")
        if mutate:
            mutate(record)
        s = signer or introducer
        return seal(record, domain, signer=s.address, key_type="ed25519", sign=s.sign).to_dict()

    def accept(self, newcomer, card_env, *, introducer=None, signer=None, domain=DOMAIN_INTRO_ACCEPT,
               coldkey=None, mutate=None):
        card_sha = card_env["payload_sha256"]
        card = json.loads(card_env["payload"])
        record = build_acceptance(self.params, newcomer_hotkey=newcomer.address,
                                  newcomer_coldkey=coldkey or self.coldkey_of(newcomer),
                                  introducer=introducer or card["introducer"], card_sha256=card_sha,
                                  accepted_utc="2026-11-21T12:00:00Z")
        if mutate:
            mutate(record)
        s = signer or newcomer
        return seal(record, domain, signer=s.address, key_type="ed25519", sign=s.sign).to_dict()

    def cancel(self, introducer, card_env, *, signer=None):
        record = build_cancel(self.params, introducer=introducer.address, card_sha256=card_env["payload_sha256"])
        s = signer or introducer
        return seal(record, DOMAIN_INTRO_CANCEL, signer=s.address, key_type="ed25519", sign=s.sign).to_dict()

    def lodge(self, env, block, day=DAY):
        return self.register.lodge(env, chain=self.chain(block, day), members=self.members,
                                   member_history=self.history)

    def file_cancel(self, env, block, day=DAY):
        return self.register.cancel(env, chain=self.chain(block, day), members=self.members)

    def bind(self, env, block, day=DAY):
        return self.register.bind(env, chain=self.chain(block, day), members=self.members,
                                  member_history=self.history)
