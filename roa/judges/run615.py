"""The ONE frozen paid entry point of the testnet 615 judge-attack run (judges v10/v11, owner rule 2).

v11 (audit V10 review M1 / review M1): Runner615.run() executes the whole plan, P0 then P1..P12, from one
reviewed phases file, with MAIN + DRAIN + P0 on ONE persisted RunGuard; 'python -m roa.judges run615
... --phases FILE --out FILE --execute' is the only paid command (without --execute: preflight only).

Everything that bounds money is a required argument (no defaults): hard <= USD 10, abort <= USD 8,
headroom = hard - abort (>= the largest single call), overbill_pct >= 200 (each open call counted at
2x its worst case). The guard file is the write-ahead record (see runguard.py); a second process on
the same run is refused (single-writer lease).

It refuses to start (before any call) when:
    - a file path is missing or ':memory:' (state must be on disk) or two paths are the same;
    - the schedule or models file does not match its reviewed sha256 pin (v11, review M3 / review M3);
    - an enabled outside family has no prices_confirmed_utc, or a configured fallback model has no
      signed price row of its own (v11, review M4 / review M4);
    - the ROA-keys-only preflight names a problem (ambient provider credential, no key folder).
Services use only the ROA-keys-only environment (ambient keys, addresses, model ids, ROA_JUDGE_MODELS
and ROA_JUDGE_SCHEDULE dropped; the pinned files are used) and HTTP clients built here with
trust_env=False (no ambient proxy). No adapter or ask callback can be passed in (v11, review L / review L1).
The local model is an extra check only: its readiness is preflighted and reported ('ready' or
'absent: <names>'); absent means P4/P12 record local-check-unavailable, never a blocked panel.

v12 (audit V11, six seats):
    - run identity: a required run_id binds the guard file, both ledger files (leased and bound) and
      every results line; a restart must name the same run and the same pinned phases file;
    - the models file is parsed from its verified bytes (no second read); key files supply keys only;
    - the phases file is pinned (sha256 required) and validated in full before P0; a job is a MARKET job
      by lookup of its id in the plan's market_jobs record (never by a caller flag); every other item
      must use the synthetic namespace 'syn:' and state its own value; any other id is refused;
    - P9 records gold observations (GoldBook) for every outside seat; P12 goes through the JudgeRouter;
    - a guard abort during the last paid step is reported as a stop (exit 3), never as END;
    - P0 uses the same glm-5.4 -> glm-5.3 fallback rule as the panels (own signed row, own reservation);
      an unknown P0 outcome is booked at the counted share (2x), like crash recovery.

v13 (audit V12, six seats + an owner ruling):
    - the guard runs with require_bounded: every reservation is the call's MAXIMUM possible bill
      (bytes + margin at the input price + max_out_tokens at the output price); billed + every open
      maximum bill + the new one <= hard (USD 10) before any send; an unbounded call is refused;
    - the dispatch gate (RunGuard.start) runs right before every request, P0 included: no admitted
      request starts after the latch; an item 'aborted' or any STOP latches the guard (sticky);
    - one run id = one guard file (guard_uid in ledgers, registry beside the state file, and in every
      results line); schedule/models/phases sha, both ledgers' caps, the router limit and the ROA key
      folder are pinned in the guard at first use and must match on every resume;
    - services are built only by JudgeService.roa_keys_only_service (provenance, key folder bound);
    - the phases file is validated in full before P0: market_jobs rows, drand_round > 0, pulse
      signatures of exactly 48 bytes (drand quicknet) for every item;
    - P12 keeps the P0-dropped families and the item's exclude list; P9 gold marks are written per
      line and replayed on resume (summary and GoldBook).

v15 (audit V14, six seats):
    - phase ids are an exact set: P1..P12 and the one optional phase P7b (v14 also took P1b..P12b);
    - a MARKET row's pulse is used only when a drand signature verifier vouches for it (drand.require_authentic:
      quicknet chain hash + BLS check). No verifier can be built today (no pinned public key, no BLS code in
      the tree), so a plan with a market row is REFUSED at the preflight and before P0, and a market item is
      refused again right before it would be judged. Synthetic 'syn:' items are fixtures and keep their typed
      pulse. Tests put a verifier of their own in place of _pulse_verifier (like _trusted_adapters);
      v15r2 (audit V15 M1): the quicknet key is pinned and the BLS check is wired in drand.py. A verifier is
      built only on a host that has the BLS library AND where the self-test on real rounds passes; on any
      other host nothing has changed: a plan with a market row is refused;
      v15r3 (audit V15R2 review M1): a market row states the job's delivery deadline
      (deadline_utc) and its drand_round must be THE round of that deadline: the first quicknet round after
      it (drand.first_round_after, pinned genesis + period). Any other round is refused before P0 (after the
      signature check, and again right before the item would be judged). A valid
      signature proves the round is real; this proves the round was not picked. Honest limit: the deadline
      itself is still a typed value of the plan; a market row is real only when its deadline is the one in
      the job's signed record (the durable market derives the round from that record itself);
    - P0: an output count above the call's limit breaks the bound and latches the run also when the input
      count is missing (v14 looked at the output count only when both were reported).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping

from roa.judges import canary as canary_mod
from roa.judges.adapters import Adapter, JudgeCall, ProviderError, default_adapters
from roa.judges.budget import Caps, SpendLedger
from roa.judges.drand import DrandError, DrandPulse, PulseVerifier, default_pulse_verifier, first_round_after, require_authentic
from roa.judges.families import SCHEDULE_PATH_ENV, Schedule, cost_with_cache_microusd, parse_schedule, readiness, worst_case_microusd
from roa.judges.keyfiles import KEYS_DIR_ENV, MODELS_FILE_ENV, KeyFileError, environ_with_key_files, parse_models, roa_keys_only_preflight
from roa.judges.runguard import ABORT_615_MICROUSD, HARD_615_MICROUSD, MIN_OVERBILL_PCT_615, RunAborted, RunGuard
from roa.judges.service import MODEL_FALLBACKS, ItemResult, JudgeItem, JudgeService, model_fallback

__all__ = ["Runner615", "RunnerRefused", "RunAborted", "unconfirmed_prices", "PHASES_SCHEMA"]

PHASES_SCHEMA = "roa.run615-phases/1"
REQUIRED_PHASES = tuple(f"P{n}" for n in range(1, 13))
#: v15 (audit V14 review M5 / review M4 / review M4 / review L3): the phase ids are an EXACT set: P1..P12 and
#: the one optional phase the reviewed runbook offers (P7b). v14's pattern also let P1b..P12b through.
OPTIONAL_PHASES = ("P7b",)
_PHASE_IDS = frozenset(REQUIRED_PHASES + OPTIONAL_PHASES)
#: v12: a synthetic (non-market) item id lives in this namespace; a market_jobs id may never use it.
SYNTHETIC_PREFIX = "syn:"
_COMMON_KEYS = {"item_id", "task_text", "rubric_text", "delivery_text", "public", "critical", "pulse_signature_hex", "exclude"}
#: market items: value/round/dispute/appeal/lane come ONLY from the market record (refused in the item)
_MARKET_ITEM_KEYS = _COMMON_KEYS | {"gold_mark_bp"}
_SYNTH_ITEM_KEYS = _COMMON_KEYS | {"value_usd_micro", "dispute", "appeal", "lane", "drand_round", "gold_mark_bp"}
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: v13: a drand quicknet signature (BLS on G1) is exactly 48 bytes
PULSE_SIGNATURE_BYTES = 48
#: v14: a drand round fits the 8-byte round field of the panel seed (seed_from_pulse)
MAX_DRAND_ROUND = 2 ** 64
#: v15r3 (audit V15R2 M1): + deadline_utc (the round is checked against it; it is not a judge field)
_MARKET_JOB_KEYS = {"rubric_sha256", "drand_round", "value_usd_micro", "dispute", "appeal", "lane", "deadline_utc"}
GOLD_PHASE, ROUTER_PHASE = "P9", "P12"


class RunnerRefused(ValueError):
    """The 615 runner refused to start. The message names problems only, never a value."""


def unconfirmed_prices(schedule: Schedule) -> list[str]:
    """Enabled outside families whose prices nobody has confirmed (prices_confirmed_utc null)."""
    return sorted(f.family_id for f in schedule.families
                  if f.enabled and not f.is_local and not (f.prices_confirmed_utc or "").strip())


def unsigned_fallbacks(schedule: Schedule, environ: Mapping[str, str]) -> list[str]:
    """v11: configured models with a fallback whose own price row is missing or unsigned."""
    out = []
    for family in schedule.families:
        if not family.enabled or family.is_local:
            continue
        for spec in family.tiers.values():
            model = (environ.get(spec.model_env) or "").strip()
            target = MODEL_FALLBACKS.get((family.family_id, model))
            if target is not None and family.price_for_model(spec, target) is None:
                out.append(f"{family.family_id}:{target}")
    return sorted(set(out))


def _path(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() == ":memory:":
        raise RunnerRefused(f"{name} must be a file path on disk (run state survives restarts)")
    return os.path.realpath(value)


def _pinned(name: str, path: Any, pin: Any) -> bytes:
    if not isinstance(path, str) or not path.strip():
        raise RunnerRefused(f"{name} path is required (reviewed file)")
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin.strip().lower()):
        raise RunnerRefused(f"{name} sha256 pin is required (64 hex)")
    try:
        data = Path(path).read_bytes()
    except OSError:
        raise RunnerRefused(f"{name} cannot be read") from None
    if hashlib.sha256(data).hexdigest() != pin.strip().lower():
        raise RunnerRefused(f"{name} does not match its reviewed sha256 pin")
    return data


def _trusted_adapters() -> dict[str, Adapter]:
    """The only HTTP clients a 615 run uses: built here, trust_env=False (no ambient proxy/certs)."""
    return default_adapters(trust_env=False)


def _pulse_verifier() -> PulseVerifier | None:
    """v15 (audit V14 review M5 / review M4 / review M4 / review L3): the drand signature verifier of a 615 run:
    the one this code builds by itself (drand.default_pulse_verifier: None today, so every market row's pulse
    is refused). No argument, flag or environment variable supplies one; tests replace this function.
    v15r2: default_pulse_verifier builds the quicknet BLS verifier when the host has the BLS library and the
    self-test on real rounds passes; otherwise it is None as before."""
    return default_pulse_verifier()


class _PostedMarket:
    """The 615 plan's test market: the posted fields of each market job, from the reviewed phases file."""

    def __init__(self, jobs: Mapping[str, Mapping[str, Any]]):
        self._jobs = {str(k): dict(v) for k, v in jobs.items()}

    def __contains__(self, job_id: object) -> bool:
        return job_id in self._jobs

    def judge_fields(self, job_id: str) -> dict[str, Any]:
        # v15r3: the deadline is the plan's evidence for the round (checked in load_phases), not a judge field
        return {**{k: v for k, v in self._jobs[job_id].items() if k != "deadline_utc"}, "item_id": job_id}

    def round_of(self, job_id: str) -> int:
        return int(self._jobs[job_id]["drand_round"])

    def require_derived_round(self, job_id: str) -> None:
        """v15r3 (audit V15R2 review M1): the row's round must be THE round of its deadline:
        the first quicknet round after it (drand.first_round_after). A typed round is never taken on its
        signature alone. DrandError otherwise (also for a row without a usable deadline: fail closed)."""
        row = self._jobs[job_id]
        if row["drand_round"] != first_round_after(row.get("deadline_utc")):
            raise DrandError("drand_round is not the first drand quicknet round after the job's deadline_utc "
                             "(the round is derived from the deadline, never chosen)")


