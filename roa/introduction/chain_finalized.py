"""Read-only finalized chain source for the Clerk (testnet 615 by default).

Clerk plug-in `chain_source` (clerk.py config, factory `finalized_source(network, netuid, options)`).
It never signs and never sends: the only calls are rpc_request (chain_getFinalizedHead,
chain_getHeader, chain_getBlockHash; JSON-RPC over websockets), and bittensor Subtensor.query /
query_map at a block number pinned to a finalized block hash (CLERK FIX4: SdkTransport below; the
live venv has NO async_substrate_interface). Imported lazily; unit tests inject a fake.

Storage read (pallet SubtensorModule unless noted), always at a FINALIZED block hash:
- Keys(netuid, uid) -> hotkey (query_map over netuid = the member list)
- Owner(hotkey) -> coldkey
- BlockAtRegistration(netuid, uid) -> registration block
- ImmunityPeriod(netuid) -> history sampling stride cap
- Timestamp.Now -> ms; block -> UTC day

Options: endpoint (ws/wss url, required), history_from_block (int, required unless history_file
already holds a scan), history_file (optional private JSON cache, 0600), history_stride (optional
int), key_type (default sr25519), allow_finney (set ONLY by clerk.py from its own flag).

LIMITS (testnet assumption, read with chain.py):
1. Member history incl. pruned is rebuilt by sampling Keys at finalized blocks from
   history_from_block to the head, stride = min(history_stride, ImmunityPeriod at head). A UID
   cannot be pruned inside its immunity period, so a normal registration is always seen. NOT seen:
   a hotkey that left inside one stride by another route (immunity period lowered in the past,
   owner/root action, subnet reset) or that was registered before history_from_block and left
   before it. Old state needs an ARCHIVE node; a pruning node fails closed (history-missing).
2. first_block = BlockAtRegistration at the first sample that saw the hotkey (not proof of the
   very first registration if it re-registered). Every (hotkey, coldkey) owner seen is kept.
   A start after the finalized head, a cache for another start block, a cache watermark ahead of
   the head, a corrupt / foreign / wrong-owner cache: all refused (history-missing), never partial.
   The sampling gap (1) is ACCEPTED for testnet 615 only (#9555); not for mainnet.
3. operator_group is an off-chain declaration: always "" here. key_type is not on chain:
   every member gets options key_type (default sr25519).
4. The member list = registered UIDs on chain (no membership-record check here).
"""

from __future__ import annotations

import datetime
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .chain import HistoryRecord, MemberHistory
from .errors import IntroError

DEFAULT_NETWORK = "test"
DEFAULT_NETUID = 615
PALLET = "SubtensorModule"
HISTORY_SCHEMA = "roa.intro-history/3"  # CLERK FIX1: owner history + coverage; FIX3: + sampling policy
OPTION_KEYS = frozenset({"endpoint", "history_from_block", "history_file", "history_stride", "key_type",
                         "allow_finney"})


def _v(obj: Any) -> Any:
    """Plain value of an SDK result (ScaleObj .value, nested up to 4 deep, or the value itself)."""
    for _ in range(4):  # CLERK FIX4b: a ScaleObj may wrap another wrapper
        if isinstance(obj, (str, bytes, int, list, tuple, dict)) or not hasattr(obj, "value"):
            break
        obj = obj.value
    return obj


def _int(obj: Any) -> int | None:
    import numbers

    value = _v(obj)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, numbers.Integral):  # CLERK FIX4b: numpy / SDK integer types
        return int(value)
    if isinstance(value, str):
        try:
            return int(value, 16) if value.startswith("0x") else int(value)
        except ValueError:
            return None
    return None


@dataclass(frozen=True)
class ChainMember:
    uid: int
    hotkey: str
    coldkey: str
    key_type: str = "sr25519"
    operator_group: str = ""


class ChainMembers:
    """Same interface as the register expects (get / in / iter / key_type_of / related)."""

    def __init__(self, members: Iterable[ChainMember] = ()) -> None:
        self._by = {m.hotkey: m for m in members}

    def __len__(self) -> int:
        return len(self._by)

    def __iter__(self):
        return iter(sorted(self._by.values(), key=lambda m: m.uid))

    def __contains__(self, hotkey: object) -> bool:
        return hotkey in self._by

    def get(self, hotkey: str) -> ChainMember | None:
        return self._by.get(hotkey)

    def key_type_of(self, address: str) -> str | None:
        m = self._by.get(address)
        return None if m is None else m.key_type

    def related(self, a: str, b: str) -> str | None:
        if a == b:
            return "same-hotkey"
        first, second = self._by.get(a), self._by.get(b)
        if first is None or second is None:
            known, other = (first, b) if first is not None else (second, a)
            return "same-coldkey" if known is not None and known.coldkey == other else None
        if first.coldkey == second.coldkey:
            return "same-coldkey"
        if first.operator_group and first.operator_group == second.operator_group:
            return "same-operator-group"
        return None


