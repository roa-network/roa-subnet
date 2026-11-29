"""Step 0 of "roa up": check the machine. Changes nothing (docs/14, section 4).

Every probe of the machine goes through the Machine object, so that tests can stand in
for Docker, ports, disk and memory without touching the real machine.
"""

from __future__ import annotations

import ipaddress
import os
import platform
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional
from urllib.parse import urlsplit

from roa.cli import image
from roa.cli.datadir import DataDir
from roa.cli.errors import EXIT_MISSING, EXIT_SAFETY, Missing, SafetyStop, Stop

NETWORK_VARIABLES = ("BT_NETWORK", "BT_CHAIN_ENDPOINT", "ROA_NETWORK", "ROA_ENDPOINT")
"""Rule S2 and step 0.3: if one of these names anything but this machine, stop and name it."""

LOCAL_LABEL = "local"
MODES = ("auto", "local", "sim")

GB = 1024**3
LOCAL_DISK_BYTES = 5 * GB  # [A] docs/14 step 0.6
LOCAL_MEMORY_BYTES = 4 * GB  # [A]
SIM_DISK_BYTES = 50 * 1024**2

LOCAL_MODE_READY = False
"""False in this build. Local mode needs two things that could not be done on the build
host, which has no Docker: (1) the chain image pinned by digest (rule S10), and (2) the
chain steps of local mode (fund, register the subnet, start it, set its values, grant
the proxy, register the citizens) run at least once against a local chain. Until both
are done, "roa up" runs the simulation and says so. See CODE-STATUS.md, open items."""

LOCAL_NOT_READY = (
    "local mode is not ready in this build: the chain image is not yet pinned by digest "
    "and the chain steps have not been run against a local chain"
)


def names_this_machine(value: str) -> bool:
    """True when a network setting can only mean this machine.

    Accepted: the label "local", and an address whose host is written as a loopback
    number (127.0.0.1, ::1). A name such as "localhost" is not accepted: a hosts file
    can point a name anywhere (rule S2: a label proves nothing).
    """
    text = value.strip()
    if text.lower() == LOCAL_LABEL:
        return True
    candidate = text if "://" in text else "ws://" + text
    try:
        parts = urlsplit(candidate)
        host = parts.hostname or ""
        parts.port  # a bad port raises ValueError
    except ValueError:
        return False
    if parts.scheme not in ("ws", "wss", "http", "https") or not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_environment(environ: Mapping[str, str]) -> None:
    """Rule S2, step 0.3. Raises SafetyStop naming the first variable that points elsewhere."""
    for name in NETWORK_VARIABLES:
        value = environ.get(name)
        if value is None or not value.strip():
            continue
        if not names_this_machine(value):
            raise SafetyStop(
                f"the environment variable {name} is set to {value.strip()!r}, which does not name this machine. "
                f"This command only works on a private chain on this machine. Unset {name} (or set it to "
                "ws://127.0.0.1:9944) and run the command again.",
                "S2",
            )


def _docker_answers() -> tuple[bool, str]:
    if shutil.which("docker") is None:
        return False, "Docker was not found on this machine"
    try:
        done = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, "Docker is installed but did not answer"
    if done.returncode != 0:
        return False, "Docker is installed but its service did not answer"
    return True, f"Docker {done.stdout.strip() or 'answers'}"


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _disk_free(path: Path) -> int:
    folder = path
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return shutil.disk_usage(folder).free


def _memory_free() -> Optional[int]:
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


@dataclass
class Machine:
    """What the checks ask of the machine. Tests replace the callables."""

    system: str = field(default_factory=platform.system)
    python: tuple[int, int] = field(default_factory=lambda: (sys.version_info[0], sys.version_info[1]))
    home: Path = field(default_factory=Path.home)
    docker: Callable[[], tuple[bool, str]] = _docker_answers
    port_free: Callable[[int], bool] = _port_free
    disk_free: Callable[[Path], int] = _disk_free
    memory_free: Callable[[], Optional[int]] = _memory_free


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    code: int = 0  # the exit code this check asks for when it fails


@dataclass(frozen=True)
class Report:
    checks: tuple[Check, ...]
    mode: Optional[str]  # "local" or "sim" when the machine can run the demo
    reason: str  # why the simulation is used, when it is

    @property
    def failed(self) -> tuple[Check, ...]:
        return tuple(check for check in self.checks if not check.ok)

    def stop(self) -> Optional[Stop]:
        """The error to stop with: a safety rule first, then anything missing."""
        failed = self.failed
        for check in failed:
            if check.code == EXIT_SAFETY:
                return SafetyStop(check.detail)
        for check in failed:
            return Missing(check.detail)
        return None


