"""Must-fail regression tests for core fix round r1ay (non-mutating class-based store locks
and enclosing guards across frozen Exception / frozen KeyboardInterrupt / frozen SystemExit
subclasses, before and after commit, plus pre-commit interrupt .tmp / .uncertain cleanup).

Dedicated must-fail tests proving that:
1. Public `FenceStore.save_route` (both in-memory and file-backed) never replaces a frozen
   `Exception`, frozen `GateRefused`, frozen `KeyboardInterrupt`, or frozen `SystemExit`
   (including `slots=True`) with `FrozenInstanceError` / `TypeError` or `"durable gate store
   lock failed"` across `_store_file_lock`, `_scoped_commit_guard`, and `_DeferredLockGuard`,
   both before and after the commit lands; pre-commit interrupts clean `.tmp` and clear a clean
   store's `.uncertain` marker, while post-commit interrupts keep `.uncertain` fail-closed.
2. Journal (`compact_stop_journal` unlink/rewrite, `append_stop_journal`, `load_stop_journal`)
   and retirement (`save_retired_proof`, `rollback_retired_proof`, `clear_retired_proof_prev`,
   `VersionStore.retire_head_floor`) preserve frozen exceptions and frozen interrupts intact
   before and after commit and never leave `.tmp` or false `.uncertain` on pre-commit interrupt.
3. `GateVerifier` stop (`submit`), clear (`complete_clear`), retirement (`retire_route`),
   recovery (`recover_version_store`), reconcile (`reconcile`, `_admit_head_stop`), reload
   (`_load_fence_store`), and `_policy_commit_guard` preserve frozen exceptions and interrupts
   through class-based `_policy_op_guard` / `_policy_commit_guard`, leaving inflight counters
   at 0 and all locks released.
4. Every other `VersionStore` and `FenceStore` save/commit entry (`init`, `ensure_durable`,
   `bind_fence_marker`, `record_recovery_floor`, `record_public_floor`, `record_head_floor`,
   `record_head_floors`, `raise_to`, `bind_enforcer_id`, `bind_version_marker`,
   `rebind_version_marker`, `append_reconcile_log`) and direct lock/guard/store `__exit__`
   paths preserve frozen primary failures and attach cleanup errors best-effort without
   mutating frozen exceptions.

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

from dataclasses import dataclass
import errno
import fcntl
import json
import logging
import os
from pathlib import Path
import stat
import threading

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import Head, KEY_A, KEY_B, NOW, PublicRecords, rec, scope, verify
from tests.test_core_r1aj_fixes import _close_if_supported
from tests.test_core_r1s_fixes import _setup_open_r1_r2


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass(frozen=True)
class _FrozenPrimaryError(Exception):
    detail: str


@dataclass(frozen=True, slots=True)
class _FrozenSlotsError(Exception):
    detail: str


@dataclass(frozen=True)
class _FrozenGateRefused(G.GateRefused):
    detail: str


@dataclass(frozen=True)
class _FrozenKeyboardInterrupt(KeyboardInterrupt):
    detail: str


@dataclass(frozen=True, slots=True)
class _FrozenSlotsKeyboardInterrupt(KeyboardInterrupt):
    detail: str


@dataclass(frozen=True)
class _FrozenSystemExit(SystemExit):
    detail: str


@dataclass(frozen=True, slots=True)
class _FrozenSlotsSystemExit(SystemExit):
    detail: str


class _RaisingMutexGuard:
    """Mutual-exclusion guard whose `__exit__` releases `lock` and raises `exit_error`."""

    def __init__(self, lock: threading.Lock, exit_error: BaseException) -> None:
        self._lock = lock
        self._exit_error = exit_error
        self.entered = 0
        self.exited = 0

    def __enter__(self) -> None:
        assert self._lock.acquire(blocking=False)
        self.entered += 1

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.exited += 1
        self._lock.release()
        raise self._exit_error


class _PlainMutexGuard:
    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self.entered = 0
        self.exited = 0

    def __enter__(self) -> None:
        assert self._lock.acquire(blocking=False)
        self.entered += 1

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.exited += 1
        self._lock.release()
        return False


def _make_stop_and_clear(prefix: str, route: str = "R1", ver: int = 2):
    stop = rec(
        ver,
        "revoke",
        scope(routes=(route,), acts=()),
        keys=(KEY_A,),
        route=route,
        rid=f"{prefix}-s",
    )
    h = G.record_hash(stop)
    clr = rec(
        ver,
        "open",
        scope(routes=(route,), limit=80),
        keys=(KEY_A, KEY_B),
        route=route,
        rid=f"{prefix}-clr",
        cleared=(h,),
    )
    return stop, h, clr


def _make_verifier(tmp_path: Path, name: str):
    w = _subdir(tmp_path, name)
    g, pub, head, vp, fp, vs, fs, _vd, _fd = _setup_open_r1_r2(w)
    return g, vs, fs, vp, fp, pub, head, w


class _LogCapture(logging.Handler):
    """Minimal logging handler to inspect `gate_rv._LOG` error messages without pytest fixtures."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _arm_post_replace_dir_fsync_fault(
    monkeypatch,
    target_path: Path,
    fsync_err: BaseException,
    *,
    close_err: BaseException | None = None,
    match_payload=None,
):
    """Spy on os.replace/os.open/os.fsync/os.close so the ENTIRE real write path executes unmodified
    and `fsync_err` fires ONLY AFTER `os.replace(..., target_path)` has actually landed on disk
    (optionally matching `match_payload(decoded_json)`), followed by `os.close(dir_fd)` raising
    `close_err` (default EIO, closing the real OS descriptor first so nothing leaks)."""
    real_replace = os.replace
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    eff_close_err = close_err if close_err is not None else OSError(errno.EIO, "dir close EIO")
    state = {
        "replaced": False,
        "dir_fds": set(),
        "faulted": False,
        "fsync_faulted": False,
        "close_faulted": False,
    }
    target_str = os.fspath(target_path)
    parent_str = os.fspath(target_path.parent)

    def spy_replace(src, dst, *a, **kw):
        res = real_replace(src, dst, *a, **kw)
        if os.fspath(dst) == target_str:
            if match_payload is None or match_payload(json.loads(Path(dst).read_text(encoding="utf-8"))):
                state["replaced"] = True
        return res

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        if state["replaced"] and not state["fsync_faulted"] and os.fspath(p) == parent_str:
            state["dir_fds"].add(fd)
        return fd

    def spy_fsync(fd):
        if fd in state["dir_fds"] and not state["fsync_faulted"]:
            state["faulted"] = True
            state["fsync_faulted"] = True
            raise fsync_err
        return real_fsync(fd)

    def spy_close(fd):
        if fd in state["dir_fds"]:
            state["dir_fds"].discard(fd)
            if state["fsync_faulted"] and not state["close_faulted"]:
                state["close_faulted"] = True
                real_close(fd)
                raise eff_close_err
        return real_close(fd)

    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "close", spy_close)

    def restore():
        monkeypatch.setattr(os, "replace", real_replace)
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "fsync", real_fsync)
        monkeypatch.setattr(os, "close", real_close)

    return state, restore


def _arm_post_write_journal_fsync_fault(
    monkeypatch,
    jpath: Path,
    fsync_err: BaseException,
    *,
    close_err: BaseException | None = None,
):
    """Spy on os.open/os.write/os.fsync/os.close so journal append bytes ACTUALLY land via
    `os.write` before `fsync_err` fires at `os.fsync(fd)`, followed by `os.close(fd)` raising
    `close_err` (default EIO, closing the real OS descriptor first)."""
    real_open = os.open
    real_write = os.write
    real_fsync = os.fsync
    real_close = os.close
    eff_close_err = close_err if close_err is not None else OSError(errno.EIO, "journal close EIO")
    state = {
        "jfds": set(),
        "written": False,
        "faulted": False,
        "fsync_faulted": False,
        "close_faulted": False,
    }
    jpath_str = os.fspath(jpath)

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        if os.fspath(p) == jpath_str and (flags & os.O_APPEND):
            state["jfds"].add(fd)
        return fd

    def spy_write(fd, data):
        n = real_write(fd, data)
        if fd in state["jfds"] and n > 0:
            state["written"] = True
        return n

    def spy_fsync(fd):
        if fd in state["jfds"] and state["written"] and not state["fsync_faulted"]:
            state["faulted"] = True
            state["fsync_faulted"] = True
            raise fsync_err
        return real_fsync(fd)

    def spy_close(fd):
        if fd in state["jfds"]:
            state["jfds"].discard(fd)
            if state["fsync_faulted"] and not state["close_faulted"]:
                state["close_faulted"] = True
                real_close(fd)
                raise eff_close_err
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "write", spy_write)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "close", spy_close)

    def restore():
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "write", real_write)
        monkeypatch.setattr(os, "fsync", real_fsync)
        monkeypatch.setattr(os, "close", real_close)

    return state, restore


def _arm_barrier_dir_fsync_fault(
    monkeypatch,
    target_path: Path,
    fsync_err: BaseException,
    *,
    close_err: BaseException | None = None,
):
    """Spy on os.open/os.fsync/os.close for `_fsync_path_and_parent`: lets file `os.fsync(file_fd)`
    succeed through the real barrier, then raises `fsync_err` on parent-dir `os.fsync(dir_fd)` and
    `close_err` (default EIO) on `os.close(dir_fd)`."""
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    eff_close_err = close_err if close_err is not None else OSError(errno.EIO, "barrier dir close EIO")
    state = {
        "file_fds": set(),
        "dir_fds": set(),
        "file_synced": False,
        "faulted": False,
        "fsync_faulted": False,
        "close_faulted": False,
    }
    target_str = os.fspath(target_path)
    parent_str = os.fspath(target_path.parent)

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        sp = os.fspath(p)
        if sp == target_str:
            state["file_fds"].add(fd)
        elif state["file_synced"] and not state["fsync_faulted"] and sp == parent_str:
            state["dir_fds"].add(fd)
        return fd

    def spy_fsync(fd):
        if fd in state["file_fds"]:
            state["file_fds"].discard(fd)
            res = real_fsync(fd)
            state["file_synced"] = True
            return res
        if fd in state["dir_fds"] and not state["fsync_faulted"]:
            state["faulted"] = True
            state["fsync_faulted"] = True
            raise fsync_err
        return real_fsync(fd)

    def spy_close(fd):
        state["file_fds"].discard(fd)
        if fd in state["dir_fds"]:
            state["dir_fds"].discard(fd)
            if state["fsync_faulted"] and not state["close_faulted"]:
                state["close_faulted"] = True
                real_close(fd)
                raise eff_close_err
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "close", spy_close)

    def restore():
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "fsync", real_fsync)
        monkeypatch.setattr(os, "close", real_close)

    return state, restore


def _reuse_fd_with_devnull(fd: int, real_open, real_close) -> int:
    """Deterministically bind the just-closed integer `fd` to an unrelated `/dev/null` open file
    description WITHOUT ever calling `dup2` over an unknown open descriptor. Uses POSIX
    `fcntl.F_DUPFD` (lowest unused fd >= `fd`, never clobbering an existing fd) and fails test
    setup cleanly if `fd` is already occupied."""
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
            f"fd-reuse fixture setup failed: expected unused fd {fd}, F_DUPFD returned {dup_fd}"
        )
    return dup_fd


def _assert_unrelated_devnull_alive(fd: int) -> None:
    """Assert the unrelated `/dev/null` descriptor at `fd` is still open and matches `/dev/null`'s
    character-device identity (`S_ISCHR` and `st_rdev`)."""
    st = os.fstat(fd)
    devnull_st = os.stat(os.devnull)
    assert stat.S_ISCHR(st.st_mode)
    assert st.st_rdev == devnull_st.st_rdev


