"""v14 (judges audit V13): the run-id registry is ONE host-wide folder. Every test gets its own empty folder,
so tests never touch the host registry and never share run ids.

v15 (audit V14 D1): the folder is a FIXED path in the code (RunGuard.REGISTRY_DIR = /var/lib/roa/run-registry);
no environment variable and no HOME move it. Tests replace the class constant itself (and the list of the old
v14 folders, so a test never reads the real account home either).

v15r2 (audit V15 M1): the drand BLS check is wired, and it is built when the HOST has the BLS library. So that
every test means the same on every host, each test runs as on a host WITHOUT that library (no verifier is
built: a typed pulse is refused, as in production today). A test of the real check takes the real backend
itself (tests/test_judges_v15r2_drand.py; skipped where the library is not installed).

v15r2 (audit V15 L3): production code refuses a client that sends through httpx.MockTransport (the library's
test double). The tests build their services over exactly that double, so for every test the seam
service._test_double_allowed says yes. A test of the production answer puts the real function back itself
(tests/test_judges_v15r2_service.py).

v15r3 (audit V15R2 F1 + M1): see _roa_market_before_v15r3 at the end of this file.

v15r5e (an owner ruling): see _roa_market_before_v15r5e at the end of this file.

v15r5f (an owner ruling): see _roa_serve_before_v15r5f at the end of this file."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _roa_run_registry(tmp_path_factory, monkeypatch):
    try:
        from roa.judges.runguard import RunGuard
    except ImportError:  # a tree without the judges package has no registry to move
        yield None
        return
    folder = os.path.realpath(str(tmp_path_factory.mktemp("roa-run-registry")))
    os.chmod(folder, 0o700)
    legacy = os.path.realpath(str(tmp_path_factory.mktemp("roa-run-registry-v14")))
    monkeypatch.setattr(RunGuard, "REGISTRY_DIR", folder)
    monkeypatch.setattr(RunGuard, "LEGACY_REGISTRY_DIRS", (legacy,))
    yield folder


@pytest.fixture(autouse=True)
def _roa_no_bls_library(monkeypatch):
    try:
        from roa.judges import drand
    except ImportError:  # a tree without the judges package (or without its libraries) builds no verifier anyway
        yield
        return
    if not hasattr(drand, "_default_verifier_once"):  # a tree from before v15r2
        yield
        return
    monkeypatch.setattr(drand, "_py_ecc_backend", lambda: None)
    drand._default_verifier_once.cache_clear()
    yield
    drand._default_verifier_once.cache_clear()


@pytest.fixture(autouse=True)
def _roa_test_double_transport(monkeypatch):
    try:
        from roa.judges import service
    except ImportError:  # a tree without the judges package (or without its libraries)
        yield
        return
    if hasattr(service, "_test_double_allowed"):  # a tree from before v15r2 has no such seam
        monkeypatch.setattr(service, "_test_double_allowed", lambda: True)
    yield


#: v15r3: the round every job of an OLDER test file is judged by (those files fix "round 1000" for jobs whose
#: deadlines are in 2026; see _roa_market_before_v15r3)
OLD_TEST_ROUND = 1000


@pytest.fixture(autouse=True)
def _roa_market_before_v15r3(request, monkeypatch):
    """v15r3 (audit V15R2 F1 + M1) changed two things every older market test walks through on its way to its own
    subject: (a) settle() holds a first judges' verdict for the 72 hour appeal window, and (b) a job's drand
    round is DERIVED from its deadline (no typed number is taken). The older test files settle right after a
    verdict and fix "round 1000"; they are left byte for byte as they were, and run with these two rules put
    aside: the hold does nothing and every job's derived round is 1000.
    This is a TEST seam only: the product has no switch for either rule (no flag, no environment variable).
    A test file that says V15R3_RULES = True runs with the real rules (tests/test_judges_v15r3*.py do, and
    they also prove the seam itself changes nothing else)."""
    if getattr(request.module, "V15R3_RULES", False):
        yield
        return
    try:
        from roa.economy import market
    except ImportError:  # a tree without the market (or without its libraries)
        yield
        return
    if hasattr(market.Marketplace, "_hold_for_appeal"):  # a tree from before v15r3 has neither
        monkeypatch.setattr(market.Marketplace, "_hold_for_appeal", lambda self, job, now: None)
        monkeypatch.setattr(market.Marketplace, "judge_round_for", staticmethod(lambda deadline_utc: OLD_TEST_ROUND))
    yield


@pytest.fixture(autouse=True)
def _roa_market_before_v15r5e(request, monkeypatch):
    """v15r5e (an owner ruling) added one start gate: a LIVE marketplace (live=True, or network "finney") does
    not start without the Council signer of its network (hold_decision_signer + hold_decision_key_type). Older test
    files start live marketplaces on their way to their own subject, without one; they are left byte for byte as
    they were and run with that ONE gate put aside (Marketplace._need_council_signer does nothing). Every other
    check of the signer (given together, a real address, a known key type, never the Desk's own account) stays on.
    This is a TEST seam only: the product has no switch for the gate (no flag, no environment variable).
    A test file that says V15R5E_RULES = True runs with the real gate (tests/test_judges_v15r5e.py does, and it
    also proves the gate itself)."""
    if getattr(request.module, "V15R5E_RULES", False):
        yield
        return
    try:
        from roa.economy import market
    except ImportError:  # a tree without the market (or without its libraries)
        yield
        return
    if hasattr(market.Marketplace, "_need_council_signer"):  # a tree from before v15r5e has no such gate
        monkeypatch.setattr(market.Marketplace, "_need_council_signer", staticmethod(lambda network, signer, key_type: None))
    yield


@pytest.fixture(autouse=True)
def _roa_serve_before_v15r5f(request, monkeypatch):
    """v15r5f (an owner ruling) added one start gate to 'python -m roa.judges serve': no start without
    --network-config (v15r5e started a bare 'serve' and refused each request). Older test files call a bare 'serve' on
    their way to their own subject (the run guard, the keys-only checks, the drand relays); they are left byte for
    byte as they were and run with that ONE gate put aside (roa.judges.__main__._need_network_file does nothing).
    Everything else of 'serve' stays on, also the checks of the two flags when a file gives them.
    This is a TEST seam only: the product has no switch for the gate (no flag, no environment variable).
    A test file that says V15R5F_RULES = True runs with the real gate (tests/test_judges_v15r5f.py does, and it also
    proves the gate itself). The marketplace's own v15r5f gate (a named network other than local needs the Council
    signer, live or not) is the function _roa_market_before_v15r5e already puts aside for the older files."""
    if getattr(request.module, "V15R5F_RULES", False):
        yield
        return
    try:
        from roa.judges import __main__ as judges_cli
    except ImportError:  # a tree without the judges package (or without its libraries)
        yield
        return
    if hasattr(judges_cli, "_need_network_file"):  # a tree from before v15r5f has no such gate
        monkeypatch.setattr(judges_cli, "_need_network_file", lambda network_config: None)
    yield


@pytest.fixture(autouse=True)
def _roa_market_before_fixZ3(request, monkeypatch):
    """FIX-Z part 3 (finding Z3-1; an owner ruling) added one gate: a dispute or appeal
    verdict (and a late verdict on a held part dispute) names the FIVE senior judges who gave it (panel_answers), live and
    in every record a start replays. Older test files give dispute verdicts on their way to their own subject without
    them; they are left byte for byte as they were and run with that ONE gate put aside (Marketplace._need_panel_evidence
    does nothing). Panel answers that ARE given are still checked in full, live and at replay; the 5 tier-S panel the
    market asks for (FIX-T) stays on for every file.
    This is a TEST seam only: the product has no switch for the gate (no flag, no environment variable).
    A test file that says FIXZ3_RULES = True runs with the real gate (tests/test_merge_fixZ3_panel_evidence.py does)."""
    if getattr(request.module, "FIXZ3_RULES", False):
        yield
        return
    try:
        from roa.economy import market
    except ImportError:  # a tree without the market (or without its libraries)
        yield
        return
    if hasattr(market.Marketplace, "_need_panel_evidence"):  # a tree from before FIX-Z part 3 has no such gate
        monkeypatch.setattr(market.Marketplace, "_need_panel_evidence", lambda self, given: None)
    yield


# RELEASE MERGE 27 Nov (an owner ruling; operator, MERGE-NOTES 'fixtures'): the judges tests were written before the
# definitions rule J4 (no signed category decision = every category closed). In the merged tree that rule applies to
# them too. This fixture gives ONLY the judges test modules the same set-up the definitions tests use
# (tests/_eco_util.make_world): a decision opening the six categories, signed by a throwaway category signer, when the
# test did not pass one. It changes no rule and no production code; the definitions tests are not touched.
@pytest.fixture(autouse=True)
def _roa_judges_open_categories(request, monkeypatch):
    name = getattr(request.module, "__name__", "").rsplit(".", 1)[-1]
    # FIX-M: a merge test module that drives the judges' Host (s1c) opts in with ROA_JUDGES_OPEN_CATEGORIES = True
    if not (name.startswith("test_judges_") or getattr(request.module, "ROA_JUDGES_OPEN_CATEGORIES", False)):
        yield None
        return
    from roa.common.testing import throwaway_keypair
    from roa.economy import definitions as DEF
    from roa.economy import market as M
    from roa.economy import signed as S
    registry = throwaway_keypair()
    original = M.Marketplace.__init__

    def init(self, *args, **kwargs):
        if kwargs.get("category_decision") is None and kwargs.get("category_signer") is None and "netuid" in kwargs:
            decision = DEF.category_decision_record(
                kwargs["netuid"], registry.ss58_address, DEF.CATEGORIES, (),
                {c: DEF.checklist_for(c, "ab" * 32) for c in DEF.CATEGORIES}, "2026-11-01T00:00:00Z")
            kwargs["category_decision"] = S.seal(decision, S.DOMAIN_CATEGORIES, registry).to_dict()
            kwargs["category_signer"] = registry.ss58_address
        return original(self, *args, **kwargs)

    monkeypatch.setattr(M.Marketplace, "__init__", init)
    yield registry


# RELEASE MERGE 27 Nov (FIX-B2): plain helpers the judges test modules import (`from conftest import ...`).
# They move only the TEST clock or sign as the test's own parties; no rule is changed.
def j6_applications_closed(w, job_id):
    """DEFS J6 (a): a seeded or Entrant task takes applications for at least DESK_MIN_APPLY_HOURS (24 h) after the
    market's time of its post before its award. Move the test clock forward to exactly that moment (never back)."""
    from roa.economy import definitions as DEF
    from roa.economy import market as M
    job = w.market._jobs[job_id]
    start = job.registered_utc or job.record["posted_utc"]
    due = M.add_hours(start, DEF.DESK_MIN_APPLY_HOURS)
    if M._seconds_between(w.clock.now, due) > 0:
        w.clock.now = due
    return w.clock.now


def payer_accepts(w, job_id, poster="ann", accept_bp=None):
    """Owner ruling / DEFS two keys (an owner ruling): the customer's key. A judges verdict on a payer job is a
    mark only; the job is decided (and appealable, and paid) when the payer's acceptance is in too."""
    if accept_bp is None:
        return w.market.accept(w.acceptance(poster, job_id))
    return w.market.accept(w.acceptance(poster, job_id, accept_bp))
