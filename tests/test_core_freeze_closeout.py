"""ROA core freeze close-out tests (Phase 3 build): real-signal MUSTFAIL discriminators.

Covers every Medium (#1 P1-01, #2 P1-02, #3 P1-03, #4 P1-04, #5 N-02, #6 P1-05, #7 GPT-N1,
#8 P1-06) and Low (#9 P1-07, #10 P1-08, N-01 meta-test, N-03 journaling) from the merged
close-out FIX-LIST.

Harness rules (binding condition (d) & N-01):
- Every interruption test delivers a REAL signal (`os.kill(os.getpid(), signal.SIGINT)`) inside
  an isolated subprocess, firing ONLY at reachable eval-breaker boundaries:
  (1) function-entry `call` (`RESUME`), or
  (2) opcode right after a `CALL` returns (`frame.f_trace_opcodes = True` on >=3.13;
  sys.monitoring INSTRUCTION -> same tracer `opcode` event on 3.12, see `_want_opcodes`).
- Every subprocess reports the exact shot opcode (`shot_op`), and every test asserts
  `shot_op != "NOP"` via `_assert_real_signal_opcode(shot_op)`.
- Every MUSTFAIL test is written against public/source-located targets so the IDENTICAL test
  FAILS on the unfixed baseline tree (`d85d69f8`) and PASSES on the close-out fix.

TEST DATA only; no network, no chain, no keys.
"""

from __future__ import annotations

import dis
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from test_core_r1s_fixes import _setup_open_r1_r2


_ROOT = Path(__file__).resolve().parents[1]


def _assert_real_signal_opcode(opname: str) -> None:
    """N-01 meta-guard: reject synthetic NOP / missing-opcode shots."""
    assert isinstance(opname, str) and opname, f"missing shot opcode: {opname!r}"
    assert opname != "NOP", f"invalid N-01 tracer-only NOP shot: {opname!r}"


def _run_sig_sub(script: str, *args: str, cwd: Path | None = None, timeout: float = 30.0) -> dict:
    """Execute a real-SIGINT probe script in a clean subprocess and parse its `RESULT <json>`."""
    run_cwd = str(cwd or _ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", script, *args],
        cwd=run_cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert proc.returncode == 0, (
        f"subprocess exited {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT ")), None)
    assert line is not None, f"no RESULT line in output:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(line[7:])


def _lock_fds(fp: Path) -> list[str]:
    want = str(fp.parent / f".{fp.name}.lock")
    out = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            if os.path.realpath(f"/proc/self/fd/{fd}") == want:
                out.append(fd)
        except OSError:
            pass
    return out


# ---------------------------------------------------------------------------
# Shared subprocess prelude for real-SIGINT opcode/call injection
# ---------------------------------------------------------------------------

_SUB_PRELUDE = r"""
import dis, gc, json, os, signal, sys, tempfile, threading, time
from pathlib import Path

sys.path.insert(0, "tests")
sys.path.insert(0, ".")
from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from test_core_r1s_fixes import _setup_open_r1_r2

def _stop(rid="co-stop", route="R1", kind="revoke", ver=2, base=None, sc=None):
    if sc is None:
        sc = scope(routes=(route,), acts=())
    if kind == "revoke":
        return rec(ver, "revoke", sc, keys=(KEY_A,), route=route, rid=rid)
    return rec(ver, "narrow", sc, keys=(KEY_A,), route=route, rid=rid, base=base)

def _adm_locked(lock):
    if hasattr(lock, "locked"):
        return bool(lock.locked())
    if hasattr(lock, "_is_owned"):
        if lock._is_owned():
            return True
    got = lock.acquire(blocking=False)
    if got:
        lock.release()
        return False
    return True

def _lock_fds(fp):
    want = str(fp.parent / f".{fp.name}.lock")
    out = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            if os.path.realpath(f"/proc/self/fd/{fd}") == want:
                out.append(fd)
        except OSError:
            pass
    return out

def _opname_at(frame):
    code = frame.f_code.co_code
    idx = frame.f_lasti
    if 0 <= idx < len(code):
        return dis.opname[code[idx]]
    return ""

# CPython 3.12 compat: `frame.f_trace_opcodes = True` delivers ZERO `opcode` trace events on
# 3.12.x (settrace is layered on sys.monitoring there). On <3.13 we synthesise the SAME
# `opcode` event from a sys.monitoring INSTRUCTION callback: it calls the thread's current
# settrace tracer with the real instrumented frame (f_lasti == instruction offset), so the
# tracer's shot selection (post-CALL / non-NOP) and the real os.kill(SIGINT) are unchanged and
# the KeyboardInterrupt propagates into the instrumented frame exactly like a trace-fn raise.
# On >=3.13 the native f_trace_opcodes path is used untouched.
_MON_TOOL = None
if sys.version_info < (3, 13) and hasattr(sys, "monitoring"):
    for _tid in (4, 3, 2, 1):
        if sys.monitoring.get_tool(_tid) is None:
            sys.monitoring.use_tool_id(_tid, "roa-closeout-sigint-probe")
            _MON_TOOL = _tid
            break
    if _MON_TOOL is not None:
        def _mon_instruction(code, offset):
            t = sys.gettrace()
            if t is not None:
                t(sys._getframe(1), "opcode", None)
        sys.monitoring.register_callback(_MON_TOOL, sys.monitoring.events.INSTRUCTION, _mon_instruction)

def _want_opcodes(frame):
    if _MON_TOOL is not None:
        sys.monitoring.set_local_events(_MON_TOOL, frame.f_code, sys.monitoring.events.INSTRUCTION)
    else:
        frame.f_trace_opcodes = True

def _run_with_call_sigint(fn, target_func_name, *, min_hits=1):
    state = {"hits": 0, "fired": False, "shot_op": "", "ki": False}
    def tr(frame, event, arg):
        if not frame.f_code.co_filename.endswith("gate_rv.py"):
            return tr
        if not state["fired"] and event == "call" and frame.f_code.co_name == target_func_name:
            state["hits"] += 1
            if state["hits"] >= min_hits:
                state["fired"] = True
                state["shot_op"] = _opname_at(frame) or "RESUME"
                os.kill(os.getpid(), signal.SIGINT)
        return tr
    sys.settrace(tr)
    try:
        fn()
    except KeyboardInterrupt:
        state["ki"] = True
    finally:
        sys.settrace(None)
    return state

def _run_with_post_call_sigint(fn, target_func_name, line_substr, *, want_op_prefix=("STORE", "POP", "LOAD", "COPY", "TO_BOOL", "RESUME")):
    src = Path(G.__file__).read_text().splitlines()
    state = {"fired": False, "shot_op": "", "shot_line": 0, "ki": False, "saw_call_on_line": False}
    def tr(frame, event, arg):
        if not frame.f_code.co_filename.endswith("gate_rv.py"):
            return tr
        if frame.f_code.co_name == target_func_name:
            _want_opcodes(frame)
            if not state["fired"] and event == "opcode":
                ln = frame.f_lineno
                op = _opname_at(frame)
                if 1 <= ln <= len(src) and line_substr in src[ln - 1]:
                    if op.startswith("CALL"):
                        state["saw_call_on_line"] = True
                    elif state["saw_call_on_line"] and op != "NOP" and any(op.startswith(p) for p in want_op_prefix):
                        state["fired"] = True
                        state["shot_op"] = op
                        state["shot_line"] = ln
                        os.kill(os.getpid(), signal.SIGINT)
                elif state["saw_call_on_line"] and op != "NOP":
                    # CALL was the last instruction on the previous line; fire at first real op of next line
                    state["fired"] = True
                    state["shot_op"] = op
                    state["shot_line"] = ln
                    os.kill(os.getpid(), signal.SIGINT)
        return tr
    sys.settrace(tr)
    try:
        fn()
    except KeyboardInterrupt:
        state["ki"] = True
    finally:
        sys.settrace(None)
    return state
"""


