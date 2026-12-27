"""Focused regression and control tests for ROA CORE RESTART Round 2 (M-1 + Low 4).

Tests 1-4 are must-fail discriminators verified to FAIL on the untouched Round 1 candidate
and PASS on Round 2:
1. `_StoreFileLock._exit_guarded` -> `_release_fd` real function-entry (`call`/RESUME) injection
   (normal exit, ordinary body exception, frozen body exception, and double-signal held-flock
   after interrupted `LOCK_UN`).
2. `_StoreFileLock._exit_backstop` -> `_release_fd` real function-entry (`call`/RESUME) injection
   (reached via `_exit_guarded` entry interrupt with flock still held, plus ordinary-primary
   `rel_ki` re-raise branch).
3. `_StoreFileLock.__enter__` rollback -> `_release_fd` real function-entry (`call`/RESUME)
   injection (flock `OSError` rollback, held-flock publication failure rollback, and frozen
   `BaseException` primary rollback).
4. Audit Low 4 incidental coverage: `_exit_guarded` post-disarm (`self._fd is None`) line window
   before `self._release_fd(...)`.

Test 5 provides ordinary-path immediate-close, close-once/no-retry (post-kernel `/dev/null`
reuse via `F_DUPFD`), frozen-exception preservation, and pre-disarm immediate-backstop controls.
"""

from __future__ import annotations

import errno
import fcntl
import linecache
import os
import stat
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

from roa.common import gate_rv as G


@dataclass(frozen=True)
class _FrozenPrimaryError(Exception):
    detail: str


class _FrozenKeyboardInterrupt(KeyboardInterrupt):
    __slots__ = ("_tag",)

    def __init__(self, tag: str) -> None:
        object.__setattr__(self, "_tag", tag)
        super().__init__(tag)

    def __setattr__(self, name, value):
        raise AttributeError(f"frozen BaseException: cannot set {name!r}")


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _assert_fd_closed(fd: int) -> None:
    try:
        os.fstat(fd)
    except OSError as exc:
        assert exc.errno == errno.EBADF, f"expected EBADF for fd={fd}, got {exc!r}"
    else:
        raise AssertionError(f"fd={fd} is still open (expected EBADF)")


def _assert_fd_open(fd: int) -> None:
    try:
        os.fstat(fd)
    except OSError as exc:
        raise AssertionError(f"expected fd={fd} to still be open before drain, got {exc!r}") from None


def _reuse_fd_with_devnull(fd: int, real_open, real_close) -> int:
    """Safely verify `fd` is free and re-allocate that exact integer on `/dev/null` via
    POSIX `F_DUPFD` (never `dup2`)."""
    tmp_fd = real_open(os.devnull, os.O_RDONLY)
    if tmp_fd == fd:
        return tmp_fd
    try:
        dup_fd = fcntl.fcntl(tmp_fd, fcntl.F_DUPFD, fd)
    finally:
        real_close(tmp_fd)
    if dup_fd != fd:
        real_close(dup_fd)
        raise AssertionError(
            f"fd-reuse fixture setup failed: target fd={fd} is already occupied "
            f"(F_DUPFD returned {dup_fd})"
        )
    return dup_fd


def _assert_unrelated_devnull_alive(fd: int) -> None:
    st = os.fstat(fd)
    assert stat.S_ISCHR(st.st_mode), f"reused fd={fd} is no longer character device: {st!r}"
    devnull_st = os.stat(os.devnull)
    assert st.st_rdev == devnull_st.st_rdev, (
        f"reused fd={fd} rdev mismatch: got {st.st_rdev!r}, expected /dev/null {devnull_st.st_rdev!r}"
    )


def _other_thread_can_acquire(lock_obj) -> bool:
    got = {"ok": False}

    def _worker():
        if lock_obj.acquire(timeout=0.1):
            got["ok"] = True
            lock_obj.release()

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=1.0)
    return got["ok"]


def _cleanup_leaked_fd(fd: Optional[int]) -> None:
    """Post-assertion cleanup helper (called strictly in `finally:` after all assertions,
    solely so an expected FAIL on the untouched R1 candidate does not leak fds into later tests)."""
    if fd is None:
        return
    G._DEFERRED_TRANSIENT_LOCK_FDS.discard(fd)
    G._LIVE_TRANSIENT_LOCK_FDS.discard(fd)
    try:
        os.close(fd)
    except OSError:
        pass


