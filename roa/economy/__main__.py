"""Command line of the ROA-Economy (v3).

    python -m roa.economy demo                      one month in memory; needs nothing
    python -m roa.economy params                    the launch parameters and their hash
    python -m roa.economy split --root-term X --alpha-issued A
                                                    can the owner's split target be set today?
    python -m roa.economy verify --evidence FILE    recompute an epoch from its evidence file
    python -m roa.economy verify --evidence-dir DIR [--clerk ADDRESS]
                                                    check a whole chain from its first day
    python -m roa.economy record-verify --bundle FILE --owner ADDRESS [--operator ADDRESS]
                                                    check a monthly record's signatures offline
    python -m roa.economy sign --domain ROA-BID/1 --record FILE --key-path FILE
                                                    sign one marketplace record (miners)
    python -m roa.economy validator --config FILE --inputs DIR [--live --key-path FILE]
                                                    one epoch: checks, evidence, weights
    python -m roa.economy miner --config FILE --hotkey ADDRESS [--evidence FILE]
                                                    am I registered, and what did I earn?
    python -m roa.economy register-pow --config FILE --hotkey ADDRESS --wallet NAME
                                       --wallet-hotkey NAME [--live]
                                                    register a miner by proof of work (no TAO);
                                                    a dry run prints the btcli command
    python -m roa.economy burn-week --config FILE --week-of DAY --readings FILE [--option A|B]
                                                    weekly MinerBurned reconciliation
    python -m roa.economy split-step --config FILE --week-of DAY --readings FILE
                                                    next week's emission vector (owner signs)

Every command is a dry run unless --live is given. A live write on mainnet also needs
--i-understand-mainnet, and the chain itself must be mainnet. No command prints a key.

Exit codes: 0 done, 1 an error, 2 refused by a safety rule.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Sequence, TextIO

from roa.common.config import Settings
from roa.common.errors import ConfigError, GuardError, RoaError
from roa.common.guard import load_key_file
from roa.economy import contribution as C
from roa.economy import copies as CP
from roa.economy import launch as LG
from roa.economy import networks as NW
from roa.economy import nullweights as N
from roa.economy import pipeline as PL
from roa.economy import record as R
from roa.economy import signed as S
from roa.economy import tao_usd as TU
from roa.economy import validation_start as VS
from roa.economy.demo import demo_text, run_demo
from roa.economy.dayfiles import (
    DAY_OK,
    DAY_REFUSED,
    SENT_SCHEMA,
    DayLockHeld,
    _day_lock,
    _dry_run_folder,
    _evidence_folder,
    _existing_day,
    _finish_day,
    _frozen_evidence,
    _lock_folder,
    _sent_file,
    _without_block,
)
from roa.economy.market import SettledJob
from roa.economy.members import Members
from roa.economy.params import EconomyParams, launch_params
from roa.economy.split import plan_split
from roa.miner import register_pow as RP
from roa.validator.weights import SendRules

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_REFUSED = 2

ChainFactory = Callable[[Settings], Any]


def _default_chain(settings: Settings) -> Any:
    return N.BittensorNullBackend(settings)


def _read_json(path: str | Path, what: str) -> Any:
    target = Path(path)
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RoaError(f"{what}: no file at {target}") from None
    except ValueError:
        raise RoaError(f"{what}: {target} is not JSON") from None


def _read_optional(folder: Path, name: str, default: Any) -> Any:
    target = folder / name
    return _read_json(target, name) if target.exists() else default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _params(path: str | None, *, check: bool = True) -> EconomyParams:
    params = launch_params() if path is None else EconomyParams.from_dict(_read_json(path, "parameters"))
    # FLOORFIX (an owner ruling): fail closed. Credit + alive floor + Welfare return + Introduction share
    # must stay at or below 0.85 per USD of Treasury fee (Art 2.5, CN-MI25), else ConfigError. A
    # parameter file from before the fix (no invariant_rule) is refused here too: it is only ever
    # re-checked for published days. check=False is for the validator command alone, which runs
    # the same check itself once it knows the day is an earned one (a burn-all day pays nobody).
    if check:
        from roa.economy.invariant import require_combined_invariant

        require_combined_invariant(params)
    return params


def _cutover_day(config: Any, typed: str | None = None) -> str | None:
    """FIX ROUND 2: the reader's cut-over day of the rule floorfix/2: the one typed on the
    command line, else the network file's invariant_rule_from_day. Both given: they must agree."""
    named = getattr(config, "invariant_rule_from_day", None) if config is not None else None
    if typed is not None and named is not None and typed != named:
        raise ConfigError("the cut-over day typed on the command line is not the one in the network file")
    return typed if typed is not None else named


def _vetted_independent(folder: Path) -> dict[str, dict[str, Any]]:
    """FIX ROUND 2 (#9321), FIX ROUND 3 (#9351 e): vetted-independence.json {vetted job id: the
    Clerk-signed independence entry of that job (economy/independence.py)}. Optional; without
    it every vetted job is capped by its fee like open work. Each entry is checked by
    pipeline.run_epoch against the job, the network and the Clerk of the network file."""
    raw = _read_optional(folder, "vetted-independence.json", {})
    if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in raw.items()):
        raise ConfigError("vetted-independence.json must map vetted job ids to their signed independence entry")
    return dict(raw)


def _posted_before_cutover(folder: Path) -> dict[str, str]:
    """FIX ROUND 3 (#9351 d): posted-before-cutover.json {escrow job id: the day it was posted},
    for jobs posted before the cut-over day and settled on or after it. Optional; such a job
    keeps the old rule's terms (pipeline EpochInputs.posted_before_cutover checks every entry)."""
    raw = _read_optional(folder, "posted-before-cutover.json", {})
    # FIX ROUND 4 (R3): each value is a Clerk-signed posting record (economy/posting.py), checked by
    # pipeline.run_epoch against its job, the network, the Clerk and the cut-over day. A bare day
    # string (the FIX ROUND 3 form) is refused here, before anything is computed.
    if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in raw.items()):
        raise ConfigError("posted-before-cutover.json must map job ids to their signed posting record (a bare day is refused)")
    return dict(raw)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_demo(args: argparse.Namespace, out: TextIO) -> int:
    summary = run_demo()
    if args.out:
        folder = Path(args.out)
        _write_json(folder / "evidence.json", summary["evidence"])
        _write_json(folder / "escrow-ledger.json", summary["ledger"])
        _write_json(folder / "treasury-statement.json", summary["treasury_statement"])
        _write_json(folder / "monthly-record.json", summary["record"])
        _write_json(folder / "monthly-record-bundle.json", summary["record_bundle"])
        _write_json(folder / "addresses.json", {"owner": summary["owner_address"], "operator": summary["operator_address"]})
    if args.json:
        keep = {key: value for key, value in summary.items() if key not in ("evidence", "ledger", "treasury_statement_text")}
        out.write(json.dumps(keep, indent=1, sort_keys=True) + "\n")
    else:
        out.write(demo_text(summary) + "\n")
        if args.out:
            out.write(f"\nFiles written to {args.out}: evidence.json, escrow-ledger.json, treasury-statement.json, monthly-record.json, monthly-record-bundle.json, addresses.json\n")
    return EXIT_OK


def cmd_params(args: argparse.Namespace, out: TextIO) -> int:
    params = _params(args.params)
    out.write(json.dumps({"params": params.to_dict(), "sha256": params.sha256}, indent=1, sort_keys=True) + "\n")
    return EXIT_OK


def cmd_split(args: argparse.Namespace, out: TextIO) -> int:
    plan = plan_split(_params(args.params), root_term=args.root_term, alpha_issued=args.alpha_issued)
    out.write(json.dumps(plan.to_dict(), indent=1, sort_keys=True) + "\n")
    return EXIT_OK


class _LazyFeeSource:
    """Rail F build: a chain source for fee re-reads that connects only on the first read (a
    rebuild with no credited fee row never touches the chain)."""

    def __init__(self, open_source: Callable[[], Any]) -> None:
        self._open = open_source
        self._source: Any = None

    def transfer(self, block: int, tx_hash: str) -> Any:
        if self._source is None:
            self._source = self._open()
            if self._source is None:
                raise RoaError("this chain backend cannot read fee transfers")
        return self._source.transfer(block, tx_hash)