@dataclass(frozen=True)
class FinalizedRead:
    block: int
    block_hash: str
    day: str
    members: ChainMembers
    history: MemberHistory
    registration_block_of: Callable[[str], int | None]
    uid_of: Callable[[str], int | None]


class SdkTransport:
    """CLERK FIX4: the live transport, built ONLY on what the live venv has (bittensor + websockets;
    NO async_substrate_interface / substrateinterface / scalecodec). Same interface as before
    (rpc_request / query / query_map with block_hash=), so the fakes did not change.

    - rpc_request: one JSON-RPC call over websockets (a bittensor dependency) to the SAME endpoint:
      chain_getFinalizedHead, chain_getHeader, chain_getBlockHash only (read methods; nothing else).
    - query / query_map: bt.Subtensor(endpoint).query((pallet, item), params, block=N) /
      query_map(..., block=N), the public SDK 11.3.2 read the repo already uses live
      (roa/economy/nullweights.py _query). The SDK takes a block NUMBER, so each block_hash is
      pinned: N = chain_getHeader(hash).number, chain_getBlockHash(N) must equal hash, and the
      SDK's own client.block_info(N).hash (roa/common/chain.py genesis_hash) must equal hash.
      Any mismatch / error = chain-read-missing (fail closed).
    """

    _RPC = frozenset({"chain_getFinalizedHead", "chain_getHeader", "chain_getBlockHash"})

    def __init__(self, endpoint: str, *, bt_module: Any = None, ws_connect: Any = None) -> None:
        if bt_module is None:
            import bittensor as bt_module  # lazy: the repo's SDK (bittensor 11.3.2)
        if ws_connect is None:
            from websockets.sync.client import connect as ws_connect  # lazy: a bittensor dependency
        self._endpoint, self._connect = endpoint, ws_connect
        try:  # pin to this one endpoint (SDK client.py: fallback/archive pools default ON)
            self._client = bt_module.Subtensor(endpoint, fallback_endpoints=[], archive_endpoints=[])
        except TypeError:
            self._client = bt_module.Subtensor(endpoint)
        self._ws = None
        self._id = 0
        self._pinned: dict[str, int] = {}

    def rpc_request(self, method: str, params: list) -> Any:
        if method not in self._RPC:
            raise IntroError("chain-read-missing", f"rpc method not allowed: {method}")
        if self._ws is None:
            self._ws = self._connect(self._endpoint, open_timeout=30, close_timeout=5)
        self._id += 1
        self._ws.send(json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}))
        reply = json.loads(self._ws.recv(timeout=60))
        if not isinstance(reply, dict) or reply.get("id") != self._id:
            raise IntroError("chain-read-missing", f"{method}: bad reply")
        return reply

    def _rpc_result(self, method: str, params: list) -> Any:
        reply = self.rpc_request(method, params)
        if reply.get("error"):
            raise IntroError("chain-read-missing", f"{method} failed: {_rpc_err(reply)}")
        return reply.get("result")

    def _block_of(self, block_hash: str) -> int:
        h = str(block_hash).lower()
        if h in self._pinned:
            return self._pinned[h]
        header = self._rpc_result("chain_getHeader", [h])
        number = _int(header.get("number")) if isinstance(header, dict) else None
        if number is None:
            raise IntroError("chain-read-missing", f"header of a pinned block could not be read: {_short(header)}")
        canon = self._rpc_result("chain_getBlockHash", [number])
        try:
            info = _sync(self._client.block_info(number))
        except Exception as exc:  # noqa: BLE001 - fail closed, real cause kept
            raise IntroError("chain-read-missing", f"block {number}: SDK block_info failed: {_why(exc)}") from None
        sdk = getattr(info, "hash", None) if info is not None else None
        if _hx(canon) != _hx(h) or _hx(sdk) != _hx(h):  # CLERK FIX4b: 0x / case / bytes normalised
            raise IntroError("chain-read-missing", f"block {number}: hash pin mismatch (not canonical): "
                             f"pinned={_short(h)} rpc={_short(canon)} sdk={_short(sdk)}")
        self._pinned[h] = number
        return number

    def query(self, module: str, item: str, params: list, block_hash: str | None = None) -> Any:
        if block_hash is None:
            raise IntroError("chain-read-missing", "unpinned read refused")
        n = self._block_of(block_hash)
        try:
            return _sync(self._client.query((module, item), list(params), block=n))
        except Exception as exc:  # noqa: BLE001 - CLERK FIX4b: real cause in the refusal
            raise IntroError("chain-read-missing", f"query {module}.{item} at block {n}: {_why(exc)}") from None

    def query_map(self, module: str, item: str, params: list, block_hash: str | None = None) -> list:
        if block_hash is None:
            raise IntroError("chain-read-missing", "unpinned read refused")
        n = self._block_of(block_hash)
        try:
            return list(_sync(self._client.query_map((module, item), list(params), block=n)))
        except Exception as exc:  # noqa: BLE001 - CLERK FIX4b: real cause in the refusal
            raise IntroError("chain-read-missing", f"query_map {module}.{item} at block {n}: {_why(exc)}") from None

    def close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            ws.close()
        closer = getattr(self._client, "close", None)
        if callable(closer):
            _sync(closer())