def _arm_post_memory_store_lock_exit_fault(
    monkeypatch,
    target_path: Path,
    unlock_err: BaseException,
    *,
    close_interrupt: BaseException | None = None,
    match_payload=None,
    arm_on_fsync: bool = False,
):
    """Spy on os.open/os.replace/os.fsync/fcntl.flock/os.close so the ENTIRE real write or
    fsync-barrier path AND the store's subsequent in-memory cache assignment (`self._highest = ...`,
    `self._data = ...`, `self._durability_uncertain = False`, etc.) ALL complete cleanly before
    faulting `_store_file_lock(target_path).__exit__` during `LOCK_UN` with `unlock_err` AND
    simulating a post-kernel-close interrupt on `os.close(lock_fd)`: closes `lock_fd` ONCE,
    reuses the exact fd number via `/dev/null`, and raises `close_interrupt` (so r1bc calls
    `os.close` once and leaves `/dev/null` untouched while r1bb retries `os.close` and destroys
    the unrelated `/dev/null` descriptor)."""
    real_open = os.open
    real_replace = os.replace
    real_fsync = os.fsync
    real_flock = fcntl.flock
    real_close = os.close
    lock_path_str = os.fspath(target_path.parent / f".{target_path.name}.lock")
    target_str = os.fspath(target_path)
    if close_interrupt is not None:
        eff_close_int = close_interrupt
    elif isinstance(unlock_err, Exception):
        eff_close_int = _FrozenSlotsError("lock-fd-close-non-oserror")
    else:
        eff_close_int = _FrozenSlotsKeyboardInterrupt("lock-fd-close-interrupt")
    state = {
        "lock_fds": set(),
        "target_fds": set(),
        "committed": False,
        "faulted_fd": None,
        "unlock_faulted": False,
        "close_calls": 0,
        "close_interrupted": False,
        "fd_closed_once": False,
        "reused_fd": None,
        "reused_fd_closed_by_retry": False,
    }

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        sp = os.fspath(p)
        if sp == lock_path_str:
            state["lock_fds"].add(fd)
        elif arm_on_fsync and sp == target_str:
            state["target_fds"].add(fd)
        return fd

    def spy_replace(src, dst, *a, **kw):
        res = real_replace(src, dst, *a, **kw)
        if not arm_on_fsync and os.fspath(dst) == target_str:
            if match_payload is None or match_payload(json.loads(Path(dst).read_text(encoding="utf-8"))):
                state["committed"] = True
        return res

    def spy_fsync(fd):
        res = real_fsync(fd)
        if arm_on_fsync and fd in state["target_fds"]:
            state["committed"] = True
        return res

    def spy_flock(fd, op):
        if (
            op == fcntl.LOCK_UN
            and fd in state["lock_fds"]
            and state["committed"]
            and not state["unlock_faulted"]
        ):
            state["unlock_faulted"] = True
            state["faulted_fd"] = fd
            raise unlock_err
        return real_flock(fd, op)

    def spy_close(fd):
        state["target_fds"].discard(fd)
        if fd == state["faulted_fd"]:
            state["close_calls"] += 1
            if not state["close_interrupted"]:
                state["close_interrupted"] = True
                state["lock_fds"].discard(fd)
                real_close(fd)
                state["fd_closed_once"] = True
                state["reused_fd"] = _reuse_fd_with_devnull(fd, real_open, real_close)
                raise eff_close_int
            if fd == state["reused_fd"]:
                state["reused_fd_closed_by_retry"] = True
            return real_close(fd)
        state["lock_fds"].discard(fd)
        return real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(fcntl, "flock", spy_flock)
    monkeypatch.setattr(os, "close", spy_close)

    def restore():
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "replace", real_replace)
        monkeypatch.setattr(os, "fsync", real_fsync)
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)
        if state["reused_fd"] is not None and not state["reused_fd_closed_by_retry"]:
            rfd = state["reused_fd"]
            state["reused_fd"] = None
            real_close(rfd)
        elif state["faulted_fd"] is not None and not state["fd_closed_once"]:
            ffd = state["faulted_fd"]
            state["fd_closed_once"] = True
            real_close(ffd)

    return state, restore


def _assert_fd_closed(fd: int) -> None:
    """Assert `fd` is closed at the OS level (`os.fstat(fd)` raises `EBADF`)."""
    with pytest.raises(OSError) as exc_fd:
        os.fstat(fd)
    assert exc_fd.value.errno == errno.EBADF


def test_mustfail_r1ay_save_route_frozen_exceptions_and_interrupts(tmp_path):
    """r1ay (MUST FAIL on core-r1ax): public `FenceStore.save_route` (in-memory & file-backed)
    preserves frozen Exception, frozen GateRefused, frozen KeyboardInterrupt, and frozen
    SystemExit (including slots=True) both before and after commit lands, releasing locks and
    cleaning .tmp + clean .uncertain on pre-commit interrupt while keeping .uncertain fail-closed
    on post-commit interrupt."""
    s1, h1, clr1 = _make_stop_and_clear("ay-sr")

    # 1A (R2 exact repro): in-memory save_route, pre-commit frozen Exception from authority_check
    # while mutex is held + frozen Exception from guard __exit__.
    fs_mem = G.FenceStore()
    fs_mem.save_route(
        "R1",
        {h1: G._Admitted(s1, h1, True)},
        {h1},
        {},
        spent_proofs={h1: clr1},
        verified_spent=set(),
    )
    primary_1a = _FrozenPrimaryError("auth-check-boom-in-guard")
    exit_1a = _FrozenSlotsError("guard-exit-boom")
    mu_1a = threading.Lock()
    guard_1a = _RaisingMutexGuard(mu_1a, exit_1a)
    calls_1a = {"n": 0}

    def auth_1a() -> bool:
        calls_1a["n"] += 1
        if calls_1a["n"] <= 2:
            return True
        raise primary_1a

    with pytest.raises(_FrozenPrimaryError) as exc_1a:
        fs_mem.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent={h1},
            authority_check=auth_1a,
            commit_guard=lambda: guard_1a,
        )
    assert exc_1a.value is primary_1a
    assert guard_1a.entered == 1 and guard_1a.exited == 1
    assert mu_1a.acquire(blocking=False)
    mu_1a.release()
    assert h1 in fs_mem.load_all()["R1"][0]

    # 1B (R2 exact repro): in-memory save_route, post-commit frozen KeyboardInterrupt AND frozen
    # slots=True SystemExit raised by guard __exit__ AFTER in-memory `_data = raw` landed.
    mu_1b_ki = threading.Lock()
    ki_post_mem = _FrozenKeyboardInterrupt("post-commit-ki-mem")
    guard_1b_ki = _RaisingMutexGuard(mu_1b_ki, ki_post_mem)
    with pytest.raises(_FrozenKeyboardInterrupt) as exc_1b_ki:
        fs_mem.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent={h1},
            authority_check=lambda: True,
            commit_guard=lambda: guard_1b_ki,
        )
    assert exc_1b_ki.value is ki_post_mem
    assert mu_1b_ki.acquire(blocking=False)
    mu_1b_ki.release()
    assert fs_mem.load_all()["R1"][0] == {}

    s2, h2, clr2 = _make_stop_and_clear("ay-sr2", ver=3)
    fs_mem.save_route(
        "R1",
        {h2: G._Admitted(s2, h2, True)},
        {h1, h2},
        {},
        spent_proofs={h1: clr1, h2: clr2},
        verified_spent=set(),
    )
    mu_1b_se = threading.Lock()
    se_post_mem = _FrozenSlotsSystemExit("post-commit-se-mem")
    guard_1b_se = _RaisingMutexGuard(mu_1b_se, se_post_mem)
    with pytest.raises(_FrozenSlotsSystemExit) as exc_1b_se:
        fs_mem.save_route(
            "R1",
            {},
            {h1, h2},
            {},
            spent_proofs={h1: clr1, h2: clr2},
            verified_spent={h2},
            authority_check=lambda: True,
            commit_guard=lambda: guard_1b_se,
        )
    assert exc_1b_se.value is se_post_mem
    assert mu_1b_se.acquire(blocking=False)
    mu_1b_se.release()
    assert fs_mem.load_all()["R1"][0] == {}

    # 1C-1E: File-backed save_route.
    w = _subdir(tmp_path, "sr_file")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        fs.save_route(
            "R1",
            {h1: G._Admitted(s1, h1, True)},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        assert fs.durability_uncertain is False

        # 1C-i: pre-commit frozen Exception from stale_check inside _store_file_lock(fp).
        stale_err = _FrozenPrimaryError("stale-check-frozen")
        with pytest.raises(_FrozenPrimaryError) as exc_1ci:
            fs.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                stale_check=lambda: (_ for _ in ()).throw(stale_err),
            )
        assert exc_1ci.value is stale_err

        # 1C-ii: pre-commit frozen GateRefused subclass from authority_check inside _store_file_lock(fp).
        gr_err = _FrozenGateRefused("frozen-gate-refused")
        with pytest.raises(_FrozenGateRefused) as exc_1cii:
            fs.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                authority_check=lambda: (_ for _ in ()).throw(gr_err),
                commit_guard=lambda: _PlainMutexGuard(threading.Lock()),
            )
        assert exc_1cii.value is gr_err

        # 1D: pre-commit frozen KeyboardInterrupt & SystemExit from guard __exit__ on revocation
        # (also closes R1 Low: NO .tmp left behind and clean store .uncertain marker cleared!).
        for label, pre_int in (
            ("ki", _FrozenKeyboardInterrupt("pre-commit-ki-file")),
            ("se", _FrozenSystemExit("pre-commit-se-file")),
        ):
            mu_d = threading.Lock()
            guard_d = _RaisingMutexGuard(mu_d, pre_int)
            calls_d = {"n": 0}

            def auth_d(_c=calls_d) -> bool:
                _c["n"] += 1
                return _c["n"] <= 2

            with pytest.raises(type(pre_int)) as exc_d:
                fs.save_route(
                    "R1",
                    {},
                    {h1},
                    {},
                    spent_proofs={h1: clr1},
                    verified_spent={h1},
                    authority_check=auth_d,
                    commit_guard=lambda _g=guard_d: _g,
                )
            assert exc_d.value is pre_int, label
            assert mu_d.acquire(blocking=False)
            mu_d.release()
            assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == [], label
            assert fs.durability_uncertain is False, label
            assert G._marker_uncertain_on_disk(fp) is False, label
            assert h1 in fs.load_all()["R1"][0], label

        # 1E: post-commit frozen KeyboardInterrupt & slots SystemExit from guard __exit__ AFTER
        # os.replace landed -> exact interrupt preserved, NO .tmp, .uncertain=True fail-closed.
        mu_e1 = threading.Lock()
        ki_post_file = _FrozenKeyboardInterrupt("post-commit-ki-file")
        guard_e1 = _RaisingMutexGuard(mu_e1, ki_post_file)
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_e1:
            fs.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                authority_check=lambda: True,
                commit_guard=lambda: guard_e1,
            )
        assert exc_e1.value is ki_post_file
        assert mu_e1.acquire(blocking=False)
        mu_e1.release()
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
        assert fs.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp) is True
        fs.ensure_durable()
        assert fs.durability_uncertain is False

        fs.save_route(
            "R1",
            {h2: G._Admitted(s2, h2, True)},
            {h1, h2},
            {},
            spent_proofs={h1: clr1, h2: clr2},
            verified_spent=set(),
        )
        mu_e2 = threading.Lock()
        se_post_file = _FrozenSlotsSystemExit("post-commit-se-file")
        guard_e2 = _RaisingMutexGuard(mu_e2, se_post_file)
        with pytest.raises(_FrozenSlotsSystemExit) as exc_e2:
            fs.save_route(
                "R1",
                {},
                {h1, h2},
                {},
                spent_proofs={h1: clr1, h2: clr2},
                verified_spent={h2},
                authority_check=lambda: True,
                commit_guard=lambda: guard_e2,
            )
        assert exc_e2.value is se_post_file
        assert fs.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp) is True
    finally:
        _close_if_supported(fs)


