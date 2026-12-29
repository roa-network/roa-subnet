"""core freeze FIX ROUND 2 (2026-12-29, practice-only): RA-M1 closure discriminators.

RA-M1 (Medium, seat 3 of the 6-seat re-audit of candidate 4eb8671): `_save_lock_held` was
sampled in the `save_route` error handler, NOT bound to the failed flock attempt. Sequence:
an EXTERNAL holder makes the main save time out -> releases -> a LOCAL thread on the same
FenceStore acquires the lock before the handler runs -> the handler saw `_save_lock_held > 0`,
skipped `_latch_fence_error` and a sibling R2 pay was ALLOWED (seat3/out/handoff.log).

Fix: `_StoreSaveLock` decides local-vs-external contention AT ACQUISITION TIME through a
bounded per-store admission lock (distinct `store lock local busy`), and a real flock timeout
is latched unconditionally.

`test_reverse_handoff_*` MUST FAIL on the unfixed candidate 4eb8671 ([reverse_handoff] arm)
and PASS on the fix. TEST DATA only; no network, no chain, no keys.
"""

from __future__ import annotations

import threading
from contextlib import ExitStack

import pytest

from roa.common import gate_rv as G
from test_core_r1_gate_rv import KEY_A, rec, scope
from test_core_r1s_fixes import _setup_open_r1_r2


def _busy_stop(rid="external-busy"):
    return rec(2, "revoke", scope(routes=("R1",), acts=()), keys=(KEY_A,), route="R1", rid=rid)


def _sibling_refused(g, note):
    pay = g.authorize("R2", "pay", amount=1)
    assert g._fence_error and "store lock busy" in g._fence_error, (g._fence_error, note)
    assert pay.allow is False, (pay, note)


@pytest.mark.parametrize("handoff", [False, True], ids=["no_handoff", "reverse_handoff"])
def test_reverse_handoff_local_acquisition_after_external_timeout(tmp_path, monkeypatch, handoff):
    """The seat 3 reverse handoff, real locks only. The external flock is held across the WHOLE
    real save attempt and released on the busy exception. In the handoff arm a thread of the
    SAME FenceStore is parked inside the real tracked `ensure_durable` before the exception is
    rethrown, so a counter sampled in the handler would read 1 (0 on 4eb8671's timeout frame)."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    assert g.authorize("R2", "pay", amount=1).allow
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
    save, read = fs.save_route, fs._read_raw
    held, release = threading.Event(), threading.Event()
    t = threading.Thread(target=fs.ensure_durable, daemon=True)

    def pause(*a, **k):
        if threading.current_thread() is t:
            held.set()
            assert release.wait(5)
        return read(*a, **k)

    def wrapped(*a, **k):
        try:
            with G._store_file_lock(fp):
                return save(*a, **k)
        except G.GateRefused as exc:
            assert str(exc) == "store lock busy"
            if handoff:
                t.start()
                assert held.wait(2), "local thread did not acquire before rethrow"
            raise

    monkeypatch.setattr(fs, "save_route", wrapped)
    monkeypatch.setattr(fs, "_read_raw", pause)
    try:
        out = g.submit(_busy_stop())
        assert out.applied and not out.persisted, out
    finally:
        release.set()
        if t.ident:
            t.join(3)
    _sibling_refused(g, "reverse handoff" if handoff else "no handoff")


def test_real_flock_timeout_latches_even_with_an_in_flight_local_holder(tmp_path, monkeypatch):
    """No state sampled later may mask a real timeout: a LOCAL thread already holds the store's
    admission (so on the unfixed code `_save_lock_held > 0` for the whole attempt) while an
    independent external flock wins the main lock. The real timeout MUST be latched."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    assert g.authorize("R2", "pay", amount=1).allow
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
    inside, release = threading.Event(), threading.Event()
    read = fs._read_raw
    t = threading.Thread(target=fs.ensure_durable, daemon=True)

    def pause(*a, **k):
        if threading.current_thread() is t:
            inside.set()
            assert release.wait(5)
        return read(*a, **k)

    monkeypatch.setattr(fs, "_read_raw", pause)
    t.start()
    assert inside.wait(2)
    try:
        # The parked local thread holds the admission; the main thread therefore gets the
        # separate LOCAL outcome (not a flock timeout): `_fence_error` stays None (commit
        # authority is not aborted), while close-out P1-01 freezes sibling value acts store-wide
        # until the unsaved stop is persisted.
        out = g.submit(_busy_stop("local-busy"))
        assert out.applied and not out.persisted, out
        assert g._fence_error is None, g._fence_error
        dec_r2 = g.authorize("R2", "pay", amount=1)
        assert dec_r2.allow is False and "stop unsaved" in dec_r2.reason.lower(), dec_r2
    finally:
        release.set()
        t.join(3)
    # Once the local holder leaves and the stop is persisted, R2 pay reopens cleanly.
    out_retry = g.submit(_busy_stop("local-busy"))
    assert out_retry.applied and out_retry.persisted, out_retry
    assert g._fence_error is None, g._fence_error
    assert g.authorize("R2", "pay", amount=1).allow is True
    # Now hold the external flock SIMULTANEOUSLY while a second local thread is queued on
    # another path/holder (no stale local counter may mask the real external flock timeout).
    with ExitStack() as stack:
        stack.enter_context(G._store_file_lock(fp))
        out = g.submit(_busy_stop("external-busy"))
    assert out.applied and not out.persisted, out
    _sibling_refused(g, "external after local")


