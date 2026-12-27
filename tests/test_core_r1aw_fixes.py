"""Must-fail regression tests for core fix round r1aw (guard __exit__ raising its own error).

Dedicated must-fail tests proving that when a caller-supplied `commit_guard`'s `__exit__`
RAISES an exception (e.g. `RuntimeError`, `OSError(EPERM)`, or `_PolicyAuthorityRevoked`),
`_checked_commit_guard()` always preserves the ORIGINAL failure as the primary exception,
attaches the cleanup error for diagnosis without reference cycles, runs every revocation
cleanup (clearing `.uncertain` on a clean store, setting `stale_out`, unlinking `.tmp`),
preserves the real failing syscall/errno on journal compaction failures, and retains the
post-commit `_PolicyAuthorityRevoked` -> plain `GateRefused` special case.

TEST DATA only; no network, no chain calls, no keys, no host paths.
"""
from __future__ import annotations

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


class _RaisingMutexGuard:
    """Real mutual-exclusion context manager whose `__exit__` releases its lock and then raises
    `exit_error` (simulating a cleanup or translation failure in a caller guard)."""

    def __init__(self, lock: threading.Lock, exit_error: BaseException, *, chain_from_body: bool = False) -> None:
        self._lock = lock
        self._exit_error = exit_error
        self._chain_from_body = chain_from_body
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
        if self._chain_from_body and exc is not None:
            raise self._exit_error from exc
        raise self._exit_error


def test_mustfail_r1aw_raising_guard_exit_save_route_revocation_and_replace(
    tmp_path, monkeypatch
):
    """r1aw (MUST FAIL on core-r1av):
    1. Part A (file-backed `save_route` pre-yield revocation, `stale_out=None`): `__exit__`
       raising `RuntimeError` must NOT replace `_PolicyAuthorityRevoked`; `.uncertain` must be
       cleared on a clean store (no write attempted), `GateRefused('...policy_authority_invalidated...')`
       must be raised with `__cause__ is exit_err`, and `.tmp` must be removed.
    2. Part B (file-backed `save_route` pre-yield revocation, `stale_out=[]`): `__exit__` raising
       `RuntimeError` must still run `stale_out.append(True)` and return cleanly while keeping
       the clean store non-uncertain.
    3. Part C (file-backed `save_route` `os.replace` EIO): `__exit__` raising `RuntimeError`
       must keep `OSError` as primary (`durable gate store write failed (OSError)`) with
       `__cause__ is exit_err`, keep `durability_uncertain=True` and `.uncertain`, and clean `.tmp`.
    4. Part D (in-memory `save_route` pre-yield revocation, `stale_out=None` & `stale_out=[]`):
       `__exit__` raising `RuntimeError` must never leak raw `RuntimeError`.
    5. Part E (post-commit `_PolicyAuthorityRevoked` special case): when `os.replace` already
       succeeded and `__exit__(None, None, None)` raises `_PolicyAuthorityRevoked`, it must
       become a plain `GateRefused` (NOT pre-commit revocation / NOT `stale_out`), keeping
       `.uncertain` fail-closed with `__cause__` preserved."""
    w = _subdir(tmp_path, "r1aw_save_route")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    fs2 = None
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="aw-sr-s1")
        h1 = G.record_hash(s1)
        clr1 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="aw-sr-clr1",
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

        # Part A: file-backed pre-yield revocation + raising __exit__, stale_out=None.
        mu_rev = threading.Lock()
        exit_err_rev = RuntimeError("guard exit cleanup boom")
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

        # Part B: file-backed pre-yield revocation + raising __exit__, stale_out=[].
        mu_st = threading.Lock()
        exit_err_st = RuntimeError("guard exit cleanup boom (stale_out)")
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

        # Part C: file-backed os.replace OSError(EIO) + raising __exit__.
        mu_io = threading.Lock()
        exit_err_io = RuntimeError("guard exit cleanup after EIO")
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

        # Part D: in-memory save_route pre-yield revocation + raising __exit__.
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
        exit_err_m1 = RuntimeError("in-memory guard exit boom")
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
        exit_err_m2 = RuntimeError("in-memory guard exit boom (stale_out)")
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

        # Part E: post-commit _PolicyAuthorityRevoked special case stays fail-closed.
        fp2 = w / "e2.f"
        fs2 = G.FenceStore.init(fp2)
        fs2.save_route(
            "R1",
            {h1: G._Admitted(s1, h1, True)},
            {h1},
            {},
            spent_proofs={h1: clr1},
            verified_spent=set(),
        )
        assert fs2.durability_uncertain is False
        mu_post = threading.Lock()
        post_rev = G._PolicyAuthorityRevoked("post-commit revoked")
        guard_post = _RaisingMutexGuard(mu_post, post_rev)
        stale_post: list[bool] = []
        with pytest.raises(
            G.GateRefused, match=r"durable gate store write failed \(GateRefused\)"
        ) as exc_post:
            fs2.save_route(
                "R1",
                {},
                {h1},
                {},
                spent_proofs={h1: clr1},
                verified_spent={h1},
                stale_out=stale_post,
                authority_check=lambda: True,
                commit_guard=lambda: guard_post,
            )
        assert exc_post.value.__cause__ is post_rev
        assert stale_post == []
        assert guard_post.saw_exc_types == [None]
        assert mu_post.acquire(blocking=False) is True
        mu_post.release()
        assert fs2.durability_uncertain is True
        assert G._marker_uncertain_on_disk(fp2) is True
        assert h1 in fs2._data["routes"]["R1"]["fence"]
    finally:
        _close_if_supported(fs2)
        _close_if_supported(fs)


