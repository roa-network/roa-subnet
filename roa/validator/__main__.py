"""The validator's role command (docs/14, section 8; Validating Guide, 16, section 6.5).

    python -m roa.validator
        Says what this run is set to do. Reads no chain, loads no key, sends nothing.

    python -m roa.validator --publish-dir DIR [--day YYYY-MM-DD]
        Rebuilds the day's weight vector from the published evidence file and shows
        it. Reads no chain, loads no key, sends nothing.

    ... --network local --netuid N --validator-hotkey ADDRESS --operator-address ADDRESS
        Also asks that chain, read-only, whether the weights call would pass.

    ... --live --network ... --netuid N --validator-hotkey ADDRESS --key-path FILE
        Really sends, through the weights-only proxy, after the guard has passed.
        On the public network it also needs --i-understand-mainnet.

    ... --loop [--every-seconds N] [--cycles N]
        The Operator's scheduler, minimal: the same step again every N seconds
        (default 300; one tempo is about 72 minutes). Each cycle takes the latest
        published day and sends its vector when it is due (a preview unless --live).
        When no valid new vector can be made, the last valid one is sent again under
        the outage rule (section 6.4). It publishes nothing and does not close the
        Treasury day; those jobs are not built yet.

    --commit-reveal on|off
        The weights commit-reveal setting the scoring law expects. Default: off on
        finney (mainnet, owner decision #7257 item 4), on on every other network
        (testnet 615, #6387 item 1). A send is refused when the chain's setting differs.

Rule S13: the default is a preview. Only --live signs and sends. The network is
always named. The key is read only from the file named with --key-path, and only
after the guard has passed. No coldkey is ever given to this program: the key here is
the Operator's own hotkey, which holds a proxy that can send weights and nothing else.

Without --loop this command sends one day's vector once.

Exit codes: 0 done (a preview, or a send, or a send that was not due); 1 an error;
2 refused by the guard or by a check of the vector. In every case but a completed
send, nothing was sent.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Sequence, TextIO

from roa.common.config import NETWORK_FINNEY, add_cli_arguments, settings_from_args
from roa.common.errors import ConfigError, GuardError, RoaError

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_REFUSED = 2
STATE_FILE = "weights-sender.json"
NOTHING_SENT = "nothing was signed or sent"
#: A send that returns this reason means no valid NEW vector exists: the outage rule applies.
OUTAGE_REASONS = ("the vector's 24 hours are over",)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m roa.validator",
        description="Preview (default) or send one day's weight vector as the Operator, through the weights-only proxy.",
    )
    add_cli_arguments(parser)
    parser.add_argument("--publish-dir", default=None, help="the publish folder that holds the day's evidence file and final Gazette")
    parser.add_argument("--day", default=None, help="the day, like 2026-11-12 (default: the latest published day)")
    parser.add_argument("--operator-address", default=None, help="the public address of the Operator's key, for a preview against a chain. Never a key")
    parser.add_argument("--commit-reveal", choices=("on", "off"), default=None, help="the weights commit-reveal setting the scoring law expects (default: off on finney, #7257; on elsewhere, #6387); a send is refused when the chain differs")
    parser.add_argument("--loop", action="store_true", help="repeat every --every-seconds: send each day's vector when due, outage rule when no new vector can be made (a preview unless --live)")
    parser.add_argument("--every-seconds", type=int, default=300, help="with --loop: seconds between two cycles (default 300)")
    parser.add_argument("--cycles", type=int, default=0, help="with --loop: stop after this many cycles (default 0: until stopped)")
    return parser


def expected_commit_reveal(args: argparse.Namespace, settings: Any) -> bool:
    """The weights commit-reveal setting the law expects for this run: --commit-reveal when
    it is given, else off on mainnet (#7257 item 4) and on everywhere else (#6387 item 1)."""
    chosen = getattr(args, "commit_reveal", None)
    if chosen is not None:
        return chosen == "on"
    return getattr(settings, "network", None) != NETWORK_FINNEY


def _rules(args: argparse.Namespace, settings: Any) -> Any:
    from roa.validator.weights import SendRules

    return SendRules(expect_commit_reveal=expected_commit_reveal(args, settings))


def _default_chain(settings: Any) -> Any:
    from roa.common.chain import BittensorBackend

    return BittensorBackend(settings)


def _day_vector(publish_dir: str, day: Optional[str]) -> dict[str, Any]:
    """Rebuild a day's vector from the published evidence; refuse when it is not the published one."""
    from roa.api.store import PublishStore
    from roa.validator import daily

    store = PublishStore(publish_dir)
    day = day or store.latest_day()
    if day is None:
        raise ConfigError(f"no day is published in {publish_dir}")
    evidence, gazette, citizens = store.evidence(day), store.gazette(day), store.citizens()
    for name, document in (("evidence file", evidence), ("Gazette", gazette), ("list of citizens", citizens)):
        if document.manifest_ok is False:
            raise ConfigError(f"the {name} of {day} does not match the manifest of the publish folder")
    if gazette.data.get("status") != "final":
        raise ConfigError(f"the Gazette of {day} is not final; only a final vector is sent")
    rebuilt = daily.rebuild(evidence.data)
    result = rebuilt.result
    published = gazette.data.get("vector_sha256")
    if published != result.vector.sha256:
        raise ConfigError(f"the vector rebuilt from the evidence of {day} is not the one the Gazette names; {NOTHING_SENT}")
    hotkeys = {int(row["uid"]): str(row["hotkey"]) for row in citizens.data.get("citizens", []) if isinstance(row.get("uid"), int)}
    return {"day": day, "result": result, "published": published, "registry_hotkeys": hotkeys, "evidence_sha256": evidence.sha256}


def run(
    args: argparse.Namespace,
    settings: Any,
    *,
    chain_factory: Optional[Callable[[Any], Any]] = None,
    key_loader: Optional[Callable[[str], Any]] = None,
    clock: Optional[Callable[[], datetime]] = None,
) -> dict[str, Any]:
    from roa.common.guard import WriteGuard

    live = not settings.is_dry_run
    report: dict[str, Any] = {"program": "roa.validator", "mode": "live" if live else "dry-run", "settings": settings.public_summary(), "sent": False}
    if args.publish_dir is None:
        if live:
            raise ConfigError(f"--live needs --publish-dir: without a published day there is nothing to send; {NOTHING_SENT}")
        report["guard"] = WriteGuard(settings).describe()
        report["note"] = f"preview only: no chain was read, no key was loaded, {NOTHING_SENT}"
        report["next"] = "name a publish folder with --publish-dir to preview a day's weight vector"
        return report

    found = _day_vector(args.publish_dir, args.day)
    result = found["result"]
    report["day"] = found["day"]
    report["evidence_sha256"] = found["evidence_sha256"]
    report["vector"] = {
        "sha256": result.vector.sha256,
        "entries": len(result.vector.uids),
        "largest": max(result.vector.units) if result.vector.units else 0,
        "uids": list(result.vector.uids),
        "units": list(result.vector.units),
    }
    if not live and not settings.network_explicit:
        report["note"] = f"preview only: the vector was rebuilt from the published evidence and is the published one; no chain was read, no key was loaded, {NOTHING_SENT}"
        report["next"] = "add --network (and --operator-address) to ask that chain, read-only, whether the call would pass; add --live to send"
        return report

    from roa.validator.weights import SenderState, WeightSender

    if not live and not args.operator_address:
        raise ConfigError(f"a preview against a chain needs --operator-address, the public address of the Operator's key; {NOTHING_SENT}")
    state_path = os.path.join(settings.data_dir, STATE_FILE)
    state = SenderState.load(state_path) if live else SenderState()
    chain = (chain_factory or _default_chain)(settings)
    try:
        extra = {"key_loader": key_loader} if key_loader is not None else {}
        sender = WeightSender(settings, chain, state, rules=_rules(args, settings), **extra)
        if not live:
            plan = sender.plan(result, published_sha256=found["published"], registry_hotkeys=found["registry_hotkeys"], operator_address=args.operator_address)
            report["plan"] = plan
            report["note"] = f"preview only: the chain was read, no key was loaded, {NOTHING_SENT}"
            return report
        now = (clock or (lambda: datetime.now(timezone.utc)))()
        outcome = sender.send(result, published_sha256=found["published"], registry_hotkeys=found["registry_hotkeys"], now=now)
        os.makedirs(settings.data_dir, mode=0o700, exist_ok=True)
        state.save(state_path)
        report["send"] = outcome
        report["sent"] = bool(outcome.get("sent"))
        if not report["sent"]:
            report["note"] = f"not sent: {outcome.get('reason')}; {NOTHING_SENT}"
        return report
    finally:
        close = getattr(chain, "close", None)
        if callable(close):
            close()


def _outage_send(
    args: argparse.Namespace,
    settings: Any,
    *,
    chain_factory: Optional[Callable[[Any], Any]],
    key_loader: Optional[Callable[[str], Any]],
    now: datetime,
) -> dict[str, Any]:
    """Section 6.4 inside the loop: no valid new vector, so the last valid one is sent
    again (at most 48 hours, citizens the chain replaced left out)."""
    from roa.validator.weights import SenderState, VectorRefused, WeightSender

    state_path = os.path.join(settings.data_dir, STATE_FILE)
    state = SenderState.load(state_path)
    chain = (chain_factory or _default_chain)(settings)
    try:
        extra = {"key_loader": key_loader} if key_loader is not None else {}
        sender = WeightSender(settings, chain, state, rules=_rules(args, settings), **extra)
        try:
            outcome = sender.send_outage_vector(now=now)
        except VectorRefused as exc:
            return {"sent": False, "refused": list(exc.failures)}
        os.makedirs(settings.data_dir, mode=0o700, exist_ok=True)
        state.save(state_path)
        return outcome
    finally:
        close = getattr(chain, "close", None)
        if callable(close):
            close()


def run_loop(
    args: argparse.Namespace,
    settings: Any,
    *,
    out: TextIO,
    chain_factory: Optional[Callable[[Any], Any]] = None,
    key_loader: Optional[Callable[[str], Any]] = None,
    clock: Optional[Callable[[], datetime]] = None,
    sleep: Optional[Callable[[float], Any]] = None,
) -> int:
    """The minimal scheduler. One JSON line per cycle. A guard refusal stops the loop
    (waiting does not change it); any other failure is reported and the next cycle
    tries again. In a preview nothing is ever signed or sent."""
    from roa.api.store import BadPublication, NotPublished
    from roa.validator.weights import VectorRefused

    live = not settings.is_dry_run
    if live and args.publish_dir is None:
        raise ConfigError(f"--loop --live needs --publish-dir; {NOTHING_SENT}")
    if not live and settings.network_explicit and args.publish_dir and not args.operator_address:
        raise ConfigError(f"a preview against a chain needs --operator-address; {NOTHING_SENT}")
    if args.every_seconds < 1 or args.cycles < 0:
        raise ConfigError("--every-seconds must be at least 1 and --cycles at least 0")
    clock = clock or (lambda: datetime.now(timezone.utc))
    sleep = sleep or time.sleep
    cycle = 0
    while True:
        cycle += 1
        try:
            report = run(args, settings, chain_factory=chain_factory, key_loader=key_loader, clock=clock)
            stale = live and not report.get("sent") and (report.get("send") or {}).get("reason") in OUTAGE_REASONS
        except GuardError:
            raise
        except (VectorRefused, RoaError, NotPublished, BadPublication, ValueError, OSError) as exc:
            report = {
                "program": "roa.validator",
                "mode": "live" if live else "dry-run",
                "sent": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
            stale = live
        if stale:
            report["outage"] = _outage_send(args, settings, chain_factory=chain_factory, key_loader=key_loader, now=clock())
            report["sent"] = bool(report["outage"].get("sent"))
        report["cycle"] = cycle
        out.write(json.dumps(report, sort_keys=True, default=str) + "\n")
        out.flush()
        if args.cycles and cycle >= args.cycles:
            return EXIT_OK
        sleep(args.every_seconds)


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    environ: Optional[Mapping[str, str]] = None,
    out: Optional[TextIO] = None,
    err: Optional[TextIO] = None,
    chain_factory: Optional[Callable[[Any], Any]] = None,
    key_loader: Optional[Callable[[str], Any]] = None,
    clock: Optional[Callable[[], datetime]] = None,
    sleep: Optional[Callable[[float], Any]] = None,
) -> int:
    from roa.api.store import BadPublication, NotPublished
    from roa.validator.weights import VectorRefused

    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    args = build_parser().parse_args(argv)
    try:
        settings = settings_from_args(args, os.environ if environ is None else environ)
        if args.loop:
            return run_loop(args, settings, out=out, chain_factory=chain_factory, key_loader=key_loader, clock=clock, sleep=sleep)
        report = run(args, settings, chain_factory=chain_factory, key_loader=key_loader, clock=clock)
    except (GuardError, VectorRefused) as exc:
        err.write(f"refused: {type(exc).__name__}: {exc}\n{NOTHING_SENT}\n")
        return EXIT_REFUSED
    except (RoaError, NotPublished, BadPublication, ValueError, OSError) as exc:
        err.write(f"error: {type(exc).__name__}: {exc}\n{NOTHING_SENT}\n")
        return EXIT_ERROR
    out.write(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
