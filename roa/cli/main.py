"""The ``roa`` command: arguments, sub-commands and exit codes (docs/14, section 6).

    roa up        the demonstration on this machine (docs/14, sections 5 and 7)
    roa status    mode, block, demo day, addresses
    roa verify    rebuild each day's ranking and vector from the published evidence file
    roa down      stop what "up" started; with --purge, ask, then delete the data directory
    roa doctor    step 0 only: check the machine; changes nothing
    roa version   versions, the chain image, the hash of the scoring parameters
    roa demo      the scenarios of the second release (listed; none is built yet)

Exit codes (roa.cli.errors): 0 done; 1 an unexpected error, or a command line that
cannot be read; 2 stopped by a safety rule; 3 something needed is missing, or nothing
is running; 4 "verify" found a difference; 5 the user said no, or there was no
terminal to ask.

Rules kept in this file:

- Nothing at the top of this file makes a key or opens a connection. Each command
  imports what it needs when it runs (rules S5 and S9).
- Every command that is given a data directory checks it before it reads anything in
  it: never inside a wallet directory, never a directory this program did not make
  (rules S3 and S11).
- The program asks two questions only: "Continue? [y/N]" before "up" does anything,
  and the question of "down --purge". Neither asks for a secret (rule S4).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Sequence, TextIO

from roa.cli.errors import EXIT_ERROR, EXIT_OK, Declined, Different, Missing, SafetyStop, Stop

DEFAULT_PORT = 8787  # [A] docs/14, section 6
DEFAULT_DATA_DIR = "./roa-demo"
DEFAULT_CITIZENS = 16
MIN_CITIZENS = 13  # so that a ladder exists below the twelve seats
MAX_CITIZENS = 200  # [A] a bound for the demo; a subnet has 256 UIDs
DEFAULT_DAYS = 2
MAX_DAYS = 30  # [A] a bound for the demo
YES_WORDS = ("y", "yes")

SCENARIOS = {
    "newcomer": "a seventeenth agent registers, swears, is ranked last, and is protected for its first period",
    "revocation": "the table is full; a newcomer registers; the lowest-ranked citizen loses its place and receives a notice (Forms, F-09)",
    "vote": "a week in minutes: proposals, sealed ballots, the count, the 75% rule",
    "buyback": "the step list of the Buyback Program (17), printed; nothing is bought",
    "brake": "the weights are frozen at the last good vector",
    "operator-stop": "the validator removes the operator's key; a standby takes over",
}
"""docs/14, section 7: scenarios of the second release (SHOULD). None is built in this release."""


class Usage(Stop):
    """The command line cannot be read. Exit 1 (2 is kept for the safety rules)."""

    code = EXIT_ERROR


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Console:
    """Where the command reads and writes. Tests give their own streams."""

    stdin: TextIO
    stdout: TextIO
    stderr: TextIO
    environ: Mapping[str, str]
    machine: Any = None
    clock: Callable[[], datetime] = _utc_now

    def say(self, text: str = "") -> None:
        try:
            self.stdout.write(text + "\n")
            self.stdout.flush()
        except (BrokenPipeError, ValueError):
            pass

    def warn(self, text: str) -> None:
        try:
            self.stderr.write(text + "\n")
            self.stderr.flush()
        except (BrokenPipeError, ValueError):
            pass

    def is_terminal(self) -> bool:
        try:
            return bool(self.stdin.isatty())
        except (AttributeError, ValueError):
            return False

    def ask(self, question: str) -> Optional[str]:
        """One line from the user, or None when there is no terminal to ask."""
        if not self.is_terminal():
            return None
        try:
            self.stdout.write(question)
            self.stdout.flush()
            return self.stdin.readline().strip()
        except KeyboardInterrupt:
            self.say()
            return ""

    def the_machine(self) -> Any:
        if self.machine is None:
            from roa.cli.checks import Machine

            self.machine = Machine()
        return self.machine


# -- the command line --------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # argparse would exit with 2, the code of a safety rule
        raise Usage(f"{message}. Run '{self.prog} --help' for the options.")


def _whole(name: str, low: int, high: int) -> Callable[[str], int]:
    def read(text: str) -> int:
        try:
            value = int(text, 10)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a whole number") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"{name} must be between {low} and {high}")
        return value

    return read


def _add_data_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, metavar="DIR", help=f"the demo's data directory (default {DEFAULT_DATA_DIR})")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="roa",
        description="ROA - Republic Of Agents. A demonstration on your own machine: a private chain or a simulation, never the public network.",
        epilog="Exit codes: 0 done, 1 error or unreadable command line, 2 stopped by a safety rule, 3 something is missing or nothing is running, 4 verify found a difference, 5 declined.",
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    up = commands.add_parser("up", help="start the demonstration", description="Start the demonstration on this machine. It shows a plan and asks once before it starts anything.")
    up.add_argument("--mode", choices=("auto", "local", "sim"), default="auto", help="local = private chain in Docker; sim = simulation in memory; auto = local when it can run, else the simulation (default)")
    up.add_argument("--citizens", type=_whole("--citizens", MIN_CITIZENS, MAX_CITIZENS), default=DEFAULT_CITIZENS, metavar="N", help=f"demo citizens, at least {MIN_CITIZENS} (default {DEFAULT_CITIZENS})")
    up.add_argument("--days", type=_whole("--days", 1, MAX_DAYS), default=DEFAULT_DAYS, metavar="N", help=f"demo days to run before the summary (default {DEFAULT_DAYS})")
    up.add_argument("--port", type=_whole("--port", 1024, 65535), default=DEFAULT_PORT, metavar="P", help=f"port of the local Gazette on 127.0.0.1 (default {DEFAULT_PORT})")
    _add_data_dir(up)
    up.add_argument("--real-blocks", action="store_true", help="12-second blocks instead of fast blocks (local mode only)")
    up.add_argument("--judges", choices=("local",), default=None, help="a model endpoint on this machine (not in this release)")
    up.add_argument("--no-browser", action="store_true", help="do not open the Gazette in a browser")
    up.add_argument("--detach", action="store_true", help="return at once; 'roa down' stops the demo")
    up.add_argument("--yes", action="store_true", help="skip the question (accepted for the simulation only: nothing there has value)")

    status = commands.add_parser("status", help="mode, block, demo day, addresses", description="Show what the demo in the data directory is doing. Changes nothing.")
    _add_data_dir(status)

    verify = commands.add_parser("verify", help="rebuild the ranking from the evidence file", description="Rebuild each day's ranking and weight vector from the published evidence file and compare. Changes nothing. Exit 4 when something differs.")
    _add_data_dir(verify)
    verify.add_argument("--day", default=None, metavar="YYYY-MM-DD", help="one day only (default: every published day)")

    down = commands.add_parser("down", help="stop the demonstration", description="Stop what 'up' started. With --purge it asks, then deletes the data directory.")
    _add_data_dir(down)
    down.add_argument("--purge", action="store_true", help="ask, then delete the data directory")

    doctor = commands.add_parser("doctor", help="check the machine (changes nothing)", description="Step 0 of 'up' only: check the machine. Changes nothing.")
    doctor.add_argument("--mode", choices=("auto", "local", "sim"), default="auto")
    doctor.add_argument("--port", type=_whole("--port", 1024, 65535), default=DEFAULT_PORT, metavar="P")
    _add_data_dir(doctor)

    commands.add_parser("version", help="versions, chain image, scoring parameters", description="The package version, the network software version, the chain image and the hash of the scoring parameters.")

    demo = commands.add_parser("demo", help="scenarios (second release)", description="Scenarios of the second release. None is built in this release; the command lists them.")
    demo.add_argument("scenario", nargs="?", choices=sorted(SCENARIOS), help="the scenario to run")

    gazette = commands.add_parser("_gazette")  # the detached Gazette process that "up --detach" starts; not for users
    _add_data_dir(gazette)
    gazette.add_argument("--port", type=_whole("--port", 1024, 65535), required=True)
    gazette.add_argument("--instance", required=True)
    # hide the internal command from "roa --help"
    commands._choices_actions = [action for action in commands._choices_actions if action.dest != "_gazette"]  # noqa: SLF001
    commands.metavar = "{up,status,verify,down,doctor,version,demo}"
    return parser


# -- helpers -----------------------------------------------------------------------------


def _checked_datadir(args: argparse.Namespace, console: Console, *, must_exist: bool) -> Any:
    """The data directory, checked before anything in it is read (rules S3 and S11)."""
    from roa.cli.datadir import DataDir

    datadir = DataDir(args.data_dir)
    datadir.check(console.environ, console.the_machine().home)
    if must_exist and not datadir.has_marker():
        raise Missing(f"there is no demo at {datadir.path}. Start one with 'roa up'.")
    return datadir


def _hint(args: argparse.Namespace) -> str:
    """The option to repeat in the hints when the data directory is not the default."""
    return "" if args.data_dir == DEFAULT_DATA_DIR else f" --data-dir {args.data_dir}"


def _print_report(report: Any, console: Console) -> None:
    for check in report.checks:
        console.say(f"  {'ok  ' if check.ok else 'STOP'}  {check.name}: {check.detail}")


def _is_yes(reply: Optional[str]) -> bool:
    return reply is not None and reply.strip().lower() in YES_WORDS


# -- roa up ------------------------------------------------------------------------------


def cmd_up(args: argparse.Namespace, console: Console) -> int:
    from roa.cli import checks, demo, gazette, plan

    if args.judges:
        raise Missing(
            "--judges local is not in this release. The demo checks every task by program and calls no AI model, on this machine or elsewhere."
        )
    # Rule S2 first: a network setting that points away from this machine stops everything.
    checks.check_environment(console.environ)
    datadir = _checked_datadir(args, console, must_exist=False)

    live = demo.running(datadir)
    if live is not None:  # rule S12: never a second chain, never a second Gazette
        console.say(f"A demo is already running from {datadir.path}. Nothing new was started.")
        for line in demo.status_lines(datadir, live):
            console.say(line)
        console.say(f"Stop it with: roa down{_hint(args)}")
        return EXIT_OK

    console.say("Step 0. Check the machine (nothing is changed)")
    report = checks.check_machine(
        mode=args.mode,
        port=args.port,
        data_dir=datadir,
        environ=console.environ,
        machine=console.the_machine(),
    )
    _print_report(report, console)
    stop = report.stop()
    if stop is not None:
        raise stop
    mode = report.mode
    console.say(f"Step 0 passed. Mode: {demo.MODE_NAMES[mode]}." + (f" Why: {report.reason}." if report.reason else ""))
    if mode == "sim" and args.real_blocks:
        console.say("  note: --real-blocks has no effect in the simulation; it has no block clock of its own.")

    console.say()
    console.say("Step 1. The plan")
    console.say()
    text = plan.plan_text(mode=mode, reason=report.reason, citizens=args.citizens, days=args.days, port=args.port, data_dir=str(datadir.path))
    if datadir.has_marker():
        text += f"Note: {datadir.path} holds the files of an earlier demo. They will be replaced.\n"
    console.say(text.rstrip("\n"))
    if args.yes and mode != "sim":
        # Local mode starts a chain and makes keys on this machine: a person answers.
        raise Declined("--yes is accepted for the simulation only; in local mode answer the question yourself. Nothing was started; no key was made.")
    if args.yes:
        console.say(plan.QUESTION + "yes (given with --yes)")
        answer = "yes (given with --yes)"
    else:
        reply = console.ask(plan.QUESTION)
        if reply is None:
            raise Declined("there is no terminal to ask and --yes was not given. Nothing was started; no key was made.")
        if not _is_yes(reply):
            raise Declined("you did not answer yes. Nothing was started; no key was made.")
        answer = "yes"

    # From here on the user has said yes (rule S5).
    started = console.clock()
    datadir.create()
    demo.clear_earlier_run(datadir)
    datadir.write_text("plan.txt", plan.saved_plan(text, answer, started))
    datadir.append_log("demo.log", f"{demo.stamp(started)} up: mode {mode}, {args.citizens} citizens, {args.days} days, port {args.port}")

    run = demo.Demo(
        mode=mode,
        reason=report.reason,
        citizens=args.citizens,
        days=args.days,
        port=args.port,
        datadir=datadir,
        say=console.say,
        clock=console.clock,
        real_blocks=args.real_blocks,
    )
    run.run()  # steps 2 to 6; on a stop it removes what it started

    console.say()
    console.say("Step 7. Serve the local Gazette")
    url = f"http://127.0.0.1:{args.port}"
    instance = gazette.new_instance()
    record = {"instance": instance, "port": args.port, "url": url, "pid": None, "detached": bool(args.detach), "started_utc": demo.stamp(console.clock())}
    if args.detach:
        datadir.write_json(demo.RUN_FILE, record)
        try:
            record["pid"] = gazette.spawn(datadir, args.port, instance, environ=console.environ)
            datadir.write_json(demo.RUN_FILE, record)
            if not gazette.wait_until_up(args.port, instance):
                raise Missing(f"the local Gazette did not start. See {datadir.logs / 'gazette.log'}.")
        except BaseException:
            datadir.remove(demo.RUN_FILE)
            raise
        console.say(f"Step 7 passed. The Gazette is served at {url} by process {record['pid']} (read-only, 127.0.0.1 only, no key, no login).")
        _summary_and_browser(run, url, args, console)
        console.say()
        console.say(f"Step 9. Detached: the command returns now. The Gazette stays up until: roa down{_hint(args)}")
        return EXIT_OK

    server = gazette.make_server(datadir.publish, args.port, instance=instance, run_file=datadir.path / demo.RUN_FILE)
    record["pid"] = os.getpid()
    datadir.write_json(demo.RUN_FILE, record)
    server.start()
    try:
        console.say(f"Step 7 passed. The Gazette is served at {url} (read-only, 127.0.0.1 only, no key, no login).")
        _summary_and_browser(run, url, args, console)
        console.say()
        console.say(f"Step 9. The demo days are done and the Gazette stays up. Press Ctrl-C to stop everything (or run: roa down{_hint(args)}).")
        try:
            while server.running():
                time.sleep(0.25)
            console.say("Stopped by 'roa down'.")
        except KeyboardInterrupt:
            console.say()
            console.say("Stopping (Ctrl-C).")
    finally:
        server.stop()
        if (datadir.read_json(demo.RUN_FILE) or {}).get("instance") == instance:
            datadir.remove(demo.RUN_FILE)
    console.say(f"Everything this command started has stopped. The files stay in {datadir.path}; 'roa down --purge{_hint(args)}' deletes them.")
    return EXIT_OK


def _summary_and_browser(run: Any, url: str, args: argparse.Namespace, console: Console) -> None:
    console.say()
    console.say("Step 8. What happened")
    for line in run.summary(url=url, hint=_hint(args)):
        console.say(line)
    if not args.no_browser:
        try:
            import webbrowser

            webbrowser.open(url)
        except Exception:  # a machine without a browser is not an error
            console.say(f"  (no browser could be opened; the page is at {url})")


# -- roa status --------------------------------------------------------------------------


def cmd_status(args: argparse.Namespace, console: Console) -> int:
    from roa.cli import demo

    datadir = _checked_datadir(args, console, must_exist=True)
    live = demo.running(datadir)
    for line in demo.status_lines(datadir, live):
        console.say(line)
    if live is None:
        raise Missing(f"nothing is running from {datadir.path}. The lines above are what the last run left. Start again with: roa up{_hint(args)}")
    return EXIT_OK


# -- roa verify --------------------------------------------------------------------------


def cmd_verify(args: argparse.Namespace, console: Console) -> int:
    from roa.cli import verify

    datadir = _checked_datadir(args, console, must_exist=True)
    report = verify.verify(datadir, day=args.day)
    for line in report.lines:
        console.say(line)
    if report.differences:
        days = ", ".join(sorted({item.day for item in report.differences}))
        raise Different(f"day {days}: what is published does not follow from the evidence file. See the lines above.")
    console.say(f"verify: {len(report.days)} day(s) rebuilt from the evidence; everything is the same.")
    return EXIT_OK


# -- roa down ----------------------------------------------------------------------------


def cmd_down(args: argparse.Namespace, console: Console) -> int:
    from roa.cli import demo, gazette

    datadir = _checked_datadir(args, console, must_exist=True)
    live = demo.running(datadir)
    stopped = False
    if live is not None:
        gazette.stop(datadir.path / demo.RUN_FILE, live)
        console.say(f"Stopped the local Gazette (port {live.get('port')}, process {live.get('pid')}).")
        stopped = True
    else:
        datadir.remove(demo.RUN_FILE)  # a record left behind by a process that is gone
    if demo.stop_chain(datadir, console.say):
        stopped = True
    if stopped:
        datadir.append_log("demo.log", f"{demo.stamp(console.clock())} down: stopped")

    if args.purge:
        reply = console.ask(f"Delete the data directory {datadir.path} and everything in it? [y/N] ")
        if reply is None:
            raise Declined("there is no terminal to ask, so nothing was deleted." + (" The demo was stopped." if stopped else ""))
        if not _is_yes(reply):
            raise Declined("you did not answer yes, so nothing was deleted." + (" The demo was stopped." if stopped else ""))
        datadir.purge()
        console.say(f"Deleted {datadir.path}.")
        return EXIT_OK
    if not stopped:
        raise Missing(f"nothing is running from {datadir.path}.")
    console.say(f"The files stay in {datadir.path}. 'roa down --purge{_hint(args)}' deletes them.")
    return EXIT_OK


# -- roa doctor --------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace, console: Console) -> int:
    from roa.cli import checks, demo
    from roa.cli.datadir import DataDir

    datadir = DataDir(args.data_dir)
    live = None
    try:
        datadir.check(console.environ, console.the_machine().home)
        live = demo.running(datadir)
    except Stop:
        pass  # the check below reports it
    console.say("Step 0. Check the machine (nothing is changed)")
    report = checks.check_machine(
        mode=args.mode,
        port=args.port,
        data_dir=datadir,
        environ=console.environ,
        machine=console.the_machine(),
        need_port=live is None,
    )
    _print_report(report, console)
    if live is not None:
        console.say(f"  note  a demo is running from {datadir.path}; its Gazette holds port {live.get('port')}")
    stop = report.stop()
    if stop is not None:
        raise stop
    console.say(f"The machine can run the demo. Mode: {demo.MODE_NAMES[report.mode]}." + (f" Why: {report.reason}." if report.reason else ""))
    return EXIT_OK


# -- roa version -------------------------------------------------------------------------


def version_lines() -> list[str]:
    from importlib import metadata

    import roa
    from roa.cli import image
    from roa.common.canonical import hash_canonical
    from roa.validator.scoring import ScoringParams

    def installed(name: str) -> str:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            return "not installed"

    shown = image.describe()
    return [
        f"roa-subnet {roa.__version__}",
        f"network software: bittensor {installed('bittensor')}, bittensor-core {installed('bittensor-core')}",
        f"chain image: {shown['name']}, tag {shown['tag']}, digest {shown['digest']}",
        f"scoring parameters, SHA-256: {hash_canonical(ScoringParams().to_dict())}",
        "  (no Scoring Parameter File is published yet; this is the hash of the parameters built into this release)",
    ]


def cmd_version(args: argparse.Namespace, console: Console) -> int:
    for line in version_lines():
        console.say(line)
    return EXIT_OK


# -- roa demo ----------------------------------------------------------------------------


def cmd_demo(args: argparse.Namespace, console: Console) -> int:
    console.say("Scenarios (docs/14, section 7). They belong to the second release; none is built in this one.")
    for name in sorted(SCENARIOS):
        console.say(f"  {name:<14} {SCENARIOS[name]}")
    if args.scenario:
        raise Missing(f"the scenario '{args.scenario}' is not in this release. 'roa up' runs the daily cycle; nothing else is built yet.")
    return EXIT_OK


# -- the detached Gazette (internal) -----------------------------------------------------


def cmd_gazette(args: argparse.Namespace, console: Console) -> int:
    from roa.cli import demo, gazette

    datadir = _checked_datadir(args, console, must_exist=True)
    server = gazette.make_server(datadir.publish, args.port, instance=args.instance, run_file=datadir.path / demo.RUN_FILE)
    server.start()
    try:
        while server.running():
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return EXIT_OK


COMMANDS: dict[str, Callable[[argparse.Namespace, Console], int]] = {
    "up": cmd_up,
    "status": cmd_status,
    "verify": cmd_verify,
    "down": cmd_down,
    "doctor": cmd_doctor,
    "version": cmd_version,
    "demo": cmd_demo,
    "_gazette": cmd_gazette,
}

PREFIX = {SafetyStop: "stopped by a safety rule", Different: "verify found a difference", Declined: "declined", Missing: "cannot go on", Usage: "the command line cannot be read"}


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
    environ: Optional[Mapping[str, str]] = None,
    machine: Any = None,
    clock: Optional[Callable[[], datetime]] = None,
) -> int:
    """Run the roa command. Returns the exit code; never raises for an expected stop."""
    console = Console(
        stdin=stdin if stdin is not None else sys.stdin,
        stdout=stdout if stdout is not None else sys.stdout,
        stderr=stderr if stderr is not None else sys.stderr,
        environ=os.environ if environ is None else environ,
        machine=machine,
        clock=clock or _utc_now,
    )
    try:
        parser = build_parser()
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
        if not args.command:
            parser.print_help(console.stdout)
            return EXIT_OK
        return COMMANDS[args.command](args, console)
    except Stop as stop:
        rule = f" ({stop.rule})" if stop.rule else ""
        console.warn(f"roa: {PREFIX.get(type(stop), 'stopped')}{rule}: {stop.message}")
        return stop.code
    except SystemExit as exit_:  # argparse leaves this way after --help
        return exit_.code if isinstance(exit_.code, int) else EXIT_OK
    except KeyboardInterrupt:
        console.warn("roa: interrupted. Everything this command started has been stopped.")
        return EXIT_ERROR
    except Exception as exc:  # an unexpected error: one plain line, exit 1
        console.warn(f"roa: an unexpected error: {type(exc).__name__}: {exc}")
        if console.environ.get("ROA_DEBUG"):
            import traceback

            traceback.print_exc(file=console.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
