"""Must-fail regression tests for ROA CORE RESTART Round 1 (six Medium families + R2 Low fallback).

Every test function in this file exercises a real fault boundary identified by the r1bd R1/R2
reviews and is verified to FAIL on untouched core-r1bd and PASS on the Round 1 candidate:
1. F1 (R2 M1): fork-mutex release ownership across all 4 bounded `_FORK_LOCK` sites (both
   pre-release and post-acquire interrupts release `_FORK_LOCK` exactly once; no premature disarm).
2. F2 (R2 M2 + R1 M1): `_StoreFileLock._release_fd` post-acquire and not-acquired interrupt
   boundaries preserve explicit immediate-or-deferred fd ownership (real EBADF / flock
   reacquisition / subsequent drain asserted BEFORE fixture cleanup), and
   `_drain_deferred_transient_fds_locked` keeps queued fds in `_DEFERRED_TRANSIENT_LOCK_FDS`
   until its `_OneShotCloser` guard is active.
3. F3 (R2 M3): `_acquire_owner_lock` (`BlockingIOError` / `OSError`) and `_StoreFileLock.__enter__`
   (`except Exception:` / `except BaseException:`) retain persistent `_OneShotCloser` authority
   across inner and outer cleanup scopes without clearing `fd` before a close backstop exists
   and without retrying a bare fd number after attempt.
4. F4 (R2 M4): `_close_inherited_owner_fds_in_child` and `_ensure_owner_lock` rollback for both
   `VersionStore` and `FenceStore` retire `_owner_fd = None` before fallback disposal AND retain
   the same handle-owned `_OneShotCloser`, so a later `close()`/`__del__()` never closes a reused
   `/dev/null` descriptor.
5. F5 (R2 M5): `GateVerifier._PolicyCommitGuard.__enter__` guards acquire-through-publication as
   one unwindable transaction (covering post-acquire interrupt, publication OE/FE/BE/INT faults,
   and `__exit__` head interrupt) without stranding `_policy_commit_lock` or leaking
   `_policy_inflight`.
6. F6 (R1 M2): `_StoreFileLock.__exit__` guards from its very first line, reading live `self._*`
   fields in its backstop so a line-1 interrupt disarms, closes once (`EBADF`), unregisters, and
   releases the exclusive flock BEFORE fixture cleanup.
7. Low-1 (R2 Low): reaches the REAL `finally: if not open_completed ...` fallback in
   `_StoreFileLock.__enter__` when `except Exception:` is interrupted before close, verifies
   fallback close execution + `EBADF` + `_FORK_LOCK` release.
"""

from __future__ import annotations

import errno
import fcntl
import os
import stat
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

from roa.common import gate_rv as G


@dataclass(frozen=True)
class _FrozenPrimaryError(Exception):
    detail: str


class _FrozenSlotsSystemExit(SystemExit):
    __slots__ = ("_tag",)

    def __init__(self, tag: str) -> None:
        object.__setattr__(self, "_tag", tag)
        super().__init__(tag)

    def __setattr__(self, name, value):
        raise AttributeError(f"frozen BaseException: cannot set {name!r}")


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


def _reuse_fd_with_devnull(fd: int, real_open, real_close) -> int:
    """Safely verify `fd` is free and re-allocate that exact integer on `/dev/null` using
    POSIX `F_DUPFD` (never `dup2`, which would silently overwrite an occupied descriptor)."""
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
        if lock_obj.acquire(timeout=0.05):
            got["ok"] = True
            lock_obj.release()

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=1.0)
    return got["ok"]


