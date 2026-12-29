"""ROA core CO-M1 CLASS fix (2026-12-29, practice-only): one rule, one helper.

Rule: ANY one-key stop that is active in memory but NOT confirmed in the main FenceStore — on ANY
route — refuses value acts store-wide, LIVE and AFTER a verifier restart, until the stop is actually
persisted to the main store (or cleared by name).

CO-M1 (5th Medium in the F-A -> RA-M1 -> RA2-M1 -> RA3-M1 -> CO-M1 class): a stop saved only to the
side stop journal (stop-lock busy branch) was rebuilt on reload into `state.fence` +
`state.uncommitted_stops` but never into `_unsaved_stop_routes`, so `_memory_denial` had nothing
store-wide to check and a sibling-route pay was allowed after a restart (real SIGINT repro,
`restart3.py`).

Fix under test (gate_rv.py):
- producer side: `_note_unsaved_stop(route_id, digest, *, track=True)` — the single recording point
  every producer uses (drain, journal merge, reload merge, failed main saves, `_submit_one_key`);
- reader side: `_has_any_unsaved_stop()` — `_unsaved_stop_routes` OR any route's `uncommitted_stops`
  holding a digest that is neither spent nor in `persisted_stops` (main-store durability witness);
  `_memory_denial` refuses store-wide on it.

Tests are parameterised over producer x phase (fresh / restart). On the unfixed tree 195fa4b every
`restart` phase FAILS (sibling pay allowed), the `journal_merge` fresh phase FAILS (F2), the SIGINT
scenario, the structural guard and the predicate unit test FAIL; the remaining `fresh` phases are
live regression guards (the live hold existed before) and `test_control_*` rows are no-wrong-refusal
controls that pass on both trees. TEST DATA only; no network/chain/keys.
"""

from __future__ import annotations

import dis
import json
import threading
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from test_core_r1s_fixes import _setup_open_r1_r2
from test_core_r1o_fixes import _mk_verifier
from test_core_freeze_closeout import _SUB_PRELUDE, _assert_real_signal_opcode, _run_sig_sub


_ROOT = Path(__file__).resolve().parents[1]
_GATE_SRC = (Path(G.__file__).read_text()).split("\n")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _stop(rid: str, route: str = "R1", ver: int = 2):
    return rec(ver, "revoke", scope(routes=(route,), acts=()), keys=(KEY_A,), route=route, rid=rid)


def _two_key_stop(rid: str, route: str = "R1", ver: int = 2):
    return rec(ver, "revoke", scope(routes=(route,), acts=()), keys=(KEY_A, KEY_B), route=route, rid=rid)


def _reopen(d: Path, pub, head, vp: Path, fp: Path):
    """Verifier restart: fresh store handles on the SAME files, fresh GateVerifier."""
    fs = G.FenceStore(fp)
    vs = G.VersionStore(vp)
    g = _mk_verifier(
        d, "e1", pub, head, enforcers=("e1",), known_routes=("R1", "R2"), versions=vs, fence_store=fs
    )
    return g, fs, vs


def _journal_digests(fp: Path) -> set[str]:
    h = G.FenceStore(fp, exclusive_owner=False)  # read-only probe: never takes the single-owner lock
    try:
        return {dig for (_r, dig, _bk) in h.load_stop_journal()}
    finally:
        h.close()


def _main_has(fp: Path, digest: str) -> bool:
    return digest in fp.read_text()


def _resubmit_r2(g, pub, head, ver: int, rid: str):
    """After a restart the verifier holds no two-key history; re-submit the R2 open record the way
    `restart3.py` does so R2 can be reconciled (an unrelated store operation)."""
    r2 = rec(ver, "open", scope(routes=("R2",)), route="R2", rid=rid)
    pub.publish(r2)
    head.rv["R2"] = ver
    out = g.submit(r2)
    assert out.applied, out
    rc = g.reconcile("R2")
    assert rc.applied, rc


def _has_unsaved(g):
    """`_has_any_unsaved_stop()`; on the unfixed tree the predicate does not exist (None)."""
    fn = getattr(g, "_has_any_unsaved_stop", None)
    return fn() if callable(fn) else None