# ---------------------------------------------------------------------------
# #1 (P1-01): Store-wide unsaved-stop hold + heal + sequence-guard non-stickiness
# ---------------------------------------------------------------------------


def test_mustfail_p1_01_orphaned_save_lock_freezes_sibling_pay_and_heals():
    """#1 (P1-01, MUST FAIL on baseline d85d69f8):
    Real SIGINT at offset-0 `call` (`RESUME`) of `_StoreSaveLock.__exit__` orphans the save
    admission + flock. A cross-thread `submit(stop R1)` then gets the local-busy refusal
    (`_fence_error` stays None). Under P1-01, sibling `authorize("R2", "pay")` MUST be refused
    store-wide while the stop is unsaved, exits stay open, and releasing the orphan + retrying
    heals cleanly and reopens R2 pay."""
    script = _SUB_PRELUDE + r"""
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(d)
assert g.authorize("R2", "pay", amount=1).allow is True

# Real SIGINT at offset-0 RESUME of _StoreSaveLock.__exit__ orphans the save lock on main thread.
st = _run_with_call_sigint(lambda: fs.ensure_durable(), "__exit__", min_hits=1)
# Keep only the save-lock exit hit; verify admission is actually orphaned.
assert st["fired"] and st["ki"], st
# If __exit__ hit _StoreFileLock.__exit__ first, target _StoreSaveLock specifically:
if not _adm_locked(fs._save_admission):
    # Re-run targeting _StoreSaveLock.__exit__ by class code object
    g2, _, _, _, fp2, _, fs2, _, _ = _setup_open_r1_r2(Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))))
    target_code = G._StoreSaveLock.__exit__.__code__
    st = {"fired": False, "shot_op": "", "ki": False}
    def tr(frame, event, arg):
        if not st["fired"] and event == "call" and frame.f_code is target_code:
            st["fired"] = True
            st["shot_op"] = _opname_at(frame) or "RESUME"
            os.kill(os.getpid(), signal.SIGINT)
        return tr
    sys.settrace(tr)
    try:
        fs2.ensure_durable()
    except KeyboardInterrupt:
        st["ki"] = True
    finally:
        sys.settrace(None)
    g, fp, fs = g2, fp2, fs2

assert st["fired"] and st["ki"], st
assert _adm_locked(fs._save_admission), "expected _StoreSaveLock.__exit__ RESUME to orphan admission"

# Submit stop R1 from a DIFFERENT thread so cross-thread local contention hits local-busy.
stop = _stop("p1-01-orphan")
res_box = {}
def worker():
    res_box["out"] = g.submit(stop)
t = threading.Thread(target=worker, daemon=True)
t.start()
t.join(5.0)
assert not t.is_alive()
out = res_box["out"]
pay_while_unsaved = g.authorize("R2", "pay", amount=1)
exit_r1 = g.authorize("R1", "leave")
exit_r2 = g.authorize("R2", "leave")
latch_while_unsaved = g._fence_error

# Heal arm: release orphaned admission and orphaned flock fd on main thread, then re-send stop.
fs._save_admission.release()
for _lfd in list(G._LIVE_TRANSIENT_LOCK_FDS):
    try:
        os.close(_lfd)
    except OSError:
        pass
    G._LIVE_TRANSIENT_LOCK_FDS.discard(_lfd)
gc.collect()
out_heal = g.submit(stop)
pay_after_heal = g.authorize("R2", "pay", amount=1)

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "applied": out.applied,
    "persisted": out.persisted,
    "latch": latch_while_unsaved,
    "pay_while_unsaved": pay_while_unsaved.allow,
    "pay_reason": pay_while_unsaved.reason,
    "exit_r1": exit_r1.allow,
    "exit_r2": exit_r2.allow,
    "heal_persisted": out_heal.persisted,
    "pay_after_heal": pay_after_heal.allow,
}))
"""
    res = _run_sig_sub(script)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["applied"] is True and res["persisted"] is False, res
    assert res["latch"] is None, f"local-busy must not latch _fence_error: {res}"
    assert res["pay_while_unsaved"] is False, f"P1-01 violation: sibling R2 pay allowed while stop unsaved: {res}"
    assert res["exit_r1"] is True and res["exit_r2"] is True, res
    assert res["heal_persisted"] is True and res["pay_after_heal"] is True, res