def test_mustfail_r1ay_journal_and_retirement_frozen_paths(tmp_path, monkeypatch):
    """r1ay (MUST FAIL on core-r1ax): journal (`compact_stop_journal` unlink/rewrite,
    `append_stop_journal`, `load_stop_journal`) and retirement (`save_retired_proof`,
    `rollback_retired_proof`, `clear_retired_proof_prev`, `VersionStore.retire_head_floor`)
    preserve frozen exceptions/interrupts before and after commit and clean pre-commit .tmp/.uncertain."""
    s1, h1, clr1 = _make_stop_and_clear("ay-jr1", route="R1", ver=2)
    s2, h2, clr2 = _make_stop_and_clear("ay-jr2", route="R2", ver=2)
    w = _subdir(tmp_path, "journal_retire")
    fp = w / "e2.f"
    vp = w / "e2.v"
    fs = G.FenceStore.init(fp)
    vs = G.VersionStore.init(vp)
    try:
        fs.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        assert fs.append_stop_journal(s1, base_known=True) is True
        jpath = G._stop_journal_path(fp)

        # 2A-i: compact_stop_journal pre-commit frozen Exception at authority_check (not wrapped as lock error).
        auth_err = _FrozenPrimaryError("compact-auth-frozen")
        with pytest.raises(_FrozenPrimaryError) as exc_2ai:
            fs.compact_stop_journal(
                verified_spent_by_route={"R1": {h1}},
                verified_spent_proofs_by_route={"R1": {h1: clr1}},
                authority_check=lambda: (_ for _ in ()).throw(auth_err),
                commit_guard=lambda: _PlainMutexGuard(threading.Lock()),
            )
        assert exc_2ai.value is auth_err
        assert jpath.exists()

        # 2A-ii: compact_stop_journal unlink post-commit frozen KeyboardInterrupt from guard __exit__.
        mu_u = threading.Lock()
        ki_u = _FrozenKeyboardInterrupt("compact-unlink-post-ki")
        guard_u = _RaisingMutexGuard(mu_u, ki_u)
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2aii:
            fs.compact_stop_journal(
                verified_spent_by_route={"R1": {h1}},
                verified_spent_proofs_by_route={"R1": {h1: clr1}},
                authority_check=lambda: True,
                commit_guard=lambda: guard_u,
            )
        assert exc_2aii.value is ki_u
        assert not jpath.exists()

        # 2A-iii: compact_stop_journal rewrite pre-commit frozen SystemExit on revocation -> .tmp cleaned!
        assert fs.append_stop_journal(s1, base_known=True) is True
        assert fs.append_stop_journal(s2, base_known=True) is True
        j_before = jpath.read_bytes()
        mu_rw_pre = threading.Lock()
        se_rw_pre = _FrozenSystemExit("compact-rewrite-pre-se")
        guard_rw_pre = _RaisingMutexGuard(mu_rw_pre, se_rw_pre)
        calls_rw = {"n": 0}

        def auth_rw() -> bool:
            calls_rw["n"] += 1
            return calls_rw["n"] <= 3

        with pytest.raises(_FrozenSystemExit) as exc_2aiii:
            fs.compact_stop_journal(
                verified_spent_by_route={"R1": {h1}},
                verified_spent_proofs_by_route={"R1": {h1: clr1}},
                authority_check=auth_rw,
                commit_guard=lambda: guard_rw_pre,
            )
        assert exc_2aiii.value is se_rw_pre
        assert jpath.read_bytes() == j_before
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []

        # 2A-iv: compact_stop_journal rewrite post-commit frozen slots KeyboardInterrupt.
        mu_rw_post = threading.Lock()
        ki_rw_post = _FrozenSlotsKeyboardInterrupt("compact-rewrite-post-ki")
        guard_rw_post = _RaisingMutexGuard(mu_rw_post, ki_rw_post)
        with pytest.raises(_FrozenSlotsKeyboardInterrupt) as exc_2aiv:
            fs.compact_stop_journal(
                verified_spent_by_route={"R1": {h1}},
                verified_spent_proofs_by_route={"R1": {h1: clr1}},
                authority_check=lambda: True,
                commit_guard=lambda: guard_rw_post,
            )
        assert exc_2aiv.value is ki_rw_post
        assert len(fs.load_stop_journal()) == 1

        # 2B: append_stop_journal faults AFTER real os.write lands bytes on disk (frozen KI,
        # frozen slots SystemExit, AND ordinary frozen Exception — each combined with os.close EIO
        # so core-r1ay fails by replacing primary with OSError / swallowing interrupts as False);
        # load_stop_journal is read-only (post-commit N/A) and faults during read under lock.
        s3, h3, _clr3 = _make_stop_and_clear("ay-jr3", route="R1", ver=3)
        s4, h4, _clr4 = _make_stop_and_clear("ay-jr4", route="R1", ver=4)
        for j_err, rec_to_append, h_expected in (
            (_FrozenKeyboardInterrupt("journal-append-post-ki"), s3, h3),
            (_FrozenSlotsSystemExit("journal-append-post-se"), s1, h1),
        ):
            j_state, j_restore = _arm_post_write_journal_fsync_fault(monkeypatch, jpath, j_err)
            try:
                with pytest.raises(type(j_err)) as exc_2ba:
                    fs.append_stop_journal(rec_to_append, base_known=True)
                assert exc_2ba.value is j_err
                assert (
                    j_state["written"] is True
                    and j_state["fsync_faulted"] is True
                    and j_state["close_faulted"] is True
                )
                assert h_expected.encode("utf-8") in jpath.read_bytes()
            finally:
                j_restore()

        # Ordinary frozen Exception post-write + close EIO -> returns False and logs original
        # `_FrozenPrimaryError` (NOT replaced by `OSError`).
        fexc_ja = _FrozenPrimaryError("journal-append-post-fexc")
        cap_ja = _LogCapture()
        G._LOG.addHandler(cap_ja)
        j_state_fe, j_restore_fe = _arm_post_write_journal_fsync_fault(monkeypatch, jpath, fexc_ja)
        try:
            assert fs.append_stop_journal(s4, base_known=True) is False
            assert (
                j_state_fe["written"] is True
                and j_state_fe["fsync_faulted"] is True
                and j_state_fe["close_faulted"] is True
            )
            assert h4.encode("utf-8") in jpath.read_bytes()
            assert any("_FrozenPrimaryError" in m for m in cap_ja.messages)
            assert not any("OSError" in m for m in cap_ja.messages)
        finally:
            j_restore_fe()
            G._LOG.removeHandler(cap_ja)

        real_read_bytes = Path.read_bytes
        ki_jl = _FrozenKeyboardInterrupt("journal-read-ki")

        def boom_read_bytes(self_p, *a, **kw):
            if os.fspath(self_p) == os.fspath(jpath):
                raise ki_jl
            return real_read_bytes(self_p, *a, **kw)

        monkeypatch.setattr(Path, "read_bytes", boom_read_bytes)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_2bl:
                fs.load_stop_journal()
            assert exc_2bl.value is ki_jl
        finally:
            monkeypatch.setattr(Path, "read_bytes", real_read_bytes)

        # 2C: save_retired_proof (file-backed with matching spent stop in journal).
        fs.save_route(
            "R2",
            {},
            {h2},
            {},
            spent_proofs={h2: clr2},
            verified_spent=set(),
        )
        ret2 = rec(
            4,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ay-ret-2",
        )
        # 2C-i: pre-commit frozen Exception from authority_check.
        ret_auth_err = _FrozenPrimaryError("ret-auth-frozen")
        with pytest.raises(_FrozenPrimaryError) as exc_2ci:
            fs.save_retired_proof(
                ret2,
                verified_spent={h2},
                verified_spent_proofs={h2: clr2},
                authority_check=lambda: (_ for _ in ()).throw(ret_auth_err),
                commit_guard=lambda: _PlainMutexGuard(threading.Lock()),
            )
        assert exc_2ci.value is ret_auth_err

        # 2C-ii: pre-commit frozen KeyboardInterrupt from guard __exit__ on revocation -> .tmp & .uncertain clean!
        mu_ret_pre = threading.Lock()
        ki_ret_pre = _FrozenKeyboardInterrupt("ret-pre-ki")
        guard_ret_pre = _RaisingMutexGuard(mu_ret_pre, ki_ret_pre)
        calls_rp = {"n": 0}

        def auth_rp() -> bool:
            calls_rp["n"] += 1
            return calls_rp["n"] <= 2

        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2cii:
            fs.save_retired_proof(
                ret2,
                verified_spent={h2},
                verified_spent_proofs={h2: clr2},
                authority_check=auth_rp,
                commit_guard=lambda: guard_ret_pre,
            )
        assert exc_2cii.value is ki_ret_pre
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False

        # 2C-iii: post-commit frozen SystemExit from guard __exit__ after os.replace -> .uncertain=True.
        mu_ret_post = threading.Lock()
        se_ret_post = _FrozenSystemExit("ret-post-se")
        guard_ret_post = _RaisingMutexGuard(mu_ret_post, se_ret_post)
        with pytest.raises(_FrozenSystemExit) as exc_2ciii:
            fs.save_retired_proof(
                ret2,
                verified_spent={h2},
                verified_spent_proofs={h2: clr2},
                authority_check=lambda: True,
                commit_guard=lambda: guard_ret_post,
            )
        assert exc_2ciii.value is se_ret_post
        assert fs.durability_uncertain is True
        fs.ensure_durable()

        # 2D: rollback_retired_proof, clear_retired_proof_prev, VersionStore.retire_head_floor:
        # Phase 1 (post-disk-replace, pre-store-cache update): real write path faults AFTER
        # os.replace lands on disk via dir_fd fsync + os.close EIO (preserves primary & sets
        # `.uncertain=True`; store cache fields are not yet assigned until _write_* returns).
        # Phase 2 (2D-post-mem, MUST FAIL on core-r1ba): real write path completes BOTH os.replace
        # AND in-memory store cache update (`fs._data = raw`, `vs._highest`/`vs._retired_floors`/
        # `vs._head_floors`), then faults `_store_file_lock.__exit__` on LOCK_UN + first os.close
        # -> verifies BOTH in-memory store fields AND disk JSON AND closed lock fd (EBADF).
        # N/A cells: in-memory `save_retired_proof` guarded commit (unreachable; journal authority
        # is only set for file-backed stores); `load_stop_journal` (read-only); `append_stop_journal`
        # / `compact_stop_journal` in-memory `_data` cache mutation (they operate only on `.journal`).
        ret2_v5 = rec(
            5,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ay-ret-5",
        )
        ret2_v6 = rec(
            6,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ay-ret-6",
        )
        fs.save_retired_proof(ret2_v5, verified_spent={h2}, verified_spent_proofs={h2: clr2})

        # Rollback post-replace ordinary frozen Exception + close EIO: GateRefused keeps
        # `_FrozenPrimaryError` (NOT `OSError`), attaches close EIO, lands ret2 on disk.
        fe_rb = _FrozenPrimaryError("rollback-post-fexc")
        rb_fe_st, rb_fe_res = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, fe_rb)
        try:
            with pytest.raises(G.GateRefused) as exc_2d1_fe:
                fs.rollback_retired_proof("R2", G.record_hash(ret2_v5), previous=ret2)
            assert "_FrozenPrimaryError" in str(exc_2d1_fe.value)
            assert "OSError" not in str(exc_2d1_fe.value)
            assert isinstance(exc_2d1_fe.value.__cause__, OSError)
            assert rb_fe_st["replaced"] and rb_fe_st["fsync_faulted"] and rb_fe_st["close_faulted"]
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R2"]["record_id"] == "ay-ret-2"
            assert fs.durability_uncertain is True
        finally:
            rb_fe_res()
        fs.ensure_durable()

        # Rollback post-replace frozen KI + close EIO -> exact KI escapes (r1ay turns into GateRefused).
        fs.save_retired_proof(ret2_v5, verified_spent={h2}, verified_spent_proofs={h2: clr2})
        ki_rb = _FrozenKeyboardInterrupt("rollback-post-ki")
        rb_state, rb_restore = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, ki_rb)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_2d1:
                fs.rollback_retired_proof("R2", G.record_hash(ret2_v5), previous=ret2)
            assert exc_2d1.value is ki_rb
            assert rb_state["replaced"] and rb_state["fsync_faulted"] and rb_state["close_faulted"]
            assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R2"]["record_id"] == "ay-ret-2"
            assert fs.durability_uncertain is True
        finally:
            rb_restore()
        fs.ensure_durable()

        # clear_retired_proof_prev post-replace ordinary frozen Exception + close EIO.
        fs.save_retired_proof(ret2_v5, verified_spent={h2}, verified_spent_proofs={h2: clr2})
        assert "R2" in json.loads(fp.read_text(encoding="utf-8"))["retired_proofs_prev"]
        fe_clr = _FrozenPrimaryError("clear-prev-post-fexc")
        cp_fe_st, cp_fe_res = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, fe_clr)
        try:
            with pytest.raises(G.GateRefused) as exc_2d2_fe:
                fs.clear_retired_proof_prev("R2", G.record_hash(ret2_v5))
            assert "_FrozenPrimaryError" in str(exc_2d2_fe.value)
            assert "OSError" not in str(exc_2d2_fe.value)
            assert isinstance(exc_2d2_fe.value.__cause__, OSError)
            assert cp_fe_st["replaced"] and cp_fe_st["fsync_faulted"] and cp_fe_st["close_faulted"]
            assert "R2" not in json.loads(fp.read_text(encoding="utf-8"))["retired_proofs_prev"]
            assert fs.durability_uncertain is True
        finally:
            cp_fe_res()
        fs.ensure_durable()

        # clear_retired_proof_prev post-replace frozen slots SystemExit + close EIO.
        fs.save_retired_proof(ret2_v6, verified_spent={h2}, verified_spent_proofs={h2: clr2})
        assert "R2" in json.loads(fp.read_text(encoding="utf-8"))["retired_proofs_prev"]
        se_clr = _FrozenSlotsSystemExit("clear-prev-post-se")
        cp_state, cp_restore = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, se_clr)
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_2d2:
                fs.clear_retired_proof_prev("R2", G.record_hash(ret2_v6))
            assert exc_2d2.value is se_clr
            assert cp_state["replaced"] and cp_state["fsync_faulted"] and cp_state["close_faulted"]
            assert "R2" not in json.loads(fp.read_text(encoding="utf-8"))["retired_proofs_prev"]
            assert fs.durability_uncertain is True
        finally:
            cp_restore()
        fs.ensure_durable()

        # VersionStore.retire_head_floor post-replace ordinary frozen Exception + close EIO,
        # then frozen KI + close EIO.
        fe_vs_ret = _FrozenPrimaryError("vs-retire-post-fexc")
        vr_fe_st, vr_fe_res = _arm_post_replace_dir_fsync_fault(monkeypatch, vp, fe_vs_ret)
        try:
            with pytest.raises(G.GateRefused) as exc_2d3_fe:
                vs.retire_head_floor("R2", 5)
            assert "_FrozenPrimaryError" in str(exc_2d3_fe.value)
            assert "OSError" not in str(exc_2d3_fe.value)
            assert isinstance(exc_2d3_fe.value.__cause__, OSError)
            assert vr_fe_st["replaced"] and vr_fe_st["fsync_faulted"] and vr_fe_st["close_faulted"]
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R2"] == 5
            assert vs.durability_uncertain is True
        finally:
            vr_fe_res()
        vs.ensure_durable()

        ki_vs_ret = _FrozenKeyboardInterrupt("vs-retire-post-ki")
        vr_state, vr_restore = _arm_post_replace_dir_fsync_fault(monkeypatch, vp, ki_vs_ret)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_2d3:
                vs.retire_head_floor("R2", 6)
            assert exc_2d3.value is ki_vs_ret
            assert vr_state["replaced"] and vr_state["fsync_faulted"] and vr_state["close_faulted"]
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R2"] == 6
            assert vs.durability_uncertain is True
        finally:
            vr_restore()
        vs.ensure_durable()

        # 2D-post-mem (r1bb Fix 3, MUST FAIL on core-r1ba): true post-memory-publication tests
        # through the REAL write path faulting in `_store_file_lock.__exit__` AFTER BOTH disk
        # replace AND in-memory store field assignment (`fs._data`, `vs._retired_floors`,
        # `vs._highest`, `vs._head_floors`) have landed.
        ret2_v7 = rec(
            7,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ay-ret-7",
        )
        # rollback_retired_proof post-memory publication (asserts fs._data directly, no reload)
        fs.save_retired_proof(ret2_v7, verified_spent={h2}, verified_spent_proofs={h2: clr2})
        ki_rb_pm = _FrozenKeyboardInterrupt("rollback-post-mem-ki")
        st_rb_pm, res_rb_pm = _arm_post_memory_store_lock_exit_fault(monkeypatch, fp, ki_rb_pm)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_rb_pm:
                fs.rollback_retired_proof("R2", G.record_hash(ret2_v7), previous=ret2_v6)
            assert exc_rb_pm.value is ki_rb_pm
            assert st_rb_pm["committed"] and st_rb_pm["unlock_faulted"] and st_rb_pm["close_interrupted"]
            assert st_rb_pm["close_calls"] == 1
            assert st_rb_pm["reused_fd"] == st_rb_pm["faulted_fd"] and not st_rb_pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_rb_pm["reused_fd"])
            assert fs._data["retired_proofs"]["R2"]["record_id"] == "ay-ret-6"
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R2"]["record_id"] == "ay-ret-6"
            assert fs._durability_uncertain is False
        finally:
            res_rb_pm()
        _assert_fd_closed(st_rb_pm["faulted_fd"])
        with G._store_file_lock(fp, timeout=0.05):
            pass

        # clear_retired_proof_prev post-memory publication (asserts fs._data directly)
        fs.save_retired_proof(ret2_v7, verified_spent={h2}, verified_spent_proofs={h2: clr2})
        assert "R2" in fs._data["retired_proofs_prev"]
        se_cp_pm = _FrozenSlotsSystemExit("clear-prev-post-mem-se")
        st_cp_pm, res_cp_pm = _arm_post_memory_store_lock_exit_fault(monkeypatch, fp, se_cp_pm)
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_cp_pm:
                fs.clear_retired_proof_prev("R2", G.record_hash(ret2_v7))
            assert exc_cp_pm.value is se_cp_pm
            assert st_cp_pm["committed"] and st_cp_pm["unlock_faulted"] and st_cp_pm["close_interrupted"]
            assert st_cp_pm["close_calls"] == 1
            assert st_cp_pm["reused_fd"] == st_cp_pm["faulted_fd"] and not st_cp_pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_cp_pm["reused_fd"])
            assert "R2" not in fs._data["retired_proofs_prev"]
            assert "R2" not in json.loads(fp.read_text(encoding="utf-8"))["retired_proofs_prev"]
            assert fs._durability_uncertain is False
        finally:
            res_cp_pm()
        _assert_fd_closed(st_cp_pm["faulted_fd"])
        with G._store_file_lock(fp, timeout=0.05):
            pass

        # VersionStore.retire_head_floor post-memory publication (asserts vs._highest,
        # vs._retired_floors, vs._head_floors directly without calling any disk-sync getter)
        ki_vr_pm = _FrozenKeyboardInterrupt("vs-retire-post-mem-ki")
        st_vr_pm, res_vr_pm = _arm_post_memory_store_lock_exit_fault(monkeypatch, vp, ki_vr_pm)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_vr_pm:
                vs.retire_head_floor("R2", 7)
            assert exc_vr_pm.value is ki_vr_pm
            assert st_vr_pm["committed"] and st_vr_pm["unlock_faulted"] and st_vr_pm["close_interrupted"]
            assert st_vr_pm["close_calls"] == 1
            assert st_vr_pm["reused_fd"] == st_vr_pm["faulted_fd"] and not st_vr_pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_vr_pm["reused_fd"])
            assert vs._highest["R2"] == 7
            assert vs._retired_floors["R2"] == 7
            assert "R2" not in vs._head_floors
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R2"] == 7
            assert vs._durability_uncertain is False
        finally:
            res_vr_pm()
        _assert_fd_closed(st_vr_pm["faulted_fd"])
        with G._store_file_lock(vp, timeout=0.05):
            pass
    finally:
        _close_if_supported(vs)
        _close_if_supported(fs)