def test_mustfail_restart_r1_m1_fork_mutex_release_ownership(tmp_path, monkeypatch):
    """F1 (R2 M1): interrupting inside the release `finally:` BEFORE `_FORK_LOCK.release()` runs
    across all 4 bounded `_FORK_LOCK` sites (`store_enter`, `store_release`, `vs_owner`,
    `fs_owner`) MUST still release `_FORK_LOCK` exactly once (`holds == 0`, `releases == 1`,
    sibling thread acquires immediately). On untouched r1bd, premature `acquired = False` /
    `fork_acquired = False` disarms the flag before `release()` so interrupting on the `release()`
    line strands `_FORK_LOCK` forever."""
    w = _subdir(tmp_path, "r1_m1_release")
    vp = w / "m1.v"
    fp = w / "m1.f"
    G.VersionStore.init(vp).close()
    G.FenceStore.init(fp).close()
    real_open = os.open
    real_close = os.close

    for site_tag in ("store_enter", "store_release", "vs_owner", "fs_owner"):
        ki_rel = _FrozenKeyboardInterrupt(f"m1-pre-release-ki-{site_tag}")
        real_rlock = threading.RLock()
        st = {
            "holds": 0,
            "acquires": 0,
            "releases": 0,
            "arm_release": False,
            "fired": False,
            "target_fn": "",
        }

        class _TrackingRLock:
            def acquire(self, *a, **kw):
                ok = real_rlock.acquire(*a, **kw)
                if ok:
                    st["holds"] += 1
                    st["acquires"] += 1
                    st["arm_release"] = True
                return ok

            def release(self):
                st["holds"] -= 1
                st["releases"] += 1
                return real_rlock.release()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *a):
                self.release()
                return False

        # Locate the exact `.release()` line inside the first `finally:` of each target function
        # by inspecting source lines of the frame dynamically when armed.
        prev_trace = sys.gettrace()
        fn_src_cache: dict[str, list[str]] = {}

        def _get_line_text(frame) -> str:
            fn = frame.f_code.co_filename
            if fn not in fn_src_cache:
                with open(fn, "r", encoding="utf-8") as fh:
                    fn_src_cache[fn] = fh.readlines()
            lines = fn_src_cache[fn]
            idx = frame.f_lineno - 1
            return lines[idx].strip() if 0 <= idx < len(lines) else ""

        def _trace_release(frame, event, arg, _st=st, _ki=ki_rel, _prev=prev_trace):
            if (
                _st["arm_release"]
                and not _st["fired"]
                and event == "line"
                and frame.f_code.co_name == _st["target_fn"]
            ):
                txt = _get_line_text(frame)
                if ".release()" in txt:
                    _st["fired"] = True
                    _st["arm_release"] = False
                    sys.settrace(_prev)
                    raise _ki
            return _trace_release

        monkeypatch.setattr(G, "_FORK_LOCK", _TrackingRLock())
        rel_fd = None
        store_obj = None
        try:
            if site_tag == "store_enter":
                st["target_fn"] = "__enter__"
                sys.settrace(_trace_release)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_rel:
                    with G._store_file_lock(w / "m1_rel_enter.json"):
                        pass
                assert exc_rel.value is ki_rel, site_tag
            elif site_tag == "store_release":
                st["target_fn"] = "_release_fd"
                rel_fd = real_open(os.fspath(w / ".m1_rel_rel.json.lock"), os.O_CREAT | os.O_RDWR, 0o600)
                G._LIVE_TRANSIENT_LOCK_FDS.add(rel_fd)
                sys.settrace(_trace_release)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_rel:
                    G._StoreFileLock._release_fd(rel_fd, w / ".m1_rel_rel.json.lock", 0.5)
                assert exc_rel.value is ki_rel, site_tag
            elif site_tag == "vs_owner":
                st["target_fn"] = "_ensure_owner_lock"
                sys.settrace(_trace_release)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_rel:
                    store_obj = G.VersionStore(vp)
                assert exc_rel.value is ki_rel, site_tag
            else:
                st["target_fn"] = "_ensure_owner_lock"
                sys.settrace(_trace_release)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_rel:
                    store_obj = G.FenceStore(fp)
                assert exc_rel.value is ki_rel, site_tag

            assert st["fired"] is True, f"release-line interrupt never fired for {site_tag}"
            # Assert BEFORE any fixture cleanup that `_FORK_LOCK` is released and balanced!
            assert st["holds"] == 0, f"{site_tag}: _FORK_LOCK stranded (holds={st['holds']})"
            assert st["releases"] == st["acquires"], (
                f"{site_tag}: unbalanced lock ops (acquires={st['acquires']}, releases={st['releases']})"
            )
            assert _other_thread_can_acquire(real_rlock) is True, site_tag
            if site_tag == "store_release":
                _assert_fd_closed(rel_fd)
        finally:
            sys.settrace(prev_trace)
            while st["holds"] > 0:
                st["holds"] -= 1
                real_rlock.release()
            if store_obj is not None:
                store_obj.close()
            if rel_fd is not None:
                G._LIVE_TRANSIENT_LOCK_FDS.discard(rel_fd)
                G._DEFERRED_TRANSIENT_LOCK_FDS.discard(rel_fd)
                try:
                    os.fstat(rel_fd)
                except OSError:
                    pass
                else:
                    real_close(rel_fd)
        # Clean up any owned store handles registered in `_LIVE_OWNER_STORES` if constructor
        # succeeded up to `_owner_fd = fd` before the release-line interrupt fired:
        for live in list(G._LIVE_OWNER_STORES):
            if getattr(live, "_path", None) in (vp, fp) and getattr(live, "_owner_fd", None) is not None:
                live.close()