# ---------------------------------------------------------------------------
# producers: each leaves one R1 stop active in memory but NOT in the main store
# ---------------------------------------------------------------------------


def _producer_busy_branch_held_lock(g, fs, fp):
    """W1: `_submit_one_key` stop-lock busy branch — lock-free `_pending_stops` + side journal only
    (the state the real SIGINT repro reaches through an orphaned `_stop_lock`)."""
    s = _stop("co-m1-held")
    assert g._stop_lock.acquire(timeout=1.0)
    try:
        out = g.submit(s)
    finally:
        g._stop_lock.release()
    return s, out


def _producer_two_key_busy_branch(g, fs, fp):
    """W2: `_two_key_revoke` stop-lock busy branch — two-key revoke kept as a plain stop, journal only."""
    s = _two_key_stop("co-m1-tk")
    assert g._stop_lock.acquire(timeout=1.0)
    try:
        out = g.submit(s)
    finally:
        g._stop_lock.release()
    return s, out


def _producer_save_local_busy(g, fs, fp):
    """W3: main `save_route` refuses with the typed local-busy exemption (no latch): stop in
    `fence` + `uncommitted_stops`, saved to the side journal only."""
    s = _stop("co-m1-lbusy")
    orig = fs.save_route

    def busy(*_a, **_k):
        raise G._StoreSaveLockLocalBusy("store lock local busy")

    fs.save_route = busy
    try:
        out = g.submit(s)
    finally:
        fs.save_route = orig
    return s, out


def _producer_drain_then_save_local_busy(g, fs, fp):
    """W5 -> W3: a lock-free pending stop drained into `fence` + `uncommitted_stops` whose main save
    then fails with the typed local-busy exemption (journal only)."""
    s = _stop("co-m1-drain")
    assert g._stop_lock.acquire(timeout=1.0)
    try:
        g._pending_stops[("R1", G.record_hash(s))] = G._Admitted(s, G.record_hash(s), True)
    finally:
        g._stop_lock.release()
    orig = fs.save_route

    def busy(*_a, **_k):
        raise G._StoreSaveLockLocalBusy("store lock local busy")

    fs.save_route = busy
    try:
        assert g._stop_lock.acquire(timeout=1.0)
        try:
            assert g._drain_pending_stops_under_stop_lock()
        finally:
            g._stop_lock.release()
        ok = g._flush_unsaved_stops()
    finally:
        fs.save_route = orig
    assert ok is None

    class _Out:
        applied = True
        persisted = False
        reason = "STOP NOT SAVED: drained stop; save_route local busy (test adapter)"

    return s, _Out()


def _producer_journal_merge(g, fs, fp):
    """W6 / F2: a verified side-journal entry that is new to memory merged by
    `_merge_journal_stops_under_stop_lock` (reconcile / submit / retire / two-key / complete_clear)."""
    s = _stop("co-m1-merge")
    assert fs.append_stop_journal(s, base_known=True)
    assert g._stop_lock.acquire(timeout=1.0)
    try:
        g._merge_journal_stops_under_stop_lock(g._read_verified_journal_stops("R1"))
    finally:
        g._stop_lock.release()

    class _Out:
        applied = True
        persisted = False
        reason = "STOP NOT SAVED: journal merge (test adapter)"

    return s, _Out()


_PRODUCERS = {
    "busy_branch_held_lock": _producer_busy_branch_held_lock,
    "two_key_busy_branch": _producer_two_key_busy_branch,
    "save_local_busy_typed": _producer_save_local_busy,
    "drain_then_save_local_busy": _producer_drain_then_save_local_busy,
    "journal_merge_under_stop_lock": _producer_journal_merge,
}

_PRODUCE = pytest.mark.parametrize("producer", sorted(_PRODUCERS))


# ---------------------------------------------------------------------------
# producer x fresh: the live hold (regression guard; `journal_merge` is a MUSTFAIL row F2)
# ---------------------------------------------------------------------------