def test_mustfail_r1ay_verifier_stop_retire_clear_recovery_reconcile_reload(tmp_path, monkeypatch):
    """r1ay / r1ba (MUST FAIL on core-r1ay and core-r1ax): every GateVerifier entry (`submit`
    one-key & two-key, `complete_clear`, `retire_route`, `recover_version_store`, `reconcile`,
    `_admit_head_stop`, `_load_fence_store`, and `_policy_commit_guard`) faults AFTER the
    in-memory/disk commit lands through the REAL write path (no mocking of write methods) with
    post-replace `dir_fd` `fsync` + `os.close` EIO, preserves frozen exceptions and frozen
    interrupts through class-based `_policy_op_guard` / `_policy_commit_guard`, leaves inflight
    counters at 0 and locks released, and enforces fail-closed reload invalidation (M2)."""
    g, vs, fs, vp, fp, pub, head, w = _make_verifier(tmp_path, "gv_paths")
    try:
        # 3A-i: one-key stop submit() — stop lands in memory AND real save_route os.replace lands
        # on disk in fp before post-replace dir fsync + close EIO. First ordinary frozen Exception
        # (latches `_FrozenPrimaryError`, NOT `OSError`), then frozen KI (exact KI escapes).
        stop1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ay-gv-s1")
        h_s1 = G.record_hash(stop1)
        fe_stop = _FrozenPrimaryError("submit-one-key-post-fexc")
        st_3a1_fe, res_3a1_fe = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, fe_stop)
        try:
            out_3a1_fe = g.submit(stop1)
            assert out_3a1_fe.applied is True and out_3a1_fe.persisted is False
            assert st_3a1_fe["replaced"] and st_3a1_fe["fsync_faulted"] and st_3a1_fe["close_faulted"]
            assert h_s1 in g._routes["R1"].fence
            assert h_s1 in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["fence"]
            assert fs.durability_uncertain is True
            assert g._fence_error is not None
            assert "_FrozenPrimaryError" in g._fence_error
            assert "OSError" not in g._fence_error
            assert g._policy_inflight == 0 and g._reload_inflight == 0
        finally:
            res_3a1_fe()
        fs.ensure_durable()
        g._load_fence_store(bind=False)
        assert g._fence_error is None
        assert g.submit(stop1).applied is True

        stop1b = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ay-gv-s1b")
        h_s1b = G.record_hash(stop1b)
        ki_stop = _FrozenKeyboardInterrupt("submit-one-key-post-ki")
        st_3a1, res_3a1 = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, ki_stop)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3a1:
                g.submit(stop1b)
            assert exc_3a1.value is ki_stop
            assert st_3a1["replaced"] and st_3a1["fsync_faulted"] and st_3a1["close_faulted"]
            assert h_s1b in g._routes["R1"].fence
            assert h_s1b in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["fence"]
            assert fs.durability_uncertain is True
            assert g._policy_inflight == 0 and g._reload_inflight == 0
        finally:
            res_3a1()
        fs.ensure_durable()
        assert g.submit(stop1b).applied is True

        # 3A-ii: two-key submit() — vs.raise_to lands version 3 on disk AND state.top=open2 lands
        # in memory AND real save_route os.replace lands fp on disk before post-replace dir fsync
        # raises frozen slots SystemExit + close EIO.
        open2 = rec(
            3,
            "open",
            scope(routes=("R1",), limit=90),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ay-gv-o2",
            cleared=(h_s1, h_s1b),
        )
        pub.publish(open2)
        se_two = _FrozenSlotsSystemExit("submit-two-key-post-se")
        st_3a2, res_3a2 = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, se_two)
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_3a2:
                g.submit(open2)
            assert exc_3a2.value is se_two
            assert st_3a2["replaced"] and st_3a2["fsync_faulted"] and st_3a2["close_faulted"]
            assert json.loads(vp.read_text(encoding="utf-8"))["versions"]["R1"] == 3
            assert g._routes["R1"].top is not None and g._routes["R1"].top.version == 3
            assert h_s1 in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["spent"]
            assert h_s1b in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["spent"]
            assert fs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3a2()
        assert g._fence_error is not None  # Close-out P1-06: BaseException inside save_route latches
        fs.ensure_durable()
        g._load_fence_store(bind=False)
        assert g._fence_error is None
        assert g._routes["R1"].top == open2
        assert g.versions.highest("R1") == 3

        # 3B: complete_clear() — state.spent lands in memory AND real save_route os.replace lands
        # on disk in fp before post-replace dir fsync + close EIO (frozen SystemExit, then ordinary
        # frozen Exception).
        stop2 = rec(4, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ay-gv-s2")
        assert g.submit(stop2).applied is True
        h_s2 = G.record_hash(stop2)
        rev2 = rec(
            4,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ay-gv-rev2",
            cleared=(h_s2,),
        )
        assert g.submit(rev2).applied is True
        pub.publish(rev2)
        se_cc = _FrozenSystemExit("complete-clear-post-se")
        st_3b, res_3b = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, se_cc)
        try:
            with pytest.raises(_FrozenSystemExit) as exc_3b:
                g.complete_clear("R1", 4)
            assert exc_3b.value is se_cc
            assert st_3b["replaced"] and st_3b["fsync_faulted"] and st_3b["close_faulted"]
            assert h_s2 in g._routes["R1"].spent
            assert h_s2 in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["spent"]
            assert fs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3b()
        assert g._fence_error is not None  # Close-out P1-06: BaseException inside save_route latches
        fs.ensure_durable()
        g._load_fence_store(bind=False)
        assert g._fence_error is None
        assert 4 not in g._routes["R1"].pending_clear
        assert 4 in g._routes["R1"].completed_pending_clears
        assert h_s2 in g._routes["R1"].spent

        stop2b = rec(5, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ay-gv-s2b")
        assert g.submit(stop2b).applied is True
        h_s2b = G.record_hash(stop2b)
        rev2b = rec(
            5,
            "revoke",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ay-gv-rev2b",
            cleared=(h_s2b,),
        )
        assert g.submit(rev2b).applied is True
        pub.publish(rev2b)
        fe_cc = _FrozenPrimaryError("complete-clear-post-fexc")
        st_3b_fe, res_3b_fe = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, fe_cc)
        try:
            assert g.complete_clear("R1", 5) is False
            assert st_3b_fe["replaced"] and st_3b_fe["fsync_faulted"] and st_3b_fe["close_faulted"]
            assert h_s2b in g._routes["R1"].spent
            assert h_s2b in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["spent"]
            assert fs.durability_uncertain is True
            assert g._fence_error is not None
            assert "_FrozenPrimaryError" in g._fence_error
            assert "OSError" not in g._fence_error
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3b_fe()
        fs.ensure_durable()
        g._load_fence_store(bind=False)
        assert g._fence_error is None

        # 3C: retire_route() — Phase 1 (post-disk-replace on vp, pre-vs._retired_floors /
        # pre-state.top installation): real save_retired_proof lands in fp AND real
        # vs.retire_head_floor os.replace lands retired floor 6 in vp before post-replace dir fsync
        # raises frozen KI + close EIO.
        ret_r1 = rec(
            6,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ay-gv-ret1",
        )
        pub.publish(ret_r1)
        ki_ret = _FrozenKeyboardInterrupt("retire-route-post-ki")
        st_3c, res_3c = _arm_post_replace_dir_fsync_fault(
            monkeypatch,
            vp,
            ki_ret,
            match_payload=lambda d: d.get("retired_floors", {}).get("R1") == 6,
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3c:
                g.retire_route(ret_r1)
            assert exc_3c.value is ki_ret
            assert st_3c["replaced"] and st_3c["fsync_faulted"] and st_3c["close_faulted"]
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R1"]["record_id"] == "ay-gv-ret1"
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R1"] == 6
            assert vs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3c()
        vs.ensure_durable()
        assert g.retire_route(ret_r1).applied is True
        head.rv["R1"] = 6

        # 3C-post-mem (r1bb Fix 3, MUST FAIL on core-r1ba): true post-memory-installation test on
        # retire_route(ret_r1_v7) through the REAL write path! Put a real unsaved stop on sibling
        # route R2 (`stop_r2_pre`) via a transient pre-replace write failure on fp so
        # `_unsaved_stop_routes` contains "R2"; then `retire_route(ret_r1_v7)` runs the full
        # retirement (`save_retired_proof` -> `vs.retire_head_floor` -> `_record_confirmed_retirement`
        # -> `clear_retired_proof_prev` -> installs `g._routes["R1"].top = ret_r1_v7` &
        # `two_key = None`), and THEN calls `_flush_unsaved_stops()` -> real `save_route("R2", ...)`,
        # whose `_store_file_lock(fp).__exit__` hits interrupted LOCK_UN + interrupted os.close(fd).
        stop_r2_pre = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="ay-gv-r2-pre")
        h_r2_pre = G.record_hash(stop_r2_pre)
        real_fdopen_pre = os.fdopen
        pre_fail = {"hit": False}

        def spy_fdopen_fail_once(fd, *a, **kw):
            if not pre_fail["hit"]:
                pre_fail["hit"] = True
                raise OSError(errno.EIO, "transient r2 persist fail")
            return real_fdopen_pre(fd, *a, **kw)

        monkeypatch.setattr(os, "fdopen", spy_fdopen_fail_once)
        try:
            out_r2_pre = g.submit(stop_r2_pre)
            assert out_r2_pre.applied is True and out_r2_pre.persisted is False
            assert pre_fail["hit"] is True
            assert "R2" in g._unsaved_stop_routes
        finally:
            monkeypatch.setattr(os, "fdopen", real_fdopen_pre)
        fs.ensure_durable()

        ret_r1_v7 = rec(
            7,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ay-gv-ret1-v7",
        )
        pub.publish(ret_r1_v7)
        ki_ret_pm = _FrozenKeyboardInterrupt("retire-route-post-mem-ki")
        st_3c_pm, res_3c_pm = _arm_post_memory_store_lock_exit_fault(
            monkeypatch,
            fp,
            ki_ret_pm,
            match_payload=lambda d: h_r2_pre in d.get("routes", {}).get("R2", {}).get("fence", {}),
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3c_pm:
                g.retire_route(ret_r1_v7)
            assert exc_3c_pm.value is ki_ret_pm
            assert st_3c_pm["committed"] and st_3c_pm["unlock_faulted"] and st_3c_pm["close_interrupted"]
            assert st_3c_pm["close_calls"] == 1
            assert st_3c_pm["reused_fd"] == st_3c_pm["faulted_fd"] and not st_3c_pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_3c_pm["reused_fd"])
            # Verify ALL in-memory installations happened BEFORE the fault (no disk-sync calls):
            assert g._routes["R1"].top == ret_r1_v7
            assert g._routes["R1"].two_key is None
            assert g._retired_observed_floors["R1"] == 7
            assert vs._retired_floors["R1"] == 7 and vs._highest["R1"] == 7
            assert "R1" not in vs._head_floors
            assert fs._data["retired_proofs"]["R1"]["record_id"] == "ay-gv-ret1-v7"
            assert "R1" not in fs._data["retired_proofs_prev"]
            assert h_r2_pre in fs._data["routes"]["R2"]["fence"]
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R1"] == 7
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R1"]["record_id"] == "ay-gv-ret1-v7"
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3c_pm()
        _assert_fd_closed(st_3c_pm["faulted_fd"])
        with G._store_file_lock(fp, timeout=0.05):
            pass
        head.rv["R1"] = 7

        # 3D-i: _admit_head_stop() — stop lands in memory AND real save_route os.replace lands in
        # fp before post-replace dir fsync raises frozen KI + close EIO.
        stop_r2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="ay-gv-hs2")
        h_sr2 = G.record_hash(stop_r2)
        ki_hs = _FrozenKeyboardInterrupt("admit-head-stop-post-ki")
        st_3d3, res_3d3 = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, ki_hs)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3d3:
                g._admit_head_stop(stop_r2)
            assert exc_3d3.value is ki_hs
            assert st_3d3["replaced"] and st_3d3["fsync_faulted"] and st_3d3["close_faulted"]
            assert h_sr2 in g._routes["R2"].fence
            assert h_sr2 in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R2"]["fence"]
            assert fs.durability_uncertain is True
            assert g._policy_inflight == 0
        finally:
            res_3d3()
        fs.ensure_durable()

        # 3D-ii: reconcile() — brand-new head stop `stop_r2_head` (not yet in local fence/fp):
        # real reload + append_reconcile_log + _admit_head_stop + head sync + real save_route
        # os.replace lands `h_sr2_head` in fp with uncommitted_stops cleared before post-replace
        # dir fsync raises frozen slots KI + close EIO.
        stop_r2_head = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_B,), route="R2", rid="ay-gv-hr2")
        h_sr2_head = G.record_hash(stop_r2_head)
        head.commit_one_key(stop_r2_pre)
        head.commit_one_key(stop_r2)
        head.commit_one_key(stop_r2_head)
        ki_reconcile = _FrozenSlotsKeyboardInterrupt("reconcile-post-ki")
        st_3d2, res_3d2 = _arm_post_replace_dir_fsync_fault(
            monkeypatch,
            fp,
            ki_reconcile,
            match_payload=lambda d: (
                h_sr2_head in d.get("routes", {}).get("R2", {}).get("fence", {})
                and h_sr2_head not in d.get("routes", {}).get("R2", {}).get("uncommitted_stops", [])
            ),
        )
        try:
            with pytest.raises(_FrozenSlotsKeyboardInterrupt) as exc_3d2:
                g.reconcile("R2")
            assert exc_3d2.value is ki_reconcile
            assert st_3d2["replaced"] and st_3d2["fsync_faulted"] and st_3d2["close_faulted"]
            assert h_sr2_head in g._routes["R2"].fence
            assert h_sr2_head not in g._routes["R2"].uncommitted_stops
            assert h_sr2_head in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R2"]["fence"]
            assert fs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3d2()
        fs.ensure_durable()
        assert g.reconcile("R2").applied is True

        # 3D-iii: recover_version_store() — Phase 1 (post-disk-replace on vp bind_fence_marker,
        # pre-vs._fence_markers / pre-post-rebind submit): real VersionStore loss + re-init; real
        # re-seeded retired_floor("R1", 7), recovery_floor("R2", 1), append_reconcile_log, rebind on
        # fp, AND real bind_fence_marker os.replace on vp_new ALL land before post-replace dir fsync
        # raises frozen SystemExit + close EIO.
        vs.close()
        vp.unlink()
        vp_new = G.VersionStore.init(vp)
        g.versions = vp_new
        vs = vp_new
        rec_open_r2 = rec(
            3,
            "open",
            scope(routes=("R2",), limit=70),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ay-gv-rec-r2",
            cleared=(h_r2_pre, h_sr2, h_sr2_head),
        )
        pub.publish(rec_open_r2)
        se_rec = _FrozenSystemExit("recover-vs-post-se")
        st_3d1, res_3d1 = _arm_post_replace_dir_fsync_fault(
            monkeypatch,
            vp,
            se_rec,
            match_payload=lambda d: g._enforcer_id in d.get("fence_markers", {}),
        )
        try:
            with pytest.raises(_FrozenSystemExit) as exc_3d1:
                g.recover_version_store(rec_open_r2)
            assert exc_3d1.value is se_rec
            assert st_3d1["replaced"] and st_3d1["fsync_faulted"] and st_3d1["close_faulted"]
            assert json.loads(fp.read_text(encoding="utf-8"))["version_marker"] == vs.marker
            assert g._enforcer_id in json.loads(vp.read_text(encoding="utf-8"))["fence_markers"]
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R1"] == 7
            assert vs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3d1()
        vs.ensure_durable()
        fs.ensure_durable()
        g._load_fence_store()
        assert g._fence_error is None

        # 3D-iii-post-mem (r1bb Fix 3, MUST FAIL on core-r1ba): true post-memory-installation test
        # on recover_version_store(rec_open_r2_v4) through the REAL write path! After real loss +
        # re-init, bind_fence_marker, _load_fence_store(), AND post-rebind `_submit_locked`
        # (vs.raise_to("R2", 4), `g._routes["R2"].top = rec_open_r2_v4`, `g._routes["R2"].spent`,
        # AND `fs.save_route("R2", ...)` updating `fs._data`) ALL land before `_store_file_lock(fp)`
        # `__exit__` faults LOCK_UN + first os.close(lock_fd).
        vs.close()
        vp.unlink()
        vp_new2 = G.VersionStore.init(vp)
        g.versions = vp_new2
        vs = vp_new2
        rec_open_r2_v4 = rec(
            4,
            "open",
            scope(routes=("R2",), limit=75),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ay-gv-rec-r2-v4",
            cleared=(h_r2_pre, h_sr2, h_sr2_head),
        )
        pub.publish(rec_open_r2_v4)
        se_rec_pm = _FrozenSlotsSystemExit("recover-vs-post-mem-se")
        st_3d_pm, res_3d_pm = _arm_post_memory_store_lock_exit_fault(
            monkeypatch,
            fp,
            se_rec_pm,
            match_payload=lambda d: (
                h_sr2 in d.get("routes", {}).get("R2", {}).get("spent", [])
                and h_sr2_head in d.get("routes", {}).get("R2", {}).get("spent", [])
            ),
        )
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_3d_pm:
                g.recover_version_store(rec_open_r2_v4)
            assert exc_3d_pm.value is se_rec_pm
            assert st_3d_pm["committed"] and st_3d_pm["unlock_faulted"] and st_3d_pm["close_interrupted"]
            assert st_3d_pm["close_calls"] == 1
            assert st_3d_pm["reused_fd"] == st_3d_pm["faulted_fd"] and not st_3d_pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_3d_pm["reused_fd"])
            # Verify ALL in-memory fields landed BEFORE the fault:
            assert vs._fence_markers.get(g._enforcer_id) == fs.marker
            assert vs._retired_floors.get("R1") == 7
            assert vs._highest.get("R2") == 4
            assert g._routes["R2"].top == rec_open_r2_v4
            assert h_sr2 in g._routes["R2"].spent and h_sr2_head in g._routes["R2"].spent
            assert h_sr2 in fs._data["routes"]["R2"]["spent"]
            assert json.loads(vp.read_text(encoding="utf-8"))["versions"]["R2"] == 4
            assert json.loads(fp.read_text(encoding="utf-8"))["version_marker"] == vs.marker
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3d_pm()
        _assert_fd_closed(st_3d_pm["faulted_fd"])
        with G._store_file_lock(fp, timeout=0.05):
            pass
        g._load_fence_store(bind=False)
        assert g._fence_error is None

        # 3E: _load_fence_store() (reload=True) interrupted by frozen KI invalidates authority
        # fail-closed (M2: bumps epoch, latches _fence_error, refuses pre-reload AND current
        # _policy_commit_guard until clean reload), then _policy_commit_guard() preserves frozen
        # exceptions/interrupts after clean reload.
        pre_pins, pre_epoch = g._pin_state
        real_verify_fence = g._verify_fence_contents
        ki_reload = _FrozenKeyboardInterrupt("reload-ki")
        monkeypatch.setattr(g, "_verify_fence_contents", lambda *a, **kw: (_ for _ in ()).throw(ki_reload))
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3e1:
                g._load_fence_store(bind=False)
            assert exc_3e1.value is ki_reload
            assert g._reload_inflight == 0 and g._policy_inflight == 0
            assert g._pin_state[1] > pre_epoch
            assert g._fence_error is not None
            assert g._has_live_policy_authority(pre_pins, pre_epoch) is False
            assert g._has_live_policy_authority(*g._pin_state) is False
            with pytest.raises(G._PolicyAuthorityRevoked):
                with g._policy_commit_guard(pre_pins, pre_epoch):
                    pass
            with pytest.raises(G._PolicyAuthorityRevoked):
                with g._policy_commit_guard(*g._pin_state):
                    pass
        finally:
            monkeypatch.setattr(g, "_verify_fence_contents", real_verify_fence)

        # Clean reload restores authority so _policy_commit_guard can be tested cleanly.
        g._load_fence_store(bind=False)
        assert g._fence_error is None
        snap_pins, snap_epoch = g._pin_state
        for direct_err in (
            _FrozenPrimaryError("commit-guard-fexc"),
            _FrozenKeyboardInterrupt("commit-guard-fki"),
            _FrozenSlotsSystemExit("commit-guard-fse"),
        ):
            with pytest.raises(type(direct_err)) as exc_3e2:
                with g._policy_commit_guard(snap_pins, snap_epoch):
                    raise direct_err
            assert exc_3e2.value is direct_err
            assert g._policy_inflight == 0
            assert g._policy_commit_lock.acquire(blocking=False)
            g._policy_commit_lock.release()
    finally:
        _close_if_supported(g)
        _close_if_supported(vs)
        _close_if_supported(fs)