def test_mustfail_restart_r1_m2_transient_release_and_deferred_drain(tmp_path, monkeypatch):
    """F2 (R2 M2 + R1 M1):
    - 2A: interrupting `_StoreFileLock._release_fd` immediately after `_FORK_LOCK.acquire` returns
      True (including after an interrupted `LOCK_UN`) still disposes `fd` once (`EBADF`), removes
      it from `_LIVE_TRANSIENT_LOCK_FDS`, releases `_FORK_LOCK`, and allows immediate flock
      re-acquisition BEFORE fixture cleanup.
    - 2B: interrupting `_StoreFileLock._release_fd` in the not-acquired branch before
      `_DEFERRED_TRANSIENT_LOCK_FDS.add(fd)` still defers `fd` so the next `_FORK_LOCK` entry
      drains and closes it (`EBADF`) and releases the flock BEFORE fixture cleanup.
    - 2C: interrupting `_drain_deferred_transient_fds_locked` before its close `try:` guard (on
      `_OneShotCloser(dfd)`) keeps `dfd` in `_DEFERRED_TRANSIENT_LOCK_FDS` so the next drain
      still finds and closes it (`EBADF`) BEFORE fixture cleanup."""
    w = _subdir(tmp_path, "r1_m2_transient")
    real_open = os.open
    real_close = os.close
    real_flock = fcntl.flock

    # ---- 2A: `_release_fd` post-acquire interrupt with live exclusive flock still held ----
    p_2a = w / "m2_post_acq.json"
    ki_2a_unlock = _FrozenKeyboardInterrupt("m2-2a-unlock-ki")
    ki_2a_rel = _FrozenKeyboardInterrupt("m2-2a-post-acq-ki")
    st_2a = {"fd": None, "holds": 0, "arm_rel": False, "fired_rel": False, "close_calls": 0}
    real_rlock_2a = threading.RLock()

    class _TrackingRLock2A:
        def acquire(self, *a, **kw):
            ok = real_rlock_2a.acquire(*a, **kw)
            if ok:
                st_2a["holds"] += 1
                if st_2a["fd"] is not None:
                    st_2a["arm_rel"] = True
            return ok

        def release(self):
            st_2a["holds"] -= 1
            return real_rlock_2a.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *a):
            self.release()
            return False

    prev_trace_2a = sys.gettrace()

    def _trace_2a(frame, event, arg):
        if (
            st_2a["arm_rel"]
            and not st_2a["fired_rel"]
            and event == "line"
            and frame.f_code.co_name == "_release_fd"
        ):
            st_2a["fired_rel"] = True
            st_2a["arm_rel"] = False
            sys.settrace(prev_trace_2a)
            raise ki_2a_rel
        return _trace_2a

    def spy_flock_2a(fd, op):
        if fd == st_2a["fd"] and op == fcntl.LOCK_UN:
            raise ki_2a_unlock
        return real_flock(fd, op)

    def spy_close_2a(fd):
        if fd == st_2a["fd"]:
            st_2a["close_calls"] += 1
        return real_close(fd)

    monkeypatch.setattr(G, "_FORK_LOCK", _TrackingRLock2A())
    monkeypatch.setattr(fcntl, "flock", spy_flock_2a)
    monkeypatch.setattr(os, "close", spy_close_2a)
    lock_2a = G._store_file_lock(p_2a, timeout=0.2)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2a:
            with lock_2a:
                st_2a["fd"] = lock_2a._fd
                assert isinstance(st_2a["fd"], int)
                sys.settrace(_trace_2a)
        assert exc_2a.value is ki_2a_unlock
        assert st_2a["fired_rel"] is True
        assert st_2a["holds"] == 0
        assert _other_thread_can_acquire(real_rlock_2a) is True
        assert st_2a["close_calls"] == 1
        assert st_2a["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS
        assert st_2a["fd"] not in G._DEFERRED_TRANSIENT_LOCK_FDS
        # Assert actual OS EBADF AND flock re-acquisition BEFORE fixture cleanup:
        _assert_fd_closed(st_2a["fd"])
        monkeypatch.setattr(fcntl, "flock", real_flock)
        with G._store_file_lock(p_2a, timeout=0.05):
            pass
    finally:
        sys.settrace(prev_trace_2a)
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)
        while st_2a["holds"] > 0:
            st_2a["holds"] -= 1
            real_rlock_2a.release()
        if isinstance(st_2a["fd"], int):
            G._LIVE_TRANSIENT_LOCK_FDS.discard(st_2a["fd"])
            G._DEFERRED_TRANSIENT_LOCK_FDS.discard(st_2a["fd"])
            try:
                os.fstat(st_2a["fd"])
            except OSError:
                pass
            else:
                real_close(st_2a["fd"])

    # ---- 2B: `_release_fd` not-acquired branch interrupted before `.add(fd)` ----
    p_2b = w / "m2_not_acq.json"
    lp_2b = w / ".m2_not_acq.json.lock"
    ki_2b = _FrozenKeyboardInterrupt("m2-2b-not-acq-ki")
    fd_2b = real_open(os.fspath(lp_2b), os.O_CREAT | os.O_RDWR, 0o600)
    real_flock(fd_2b, fcntl.LOCK_EX | fcntl.LOCK_NB)
    G._LIVE_TRANSIENT_LOCK_FDS.add(fd_2b)

    real_rlock_2b = threading.RLock()
    st_2b = {"arm": False, "fired": False}

    class _BusyRLock2B:
        def acquire(self, *a, **kw):
            st_2b["arm"] = True
            return False

        def release(self):
            return real_rlock_2b.release()

    prev_trace_2b = sys.gettrace()

    def _trace_2b(frame, event, arg):
        if (
            st_2b["arm"]
            and not st_2b["fired"]
            and event == "line"
            and frame.f_code.co_name == "_release_fd"
            and frame.f_locals.get("fork_acquired") is False
            and not frame.f_locals.get("acquired", False)
        ):
            # Fire on the line right after `acquire` returned False (before `_DEFERRED_TRANSIENT_LOCK_FDS.add(fd)`)
            st_2b["fired"] = True
            st_2b["arm"] = False
            sys.settrace(prev_trace_2b)
            raise ki_2b
        return _trace_2b

    monkeypatch.setattr(G, "_FORK_LOCK", _BusyRLock2B())
    try:
        sys.settrace(_trace_2b)
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2b:
            G._StoreFileLock._release_fd(fd_2b, lp_2b, 0.0)
        assert exc_2b.value is ki_2b
        assert st_2b["fired"] is True
        # Must be deferred (not abandoned!) BEFORE fixture cleanup:
        assert fd_2b in G._LIVE_TRANSIENT_LOCK_FDS
        assert fd_2b in G._DEFERRED_TRANSIENT_LOCK_FDS
        # Now restore real `_FORK_LOCK` and verify next `_store_file_lock` drains + closes `fd_2b`!
        monkeypatch.setattr(G, "_FORK_LOCK", real_rlock_2b)
        with G._store_file_lock(p_2b, timeout=0.05):
            pass
        assert fd_2b not in G._DEFERRED_TRANSIENT_LOCK_FDS
        assert fd_2b not in G._LIVE_TRANSIENT_LOCK_FDS
        _assert_fd_closed(fd_2b)
    finally:
        sys.settrace(prev_trace_2b)
        monkeypatch.setattr(G, "_FORK_LOCK", real_rlock_2b)
        G._LIVE_TRANSIENT_LOCK_FDS.discard(fd_2b)
        G._DEFERRED_TRANSIENT_LOCK_FDS.discard(fd_2b)
        try:
            os.fstat(fd_2b)
        except OSError:
            pass
        else:
            real_close(fd_2b)

    # ---- 2C: `_drain_deferred_transient_fds_locked` interrupted on `_OneShotCloser(dfd)` ----
    p_2c = w / "m2_drain.json"
    lp_2c = w / ".m2_drain.json.lock"
    ki_2c = _FrozenKeyboardInterrupt("m2-2c-drain-closer-ki")
    fd_2c = real_open(os.fspath(lp_2c), os.O_CREAT | os.O_RDWR, 0o600)
    real_flock(fd_2c, fcntl.LOCK_EX | fcntl.LOCK_NB)
    G._LIVE_TRANSIENT_LOCK_FDS.add(fd_2c)
    G._DEFERRED_TRANSIENT_LOCK_FDS.add(fd_2c)

    real_closer_cls = G._OneShotCloser
    st_2c = {"arm": True}

    def spy_closer_2c(fd_arg):
        if fd_arg == fd_2c and st_2c["arm"]:
            st_2c["arm"] = False
            raise ki_2c
        return real_closer_cls(fd_arg)

    monkeypatch.setattr(G, "_OneShotCloser", spy_closer_2c)
    try:
        with G._FORK_LOCK:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_2c:
                G._drain_deferred_transient_fds_locked()
            assert exc_2c.value is ki_2c
        # `fd_2c` MUST still be queued in `_DEFERRED_TRANSIENT_LOCK_FDS` for the next drain!
        assert fd_2c in G._DEFERRED_TRANSIENT_LOCK_FDS
        assert fd_2c in G._LIVE_TRANSIENT_LOCK_FDS
        # Next drain MUST close `fd_2c` once (`EBADF`) and free the exclusive flock:
        monkeypatch.setattr(G, "_OneShotCloser", real_closer_cls)
        with G._FORK_LOCK:
            G._drain_deferred_transient_fds_locked()
        assert fd_2c not in G._DEFERRED_TRANSIENT_LOCK_FDS
        assert fd_2c not in G._LIVE_TRANSIENT_LOCK_FDS
        _assert_fd_closed(fd_2c)
        with G._store_file_lock(p_2c, timeout=0.05):
            pass
    finally:
        monkeypatch.setattr(G, "_OneShotCloser", real_closer_cls)
        G._LIVE_TRANSIENT_LOCK_FDS.discard(fd_2c)
        G._DEFERRED_TRANSIENT_LOCK_FDS.discard(fd_2c)
        try:
            os.fstat(fd_2c)
        except OSError:
            pass
        else:
            real_close(fd_2c)