def test_local_contender_gets_distinct_local_busy_without_touching_main_flock(tmp_path, monkeypatch):
    """Local-vs-external is decided AT ACQUISITION: a cross-thread same-instance contender that
    cannot be admitted within the budget is refused with the typed `_StoreSaveLockLocalBusy`
    outcome, never opens the main flock (no `flock` syscall for it), and nothing is inferred from
    a later counter."""
    g, _, _, _, fp, _, fs, _, _ = _setup_open_r1_r2(tmp_path)
    monkeypatch.setattr(G, "STORE_LOCK_TIMEOUT_SECONDS", 0.05)
    held, release = threading.Event(), threading.Event()

    def hold_admission():
        assert fs._save_admission.acquire(timeout=1.0)
        try:
            held.set()
            assert release.wait(5)
        finally:
            fs._save_admission.release()

    th = threading.Thread(target=hold_admission, daemon=True)
    th.start()
    assert held.wait(2)
    entered = []
    orig = G._StoreFileLock.__enter__

    def spy(self, *a, **k):
        entered.append(self._path)
        return orig(self, *a, **k)

    monkeypatch.setattr(G._StoreFileLock, "__enter__", spy)
    try:
        with pytest.raises(G._StoreSaveLockLocalBusy, match="^store lock local busy$"):
            fs.ensure_durable()
        assert entered == [], entered
    finally:
        release.set()
        th.join(3)
    # Admitted again straight after: the main flock is used and works.
    fs.ensure_durable()
    assert entered == [fs._path], entered
    del g, fp


def test_local_contender_waits_then_proceeds_once_holder_leaves(tmp_path):
    """Local admission is BOUNDED WAITING: a same-instance contender queues behind the holder and
    proceeds when it leaves; the admission is released by `__exit__` on both clean and error exits."""
    path = tmp_path / "waits-then-proceeds.json"
    fs = G.FenceStore.init(path)
    assert fs._save_admission.acquire(timeout=1.0)
    order = []

    def contender():
        with G._StoreSaveLock(fs):
            order.append("in")
        order.append("out")

    th = threading.Thread(target=contender, daemon=True)
    th.start()
    th.join(0.1)
    assert order == [] and th.is_alive()
    fs._save_admission.release()
    th.join(5)
    assert order == ["in", "out"] and not th.is_alive()
    assert not fs._save_admission._is_owned()
    if hasattr(fs._save_admission, "locked"):
        assert not fs._save_admission.locked()
    # Error exit: the admission AND the file lock are both released.
    with pytest.raises(RuntimeError):
        with G._StoreSaveLock(fs):
            raise RuntimeError("body failed")
    assert not fs._save_admission._is_owned()
    if hasattr(fs._save_admission, "locked"):
        assert not fs._save_admission.locked()
    fs.ensure_durable()


def test_in_memory_store_takes_no_admission(tmp_path, monkeypatch):
    """P1-11: spy on admission + `_StoreFileLock` to prove in-memory stores skip both."""
    fs = G.FenceStore()
    assert fs._path is None
    calls = []

    class _SpyLock:
        def _is_owned(self):
            calls.append("_is_owned")
            return False

        def acquire(self, *a, **k):
            calls.append("acquire")
            return True

        def release(self):
            calls.append("release")

    orig_enter = G._StoreFileLock.__enter__

    def spy_enter(self, *a, **k):
        calls.append("flock_enter")
        return orig_enter(self, *a, **k)

    fs._save_admission = _SpyLock()
    monkeypatch.setattr(G._StoreFileLock, "__enter__", spy_enter)
    with G._StoreSaveLock(fs):
        pass
    assert calls == [], calls
    fs.check_readable()
