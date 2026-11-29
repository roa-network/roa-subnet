"""FIX-AA part 1, finding AA1-4, the REVIEW-TIMEOUT retry route (RC3 audit review H3 '... This also affects the new timeout
retry route'; an owner ruling; v15 S1b). See
tests/test_merge_fixAA1_signing_retry_marker.py for the rule. A seeded task in review with its panel mark reaches its review
due time: the sweep journals the timeout, settle() commits the ledger and then fails while the settlement record is signed;
the job stays ACCEPTED (FIX-Z2-4) and the NEXT tick settles it through _settle_saved. fixZ published the settlement there
with no marker on disk: this test FAILS on fixZ. Set-up copied from tests/test_merge_fixZ2_seeded_review_timeout.py (durable
defs world, all three files, real restarts). Written on a host without pytest: NOT run here; the test server decides.
"""

from __future__ import annotations

import json

import _fixY2_util as U
import test_merge_fixZ2_seeded_review_timeout as Z2T
from roa.economy import market as M
from roa.economy import signed as S


def _signing_fails_once(patch):
    real = M.Marketplace._presign_closing
    fired = []

    def presign(self, *args, **kwargs):
        if not fired:
            fired.append(1)
            raise M.MarketError("the settlement record cannot be signed: TEST (one-time signer fault)")
        return real(self, *args, **kwargs)

    patch.setattr(M.Marketplace, "_presign_closing", presign)
    return fired


def _watch_settlement_appends(patch, marker_of):
    """Record the Desk file's finished-job marker AT the moment a settlement unit is appended to the journal file."""
    real_append = M.Marketplace._journal_append
    seen = []

    def append(self, records):
        if any(S.parse(dict(item)).record().get("schema") == M.SETTLEMENT_SCHEMA for item in records):
            seen.append(marker_of())
        return real_append(self, records)

    patch.setattr(M.Marketplace, "_journal_append", append)
    return seen


def _marker(desk_path, job_id):
    return (json.loads(desk_path.read_text()).get(M.TERMINAL_KEY) or {}).get(job_id)


def test_fixAA1_4_the_review_timeout_retry_after_a_signing_failure_saves_the_marker_first(tmp_path, monkeypatch):
    world, files = Z2T._marked(tmp_path, Z2T._part)  # a seeded task in review with its panel mark, at its due time
    with monkeypatch.context() as patch:
        fired = _signing_fails_once(patch)
        world.market.tick()  # the timeout is journaled, settle() commits the ledger and then fails at the signing
        assert fired == [1]
        assert world.ledger.job_locked("seed-1") is None and world.market.status("seed-1") == M.STATUS_ACCEPTED
        assert _marker(files.desk, "seed-1") is None
        seen = _watch_settlement_appends(patch, lambda: _marker(files.desk, "seed-1"))
        world.market.tick()  # the next tick settles the ACCEPTED job (review_timeout_utc): the retry route
    assert world.market.status("seed-1") == M.STATUS_SETTLED
    assert len(seen) == 1 and seen[0] is not None and seen[0]["status"] == M.STATUS_SETTLED  # marker FIRST
    world = U.restart(world, files)
    assert world.market.status("seed-1") == M.STATUS_SETTLED
