"""Release-605 protocol mining service guard tests for roa.economy.gamma_clerk.

Fake read-only chain, no network, no keys.  Reuses the FakeChain fixtures and style of
tests/test_gamma_clerk.py and tests/test_gamma_clerk_r13*.py.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_gamma_clerk as T  # noqa: E402
from roa.common import keys as K  # noqa: E402
from roa.economy import gamma_clerk as GC  # noqa: E402
from roa.economy.gamma_clerk import GAMMA, ClerkError  # noqa: E402

U = GAMMA
raises = T.raises
MINING_SVC = GC.PROTOCOL_MINING_SERVICE_SS58


class _UnpairedSafeChain(T.FakeChain):
    """FakeChain subclass that avoids KeyError in _replay() when a synthetic test injects
    an unpaired mining GammaSpent before any mint for that hotkey."""

    def _replay(self, upto):
        dep, spent = {}, {}
        for n in range(self.enable, upto + 1):
            for e in self.blocks[n][1]:
                f = e["fields"]
                if f.get("netuid") != 57:
                    continue
                if e["name"] in (GC.EV_MINT, GC.EV_EMIT):
                    dep[f["hotkey"]] = dep.get(f["hotkey"], 0) + f["gamma"]
                elif e["name"] == GC.EV_MOVE:
                    dep[f["origin"]] = dep.get(f["origin"], 0) - f["amount"]
                    dep[f["destination"]] = dep.get(f["destination"], 0) + f["amount"]
                elif e["name"] == GC.EV_SPENT:
                    if not GC._is_protocol_mining_service(f["service"]):
                        dep[f["hotkey"]] = dep.get(f["hotkey"], 0) - f["amount"]
                    k = (f["service"], f["hotkey"])
                    spent[k] = spent.get(k, 0) + f["amount"]
                elif e["name"] == GC.EV_CLOSED:
                    dep.pop(f["hotkey"], None)
        return dep, spent


def test_605_mining_service_account_derivation_and_matcher():
    """Protocol mining service account is derived identically to FRAME
    PalletId(*b"subtensr").into_sub_account_truncating(b"mining") (no hardcoded blind SS58)."""
    expected_raw = (b"modl" + b"subtensr" + b"mining").ljust(32, b"\x00")
    assert len(expected_raw) == 32
    assert GC.PROTOCOL_MINING_ACCOUNT_ID == expected_raw
    # Cross-check pure-Python SS58 encoding against bittensor.sp_core (roa.common.keys)
    assert K.is_valid_ss58(MINING_SVC)
    assert K.ss58_prefix(MINING_SVC) == 42
    assert K.account_id(MINING_SVC) == expected_raw
    assert GC._is_protocol_mining_service(MINING_SVC)
    # Any valid SS58 prefix encoding of the exact same 32-byte AccountId32 also matches
    prefix0 = GC._ss58_encode_account_id(expected_raw, prefix=0)
    assert prefix0 != MINING_SVC and K.account_id(prefix0) == expected_raw
    assert GC._is_protocol_mining_service(prefix0)
    # Non-mining pallet sub-accounts, tampered addresses, and arbitrary labels do NOT match
    other_sub = GC._ss58_encode_account_id(
        GC._derive_pallet_sub_account_id(b"subtensr", b"other"), 42
    )
    other_pallet = GC._ss58_encode_account_id(
        GC._derive_pallet_sub_account_id(b"burntnsr", b"mining"), 42
    )
    bad_checksum = MINING_SVC[:-1] + ("1" if MINING_SVC[-1] != "1" else "2")
    for non_mining in (other_sub, other_pallet, bad_checksum, T.PUB, T.OTHER, "", None, 123):
        assert not GC._is_protocol_mining_service(non_mining), non_mining


def test_605_paired_mining_burn_is_ignored_cleanly():
    """(a) Paired GammaMinted -> GammaSpent at the protocol mining service for hotkey H,
    netuid 57: frozen_hotkeys empty, quarantine empty, flagged_hotkeys empty, deposits
    unchanged, no spent_idx/spends entry, checkpoint green (including with prior deposit
    and across rebuild)."""
    ch, ck = T.setup()
    # Case 1: hotkey H with no prior deposit
    ch.add(
        T.mint("H", 500 * U, 1000 * U, net=57),
        T.spend("H", MINING_SVC, 1000 * U, net=57),
    )
    ch.finalize()
    rep = ck.sync()
    assert rep["stopped"] is None
    assert ck.s["frozen_hotkeys"] == {}
    assert ck.s["flagged_hotkeys"] == {}
    assert ck.quarantine_journal() == []
    assert ck.s["deposits"] == {}
    assert ck.s["spent_idx"] == {}
    assert ck.s["spends"] == {}
    assert ck.balance("H") == {"credit": 0, "backing": 0}
    cp = ck.checkpoint()
    assert cp["ok"] and cp["bad"] == []

    # Case 2: hotkey H2 already has a deposit with a DIFFERENT alpha/gamma ratio; a 605
    # mining pair must leave H2's deposit and alpha backing completely untouched (no dilution)
    ch.add(T.mint("H2", 100 * U, 200 * U, net=57))
    ch.add(
        T.mint("H2", 5000 * U, 1000 * U, net=57),
        T.spend("H2", MINING_SVC, 1000 * U, net=57),
    )
    ch.finalize()
    ck.sync()
    assert ck.s["deposits"]["H2"] == {"g": 200 * U, "a": 100 * U}
    assert ck.s["frozen_hotkeys"] == {}
    assert ck.s["flagged_hotkeys"] == {}
    assert ck.quarantine_journal() == []
    assert ck.checkpoint()["ok"]
    rb = ck.rebuild()
    assert rb["committed"] and rb["checkpoint"]["ok"]
    assert ck.s["deposits"]["H2"] == {"g": 200 * U, "a": 100 * U}
    assert ck.s["frozen_hotkeys"] == {} and ck.quarantine_journal() == []


def test_605_normal_listed_service_spend_still_credits():
    """(b) A normal listed-service GammaSpent still credits (both standalone and in the
    same block alongside a 605 mining pair for the same hotkey and same gamma amount)."""
    ch, ck = T.setup()
    # Same block: real user mint + listed-service spend, PLUS a 605 mining pair of the
    # same gamma amount (with different alpha) for the same hotkey.
    ch.add(
        T.mint("p1", 100 * U, 200 * U, net=57),
        T.spend("p1", T.PUB, 200 * U, net=57),
        T.mint("p1", 999 * U, 200 * U, net=57),
        T.spend("p1", MINING_SVC, 200 * U, net=57),
    )
    ch.finalize()
    ck.sync()
    assert ck.balance("p1") == {"credit": 200 * U, "backing": 100 * U}
    assert len(ck.s["spends"]) == 1
    assert ck.s["spent_idx"] == {f"{T.PUB}|p1": 200 * U}
    assert ck.s["frozen_hotkeys"] == {}
    assert ck.s["flagged_hotkeys"] == {}
    assert ck.quarantine_journal() == []
    assert ck.checkpoint()["ok"]
    res = ck.reserve(T.intent(jid="j605", payer="p1", v=100 * U, fee=0), day=0)
    assert res["state"] == "POSTED"


def test_605_unpaired_mining_spend_skips_without_freeze():
    """(c) Unpaired GammaSpent at the protocol mining service (no matching mint in block):
    documented behaviour is skip — no deps change, no quarantine, no flag, no freeze,
    no spent_idx/spends entry."""
    ch, ck = T.setup()
    # Hotkey with no prior deposit sees an unpaired mining spend
    ch.add(T.spend("H_unpaired", MINING_SVC, 500 * U, net=57))
    # Hotkey with an existing deposit sees an unpaired mining spend; on chain
    # record_mining_gamma_burn never mutates GammaDeposits, so chain balance stays 200*U
    ch.add(T.mint("H_existing", 100 * U, 200 * U, net=57))
    ch.add(T.spend("H_existing", MINING_SVC, 500 * U, net=57))
    ch.override_balance["H_existing"] = 200 * U
    ch.finalize()
    ck.sync()
    assert ck.s["frozen_hotkeys"] == {}
    assert ck.s["flagged_hotkeys"] == {}
    assert ck.quarantine_journal() == []
    assert "H_unpaired" not in ck.s["deposits"]
    assert ck.s["deposits"]["H_existing"] == {"g": 200 * U, "a": 100 * U}
    assert ck.s["spent_idx"] == {}
    assert ck.s["spends"] == {}
    assert ck.checkpoint()["ok"]


def test_605_unpaired_non_mining_spend_still_freezes():
    """(d) Unpaired GammaSpent at any non-mining service (unknown label, non-mining valid
    SS58 pallet sub-account, or listed service) still fails closed and freezes the payer;
    and a paired unlisted non-mining spend still quarantines (Q_NOT_LISTED) + flags."""
    other_pallet_svc = GC._ss58_encode_account_id(
        GC._derive_pallet_sub_account_id(b"subtensr", b"notmine"), 42
    )
    ch, ck = T.setup()
    # Unpaired spend at unknown service label -> freeze + Q_OVER
    ch.add(T.spend("u1", T.OTHER, 100 * U, net=57))
    # Unpaired spend at another valid SS58 pallet sub-account -> freeze + Q_OVER
    ch.add(T.spend("u2", other_pallet_svc, 100 * U, net=57))
    # Unpaired spend at listed service -> freeze + Q_OVER
    ch.add(T.spend("u3", T.PUB, 100 * U, net=57))
    # Paired spend at unlisted non-mining service -> Q_NOT_LISTED + flagged (not skipped)
    ch.add(
        T.mint("u4", 50 * U, 100 * U, net=57),
        T.spend("u4", other_pallet_svc, 100 * U, net=57),
    )
    ch.finalize()
    ck.sync()
    for hk in ("u1", "u2", "u3"):
        assert hk in ck.s["frozen_hotkeys"], hk
        e = raises(ClerkError, ck.reserve, T.intent(jid=f"j_{hk}", payer=hk, v=U), 0)
        assert "payer frozen" in str(e)
    q_by_payer = {q["payer"]: q for q in ck.quarantine_journal()}
    assert q_by_payer["u1"]["kind"] == GC.Q_OVER
    assert q_by_payer["u2"]["kind"] == GC.Q_OVER
    assert q_by_payer["u3"]["kind"] == GC.Q_OVER
    assert q_by_payer["u4"]["kind"] == GC.Q_NOT_LISTED
    assert "u4" in ck.s["flagged_hotkeys"]
    assert "u4" not in ck.s["frozen_hotkeys"]


def test_605_pairing_respects_order_phase_cap_netuid_and_double_delivery():
    """Pairing requires mint-then-spend in the same block, same netuid, compatible phase
    when present, daily_spend_cap is None when present, and is idempotent under double
    delivery."""
    ch = _UnpairedSafeChain()
    ck = GC.GammaClerk(ch, [T.PUB, T.OLDPUB], enable_block=ch.enable)
    # 1. Wrong order (mining spend BEFORE mint): spend skipped, mint applied normally
    ch.add(
        T.spend("ord", MINING_SVC, 100 * U, net=57),
        T.mint("ord", 50 * U, 100 * U, net=57),
    )
    ch.override_balance["ord"] = 100 * U

    # 2. Different phases in same block: user mint in ext 1 is NOT paired with mining spend in ext 2
    m_ext1 = dict(T.mint("ph", 40 * U, 100 * U, net=57), phase="ApplyExtrinsic(1)")
    s_ext2 = dict(T.spend("ph", MINING_SVC, 100 * U, net=57), phase="ApplyExtrinsic(2)")
    ch.add(m_ext1, s_ext2)
    ch.override_balance["ph"] = 100 * U

    # 3. Same phase in same block: paired and both skipped
    m_ext3 = dict(T.mint("ph_same", 40 * U, 100 * U, net=57), phase="ApplyExtrinsic(3)")
    s_ext3 = dict(T.spend("ph_same", MINING_SVC, 100 * U, net=57), phase="ApplyExtrinsic(3)")
    blk_dup = ch.add(m_ext3, s_ext3)
    ch.dup.add(blk_dup)  # double delivery of the paired block

    # 4. Mint with non-None daily_spend_cap cannot be a 605 mining burn mint
    m_capped = T.mint("cap", 40 * U, 100 * U, net=57)
    m_capped["fields"]["daily_spend_cap"] = 500 * U
    ch.add(m_capped, T.spend("cap", MINING_SVC, 100 * U, net=57))
    ch.override_balance["cap"] = 100 * U

    # 5. Intervening PUB spend between user mint and unpaired mining spend does not steal user mint
    ch.add(
        T.mint("seq", 50 * U, 100 * U, net=57),
        T.spend("seq", T.PUB, 100 * U, net=57),
        T.spend("seq", MINING_SVC, 100 * U, net=57),
    )
    ch.override_balance["seq"] = 0

    # 6. Different netuid ignored cleanly
    ch.add(
        T.mint("other_net", 50 * U, 100 * U, net=99),
        T.spend("other_net", MINING_SVC, 100 * U, net=99),
    )

    ch.finalize()
    ck.sync()
    assert ck.s["deposits"]["ord"] == {"g": 100 * U, "a": 50 * U}
    assert ck.s["deposits"]["ph"] == {"g": 100 * U, "a": 40 * U}
    assert "ph_same" not in ck.s["deposits"]
    assert ck.s["deposits"]["cap"] == {"g": 100 * U, "a": 40 * U}
    assert ck.balance("seq") == {"credit": 100 * U, "backing": 50 * U}
    assert "other_net" not in ck.s["deposits"]
    assert ck.s["frozen_hotkeys"] == {}
    assert ck.s["flagged_hotkeys"] == {}
    assert ck.quarantine_journal() == []
    assert ck.checkpoint()["ok"]


def test_605_counter_paired_unpaired_rebuild_and_visibility():
    """Counter `protocol_mining_skipped` starts at 0, increments +2 on a paired mint+spend,
    +1 on an unpaired mining spend, +0 on non-mining events, is surfaced in both sync()
    report and checkpoint() output, and is recomputed accurately across rebuild()."""
    ch = _UnpairedSafeChain()
    ck = GC.GammaClerk(ch, [T.PUB, T.OLDPUB], enable_block=ch.enable)
    assert ck.s["protocol_mining_skipped"] == 0
    assert ck.checkpoint()["protocol_mining_skipped"] == 0
    rep0 = ck.sync()
    assert rep0["blocks"] == 0 and rep0["protocol_mining_skipped"] == 0

    # (a) Paired mint + mining spend -> +2
    ch.add(
        T.mint("H1", 500 * U, 1000 * U, net=57),
        T.spend("H1", MINING_SVC, 1000 * U, net=57),
    )
    ch.finalize()
    rep1 = ck.sync()
    cp1 = ck.checkpoint()
    assert ck.s["protocol_mining_skipped"] == 2
    assert rep1["protocol_mining_skipped"] == 2
    assert cp1["ok"] and cp1["protocol_mining_skipped"] == 2

    # (b) Unpaired mining GammaSpent -> +1 (cumulative 3)
    ch.add(T.spend("H2", MINING_SVC, 250 * U, net=57))
    ch.finalize()
    rep2 = ck.sync()
    cp2 = ck.checkpoint()
    assert ck.s["protocol_mining_skipped"] == 3
    assert rep2["protocol_mining_skipped"] == 3
    assert cp2["ok"] and cp2["protocol_mining_skipped"] == 3

    # Normal listed-service mint + spend does NOT increment the counter
    ch.add(
        T.mint("p1", 100 * U, 200 * U, net=57),
        T.spend("p1", T.PUB, 200 * U, net=57),
    )
    ch.finalize()
    rep3 = ck.sync()
    cp3 = ck.checkpoint()
    assert ck.s["protocol_mining_skipped"] == 3
    assert rep3["protocol_mining_skipped"] == 3
    assert cp3["ok"] and cp3["protocol_mining_skipped"] == 3

    # rebuild() replays cleanly without double counting
    rb = ck.rebuild()
    assert rb["committed"]
    assert ck.s["protocol_mining_skipped"] == 3
    assert rb["sync"]["protocol_mining_skipped"] == 3
    assert rb["checkpoint"]["ok"] and rb["checkpoint"]["protocol_mining_skipped"] == 3


def test_605_counter_double_delivery_does_not_double_count():
    """(c) Double delivery of the same block (duplicated events in a block or redelivery
    of an already-applied block) does not double count `protocol_mining_skipped`."""
    ch, ck = T.setup()
    # Duplicated paired block via FakeChain.dup (events appear twice with same index)
    b_pair = ch.add(
        T.mint("dup_p", 100 * U, 200 * U, net=57),
        T.spend("dup_p", MINING_SVC, 200 * U, net=57),
    )
    ch.dup.add(b_pair)
    # Duplicated unpaired mining spend block via FakeChain.dup
    b_unpaired = ch.add(T.spend("dup_u", MINING_SVC, 50 * U, net=57))
    ch.dup.add(b_unpaired)
    ch.finalize()
    rep = ck.sync()
    assert ck.s["protocol_mining_skipped"] == 3  # 2 (paired) + 1 (unpaired)
    assert rep["protocol_mining_skipped"] == 3

    # Re-running sync() at head changes nothing
    rep_again = ck.sync()
    assert rep_again["blocks"] == 0 and rep_again["protocol_mining_skipped"] == 3

    # Direct redelivery of already-applied blocks into _apply_block does not increment
    s_copy = ck.state()
    for blk in (b_pair, b_unpaired):
        h, evs = ch.blocks[blk]
        ck._apply_block(s_copy, blk, h, list(evs))
    assert s_copy["protocol_mining_skipped"] == 3
    cp = ck.checkpoint()
    assert cp["ok"] and cp["protocol_mining_skipped"] == 3


def test_605_counter_legacy_state_without_key_defaults_to_zero():
    """(e) Existing gamma-clerk-r13h state dicts lacking `protocol_mining_skipped` load
    cleanly without STATE_VERSION bump, default to 0, and increment normally thereafter."""
    ch, ck = T.setup()
    ch.add(T.mint("p1", 100 * U, 200 * U, net=57))
    ch.finalize()
    ck.sync()

    # Simulate an existing persisted state file written before this key existed
    legacy = ck.state()
    assert legacy["state_version"] == GC.STATE_VERSION
    legacy.pop("protocol_mining_skipped")
    assert "protocol_mining_skipped" not in legacy

    ck2 = GC.GammaClerk(ch, [T.PUB, T.OLDPUB], enable_block=ch.enable, state=legacy)
    assert ck2.s["state_version"] == GC.STATE_VERSION
    assert ck2.s["protocol_mining_skipped"] == 0
    assert ck2.sync()["protocol_mining_skipped"] == 0
    cp0 = ck2.checkpoint()
    assert cp0["ok"] and cp0["protocol_mining_skipped"] == 0

    # Syncing a new mining pair increments from default 0 to 2
    ch.add(
        T.mint("H_new", 50 * U, 100 * U, net=57),
        T.spend("H_new", MINING_SVC, 100 * U, net=57),
    )
    ch.finalize()
    rep = ck2.sync()
    cp = ck2.checkpoint()
    assert ck2.s["protocol_mining_skipped"] == 2
    assert rep["protocol_mining_skipped"] == 2
    assert cp["ok"] and cp["protocol_mining_skipped"] == 2

    # Direct _apply_block on a state dict missing the key also defaults safely to 0
    raw_state = ck.state()
    raw_state.pop("protocol_mining_skipped", None)
    b_unp = ch.add(T.spend("H_raw", MINING_SVC, 25 * U, net=57))
    h_unp, evs_unp = ch.blocks[b_unp]
    ck2._apply_block(raw_state, b_unp, h_unp, list(evs_unp))
    assert raw_state["protocol_mining_skipped"] == 1