@_PRODUCE
def test_fresh_unsaved_stop_freezes_sibling_pay_live(tmp_path, producer):
    g, pub, head, vp, fp, vs, fs, *_ = _setup_open_r1_r2(tmp_path)
    try:
        assert g.authorize("R2", "pay", amount=1).allow is True
        stop, out = _PRODUCERS[producer](g, fs, fp)
        h = G.record_hash(stop)
        assert out.applied is True and out.persisted is False, out
        assert "STOP NOT SAVED" in out.reason, out
        # precondition: active in memory (pending or fence), on disk ONLY in the side journal
        in_fence = h in g._routes["R1"].fence
        assert in_fence or any(k == ("R1", h) for k in g._pending_stops), "stop not active in memory"
        assert _main_has(fp, h) is False and h in _journal_digests(fp)
        assert g._fence_error is None, "typed local-busy must not latch"
        if in_fence:
            assert "R1" in g._unsaved_stop_routes and h in g._routes["R1"].uncommitted_stops
            assert _has_unsaved(g) is True
        pay = g.authorize("R2", "pay", amount=1)
        assert pay.allow is False, f"{producer}: sibling R2 pay allowed while R1 stop unsaved: {pay}"
        assert "frozen store-wide" in pay.reason, pay
        assert g.authorize("R2", "leave").allow is True, "exit acts stay open during the hold"
    finally:
        g.close()


# ---------------------------------------------------------------------------
# producer x restart: MUSTFAIL on 195fa4b — the hold survives the restart until main persistence
# ---------------------------------------------------------------------------


@_PRODUCE
def test_restart_unsaved_stop_keeps_store_wide_hold_until_persisted_to_main(tmp_path, producer):
    g, pub, head, vp, fp, vs, fs, *_ = _setup_open_r1_r2(tmp_path)
    assert g.authorize("R2", "pay", amount=1).allow is True
    stop, out = _PRODUCERS[producer](g, fs, fp)
    assert out.applied is True and out.persisted is False, out
    h = G.record_hash(stop)
    assert g.authorize("R2", "pay", amount=1).allow is False
    g.close()
    assert _main_has(fp, h) is False and h in _journal_digests(fp), "precondition: journal-only stop"

    # --- restart: the journal-only stop is rebuilt and MUST still hold store-wide -------------
    g2, fs2, vs2 = _reopen(tmp_path, pub, head, vp, fp)
    try:
        st1 = g2._routes["R1"]
        assert h in st1.fence, "journal stop must be rebuilt into the fence"
        assert h in st1.uncommitted_stops and h not in st1.persisted_stops
        assert "R1" in g2._unsaved_stop_routes, f"{producer}: journal-only stop not recorded as unsaved"
        assert _has_unsaved(g2) is True, f"{producer}: store-wide unsaved predicate false after restart"
        assert g2._fence_error is None, "restart must not latch (verified active journal stop)"

        # No store operation has persisted the stop yet: an unrelated R2 open + reconcile must NOT
        # open sibling pay. Flush disabled so the heal cannot happen as a side effect of reconcile.
        real_flush = g2._flush_unsaved_stops
        g2._flush_unsaved_stops = lambda: None
        try:
            _resubmit_r2(g2, pub, head, 2, "r2-v2")
            pay = g2.authorize("R2", "pay", amount=1)
            assert _main_has(fp, h) is False, "precondition: stop still journal-only"
            assert pay.allow is False, f"{producer}: CO-M1 — sibling R2 pay allowed after restart: {pay}"
            assert "frozen store-wide" in pay.reason and "unsaved" in pay.reason, pay
            assert g2.authorize("R2", "leave").allow is True, "exit acts stay open during the hold"
        finally:
            g2._flush_unsaved_stops = real_flush

        # --- heal: ONLY actual main-store persistence lifts the hold ---------------------------
        g2._flush_unsaved_stops()
        assert _main_has(fp, h) is True, "flush must persist the journal-only stop to the main store"
        assert h in st1.persisted_stops and h in st1.fence, "stop must stay in force"
        assert "R1" not in g2._unsaved_stop_routes and _has_unsaved(g2) is False
        assert g2.authorize("R2", "pay", amount=1).allow is True, "hold must lift once persisted to main"
    finally:
        g2.close()

    # --- reopen again: the stop is now a main-store stop — no unsaved hold, still in force ------
    g3, fs3, vs3 = _reopen(tmp_path, pub, head, vp, fp)
    try:
        st3 = g3._routes["R1"]
        assert h in st3.fence and h in st3.persisted_stops
        assert "R1" not in g3._unsaved_stop_routes and _has_unsaved(g3) is False
        _resubmit_r2(g3, pub, head, 3, "r2-v3")
        assert g3.authorize("R2", "pay", amount=1).allow is True
        assert g3.authorize("R1", "pay", amount=1).allow is False, "R1 stop stays in force"
    finally:
        g3.close()


