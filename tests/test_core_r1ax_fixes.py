"""Must-fail regression tests for core fix round r1ax (frozen guard __exit__ exceptions,
best-effort attachment, KeyboardInterrupt/SystemExit non-demotion, post-commit normalization).

Dedicated must-fail tests proving that:
1. When a caller-supplied `commit_guard`'s `__exit__` raises a FROZEN exception (e.g. a
   `@dataclass(frozen=True)` or `@dataclass(frozen=True, slots=True)` exception), the cleanup
   attachment helpers (`_detach_exc_cycle`, `_attach_commit_guard_exit_error`,
   `_commit_guard_exit_error`) NEVER raise, NEVER mutate the frozen exception, NEVER create an
   exception reference cycle, and NEVER replace the original failure across every guarded path
   (`save_route` file/in-memory, `save_retired_proof`, `compact_stop_journal` unlink/rewrite,
   and direct `_checked_commit_guard`, including frozen primary exceptions).
2. `KeyboardInterrupt` and `SystemExit` raised from a guard's `__exit__` are NEVER demoted to
   an attachment or wrapped in `GateRefused`.
3. Non-revocation `Exception` errors raised by a guard's `__exit__` AFTER a landed commit are
   normalized into plain `GateRefused` with the cleanup error preserved as `__cause__`.

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

from dataclasses import dataclass
import errno
from pathlib import Path
import threading

import pytest

from roa.common import gate_rv as G
from tests.test_core_r1_gate_rv import KEY_A, KEY_B, rec, scope
from tests.test_core_r1aj_fixes import _close_if_supported


def _subdir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass(frozen=True)
class _FrozenGuardExitError(Exception):
    detail: str


@dataclass(frozen=True, slots=True)
class _FrozenSlotsGuardExitError(Exception):
    detail: str


@dataclass(frozen=True)
class _FrozenPrimaryError(Exception):
    detail: str


@dataclass(frozen=True)
class _FrozenKeyboardInterrupt(KeyboardInterrupt):
    detail: str


class _RaisingMutexGuard:
    """Real mutual-exclusion context manager whose `__exit__` releases its lock and then raises
    `exit_error` (optionally wrapped in an outer mutable exception via `wrap_outer`)."""

    def __init__(
        self,
        lock: threading.Lock,
        exit_error: BaseException,
        *,
        chain_from_body: bool = False,
        wrap_outer: bool = False,
    ) -> None:
        self._lock = lock
        self._exit_error = exit_error
        self._chain_from_body = chain_from_body
        self._wrap_outer = wrap_outer
        self.enter_count = 0
        self.exit_count = 0
        self.saw_exc_types: list[type | None] = []

    def __enter__(self) -> "_RaisingMutexGuard":
        self._lock.acquire()
        self.enter_count += 1
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.exit_count += 1
        self.saw_exc_types.append(exc_type)
        self._lock.release()
        if self._wrap_outer:
            try:
                raise self._exit_error
            except BaseException as inner:
                raise RuntimeError("outer cleanup wrapper") from inner
        if self._chain_from_body and exc is not None:
            raise self._exit_error from exc
        raise self._exit_error


def test_mustfail_r1ax_frozen_guard_exit_save_route(tmp_path, monkeypatch):
    """r1ax (MUST FAIL on core-r1aw):
    1. Part A (file-backed `save_route`, pre-yield revocation, `stale_out=None`): `__exit__`
       raising `_FrozenGuardExitError` must NOT trigger `FrozenInstanceError` from
       `_detach_exc_cycle`; `.uncertain` must stay cleared on a clean store (no write attempted),
       `GateRefused('...policy_authority_invalidated...')` must be raised with `__cause__ is
       frozen_err`, and `.tmp` must be removed.
    2. Part B (file-backed `save_route`, pre-yield revocation, `stale_out=[]`): `__exit__`
       raising `_FrozenGuardExitError` must still append `True` to `stale_out`, return cleanly,
       and keep the clean store non-uncertain.
    3. Part C (file-backed `save_route`, `os.replace` EIO + frozen `__exit__`): must keep
       `OSError` primary (`durable gate store write failed (OSError)`) with `__cause__ is
       frozen_err`, keep `durability_uncertain=True` and `.uncertain`, and clean `.tmp`.
    4. Part D (in-memory `save_route`, pre-yield revocation, `stale_out=None` & `stale_out=[]`,
       using `slots=True` frozen exception): must never leak `TypeError`/`FrozenInstanceError`."""
    w = _subdir(tmp_path, "r1ax_save_route")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ax-sr-s1")
        h1 = G.record_hash(s1)
        clr1 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ax-sr-clr1",
            cleared=(h1,),
        )
        fs.save_route(
            "R1",
            {h1: G._Admitted(s1, h1, True)},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        disk_before = fp.read_bytes()
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False
        assert h1 in fs._data["routes"]["R1"]["fence"]

        # Part A: file-backed pre-yield revocation + frozen __exit__, stale_out=None.
        mu_rev = threading.Lock()
        exit_err_rev = _FrozenGuardExitError("frozen cleanup boom")
        guard_rev = _RaisingMutexGuard(mu_rev, exit_err_rev)
        with pytest.raises(G.GateRefused, match="policy_authority_invalidated") as exc_rev:
            fs.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                authority_check=lambda: not mu_rev.locked(),
                commit_guard=lambda: guard_rev,
            )
        assert exc_rev.value.__cause__ is exit_err_rev
        assert guard_rev.enter_count == 1 and guard_rev.exit_count == 1
        assert guard_rev.saw_exc_types == [G._PolicyAuthorityRevoked]
        assert mu_rev.acquire(blocking=False) is True
        mu_rev.release()
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False
        assert fp.read_bytes() == disk_before
        assert h1 in fs._data["routes"]["R1"]["fence"]
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []

        # Part B: file-backed pre-yield revocation + frozen __exit__, stale_out=[].
        mu_st = threading.Lock()
        exit_err_st = _FrozenGuardExitError("frozen cleanup boom (stale_out)")
        guard_st = _RaisingMutexGuard(mu_st, exit_err_st)
        stale_out: list[bool] = []
        fs.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent={h1},
            stale_out=stale_out,
            authority_check=lambda: not mu_st.locked(),
            commit_guard=lambda: guard_st,
        )
        assert stale_out == [True]
        assert guard_st.enter_count == 1 and guard_st.exit_count == 1
        assert guard_st.saw_exc_types == [G._PolicyAuthorityRevoked]
        assert mu_st.acquire(blocking=False) is True
        mu_st.release()
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False
        assert fp.read_bytes() == disk_before
        assert h1 in fs._data["routes"]["R1"]["fence"]
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []

        # Part C: file-backed os.replace OSError(EIO) + frozen __exit__.
        mu_io = threading.Lock()
        exit_err_io = _FrozenGuardExitError("frozen cleanup after EIO")
        guard_io = _RaisingMutexGuard(mu_io, exit_err_io)
        orig_replace = G.os.replace

        def fail_fp_replace(src, dst):
            if Path(dst) == fp:
                raise OSError(errno.EIO, "simulated fence replace EIO")
            return orig_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", fail_fp_replace)
            with pytest.raises(
                G.GateRefused, match=r"durable gate store write failed \(OSError\)"
            ) as exc_io:
                fs.save_route(
                    "R1",
                    {},
                    {h1},
                    {},
                    spent_proofs={h1: clr1},
                    verified_spent={h1},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard_io,
                )
        assert exc_io.value.__cause__ is exit_err_io
        assert guard_io.enter_count == 1 and guard_io.exit_count == 1
        assert guard_io.saw_exc_types == [OSError]
        assert mu_io.acquire(blocking=False) is True
        mu_io.release()
        assert fs.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp) is True
        assert fp.read_bytes() == disk_before
        assert h1 in fs._data["routes"]["R1"]["fence"]
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []

        # Part D: in-memory save_route pre-yield revocation + slots=True frozen __exit__.
        fs_mem = G.FenceStore()
        fs_mem.save_route(
            "R1",
            {h1: G._Admitted(s1, h1, True)},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        mu_m1 = threading.Lock()
        exit_err_m1 = _FrozenSlotsGuardExitError("in-memory frozen slots boom")
        guard_m1 = _RaisingMutexGuard(mu_m1, exit_err_m1)
        with pytest.raises(G.GateRefused, match="policy_authority_invalidated") as exc_m1:
            fs_mem.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                authority_check=lambda: not mu_m1.locked(),
                commit_guard=lambda: guard_m1,
            )
        assert exc_m1.value.__cause__ is exit_err_m1
        assert guard_m1.saw_exc_types == [G._PolicyAuthorityRevoked]
        assert mu_m1.acquire(blocking=False) is True
        mu_m1.release()
        assert h1 in fs_mem._data["routes"]["R1"]["fence"]

        mu_m2 = threading.Lock()
        exit_err_m2 = _FrozenSlotsGuardExitError("in-memory frozen slots boom (stale_out)")
        guard_m2 = _RaisingMutexGuard(mu_m2, exit_err_m2)
        stale_mem: list[bool] = []
        fs_mem.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent={h1},
            stale_out=stale_mem,
            authority_check=lambda: not mu_m2.locked(),
            commit_guard=lambda: guard_m2,
        )
        assert stale_mem == [True]
        assert guard_m2.saw_exc_types == [G._PolicyAuthorityRevoked]
        assert mu_m2.acquire(blocking=False) is True
        mu_m2.release()
        assert h1 in fs_mem._data["routes"]["R1"]["fence"]
    finally:
        _close_if_supported(fs)


def test_mustfail_r1ax_frozen_guard_exit_save_retired_proof(tmp_path, monkeypatch):
    """r1ax (MUST FAIL on core-r1aw):
    1. Part A (`save_retired_proof` pre-yield revocation + frozen `__exit__`): must keep
       `_PolicyAuthorityRevoked` primary -> clear `.uncertain` on a clean store, unlink `.tmp`,
       and raise `GateRefused('retire_route: active_stop_present: ...')` with `__cause__ is
       frozen_err`.
    2. Part B (`save_retired_proof` `os.replace` EIO + frozen `__exit__`): must keep `OSError`
       primary (`durable gate store write failed (OSError)`) with `__cause__ is frozen_err`,
       keep `durability_uncertain=True` and `.uncertain`, leave disk and `fs._data` unchanged,
       and remove `.tmp`."""
    w = _subdir(tmp_path, "r1ax_save_retired")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="ax-ret-s2")
        h2 = G.record_hash(s2)
        clr2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ax-ret-clr2",
            cleared=(h2,),
        )
        ret_r2 = rec(
            3,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="ax-ret-r2",
        )
        fs.save_route(
            "R2",
            {},
            {h2},
            {},
            spent_proofs={h2: clr2},
            verified_spent=set(),
        )
        fs.append_stop_journal(s2, base_known=True)
        disk_before = fp.read_bytes()
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False
        assert "R2" not in fs._data.get("retired_proofs", {})

        # Part A: pre-yield revocation + frozen __exit__.
        mu_rev = threading.Lock()
        exit_err_rev = _FrozenGuardExitError("retire frozen exit boom")
        guard_rev = _RaisingMutexGuard(mu_rev, exit_err_rev)
        with pytest.raises(G.GateRefused, match="retire_route: active_stop_present") as exc_rev:
            fs.save_retired_proof(
                ret_r2,
                verified_spent={h2},
                verified_spent_proofs={h2: clr2},
                authority_check=lambda: not mu_rev.locked(),
                commit_guard=lambda: guard_rev,
            )
        assert exc_rev.value.__cause__ is exit_err_rev
        assert guard_rev.enter_count == 1 and guard_rev.exit_count == 1
        assert guard_rev.saw_exc_types == [G._PolicyAuthorityRevoked]
        assert mu_rev.acquire(blocking=False) is True
        mu_rev.release()
        assert fs.durability_uncertain is False
        assert G._marker_uncertain_on_disk(fp) is False
        assert fp.read_bytes() == disk_before
        assert "R2" not in fs._data.get("retired_proofs", {})
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []

        # Part B: os.replace OSError(EIO) + frozen __exit__.
        mu_io = threading.Lock()
        exit_err_io = _FrozenGuardExitError("retire frozen exit after EIO")
        guard_io = _RaisingMutexGuard(mu_io, exit_err_io)
        orig_replace = G.os.replace

        def fail_fp_replace(src, dst):
            if Path(dst) == fp:
                raise OSError(errno.EIO, "simulated retire replace EIO")
            return orig_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", fail_fp_replace)
            with pytest.raises(
                G.GateRefused, match=r"durable gate store write failed \(OSError\)"
            ) as exc_io:
                fs.save_retired_proof(
                    ret_r2,
                    verified_spent={h2},
                    verified_spent_proofs={h2: clr2},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard_io,
                )
        assert exc_io.value.__cause__ is exit_err_io
        assert guard_io.enter_count == 1 and guard_io.exit_count == 1
        assert guard_io.saw_exc_types == [OSError]
        assert mu_io.acquire(blocking=False) is True
        mu_io.release()
        assert fs.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp) is True
        assert fp.read_bytes() == disk_before
        assert "R2" not in fs._data.get("retired_proofs", {})
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        _close_if_supported(fs)


def test_mustfail_r1ax_frozen_guard_exit_compact_stop_journal(tmp_path, monkeypatch):
    """r1ax (MUST FAIL on core-r1aw):
    1. Part A (empty-journal unlink, pre-yield revocation + frozen `__exit__`): must hit the
       revocation handler and return cleanly without raising, leaving `.stopjournal` intact.
    2. Part B (empty-journal `jpath.unlink` EIO + frozen `__exit__`): must keep `errno=EIO`
       (never `FrozenInstanceError`), chain `__cause__ is frozen_err`, and keep `.stopjournal`.
    3. Part C (non-empty rewrite, pre-yield revocation + frozen `__exit__`): must hit the
       revocation handler, unlink `.tmp`, and return cleanly with `.stopjournal` intact.
    4. Part D (non-empty rewrite `os.replace` EIO + frozen `__exit__`): must keep `errno=EIO`
       (never `FrozenInstanceError`), chain `__cause__ is frozen_err`, unlink `.tmp`, and keep
       `.stopjournal` intact."""
    w = _subdir(tmp_path, "r1ax_journal")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ax-j-s1")
        h1 = G.record_hash(s1)
        clr1 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="ax-j-clr1",
            cleared=(h1,),
        )
        s2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="ax-j-s2")

        fs.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        fs.append_stop_journal(s1, base_known=True)
        jpath = G._stop_journal_path(fp)
        assert jpath.exists()
        j_before_unlink = jpath.read_bytes()

        # Part A: empty-journal unlink pre-yield revocation + frozen __exit__.
        mu_u_rev = threading.Lock()
        guard_u_rev = _RaisingMutexGuard(mu_u_rev, _FrozenGuardExitError("journal unlink frozen boom"))
        fs.compact_stop_journal(
            verified_spent_by_route={"R1": {h1}},
            verified_spent_proofs_by_route={"R1": {h1: clr1}},
            authority_check=lambda: not mu_u_rev.locked(),
            commit_guard=lambda: guard_u_rev,
        )
        assert guard_u_rev.enter_count == 1 and guard_u_rev.exit_count == 1
        assert guard_u_rev.saw_exc_types == [G._PolicyAuthorityRevoked]
        assert mu_u_rev.acquire(blocking=False) is True
        mu_u_rev.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_unlink

        # Part B: empty-journal unlink OSError(EIO) + frozen __exit__.
        mu_u_io = threading.Lock()
        exit_err_u = _FrozenGuardExitError("journal unlink frozen after EIO")
        guard_u_io = _RaisingMutexGuard(mu_u_io, exit_err_u)
        orig_unlink = Path.unlink

        def fail_jpath_unlink(self_path, *args, **kwargs):
            if self_path == jpath:
                raise OSError(errno.EIO, "simulated journal unlink EIO")
            return orig_unlink(self_path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(Path, "unlink", fail_jpath_unlink)
            with pytest.raises(
                G.GateRefused, match="stop side journal compaction unlink failed"
            ) as exc_u:
                fs.compact_stop_journal(
                    verified_spent_by_route={"R1": {h1}},
                    verified_spent_proofs_by_route={"R1": {h1: clr1}},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard_u_io,
                )
        assert "errno=EIO" in str(exc_u.value)
        assert "FrozenInstanceError" not in str(exc_u.value)
        assert exc_u.value.__cause__ is exit_err_u
        assert guard_u_io.saw_exc_types == [OSError]
        assert mu_u_io.acquire(blocking=False) is True
        mu_u_io.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_unlink

        # Part C: non-empty rewrite pre-yield revocation + frozen __exit__.
        fs.append_stop_journal(s2, base_known=True)
        j_before_replace = jpath.read_bytes()
        assert len(j_before_replace) > len(j_before_unlink)

        mu_r_rev = threading.Lock()
        guard_r_rev = _RaisingMutexGuard(mu_r_rev, _FrozenGuardExitError("journal rewrite frozen boom"))
        fs.compact_stop_journal(
            verified_spent_by_route={"R1": {h1}},
            verified_spent_proofs_by_route={"R1": {h1: clr1}},
            authority_check=lambda: not mu_r_rev.locked(),
            commit_guard=lambda: guard_r_rev,
        )
        assert guard_r_rev.enter_count == 1 and guard_r_rev.exit_count == 1
        assert guard_r_rev.saw_exc_types == [G._PolicyAuthorityRevoked]
        assert mu_r_rev.acquire(blocking=False) is True
        mu_r_rev.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_replace
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []

        # Part D: non-empty rewrite os.replace OSError(EIO) + frozen __exit__.
        mu_r_io = threading.Lock()
        exit_err_r = _FrozenGuardExitError("journal rewrite frozen after EIO")
        guard_r_io = _RaisingMutexGuard(mu_r_io, exit_err_r)
        orig_replace = G.os.replace

        def fail_jpath_replace(src, dst):
            if Path(dst) == jpath:
                raise OSError(errno.EIO, "simulated journal replace EIO")
            return orig_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(G.os, "replace", fail_jpath_replace)
            with pytest.raises(
                G.GateRefused, match="stop side journal compaction write failed"
            ) as exc_r:
                fs.compact_stop_journal(
                    verified_spent_by_route={"R1": {h1}},
                    verified_spent_proofs_by_route={"R1": {h1: clr1}},
                    authority_check=lambda: True,
                    commit_guard=lambda: guard_r_io,
                )
        assert "errno=EIO" in str(exc_r.value)
        assert "FrozenInstanceError" not in str(exc_r.value)
        assert exc_r.value.__cause__ is exit_err_r
        assert guard_r_io.saw_exc_types == [OSError]
        assert mu_r_io.acquire(blocking=False) is True
        mu_r_io.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_replace
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        _close_if_supported(fs)


def test_mustfail_r1ax_helper_invariants_interrupts_and_post_commit(tmp_path):
    """r1ax (MUST FAIL on core-r1aw):
    1. Best-effort frozen-exception attachment:
       - Frozen exit error (`@dataclass(frozen=True)` and `slots=True`): primary stays primary,
         no reference cycle (`primary.__cause__ is None` while `exit_err.__context__ is primary`),
         cleanup error recorded via `__notes__` and `_commit_guard_exit_error(primary)`.
       - Mutable outer wrapper chained from frozen inner error whose `__context__` is primary:
         `_detach_exc_cycle` detects the undetachable nested back-link, avoids cycle, records via
         `__notes__` and `_commit_guard_exit_error`.
       - Frozen primary + frozen exit error: attachment silently degrades without raising and
         re-raises the frozen primary intact.
    2. `KeyboardInterrupt` / `SystemExit` from guard `__exit__` is NOT demoted (both on body
       failure and after a landed commit); a primary `KeyboardInterrupt` is preserved when
       `__exit__` raises a frozen `Exception`.
    3. Non-revocation exit error after a landed commit is normalized to plain `GateRefused`
       with `__cause__` preserved across direct `_checked_commit_guard`, in-memory `save_route`,
       file-backed `save_route`, and `compact_stop_journal` unlink."""
    # 1a. Frozen exit error on mutable primary: no cycle, note + private wrapper field set.
    mu1 = threading.Lock()
    body1 = OSError(errno.EIO, "body1")
    exit1 = _FrozenGuardExitError("frozen-exit1")
    guard1 = _RaisingMutexGuard(mu1, exit1)
    with pytest.raises(OSError) as exc1:
        with G._checked_commit_guard(lambda: guard1):
            raise body1
    assert exc1.value is body1
    assert exc1.value.__cause__ is None
    assert exit1.__context__ is body1
    assert G._commit_guard_exit_error(exc1.value) is exit1
    assert any("_FrozenGuardExitError" in n for n in getattr(exc1.value, "__notes__", ()))

    # 1b. Mutable outer error wrapping a frozen inner error whose __context__ is primary: no cycle.
    mu1b = threading.Lock()
    body1b = OSError(errno.EIO, "body1b")
    inner1b = _FrozenSlotsGuardExitError("frozen-inner1b")
    guard1b = _RaisingMutexGuard(mu1b, inner1b, wrap_outer=True)
    with pytest.raises(OSError) as exc1b:
        with G._checked_commit_guard(lambda: guard1b):
            raise body1b
    assert exc1b.value is body1b
    assert exc1b.value.__cause__ is None
    attached1b = G._commit_guard_exit_error(exc1b.value)
    assert isinstance(attached1b, RuntimeError)
    assert attached1b.__cause__ is inner1b
    assert any("RuntimeError" in n for n in getattr(exc1b.value, "__notes__", ()))

    # 1c. Frozen primary + frozen exit error: never raises from attachment, primary preserved.
    mu1c = threading.Lock()
    body1c = _FrozenPrimaryError("frozen-primary1c")
    exit1c = _FrozenGuardExitError("frozen-exit1c")
    guard1c = _RaisingMutexGuard(mu1c, exit1c)
    with pytest.raises(_FrozenPrimaryError) as exc1c:
        with G._checked_commit_guard(lambda: guard1c):
            raise body1c
    assert exc1c.value is body1c

    # 2a. KeyboardInterrupt from guard __exit__ on body failure must NOT be demoted.
    mu2a = threading.Lock()
    ki_exit = KeyboardInterrupt("ctrl-c during guard exit")
    guard2a = _RaisingMutexGuard(mu2a, ki_exit)
    with pytest.raises(KeyboardInterrupt) as exc2a:
        with G._checked_commit_guard(lambda: guard2a):
            raise OSError(errno.EIO, "body2a")
    assert exc2a.value is ki_exit

    # 2b. SystemExit from guard __exit__ on pre-yield revocation must NOT be demoted.
    mu2b = threading.Lock()
    se_exit = SystemExit(2)
    guard2b = _RaisingMutexGuard(mu2b, se_exit)
    with pytest.raises(SystemExit) as exc2b:
        with G._checked_commit_guard(lambda: guard2b, authority_check=lambda: False):
            pass
    assert exc2b.value is se_exit

    # 2c. Frozen KeyboardInterrupt from guard __exit__ after landed commit must NOT be wrapped
    # or replaced with FrozenInstanceError by enclosing _store_file_lock (fails on r1aw and r1ax).
    mu2c = threading.Lock()
    ki_post = _FrozenKeyboardInterrupt("ctrl-c post-commit frozen")
    guard2c = _RaisingMutexGuard(mu2c, ki_post)
    with pytest.raises(_FrozenKeyboardInterrupt) as exc2c:
        with G._store_file_lock(None):
            with G._checked_commit_guard(lambda: guard2c):
                pass
    assert exc2c.value is ki_post

    # 2d. Primary KeyboardInterrupt preserved when __exit__ raises a frozen Exception.
    mu2d = threading.Lock()
    ki_body = KeyboardInterrupt("ctrl-c in body")
    guard2d = _RaisingMutexGuard(mu2d, _FrozenGuardExitError("cleanup after ki"))
    with pytest.raises(KeyboardInterrupt) as exc2d:
        with G._checked_commit_guard(lambda: guard2d):
            raise ki_body
    assert exc2d.value is ki_body

    # 3a. Direct _checked_commit_guard: non-revocation frozen error post-commit -> plain GateRefused.
    mu3a = threading.Lock()
    post_frozen = _FrozenGuardExitError("post-commit frozen boom")
    guard3a = _RaisingMutexGuard(mu3a, post_frozen)
    with pytest.raises(
        G.GateRefused, match=r"commit guard exit failed after commit \(_FrozenGuardExitError\)"
    ) as exc3a:
        with G._checked_commit_guard(lambda: guard3a):
            pass
    assert not isinstance(exc3a.value, G._PolicyAuthorityRevoked)
    assert exc3a.value.__cause__ is post_frozen
    assert G._commit_guard_exit_error(exc3a.value) is post_frozen

    # 3b. In-memory save_route: non-revocation frozen error post-commit -> plain GateRefused (no raw leak).
    s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="ax-pc-s1")
    h1 = G.record_hash(s1)
    clr1 = rec(
        2,
        "open",
        scope(routes=("R1",), limit=80),
        keys=(KEY_A, KEY_B),
        route="R1",
        rid="ax-pc-clr1",
        cleared=(h1,),
    )
    fs_mem = G.FenceStore()
    fs_mem.save_route(
        "R1",
        {h1: G._Admitted(s1, h1, True)},
        {h1},
        {},
        spent_proofs={h1: clr1},
        verified_spent=set(),
    )
    mu3b = threading.Lock()
    post_mem_err = _FrozenGuardExitError("post-commit in-mem boom")
    guard3b = _RaisingMutexGuard(mu3b, post_mem_err)
    stale_mem: list[bool] = []
    with pytest.raises(
        G.GateRefused, match=r"commit guard exit failed after commit \(_FrozenGuardExitError\)"
    ) as exc3b:
        fs_mem.save_route(
            "R1",
            {},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent={h1},
            stale_out=stale_mem,
            authority_check=lambda: True,
            commit_guard=lambda: guard3b,
        )
    assert not isinstance(exc3b.value, G._PolicyAuthorityRevoked)
    assert exc3b.value.__cause__ is post_mem_err
    assert stale_mem == []

    # 3c. File-backed save_route & compact_stop_journal post-commit non-revocation exit errors.
    w = _subdir(tmp_path, "r1ax_post_commit")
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
        mu3c = threading.Lock()
        post_file_err = _FrozenGuardExitError("post-commit file boom")
        guard3c = _RaisingMutexGuard(mu3c, post_file_err)
        stale_file: list[bool] = []
        with pytest.raises(
            G.GateRefused, match=r"durable gate store write failed \(GateRefused\)"
        ) as exc3c:
            fs.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                stale_out=stale_file,
                authority_check=lambda: True,
                commit_guard=lambda: guard3c,
            )
        assert exc3c.value.__cause__ is post_file_err
        assert stale_file == []
        assert fs.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp) is True

        # Journal unlink landed, then __exit__ raises OSError(EPERM) -> normalized (not errno=EPERM).
        fs.append_stop_journal(s1, base_known=True)
        mu3d = threading.Lock()
        post_j_err = OSError(errno.EPERM, "post-commit journal exit EPERM")
        guard3d = _RaisingMutexGuard(mu3d, post_j_err)
        with pytest.raises(
            G.GateRefused,
            match=r"stop side journal compaction unlink failed \(commit guard exit failed after commit \(PermissionError\)\)",
        ) as exc3d:
            fs.compact_stop_journal(
                verified_spent_by_route={"R1": {h1}},
                verified_spent_proofs_by_route={"R1": {h1: clr1}},
                authority_check=lambda: True,
                commit_guard=lambda: guard3d,
            )
        assert "errno=EPERM" not in str(exc3d.value)
        assert exc3d.value.__cause__ is post_j_err
    finally:
        _close_if_supported(fs)