def _chain_fee_source(chain: Any, config: Any = None) -> Any:
    """The chain's fee transfer reader. Rail F FIX-2 (RF-03): wrapped so fee blocks older than the
    network file's fee_archive_after_blocks are read from its fee_archive_endpoint, and each
    transfer is read once per run."""
    from roa.economy import fee_reader as FR

    opener = getattr(chain, "fee_source", None)
    try:
        recent = opener() if callable(opener) else None
    except Exception:  # FIX-3 (RF2-04): a backend that cannot open its fee reader credits nothing
        recent = None
    if recent is None:
        return None
    endpoint = getattr(config, "fee_archive_endpoint", None)
    archive_open = None
    if endpoint:
        archive_opener = getattr(chain, "fee_archive_source", None)
        archive_open = (lambda: archive_opener(endpoint)) if callable(archive_opener) else (lambda: None)
    elif getattr(config, "network", None) in FR.STRICT_NETWORKS:
        # FIX-3 (RF2-02): explicit and fail closed: on test/finney with no archive named, a fee block
        # older than the recent window is NOT read from a node that may have pruned it.
        def archive_open() -> Any:
            raise FR.FeeReadError("the fee block is older than the recent window and the network file names no "
                                  "fee_archive_endpoint: not read, not credited")
    after = getattr(config, "fee_archive_after_blocks", None) or FR.FEE_ARCHIVE_AFTER_BLOCKS
    return FR.RoutedFeeSource(recent, archive_open, after)


def _rebuild_pins(config: NW.NetworkConfig | None, chain_factory: ChainFactory | None,
                  settings: Any = None) -> dict[str, Any]:
    """Rail F build: what a rebuild pins from the reader's OWN network file: the network name, the
    treasury_fee_address, a (lazy) chain source to re-read fee transfers, and (FIX-5) the reader's own
    TAO/USD reader over the fixed public sources that file names (it opens nothing until asked)."""
    if config is None:
        return {}
    pins: dict[str, Any] = {"network": _network_of(config), "treasury_fee_address": config.treasury_fee_address,
                            "fee_price_reader": TU.reader_for(config, cache_dir=config.data_dir)}
    if chain_factory is not None:
        made = settings if settings is not None else config.settings(live=False)
        pins["fee_source"] = _LazyFeeSource(lambda: _chain_fee_source(chain_factory(made), config))
    return pins


def cmd_verify(args: argparse.Namespace, out: TextIO, chain_factory: ChainFactory | None = None) -> int:
    legacy_before = getattr(args, "legacy_before", None)
    clerk = args.clerk
    config = None
    # FIX ROUND 5 (F4, an owner ruling): the switch of the vetted-buyer rule is read from the network file (--config),
    # never from the evidence file. Without a network file it is off: a file that states the approval is refused.
    approved = False
    if getattr(args, "config", None):
        config = NW.load_config(args.config)
        approved = config.vetted_record_rule_approved
        if clerk is not None and config.clerk_ss58 is not None and clerk != config.clerk_ss58:
            raise ConfigError("the Clerk typed on the command line is not the one in the network file")
        clerk = clerk if clerk is not None else config.clerk_ss58
        legacy_before = _cutover_day(config, legacy_before)
    pins = _rebuild_pins(config, chain_factory)  # Rail F build (rebase): the reader's own fee pins
    if args.evidence_dir:
        return _verify_chain(Path(args.evidence_dir), clerk, out, legacy_before, approved, config, pins)
    evidence = _read_json(args.evidence, "evidence")
    if config is not None:
        NW.require_evidence_of_network(evidence, config)  # FIX ROUND 6 (G2): before the file is rebuilt with this network's rules
    result = PL.rebuild(evidence, clerk_ss58=clerk, legacy_before_day=legacy_before, vetted_rule_approved=approved, **pins)
    row = result.row.vector
    named = (evidence.get("inputs") or {}).get("network") or "not named in the file"
    out.write(f"OK: the outputs follow from the inputs. day {evidence['day']}, netuid {evidence['netuid']}, network {named}\n")
    out.write(f"evidence sha256  {result.evidence_sha256}\n")
    out.write(f"row sha256       {row.sha256 if row is not None else 'empty row'}\n")
    out.write(f"entries          {len(row.uids) if row is not None else 0}\n")
    if (evidence.get("inputs") or {}).get("fee_reads"):
        out.write(SINGLE_FILE_FEE_NOTE)
    return EXIT_OK


#: FIX-3 (RF2-05b): a check of one file cannot see a fee transfer credited again on another day
SINGLE_FILE_FEE_NOTE = ("note: this file holds Rail F fee rows; a check of one file cannot see a fee transfer "
                        "reused on another day: verify --evidence-dir checks the whole chain of days\n")


def _verify_chain(folder: Path, clerk: str | None, out: TextIO, legacy_before: str | None = None,
                  vetted_rule_approved: bool = False, config: NW.NetworkConfig | None = None,
                  pins: dict[str, Any] | None = None) -> int:
    """Fix pass 6 (F6-C-2, GLM6-3): check a whole chain of evidence files, from its first
    day: the links, one start day, the Lane A history, the replacement evidence, the Lane B
    carry (check_chain_of_days), then rebuild every file (with the Clerk's address, when
    given, a near-copy finding must carry her signature)."""
    paths = sorted(folder.glob("evidence-*.json"))
    if not paths:
        raise RoaError(f"no evidence-DAY.json files in {folder}")
    files = [_read_json(path, "evidence file") for path in paths]
    if config is not None:
        for item in files:
            NW.require_evidence_of_network(item, config)  # FIX ROUND 6 (G2): every file of the folder, before any check
    PL.check_chain_of_days(files, legacy_before)  # Rail F build: also refuses a fee transfer credited to two jobs across days
    for index, item in enumerate(files):
        PL.rebuild(item, clerk_ss58=clerk, legacy_before_day=legacy_before, vetted_rule_approved=vetted_rule_approved,
                   prior_fee_txs=PL.prior_fee_txs(files[:index]), **(pins or {}))
    out.write(f"OK: {len(files)} evidence files chain from {files[0]['day']} to {files[-1]['day']}, and every file rebuilds\n")
    return EXIT_OK


def cmd_record_verify(args: argparse.Namespace, out: TextIO) -> int:
    published = _read_json(args.bundle, "record bundle")
    record = R.verify_bundle(published, args.owner, operator_address=args.operator)
    out.write(f"OK: the record of {record['month']} (netuid {record['netuid']}, {record['network']}) is signed by the owner")
    out.write(" and by the operator\n" if args.operator else "\n")
    out.write(f"record sha256    {R.record_sha256(record)}\n")
    out.write(f"epochs           {record['epochs']['count']}; days without evidence: {len(record['epochs']['days_without_evidence'])}\n")
    return EXIT_OK


def cmd_sign(args: argparse.Namespace, out: TextIO) -> int:
    record = _read_json(args.record, "record")
    if not isinstance(record, dict):
        raise RoaError("the record must be a JSON object")
    signer = load_key_file(args.key_path)
    out.write(json.dumps(S.seal(record, args.domain, signer).to_dict(), indent=1, sort_keys=True) + "\n")
    return EXIT_OK


def _carry_previous_bond_fill(previous: Any, activities: dict[str, Any] | None, params: EconomyParams) -> dict[str, Any] | None:
    """G10 (external G8 deepseek G-03, zai G-09; S5): yesterday's bond fill is CARRIED into today's
    activities. From the previous evidence file (inputs.activities + inputs.unit_price_micro +
    outputs.bond_fill) the carried activities are rebuilt with pipeline.carry_bond_fill; each
    filled member's bond fields in today's activities are raised to at least the carried values
    (a field-wise maximum, so a file the operator already carried is NOT filled twice). Nothing
    else in activities.json changes. The chain's lock read (G1.17, [A]) replaces this later."""
    if not isinstance(previous, dict):
        return activities
    fill = (previous.get("outputs") or {}).get("bond_fill") or []
    raw_inputs = previous.get("inputs") or {}
    if not fill or raw_inputs.get("activities") is None:
        return activities
    from dataclasses import replace as _replace

    from roa.economy import admission as AD

    price = raw_inputs.get("unit_price_micro")
    if not isinstance(price, int) or isinstance(price, bool) or price <= 0:
        raise ConfigError("previous-evidence.json has a bond fill but no unit_price_micro: the S5 fill cannot be carried")
    try:
        before = {h: AD.Activity(**fields) for h, fields in raw_inputs["activities"].items()}
    except TypeError as exc:
        raise ConfigError(f"previous-evidence.json activities hold an unknown field: {exc}") from None
    if not all(isinstance(item, dict) and isinstance(item.get("hotkey"), str) for item in fill):
        raise ConfigError("previous-evidence.json: every bond_fill item names its hotkey")  # G11 (review G10-04 s3)
    carried = PL.carry_bond_fill(before, fill, price, previous.get("day"), params)
    out = dict(activities or {})

    def pick(today: int, yesterday: int, want: int) -> int:
        # G11 (review G10-02): a value today reports LOWER than yesterday's (pre-fill) value is a real
        # drop (released, withdrawn, reduced, corrected): today's value is used and nothing is
        # carried over it. Otherwise the fill is carried (a field-wise maximum, never twice).
        return today if today < yesterday else max(today, want)

    for item in fill:
        hotkey = item["hotkey"]
        want, have = carried[hotkey], out.get(hotkey, AD.Activity())
        old = before.get(hotkey, AD.Activity())
        dropped = (have.bond_locked_alpha_units < old.bond_locked_alpha_units
                   or have.bond_posted_usd_micro < old.bond_posted_usd_micro)
        out[hotkey] = _replace(
            have,
            bond_posted_usd_micro=pick(have.bond_posted_usd_micro, old.bond_posted_usd_micro, want.bond_posted_usd_micro),
            bond_locked_alpha_units=pick(have.bond_locked_alpha_units, old.bond_locked_alpha_units, want.bond_locked_alpha_units),
            bond_floor_alpha_units=pick(have.bond_floor_alpha_units, old.bond_floor_alpha_units, want.bond_floor_alpha_units),
            sp_bond_full_on=have.sp_bond_full_on if dropped else (have.sp_bond_full_on or want.sp_bond_full_on),
            dc_bond_full_on=have.dc_bond_full_on if dropped else (have.dc_bond_full_on or want.dc_bond_full_on),
        )
    return out