# ---------------------------------------------------------------------------
# (a) restart3.py scenario: REAL SIGINT right after `_stop_lock.acquire()` returns
# ---------------------------------------------------------------------------


def test_restart3_sigint_orphaned_stop_lock_journal_only_stop_refuses_sibling_pay_after_restart():
    """Real SIGINT at the first opcode after `self._stop_lock.acquire(...)` returns True inside
    `_submit_one_key` orphans `_stop_lock`. A second R1 revoke is admitted lock-free and saved to
    the side journal only; sibling R2 pay is refused LIVE (pending). After closing and reopening
    both stores the stop exists only in fence + uncommitted (journal on disk, absent from main):
    sibling R2 pay MUST still be refused until the stop is persisted to main."""
    script = _SUB_PRELUDE + r"""
import dis
from test_core_r1o_fixes import _mk_verifier
G._STOP_LOCK_TIMEOUT_SECONDS = 0.01
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, pub, head, vp, fp, vs, fs, *_ = _setup_open_r1_r2(d)
src = Path(G.__file__).read_text().splitlines()
fn = G.GateVerifier._submit_one_key.__code__
ops = list(dis.get_instructions(fn))
# outermost call on the `if not self._stop_lock.acquire(...)` line (CALL_KW on 3.14, CALL after
# KW_NAMES on 3.12); the shot lands on the first real opcode AFTER it returned True.
calls = [i for i, o in enumerate(ops)
         if o.opname in ("CALL", "CALL_KW") and o.positions.lineno
         and "if not self._stop_lock.acquire(" in src[o.positions.lineno - 1]]
assert calls, "acquire call not found"
target = ops[calls[-1] + 1]
assert target.opname != "NOP", target
st = {"fired": False, "shot_op": "", "ki": False, "shot_line": 0}
def tr(frame, event, arg):
    if frame.f_code is not fn:
        return tr
    _want_opcodes(frame)
    if not st["fired"] and event == "opcode" and frame.f_lasti == target.offset:
        st["fired"] = True
        st["shot_op"] = _opname_at(frame)
        st["shot_line"] = frame.f_lineno
        os.kill(os.getpid(), signal.SIGINT)
    return tr
sys.settrace(tr)
try:
    g.submit(_stop("interrupted"))
except KeyboardInterrupt:
    st["ki"] = True
finally:
    sys.settrace(None)
assert st["fired"] and st["ki"], st
assert g._stop_lock.locked(), "expected _stop_lock to be orphaned"
second = _stop("second")
h = G.record_hash(second)
out = g.submit(second)
pay_live = g.authorize("R2", "pay", amount=1)
exit_live = g.authorize("R2", "leave")
latch = g._fence_error
g.close()
main_before = h in fp.read_text()
fs_ro = G.FenceStore(fp, exclusive_owner=False)
j_digests = {dig for (_r, dig, _bk) in fs_ro.load_stop_journal()}
fs_ro.close()

def reopen():
    fsh = G.FenceStore(fp); vsh = G.VersionStore(vp)
    return _mk_verifier(d, "e1", pub, head, enforcers=("e1",), known_routes=("R1", "R2"), versions=vsh, fence_store=fsh)

def has_unsaved(gx):
    fn = getattr(gx, "_has_any_unsaved_stop", None)
    return fn() if callable(fn) else None

def resubmit_r2(gx, ver, rid):
    r2 = rec(ver, "open", scope(routes=("R2",)), route="R2", rid=rid)
    pub.publish(r2)
    head.rv["R2"] = ver
    o = gx.submit(r2); assert o.applied, o
    rc = gx.reconcile("R2"); assert rc.applied, rc

g2 = reopen()
res = {"shot_op": st["shot_op"], "shot_line": st["shot_line"],
       "applied": out.applied, "persisted": out.persisted, "journal_saved": "side stop journal" in out.reason,
       "pay_live": pay_live.allow, "exit_live": exit_live.allow, "latch": latch,
       "main_before": main_before, "in_journal": h in j_digests,
       "reopen_unsaved_routes": sorted(g2._unsaved_stop_routes),
       "reopen_in_fence": h in g2._routes["R1"].fence,
       "reopen_uncommitted": h in g2._routes["R1"].uncommitted_stops,
       "reopen_persisted": h in g2._routes["R1"].persisted_stops,
       "reopen_has_unsaved": has_unsaved(g2),
       "reopen_latch": g2._fence_error}
real_flush = g2._flush_unsaved_stops
g2._flush_unsaved_stops = lambda: None
try:
    resubmit_r2(g2, 2, "r2-v2")
    p = g2.authorize("R2", "pay", amount=1)
    res["pay_after_restart"] = p.allow
    res["pay_after_restart_reason"] = p.reason
    res["main_after_restart_pay"] = h in fp.read_text()
finally:
    g2._flush_unsaved_stops = real_flush
g2._flush_unsaved_stops()
res["healed_main"] = h in fp.read_text()
res["healed_unsaved_routes"] = sorted(g2._unsaved_stop_routes)
res["pay_after_heal"] = g2.authorize("R2", "pay", amount=1).allow
g2.close()
g3 = reopen()
res["reopen2_unsaved_routes"] = sorted(g3._unsaved_stop_routes)
res["reopen2_in_fence"] = h in g3._routes["R1"].fence
res["reopen2_persisted"] = h in g3._routes["R1"].persisted_stops
resubmit_r2(g3, 3, "r2-v3")
res["pay_reopen2"] = g3.authorize("R2", "pay", amount=1).allow
g3.close()
print("RESULT " + json.dumps(res))
"""
    res = _run_sig_sub(script)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["applied"] is True and res["persisted"] is False and res["journal_saved"] is True, res
    assert res["pay_live"] is False and res["exit_live"] is True and res["latch"] is None, res
    assert res["main_before"] is False and res["in_journal"] is True, res
    # after restart: rebuilt, journal-only, and STILL a store-wide hold
    assert res["reopen_in_fence"] is True and res["reopen_uncommitted"] is True, res
    assert res["reopen_persisted"] is False and res["main_before"] is False, res
    assert res["reopen_unsaved_routes"] == ["R1"], f"CO-M1: journal-only stop not recorded as unsaved: {res}"
    assert res["reopen_has_unsaved"] is True, res
    assert res["reopen_latch"] is None, res
    assert res["main_after_restart_pay"] is False, res
    assert res["pay_after_restart"] is False, f"CO-M1: sibling R2 pay allowed after restart: {res}"
    assert "frozen store-wide" in res["pay_after_restart_reason"] and "unsaved" in res["pay_after_restart_reason"], res
    # heal only through real main persistence
    assert res["healed_main"] is True and res["healed_unsaved_routes"] == [] and res["pay_after_heal"] is True, res
    assert res["reopen2_unsaved_routes"] == [] and res["reopen2_in_fence"] is True and res["reopen2_persisted"] is True, res
    assert res["pay_reopen2"] is True, res