def test_mustfail_restart_r2_m1_exit_guarded_release_fd_entry(tmp_path, monkeypatch):
    """M-1 caller 1 (`_exit_guarded`): a real CPython 3.11 function-entry (`call`/RESUME) signal
    at `_release_fd` must defer the unattempted live fd BEFORE fixture cleanup, then drain it
    to actual `EBADF` (and release any still-held flock) on the next `_store_file_lock` entry."""
    d = _subdir(tmp_path, "r2_m1_exit_guarded")
    real_flock = fcntl.flock

    # Subcases (a)-(c): normal, ordinary body exception, frozen body exception.
    for mode in ("normal", "body_oe", "body_fe"):
        p = d / f"eg_{mode}.json"
        ki_entry = _FrozenKeyboardInterrupt(f"r2_eg_entry_{mode}")
        fired = {"hit": False}
        fd: Optional[int] = None

        def _trace_entry(frame, event, arg):
            if (
                event == "call"
                and not fired["hit"]
                and frame.f_code.co_name == "_release_fd"
                and frame.f_back is not None
                and frame.f_back.f_code.co_name == "_exit_guarded"
            ):
                fired["hit"] = True
                sys.settrace(None)
                raise ki_entry
            return None

        lk = G._store_file_lock(p, timeout=0.2)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_info:
                with lk:
                    fd = lk._fd
                    assert fd is not None
                    sys.settrace(_trace_entry)
                    if mode == "body_oe":
                        raise RuntimeError("body_oe")
                    if mode == "body_fe":
                        raise _FrozenPrimaryError("body_fe")
            sys.settrace(None)

            # Assert BEFORE fixture cleanup.
            assert fired["hit"] is True, f"{mode}: _release_fd entry trace did not fire"
            assert exc_info.value is ki_entry, f"{mode}: unexpected exception {exc_info.value!r}"
            assert lk._fd is None, f"{mode}: lock handle not disarmed"
            assert fd is not None
            _assert_fd_open(fd)
            assert fd in G._LIVE_TRANSIENT_LOCK_FDS, f"{mode}: fd missing from live set before drain"
            assert fd in G._DEFERRED_TRANSIENT_LOCK_FDS, (
                f"{mode}: fd={fd} was NOT deferred on _release_fd entry from _exit_guarded"
            )
            assert _other_thread_can_acquire(G._FORK_LOCK), f"{mode}: _FORK_LOCK stranded"

            # Next lock entry drains deferred fds to real EBADF and succeeds.
            with G._store_file_lock(p, timeout=0.3):
                pass
            _assert_fd_closed(fd)
            assert fd not in G._LIVE_TRANSIENT_LOCK_FDS, f"{mode}: fd still live after drain"
            assert fd not in G._DEFERRED_TRANSIENT_LOCK_FDS, f"{mode}: fd still deferred after drain"
        finally:
            sys.settrace(None)
            _cleanup_leaked_fd(fd)

    # Subcase (d): double-signal with flock still held (LOCK_UN interrupted -> unlock_interrupt
    # is active so _exit_guarded attaches rel_ki rather than re-raising, AND _release_fd entry
    # is interrupted). Flock remains held until drain closes fd.
    p_dbl = d / "eg_double_signal_flocked.json"
    ki_unlock = _FrozenKeyboardInterrupt("r2_eg_unlock_ki")
    ki_rel_entry = _FrozenKeyboardInterrupt("r2_eg_rel_entry_ki")
    fired_dbl = {"unlock": False, "release": False}
    fd_dbl: Optional[int] = None

    def _flock_interrupt_unlock(fdesc, op):
        if op == fcntl.LOCK_UN and fdesc == fd_dbl and not fired_dbl["unlock"]:
            fired_dbl["unlock"] = True
            raise ki_unlock
        return real_flock(fdesc, op)

    def _trace_dbl(frame, event, arg):
        if (
            event == "call"
            and not fired_dbl["release"]
            and frame.f_code.co_name == "_release_fd"
            and frame.f_back is not None
            and frame.f_back.f_code.co_name == "_exit_guarded"
        ):
            fired_dbl["release"] = True
            sys.settrace(None)
            raise ki_rel_entry
        return None

    monkeypatch.setattr(G.fcntl, "flock", _flock_interrupt_unlock)
    lk_dbl = G._store_file_lock(p_dbl, timeout=0.2)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_dbl:
            with lk_dbl:
                fd_dbl = lk_dbl._fd
                assert fd_dbl is not None
                sys.settrace(_trace_dbl)
        sys.settrace(None)
        monkeypatch.setattr(G.fcntl, "flock", real_flock)

        assert fired_dbl["unlock"] is True and fired_dbl["release"] is True
        assert exc_dbl.value is ki_unlock, f"expected frozen unlock KI, got {exc_dbl.value!r}"
        assert fd_dbl is not None
        _assert_fd_open(fd_dbl)
        assert fd_dbl in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_dbl in G._DEFERRED_TRANSIENT_LOCK_FDS, (
            f"double-signal: fd={fd_dbl} was NOT deferred when _release_fd entry fired with flock held"
        )
        assert _other_thread_can_acquire(G._FORK_LOCK)

        # Next lock acquisition drains deferred fd -> closes fd -> releases held flock -> relocks!
        with G._store_file_lock(p_dbl, timeout=0.3):
            pass
        _assert_fd_closed(fd_dbl)
        assert fd_dbl not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_dbl not in G._DEFERRED_TRANSIENT_LOCK_FDS
    finally:
        sys.settrace(None)
        monkeypatch.setattr(G.fcntl, "flock", real_flock)
        _cleanup_leaked_fd(fd_dbl)


