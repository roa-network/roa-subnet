"""Tests for roa.economy.gamma_clerk with a fake read-only chain (no network, no keys)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from roa.economy import gamma_clerk as GC  # noqa: E402
from roa.economy.gamma_clerk import GAMMA, ClerkError, GammaClerk, JobIntent  # noqa: E402

PUB, OLDPUB, OTHER = "roa_hk", "roa_old_hk", "other_svc"
U = GAMMA


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc as e:
        return e
    raise AssertionError(f"{exc.__name__} not raised")


class FakeChain:
    """Blocks 0..N; each block = (hash, events). Only blocks <= finalized are visible."""

    def __init__(self, enable=10):
        self.blocks = {n: (f"h{n}", []) for n in range(enable)}
        self.enable = enable
        self.top = enable - 1
        self.final = enable - 1
        self.counter = 3
        self.missing = set()
        self.dup = set()
        self.calls_write = 0
        self.override_balance = {}

    def add(self, *events, tag=""):
        self.top += 1
        evs = [dict(e, index=i) for i, e in enumerate(events)]
        self.blocks[self.top] = (f"h{self.top}{tag}", evs)
        return self.top

    def finalize(self, n=None):
        self.final = self.top if n is None else n

    def reorg_from(self, n, *events_per_block):
        assert n > self.final, "cannot reorg finalized blocks"
        for k in list(self.blocks):
            if k >= n:
                del self.blocks[k]
        self.top = n - 1
        for evs in events_per_block:
            self.add(*evs, tag="r")

    # reader API
    def genesis_hash(self):
        return "genesis"

    def finalized_number(self):
        return self.final

    def finalized_hash(self, n):
        if n > self.final or n not in self.blocks:
            return None
        return self.blocks[n][0]

    def _num(self, h):
        for n, (hh, _) in self.blocks.items():
            if hh == h:
                return n
        raise KeyError(h)

    def events(self, h):
        n = self._num(h)
        if n in self.missing:
            return None
        evs = self.blocks[n][1]
        return evs + evs if n in self.dup else list(evs)

    def subnet_counter(self, h, netuid):
        return self.counter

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
                    dep[f["origin"]] -= f["amount"]
                    dep[f["destination"]] = dep.get(f["destination"], 0) + f["amount"]
                elif e["name"] == GC.EV_SPENT:
                    dep[f["hotkey"]] -= f["amount"]
                    k = (f["service"], f["hotkey"])
                    spent[k] = spent.get(k, 0) + f["amount"]
                elif e["name"] == GC.EV_CLOSED:
                    dep.pop(f["hotkey"], None)
        return dep, spent

    def deposit_balance(self, h, netuid, hk):
        if hk in self.override_balance:
            return self.override_balance[hk]
        return self._replay(self._num(h))[0].get(hk, 0)

    def spent_total(self, h, netuid, svc, payer):
        return self._replay(self._num(h))[1].get((svc, payer), 0)


def mint(hk, alpha, gamma, net=57):
    return {"name": GC.EV_MINT, "fields": {"netuid": net, "hotkey": hk, "alpha": alpha, "gamma": gamma}}


def spend(hk, svc, amt, net=57):
    return {"name": GC.EV_SPENT, "fields": {"netuid": net, "hotkey": hk, "service": svc, "amount": amt}}


def move(a, b, amt):
    return {"name": GC.EV_MOVE, "fields": {"netuid": 57, "origin": a, "destination": b, "amount": amt}}


def setup(**kw):
    ch = FakeChain()
    ck = GammaClerk(ch, [PUB, OLDPUB], enable_block=ch.enable)
    return ch, ck


def funded(payer="p1", alpha=1000 * U, gamma=2000 * U, sp=2000 * U):
    ch, ck = setup()
    ch.add(mint(payer, alpha, gamma))
    ch.add(spend(payer, PUB, sp))
    ch.finalize()
    ck.sync()
    assert ck.checkpoint()["ok"]
    return ch, ck


def intent(jid="j1", payer="p1", v=100 * U, fee=0, cost=500_000):
    return JobIntent(jid, payer, v, fee, cost)


# ----------------------------------------------------------------- reader/index
def test_credit_from_finalized_spend_only():
    ch, ck = setup()
    ch.add(mint("p1", 1000 * U, 2000 * U))
    ch.add(spend("p1", PUB, 500 * U))
    ch.finalize(ch.top - 1)
    ck.sync()
    assert ck.balance("p1")["credit"] == 0
    ch.finalize()
    ck.sync()
    assert ck.balance("p1") == {"credit": 500 * U, "backing": 250 * U}
    assert ck.checkpoint()["ok"]


def test_double_events_and_double_sync_credit_once():
    ch, ck = setup()
    ch.add(mint("p1", 1000 * U, 2000 * U))
    n = ch.add(spend("p1", PUB, 500 * U))
    ch.dup.add(n)
    ch.finalize()
    ck.sync(); ck.sync()
    assert ck.balance("p1")["credit"] == 500 * U
    st = ck.state()
    ck2 = GammaClerk(ch, [], 0, state=st)  # restart from durable state
    ck2.sync()
    assert ck2.balance("p1")["credit"] == 500 * U


def test_reorg_before_finality_uses_final_branch():
    ch, ck = setup()
    ch.add(mint("p1", 1000 * U, 2000 * U))
    ch.finalize()
    b = ch.add(spend("p1", PUB, 900 * U))  # unfinalized
    ck.sync()
    assert ck.balance("p1")["credit"] == 0
    ch.reorg_from(b, [spend("p1", PUB, 100 * U)])
    ch.finalize()
    ck.sync()
    assert ck.balance("p1")["credit"] == 100 * U
    assert ck.checkpoint()["ok"]


def test_gap_stops_index_then_continues():
    ch, ck = setup()
    a = ch.add(mint("p1", 1000 * U, 2000 * U))
    ch.add(spend("p1", PUB, 100 * U))
    ch.finalize()
    ch.missing.add(a)
    r = ck.sync()
    assert r["stopped"] == f"gap:{a}" and ck.balance("p1")["credit"] == 0
    ch.missing.clear()
    ck.sync()
    assert ck.balance("p1")["credit"] == 100 * U


def test_removal_block_credits_that_block_then_freezes():
    ch, ck = setup()
    ch.add(mint("p1", 1000 * U, 2000 * U))
    ch.add(spend("p1", PUB, 100 * U), {"name": GC.EV_REMOVED, "fields": {"netuid": 57}})
    ch.add(spend("p1", PUB, 100 * U))
    ch.finalize()
    r = ck.sync()
    assert r["stopped"].startswith("frozen:network-removed")
    assert ck.balance("p1")["credit"] == 100 * U
    raises(ClerkError, ck.reserve, intent(v=10 * U), 0)
    assert ck.sync()["blocks"] == 0


def test_counter_change_freezes():
    ch, ck = funded()
    ch.counter += 1
    ch.add(); ch.finalize(); ck.sync()
    assert not ck.checkpoint()["ok"] and ck.frozen == "subnet-counter-changed"


def test_former_publisher_and_other_service():
    ch, ck = setup()
    ch.add(mint("p1", 1000 * U, 2000 * U))
    ch.add(spend("p1", OLDPUB, 200 * U), spend("p1", OTHER, 200 * U))
    ch.finalize(); ck.sync()
    assert ck.balance("p1") == {"credit": 200 * U, "backing": 100 * U}
    assert ck.checkpoint()["ok"]


def test_move_carries_backing_and_reconciles():
    ch, ck = setup()
    ch.add(mint("p1", 1000 * U, 2000 * U), move("p1", "p2", 1000 * U))
    ch.add(spend("p2", PUB, 1000 * U))
    ch.finalize(); ck.sync()
    assert ck.balance("p2") == {"credit": 1000 * U, "backing": 500 * U}
    assert ck.checkpoint()["ok"]


def test_mismatch_freezes_payer_and_rebuild_clears():
    ch, ck = funded()
    ch.override_balance["p1"] = 5
    assert not ck.checkpoint()["ok"]
    raises(ClerkError, ck.reserve, intent(), 0)
    ch.override_balance.clear()
    r = ck.rebuild()
    assert r["checkpoint"]["ok"]
    assert ck.balance("p1")["credit"] == 2000 * U  # not credited twice
    assert ck.reserve(intent(), 0)["state"] == "POSTED"


def test_clerk_has_no_send_surface():
    names = [n for n in dir(GammaClerk) if not n.startswith("_")]
    assert not any(w in n for n in names for w in ("send", "sign", "submit", "extrinsic", "key"))


# ----------------------------------------------------------------- ledger
def test_reserve_idempotent_and_changed_intent_rejected():
    ch, ck = funded()
    a = ck.reserve(intent(), 0)
    b = ck.reserve(intent(), 0)
    assert b["replay"] and a["ceiling"] == b["ceiling"]
    assert ck.balance("p1")["credit"] == 1900 * U
    raises(ClerkError, ck.reserve, intent(v=101 * U), 0)


def test_no_overbooking():
    ch, ck = funded(sp=150 * U)
    ck.reserve(intent("a", v=100 * U), 0)
    raises(ClerkError, ck.reserve, intent("b", v=100 * U), 0)
    assert ck.balance("p1")["credit"] == 50 * U


def test_burn_cap_worked_example():
    # 1000 alpha burned at USD 2 -> 2000 gamma; job V=2000 at alpha USD 0.80 would be 1800 uncapped
    ch, ck = funded()
    r = ck.reserve(intent(v=2000 * U), 0)
    assert r["ceiling"] == 800 * U
    s = ck.settle("j1", 2000 * U, policy_alpha=1800 * U)
    assert s["gross_alpha"] == 800 * U and s["supplier_alpha"] == 720 * U
    assert s["treasury_alpha"] == 80 * U
    assert ck.settle("j1", 2000 * U, 1800 * U)["replay"]  # one settlement only


def test_unproven_credit_not_used():
    ch, ck = setup()
    ch.add(mint("p1", 0, 100 * U))  # no alpha backing
    ch.add(spend("p1", PUB, 100 * U))
    ch.finalize(); ck.sync()
    raises(ClerkError, ck.reserve, intent(v=50 * U), 0)
    assert ck.balance("p1")["credit"] == 100 * U  # nothing taken


def test_sum_of_backing_never_exceeds_burn():
    ch, ck = setup()
    ch.add(mint("p1", 7, 3 * U))
    ch.add(spend("p1", PUB, 3 * U))
    ch.finalize(); ck.sync()
    total = 0
    for i in range(3):
        try:
            ck.reserve(intent(f"j{i}", v=U, cost=0), 0)
            total += ck.s["jobs"][f"j{i}"]["backing"]
        except ClerkError:
            pass
    assert total <= 7


def test_partial_settle_refunds_rest_with_backing():
    ch, ck = funded()
    ck.reserve(intent(v=100 * U), 0)
    s = ck.settle("j1", 40 * U, policy_alpha=10**18)
    assert s["cap"] == 16 * U and s["refund_credit"] == 60 * U
    assert ck.balance("p1") == {"credit": 1960 * U, "backing": 980 * U}


def test_judge_fee_used_up_adds_nothing_to_I():
    ch, ck = funded()
    ck.reserve(intent(v=100 * U, fee=1 * U), 0)
    s = ck.settle("j1", 100 * U, 0)
    assert s["fee_used"] == U and s["fee_adds_to_I"] == 0
    assert ck.balance("p1")["credit"] == 1899 * U


# ----------------------------------------------------------------- sub-caps
def test_payer_day_cap_queues_never_rejects():
    ch, ck = funded()
    for i in range(5):
        r = ck.reserve(intent(f"j{i}", v=10 * U, cost=600_000), 0)
    states = [ck.s["jobs"][f"j{i}"]["state"] for i in range(5)]
    assert states == ["POSTED"] * 3 + ["QUEUED"] * 2
    assert ck.balance("p1")["credit"] == 1950 * U  # queued credit still reserved
    assert ck.run_queue(1) == ["j3", "j4"]


def test_day_cap_and_month_one_cap():
    ch, ck = setup()
    payers = [f"p{i}" for i in range(40)]
    for p in payers:
        ch.add(mint(p, 1000 * U, 2000 * U))
        ch.add(spend(p, PUB, 1000 * U))
    ch.finalize(); ck.sync()
    for i in range(4):
        ck.reserve(intent(f"d{i}", payer=payers[i], v=U, cost=2_000_000), 0)
    assert [ck.s["jobs"][f"d{i}"]["state"] for i in range(4)] == ["POSTED", "POSTED", "QUEUED", "QUEUED"]
    for day in range(1, 30):
        ck.run_queue(day)
        for k in range(2):
            ck.reserve(intent(f"x{day}-{k}", payer=payers[(day + k) % 40], v=U, cost=2_000_000), day)
            ck.run_queue(day)
    assert ck.s["judge_month_one"] <= 60 * GC.MICRO_USD
    assert ck.s["queue"]
    after = ck.run_queue(30)  # month one over: only day cap applies
    assert after


# ----------------------------------------------------------------- disputes
# R13: the outcome-by-name call of 23 November (resolve_dispute) is gone.  A refusal ends
# by a verdict (record_verdict, then close_dispute after the 72 h appeal window, or an
# appeal) or by the 24 h timeout (timeout_dispute).  Times are whole seconds.
H = 3600
CLOSE = H + 72 * H + 1  # verdict at 1 h; the appeal window has passed


def test_dispute_customer_win_releases_lock():
    ch, ck = funded()
    ck.reserve(intent(v=100 * U), 0)
    d = ck.open_dispute("j1", accepted=30 * U)
    assert d["lock"] == 5 * U and not d["from_refund"]
    ck.record_verdict("j1", 25, now=H)  # 30 is nearer to 25 than the Supplier's 100
    s = ck.close_dispute("j1", now=CLOSE)
    assert s["loser"] == "supplier"
    assert s["paid_value"] == 30 * U and s["lock_cancelled"] == 0
    assert ck.balance("p1")["credit"] == 1970 * U


def test_dispute_min_fee_and_supplier_win_cancels_lock():
    ch, ck = funded()
    ck.reserve(intent(v=10 * U), 0)
    assert ck.open_dispute("j1", 0)["lock"] == U
    ck.record_verdict("j1", 100, now=H)
    s = ck.close_dispute("j1", now=CLOSE)
    assert s["loser"] == "payer"
    assert s["paid_value"] == 10 * U and s["lock_cancelled"] == U
    assert ck.balance("p1")["credit"] == 1989 * U


def test_dispute_tie_and_no_verdict():
    # tie: payer 20, Supplier 80, panel 50: equal distance, neither side pays; the used
    # part is the larger of the accepted part and the panel's share (R13: 50, not 20)
    ch, ck = funded()
    ck.reserve(intent(v=100 * U), 0)
    ck.open_dispute("j1", 20 * U)
    ck.record_verdict("j1", 50, now=H, supplier_stated=80)
    s = ck.close_dispute("j1", now=CLOSE)
    assert s["loser"] == "none" and s["lock_cancelled"] == 0 and s["supplier_withheld"] == 0
    assert s["paid_value"] == 50 * U and ck.balance("p1")["credit"] == 1950 * U
    # no verdict within 24 h: the accepted part settles, the rest returns, the lock is released
    ch, ck = funded()
    ck.reserve(intent(v=100 * U), 0)
    ck.open_dispute("j1", 20 * U)
    s = ck.timeout_dispute("j1", now=24 * H + 1)
    assert s["lock_cancelled"] == 0 and s["paid_value"] == 20 * U
    assert ck.balance("p1")["credit"] == 1980 * U


def test_dispute_lock_from_refund_when_no_spare_credit():
    ch, ck = funded(sp=100 * U)
    ck.reserve(intent(v=100 * U), 0)
    d = ck.open_dispute("j1", 0)
    assert d["from_refund"]
    ck.record_verdict("j1", 100, now=H)
    s = ck.close_dispute("j1", now=CLOSE)  # loses in full: nothing returns to cancel it from
    assert ck.balance("p1")["credit"] == 0  # never a negative balance
    assert s["open_fee"] == 5 * U and ck.open_fee("p1") == 5 * U  # R13: an open fee (CN-TX4)
    ch, ck = funded(sp=100 * U)
    ck.reserve(intent(v=100 * U), 0)
    ck.open_dispute("j1", 0)
    ck.record_verdict("j1", 0, now=H)
    s = ck.close_dispute("j1", now=CLOSE)
    assert s["refund_credit"] == 100 * U and s["lock_cancelled"] == 0


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for n, f in tests:
        try:
            f(); print("PASS", n)
        except Exception as e:  # noqa: BLE001
            fails += 1; print("FAIL", n, type(e).__name__, e)
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
