"""Must-fail regression tests for core fix rounds r1az / r1ba / r1bb / r1bc (M1 descriptor/handle/tmp
cleanup preserving primary failures, Fix 1 preserving attached close errors on owner-lock and
store-lock acquisition without `raise err from None` erasure, Fix 2 / r1bc Fixes (a)-(c) one-shot
close-once guard without retry plus single-authority owner-lock rollback and transient lock
pre-registration cleanup, M2 fail-closed policy authority invalidation on interrupted BaseException
reloads, and M3/Fix 3 / r1bc Fix (d) true post-commit real-write-path matrix distinguishing disk
commit from in-memory installation including the private `_durability_uncertain` flag transition).

Dedicated must-fail tests (PASS on core-r1bc/r1bd/restart-R1, FAIL on core-r1bb / core-r1ba / core-r1ay) proving that:
1. (M1) A `finally: os.close` / handle-close / unlink failure NEVER replaces a propagating
   ordinary Exception, frozen Exception, frozen KeyboardInterrupt, or frozen SystemExit across:
   - `FenceStore.append_stop_journal` (append `fd`, parent `dir_fd`, torn-tail `tfd` — after
     real `os.write` lands bytes on disk, frozen interrupt is NOT replaced by `OSError` and NOT
     swallowed as `False`; ordinary `OSError` keeps original errno in log; normal `close` EIO
     still fails closed as `False`);
   - `_atomic_write_json` via public `FenceStore.save_route` & `VersionStore.raise_to` (after
     real `os.replace` lands on disk, post-replace `dir_fd` `fsync` frozen interrupt + `close`
     EIO propagates the exact interrupt with `.uncertain=True` instead of turning into
     `GateRefused(OSError)`; frozen `Exception` + `close` EIO keeps the original exception type
     name; pre-replace temp-stream `handle.flush()` + `handle.close()` EIO preserves primary
     failure, attaches close EIO, cleans `.tmp`, and clears `.uncertain` on pre-replace KI);
   - `_fsync_path_and_parent` via public `VersionStore.ensure_durable` & `FenceStore.ensure_durable`,
     plus `_clear_uncertain_on_disk`, `_mark_uncertain_on_disk`, `_finish_noop_if_uncertain`,
     `compact_stop_journal` (unlink & rewrite), and `GateVerifier.close`.
2. (r1bb Fix 1 — isolated) `_acquire_owner_lock` (`BlockingIOError`, `PermissionError(EACCES)`,
   `OSError(EIO)` -> `_OwnerLockIOError`) and `_StoreFileLock.__enter__` preserve any attached
   close/cleanup error (`__cause__`) while suppressing ambient context (`__suppress_context__=True`)
   instead of erasing it with `raise err from None`.
3. (r1bb Fix 2 / r1bc Fixes (a)-(c) — isolated) Interrupted unlock in `_release_owner_lock`,
   `VersionStore.close`, `FenceStore.close`, and `_StoreFileLock.__exit__` always invokes one-shot
   close (`close_calls == 1`, NEVER retrying `os.close(fd)` so a reused unrelated descriptor is
   never closed); `_ensure_owner_lock` clears `_owner_fd`/`_owner_pid` on every rollback path;
   and `_StoreFileLock.__enter__` closes `fd` once on pre-registration `os.getpid()` or
   `_LIVE_TRANSIENT_LOCK_FDS.add` failures.
4. (M2) An interrupted `GateVerifier._load_fence_store` (or direct `_policy_op_guard(reload=True)`)
   raising frozen `KeyboardInterrupt` or frozen `slots=True` `SystemExit` atomically bumps policy
   epoch AND latches `_fence_error` under `_policy_lock` BEFORE releasing `_reload_inflight`,
   refusing pre-reload snapshots AND current-epoch `_policy_commit_guard` AND preventing
   `_persist_fence_snapshot_with_prune` from reusing stale spent authority until a clean reload
   succeeds, while re-raising the exact original interrupt.
5. (M3 / r1bb Fix 3) True post-commit real-write-path checks (zero mocking of write methods or
   `_atomic_write_json`) distinguishing disk commit (`os.replace`) from in-memory installation
   (`_routes[r].top`, `vs._retired_floors`, `vs._highest`, `fs._data`), faulting AFTER both disk
   commit AND in-memory publication through the real write + `_store_file_lock.__exit__` path.

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

from dataclasses import dataclass
import errno
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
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


def _arm_post_replace_fsync_and_close_fault(
    monkeypatch,
    target_path: Path,
    fsync_err: BaseException,
    close_err: BaseException,
    *,
    match_payload=None,
):
    """Spy on os.replace/os.open/os.fsync/os.close: lets the ENTIRE real write path execute and
    land `os.replace(..., target_path)` on disk (optionally matching `match_payload(decoded)`),
    then faults parent-dir `os.fsync(dir_fd)` with `fsync_err` AND faults `os.close(dir_fd)` with
    `close_err` (closing the real fd first so no OS descriptor leaks)."""
    real_replace = os.replace
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    state = {"replaced": False, "dir_fds": set(), "fsync_faulted": False, "close_faulted": False}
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
            state["fsync_faulted"] = True
            raise fsync_err
        return real_fsync(fd)

    def spy_close(fd):
        if fd in state["dir_fds"]:
            state["dir_fds"].discard(fd)
            if state["fsync_faulted"] and not state["close_faulted"]:
                state["close_faulted"] = True
                real_close(fd)
                raise close_err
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


def _arm_post_write_journal_fsync_and_close_fault(
    monkeypatch,
    jpath: Path,
    fsync_err: BaseException,
    close_err: BaseException,
    *,
    stage: str = "append",
):
    """Spy on os.open/os.write/os.fsync/os.close for `append_stop_journal`:
    - stage='append': lets real `os.write` land bytes in `jpath`, then faults `os.fsync(fd)` + `os.close(fd)`.
    - stage='dir': lets real `os.write` + `os.fsync(fd)` + `os.close(fd)` succeed, then faults `dir_fd` `fsync` + `close`.
    - stage='truncate': faults torn-tail `tfd` `os.fsync(tfd)` + `os.close(tfd)`."""
    real_open = os.open
    real_write = os.write
    real_fsync = os.fsync
    real_close = os.close
    state = {
        "target_fds": set(),
        "append_fds": set(),
        "written": False,
        "append_done": False,
        "fsync_faulted": False,
        "close_faulted": False,
    }
    jpath_str = os.fspath(jpath)
    parent_str = os.fspath(jpath.parent)

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        sp = os.fspath(p)
        if stage == "truncate" and sp == jpath_str and (flags & os.O_WRONLY) and not (flags & os.O_APPEND):
            state["target_fds"].add(fd)
        elif sp == jpath_str and (flags & os.O_APPEND):
            state["append_fds"].add(fd)
            if stage == "append":
                state["target_fds"].add(fd)
        elif stage == "dir" and state["append_done"] and not state["fsync_faulted"] and sp == parent_str:
            state["target_fds"].add(fd)
        return fd

    def spy_write(fd, data):
        n = real_write(fd, data)
        if fd in state["append_fds"] and n > 0:
            state["written"] = True
        return n

    def spy_fsync(fd):
        if fd in state["target_fds"] and not state["fsync_faulted"]:
            if stage != "append" or state["written"]:
                state["fsync_faulted"] = True
                raise fsync_err
        res = real_fsync(fd)
        if stage == "dir" and fd in state["append_fds"] and state["written"]:
            state["append_done"] = True
        return res

    def spy_close(fd):
        state["append_fds"].discard(fd)
        if fd in state["target_fds"]:
            state["target_fds"].discard(fd)
            if state["fsync_faulted"] and not state["close_faulted"]:
                state["close_faulted"] = True
                real_close(fd)
                raise close_err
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


def _arm_barrier_fsync_and_close_fault(
    monkeypatch,
    target_path: Path,
    fsync_err: BaseException,
    close_err: BaseException,
    *,
    stage: str = "file",
):
    """Spy for `_fsync_path_and_parent`: faults either `file_fd` or `dir_fd` `os.fsync` + `os.close`."""
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    state = {"file_fds": set(), "target_fds": set(), "file_synced": False, "fsync_faulted": False, "close_faulted": False}
    target_str = os.fspath(target_path)
    parent_str = os.fspath(target_path.parent)

    def spy_open(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        sp = os.fspath(p)
        if sp == target_str:
            state["file_fds"].add(fd)
            if stage == "file" and not state["fsync_faulted"]:
                state["target_fds"].add(fd)
        elif stage == "dir" and state["file_synced"] and not state["fsync_faulted"] and sp == parent_str:
            state["target_fds"].add(fd)
        return fd

    def spy_fsync(fd):
        if fd in state["target_fds"] and not state["fsync_faulted"]:
            state["fsync_faulted"] = True
            raise fsync_err
        res = real_fsync(fd)
        if fd in state["file_fds"]:
            state["file_synced"] = True
        return res

    def spy_close(fd):
        state["file_fds"].discard(fd)
        if fd in state["target_fds"]:
            state["target_fds"].discard(fd)
            if state["fsync_faulted"] and not state["close_faulted"]:
                state["close_faulted"] = True
                real_close(fd)
                raise close_err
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
    arm_on_unlink: Path | None = None,
):
    """Spy on os.open/os.replace/os.fsync/Path.unlink/fcntl.flock/os.close so the ENTIRE real
    write, unlink, or fsync-barrier path AND the store's subsequent in-memory cache assignment
    (`self._highest = ...`, `self._data = ...`, `self._durability_uncertain = False`, etc.) ALL
    complete cleanly before faulting `_store_file_lock(target_path).__exit__` during `LOCK_UN`
    with `unlock_err` AND simulating a post-kernel-close interrupt on `os.close(lock_fd)`: closes
    `lock_fd` ONCE, reuses the exact fd number via `/dev/null`, and raises `close_interrupt` (so
    r1bc calls `os.close` once and leaves `/dev/null` untouched while r1bb retries `os.close` and
    destroys the unrelated `/dev/null` descriptor)."""
    real_open = os.open
    real_replace = os.replace
    real_fsync = os.fsync
    real_unlink = Path.unlink
    real_flock = fcntl.flock
    real_close = os.close
    lock_path_str = os.fspath(target_path.parent / f".{target_path.name}.lock")
    target_str = os.fspath(target_path)
    unlink_str = os.fspath(arm_on_unlink) if arm_on_unlink is not None else None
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
        if not arm_on_fsync and unlink_str is None and os.fspath(dst) == target_str:
            if match_payload is None or match_payload(json.loads(Path(dst).read_text(encoding="utf-8"))):
                state["committed"] = True
        return res

    def spy_fsync(fd):
        res = real_fsync(fd)
        if arm_on_fsync and fd in state["target_fds"]:
            state["committed"] = True
        return res

    def spy_unlink(self_p, *a, **kw):
        res = real_unlink(self_p, *a, **kw)
        if unlink_str is not None and os.fspath(self_p) == unlink_str:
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
    if unlink_str is not None:
        monkeypatch.setattr(Path, "unlink", spy_unlink)
    monkeypatch.setattr(fcntl, "flock", spy_flock)
    monkeypatch.setattr(os, "close", spy_close)

    def restore():
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "replace", real_replace)
        monkeypatch.setattr(os, "fsync", real_fsync)
        if unlink_str is not None:
            monkeypatch.setattr(Path, "unlink", real_unlink)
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


def test_mustfail_r1az_m1_finally_os_close_preserves_primary_across_all_fd_paths(tmp_path, monkeypatch):
    """r1az M1 (MUST FAIL on core-r1ay): a `finally: os.close` / temp-stream handle-close EIO
    failure NEVER replaces a propagating frozen interrupt, frozen Exception, or ordinary Exception
    across journal append (append fd, dir fd, torn-tail tfd), `_atomic_write_json` (pre-replace
    temp-stream handle flush+close AND post-replace dir fd fsync+close), `_fsync_path_and_parent`
    (file fd & dir fd), `_clear_uncertain_on_disk`, and `_mark_uncertain_on_disk`.
    (Owner/store lock acquisition, `_finish_noop_if_uncertain`, and `compact_stop_journal` are
    isolated in their own test functions below so one failure can never skip another.)"""
    w = _subdir(tmp_path, "m1_fd_paths")
    fp = w / "m1.f"
    vp = w / "m1.v"
    fs = G.FenceStore.init(fp)
    vs = G.VersionStore.init(vp)
    jpath = G._stop_journal_path(fp)
    s1, h1, clr1 = _make_stop_and_clear("az-m1-1", route="R1", ver=2)
    s2, h2, clr2 = _make_stop_and_clear("az-m1-2", route="R2", ver=2)
    try:
        # 1A-i: append_stop_journal — after real os.write lands bytes, os.fsync(fd) raises frozen
        # KI AND os.close(fd) raises EIO -> exact frozen KI escapes (on r1ay: swallowed as False!).
        ki_ja = _FrozenKeyboardInterrupt("journal-append-fsync-ki")
        st_ja, res_ja = _arm_post_write_journal_fsync_and_close_fault(
            monkeypatch, jpath, ki_ja, OSError(errno.EIO, "close EIO"), stage="append"
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_ja:
                fs.append_stop_journal(s1, base_known=True)
            assert exc_ja.value is ki_ja
            assert st_ja["written"] is True and st_ja["fsync_faulted"] is True and st_ja["close_faulted"] is True
            assert h1.encode("utf-8") in jpath.read_bytes()
        finally:
            res_ja()

        # 1A-ii: append_stop_journal — dir_fd fsync raises frozen slots SystemExit + close EIO.
        se_jd = _FrozenSlotsSystemExit("journal-dir-fsync-se")
        st_jd, res_jd = _arm_post_write_journal_fsync_and_close_fault(
            monkeypatch, jpath, se_jd, OSError(errno.EIO, "dir close EIO"), stage="dir"
        )
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_jd:
                fs.append_stop_journal(s2, base_known=True)
            assert exc_jd.value is se_jd
            assert st_jd["written"] is True and st_jd["fsync_faulted"] is True and st_jd["close_faulted"] is True
            assert h2.encode("utf-8") in jpath.read_bytes()
        finally:
            res_jd()

        # 1A-iii: append_stop_journal — torn-tail tfd fsync raises frozen KI + close EIO.
        with open(jpath, "ab") as jf:
            jf.write(b'{"torn_partial_json')
        ki_jt = _FrozenKeyboardInterrupt("journal-trunc-fsync-ki")
        st_jt, res_jt = _arm_post_write_journal_fsync_and_close_fault(
            monkeypatch, jpath, ki_jt, OSError(errno.EIO, "tfd close EIO"), stage="truncate"
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_jt:
                fs.append_stop_journal(s1, base_known=True)
            assert exc_jt.value is ki_jt
            assert st_jt["fsync_faulted"] is True and st_jt["close_faulted"] is True
        finally:
            res_jt()
        # Clean up torn tail with a real append.
        assert fs.append_stop_journal(s1, base_known=True) is True

        # 1A-iv: append_stop_journal normal close EIO still fails closed (returns False).
        s3, h3, _clr3 = _make_stop_and_clear("az-m1-3", route="R1", ver=3)
        real_open = os.open
        real_close = os.close
        norm_fds = set()
        norm_faulted = {"hit": False}

        def spy_open_norm(p, flags, *a, **kw):
            fd = real_open(p, flags, *a, **kw)
            if os.fspath(p) == os.fspath(jpath) and (flags & os.O_APPEND):
                norm_fds.add(fd)
            return fd

        def spy_close_norm(fd):
            if fd in norm_fds:
                norm_fds.discard(fd)
                if not norm_faulted["hit"]:
                    norm_faulted["hit"] = True
                    real_close(fd)
                    raise OSError(errno.EIO, "normal close EIO")
            return real_close(fd)

        monkeypatch.setattr(os, "open", spy_open_norm)
        monkeypatch.setattr(os, "close", spy_close_norm)
        try:
            assert fs.append_stop_journal(s3, base_known=True) is False
            assert norm_faulted["hit"] is True
        finally:
            monkeypatch.setattr(os, "open", real_open)
            monkeypatch.setattr(os, "close", real_close)

        # 1B-i: _atomic_write_json via public FenceStore.save_route — after real os.replace lands
        # on disk, dir_fd fsync raises frozen KI AND os.close(dir_fd) raises EIO -> exact frozen KI
        # escapes (on r1ay: replaced by GateRefused("durable gate store write failed (OSError)")!).
        ki_aw = _FrozenKeyboardInterrupt("atomic-post-replace-ki")
        st_aw, res_aw = _arm_post_replace_fsync_and_close_fault(
            monkeypatch, fp, ki_aw, OSError(errno.EIO, "atomic dir close EIO")
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_aw:
                fs.save_route(
                    "R1",
                    {h1: G._Admitted(s1, h1, True)},
                    set(),
                    {},
                )
            assert exc_aw.value is ki_aw
            assert st_aw["replaced"] is True and st_aw["fsync_faulted"] is True and st_aw["close_faulted"] is True
            assert h1 in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["fence"]
            assert fs.durability_uncertain is True
        finally:
            res_aw()
        fs.ensure_durable()
        assert fs.durability_uncertain is False

        # 1B-ii: _atomic_write_json via public VersionStore.raise_to — frozen Exception on dir_fd
        # fsync + close EIO -> GateRefused preserves original `_FrozenPrimaryError` type name (NOT OSError!).
        fe_aw = _FrozenPrimaryError("atomic-dir-fsync-frozen-exc")
        st_fe, res_fe = _arm_post_replace_fsync_and_close_fault(
            monkeypatch, vp, fe_aw, OSError(errno.EIO, "vs dir close EIO")
        )
        try:
            with pytest.raises(G.GateRefused) as exc_fe:
                vs.raise_to("R1", 2)
            assert "_FrozenPrimaryError" in str(exc_fe.value)
            assert "OSError" not in str(exc_fe.value)
            assert isinstance(exc_fe.value.__cause__, OSError)
            assert st_fe["replaced"] is True and st_fe["fsync_faulted"] is True and st_fe["close_faulted"] is True
            assert json.loads(vp.read_text(encoding="utf-8"))["versions"]["R1"] == 2
            assert vs.durability_uncertain is True
        finally:
            res_fe()
        vs.ensure_durable()
        assert vs.durability_uncertain is False

        # 1B-iii (r1ba R2 L4): _atomic_write_json pre-replace temp-stream handle.flush() +
        # handle.close() EIO double-failure (via public VersionStore.raise_to) preserves primary
        # (frozen KI AND ordinary frozen Exception), cleans `.tmp`, attaches handle-close EIO to
        # GateRefused.__cause__, and clears `.uncertain` on pre-replace KI while leaving disk intact.
        real_fdopen = os.fdopen
        for tag, flush_err, ver_try in (
            ("ki", _FrozenKeyboardInterrupt("atomic-pre-replace-flush-ki"), 3),
            ("fexc", _FrozenPrimaryError("atomic-pre-replace-flush-fexc"), 3),
        ):
            pre_state = {"flush_faulted": False, "close_faulted": False}

            class _FaultingTmpHandle:
                def __init__(self, inner, _err=flush_err, _st=pre_state):
                    self._inner = inner
                    self._err = _err
                    self._st = _st

                def write(self, data):
                    return self._inner.write(data)

                def flush(self):
                    self._inner.flush()
                    if not self._st["flush_faulted"]:
                        self._st["flush_faulted"] = True
                        raise self._err

                def close(self):
                    self._inner.close()
                    if self._st["flush_faulted"] and not self._st["close_faulted"]:
                        self._st["close_faulted"] = True
                        raise OSError(errno.EIO, "temp handle close EIO")

            def spy_fdopen(fd, *a, _rf=real_fdopen, _cls=_FaultingTmpHandle, **kw):
                return _cls(_rf(fd, *a, **kw))

            monkeypatch.setattr(os, "fdopen", spy_fdopen)
            try:
                if tag == "fexc":
                    with pytest.raises(G.GateRefused) as exc_pre:
                        vs.raise_to("R1", ver_try)
                    assert "_FrozenPrimaryError" in str(exc_pre.value)
                    assert "OSError" not in str(exc_pre.value)
                    assert isinstance(exc_pre.value.__cause__, OSError)
                    assert vs.durability_uncertain is True
                else:
                    with pytest.raises(_FrozenKeyboardInterrupt) as exc_pre:
                        vs.raise_to("R1", ver_try)
                    assert exc_pre.value is flush_err
                    assert vs.durability_uncertain is False
                    assert G._marker_uncertain_on_disk(vp) is False
                assert pre_state["flush_faulted"] is True and pre_state["close_faulted"] is True, tag
                assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == [], tag
                assert json.loads(vp.read_text(encoding="utf-8"))["versions"]["R1"] == 2, tag
            finally:
                monkeypatch.setattr(os, "fdopen", real_fdopen)
            if vs.durability_uncertain:
                vs.ensure_durable()
                assert vs.durability_uncertain is False

        # 1B-iv (r1bc Fix (a), MUST FAIL on r1bb): `_ClosingFD.__exit__` NEVER retries `os.close`
        # after an interrupt — on post-kernel-close interrupt with fd-number reuse, `os.close` is
        # called ONCE and the unrelated `/dev/null` descriptor at that fd integer stays alive; on
        # pre-close interrupt, `_ClosingFD` marks itself closed (`closed is True`, `_fd is None`)
        # before the single close attempt so repeat `close()`/`__exit__` calls perform 0 retries.
        real_open_i = os.open
        real_fdopen_i = os.fdopen
        real_close_i = os.close
        ki_tfd = _FrozenSlotsKeyboardInterrupt("atomic-temp-fd-close-ki")
        tfd_state = {
            "fd": None,
            "active": False,
            "close_calls": 0,
            "fd_closed_once": False,
            "reused_fd": None,
            "reused_fd_closed_by_retry": False,
        }

        def spy_fdopen_i(fd, *a, **kw):
            if tfd_state["fd"] is None:
                tfd_state["fd"] = fd
                tfd_state["active"] = True
            return real_fdopen_i(fd, *a, **kw)

        def spy_close_i(fd):
            if tfd_state["active"] and fd == tfd_state["fd"]:
                tfd_state["close_calls"] += 1
                if tfd_state["close_calls"] == 1:
                    real_close_i(fd)
                    tfd_state["fd_closed_once"] = True
                    tfd_state["reused_fd"] = _reuse_fd_with_devnull(fd, real_open_i, real_close_i)
                    raise ki_tfd
                tfd_state["reused_fd_closed_by_retry"] = True
                tfd_state["active"] = False
            return real_close_i(fd)

        monkeypatch.setattr(os, "fdopen", spy_fdopen_i)
        monkeypatch.setattr(os, "close", spy_close_i)
        try:
            with pytest.raises(_FrozenSlotsKeyboardInterrupt) as exc_tfd:
                vs.raise_to("R1", 3)
            assert exc_tfd.value is ki_tfd
            assert tfd_state["fd"] is not None and tfd_state["close_calls"] == 1
            assert tfd_state["reused_fd"] == tfd_state["fd"]
            assert tfd_state["reused_fd_closed_by_retry"] is False
            _assert_unrelated_devnull_alive(tfd_state["reused_fd"])
            assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
            assert vs.durability_uncertain is False
            assert G._marker_uncertain_on_disk(vp) is False
            assert json.loads(vp.read_text(encoding="utf-8"))["versions"]["R1"] == 2
        finally:
            monkeypatch.setattr(os, "fdopen", real_fdopen_i)
            monkeypatch.setattr(os, "close", real_close_i)
            if tfd_state["reused_fd"] is not None and not tfd_state["reused_fd_closed_by_retry"]:
                rfd = tfd_state["reused_fd"]
                tfd_state["reused_fd"] = None
                real_close_i(rfd)
            elif tfd_state["fd"] is not None and not tfd_state["fd_closed_once"]:
                tfd_state["fd_closed_once"] = True
                real_close_i(tfd_state["fd"])
        _assert_fd_closed(tfd_state["fd"])

        # Direct `_ClosingFD` pre-kernel-close interrupt AFTER mark-closed (`_closed = True`) and
        # BEFORE `os.close(fd)` is attempted (r1bd M4, MUST FAIL on r1bc AND r1bb): unwind
        # backstop sees `closer.attempted is False` and STILL closes `pre_fd` ONCE at the OS level
        # (`EBADF` verified BEFORE any fixture cleanup), while repeat `close()` / `__exit__()`
        # remain 0-call no-ops.
        pre_fd = real_open_i(os.devnull, os.O_RDONLY)
        pre_ki = _FrozenKeyboardInterrupt("closing-fd-pre-kernel-ki")
        pre_st = {"calls": 0, "closed": False, "arm": True}

        class _InterruptAfterClosingFDMarkClosed(G._ClosingFD):
            def __setattr__(self, name, value):
                super().__setattr__(name, value)
                if name == "_closed" and value is True and pre_st["arm"]:
                    pre_st["arm"] = False
                    raise pre_ki

        def spy_close_pre(fd):
            if fd == pre_fd:
                pre_st["calls"] += 1
                pre_st["closed"] = True
            return real_close_i(fd)

        guard = _InterruptAfterClosingFDMarkClosed(pre_fd, label="pre-kernel guard test")
        monkeypatch.setattr(os, "close", spy_close_pre)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_pre:
                with guard:
                    pass
            assert exc_pre.value is pre_ki
            assert pre_st["calls"] == 1
            assert guard.closed is True and guard._fd is None
            # OS-level release asserted BEFORE any fixture cleanup (FAILS on r1bc: calls==0, fd alive).
            _assert_fd_closed(pre_fd)
            # Repeat close() / __exit__ are no-ops (0 additional os.close calls).
            guard.close()
            guard.__exit__(None, None, None)
            assert pre_st["calls"] == 1
        finally:
            monkeypatch.setattr(os, "close", real_close_i)
            if not pre_st["closed"]:
                pre_st["closed"] = True
                real_close_i(pre_fd)

        # 1C-i: _fsync_path_and_parent via public VersionStore.ensure_durable & FenceStore.ensure_durable
        # — file_fd & dir_fd fsync frozen interrupt AND ordinary frozen Exception + close EIO.
        ki_bar = _FrozenKeyboardInterrupt("barrier-file-fsync-ki")
        st_bf, res_bf = _arm_barrier_fsync_and_close_fault(
            monkeypatch, vp, ki_bar, OSError(errno.EIO, "barrier file close EIO"), stage="file"
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_bf:
                vs.ensure_durable()
            assert exc_bf.value is ki_bar
            assert st_bf["fsync_faulted"] is True and st_bf["close_faulted"] is True
            assert vs.durability_uncertain is True
        finally:
            res_bf()
        vs.ensure_durable()

        fe_bar = _FrozenPrimaryError("barrier-dir-fsync-fexc")
        st_bfe, res_bfe = _arm_barrier_fsync_and_close_fault(
            monkeypatch, vp, fe_bar, OSError(errno.EIO, "barrier dir close EIO"), stage="dir"
        )
        try:
            with pytest.raises(G.GateRefused) as exc_bfe:
                vs.ensure_durable()
            assert "_FrozenPrimaryError" in str(exc_bfe.value)
            assert "OSError" not in str(exc_bfe.value)
            assert isinstance(exc_bfe.value.__cause__, OSError)
            assert st_bfe["file_synced"] is True and st_bfe["fsync_faulted"] is True and st_bfe["close_faulted"] is True
            assert vs.durability_uncertain is True
        finally:
            res_bfe()
        vs.ensure_durable()

        se_bar = _FrozenSlotsSystemExit("barrier-dir-fsync-se")
        st_bd, res_bd = _arm_barrier_fsync_and_close_fault(
            monkeypatch, fp, se_bar, OSError(errno.EIO, "barrier dir close EIO"), stage="dir"
        )
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_bd:
                fs.ensure_durable()
            assert exc_bd.value is se_bar
            assert st_bd["file_synced"] is True and st_bd["fsync_faulted"] is True and st_bd["close_faulted"] is True
            assert fs.durability_uncertain is True
        finally:
            res_bd()
        fs.ensure_durable()

        # 1C-ii: _mark_uncertain_on_disk & _clear_uncertain_on_disk double-failure preserve primary.
        ki_mk = _FrozenKeyboardInterrupt("mark-uncertain-write-ki")
        real_open_m = os.open
        real_write_m = os.write
        real_close_m = os.close
        mk_fds = set()
        mk_state = {"wf": False, "cf": False}
        mpath_str = os.fspath(G._uncertain_marker_path(fp))

        def spy_open_m(p, flags, *a, **kw):
            fd = real_open_m(p, flags, *a, **kw)
            if os.fspath(p) == mpath_str:
                mk_fds.add(fd)
            return fd

        def spy_write_m(fd, data):
            if fd in mk_fds and not mk_state["wf"]:
                mk_state["wf"] = True
                raise ki_mk
            return real_write_m(fd, data)

        def spy_close_m(fd):
            if fd in mk_fds:
                mk_fds.discard(fd)
                if mk_state["wf"] and not mk_state["cf"]:
                    mk_state["cf"] = True
                    real_close_m(fd)
                    raise OSError(errno.EIO, "mark close EIO")
            return real_close_m(fd)

        monkeypatch.setattr(os, "open", spy_open_m)
        monkeypatch.setattr(os, "write", spy_write_m)
        monkeypatch.setattr(os, "close", spy_close_m)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_mk:
                G._mark_uncertain_on_disk(fp)
            assert exc_mk.value is ki_mk
            assert mk_state["wf"] is True and mk_state["cf"] is True
        finally:
            monkeypatch.setattr(os, "open", real_open_m)
            monkeypatch.setattr(os, "write", real_write_m)
            monkeypatch.setattr(os, "close", real_close_m)
        G._clear_uncertain_on_disk(fp)

        # _clear_uncertain_on_disk dir_fd fsync + close EIO (frozen KI AND frozen Exception).
        for tag, clr_err in (
            ("ki", _FrozenKeyboardInterrupt("clear-uncertain-dir-ki")),
            ("fexc", _FrozenPrimaryError("clear-uncertain-dir-fexc")),
        ):
            G._mark_uncertain_on_disk(fp)
            assert G._marker_uncertain_on_disk(fp) is True
            real_open_c = os.open
            real_fsync_c = os.fsync
            real_close_c = os.close
            clr_fds = set()
            clr_state = {"ff": False, "cf": False}

            def spy_open_c(p, flags, *a, **kw):
                fd = real_open_c(p, flags, *a, **kw)
                if os.fspath(p) == os.fspath(w) and not clr_state["ff"]:
                    clr_fds.add(fd)
                return fd

            def spy_fsync_c(fd):
                if fd in clr_fds and not clr_state["ff"]:
                    clr_state["ff"] = True
                    raise clr_err
                return real_fsync_c(fd)

            def spy_close_c(fd):
                if fd in clr_fds:
                    clr_fds.discard(fd)
                    if clr_state["ff"] and not clr_state["cf"]:
                        clr_state["cf"] = True
                        real_close_c(fd)
                        raise OSError(errno.EIO, "clear uncertain close EIO")
                return real_close_c(fd)

            monkeypatch.setattr(os, "open", spy_open_c)
            monkeypatch.setattr(os, "fsync", spy_fsync_c)
            monkeypatch.setattr(os, "close", spy_close_c)
            try:
                if tag == "fexc":
                    with pytest.raises(G.GateRefused) as exc_cu_m:
                        G._clear_uncertain_on_disk(fp)
                    assert "_FrozenPrimaryError" in str(exc_cu_m.value)
                    assert "OSError" not in str(exc_cu_m.value)
                    assert isinstance(exc_cu_m.value.__cause__, OSError)
                else:
                    with pytest.raises(_FrozenKeyboardInterrupt) as exc_cu_m:
                        G._clear_uncertain_on_disk(fp)
                    assert exc_cu_m.value is clr_err
                assert clr_state["ff"] is True and clr_state["cf"] is True, tag
            finally:
                monkeypatch.setattr(os, "open", real_open_c)
                monkeypatch.setattr(os, "fsync", real_fsync_c)
                monkeypatch.setattr(os, "close", real_close_c)
        G._clear_uncertain_on_disk(fp)
    finally:
        _close_if_supported(vs)
        _close_if_supported(fs)


def test_mustfail_r1bb_fix1_owner_and_store_lock_acquire_preserves_close_error(tmp_path, monkeypatch):
    """r1bb Fix 1 & R1 L-1 (MUST FAIL on core-r1ba, isolated from 1C-iv/1D):
    `_acquire_owner_lock` (BlockingIOError, OSError(EAGAIN), OSError(EIO) -> _OwnerLockIOError)
    and `_StoreFileLock.__enter__` (non-OSError flock failure + close EIO / RuntimeError) keep
    the original contention/IO refusal as primary, suppress ambient context
    (`__suppress_context__ is True`), and PRESERVE any attached close/cleanup error as `__cause__`
    instead of erasing it with `raise err from None` (core-r1ba fails every assertion with
    `__cause__ is None`)."""
    w = _subdir(tmp_path, "fix1_lock_acquire_close_err")

    # 1C-iii-a: _acquire_owner_lock BlockingIOError + os.close EIO -> GateRefused("already owned")
    # preserves OSError(EIO) as __cause__ (core-r1ba: raise err from None erases __cause__ to None).
    real_flock = fcntl.flock
    real_close = os.close
    hit_a = {"close": 0}

    def spy_flock_bio(fd, op):
        raise BlockingIOError("already held")

    def spy_close_eio(fd):
        if hit_a["close"] == 0:
            hit_a["close"] += 1
            real_close(fd)
            raise OSError(errno.EIO, "owner close EIO")
        return real_close(fd)

    monkeypatch.setattr(fcntl, "flock", spy_flock_bio)
    monkeypatch.setattr(os, "close", spy_close_eio)
    try:
        with pytest.raises(G.GateRefused) as exc_own:
            G._acquire_owner_lock(w / "own_bio.json", "test store")
        assert "already owned" in str(exc_own.value)
        assert exc_own.value.__suppress_context__ is True
        assert isinstance(exc_own.value.__cause__, OSError)
        assert exc_own.value.__cause__.errno == errno.EIO
        assert hit_a["close"] == 1
    finally:
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)

    # 1C-iii-b: _acquire_owner_lock PermissionError(EACCES) (distinct from BlockingIOError,
    # entering the `except OSError` contention branch) + os.close EIO -> GateRefused("already
    # owned") preserves OSError(EIO) as __cause__.
    hit_b = {"close": 0}

    def spy_flock_eacces(fd, op):
        raise PermissionError(errno.EACCES, "lock access denied")

    def spy_close_eio_b(fd):
        if hit_b["close"] == 0:
            hit_b["close"] += 1
            real_close(fd)
            raise OSError(errno.EIO, "owner eacces close EIO")
        return real_close(fd)

    monkeypatch.setattr(fcntl, "flock", spy_flock_eacces)
    monkeypatch.setattr(os, "close", spy_close_eio_b)
    try:
        with pytest.raises(G.GateRefused) as exc_eag:
            G._acquire_owner_lock(w / "own_eagain.json", "test store")
        assert "already owned" in str(exc_eag.value)
        assert exc_eag.value.__suppress_context__ is True
        assert isinstance(exc_eag.value.__cause__, OSError)
        assert exc_eag.value.__cause__.errno == errno.EIO
        assert hit_b["close"] == 1
    finally:
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)

    # 1C-iii-c: _acquire_owner_lock non-contention OSError(EIO) + os.close EBADF ->
    # _OwnerLockIOError preserves OSError(EBADF) as __cause__.
    hit_c = {"close": 0}

    def spy_flock_io(fd, op):
        raise OSError(errno.EIO, "flock io err")

    def spy_close_ebadf(fd):
        if hit_c["close"] == 0:
            hit_c["close"] += 1
            real_close(fd)
            raise OSError(errno.EBADF, "owner close EBADF")
        return real_close(fd)

    monkeypatch.setattr(fcntl, "flock", spy_flock_io)
    monkeypatch.setattr(os, "close", spy_close_ebadf)
    try:
        with pytest.raises(G._OwnerLockIOError) as exc_io:
            G._acquire_owner_lock(w / "own_io.json", "test store")
        assert "single-owner lock failed" in str(exc_io.value)
        assert exc_io.value.__suppress_context__ is True
        assert isinstance(exc_io.value.__cause__, OSError)
        assert exc_io.value.__cause__.errno == errno.EBADF
        assert hit_c["close"] == 1
    finally:
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)

    # 1C-iii-d (R1 L-1 + r1bc Fix (a), MUST FAIL on r1ba AND r1bb): _StoreFileLock.__enter__
    # non-OSError flock failure + close error (both OSError(EIO) and RuntimeError) preserves
    # attached __cause__ without `raise err from None` erasure, calls `os.close(fd)` AT MOST ONCE
    # (`close_calls == 1`), and never closes an unrelated reused descriptor at that fd integer.
    for tag, close_err in (
        ("oserror", OSError(errno.EIO, "store lock close EIO")),
        ("runtime", RuntimeError("store lock close runtime")),
    ):
        lock_target = w / f"store_lock_{tag}.json"
        lock_file_str = os.fspath(w / f".store_lock_{tag}.json.lock")
        real_open = os.open
        st_l = {
            "fds": set(),
            "faulted_fd": None,
            "close_calls": 0,
            "fd_closed_once": False,
            "reused_fd": None,
            "reused_fd_closed_by_retry": False,
        }

        def spy_open_l(p, flags, *a, _lf=lock_file_str, _st=st_l, _ro=real_open, **kw):
            fd = _ro(p, flags, *a, **kw)
            if os.fspath(p) == _lf:
                _st["fds"].add(fd)
            return fd

        def spy_flock_l(fd, op, _st=st_l, _rf=real_flock):
            if fd in _st["fds"]:
                _st["faulted_fd"] = fd
                raise RuntimeError("flock unexpected boom")
            return _rf(fd, op)

        def spy_close_l(fd, _st=st_l, _err=close_err, _ro=real_open, _rc=real_close):
            if fd == _st["faulted_fd"]:
                _st["close_calls"] += 1
                if _st["close_calls"] == 1:
                    _rc(fd)
                    _st["fd_closed_once"] = True
                    _st["reused_fd"] = _reuse_fd_with_devnull(fd, _ro, _rc)
                    raise _err
                _st["reused_fd_closed_by_retry"] = True
                return _rc(fd)
            return _rc(fd)

        monkeypatch.setattr(os, "open", spy_open_l)
        monkeypatch.setattr(fcntl, "flock", spy_flock_l)
        monkeypatch.setattr(os, "close", spy_close_l)
        try:
            with pytest.raises(G.GateRefused) as exc_sl:
                with G._store_file_lock(lock_target):
                    pass
            assert "durable gate store lock failed" in str(exc_sl.value), tag
            assert exc_sl.value.__suppress_context__ is True, tag
            assert exc_sl.value.__cause__ is close_err, tag
            assert st_l["close_calls"] == 1, tag
            assert st_l["faulted_fd"] is not None, tag
            assert st_l["reused_fd"] == st_l["faulted_fd"] and not st_l["reused_fd_closed_by_retry"], tag
            _assert_unrelated_devnull_alive(st_l["reused_fd"])
        finally:
            monkeypatch.setattr(os, "open", real_open)
            monkeypatch.setattr(fcntl, "flock", real_flock)
            monkeypatch.setattr(os, "close", real_close)
            if st_l["reused_fd"] is not None and not st_l["reused_fd_closed_by_retry"]:
                rfd = st_l["reused_fd"]
                st_l["reused_fd"] = None
                real_close(rfd)
            elif st_l["faulted_fd"] is not None and not st_l["fd_closed_once"]:
                st_l["fd_closed_once"] = True
                real_close(st_l["faulted_fd"])
        _assert_fd_closed(st_l["faulted_fd"])


def test_mustfail_r1az_m1_noop_uncertain_and_compact_stop_journal(tmp_path, monkeypatch):
    """Isolated 1C-iv (`_finish_noop_if_uncertain`) and 1D (`compact_stop_journal` rewrite &
    unlink) tests so they ALWAYS run independently (never skipped by 1C-iii), plus post-commit
    `_store_file_lock.__exit__` interrupted unlock/close checks that FAIL on core-r1ba."""
    w = _subdir(tmp_path, "m1_noop_and_compact")
    fp = w / "nc.f"
    vp = w / "nc.v"
    fs = G.FenceStore.init(fp)
    vs = G.VersionStore.init(vp)
    jpath = G._stop_journal_path(fp)
    s1, h1, clr1 = _make_stop_and_clear("az-nc-1", route="R1", ver=2)
    s2, h2, clr2 = _make_stop_and_clear("az-nc-2", route="R2", ver=2)
    s3, h3, _clr3 = _make_stop_and_clear("az-nc-3", route="R1", ver=3)
    try:
        # 1C-iv: FenceStore._finish_noop_if_uncertain & VersionStore._finish_noop_if_uncertain
        # interrupted by frozen KI/SE + close EIO AFTER _clear_uncertain_on_disk unlinks `.uncertain`
        # -> exact interrupt escapes AND `.uncertain` is re-marked fail-closed on disk!
        fs.bind_enforcer_id("enf-noop-m1")
        vs.record_recovery_floor("R1", 1)
        for label, store_obj, store_path, noop_fn, noop_err in (
            ("fs", fs, fp, lambda: fs.bind_enforcer_id("enf-noop-m1"), _FrozenKeyboardInterrupt("fs-noop-ki")),
            ("vs", vs, vp, lambda: vs.record_recovery_floor("R1", 1), _FrozenSlotsSystemExit("vs-noop-se")),
        ):
            G._mark_uncertain_on_disk(store_path)
            assert store_obj.durability_uncertain is True, label
            mpath_n = os.fspath(G._uncertain_marker_path(store_path))
            real_unlink_n = Path.unlink
            real_open_n = os.open
            real_fsync_n = os.fsync
            real_close_n = os.close
            n_state = {"unlinked": False, "dir_fds": set(), "ff": False, "cf": False}

            def spy_unlink_n(self_p, *a, _mp=mpath_n, _st=n_state, _ru=real_unlink_n, **kw):
                res = _ru(self_p, *a, **kw)
                if os.fspath(self_p) == _mp:
                    _st["unlinked"] = True
                return res

            def spy_open_n(p, flags, *a, _w=os.fspath(w), _st=n_state, _ro=real_open_n, **kw):
                fd = _ro(p, flags, *a, **kw)
                if _st["unlinked"] and not _st["ff"] and os.fspath(p) == _w:
                    _st["dir_fds"].add(fd)
                return fd

            def spy_fsync_n(fd, _st=n_state, _err=noop_err, _rf=real_fsync_n):
                if fd in _st["dir_fds"] and not _st["ff"]:
                    _st["ff"] = True
                    raise _err
                return _rf(fd)

            def spy_close_n(fd, _st=n_state, _rc=real_close_n):
                if fd in _st["dir_fds"]:
                    _st["dir_fds"].discard(fd)
                    if _st["ff"] and not _st["cf"]:
                        _st["cf"] = True
                        _rc(fd)
                        raise OSError(errno.EIO, "noop clear close EIO")
                return _rc(fd)

            monkeypatch.setattr(Path, "unlink", spy_unlink_n)
            monkeypatch.setattr(os, "open", spy_open_n)
            monkeypatch.setattr(os, "fsync", spy_fsync_n)
            monkeypatch.setattr(os, "close", spy_close_n)
            try:
                with pytest.raises(type(noop_err)) as exc_noop:
                    noop_fn()
                assert exc_noop.value is noop_err, label
                assert n_state["unlinked"] and n_state["ff"] and n_state["cf"], label
                assert store_obj.durability_uncertain is True, label
                assert G._marker_uncertain_on_disk(store_path) is True, label
            finally:
                monkeypatch.setattr(Path, "unlink", real_unlink_n)
                monkeypatch.setattr(os, "open", real_open_n)
                monkeypatch.setattr(os, "fsync", real_fsync_n)
                monkeypatch.setattr(os, "close", real_close_n)
            store_obj.ensure_durable()
            assert store_obj.durability_uncertain is False, label

            # True post-memory-update check on `_finish_noop_if_uncertain` (r1bc Fix (d), MUST FAIL
            # on r1bb AND if `self._durability_uncertain = False` is removed): start with the
            # PRIVATE flag `store_obj._durability_uncertain` True (and disk marker present), assert
            # BOTH preconditions, then verify the exact `True -> False` transition lands BEFORE
            # `_store_file_lock.__exit__` faults, while `os.close` runs ONCE preserving reused fd.
            G._mark_uncertain_on_disk(store_path)
            store_obj._durability_uncertain = True
            assert store_obj._durability_uncertain is True, label
            assert G._marker_uncertain_on_disk(store_path) is True, label
            ki_np_exit = _FrozenKeyboardInterrupt(f"{label}-noop-lock-exit-ki")
            st_np, res_np = _arm_post_memory_store_lock_exit_fault(
                monkeypatch, store_path, ki_np_exit, arm_on_fsync=True
            )
            try:
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_np:
                    noop_fn()
                assert exc_np.value is ki_np_exit, label
                assert st_np["committed"] and st_np["unlock_faulted"] and st_np["close_interrupted"], label
                assert st_np["close_calls"] == 1, label
                assert st_np["reused_fd"] == st_np["faulted_fd"] and not st_np["reused_fd_closed_by_retry"], label
                _assert_unrelated_devnull_alive(st_np["reused_fd"])
                assert store_obj._durability_uncertain is False, label
                assert G._marker_uncertain_on_disk(store_path) is False, label
                assert store_obj.durability_uncertain is False, label
            finally:
                res_np()
            _assert_fd_closed(st_np["faulted_fd"])
            with G._store_file_lock(store_path, timeout=0.05):
                pass

            # Separate peer marker-only scenario (kept intact): private flag starts False while a
            # peer handle's disk `.uncertain` marker is present -> no-op clears the disk marker
            # before lock exit, `os.close` runs once preserving reused fd.
            assert store_obj._durability_uncertain is False, label
            G._mark_uncertain_on_disk(store_path)
            assert store_obj._durability_uncertain is False, label
            assert store_obj.durability_uncertain is True, label
            ki_np_peer = _FrozenKeyboardInterrupt(f"{label}-noop-peer-lock-exit-ki")
            st_np_peer, res_np_peer = _arm_post_memory_store_lock_exit_fault(
                monkeypatch, store_path, ki_np_peer, arm_on_fsync=True
            )
            try:
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_np_peer:
                    noop_fn()
                assert exc_np_peer.value is ki_np_peer, label
                assert st_np_peer["committed"] and st_np_peer["unlock_faulted"] and st_np_peer["close_interrupted"], label
                assert st_np_peer["close_calls"] == 1, label
                assert st_np_peer["reused_fd"] == st_np_peer["faulted_fd"] and not st_np_peer["reused_fd_closed_by_retry"], label
                _assert_unrelated_devnull_alive(st_np_peer["reused_fd"])
                assert store_obj._durability_uncertain is False, label
                assert G._marker_uncertain_on_disk(store_path) is False, label
                assert store_obj.durability_uncertain is False, label
            finally:
                res_np_peer()
            _assert_fd_closed(st_np_peer["faulted_fd"])
            with G._store_file_lock(store_path, timeout=0.05):
                pass

        # 1D: compact_stop_journal rewrite AND unlink paths with post-commit dir_fd fsync + close EIO
        # (frozen interrupt AND ordinary frozen Exception preserving primary + attaching close EIO),
        # plus post-commit `_store_file_lock.__exit__` interrupted unlock/close (MUST FAIL on r1ba).
        assert fs.append_stop_journal(s1, base_known=True) is True
        assert fs.append_stop_journal(s2, base_known=True) is True
        assert fs.append_stop_journal(s3, base_known=True) is True
        fs.save_route("R1", {}, {h1}, {}, spent_proofs={h1: clr1}, verified_spent=set())
        fs.save_route("R2", {}, {h2}, {}, spent_proofs={h2: clr2}, verified_spent=set())
        # Rewrite path (drops s1, keeps s2 & s3): frozen slots SE + close EIO.
        se_crw = _FrozenSlotsSystemExit("compact-rewrite-dir-se")
        st_crw, res_crw = _arm_post_replace_fsync_and_close_fault(
            monkeypatch, jpath, se_crw, OSError(errno.EIO, "compact rewrite close EIO")
        )
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_crw:
                fs.compact_stop_journal(
                    verified_spent_by_route={"R1": {h1}},
                    verified_spent_proofs_by_route={"R1": {h1: clr1}},
                )
            assert exc_crw.value is se_crw
            assert st_crw["replaced"] is True and st_crw["fsync_faulted"] is True and st_crw["close_faulted"] is True
            assert all(d != h1 for _r, d, _bk in fs.load_stop_journal())
        finally:
            res_crw()

        # Rewrite path ordinary frozen Exception + close EIO (drops s2, keeps s3).
        fe_crw = _FrozenPrimaryError("compact-rewrite-dir-fexc")
        st_crw_fe, res_crw_fe = _arm_post_replace_fsync_and_close_fault(
            monkeypatch, jpath, fe_crw, OSError(errno.EIO, "compact rewrite fexc close EIO")
        )
        try:
            with pytest.raises(G.GateRefused) as exc_crw_fe:
                fs.compact_stop_journal(
                    verified_spent_by_route={"R2": {h2}},
                    verified_spent_proofs_by_route={"R2": {h2: clr2}},
                )
            assert "_FrozenPrimaryError" in str(exc_crw_fe.value)
            assert "OSError" not in str(exc_crw_fe.value)
            assert isinstance(exc_crw_fe.value.__cause__, OSError)
            assert st_crw_fe["replaced"] and st_crw_fe["fsync_faulted"] and st_crw_fe["close_faulted"]
            assert all(d != h2 for _r, d, _bk in fs.load_stop_journal())
        finally:
            res_crw_fe()

        # Unlink path (put only s1 in journal, compact to empty -> unlink + dir_fd fsync + close EIO):
        # tested for BOTH frozen KI and ordinary frozen Exception.
        for tag, cu_err in (
            ("ki", _FrozenKeyboardInterrupt("compact-unlink-dir-ki")),
            ("fexc", _FrozenPrimaryError("compact-unlink-dir-fexc")),
        ):
            jpath.unlink(missing_ok=True)
            assert fs.append_stop_journal(s1, base_known=True) is True
            real_unlink_u = Path.unlink
            real_open_u = os.open
            real_fsync_u = os.fsync
            real_close_u = os.close
            cu_state = {"unlinked": False, "dir_fds": set(), "fsync_faulted": False, "close_faulted": False}

            def spy_unlink_u(self_p, *a, _st=cu_state, _ru=real_unlink_u, **kw):
                res = _ru(self_p, *a, **kw)
                if os.fspath(self_p) == os.fspath(jpath):
                    _st["unlinked"] = True
                return res

            def spy_open_u(p, flags, *a, _st=cu_state, _ro=real_open_u, **kw):
                fd = _ro(p, flags, *a, **kw)
                if _st["unlinked"] and not _st["fsync_faulted"] and os.fspath(p) == os.fspath(w):
                    _st["dir_fds"].add(fd)
                return fd

            def spy_fsync_u(fd, _st=cu_state, _err=cu_err, _rf=real_fsync_u):
                if fd in _st["dir_fds"] and not _st["fsync_faulted"]:
                    _st["fsync_faulted"] = True
                    raise _err
                return _rf(fd)

            def spy_close_u(fd, _st=cu_state, _rc=real_close_u):
                if fd in _st["dir_fds"]:
                    _st["dir_fds"].discard(fd)
                    if _st["fsync_faulted"] and not _st["close_faulted"]:
                        _st["close_faulted"] = True
                        _rc(fd)
                        raise OSError(errno.EIO, "compact unlink close EIO")
                return _rc(fd)

            monkeypatch.setattr(Path, "unlink", spy_unlink_u)
            monkeypatch.setattr(os, "open", spy_open_u)
            monkeypatch.setattr(os, "fsync", spy_fsync_u)
            monkeypatch.setattr(os, "close", spy_close_u)
            try:
                if tag == "fexc":
                    with pytest.raises(G.GateRefused) as exc_cu:
                        fs.compact_stop_journal(
                            verified_spent_by_route={"R1": {h1}},
                            verified_spent_proofs_by_route={"R1": {h1: clr1}},
                        )
                    assert "_FrozenPrimaryError" in str(exc_cu.value)
                    assert "OSError" not in str(exc_cu.value)
                    assert isinstance(exc_cu.value.__cause__, OSError)
                else:
                    with pytest.raises(_FrozenKeyboardInterrupt) as exc_cu:
                        fs.compact_stop_journal(
                            verified_spent_by_route={"R1": {h1}},
                            verified_spent_proofs_by_route={"R1": {h1: clr1}},
                        )
                    assert exc_cu.value is cu_err
                assert cu_state["unlinked"] and cu_state["fsync_faulted"] and cu_state["close_faulted"], tag
                assert not jpath.exists(), tag
            finally:
                monkeypatch.setattr(Path, "unlink", real_unlink_u)
                monkeypatch.setattr(os, "open", real_open_u)
                monkeypatch.setattr(os, "fsync", real_fsync_u)
                monkeypatch.setattr(os, "close", real_close_u)

        # Post-commit `_store_file_lock.__exit__` interrupted unlock/close on compact_stop_journal
        # unlink (MUST FAIL on r1ba: leaks fp lock fd and keeps exclusive flock held).
        jpath.unlink(missing_ok=True)
        assert fs.append_stop_journal(s1, base_known=True) is True
        ki_cu_exit = _FrozenKeyboardInterrupt("compact-unlink-lock-exit-ki")
        st_cu_exit, res_cu_exit = _arm_post_memory_store_lock_exit_fault(
            monkeypatch, fp, ki_cu_exit, arm_on_unlink=jpath
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_cu_exit:
                fs.compact_stop_journal(
                    verified_spent_by_route={"R1": {h1}},
                    verified_spent_proofs_by_route={"R1": {h1: clr1}},
                )
            assert exc_cu_exit.value is ki_cu_exit
            assert st_cu_exit["committed"] and st_cu_exit["unlock_faulted"] and st_cu_exit["close_interrupted"]
            assert st_cu_exit["close_calls"] == 1
            assert st_cu_exit["reused_fd"] == st_cu_exit["faulted_fd"] and not st_cu_exit["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_cu_exit["reused_fd"])
            assert not jpath.exists()
        finally:
            res_cu_exit()
        _assert_fd_closed(st_cu_exit["faulted_fd"])
        with G._store_file_lock(fp, timeout=0.05):
            pass
    finally:
        _close_if_supported(vs)
        _close_if_supported(fs)


def test_mustfail_r1bb_fix2_interrupted_unlock_and_close_never_leaks_fd(tmp_path, monkeypatch):
    """r1bb Fix 2 & r1bc Fixes (a)/(b)/(c) (MUST FAIL on core-r1ba AND core-r1bb):
    - (2A, 2B) Interrupted `LOCK_UN` still closes the descriptor via `finally` (EBADF).
    - (2C, 2E) One-shot close NEVER retries `os.close(fd)` on pre- or post-close interrupt,
      preserving any unrelated `/dev/null` descriptor that reused the exact fd integer (`close_calls == 1`).
    - (2D-i, 2D-ii) Owner-lock rollback in `_ensure_owner_lock` clears `self._owner_fd` and
      `self._owner_pid` on every rollback path (including interrupt immediately after storing
      `self._owner_fd = fd`), so a surviving lazy handle re-acquires cleanly and later `close()`
      never closes a reused unrelated descriptor.
    - (2F) Transient `_StoreFileLock.__enter__` closes `fd` once on any ordinary, frozen, or
      BaseException failure in `os.getpid()` or `_LIVE_TRANSIENT_LOCK_FDS.add` after `os.open`."""
    w = _subdir(tmp_path, "fix2_interrupted_unlock_close")
    real_flock = fcntl.flock
    real_close = os.close
    real_open = os.open
    real_getpid = os.getpid

    # 2A: _release_owner_lock with interrupted LOCK_UN (frozen KI, frozen slots SE, frozen Exception)
    # still closes fd once (EBADF) and releases exclusive owner flock for immediate re-acquire.
    for idx, unlock_err in enumerate((
        _FrozenKeyboardInterrupt("rel-owner-unlock-ki"),
        _FrozenSlotsSystemExit("rel-owner-unlock-se"),
        _FrozenPrimaryError("rel-owner-unlock-fexc"),
    )):
        probe_p = w / f"rel_owner_{idx}.json"
        fd = G._acquire_owner_lock(probe_p, "test store")
        pid = real_getpid()
        st_2a = {"closed": False}

        def spy_flock_2a(f, op, _fd=fd, _err=unlock_err, _rf=real_flock):
            if f == _fd and op == fcntl.LOCK_UN:
                raise _err
            return _rf(f, op)

        def spy_close_2a(f, _fd=fd, _st=st_2a, _rc=real_close):
            if f == _fd:
                _st["closed"] = True
            return _rc(f)

        monkeypatch.setattr(fcntl, "flock", spy_flock_2a)
        monkeypatch.setattr(os, "close", spy_close_2a)
        try:
            with pytest.raises(type(unlock_err)) as exc_2a:
                G._release_owner_lock(fd, owner_pid=pid)
            assert exc_2a.value is unlock_err, idx
            assert st_2a["closed"] is True, idx
            _assert_fd_closed(fd)
        finally:
            monkeypatch.setattr(fcntl, "flock", real_flock)
            monkeypatch.setattr(os, "close", real_close)
            if not st_2a["closed"]:
                st_2a["closed"] = True
                real_close(fd)
        fd2 = G._acquire_owner_lock(probe_p, "test store")
        G._release_owner_lock(fd2, owner_pid=pid)

    # 2B (R2 #2 exact repro): VersionStore.close() and FenceStore.close() interrupted during LOCK_UN
    # still close _owner_fd once (EBADF), clear _owner_releasing, and allow a fresh store handle to
    # acquire immediately (core-r1ba drops _owner_fd before _release_owner_lock and leaks fd).
    vp = w / "vs_close_int.json"
    fp = w / "fs_close_int.json"
    vs = G.VersionStore.init(vp)
    fs = G.FenceStore.init(fp)
    v_fd = vs._owner_fd
    f_fd = fs._owner_fd
    assert isinstance(v_fd, int) and isinstance(f_fd, int)
    try:
        for label, store_obj, store_cls, store_p, held_fd, u_err in (
            ("vs", vs, G.VersionStore, vp, v_fd, _FrozenSlotsKeyboardInterrupt("vs-close-lock-un-ki")),
            ("fs", fs, G.FenceStore, fp, f_fd, _FrozenSlotsSystemExit("fs-close-lock-un-se")),
        ):
            st_2b = {"closed": False}

            def spy_flock_2b(f, op, _fd=held_fd, _err=u_err, _rf=real_flock):
                if f == _fd and op == fcntl.LOCK_UN:
                    raise _err
                return _rf(f, op)

            def spy_close_2b(f, _fd=held_fd, _st=st_2b, _rc=real_close):
                if f == _fd:
                    _st["closed"] = True
                return _rc(f)

            monkeypatch.setattr(fcntl, "flock", spy_flock_2b)
            monkeypatch.setattr(os, "close", spy_close_2b)
            try:
                with pytest.raises(type(u_err)) as exc_2b:
                    store_obj.close()
                assert exc_2b.value is u_err, label
                assert store_obj._owner_fd is None and store_obj._owner_releasing is False, label
                assert st_2b["closed"] is True, label
                _assert_fd_closed(held_fd)
            finally:
                monkeypatch.setattr(fcntl, "flock", real_flock)
                monkeypatch.setattr(os, "close", real_close)
                if not st_2b["closed"]:
                    st_2b["closed"] = True
                    real_close(held_fd)
            fresh = store_cls(store_p)
            try:
                assert isinstance(fresh._owner_fd, int), label
            finally:
                fresh.close()
    finally:
        _close_if_supported(vs)
        _close_if_supported(fs)

    # 2C-i (r1bc Fix (a), MUST FAIL on r1bb): _release_owner_lock double-interrupt (LOCK_UN raises
    # ki_1 AND post-kernel-close interrupt raises ki_2 after fd integer is reused by `/dev/null`):
    # `os.close(fd)` is called ONCE (`close_calls == 1`), unrelated `/dev/null` stays alive, and
    # `ki_1` is preserved.
    p_2c = w / "rel_owner_double_ki.json"
    fd_2c = G._acquire_owner_lock(p_2c, "test store")
    ki_2c_1 = _FrozenKeyboardInterrupt("rel-owner-unlock-ki-1")
    ki_2c_2 = _FrozenSlotsKeyboardInterrupt("rel-owner-close-ki-2")
    st_2c = {
        "active": True,
        "close_calls": 0,
        "fd_closed_once": False,
        "reused_fd": None,
        "reused_fd_closed_by_retry": False,
    }

    def spy_flock_2c(f, op):
        if f == fd_2c and op == fcntl.LOCK_UN:
            raise ki_2c_1
        return real_flock(f, op)

    def spy_close_2c(f):
        if st_2c["active"] and f == fd_2c:
            st_2c["close_calls"] += 1
            if st_2c["close_calls"] == 1:
                real_close(f)
                st_2c["fd_closed_once"] = True
                st_2c["reused_fd"] = _reuse_fd_with_devnull(f, real_open, real_close)
                raise ki_2c_2
            st_2c["reused_fd_closed_by_retry"] = True
            st_2c["active"] = False
        return real_close(f)

    monkeypatch.setattr(fcntl, "flock", spy_flock_2c)
    monkeypatch.setattr(os, "close", spy_close_2c)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2c:
            G._release_owner_lock(fd_2c, owner_pid=real_getpid())
        assert exc_2c.value is ki_2c_1
        assert st_2c["close_calls"] == 1
        assert st_2c["reused_fd"] == fd_2c and not st_2c["reused_fd_closed_by_retry"]
        _assert_unrelated_devnull_alive(st_2c["reused_fd"])
    finally:
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)
        if st_2c["reused_fd"] is not None and not st_2c["reused_fd_closed_by_retry"]:
            rfd = st_2c["reused_fd"]
            st_2c["reused_fd"] = None
            real_close(rfd)
        elif not st_2c["fd_closed_once"]:
            st_2c["fd_closed_once"] = True
            real_close(fd_2c)
    _assert_fd_closed(fd_2c)
    fd_2c_ok = G._acquire_owner_lock(p_2c, "test store")
    G._release_owner_lock(fd_2c_ok, owner_pid=real_getpid())

    # 2C-ii (r1bd M4, MUST FAIL on r1bc): pre-kernel-close interrupt AFTER unlock interrupt (and
    # BEFORE `os.close(fd)` is entered) in `_release_owner_lock` AND after `store._owner_fd = None`
    # in `VersionStore.close()` / `FenceStore.close()` -> unwind backstop STILL executes the single
    # underlying `os.close(fd)` (`close_calls == 1`), releasing BOTH the fd (`EBADF`) AND the
    # exclusive `.owner` flock BEFORE any fixture cleanup (re-acquisition succeeds immediately).
    p_2c_pre = w / "rel_owner_pre_close_ki.json"
    fd_2c_pre = G._acquire_owner_lock(p_2c_pre, "test store")
    st_2c_pre = {"close_calls": 0, "closed": False, "arm_flock": True, "arm_trace": False}
    prev_trace_2c = sys.gettrace()

    def spy_flock_2c_pre(f, op):
        if st_2c_pre["arm_flock"] and f == fd_2c_pre and op == fcntl.LOCK_UN:
            st_2c_pre["arm_flock"] = False
            st_2c_pre["arm_trace"] = True
            raise ki_2c_1
        return real_flock(f, op)

    def spy_close_2c_pre(f):
        if f == fd_2c_pre:
            st_2c_pre["close_calls"] += 1
            st_2c_pre["closed"] = True
        return real_close(f)

    def trace_2c_pre(frame, event, arg):
        if (
            st_2c_pre["arm_trace"]
            and event == "line"
            and frame.f_code.co_name in ("_close_fd_once_closer", "_close_fd_once")
        ):
            st_2c_pre["arm_trace"] = False
            sys.settrace(prev_trace_2c)
            raise ki_2c_2
        return trace_2c_pre

    monkeypatch.setattr(fcntl, "flock", spy_flock_2c_pre)
    monkeypatch.setattr(os, "close", spy_close_2c_pre)
    sys.settrace(trace_2c_pre)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2c_pre:
            G._release_owner_lock(fd_2c_pre, owner_pid=real_getpid())
        assert exc_2c_pre.value is ki_2c_1
        assert st_2c_pre["close_calls"] == 1
        # OS-level EBADF AND exclusive flock re-acquisition BEFORE any fixture cleanup:
        _assert_fd_closed(fd_2c_pre)
        fd_2c_reacq = G._acquire_owner_lock(p_2c_pre, "test store")
        G._release_owner_lock(fd_2c_reacq, owner_pid=real_getpid())
    finally:
        sys.settrace(prev_trace_2c)
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)
        if not st_2c_pre["closed"]:
            st_2c_pre["closed"] = True
            real_close(fd_2c_pre)

    # Also test `VersionStore.close()` & `FenceStore.close()` interrupted immediately after
    # `self._owner_fd = None` (ownership discarded, before `_release_owner_lock` runs):
    for label, base_cls, store_p in (
        ("vs", G.VersionStore, vp),
        ("fs", G.FenceStore, fp),
    ):
        ki_clr = _FrozenKeyboardInterrupt(f"{label}-close-after-owner-fd-cleared")
        clr_st = {"arm": False, "fd": None, "close_calls": 0, "closed": False}

        class _InterruptAfterOwnerFdCleared(base_cls):
            def __setattr__(self, name, value):
                super().__setattr__(name, value)
                if name == "_owner_fd" and value is None and clr_st["arm"]:
                    clr_st["arm"] = False
                    raise ki_clr

        def spy_close_clr(f, _st=clr_st, _rc=real_close):
            if f == _st["fd"]:
                _st["close_calls"] += 1
                _st["closed"] = True
            return _rc(f)

        s_clr = _InterruptAfterOwnerFdCleared(store_p)
        clr_st["fd"] = s_clr._owner_fd
        assert isinstance(clr_st["fd"], int), label
        monkeypatch.setattr(os, "close", spy_close_clr)
        try:
            clr_st["arm"] = True
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_clr:
                s_clr.close()
            assert exc_clr.value is ki_clr, label
            assert s_clr._owner_fd is None and s_clr._owner_releasing is False, label
            assert clr_st["close_calls"] == 1 and clr_st["closed"] is True, label
            # OS-level EBADF AND fresh handle re-open BEFORE any fixture cleanup:
            _assert_fd_closed(clr_st["fd"])
            fresh_clr = base_cls(store_p)
            try:
                assert isinstance(fresh_clr._owner_fd, int), label
            finally:
                fresh_clr.close()
        finally:
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(clr_st["fd"], int) and not clr_st["closed"]:
                clr_st["closed"] = True
                real_close(clr_st["fd"])
            s_clr._owner_releasing = False

    # 2D-i: VersionStore._ensure_owner_lock & FenceStore._ensure_owner_lock interrupted in os.getpid()
    # AFTER _acquire_owner_lock returns fd and BEFORE _owner_fd publication -> rollback closes fd
    # once (EBADF) so fresh handle opens immediately (core-r1ba leaks fd and blocks subsequent opens).
    for label, store_cls, store_p in (
        ("vs", G.VersionStore, vp),
        ("fs", G.FenceStore, fp),
    ):
        own_lock_str = os.fspath(G._owner_lock_path(store_p))
        ki_pid = _FrozenKeyboardInterrupt(f"{label}-ensure-owner-getpid-ki")
        st_2d = {"fd": None, "armed": False, "closed": False}

        def spy_open_2d(p, flags, *a, _ol=own_lock_str, _st=st_2d, _ro=real_open, **kw):
            fd = _ro(p, flags, *a, **kw)
            if os.fspath(p) == _ol and _st["fd"] is None:
                _st["fd"] = fd
                _st["armed"] = True
            return fd

        def spy_getpid_2d(_st=st_2d, _err=ki_pid, _rg=real_getpid):
            if _st["armed"]:
                _st["armed"] = False
                raise _err
            return _rg()

        def spy_close_2d(f, _st=st_2d, _rc=real_close):
            if f == _st["fd"]:
                _st["closed"] = True
            return _rc(f)

        monkeypatch.setattr(os, "open", spy_open_2d)
        monkeypatch.setattr(os, "getpid", spy_getpid_2d)
        monkeypatch.setattr(os, "close", spy_close_2d)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_2d:
                store_cls(store_p)
            assert exc_2d.value is ki_pid, label
            assert isinstance(st_2d["fd"], int) and st_2d["closed"] is True, label
            _assert_fd_closed(st_2d["fd"])
        finally:
            monkeypatch.setattr(os, "open", real_open)
            monkeypatch.setattr(os, "getpid", real_getpid)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_2d["fd"], int) and not st_2d["closed"]:
                st_2d["closed"] = True
                real_close(st_2d["fd"])
        fresh_2d = store_cls(store_p)
        try:
            assert isinstance(fresh_2d._owner_fd, int), label
        finally:
            fresh_2d.close()

    # 2D-ii (r1bc Fix (b), MUST FAIL on r1bb): interrupt immediately after `self._owner_fd = fd`
    # is stored on a surviving lazy-acquisition handle (both VersionStore and FenceStore) ->
    # rollback clears `self._owner_fd = None` and `self._owner_pid = None` BEFORE releasing `fd`
    # once (`EBADF`); reusing that exact fd number via `/dev/null`, then re-acquiring on the
    # surviving handle and calling `close()` NEVER skips re-acquisition and NEVER closes `/dev/null`
    # (on r1bb, rollback leaves stale `_owner_fd = fd`, skipping re-acquisition and closing `/dev/null`
    # on `close()`!).
    real_acq_owner = G._acquire_owner_lock
    for label, base_cls, store_p in (
        ("vs", G.VersionStore, vp),
        ("fs", G.FenceStore, fp),
    ):
        ki_pub = _FrozenKeyboardInterrupt(f"{label}-interrupt-after-owner-fd-store")
        pub_st = {"arm": False, "fd": None}

        class _InterruptAfterOwnerFd(base_cls):
            def __setattr__(self, name, value):
                super().__setattr__(name, value)
                if name == "_owner_fd" and value is not None and pub_st["arm"]:
                    pub_st["arm"] = False
                    pub_st["fd"] = value
                    raise ki_pub

        def fail_once_acq(p, lbl):
            raise G._OwnerLockIOError("transient init owner-lock IO err")

        monkeypatch.setattr(G, "_acquire_owner_lock", fail_once_acq)
        try:
            lazy_store = _InterruptAfterOwnerFd(store_p)
        finally:
            monkeypatch.setattr(G, "_acquire_owner_lock", real_acq_owner)
        assert lazy_store._owner_fd is None and lazy_store._probe_error is not None, label

        reused_2d = None
        try:
            pub_st["arm"] = True
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_pub:
                lazy_store._ensure_owner_lock()
            assert exc_pub.value is ki_pub, label
            rolled_fd = pub_st["fd"]
            assert isinstance(rolled_fd, int), label
            # Core Fix (b) assertions (FAIL on r1bb where _owner_fd stays equal to rolled_fd):
            assert lazy_store._owner_fd is None, label
            assert lazy_store._owner_pid is None, label
            _assert_fd_closed(rolled_fd)

            # Reuse exact fd integer with `/dev/null`; surviving handle must re-acquire a fresh
            # owner fd (NOT skip because of a stale slot) and close() must NOT close `/dev/null`.
            reused_2d = _reuse_fd_with_devnull(rolled_fd, real_open, real_close)
            lazy_store._ensure_owner_lock()
            assert isinstance(lazy_store._owner_fd, int) and lazy_store._owner_fd != reused_2d, label
            _assert_unrelated_devnull_alive(reused_2d)
            lazy_store.close()
            assert lazy_store._owner_fd is None, label
            _assert_unrelated_devnull_alive(reused_2d)
        finally:
            _close_if_supported(lazy_store)
            if reused_2d is not None:
                rfd = reused_2d
                reused_2d = None
                try:
                    os.fstat(rfd)
                except OSError:
                    pass
                else:
                    real_close(rfd)

    # 2E-i (r1bc Fix (a), MUST FAIL on r1bb): _StoreFileLock.__exit__ double-interrupt (LOCK_UN
    # raises ki_u AND post-kernel-close interrupt raises ki_c after `/dev/null` reuses fd):
    # `os.close(fd)` runs ONCE (`close_calls == 1`), unrelated `/dev/null` stays alive, `fd` is
    # discarded from `_LIVE_TRANSIENT_LOCK_FDS`, and `ki_u` is preserved.
    p_2e = w / "store_lock_double_ki.json"
    lock_2e_str = os.fspath(w / ".store_lock_double_ki.json.lock")
    ki_2e_u = _FrozenKeyboardInterrupt("store-lock-unlock-ki")
    ki_2e_c = _FrozenSlotsKeyboardInterrupt("store-lock-close-ki")
    st_2e = {
        "fd": None,
        "active": False,
        "close_calls": 0,
        "fd_closed_once": False,
        "reused_fd": None,
        "reused_fd_closed_by_retry": False,
    }

    def spy_open_2e(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        if os.fspath(p) == lock_2e_str and st_2e["fd"] is None:
            st_2e["fd"] = fd
            st_2e["active"] = True
        return fd

    def spy_flock_2e(f, op):
        if f == st_2e["fd"] and op == fcntl.LOCK_UN:
            raise ki_2e_u
        return real_flock(f, op)

    def spy_close_2e(f):
        if st_2e["active"] and f == st_2e["fd"]:
            st_2e["close_calls"] += 1
            if st_2e["close_calls"] == 1:
                real_close(f)
                st_2e["fd_closed_once"] = True
                st_2e["reused_fd"] = _reuse_fd_with_devnull(f, real_open, real_close)
                raise ki_2e_c
            st_2e["reused_fd_closed_by_retry"] = True
            st_2e["active"] = False
        return real_close(f)

    monkeypatch.setattr(os, "open", spy_open_2e)
    monkeypatch.setattr(fcntl, "flock", spy_flock_2e)
    monkeypatch.setattr(os, "close", spy_close_2e)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2e:
            with G._store_file_lock(p_2e):
                pass
        assert exc_2e.value is ki_2e_u
        assert isinstance(st_2e["fd"], int) and st_2e["close_calls"] == 1
        assert st_2e["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS
        assert st_2e["reused_fd"] == st_2e["fd"] and not st_2e["reused_fd_closed_by_retry"]
        _assert_unrelated_devnull_alive(st_2e["reused_fd"])
    finally:
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)
        if st_2e["reused_fd"] is not None and not st_2e["reused_fd_closed_by_retry"]:
            rfd = st_2e["reused_fd"]
            st_2e["reused_fd"] = None
            real_close(rfd)
        elif isinstance(st_2e["fd"], int) and not st_2e["fd_closed_once"]:
            st_2e["fd_closed_once"] = True
            real_close(st_2e["fd"])
    _assert_fd_closed(st_2e["fd"])
    with G._store_file_lock(p_2e, timeout=0.05):
        pass

    # 2E-ii (r1bd M4, MUST FAIL on r1bc): `_StoreFileLock.__exit__` pre-kernel-close interrupt
    # (1) after `LOCK_UN` raises `ki_2e_u` AND `_LIVE_TRANSIENT_LOCK_FDS.discard(fd)` discards `fd`
    # and raises `ki_2e_c` BEFORE `os.close(fd)` is attempted, and (2) right after `self._fd = None`
    # during `__exit__` disarm -> unwind backstop closes `fd` ONCE (`close_calls == 1`), releasing
    # BOTH `fd` (`EBADF`) AND the exclusive transient `flock` BEFORE any fixture cleanup!
    p_2e_pre = w / "store_lock_pre_close_ki.json"
    lock_2e_pre_str = os.fspath(w / ".store_lock_pre_close_ki.json.lock")
    st_2e_pre = {"fd": None, "close_calls": 0, "closed": False, "arm_flock": True, "arm_discard": False}

    class _InterruptAfterDiscardSet(set):
        def discard(self, item):
            super().discard(item)
            if item == st_2e_pre["fd"] and st_2e_pre["arm_discard"]:
                st_2e_pre["arm_discard"] = False
                raise ki_2e_c

    def spy_open_2e_pre(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        if os.fspath(p) == lock_2e_pre_str and st_2e_pre["fd"] is None:
            st_2e_pre["fd"] = fd
        return fd

    def spy_flock_2e_pre(f, op):
        if st_2e_pre["arm_flock"] and f == st_2e_pre["fd"] and op == fcntl.LOCK_UN:
            st_2e_pre["arm_flock"] = False
            st_2e_pre["arm_discard"] = True
            raise ki_2e_u
        return real_flock(f, op)

    def spy_close_2e_pre(f):
        if f == st_2e_pre["fd"]:
            st_2e_pre["close_calls"] += 1
            st_2e_pre["closed"] = True
        return real_close(f)

    orig_live_2e = G._LIVE_TRANSIENT_LOCK_FDS
    lock_2e_pre = G._store_file_lock(p_2e_pre)
    monkeypatch.setattr(G, "_LIVE_TRANSIENT_LOCK_FDS", _InterruptAfterDiscardSet(orig_live_2e))
    monkeypatch.setattr(os, "open", spy_open_2e_pre)
    monkeypatch.setattr(fcntl, "flock", spy_flock_2e_pre)
    monkeypatch.setattr(os, "close", spy_close_2e_pre)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_2e_pre:
            with lock_2e_pre:
                pass
        assert exc_2e_pre.value is ki_2e_u
        assert isinstance(st_2e_pre["fd"], int) and st_2e_pre["close_calls"] == 1
        assert lock_2e_pre._fd is None
        assert st_2e_pre["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS
        # OS-level EBADF AND exclusive flock re-acquisition BEFORE any fixture cleanup:
        _assert_fd_closed(st_2e_pre["fd"])
        with G._store_file_lock(p_2e_pre, timeout=0.05):
            pass
    finally:
        monkeypatch.setattr(G, "_LIVE_TRANSIENT_LOCK_FDS", orig_live_2e)
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(fcntl, "flock", real_flock)
        monkeypatch.setattr(os, "close", real_close)
        if isinstance(st_2e_pre["fd"], int) and not st_2e_pre["closed"]:
            st_2e_pre["closed"] = True
            real_close(st_2e_pre["fd"])

    # Subcase (2): `_StoreFileLock.__exit__` interrupted immediately after `self._fd = None`:
    p_2e_disarm = w / "store_lock_exit_disarm_ki.json"
    st_2e_dis = {"arm": False, "fd": None, "close_calls": 0, "closed": False}

    class _InterruptAfterLockFdCleared(G._StoreFileLock):
        def __setattr__(self, name, value):
            super().__setattr__(name, value)
            if name == "_fd" and value is None and st_2e_dis["arm"]:
                st_2e_dis["arm"] = False
                raise ki_2e_c

    def spy_close_2e_dis(f):
        if f == st_2e_dis["fd"]:
            st_2e_dis["close_calls"] += 1
            st_2e_dis["closed"] = True
        return real_close(f)

    lock_2e_dis = _InterruptAfterLockFdCleared(p_2e_disarm)
    monkeypatch.setattr(os, "close", spy_close_2e_dis)
    try:
        with pytest.raises(_FrozenSlotsKeyboardInterrupt) as exc_2e_dis:
            with lock_2e_dis:
                st_2e_dis["fd"] = lock_2e_dis._fd
                assert isinstance(st_2e_dis["fd"], int)
                st_2e_dis["arm"] = True
        assert exc_2e_dis.value is ki_2e_c
        assert lock_2e_dis._fd is None and lock_2e_dis._locked is False
        assert st_2e_dis["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS
        assert st_2e_dis["close_calls"] == 1 and st_2e_dis["closed"] is True
        # OS-level EBADF AND exclusive flock re-acquisition BEFORE any fixture cleanup:
        _assert_fd_closed(st_2e_dis["fd"])
        with G._store_file_lock(p_2e_disarm, timeout=0.05):
            pass
    finally:
        monkeypatch.setattr(os, "close", real_close)
        if isinstance(st_2e_dis["fd"], int) and not st_2e_dis["closed"]:
            st_2e_dis["closed"] = True
            real_close(st_2e_dis["fd"])
        G._LIVE_TRANSIENT_LOCK_FDS.discard(st_2e_dis["fd"])

    # 2F (r1bc Fix (c), MUST FAIL on r1bb): `_StoreFileLock.__enter__` NEVER leaks the newly
    # opened fd when `os.getpid()` or `_LIVE_TRANSIENT_LOCK_FDS.add` fails (ordinary Exception,
    # frozen Exception + close EIO preserving `__cause__`, or BaseException KI/SE). On r1bb,
    # `os.getpid()` precedes registration with no cleanup handler so every case leaks `fd` open!
    for tag, pid_err, close_eio in (
        ("oe", RuntimeError("transient-getpid-oe"), None),
        ("fe_close_eio", _FrozenPrimaryError("transient-getpid-fe"), OSError(errno.EIO, "transient open close EIO")),
        ("ki", _FrozenKeyboardInterrupt("transient-getpid-ki"), None),
        ("se", _FrozenSlotsSystemExit("transient-getpid-se"), None),
    ):
        p_2f = w / f"store_lock_prereg_{tag}.json"
        lock_2f_str = os.fspath(w / f".store_lock_prereg_{tag}.json.lock")
        st_2f = {"fd": None, "armed": False, "close_calls": 0, "closed": False}

        def spy_open_2f(p, flags, *a, _lf=lock_2f_str, _st=st_2f, _ro=real_open, **kw):
            fd = _ro(p, flags, *a, **kw)
            if os.fspath(p) == _lf and _st["fd"] is None:
                _st["fd"] = fd
                _st["armed"] = True
            return fd

        def spy_getpid_2f(_st=st_2f, _err=pid_err, _rg=real_getpid):
            if _st["armed"]:
                _st["armed"] = False
                raise _err
            return _rg()

        def spy_close_2f(f, _st=st_2f, _ce=close_eio, _rc=real_close):
            if f == _st["fd"]:
                _st["close_calls"] += 1
                _st["closed"] = True
                _rc(f)
                if _ce is not None:
                    raise _ce
                return None
            return _rc(f)

        monkeypatch.setattr(os, "open", spy_open_2f)
        monkeypatch.setattr(os, "getpid", spy_getpid_2f)
        monkeypatch.setattr(os, "close", spy_close_2f)
        try:
            if isinstance(pid_err, Exception):
                with pytest.raises(G.GateRefused) as exc_2f:
                    with G._store_file_lock(p_2f):
                        pass
                assert "durable gate store lock failed" in str(exc_2f.value), tag
                assert exc_2f.value.__suppress_context__ is True, tag
                if close_eio is not None:
                    assert exc_2f.value.__cause__ is close_eio, tag
            else:
                with pytest.raises(type(pid_err)) as exc_2f:
                    with G._store_file_lock(p_2f):
                        pass
                assert exc_2f.value is pid_err, tag
            assert isinstance(st_2f["fd"], int), tag
            assert st_2f["close_calls"] == 1 and st_2f["closed"] is True, tag
            assert st_2f["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS, tag
            _assert_fd_closed(st_2f["fd"])
        finally:
            monkeypatch.setattr(os, "open", real_open)
            monkeypatch.setattr(os, "getpid", real_getpid)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_2f["fd"], int) and not st_2f["closed"]:
                st_2f["closed"] = True
                real_close(st_2f["fd"])

    # Also test `_LIVE_TRANSIENT_LOCK_FDS.add` failing (OE & KI) right after `os.open`:
    for tag, add_err in (
        ("add_oe", RuntimeError("transient-reg-add-oe")),
        ("add_ki", _FrozenKeyboardInterrupt("transient-reg-add-ki")),
    ):
        p_2f_reg = w / f"store_lock_{tag}.json"
        lock_2f_reg_str = os.fspath(w / f".store_lock_{tag}.json.lock")
        st_reg = {"fd": None, "close_calls": 0, "closed": False}

        class _FailAddSet(set):
            def add(self, item, _err=add_err):
                raise _err

        def spy_open_reg(p, flags, *a, _lf=lock_2f_reg_str, _st=st_reg, _ro=real_open, **kw):
            fd = _ro(p, flags, *a, **kw)
            if os.fspath(p) == _lf and _st["fd"] is None:
                _st["fd"] = fd
            return fd

        def spy_close_reg(f, _st=st_reg, _rc=real_close):
            if f == _st["fd"]:
                _st["close_calls"] += 1
                _st["closed"] = True
            return _rc(f)

        orig_live_set = G._LIVE_TRANSIENT_LOCK_FDS
        monkeypatch.setattr(G, "_LIVE_TRANSIENT_LOCK_FDS", _FailAddSet(orig_live_set))
        monkeypatch.setattr(os, "open", spy_open_reg)
        monkeypatch.setattr(os, "close", spy_close_reg)
        try:
            if isinstance(add_err, Exception):
                with pytest.raises(G.GateRefused) as exc_reg:
                    with G._store_file_lock(p_2f_reg):
                        pass
                assert "durable gate store lock failed" in str(exc_reg.value), tag
            else:
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_reg:
                    with G._store_file_lock(p_2f_reg):
                        pass
                assert exc_reg.value is add_err, tag
            assert isinstance(st_reg["fd"], int), tag
            assert st_reg["close_calls"] == 1 and st_reg["closed"] is True, tag
            _assert_fd_closed(st_reg["fd"])
        finally:
            monkeypatch.setattr(G, "_LIVE_TRANSIENT_LOCK_FDS", orig_live_set)
            monkeypatch.setattr(os, "open", real_open)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_reg["fd"], int) and not st_reg["closed"]:
                st_reg["closed"] = True
                real_close(st_reg["fd"])


def test_mustfail_r1bd_m1_m2_m3_fork_mutex_transient_pub_owner_acq_and_fixture(tmp_path, monkeypatch):
    """r1bd M1, M2, M3 & Low-1 (MUST FAIL on core-r1bc, PASS on core-r1bd):
    - M1 (fork mutex): interrupting immediately after `_FORK_LOCK.acquire` returns True in
      `_StoreFileLock.__enter__`, `_StoreFileLock._release_fd`, `VersionStore._ensure_owner_lock`,
      and `FenceStore._ensure_owner_lock` STILL releases `_FORK_LOCK` so sibling threads never
      deadlock (on r1bc, locals initialized between `acquire` and `try` leave `_FORK_LOCK` held
      forever); also verifies `_FORK_LOCK` release is independent of fallback fd close errors.
    - M2 (transient lock publication): ordinary, frozen, BaseException, and KeyboardInterrupt
      faults during `_StoreFileLock.__enter__` publication (`_locked` and `_fd`) disarm all fields,
      unlock the exclusive flock, unregister `fd` from `_LIVE_TRANSIENT_LOCK_FDS`, and close `fd`
      once (`EBADF` and flock re-acquisition asserted BEFORE any fixture cleanup; on r1bc,
      publication lies outside cleanup and leaves exclusive flock held + `fd` in live set).
    - M3 (owner acquisition rollback scope): interrupting immediately after `_acquire_owner_lock`
      returns `fd` (on the very next line before `owner_pid = os.getpid()`) in both
      `VersionStore._ensure_owner_lock` and `FenceStore._ensure_owner_lock` still runs rollback
      (`_owner_fd is None`, `_owner_pid is None`, `_owner_acquiring is False`, `_FORK_LOCK`
      released, `EBADF`, and fresh store handle opens immediately BEFORE any fixture cleanup; on
      r1bc, `owner_pid`/`acq_exc` init runs outside the rollback `try`, leaking `fd` and blocking
      fresh opens with `already owned`).
    - Low-1 (fd-reuse fixture): `_reuse_fd_with_devnull` fails setup with `AssertionError` if `fd`
      is already occupied rather than calling `dup2` over an unknown open descriptor."""
    w = _subdir(tmp_path, "r1bd_m1_m2_m3")
    vp = w / "m3.v"
    fp = w / "m3.f"
    G.VersionStore.init(vp).close()
    G.FenceStore.init(fp).close()
    real_open = os.open
    real_close = os.close
    real_getpid = os.getpid
    real_acq_owner = G._acquire_owner_lock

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

    # ---- M1: _FORK_LOCK acquired inside its try/finally guard across all bounded sites ----
    for site_tag in ("store_enter", "store_release", "vs_owner", "fs_owner"):
        ki_m1 = _FrozenKeyboardInterrupt(f"m1-post-fork-acquire-{site_tag}")
        real_rlock = threading.RLock()
        m1_st = {"arm": False, "holds": 0, "target_fn": ""}

        class _TrackingRLock:
            def acquire(self, *a, **kw):
                ok = real_rlock.acquire(*a, **kw)
                if ok:
                    m1_st["holds"] += 1
                    m1_st["arm"] = True
                return ok

            def release(self):
                m1_st["holds"] -= 1
                return real_rlock.release()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *a):
                self.release()
                return False

        prev_trace = sys.gettrace()

        def _trace_m1(frame, event, arg, _st=m1_st, _ki=ki_m1, _prev=prev_trace):
            if _st["arm"] and event == "line" and frame.f_code.co_name == _st["target_fn"]:
                _st["arm"] = False
                sys.settrace(_prev)
                raise _ki
            return _trace_m1

        monkeypatch.setattr(G, "_FORK_LOCK", _TrackingRLock())
        rel_fd = None
        try:
            if site_tag == "store_enter":
                m1_st["target_fn"] = "__enter__"
                sys.settrace(_trace_m1)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_m1:
                    with G._store_file_lock(w / "m1_enter.json"):
                        pass
                assert exc_m1.value is ki_m1, site_tag
            elif site_tag == "store_release":
                m1_st["target_fn"] = "_release_fd"
                p_rel = w / "m1_rel.json"
                rel_fd = real_open(os.fspath(w / ".m1_rel.json.lock"), os.O_CREAT | os.O_RDWR, 0o600)
                G._LIVE_TRANSIENT_LOCK_FDS.add(rel_fd)
                sys.settrace(_trace_m1)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_m1:
                    G._StoreFileLock._release_fd(rel_fd, w / ".m1_rel.json.lock", 0.5)
                assert exc_m1.value is ki_m1, site_tag
            elif site_tag == "vs_owner":
                m1_st["target_fn"] = "_ensure_owner_lock"
                sys.settrace(_trace_m1)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_m1:
                    G.VersionStore(vp)
                assert exc_m1.value is ki_m1, site_tag
            else:
                m1_st["target_fn"] = "_ensure_owner_lock"
                sys.settrace(_trace_m1)
                with pytest.raises(_FrozenKeyboardInterrupt) as exc_m1:
                    G.FenceStore(fp)
                assert exc_m1.value is ki_m1, site_tag

            # Assert BEFORE any fixture cleanup that `_FORK_LOCK` is NOT stranded AND (for
            # `store_release`) that `rel_fd` was actually disposed at the OS level!
            assert m1_st["holds"] == 0, site_tag
            assert _other_thread_can_acquire(real_rlock) is True, site_tag
            if site_tag == "store_release":
                assert rel_fd not in G._LIVE_TRANSIENT_LOCK_FDS, site_tag
                assert rel_fd not in G._DEFERRED_TRANSIENT_LOCK_FDS, site_tag
                _assert_fd_closed(rel_fd)
        finally:
            sys.settrace(prev_trace)
            while m1_st["holds"] > 0:
                m1_st["holds"] -= 1
                real_rlock.release()
            if rel_fd is not None:
                G._LIVE_TRANSIENT_LOCK_FDS.discard(rel_fd)
                G._DEFERRED_TRANSIENT_LOCK_FDS.discard(rel_fd)
                try:
                    os.fstat(rel_fd)
                except OSError:
                    pass
                else:
                    real_close(rel_fd)

    # M1-b (fixed in restart-R1 for R2 Low + R2 M3): reach the REAL `finally: if not open_completed`
    # fallback in `_StoreFileLock.__enter__` by interrupting inside `except Exception:` BEFORE
    # `os.close(fd)` is attempted (on untouched r1bd, `fd = None` ran prematurely before `_OneShotCloser`
    # so the real fallback was skipped and `fd` leaked open; on candidate, persistent `closer` + `fd`
    # reaches the real fallback, closes `fd` once even if fallback close raises `ki_fb_close`, and
    # still releases `_FORK_LOCK`).
    real_rlock_fb = threading.RLock()
    ki_fb_pre = _FrozenKeyboardInterrupt("m1-except-pre-close-ki")
    ki_fb_close = _FrozenKeyboardInterrupt("m1-fallback-close-ki")
    fb_st = {"fd": None, "armed_getpid": False, "armed_pre_close": False, "closed": False, "close_calls": 0}
    p_fb = w / "m1_fallback.json"
    lock_fb_str = os.fspath(w / ".m1_fallback.json.lock")
    prev_trace_fb = sys.gettrace()

    def spy_open_fb(p, flags, *a, **kw):
        fd = real_open(p, flags, *a, **kw)
        if os.fspath(p) == lock_fb_str and fb_st["fd"] is None:
            fb_st["fd"] = fd
            fb_st["armed_getpid"] = True
        return fd

    def spy_getpid_fb():
        if fb_st["armed_getpid"]:
            fb_st["armed_getpid"] = False
            raise RuntimeError("m1-getpid-boom")
        return real_getpid()

    real_fmt_fb = G._format_safe_io_error

    def spy_fmt_fb(exc, name, *a, **kw):
        res = real_fmt_fb(exc, name, *a, **kw)
        if name == ".m1_fallback.json.lock":
            fb_st["armed_pre_close"] = True
        return res

    def trace_fb(frame, event, arg):
        if fb_st["armed_pre_close"] and event == "line" and frame.f_code.co_name == "__enter__":
            # Fire inside `except Exception:` right after `fd = None` on r1bd / before inner
            # `_LIVE_TRANSIENT_LOCK_FDS.discard` on candidate, forcing unwind into the REAL
            # `finally: if not open_completed ...` fallback!
            if "err" in frame.f_locals and frame.f_locals.get("fd") is None:
                fb_st["armed_pre_close"] = False
                sys.settrace(prev_trace_fb)
                raise ki_fb_pre
            if "err" in frame.f_locals and "eff_closer" in frame.f_locals:
                fb_st["armed_pre_close"] = False
                sys.settrace(prev_trace_fb)
                raise ki_fb_pre
        return trace_fb

    def spy_close_fb(f):
        if f == fb_st["fd"]:
            fb_st["close_calls"] += 1
            fb_st["closed"] = True
            real_close(f)
            raise ki_fb_close
        return real_close(f)

    monkeypatch.setattr(G, "_FORK_LOCK", real_rlock_fb)
    monkeypatch.setattr(os, "open", spy_open_fb)
    monkeypatch.setattr(os, "getpid", spy_getpid_fb)
    monkeypatch.setattr(G, "_format_safe_io_error", spy_fmt_fb)
    monkeypatch.setattr(os, "close", spy_close_fb)
    sys.settrace(trace_fb)
    try:
        with pytest.raises(_FrozenKeyboardInterrupt) as exc_fb:
            with G._store_file_lock(p_fb):
                pass
        assert exc_fb.value is ki_fb_close
        assert fb_st["close_calls"] == 1
        assert _other_thread_can_acquire(real_rlock_fb) is True
        assert fb_st["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS
        _assert_fd_closed(fb_st["fd"])
    finally:
        sys.settrace(prev_trace_fb)
        monkeypatch.setattr(os, "open", real_open)
        monkeypatch.setattr(os, "getpid", real_getpid)
        monkeypatch.setattr(G, "_format_safe_io_error", real_fmt_fb)
        monkeypatch.setattr(os, "close", real_close)
        if isinstance(fb_st["fd"], int) and not fb_st["closed"]:
            real_close(fb_st["fd"])
        G._LIVE_TRANSIENT_LOCK_FDS.discard(fb_st["fd"])

    # ---- M2: `_StoreFileLock.__enter__` publication failure rolls back once (OE/FE/BE/INT) ----
    for pub_attr in ("_locked", "_fd"):
        for tag, pub_err in (
            ("oe", RuntimeError(f"m2-pub-{pub_attr}-oe")),
            ("fe", _FrozenPrimaryError(f"m2-pub-{pub_attr}-fe")),
            ("se", _FrozenSlotsSystemExit(f"m2-pub-{pub_attr}-se")),
            ("ki", _FrozenKeyboardInterrupt(f"m2-pub-{pub_attr}-ki")),
        ):
            p_m2 = w / f"m2_pub_{pub_attr}_{tag}.json"
            lock_m2_str = os.fspath(w / f".m2_pub_{pub_attr}_{tag}.json.lock")
            st_m2 = {"fd": None, "close_calls": 0, "closed": False, "arm": True}

            class _FailStoreLockPublish(G._StoreFileLock):
                def __setattr__(self, name, value, _attr=pub_attr, _st=st_m2, _err=pub_err):
                    super().__setattr__(name, value)
                    if (
                        name == _attr
                        and value not in (None, False)
                        and _st["arm"]
                    ):
                        _st["arm"] = False
                        raise _err

            def spy_open_m2(p, flags, *a, _lf=lock_m2_str, _st=st_m2, **kw):
                fd = real_open(p, flags, *a, **kw)
                if os.fspath(p) == _lf and _st["fd"] is None:
                    _st["fd"] = fd
                return fd

            def spy_close_m2(f, _st=st_m2):
                if f == _st["fd"]:
                    _st["close_calls"] += 1
                    _st["closed"] = True
                return real_close(f)

            lock_m2 = _FailStoreLockPublish(p_m2)
            monkeypatch.setattr(os, "open", spy_open_m2)
            monkeypatch.setattr(os, "close", spy_close_m2)
            try:
                with pytest.raises(type(pub_err)) as exc_m2:
                    with lock_m2:
                        pass
                assert exc_m2.value is pub_err, (pub_attr, tag)
                assert isinstance(st_m2["fd"], int), (pub_attr, tag)
                assert st_m2["close_calls"] == 1 and st_m2["closed"] is True, (pub_attr, tag)
                assert lock_m2._fd is None and lock_m2._locked is False, (pub_attr, tag)
                assert lock_m2._lock_path is None and lock_m2._lock_pid is None, (pub_attr, tag)
                assert st_m2["fd"] not in G._LIVE_TRANSIENT_LOCK_FDS, (pub_attr, tag)
                # OS-level EBADF AND exclusive flock re-acquisition BEFORE any fixture cleanup:
                _assert_fd_closed(st_m2["fd"])
                with G._store_file_lock(p_m2, timeout=0.05):
                    pass
            finally:
                monkeypatch.setattr(os, "open", real_open)
                monkeypatch.setattr(os, "close", real_close)
                if isinstance(st_m2["fd"], int) and not st_m2["closed"]:
                    st_m2["closed"] = True
                    real_close(st_m2["fd"])
                G._LIVE_TRANSIENT_LOCK_FDS.discard(st_m2["fd"])

    # ---- M3: interrupt immediately after `_acquire_owner_lock` returns (before `getpid`) ----
    for label, store_cls, store_p in (
        ("vs", G.VersionStore, vp),
        ("fs", G.FenceStore, fp),
    ):
        ki_m3 = _FrozenKeyboardInterrupt(f"m3-post-acquire-owner-{label}")
        st_m3 = {"fd": None, "arm": False, "close_calls": 0, "closed": False}
        prev_trace_m3 = sys.gettrace()

        def spy_acq_m3(path, lbl, _st=st_m3):
            fd = real_acq_owner(path, lbl)
            _st["fd"] = fd
            _st["arm"] = True
            return fd

        def spy_close_m3(f, _st=st_m3):
            if f == _st["fd"]:
                _st["close_calls"] += 1
                _st["closed"] = True
            return real_close(f)

        def trace_m3(frame, event, arg, _st=st_m3, _ki=ki_m3, _prev=prev_trace_m3):
            if _st["arm"] and event == "line" and frame.f_code.co_name == "_ensure_owner_lock":
                _st["arm"] = False
                sys.settrace(_prev)
                raise _ki
            return trace_m3

        monkeypatch.setattr(G, "_acquire_owner_lock", spy_acq_m3)
        monkeypatch.setattr(os, "close", spy_close_m3)
        sys.settrace(trace_m3)
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_m3:
                store_cls(store_p)
            assert exc_m3.value is ki_m3, label
            assert isinstance(st_m3["fd"], int), label
            assert st_m3["close_calls"] == 1 and st_m3["closed"] is True, label
            # OS-level EBADF AND fresh handle re-open BEFORE any fixture cleanup:
            _assert_fd_closed(st_m3["fd"])
            assert _other_thread_can_acquire(G._FORK_LOCK) is True, label
            fresh_m3 = store_cls(store_p)
            try:
                assert isinstance(fresh_m3._owner_fd, int), label
                assert fresh_m3._owner_acquiring is False, label
            finally:
                fresh_m3.close()
        finally:
            sys.settrace(prev_trace_m3)
            monkeypatch.setattr(G, "_acquire_owner_lock", real_acq_owner)
            monkeypatch.setattr(os, "close", real_close)
            if isinstance(st_m3["fd"], int) and not st_m3["closed"]:
                st_m3["closed"] = True
                real_close(st_m3["fd"])

    # ---- Low-1: `_reuse_fd_with_devnull` fails setup rather than `dup2`-clobbering an open fd ----
    sentinel_path = w / "low1_occupied_sentinel.txt"
    occ_fd = real_open(os.fspath(sentinel_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        st_before = os.fstat(occ_fd)
        assert stat.S_ISREG(st_before.st_mode)
        with pytest.raises(AssertionError) as exc_low1:
            _reuse_fd_with_devnull(occ_fd, real_open, real_close)
        assert "F_DUPFD" in str(exc_low1.value)
        st_after = os.fstat(occ_fd)
        assert stat.S_ISREG(st_after.st_mode)
        assert (st_after.st_dev, st_after.st_ino) == (st_before.st_dev, st_before.st_ino)
    finally:
        real_close(occ_fd)


def test_mustfail_r1az_m2_interrupted_reload_invalidates_authority_fail_closed(tmp_path, monkeypatch):
    """r1az M2 (MUST FAIL on core-r1ay): an interrupted `_load_fence_store()` (or direct
    `_policy_op_guard(reload=True)`) raising frozen `KeyboardInterrupt` or frozen `SystemExit`
    atomically bumps policy epoch AND latches `_fence_error` BEFORE `_reload_inflight` drops to 0,
    so a pre-reload snapshot AND current-epoch `_policy_commit_guard` are REFUSED fail-closed
    until a clean reload succeeds, and `_persist_fence_snapshot_with_prune(pre_snap)` cannot use
    pre-reload spent proof authority."""
    w = _subdir(tmp_path, "m2_reload_auth")
    g, pub, head, vp, fp, vs, fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        # Admit a stop, clear it with a two-key open so route R1 has verified spent proof authority
        # in memory at pre_epoch, and take a real pre-reload persist snapshot.
        stop1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="az-m2-s1")
        h_s1 = G.record_hash(stop1)
        assert g.submit(stop1).applied is True
        open2 = rec(
            3,
            "open",
            scope(routes=("R1",), limit=75),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="az-m2-o2",
            cleared=(h_s1,),
        )
        pub.publish(open2)
        assert g.submit(open2).applied is True
        assert g._fence_error is None
        head.rv["R1"] = 3
        assert g.authorize("R1", "pay", amount=10).allow is True

        # Re-insert h_s1 into disk fence directly (simulating a disk stop that only valid verified
        # spent authority could strip) while keeping clean in-memory pre-reload snapshot.
        raw_disk = json.loads(fp.read_text(encoding="utf-8"))
        raw_disk["routes"]["R1"]["fence"][h_s1] = {
            "record": G._record_to_dict(stop1),
            "base_known": True,
        }
        G._atomic_write_json(fp, raw_disk)

        with g._stop_lock:
            pre_snap = g._snapshot_route_for_persist_under_stop_lock("R1", g._routes["R1"])
        pre_pins = pre_snap["pins"]
        pre_epoch = pre_snap["pin_epoch"]
        assert h_s1 in pre_snap["verified_spent"]
        assert g._has_live_policy_authority(pre_pins, pre_epoch) is True

        # 2A-i: Interrupt `_load_fence_store(bind=False)` with frozen KeyboardInterrupt.
        ki_rel = _FrozenKeyboardInterrupt("m2-reload-ki")
        real_verify = g._verify_fence_contents
        monkeypatch.setattr(g, "_verify_fence_contents", lambda *a, **kw: (_ for _ in ()).throw(ki_rel))
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_2a:
                g._load_fence_store(bind=False)
            assert exc_2a.value is ki_rel
        finally:
            monkeypatch.setattr(g, "_verify_fence_contents", real_verify)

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
        # Pre-reload snapshot MUST NOT strip h_s1 from disk fence after interrupted reload!
        g._persist_fence_snapshot_with_prune(pre_snap)
        after_disk = json.loads(fp.read_text(encoding="utf-8"))
        assert h_s1 in after_disk["routes"]["R1"]["fence"]
        # Authorize must also fail closed while _fence_error is latched (using in-scope act "pay").
        dec_2a = g.authorize("R1", "pay", amount=10)
        assert dec_2a.allow is False
        assert "the local fence store failed" in dec_2a.reason

        # Clean reload clears _fence_error and re-establishes authority at the new epoch, while the
        # pre-reload snapshot (pre_pins, pre_epoch) stays permanently refused.
        g._load_fence_store(bind=False)
        assert g._fence_error is None
        clean_pins, clean_epoch = g._pin_state
        assert clean_epoch > pre_epoch
        assert g._has_live_policy_authority(pre_pins, pre_epoch) is False
        with pytest.raises(G._PolicyAuthorityRevoked):
            with g._policy_commit_guard(pre_pins, pre_epoch):
                pass
        assert g._has_live_policy_authority(clean_pins, clean_epoch) is True
        with g._policy_commit_guard(clean_pins, clean_epoch):
            pass

        # 2A-ii: Interrupt `_load_fence_store(bind=False)` mid-readback with frozen slots SystemExit.
        se_rb = _FrozenSlotsSystemExit("m2-readback-se")
        real_rb = g._readback_ok
        monkeypatch.setattr(g, "_readback_ok", lambda *a, **kw: (_ for _ in ()).throw(se_rb))
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_2b:
                g._load_fence_store(bind=False)
            assert exc_2b.value is se_rb
        finally:
            monkeypatch.setattr(g, "_readback_ok", real_rb)

        assert g._reload_inflight == 0 and g._policy_inflight == 0
        assert g._pin_state[1] > clean_epoch
        assert g._fence_error is not None
        assert g._has_live_policy_authority(clean_pins, clean_epoch) is False
        with pytest.raises(G._PolicyAuthorityRevoked):
            with g._policy_commit_guard(clean_pins, clean_epoch):
                pass

        # 2B: Direct `_policy_op_guard(reload=True)` exit on frozen SystemExit (defense-in-depth).
        g._load_fence_store(bind=False)
        assert g._fence_error is None
        dir_pins, dir_epoch = g._pin_state
        se_direct = _FrozenSystemExit("m2-direct-reload-guard-se")
        with pytest.raises(_FrozenSystemExit) as exc_2c:
            with g._policy_op_guard(reload=True):
                raise se_direct
        assert exc_2c.value is se_direct
        assert g._reload_inflight == 0 and g._policy_inflight == 0
        assert g._pin_state[1] > dir_epoch
        assert g._fence_error is not None
        assert g._has_live_policy_authority(dir_pins, dir_epoch) is False
        with pytest.raises(G._PolicyAuthorityRevoked):
            with g._policy_commit_guard(dir_pins, dir_epoch):
                pass
    finally:
        _close_if_supported(g)
        _close_if_supported(vs)
        _close_if_supported(fs)


def test_mustfail_r1az_m3_post_commit_real_write_path_verifier_and_close(tmp_path, monkeypatch):
    """r1az / r1ba / r1bb M3 (MUST FAIL on core-r1ba and core-r1ay): post-commit real-write-path
    verification through `GateVerifier` entries (`submit` one-key & two-key, `retire_route` both
    post-disk-replace and true post-memory-installation via sibling unsaved stop flush) AND
    `GateVerifier.close` (zero mocking of write methods)."""
    w = _subdir(tmp_path, "m3_verifier_real")
    g, pub, head, vp, fp, vs, fs, _vd, _fd = _setup_open_r1_r2(w)
    try:
        # 3A: one-key submit — real stop lands in memory + real os.replace lands fp on disk ->
        # dir_fd fsync frozen KI + close EIO preserves exact KI (r1ay turns into GateRefused caught
        # by _persist_fence_snapshot_with_prune -> returns Outcome without raising KI!).
        stop1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="az-m3-s1")
        h_s1 = G.record_hash(stop1)
        ki_s1 = _FrozenKeyboardInterrupt("m3-submit-1k-ki")
        st_1, res_1 = _arm_post_replace_fsync_and_close_fault(
            monkeypatch, fp, ki_s1, OSError(errno.EIO, "submit1k close EIO")
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_1:
                g.submit(stop1)
            assert exc_1.value is ki_s1
            assert st_1["replaced"] is True and st_1["fsync_faulted"] is True and st_1["close_faulted"] is True
            assert h_s1 in g._routes["R1"].fence
            assert h_s1 in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["fence"]
            assert fs.durability_uncertain is True
            assert g._policy_inflight == 0
        finally:
            res_1()
        fs.ensure_durable()
        assert g.submit(stop1).applied is True

        # 3B: two-key submit — vs.raise_to lands v3 on disk + state.top lands in memory + real
        # save_route os.replace lands fp -> dir_fd fsync frozen slots SE + close EIO preserves SE.
        open2 = rec(
            3,
            "open",
            scope(routes=("R1",), limit=85),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="az-m3-o2",
            cleared=(h_s1,),
        )
        pub.publish(open2)
        se_o2 = _FrozenSlotsSystemExit("m3-submit-2k-se")
        st_2, res_2 = _arm_post_replace_fsync_and_close_fault(
            monkeypatch, fp, se_o2, OSError(errno.EIO, "submit2k close EIO")
        )
        try:
            with pytest.raises(_FrozenSlotsSystemExit) as exc_2:
                g.submit(open2)
            assert exc_2.value is se_o2
            assert st_2["replaced"] is True and st_2["fsync_faulted"] is True and st_2["close_faulted"] is True
            assert json.loads(vp.read_text(encoding="utf-8"))["versions"]["R1"] == 3
            assert g._routes["R1"].top is not None and g._routes["R1"].top.version == 3
            assert h_s1 in json.loads(fp.read_text(encoding="utf-8"))["routes"]["R1"]["spent"]
            assert fs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_2()
        fs.ensure_durable()
        assert g._routes["R1"].top == open2
        assert g.versions.highest("R1") == 3

        # 3C: retire_route — Phase 1 (post-disk-replace on vp, pre-vs._retired_floors /
        # pre-state.top installation): real save_retired_proof lands fp + real vs.retire_head_floor
        # lands vp -> vp dir_fd fsync frozen KI + close EIO preserves exact KI (r1ay turns into
        # GateRefused caught by retire_route and returns Outcome(False, ...)!).
        ret_r1 = rec(
            4,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="az-m3-ret1",
        )
        pub.publish(ret_r1)
        ki_ret = _FrozenKeyboardInterrupt("m3-retire-ki")
        st_3, res_3 = _arm_post_replace_fsync_and_close_fault(
            monkeypatch,
            vp,
            ki_ret,
            OSError(errno.EIO, "retire close EIO"),
            match_payload=lambda d: d.get("retired_floors", {}).get("R1") == 4,
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3:
                g.retire_route(ret_r1)
            assert exc_3.value is ki_ret
            assert st_3["replaced"] is True and st_3["fsync_faulted"] is True and st_3["close_faulted"] is True
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R1"]["record_id"] == "az-m3-ret1"
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R1"] == 4
            assert vs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3()
        vs.ensure_durable()
        assert g.retire_route(ret_r1).applied is True
        head.rv["R1"] = 4

        # 3C-iii (r1bb Fix 3, MUST FAIL on core-r1ba): true post-memory-installation check on
        # retire_route(ret_r1_v5) through the REAL write path! A real unsaved stop on sibling route
        # R2 triggers `_flush_unsaved_stops()` AFTER `vs.retire_head_floor`, `clear_retired_proof_prev`,
        # `_record_confirmed_retirement`, AND `g._routes["R1"].top = ret_r1_v5` ALL land, faulting
        # `_store_file_lock(fp).__exit__` on LOCK_UN + first os.close(fd).
        stop_r2_u = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="az-m3-r2-u")
        h_r2_u = G.record_hash(stop_r2_u)
        real_fdopen_u = os.fdopen
        u_hit = {"hit": False}

        def spy_fdopen_u(fd, *a, **kw):
            if not u_hit["hit"]:
                u_hit["hit"] = True
                raise OSError(errno.EIO, "transient r2 persist fail")
            return real_fdopen_u(fd, *a, **kw)

        monkeypatch.setattr(os, "fdopen", spy_fdopen_u)
        try:
            out_r2_u = g.submit(stop_r2_u)
            assert out_r2_u.applied is True and out_r2_u.persisted is False
            assert u_hit["hit"] is True and "R2" in g._unsaved_stop_routes
        finally:
            monkeypatch.setattr(os, "fdopen", real_fdopen_u)
        fs.ensure_durable()

        ret_r1_v5 = rec(
            5,
            "retire",
            scope(routes=("R1",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="az-m3-ret1-v5",
        )
        pub.publish(ret_r1_v5)
        ki_ret_pm = _FrozenKeyboardInterrupt("m3-retire-post-mem-ki")
        st_3pm, res_3pm = _arm_post_memory_store_lock_exit_fault(
            monkeypatch,
            fp,
            ki_ret_pm,
            match_payload=lambda d: h_r2_u in d.get("routes", {}).get("R2", {}).get("fence", {}),
        )
        try:
            with pytest.raises(_FrozenKeyboardInterrupt) as exc_3pm:
                g.retire_route(ret_r1_v5)
            assert exc_3pm.value is ki_ret_pm
            assert st_3pm["committed"] and st_3pm["unlock_faulted"] and st_3pm["close_interrupted"]
            assert st_3pm["close_calls"] == 1
            assert st_3pm["reused_fd"] == st_3pm["faulted_fd"] and not st_3pm["reused_fd_closed_by_retry"]
            _assert_unrelated_devnull_alive(st_3pm["reused_fd"])
            # Verify ALL in-memory installations happened BEFORE the fault:
            assert g._routes["R1"].top == ret_r1_v5
            assert g._routes["R1"].two_key is None
            assert g._retired_observed_floors["R1"] == 5
            assert vs._retired_floors["R1"] == 5 and vs._highest["R1"] == 5
            assert "R1" not in vs._head_floors
            assert fs._data["retired_proofs"]["R1"]["record_id"] == "az-m3-ret1-v5"
            assert "R1" not in fs._data["retired_proofs_prev"]
            assert h_r2_u in fs._data["routes"]["R2"]["fence"]
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R1"] == 5
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R1"]["record_id"] == "az-m3-ret1-v5"
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3pm()
        _assert_fd_closed(st_3pm["faulted_fd"])
        with G._store_file_lock(fp, timeout=0.05):
            pass
        head.rv["R1"] = 5

        # Clear stop_r2_u cleanly before testing 3C-ii retirement of R2 at v4.
        open_r2_v3 = rec(
            3,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="az-m3-o-r2-v3",
            cleared=(h_r2_u,),
        )
        pub.publish(open_r2_v3)
        assert g.submit(open_r2_v3).applied is True
        head.rv["R2"] = 3

        # 3C-ii: retire_route on R2 (post-disk-replace on vp, pre-state.top) with ordinary frozen
        # Exception + close EIO after retired_floors lands on vp -> retire_route preserves
        # `_FrozenPrimaryError` (NOT `OSError`) in Outcome reason and keeps proof & floor fail-closed.
        ret_r2 = rec(
            4,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="az-m3-ret2",
        )
        pub.publish(ret_r2)
        fe_ret2 = _FrozenPrimaryError("m3-retire-r2-fexc")
        st_3fe, res_3fe = _arm_post_replace_fsync_and_close_fault(
            monkeypatch,
            vp,
            fe_ret2,
            OSError(errno.EIO, "retire r2 close EIO"),
            match_payload=lambda d: d.get("retired_floors", {}).get("R2") == 4,
        )
        try:
            out_r2 = g.retire_route(ret_r2)
            assert out_r2.applied is False and out_r2.persisted is False
            assert "_FrozenPrimaryError" in out_r2.reason
            assert "OSError" not in out_r2.reason
            assert st_3fe["replaced"] and st_3fe["fsync_faulted"] and st_3fe["close_faulted"]
            assert json.loads(fp.read_text(encoding="utf-8"))["retired_proofs"]["R2"]["record_id"] == "az-m3-ret2"
            assert json.loads(vp.read_text(encoding="utf-8"))["retired_floors"]["R2"] == 4
            assert vs.durability_uncertain is True
            assert g._policy_inflight == 0 and not g._op_lock.locked()
        finally:
            res_3fe()
        vs.ensure_durable()
        assert g.retire_route(ret_r2).applied is True

        # 3D: GateVerifier.close() still closes fence_store even when versions.close() raises a
        # frozen error or frozen KI, preserving the first error and attaching any second
        # non-interrupt error best-effort.
        vs_c = G.VersionStore()
        fs_c = G.FenceStore()
        g_c = G.GateVerifier(
            pins=G.Pins(key_a=KEY_A, key_b=KEY_B),
            verify=verify,
            versions=vs_c,
            fence_store=fs_c,
            head=Head(),
            public_records=PublicRecords(),
            clock=lambda: NOW,
        )
        for p_err, f_err in (
            (_FrozenPrimaryError("vs-close-primary"), _FrozenSlotsError("fs-close-secondary")),
            (_FrozenKeyboardInterrupt("vs-close-ki"), RuntimeError("fs-close-after-ki")),
        ):
            closed_flags = {"fs": False}

            def fail_vs_close(_e=p_err):
                raise _e

            def fail_fs_close(_e=f_err, _cf=closed_flags):
                _cf["fs"] = True
                raise _e

            monkeypatch.setattr(vs_c, "close", fail_vs_close)
            monkeypatch.setattr(fs_c, "close", fail_fs_close)
            with pytest.raises(type(p_err)) as exc_close:
                g_c.close()
            assert exc_close.value is p_err
            assert closed_flags["fs"] is True
    finally:
        _close_if_supported(g)
        _close_if_supported(vs)
        _close_if_supported(fs)