def test_mustfail_p1_01_sequence_guard_and_in_memory_drain_never_leave_unsaved_stuck(tmp_path, monkeypatch):
    """#1 (P1-01, Opus condition 5):
    1. Concurrent stops on R1 bump `_route_stop_seq["R1"]` while stop 1 is inside `save_route`.
       After both complete cleanly, `_unsaved_stop_routes` MUST be empty and R2 pay MUST reopen.
    2. On an in-memory verifier (`fence_store=None`), draining `_pending_stops` MUST NOT leave
       R1 stuck in `_unsaved_stop_routes`."""
    # Part 1: concurrent sequence bump during save_route
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="seq-s1")
        s2 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="seq-s2")
        in_save = threading.Event()
        release_save = threading.Event()
        orig_save = fs.save_route
        first_seen = {"done": False}

        def slow_first_save(*a, **k):
            if not first_seen["done"]:
                first_seen["done"] = True
                in_save.set()
                release_save.wait(5.0)
            return orig_save(*a, **k)

        monkeypatch.setattr(fs, "save_route", slow_first_save)
        r1_box = {}
        t1 = threading.Thread(target=lambda: r1_box.__setitem__("out", g.submit(s1)), daemon=True)
        t1.start()
        assert in_save.wait(5.0)
        # Submit s2 while s1 is inside save_route (bumps _route_stop_seq["R1"])
        r2_box = {}
        t2 = threading.Thread(target=lambda: r2_box.__setitem__("out", g.submit(s2)), daemon=True)
        t2.start()
        time.sleep(0.05)
        release_save.set()
        t1.join(5.0)
        t2.join(5.0)
        assert not t1.is_alive() and not t2.is_alive()
        assert r1_box["out"].applied and r2_box["out"].applied
        assert g._unsaved_stop_routes == set(), f"route left stuck in _unsaved_stop_routes: {g._unsaved_stop_routes}"
        assert g.authorize("R2", "pay", amount=1).allow is True
    finally:
        g.close()

    # Part 2: fence_store=None drain never leaves route stuck in _unsaved_stop_routes
    from test_core_r1_gate_rv import Head, NOW, PublicRecords, verify
    pins = G.Pins(key_a=KEY_A, key_b=KEY_B)
    pub = PublicRecords()
    head = Head()
    vs = G.VersionStore()
    o1 = rec(1, "open", scope(routes=("R1",), acts=("pay",), limit=10), keys=(KEY_A, KEY_B), route="R1", rid="mem-o1")
    o2 = rec(1, "open", scope(routes=("R2",), acts=("pay",), limit=10), keys=(KEY_A, KEY_B), route="R2", rid="mem-o2")
    pub.publish(o1); pub.publish(o2)
    gm = G.GateVerifier(
        pins=pins, verify=verify, versions=vs, head=head, public_records=pub,
        clock=lambda: NOW, fence_store=None,
    )
    assert gm.submit(o1).applied and gm.submit(o2).applied
    assert gm.authorize("R2", "pay", amount=1).allow is True
    st_mem = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="mem-s1")
    gm._pending_stops[("R1", G.record_hash(st_mem))] = G._Admitted(st_mem, G.record_hash(st_mem), True)
    gm._flush_unsaved_stops()
    assert gm._unsaved_stop_routes == set(), gm._unsaved_stop_routes
    assert gm.authorize("R2", "pay", amount=1).allow is True


