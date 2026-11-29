"""R13d rules of the Gamma Clerk (an owner ruling).

Every test here must FAIL on the R13c Clerk and pass on the R13d Clerk.
Fake read-only chain, no network, no keys.  Time is in seconds.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _gamma_decider as D  # noqa: E402
import test_gamma_clerk as T  # noqa: E402
from roa.economy import gamma_clerk as GC  # noqa: E402
from roa.economy.gamma_clerk import GAMMA, ClerkError, GammaClerk, JobIntent  # noqa: E402

U = GAMMA
raises = T.raises
BIG = 10**18


def hours(n):
    return n * 3600


def closed(hk):
    return {"name": GC.EV_CLOSED, "fields": {"netuid": 57, "hotkey": hk}}


def recovered_job(written=30, signed=20, accepted=20 * U, co=()):
    """Refusal filed at 0; verdict signed at signed h, written at written h after a restart.
    The refusal-filing + 168 h cutoff is at hours(168)."""
    ch, ck = T.funded()
    ck.reserve(JobIntent("j1", "p1", 100 * U, 0, 500_000, "v1", tuple(co)), 0)
    ck.open_dispute("j1", accepted, now=0)
    ck.record_verdict("j1", 50, now=hours(written), supplier_stated=100, median_mark=80,
                      signed_at=hours(signed))
    return ch, ck


def quarantined_payer_with_credit():
    """p1 has 2000 credit; the live index lost a mint, so a later spend is over the index.
    Blocks: 10 mint, 11 spend (funded), 12 empty, 13 mint, 14 the over-index spend."""
    ch, ck = T.funded()
    ch.add()
    m = ch.add(T.mint("p1", 50 * U, 100 * U))
    ch.finalize(); ck.sync()
    ck.s["deposits"]["p1"] = {"g": 0, "a": 0}  # the live index lost the mint of block 13
    n = ch.add(T.spend("p1", T.PUB, 50 * U))
    ch.finalize(); ck.sync()
    assert "p1" in ck.s["frozen_hotkeys"] and ck.quarantine_journal()[0]["kind"] == GC.Q_OVER
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)
    return ch, ck, m, n


# ---------------------------------------------------- (1) rebuild is atomic
def test_r13d_rebuild_gap_before_the_quarantine_block_commits_nothing():
    ch, ck, m, n = quarantined_payer_with_credit()
    before = ck.state()
    ch.missing.add(m)  # the replay meets a gap before the quarantine block
    rb = ck.rebuild()
    assert rb["sync"]["stopped"] == f"gap:{m}" and not rb["committed"]
    assert ck.state() == before  # the whole old state, payer still frozen
    assert "p1" in ck.s["frozen_hotkeys"]
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)


def test_r13d_rebuild_reader_exception_inside_a_block_commits_nothing():
    ch, ck, m, n = quarantined_payer_with_credit()
    before = ck.state()
    torn = {"name": GC.EV_SPENT, "fields": {"netuid": 57}, "index": 1}
    ch.blocks[m] = (ch.blocks[m][0], ch.blocks[m][1] + [torn])  # the read breaks in the block
    raises(KeyError, ck.rebuild)
    assert ck.state() == before
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)


def test_r13d_rebuild_checkpoint_mismatch_commits_nothing():
    ch, ck, m, n = quarantined_payer_with_credit()
    before = ck.state()
    ch.override_balance["p1"] = 7  # the chain disagrees with the full replay
    rb = ck.rebuild()
    assert rb["sync"]["stopped"] is None and not rb["checkpoint"]["ok"] and not rb["committed"]
    assert ck.state() == before
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)


def test_r13d_rebuild_that_reconciles_keeps_every_quarantined_payer_frozen():
    ch, ck, m, n = quarantined_payer_with_credit()
    rb = ck.rebuild()
    assert rb["committed"] and rb["checkpoint"]["ok"]
    assert ck.s["deposits"]["p1"] == {"g": 50 * U, "a": 25 * U}  # the index itself is healed
    assert "p1" in ck.s["frozen_hotkeys"]  # the record is still QUARANTINED: still frozen
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)
    assert ck.balance("p1")["credit"] == 2000 * U


def test_r13d_q_close_freeze_survives_rebuild():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 500 * U, 1000 * U))
    ch.finalize(); ck.sync()
    # the live index is wrong (R13e: at the chain's own alpha per gamma, so the spend below
    # is credited with the clean replay's backing and rebuild() reconciles it)
    ck.s["deposits"]["p1"] = {"g": 1500 * U, "a": 750 * U}
    ch.add(T.spend("p1", T.PUB, 1000 * U))
    n = ch.add(closed("p1"))
    ch.finalize(); ck.sync()
    (q,) = [x for x in ck.quarantine_journal() if x["kind"] == GC.Q_CLOSE]
    assert q["event_id"] == f"h{n}:0" and "p1" in ck.s["frozen_hotkeys"]
    credit = ck.balance("p1")
    rb = ck.rebuild()  # the replay sees the close at zero
    assert rb["committed"] and rb["checkpoint"]["ok"]
    assert "p1" in ck.s["frozen_hotkeys"]  # replay = live: still frozen
    assert ck.quarantine_journal()[0]["state"] == "QUARANTINED"
    raises(ClerkError, ck.reserve, T.intent(v=U), 0)
    assert ck.balance("p1") == credit
    # the EV_CLOSED path itself (not only the re-freeze) keeps the freeze on a replay
    s = ck.state()
    s["applied"] = []; s["frozen_hotkeys"] = {}; s["deposits"]["p1"] = {"g": 0, "a": 0}
    h, evs = ch.blocks[n]
    ck._apply_block(s, n, h, list(evs))
    assert s["frozen_hotkeys"]["p1"].startswith("quarantined-close")


# ------------------------------------- (2) an owner ruling whole-job freeze
def test_r13d_held_job_freezes_whole_job_then_resumes_after_the_decision():
    # R13e: written at 10 h, so the co-result's hold closes (84 h) and its payout is
    # released before the missing notice forces the job's hold (96 h)
    ch, ck = recovered_job(written=10, signed=5, accepted=10 * U, co=(30 * U, 20 * U))
    c0 = ck.settle_co_result("j1", 0, hours(12), mark=80, mark_at=hours(12), policy_alpha=BIG)
    assert c0["state"] == "USED"  # settled BEFORE the hold
    ck.notify_verdict("j1", "payer", hours(40))
    p = ck.release_payout("j1", "co1", hours(84))  # its hold closed before the job's hold
    per = p["payout_per_tempo"]
    assert per > 0 and ck.payout_due("j1", "co1", 2)["due"] == 2 * per
    assert ck.notify_verdict("j1", "supplier", hours(96) + 1)["held_for_person"]
    before = ck.state()
    credit = ck.balance("p1")["credit"]
    # no co-result settles, no part is released, no new instalment is named
    assert "held" in str(raises(ClerkError, ck.settle_co_result, "j1", 1, hours(169)))
    raises(ClerkError, ck.settle_co_result, "j1", 1, hours(120), 90, hours(120), BIG)
    raises(ClerkError, ck.release_payout, "j1", "accepted", hours(500))
    assert ck.release_payout("j1", "co1", hours(500))["replay"]  # the record stands
    d = ck.payout_due("j1", "co1", 15)
    # R13e: the instalments due AT the hold: (96 h + 1 s - 84 h) // 72 min = 10
    assert d["due"] == 10 * per and d["held_for_person"]
    assert ck.state() == before and ck.balance("p1")["credit"] == credit
    # a person decides (a signed, verified record): the job resumes as ruled
    s = D.decide(ck, "j1", hours(200), "decision-1")
    assert s["outcome"] == "verdict" and ck.s["jobs"]["j1"]["held_c"] == 0
    assert ck.payout_due("j1", "co1", 15)["due"] == 15 * per
    # the co credit held for the lead's part is not orphaned: co 2 still settles on its clock
    after = ck.balance("p1")["credit"]
    c1 = ck.settle_co_result("j1", 1, hours(200))  # no mark by the cutoff: returned
    assert c1["state"] == "RETURNED" and ck.balance("p1")["credit"] == after + 20 * U
    assert all(c["state"] != "HELD" for c in ck.s["jobs"]["j1"]["co"])


# ------------------------------- (3) hold dated at the Clerk's transition time
def test_r13d_hold_time_is_the_transition_time_in_both_notice_orders():
    for late, early in (("payer", "supplier"), ("supplier", "payer")):
        ch, ck = recovered_job()
        ck.notify_verdict("j1", late, hours(110))  # the late one is RECEIVED first here
        ck.notify_verdict("j1", early, hours(40))
        j = ck.s["jobs"]["j1"]
        assert j["state"] == GC.HELD_FOR_PERSON and j["held_for_person"]["since"] == hours(110)
        D.arm(ck)
        before = ck.state()
        for t in (hours(40), hours(100), hours(110) - 1):
            assert "before the hold" in str(raises(ClerkError, ck.record_person_decision, "j1",
                                                   D.record(ck, "j1", t, "d-1"), t))
        assert ck.state() == before
        assert D.decide(ck, "j1", hours(110), "d-1")["outcome"] == "verdict"
    for first, second in (("payer", "supplier"), ("supplier", "payer")):
        ch, ck = recovered_job()
        ck.notify_verdict("j1", first, hours(40))
        ck.notify_verdict("j1", second, hours(110), now=hours(130))  # written later
        assert ck.s["jobs"]["j1"]["held_for_person"]["since"] == hours(130)
        D.arm(ck)
        raises(ClerkError, ck.record_person_decision, "j1", D.record(ck, "j1", hours(120), "d"),
               hours(120))
    ch, ck = recovered_job()
    raises(ClerkError, ck.notify_verdict, "j1", "payer", hours(50), now=hours(40))


# ------------------------------------------------ (4) persisted state version
def test_r13d_pre_quarantine_snapshot_is_refused_at_startup():
    ch, ck = T.funded()
    st = ck.state()
    assert st["state_version"] == GC.STATE_VERSION
    assert GammaClerk(ch, [], 0, state=st).balance("p1")["credit"] == 2000 * U
    old = dict(st); del old["state_version"]
    raises(ClerkError, GammaClerk, ch, [], 0, state=old)
    raises(ClerkError, GammaClerk, ch, [], 0, state=dict(st, state_version="gamma-clerk-r13"))
    noq = dict(st); del noq["quarantine"]
    raises(ClerkError, GammaClerk, ch, [], 0, state=noq)


# ---------------------------------- (5) release reconciles per-event backing
def test_r13d_release_refused_as_incident_when_credited_backing_differs():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 100 * U, 1000 * U))  # cheap mint
    ch.finalize(); ck.sync()
    ck.s["deposits"]["p1"] = {"g": 0, "a": 0}  # the live index lost it
    n1 = ch.add(T.spend("p1", T.PUB, 500 * U))  # over the live index: quarantined
    ch.add(T.mint("p1", 500 * U, 500 * U))  # dear mint, indexed
    ch.add(T.spend("p1", T.PUB, 500 * U))  # inside the live index: credited with 500 backing
    ch.finalize(); ck.sync()
    assert ck.balance("p1") == {"credit": 500 * U, "backing": 500 * U}
    before = ck.state()
    e = raises(GC.ClerkIncident, ck.release_quarantine, f"h{n1}:0")
    assert "incident" in str(e) and isinstance(e, ClerkError)
    assert ck.state() == before  # nothing released, nothing rewritten
    assert ck.quarantine_journal()[0]["state"] == "QUARANTINED"


def test_r13d_two_over_index_spends_of_one_payer_release_to_exact_replay_backing():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 600 * U, 1200 * U))
    ch.finalize(); ck.sync()
    ck.s["deposits"]["p1"] = {"g": 0, "a": 0}
    a = ch.add(T.spend("p1", T.PUB, 600 * U))
    b = ch.add(T.spend("p1", T.PUB, 600 * U))
    ch.finalize(); ck.sync()
    assert [q["kind"] for q in ck.quarantine_journal()] == [GC.Q_OVER, GC.Q_OVER]
    r1 = ck.release_quarantine(f"h{a}:0")
    assert r1["credit"] == 600 * U and r1["released_backing"] == 300 * U
    rb = ck.rebuild()
    assert rb["committed"] and "p1" in ck.s["frozen_hotkeys"]  # the second is still quarantined
    r2 = ck.release_quarantine(f"h{b}:0")
    assert r2["released_backing"] == 300 * U
    assert ck.balance("p1") == {"credit": 1200 * U, "backing": 600 * U}  # never above the burn
    assert ck.rebuild()["committed"] and ck.s["frozen_hotkeys"] == {}


# ---------------------------------------------- (6) missing second notice
def test_r13d_missing_second_notice_holds_once_the_window_cannot_fit():
    ch, ck = recovered_job()
    edge = hours(168) - hours(72)
    assert not ck.notify_verdict("j1", "payer", hours(40))["held_for_person"]
    assert not ck.hold_if_notice_late("j1", edge)["held_for_person"]  # still fits exactly
    assert ck.s["jobs"]["j1"]["state"] == "VERDICT"
    h = ck.hold_if_notice_late("j1", edge + 1)
    assert h["held_for_person"] and h["since"] == edge + 1
    j = ck.s["jobs"]["j1"]
    assert j["state"] == GC.HELD_FOR_PERSON and j["held_for_person"]["reason"] == "notice-pair-missing"
    assert ck.hold_if_notice_late("j1", hours(300))["replay"]
    n = ck.notify_verdict("j1", "supplier", hours(100))  # a later notice never clears the hold
    assert n["held_for_person"] and n["appeal_until"] is None
    assert ck.s["jobs"]["j1"]["state"] == GC.HELD_FOR_PERSON
    raises(ClerkError, ck.close_dispute, "j1", hours(400))
    raises(ClerkError, ck.file_appeal, "j1", "supplier", 100, hours(101), hours(110))
    ck2 = D.arm(GammaClerk(ch, [], 0, state=ck.state()))  # a restart: still held
    raises(ClerkError, ck2.record_person_decision, "j1", D.record(ck2, "j1", edge, "d"), edge)
    assert D.decide(ck2, "j1", hours(200), "d")["outcome"] == "verdict"
    # a first notice that already comes too late holds at once
    ch, ck = recovered_job()
    assert ck.notify_verdict("j1", "supplier", edge + 1)["held_for_person"]


# ---------------------------------------------------- (7) checkpoint and replay
def test_r13d_checkpoint_none_hash_is_a_gap():
    ch, ck = T.funded()
    n = ck.s["next_block"] - 1
    before = ck.state()
    del ch.blocks[n]
    cp = ck.checkpoint()
    assert cp == {"ok": False, "block": n, "bad": ["gap"]} and ck.state() == before


def test_r13d_genesis_change_freezes_and_refuses_release_and_rebuild():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 500 * U, 1000 * U))
    ch.finalize(); ck.sync()
    ck.s["deposits"]["p1"] = {"g": 0, "a": 0}
    n = ch.add(T.spend("p1", T.PUB, 500 * U))
    ch.finalize(); ck.sync()
    ch.genesis_hash = lambda: "another-genesis"
    ch.add(T.mint("p2", 50 * U, 100 * U), T.spend("p2", T.PUB, 10 * U))
    ch.finalize()
    r = ck.sync()
    assert r["stopped"] == "genesis-changed" and ck.frozen == "genesis-changed"
    assert ck.balance("p2")["credit"] == 0
    raises(ClerkError, ck.release_quarantine, f"h{n}:0")
    before = ck.state()
    assert not ck.rebuild()["committed"] and ck.state() == before


def test_r13d_over_index_replay_of_a_credited_spend_is_journaled():
    ch, ck = T.setup()
    ch.add(T.mint("p1", 500 * U, 1000 * U))
    n = ch.add(T.spend("p1", T.PUB, 500 * U))
    ch.finalize(); ck.sync()
    assert ck.balance("p1")["credit"] == 500 * U
    s = ck.state()
    s["applied"] = []; s["deposits"]["p1"] = {"g": 0, "a": 0}  # a later replay sees it over
    h, evs = ch.blocks[n]
    ck._apply_block(s, n, h, list(evs))
    assert f"h{n}:0" in s["quarantine"] and s["quarantine"][f"h{n}:0"]["kind"] == GC.Q_OVER
    assert "p1" in s["frozen_hotkeys"] and s["accounts"]["p1"]["c"] == 500 * U  # never twice


def test_r13d_record_verdict_replay_reports_the_hold():
    ch, ck = recovered_job()
    assert not ck.record_verdict("j1", 50, hours(31))["held_for_person"]
    ck.notify_verdict("j1", "payer", hours(40))
    ck.notify_verdict("j1", "supplier", hours(110))
    r = ck.record_verdict("j1", 50, hours(120))
    assert r["replay"] and r["held_for_person"] and r["appeal_until"] is None


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_r13d_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
