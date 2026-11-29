"""FIX-AD1: a pinned refund (its record could not be signed at the first close) whose live retry signs the record but
whose finished-job marker save then does NOT succeed keeps its pin: the run still owes the ONE refund record.

On CANDIDATE-RELEASE-6 _close_refunded removed the pin BEFORE the marker save; when that save failed, this run no
longer owed the record (only a restart derived the debt again from the kept plan). Now the pin is removed before the
save (so a good save prunes the kept plan, as before) and put back when the save did not succeed.

Set-up: tests/test_merge_fixAB1_refund_retry_record.py (the judges' Host with all three files). The test FAILS on RC6.
Written on a host without pytest: the test server decides.
"""

from __future__ import annotations

import pytest

import test_judges_v15_s1c as s1c
import test_merge_fixAB1_refund_retry_record as RR
from roa.economy import market as M

ROA_JUDGES_OPEN_CATEGORIES = True  # conftest: this module drives the judges' Host (s1c)
end_every_process = s1c.end_every_process


def test_fixAD1_a_failed_marker_save_on_the_refund_retry_keeps_the_pin(tmp_path, monkeypatch):
    host, w = RR._none_passed(tmp_path)
    with monkeypatch.context() as patch:
        RR._signing_failed_inside_close_refunded(host, w, patch)
        assert RR.JOB in w.market._publish_owed  # pinned by the failed signing
        fired = []

        def save_fails(self, *args, **kwargs):
            fired.append(1)
            return False  # the Desk save did not succeed (the file is as it was)

        patch.setattr(M.Marketplace, "_mark_terminal", save_fails)
        with pytest.raises(M.MarketError):
            w.market.settle(RR.JOB)  # signs the record, the marker save fails: a file marketplace stops
        assert fired
    assert RR.JOB in w.market._publish_owed  # RC6: dropped before the save; the run owed nothing any more