def test_mustfail_r1ay_other_save_commit_entries_and_exit_guards(tmp_path, monkeypatch):
    """r1ay / r1ba (MUST FAIL on core-r1ay and core-r1ax): every remaining VersionStore/FenceStore
    save/commit entry runs through the REAL write/barrier path (no mocking of `_atomic_write_json`
    or `_fsync_path_and_parent`), faults AFTER `os.replace` / file-fsync lands with ordinary frozen
    Exception, frozen KeyboardInterrupt, AND frozen SystemExit + `os.close` EIO (verifying actual
    landed disk state and `.uncertain=True`), and direct lock/guard/store `__exit__` paths preserve
    frozen primaries without private-class dependency."""
    w = _subdir(tmp_path, "other_entries")

    # 4A: VersionStore.init, ensure_durable, bind_fence_marker, record_recovery_floor,
    # record_public_floor, record_head_floor, record_head_floors, raise_to —
    # Phase 1 (post-disk-replace / pre-store-cache update): REAL write/barrier path faulting AFTER
    # os.replace / file-fsync lands on disk (ordinary frozen Exception, frozen KI, frozen slots SE
    # + os.close EIO; store cache fields are not yet assigned until _write_disk returns).
    # Phase 2 (4A-post-mem below, MUST FAIL on core-r1ba): REAL write/barrier path completing BOTH
    # disk write AND in-memory store field assignment (`vs._fence_markers`, `vs._recovery_floors`,
    # `vs._public_floors`, `vs._head_floors`, `vs._highest`, `vs._durability_uncertain`), then
    # faulting `_store_file_lock.__exit__` on LOCK_UN + first os.close(lock_fd).
    # Note: `VersionStore.init` constructs the instance only AFTER `_store_file_lock` exits, so
    # post-instance-memory-update during `init` is N/A (tested at post-replace AND lock-exit).
    for idx, (tag, init_err) in enumerate((
        ("fexc", _FrozenPrimaryError("vs-init-post-fexc")),
        ("ki", _FrozenKeyboardInterrupt("vs-init-post-ki")),
        ("se", _FrozenSlotsSystemExit("vs-init-post-se")),
    )):
        vp_init = w / f"vs_init_{idx}.json"
        st_i, res_i = _arm_post_replace_dir_fsync_fault(monkeypatch, vp_init, init_err)
        try:
            if tag == "fexc":
                with pytest.raises(G.GateRefused) as exc_vi:
                    G.VersionStore.init(vp_init)
                assert "_FrozenPrimaryError" in str(exc_vi.value)
                assert "OSError" not in str(exc_vi.value)
                assert isinstance(exc_vi.value.__cause__, OSError)
            else:
                with pytest.raises(type(init_err)) as exc_vi:
                    G.VersionStore.init(vp_init)
                assert exc_vi.value is init_err
            assert st_i["replaced"] and st_i["fsync_faulted"] and st_i["close_faulted"], tag
            assert json.loads(vp_init.read_text(encoding="utf-8"))["created"] is True, tag
        finally:
            res_i()

    vp = w / "vs_ops.json"
    fp = w / "fs_ops.json"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    try:
        for tag, ed_err in (
            ("fexc", _FrozenPrimaryError("vs-ensure-durable-fexc")),
            ("ki", _FrozenKeyboardInterrupt("vs-ensure-durable-ki")),
            ("se", _FrozenSlotsSystemExit("vs-ensure-durable-se")),
        ):
            st_ed, res_ed = _arm_barrier_dir_fsync_fault(monkeypatch, vp, ed_err)
            try:
                if tag == "fexc":
                    with pytest.raises(G.GateRefused) as exc_ved:
                        vs.ensure_durable()
                    assert "_FrozenPrimaryError" in str(exc_ved.value)
                    assert "OSError" not in str(exc_ved.value)
                    assert isinstance(exc_ved.value.__cause__, OSError)
                else:
                    with pytest.raises(type(ed_err)) as exc_ved:
                        vs.ensure_durable()
                    assert exc_ved.value is ed_err
                assert st_ed["file_synced"] and st_ed["fsync_faulted"] and st_ed["close_faulted"], tag
                assert vs.durability_uncertain is True, tag
            finally:
                res_ed()
            vs.ensure_durable()
            assert vs.durability_uncertain is False, tag

        vs_cases = [
            (
                "bind_fence_marker",
                (
                    ("fexc", lambda: vs.bind_fence_marker("enf-0", fs.marker), lambda d: d["fence_markers"].get("enf-0") == fs.marker),
                    ("ki", lambda: vs.bind_fence_marker("enf-1", fs.marker), lambda d: d["fence_markers"].get("enf-1") == fs.marker),
                    ("se", lambda: vs.bind_fence_marker("enf-2", fs.marker), lambda d: d["fence_markers"].get("enf-2") == fs.marker),
                ),
            ),
            (
                "record_recovery_floor",
                (
                    ("fexc", lambda: vs.record_recovery_floor("R1", 1), lambda d: d["recovery_floors"].get("R1") == 1),
                    ("ki", lambda: vs.record_recovery_floor("R1", 2), lambda d: d["recovery_floors"].get("R1") == 2),
                    ("se", lambda: vs.record_recovery_floor("R1", 3), lambda d: d["recovery_floors"].get("R1") == 3),
                ),
            ),
            (
                "record_public_floor",
                (
                    ("fexc", lambda: vs.record_public_floor("R1", 1), lambda d: d["public_floors"].get("R1") == 1),
                    ("ki", lambda: vs.record_public_floor("R1", 2), lambda d: d["public_floors"].get("R1") == 2),
                    ("se", lambda: vs.record_public_floor("R1", 3), lambda d: d["public_floors"].get("R1") == 3),
                ),
            ),
            (
                "record_head_floor",
                (
                    ("fexc", lambda: vs.record_head_floor("R1", 1), lambda d: d["head_floors"].get("R1") == 1),
                    ("ki", lambda: vs.record_head_floor("R1", 2), lambda d: d["head_floors"].get("R1") == 2),
                    ("se", lambda: vs.record_head_floor("R1", 3), lambda d: d["head_floors"].get("R1") == 3),
                ),
            ),
            (
                "record_head_floors",
                (
                    ("fexc", lambda: vs.record_head_floors({"R1": 4}), lambda d: d["head_floors"].get("R1") == 4),
                    ("ki", lambda: vs.record_head_floors({"R1": 5}), lambda d: d["head_floors"].get("R1") == 5),
                    ("se", lambda: vs.record_head_floors({"R1": 6}), lambda d: d["head_floors"].get("R1") == 6),
                ),
            ),
            (
                "raise_to",
                (
                    ("fexc", lambda: vs.raise_to("R1", 1), lambda d: d["versions"].get("R1") == 1),
                    ("ki", lambda: vs.raise_to("R1", 2), lambda d: d["versions"].get("R1") == 2),
                    ("se", lambda: vs.raise_to("R1", 3), lambda d: d["versions"].get("R1") == 3),
                ),
            ),
        ]
        for name, subcases in vs_cases:
            for tag, fn, check in subcases:
                if tag == "fexc":
                    err = _FrozenPrimaryError(f"vs-{name}-post-fexc")
                elif tag == "ki":
                    err = _FrozenKeyboardInterrupt(f"vs-{name}-post-ki")
                else:
                    err = _FrozenSlotsSystemExit(f"vs-{name}-post-se")
                st_v, res_v = _arm_post_replace_dir_fsync_fault(monkeypatch, vp, err)
                try:
                    if tag == "fexc":
                        with pytest.raises(G.GateRefused) as exc_i:
                            fn()
                        assert "_FrozenPrimaryError" in str(exc_i.value), f"{name}:{tag}"
                        assert "OSError" not in str(exc_i.value), f"{name}:{tag}"
                        assert isinstance(exc_i.value.__cause__, OSError), f"{name}:{tag}"
                    else:
                        with pytest.raises(type(err)) as exc_i:
                            fn()
                        assert exc_i.value is err, f"{name}:{tag}"
                    assert st_v["replaced"] and st_v["fsync_faulted"] and st_v["close_faulted"], f"{name}:{tag}"
                    assert check(json.loads(vp.read_text(encoding="utf-8"))), f"{name}:{tag}"
                    assert vs.durability_uncertain is True, f"{name}:{tag}"
                finally:
                    res_v()
                vs.ensure_durable()
                assert vs.durability_uncertain is False, f"{name}:{tag}"

        # 4A-post-mem (r1bb Fix 3, MUST FAIL on core-r1ba): true post-memory-publication tests
        # through the REAL write/barrier path faulting in `_store_file_lock.__exit__` AFTER BOTH
        # disk write AND in-memory store field assignment (`vs._durability_uncertain`,
        # `vs._fence_markers`, `vs._recovery_floors`, `vs._public_floors`, `vs._head_floors`,
        # `vs._highest`), asserting DIRECTLY on in-memory store fields (no disk-reloading getter).
        # VersionStore.init (post-instance-memory N/A; verifies post-replace lock-exit fd close):
        vp_init_pm = w / "vs_init_post_lock_exit.json"
        ki_vi_pm = _FrozenKeyboardInterrupt("vs-init-lock-exit-ki")
        st_vi_pm, res_vi_pm = _arm_post_memory_store_lock_exit_fault(monkeypatch, vp_init_pm, ki_vi_pm)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_vi_pm:
                G.VersionStore.init(vp_init_pm)
            assert exc_vi_pm.value is ki_vi_pm
            assert st_vi_pm["committed"] and st_vi_pm["unlock_faulted"] and st_vi_pm["close_interrupted"]
            assert st_vi_pm["close_calls"] == 1
            assert st_vi_pm["reused_fd"] == st_vi_pm["faulted_fd"] and not st_vi_pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_vi_pm["reused_fd"])
            assert json.loads(vp_init_pm.read_text(encoding="utf-8"))["created"] is True
            assert G._marker_uncertain_on_disk(vp_init_pm) is False
        finally:
            res_vi_pm()
        _assert_fd_closed(st_vi_pm["faulted_fd"])
        with G._store_file_lock(vp_init_pm, timeout=0.05):
            pass

        # VersionStore.ensure_durable post-memory publication (`vs._durability_uncertain = False`):
        for tag, ed_pm_err in (
            ("fexc", _FrozenPrimaryError("vs-ed-pm-fexc")),
            ("ki", _FrozenKeyboardInterrupt("vs-ed-pm-ki")),
            ("se", _FrozenSlotsSystemExit("vs-ed-pm-se")),
        ):
            G._mark_uncertain_on_disk(vp)
            vs._durability_uncertain = True
            st_ed_pm, res_ed_pm = _arm_post_memory_store_lock_exit_fault(
                monkeypatch, vp, ed_pm_err, arm_on_fsync=True
            )
            try:
                with pytest.raises(type(ed_pm_err)) as exc_ed_pm:
                    vs.ensure_durable()
                assert exc_ed_pm.value is ed_pm_err, tag
                assert st_ed_pm["committed"] and st_ed_pm["unlock_faulted"] and st_ed_pm["close_interrupted"], tag
                assert st_ed_pm["close_calls"] == 1, tag
                assert st_ed_pm["reused_fd"] == st_ed_pm["faulted_fd"] and not st_ed_pm["reused_fd_closed_by_retry"], tag
                _assert_unrelated_devnull_alive(st_ed_pm["reused_fd"])
                assert vs._durability_uncertain is False, tag
                assert G._marker_uncertain_on_disk(vp) is False, tag
            finally:
                res_ed_pm()
            _assert_fd_closed(st_ed_pm["faulted_fd"])
            with G._store_file_lock(vp, timeout=0.05):
                pass

        vs_pm_cases = [
            (
                "bind_fence_marker",
                (
                    ("fexc", lambda: vs.bind_fence_marker("enf-pm-0", fs.marker), lambda: vs._fence_markers.get("enf-pm-0") == fs.marker, lambda d: d["fence_markers"].get("enf-pm-0") == fs.marker),
                    ("ki", lambda: vs.bind_fence_marker("enf-pm-1", fs.marker), lambda: vs._fence_markers.get("enf-pm-1") == fs.marker, lambda d: d["fence_markers"].get("enf-pm-1") == fs.marker),
                    ("se", lambda: vs.bind_fence_marker("enf-pm-2", fs.marker), lambda: vs._fence_markers.get("enf-pm-2") == fs.marker, lambda d: d["fence_markers"].get("enf-pm-2") == fs.marker),
                ),
            ),
            (
                "record_recovery_floor",
                (
                    ("fexc", lambda: vs.record_recovery_floor("R1", 4), lambda: vs._recovery_floors.get("R1") == 4, lambda d: d["recovery_floors"].get("R1") == 4),
                    ("ki", lambda: vs.record_recovery_floor("R1", 5), lambda: vs._recovery_floors.get("R1") == 5, lambda d: d["recovery_floors"].get("R1") == 5),
                    ("se", lambda: vs.record_recovery_floor("R1", 6), lambda: vs._recovery_floors.get("R1") == 6, lambda d: d["recovery_floors"].get("R1") == 6),
                ),
            ),
            (
                "record_public_floor",
                (
                    ("fexc", lambda: vs.record_public_floor("R1", 4), lambda: vs._public_floors.get("R1") == 4, lambda d: d["public_floors"].get("R1") == 4),
                    ("ki", lambda: vs.record_public_floor("R1", 5), lambda: vs._public_floors.get("R1") == 5, lambda d: d["public_floors"].get("R1") == 5),
                    ("se", lambda: vs.record_public_floor("R1", 6), lambda: vs._public_floors.get("R1") == 6, lambda d: d["public_floors"].get("R1") == 6),
                ),
            ),
            (
                "record_head_floor",
                (
                    ("fexc", lambda: vs.record_head_floor("R1", 7), lambda: vs._head_floors.get("R1") == 7, lambda d: d["head_floors"].get("R1") == 7),
                    ("ki", lambda: vs.record_head_floor("R1", 8), lambda: vs._head_floors.get("R1") == 8, lambda d: d["head_floors"].get("R1") == 8),
                    ("se", lambda: vs.record_head_floor("R1", 9), lambda: vs._head_floors.get("R1") == 9, lambda d: d["head_floors"].get("R1") == 9),
                ),
            ),
            (
                "record_head_floors",
                (
                    ("fexc", lambda: vs.record_head_floors({"R1": 10}), lambda: vs._head_floors.get("R1") == 10, lambda d: d["head_floors"].get("R1") == 10),
                    ("ki", lambda: vs.record_head_floors({"R1": 11}), lambda: vs._head_floors.get("R1") == 11, lambda d: d["head_floors"].get("R1") == 11),
                    ("se", lambda: vs.record_head_floors({"R1": 12}), lambda: vs._head_floors.get("R1") == 12, lambda d: d["head_floors"].get("R1") == 12),
                ),
            ),
            (
                "raise_to",
                (
                    ("fexc", lambda: vs.raise_to("R1", 4), lambda: vs._highest.get("R1") == 4, lambda d: d["versions"].get("R1") == 4),
                    ("ki", lambda: vs.raise_to("R1", 5), lambda: vs._highest.get("R1") == 5, lambda d: d["versions"].get("R1") == 5),
                    ("se", lambda: vs.raise_to("R1", 6), lambda: vs._highest.get("R1") == 6, lambda d: d["versions"].get("R1") == 6),
                ),
            ),
        ]
        for name, subcases in vs_pm_cases:
            for tag, fn, mem_check, disk_check in subcases:
                if tag == "fexc":
                    err = _FrozenPrimaryError(f"vs-{name}-pm-fexc")
                elif tag == "ki":
                    err = _FrozenKeyboardInterrupt(f"vs-{name}-pm-ki")
                else:
                    err = _FrozenSlotsSystemExit(f"vs-{name}-pm-se")
                st_vp, res_vp = _arm_post_memory_store_lock_exit_fault(monkeypatch, vp, err)
                try:
                    with pytest.raises(type(err)) as exc_vp:
                        fn()
                    assert exc_vp.value is err, f"{name}:{tag}"
                    assert st_vp["committed"] and st_vp["unlock_faulted"] and st_vp["close_interrupted"], f"{name}:{tag}"
                    assert st_vp["close_calls"] == 1, f"{name}:{tag}"
                    assert st_vp["reused_fd"] == st_vp["faulted_fd"] and not st_vp["reused_fd_closed_by_retry"], f"{name}:{tag}"
                    _assert_unrelated_devnull_alive(st_vp["reused_fd"])
                    assert mem_check(), f"in-memory field not installed: {name}:{tag}"
                    assert disk_check(json.loads(vp.read_text(encoding="utf-8"))), f"disk not landed: {name}:{tag}"
                    assert vs._durability_uncertain is False, f"{name}:{tag}"
                finally:
                    res_vp()
                _assert_fd_closed(st_vp["faulted_fd"])
                with G._store_file_lock(vp, timeout=0.05):
                    pass

        # 4B: FenceStore.init, ensure_durable, bind_enforcer_id, bind_version_marker,
        # rebind_version_marker, append_reconcile_log —
        # Phase 1 (post-disk-replace / pre-store-cache update): REAL write/barrier path faulting
        # AFTER os.replace / file-fsync lands on disk. Phase 2 (4B-post-mem below, MUST FAIL on
        # core-r1ba): faults `_store_file_lock.__exit__` AFTER BOTH disk write AND `fs._data`
        # assignment (or `fs._durability_uncertain = False`); `FenceStore.init` post-instance-memory
        # is N/A (instance constructed after lock exit).
        for idx, (tag, init_err) in enumerate((
            ("fexc", _FrozenPrimaryError("fs-init-post-fexc")),
            ("ki", _FrozenKeyboardInterrupt("fs-init-post-ki")),
            ("se", _FrozenSlotsSystemExit("fs-init-post-se")),
        )):
            fp_init = w / f"fs_init_{idx}.json"
            st_fi, res_fi = _arm_post_replace_dir_fsync_fault(monkeypatch, fp_init, init_err)
            try:
                if tag == "fexc":
                    with pytest.raises(G.GateRefused) as exc_fi:
                        G.FenceStore.init(fp_init)
                    assert "_FrozenPrimaryError" in str(exc_fi.value)
                    assert "OSError" not in str(exc_fi.value)
                    assert isinstance(exc_fi.value.__cause__, OSError)
                else:
                    with pytest.raises(type(init_err)) as exc_fi:
                        G.FenceStore.init(fp_init)
                    assert exc_fi.value is init_err
                assert st_fi["replaced"] and st_fi["fsync_faulted"] and st_fi["close_faulted"], tag
                assert json.loads(fp_init.read_text(encoding="utf-8"))["created"] is True, tag
            finally:
                res_fi()

        for tag, ed_err in (
            ("fexc", _FrozenPrimaryError("fs-ensure-durable-fexc")),
            ("ki", _FrozenKeyboardInterrupt("fs-ensure-durable-ki")),
            ("se", _FrozenSlotsSystemExit("fs-ensure-durable-se")),
        ):
            st_fed, res_fed = _arm_barrier_dir_fsync_fault(monkeypatch, fp, ed_err)
            try:
                if tag == "fexc":
                    with pytest.raises(G.GateRefused) as exc_fed:
                        fs.ensure_durable()
                    assert "_FrozenPrimaryError" in str(exc_fed.value)
                    assert "OSError" not in str(exc_fed.value)
                    assert isinstance(exc_fed.value.__cause__, OSError)
                else:
                    with pytest.raises(type(ed_err)) as exc_fed:
                        fs.ensure_durable()
                    assert exc_fed.value is ed_err
                assert st_fed["file_synced"] and st_fed["fsync_faulted"] and st_fed["close_faulted"], tag
                assert fs.durability_uncertain is True, tag
            finally:
                res_fed()
            fs.ensure_durable()
            assert fs.durability_uncertain is False, tag

        vs_alt = G.VersionStore.init(w / "vs_alt.json")
        try:
            fs_cases = [
                (
                    "bind_enforcer_id",
                    (("ki", lambda: fs.bind_enforcer_id("enf-1"), lambda d: d.get("enforcer_id") == "enf-1"),),
                ),
                (
                    "bind_version_marker",
                    (("ki", lambda: fs.bind_version_marker(vs.marker), lambda d: d.get("version_marker") == vs.marker),),
                ),
                (
                    "rebind_version_marker",
                    (
                        ("fexc", lambda: fs.rebind_version_marker(vs_alt.marker), lambda d: d.get("version_marker") == vs_alt.marker),
                        ("ki", lambda: fs.rebind_version_marker(vs.marker), lambda d: d.get("version_marker") == vs.marker),
                        ("se", lambda: fs.rebind_version_marker(vs_alt.marker), lambda d: d.get("version_marker") == vs_alt.marker),
                    ),
                ),
                (
                    "append_reconcile_log",
                    (
                        ("fexc", lambda: fs.append_reconcile_log({"route_id": "R1", "at": NOW, "applied_hashes": []}), lambda d: len(d.get("reconcile_log", [])) >= 1),
                        ("ki", lambda: fs.append_reconcile_log({"route_id": "R2", "at": NOW + 1, "applied_hashes": []}), lambda d: len(d.get("reconcile_log", [])) >= 2),
                        ("se", lambda: fs.append_reconcile_log({"route_id": "R3", "at": NOW + 2, "applied_hashes": []}), lambda d: len(d.get("reconcile_log", [])) >= 3),
                    ),
                ),
            ]
            for name, subcases in fs_cases:
                for tag, fn, check in subcases:
                    if tag == "fexc":
                        err = _FrozenPrimaryError(f"fs-{name}-post-fexc")
                    elif tag == "ki":
                        err = _FrozenKeyboardInterrupt(f"fs-{name}-post-ki")
                    else:
                        err = _FrozenSlotsSystemExit(f"fs-{name}-post-se")
                    st_f, res_f = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, err)
                    try:
                        if tag == "fexc":
                            with pytest.raises(G.GateRefused) as exc_i:
                                fn()
                            assert "_FrozenPrimaryError" in str(exc_i.value), f"{name}:{tag}"
                            assert "OSError" not in str(exc_i.value), f"{name}:{tag}"
                            assert isinstance(exc_i.value.__cause__, OSError), f"{name}:{tag}"
                        else:
                            with pytest.raises(type(err)) as exc_i:
                                fn()
                            assert exc_i.value is err, f"{name}:{tag}"
                        assert st_f["replaced"] and st_f["fsync_faulted"] and st_f["close_faulted"], f"{name}:{tag}"
                        assert check(json.loads(fp.read_text(encoding="utf-8"))), f"{name}:{tag}"
                        assert fs.durability_uncertain is True, f"{name}:{tag}"
                    finally:
                        res_f()
                    fs.ensure_durable()
                    assert fs.durability_uncertain is False, f"{name}:{tag}"
        finally:
            _close_if_supported(vs_alt)

        # Also test bind_enforcer_id & bind_version_marker with frozen slots SystemExit AND
        # ordinary frozen Exception on fresh stores (since each bind is write-once per store).
        for idx, (tag, err_cls) in enumerate((
            ("se", _FrozenSlotsSystemExit),
            ("fexc", _FrozenPrimaryError),
        )):
            fp_b = w / f"fs_ops_bind_{idx}.json"
            fs_b = G.FenceStore.init(fp_b)
            try:
                for name, fn, check in (
                    (
                        "bind_enforcer_id",
                        lambda _fs=fs_b, _i=idx: _fs.bind_enforcer_id(f"enf-b-{_i}"),
                        lambda d, _i=idx: d.get("enforcer_id") == f"enf-b-{_i}",
                    ),
                    (
                        "bind_version_marker",
                        lambda _fs=fs_b: _fs.bind_version_marker(vs.marker),
                        lambda d: d.get("version_marker") == vs.marker,
                    ),
                ):
                    err = err_cls(f"fsb-{name}-post-{tag}")
                    st_fb, res_fb = _arm_post_replace_dir_fsync_fault(monkeypatch, fp_b, err)
                    try:
                        if tag == "fexc":
                            with pytest.raises(G.GateRefused) as exc_i:
                                fn()
                            assert "_FrozenPrimaryError" in str(exc_i.value), f"{name}:{tag}"
                            assert "OSError" not in str(exc_i.value), f"{name}:{tag}"
                            assert isinstance(exc_i.value.__cause__, OSError), f"{name}:{tag}"
                        else:
                            with pytest.raises(_FrozenSlotsSystemExit) as exc_i:
                                fn()
                            assert exc_i.value is err, f"{name}:{tag}"
                        assert st_fb["replaced"] and st_fb["fsync_faulted"] and st_fb["close_faulted"], f"{name}:{tag}"
                        assert check(json.loads(fp_b.read_text(encoding="utf-8"))), f"{name}:{tag}"
                        assert fs_b.durability_uncertain is True, f"{name}:{tag}"
                    finally:
                        res_fb()
                    fs_b.ensure_durable()
            finally:
                _close_if_supported(fs_b)

        # 4B-post-mem (r1bb Fix 3, MUST FAIL on core-r1ba): true post-memory-publication tests
        # through the REAL write/barrier path faulting in `_store_file_lock.__exit__` AFTER BOTH
        # disk write AND in-memory store field assignment (`fs._durability_uncertain`, `fs._data`),
        # asserting DIRECTLY on `fs._data` (no disk-reloading getter).
        # FenceStore.init (post-instance-memory N/A; verifies post-replace lock-exit fd close):
        fp_init_pm = w / "fs_init_post_lock_exit.json"
        se_fi_pm = _FrozenSlotsSystemExit("fs-init-lock-exit-se")
        st_fi_pm, res_fi_pm = _arm_post_memory_store_lock_exit_fault(monkeypatch, fp_init_pm, se_fi_pm)
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_fi_pm:
                G.FenceStore.init(fp_init_pm)
            assert exc_fi_pm.value is se_fi_pm
            assert st_fi_pm["committed"] and st_fi_pm["unlock_faulted"] and st_fi_pm["close_interrupted"]
            assert st_fi_pm["close_calls"] == 1
            assert st_fi_pm["reused_fd"] == st_fi_pm["faulted_fd"] and not st_fi_pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_fi_pm["reused_fd"])
            assert json.loads(fp_init_pm.read_text(encoding="utf-8"))["created"] is True
            assert G._marker_uncertain_on_disk(fp_init_pm) is False
        finally:
            res_fi_pm()
        _assert_fd_closed(st_fi_pm["faulted_fd"])
        with G._store_file_lock(fp_init_pm, timeout=0.05):
            pass

        # FenceStore.ensure_durable post-memory publication (`fs._durability_uncertain = False`):
        for tag, fed_pm_err in (
            ("fexc", _FrozenPrimaryError("fs-ed-pm-fexc")),
            ("ki", _FrozenKeyboardInterrupt("fs-ed-pm-ki")),
            ("se", _FrozenSlotsSystemExit("fs-ed-pm-se")),
        ):
            G._mark_uncertain_on_disk(fp)
            fs._durability_uncertain = True
            st_fed_pm, res_fed_pm = _arm_post_memory_store_lock_exit_fault(
                monkeypatch, fp, fed_pm_err, arm_on_fsync=True
            )
            try:
                with pytest.raises(type(fed_pm_err)) as exc_fed_pm:
                    fs.ensure_durable()
                assert exc_fed_pm.value is fed_pm_err, tag
                assert st_fed_pm["committed"] and st_fed_pm["unlock_faulted"] and st_fed_pm["close_interrupted"], tag
                assert st_fed_pm["close_calls"] == 1, tag
                assert st_fed_pm["reused_fd"] == st_fed_pm["faulted_fd"] and not st_fed_pm["reused_fd_closed_by_retry"], tag
                _assert_unrelated_devnull_alive(st_fed_pm["reused_fd"])
                assert fs._durability_uncertain is False, tag
                assert G._marker_uncertain_on_disk(fp) is False, tag
            finally:
                res_fed_pm()
            _assert_fd_closed(st_fed_pm["faulted_fd"])
            with G._store_file_lock(fp, timeout=0.05):
                pass

        # bind_enforcer_id & bind_version_marker (write-once per store) post-memory publication:
        for idx, (tag, err_cls) in enumerate((
            ("fexc", _FrozenPrimaryError),
            ("ki", _FrozenKeyboardInterrupt),
            ("se", _FrozenSlotsSystemExit),
        )):
            fp_pm_b = w / f"fs_pm_bind_{idx}.json"
            fs_pm_b = G.FenceStore.init(fp_pm_b)
            try:
                for name, fn, mem_check, disk_check in (
                    (
                        "bind_enforcer_id",
                        lambda _fs=fs_pm_b, _i=idx: _fs.bind_enforcer_id(f"enf-pm-b-{_i}"),
                        lambda _fs=fs_pm_b, _i=idx: _fs._data.get("enforcer_id") == f"enf-pm-b-{_i}",
                        lambda d, _i=idx: d.get("enforcer_id") == f"enf-pm-b-{_i}",
                    ),
                    (
                        "bind_version_marker",
                        lambda _fs=fs_pm_b: _fs.bind_version_marker(vs.marker),
                        lambda _fs=fs_pm_b: _fs._data.get("version_marker") == vs.marker,
                        lambda d: d.get("version_marker") == vs.marker,
                    ),
                ):
                    err = err_cls(f"fsb-{name}-pm-{tag}")
                    st_fbp, res_fbp = _arm_post_memory_store_lock_exit_fault(monkeypatch, fp_pm_b, err)
                    try:
                        with pytest.raises(err_cls) as exc_fbp:
                            fn()
                        assert exc_fbp.value is err, f"{name}:{tag}"
                        assert st_fbp["committed"] and st_fbp["unlock_faulted"] and st_fbp["close_interrupted"], f"{name}:{tag}"
                        assert st_fbp["close_calls"] == 1, f"{name}:{tag}"
                        assert st_fbp["reused_fd"] == st_fbp["faulted_fd"] and not st_fbp["reused_fd_closed_by_retry"], f"{name}:{tag}"
                        _assert_unrelated_devnull_alive(st_fbp["reused_fd"])
                        assert mem_check(), f"in-memory _data not installed: {name}:{tag}"
                        assert disk_check(json.loads(fp_pm_b.read_text(encoding="utf-8"))), f"{name}:{tag}"
                        assert fs_pm_b._durability_uncertain is False, f"{name}:{tag}"
                    finally:
                        res_fbp()
                    _assert_fd_closed(st_fbp["faulted_fd"])
                    with G._store_file_lock(fp_pm_b, timeout=0.05):
                        pass
            finally:
                _close_if_supported(fs_pm_b)

        # rebind_version_marker & append_reconcile_log post-memory publication:
        vs_alt_pm = G.VersionStore.init(w / "vs_alt_pm.json")
        try:
            fs_pm_cases = [
                (
                    "rebind_version_marker",
                    (
                        ("fexc", lambda: fs.rebind_version_marker(vs_alt_pm.marker), lambda: fs._data.get("version_marker") == vs_alt_pm.marker, lambda d: d.get("version_marker") == vs_alt_pm.marker),
                        ("ki", lambda: fs.rebind_version_marker(vs.marker), lambda: fs._data.get("version_marker") == vs.marker, lambda d: d.get("version_marker") == vs.marker),
                        ("se", lambda: fs.rebind_version_marker(vs_alt_pm.marker), lambda: fs._data.get("version_marker") == vs_alt_pm.marker, lambda d: d.get("version_marker") == vs_alt_pm.marker),
                    ),
                ),
                (
                    "append_reconcile_log",
                    (
                        ("fexc", lambda: fs.append_reconcile_log({"route_id": "R1-pm", "at": NOW + 10, "applied_hashes": []}), lambda: fs._data["reconcile_log"][-1]["route_id"] == "R1-pm", lambda d: d["reconcile_log"][-1]["route_id"] == "R1-pm"),
                        ("ki", lambda: fs.append_reconcile_log({"route_id": "R2-pm", "at": NOW + 11, "applied_hashes": []}), lambda: fs._data["reconcile_log"][-1]["route_id"] == "R2-pm", lambda d: d["reconcile_log"][-1]["route_id"] == "R2-pm"),
                        ("se", lambda: fs.append_reconcile_log({"route_id": "R3-pm", "at": NOW + 12, "applied_hashes": []}), lambda: fs._data["reconcile_log"][-1]["route_id"] == "R3-pm", lambda d: d["reconcile_log"][-1]["route_id"] == "R3-pm"),
                    ),
                ),
            ]
            for name, subcases in fs_pm_cases:
                for tag, fn, mem_check, disk_check in subcases:
                    if tag == "fexc":
                        err = _FrozenPrimaryError(f"fs-{name}-pm-fexc")
                    elif tag == "ki":
                        err = _FrozenKeyboardInterrupt(f"fs-{name}-pm-ki")
                    else:
                        err = _FrozenSlotsSystemExit(f"fs-{name}-pm-se")
                    st_fp_pm, res_fp_pm = _arm_post_memory_store_lock_exit_fault(monkeypatch, fp, err)
                    try:
                        with pytest.raises(type(err)) as exc_fp_pm:
                            fn()
                        assert exc_fp_pm.value is err, f"{name}:{tag}"
                        assert st_fp_pm["committed"] and st_fp_pm["unlock_faulted"] and st_fp_pm["close_interrupted"], f"{name}:{tag}"
                        assert st_fp_pm["close_calls"] == 1, f"{name}:{tag}"
                        assert st_fp_pm["reused_fd"] == st_fp_pm["faulted_fd"] and not st_fp_pm["reused_fd_closed_by_retry"], f"{name}:{tag}"
                        _assert_unrelated_devnull_alive(st_fp_pm["reused_fd"])
                        assert mem_check(), f"in-memory _data not installed: {name}:{tag}"
                        assert disk_check(json.loads(fp.read_text(encoding="utf-8"))), f"{name}:{tag}"
                        assert fs._durability_uncertain is False, f"{name}:{tag}"
                    finally:
                        res_fp_pm()
                    _assert_fd_closed(st_fp_pm["faulted_fd"])
                    with G._store_file_lock(fp, timeout=0.05):
                        pass
        finally:
            _close_if_supported(vs_alt_pm)

        # 4C: Direct lock/guard/store __exit__ cleanup-error preservation on frozen primary.
        # 4C-i: _StoreFileLock.__exit__ when unlock raises frozen Exception while body raised frozen primary.
        real_flock = fcntl.flock
        cleanup_fexc = _FrozenSlotsError("unlock-boom")
        primary_fexc = _FrozenPrimaryError("body-under-store-lock")

        def spy_flock(fd, op):
            if op == fcntl.LOCK_UN:
                raise cleanup_fexc
            return real_flock(fd, op)

        monkeypatch.setattr(fcntl, "flock", spy_flock)
        try:
            with pytest.raises(_FrozenPrimaryError) as exc_4c1:
                with G._store_file_lock(w / "lock_test.json"):
                    raise primary_fexc
            assert exc_4c1.value is primary_fexc
        finally:
            monkeypatch.setattr(fcntl, "flock", real_flock)

        # 4C-ii: _ScopedCommitGuard & deferred journal-lock unwind via PUBLIC save_route (works on
        # both r1ax ExitStack and r1ay/r1az _DeferredLockGuard without private-class dependency).
        ki_sc = _FrozenSlotsKeyboardInterrupt("scoped-guard-ki")
        with pytest.raises(_FrozenSlotsKeyboardInterrupt) as exc_4c2:
            with G._scoped_commit_guard(w / "scoped.json", lambda: _PlainMutexGuard(threading.Lock())):
                raise ki_sc
        assert exc_4c2.value is ki_sc
        assert getattr(G._ACTIVE_COMMIT_GUARD_TLS, "entry", None) is None

        s_def, h_def, clr_def = _make_stop_and_clear("ay-def", route="R1", ver=2)
        fs.save_route("R1", {h_def: G._Admitted(s_def, h_def, True)}, set(), {})
        se_def = _FrozenSlotsSystemExit("deferred-journal-lock-se")
        st_def, res_def = _arm_post_replace_dir_fsync_fault(monkeypatch, fp, se_def)
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_4c3:
                fs.save_route(
                    "R1",
                    {},
                    {h_def},
                    {},
                    spent_proofs={h_def: clr_def},
                    verified_spent={h_def},
                    cleared_pending_versions={2},
                )
            assert exc_4c3.value is se_def
            assert st_def["replaced"] and st_def["fsync_faulted"] and st_def["close_faulted"]
        finally:
            res_def()
        fs.ensure_durable()

        # 4C-iii: VersionStore.__exit__, FenceStore.__exit__, GateVerifier.__exit__ when close() raises
        # a frozen Exception while body raised a frozen primary.
        vs_cm = G.VersionStore()
        fs_cm = G.FenceStore()
        g_cm = G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
            verify=verify,
            versions=vs_cm,
            fence_store=fs_cm,
            head=Head(),
            public_records=PublicRecords(),
            clock=lambda: NOW,
        )
        for obj, label in ((vs_cm, "vs"), (fs_cm, "fs"), (g_cm, "gv")):
            p_err = _FrozenPrimaryError(f"{label}-body-frozen")
            c_err = _FrozenSlotsError(f"{label}-close-frozen")
            monkeypatch.setattr(obj, "close", lambda _e=c_err: (_ for _ in ()).throw(_e))
            with pytest.raises(_FrozenPrimaryError) as exc_cm:
                with obj:
                    raise p_err
            assert exc_cm.value is p_err, label
    finally:
        _close_if_supported(vs)
        _close_if_supported(fs)