# ---------------------------------------------------------------------------
# (c) predicate unit test + structural guard: one helper, every producer
# ---------------------------------------------------------------------------


def test_has_any_unsaved_stop_predicate_unit(tmp_path):
    g, pub, head, vp, fp, vs, fs, *_ = _setup_open_r1_r2(tmp_path)
    try:
        assert hasattr(g, "_has_any_unsaved_stop"), "missing _has_any_unsaved_stop"
        assert hasattr(g, "_note_unsaved_stop"), "missing _note_unsaved_stop"
        assert g._has_any_unsaved_stop() is False
        s = _stop("pred")
        h = G.record_hash(s)
        st = g._routes["R1"]
        # uncommitted, NOT in the main-store witness -> unsaved (even without the route flag)
        assert g._stop_lock.acquire(timeout=1.0)
        try:
            g._note_unsaved_stop("R1", h)
        finally:
            g._stop_lock.release()
        assert "R1" in g._unsaved_stop_routes and h in st.uncommitted_stops
        assert g._has_any_unsaved_stop() is True
        assert g._stop_lock.acquire(timeout=1.0)
        try:
            g._unsaved_stop_routes.clear()  # a producer that forgot the helper
        finally:
            g._stop_lock.release()
        assert g._has_any_unsaved_stop() is True, "witness-based clause must catch an unflagged uncommitted stop"
        # confirmed in main -> not unsaved; spent -> not unsaved
        assert g._stop_lock.acquire(timeout=1.0)
        try:
            st.persisted_stops.add(h)
        finally:
            g._stop_lock.release()
        assert g._has_any_unsaved_stop() is False
        assert g._stop_lock.acquire(timeout=1.0)
        try:
            st.persisted_stops.discard(h)
            st.spent.add(h)
        finally:
            g._stop_lock.release()
        assert g._has_any_unsaved_stop() is False
        # track=False records the route flag only; a spent digest is never marked uncommitted
        h2 = G.record_hash(_stop("pred2"))
        h3 = G.record_hash(_stop("pred3"))
        assert g._stop_lock.acquire(timeout=1.0)
        try:
            g._note_unsaved_stop("R1", h2, track=False)
            assert "R1" in g._unsaved_stop_routes and h2 not in st.uncommitted_stops
            st.spent.add(h3)
            g._note_unsaved_stop("R1", h3)
            assert h3 not in st.uncommitted_stops, "spent digest must not be marked uncommitted"
        finally:
            g._stop_lock.release()
    finally:
        g.close()


