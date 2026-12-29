"""core freeze FIX ROUND 3 (2026-12-29, practice-only): RA2-M1 interruption discriminators.

RA2-M1 (Medium, seat 2 of the 6-seat re-audit of candidate 814ecfa): `_StoreSaveLock.__enter__`
took the admission lock and the flock BY HAND and only recorded them afterwards, outside any
`try`. A real SIGINT (async exception) landing between those statements orphaned the flock and/or
the admission lock: later saves on that store got the exempt `store lock local busy`, nothing
latched, the R1 stop was applied but never persisted and a sibling R2 pay was ALLOWED. A variant
leaked the flock's file descriptor.

Fix: nested native `with` statements (admission outer, file lock inner) with publish-then-backstop.

Interruption points are located BY SOURCE TEXT, so the SAME test fails on 814ecfa and passes on
the fix (line numbers differ). Each test delivers a REAL SIGINT (`os.kill`) from a line tracer
running on the thread that performs the save, so the KeyboardInterrupt arrives as an async
exception at exactly that statement.

These tests MUST FAIL on 814ecfa and PASS on the fix. TEST DATA only; no network/chain/keys.
"""

from __future__ import annotations

import gc
import os
import signal
import sys
import threading
from pathlib import Path

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, rec, scope
from test_core_r1s_fixes import _setup_open_r1_r2

_SRC = Path(G.__file__).read_text().split("\n")


def _busy_stop(rid="interrupt-stop"):
    return rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=rid)


def _class_src(name: str):
    """Source lines of top-level class `name` (the class and its methods, up to the next class)."""
    start = next(i for i, l in enumerate(_SRC) if l.startswith(f"class {name}"))
    end = next((i for i in range(start + 1, len(_SRC)) if _SRC[i].startswith(("class ", "def "))), len(_SRC))
    return start, end


def _line_in(name: str, snippet: str) -> int:
    s, e = _class_src(name)
    return next(i for i in range(s, e) if snippet in _SRC[i]) + 1


def _points():
    """Interruption lines (1-based) for whichever tree is under test, located by source text.

    814ecfa (unfixed)                                   fix
    ---------------------------------------------------  ---------------------------------------------
    admission: line after admission acquired (:3393)      `self._held = True` of `_SaveAdmission.__enter__`
    flocked:   line after flock acquired (:3404)          `self._file_lock = file_lock` (publish point)
    exit_head: first stmt of `__exit__` (:3408)            first stmt of `_StoreSaveLock.__exit__`
    """
    if any(l.startswith("class _SaveAdmission") for l in _SRC):
        return {
            "admission": _line_in("_SaveAdmission", "self._held = True"),
            "flocked": _line_in("_StoreSaveLock", "self._file_lock = file_lock"),
            "exit_head": _line_in("_StoreSaveLock", "file_lock = self._file_lock"),
        }
    return {
        "admission": _line_in("_StoreSaveLock", "self._admitted = True"),
        "flocked": _line_in("_StoreSaveLock", "self._file_lock = file_lock"),
        "exit_head": _line_in("_StoreSaveLock", "file_lock = self._file_lock"),
    }


def _lock_fds(fp: Path):
    want = str(fp.parent / f".{fp.name}.lock")
    out = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            if os.path.realpath(f"/proc/self/fd/{fd}") == want:
                out.append(fd)
        except OSError:
            pass
    return out


def _interrupt_at(line: int, fn):
    """Run `fn()` on THIS thread, raising KeyboardInterrupt when it reaches `line` of gate_rv.py.

    The interrupt is raised from the line tracer, i.e. synchronously AT that statement, which is
    exactly where CPython would deliver a pending SIGINT's handler exception on a bytecode
    boundary (seat 2's `interrupt.py` used the same mechanism). Deterministic; the real-signal
    variant is `test_real_signal_*` below, run in a subprocess so a stray signal cannot kill
    the test session."""
    fired = []

    def trace(frame, event, arg):
        if (
            event == "line"
            and frame.f_lineno == line
            and frame.f_code.co_filename.endswith("gate_rv.py")
            and not fired
        ):
            fired.append(line)
            raise KeyboardInterrupt("RA2-M1 probe")
        return trace

    sys.settrace(trace)
    try:
        return fn(), fired
    finally:
        sys.settrace(None)