def test_mustfail_restart_r2_m1_exit_backstop_release_fd_entry(tmp_path):
    """M-1 caller 2 (`_exit_backstop`): a real function-entry (`call`/RESUME) signal at
    `_release_fd` called from `_exit_backstop` (reached when `_exit_guarded` is interrupted at
    entry while the exclusive flock is still held) must defer `fd` before fixture cleanup, then
    drain to `EBADF` and allow immediate relock."""
    d = _subdir(tmp_path, "r2_m1_exit_backstop")

    # Subcase A: real `__exit__` -> `_exit_guarded` interrupted before disarm -> `_exit_backstop`
    # (primary=head KI, exclusive flock still HELD) -> `_release_fd` real `call`/RESUME KI.
    p_a = d / "eb_via_exit.json"
    ki_guarded = _FrozenKeyboardInterrupt("r2_eb_guarded_entry")
    ki_release = _FrozenKeyboardInterrupt("r2_eb_release_entry")
    st_a = {"guarded": False, "release": False}
    fd_a: Optional[int] = None

    class _InterruptExitGuardedLock(G._StoreFileLock):
        def _exit_guarded(self, exc_type, exc, tb):
            st_a["guarded"] = True
            raise ki_guarded

    def _trace_eb(frame, event, arg):
        if (
            event == "call"
            and not st_a["release"]
            and frame.f_code.co_name == "_release_fd"
            and frame.f_back is not None
            and frame.f_back.f_code.co_name == "_exit_backstop"
        ):
            st_a["release"] = True
            sys.settrace(None)
            raise ki_release
        return None

    lk_a = _InterruptExitGuardedLock(p_a, timeout=0.2)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_a:
            with lk_a:
                fd_a = lk_a._fd
                assert fd_a is not None
                sys.settrace(_trace_eb)
        sys.settrace(None)

        # Assert BEFORE fixture cleanup.
        assert st_a["guarded"] is True and st_a["release"] is True, f"trace state: {st_a}"
        assert exc_a.value is ki_guarded, f"expected head KI intact, got {exc_a.value!r}"
        assert lk_a._fd is None and lk_a._closer is None
        assert fd_a is not None
        _assert_fd_open(fd_a)
        assert fd_a in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_a in G._DEFERRED_TRANSIENT_LOCK_FDS, (
            f"fd={fd_a} was NOT deferred on _release_fd entry from _exit_backstop"
        )
        assert _other_thread_can_acquire(G._FORK_LOCK)

        # Drain closes the still-flocked fd so relock succeeds immediately!
        with G._store_file_lock(p_a, timeout=0.3):
            pass
        _assert_fd_closed(fd_a)
        assert fd_a not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_a not in G._DEFERRED_TRANSIENT_LOCK_FDS
    finally:
        sys.settrace(None)
        _cleanup_leaked_fd(fd_a)

    # Subcase B: `_exit_backstop` with ordinary primary (`RuntimeError`), exercising the
    # `else: raise` branch for `rel_ki` while still deferring `fd` and releasing the held flock.
    p_b = d / "eb_ordinary_primary.json"
    ki_rel_b = _FrozenKeyboardInterrupt("r2_eb_rel_b")
    st_b = {"release": False}
    fd_b: Optional[int] = None

    def _trace_eb_b(frame, event, arg):
        if (
            event == "call"
            and not st_b["release"]
            and frame.f_code.co_name == "_release_fd"
            and frame.f_back is not None
            and frame.f_back.f_code.co_name == "_exit_backstop"
        ):
            st_b["release"] = True
            sys.settrace(None)
            raise ki_rel_b
        return None

    lk_b = G._store_file_lock(p_b, timeout=0.2)
    lk_b.__enter__()
    fd_b = lk_b._fd
    assert fd_b is not None
    try:
        sys.settrace(_trace_eb_b)
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_b:
            lk_b._exit_backstop(RuntimeError, RuntimeError("ordinary_primary"), primary=RuntimeError("ordinary_primary"))
        sys.settrace(None)

        assert st_b["release"] is True
        assert exc_b.value is ki_rel_b
        assert lk_b._fd is None
        _assert_fd_open(fd_b)
        assert fd_b in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_b in G._DEFERRED_TRANSIENT_LOCK_FDS, (
            f"fd={fd_b} was NOT deferred on _release_fd entry from _exit_backstop (ordinary primary)"
        )
        assert _other_thread_can_acquire(G._FORK_LOCK)

        with G._store_file_lock(p_b, timeout=0.3):
            pass
        _assert_fd_closed(fd_b)
        assert fd_b not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_b not in G._DEFERRED_TRANSIENT_LOCK_FDS
    finally:
        sys.settrace(None)
        _cleanup_leaked_fd(fd_b)