def _enclosing_def(line_no: int) -> str:
    for i in range(line_no - 1, -1, -1):
        s = _GATE_SRC[i]
        if s.startswith("    def ") or s.startswith("def ") or s.startswith("class "):
            return s.strip().split("(")[0].replace("def ", "").replace("class ", "")
    return "<module>"


def test_structural_guard_one_helper_is_the_only_producer_writer():
    """Every `_unsaved_stop_routes.add` / `uncommitted_stops.add` in gate_rv.py lives in the one
    helper (sanctioned exceptions: reload marks bits that came FROM main, reconcile's head
    reflection for stops already in main, complete_clear's digest-less re-persist hint)."""
    src = Path(G.__file__).read_text().split("\n")
    flag_writers = sorted({_enclosing_def(i + 1) for i, l in enumerate(src) if "_unsaved_stop_routes.add(" in l})
    uncomm_writers = sorted({_enclosing_def(i + 1) for i, l in enumerate(src) if "uncommitted_stops.add(" in l})
    assert flag_writers == ["_complete_clear_locked_impl", "_note_unsaved_stop"], flag_writers
    assert uncomm_writers == ["_load_fence_store_guarded", "_note_unsaved_stop", "_reconcile_locked_impl"], uncomm_writers
    # every producer named in the matrix routes through the helper
    for fn_name in (
        "_drain_pending_stops_under_stop_lock", "_merge_journal_stops_under_stop_lock",
        "_load_fence_store_guarded", "_persist_stop_snapshot_outside_stop_lock", "_submit_one_key",
    ):
        body = [i for i, l in enumerate(src) if l.startswith(f"    def {fn_name}(")]
        assert body, fn_name
        start = body[0]
        end = next((j for j in range(start + 1, len(src)) if src[j].startswith("    def ")), len(src))
        assert any("_note_unsaved_stop(" in l for l in src[start:end]), f"{fn_name} bypasses _note_unsaved_stop"
    denial = [i for i, l in enumerate(src) if l.startswith("    def _memory_denial(")]
    start = denial[0]
    end = next(j for j in range(start + 1, len(src)) if src[j].startswith("    def "))
    assert any("_has_any_unsaved_stop()" in l for l in src[start:end]), "_memory_denial bypasses _has_any_unsaved_stop"