def _size(count: int) -> str:
    return f"{count / GB:.1f} GB"


def check_machine(
    *,
    mode: str,
    port: int,
    data_dir: DataDir,
    environ: Mapping[str, str],
    machine: Machine,
    need_port: bool = True,
) -> Report:
    """Run every check of step 0 and decide the mode. Nothing is changed."""
    checks: list[Check] = []

    known = machine.system in ("Linux", "Darwin")
    checks.append(
        Check(
            "operating system",
            known,
            f"{machine.system} is supported" if known else f"{machine.system or 'this system'} is not supported: use Linux, macOS, or Windows with WSL 2",
            0 if known else EXIT_MISSING,
        )
    )
    python_ok = machine.python == (3, 12)
    checks.append(
        Check(
            "Python",
            python_ok,
            f"Python {machine.python[0]}.{machine.python[1]}" + ("" if python_ok else " found; this release needs Python 3.12"),
            0 if python_ok else EXIT_MISSING,
        )
    )

    try:
        check_environment(environ)
        checks.append(Check("network settings", True, "no setting points away from this machine"))
    except SafetyStop as stop:
        checks.append(Check("network settings", False, stop.message, EXIT_SAFETY))

    try:
        data_dir.check(environ, machine.home)
        state = "exists and carries the marker file" if data_dir.path.exists() else "does not exist yet"
        checks.append(Check("data directory", True, f"{data_dir.path} {state}"))
    except SafetyStop as stop:
        checks.append(Check("data directory", False, stop.message, EXIT_SAFETY))
    except Missing as stop:
        checks.append(Check("data directory", False, stop.message, EXIT_MISSING))

    chosen: Optional[str] = None
    reason = ""
    if mode == "sim":
        chosen, reason = "sim", "you asked for it with --mode sim"
        checks.append(Check("Docker", True, "not needed for the simulation"))
    else:
        docker_ok, docker_text = machine.docker()
        if docker_ok and LOCAL_MODE_READY and image.pinned():
            chosen = "local"
            checks.append(Check("Docker", True, docker_text))
        elif mode == "local":
            why = docker_text if not docker_ok else LOCAL_NOT_READY
            checks.append(Check("Docker", False, f"local mode cannot run: {why}. Run without --mode local for the simulation.", EXIT_MISSING))
        else:
            chosen = "sim"
            reason = docker_text if not docker_ok else LOCAL_NOT_READY
            checks.append(Check("Docker", True, f"{docker_text}; the simulation will be used: {reason}"))

    ports = [port] if need_port else []
    if chosen == "local":
        ports += list(image.CHAIN_PORTS)
    for number in ports:
        free = machine.port_free(number)
        what = "the Gazette" if number == port else "the chain"
        checks.append(
            Check(
                f"port {number}",
                free,
                f"port {number} on 127.0.0.1 is free ({what})" if free else f"port {number} on 127.0.0.1 is in use ({what}); stop what uses it or choose another --port",
                0 if free else EXIT_MISSING,
            )
        )

    need_disk = LOCAL_DISK_BYTES if chosen == "local" else SIM_DISK_BYTES
    try:
        free_disk = machine.disk_free(data_dir.path)
    except OSError:
        free_disk = -1
    disk_ok = free_disk < 0 or free_disk >= need_disk
    checks.append(
        Check(
            "disk space",
            disk_ok,
            ("could not be measured" if free_disk < 0 else f"{_size(free_disk)} free") + f"; {_size(need_disk)} needed",
            0 if disk_ok else EXIT_MISSING,
        )
    )
    if chosen == "local":
        free_memory = machine.memory_free()
        memory_ok = free_memory is None or free_memory >= LOCAL_MEMORY_BYTES
        checks.append(
            Check(
                "memory",
                memory_ok,
                ("could not be measured on this system" if free_memory is None else f"{_size(free_memory)} free") + f"; {_size(LOCAL_MEMORY_BYTES)} needed",
                0 if memory_ok else EXIT_MISSING,
            )
        )
    return Report(checks=tuple(checks), mode=chosen, reason=reason)