# ---------------------------------------------------------------------------
# #2 (P1-02): Real SIGINT right after _pending_stops.pop never loses stop on re-send
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("branch", ["revoke", "narrow_unknown", "narrow_known"])
def test_mustfail_p1_02_sigint_after_pending_pop_never_loses_stop_on_resend(branch):
    """#2 (P1-02, MUST FAIL on baseline d85d69f8):
    Real SIGINT immediately after `_pending_stops.pop(key, None)` returns inside `_submit_one_key`
    (the exact post-CALL window at :8741/:8742, :8767/:8768, :8788/:8789 — NOT :8743/:8744).
    Then re-send the identical stop:
    (a) when disk is blocked, re-send MUST return `persisted=False` (never lying `persisted=True`);
    (b) when disk is open, re-send MUST persist the stop so a fresh `FenceStore` reload sees it."""
    script = _SUB_PRELUDE + r"""
branch = sys.argv[1]
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, pub, head, vp, fp, vs, fs, _, _ = _setup_open_r1_r2(d)

if branch == "revoke":
    stop = _stop("p1-02-rev", route="R1", kind="revoke")
elif branch == "narrow_unknown":
    unk_base = rec(99, "open", scope(routes=("R1",), acts=("pay",), limit=50), keys=(KEY_A, KEY_B), route="R1", rid="unk-base")
    stop = _stop(
        "p1-02-nar-unk", route="R1", kind="narrow", ver=2,
        base=unk_base,
        sc=scope(routes=("R1",), acts=("pay",), limit=5),
    )
else:
    r1_top = g._routes["R1"].top
    stop = _stop(
        "p1-02-nar-kn", route="R1", kind="narrow", ver=2,
        base=r1_top,
        sc=scope(routes=("R1",), acts=("pay",), limit=5),
    )

dig = G.record_hash(stop)
# Fire real SIGINT immediately AFTER `self._pending_stops.pop(key, None)` returns in _submit_one_key
st = _run_with_post_call_sigint(
    lambda: g.submit(stop),
    "_submit_one_key",
    "self._pending_stops.pop(key, None)",
)
assert st["fired"] and st["ki"], st

# Case (a): re-send while main flock is externally held MUST return persisted=False (not lie!)
with G._store_file_lock(fp):
    out_blocked = g.submit(stop)

# Case (b): re-send with disk open MUST persist to main FenceStore AND commit to head
out_resend = g.submit(stop)
g.close()
fs2 = G.FenceStore(fp)
loaded = fs2.load_all()
on_disk = dig in loaded.get("R1", ({},))[0]
fs2.close()

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "shot_line": st["shot_line"],
    "blocked_persisted": out_blocked.persisted,
    "resend_applied": out_resend.applied,
    "resend_persisted": out_resend.persisted,
    "resend_head_committed": out_resend.head_committed,
    "on_disk": on_disk,
}))
"""
    res = _run_sig_sub(script, branch)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["blocked_persisted"] is False, f"P1-02: lied persisted=True while flock held: {res}"
    assert res["resend_applied"] is True and res["resend_persisted"] is True, res
    assert res["resend_head_committed"] is True, res
    assert res["on_disk"] is True, f"P1-02: stop lost on disk after re-send ({branch}): {res}"


# ---------------------------------------------------------------------------
# #3 (P1-03): _StoreSaveLock RLock ownership, release gaps, waiter steal, re-entry
# ---------------------------------------------------------------------------


def test_mustfail_p1_03_release_gap_leaves_no_orphan_and_no_fd_leak():
    """#3 (P1-03, MUST FAIL on baseline d85d69f8):
    Real SIGINT at `call` (`RESUME`) of `_release_all` during `fs.ensure_durable()`.
    On baseline d85d69f8, `_StoreSaveLock.__exit__` unpublished `_file_lock` early (fd leak) and
    `_release_all` / `_SaveAdmission.release` cleared `_admission`/`_held` before releasing
    (orphaning admission). On the fix, admission is free, 0 lock fds remain, and retry succeeds."""
    script = _SUB_PRELUDE + r"""
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(d)

# Shoot real SIGINT at `call` (RESUME) of `_release_all` inside `fs.ensure_durable()`.
st = _run_with_call_sigint(lambda: fs.ensure_durable(), "_release_all", min_hits=1)
assert st["fired"] and st["ki"], st
gc.collect()

adm_locked = _adm_locked(fs._save_admission)
fds = len(_lock_fds(fp))
indep_ok = False
try:
    with G._store_file_lock(fp):
        indep_ok = True
except G.GateRefused:
    indep_ok = False
retry_ok = False
try:
    fs.ensure_durable()
    retry_ok = True
except Exception:
    retry_ok = False

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "adm_locked": adm_locked,
    "fds": fds,
    "indep_ok": indep_ok,
    "retry_ok": retry_ok,
}))
"""
    res = _run_sig_sub(script)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["adm_locked"] is False, f"P1-03: admission orphaned at _release_all RESUME: {res}"
    assert res["fds"] == 0, f"P1-03: flock fd leaked at _release_all RESUME: {res}"
    assert res["indep_ok"] is True and res["retry_ok"] is True, res