# ---------------------------------------------------------------------------
# controls (pass on both trees): already-main entries are distinguished; no wrong refusal
# ---------------------------------------------------------------------------


def test_control_main_persisted_uncommitted_stop_after_restart_is_not_unsaved(tmp_path):
    """Seat 1: distinguish already-main entries. A stop saved to main whose head commit failed stays
    `uncommitted_stops` (route-local head hold) but is NOT unsaved: after a restart the sibling
    route pays normally and the R1 stop stays in force."""
    g, pub, head, vp, fp, vs, fs, *_ = _setup_open_r1_r2(tmp_path)
    assert g.authorize("R2", "pay", amount=1).allow is True
    s = _stop("ctl-main")
    h = G.record_hash(s)
    head.fail_commit = True
    try:
        out = g.submit(s)
    finally:
        head.fail_commit = False
    assert out.applied is True and out.persisted is True, out
    assert h in g._routes["R1"].uncommitted_stops and h in g._routes["R1"].persisted_stops
    g.close()
    assert _main_has(fp, h) is True

    g2, fs2, vs2 = _reopen(tmp_path, pub, head, vp, fp)
    try:
        st = g2._routes["R1"]
        assert h in st.fence and h in st.persisted_stops and h in st.uncommitted_stops
        assert "R1" not in g2._unsaved_stop_routes
        assert _has_unsaved(g2) is not True, "main-persisted stop must not be flagged unsaved"
        _resubmit_r2(g2, pub, head, 2, "r2-v2")
        assert g2.authorize("R2", "pay", amount=1).allow is True, "wrong store-wide refusal for a main-persisted stop"
        assert g2.authorize("R1", "pay", amount=1).allow is False
    finally:
        g2.close()


def test_control_in_memory_verifier_has_no_unsaved_clause(tmp_path, monkeypatch):
    """Without a FenceStore nothing can be unsaved: the predicate is False even with an
    uncommitted stop, and sibling pay follows the documented pending/unsaved rules only."""
    from test_core_r1o_fixes import _R1oPublic, _verify
    from test_core_r1j_fixes import _CommitHead
    from test_core_r1_gate_rv import NOW

    pub = _R1oPublic(zero_routes=("R1", "R2"))
    head = _CommitHead(rv={"R1": 0, "R2": 0}, fh={"R1": [], "R2": []}, fresh=True)
    g = G.GateVerifier(
        pins=G.Pins(key_a=KEY_A, key_b=KEY_B), verify=_verify,
        versions=G.VersionStore.init(tmp_path / "mem.v"), fence_store=None, head=head,
        public_records=pub, clock=lambda: NOW, enforcer_set=("e1",), enforcer_id="e1",
        known_routes=("R1", "R2"),
    )
    assert g._fence_store is None
    try:
        for r, ver in (("R1", 1), ("R2", 1)):
            rec_open = rec(ver, "open", scope(routes=(r,)), route=r, rid=f"{r}-v1")
            pub.publish(rec_open)
            assert g.submit(rec_open).applied
            head.rv[r] = ver
        assert g.reconcile(None).applied
        assert g.authorize("R2", "pay", amount=1).allow is True
        out = g.submit(_stop("mem"))
        assert out.applied is True and out.persisted is True, out
        fn = getattr(g, "_has_any_unsaved_stop", None)
        if callable(fn):
            assert fn() is False
        assert g.authorize("R2", "pay", amount=1).allow is True, "in-memory R1 stop must not freeze R2"
    finally:
        g.close()