def test_mustfail_restart_r1_m3_acquisition_failure_fd_authority(tmp_path, monkeypatch):
    """F3 (R2 M3):
    - 3A: `_acquire_owner_lock` interrupted on `BlockingIOError` or `OSError(EIO)` BEFORE close
      is attempted still closes the opened fd ONCE (`EBADF`) via its persistent `_OneShotCloser`;
      and once attempted, a post-kernel-close interrupt NEVER retries (reused `/dev/null` alive).
    - 3B: `_StoreFileLock.__enter__` interrupted in `except Exception:` or `except BaseException:`
      after `os.open` and BEFORE `os.close` is attempted still closes `fd` ONCE (`EBADF`),
      removes it from `_LIVE_TRANSIENT_LOCK_FDS`, and releases `_FORK_LOCK`; post-kernel-close
      interrupt NEVER retries (reused `/dev/null` alive)."""
    w = _subdir(tmp_path, "r1_m3_acq")
    real_open = os.open
    real_close = os.close
    real_flock = fcntl.flock
    real_getpid = os.getpid

    # ---- 3A: `_acquire_owner_lock` BlockingIOError and OSError(EIO) pre-close interrupt ----
    for mode in ("blocking", "eio"):
        p_3a = w / f"m3_owner_{mode}.v"
        owner_lock_str = os.fspath(w / f".m3_owner_{mode}.v.owner")
        holder_fd = None
        if mode == "blocking":
            holder_fd = real_open(owner_lock_str, os.O_CREAT | os.O_RDWR, 0o600)
            real_flock(holder_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        ki_3a = _FrozenKeyboardInterrupt(f"m3-3a-pre-close-{mode}")
        st_3a = {"fd": None, "arm": False, "fired": False, "close_calls": 0}
        prev_trace_3a = sys.gettrace()

        def spy_open_3a(p, flags, *a, _lf=owner_lock_str, _st=st_3a, **kw):
            fd = real_open(p, flags, *a, **kw)
            if os.fspath(p) == _lf and _st["fd"] is None:
                _st["fd"] = fd
            return fd

        def spy_flock_3a(fd, op, _mode=mode, _st=st_3a):
            if fd == _st["fd"]:
                _st["arm"] = True
                if _mode == "eio":
                    raise OSError(errno.EIO, "injected flock EIO")
            return real_flock(fd, op)

        def spy_close_3a(fd, _st=st_3a):
            if fd == _st["fd"]:
                _st["close_calls"] += 1
            return real_close(fd)

        def _trace_3a(frame, event, arg, _st=st_3a, _ki=ki_3a, _prev=prev_trace_3a):
            if _st["arm"] and not _st["fired"] and event == "line" and frame.f_code.co_name == "_acquire_owner_lock":
                # Fire inside `except BlockingIOError:` / `except OSError:` on the line right
                # before `_close_fd_best_effort*` runs (on r1bd, AFTER `fd = None`!).
                if "err" in frame.f_locals and (
                    frame.f_locals.get("fd") is None or frame.f_locals.get("closer") is not None
                ):
                    _st["fired"] = True
                    _st["arm"] = False
                    sys.settrace(_prev)
                    raise _ki
            return _trace_3a

        monkeypatch.setattr(os, "open", spy_open_3a)
        monkeypatch.setattr(fcntl, "flock", spy_flock_3a)
        monkeypatch.setattr(os, "close", spy_close_3a)
        sys.settrace(_trace_3a)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3a:
                G._acquire_owner_lock(p_3a, "version store")
            assert exc_3a.value is ki_3a, mode
            assert st_3a["fired"] is True, mode
            assert isinstance(st_3a["fd"], int), mode
            assert st_3a["close_calls"] == 1, f"{mode}: close_calls={st_3a['close_calls']}"
            _assert_fd_closed(st_3a["fd"])
        finally:
            sys.settrace(prev_trace_3a)
            monkeypatch.setattr(os, "open", real_open)
            monkeypatch.setattr(fcntl, "flock", real_flock)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_3a["fd"], int):
                try:
                    os.fstat(st_3a["fd"])
                except OSError:
                    pass
                else:
                    real_close(st_3a["fd"])
            if holder_fd is not None:
                real_close(holder_fd)

    # 3A-post: verify no-retry rule on post-kernel-close interrupt with `/dev/null` reuse:
    p_3a_nr = w / "m3_owner_noretry.v"
    lp_3a_nr = os.fspath(w / ".m3_owner_noretry.v.owner")
    holder_nr = real_open(lp_3a_nr, os.O_CREAT | os.O_RDWR, 0o600)
    real_flock(holder_nr, fcntl.LOCK_EX | fcntl.LOCK_NB)
    ki_3a_nr = _FrozenKeyboardInterrupt("m3-3a-post-close-ki")
    st_nr = {"fd": None, "close_calls": 0, "reused": None}

    def spy_open_nr(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        if os.fspath(p) == lp_3a_nr and st_nr["fd"] is None:
            st_nr["fd"] = fd
        return fd

    def spy_close_nr(fd):
        if fd == st_nr["fd"]:
            st_nr["close_calls"] += 1
            real_close(fd)
            st_nr["reused"] = _reuse_fd_with_devnull(fd, real_open, real_close)
            raise ki_3a_nr
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open_nr)
    monkeypatch.setattr(os, "close", spy_close_nr)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_nr:
            G._acquire_owner_lock(p_3a_nr, "version store")
        assert exc_nr.value is ki_3a_nr
        assert st_nr["close_calls"] == 1
        _assert_unrelated_devnull_alive(st_nr["reused"])
    finally:
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "close", real_close)
        if isinstance(st_nr["reused"], int):
            real_close(st_nr["reused"])
        real_close(holder_nr)

    # ---- 3B: `_StoreFileLock.__enter__` `except Exception:` & `except BaseException:` pre-close ----
    for branch in ("exc", "base_exc"):
        p_3b = w / f"m3_transient_{branch}.json"
        lp_3b = os.fspath(w / f".m3_transient_{branch}.json.lock")
        ki_3b_inner = _FrozenKeyboardInterrupt(f"m3-3b-getpid-{branch}")
        ki_3b_pre = _FrozenKeyboardInterrupt(f"m3-3b-pre-close-{branch}")
        st_3b = {"fd": None, "arm_getpid": False, "arm_pre": False, "fired": False, "close_calls": 0}
        prev_trace_3b = sys.gettrace()

        def spy_open_3b(p, flags, *a, _lf=lp_3b, _st=st_3b, **kw):
            fd = real_open(p, flags, *a, **kw)
            if os.fspath(p) == _lf and _st["fd"] is None:
                _st["fd"] = fd
                _st["arm_getpid"] = True
            return fd

        def spy_getpid_3b(_br=branch, _st=st_3b, _ki=ki_3b_inner):
            if _st["arm_getpid"]:
                _st["arm_getpid"] = False
                _st["arm_pre"] = True
                if _br == "exc":
                    raise RuntimeError("m3-3b-getpid-oe")
                raise _ki
            return real_getpid()

        def spy_close_3b(fd, _st=st_3b):
            if fd == _st["fd"]:
                _st["close_calls"] += 1
            return real_close(fd)

        def _trace_3b(frame, event, arg, _br=branch, _st=st_3b, _ki=ki_3b_pre, _prev=prev_trace_3b):
            if _st["arm_pre"] and not _st["fired"] and event == "line" and frame.f_code.co_name == "__enter__":
                # Fire inside `except Exception:` / `except BaseException:` right after r1bd set
                # `fd = None` (or right after `eff_closer` lookup on candidate), BEFORE close!
                cond_r1bd = "close_fd" in frame.f_locals and frame.f_locals.get("fd") is None
                cond_cand = "eff_closer" in frame.f_locals and (
                    _br == "base_exc" or "err" in frame.f_locals
                )
                if cond_r1bd or cond_cand:
                    _st["fired"] = True
                    _st["arm_pre"] = False
                    sys.settrace(_prev)
                    raise _ki
            return _trace_3b

        monkeypatch.setattr(os, "open", spy_open_3b)
        monkeypatch.setattr(os, "getpid", spy_getpid_3b)
        monkeypatch.setattr(os, "close", spy_close_3b)
        sys.settrace(_trace_3b)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3b:
                with G._store_file_lock(p_3b):
                    pass
            assert exc_3b.value is ki_3b_pre, branch
            assert st_3b["fired"] is True, branch
            assert isinstance(st_3b["fd"], int), branch
            assert st_3b["close_calls"] == 1, f"{branch}: close_calls={st_3b['close_calls']}"
            assert st_3b["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS, branch
            _assert_fd_closed(st_3b["fd"])
            assert _other_thread_can_acquire(G._FORK_LOCK) is True, branch
        finally:
            sys.settrace(prev_trace_3b)
            monkeypatch.setattr(os, "open", real_open)
            monkeypatch.setattr(os, "getpid", real_getpid)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_3b["fd"], int):
                G._LIVE_TRANSIENT_LOCK_FDS.discard(st_3b["fd"])
                try:
                    os.fstat(st_3b["fd"])
                except OSError:
                    pass
                else:
                    real_close(st_3b["fd"])