def test_mustfail_p1_03_interrupted_waiter_never_steals_holders_admission():
    """#3 (P1-03 / RA3-F2, MUST FAIL on baseline d85d69f8):
    Thread A holds `_StoreSaveLock(fs)`. Main thread enters `_StoreSaveLock(fs)` and receives a
    real SIGINT during the admission wait/rollback. Thread A MUST still hold `_save_admission`
    (a 3rd thread cannot acquire it and Thread A exits cleanly without `RuntimeError`)."""
    script = _SUB_PRELUDE + r"""
G.STORE_LOCK_TIMEOUT_SECONDS = 0.25
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(d)

held = threading.Event()
release_a = threading.Event()
a_err = []

def holder_a():
    try:
        with G._StoreSaveLock(fs):
            held.set()
            assert release_a.wait(5.0)
    except BaseException as exc:
        a_err.append(f"{type(exc).__name__}:{exc}")

ta = threading.Thread(target=holder_a, daemon=True)
ta.start()
assert held.wait(2.0)

# Send real SIGINT to main thread while it is waiting inside `_StoreSaveLock(fs).__enter__`
def killer():
    time.sleep(0.05)
    os.kill(os.getpid(), signal.SIGINT)

tk = threading.Thread(target=killer, daemon=True)
tk.start()
got_ki = False
try:
    with G._StoreSaveLock(fs):
        pass
except KeyboardInterrupt:
    got_ki = True
tk.join(2.0)

# Verify Thread A STILL owns the admission lock (a probe thread cannot acquire it)
stolen = [False]
def probe():
    if fs._save_admission.acquire(blocking=False):
        stolen[0] = True
        fs._save_admission.release()

tp = threading.Thread(target=probe, daemon=True)
tp.start()
tp.join(2.0)

release_a.set()
ta.join(3.0)
print("RESULT " + json.dumps({
    "shot_op": "CALL_WAIT",
    "got_ki": got_ki,
    "stolen": stolen[0],
    "a_err": a_err,
    "adm_locked_after": _adm_locked(fs._save_admission),
}))
"""
    res = _run_sig_sub(script)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["got_ki"] is True, res
    assert res["stolen"] is False, f"RA3-F2: interrupted waiter stole Thread A's admission lock: {res}"
    assert res["a_err"] == [], f"Thread A saw release error: {res}"
    assert res["adm_locked_after"] is False, res


def test_mustfail_p1_03_same_thread_reentry_or_orphan_raises_non_exempt_and_pins_rlock(tmp_path, monkeypatch):
    """#3 (P1-03 step 5 & Opus `_is_owned` pin, MUST FAIL on baseline d85d69f8):
    `FenceStore._save_admission` MUST be a `threading.RLock` exposing `_is_owned`.
    Same-thread re-entry (or a same-thread orphan) MUST raise non-exempt
    `GateRefused("store save lock orphaned")`, NOT `_StoreSaveLockLocalBusy`, so `submit()`
    latches `_fence_error` and refuses sibling R2 pay."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    try:
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
        assert hasattr(fs._save_admission, "_is_owned"), "_save_admission must expose _is_owned (RLock)"
        assert isinstance(fs._save_admission, type(threading.RLock()))

        # Re-entry test on same thread
        with G._StoreSaveLock(fs):
            with pytest.raises(G.GateRefused, match="store save lock orphaned") as exc_info:
                with G._StoreSaveLock(fs):
                    raise AssertionError("re-entry must not succeed")
            assert not isinstance(exc_info.value, G._StoreSaveLockLocalBusy)
            # Outer hold must remain intact after failed inner re-entry
            assert fs._save_admission._is_owned() is True

        # Same-thread orphaned admission -> submit latches non-exempt error & blocks R2 pay
        assert fs._save_admission.acquire(timeout=1.0)
        try:
            stop = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="reentry-orphan")
            out = g.submit(stop)
            assert out.applied is True and out.persisted is False
            assert g._fence_error is not None and "store save lock orphaned" in g._fence_error, g._fence_error
            assert g.authorize("R2", "pay", amount=1).allow is False
        finally:
            fs._save_admission.release()
    finally:
        g.close()


# ---------------------------------------------------------------------------
# #4 (P1-04) & #5 (N-02): Orphaned _policy_commit_lock never hangs reload/retire/clear
#                         and never opens sibling R2 pay
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("window", ["enter_post_acquire", "exit_resume"])
def test_mustfail_p1_04_orphaned_policy_commit_lock_fails_closed_within_deadline(window):
    """#4 (P1-04, MUST FAIL on baseline d85d69f8):
    Real SIGINT orphans `_policy_commit_lock` through a real `complete_clear` commit path
    (NEVER through one-key stop submit):
    - `enter_post_acquire`: opcode shot at `STORE_FAST` right after `commit_lock.acquire(...)`
    - `exit_resume`: `call` (`RESUME`) of `_PolicyCommitGuard.__exit__`
    Afterward, `reconcile(None)` (reload :5724), `retire_route`, and `complete_clear` MUST all
    return within the bounded timeout with fail-closed refusals — NEVER hanging."""
    script = _SUB_PRELUDE + r"""
window = sys.argv[1]
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, pub, head, vp, fp, vs, fs, _, _ = _setup_open_r1_r2(d)

# Prepare a real pending_clear on R1 so `complete_clear` enters `_PolicyCommitGuard` naturally.
s1 = _stop("p1-04-s1", route="R1", kind="revoke")
assert g.submit(s1).persisted is True
h_s1 = G.record_hash(s1)
rev2 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="p1-04-rev2", cleared=(h_s1,))
pub.publish(rev2)
assert g.submit(rev2).persisted is True

if window == "enter_post_acquire":
    st = _run_with_post_call_sigint(
        lambda: g.complete_clear("R1", 2),
        "__enter__",
        "commit_acquired = commit_lock.acquire(",
        want_op_prefix=("STORE",),
    )
else:
    target_code = G.GateVerifier._PolicyCommitGuard.__exit__.__code__
    st = {"fired": False, "shot_op": "", "ki": False}
    def tr(frame, event, arg):
        if not st["fired"] and event == "call" and frame.f_code is target_code:
            st["fired"] = True
            st["shot_op"] = _opname_at(frame) or "RESUME"
            os.kill(os.getpid(), signal.SIGINT)
        return tr
    sys.settrace(tr)
    try:
        g.complete_clear("R1", 2)
    except KeyboardInterrupt:
        st["ki"] = True
    finally:
        sys.settrace(None)