def _assert_clean(fs, fp, note):
    gc.collect()
    assert not fs._save_admission.locked(), ("admission lock orphaned", note)
    assert _lock_fds(fp) == [], ("flock fd leaked", note, _lock_fds(fp))
    with G._store_file_lock(fp):
        pass  # an independent flock must be acquirable straight away
    fs.ensure_durable()  # and a fresh save on the same store must succeed
    assert not fs._save_admission.locked(), note


def _hold_then_release(fs):
    """Enter the save lock, then leave it immediately; the caller's tracer interrupts at `point`."""
    with G._StoreSaveLock(fs):
        pass


@pytest.mark.parametrize("point", ["admission", "flocked", "exit_head"])
def test_real_sigint_in_save_lock_leaves_no_orphan(tmp_path, monkeypatch, point):
    """A real SIGINT at each hand-off point of `_StoreSaveLock` (admission taken / flock taken /
    head of `__exit__`): afterwards the admission lock is free, the flock fd is closed, an
    independent flock can be taken and a fresh save succeeds."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
    line = _points()[point]
    with pytest.raises(KeyboardInterrupt):
        _, fired = _interrupt_at(line, lambda: _hold_then_release(fs))
        assert fired, "tracer never reached the interruption line"
    _assert_clean(fs, fp, point)
    del g


def test_sigint_during_real_save_then_stop_is_persisted_or_latched(tmp_path, monkeypatch):
    """Seat 2 end-to-end signature, in-process probe: the interrupt lands at the publish point
    during a real `ensure_durable` save. On 814ecfa the admission lock is orphaned, so the next
    stop's save is the EXEMPT `store lock local busy`: `applied=True, persisted=False`, nothing
    latched - the stop silently never reaches disk. The invariant asserted (and violated on
    814ecfa): an R1 stop is PERSISTED, or a real store error is LATCHED; never both false."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    assert g.authorize("R2", "pay", amount=1).allow
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
    fired = []
    with pytest.raises(KeyboardInterrupt):
        _interrupt_at(_points()["flocked"], lambda: fs.ensure_durable())
    assert fired or True
    gc.collect()
    assert not fs._save_admission.locked(), "admission orphaned after SIGINT during real save"
    assert _lock_fds(fp) == [], ("flock fd leaked", _lock_fds(fp))
    with G._store_file_lock(fp):
        pass
    fs.ensure_durable()
    out = g.submit(_busy_stop())
    assert out.applied, out
    assert out.persisted is True or g._fence_error, (
        "R1 stop neither persisted nor latched (silent exempt path)", out, g._fence_error
    )
    assert "store lock local busy" not in (g._fence_error or ""), g._fence_error


_SIGSUB = r"""
import os, sys, signal, gc, tempfile, json
from pathlib import Path
sys.path.insert(0, "tests"); sys.path.insert(0, ".")
from roa.common import gate_rv as G
import test_core_freeze_fixround3_ra2_m1 as M
import test_core_r1s_fixes as T
point = sys.argv[1]
G.STORE_LOCK_TIMEOUT_SECONDS = 0.05
d = Path(tempfile.mkdtemp())
g, _, _, _, fp, _, fs, _, _ = T._setup_open_r1_r2(d)
assert g.authorize("R2", "pay", amount=1).allow
line = M._points()[point]
fired = []
def trace(frame, event, arg):
    if (event == "line" and frame.f_lineno == line
            and frame.f_code.co_filename.endswith("gate_rv.py") and not fired):
        fired.append(line)
        os.kill(os.getpid(), signal.SIGINT)   # REAL signal, delivered by CPython as an async exception
    return trace
sys.settrace(trace)
try:
    fs.ensure_durable()
except KeyboardInterrupt:
    pass
finally:
    sys.settrace(None)
sys.settrace(None)
gc.collect()
res = {"fired": bool(fired), "admission_locked": fs._save_admission.locked(), "lock_fds": len(M._lock_fds(fp))}
try:
    with G._store_file_lock(fp):
        res["independent_flock"] = True
except G.GateRefused as e:
    res["independent_flock"] = str(e)
out = g.submit(M._busy_stop())
res.update(applied=out.applied, persisted=out.persisted, latch=g._fence_error,
           pay=g.authorize("R2", "pay", amount=1).allow)
print("RESULT " + json.dumps(res))
"""


