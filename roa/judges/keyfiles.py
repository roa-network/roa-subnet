"""Read judge keys from key files, in this process only.

Owner decision of 2026-11-13 (routing update): review, Qwen, OpenAI and review are reached
through OpenRouter with ONE key; Claude, z.ai, review and MiniMax with their own keys.
Each key lives in its own small file (KEY=VALUE lines) in a private folder on the
judging host. The folder is named by the environment variable ROA_JUDGE_KEYS_DIR; the
schedule names only the file (key_file), never a folder, so no host path is in this
repository.

Rules:
    - a key file must be readable by its owner only (mode 600 or stricter), or it is
      refused (v15: owned by the account that runs the judges, mode exactly 0600 or 0400,
      checked on the OPEN file, which is then read through the same descriptor);
    - values are read into memory and handed to the judge service as a mapping; they
      are never printed, logged, put on a command line or written anywhere;
    - an error names the file and the line number, never a value;
    - only the names the schedule asks for are taken from a file (its key, its address
      and its model names); anything else in the file is ignored;
    - v12 (audit V11 review M3 / review M3): in a ROA-keys-only run a key file supplies ONLY the key
      (api_key_env or its alias); route, model ids and service addresses come only from the pinned
      models file (parsed from the verified bytes, never re-read by path);
    - a name already set in the process environment is not overwritten.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Mapping

from roa.judges.families import Schedule

KEYS_DIR_ENV = "ROA_JUDGE_KEYS_DIR"
MODELS_FILE_ENV = "ROA_JUDGE_MODELS"
# Judge-fix 2026-11-14: key files on the judging host use the provider's own variable
# name. The schedule's name wins; the alias is read only when the schedule's name is absent.
KEY_ALIASES = {
    "ROA_JUDGE_CLAUDE_API_KEY": "ANTHROPIC_API_KEY",
    "ROA_JUDGE_ZAI_API_KEY": "ZAI_API_KEY",
    "ROA_JUDGE_DEEPSEEK_API_KEY": "DEEPSEEK_API_KEY",
    "ROA_JUDGE_MINIMAX_API_KEY": "MINIMAX_API_KEY",
}
MODELS_SCHEMA = "roa.judge-models/1"
DEFAULT_MODELS_PATH = Path(__file__).resolve().parent / "config" / "models.json"
_LINE = re.compile(r"^(?:export\s+)?([A-Z][A-Z0-9_]{2,63})\s*=\s*(.*)$")


class KeyFileError(ValueError):
    """A key file cannot be used. The message never contains a value."""


#: v15 (audit V14 review L2; an owner decision): the only modes a key file may have: read and write, or read
#: only, for its owner; no other bit (v14 looked at the group/other bits only, so 0700 or 04600 passed).
KEY_FILE_MODES = (0o600, 0o400)


class _KeyFileRefused(Exception):
    """Internal: why an opened key file is refused (a short code, never a value)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _open_checked(path: str | os.PathLike[str], root: str | None = None) -> int:
    """v15 (audit V14 review L2 / review M5): open a key file ONCE and check the OPEN file (fstat on the
    descriptor, not a second look-up by name): a regular file, owned by the account that runs the judges,
    mode exactly 0600 or 0400. With root (the real path of the ROA key folder): the file that was opened
    must also be the very file its resolved name inside the folder leads to (same device and inode).
    The caller reads from the returned descriptor, so what was checked is what is read.
    Raises _KeyFileRefused: missing | not-regular | owner | mode | outside."""
    try:
        fd = os.open(os.fspath(path), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise _KeyFileRefused("missing") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _KeyFileRefused("not-regular")
        if info.st_uid != os.geteuid():
            raise _KeyFileRefused("owner")
        if stat.S_IMODE(info.st_mode) not in KEY_FILE_MODES:
            raise _KeyFileRefused("mode")
        if root is not None:
            real = os.path.realpath(os.fspath(path))
            if os.path.commonpath([root, real]) != root or real == root:
                raise _KeyFileRefused("outside")
            try:
                named = os.lstat(real)
            except OSError:
                raise _KeyFileRefused("outside") from None
            if (named.st_dev, named.st_ino) != (info.st_dev, info.st_ino):
                raise _KeyFileRefused("outside")  # the name was moved to another file after the open
    except BaseException:
        os.close(fd)
        raise
    return fd


_REFUSED_TEXT = {
    "missing": "no key file at {name}",
    "not-regular": "{name} is not a regular file",
    "owner": "{name} must belong to the account that runs the judges",
    "mode": "{name} must be readable by its owner only (chmod 600)",
    "outside": "{name} is not a file inside the key folder",
}


def read_env_file(path: str | os.PathLike[str], *, confined_to: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """KEY=VALUE lines; blank lines and # comments are skipped; quotes around a value are removed.
    v15: the file is opened once, checked while open (_open_checked) and read from that same descriptor.
    confined_to = the key folder: the opened file must be a file inside it (a ROA-keys-only run)."""
    target = Path(path)
    root = None if confined_to is None else os.path.realpath(os.fspath(confined_to))
    try:
        fd = _open_checked(target, root)
    except _KeyFileRefused as exc:
        raise KeyFileError(_REFUSED_TEXT[exc.code].format(name=target.name)) from None
    with os.fdopen(fd, encoding="utf-8") as handle:
        content = handle.read()
    values: dict[str, str] = {}
    for number, line in enumerate(content.splitlines(), start=1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        match = _LINE.match(text)
        if match is None:
            raise KeyFileError(f"{target.name} line {number} is not NAME=value (value not shown)")
        name, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def wanted_names(schedule: Schedule) -> dict[str, set[str]]:
    """For each key file the schedule names: the environment names it may supply."""
    wanted: dict[str, set[str]] = {}
    for family in schedule.families:
        if family.key_file is None or not family.enabled:
            continue
        names = wanted.setdefault(family.key_file, set())
        names.update({family.api_key_env, family.base_url_env})
        names.update(spec.model_env for spec in family.tiers.values())
    return wanted


def read_models(path: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """Model ids and service addresses as configuration (public; never a key).

    Only names the schedule uses as a model or an address may appear; a name that looks
    like a key is refused; null values (not chosen yet) are left out.
    """
    target = Path(path) if path is not None else DEFAULT_MODELS_PATH
    try:
        data = target.read_bytes()
    except FileNotFoundError:
        return {}
    return parse_models(data, target.name)


def parse_models(data: bytes, name: str = "models.json") -> dict[str, str]:
    """v12: parse a models file from bytes already verified against a sha256 pin (no second read)."""

    class _T:  # keeps the messages below naming the file
        pass

    target = _T()
    target.name = name  # type: ignore[attr-defined]
    try:
        raw: Any = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise KeyFileError(f"{target.name} is not JSON") from None
    if not isinstance(raw, dict) or raw.get("schema") != MODELS_SCHEMA or not isinstance(raw.get("values"), dict):
        raise KeyFileError(f"{target.name} must say schema {MODELS_SCHEMA} and hold values")
    out: dict[str, str] = {}
    for name, value in raw["values"].items():
        if not isinstance(name, str) or not re.match(r"^[A-Z][A-Z0-9_]{2,63}$", name):
            raise KeyFileError(f"{target.name}: a name is not an environment variable name")
        if "KEY" in name or "TOKEN" in name or "SECRET" in name:
            raise KeyFileError(f"{target.name}: {name} looks like a key; keys never go in this file")
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise KeyFileError(f"{target.name}: the value of {name} must be text or null")
        out[name] = value.strip()
    return out


#: v9 (audit V8 review M5): generic provider credential names that must not reach a ROA judge run from
#: the ambient environment (names only; values are never read here).
AMBIENT_CREDENTIAL_NAMES = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "ZAI_API_KEY", "DEEPSEEK_API_KEY", "MINIMAX_API_KEY", "MOONSHOT_API_KEY", "DASHSCOPE_API_KEY",
)


def credential_names(schedule: Schedule) -> set[str]:
    """Every key name the schedule's families use, plus their aliases and the generic provider names."""
    names = {f.api_key_env for f in schedule.families if not f.is_local and f.auth_scheme != "none"}
    names |= {KEY_ALIASES[n] for n in names if n in KEY_ALIASES}
    return names | set(AMBIENT_CREDENTIAL_NAMES)


def roa_keys_only_preflight(schedule: Schedule, environ: Mapping[str, str]) -> list[str]:
    """v9 (M5): readiness check for a ROA-keys-only run. Returns the NAMES of problems (never a value):
    a credential name set in the ambient environment ('ambient:NAME') or no key folder. Empty = clean."""
    problems = [f"ambient:{name}" for name in sorted(credential_names(schedule)) if environ.get(name)]
    folder = environ.get(KEYS_DIR_ENV)
    if not folder:
        problems.append(f"missing:{KEYS_DIR_ENV}")
    elif not Path(folder).is_dir():
        problems.append(f"not-a-folder:{KEYS_DIR_ENV}")  # v10 (audit V9 review L2): a missing folder is refused
    else:
        problems.extend(key_file_problems(schedule, folder))
    return problems


def key_file_problems(schedule: Schedule, folder: str) -> list[str]:
    """v14 (audit V13 review L2 / review M5 / review M5 / review L4): every enabled outside family that needs a key
    names a key_file, and that file is CONFINED to the ROA key folder (its real path, symlinks resolved, is
    inside the folder), is a regular file and is mode 0600 or stricter. Names only, never a value.

    v15 (audit V14 review L2 / review M5 / review L4; an owner decision): EVERY enabled outside family names a key
    file: auth scheme 'none' is no exemption (v14 skipped such a family). The file is opened and the open
    file is checked (_open_checked): regular, owned by the account that runs the judges, mode exactly 0600
    or 0400, and the very file its name inside the folder leads to. The later read
    (environ_with_key_files in a ROA-keys-only run) makes the same checks on the file it opens."""
    root = os.path.realpath(folder)
    problems: list[str] = []
    for family in schedule.families:
        if not family.enabled or family.is_local:
            continue
        if not family.key_file:
            problems.append(f"no-key-file:{family.family_id}")
            continue
        real = os.path.realpath(os.path.join(root, family.key_file))
        if os.path.commonpath([root, real]) != root or real == root:
            problems.append(f"key-file-outside-folder:{family.family_id}")
            continue
        try:
            os.close(_open_checked(os.path.join(root, family.key_file), root))
        except _KeyFileRefused as exc:
            problems.append({
                "missing": f"missing-key-file:{family.key_file}",
                "not-regular": f"key-file-not-regular:{family.key_file}",
                "owner": f"key-file-owner:{family.key_file}",
                "mode": f"key-file-mode-not-600:{family.key_file}",
                "outside": f"key-file-outside-folder:{family.family_id}",
            }[exc.code])
    return sorted(set(problems))


def config_names(schedule: Schedule) -> set[str]:
    """v10: every service-address and model name the schedule uses (configuration, never a key)."""
    return {f.base_url_env for f in schedule.families} | {spec.model_env for f in schedule.families for spec in f.tiers.values()}


def environ_with_key_files(schedule: Schedule, environ: Mapping[str, str], *, roa_keys_only: bool = False,
                           models_values: Mapping[str, str] | None = None) -> dict[str, str]:
    """The process environment plus what the schedule's key files supply (in memory only).

    roa_keys_only=True (v9, M5): every credential name is dropped from the ambient environment first,
    so a key can come ONLY from the ROA key files; an ambient value can never override or stand in."""
    merged = dict(environ)
    if roa_keys_only:
        # v10 (audit V9 review L2 / review L2, owner rule 4): ambient service addresses and model ids are
        # dropped too, so an ambient *_BASE_URL can never send a ROA key elsewhere; they come only from
        # the models file and the ROA key files.
        for name in credential_names(schedule) | config_names(schedule):
            merged.pop(name, None)
    allowed_config = config_names(schedule)
    values_from = models_values if models_values is not None else read_models(environ.get(MODELS_FILE_ENV) or None)
    for name, value in values_from.items():
        if name in allowed_config and not merged.get(name):
            merged[name] = value
    key_names = {f.api_key_env for f in schedule.families}
    wanted = wanted_names(schedule)
    if not wanted:
        return merged
    folder = environ.get(KEYS_DIR_ENV)
    if not folder:
        return merged  # readiness() will name the missing keys; nothing is guessed
    for file_name, names in sorted(wanted.items()):
        path = Path(folder) / file_name
        if not path.exists():
            continue
        # v15: in a ROA-keys-only run the file that is OPENED must be a file inside the key folder (checked
        # on the open file, then read from it: no window between the preflight's look and this read)
        values = read_env_file(path, confined_to=folder if roa_keys_only else None)
        if roa_keys_only:
            names = names & key_names  # v12: a key file may supply only a key in a ROA-keys-only run
        for name in sorted(names):
            source = name if name in values else KEY_ALIASES.get(name)
            if source in values and values[source] and not merged.get(name):
                merged[name] = values[source]
    return merged