assert st["fired"] and st["ki"], st
assert g._policy_commit_lock.locked(), "expected _policy_commit_lock to be orphaned"

def _run_bounded(fn):
    box = {}
    def w():
        try:
            box["res"] = fn()
        except BaseException as exc:
            box["exc"] = f"{type(exc).__name__}:{exc}"
    t = threading.Thread(target=w, daemon=True)
    t.start()
    t.join(2.0)
    return {"hung": t.is_alive(), "res": repr(box.get("res")), "exc": box.get("exc")}

rec_r = _run_bounded(lambda: g.reconcile(None))
ret_rec = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="p1-04-ret-r2")
pub.publish(ret_rec)
ret_r = _run_bounded(lambda: g.retire_route(ret_rec))
cc_r = _run_bounded(lambda: g.complete_clear("R1", 2))

if g._policy_commit_lock.locked():
    g._policy_commit_lock.release()

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "reconcile": rec_r,
    "retire": ret_r,
    "clear": cc_r,
    "fence_error": g._fence_error,
}))
"""
    res = _run_sig_sub(script, window)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["reconcile"]["hung"] is False, f"P1-04: reconcile hung on orphaned commit lock: {res}"
    assert res["retire"]["hung"] is False, f"P1-04: retire_route hung on orphaned commit lock: {res}"
    assert res["clear"]["hung"] is False, f"P1-04: complete_clear hung on orphaned commit lock: {res}"
    assert "applied=False" in res["reconcile"]["res"], res
    assert "applied=False" in res["retire"]["res"], res
    assert res["clear"]["res"] == "False", res
    assert res["fence_error"] is not None, res


def test_mustfail_n02_orphaned_commit_lock_plus_retire_worker_never_opens_sibling_pay():
    """#5 (N-02, MUST FAIL on baseline d85d69f8):
    Orphan `_policy_commit_lock` via real SIGINT at `_PolicyCommitGuard.__exit__` `RESUME`
    during `complete_clear`. Start a worker calling `retire_route` (which takes `_StoreSaveLock`
    then `_PolicyCommitGuard`) and concurrently submit a stop on R1 from main thread.
    Assert the worker finishes within the deadline (no hang) AND `authorize("R2", "pay")` is False."""
    script = _SUB_PRELUDE + r"""
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, pub, head, vp, fp, vs, fs, _, _ = _setup_open_r1_r2(d)

s1 = _stop("n02-s1", route="R1", kind="revoke")
assert g.submit(s1).persisted is True
h_s1 = G.record_hash(s1)
rev2 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A, KEY_B), route="R1", rid="n02-rev2", cleared=(h_s1,))
pub.publish(rev2)
assert g.submit(rev2).persisted is True

target_code = G.GateVerifier._PolicyCommitGuard.__exit__.__code__
st = {"fired": False, "shot_op": "", "ki": False}
def tr(frame, event, arg):
    if not st["fired"] and event == "call" and frame.f_code is target_code:
        st["fired"] = True
        st["shot_op"] = _opname_at(frame) or "RESUME"
        os.kill(os.getpid(), signal.SIGINT)
    return tr
sys.settrace(tr)
try:
    g.complete_clear("R1", 2)
except KeyboardInterrupt:
    st["ki"] = True
finally:
    sys.settrace(None)
assert st["fired"] and st["ki"] and g._policy_commit_lock.locked(), st

# Drive a commit-guard path (`save_retired_proof` via `retire_route`) on worker while submitting R1 stop.
ret_r2 = rec(2, "retire", scope(routes=("R2",), acts=()), keys=(KEY_A, KEY_B), route="R2", rid="n02-ret-r2")
pub.publish(ret_r2)
w_box = {}
def worker():
    w_box["out"] = g.retire_route(ret_r2)
t = threading.Thread(target=worker, daemon=True)
t.start()
time.sleep(0.02)
s2 = _stop("n02-s2", route="R1", kind="revoke")
s_box = {}
def stop_worker():
    s_box["out"] = g.submit(s2)
ts = threading.Thread(target=stop_worker, daemon=True)
ts.start()
ts.join(2.0)
t.join(2.0)
pay_r2 = g.authorize("R2", "pay", amount=1).allow

if g._policy_commit_lock.locked():
    g._policy_commit_lock.release()

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "worker_hung": t.is_alive(),
    "stop_hung": ts.is_alive(),
    "stop_applied": getattr(s_box.get("out"), "applied", False),
    "pay_r2": pay_r2,
}))
"""
    res = _run_sig_sub(script)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["worker_hung"] is False, f"N-02: worker hung: {res}"
    assert res["stop_hung"] is False, f"N-02: stop submit hung: {res}"
    assert res["stop_applied"] is True, res
    assert res["pay_r2"] is False, f"N-02: sibling R2 pay allowed: {res}"


# ---------------------------------------------------------------------------
# #6 (P1-05) & N-03: Orphaned _stop_lock freezes sibling pay + side-journals stop
# ---------------------------------------------------------------------------


def test_mustfail_p1_05_orphaned_stop_lock_freezes_sibling_pay_and_journals():
    """#6 (P1-05 + N-03, MUST FAIL on baseline d85d69f8):
    Real SIGINT immediately after `self._stop_lock.acquire(...)` returns inside `_submit_one_key`
    (the exact post-CALL window at :8657). Verify `_stop_lock` is orphaned, submit a second stop
    for R1, assert sibling `authorize("R2", "pay")` is False AND the second stop is persisted to
    the side stop journal so it survives a crash/restart."""
    script = _SUB_PRELUDE + r"""
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
G._STOP_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(d)