def _short(value: Any, limit: int = 120) -> str:
    """CLERK FIX4b: a short printable form for refusal details (chain data only; no secrets pass here)."""
    text = value.hex() if isinstance(value, (bytes, bytearray)) else repr(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


def _why(exc: BaseException) -> str:
    """CLERK FIX4b: exception type + short message (no traceback), so a live refusal names its cause."""
    msg = " ".join(w for w in str(exc).split() if "@" not in w)  # never echo a user:pass@host form
    return f"{type(exc).__name__}: {msg[:160]}" if msg else type(exc).__name__


def _rpc_err(reply: Mapping[str, Any]) -> str:
    err = reply.get("error")
    if isinstance(err, dict):
        return _short(f"{err.get('code')} {err.get('message')} {err.get('data') or ''}".strip())
    return _short(err)


def _hx(value: Any) -> str | None:
    """CLERK FIX4b: one canonical hash form: lower-case hex without 0x (str or bytes)."""
    value = _v(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex() or None
    if not isinstance(value, str) or not value:
        return None
    s = value.lower()
    return s[2:] if s.startswith("0x") else s


def _sync(value: Any) -> Any:
    """The SDK client is sync in the repo's live use; if a call returns an awaitable, finish it here."""
    import inspect

    if inspect.isawaitable(value):
        import asyncio

        async def _wait() -> Any:
            return await value

        return asyncio.run(_wait())
    return value


def _default_substrate(endpoint: str) -> Any:
    return SdkTransport(endpoint)


class FinalizedChainSource:
    """chain_source plug-in. Read-only: no method here composes, signs or submits anything."""

    def __init__(self, network: str = DEFAULT_NETWORK, netuid: int = DEFAULT_NETUID,
                 options: Mapping[str, Any] | None = None, *,
                 substrate_factory: Callable[[str], Any] = _default_substrate) -> None:
        opts = dict(options or {})
        if set(opts) - OPTION_KEYS:
            raise IntroError("bad-schema", "chain_source options: " + ", ".join(sorted(OPTION_KEYS)))
        if network == "finney":
            if opts.get("allow_finney") is not True:
                raise IntroError("wrong-network", "finney is refused (the Clerk's allow_finney flag is off)")
        elif network != DEFAULT_NETWORK:
            raise IntroError("wrong-network", f"network must be {DEFAULT_NETWORK!r}")
        if type(netuid) is not int or netuid < 0:
            raise IntroError("bad-schema", "netuid must be a whole number")
        endpoint = opts.get("endpoint")
        if not isinstance(endpoint, str) or not endpoint.startswith(("ws://", "wss://")):
            raise IntroError("chain-read-missing", "chain_source needs options.endpoint (ws:// or wss://)")
        self.network, self.netuid = network, netuid
        self.key_type = opts.get("key_type", "sr25519")
        if self.key_type not in ("sr25519", "ed25519"):
            raise IntroError("bad-schema", "key_type must be sr25519 or ed25519")
        self._from = opts.get("history_from_block")
        if self._from is not None and (type(self._from) is not int or self._from < 0):
            raise IntroError("bad-schema", "history_from_block must be a whole number >= 0")
        self._stride_opt = opts.get("history_stride")
        if self._stride_opt is not None and (type(self._stride_opt) is not int or self._stride_opt < 1):
            raise IntroError("bad-schema", "history_stride must be a whole number >= 1")
        self._hfile = Path(opts["history_file"]) if opts.get("history_file") else None
        self._s = _transport(lambda: substrate_factory(endpoint))

    # ---- low-level reads -----------------------------------------------------------------
    def _rpc(self, method: str, params: list) -> Any:
        reply = _transport(lambda: self._s.rpc_request(method, params))
        if isinstance(reply, dict):
            if reply.get("error"):
                raise IntroError("chain-read-missing", f"{method} failed: {_rpc_err(reply)}")
            return reply.get("result")
        return reply

    def _q(self, module: str, item: str, params: list, block_hash: str) -> Any:
        return _v(_transport(lambda: self._s.query(module, item, params, block_hash=block_hash)))

    def block_hash(self, number: int) -> str:
        h = self._rpc("chain_getBlockHash", [int(number)])
        if not h:
            raise IntroError("chain-read-missing", f"no hash for block {number}")
        return str(h).lower()

    def genesis_hash(self) -> str:
        h = self.block_hash(0)
        return h[2:] if h.startswith("0x") else h

    def finalized_head(self) -> tuple[int, str]:
        head_hash = self._rpc("chain_getFinalizedHead", [])
        header = self._rpc("chain_getHeader", [head_hash]) if head_hash else None
        number = _int(header.get("number")) if isinstance(header, dict) else None
        if number is None or not head_hash:
            raise IntroError("chain-read-missing", "finalized head could not be read")
        return number, str(head_hash).lower()

    def day_of(self, block_hash: str) -> str:
        ms = _int(self._q("Timestamp", "Now", [], block_hash))
        if ms is None or ms <= 0:
            raise IntroError("chain-read-missing", "Timestamp.Now could not be read")
        return datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc).date().isoformat()

    def keys_at(self, block_hash: str) -> dict[int, str]:
        out: dict[int, str] = {}
        rows = _transport(lambda: list(self._s.query_map(PALLET, "Keys", [self.netuid], block_hash=block_hash)))
        for key, value in rows:
            raw = _v(key)
            uid = _int(raw[-1] if isinstance(raw, (list, tuple)) and raw else raw)
            hot = _v(value)
            if uid is None or not isinstance(hot, str):
                raise IntroError("chain-read-missing", "Keys entry could not be decoded")
            out[uid] = hot
        return out

    def coldkey_of(self, hotkey: str, block_hash: str) -> str:
        cold = self._q(PALLET, "Owner", [hotkey], block_hash)
        if not isinstance(cold, str) or not cold:
            raise IntroError("chain-read-missing", "Owner could not be read")
        return cold

    def registration_block_at(self, uid: int, block_hash: str) -> int | None:
        return _int(self._q(PALLET, "BlockAtRegistration", [self.netuid, uid], block_hash))

    # ---- history -------------------------------------------------------------------------
    def _load_history(self) -> dict:
        empty = {"schema": HISTORY_SCHEMA, "netuid": self.netuid, "genesis": None, "from_block": None,
                 "scanned_through": None, "records": {}, "history_stride": self._stride_opt}
        if self._hfile is None:
            return empty
        try:  # CLERK FIX1: one no-follow open, then fstat on that same descriptor
            fd = os.open(self._hfile, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return empty
        except OSError:
            raise IntroError("history-missing", "history_file cannot be opened (symlink or unreadable)") from None
        try:
            st = os.fstat(fd)
            # CLERK FIX3: exact 0600 (was: no group/other bits)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o600:
                raise IntroError("history-missing", "history_file must be a regular file of this user, mode 600")
            with os.fdopen(fd, "rb") as h:
                fd = -1
                data = json.loads(h.read())
        except (OSError, ValueError):
            raise IntroError("history-missing", "history_file is unreadable or corrupt") from None
        finally:
            if fd >= 0:
                os.close(fd)
        if not isinstance(data, dict) or data.get("schema") != HISTORY_SCHEMA or data.get("netuid") != self.netuid:
            raise IntroError("history-missing", "history_file is for another schema or subnet")
        recs = data.get("records")
        if (set(data) != set(empty) or not isinstance(recs, dict)
                or not all(type(data[k]) is int for k in ("from_block", "scanned_through"))
                or not all(isinstance(o, list) and o and all(isinstance(x, dict) and isinstance(x.get("coldkey"), str)
                                                          for x in o) for o in recs.values())):
            raise IntroError("history-missing", "history_file is corrupt or incomplete")
        if data["history_stride"] != self._stride_opt:  # CLERK FIX3 (review): sampling policy pinned
            raise IntroError("history-missing", "history_file was scanned with another history_stride; use a new file")
        return data

    def _save_history(self, data: dict) -> None:
        if self._hfile is None:
            return
        tmp = self._hfile.with_name(f".{self._hfile.name}.{os.getpid()}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as h:
                h.write(json.dumps(data, sort_keys=True).encode())
                h.flush()
                os.fsync(h.fileno())
            os.replace(tmp, self._hfile)
            dfd = os.open(self._hfile.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError as exc:
            raise IntroError("not-durable", f"history_file: {type(exc).__name__}") from None
        finally:
            tmp.unlink(missing_ok=True)

    def _sample(self, data: dict, block_hash: str) -> None:
        """CLERK FIX1: keep EVERY (hotkey, coldkey) owner seen, not only the first one."""
        recs = data["records"]
        for uid, hot in self.keys_at(block_hash).items():
            cold = self.coldkey_of(hot, block_hash)
            owners = recs.setdefault(hot, [])
            if not any(o["coldkey"] == cold for o in owners):
                owners.append({"coldkey": cold, "first_block": self.registration_block_at(uid, block_hash)})

    def history(self, head: int, head_hash: str) -> MemberHistory:
        """Full member history or a refusal: an incomplete history is NEVER returned (CLERK FIX1)."""
        data = self._load_history()
        genesis = self.genesis_hash()
        if data["genesis"] not in (None, genesis):
            raise IntroError("history-missing", "history_file is from another chain")
        data["genesis"] = genesis
        last = data["scanned_through"]
        if last is None and self._from is None:
            raise IntroError("history-missing", "set options.history_from_block (or a scanned history_file)")
        if last is not None:
            if self._from is not None and data["from_block"] != self._from:
                raise IntroError("history-missing", "history_file covers another start block than history_from_block")
            if last > head or last < data["from_block"]:
                raise IntroError("history-missing", "history_file watermark is ahead of the finalized head or invalid")
        else:
            if self._from > head:
                raise IntroError("history-missing", "history_from_block is after the finalized head (nothing covered)")
            data["from_block"] = self._from
        try:
            raw_imm = self._q(PALLET, "ImmunityPeriod", [self.netuid], head_hash)
        except IntroError as exc:  # CLERK FIX4b: keep the real cause
            raise IntroError("history-missing", f"ImmunityPeriod could not be read: {exc}") from None
        immunity = _int(raw_imm)
        if immunity is None or immunity < 1:
            raise IntroError("history-missing", f"ImmunityPeriod could not be read: value "
                             f"{type(raw_imm).__name__} {_short(raw_imm)}")
        stride = min(self._stride_opt or immunity, immunity)
        start = self._from if last is None else last + stride
        b = start
        try:
            while b < head:
                self._sample(data, self.block_hash(b))
                b += stride
            b = head
            self._sample(data, head_hash)  # the head is always sampled
        except IntroError as exc:  # any read failure inside the scan = incomplete history: refused
            if exc.code == "history-missing":
                raise
            # CLERK FIX4b: name the block and the real cause (old state is pruned on a non-archive node)
            raise IntroError("history-missing", f"history scan failed at block {b} (head {head}): {exc}"
                             " [old blocks need an archive endpoint]") from None
        except Exception as exc:  # decode errors: fail closed
            raise IntroError("history-missing", f"history scan failed at block {b}: {_why(exc)}") from None
        data["scanned_through"] = head
        self._save_history(data)
        return MemberHistory(HistoryRecord(hot, o["coldkey"], "", o.get("first_block"))
                             for hot, owners in sorted(data["records"].items()) for o in owners)

    # ---- the one read the Clerk makes -----------------------------------------------------
    def finalized_read(self) -> FinalizedRead:
        head, head_hash = self.finalized_head()
        keys = self.keys_at(head_hash)
        members = ChainMembers(ChainMember(uid, hot, self.coldkey_of(hot, head_hash), self.key_type)
                               for uid, hot in keys.items())
        uid_by_hot = {hot: uid for uid, hot in keys.items()}
        reg_blocks = {hot: self.registration_block_at(uid, head_hash) for uid, hot in keys.items()}
        return FinalizedRead(block=head, block_hash=head_hash, day=self.day_of(head_hash), members=members,
                             history=self.history(head, head_hash),
                             registration_block_of=reg_blocks.get, uid_of=uid_by_hot.get)


def _transport(fn: Callable[[], Any]) -> Any:
    """CLERK FIX3 (review F1): a socket / websocket / SDK error is a chain-read refusal, never an
    OSError (which the Clerk would report as not-durable) or a traceback."""
    try:
        return fn()
    except IntroError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed
        raise IntroError("chain-read-missing", f"chain transport failed: {_why(exc)}") from None


def finalized_source(network: str, netuid: int, options: Mapping[str, Any]) -> FinalizedChainSource:
    """The default clerk.py chain_source factory."""
    return FinalizedChainSource(network, netuid, options)
