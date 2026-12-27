"""FIX-Y part 1, finding 2 (an owner ruling QB; rel1 audits 1/4/5/6): a money-setting (non-mark) verdict record on a
DELIVERED job is taken at replay ONLY from a journal written before the two-key release (TWO_KEY_RELEASE_UTC), on a
marketplace that is not live, and never over the customer's own key. Every other one STOPS the start (an owner ruling).

The records are forged the way a journal could carry them: a judges verdict sealed by the Desk key (the live verdict()
seals it the same way), appended as one more hash-linked unit of the journal file.

Written to FAIL on the frozen tree (merged/roa/economy/market.py): there a non-mark verdict on a DELIVERED job set the job
to ACCEPTED with its money share, after any verdict_utc, over a customer's own acceptance too.
"""

from __future__ import annotations

import pytest

from _eco_util import H, NETUID
from roa.economy import market as M
from roa.economy import signed as S
from test_judges_v15_s1c import CLOSE, Host, _chain, _first, _post, _deliver, end_every_process  # noqa: F401

ROA_JUDGES_OPEN_CATEGORIES = True  # FIX-Y4 / conftest (FIX-M): this module drives the judges' Host (s1c) with category code/1 open (DEFS J4)

BEFORE = "2026-11-26T10:00:00Z"  # before the two-key release (TWO_KEY_RELEASE_UTC)
AFTER = "2026-11-28T10:00:00Z"  # after it
REFUSED = "a verdict never fixes the money share of a delivery the customer has not answered"


def _judged_delivery(tmp_path):
    """Job j, judges-checked (a buyer-checked job takes no judges verdict), awarded, delivered. Nothing else."""
    host, w = _first(tmp_path)
    _post(w, "j", bidders=("bob",), check=M.CHECK_JUDGES)
    w.clock.now = CLOSE
    w.market.award(w.award("ann", "j", "bob"))
    _deliver(w, "j")
    return host, w


def _forged(w, verdict_utc, accept_bp, job_id="j"):
    """A judges verdict sealed by the Desk key (as verdict() seals its own); accept_bp None = a mark only."""
    record = {"schema": M.VERDICT_SCHEMA, "netuid": NETUID, "job_id": job_id, "validator": w.market.desk_address,
              "quality_bp": 9000, "accept_bp": accept_bp, "method": M.METHOD_JUDGES, "proof_sha256": H,
              "verdict_utc": verdict_utc}
    return S.seal(record, S.DOMAIN_VERDICT, w.keys["desk"]).to_dict()


def _with_unit(host, record):
    """The journal file with ONE more unit at its end: every earlier unit as it is, hash-linked as the market writes it."""
    host.journal.write_bytes(_chain([unit["records"] for unit in host.units()] + [[record]]))


def test_merge_fixY1_qb_a_money_setting_verdict_on_a_delivered_job_after_the_release_stops_the_start(tmp_path):
    host, w = _judged_delivery(tmp_path)
    _with_unit(host, _forged(w, AFTER, M.BP))  # the customer has not answered: a money share after the release
    host.refused(REFUSED, M.MarketStopped)


def test_merge_fixY1_qb_an_old_form_verdict_never_takes_back_the_customers_own_acceptance(tmp_path):
    host, w = _judged_delivery(tmp_path)
    w.market.accept(w.acceptance("ann", "j"))  # the customer's own full acceptance: its key turns, no mark yet
    _with_unit(host, _forged(w, BEFORE, 0))  # an old-form 'accept 0' verdict, written before the release: a refund
    host.refused(REFUSED, M.MarketStopped)  # of what the payer accepted itself (an owner rulingb, an owner ruling): refused


def test_merge_fixY1_qb_a_pre_release_money_verdict_on_a_delivered_job_still_replays(tmp_path):
    # FIX-Z1-a (an owner ruling QB, 615 inventory: no legacy journal exists): the old 'kept for history' branch is removed; an
    # old-dated money-setting verdict on a delivery now STOPS the start like any other (name kept for the diff trail).
    host, w = _judged_delivery(tmp_path)
    _with_unit(host, _forged(w, BEFORE, M.BP))
    host.refused(REFUSED, M.MarketStopped)


def test_merge_fixY1_qb_a_mark_only_verdict_on_a_delivered_job_is_unchanged_and_moves_no_money(tmp_path):
    host, w = _judged_delivery(tmp_path)
    _with_unit(host, _forged(w, AFTER, None))  # the live verdict()'s own form: a mark, no money share
    again = host.boot(CLOSE)
    assert again.market.status("j") == M.STATUS_DELIVERED  # the buyer has not answered: nothing settles
    with pytest.raises(M.MarketError):
        again.market.settle("j")