def _epoch_inputs(folder: Path, config: NW.NetworkConfig, params: EconomyParams, day: str, view: N.NullView, block: int,
                  evidence_folder: Path | None = None) -> PL.EpochInputs:
    members = Members.from_list(_read_json(folder / "members.json", "members"))
    jobs = [SettledJob.from_dict(item) for item in _read_json(folder / "settled-jobs.json", "settled jobs")]
    emission = _read_optional(folder, "emission.json", {})
    previous = _read_optional(folder, "previous-evidence.json", None)
    assert config.netuid is not None
    burn_all, start_sha256 = config.mode_for_day(day)
    bonds = _read_optional(folder, "bonds.json", None)  # hotkeys with a full posted bond (AF2)
    if bonds is not None and (not isinstance(bonds, list) or not all(isinstance(item, str) for item in bonds)):
        raise ConfigError("bonds.json must be a list of hotkey addresses")
    # Fix pass 6 (F6-C-2): Lane B months count from the validation start day in the network
    # file; the Lane B facts come from the evidence chain itself (see _lane_b_facts).
    start_day = None if burn_all or config.validation_start is None else config.validation_start["day"]
    lane_b = _lane_b_facts(evidence_folder, folder, previous, start_day, day)
    # Fix pass 6 (F6-B-2): the Clerk's copy-check inputs (private texts: this folder is never published).
    copy_raw = _read_optional(folder, "copy-items.json", [])
    if not isinstance(copy_raw, list):
        raise ConfigError("copy-items.json must be a list of delivery items")
    task_texts = _read_optional(folder, "task-texts.json", {})
    if not isinstance(task_texts, dict):
        raise ConfigError("task-texts.json must map job ids to task texts")
    near_signature = _read_optional(folder, "near-audit-signature.json", None)
    # GFIX X10 (S5/S6, N11, an owner ruling): activities.json {hotkey: admission.Activity fields},
    # price-7d.json {"daily_usd_micro": [7 daily prices]} (the 7-day average is computed here)
    # and held.json {hotkey: decision id} (PenaltyBook.held(day)). Each is optional; absent =
    # the older behaviour.
    activities_raw = _read_optional(folder, "activities.json", None)
    activities = None
    if activities_raw is not None:
        if not isinstance(activities_raw, dict) or not all(isinstance(v, dict) for v in activities_raw.values()):
            raise ConfigError("activities.json must map hotkeys to activity records")
        from roa.economy import admission as AD

        try:
            activities = {hotkey: AD.Activity(**fields) for hotkey, fields in activities_raw.items()}
        except TypeError as exc:
            raise ConfigError(f"activities.json holds an unknown field: {exc}") from None
    if activities is not None:
        activities = _carry_previous_bond_fill(previous, activities, params)  # G10: S5 fill carried day to day
    price_raw = _read_optional(folder, "price-7d.json", None)
    unit_price = None
    if price_raw is not None:
        from roa.economy.params import price_7d_from_readings

        try:
            # GFIX2 review GF-09: dated readings of the named asset, 7 consecutive days ending the day
            # before (or on) this day: {"asset": "alpha", "readings": [{"day", "usd_micro"} x 7]}
            if not isinstance(price_raw, dict) or "daily_usd_micro" in price_raw:
                raise ValueError('give {"asset": "alpha", "readings": [{"day": YYYY-MM-DD, "usd_micro": n} x 7]} (undated lists are refused)')
            unit_price = price_7d_from_readings(price_raw.get("readings"), asset=price_raw.get("asset"), want_asset="alpha", fix_day=day)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ConfigError(f"price-7d.json: {exc}") from None
    # GFIX2 (review GF-05, review GF-02): the held list is BUILT from the PenaltyBook's published
    # signed records (penalty-records.json {"record_key": ss58, "records": [...]}), never typed.
    # A held.json, if present, must equal it; a held.json without the records is refused.
    built = _held_from_penalty_records(folder, config, day)
    held, held_also = (None, {}) if built is None else built
    typed_held = _read_optional(folder, "held.json", None)
    if typed_held is not None:
        if held is None:
            raise ConfigError("held.json without penalty-records.json is refused: the held list is built from the penalty records (#6836)")
        if typed_held != held:
            raise ConfigError("held.json disagrees with the held list built from penalty-records.json (#6836)")
    held = held or {}
    return PL.EpochInputs(
        netuid=config.netuid,
        day=day,
        version_key=int(_read_optional(folder, "version-key.json", {"version_key": 0})["version_key"]),
        params=params,
        members=members,
        registered=dict(view.registered),
        jobs=jobs,
        standing=dict(_read_optional(folder, "standing.json", {})),
        treasury_uid=config.treasury_uid,
        burn_uid=config.burn_uid,
        miner_row_usd_micro=emission.get("miner_row_usd_micro"),
        # G9 (review G-02, review G-12): [a, b] or [a, b, utc] kept as given (a timed edge was cut to
        # (a, b) before); the pipeline checks the one form (selfdeal.normalise_edge) and refuses others
        funding_edges=_funding_edges(_read_optional(folder, "funding-edges.json", [])),
        rate_card=dict(_read_optional(folder, "rate-card.json", {})),
        previous_evidence_sha256=None if previous is None else PL.hash_canonical(previous),
        snapshot_block=block,
        burn_all=burn_all,
        validation_start_sha256=start_sha256,
        bonded=None if bonds is None else tuple(bonds),
        carry_in=_previous_carry(previous),
        start_day=start_day,
        copy_items=tuple(CP.DeliveryItem.from_dict(item) for item in copy_raw),
        copy_task_texts=dict(task_texts),
        near_audit_signature=near_signature,
        clerk_ss58=config.clerk_ss58,
        activities=activities,
        unit_price_micro=unit_price,
        held=dict(held),
        held_also=dict(held_also),
        vetted_independent=_vetted_independent(folder),
        posted_before_cutover=_posted_before_cutover(folder),
        vetted_rule_approved=config.vetted_record_rule_approved,  # FIX ROUND 4 (R1): the network file's approval
        # G9: finney refuses a floor-cap day without the row USD value. G11 (review G10-06): the CLI
        # always passes the network file's own name (no permissive default on this path)
        network=_network_of(config),
        **lane_b,
    )


FEE_CLAIMS_FILE = "fee-claims.json"
FEE_REGISTRY_FILE = "fee-tx-registry.json"