def test_mustfail_r1aw_raising_guard_exit_save_retired_proof(tmp_path, monkeypatch):
    """r1aw (MUST FAIL on core-r1av):
    1. Part A (`save_retired_proof` pre-yield revocation + raising `__exit__`): must keep
       `_PolicyAuthorityRevoked` primary -> clear `.uncertain` on a clean store, unlink `.tmp`,
       and raise `GateRefused('retire_route: active_stop_present: ...')` with `__cause__ is exit_err`.
    2. Part B (`save_retired_proof` `os.replace` EIO + raising `__exit__`): must keep `OSError`
       primary (`durable gate store write failed (OSError)`) with `__cause__ is exit_err`, keep
       `durability_uncertain=True` and `.uncertain`, leave disk and `fs._data` unchanged, and
       remove `.tmp`."""
    w = _subdir(tmp_path, "r1aw_save_retired")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="aw-ret-s2")
        h2 = G.record_hash(s2)
        clr2 = rec(
            2,
            "open",
            scope(routes=("R2",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="aw-ret-clr2",
            cleared=(h2,),
        )
        ret_r2 = rec(
            3,
            "retire",
            scope(routes=("R2",), acts=()),
            keys=(KEY_A, KEY_B),
            route="R2",
            rid="aw-ret-r2",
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

        # Part A: pre-yield revocation + raising __exit__.
        mu_rev = threading.Lock()
        exit_err_rev = RuntimeError("retire guard exit boom")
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

        # Part B: os.replace OSError(EIO) + raising __exit__.
        mu_io = threading.Lock()
        exit_err_io = RuntimeError("retire guard exit after EIO")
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


def test_mustfail_r1aw_raising_guard_exit_compact_stop_journal(tmp_path, monkeypatch):
    """r1aw (MUST FAIL on core-r1av):
    1. Part A (empty-journal unlink, pre-yield revocation + raising `__exit__`): must hit the
       revocation handler and return cleanly without raising, leaving `.stopjournal` intact.
    2. Part B (empty-journal `jpath.unlink` EIO + `__exit__` raising `OSError(EPERM)`): must
       report `errno=EIO` (never `errno=EPERM`), chain `__cause__ is exit_err`, and keep journal.
    3. Part C (non-empty rewrite, pre-yield revocation + raising `__exit__`): must hit the
       revocation handler, unlink `.tmp`, and return cleanly with `.stopjournal` intact.
    4. Part D (non-empty rewrite `os.replace` EIO + `__exit__` raising `OSError(EPERM)`): must
       report `errno=EIO` (never `errno=EPERM`), chain `__cause__ is exit_err`, unlink `.tmp`,
       and keep `.stopjournal` intact."""
    w = _subdir(tmp_path, "r1aw_journal")
    fp = w / "e1.f"
    fs = G.FenceStore.init(fp)
    try:
        s1 = rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid="aw-j-s1")
        h1 = G.record_hash(s1)
        clr1 = rec(
            2,
            "open",
            scope(routes=("R1",), limit=80),
            keys=(KEY_A, KEY_B),
            route="R1",
            rid="aw-j-clr1",
            cleared=(h1,),
        )
        s2 = rec(2, "revoke", scope(routes=("R2",), acts=()), keys=(KEY_A,), route="R2", rid="aw-j-s2")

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

        # Part A: empty-journal unlink pre-yield revocation + raising __exit__.
        mu_u_rev = threading.Lock()
        guard_u_rev = _RaisingMutexGuard(mu_u_rev, RuntimeError("journal unlink exit boom"))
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

        # Part B: empty-journal unlink OSError(EIO) + __exit__ raising OSError(EPERM).
        mu_u_io = threading.Lock()
        exit_err_u = OSError(errno.EPERM, "guard cleanup EPERM")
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
        assert "errno=EPERM" not in str(exc_u.value)
        assert exc_u.value.__cause__ is exit_err_u
        assert guard_u_io.saw_exc_types == [OSError]
        assert mu_u_io.acquire(blocking=False) is True
        mu_u_io.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_unlink

        # Part C: non-empty rewrite pre-yield revocation + raising __exit__.
        fs.append_stop_journal(s2, base_known=True)
        j_before_replace = jpath.read_bytes()
        assert len(j_before_replace) > len(j_before_unlink)

        mu_r_rev = threading.Lock()
        guard_r_rev = _RaisingMutexGuard(mu_r_rev, RuntimeError("journal rewrite exit boom"))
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

        # Part D: non-empty rewrite os.replace OSError(EIO) + __exit__ raising OSError(EPERM).
        mu_r_io = threading.Lock()
        exit_err_r = OSError(errno.EPERM, "guard cleanup EPERM")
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
        assert "errno=EPERM" not in str(exc_r.value)
        assert exc_r.value.__cause__ is exit_err_r
        assert guard_r_io.saw_exc_types == [OSError]
        assert mu_r_io.acquire(blocking=False) is True
        mu_r_io.release()
        assert jpath.exists() and jpath.read_bytes() == j_before_replace
        assert [p.name for p in w.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        _close_if_supported(fs)


def test_mustfail_r1aw_checked_commit_guard_chaining_invariants():
    """r1aw (MUST FAIL on core-r1av):
    Direct invariants for `_checked_commit_guard`:
    1. When `__exit__` raises `exit_err from body_exc`, the body error stays primary,
       `body_exc.__cause__ is exit_err`, and back-links on `exit_err` are detached (no cycle).
    2. When `body_exc` already has a `__cause__`, that original `__cause__` is preserved while
       the cleanup error is still recorded via `_commit_guard_exit_error` and `__notes__`.
    3. When `__exit__` raises `_PolicyAuthorityRevoked` on a body `OSError`, the body `OSError`
       stays primary AND chains the exit `_PolicyAuthorityRevoked` as `__cause__`.
    4. When `yield` succeeds and `__exit__(None, None, None)` raises `_PolicyAuthorityRevoked`,
       it becomes a plain `GateRefused` (NOT `_PolicyAuthorityRevoked`) with `__cause__` attached."""
    # 1. Cycle-free chaining when __exit__ raises `exit_err from exc`.
    mu1 = threading.Lock()
    body1 = OSError(errno.EIO, "body1")
    exit1 = RuntimeError("exit1")
    guard1 = _RaisingMutexGuard(mu1, exit1, chain_from_body=True)
    with pytest.raises(OSError) as exc1:
        with G._checked_commit_guard(lambda: guard1):
            raise body1
    assert exc1.value is body1
    assert exc1.value.__cause__ is exit1
    assert exit1.__cause__ is None and exit1.__context__ is None
    assert G._commit_guard_exit_error(exc1.value) is exit1

    # 2. Pre-existing __cause__ on body_exc is not clobbered.
    mu2 = threading.Lock()
    inner2 = ValueError("inner2")
    body2 = OSError(errno.EIO, "body2")
    exit2 = RuntimeError("exit2")
    guard2 = _RaisingMutexGuard(mu2, exit2)
    with pytest.raises(OSError) as exc2:
        with G._checked_commit_guard(lambda: guard2):
            raise body2 from inner2
    assert exc2.value is body2
    assert exc2.value.__cause__ is inner2
    assert G._commit_guard_exit_error(exc2.value) is exit2
    assert any("RuntimeError" in note for note in getattr(exc2.value, "__notes__", ()))

    # 3. __exit__ raising _PolicyAuthorityRevoked on body OSError chains it instead of dropping it.
    mu3 = threading.Lock()
    body3 = OSError(errno.EIO, "body3")
    exit3 = G._PolicyAuthorityRevoked("exit-rev3")
    guard3 = _RaisingMutexGuard(mu3, exit3)
    with pytest.raises(OSError) as exc3:
        with G._checked_commit_guard(lambda: guard3):
            raise body3
    assert exc3.value is body3
    assert exc3.value.__cause__ is exit3
    assert G._commit_guard_exit_error(exc3.value) is exit3

    # 4. Post-commit _PolicyAuthorityRevoked -> plain GateRefused with __cause__ attached.
    mu4 = threading.Lock()
    exit4 = G._PolicyAuthorityRevoked("post-rev4")
    guard4 = _RaisingMutexGuard(mu4, exit4)
    with pytest.raises(G.GateRefused, match="commit guard exit failed after commit") as exc4:
        with G._checked_commit_guard(lambda: guard4):
            pass
    assert not isinstance(exc4.value, G._PolicyAuthorityRevoked)
    assert exc4.value.__cause__ is exit4
    assert G._commit_guard_exit_error(exc4.value) is exit4