def test_mustfail_restart_r1_m4_fork_child_and_rollback_stale_owner_slot(tmp_path, monkeypatch):
    """F4 (R2 M4):
    - 4A: In `_close_inherited_owner_fds_in_child`, interrupting `store._owner_fd = None` BEFORE
      `STORE_ATTR` completes MUST retire `_owner_fd` before fallback disposal AND share the handle's
      `_OneShotCloser`, so a later child `close()`/`__del__()` performs ZERO second `os.close`
      calls and leaves a reused `/dev/null` fd alive (both `VersionStore` and `FenceStore`).
    - 4B: In `_ensure_owner_lock` acquisition rollback, if disarming `self._owner_fd = None` fails
      BEFORE `STORE_ATTR` completes, the authoritative slot is still retired before disposal AND
      later `close()`/`__del__()` performs ZERO second `os.close` calls, leaving a reused
      `/dev/null` fd alive (both `VersionStore` and `FenceStore`)."""
    w = _subdir(tmp_path, "r1_m4_stale_slot")
    real_open = os.open
    real_close = os.close
    real_getpid = os.getpid

    # ---- 4A: fork-child interrupted BEFORE `store._owner_fd = None` completes ----
    for label, base_cls in (("vs", G.VersionStore), ("fs", G.FenceStore)):
        store_p = w / f"m4_child_{label}.store"
        base_cls.init(store_p).close()

        ki_child = _FrozenKeyboardInterrupt(f"m4-child-slot-clear-ki-{label}")
        st_4a = {"arm": False, "fd": None, "close_calls": 0, "reused": None}

        class _FailOwnerClearBeforeStore(base_cls):
            def __setattr__(self, name, value, _st=st_4a, _ki=ki_child):
                if name == "_owner_fd" and value is None and _st["arm"]:
                    _st["arm"] = False
                    # Raise BEFORE super().__setattr__ so normal STORE_ATTR does NOT complete!
                    raise _ki
                super().__setattr__(name, value)

        store = _FailOwnerClearBeforeStore(store_p)
        orig_fd = store._owner_fd
        assert isinstance(orig_fd, int)
        st_4a["fd"] = orig_fd

        def spy_close_4a(fd, _st=st_4a):
            if fd == _st["fd"]:
                _st["close_calls"] += 1
            return real_close(fd)

        monkeypatch.setattr(os, "close", spy_close_4a)
        monkeypatch.setattr(os, "getpid", lambda _p=real_getpid(): _p + 77777)
        st_4a["arm"] = True
        try:
            G._FORK_LOCK.acquire()
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_4a:
                G._close_inherited_owner_fds_in_child()
            assert exc_4a.value is ki_child, label
            assert st_4a["close_calls"] == 1, label
            _assert_fd_closed(orig_fd)
            # Re-allocate the exact freed fd integer to `/dev/null` via non-destructive F_DUPFD:
            st_4a["reused"] = _reuse_fd_with_devnull(orig_fd, real_open, real_close)
            # Now run child-side `close()` and `__del__()`: MUST NOT close the reused `/dev/null`!
            store.close()
            store.__del__()
            assert st_4a["close_calls"] == 1, f"{label}: stale slot closed reused fd!"
            assert store._owner_fd is None, label
            _assert_unrelated_devnull_alive(st_4a["reused"])
        finally:
            monkeypatch.setattr(os, "getpid", real_getpid)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_4a["reused"], int):
                try:
                    real_close(st_4a["reused"])
                except OSError:
                    pass
            try:
                object.__setattr__(store, "_owner_fd", None)
            except BaseException:
                pass
            G._LIVE_OWNER_STORES.discard(store)

    # ---- 4B: owner acquisition rollback disarm fails BEFORE `_owner_fd = None` completes ----
    for label, base_cls in (("vs", G.VersionStore), ("fs", G.FenceStore)):
        store_p = w / f"m4_rb_{label}.store"
        base_cls.init(store_p).close()

        pub_err = _FrozenPrimaryError(f"m4-rb-pub-fail-{label}")
        disarm_ki = _FrozenKeyboardInterrupt(f"m4-rb-disarm-fail-{label}")
        st_4b = {"arm_pub": True, "arm_disarm": False, "fd": None, "close_calls": 0, "reused": None}

        class _FailPubThenFailDisarm(base_cls):
            def __setattr__(self, name, value, _st=st_4b, _perr=pub_err, _derr=disarm_ki):
                if name == "_owner_fd" and isinstance(value, int) and _st["arm_pub"]:
                    _st["arm_pub"] = False
                    _st["fd"] = value
                    _st["arm_disarm"] = True
                    super().__setattr__(name, value)
                    raise _perr
                if name == "_owner_fd" and value is None and _st["arm_disarm"]:
                    _st["arm_disarm"] = False
                    # Fail BEFORE super().__setattr__ so slot stays stale unless retired safely!
                    raise _derr
                super().__setattr__(name, value)

        def spy_close_4b(fd, _st=st_4b):
            if fd == _st["fd"]:
                _st["close_calls"] += 1
            return real_close(fd)

        # Construct without initial open (in-memory init), then bind path and invoke `_ensure_owner_lock`
        # so we retain the surviving handle `store` to call `close()`/`__del__()` after rollback!
        store = _FailPubThenFailDisarm(store_p, exclusive_owner=False)
        store._exclusive_owner = True
        monkeypatch.setattr(os, "close", spy_close_4b)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_4b:
                store._ensure_owner_lock()
            assert exc_4b.value is disarm_ki, label
            orig_fd = st_4b["fd"]
            assert isinstance(orig_fd, int), label
            assert st_4b["close_calls"] == 1, label
            _assert_fd_closed(orig_fd)
            assert store._owner_fd is None, label
            assert store._owner_acquiring is False, label
            # Re-allocate `orig_fd` to `/dev/null` and invoke `close()`/`__del__()`:
            st_4b["reused"] = _reuse_fd_with_devnull(orig_fd, real_open, real_close)
            store.close()
            store.__del__()
            assert st_4b["close_calls"] == 1, f"{label}: stale rollback slot closed reused fd!"
            _assert_unrelated_devnull_alive(st_4b["reused"])
        finally:
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_4b["reused"], int):
                try:
                    real_close(st_4b["reused"])
                except OSError:
                    pass
            try:
                object.__setattr__(store, "_owner_fd", None)
            except BaseException:
                pass
            G._LIVE_OWNER_STORES.discard(store)