def _with_fee_reads(inputs: PL.EpochInputs, folder: Path, config: NW.NetworkConfig, chain: Any,
                    evidence_folder: Path, out: TextIO) -> PL.EpochInputs:
    """Rail F build (the daily run): read the fee of every Rail F job of the day from the chain.

    Inputs folder: fee-claims.json (a list of fee claims signed by the buyers, domain
    ROA-FEE-CLAIM/1: {schema, job_id, block, tx_hash}). Rail F FIX-5: no price file is read; each fee
    is priced at its OWN payment block from the fixed public TAO/USD sources the network file names
    (roa.economy.tao_usd: the spot at the block time and the 7 UTC days before the payment day).
    Those dated readings are published per row (inputs.fee_prices[job_id]) and every rebuild reads
    the sources again; when too few sources answer, the row is not credited (the day still runs).
    The tx registry is persisted next to the evidence folder (fee-tx-registry.json), so a hash
    is bound to one job for good. Each row is read with fee_reader.read_fee (the network's own
    strict rules), then checked with fee_reader.verify_fee_row, the same check run_epoch and
    every rebuild run; a row that fails is published with ok false (its job counts for nobody)
    and the day still runs. A Rail F job without a claim gets no row (counts for nobody)."""
    from roa.economy import fee_reader as FR
    from roa.economy.params import RAIL_FEE

    rail_f = {job.job_id: job for job in inputs.jobs if job.rail == RAIL_FEE}
    if not rail_f:
        return inputs
    network = _network_of(config)
    claims_raw = _read_optional(folder, FEE_CLAIMS_FILE, [])
    if not isinstance(claims_raw, list):
        raise ConfigError(f"{FEE_CLAIMS_FILE} must be a list of signed fee claims")
    # Rail F FIX-2 (RF-02): every well-formed claim is kept per job; the claim used is the first whose
    # SIGNATURE opens for the job's buyer (fee_reader.open_fee_claim), so a junk claim listed first
    # cannot shadow the buyer's real one, and no unverified block or hash ever drives a chain read.
    claims: dict[str, list[Any]] = {}
    for item in claims_raw:
        try:
            record = S.parse(item).record()
            job_id = str(record["job_id"])
        except (S.SignedError, KeyError, TypeError, ValueError):
            out.write("note: a fee claim is malformed and was skipped\n")
            continue
        claims.setdefault(job_id, []).append(item)
    # FIX-5: the fixed public TAO/USD sources of the network file. FIX-6: no cache on the daily run,
    # so every later rebuild's reading stays its own
    reader = TU.reader_for(config)
    source = _chain_fee_source(chain, config)
    if source is None and network != FR.OPEN_NETWORK:
        out.write("note: this chain backend cannot read fee transfers: no Rail F job is credited today\n")
    evidence_folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        registry = FR.FeeTxRegistry(evidence_folder.parent / FEE_REGISTRY_FILE)
    except (ValueError, OSError) as exc:  # FIX-3 (RF2-04): a clean error, never a traceback
        raise ConfigError(f"REFUSED: the fee transfer registry {FEE_REGISTRY_FILE} is damaged or unreadable "
                          f"({type(exc).__name__}); no evidence and no weights were written today. Restore the "
                          f"file from its backup (kept with the evidence folder) and run the day again") from None
    earlier = []
    for path in sorted(evidence_folder.glob("evidence-*.json")):
        if path.name < f"evidence-{inputs.day}.json":
            earlier.append(_read_json(path, "evidence file"))
    prior = PL.prior_fee_txs(earlier)
    prices_by_job: dict[str, Any] = {}
    rows: dict[str, Any] = {}
    for job_id, job in sorted(rail_f.items()):
        listed = claims.get(job_id) or []
        if not listed:
            out.write(f"note: Rail F job {job_id} has no fee claim: it counts for nobody today\n")
            continue
        claim, opened = None, None
        for item in listed:
            try:
                opened = FR.open_fee_claim(item, job, inputs.members)
            except (S.SignedError, FR.FeeReadError, RoaError, KeyError, TypeError, ValueError):
                continue
            claim = item
            break
        if claim is None or opened is None:
            out.write(f"note: no fee claim for Rail F job {job_id} opens as a valid claim for this job signed by its buyer: it counts for nobody today\n")
            continue
        if len(listed) > 1:
            out.write(f"note: {len(listed) - 1} other fee claim(s) for job {job_id} were not read\n")
        tx_hash, block = opened["tx_hash"], opened["block"]  # signed by the buyer; block >= 0
        transfer, read_error = None, None
        if source is not None:
            try:
                transfer = source.transfer(block, str(tx_hash))
            except Exception as exc:  # Rail F FIX-2 (RF-02/RF-03): one row, never the whole day
                read_error = f"the fee transfer could not be read from the chain ({type(exc).__name__}): not credited today"
        values, spot = [], None
        if transfer is not None and read_error is None:
            # FIX-5: the TAO/USD of THIS fee's payment block, read from the public sources (never a file)
            try:
                dated = reader.dated(transfer.block_utc)
                values = [int(r["usd_micro"]) for r in dated["readings"]]
                spot = int(dated["spot"]["usd_micro"])
                prices_by_job[job_id] = dated
            except Exception as exc:  # one row, never the whole day; and never a fallback number
                why = str(exc) if isinstance(exc, RoaError) else type(exc).__name__
                if TU.OUTAGE not in why:  # FIX-6: an outage is always named as one (retry later)
                    why = f"{TU.OUTAGE}: {why}"
                read_error = (f"the TAO/USD price at the payment block could not be read from enough public "
                              f"sources ({why}): not credited today - run the day again later")
                values, spot = [], None
        try:
            row = FR.read_fee(
                job, transfer, tx_hash=str(tx_hash), treasury_fee_address=config.treasury_fee_address,
                treasury_holder=config.treasury_holder, params=inputs.params, tao_prices_7d=values,
                members=inputs.members, registry=registry, network=network, claim=claim, tao_spot_usd_micro=spot,
            )
        except OSError as exc:  # FIX-3 (RF2-04): the registry file could not be written
            raise ConfigError(f"the fee transfer registry {FEE_REGISTRY_FILE} could not be written "
                              f"({type(exc).__name__}): no evidence was written") from None
        except Exception as exc:  # FIX-6: a row that cannot be read is this row's, never the day's
            row = FR.refused_row({"job_id": job_id, "tx_hash": str(tx_hash)},
                                 [f"the fee row could not be read ({type(exc).__name__}): not credited today"])
            prices_by_job.pop(job_id, None)
            out.write(f"Rail F fee {job_id}: NOT credited - {'; '.join(row['problems'])}\n")
            rows[job_id] = row
            continue
        if read_error is not None:
            problems = [read_error]
        else:
            try:
                problems = FR.verify_fee_row(
                    job, row, network=network, treasury_fee_address=config.treasury_fee_address, members=inputs.members,
                    params=inputs.params, prices=prices_by_job, source=source, prior_txs=prior, price_reader=reader,
                )
            except Exception as exc:  # Rail F FIX-2 (RF-02): a failing check is this row's, not the day's
                problems = [f"the fee row could not be checked ({type(exc).__name__}): not credited today"]
        if problems:
            row = FR.refused_row(row, problems)
        out.write(f"Rail F fee {job_id}: {'credited' if row['ok'] else 'NOT credited - ' + '; '.join(row['problems'])}\n")
        rows[job_id] = row
    if not rows:
        return inputs
    from dataclasses import replace as _replace

    return _replace(inputs, fee_reads=rows, fee_treasury_address=config.treasury_fee_address, fee_prices=prices_by_job,
                    fee_source=source, fee_prior_txs=prior, fee_price_reader=reader)


def _network_of(config: Any) -> str:
    """G11 (review G10-06): the network name from the network file; a config without one is refused
    (the fail-closed switches hang on it)."""
    network = getattr(config, "network", None)
    if network not in ("local", "test", "finney"):
        raise ConfigError("the network configuration names no network: the run refuses to guess (fail closed)")
    return network


def _funding_edges(raw: Any) -> list[tuple[Any, ...]]:
    """G9: funding-edges.json is a list of [a, b] or [a, b, utc] (utc a UTC day or time string)."""
    if not isinstance(raw, list) or not all(isinstance(edge, list) for edge in raw):
        raise ConfigError("funding-edges.json must be a list of [a, b] or [a, b, utc] edges")
    from roa.economy import selfdeal as D

    try:
        return [D.normalise_edge(edge) for edge in raw]
    except ValueError as exc:
        raise ConfigError(f"funding-edges.json: {exc}") from None


def _held_from_penalty_records(folder: Path, config: Any, day: str) -> tuple[dict[str, str], dict[str, tuple[str, ...]]] | None:
    """GFIX2: PenaltyBook.held(day) recomputed from penalty-records.json; None = file absent.

    GFIX3 (review GF2-02, review GF2-06): the record key is the validator's key from the network
    configuration (penalty_record_key), never the key the file names for itself. A file naming
    another key is refused. On mainnet the configured key is required; on testnet/local, when
    it is not configured yet, the file's key is used (marked in the CHANGE-LOG as testnet-only).
    Returns (held, held_also): held_also lists every id of a member under two holds."""
    raw = _read_optional(folder, "penalty-records.json", None)
    if raw is None:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("record_key"), str) or not isinstance(raw.get("records"), list):
        raise ConfigError('penalty-records.json is {"record_key": address, "records": [signed records]}')
    expected = getattr(config, "penalty_record_key", None)
    if expected is None:
        if getattr(config, "network", None) == "finney":
            raise ConfigError("penalty_record_key is not configured: on mainnet the hold records are checked against the configured record key")
        expected = raw["record_key"]
    if raw["record_key"] != expected:
        raise ConfigError("penalty-records.json names another record key than the configured penalty_record_key")
    from roa.economy import policing as P

    try:
        everything = P.held_all_from_records(raw["records"], day, config.netuid, expected)
    except P.PolicingError as exc:
        raise ConfigError(f"penalty-records.json: {exc}") from None
    held = {member: ids[0] for member, ids in everything.items()}
    also = {member: ids for member, ids in everything.items() if len(ids) > 1}
    return held, also


