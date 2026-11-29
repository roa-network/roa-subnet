"""Command line for the judges package.

    python -m roa.judges schedule                 show the public schedule, its hash, and what is missing
    python -m roa.judges draw --item ID --round N --signature HEX
                                                  repeat a draw (works offline; for anyone)
    python -m roa.judges report --db PATH         show the spend report
    python -m roa.judges pause  --db PATH --family NAME --reason TEXT
    python -m roa.judges resume --db PATH --family NAME --reason TEXT
                                                  stop or allow calls to one family (a person's decision, logged)
    python -m roa.judges serve ...                run the spend gateway (internal service)
                                                  with --network-config FILE --market-desk-file FILE the gateway is
                                                  wired to the market's records; it refuses to start when the network
                                                  file names no Council signer. v15r5f: --network-config is REQUIRED
                                                  (no start without a network file); only a LOCAL network file may
                                                  come without --market-desk-file (local testing: nothing is judged).
                                                  v15r5h: a market-wired serve also needs --roa-keys-only, --models FILE
                                                  and --models-sha256 PIN (the reviewed models file: the gateway takes
                                                  only a service with pinned models)

No command here prints a key. "schedule" prints the NAMES of environment variables
that are not set, never their values.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Sequence

from roa.judges import panel
from roa.judges.budget import Caps, SpendLedger, validate_against_caps
from roa.judges.drand import DrandPulse, seed_from_pulse, serve_round_source
from roa.judges.families import ScheduleError, load_schedule, readiness
from roa.judges.keyfiles import environ_with_key_files, roa_keys_only_preflight


def _print(data: object) -> None:
    json.dump(data, sys.stdout, indent=2, sort_keys=True, ensure_ascii=False)
    sys.stdout.write("\n")


def cmd_schedule(args: argparse.Namespace) -> int:
    schedule = load_schedule(args.config)
    validate_against_caps(schedule, Caps())
    families = []
    for family in sorted(schedule.families, key=lambda f: f.family_id):
        state = readiness(family, environ_with_key_files(schedule, os.environ))
        families.append({"family_id": family.family_id, "enabled": family.enabled, "ready": state.ready, "missing": list(state.missing)})
    _print(
        {
            "source": schedule.source,
            "schedule_hash": schedule.schedule_hash(environ_with_key_files(schedule, os.environ)),
            "draw_pool": [f.family_id for f in schedule.draw_pool()],
            "readiness": families,
            "public_schedule": schedule.public_dict(environ_with_key_files(schedule, os.environ)),
        }
    )
    not_ready = [f["family_id"] for f in families if f["enabled"] and not f["ready"]]
    if args.strict and not_ready:
        sys.stderr.write("enabled but not ready: " + ", ".join(not_ready) + "\n")
        return 2
    return 0


def cmd_draw(args: argparse.Namespace) -> int:
    schedule = load_schedule(args.config)
    pulse = DrandPulse(round=args.round, signature=bytes.fromhex(args.signature.removeprefix("0x")))
    seed = seed_from_pulse(pulse)
    pool = [f.family_id for f in schedule.draw_pool()]
    draw = panel.draw_panel(args.item, seed, pool, tier_s_share_bp=schedule.tier_s_share_bp, exclude=args.exclude or ())
    _print({"drand": pulse.to_dict(), "draw": draw.to_dict(), "sampled_half": panel.sampled_half(args.item, seed)})
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    ledger = SpendLedger(args.db)
    try:
        _print(ledger.report(args.month))
    finally:
        ledger.close()
    return 0


def cmd_pause_resume(args: argparse.Namespace) -> int:
    schedule = load_schedule(args.config)
    schedule.get(args.family)  # an unknown family raises KeyError below
    if not args.reason.strip():
        raise ValueError("give a reason; it is written to the spend ledger's event log")
    ledger = SpendLedger(args.db)
    try:
        if args.command == "pause":
            ledger.pause_family(args.family, args.reason)
        else:
            ledger.resume_family(args.family, args.reason)
        _print({"family": args.family, "action": args.command, "paused_now": ledger.paused()})
    finally:
        ledger.close()
    return 0


#: v15r5f (an owner ruling): how 'serve' refuses a start that names no network file
SERVE_NEEDS_NETWORK = ("REFUSED: 'serve' does not start without --network-config (the network file) and "
                       "--market-desk-file: the Council signer settings are required on every network except local "
                       "testing, and without a network file the network is not known (owner ruling #10916). Local "
                       "testing: give the LOCAL network file alone")
#: v15r5f: what 'serve' says on stderr when it starts for local testing (no market wired)
SERVE_LOCAL_TESTING = ("LOCAL TESTING ONLY: the network file is the local one and no market is wired; every POST "
                       "/v1/judge is refused (nothing is judged, nothing is spent)")


#: v15r5h (audit V15R5G review High 2): how 'serve' refuses a market-wired start that could never pass the gateway's own
#: check of its service (gateway.verify_service: built ROA-keys-only, models PINNED and bound in the run guard)
SERVE_NEEDS_MODELS = ("REFUSED: a market-wired 'serve' (--network-config with --market-desk-file) needs --roa-keys-only, "
                      "--models (the reviewed models file) and --models-sha256 (its pin): the gateway takes only a "
                      "keys-only service whose models are pinned and bound to the run guard")


def serve_models(models: str | None, models_sha256: str | None, *, market_wired: bool,
                 roa_keys_only: bool) -> tuple[bytes | None, str | None]:
    """v15r5h (audit V15R5G review High 2): the reviewed models file of 'serve' and its pin, read and checked BEFORE the
    spend ledger, the run guard or any other store is opened. Returns (the file's bytes, the pin) or (None, None).

    v15r5g built the keys-only service of 'serve' without any models pin, so its provenance said models_sha256=None,
    and gateway.verify_service refuses exactly that for a market-wired gateway ('models-not-pinned'): no real
    market-wired 'serve' could start (the one test that showed a start had replaced the service and create_app).
    Now the two flags feed the ONE builder (JudgeService.roa_keys_only_service checks the bytes against the pin
    again and binds the pin in the run guard); the gateway's check is unchanged. A market-wired start without
    --roa-keys-only or without the two flags is refused here, at once and with one text. Every refusal is a
    ValueError (main() prints it, exit 1); nothing was written."""
    if (models is None) != (models_sha256 is None):
        raise ValueError("--models and --models-sha256 are given together (the reviewed models file and its sha256 pin)")
    if market_wired and (not roa_keys_only or models is None):
        raise ValueError(SERVE_NEEDS_MODELS)
    if models is None or models_sha256 is None:
        return None, None
    if not roa_keys_only:
        raise ValueError("--models and --models-sha256 belong to a --roa-keys-only gateway (pinned models are part of its "
                         "provenance); without --roa-keys-only they are refused, never ignored")
    import hashlib

    # v15r5i (audit V15R5H review L-4): the pin has the FORM of a sha256 (64 hex characters) before any file is read. A
    # mistyped or cut pin was refused before too, but as 'does not match', which sent the reader to the models file
    pin = models_sha256.strip().lower()
    if len(pin) != 64 or any(char not in "0123456789abcdef" for char in pin):
        raise ValueError("--models-sha256 is not a sha256 pin (64 hex characters): start refused")
    try:
        with open(models, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise ValueError(f"the models file cannot be read: {exc.strerror or exc}") from None
    if hashlib.sha256(data).hexdigest() != pin:
        raise ValueError("the models file does not match --models-sha256 (its reviewed pin): start refused")
    return data, pin


def _need_network_file(network_config: str | None) -> None:
    """v15r5f (an owner ruling): the judge gateway does not start without its network file. v15r5e started a
    bare 'serve' (no --network-config, no --market-desk-file) and refused each request (503); now the START is refused
    outright, before the schedule, the spend ledger or the run guard is opened. The one exception is local testing,
    and it is read from the network file itself (network "local"), never claimed by a flag: serve_market_source."""
    if network_config is None:
        raise ValueError(SERVE_NEEDS_NETWORK)


def serve_market_source(network_config: str | None, market_desk_file: str | None, callers: Sequence[str] = ()) -> object | None:
    """v15r5e (an owner ruling; audit V15R5D review M-A / review High): the market record source of 'serve'.

    Neither flag: None - the gateway starts without a market and refuses every POST /v1/judge (503): nothing is
    judged and nothing is spent (not a funded mode). Both flags: the network file is read FIRST, and a file that
    names no fit Council signer (council_signer + council_signer_key_type) REFUSES the start - before the spend
    ledger, the run guard or any other store is opened. The Council signer is never one of this gateway's own
    addresses (the gateway hotkey, a trusted caller: the validator's Desk calls the gateway, and the Desk never
    decides a hold). The source itself only READS the Desk file's judging records (it holds no key, takes no lock,
    writes nothing): roa.economy.market.DeskFileJudgeFields. Every refusal is a ValueError (main() prints it, exit 1).

    v15r5f (an owner ruling): cmd_serve refuses a start without --network-config BEFORE this call
    (_need_network_file), so the 'neither flag' answer below is no longer reachable from the command line. A network
    file WITHOUT --market-desk-file is taken for ONE network only: the local one (local testing: None, no market,
    every POST /v1/judge refused). On testnet and mainnet the two flags still go together, and the Council signer is
    required. A LOCAL file given WITH a Desk file is a market-wired start like any other: its signer is required too."""
    if network_config is None and market_desk_file is None:
        return None
    together = ("--network-config and --market-desk-file are given together (the market's network file and "
                "the path of its Desk file)")
    if network_config is None:
        raise ValueError(together)
    if market_desk_file is not None and not market_desk_file.strip():
        raise ValueError("--market-desk-file must be the path of the marketplace's Desk file")
    from roa.common.config import NETWORK_LOCAL
    from roa.common.errors import RoaError
    from roa.economy.market import DeskFileJudgeFields
    from roa.economy.networks import load_config, same_account

    try:
        config = load_config(network_config)
        if market_desk_file is None:
            if config.network != NETWORK_LOCAL:
                raise ValueError(together + f"; only a local network file may come alone, and this one is for {config.network}")
            return None  # local testing: no market is wired
        settings = config.hold_decision_settings()
        for address in callers:
            if same_account(settings["hold_decision_signer"], address):
                raise ValueError("REFUSED: the Council signer of the network file is one of this gateway's own addresses "
                                 "(the gateway hotkey or a trusted caller): the Desk never decides a hold")
        return DeskFileJudgeFields(market_desk_file, network=config.network, council_signer=settings["hold_decision_signer"],
                                   council_signer_key_type=settings["hold_decision_key_type"])
    except RoaError as exc:
        raise ValueError(str(exc)) from None


def cmd_serve(args: argparse.Namespace) -> int:
    from roa.judges.service import JudgeService

    # v15r5e (an owner ruling): FIRST, before the schedule, the spend ledger or the run guard: a market-wired
    # gateway does not start on a network whose file names no Council signer
    # v15r5f (an owner ruling): and no gateway starts without a network file at all (v15r5e started a bare
    # 'serve' and refused each request). Local testing is the local network file given alone.
    _need_network_file(args.network_config)
    market = serve_market_source(args.network_config, args.market_desk_file,
                                 [args.gateway_hotkey] + [entry.partition(":")[0] for entry in args.trusted_caller])
    # v15r5h (audit V15R5G review High 2): the reviewed models file and its pin, also before any store is opened. A
    # market-wired start needs them and --roa-keys-only (the gateway refuses every other service: verify_service).
    models_bytes, models_pin = serve_models(getattr(args, "models", None), getattr(args, "models_sha256", None),
                                            market_wired=market is not None,
                                            roa_keys_only=bool(args.roa_keys_only))
    if market is None and args.network_config is not None:
        sys.stderr.write(SERVE_LOCAL_TESTING + "\n")
    schedule = load_schedule(args.config)
    caps = Caps()
    if args.month_usd is not None or args.day_usd is not None:
        month = int(round((args.month_usd if args.month_usd is not None else caps.month_microusd / 1e6) * 1_000_000))
        day = int(round((args.day_usd if args.day_usd is not None else min(caps.day_microusd, month) / 1e6) * 1_000_000))
        caps = Caps(month_microusd=month, day_microusd=min(day, month), item_microusd=min(caps.item_microusd, day, month))
    guard_flags = (args.run_hard_usd, args.run_abort_usd, args.run_headroom_usd, args.run_state)
    if any(v is not None for v in guard_flags) and not all(v is not None for v in guard_flags):
        # v10/v11: no default ever moves the abort line or drops the persisted state
        raise ValueError("--run-hard-usd, --run-abort-usd, --run-headroom-usd and --run-state are given together")
    if args.run_state is not None and (not args.run_state.strip() or args.run_state.strip() == ":memory:"):
        # v12 (audit V11 review M6 / review M6 / review INFO-3): the guard state is a file on disk
        raise ValueError("--run-state must be a file on disk (':memory:' is not a persisted run)")
    if args.run_headroom_usd is not None and args.run_headroom_usd <= 0:
        raise ValueError("--run-headroom-usd must be above 0")
    paid = any(f.enabled and not f.is_local for f in schedule.families)
    if paid and args.run_hard_usd is None:
        # v11 (audit V10 review M1 / review L3 / review L2): 'serve' never runs paid families without a persisted guard
        raise ValueError("serve with paid (outside) families needs the run guard: --run-hard-usd --run-abort-usd "
                         "--run-headroom-usd --run-state (the 615 run uses 'run615', never 'serve')")
    ledger = SpendLedger(args.db, caps=caps)
    if args.run_hard_usd is not None:
        from roa.judges.runguard import RunGuard

        hard = int(round(args.run_hard_usd * 1_000_000))
        abort = int(round(args.run_abort_usd * 1_000_000))
        head = int(round(args.run_headroom_usd * 1_000_000))
        RunGuard(hard, abort, headroom_microusd=head, overbill_pct=200, state_path=args.run_state, require_bounded=True).attach(ledger)
    if args.roa_keys_only:
        problems = roa_keys_only_preflight(schedule, os.environ)
        if problems:
            raise ValueError("ROA-keys-only preflight failed (names only): " + ", ".join(problems))
    # v15r4 (audit V15R2 review NEW-L2): the gateway's round source is built here, before the services and the
    # server stack: every pulse it hands on is vouched for (the pinned quicknet key + the BLS check), and a
    # keys-only gateway uses the pinned relays only - a start with ROA_DRAND_RELAYS set is refused (a
    # DrandError: main() prints it and returns 1).
    rounds = serve_round_source(os.environ, roa_keys_only=bool(args.roa_keys_only))
    from roa.judges.adapters import default_adapters

    # v11 (audit V10 review M3 / review M3 / review L2): a keys-only gateway also ignores ambient proxies
    if args.roa_keys_only:
        # v13 (audit V12 review M6 / review M6): provenance builder; the key folder is bound to the run guard
        from roa.judges.keyfiles import KEYS_DIR_ENV

        if args.run_state is None:
            raise ValueError("--roa-keys-only needs the persisted run guard (--run-* flags): the key folder is bound to it")
        # v15r5h: with --models / --models-sha256 the builder verifies the bytes against the pin, binds the pin in the
        # run guard and records it in the service's provenance (what a market-wired gateway requires)
        pinned = {} if models_bytes is None else {"models_bytes": models_bytes, "models_sha256": models_pin}
        service = JudgeService.roa_keys_only_service(schedule, ledger, key_dir=os.environ.get(KEYS_DIR_ENV, ""),
                                                     base_environ=os.environ, **pinned)
    else:
        service = JudgeService(schedule, ledger, default_adapters(trust_env=True),
                               environ=environ_with_key_files(schedule, os.environ, roa_keys_only=False))
    import uvicorn  # v11: imported after the money checks, so a refused start never needs the server stack

    from roa.judges.gateway import create_app

    trusted: dict[str, str] = {}
    for entry in args.trusted_caller:
        address, _, key_type = entry.partition(":")
        trusted[address] = key_type or "sr25519"
    # v11: without a market source POST /v1/judge refuses (503). v15r5e: 'serve' attaches the market's read-only record
    # source when --network-config and --market-desk-file are given (serve_market_source, checked at the top); with a
    # market create_app takes a verified ROA-keys-only service only (gateway.verify_service), else the start is refused
    app = create_app(service, gateway_hotkey_ss58=args.gateway_hotkey, trusted_callers=trusted, rounds=rounds, market=market)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info", access_log=False)
    return 0


def _usd(value: float) -> int:
    return int(round(value * 1_000_000))


def cmd_run615(args: argparse.Namespace) -> int:
    """v10/v11: build the ONE 615 runner (shared persisted guard over MAIN + DRAIN + P0, ROA keys only,
    pinned schedule/models). Without --execute: preflight report only, no outside call. With
    --execute --phases FILE --out FILE: run P0..P12 end to end (the only paid command)."""
    from roa.judges.run615 import Runner615

    if args.execute and not (args.phases and args.out):
        raise ValueError("--execute needs --phases and --out")
    if args.phases and not args.phases_sha256:
        raise ValueError("--phases needs --phases-sha256 (the reviewed plan's pin)")
    base = Caps()

    def caps(month: float, day: float) -> Caps:
        m, d = _usd(month), _usd(day)
        return Caps(month_microusd=m, day_microusd=min(d, m), item_microusd=min(base.item_microusd, d, m),
                    call_microusd=min(base.call_microusd, d, m))

    runner = Runner615(
        schedule_path=args.schedule, schedule_sha256=args.schedule_sha256, models_path=args.models, models_sha256=args.models_sha256,
        main_db=args.main_db, drain_db=args.drain_db, guard_db=args.guard_db,
        hard_microusd=_usd(args.hard_usd), abort_microusd=_usd(args.abort_usd), headroom_microusd=_usd(args.headroom_usd),
        overbill_pct=args.overbill_pct,
        main_caps=caps(args.main_month_usd, args.main_day_usd), drain_caps=caps(args.drain_month_usd, args.drain_day_usd),
        environ=os.environ, run_id=args.run_id,
    )
    try:
        if args.phases:
            runner.preflight(args.phases, args.phases_sha256)  # v14: validated in full AND its pin bound in the guard
        if not args.execute:
            _print({"guard": runner.guard.report(), "local": runner.local_status, "ready": "preflight-passed"})
            return 0
        summary = runner.run(args.phases, args.out, args.phases_sha256)
        _print(summary)
        return 0 if summary.get("stopped") is None else 3
    finally:
        runner.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roa.judges", description="ROA judges: schedule, draw, spend report, gateway")
    parser.add_argument("--config", default=None, help="path of the Judge Schedule (default: $ROA_JUDGE_SCHEDULE or the shipped template)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("schedule", help="show the public schedule and what is missing")
    p.add_argument("--strict", action="store_true", help="exit with 2 when an enabled family is not ready")
    p.set_defaults(func=cmd_schedule)

    p = sub.add_parser("draw", help="repeat the draw for one item")
    p.add_argument("--item", required=True, help="the item id")
    p.add_argument("--round", required=True, type=int, help="the drand round number written in the snapshot")
    p.add_argument("--signature", required=True, help="the round's signature, hex")
    p.add_argument("--exclude", action="append", help="family left out for this item (repeatable)")
    p.set_defaults(func=cmd_draw)

    p = sub.add_parser("report", help="show the spend report")
    p.add_argument("--db", required=True, help="path of the spend ledger (SQLite file)")
    p.add_argument("--month", default=None, help="YYYY-MM (default: this month, UTC)")
    p.set_defaults(func=cmd_report)

    for name, text in (("pause", "stop calls to one family"), ("resume", "allow calls to one family again, after a person has reviewed it")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--db", required=True, help="path of the spend ledger (SQLite file)")
        p.add_argument("--family", required=True, help="family id, for example kimi")
        p.add_argument("--reason", required=True, help="why; written to the event log")
        p.set_defaults(func=cmd_pause_resume)

    p = sub.add_parser("serve", help="run the spend gateway (internal service)")
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default: loopback)")
    p.add_argument("--port", type=int, default=8791)
    p.add_argument("--db", required=True, help="path of the spend ledger (SQLite file)")
    p.add_argument("--gateway-hotkey", required=True, help="public address that requests must be signed for")
    p.add_argument("--trusted-caller", action="append", required=True, help="address[:key type] of an allowed caller (repeatable)")
    p.add_argument("--month-usd", type=float, default=None, help="month cap of this ledger in USD (default: the founding cap)")
    p.add_argument("--day-usd", type=float, default=None, help="day cap of this ledger in USD")
    p.add_argument("--run-hard-usd", type=float, default=None, help="run-wide hard ceiling in USD (RunGuard)")
    p.add_argument("--run-abort-usd", type=float, default=None, help="run-wide abort line in USD (RunGuard, sticky)")
    p.add_argument("--roa-keys-only", action="store_true", help="refuse to start if a provider credential is set in the environment")
    p.add_argument("--run-state", default=None, help="RunGuard state file (persisted run total and abort latch)")
    p.add_argument("--run-headroom-usd", type=float, default=None, help="run-wide headroom in USD (RunGuard; with the other --run-* flags)")
    p.add_argument("--models", default=None,
                   help="v15r5h: the reviewed models file of a --roa-keys-only gateway (the form 'run615 --models' takes); with "
                        "--models-sha256. REQUIRED for a market-wired start (--market-desk-file)")
    p.add_argument("--models-sha256", default=None, help="v15r5h: the sha256 pin of --models (bound to the run guard)")
    p.add_argument("--network-config", default=None,
                   help="the market's network file (config/networks/<network>.json); with --market-desk-file. REQUIRED: "
                        "no start without it. The start is refused when the file names no Council signer; only the "
                        "local network file may come without --market-desk-file (local testing, nothing is judged)")
    p.add_argument("--market-desk-file", default=None,
                   help="the marketplace's Desk file: the gateway READS the judging records of market jobs from it "
                        "(with --network-config); without both, every POST /v1/judge is refused")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("run615", help="testnet 615 run: the one runner (shared persisted guard); preflight, or --execute P0..P12")
    for flag in ("--main-db", "--drain-db", "--guard-db", "--schedule", "--schedule-sha256", "--models", "--models-sha256", "--run-id"):
        p.add_argument(flag, required=True)
    for flag in ("--hard-usd", "--abort-usd", "--headroom-usd", "--main-month-usd", "--main-day-usd", "--drain-month-usd", "--drain-day-usd"):
        p.add_argument(flag, required=True, type=float)  # v10: required, no defaults that could raise the cap
    p.add_argument("--overbill-pct", required=True, type=int, help="v11: open calls counted at this percent of worst (>= 200)")
    p.add_argument("--phases", default=None, help="reviewed phases file (roa.run615-phases/1), P1..P12")
    p.add_argument("--phases-sha256", default=None, help="v12: sha256 pin of the phases file (required with --phases)")
    p.add_argument("--out", default=None, help="results file (JSON lines, appended; a restart resumes)")
    p.add_argument("--execute", action="store_true", help="make the paid calls (without it: preflight only)")
    p.set_defaults(func=cmd_run615)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except KeyError as exc:
        sys.stderr.write(f"error: unknown family or record {exc}\n")
        return 1
    except (ScheduleError, panel.PanelError, ValueError, RuntimeError) as exc:  # v11: RunStateInUse / RunAborted too
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