def test_mustfail_restart_r2_m1_enter_rollback_release_fd_entry(tmp_path, monkeypatch):
    """M-1 caller 3 (`_StoreFileLock.__enter__` rollback): a real function-entry (`call`/RESUME)
    signal at `_release_fd` during `__enter__` rollback (on flock failure, held-flock publication
    failure, and frozen `BaseException` primary) must defer `fd` before fixture cleanup, then
    drain to `EBADF` and release any held flock on the next lock."""
    d = _subdir(tmp_path, "r2_m1_enter_rollback")
    real_open = os.open
    real_flock = fcntl.flock

    # Subcase A: flock(LOCK_EX|LOCK_NB) fails with EIO -> rollback calls _release_fd -> entry KI.
    p_a = d / "enter_rb_eio.json"
    ki_a = _FrozenKeyboardInterrupt("r2_enter_rb_eio")
    cap_a: dict[str, object] = {"fd": None, "fired": False}

    def _spy_open_a(path_str, flags, mode=0o777):
        fdesc = real_open(path_str, flags, mode)
        if str(path_str).endswith(".enter_rb_eio.json.lock"):
            cap_a["fd"] = fdesc
        return fdesc

    def _spy_flock_a(fdesc, op):
        if fdesc == cap_a["fd"] and (op & fcntl.LOCK_EX):
            raise OSError(errno.EIO, "simulated flock EIO")
        return real_flock(fdesc, op)

    def _trace_enter_a(frame, event, arg):
        if (
            event == "call"
            and not cap_a["fired"]
            and frame.f_code.co_name == "_release_fd"
            and frame.f_back is not None
            and frame.f_back.f_code.co_name == "__enter__"
        ):
            cap_a["fired"] = True
            sys.settrace(None)
            raise ki_a
        return None

    monkeypatch.setattr(G.os, "open", _spy_open_a)
    monkeypatch.setattr(G.fcntl, "flock", _spy_flock_a)
    try:
        sys.settrace(_trace_enter_a)
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_a:
            G._store_file_lock(p_a, timeout=0.2).__enter__()
        sys.settrace(None)
        monkeypatch.setattr(G.os, "open", real_open)
        monkeypatch.setattr(G.fcntl, "flock", real_flock)

        fd_a = cap_a["fd"]
        assert cap_a["fired"] is True
        assert exc_a.value is ki_a
        assert isinstance(fd_a, int)
        _assert_fd_open(fd_a)
        assert fd_a in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_a in G._DEFERRED_TRANSIENT_LOCK_FDS, (
            f"enter rollback (EIO): fd={fd_a} was NOT deferred on _release_fd entry"
        )
        assert _other_thread_can_acquire(G._FORK_LOCK)

        with G._store_file_lock(p_a, timeout=0.3):
            pass
        _assert_fd_closed(fd_a)
        assert fd_a not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_a not in G._DEFERRED_TRANSIENT_LOCK_FDS
    finally:
        sys.settrace(None)
        monkeypatch.setattr(G.os, "open", real_open)
        monkeypatch.setattr(G.fcntl, "flock", real_flock)
        _cleanup_leaked_fd(cap_a["fd"] if isinstance(cap_a["fd"], int) else None)

    # Subcases B & C: exclusive flock IS acquired, publication (`self._fd = fd`) fails with either
    # ordinary `RuntimeError` (B) or frozen `_FrozenKeyboardInterrupt` (C), `LOCK_UN` fails with
    # `OSError` (caught & ignored, so the OS flock remains HELD), and `_release_fd` entry raises KI.
    for label, pub_exc_obj in (
        ("flocked_pub_oe", RuntimeError("pub_fail_oe")),
        ("flocked_pub_frozen_ki", _FrozenKeyboardInterrupt("pub_fail_ki")),
    ):
        p_bc = d / f"enter_rb_{label}.json"
        ki_rel = _FrozenKeyboardInterrupt(f"r2_enter_rb_{label}")
        cap_bc: dict[str, object] = {"fd": None, "fired": False}

        class _FailPublishLock(G._StoreFileLock):
            def __setattr__(self, name, value):
                if name == "_fd" and value is not None:
                    cap_bc["fd"] = value
                    raise pub_exc_obj
                super().__setattr__(name, value)

        def _spy_flock_bc(fdesc, op):
            if op == fcntl.LOCK_UN and fdesc == cap_bc["fd"]:
                raise OSError(errno.EIO, "simulated unlock EIO so flock stays held")
            return real_flock(fdesc, op)

        def _trace_enter_bc(frame, event, arg):
            if (
                event == "call"
                and not cap_bc["fired"]
                and frame.f_code.co_name == "_release_fd"
                and frame.f_back is not None
                and frame.f_back.f_code.co_name == "__enter__"
            ):
                cap_bc["fired"] = True
                sys.settrace(None)
                raise ki_rel
            return None

        monkeypatch.setattr(G.fcntl, "flock", _spy_flock_bc)
        try:
            sys.settrace(_trace_enter_bc)
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_bc:
                _FailPublishLock(p_bc, timeout=0.2).__enter__()
            sys.settrace(None)
            monkeypatch.setattr(G.fcntl, "flock", real_flock)

            fd_bc = cap_bc["fd"]
            assert cap_bc["fired"] is True, f"{label}: _release_fd entry trace did not fire"
            expected_exc = ki_rel if isinstance(pub_exc_obj, Exception) else pub_exc_obj
            assert exc_bc.value is expected_exc, (
                f"{label}: expected {expected_exc!r}, got {exc_bc.value!r}"
            )
            assert isinstance(fd_bc, int)
            _assert_fd_open(fd_bc)
            assert fd_bc in G._LIVE_TRANSIENT_LOCK_FDS
            assert fd_bc in G._DEFERRED_TRANSIENT_LOCK_FDS, (
                f"{label}: fd={fd_bc} was NOT deferred on _release_fd entry with flock held"
            )
            assert _other_thread_can_acquire(G._FORK_LOCK)

            # Drain closes fd_bc -> releases the held OS flock -> relock succeeds!
            with G._store_file_lock(p_bc, timeout=0.3):
                pass
            _assert_fd_closed(fd_bc)
            assert fd_bc not in G._LIVE_TRANSIENT_LOCK_FDS
            assert fd_bc not in G._DEFERRED_TRANSIENT_LOCK_FDS
        finally:
            sys.settrace(None)
            monkeypatch.setattr(G.fcntl, "flock", real_flock)
            _cleanup_leaked_fd(cap_bc["fd"] if isinstance(cap_bc["fd"], int) else None)