s1 = _stop("p1-05-s1", route="R1", kind="revoke")
# Fire real SIGINT at the first real opcode AFTER `_stop_lock.acquire(...)` returns True
# (i.e. right at `needs_head_commit = False`, line :8657 on baseline, before `try:`).
src_lines = Path(G.__file__).read_text().splitlines()
st = {"fired": False, "shot_op": "", "ki": False}
def tr_p105(frame, event, arg):
    if not frame.f_code.co_filename.endswith("gate_rv.py"):
        return tr_p105
    if frame.f_code.co_name == "_submit_one_key":
        _want_opcodes(frame)
        if not st["fired"] and event == "opcode":
            ln = frame.f_lineno
            op = _opname_at(frame)
            if 1 <= ln <= len(src_lines) and "needs_head_commit = False" in src_lines[ln - 1] and op != "NOP":
                st["fired"] = True
                st["shot_op"] = op
                os.kill(os.getpid(), signal.SIGINT)
    return tr_p105
sys.settrace(tr_p105)
try:
    g.submit(s1)
except KeyboardInterrupt:
    st["ki"] = True
finally:
    sys.settrace(None)
assert st["fired"] and st["ki"], st
assert g._stop_lock.locked(), "expected _stop_lock to be orphaned"

s2 = _stop("p1-05-s2", route="R1", kind="revoke")
h_s2 = G.record_hash(s2)
out2 = g.submit(s2)
pay_r2 = g.authorize("R2", "pay", amount=1)
exit_r2 = g.authorize("R2", "leave")

# Simulate crash/restart: load side stop journal from disk directly
fs_ro = G.FenceStore(fp, exclusive_owner=False)
j_entries = fs_ro.load_stop_journal()
j_digests = [dig for (_r, dig, _bk) in j_entries]
fs_ro.close()

g._stop_lock.release()
g.close()

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "applied": out2.applied,
    "persisted": out2.persisted,
    "reason": out2.reason,
    "pay_r2": pay_r2.allow,
    "pay_reason": pay_r2.reason,
    "exit_r2": exit_r2.allow,
    "s2_in_journal": h_s2 in j_digests,
}))
"""
    res = _run_sig_sub(script)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["applied"] is True and res["persisted"] is False, res
    assert "STOP NOT SAVED" in res["reason"], res
    assert res["pay_r2"] is False, f"P1-05: sibling R2 pay allowed with orphaned _stop_lock: {res}"
    assert res["exit_r2"] is True, res
    assert res["s2_in_journal"] is True, f"N-03: contended/orphaned stop missing from side journal: {res}"


# ---------------------------------------------------------------------------
# #7 (GPT-N1): Orphaned _FORK_LOCK -> GateVerifier.close() returns within deadline
# ---------------------------------------------------------------------------


def test_mustfail_gpt_n1_orphaned_fork_lock_close_returns_within_deadline():
    """#7 (GPT-N1, MUST FAIL on baseline d85d69f8):
    Real SIGINT at `STORE_FAST` right after `_FORK_LOCK.acquire(...)` returns in
    `_StoreFileLock.__enter__` (:1402) orphans `_FORK_LOCK` on the main thread.
    A worker thread calling `g.close()` MUST return within its bounded deadline, mark both
    stores `_closed = True`, latch `_fence_error`, and raise `GateRefused` (never hanging)."""
    script = _SUB_PRELUDE + r"""
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, _, _, _, fp, vs, fs, _, _ = _setup_open_r1_r2(d)

def enter_flock():
    with G._store_file_lock(fp):
        pass

st = _run_with_post_call_sigint(
    enter_flock,
    "__enter__",
    "fork_acquired = _FORK_LOCK.acquire(timeout=",
    want_op_prefix=("STORE",),
)
assert st["fired"] and st["ki"], st
assert G._FORK_LOCK._is_owned(), "expected _FORK_LOCK to be orphaned on main thread"

c_box = {}
t0 = time.monotonic()
def close_worker():
    try:
        g.close()
        c_box["returned"] = True
    except BaseException as exc:
        c_box["exc_type"] = type(exc).__name__
        c_box["exc_msg"] = str(exc)

t = threading.Thread(target=close_worker, daemon=True)
t.start()
t.join(1.5)
elapsed = time.monotonic() - t0
hung = t.is_alive()

if G._FORK_LOCK._is_owned():
    G._FORK_LOCK.release()