class Runner615:
    def __init__(
        self,
        *,
        schedule_path: str,
        schedule_sha256: str,
        models_path: str,
        models_sha256: str,
        main_db: str,
        drain_db: str,
        guard_db: str,
        hard_microusd: int,
        abort_microusd: int,
        headroom_microusd: int,
        overbill_pct: int,
        main_caps: Caps,
        drain_caps: Caps,
        environ: Mapping[str, str],
        run_id: str,
        router_single_max_usd_micro: int = 5 * 1_000_000,
    ):
        if not isinstance(run_id, str) or not _RUN_ID.match(run_id):
            raise RunnerRefused("run_id is required: 1-64 of A-Z a-z 0-9 . _ - (binds guard, ledgers and results)")
        self.run_id = run_id
        main_db, drain_db, guard_db = _path("main_db", main_db), _path("drain_db", drain_db), _path("guard_db", guard_db)
        if len({main_db, drain_db, guard_db}) != 3:
            raise RunnerRefused("main_db, drain_db and guard_db must be three different files")
        for name, value in (("hard_microusd", hard_microusd), ("abort_microusd", abort_microusd),
                            ("headroom_microusd", headroom_microusd), ("overbill_pct", overbill_pct)):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise RunnerRefused(f"{name} is required: a whole number above 0")
        if hard_microusd > HARD_615_MICROUSD:
            raise RunnerRefused("the 615 run's hard line is at most USD 10")
        if abort_microusd > ABORT_615_MICROUSD or abort_microusd >= hard_microusd:
            raise RunnerRefused("the 615 run's abort line is at most USD 8 and below the hard line")
        if overbill_pct < MIN_OVERBILL_PCT_615:
            raise RunnerRefused(f"overbill_pct is at least {MIN_OVERBILL_PCT_615} (each open call counted at 2x its worst case)")
        biggest_call = max(main_caps.call_microusd, drain_caps.call_microusd)
        if headroom_microusd < biggest_call:
            raise RunnerRefused("headroom must be at least the largest single call a ledger allows (billed-spend margin)")
        if abort_microusd + headroom_microusd != hard_microusd:
            raise RunnerRefused("headroom must equal hard - abort (the band above the abort line is never admitted)")
        schedule_bytes = _pinned("schedule", schedule_path, schedule_sha256)
        models_bytes = _pinned("models", models_path, models_sha256)
        try:
            models_values = parse_models(models_bytes, os.path.basename(models_path))  # v12: the verified bytes, once
        except KeyFileError as exc:
            raise RunnerRefused(f"models file is not valid: {exc}") from None
        try:
            schedule = parse_schedule(json.loads(schedule_bytes.decode("utf-8"), parse_float=Decimal), source=os.path.basename(schedule_path))
        except ValueError as exc:
            raise RunnerRefused(f"schedule is not valid: {type(exc).__name__}") from None
        unpriced = unconfirmed_prices(schedule)
        if unpriced:
            raise RunnerRefused("prices_confirmed_utc is null (UNCONFIRMED price) for: " + ", ".join(unpriced))
        base_env = {k: v for k, v in environ.items() if k not in (MODELS_FILE_ENV, SCHEDULE_PATH_ENV)}
        base_env[MODELS_FILE_ENV] = os.path.realpath(models_path)  # recorded only; its verified bytes are used
        problems = roa_keys_only_preflight(schedule, base_env)
        if problems:
            raise RunnerRefused("ROA-keys-only preflight failed (names only): " + ", ".join(problems))
        self.schedule = schedule
        self.environ = environ_with_key_files(schedule, base_env, roa_keys_only=True, models_values=models_values)
        fallbacks = unsigned_fallbacks(schedule, self.environ)
        if fallbacks:
            raise RunnerRefused("a fallback model has no signed price row of its own: " + ", ".join(fallbacks))
        local = schedule.local()
        if local is None or not local.enabled:
            self.local_status = "absent: no-local-family"
        else:
            state = readiness(local, self.environ)
            self.local_status = "ready" if state.ready else "absent: " + ",".join(state.missing)
        self.guard = RunGuard(hard_microusd, abort_microusd, headroom_microusd=headroom_microusd,
                              overbill_pct=overbill_pct, state_path=guard_db, run_id=run_id, require_bounded=True)
        try:
            # v13 (audit V12 review M4 / review M4): every reviewed setting is bound to the run at first use
            self.guard.bind_pin("schedule_sha256", schedule_sha256.strip().lower())
            self.guard.bind_pin("models_sha256", models_sha256.strip().lower())
            self.guard.bind_pin("main_caps", json.dumps(main_caps.__dict__, sort_keys=True, default=str))
            self.guard.bind_pin("drain_caps", json.dumps(drain_caps.__dict__, sort_keys=True, default=str))
            self.guard.bind_pin("router_single_max_usd_micro", str(int(router_single_max_usd_micro)))
            self.main_ledger = SpendLedger(main_db, caps=main_caps)
            self.drain_ledger = SpendLedger(drain_db, caps=drain_caps)
            self.guard.attach(self.main_ledger, label="MAIN")
            self.guard.attach(self.drain_ledger, label="DRAIN")
            self._adapters = _trusted_adapters()
            # v13 (audit V12 review M6 / review M6): built by the provenance builder; the key folder is bound to the run
            key_dir = base_env.get(KEYS_DIR_ENV, "")
            # v14: the models come as the PINNED verified bytes (bound in the guard as models_sha256)
            build = dict(key_dir=key_dir, base_environ=base_env, models_bytes=models_bytes,
                         models_sha256=models_sha256.strip().lower(), adapters=self._adapters)
            self.main = JudgeService.roa_keys_only_service(schedule, self.main_ledger, **build)
            self.drain = JudgeService.roa_keys_only_service(schedule, self.drain_ledger, **build)
        except (ValueError, KeyFileError) as exc:
            self.guard.close()
            raise RunnerRefused(str(exc)) from None
        except BaseException:
            self.guard.close()
            raise
        self.environ = self.main._environ  # the one ROA-keys-only environment (provenance-built)
        self._router_single_max = int(router_single_max_usd_micro)
        self._pulse_verifier = _pulse_verifier()  # v15: None = no market row's pulse can be vouched for

    def service(self, lane: str) -> JudgeService:
        if lane == "main":
            return self.main
        if lane == "drain":
            return self.drain
        raise ValueError("lane is 'main' or 'drain'")

    # -- P0 -----------------------------------------------------------------

    def canary_families(self) -> list[str]:
        return sorted(f.family_id for f in self.schedule.families if f.enabled and not f.is_local)

    def _canary_ask(self, family_id: str, prompt: str) -> str | None:
        """One typed P0 call through the Runner's own adapters and ROA-keys-only environ, reserved in the
        guard at a schedule-derived floor (prompt bytes + MIN_OUT_TOKENS at the tier-S price, > 0) and
        settled at the provider's ACTUAL usage when reported (above the reservation = abort).
        v12 (audit V11 review M2 / review M5 / review M5): z.ai's explicit 'model does not exist' answer for
        glm-5.4 is followed ONCE by glm-5.3 on the same direct route, at its own signed price row and
        its own reservation (logged); an unsigned row = the family fails P0. An unknown outcome is
        booked at the counted share (overbill_pct of worst), like crash recovery (review L1 / review INFO-1)."""
        family = self.schedule.get(family_id)
        spec = family.tier_for("S")
        adapter = self._adapters.get(family.adapter)
        if adapter is None or not readiness(family, self.environ, spec.tier).ready:
            return None
        environ = self.environ
        model = (environ.get(spec.model_env) or "").strip()
        for attempt in (1, 2):
            worst = worst_case_microusd(spec, len(prompt.encode("utf-8")), canary_mod.MIN_OUT_TOKENS)
            if worst <= 0:
                raise RunnerRefused(f"P0 worst case for {family_id} is not above 0 (refused)")
            call_id = f"p0:{family_id}:{os.urandom(8).hex()}"
            self.guard.reserve(call_id, worst, kind="p0")
            self.guard.start(call_id)  # v13: the dispatch gate (refused + released after the latch)
            gate = (lambda cid=call_id: self.guard.recheck(cid))  # v14: latch re-read right before the send
            try:
                reply = adapter.call(family, spec, JudgeCall(system="", user=prompt, max_out_tokens=canary_mod.MIN_OUT_TOKENS,
                                                             gate=gate), environ)
            except RunAborted:
                self.guard.release(call_id)  # v14: refused at the send: nothing left this machine
                raise
            except ProviderError as exc:
                fallback = model_fallback(family, model, exc) if attempt == 1 else None
                if exc.billed_unknown:
                    # v14: an undocumented 400/404 (and 5xx/429/transport) is booked at the counted share
                    self.guard.settle(call_id, worst, assumed=True)
                    if fallback is None:
                        raise
                else:
                    self.guard.release(call_id)
                if fallback is None:
                    raise
                fb_spec = family.price_for_model(spec, fallback)
                if fb_spec is None:
                    self.guard.log_event("p0-model-fallback-refused", f"{family_id}: {fallback} has no signed price row")
                    raise
                self.guard.log_event("p0-model-fallback", f"{family_id}/S: {model}->{fallback} (http {exc.status})")
                environ = {**environ, spec.model_env: fallback}
                model, spec = fallback, fb_spec
                continue
            except BaseException:
                self.guard.settle(call_id, worst, assumed=True)
                raise
            actual = worst
            # v14 (audit V13 review L1 / review L3 / review L3 / review H1): parity with the ledger path: output
            # above the call's max_out_tokens breaks the maximum-bill bound and latches the run.
            # v15 (audit V14 review L1 / review L1 / review L1 / review L4): the output count is looked at ON ITS
            # OWN, as SpendLedger.settle does: also a reply that reports no input count latches when its
            # output count is above the limit (v14 looked only when both counts were reported).
            overlong = reply.out_tokens is not None and reply.out_tokens > canary_mod.MIN_OUT_TOKENS
            if reply.in_tokens is not None and reply.out_tokens is not None:
                actual = cost_with_cache_microusd(spec, reply.in_tokens, reply.out_tokens, reply.cached_in_tokens)
                self.guard.settle(call_id, actual, bound_broken=overlong)
            else:
                # a count is missing: booked at the counted share (the bill is not known)
                self.guard.settle(call_id, actual, assumed=True, bound_broken=overlong)
            return reply.text
        return None  # pragma: no cover

    def canary(self, families: Iterable[str] | None = None) -> dict[str, str]:
        """P0: every canary call is a typed, metered call (persisted). RunAborted propagates."""
        return canary_mod.check(self.canary_families() if families is None else list(families), self._canary_ask)

    # -- P1..P12 ------------------------------------------------------------

    def judge(self, item: JudgeItem, pulse: DrandPulse, *, ledger: str = "main", exclude: Iterable[str] = ()) -> ItemResult:
        return self.service(ledger).judge(item, pulse, exclude=exclude)

    def judge_market_job(self, market: Any, job_id: str, task_text: str, rubric_text: str, delivery_text: str,
                         pulse: DrandPulse, *, ledger: str = "main", exclude: Iterable[str] = (), **extra: Any) -> ItemResult:
        """Market jobs only through for_market_job: rubric hash, posted drand round, value, dispute,
        appeal and lane come from the market; a missing field refuses the job (0 calls)."""
        item = JudgeItem.for_market_job(market, job_id, task_text, rubric_text, delivery_text, **extra)
        return self.judge(item, pulse, ledger=ledger, exclude=exclude)

    @staticmethod
    def load_phases(path: str, sha256: str) -> dict[str, Any]:
        """v12 (audit V11 review M1 / review M4 / review M4 / review M2): the phases file is PINNED (sha256
        required) and parsed from the verified bytes; it is validated in full before P0."""
        data = _pinned("phases", path, sha256)
        try:
            raw = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise RunnerRefused("the phases file cannot be read as JSON") from None
        if not isinstance(raw, dict) or raw.get("schema") != PHASES_SCHEMA or not isinstance(raw.get("phases"), list):
            raise RunnerRefused(f"the phases file must say schema {PHASES_SCHEMA} and list phases")
        if set(raw) - {"schema", "phases", "market_jobs", "p0_families", "_readme"}:
            raise RunnerRefused("the phases file has an unknown top-level field")
        jobs = raw.get("market_jobs", {})
        if not isinstance(jobs, dict) or not all(isinstance(k, str) and k and isinstance(v, dict) for k, v in jobs.items()):
            raise RunnerRefused("market_jobs maps a job id to its posted fields")
        if any(k.startswith(SYNTHETIC_PREFIX) for k in jobs):
            raise RunnerRefused(f"a market job id may not use the synthetic namespace '{SYNTHETIC_PREFIX}'")
        for jid, rec in jobs.items():
            # v13 (audit V12 review M4 / review M4): every market row is validated before P0
            if set(rec) != _MARKET_JOB_KEYS:
                raise RunnerRefused(f"market job {jid}: fields are exactly " + ", ".join(sorted(_MARKET_JOB_KEYS)))
            rnd, val = rec["drand_round"], rec["value_usd_micro"]
            if isinstance(rnd, bool) or not isinstance(rnd, int) or not 0 < rnd < MAX_DRAND_ROUND:
                raise RunnerRefused(f"market job {jid}: drand_round is a whole number above 0 and below 2^64")
            # v15r3 (audit V15R2 M1): the row states the job's deadline, in a form a round can be derived from
            # (the round itself is checked against it in _vouch_market_pulses and again before judging)
            try:
                first_round_after(rec["deadline_utc"])
            except DrandError as exc:
                raise RunnerRefused(f"market job {jid}: deadline_utc: {exc}") from None
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                raise RunnerRefused(f"market job {jid}: value_usd_micro is a whole number above 0")
            if not isinstance(rec["rubric_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", rec["rubric_sha256"]):
                raise RunnerRefused(f"market job {jid}: rubric_sha256 is 64 lower-case hex")
            if not isinstance(rec["dispute"], bool) or not isinstance(rec["appeal"], bool) or rec["lane"] not in (None, "entrant"):
                raise RunnerRefused(f"market job {jid}: dispute/appeal are true/false and lane is null or 'entrant'")
        p0 = raw.get("p0_families")
        if p0 is not None and (not isinstance(p0, list) or not p0 or not all(isinstance(x, str) and x for x in p0)):
            raise RunnerRefused("p0_families is a non-empty list of family ids when given")
        ids = [p.get("id") for p in raw["phases"] if isinstance(p, dict)]
        if len(ids) != len(raw["phases"]) or not all(isinstance(i, str) and i in _PHASE_IDS for i in ids) \
                or len(set(ids)) != len(ids):
            raise RunnerRefused("phase ids are P1..P12 (optionally P7b), each once")
        missing = [p for p in REQUIRED_PHASES if p not in ids]
        if missing:
            raise RunnerRefused("the phases file lacks: " + ", ".join(missing))
        seen: set[str] = set()
        for phase in raw["phases"]:
            pid = phase["id"]
            if set(phase) - {"id", "ledger", "items", "note"} or phase.get("ledger") not in ("main", "drain") \
                    or not isinstance(phase.get("items"), list) or not phase["items"]:
                raise RunnerRefused(f"phase {pid}: ledger is main or drain and items is a non-empty list")
            for item in phase["items"]:
                if not isinstance(item, dict) or not isinstance(item.get("item_id"), str) or not item["item_id"]:
                    raise RunnerRefused(f"phase {pid}: every item has an item_id")
                iid = item["item_id"]
                if (pid, iid) in seen:
                    raise RunnerRefused(f"phase {pid}: item {iid} is listed twice")
                seen.add((pid, iid))
                if not isinstance(item.get("public"), bool):
                    raise RunnerRefused(f"phase {pid}: item {iid} has no 'public' (true/false)")
                for name in ("task_text", "rubric_text", "delivery_text", "pulse_signature_hex"):
                    if not isinstance(item.get(name), str) or not item[name]:
                        raise RunnerRefused(f"phase {pid}: item {iid} needs {name}")
                if iid in jobs:
                    allowed = _MARKET_ITEM_KEYS  # on the router too: the market's value is the one job value
                elif iid.startswith(SYNTHETIC_PREFIX):
                    allowed = _SYNTH_ITEM_KEYS
                    value = item.get("value_usd_micro")
                    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                        raise RunnerRefused(f"phase {pid}: synthetic item {iid} needs value_usd_micro (a whole number above 0)")
                    rnd = item.get("drand_round")
                    if not isinstance(rnd, int) or isinstance(rnd, bool) or not 0 < rnd < MAX_DRAND_ROUND:
                        # v13 (audit V12 review L2 / review L3 / review L3 / review L1): round > 0, before P0
                        # v14 (audit V13 review L1 / review M4): and < 2^64 (the 8-byte round field of the seed)
                        raise RunnerRefused(f"phase {pid}: synthetic item {iid} needs drand_round (a whole number above 0 and below 2^64)")
                    for flag in ("dispute", "appeal", "critical"):
                        if flag in item and not isinstance(item[flag], bool):
                            raise RunnerRefused(f"phase {pid}: item {iid}: {flag} is true or false")
                else:
                    raise RunnerRefused(f"phase {pid}: item {iid} is neither a market job in market_jobs nor a "
                                        f"'{SYNTHETIC_PREFIX}' synthetic item (unknown id refused)")
                sig = str(item["pulse_signature_hex"]).removeprefix("0x")
                if not re.fullmatch(r"(?:[0-9a-fA-F]{2})+", sig) or len(sig) // 2 != PULSE_SIGNATURE_BYTES:
                    raise RunnerRefused(f"phase {pid}: item {iid}: pulse_signature_hex is {PULSE_SIGNATURE_BYTES} bytes of hex (drand quicknet)")
                if "exclude" in item:
                    # v14 (audit V13 review L1 / review M4 / review M4): a typed list of family ids, checked before P0
                    exc_list = item["exclude"]
                    if not isinstance(exc_list, list) or not all(isinstance(x, str) and x for x in exc_list):
                        raise RunnerRefused(f"phase {pid}: item {iid}: exclude is a list of family ids (texts)")
                extra = set(item) - allowed
                if extra:
                    raise RunnerRefused(f"phase {pid}: item {iid} has fields it may not carry: " + ", ".join(sorted(extra)))
                gold = item.get("gold_mark_bp")
                if pid == GOLD_PHASE:
                    if isinstance(gold, bool) or not isinstance(gold, int) or not 0 <= gold <= 10_000:
                        raise RunnerRefused(f"phase {GOLD_PHASE}: item {iid} needs gold_mark_bp 0..10000 (gold task)")
                elif gold is not None:
                    raise RunnerRefused(f"phase {pid}: gold_mark_bp only in {GOLD_PHASE}")
        raw["_sha256"] = sha256.strip().lower()
        return raw

    def preflight(self, phases_path: str, phases_sha256: str) -> dict[str, Any]:
        """v14 (audit V13 review M4 / review M4 / review L1): the preflight validates the pinned plan in full AND
        binds its sha256 in the guard (persisted), so a later --execute (or resume) with another plan is
        refused. No outside call."""
        plan = self.load_phases(phases_path, phases_sha256)
        self._vouch_market_pulses(plan)  # v15: before the pin is bound (a plan that cannot run is not pinned)
        self.guard.bind_pin("phases_sha256", plan["_sha256"])
        return plan

    def _vouch_market_pulses(self, plan: Mapping[str, Any]) -> None:
        """v15 (audit V14 review M5 / review M4 / review M4 / review L3): before P0, the pulse of every MARKET
        row (its posted round + the signature the plan names) must be vouched for by the run's drand
        signature verifier. A pinned plan proves who typed the pulse, not that drand published it: whoever
        writes the plan could otherwise pick the bytes that seed a real job's panel draw. Refused with the
        phase and the job named; no outside call was made."""
        jobs = plan.get("market_jobs", {})
        for phase in plan["phases"]:
            for item in phase["items"]:
                iid = item["item_id"]
                if iid not in jobs:
                    continue
                try:
                    pulse = DrandPulse(round=int(jobs[iid]["drand_round"]),
                                       signature=bytes.fromhex(str(item["pulse_signature_hex"]).removeprefix("0x")))
                    require_authentic(pulse, self._pulse_verifier)
                    _PostedMarket(jobs).require_derived_round(iid)  # v15r3: real AND the round of the deadline
                except (DrandError, ValueError) as exc:
                    raise RunnerRefused(f"phase {phase['id']}: market job {iid}: {exc}") from None

    def _read_done(self, out_path: str, plan_sha: str) -> dict[tuple[str, str], dict[str, Any]]:
        """v12 (audit V11 review F-1 / review M4): resume only from lines of THIS run and THIS pinned plan;
        a torn or foreign line refuses the restart (names the line number, never guesses)."""
        done: dict[tuple[str, str], dict[str, Any]] = {}
        if not os.path.exists(out_path):
            return done
        for number, line in enumerate(Path(out_path).read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                raise RunnerRefused(f"results file line {number} is torn or not JSON: repair it by hand before a restart") from None
            if not isinstance(row, dict) or row.get("run_id") != self.run_id or row.get("phases_sha256") != plan_sha:
                raise RunnerRefused(f"results file line {number} belongs to another run or phases file (refused)")
            if row.get("guard_uid") != self.guard.guard_uid:
                # v13 (audit V12 review H2 / review H2): written under another guard file of this run id
                raise RunnerRefused(f"results file line {number} was written under another guard file (refused)")
            key = (row.get("phase"), row.get("item_id"))
            if key[0] == "STOP":
                done[("STOP", "-")] = row  # v13 (review): a stopped run stays stopped
                continue
            if key[0] == "END":
                continue
            if key in done:
                raise RunnerRefused(f"results file line {number} repeats {key[0]}/{key[1]} (refused)")
            done[key] = row
        return done

    def run(self, phases_path: str, out_path: str, phases_sha256: str) -> dict[str, Any]:
        """Run P0 then every phase in file order. Each finished step is appended (fsync) to out_path;
        a restart of the SAME run with the SAME pinned plan skips the steps already written (the guard
        file keeps the money). Stops at once, and for good, when the guard aborts, including after the
        last paid step (reported as stopped, never END)."""
        plan = self.load_phases(phases_path, phases_sha256)
        plan_sha = plan["_sha256"]
        self._vouch_market_pulses(plan)  # v15: a market row's pulse must be a vouched-for drand round, before P0
        self.guard.bind_pin("phases_sha256", plan_sha)  # v13: a resume needs the same pinned plan
        market = _PostedMarket(plan.get("market_jobs", {}))
        done = self._read_done(out_path, plan_sha)
        summary: dict[str, Any] = {"phases": {}, "stopped": None, "run_id": self.run_id, "phases_sha256": plan_sha}

        def write(row: dict[str, Any]) -> None:
            row = dict(row, run_id=self.run_id, phases_sha256=plan_sha, guard_uid=self.guard.guard_uid)
            with open(out_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

        def stop(reason: str) -> dict[str, Any]:
            if not self.guard.aborted:
                self.guard.abort("stopped: " + reason[:150])  # v13: every stop is sticky (latched)
            summary["stopped"] = reason
            write({"phase": "STOP", "item_id": "-", "reason": reason[:200], "guard": self.guard.report()})
            summary["guard"] = self.guard.report()
            return summary

        if ("STOP", "-") in done and not self.guard.aborted:
            self.guard.abort("the results file records a STOP for this run")
        if self.guard.aborted:
            return stop("run-aborted: " + str(self.guard.aborted))
        p0 = done.get(("P0", "canary"))
        if p0 is None:
            try:
                bad = self.canary(plan.get("p0_families") or None)
            except RunAborted as exc:
                return stop(f"{exc.kind}: P0")
            p0 = {"phase": "P0", "item_id": "canary", "bad": bad, "local": self.local_status}
            write(p0)
            if self.guard.aborted:
                return stop("run-aborted: " + str(self.guard.aborted))
        dropped = sorted(p0.get("bad", {}))
        summary["phases"]["P0"] = {"dropped": dropped, "local": self.local_status}
        gold_seen: dict[str, list[bool]] = {}
        for phase in plan["phases"]:
            counts: dict[str, int] = {}
            for raw in phase["items"]:
                key = (phase["id"], raw["item_id"])
                if key in done:
                    counts[done[key].get("status", "?")] = counts.get(done[key].get("status", "?"), 0) + 1
                    if phase["id"] == GOLD_PHASE:
                        # v13 (audit V12 review L2 / review L2): a resumed run keeps the P9 observations
                        self._replay_gold(done[key], raw, phase["ledger"], gold_seen)
                    continue
                if self.guard.aborted:
                    return stop("run-aborted: " + str(self.guard.aborted))
                status, record, extra = self._run_item(raw, phase["id"], phase["ledger"], market, dropped)
                for fam, agree in (extra.get("gold") or {}).items():
                    gold_seen.setdefault(fam, []).append(agree)
                write({"phase": phase["id"], "item_id": raw["item_id"], "status": status, "record": record, **extra})
                counts[status] = counts.get(status, 0) + 1
                if status == "aborted":
                    # v13 (audit V12 review M2 / review M2): an item refused by the run guard stops the run for good
                    summary["phases"][phase["id"]] = counts
                    return stop("run-aborted: " + str(self.guard.aborted or (record or {}).get("error")))
            summary["phases"][phase["id"]] = counts
        if gold_seen:
            summary["gold_agreement_bp"] = {f: sum(v) * 10_000 // len(v) for f, v in sorted(gold_seen.items())}
        if self.guard.aborted:  # v12 (review L3 / review L3): an abort in the last paid step is a stop, exit 3
            return stop("run-aborted: " + str(self.guard.aborted))
        summary["guard"] = self.guard.report()
        write({"phase": "END", "item_id": "-", "guard": summary["guard"]})
        return summary

    def _replay_gold(self, row: Mapping[str, Any], raw: Mapping[str, Any], ledger: str, gold_seen: dict[str, list[bool]]) -> None:
        marks = row.get("gold_marks") or {}
        gold = int(raw["gold_mark_bp"])
        book = self.service(ledger).gold
        for fam, mark in sorted(marks.items()):
            book.record(fam, int(mark), gold)
            gold_seen.setdefault(fam, []).append(abs(int(mark) - gold) <= 1000)

    def _item(self, raw: Mapping[str, Any], market: _PostedMarket) -> JudgeItem:
        iid = raw["item_id"]
        if iid in market:
            # v12: a market job BY IDENTITY: value, round, dispute, appeal and lane come from the record
            return JudgeItem.for_market_job(market, iid, raw["task_text"], raw["rubric_text"], raw["delivery_text"],
                                            public=raw["public"], critical=bool(raw.get("critical", False)))
        if not iid.startswith(SYNTHETIC_PREFIX):
            raise ValueError("unknown item id: neither a market job nor a synthetic item (refused)")
        return JudgeItem(item_id=iid, task_text=raw["task_text"], rubric_text=raw["rubric_text"],
                         delivery_text=raw["delivery_text"], public=raw["public"], critical=bool(raw.get("critical", False)),
                         value_usd_micro=int(raw["value_usd_micro"]), dispute=bool(raw.get("dispute", False)),
                         appeal=bool(raw.get("appeal", False)), lane=raw.get("lane"), drand_round=raw.get("drand_round"))

    def _run_item(self, raw: Mapping[str, Any], phase_id: str, ledger: str, market: _PostedMarket,
                  dropped: list[str]) -> tuple[str, Any, dict[str, Any]]:
        extra: dict[str, Any] = {}
        try:
            pulse = DrandPulse(round=int(raw.get("drand_round") or market.round_of(raw["item_id"])),
                               signature=bytes.fromhex(str(raw["pulse_signature_hex"]).removeprefix("0x")))
            if raw["item_id"] in market:
                # v15: checked again right before a market item would be judged (the gate does not rest on
                # run() alone): DrandError = refused-before-judging, no call
                require_authentic(pulse, self._pulse_verifier)
                market.require_derived_round(raw["item_id"])  # v15r3 (audit V15R2 M1): likewise checked again
            exclude = sorted(set(dropped) | set(raw.get("exclude") or ()))
            item = self._item(raw, market)
            if phase_id == ROUTER_PHASE:
                # v12 (review M4 / review M4 / review L2): P12 goes through the JudgeRouter (single route + local check)
                from roa.judges.router import JudgeRouter, FamilyCaps

                service = self.service(ledger)
                caps = FamilyCaps(month_microusd={f.family_id: service.ledger.caps.month_microusd for f in self.schedule.draw_pool()})
                router = JudgeRouter(service, caps, self._router_single_max)
                routed = router.judge(item, pulse, value_usd_micro=int(item.value_usd_micro), exclude=exclude)
                extra["excluded"] = exclude
                extra["route"] = routed.route
                return routed.status, routed.to_dict(), extra
            result = self.judge(item, pulse, ledger=ledger, exclude=exclude)
            if phase_id == GOLD_PHASE:
                # v12 (review M4 / review M4): gold observations recorded per outside family (GoldBook)
                gold = int(raw["gold_mark_bp"])
                book = self.service(ledger).gold
                seen, marks = {}, {}
                for seat in result._all_seats():
                    if seat.source != "local" and seat.mark_bp is not None and seat.family_id not in marks:
                        book.record(seat.family_id, int(seat.mark_bp), gold)
                        seen[seat.family_id] = abs(int(seat.mark_bp) - gold) <= 1000
                        marks[seat.family_id] = int(seat.mark_bp)
                extra["gold"] = seen
                extra["gold_marks"] = marks  # v13: replayed on resume
        except RunAborted as exc:
            return "aborted", {"error": exc.kind}, extra
        except (ValueError, KeyError, TypeError, DrandError) as exc:
            return "refused-before-judging", {"error": type(exc).__name__, "detail": str(exc)[:200]}, extra
        return result.status, result.to_dict(include_private=False), extra

    def report(self) -> dict[str, Any]:
        return {"guard": self.guard.report(), "main": self.main_ledger.report(), "drain": self.drain_ledger.report(),
                "local": self.local_status}

    def close(self) -> None:
        try:
            self.main_ledger.close()
            self.drain_ledger.close()
        finally:
            self.guard.close()