def test_mustfail_restart_r2_low4_exit_guarded_post_disarm_line_window(tmp_path):
    """Audit Low 4 (incidental coverage by `_exit_guarded`'s enclosing backstop): a line-trace
    interrupt inside `_exit_guarded`'s normal-path `finally:` AFTER `self._fd = None` and BEFORE
    `self._release_fd(...)` must still defer `fd` for drain to `EBADF`."""
    d = _subdir(tmp_path, "r2_low4_post_disarm")
    p = d / "low4.json"
    ki_low4 = _FrozenKeyboardInterrupt("r2_low4_post_disarm")
    st = {"fired": False}
    fd: Optional[int] = None
    lk = G._store_file_lock(p, timeout=0.2)

    def _trace_low4(frame, event, arg):
        if event == "call":
            if frame.f_code.co_name == "_exit_guarded":
                return _trace_low4
            return None
        if event == "line" and not st["fired"] and frame.f_code.co_name == "_exit_guarded":
            src = linecache.getline(frame.f_code.co_filename, frame.f_lineno).strip()
            if lk._fd is None and src.startswith("rel_primary ="):
                st["fired"] = True
                sys.settrace(None)
                raise ki_low4
        return _trace_low4

    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_info:
            with lk:
                fd = lk._fd
                assert fd is not None
                sys.settrace(_trace_low4)
        sys.settrace(None)

        assert st["fired"] is True, "Low 4 post-disarm trace did not fire"
        assert exc_info.value is ki_low4
        assert lk._fd is None
        assert fd is not None
        _assert_fd_open(fd)
        assert fd in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd in G._DEFERRED_TRANSIENT_LOCK_FDS, (
            f"Low 4: fd={fd} leaked after post-disarm interrupt before _release_fd"
        )

        with G._store_file_lock(p, timeout=0.3):
            pass
        _assert_fd_closed(fd)
        assert fd not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd not in G._DEFERRED_TRANSIENT_LOCK_FDS
    finally:
        sys.settrace(None)
        _cleanup_leaked_fd(fd)


