"""The demo's data directory (docs/14, rules S3 and S11).

    <data directory>/
      ROA-DEMO          the marker file; --purge refuses without it
      plan.txt          the plan as shown, and the answer
      addresses.json    public addresses of the demo accounts
      state.json        what the last run did (mode, days, block); no key, no seed
      run.json          what is running now (the Gazette's port and process); absent when nothing runs
      chain/            the private chain's data (local mode); the simulated chain's record (sim mode)
      publish/          what the read-only interface serves
      logs/             logs; no key, no seed, no phrase

Rules kept here: the program writes only under this directory; it never writes into
an existing directory that it did not make; the directory is never inside a wallet
directory and never holds one; --purge deletes only a directory with the marker file
and never follows a link out of it.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

from roa.cli.errors import Missing, SafetyStop

MARKER = "ROA-DEMO"
MARKER_TEXT = (
    "ROA demo data directory. Made by 'roa up'.\n"
    "Everything here is demonstration data without value. 'roa down --purge' deletes this directory.\n"
)
SUBDIRS = ("chain", "publish", "logs")
WALLET_PATH_ENV = "BT_WALLET_PATH"


def wallet_directories(environ: Mapping[str, str], home: Path) -> list[Path]:
    """Where Bittensor wallets live on this machine. The program never touches these."""
    found = [home / ".bittensor"]
    extra = environ.get(WALLET_PATH_ENV, "").strip()
    if extra:
        found.append(Path(extra).expanduser())
    return [path.resolve() for path in found]


def _inside(inner: Path, outer: Path) -> bool:
    return inner == outer or outer in inner.parents


class DataDir:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path).expanduser().absolute()

    # -- where things are -----------------------------------------------------

    @property
    def marker(self) -> Path:
        return self.path / MARKER

    @property
    def publish(self) -> Path:
        return self.path / "publish"

    @property
    def chain(self) -> Path:
        return self.path / "chain"

    @property
    def logs(self) -> Path:
        return self.path / "logs"

    def has_marker(self) -> bool:
        return self.marker.is_file() and not self.marker.is_symlink()

    # -- the safety checks ----------------------------------------------------

    def check(self, environ: Mapping[str, str], home: Path) -> None:
        """Rules S3 and S11. Raises before anything is written."""
        if self.path.is_symlink():
            raise SafetyStop(f"the data directory {self.path} is a symbolic link; the program does not follow links", "S11")
        resolved = self.path.resolve()
        for wallet in wallet_directories(environ, home):
            if _inside(resolved, wallet):
                raise SafetyStop(f"the data directory {self.path} is inside a wallet directory ({wallet}); choose another place", "S3")
            if _inside(wallet, resolved):
                raise SafetyStop(f"the data directory {self.path} would hold a wallet directory ({wallet}); choose another place", "S3")
        if self.path.exists():
            if not self.path.is_dir():
                raise SafetyStop(f"{self.path} exists and is not a directory", "S11")
            if not self.has_marker():
                raise SafetyStop(
                    f"{self.path} exists and was not made by this program (it has no {MARKER} file). "
                    "The program never writes into a directory that it did not make. Choose another --data-dir.",
                    "S11",
                )
        elif not self.path.parent.is_dir():
            raise Missing(f"the folder that should hold the data directory does not exist: {self.path.parent}")

    # -- writing, only inside ---------------------------------------------------

    def create(self) -> None:
        self.path.mkdir(mode=0o700, exist_ok=True)
        if not self.has_marker():
            self._write_bytes(MARKER, MARKER_TEXT.encode("utf-8"))
        for name in SUBDIRS:
            (self.path / name).mkdir(mode=0o700, exist_ok=True)

    def _target(self, relative: str) -> Path:
        target = (self.path / relative).resolve()
        if not _inside(target, self.path.resolve()) or target == self.path.resolve():
            raise SafetyStop(f"refusing to write outside the data directory: {relative}", "S11")
        return target

    def _write_bytes(self, relative: str, data: bytes) -> None:
        target = self._target(relative)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp-")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            os.chmod(temp_name, 0o600)
            os.replace(temp_name, target)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    def write_text(self, relative: str, text: str) -> None:
        self._write_bytes(relative, text.encode("utf-8"))

    def write_json(self, relative: str, data: Any) -> None:
        self._write_bytes(relative, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"))

    def append_log(self, name: str, line: str) -> None:
        target = self._target(f"logs/{name}")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as stream:
            stream.write(line.rstrip("\n") + "\n")

    def read_json(self, relative: str) -> Optional[Any]:
        target = self.path / relative
        try:
            if target.is_symlink() or not target.is_file():
                return None
            return json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def remove(self, relative: str) -> None:
        try:
            self._target(relative).unlink()
        except FileNotFoundError:
            pass

    # -- deleting -------------------------------------------------------------

    def purge(self) -> None:
        """Delete the data directory. Only one that this program made."""
        if self.path.is_symlink():
            raise SafetyStop(f"{self.path} is a symbolic link; nothing was deleted", "S11")
        if not self.path.is_dir():
            raise Missing(f"there is no data directory at {self.path}")
        if not self.has_marker():
            raise SafetyStop(f"{self.path} has no {MARKER} file: this program did not make it, so it will not delete it", "S11")
        shutil.rmtree(self.path)  # rmtree removes links inside as links; it does not follow them