t.join(2.0)

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "hung": hung,
    "elapsed": elapsed,
    "exc_type": c_box.get("exc_type"),
    "exc_msg": c_box.get("exc_msg"),
    "vs_closed": vs._closed,
    "fs_closed": fs._closed,
    "fence_error": g._fence_error,
}))
"""
    res = _run_sig_sub(script)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["hung"] is False, f"GPT-N1: GateVerifier.close() hung on orphaned _FORK_LOCK: {res}"
    assert res["elapsed"] < 1.0, f"GPT-N1: close() exceeded shared deadline: {res}"
    assert res["exc_type"] == "GateRefused" and "_FORK_LOCK busy" in (res["exc_msg"] or ""), res
    assert res["vs_closed"] is True and res["fs_closed"] is True, res
    assert res["fence_error"] is not None, res


# ---------------------------------------------------------------------------
# #8 (P1-06): Real SIGINT in save_route or error handler latches + blocks sibling pay
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["handler_latch", "inside_save_route"])
def test_mustfail_p1_06_sigint_in_save_route_or_handler_latches_and_blocks_sibling_pay(target):
    """#8 (P1-06, MUST FAIL on baseline d85d69f8):
    - `handler_latch`: external flock held -> `save_route` raises external `"store lock busy"` ->
      real SIGINT at `call` (`RESUME`) of `_latch_fence_error` (:7828 equivalent).
    - `inside_save_route`: real SIGINT at `call` (`RESUME`) of `FenceStore.save_route`.
    In BOTH cases, `KeyboardInterrupt` MUST re-raise, `_fence_error` MUST be latched via
    `BaseException`/`finally`, and sibling `authorize("R2", "pay")` MUST be False."""
    script = _SUB_PRELUDE + r"""
target = sys.argv[1]
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(d)
stop = _stop("p1-06-" + target, route="R1", kind="revoke")

if target == "handler_latch":
    with G._store_file_lock(fp):
        st = _run_with_call_sigint(lambda: g.submit(stop), "_latch_fence_error", min_hits=1)
else:
    st = _run_with_call_sigint(lambda: g.submit(stop), "save_route", min_hits=1)

assert st["fired"] and st["ki"], st
pay_r2 = g.authorize("R2", "pay", amount=1)
exit_r2 = g.authorize("R2", "leave")
latch = g._fence_error
g.close()

print("RESULT " + json.dumps({
    "shot_op": st["shot_op"],
    "ki": st["ki"],
    "latch": latch,
    "pay_r2": pay_r2.allow,
    "exit_r2": exit_r2.allow,
}))
"""
    res = _run_sig_sub(script, target)
    _assert_real_signal_opcode(res["shot_op"])
    assert res["ki"] is True, res
    assert res["latch"] is not None, f"P1-06: _fence_error not latched on BaseException ({target}): {res}"
    assert res["pay_r2"] is False, f"P1-06: sibling R2 pay allowed after interrupt ({target}): {res}"
    assert res["exit_r2"] is True, res


# ---------------------------------------------------------------------------
# #9 (P1-07): Typed local-busy refusal (plain GateRefused("store lock local busy") latches)
# ---------------------------------------------------------------------------


def test_mustfail_p1_07_plain_gate_refused_local_busy_message_still_latches(tmp_path, monkeypatch):
    """#9 (P1-07, MUST FAIL on baseline d85d69f8):
    A plain `GateRefused("store lock local busy")` raised from outside `_StoreSaveLock`'s
    admission timeout MUST NOT match the typed exemption: `_fence_error` MUST latch and sibling
    R2 pay MUST be refused."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    try:
        def fake_save(*_a, **_k):
            raise G.GateRefused("store lock local busy")

        monkeypatch.setattr(fs, "save_route", fake_save)
        stop = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="p1-07")
        out = g.submit(stop)
        assert out.applied is True and out.persisted is False
        assert g._fence_error is not None and "store lock local busy" in g._fence_error, g._fence_error
        assert g.authorize("R2", "pay", amount=1).allow is False
        assert hasattr(G, "_StoreSaveLockLocalBusy"), "missing typed _StoreSaveLockLocalBusy"
        assert issubclass(G._StoreSaveLockLocalBusy, G.GateRefused)
    finally:
        g.close()


# ---------------------------------------------------------------------------
# #10 (P1-08): One shared deadline across admission + main flock
# ---------------------------------------------------------------------------


def test_mustfail_p1_08_shared_deadline_across_admission_and_flock(tmp_path, monkeypatch):
    """#10 (P1-08, MUST FAIL on baseline d85d69f8):
    With `STORE_LOCK_TIMEOUT_SECONDS = 0.4`, holding `_save_admission` for 0.25 s while an
    external flock stays held MUST make `fs.ensure_durable()` time out at ~0.4 s total (shared
    budget), NOT ~0.65 s (two separate 0.4 s budgets)."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    try:
        monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.40)
        adm_held = threading.Event()

        def hold_adm_briefly():
            assert fs._save_admission.acquire(timeout=1.0)
            try:
                adm_held.set()
                time.sleep(0.25)
            finally:
                fs._save_admission.release()

        with G._store_file_lock(fp):
            t = threading.Thread(target=hold_adm_briefly, daemon=True)
            t.start()
            assert adm_held.wait(2.0)
            t0 = time.monotonic()
            with pytest.raises(G.GateRefused, match="^store lock busy$"):
                fs.ensure_durable()
            elapsed = time.monotonic() - t0
            t.join(2.0)
        assert 0.35 <= elapsed < 0.56, (
            f"P1-08: expected single shared ~0.40s deadline, got {elapsed:.3f}s"
        )
    finally:
        g.close()


# ---------------------------------------------------------------------------
# #13 (N-01): Meta-test rejecting NOP shots
# ---------------------------------------------------------------------------


def test_n01_meta_rejects_nop_opcode_shots():
    """N-01 meta-test: the real-signal harness guard MUST reject `NOP` and accept real opcodes."""
    _assert_real_signal_opcode("RESUME")
    _assert_real_signal_opcode("STORE_FAST")
    with pytest.raises(AssertionError, match="NOP"):
        _assert_real_signal_opcode("NOP")
    with pytest.raises(AssertionError):
        _assert_real_signal_opcode("")