def test_mustfail_restart_r1_m5_policy_commit_mutex_transaction(tmp_path, monkeypatch):
    """F5 (R2 M5): `_PolicyCommitGuard.__enter__` guards acquire-through-publication as one
    unwindable transaction, and `__exit__` guards teardown from entry:
    - 5A: interrupt on the line immediately after `_policy_commit_lock.acquire()` returns True
      releases `_policy_commit_lock` (never strands mutex or blocks subsequent commits/reloads).
    - 5B: OE, FE, BE, and KI faults during `self._entered = True` publication unwind `_entered`,
      decrement `_policy_inflight` back to 0, and release `_policy_commit_lock`.
    - 5C: interrupt on line 1 of `_PolicyCommitGuard.__exit__` still clears `_entered`, decrements
      `_policy_inflight`, and releases `_policy_commit_lock`."""
    w = _subdir(tmp_path, "r1_m5_policy_commit")
    vp = w / "m5.v"
    fp = w / "m5.f"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    pins = G.Pins(key_a="A" * 64, key_b="B" * 64)

    class _StubHead:
        def read(self):
            return {"routes": {}, "ts": 1000.0}

    class _StubPublic:
        def latest(self, route_id):
            return None

    verifier = G.GateVerifier(
        pins=pins,
        verify=lambda _k, _p, _s: True,
        versions=vs,
        head=_StubHead(),
        public_records=_StubPublic(),
        clock=lambda: 1000.0,
        fence_store=fs,
        enforcer_set=("e1",),
        enforcer_id="e1",
    )
    try:
        snap_pins, snap_epoch = verifier._pin_state

        # ---- 5A: interrupt immediately after `_policy_commit_lock.acquire()` returns True ----
        real_commit_lock = threading.Lock()
        ki_5a = _FrozenKeyboardInterrupt("m5-5a-post-acquire-ki")
        st_5a = {"arm": False, "fired": False, "holds": 0}

        class _TrackingLock5A:
            def acquire(self, *a, **kw):
                ok = real_commit_lock.acquire(*a, **kw)
                if ok:
                    st_5a["holds"] += 1
                    st_5a["arm"] = True
                return ok

            def release(self):
                st_5a["holds"] -= 1
                return real_commit_lock.release()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *a):
                self.release()
                return False

        prev_trace_5a = sys.gettrace()

        def _trace_5a(frame, event, arg):
            if (
                st_5a["arm"]
                and not st_5a["fired"]
                and event == "line"
                and frame.f_code.co_name == "__enter__"
                and isinstance(frame.f_locals.get("self"), G.GateVerifier._PolicyCommitGuard)
            ):
                st_5a["fired"] = True
                st_5a["arm"] = False
                sys.settrace(prev_trace_5a)
                raise ki_5a
            return _trace_5a

        orig_commit_lock = verifier._policy_commit_lock
        verifier._policy_commit_lock = _TrackingLock5A()
        guard_5a = verifier._policy_commit_guard(snap_pins, snap_epoch)
        try:
            sys.settrace(_trace_5a)
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_5a:
                with guard_5a:
                    pass
            assert exc_5a.value is ki_5a
            assert st_5a["fired"] is True
            assert st_5a["holds"] == 0
            assert _other_thread_can_acquire(real_commit_lock) is True
            assert verifier._policy_inflight == 0
            assert guard_5a._entered is False
            # Subsequent checked commit and reload guard must NOT deadlock:
            with verifier._policy_commit_guard(snap_pins, snap_epoch):
                pass
            with verifier._policy_op_guard(reload=True):
                pass
        finally:
            sys.settrace(prev_trace_5a)
            while st_5a["holds"] > 0:
                st_5a["holds"] -= 1
                real_commit_lock.release()
            verifier._policy_commit_lock = orig_commit_lock

        # ---- 5B: publication fault on `self._entered = True` across OE / FE / BE / KI ----
        for tag, pub_err in (
            ("oe", RuntimeError("m5-5b-pub-oe")),
            ("fe", _FrozenPrimaryError("m5-5b-pub-fe")),
            ("se", _FrozenSlotsSystemExit("m5-5b-pub-se")),
            ("ki", _FrozenKeyboardInterrupt("m5-5b-pub-ki")),
        ):
            st_5b = {"arm": True}

            class _FailCommitGuardPublish(G.GateVerifier._PolicyCommitGuard):
                def __setattr__(self, name, value, _st=st_5b, _err=pub_err):
                    if name == "_entered" and value is True and _st["arm"]:
                        _st["arm"] = False
                        super().__setattr__(name, value)
                        raise _err
                    super().__setattr__(name, value)

            guard_5b = _FailCommitGuardPublish(verifier, snap_pins, snap_epoch)
            with pytest.raises(type(pub_err)) as exc_5b:
                with guard_5b:
                    pass
            assert exc_5b.value is pub_err, tag
            assert _other_thread_can_acquire(verifier._policy_commit_lock) is True, tag
            assert verifier._policy_inflight == 0, f"{tag}: _policy_inflight={verifier._policy_inflight}"
            assert guard_5b._entered is False, tag
            # Subsequent checked commit succeeds cleanly:
            with verifier._policy_commit_guard(snap_pins, snap_epoch):
                pass

        # ---- 5C: interrupt on line 1 of `_PolicyCommitGuard.__exit__` ----
        ki_5c = _FrozenKeyboardInterrupt("m5-5c-exit-head-ki")
        st_5c = {"arm": False, "fired": False}
        prev_trace_5c = sys.gettrace()

        def _trace_5c(frame, event, arg):
            if (
                st_5c["arm"]
                and not st_5c["fired"]
                and event == "line"
                and frame.f_code.co_name == "__exit__"
                and isinstance(frame.f_locals.get("self"), G.GateVerifier._PolicyCommitGuard)
            ):
                st_5c["fired"] = True
                st_5c["arm"] = False
                sys.settrace(prev_trace_5c)
                raise ki_5c
            return _trace_5c

        guard_5c = verifier._policy_commit_guard(snap_pins, snap_epoch)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_5c:
                with guard_5c:
                    st_5c["arm"] = True
                    sys.settrace(_trace_5c)
            assert exc_5c.value is ki_5c
            assert st_5c["fired"] is True
            assert _other_thread_can_acquire(verifier._policy_commit_lock) is True
            assert verifier._policy_inflight == 0
            assert guard_5c._entered is False
        finally:
            sys.settrace(prev_trace_5c)
    finally:
        verifier.close()


