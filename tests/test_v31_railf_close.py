"""Rail F go-live F2: every chain connection a CLI run opens is closed before main() returns.

The live testnet check printed the result and then the process did not exit: an open
substrate websocket keeps a non-daemon thread alive. Here each stand-in substrate holds
such a thread until close() is called, so a run that forgets a close leaves it alive.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from roa.common.errors import RoaError
from test_v31_railf import DAY, _backend, _cli_net, _fee_block, _Substrate

LIMIT_S = 5.0


class _Socket(_Substrate):
    """A substrate stand-in with a live reader thread, like an open websocket."""

    def __init__(self, url, **kw):
        super().__init__(url, **kw)
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._stop.wait, daemon=False)
        self.thread.start()

    def close(self):
        super().close()
        self._stop.set()


def _real_backend_net(tmp_path, monkeypatch):
    from roa.economy.nullweights import BittensorNullBackend

    net, job, _ = _cli_net(tmp_path, "test", monkeypatch)
    arch = "wss://archive.example.invalid:443"
    net.raw["fee_archive_endpoint"] = arch
    net.config.write_text(json.dumps(net.raw))
    url = BittensorNullBackend.FEE_PUBLIC_ENDPOINTS["test"]
    subs = {url: _Socket(url), arch: _Socket(arch, blocks={100: _fee_block(job.poster)})}
    backend, opened = _backend("test", subs)
    net.chain.fee_source = backend.fee_source
    net.chain.fee_archive_source = backend.fee_archive_source
    net.chain.close = backend.close
    return net, job, subs, opened


def _all_stopped(subs):
    for sub in subs.values():
        sub.thread.join(LIMIT_S)
    return [s.url for s in subs.values() if s.thread.is_alive()]


def _cleanup(subs):
    for sub in subs.values():
        sub._stop.set()


def test_validator_run_closes_the_fee_and_archive_connections(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, subs, opened = _real_backend_net(tmp_path, monkeypatch)
    try:
        start = time.monotonic()
        code, out, err = run(net.validator_args(), chain_factory=net.factory)
        assert code == EXIT_OK, err + out
        assert f"Rail F fee {job.job_id}: credited" in out
        assert opened == list(subs)
        assert all(s.closed for s in subs.values())
        assert _all_stopped(subs) == []
        assert time.monotonic() - start < LIMIT_S
    finally:
        _cleanup(subs)


def test_verify_run_closes_the_connections_its_rebuild_opened(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, subs, _ = _real_backend_net(tmp_path, monkeypatch)
    try:
        code, out, err = run(net.validator_args(), chain_factory=net.factory)
        assert code == EXIT_OK, err + out
        assert _all_stopped(subs) == []
        # verify on a fresh pair of connections
        from roa.economy.nullweights import BittensorNullBackend

        url = BittensorNullBackend.FEE_PUBLIC_ENDPOINTS["test"]
        arch = net.raw["fee_archive_endpoint"]
        again = {url: _Socket(url), arch: _Socket(arch, blocks={100: _fee_block(job.poster)})}
        subs.update({k + "#2": v for k, v in again.items()})
        backend, opened = _backend("test", again)
        net.chain.fee_source = backend.fee_source
        net.chain.fee_archive_source = backend.fee_archive_source
        net.chain.close = backend.close
        path = tmp_path / "data" / "dry-run" / f"evidence-{DAY}.json"
        start = time.monotonic()
        code, out, err = run(["verify", "--evidence", str(path), "--config", str(net.config)],
                             chain_factory=net.factory)
        assert code == EXIT_OK, err + out
        assert opened == [url, arch]  # the rebuild really re-read the chain
        assert _all_stopped(again) == []
        assert time.monotonic() - start < LIMIT_S
    finally:
        _cleanup(subs)


def test_a_run_that_fails_still_closes_its_chain(tmp_path, monkeypatch):
    from roa.economy.__main__ import EXIT_ERROR
    from test_eco_demo_cli import run

    net, _, subs, opened = _real_backend_net(tmp_path, monkeypatch)
    try:
        net.chain.fee_source()  # a connection is open when the run fails

        def broken(netuid):
            raise RoaError("the chain read failed")

        net.chain.null_view = broken
        code, out, err = run(net.validator_args(), chain_factory=net.factory)
        assert code == EXIT_ERROR and "the chain read failed" in err
        # TEST-EXPECTATION CHANGE (rebase FIX 3, operator 2026-11-22): live FIX5 reads null_view
        # (__main__.py:759) before any fee read, so the archive is never opened in this run.
        # Strict: exactly the recent connection was opened, and every opened connection is closed.
        url = next(u for u in subs if "archive" not in u)
        assert opened == [url]
        assert _all_stopped({u: subs[u] for u in opened}) == []
    finally:
        _cleanup(subs)


def test_a_close_error_does_not_change_the_result(tmp_path, monkeypatch):
    from test_eco_demo_cli import EXIT_OK, run

    net, job, _ = _cli_net(tmp_path, "test", monkeypatch)
    calls = []

    def bad_close():
        calls.append(1)
        raise OSError("socket already gone")

    net.chain.close = bad_close
    code, out, err = run(net.validator_args(), chain_factory=net.factory)
    assert code == EXIT_OK, err + out
    assert calls


@pytest.mark.parametrize("argv", [["demo"], ["params"]])
def test_commands_without_a_chain_open_nothing(argv):
    from test_eco_demo_cli import run

    made = []
    code, _, _ = run(argv, chain_factory=lambda s: made.append(s))
    assert made == []