def _lane_b_facts(evidence_folder: Path | None, folder: Path, previous: Any, start_day: str | None, day: str) -> dict:
    """Fix pass 6 (F6-C-2): the Lane B facts a validator command must give run_epoch.

    - lane_b_cuts_before and lane_b_cut_month_before carry from the previous evidence file;
    - lane_a_bp_by_month claims EVERY month that has ended (1 .. M-1), recomputed exactly as
      check_chain_of_days recomputes it: the earned-mode days' lane_a_bp of that month summed
      and divided by MONTH_DAYS (a day with no file counts as 0);
    - lane_b_replacement_evidence names, for every ended month, the SHA-256 of its last
      evidence file (a Council cut in month m must name month m-1's hash);
    - lane_b_council holds the Council's published decisions (lane-b-council.json), if any.
    Nothing is given before validation starts (burn-all) or when no start day is known."""
    if start_day is None:
        return {}
    facts: dict[str, Any] = {}
    outputs = (previous.get("outputs") or {}) if isinstance(previous, dict) else {}
    for name, field in (("lane_b_cuts_taken", "lane_b_cuts_before"), ("lane_b_last_cut_month", "lane_b_cut_month_before")):
        value = outputs.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            facts[field] = value
    council = _read_optional(folder, "lane-b-council.json", {})
    if not isinstance(council, dict):
        raise ConfigError("lane-b-council.json must map month numbers to the Council's decisions")
    if council:
        facts["lane_b_council"] = {int(month): decision for month, decision in council.items()}
    month = max(0, C.days_between(start_day, day)) // PL.MONTH_DAYS + 1
    if month == 1:
        return facts
    sums = {m: 0 for m in range(1, month)}
    last: dict[int, Any] = {}
    paths = sorted(evidence_folder.glob("evidence-*.json")) if evidence_folder is not None else []
    for path in paths:
        item = _read_json(path, "evidence file")
        if not isinstance(item, dict) or (item.get("inputs") or {}).get("burn_all") is True or str(item.get("day")) >= day:
            continue
        m = max(0, C.days_between(start_day, item["day"])) // PL.MONTH_DAYS + 1
        if m >= month:
            continue
        lane_a = (item.get("outputs") or {}).get("lane_a_bp")
        if isinstance(lane_a, bool) or not isinstance(lane_a, int):
            raise RoaError(f"the evidence of {item['day']} has no lane_a_bp: Lane A of month {m} cannot be computed")
        sums[m] += lane_a
        last[m] = item
    facts["lane_a_bp_by_month"] = {m: total // PL.MONTH_DAYS for m, total in sums.items()}
    facts["lane_b_replacement_evidence"] = {m: PL.hash_canonical(item) for m, item in sorted(last.items())}
    return facts


def _jobs_due_today(folder: Path, params: EconomyParams, day: str) -> int:
    """Fix pass 6 (F6-B-2): how many settled jobs are credited today (their hold ends today)."""
    jobs = [SettledJob.from_dict(item) for item in _read_json(folder / "settled-jobs.json", "settled jobs")]
    return sum(1 for job in jobs if C.days_between(job.settled_day, day) == params.hold_days)


def _previous_carry(previous: Any) -> dict:
    """v3.1 fix pass (EC-1): the rounding carry ledger continues from the previous evidence
    file (outputs.row.carry_out); none when there is no previous file."""
    if not isinstance(previous, dict):
        return {}
    row = (previous.get("outputs") or {}).get("row") or {}
    return N.carry_from_dict(row.get("carry_out"))


def cmd_validator(args: argparse.Namespace, out: TextIO, chain_factory: ChainFactory) -> int:
    config = NW.load_config(args.config)
    missing = config.missing_for_validator()
    if missing:
        out.write(f"The {config.network} configuration is not complete. Still to fill in:\n")
        for item in missing:
            out.write(f"  - {item}\n")
        return EXIT_ERROR
    settings = config.settings(
        live=args.live, key_path=args.key_path, i_understand_mainnet=args.i_understand_mainnet, network_typed=args.network_typed
    )
    params = _params(config.params_file, check=False)  # checked below, once the day's mode is known
    chain = chain_factory(settings)
    assert config.netuid is not None and config.validator_hotkey is not None
    view = chain.null_view(config.netuid)
    block = chain.current_block()
    out.write(f"network {config.network}, netuid {config.netuid}, block {block}, mode {'LIVE' if args.live else 'dry run'}\n")
    out.write(f"consensus {view.epoch_consensus}; registered UIDs {len(view.registered)} of {view.max_allowed_uids}; permit holder UID {list(view.permit_uids)}\n")
    problems = N.check_null(view, config.validator_hotkey, None)
    if view.max_allowed_uids != config.expect_max_allowed_uids:
        out.write(f"note: max_allowed_uids is {view.max_allowed_uids}; this configuration expects {config.expect_max_allowed_uids}\n")
    if problems:
        out.write("REFUSED before anything was computed:\n")
        for item in problems:
            out.write(f"  - {item}\n")
        return EXIT_REFUSED

    burn_all, start_sha256 = config.mode_for_day(args.day)
    from roa.economy import invariant as INV

    try:
        invariant_problems = INV.combined_problems(params)
    except Exception as exc:  # unreadable = a problem, never a pass
        invariant_problems = [f"the combined check could not be computed ({type(exc).__name__}: {exc})"]
    if burn_all:
        out.write("mode: PRE-VALIDATION BURN-ALL - the whole miner row goes to the burn UID until validation starts\n")
        for item in invariant_problems:
            # a burn-all day pays no member, so the burn goes on; an earned day would be refused
            out.write(f"WARNING: these parameters cannot run an earned day: {item}\n")
        if config.burn_uid is None:
            out.write("REFUSED: burn-all mode needs burn_uid in the network configuration (an empty row would pay every registered UID the same)\n")
            return EXIT_REFUSED
    else:
        bundle_file = Path(args.inputs) / "validation-start-bundle.json"
        published = _read_json(bundle_file, "validation start bundle") if bundle_file.exists() else None
        if not isinstance(published, dict) or published.get("record_sha256") != start_sha256:
            out.write("REFUSED: the configuration names a validation start, but validation-start-bundle.json in the inputs does not match it\n")
            return EXIT_REFUSED
        out.write(f"mode: earned (validation started {config.validation_start['day'] if config.validation_start else '?'}; start record {start_sha256})\n")
        # FIX ROUND 2 (an owner ruling): an earned day runs only under parameters that keep credit +
        # floor + Welfare return + Introduction share at or below 0.85. Refused here, before the
        # inputs are read: no evidence file is written and nothing is sent. (pipeline.run_epoch
        # holds the same gate for every other caller.)
        if invariant_problems:
            out.write("REFUSED before anything was computed:\n")
            for item in invariant_problems:
                out.write(f"  - {item}\n")
            return EXIT_REFUSED
        cutover = _cutover_day(config)
        if cutover is not None and params.invariant_rule_from_day != cutover:
            out.write(f"REFUSED: the network file names the cut-over day {cutover}; the parameter file must name the same invariant_rule_from_day\n")
            return EXIT_REFUSED
        from roa.economy.params import RULE_LEGACY

        if params.invariant_rule == RULE_LEGACY and (cutover is None or args.day >= cutover):
            # FIX ROUND 4 (R2): a parameter file with no rule fields reads as the OLD rule (from_dict). Such a
            # file runs for no new day: a day on or after the network's cut-over is refused here, whatever its
            # parameter file says (a new-rule day with its rule fields stripped is caught by this line).
            out.write(f"REFUSED: the parameter file carries the old rule {RULE_LEGACY} (no rule fields), and {args.day} is not before "
                      f"the cut-over day of the network ({cutover}); a new day never runs under the old rule\n")
            return EXIT_REFUSED
        if params.invariant_rule_from_day is not None and args.day < params.invariant_rule_from_day:
            out.write(f"REFUSED: the day {args.day} is before the start day of the rule in the parameter file ({params.invariant_rule_from_day})\n")
            return EXIT_REFUSED
        # G9 (review): the floor fee cap needs the row's dollar value and the bond list.
        # FIX ROUND 2 (an owner ruling): missing data fails closed on EVERY network. Mainnet refuses the day (as
        # before). Elsewhere the day runs and pays NO floor that the missing data would have had to
        # justify: no bond list = no alive floor at all; no row value = every fee-capped floor is 0
        # (pipeline.run_epoch, rule floorfix/2). The old v3 floor for every member is gone.
        emission_file = Path(args.inputs) / "emission.json"
        emission_raw = _read_json(emission_file, "emission file") if emission_file.exists() else {}
        row_usd = emission_raw.get("miner_row_usd_micro") if isinstance(emission_raw, dict) else None
        if isinstance(row_usd, bool) or not isinstance(row_usd, int) or row_usd <= 0:
            if config.network == "finney":
                out.write("REFUSED: miner_row_usd_micro is missing: on mainnet the alive floor is capped by the fees paid (SD1), which needs the row's dollar value\n")
                return EXIT_REFUSED
            out.write("WARNING: no miner_row_usd_micro: every fee-capped alive floor is 0 today; mainnet refuses this\n")
        if not (Path(args.inputs) / "bonds.json").exists():
            if config.network == "finney":
                out.write("REFUSED: bonds.json is missing: on mainnet the floor pool goes only to bonded members with recent accepted work (AF2)\n")
                return EXIT_REFUSED
            out.write("WARNING: no bonds.json: no alive floor is paid today (no bond data); mainnet refuses this\n")
        # Fix pass 6 (F6-B-2): the copied-delivery check (an owner ruling item 3) runs on every job
        # credited today. On mainnet a day with credited jobs and no copy-items.json is refused.
        if not (Path(args.inputs) / "copy-items.json").exists() and _jobs_due_today(Path(args.inputs), params, args.day):
            if config.network == "finney":
                out.write("REFUSED: copy-items.json is missing: on mainnet every job credited today is checked for copies first (#6387 item 3)\n")
                return EXIT_REFUSED
            out.write("WARNING: no copy-items.json: today's credited jobs are not checked for copies; mainnet refuses this\n")
        # GFIX2 (review GF-05, review GF-02): without the penalty records nothing would be held and a
        # waiting member (sanction off) would be paid in full; mainnet refuses that day.
        if not (Path(args.inputs) / "penalty-records.json").exists():
            if config.network == "finney":
                out.write("REFUSED: penalty-records.json is missing: on mainnet the held list (#6836) is built from the penalty records\n")
                return EXIT_REFUSED
            out.write("WARNING: no penalty-records.json: nothing is held today (#6836); mainnet refuses this\n")
        # GFIX2 (review GF-12 / review): without activities.json the older Entrant rule runs unmarked
        if not (Path(args.inputs) / "activities.json").exists():
            if config.network == "finney":
                out.write("REFUSED: activities.json is missing: on mainnet the Entrant and bond-fill rules (S5/S6) need it\n")
                return EXIT_REFUSED
            out.write("WARNING: no activities.json: the older Entrant rule is used (no bond fill); mainnet refuses this\n")
    folder = _evidence_folder(config, args, out)
    if folder is None:
        return EXIT_REFUSED
    return _locked_day(args, out, config, settings, chain, view, block, params, burn_all, folder)


def _locked_day(args: argparse.Namespace, out: TextIO, config: NW.NetworkConfig, settings: Any, chain: Any,
                view: Any, block: int, params: EconomyParams, burn_all: bool, folder: Path) -> int:
    """FIX ROUND 4 (R5): one run at a time per day. A live run takes the lock of the day in the evidence
    folder, exactly as before. FIX ROUND 5 (F3, option A): a dry run takes its lock in the dry-run folder,
    so it leaves nothing, not even a lock file, in the evidence folder."""
    lock_folder = _lock_folder(config, folder, bool(args.live))
    try:
        with _day_lock(lock_folder, args.day):
            return _validator_day(args, out, config, settings, chain, view, block, params, burn_all, folder)
    except DayLockHeld as exc:
        out.write(f"REFUSED: {exc}\n")
        return EXIT_REFUSED


def _validator_day(args: argparse.Namespace, out: TextIO, config: NW.NetworkConfig, settings: Any, chain: Any,
                   view: Any, block: int, params: EconomyParams, burn_all: bool, folder: Path) -> int:
    """FIX ROUND 4 (R5): the day's compute, check, write, sent record and send. Called only under _day_lock.

    FIX ROUND 5 (F3, option A): the evidence folder holds only the record of LIVE days. A dry run reads it
    (the one-evidence-per-day check still refuses a dry run whose inputs differ from a stored day) and
    writes its own evidence to the dry-run folder. A live run writes the day's evidence only after the
    burn-row check and the send plan pass, immediately before the sent record and the send: a refused
    run, or one whose plan fails, writes nothing into the evidence folder."""
    inputs = _epoch_inputs(Path(args.inputs), config, params, args.day, view, block, evidence_folder=folder)
    inputs = _with_fee_reads(inputs, Path(args.inputs), config, chain, folder, out)
    result = PL.run_epoch(inputs)
    carried: dict[str, Any] | None = None
    fill = result.evidence.get("outputs", {}).get("bond_fill")
    if fill and inputs.activities is not None and inputs.unit_price_micro:
        # G10 (S5): the next day's activities with today's fill carried (the next run also carries it
        # itself from previous-evidence.json, field-wise max, so using this file never fills twice)
        from dataclasses import asdict as _asdict

        nxt = PL.carry_bond_fill(inputs.activities, fill, inputs.unit_price_micro, args.day, params)
        carried = {h: _asdict(a) for h, a in sorted(nxt.items())}
    vector = result.row.vector

    def make_sender() -> Any:
        # Fix pass 4 (CG4-8): no chain read here. The sender reads the chain's weights settings
        # itself (NullWeightSender._checks) and check_chain refuses a mismatch with the rules below.
        return N.NullWeightSender(
            settings,
            chain,
            # an owner ruling item 1: the expectation comes from the network file (the law), never from
            # the chain itself; check_chain then refuses a send when the chain differs.
            rules=SendRules(expect_commit_reveal=config.expect_commit_reveal),
            allow_direct_hotkey=config.allow_direct_hotkey,
            # fix round 1b: a burn-all day, or a day whose row is the burn row (no miner share), is checked
            # by the sender as exactly the burn UID at 65,535; the sanctions gate is required on every network but
            # the local chain (NullWeightSender's default, CD-SG-03)
            burn_only=burn_row_day,
            burn_uid=config.burn_uid,
            # fix round 1c: the network-bound own-node gate, publication read back (refuses when not set up)
            sanctions_gate=N.sanctions_gate_for(config, chain),
        )

    burn_row_day = bool(burn_all) or (vector is not None and config.burn_uid is not None
                                      and tuple(vector.uids) == (config.burn_uid,))
    outcome = _finish_day(
        out,
        day=args.day,
        live=bool(args.live),
        burn_all=burn_all,
        folder=folder,
        scratch=None if args.live else _dry_run_folder(config),
        evidence=result.evidence,
        carried=carried,
        notes=result.shares.notes,
        vector=vector,
        burn_failures=VS.check_burn_row(vector, config.burn_uid) if burn_all else [],
        make_sender=make_sender,
        refuse_empty=True,
    )
    return {DAY_OK: EXIT_OK, DAY_REFUSED: EXIT_REFUSED}.get(outcome, EXIT_ERROR)


def cmd_miner(args: argparse.Namespace, out: TextIO, chain_factory: ChainFactory) -> int:
    config = NW.load_config(args.config)
    if config.netuid is None:
        out.write(f"The subnet is not registered on {config.network} yet (netuid is empty in {args.config}).\n")
        return EXIT_ERROR
    settings = config.settings(live=False, network_typed=args.network_typed)
    chain = chain_factory(settings)
    view = chain.null_view(config.netuid)
    uid = next((uid for uid, hotkey in view.registered.items() if hotkey == args.hotkey), None)
    out.write(f"network {config.network}, netuid {config.netuid}, registered UIDs {len(view.registered)} of {view.max_allowed_uids}\n")
    if uid is None:
        out.write("This hotkey is NOT registered on the subnet. Register it with your own wallet tool and your own TAO\n")
        out.write("(see docs/MINING.md, section 3). This program never registers a key and never moves a coin.\n")
        return EXIT_ERROR
    out.write(f"This hotkey is registered as UID {uid}.\n")
    if args.evidence:
        evidence = _read_json(args.evidence, "evidence")
        # check the file before believing it (fix pass 6: and its Clerk; FIX ROUND 2: and its rule)
        # FIX ROUND 5 (F4): and the owner-ruled switch, from the network file (never from the evidence file)
        # Rail F build: and its fee rows
        NW.require_evidence_of_network(evidence, config)  # FIX ROUND 6 (G2): the file must be of this network (its netuid)
        result = PL.rebuild(evidence, clerk_ss58=config.clerk_ss58, legacy_before_day=_cutover_day(config),
                            vetted_rule_approved=config.vetted_record_rule_approved, network=_network_of(config),
                            treasury_fee_address=config.treasury_fee_address,
                            fee_source=_LazyFeeSource(lambda: _chain_fee_source(chain, config)),
                            fee_price_reader=TU.reader_for(config, cache_dir=config.data_dir))
        line = result.shares.members.get(args.hotkey)
        if line is None:
            out.write(f"In the epoch of {evidence['day']} this hotkey has no share (not a member, or excluded).\n")
        else:
            out.write(f"Epoch {evidence['day']} (evidence checked, sha256 {result.evidence_sha256[:16]}...):\n")
            if (evidence.get("inputs") or {}).get("fee_reads"):
                out.write(SINGLE_FILE_FEE_NOTE)
            for name, value in line.to_dict().items():
                if name not in ("hotkey", "uid"):
                    out.write(f"  {name:<18} {value}\n")
    out.write("Next: fund your escrow balance, post your bond, bid on open jobs (docs/MINING.md, sections 5 and 6).\n")
    return EXIT_OK


def cmd_launch_gate(args: argparse.Namespace, out: TextIO, chain_factory: ChainFactory) -> int:
    """The start-call and pow-open gates (v3.1 fix pass, audits C4, C6, X1, X2). Reads the
    chain, prints the owner's command only when the gate passes. Never signs."""
    config = NW.load_config(args.config)
    if config.netuid is None:
        out.write(f"The subnet is not registered on {config.network} yet (netuid is empty in {args.config}).\n")
        return EXIT_ERROR
    gates = _read_json(args.gates, "gate file")
    chain = chain_factory(config.settings(live=False, network_typed=args.network_typed))
    reader = chain if hasattr(chain, "stored_row") else LG.BittensorLaunchReader(chain)
    view = chain.null_view(config.netuid)
    owner_uid = reader.owner_uid(config.netuid)
    seat_uid = view.permit_uids[0] if len(view.permit_uids) == 1 else owner_uid
    stored = reader.stored_row(config.netuid, seat_uid) if seat_uid is not None else None
    if args.stage == LG.STAGE_START:
        report = LG.start_call_gate(
            netuid=config.netuid,
            burn_uid=config.burn_uid,
            owner_uid=owner_uid,
            permit_uids=view.permit_uids,
            stored_row=stored,
            recycle_or_burn=reader.recycle_or_burn(config.netuid),
            gates=gates,
            fallback_burn_uid_checked=args.fallback_burn_uid_checked,
            today=_dt.datetime.now(_dt.timezone.utc).date().isoformat(),  # GFIX2 review GF-07: no future usd_value_on
        )
    else:
        if args.expected_row:
            expected = _read_json(args.expected_row, "expected row")
        else:
            expected = None if config.burn_uid is None else {config.burn_uid: N.U16_MAX}
        min_difficulty = None
        if args.pow_floor is not None:
            pow_reader = chain if hasattr(chain, "pow_state") else RP.BittensorPowReader(chain)
            min_difficulty = pow_reader.pow_state(config.netuid).min_difficulty
        report = LG.pow_open_gate(
            netuid=config.netuid,
            burn_uid=config.burn_uid,
            stored_row=stored,
            expected_row=expected,
            gates=gates,
            min_difficulty=min_difficulty,
            pow_floor=args.pow_floor,
        )
    out.write(json.dumps(report, indent=1, sort_keys=True) + "\n")
    if not report["ok"]:
        out.write("REFUSED: the owner's command is not printed until every line above is fixed\n")
        return EXIT_REFUSED
    return EXIT_OK


def cmd_register_pow(args: argparse.Namespace, out: TextIO, chain_factory: ChainFactory, runner: RP.Runner | None) -> int:
    """Register a miner hotkey by proof of work. Dry run unless --live. Never signs itself."""
    config = NW.load_config(args.config)
    if config.netuid is None:
        out.write(f"The subnet is not registered on {config.network} yet (netuid is empty in {args.config}).\n")
        return EXIT_ERROR
    if args.live and config.network == "finney" and not args.i_understand_mainnet:
        out.write("REFUSED: a live registration on mainnet also needs --i-understand-mainnet\n")
        return EXIT_REFUSED
    command = RP.build_command(
        network=config.network,
        netuid=config.netuid,
        wallet=args.wallet,
        hotkey_name=args.wallet_hotkey,
        workers=args.workers,
        backend=args.backend,
        device=args.device,
        timeout_seconds=args.timeout,
        endpoint=config.endpoint,
    )
    out.write(f"network {config.network}, netuid {config.netuid}: registration by proof of work (no TAO, no fee on a zero-tip direct submit)\n")
    if args.no_preflight:
        out.write("preflight skipped: btcli checks the chain itself when it submits\n")
    else:
        settings = config.settings(live=False, network_typed=args.network_typed)
        chain = chain_factory(settings)
        reader = chain if hasattr(chain, "pow_state") else RP.BittensorPowReader(chain)
        report = RP.preflight(reader, config.netuid, args.hotkey, hashes_per_second=args.hashes_per_second)
        for name, value in sorted(report["facts"].items()):
            out.write(f"  {name:<28} {value}\n")
        if not report["ok"]:
            out.write("REFUSED:\n")
            for item in report["problems"]:
                out.write(f"  - {item}\n")
            return EXIT_REFUSED
    result = RP.register(command, live=args.live, runner=runner)
    out.write(f"command: {result['command']}\n")
    if not result["ran"]:
        out.write("dry run: nothing was run. Add --live to run it; btcli asks you to unlock your own wallet.\n")
        return EXIT_OK
    out.write(f"btcli finished with exit code {result['exit_code']}\n")
    out.write("Once registered, check: python -m roa.economy miner --config ... --hotkey ADDRESS\n")
    return EXIT_OK if result["exit_code"] == 0 else EXIT_ERROR


def _week_evidence(config: NW.NetworkConfig, week_of: str) -> list[dict[str, Any]]:
    import datetime as _dt

    folder = Path(config.data_dir) / "evidence"
    start = _dt.date.fromisoformat(week_of)
    files = []
    for offset in range(7):
        path = folder / f"evidence-{(start + _dt.timedelta(days=offset)).isoformat()}.json"
        if path.exists():
            files.append(_read_json(path, "evidence file"))
    return files


def cmd_weekly(args: argparse.Namespace, out: TextIO, chain_factory: ChainFactory | None = None) -> int:
    """burn-week and split-step: read-only; they print a report and the owner's call."""
    from fractions import Fraction

    from roa.economy import split as SP
    from roa.economy import weekly as W

    config = NW.load_config(args.config)
    readings = _read_json(Path(args.readings), "readings file")
    files = _week_evidence(config, args.week_of)
    pins = _rebuild_pins(config, chain_factory)  # Rail F build: credited fee rows are checked in full
    if args.command == "burn-week":
        report = W.burn_week(
            files,
            {day: int(units) for day, units in readings["miner_emission_units"].items()},
            int(readings["chain_burned_units"]),
            args.option,
            args.week_of,
            legacy_before_day=_cutover_day(config),
            clerk_ss58=config.clerk_ss58,
            vetted_rule_approved=config.vetted_record_rule_approved,  # FIX ROUND 5 (F4)
            rebuild_kwargs=pins,
        )
    else:
        if config.netuid is None:
            out.write("The subnet has no netuid on this network yet.\n")
            return EXIT_ERROR
        # G9 (review G-09): N02 is computed from the week's evidence (outputs.lane_a_scaled); a typed
        # value in the readings is only checked against it
        flag = readings.get("lane_a_over_budget")
        if flag is not None and not isinstance(flag, bool):
            out.write("REFUSED: lane_a_over_budget in the readings must be true or false\n")
            return EXIT_REFUSED
        # G11 (review G10-06): compare on the SAME checked list split_step uses (that week's files only)
        if flag is not None and flag != W.lane_a_over_budget_from(W._checked(files, args.week_of, _cutover_day(config), config.clerk_ss58,
                                                                           config.vetted_record_rule_approved, rebuild_kwargs=pins)):
            out.write("REFUSED: N02: lane_a_over_budget is computed from the week's evidence; the readings disagree\n")
            return EXIT_REFUSED
        if readings.get("price_line") is None:
            out.write("REFUSED: N19: the weekly record carries the full-row price line; price_line is missing from the readings\n")
            return EXIT_REFUSED
        report = W.split_step(
            SP.SplitVector.of(tuple(readings["current_bp"])),
            [Fraction(item) for item in readings["daily_baselines"]],
            files,
            args.week_of,
            config.netuid,
            lane_a_over_budget=flag,
            price_line=readings.get("price_line"),
            legacy_before_day=_cutover_day(config),
            clerk_ss58=config.clerk_ss58,
            vetted_rule_approved=config.vetted_record_rule_approved,  # FIX ROUND 5 (F4)
            rebuild_kwargs=pins,
        )
    target = Path(config.data_dir) / "weekly" / f"{args.command}-{args.week_of}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    out.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    out.write(f"written: {target}\n")
    if args.command == "burn-week" and not str(report["status"]).startswith("reconciled"):
        return EXIT_REFUSED
    return EXIT_OK


# ---------------------------------------------------------------------------
# the parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roa.economy", description="The ROA-Economy (v3): marketplace, scoring, weights.")
    commands = parser.add_subparsers(dest="command", required=True)

    demo = commands.add_parser("demo", help="one month in memory: no network, no key file, no coin")
    demo.add_argument("--out", help="a folder to write the evidence, the ledger and the monthly record to")
    demo.add_argument("--json", action="store_true", help="print the summary as JSON")

    params = commands.add_parser("params", help="the launch parameters and their hash")
    params.add_argument("--params", help="a published parameter file (default: the launch proposal)")

    split = commands.add_parser("split", help="can the owner's emission split target be set today?")
    split.add_argument("--root-term", type=int, required=True, help="root TAO times the global TAO weight (whole number)")
    split.add_argument("--alpha-issued", type=int, required=True, help="alpha this subnet has issued, same unit")
    split.add_argument("--params", help="a published parameter file")

    verify = commands.add_parser("verify", help="recompute an epoch from its evidence file, or check a whole chain")
    which = verify.add_mutually_exclusive_group(required=True)
    which.add_argument("--evidence", help="one evidence file")
    which.add_argument("--evidence-dir", help="a folder of evidence-DAY.json files: the chain is checked from its first day")
    verify.add_argument("--clerk", help="the Clerk's public address (from the network file): a near-copy finding must carry her signature")
    verify.add_argument("--legacy-before", metavar="DAY", help="the network's cut-over day of the alive-floor rule (network file: invariant_rule_from_day): "
                        "an earned day published under the old rule is re-checked only when it lies before this day")
    verify.add_argument("--config", help="your own network file: the Clerk, the cut-over day and the switch of the vetted-buyer "
                        "rule (#9370) are read from it (without it that switch is off, whatever the evidence file says); it also pins "
                        "the network and the treasury_fee_address, and re-reads credited Rail F fee transfers from that chain "
                        "(needed for files with credited fee rows)")

    record = commands.add_parser("record-verify", help="check a monthly record's signatures offline")
    record.add_argument("--bundle", required=True, help="the published monthly-record-bundle file")
    record.add_argument("--owner", required=True, help="the owner's record address (from your own notes)")
    record.add_argument("--operator", help="the operator's address; when given, its signature is required too")

    sign = commands.add_parser("sign", help="sign one marketplace record with your hotkey file")
    sign.add_argument("--domain", required=True, choices=S.DOMAINS)
    sign.add_argument("--record", required=True, help="the record as a JSON file")
    sign.add_argument("--key-path", required=True, help="your hotkey file (owner-only permissions)")

    for name, text in (("validator", "one epoch: checks, evidence, weights"), ("miner", "am I registered, and what did I earn?")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--config", required=True, help="a network configuration file (config/networks/*.json)")
        sub.add_argument("--network-typed", action="store_true", help=argparse.SUPPRESS)
        if name == "validator":
            sub.add_argument("--inputs", required=True, help="the folder with members.json and settled-jobs.json")
            sub.add_argument("--day", required=True, help="the epoch's day, YYYY-MM-DD")
            sub.add_argument("--out", help="where to write the evidence (default: the configuration's data_dir)")
            sub.add_argument("--live", action="store_true", help="really send the weights")
            sub.add_argument("--key-path", help="the operator's proxy key file, for this run only")
            sub.add_argument("--i-understand-mainnet", action="store_true", help="needed for a live write on mainnet")
        else:
            sub.add_argument("--hotkey", required=True, help="your hotkey's public address")
            sub.add_argument("--evidence", help="a published evidence file to read your share from")

    for name, text in (("burn-week", "weekly MinerBurned reconciliation"), ("split-step", "next week's emission vector by the step rule")):
        weekly = commands.add_parser(name, help=text)
        weekly.add_argument("--config", required=True, help="a network configuration file")
        weekly.add_argument("--week-of", required=True, help="the first day of the week, YYYY-MM-DD")
        weekly.add_argument("--readings", required=True, help="a JSON file of chain readings for the week")
        if name == "burn-week":
            weekly.add_argument("--option", choices=("A", "B"), default="B", help="A Reserve UIDs, B owner-coldkey UID")

    gate = commands.add_parser("launch-gate", help="start-call or pow-open gate: prints the owner's call only when it passes")
    gate.add_argument("--config", required=True, help="a network configuration file (config/networks/*.json)")
    gate.add_argument("--network-typed", action="store_true", help=argparse.SUPPRESS)
    gate.add_argument("--stage", required=True, choices=LG.STAGES)
    gate.add_argument("--gates", required=True, help="the gate file (JSON): G1.19 and G1.22 PASS lines with evidence hashes")
    gate.add_argument("--expected-row", help="pow-open: the expected row as {uid: units} (default: the burn row)")
    gate.add_argument("--pow-floor", type=int, help="pow-open: the published MinDifficulty floor")
    gate.add_argument("--fallback-burn-uid-checked", action="store_true", help="start-call: the fallback Burn UID passed G1.22")

    pow_register = commands.add_parser("register-pow", help="register a miner hotkey by proof of work (no TAO needed)")
    pow_register.add_argument("--config", required=True, help="a network configuration file (config/networks/*.json)")
    pow_register.add_argument("--network-typed", action="store_true", help=argparse.SUPPRESS)
    pow_register.add_argument("--hotkey", required=True, help="your hotkey's public address (for the read-only checks)")
    pow_register.add_argument("--wallet", required=True, help="your btcli wallet name (a name, never a key)")
    pow_register.add_argument("--wallet-hotkey", required=True, help="the hotkey name inside that wallet")
    pow_register.add_argument("--workers", type=int, default=4, help="CPU workers, 1-32 (default 4)")
    pow_register.add_argument(
        "--backend", choices=RP.BTCLI_BACKENDS, default=RP.DEFAULT_BACKEND,
        help="cpu (the only backend this tool runs; auto and gpu are refused)",
    )
    pow_register.add_argument("--device", type=int, help="refused: this tool never selects a graphics device")
    pow_register.add_argument("--timeout", type=int, default=300, help="seconds of work before btcli gives up, 1-3600")
    pow_register.add_argument("--hashes-per-second", type=int, default=2_000_000, help="your rate, for the time estimate only")
    pow_register.add_argument("--no-preflight", action="store_true", help="do not read the chain first")
    pow_register.add_argument("--live", action="store_true", help="really run btcli (it asks you to unlock your wallet)")
    pow_register.add_argument("--i-understand-mainnet", action="store_true", help="needed for a live registration on mainnet")
    return parser


def main(
    argv: Sequence[str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    chain_factory: ChainFactory | None = None,
    runner: RP.Runner | None = None,
) -> int:
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)
    made: list[Any] = []
    inner = chain_factory or _default_chain

    def factory(settings: Settings) -> Any:
        # every backend a command opens is kept here so it is closed below, also on an error
        chain = inner(settings)
        made.append(chain)
        return chain

    try:
        return _dispatch(args, out, err, factory, runner)
    finally:
        _close_all(made)


def _close_all(chains: list[Any]) -> None:
    """Close every chain backend a run opened (its SDK client, its block source and the fee
    reader's substrate interfaces). An open websocket keeps the process alive after the result
    is printed, so this runs on every exit path. A close error never hides the run's result."""
    while chains:
        closer = getattr(chains.pop(), "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # pragma: no cover - best effort on the way out
                pass


def _dispatch(args: argparse.Namespace, out: TextIO, err: TextIO, factory: ChainFactory,
              runner: RP.Runner | None) -> int:
    try:
        if args.command == "demo":
            return cmd_demo(args, out)
        if args.command == "params":
            return cmd_params(args, out)
        if args.command == "split":
            return cmd_split(args, out)
        if args.command == "verify":
            return cmd_verify(args, out, factory)
        if args.command == "record-verify":
            return cmd_record_verify(args, out)
        if args.command == "sign":
            return cmd_sign(args, out)
        if args.command == "validator":
            return cmd_validator(args, out, factory)
        if args.command == "miner":
            return cmd_miner(args, out, factory)
        if args.command == "register-pow":
            return cmd_register_pow(args, out, factory, runner)
        if args.command == "launch-gate":
            return cmd_launch_gate(args, out, factory)
        if args.command in ("burn-week", "split-step"):
            return cmd_weekly(args, out, factory)
    except (GuardError, N.NullRefused, PL.FeeRowRefused) as exc:
        err.write(f"REFUSED: {exc}\n")
        return EXIT_REFUSED
    except RoaError as exc:
        err.write(f"ERROR: {exc}\n")
        return EXIT_ERROR
    err.write("unknown command\n")
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())