def test_mustfail_restart_r1_m6_store_file_lock_exit_head(tmp_path, monkeypatch):
    """F6 (R1 M2): interrupting `_StoreFileLock.__exit__` on its VERY FIRST line MUST still disarm
    `self._*`, unregister `fd` from `_LIVE_TRANSIENT_LOCK_FDS`, close `fd` ONCE (`EBADF`), and
    release the exclusive flock BEFORE fixture cleanup. On untouched r1bd, lines 1486-1499 precede
    the `try:` block so a line-1 interrupt leaves `fd` open and the lock stuck busy."""
    w = _subdir(tmp_path, "r1_m6_exit_head")
    p_m6 = w / "m6_exit_head.json"
    real_close = os.close

    for body_tag, body_err in (
        ("normal", None),
        ("oe", RuntimeError("m6-body-oe")),
        ("fe", _FrozenPrimaryError("m6-body-fe")),
    ):
        ki_head = _FrozenKeyboardInterrupt(f"m6-exit-head-ki-{body_tag}")
        st_m6 = {"fd": None, "arm": False, "fired": False, "close_calls": 0}
        prev_trace = sys.gettrace()

        def spy_close_m6(fd, _st=st_m6):
            if fd == _st["fd"]:
                _st["close_calls"] += 1
            return real_close(fd)

        def _trace_m6(frame, event, arg, _st=st_m6, _ki=ki_head, _prev=prev_trace):
            if (
                _st["arm"]
                and not _st["fired"]
                and event == "line"
                and frame.f_code.co_name == "__exit__"
                and isinstance(frame.f_locals.get("self"), G._StoreFileLock)
            ):
                _st["fired"] = True
                _st["arm"] = False
                sys.settrace(_prev)
                raise _ki
            return _trace_m6

        lock_m6 = G._store_file_lock(p_m6, timeout=0.2)
        monkeypatch.setattr(os, "close", spy_close_m6)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_m6:
                with lock_m6:
                    st_m6["fd"] = lock_m6._fd
                    assert isinstance(st_m6["fd"], int)
                    st_m6["arm"] = True
                    sys.settrace(_trace_m6)
                    if body_err is not None:
                        raise body_err
            assert exc_m6.value is ki_head, body_tag
            assert st_m6["fired"] is True, body_tag
            assert st_m6["close_calls"] == 1, f"{body_tag}: close_calls={st_m6['close_calls']}"
            assert lock_m6._fd is None and lock_m6._locked is False, body_tag
            assert lock_m6._lock_path is None and lock_m6._lock_pid is None, body_tag
            assert st_m6["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS, body_tag
            # OS-level EBADF AND flock re-acquisition BEFORE fixture cleanup:
            _assert_fd_closed(st_m6["fd"])
            with G._store_file_lock(p_m6, timeout=0.05):
                pass
        finally:
            sys.settrace(prev_trace)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_m6["fd"], int):
                G._LIVE_TRANSIENT_LOCK_FDS.discard(st_m6["fd"])
                G._DEFERRED_TRANSIENT_LOCK_FDS.discard(st_m6["fd"])
                try:
                    os.fstat(st_m6["fd"])
                except OSError:
                    pass
                else:
                    real_close(st_m6["fd"])