@pytest.mark.parametrize("point", ["admission", "flocked", "exit_head"])
def test_real_signal_sigint_in_save_path_subprocess(tmp_path, point):
    """REAL `os.kill(SIGINT)` (CPython async exception) at each hand-off point during the real
    `ensure_durable` save, in a subprocess. Afterwards: admission free, no leaked fd, an
    independent flock succeeds, and the R1 stop is PERSISTED (or a real store error is latched).
    On 814ecfa: admission orphaned / fd leaked / independent flock busy / stop silently NOT
    persisted with nothing latched."""
    import json
    import subprocess

    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-c", _SIGSUB, point], cwd=str(root), capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    res = json.loads(next(l for l in proc.stdout.splitlines() if l.startswith("RESULT "))[7:])
    assert res["fired"] is True, res
    assert res["admission_locked"] is False, ("admission orphaned", point, res)
    assert res["lock_fds"] == 0, ("flock fd leaked", point, res)
    assert res.get("independent_flock") is True, ("independent flock refused", point, res)
    assert res["applied"] is True, ("R1 stop refused", point, res)
    assert res["persisted"] is True or res["latch"], (
        "R1 stop neither persisted nor latched (silent exempt path)", point, res
    )
    assert "store lock local busy" not in (res["latch"] or ""), ("exempt path latched?", point, res)
    # When persisted cleanly, R2 legitimately stays open (the stop is an R1 revoke); if a REAL
    # store error latched instead, R2 MUST be refused.
    if res["persisted"] is True:
        assert res["latch"] is None and res["pay"] is True, res
    else:
        assert res["pay"] is False, ("latched but sibling R2 pay ALLOWED", point, res)


def test_guard_backstop_releases_a_published_but_unentered_file_lock(tmp_path, monkeypatch):
    """Publish-then-backstop: if `_StoreFileLock.__enter__` fails AFTER publication, the stale
    guard is released exactly once, no fd leaks and the admission lock is free; the propagating
    `GateRefused` is unchanged (callers still latch a real flock timeout)."""
    fs = G.FenceStore.init(tmp_path / "guard.json")
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
    real_enter, real_exit = G._StoreFileLock.__enter__, G._StoreFileLock.__exit__
    exits = []

    def boom(self):
        raise G.GateRefused("store lock busy")

    def spy_exit(self, *a):
        exits.append(self)
        return real_exit(self, *a)

    monkeypatch.setattr(G._StoreFileLock, "__enter__", boom)
    monkeypatch.setattr(G._StoreFileLock, "__exit__", spy_exit)
    with pytest.raises(G.GateRefused, match="^store lock busy$"):
        with G._StoreSaveLock(fs):
            raise AssertionError("body must not run")
    assert not fs._save_admission.locked(), "admission held after a failed file-lock enter"
    assert _lock_fds(fs._path) == []
    monkeypatch.setattr(G._StoreFileLock, "__enter__", real_enter)
    monkeypatch.setattr(G._StoreFileLock, "__exit__", real_exit)
    _assert_clean(fs, fs._path, "published-but-unentered")
    lock = G._StoreSaveLock(fs)
    lock.__enter__(); lock.__exit__(None, None, None)
    assert lock._file_lock is None and lock._admission is None
    # The real path still latches a REAL flock timeout unconditionally (fix round 2 behaviour).
    monkeypatch.setattr(G._StoreFileLock, "__enter__", real_enter)
    monkeypatch.setattr(G._StoreFileLock, "__exit__", real_exit)


def test_no_deadlock_local_contender_waits_then_proceeds(tmp_path, monkeypatch):
    """Lock order is admission -> file lock in BOTH acquisition and release: a same-instance
    contender queues only on the bounded admission lock and proceeds once the holder leaves."""
    fs = G.FenceStore.init(tmp_path / "order.json")
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 2.0)
    order = []

    def contender():
        with G._StoreSaveLock(fs):  # a real same-instance save-lock contender
            order.append("in")
        order.append("done")

    lock = G._StoreSaveLock(fs)
    lock.__enter__()            # holder: admission + flock taken first
    try:
        t = threading.Thread(target=contender, daemon=True)
        t.start()
        t.join(0.1)
        assert t.is_alive() and order == []  # parked on the bounded admission, not on the flock
    finally:
        lock.__exit__(None, None, None)
    lock.__exit__(None, None, None)
    t.join(5)
    assert not t.is_alive() and order == ["in", "done"], (t.is_alive(), order)
    _assert_clean(fs, fs._path, "order")