def test_restart_r2_ordinary_path_and_close_once_controls(tmp_path, monkeypatch):
    """Controls:
    A. Ordinary exit (normal, ordinary Exception, frozen Exception, frozen KeyboardInterrupt)
       closes `fd` IMMEDIATELY without deferring and preserves frozen exceptions intact.
    B. Close-once / no-retry: if `os.close(fd)` is attempted and interrupted post-kernel-close
       (with exact integer `fd` reused on `/dev/null` via `F_DUPFD`), the caller backstop MUST
       NOT defer `fd` (`closer.attempted is True`), and a subsequent lock/drain MUST NOT touch
       the unrelated `/dev/null` descriptor (`close_calls == 1`).
    C. Pre-disarm interrupt in `_exit_guarded` (before `self._fd = None`) delegates directly to
       `__exit__` -> `_exit_backstop` and closes `fd` immediately without prematurely deferring.
    """
    d = _subdir(tmp_path, "r2_controls")
    real_open = os.open
    real_close = os.close

    # Control A: ordinary immediate-close semantics + frozen exception preservation.
    for mode in ("normal", "oe", "fe", "ki"):
        p_a = d / f"ctrl_a_{mode}.json"
        fd_a: Optional[int] = None
        close_calls = {"n": 0}
        target_fd: dict[str, Optional[int]] = {"fd": None}

        def _spy_close_a(fdesc):
            if fdesc == target_fd["fd"]:
                close_calls["n"] += 1
            return real_close(fdesc)

        monkeypatch.setattr(G.os, "close", _spy_close_a)
        try:
            lk_a = G._store_file_lock(p_a, timeout=0.2)
            if mode == "normal":
                with lk_a:
                    fd_a = lk_a._fd
                    target_fd["fd"] = fd_a
            elif mode == "oe":
                err = RuntimeError("ctrl_oe")
                with pytest.raises(RuntimeError) as ei:
                    with lk_a:
                        fd_a = lk_a._fd
                        target_fd["fd"] = fd_a
                        raise err
                assert ei.value is err
            elif mode == "fe":
                err_f = _FrozenPrimaryError("ctrl_fe")
                with pytest.raises(_FrozenPrimaryError) as ei:
                    with lk_a:
                        fd_a = lk_a._fd
                        target_fd["fd"] = fd_a
                        raise err_f
                assert ei.value is err_f
            else:
                err_k = _FrozenKeyboardInterrupt("ctrl_ki")
                with pytest.raises(_FrozenKeyboardInterrupt) as ei:
                    with lk_a:
                        fd_a = lk_a._fd
                        target_fd["fd"] = fd_a
                        raise err_k
                assert ei.value is err_k
        finally:
            monkeypatch.setattr(G.os, "close", real_close)

        assert fd_a is not None
        assert close_calls["n"] == 1, f"{mode}: expected 1 immediate close, got {close_calls['n']}"
        _assert_fd_closed(fd_a)
        assert fd_a not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_a not in G._DEFERRED_TRANSIENT_LOCK_FDS

    # Control B: close-once / no-retry under post-kernel-close interrupt with /dev/null reuse.
    p_b = d / "ctrl_b_close_once.json"
    ki_post = _FrozenKeyboardInterrupt("r2_ctrl_b_post_close")
    st_b: dict[str, object] = {"target_fd": None, "reused": None, "close_calls": 0}

    def _spy_close_b(fdesc):
        if fdesc == st_b["target_fd"]:
            st_b["close_calls"] = int(st_b["close_calls"]) + 1
            real_close(fdesc)
            if st_b["reused"] is None:
                st_b["reused"] = _reuse_fd_with_devnull(fdesc, real_open, real_close)
            raise ki_post
        return real_close(fdesc)

    monkeypatch.setattr(G.os, "close", _spy_close_b)
    lk_b = G._store_file_lock(p_b, timeout=0.2)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_b:
            with lk_b:
                st_b["target_fd"] = lk_b._fd
        monkeypatch.setattr(G.os, "close", real_close)

        fd_b = st_b["target_fd"]
        reused = st_b["reused"]
        assert exc_b.value is ki_post
        assert isinstance(fd_b, int) and isinstance(reused, int) and reused == fd_b
        assert st_b["close_calls"] == 1, f"close retried! close_calls={st_b['close_calls']}"
        assert fd_b not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_b not in G._DEFERRED_TRANSIENT_LOCK_FDS, (
            "close-once violated: attempted closer was deferred!"
        )
        _assert_unrelated_devnull_alive(reused)

        # Subsequent lock/drain must NOT close the reused /dev/null descriptor.
        with G._store_file_lock(p_b, timeout=0.3):
            pass
        assert st_b["close_calls"] == 1
        _assert_unrelated_devnull_alive(reused)
    finally:
        monkeypatch.setattr(G.os, "close", real_close)
        if isinstance(st_b["reused"], int):
            try:
                real_close(st_b["reused"])
            except OSError:
                pass

    # Control C: pre-disarm interrupt at `_exit_guarded` entry delegates to `_exit_backstop` and
    # closes immediately (no premature defer race).
    p_c = d / "ctrl_c_predisarm.json"
    ki_c = _FrozenKeyboardInterrupt("r2_ctrl_c_predisarm")
    st_c: dict[str, object] = {"fired": False, "fd": None, "close_calls": 0}

    def _spy_close_c(fdesc):
        if fdesc == st_c["fd"]:
            st_c["close_calls"] = int(st_c["close_calls"]) + 1
        return real_close(fdesc)

    def _trace_c(frame, event, arg):
        if (
            event == "call"
            and not st_c["fired"]
            and frame.f_code.co_name == "_exit_guarded"
            and frame.f_back is not None
            and frame.f_back.f_code.co_name == "__exit__"
        ):
            st_c["fired"] = True
            sys.settrace(None)
            raise ki_c
        return None

    monkeypatch.setattr(G.os, "close", _spy_close_c)
    lk_c = G._store_file_lock(p_c, timeout=0.2)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_c:
            with lk_c:
                st_c["fd"] = lk_c._fd
                sys.settrace(_trace_c)
        sys.settrace(None)
        monkeypatch.setattr(G.os, "close", real_close)

        fd_c = st_c["fd"]
        assert st_c["fired"] is True
        assert exc_c.value is ki_c
        assert isinstance(fd_c, int)
        assert st_c["close_calls"] == 1
        _assert_fd_closed(fd_c)
        assert fd_c not in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_c not in G._DEFERRED_TRANSIENT_LOCK_FDS
    finally:
        sys.settrace(None)
        monkeypatch.setattr(G.os, "close", real_close)
        _cleanup_leaked_fd(st_c["fd"] if isinstance(st_c["fd"], int) else None)