def test_mustfail_restart_r1_low_real_fallback_close_discriminator(tmp_path, monkeypatch):
    """R2 Low: discriminator reaching the REAL `finally: if not open_completed ...` fallback in
    `_StoreFileLock.__enter__`. Interrupting `except Exception:` before `os.close(fd)` is entered
    MUST reach the real fallback, execute the single `os.close(fd)` (even when the fallback close
    itself raises `_FrozenKeyboardInterrupt`), leave `fd` closed (`EBADF`) and unregistered, and
    release `_FORK_LOCK`. On untouched r1bd, `fd = None` ran before `_OneShotCloser`, so the
    fallback was skipped and `fd` leaked open."""
    w = _subdir(tmp_path, "r1_low_real_fallback")
    p_fb = w / "real_fallback.json"
    lp_fb = os.fspath(w / ".real_fallback.json.lock")
    real_open = os.open
    real_close = os.close
    real_getpid = os.getpid
    real_fmt = G._format_safe_io_error

    real_rlock = threading.RLock()
    ki_pre = _FrozenKeyboardInterrupt("low-pre-close-except-ki")
    ki_fb_close = _FrozenKeyboardInterrupt("low-real-fallback-close-ki")
    st = {
        "fd": None,
        "arm_getpid": False,
        "arm_trace": False,
        "fired_pre": False,
        "close_calls": 0,
        "closed": False,
    }
    prev_trace = sys.gettrace()

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        if os.fspath(p) == lp_fb and st["fd"] is None:
            st["fd"] = fd
            st["arm_getpid"] = True
        return fd

    def spy_getpid():
        if st["arm_getpid"]:
            st["arm_getpid"] = False
            raise RuntimeError("low-getpid-boom")
        return real_getpid()

    def spy_fmt(exc, name, *a, **kw):
        res = real_fmt(exc, name, *a, **kw)
        if name == ".real_fallback.json.lock":
            st["arm_trace"] = True
        return res

    def _trace_fb(frame, event, arg):
        if st["arm_trace"] and not st["fired_pre"] and event == "line" and frame.f_code.co_name == "__enter__":
            cond_r1bd = "err" in frame.f_locals and frame.f_locals.get("fd") is None
            cond_cand = "err" in frame.f_locals and "eff_closer" in frame.f_locals
            if cond_r1bd or cond_cand:
                st["fired_pre"] = True
                st["arm_trace"] = False
                sys.settrace(prev_trace)
                raise ki_pre
        return _trace_fb

    def spy_close(fd):
        if fd == st["fd"]:
            st["close_calls"] += 1
            st["closed"] = True
            real_close(fd)
            raise ki_fb_close
        return real_close(fd)

    monkeypatch.setattr(G, "_FORK_LOCK", real_rlock)
    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "getpid", spy_getpid)
    monkeypatch.setattr(G, "_format_safe_io_error", spy_fmt)
    monkeypatch.setattr(os, "close", spy_close)
    sys.settrace(_trace_fb)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_fb:
            with G._store_file_lock(p_fb):
                pass
        assert st["fired_pre"] is True
        # Real fallback ran `spy_close`, which raised `ki_fb_close` (replacing `ki_pre`):
        assert exc_fb.value is ki_fb_close
        assert st["close_calls"] == 1
        assert st["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS
        _assert_fd_closed(st["fd"])
        assert _other_thread_can_acquire(real_rlock) is True
    finally:
        sys.settrace(prev_trace)
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "getpid", real_getpid)
        monkeypatch.setattr(G, "_format_safe_io_error", real_fmt)
        monkeypatch.setattr(os, "close", real_close)
        if isinstance(st["fd"], int) and not st["closed"]:
            real_close(st["fd"])
        G._LIVE_TRANSIENT_LOCK_FDS.discard(st["fd"])
