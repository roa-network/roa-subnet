"""The Introduction L0 Clerk runner (testnet 615 first): one process, one lock, one state.

    python -m roa.introduction.clerk --config <clerk.json> --config-sha256 <hex>
        status | check | file <filing.json> | close-day [--day D] | serve [--mainnet]

(`file` takes lodge | bind | cancel | expire; expire is an envelope-free idempotent sweep.)
--config-sha256 is the fixed value from the operator's unit file, never recomputed at start.
The config pins params_file by params_sha256; served_dir_mode is 0700 (default), 0750 or 0755.
close-day retry rule (CLERK FIX3): the chosen day is recorded in the pending marker BEFORE the
day file is written, so a bare `close-day` retry after exit 4 always finishes that same day.

Follows RUNBOOK-INTRO-L0.md items 1-8 + REHEARSAL CORRECTIONS. The config file holds NO
secrets: paths, network, netuid and the names of three plug-ins (chain source, signer loader,
verifier). The Clerk key is read only by the signer loader from a 0600 file path; it never
appears in argv, environment or logs.

Exit codes: 0 ok, 2 config/usage refused, 3 lock held, 4 not-durable (log shows the remedy;
re-run the same command), 5 refusal (code on stderr), 6 chain check failed (nothing served).
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import hmac
import importlib
import json
import os
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .chain import ChainRead, MemberHistory, check_day
from .envelope import (DOMAIN_INTRO_ACCEPT, DOMAIN_INTRO_CANCEL, DOMAIN_INTRO_CARD, NetworkVerifier, open_envelope,
                       parse, pinned_key_type)
from .errors import IntroError
from .params import IntroParams
from .register import IntroductionRegister
from .report import (check_day_file, check_day_file_chain, load_state, reader_pin, save_state, write_day_file,
                     write_mainnet_public)

CONFIG_SCHEMA = "roa.intro-clerk-config/1"
CONFIG_KEYS = frozenset({"schema", "network", "netuid", "params_file", "clerk_key_file", "private_dir",
                         "archive_dir", "stage_dir", "served_dir", "chain_source", "signer_loader", "verifier",
                         "allow_finney", "mainnet_export_enabled", "served_mainnet_dir", "served_dir_mode",
                         "params_sha256"})
# default plug-ins (PLUG-INS round): read-only finalized source + 0600 key-file loader
DEFAULT_CHAIN_SOURCE = "roa.introduction.chain_finalized:finalized_source"
DEFAULT_SIGNER_LOADER = "roa.introduction.signer_file:load_signer"
OPTIONAL = {"verifier": None, "allow_finney": False, "mainnet_export_enabled": False, "served_mainnet_dir": None,
            "chain_source": {"factory": DEFAULT_CHAIN_SOURCE, "options": {}},
            "signer_loader": DEFAULT_SIGNER_LOADER, "served_dir_mode": "0700"}
# CLERK FIX2: exact folder modes (private/archive/stage always 0700; served 0700 unless the config names
# one of the read-only web modes below; never group/other write)
PRIVATE_DIR_MODE = 0o700
SERVED_DIR_MODES = {"0700": 0o700, "0750": 0o750, "0755": 0o755}
KEY_FILE_MODE = 0o600
TESTNETS = ("test",)
PLUGIN_ROA_OK = ("roa.introduction.", "roa.common.keys")
STATE_NAME, LOCK_NAME, PINS_NAME = "intro-state.json", "intro-clerk.lock", "intro-pins.json"
PENDING_NAME = "intro-close-pending.json"  # CLERK FIX1: a close whose pin is not yet proven on disk
RESERVED_PRIVATE = (STATE_NAME, LOCK_NAME, PINS_NAME, PENDING_NAME)
DAY_NAME = "intro-register-{}.json"
EXIT_OK, EXIT_CONFIG, EXIT_LOCK, EXIT_NOT_DURABLE, EXIT_REFUSED, EXIT_CHAIN = 0, 2, 3, 4, 5, 6


class ClerkRefused(Exception):
    def __init__(self, code: str, detail: str, exit_code: int = EXIT_CONFIG) -> None:
        self.code, self.detail, self.exit_code = code, detail, exit_code
        super().__init__(f"{code}: {detail}")


def log(event: str, **fields: Any) -> None:
    """One JSON line on stderr. Callers never pass key material."""
    print(json.dumps({"event": event, **fields}, sort_keys=True), file=sys.stderr, flush=True)


def _plugin(spec: Any, name: str) -> Callable[..., Any]:
    if not isinstance(spec, str) or spec.count(":") != 1:
        raise ClerkRefused("bad-config", f"{name} must be 'module:attribute'")
    mod, attr = spec.split(":")
    # isolation: a plug-in never pulls the scoring / money path in (only the key helpers)
    if (mod == "roa" or mod.startswith("roa.")) and not mod.startswith(PLUGIN_ROA_OK):
        raise ClerkRefused("bad-config", f"{name} module {mod!r} is not allowed (roa.introduction / roa.common.keys only)")
    try:
        obj = getattr(importlib.import_module(mod), attr)
    except (ImportError, AttributeError) as exc:
        raise ClerkRefused("bad-config", f"{name} {spec!r} cannot be loaded: {type(exc).__name__}") from None
    if not callable(obj):
        raise ClerkRefused("bad-config", f"{name} {spec!r} is not callable")
    return obj


def _inside(a: Path, b: Path) -> bool:
    try:
        a.relative_to(b)
        return True
    except ValueError:
        return False


@dataclass
class Config:
    network: str
    netuid: int
    params: IntroParams
    key_file: Path
    private: Path
    archive: Path
    stage: Path
    served: Path
    chain_source: dict
    signer_loader: str
    verifier: str | None
    mainnet_export_enabled: bool
    served_mainnet: Path | None
    allow_finney: bool = False

    @property
    def state(self) -> Path:
        return self.private / STATE_NAME

    @property
    def lock(self) -> Path:
        return self.private / LOCK_NAME

    @property
    def pins(self) -> Path:
        return self.private / PINS_NAME


def load_config(path: str | os.PathLike[str], pinned_sha256: str) -> Config:
    """CLERK FIX2: the deployment config is pinned: its sha256 must equal the value given at start
    (--config-sha256). The bytes checked are the bytes parsed (one read)."""
    if not isinstance(pinned_sha256, str) or len(pinned_sha256) != 64 or set(pinned_sha256) - set("0123456789abcdef"):
        raise ClerkRefused("bad-config", "--config-sha256 must be 64 lower-case hex characters")
    try:
        blob = Path(path).read_bytes()
    except OSError as exc:
        raise ClerkRefused("bad-config", f"cannot read config: {type(exc).__name__}") from None
    if not hmac.compare_digest(hashlib.sha256(blob).hexdigest(), pinned_sha256):
        raise ClerkRefused("config-sha-mismatch", "config sha256 differs from the pinned --config-sha256")
    try:
        raw = json.loads(blob)
    except ValueError as exc:
        raise ClerkRefused("bad-config", f"cannot read config: {type(exc).__name__}") from None
    if not isinstance(raw, Mapping) or raw.get("schema") != CONFIG_SCHEMA:
        raise ClerkRefused("bad-config", f"config schema must be {CONFIG_SCHEMA}")
    if not set(raw) <= CONFIG_KEYS or not (CONFIG_KEYS - set(OPTIONAL)) <= set(raw):
        raise ClerkRefused("bad-config", "config keys: " + ", ".join(sorted(CONFIG_KEYS)))
    data = {**OPTIONAL, **raw}
    network = data["network"]
    # testnet only by default; finney needs allow_finney (stays OFF; mainnet Clerk-trust ruling open)
    if network == "finney":
        if data["allow_finney"] is not True:
            raise ClerkRefused("finney-refused", "network finney is refused (allow_finney is off)")
    elif network not in TESTNETS:
        raise ClerkRefused("bad-config", f"network must be one of {TESTNETS}")
    psha = data["params_sha256"]  # CLERK FIX3 (review R2): params bytes pinned by their own sha256
    if not isinstance(psha, str) or len(psha) != 64 or set(psha) - set("0123456789abcdef"):
        raise ClerkRefused("bad-config", "params_sha256 must be 64 lower-case hex characters")
    try:
        pblob = Path(data["params_file"]).read_bytes()
    except (OSError, TypeError) as exc:
        raise ClerkRefused("bad-config", f"params file refused: {type(exc).__name__}") from None
    if not hmac.compare_digest(hashlib.sha256(pblob).hexdigest(), psha):
        raise ClerkRefused("params-sha-mismatch", "params file sha256 differs from params_sha256")
    try:
        params = IntroParams.from_dict(json.loads(pblob))
    except (ValueError, TypeError) as exc:
        raise ClerkRefused("bad-config", f"params file refused: {exc}") from None
    if type(data["netuid"]) is not int or data["netuid"] != params.netuid:
        raise ClerkRefused("bad-config", "config netuid must equal params netuid")
    dirs = {k: Path(data[k]).resolve() for k in ("private_dir", "archive_dir", "stage_dir", "served_dir")}
    for k, d in dirs.items():
        if not d.is_dir():
            raise ClerkRefused("bad-config", f"{k} must be an existing folder")
    for a in dirs:
        for b in dirs:
            if a != b and (_inside(dirs[a], dirs[b])):
                raise ClerkRefused("bad-config", f"{a} must not be inside {b}")
    served_mode = SERVED_DIR_MODES.get(data["served_dir_mode"]) if isinstance(data["served_dir_mode"], str) else None
    if served_mode is None:
        raise ClerkRefused("bad-config", "served_dir_mode must be one of " + ", ".join(sorted(SERVED_DIR_MODES)))
    for k in ("private_dir", "archive_dir", "stage_dir", "served_dir"):  # CLERK FIX2: exact mode + owner
        want = served_mode if k == "served_dir" else PRIVATE_DIR_MODE
        st = os.stat(dirs[k])
        if stat.S_IMODE(st.st_mode) != want or st.st_uid != os.geteuid():
            raise ClerkRefused("bad-config", f"{k} must be owned by this user, mode exactly {want:04o}")
    if os.stat(dirs["stage_dir"]).st_dev != os.stat(dirs["served_dir"]).st_dev:
        raise ClerkRefused("bad-config", "stage_dir and served_dir must be on one file system")
    served_mainnet = None
    if data["served_mainnet_dir"] is not None:
        served_mainnet = Path(data["served_mainnet_dir"]).resolve()
        if any(_inside(served_mainnet, dirs[k]) or _inside(dirs[k], served_mainnet) for k in dirs):
            raise ClerkRefused("bad-config", "served_mainnet_dir must be outside the private and served folders")
        # CLERK FIX3 (review): checked like the other folders (exists, owner, exact mode, stage file system)
        if not served_mainnet.is_dir():
            raise ClerkRefused("bad-config", "served_mainnet_dir must be an existing folder")
        sm = os.stat(served_mainnet)
        if stat.S_IMODE(sm.st_mode) != served_mode or sm.st_uid != os.geteuid():
            raise ClerkRefused("bad-config",
                               f"served_mainnet_dir must be owned by this user, mode exactly {served_mode:04o}")
        if sm.st_dev != os.stat(dirs["stage_dir"]).st_dev:
            raise ClerkRefused("bad-config", "stage_dir and served_mainnet_dir must be on one file system")
    src = data["chain_source"]
    if not isinstance(src, Mapping) or set(src) - {"factory", "options"} or "factory" not in src:
        raise ClerkRefused("bad-config", "chain_source = {factory: 'module:attr', options: {...}}")
    key_file = Path(data["clerk_key_file"])
    if any(_inside(key_file.resolve(), dirs[k]) for k in ("archive_dir", "stage_dir", "served_dir")):
        raise ClerkRefused("bad-config", "clerk_key_file must not be in archive, stage or served folders")
    if served_mainnet is not None and _inside(key_file.resolve(), served_mainnet):
        raise ClerkRefused("bad-config", "clerk_key_file must not be in served_mainnet_dir")
    check_key_parents(key_file)
    opts = src.get("options") or {}
    if not isinstance(opts, Mapping):
        raise ClerkRefused("bad-config", "chain_source.options must be an object")
    if src["factory"] == DEFAULT_CHAIN_SOURCE:
        # CLERK FIX3 (review R2, review): the history settings are pinned in the sha-pinned config
        if type(opts.get("history_from_block")) is not int:
            raise ClerkRefused("bad-config", "chain_source.options.history_from_block must be set (pinned start)")
        hf = opts.get("history_file")
        if hf is not None:
            # CLERK FIX3 (review R5): the cache is a dedicated file directly in private_dir
            hp = Path(hf) if isinstance(hf, str) and hf else None
            if (hp is None or hp.parent.resolve() != dirs["private_dir"] or hp.name in RESERVED_PRIVATE
                    or hp.name.startswith(".") or (hp.parent.resolve() / hp.name) == key_file.resolve()):
                raise ClerkRefused("bad-config", "history_file must be a dedicated file directly in private_dir")
    return Config(network, data["netuid"], params, key_file, dirs["private_dir"], dirs["archive_dir"],
                  dirs["stage_dir"], dirs["served_dir"], dict(src), data["signer_loader"], data["verifier"],
                  data["mainnet_export_enabled"] is True, served_mainnet, data["allow_finney"] is True)


def check_key_parents(path: Path) -> None:
    """CLERK FIX3 (review R3): every folder above the key file is owned by this user or root and not
    writable by group/other (a sticky shared folder such as /tmp is allowed), so nobody else can
    swap the key file or a folder on its path."""
    for d in Path(os.path.abspath(path)).parents:
        try:
            st = os.stat(d)
        except OSError:
            raise ClerkRefused("key-file", "a folder above clerk_key_file cannot be read") from None
        mode = stat.S_IMODE(st.st_mode)
        if st.st_uid not in (0, os.geteuid()) or (mode & 0o022 and not mode & stat.S_ISVTX):
            raise ClerkRefused("key-file", "a folder above clerk_key_file is writable by others or foreign-owned")


def check_key_file(path: Path) -> None:
    """The key file must be a regular file of this user, mode exactly 0600 (CLERK FIX2).
    CLERK FIX1: checked by O_NOFOLLOW open + fstat on that descriptor (a symlink is refused)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise ClerkRefused("key-file", "clerk_key_file missing or a symlink") from None
    try:
        st = os.fstat(fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != KEY_FILE_MODE:
        raise ClerkRefused("key-file", "clerk_key_file must be a regular file owned by this user, mode 600")


class Lock:
    """RUNBOOK 1: flock -n on <private>/intro-clerk.lock for the whole process life."""

    def __init__(self, path: Path) -> None:
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            raise ClerkRefused("lock-held", "another Clerk process holds the lock; nothing written", EXIT_LOCK) from None

    def release(self) -> None:
        os.close(self.fd)


def _chain_call(fn: Callable[[], Any]) -> Any:
    """CLERK FIX3 (review F1): a transport / SDK error of the chain read is a chain-read refusal
    (exit 5), never not-durable (exit 4) or a traceback (exit 1). Refusals pass through."""
    try:
        return fn()
    except (IntroError, ClerkRefused):
        raise
    except Exception as exc:  # noqa: BLE001 - socket, websocket, SDK decode: all fail closed
        raise IntroError("chain-read-missing", f"chain read failed: {_safe_detail(exc)}") from None


def _safe_detail(exc: BaseException) -> str:
    """PRE-INTAKE (RR2 review LOW): the real refusal cause for stderr: exception type + message,
    one line, <=300 chars, any word with "@" dropped (no user:pass@host). Chain data only; no key material."""
    msg = " ".join(w for w in str(exc).split() if "@" not in w)
    text = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
    return text if len(text) <= 300 else text[:300] + "..."


@dataclass
class Read:
    chain: ChainRead
    members: Any
    history: MemberHistory


class Clerk:
    def __init__(self, cfg: Config, *, signer: bool) -> None:
        self.cfg = cfg
        self.verifier = _plugin(cfg.verifier, "verifier")() if cfg.verifier else NetworkVerifier()
        opts = dict(cfg.chain_source.get("options") or {})
        if cfg.chain_source["factory"] == DEFAULT_CHAIN_SOURCE:
            opts["allow_finney"] = cfg.allow_finney  # only the Clerk's own flag decides
        factory = _plugin(cfg.chain_source["factory"], "chain_source")
        self.source = _chain_call(lambda: factory(cfg.network, cfg.netuid, opts))
        # RUNBOOK 3: refuse a node of another network / subnet before anything else
        if _chain_call(self.source.genesis_hash) != cfg.params.network_genesis:
            raise ClerkRefused("wrong-network", "chain genesis != params network_genesis")
        if self.source.netuid != cfg.params.netuid:
            raise ClerkRefused("wrong-network", "chain source netuid != params netuid")
        self.signer = None
        if signer:
            check_key_file(cfg.key_file)
            self.signer = _plugin(cfg.signer_loader, "signer_loader")(cfg.key_file)
            if self.signer.address != cfg.params.clerk or self.signer.key_type != cfg.params.clerk_key_type:
                raise ClerkRefused("key-file", "the key file is not the Clerk named in params")

    def read(self) -> Read:
        """RUNBOOK 3: block, day, UID, registration block, members and history all come from the
        Clerk's own finalized read; never from a filer."""
        r = _chain_call(self.source.finalized_read)
        if not isinstance(r.history, MemberHistory):
            raise IntroError("history-missing")
        # CLERK FIX1: an incomplete history is refused, never treated as valid
        if any(getattr(m, "hotkey", None) not in r.history.hotkeys for m in r.members):
            raise IntroError("history-missing", "a current member is missing from the member history")
        chain = ChainRead(block=r.block, day=r.day, registration_block_of=r.registration_block_of, uid_of=r.uid_of)
        return Read(chain, r.members, r.history)

    def register(self) -> IntroductionRegister:
        if self.cfg.state.exists():
            return load_state(self.cfg.state, self.cfg.params, self.verifier, self.signer)
        return IntroductionRegister(self.cfg.params, self.verifier, self.signer)

    # ---- pins + archive ------------------------------------------------------------------
    def pins(self) -> dict[str, str]:
        if not self.cfg.pins.exists():
            return {}
        return dict(json.loads(self.cfg.pins.read_bytes()))

    def _write_private(self, path: Path, data: bytes) -> None:
        """tmp + fsync file + os.replace + fsync dir; any failure = not-durable."""
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as h:
                h.write(data)
                h.flush()
                os.fsync(h.fileno())
            os.replace(tmp, path)
            _fsync_dir(self.cfg.private)
        except OSError as exc:
            raise IntroError("not-durable", f"{path.name}: {exc}") from None
        finally:
            tmp.unlink(missing_ok=True)

    def save_pins(self, pins: Mapping[str, str]) -> None:
        self._write_private(self.cfg.pins, json.dumps(dict(sorted(pins.items())), sort_keys=True).encode())

    def pending_close(self) -> str | None:
        p = self.cfg.private / PENDING_NAME
        if not p.exists():
            return None
        day = json.loads(p.read_bytes()).get("day")
        check_day(day)
        return day

    def set_pending(self, day: str) -> None:
        self._write_private(self.cfg.private / PENDING_NAME, json.dumps({"day": day}).encode())

    def clear_pending(self) -> bool:
        """CLERK FIX3 (R1): the close is committed once the pin log is proven. A failed unlink keeps the
        marker (exit 4; a bare retry finishes the SAME day). A failed folder fsync AFTER the unlink is
        logged, not exit 4: the close stands and nobody retries, so the day cannot advance; if the
        marker comes back after a crash, a bare close-day finishes the same day again (a no-op)."""
        try:
            (self.cfg.private / PENDING_NAME).unlink(missing_ok=True)
        except OSError as exc:
            raise IntroError("not-durable", f"{PENDING_NAME}: {exc}") from None
        try:
            _fsync_dir(self.cfg.private)
        except OSError as exc:
            log("close-marker-clear-not-durable", detail=type(exc).__name__)
            return False
        return True

    def archive_days(self) -> list[str]:
        out = []
        for p in self.cfg.archive.iterdir():
            n = p.name
            if n.startswith("intro-register-") and n.endswith(".json"):
                out.append(n[len("intro-register-"):-5])
        return sorted(out)

    def bodies(self) -> list[dict]:
        return [json.loads((self.cfg.archive / DAY_NAME.format(d)).read_bytes()) for d in self.archive_days()]

    def full_check(self) -> str:
        """REHEARSAL CORRECTIONS: FULL check_day_file_chain over every ARCHIVE body with the
        current pin (3-arg reader_pin on the latest closed day) + every kept pin."""
        days, pins = self.archive_days(), self.pins()
        if not days:
            raise ClerkRefused("chain-check", "no closed day yet", EXIT_CHAIN)
        latest = days[-1]
        if latest not in pins:
            raise ClerkRefused("chain-check", f"{latest} has no kept pin (close-day did not finish)", EXIT_CHAIN)
        try:
            check_day_file_chain(self.bodies(), self.verifier, **reader_pin(self.cfg.params, latest, pins[latest]),
                                 earlier_pins=pins)
        except (IntroError, ValueError, OSError) as exc:
            raise ClerkRefused("chain-check", f"{type(exc).__name__}: {exc}", EXIT_CHAIN) from None
        return latest


def _existing_entry(reg: IntroductionRegister, kind: str, envelope: Mapping[str, Any]) -> Any:
    """A filing already in the state (a re-run after not-durable): return its entry."""
    sha = envelope.get("payload_sha256") if isinstance(envelope, Mapping) else None
    for e in reg.entries():
        if kind == "lodge" and e.kind == "lodge" and e.data.get("card_sha256") == sha:
            return e
        if kind == "bind" and e.kind == "bind" and e.data.get("acceptance", {}).get("payload_sha256") == sha:
            return e
        if kind == "cancel" and e.kind == "cancel" and e.data.get("cancel", {}).get("payload_sha256") == sha:
            return e
    return None


def _verify_replay(reg: IntroductionRegister, kind: str, env: Any, old: Any) -> None:
    """CLERK FIX2 (review MED, review LOW): a re-run filing is re-verified in full before any receipt:
    parse (canonical payload, sha256), the stored envelope must be byte-equal, and the signature must
    hold under the signer + key type the Clerk recorded. Anything else: replay-mismatch, no receipt."""
    sub = parse(env)  # IntroError on a malformed envelope
    if kind == "lodge":
        domain, signer, key_type = DOMAIN_INTRO_CARD, old.data["introducer"], old.data["introducer_key_type"]
        stored = getattr(reg, "_card_envelopes", {}).get(old.data["card_sha256"])
        if stored is None:  # card no longer pending: its envelope is kept in the bind/superseded entry
            stored = next((e.data["card"] for e in reg.entries() if e.kind in ("bind", "superseded")
                           and e.data.get("card", {}).get("payload_sha256") == sub.payload_sha256), None)
    elif kind == "bind":
        domain, stored = DOMAIN_INTRO_ACCEPT, old.data["acceptance"]
        signer, key_type = stored.get("signer"), old.data["newcomer_key_type"]
    else:
        domain, stored = DOMAIN_INTRO_CANCEL, old.data["cancel"]
        lodge = next((e for e in reg.entries() if e.kind == "lodge"
                      and e.data["card_sha256"] == old.data["card_sha256"]), None)
        if lodge is None:
            raise ClerkRefused("replay-mismatch", "the cancelled card has no lodge entry", EXIT_REFUSED)
        signer, key_type = lodge.data["introducer"], lodge.data["introducer_key_type"]
    if stored is not None and dict(stored) != sub.to_dict():
        raise ClerkRefused("replay-mismatch", "the re-run filing differs from the stored filing", EXIT_REFUSED)
    open_envelope(sub, domain, signer=signer, key_type_of=pinned_key_type(key_type), verifier=reg.verifier)


def _receipt(entry: Any, kind: str, replayed: bool) -> dict[str, Any]:
    return {"kind": kind, "seq": entry.seq, "block": entry.block, "day": entry.day, "entry_hash": entry.hash,
            "replayed": replayed}


def cmd_file(clerk: Clerk, filing_path: str) -> dict[str, Any]:
    try:
        filing = json.loads(Path(filing_path).read_bytes())
    except (OSError, ValueError):
        raise ClerkRefused("bad-filing", "filing must be a JSON file", EXIT_REFUSED) from None
    if not isinstance(filing, Mapping) or filing.get("kind") not in ("lodge", "bind", "cancel", "expire"):
        raise ClerkRefused("bad-filing", "filing = {kind: lodge|bind|cancel|expire, envelope}", EXIT_REFUSED)
    if set(filing) - {"kind", "envelope"}:  # never a block, day or uid from a filer
        raise ClerkRefused("bad-filing", "a filing holds only kind and envelope", EXIT_REFUSED)
    kind, env = filing["kind"], filing.get("envelope")
    if kind == "expire" and env is not None:  # CLERK FIX2: expire is a sweep, never a signed filing
        raise ClerkRefused("bad-filing", "an expire filing holds no envelope", EXIT_REFUSED)
    reg = clerk.register()
    old = _existing_entry(reg, kind, env) if kind != "expire" else None
    if old is not None:  # RUNBOOK 6: same step re-run; make it durable, then the receipt
        _verify_replay(reg, kind, env, old)  # CLERK FIX2: full re-verification BEFORE save + receipt
        save_state(reg, clerk.cfg.state)  # rewrite + fsync file + fsync dir = durability re-proven
        return _receipt(old, kind, True)
    r = clerk.read()
    if kind == "lodge":
        reg.lodge(env, chain=r.chain, members=r.members, member_history=r.history)
    elif kind == "bind":
        reg.bind(env, chain=r.chain, members=r.members, member_history=r.history)
    elif kind == "cancel":
        reg.cancel(env, chain=r.chain, members=r.members)
    else:
        # CLERK FIX2: expire is IDEMPOTENT. It closes every card whose life ended before the Clerk's
        # finalized block; a re-run (e.g. after exit 4) re-saves the state (durability re-proven) and
        # closes only what is still due, so `expired` lists the cards closed by THIS run (empty when the
        # earlier run's state replace was already visible). No receipt is replayed; `pending` is the
        # count left open after this run.
        closed = reg.expire_due(chain=r.chain)
        save_state(reg, clerk.cfg.state)  # RUNBOOK 2
        return {"kind": "expire", "expired": closed, "block": r.chain.block, "pending": len(reg.pending_cards())}
    save_state(reg, clerk.cfg.state)  # RUNBOOK 2: saved BEFORE any receipt is handed out
    entry = _existing_entry(reg, kind, env)
    if entry is None:  # CLERK FIX1 (review): never a traceback for an unexpected missing value
        raise ClerkRefused("internal-missing", "the saved entry was not found; run check", EXIT_REFUSED)
    return _receipt(entry, kind, False)


def _next_day(day: str) -> str:
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()


def cmd_close_day(clerk: Clerk, day: str | None) -> dict[str, Any]:
    reg = clerk.register()
    r = clerk.read()
    days = clerk.archive_days()
    pending = clerk.pending_close()
    if pending is not None and day not in (None, pending):
        raise ClerkRefused("close-pending", f"finish close-day for {pending} first (re-run close-day)", EXIT_REFUSED)
    if day is None and pending is not None:
        day = pending  # CLERK FIX1: a retry finishes the SAME day, never the next one
    if day is None:
        if days:
            day = days[-1] if days[-1] not in clerk.pins() else _next_day(days[-1])
        elif reg.entries():
            day = reg.entries()[0].day
        else:
            day = (datetime.date.fromisoformat(r.chain.day) - datetime.timedelta(days=1)).isoformat()
    check_day(day)
    # REHEARSAL CORRECTIONS: only the latest closed day may be closed again
    if days and day < days[-1]:
        raise ClerkRefused("older-day", f"{day} is older than the latest closed day {days[-1]}; never re-closed",
                           EXIT_REFUSED)
    if not r.chain.day > day:  # refused before any marker or state change
        raise IntroError("day-open", f"{day} has not ended on the chain (chain day {r.chain.day})")
    if pending is None:
        clerk.set_pending(day)  # CLERK FIX3 (R1): the chosen day is recorded BEFORE any state change
    try:
        p = write_day_file(reg, day, clerk.cfg.archive, chain=r.chain, state_path=clerk.cfg.state)  # private
    except (IntroError, ClerkRefused) as exc:
        # a clean refusal raised before the seal is saved changes nothing: drop the marker this run made
        if pending is None and getattr(exc, "code", "") != "not-durable":
            clerk.clear_pending()
        raise
    body = json.loads(p.read_bytes())
    if not check_day_file(body):
        raise ClerkRefused("chain-check", f"{p.name} fails its own check", EXIT_CHAIN)
    pins = clerk.pins()
    if day in pins and pins[day] != body["sha256"]:
        raise ClerkRefused("chain-check", f"{day} differs from its kept pin", EXIT_CHAIN)
    pin = reader_pin(clerk.cfg.params, day, body["sha256"])  # 3-arg pin, the file's own sha256 field
    try:
        check_day_file_chain(clerk.bodies(), clerk.verifier, **pin, earlier_pins=pins)
    except (IntroError, ValueError) as exc:
        raise ClerkRefused("chain-check", f"{type(exc).__name__}: {exc}", EXIT_CHAIN) from None
    pins[day] = body["sha256"]
    clerk.save_pins(pins)  # fsync file + rename + fsync dir (the marker written above stays until here)
    if clerk.pins().get(day) != body["sha256"]:  # re-verify the pin as read back
        raise IntroError("not-durable", f"pin log for {day} did not read back")
    cleared = clerk.clear_pending()
    return {"closed": day, "sha256": body["sha256"], "pin": pin, "marker_cleared": cleared}


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _content_sha(blob: bytes) -> str | None:
    """CLERK FIX3 (review R4): the sha256 is recomputed from the content (check_day_file recomputes
    the canonical digest); a declared field alone never counts."""
    try:
        body = json.loads(blob)
    except ValueError:
        return None
    if not isinstance(body, dict) or not check_day_file(body):
        return None
    return body.get("sha256")


def _prove_file(path: Path, want_sha: str | None) -> None:
    """fsync the file and re-verify its sha256 field against the kept pin (CLERK FIX1)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
        with os.fdopen(fd, "rb") as h:
            fd = -1
            got = _content_sha(h.read())
    finally:
        if fd >= 0:
            os.close(fd)
    if want_sha is None or got != want_sha:
        raise ClerkRefused("chain-check", f"{path.name} sha256 != kept pin", EXIT_CHAIN)


def cmd_serve(clerk: Clerk, mainnet: bool) -> dict[str, Any]:
    if mainnet and not clerk.cfg.mainnet_export_enabled:  # an owner ruling: off by default
        raise ClerkRefused("mainnet-export-off", "mainnet export is not enabled in the config", EXIT_REFUSED)
    if mainnet and clerk.cfg.served_mainnet is None:
        raise ClerkRefused("bad-config", "served_mainnet_dir is not set")
    if not mainnet and clerk.cfg.network == "finney":  # CLERK FIX1: mainnet = minimized projection ONLY
        raise ClerkRefused("mainnet-projection-only", "on finney only `serve --mainnet` (projection) is allowed",
                           EXIT_REFUSED)
    pending = clerk.pending_close()
    if pending is not None:
        raise ClerkRefused("close-pending", f"close-day for {pending} is not proven on disk; re-run close-day",
                           EXIT_CHAIN)
    latest = clerk.full_check()  # FULL chain check with the current pin before every serve
    if mainnet:  # CLERK FIX1: never the full daily files on the mainnet path
        try:
            name = write_mainnet_public(clerk.register(), clerk.cfg.served_mainnet, stage_dir=clerk.cfg.stage).name
        except OSError as exc:
            raise IntroError("not-durable", f"serve: {exc}") from None
        return {"through_day": latest, "mainnet": str(name)}
    pins, served = clerk.pins(), []
    try:
        days = clerk.archive_days()
        expected = {DAY_NAME.format(d) for d in days}
        stray = sorted(p.name for p in clerk.cfg.served.iterdir() if p.name not in expected)
        if stray:  # CLERK FIX1: reported, never deleted
            log("served-stray", names=stray)
        for day in days:
            name = DAY_NAME.format(day)
            dest = clerk.cfg.served / name
            src = clerk.cfg.archive / name
            if dest.exists():
                if dest.read_bytes() != src.read_bytes():
                    raise ClerkRefused("served-differs", f"served {name} differs from the archive", EXIT_CHAIN)
                _prove_file(dest, pins.get(day))  # CLERK FIX1: a retry re-proves, never just skips
                continue
            tmp = clerk.cfg.stage / name  # RUNBOOK 8: copy (never move) ARCHIVE -> STAGE -> SERVED
            with open(src, "rb") as a, open(tmp, "wb") as b:
                shutil.copyfileobj(a, b)
                b.flush()
                os.fsync(b.fileno())
            if pins.get(day) is None or _content_sha(tmp.read_bytes()) != pins.get(day):
                tmp.unlink()
                raise ClerkRefused("chain-check", f"staged {name} sha256 != kept pin", EXIT_CHAIN)
            os.replace(tmp, dest)
            _fsync_dir(clerk.cfg.served)
            _prove_file(dest, pins.get(day))
            served.append(day)
        _fsync_dir(clerk.cfg.served)  # always: covers a retry after a dir fsync fault
        out: dict[str, Any] = {"through_day": latest, "served": served, "stray": stray}
    except OSError as exc:
        raise IntroError("not-durable", f"serve: {exc}") from None
    return out


def cmd_status(clerk: Clerk) -> dict[str, Any]:
    reg = clerk.register()
    served = sorted(p.name for p in clerk.cfg.served.iterdir())
    expected = {DAY_NAME.format(d) for d in clerk.archive_days()}
    return {"stray": [n for n in served if n not in expected],  # CLERK FIX2: allowlist, report only
            "network": clerk.cfg.network, "netuid": clerk.cfg.netuid, "entries": len(reg.entries()),
            "pending": len(reg.pending_cards()), "bindings": len(reg.bindings()),
            "sealed_through": reg.sealed_through, "archive_days": clerk.archive_days(), "pins": clerk.pins(),
            "served": served}


def cmd_check(clerk: Clerk) -> dict[str, Any]:
    check_key_file(clerk.cfg.key_file)
    r = clerk.read()
    reg = clerk.register()
    reg.verify()
    latest = clerk.full_check() if clerk.archive_days() else None
    return {"ok": True, "chain_block": r.chain.block, "chain_day": r.chain.day, "through_day": latest}


WRITES = ("file", "close-day", "serve", "check")  # CLERK FIX1: check may write the history cache


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m roa.introduction.clerk")
    ap.add_argument("--config", required=True)
    ap.add_argument("--config-sha256", required=True)  # CLERK FIX2: deployment config pinned at start
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("check")
    f = sub.add_parser("file")
    f.add_argument("filing")
    c = sub.add_parser("close-day")
    c.add_argument("--day")
    s = sub.add_parser("serve")
    s.add_argument("--mainnet", action="store_true")
    args = ap.parse_args(argv)
    lock = None
    try:
        cfg = load_config(args.config, args.config_sha256)
        if args.cmd in WRITES:
            lock = Lock(cfg.lock)  # RUNBOOK 1: every writing command, before any read or write
        clerk = Clerk(cfg, signer=args.cmd in ("file", "close-day", "serve"))
        if args.cmd == "file":
            out = cmd_file(clerk, args.filing)
        elif args.cmd == "close-day":
            out = cmd_close_day(clerk, args.day)
        elif args.cmd == "serve":
            out = cmd_serve(clerk, args.mainnet)
        elif args.cmd == "status":
            out = cmd_status(clerk)
        else:
            out = cmd_check(clerk)
    except ClerkRefused as exc:
        log("refused", cmd=args.cmd, code=exc.code, detail=exc.detail)
        return exc.exit_code
    except IntroError as exc:
        if exc.code == "not-durable":  # RUNBOOK 6: log the remedy; re-run the same command
            log("not-durable", cmd=args.cmd, code=exc.code, remedy=exc.remedy, detail=str(exc))
            return EXIT_NOT_DURABLE
        log("refused", cmd=args.cmd, code=exc.code, remedy=exc.remedy, detail=_safe_detail(exc))
        return EXIT_REFUSED
    except FileExistsError as exc:
        log("refused", cmd=args.cmd, code="file-exists", detail=str(exc))
        return EXIT_REFUSED
    except OSError as exc:  # CLERK FIX1: any other I/O error = not-durable code + remedy, no traceback
        log("not-durable", cmd=args.cmd, code="not-durable", remedy=IntroError("not-durable").remedy,
            detail=f"{type(exc).__name__}: {exc.strerror or ''}")
        return EXIT_NOT_DURABLE
    except (KeyError, TypeError, ValueError, AttributeError) as exc:  # CLERK FIX1 (review): clean refusal
        log("refused", cmd=args.cmd, code="unexpected-value", detail=type(exc).__name__)
        return EXIT_REFUSED
    finally:
        if lock is not None:
            lock.release()
    print(json.dumps(out, sort_keys=True), flush=True)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
