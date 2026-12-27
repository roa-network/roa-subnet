"""What a planned weights call really is (code round 2026-11-30, the plan-check fix; fix pass 1).

The SDK (bittensor 11.3.2) plans a weights intent with client.plan(...). Its Plan.to_dict()
has NO "call" key: a check that reads plan["call"] finds nothing, and the old check then
skipped itself, so it checked nothing. The call the chain would receive is Plan.call: the
encoded call (SCALE bytes). When the plan is made with proxy_for, Plan.call is the OUTER call
Proxy.proxy, and the weights call is its last argument.

This module reads the call itself. It accepts the call as bytes, as hex text, as an object that
carries either, or as an already decoded call (call_module / call_function / call_args). It
unwraps ONE Proxy.proxy and names the inner call. weights_call_problems() then says what is
wrong with it. A call it cannot read is never taken for a good one: the caller refuses to send
(a check that cannot run never passes).

Fix pass 1 (review H1): NO call index is written into this module. Encoded bytes are read only
with a CallTable, and a CallTable is made only from calls that the chain's OWN metadata encoded
(CallTable.from_references: the backend asks the SDK client that made the plan to encode one
reference call of each weights function and one Proxy.proxy around it, with known arguments;
nothing is signed). From those it takes the pallet and call numbers, the account form of the
proxy call and the number of the Weights proxy type, and it checks that the argument layouts
below read each reference call back exactly, to its last byte. A runtime that moves a number
gives other numbers in its own references; a runtime that changes an argument type fails that
check and no table is made (every send refused until this module is updated). Without a table an
encoded call is unreadable. A known weights call is read to its last argument: a call header
with no arguments, or with bytes left over, is unreadable.

The argument layouts are those of the runtime source (pallets/subtensor dispatches.rs at spec
497, read 2026-11-29): set_mechanism_weights(netuid u16, mecid u8, dests Vec<u16>,
weights Vec<u16>, version_key u64); commit_timelocked_mechanism_weights(netuid u16, mecid u8,
commit Vec<u8>, reveal_round u64, commit_reveal_version u16). They are never trusted alone: see
above. Proxy.proxy(real, force_proxy_type, call) is: the call's two numbers, the real account
(address form, then 32 bytes), the proxy type as an option (0 = none; 1, then one byte), then
the inner call.

What this proves and what it does not (fix pass 1, review H2): the check runs on the SDK's own
plan, and the backends run it again at send time on a plan made with the send's own signer
(sent_call_problems). SDK 11.3.2's execute() makes its own plan once more and submits that plan's
call; the bytes execute() signs are NOT read here. So this is a preflight: the live proof that
the call signed is the call checked stays open (the testnet proof steps T5/T6).

Fix pass 2 (review H1/N1, H2/N2):
- One runtime. A CallTable carries the runtime spec version it was made at (spec_version). The
  backend reads the node's spec version BEFORE the plan, makes the table after it, and reads the
  spec version again: unless all three are one runtime, no table is made and nothing is read. A
  read call names the spec version of its table and the sha256 of its encoded bytes.
- Arguments. A known weights call is read with its arguments (the commit ciphertext only by its
  size); the senders check the subnet, the mechanism and (plain call) the version key against
  their own (weights_call_problems(expected_args=...)). An SDK plan's call is read ONLY from its
  encoded bytes with the table (describe_into): a decoded form, or an object that also carries a
  decoded form, is never read in its place. describe(..., decoded=True) still reads a decoded call
  for other callers, and then every argument must be present once, with a value of its layout's
  kind (no missing value, no name twice, no number where a list is due).
- The call signed. sent_call_problems compares the whole call, not only its shape: module,
  function, proxy, every argument except the ones made anew at each plan (VOLATILE_ARGS: the
  commit's drand round and ciphertext size), the spec version and, for a plain call, the exact
  encoded bytes. CheckedSigner stands in for the send's key at the SDK's signing step: it reads the
  call at the start of the payload the SDK asks it to sign, with the same table, and signs only
  when that call passes the same checks and is the checked call. A payload it cannot read (a
  payload longer than 256 bytes is signed as its 32-byte hash) is refused: nothing is signed.
  NOT proven on the real SDK (OWED): that SDK 11.3.2 takes this object as its signer and passes
  the unhashed payload to sign(); a timelocked commit is likely to be longer than 256 bytes, so on
  a commit-reveal subnet this check is expected to REFUSE until a supported way to sign the
  checked plan's own call is proven.

Fix pass 3 (large payloads): no hash is ever accepted in place of the payload it stands for (the
weaker check is NOT used). The route for a payload longer than 256 bytes is the SDK's offline
signing route: the SDK builds the unsigned extrinsic and hands out the WHOLE signing payload, the
call first; CheckedSigner.sign_unhashed reads and checks the call at its start, and only then makes
the bytes the key signs from it (signing_bytes: the payload, or its blake2b-256 hash when it is
longer than 256 bytes). The chain checks the signature against the payload of the extrinsic it
receives, so a signature made this way is valid only for an extrinsic that carries the checked call.
The backend side (asking SDK 11.3.2 for that payload, and submitting the extrinsic with the signature)
is NOT built: the SDK source is not in this tree (OWED, fix pass 3 Q1: executor.py prepare_call and
the signature-payload code to read on the test server). Until it is built, sign() keeps refusing a
hashed payload and a large commit is not sent.

Fix pass 5 (owner #13064 decision 1): the backend side is BUILT in roa.common.chain
(BittensorBackend._send_offline, from the chair's excerpt of SDK 11.3.2 executor.prepare_call /
submit_signature and codec.signature_payload_parts): the payload handed to sign_unhashed is rebuilt
from the codec's parts (call ++ extra ++ additional) of the prepared extrinsic of the checked
send-time plan's call. This module is unchanged in logic: sign() still refuses every bare hash.
[A] Not run on the real SDK (OWED: the UnsignedExtrinsic field names, where the codec is kept, live
proof on 615).
"""

from __future__ import annotations

from collections.abc import Sequence as AbcSequence, Set as AbcSet
import hashlib
import inspect
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from .errors import RoaError
from .keys import account_id, same_account

COMMIT_FUNCTION = "commit_timelocked_mechanism_weights"
PLAIN_FUNCTION = "set_mechanism_weights"
WEIGHTS_PROXY_TYPE_NAME = "Weights"

#: The argument layouts of the two weights calls (name, kind), in their encoded order. Checked
#: against the chain's own encoding every time a CallTable is made (CallTable.from_references).
LAYOUTS: dict[str, tuple[tuple[str, str], ...]] = {
    PLAIN_FUNCTION: (("netuid", "u16"), ("mecid", "u8"), ("dests", "vec_u16"), ("weights", "vec_u16"),
                     ("version_key", "u64")),
    COMMIT_FUNCTION: (("netuid", "u16"), ("mecid", "u8"), ("commit", "bytes"), ("reveal_round", "u64"),
                      ("commit_reveal_version", "u16")),
}
#: The arguments of every name a decoded Proxy.proxy carries.
PROXY_ARGS = frozenset({"real", "force_proxy_type", "call"})
#: Fix pass 2: arguments made anew every time the same intent is planned (the timelock ciphertext is
#: encrypted again, against the drand round of that moment). The send-time comparisons leave them out.
VOLATILE_ARGS: dict[str, frozenset] = {COMMIT_FUNCTION: frozenset({"reveal_round", "commit_size"})}
_BITS = {"u8": 8, "u16": 16, "u64": 64}

UNREADABLE = "chain plan: the planned call could not be read; nothing is sent (a check that cannot run never passes)"

#: Fix pass 3: a substrate signing payload longer than this many bytes is signed as its blake2b-256 hash (the
#: extrinsic format's rule). CheckedSigner.sign_unhashed applies the rule itself, AFTER the call is read.
SIGNING_PAYLOAD_HASH_OVER = 256


def signing_bytes(payload: bytes) -> bytes:
    """Fix pass 3: the bytes a key signs for a whole signing payload: the payload itself, or its blake2b-256 hash
    when it is longer than SIGNING_PAYLOAD_HASH_OVER bytes."""
    data = bytes(payload)
    if len(data) > SIGNING_PAYLOAD_HASH_OVER:
        return hashlib.blake2b(data, digest_size=32).digest()
    return data

_HEX = re.compile(r"^(?:0[xX])?((?:[0-9a-fA-F]{2})+)$")
_ACCOUNT_HEX = re.compile(r"^0x[0-9a-f]{64}$")


class PlannedCallUnreadable(ValueError):
    """The planned call is missing or has a shape this module does not read."""


class PlanChangedAtSend(RoaError):
    """Fix pass 1 (review H2): at send time the SDK plans another call than the one that was checked,
    or no checked call was handed to the send. Nothing is signed. failures lists every reason."""

    def __init__(self, failures: list[str]) -> None:
        self.failures = list(failures)
        super().__init__("; ".join(self.failures))


# -- core build round 1 (R1-A6): the commitment-burn switch is never prepared, planned or signed ------------------

#: Names that mark the commitment-burn switch: any call whose function names a commit burn (sudo_set_commit_burn_*,
#: set_commit_burn_*), and any call that writes the Commitments pallet's CommitBurnConfig storage item.
FORBIDDEN_BURN_WORDS = ("commit_burn", "commitburn", "commitment_burn", "commitmentburn")
#: Fix round 1b (review H5): the storage key prefix of Commitments.CommitBurnConfig:
#: twox128("Commitments") ++ twox128("CommitBurnConfig") (a test recomputes it with xxhash). Any write of a key under
#: this prefix (System.set_storage, a raw key in any argument), as bytes or as hex text, is the switch.
COMMIT_BURN_STORAGE_PREFIX = bytes.fromhex("ca407206ec1ab726b2636c4b145ac287" "8e60119d5fb711d8749d635a1fe1bf95")
#: Fix round 1b (review H5): attributes read on SDK call objects (and the mapping keys of the same meaning).
CALL_NAME_FIELDS = ("module", "function", "call_module", "call_function", "pallet", "call_name", "name")
CALL_ARG_FIELDS = ("params", "args", "call_args", "value", "call", "calls", "inner_call", "call_data", "data",
                   "main", "fallback")
#: Keys whose value is a nested call (fix round 1c: and Utility.if_else's main / fallback). Mapping keys are matched
#: after case folding (call, Call, CALL); object attributes by their lowercase name. Each nested call must itself be
#: a readable call (see _call_unreadable): raw bytes, hex text, None, a scalar or an unnamed call is refused.
NESTED_CALL_KEYS = frozenset({"call", "calls", "inner_call", "call_data", "main", "fallback"})
#: Fix round 1e (review R1D-M1/L1): only "calls" accepts a sequence of nested calls; singular nested-call keys
#: ("call", "inner_call", "call_data", "main", "fallback", "data") require a single readable call.
_NESTED_CALL_SEQUENCE_KEYS = frozenset({"calls"})
#: Fix round 1e (review R1D-M1): exact field names of the pinned SDK generated Call NamedTuple
#: (bittensor._generated.calls.Call, MRO: (Call, tuple, object)).
_SDK_CALL_FIELDS = ("module", "function", "params")
#: Fix round 1c: the call depth read before a call is treated as unreadable (also bounds a self-referring call).
MAX_CALL_DEPTH = 16
_HEX_TEXT = re.compile(r"^(0x)?([0-9a-fA-F]{2})+$")
FORBIDDEN_BURN_TEXT = ("the commitment-burn switch is never prepared, planned or signed by this code: it needs an explicit "
                       "owner ruling for that exact call, made outside this software")


class ForbiddenOwnerCall(RoaError):
    """Core build round 1: a call on the forbidden owner-call list was asked for. Nothing is prepared or signed."""

    def __init__(self, failures: list[str]) -> None:
        self.failures = list(failures)
        super().__init__("; ".join(self.failures))


_BURN_FLAT = tuple(sorted({re.sub(r"[^a-z0-9]+", "", word) for word in FORBIDDEN_BURN_WORDS}))


def _text_mentions_burn(text: str) -> bool:
    """Fix round 1b (review H5): names are compared after folding case and dropping EVERY separator (any character
    that is not a letter or a digit), so commit-burn, Commit/Burn, commit:burn, commit\\nburn and commitment_burn
    all match; hex text is also decoded and read as bytes."""
    flat = re.sub(r"[^a-z0-9]+", "", str.lower(text))
    if any(word in flat for word in _BURN_FLAT):
        return True
    if COMMIT_BURN_STORAGE_PREFIX.hex() in flat:
        return True  # the storage prefix inside longer hex text, at any position
    stripped = "".join(str.split(text))
    if _HEX_TEXT.match(stripped):
        raw = bytes.fromhex(stripped[2:] if stripped[:2].lower() == "0x" else stripped)
        return _bytes_mention_burn(raw)
    return False


def _bytes_mention_burn(raw: bytes) -> bool:
    if COMMIT_BURN_STORAGE_PREFIX in raw:
        return True
    text = raw.decode("utf-8", "ignore")
    flat = re.sub(r"[^a-z0-9]+", "", text.lower())
    return any(word in flat for word in _BURN_FLAT) or COMMIT_BURN_STORAGE_PREFIX.hex() in flat


def _load_pinned_sdk_call() -> Optional[type]:
    """Fix round 1f (review R1E-L1): pin bittensor._generated.calls.Call once at module import time so a later
    swap of bittensor._generated.calls.Call cannot substitute another class."""
    try:
        from bittensor._generated.calls import Call as sdk_call
    except Exception:  # noqa: BLE001 - SDK unavailable -> fail closed
        return None
    if (
        isinstance(sdk_call, type)
        and issubclass(sdk_call, tuple)
        and sdk_call.__name__ == "Call"
        and sdk_call.__module__ == "bittensor._generated.calls"
        and getattr(sdk_call, "_fields", None) == _SDK_CALL_FIELDS
    ):
        return sdk_call
    return None


_PINNED_SDK_CALL: Optional[type] = _load_pinned_sdk_call()


def _is_pinned_sdk_call(value: Any) -> bool:
    """Fix round 1e (review R1D-M1) & round 1f (review R1E-L1): True ONLY for an exact instance of the pinned SDK's
    generated bittensor._generated.calls.Call NamedTuple captured at import time (exact class identity, never a
    subclass, never a plain tuple or look-alike NamedTuple, and immune to a later swap of
    bittensor._generated.calls.Call) whose declared _fields are ('module', 'function', 'params') and tuple length is 3."""
    if _PINNED_SDK_CALL is None:
        return False
    cls = type(value)
    return (
        cls is _PINNED_SDK_CALL
        and getattr(cls, "_fields", None) == _SDK_CALL_FIELDS
        and tuple.__len__(value) == len(_SDK_CALL_FIELDS)
    )


def _is_exact_str(value: Any) -> bool:
    """Fix round 1g (review R1F-L1): True ONLY for an exact built-in str (never a str subclass with custom
    __hash__ / __eq__ or a non-str type)."""
    return type(value) is str


def _is_exact_dict(value: Any) -> bool:
    """Fix round 1f (review R1E-M1): True ONLY for an exact built-in dict (never a dict subclass or custom Mapping)."""
    return type(value) is dict


def _exact_dict_has_exact_str_keys(value: dict) -> bool:
    """Fix round 1g (review R1F-L1): True ONLY when every key of an exact built-in dict has exact type str."""
    return all(type(key) is str for key in dict.keys(value))


def _is_exact_list_or_tuple(value: Any) -> bool:
    """Fix round 1f (review R1E-M1): True ONLY for an exact built-in list or tuple (never a subclass)."""
    cls = type(value)
    return cls is list or cls is tuple


def _is_exact_collection(value: Any) -> bool:
    """Fix round 1f (review R1E-M1): True ONLY for an exact built-in list, tuple, set, or frozenset."""
    cls = type(value)
    return cls is list or cls is tuple or cls is set or cls is frozenset


def _exact_seq_iter(value: Any):
    """Iterate an exact built-in list or tuple via its unbound __iter__."""
    cls = type(value)
    if cls is list:
        return list.__iter__(value)
    if cls is tuple:
        return tuple.__iter__(value)
    raise _Unreadable(f"non-exact sequence: {cls.__name__}")


def _exact_collection_iter(value: Any):
    """Iterate an exact built-in list, tuple, set, or frozenset via its unbound __iter__."""
    cls = type(value)
    if cls is list:
        return list.__iter__(value)
    if cls is tuple:
        return tuple.__iter__(value)
    if cls is set:
        return set.__iter__(value)
    if cls is frozenset:
        return frozenset.__iter__(value)
    raise _Unreadable(f"non-exact collection: {cls.__name__}")


def _is_opaque_nested_call(key: Any, item: Any, depth: int = 0) -> bool:
    """A nested call that cannot be read is refused (fail closed). Fix round 1c: under a nested-call key (call, calls,
    inner_call, call_data, main, fallback) every item must be a readable call (named module and function, readable
    arguments): raw bytes, hex text, an index-only or params-only call and an object whose call attributes cannot be
    read are all refused. Fix round 1e (review R1D-L1): forwards call depth rather than resetting to 0.
    Fix round 1g (review R1F-L1): any non-exact-str key (str subclass, bytes, int, etc.) is refused."""
    if not _is_exact_str(key):
        return True
    lowered = str.lower(key)
    if lowered not in NESTED_CALL_KEYS:
        return False
    return _nested_unreadable(item, depth, allow_sequence=lowered in _NESTED_CALL_SEQUENCE_KEYS)


def _entry_nested_unreadable(entry: Any, depth: int) -> bool:
    """Fix round 1d (review R1C-H1): a decoded argument entry {"name": <k>, "value": <v>} whose name is a
    nested-call key (call, calls, inner_call, call_data, main, fallback; any case) carries a nested call: its value
    must itself be a readable call (or, for "calls", a sequence of readable calls). Raw bytes, hex, None, a scalar or
    an unreadable object there is refused (fail closed). A name that cannot be read is unreadable too.
    Fix round 1f (review R1E-M1) & round 1g (review R1F-L1): non-exact Mappings and dicts with any non-exact-str key
    are refused; exact dicts are read via dict.__contains__ and dict.__getitem__."""
    if isinstance(entry, Mapping):
        if not _is_exact_dict(entry) or not _exact_dict_has_exact_str_keys(entry):
            return True
        if not (dict.__contains__(entry, "name") and dict.__contains__(entry, "value")):
            return False
        name = _name_text(dict.__getitem__(entry, "name"))
        if name is None:
            return True
        lowered = str.lower(str.strip(name))
        if lowered not in NESTED_CALL_KEYS:
            return False
        return _nested_unreadable(
            dict.__getitem__(entry, "value"), depth, allow_sequence=lowered in _NESTED_CALL_SEQUENCE_KEYS
        )
    return False


def _args_nested_unreadable(args: Any, depth: int) -> bool:
    """Fix round 1d (review R1C-H1): every nested call carried by an argument container (an exact dict keyed by a
    nested-call key, or exact list/tuple of decoded {name, value} entries) is readable. Fix round 1e (review R1D-L1):
    forwards depth. Fix round 1f (review R1E-M1) & round 1g (review R1F-L1): refuses non-exact Mappings, dicts with
    any non-exact-str key, and list/tuple subclasses; reads exact dicts via dict.items and exact lists/tuples via
    unbound __iter__."""
    if isinstance(args, Mapping):
        if not _is_exact_dict(args) or not _exact_dict_has_exact_str_keys(args):
            return True
        return any(_is_opaque_nested_call(key, item, depth) for key, item in dict.items(args))
    if isinstance(args, (list, tuple)):
        if not _is_exact_list_or_tuple(args):
            return True
        return any(_entry_nested_unreadable(entry, depth) for entry in _exact_seq_iter(args))
    return False


def _nested_unreadable(item: Any, depth: int, *, allow_sequence: bool = False) -> bool:
    """A value in a nested-call position: one call, or (when allow_sequence=True, i.e. "calls") an exact built-in
    list / tuple / set / frozenset of calls, each readable. Fix round 1e (review R1D-M1): an exact pinned SDK Call
    NamedTuple is one call, never iterated as a tuple of calls. Fix round 1f (review R1E-M1): only exact built-in
    collections are iterated via unbound __iter__; subclasses are refused."""
    try:
        if allow_sequence and not _is_pinned_sdk_call(item) and _is_exact_collection(item):
            return any(_call_unreadable(element, depth + 1) for element in _exact_collection_iter(item))
        return _call_unreadable(item, depth + 1)
    except Exception:  # noqa: BLE001 - a nested call that cannot be traversed is not readable
        return True


#: Fix round 1c: the call identities accepted: the SDK's generated Call (module, function, params) and the decoded
#: form (call_module, call_function, call_args). pallet / call_name / name are never proof of a call's identity.
_IDENTITY_PAIRS = (("module", "function"), ("call_module", "call_function"))
_ARGS_FIELDS = ("params", "args", "call_args")
_MISSING = object()


def _name_text(value: Any) -> Optional[str]:
    """A call name: non-empty exact str, or an exact dict with exact-str keys that carries it under 'name'
    (the SDK's call_module form). Fix round 1g (review R1F-L1): str subclasses and non-exact-str keys are refused."""
    if isinstance(value, Mapping):
        if not _is_exact_dict(value) or not _exact_dict_has_exact_str_keys(value):
            return None
        value = dict.__getitem__(value, "name") if dict.__contains__(value, "name") else None
    return value if _is_exact_str(value) and str.strip(value) else None


def _read_attr(value: Any, name: str) -> Any:
    """An attribute of a call object: _MISSING when the object does not define it; raises _Unreadable when it is
    defined but cannot be read (a property that raises, whatever the exception)."""
    try:
        inspect.getattr_static(value, name)
    except AttributeError:
        if not hasattr(type(value), "__getattr__"):
            return _MISSING
    try:
        return getattr(value, name)
    except AttributeError:
        if hasattr(type(value), "__getattr__"):
            return _MISSING
        raise _Unreadable(name) from None
    except Exception:  # noqa: BLE001 - defined but unreadable
        raise _Unreadable(name) from None


class _Unreadable(Exception):
    pass


def _args_readable(args: Any) -> bool:
    """An argument container: an exact built-in dict with exact-str keys (empty for a call with no arguments), or an
    exact built-in list/tuple of exact-dict {name, value} entries with exact-str keys and unique exact-str names.
    Fix round 1f (review R1E-M1) & round 1g (review R1F-L1): any dict, list or tuple subclass, custom Mapping,
    non-exact-str dict key, or str-subclass entry name is refused."""
    if _is_exact_dict(args):
        return _exact_dict_has_exact_str_keys(args)
    if _is_exact_list_or_tuple(args):
        names = []
        for entry in _exact_seq_iter(args):
            if (
                not _is_exact_dict(entry)
                or not _exact_dict_has_exact_str_keys(entry)
                or not dict.__contains__(entry, "name")
                or not dict.__contains__(entry, "value")
                or _name_text(dict.__getitem__(entry, "name")) is None
            ):
                return False
            names.append(dict.__getitem__(entry, "name"))
        return len(set(names)) == len(names)
    return False


def _call_unreadable(call: Any, depth: int = 0) -> bool:
    """See _call_shape_unreadable; any exception while reading = unreadable (fail closed, never raised)."""
    try:
        return _call_shape_unreadable(call, depth)
    except Exception:  # noqa: BLE001
        return True


def _call_shape_unreadable(call: Any, depth: int) -> bool:
    """Fix round 1c: True unless call is a READABLE call representation, fail closed:
    - an exact dict, an exact pinned SDK Call, or an object (never bytes, text, a number, None, a bare list/tuple/set,
      a dict/list/tuple/set subclass, or a custom Mapping/Sequence/Set);
    - every call field it defines is readable (an attribute or mapping access that raises = unreadable);
    - a coherent identity: module + function, or call_module + call_function, as non-empty text (or the SDK's
      {"name": ...} exact-dict form), and no defined name field of another type;
    - an argument container (params / args / call_args): an exact dict (empty for no arguments) or exact list/tuple
      of exact-dict decoded entries;
    - every nested call (call, calls, inner_call, call_data, main, fallback; and data, the encoded-call container)
      is itself readable: raw bytes, hex, None, a scalar, an index-only or params-only call are refused.
    Benign byte ARGUMENT values of a readable call (a commit's ciphertext) are not judged here."""
    if depth > MAX_CALL_DEPTH:
        return True
    is_sdk_call = _is_pinned_sdk_call(call)
    if call is None or (
        not is_sdk_call
        and isinstance(
            call,
            (
                bytes,
                bytearray,
                memoryview,
                str,
                bool,
                int,
                float,
                complex,
                list,
                tuple,
                set,
                frozenset,
                AbcSequence,
                AbcSet,
            ),
        )
    ):
        return True
    if isinstance(call, Mapping) and not _is_exact_dict(call):
        return True  # fix round 1f (review R1E-M1): dict subclass / custom Mapping call wrapper refused
    wanted = CALL_NAME_FIELDS + CALL_ARG_FIELDS + ("call_index",)
    try:
        if is_sdk_call:
            fields = {name: _MISSING for name in wanted}
            fields["module"], fields["function"], fields["params"] = tuple.__iter__(call)
        elif _is_exact_dict(call):
            folded: dict = {}
            for key, val in dict.items(call):
                if not _is_exact_str(key):
                    return True  # fix round 1g (review R1F-L1): every call dict key must be exact str
                lowered = str.lower(key)
                if lowered in wanted:
                    if dict.__contains__(folded, lowered):
                        return True  # fix round 1d (R1C-L1): two casings of one call field are ambiguous
                    folded[lowered] = val
            fields = {name: dict.__getitem__(folded, name) if dict.__contains__(folded, name) else _MISSING for name in wanted}
        else:
            fields = {name: _read_attr(call, name) for name in wanted}
    except Exception:  # noqa: BLE001 - _Unreadable, or a mapping whose access raises
        return True
    identity = None
    for module_field, function_field in _IDENTITY_PAIRS:
        module, function = fields[module_field], fields[function_field]
        for value in (module, function):
            if value is not _MISSING and _name_text(value) is None:
                return True  # a defined call name that is not readable text (wrong type, callable, blank)
        if module is not _MISSING and function is not _MISSING:
            identity = (_name_text(module), _name_text(function))
    if identity is None:
        return True  # no coherent identity (index-only, params-only, value-only, a lone module or function)
    present = [fields[name] for name in _ARGS_FIELDS if fields[name] is not _MISSING]
    if not present or not all(_args_readable(args) for args in present):
        return True  # no argument container, or one that is not readable
    if any(_args_nested_unreadable(args, depth) for args in present):
        return True  # fix round 1d (R1C-H1): a nested call inside the arguments that cannot be read
    for name in ("call", "calls", "inner_call", "call_data", "main", "fallback", "data"):
        item = fields[name]
        if item is not _MISSING and _nested_unreadable(
            item, depth, allow_sequence=name in _NESTED_CALL_SEQUENCE_KEYS
        ):
            return True
    value = fields["value"]
    if value is not _MISSING and isinstance(value, (bytes, bytearray, memoryview, str)):
        return True  # the call's own encoded form standing in for it
    return False


def _mentions_burn_nested(item: Any, call_depth: int, *, allow_sequence: bool) -> bool:
    """Fix round 1e (review R1D-L1) & round 1f (review R1E-M1): scan a nested-call position at call_depth,
    resetting per-call argument depth while strictly advancing call_depth so MAX_CALL_DEPTH=16 holds identically
    across mapping, decoded and SDK Call nesting. Only exact built-in list/tuple/set/frozenset collections are
    iterated (via unbound __iter__); any subclass or custom Sequence/Set is refused."""
    if call_depth > MAX_CALL_DEPTH:
        return True
    if allow_sequence and not _is_pinned_sdk_call(item):
        if _is_exact_collection(item):
            return any(_mentions_burn(element, 0, call_depth=call_depth) for element in _exact_collection_iter(item))
        if isinstance(item, (list, tuple, set, frozenset, AbcSequence, AbcSet)):
            return True
    return _mentions_burn(item, 0, call_depth=call_depth)


def _mentions_burn(value: Any, depth: int = 0, *, call_depth: int = 0) -> bool:
    """True when anything inside value (names, keys, nested calls, call objects, storage keys as bytes or hex)
    names the commit-burn switch, or cannot be read (fail closed). Fix round 1f (review R1E-M1): refuses any
    non-exact Mapping (dict subclass / custom Mapping) and any non-exact list/tuple/set/frozenset or custom
    Sequence/Set; reads exact dicts via dict.items / dict.__contains__ / dict.__getitem__ and exact collections
    via unbound __iter__."""
    if depth > MAX_CALL_DEPTH or call_depth > MAX_CALL_DEPTH:
        return True  # a nesting this deep is not read: treated as forbidden (fail closed)
    if value is None or isinstance(value, (bool, int, float)):
        return False
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        if type(value) is bytes:
            return _bytes_mention_burn(value)
        if type(value) is bytearray:
            return _bytes_mention_burn(bytes(memoryview(value)))
        return True  # bytes/bytearray subclass refused (fail closed)
    if isinstance(value, str):
        return _text_mentions_burn(value)
    if _is_pinned_sdk_call(value):
        module, function, params = tuple.__iter__(value)
        return (
            _mentions_burn(module, depth + 1, call_depth=call_depth)
            or _mentions_burn(function, depth + 1, call_depth=call_depth)
            or _mentions_burn(params, depth + 1, call_depth=call_depth)
        )
    if isinstance(value, Mapping):
        if not _is_exact_dict(value) or not _exact_dict_has_exact_str_keys(value):
            return True  # fix round 1f (R1E-M1) & round 1g (R1F-L1): non-exact Mapping or non-exact-str key refused
        if _entry_nested_unreadable(value, call_depth):
            return True  # fix round 1d (R1C-H1): a decoded {name, value} entry carrying an opaque nested call
        entry_nested_key: Optional[str] = None
        if dict.__contains__(value, "name") and dict.__contains__(value, "value"):
            entry_name = _name_text(dict.__getitem__(value, "name"))
            if entry_name is not None:
                lowered_entry = str.lower(str.strip(entry_name))
                if lowered_entry in NESTED_CALL_KEYS:
                    entry_nested_key = lowered_entry
        for key, item in dict.items(value):
            if not _is_exact_str(key):
                return True  # fix round 1g (review R1F-L1): every dict key must be exact str
            if _is_opaque_nested_call(key, item, call_depth):
                return True
            lowered_key = str.lower(key)
            if lowered_key == "call_index" and not _names_call(value):
                return True  # a call given by its index only cannot be read without the chain's metadata
            if _mentions_burn(key, depth + 1, call_depth=call_depth):
                return True
            if lowered_key in NESTED_CALL_KEYS:
                if _mentions_burn_nested(
                    item, call_depth + 1, allow_sequence=lowered_key in _NESTED_CALL_SEQUENCE_KEYS
                ):
                    return True
            elif entry_nested_key is not None and key == "value":
                if _mentions_burn_nested(
                    item, call_depth + 1, allow_sequence=entry_nested_key in _NESTED_CALL_SEQUENCE_KEYS
                ):
                    return True
            elif _mentions_burn(item, depth + 1, call_depth=call_depth):
                return True
        return False
    if isinstance(value, (list, tuple, set, frozenset, AbcSequence, AbcSet)):
        if not _is_exact_collection(value):
            return True  # fix round 1f (review R1E-M1): list/tuple/set/frozenset subclass or custom Sequence/Set refused
        return any(_mentions_burn(item, depth + 1, call_depth=call_depth) for item in _exact_collection_iter(value))
    return _object_mentions_burn(value, depth, call_depth=call_depth)


def _names_call(mapping: Mapping) -> bool:
    if not _is_exact_dict(mapping) or not _exact_dict_has_exact_str_keys(mapping):
        return False
    return any(
        dict.__contains__(mapping, name)
        and _is_exact_str(dict.__getitem__(mapping, name))
        and dict.__getitem__(mapping, name)
        for name in CALL_NAME_FIELDS
    )


def _object_mentions_burn(value: Any, depth: int, *, call_depth: int = 0) -> bool:
    """An SDK call object (or any other object): its call names and arguments are read; an object that shows none of
    them cannot be read and is treated as forbidden (fail closed)."""
    found = False
    for name in CALL_NAME_FIELDS + CALL_ARG_FIELDS:
        try:
            item = _read_attr(value, name)
        except Exception:  # noqa: BLE001 - fix round 1d (R1C-H1): defined but unreadable = refused, never skipped
            return True
        if item is _MISSING:
            continue
        if callable(item) and not isinstance(
            item,
            (str, bytes, bytearray, memoryview, Mapping, list, tuple, set, frozenset, AbcSequence, AbcSet),
        ):
            continue
        found = True
        if name in NESTED_CALL_KEYS:
            if _is_opaque_nested_call(name, item, call_depth):
                return True
            if _mentions_burn_nested(item, call_depth + 1, allow_sequence=name in _NESTED_CALL_SEQUENCE_KEYS):
                return True
            continue
        if _mentions_burn(item, depth + 1, call_depth=call_depth):
            return True
    if not found:
        return True
    return False


def call_object_problems(call: Any) -> list[str]:
    """Fix round 1b (review H5): [] for a call object that is readable and is not the commitment-burn switch.
    Fix round 1c: the top-level guard first requires a READABLE call (_call_unreadable): opaque bytes or hex, a call
    without a readable module, function and argument mapping, or any call attribute that cannot be read is refused."""
    if _call_unreadable(call):
        return [f"the call cannot be read (no readable module, function and arguments): {FORBIDDEN_BURN_TEXT}"]
    try:
        burn = _mentions_burn(call)
    except Exception:  # noqa: BLE001 - what cannot be read is refused
        burn = True
    if burn:
        # the names are not read again here (no second unguarded attribute access, no str() of the object)
        return [f"the call names or carries the commitment-burn switch: {FORBIDDEN_BURN_TEXT}"]
    return []


def forbidden_call_problems(module: Any, function: Any, args: Any = None) -> list[str]:
    """[] for a call that is not the commitment-burn switch; else the reason. Unconditional: no subnet, mechanism,
    channel, network or flag value makes the switch acceptable (a call that turns it off is refused too: this code
    never touches the switch). Fix round 1g (review R1F-L1): module and function call names must be exact str."""
    try:
        burn = (
            not _is_exact_str(module)
            or not _is_exact_str(function)
            or _mentions_burn(module)
            or _mentions_burn(function)
            or _mentions_burn(args)
        )
    except Exception:  # noqa: BLE001 - fix round 1c: what cannot be read is refused, never raised raw
        burn = True
    if burn:
        names = f"{module}.{function}" if _is_exact_str(module) and _is_exact_str(function) else "a call"
        return [f"{names}: {FORBIDDEN_BURN_TEXT}"]
    return []


def refuse_forbidden_call(module: Any, function: Any, args: Any = None) -> None:
    """Raise ForbiddenOwnerCall for the commitment-burn switch (see forbidden_call_problems)."""
    problems = forbidden_call_problems(module, function, args)
    if problems:
        raise ForbiddenOwnerCall(problems)


def reference_args(netuid: int) -> dict[str, dict[str, Any]]:
    """The known arguments of the two reference calls the backend asks the chain's metadata to encode."""
    return {
        PLAIN_FUNCTION: {"netuid": int(netuid), "mecid": 0, "dests": [1, 2], "weights": [3, 4], "version_key": 5},
        COMMIT_FUNCTION: {"netuid": int(netuid), "mecid": 0, "commit": b"\x01\x02\x03", "reveal_round": 6,
                          "commit_reveal_version": 4},
    }


def call_bytes(raw: Any) -> bytes:
    """The encoded call: bytes, hex text (with or without 0x), or an object carrying either in
    .data or .value, or one that converts with bytes(). PlannedCallUnreadable otherwise."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return bytes(raw)
    if raw is None or isinstance(raw, (bool, int, float)):
        raise PlannedCallUnreadable("the planned call is missing or is a number")
    if isinstance(raw, str):
        match = _HEX.match(raw.strip())
        if not match:
            raise PlannedCallUnreadable("the planned call is text that is not hex")
        return bytes.fromhex(match.group(1))
    for name in ("data", "value"):
        inner = getattr(raw, name, None)
        if isinstance(inner, (bytes, bytearray, memoryview, str)):
            return call_bytes(inner)
    if callable(getattr(type(raw), "__bytes__", None)):
        try:
            return bytes(raw)
        except Exception:  # noqa: BLE001 - an object that cannot give its bytes is unreadable
            raise PlannedCallUnreadable("the planned call could not be turned into bytes") from None
    for name in ("hex", "to_hex"):
        method = getattr(raw, name, None)
        if callable(method):
            try:
                text = method()
            except Exception:  # noqa: BLE001 - a method that fails gives nothing readable
                text = None
            if isinstance(text, str):
                return call_bytes(text)
    if type(raw).__str__ is not object.__str__:
        text = str(raw).strip()
        if text.startswith(("0x", "0X")) and _HEX.match(text):
            return call_bytes(text)
    raise PlannedCallUnreadable(f"the planned call has a shape that is not read here ({type(raw).__name__})")


# -- reading encoded arguments ------------------------------------------------------------------


def _need(data: bytes, position: int, size: int) -> None:
    if size < 0 or position + size > len(data):
        raise PlannedCallUnreadable("the planned call is cut short")


def _uint(data: bytes, position: int, size: int) -> tuple[int, int]:
    _need(data, position, size)
    return int.from_bytes(data[position:position + size], "little"), position + size


def _compact(data: bytes, position: int) -> tuple[int, int]:
    _need(data, position, 1)
    first = data[position]
    mode = first & 3
    if mode == 0:
        return first >> 2, position + 1
    if mode == 1:
        value, position = _uint(data, position, 2)
        return value >> 2, position
    if mode == 2:
        value, position = _uint(data, position, 4)
        return value >> 2, position
    size = (first >> 2) + 4
    value, position = _uint(data, position + 1, size)
    return value, position


def _parse_args(data: bytes, position: int, layout: tuple[tuple[str, str], ...]) -> tuple[dict[str, Any], int]:
    values: dict[str, Any] = {}
    for name, kind in layout:
        if kind == "u8":
            values[name], position = _uint(data, position, 1)
        elif kind == "u16":
            values[name], position = _uint(data, position, 2)
        elif kind == "u64":
            values[name], position = _uint(data, position, 8)
        elif kind == "bytes":
            count, position = _compact(data, position)
            _need(data, position, count)
            values[name] = bytes(data[position:position + count])
            position += count
        elif kind == "vec_u16":
            count, position = _compact(data, position)
            _need(data, position, 2 * count)
            values[name] = [int.from_bytes(data[position + 2 * i:position + 2 * i + 2], "little") for i in range(count)]
            position += 2 * count
        else:  # pragma: no cover - a layout of this module names an unknown kind
            raise PlannedCallUnreadable(f"unknown argument kind {kind}")
    return values, position


# -- the call table: numbers read from the chain's own encoding ---------------------------------


@dataclass(frozen=True)
class CallTable:
    """The numbers of the calls this module reads, as the chain's metadata encoded them."""

    subtensor_pallet: int
    calls: tuple[tuple[int, str], ...]  # (call number, function) of the two weights calls
    proxy_pallet: int
    proxy_call: int
    address_kind: int
    weights_proxy_type: int
    #: Fix pass 2 (review H1): the runtime spec version the table was made at (None: not bound to one).
    spec_version: Optional[int] = None

    def function(self, number: int) -> Optional[str]:
        return dict(self.calls).get(number)

    def to_dict(self) -> dict[str, Any]:
        return {
            "subtensor_pallet": self.subtensor_pallet,
            "calls": {function: number for number, function in self.calls},
            "proxy": [self.proxy_pallet, self.proxy_call],
            "address_kind": self.address_kind,
            "weights_proxy_type": self.weights_proxy_type,
            "spec_version": self.spec_version,
        }

    @classmethod
    def from_references(cls, *, commit: Any, plain: Any, proxy: Any, real_public_key: bytes, netuid: int,
                        spec_version: Optional[int] = None) -> "CallTable":
        """The table from three calls the chain's metadata encoded with reference_args(netuid):
        commit_timelocked_mechanism_weights, set_mechanism_weights, and Proxy.proxy(real, Weights,
        that commit call). PlannedCallUnreadable when any of them is not read back exactly.
        spec_version: the runtime the references were encoded at (fix pass 2; the backend binds it)."""
        want = reference_args(netuid)
        encoded = {COMMIT_FUNCTION: call_bytes(commit), PLAIN_FUNCTION: call_bytes(plain)}
        pallets: set[int] = set()
        numbers: dict[int, str] = {}
        for function, data in encoded.items():
            try:
                values, end = _parse_args(data, 2, LAYOUTS[function])
            except PlannedCallUnreadable:
                values, end = None, -1
            if len(data) < 2 or end != len(data) or values != want[function]:
                raise PlannedCallUnreadable(
                    f"the chain's metadata encodes {function} with arguments this reader does not know: "
                    "no encoded call is read until this module is updated")
            pallets.add(data[0])
            numbers[data[1]] = function
        if len(pallets) != 1 or len(numbers) != 2:
            raise PlannedCallUnreadable("the chain's metadata puts the two weights calls where this reader does not expect them")
        wrapped = call_bytes(proxy)
        real = bytes(real_public_key)
        commit_data = encoded[COMMIT_FUNCTION]
        if (len(real) != 32 or len(wrapped) != 2 + 1 + 32 + 2 + len(commit_data) or wrapped[3:35] != real
                or wrapped[35] != 1 or wrapped[37:] != commit_data or wrapped[0] in pallets):
            raise PlannedCallUnreadable(
                "the chain's metadata encodes Proxy.proxy in a form this reader does not know: no encoded call is read")
        return cls(
            subtensor_pallet=pallets.pop(),
            calls=tuple(sorted(numbers.items())),
            proxy_pallet=wrapped[0],
            proxy_call=wrapped[1],
            address_kind=wrapped[2],
            weights_proxy_type=wrapped[36],
            spec_version=None if spec_version is None else int(spec_version),
        )


# -- reading a call --------------------------------------------------------------------------------


def _public_args(values: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments of a read weights call as they go into a report: the commit ciphertext by its size only."""
    out = dict(values)
    if "commit" in out:
        out["commit_size"] = len(out.pop("commit"))
    return out


def _inner_call(data: bytes, position: int, table: CallTable, *, prefix: bool = False) -> tuple[dict[str, Any], Optional[int]]:
    """(the call, where it ends). The end is None for a call whose arguments are not read here (named only).
    prefix: the call is the start of a longer byte string (a signing payload), so bytes may follow it."""
    _need(data, position, 2)
    pallet, number = data[position], data[position + 1]
    if pallet == table.subtensor_pallet:
        function = table.function(number)
        if function is None:
            return {"module": "SubtensorModule", "function": f"call {number}"}, None
        values, end = _parse_args(data, position + 2, LAYOUTS[function])
        if not prefix and end != len(data):
            raise PlannedCallUnreadable("the planned call carries bytes after its last argument")
        return {"module": "SubtensorModule", "function": function, "args": _public_args(values)}, end
    if pallet == table.proxy_pallet and number == table.proxy_call:
        return {"module": "Proxy", "function": "proxy"}, None  # a proxy call inside a proxy call: named, then refused
    return {"module": f"pallet {pallet}", "function": f"call {number}"}, None


def _from_bytes(data: bytes, table: CallTable, *, prefix: bool = False) -> tuple[dict[str, Any], Optional[int]]:
    _need(data, 0, 2)
    if data[0] == table.proxy_pallet and data[1] == table.proxy_call:
        position = 2
        _need(data, position, 1 + 32 + 1)
        if data[position] != table.address_kind:
            raise PlannedCallUnreadable("the planned proxy call names its account in a form other than a plain account id")
        real = data[position + 1:position + 33]
        position += 33
        flag = data[position]
        position += 1
        if flag == 0:
            proxy_type: Optional[str] = None
        elif flag == 1:
            _need(data, position, 1)
            index = data[position]
            position += 1
            proxy_type = WEIGHTS_PROXY_TYPE_NAME if index == table.weights_proxy_type else f"index {index}"
        else:
            raise PlannedCallUnreadable("the planned proxy call has a proxy type that is not an option")
        inner, end = _inner_call(data, position, table, prefix=prefix)
        inner["proxy"] = {"real": "0x" + real.hex(), "proxy_type": proxy_type}
        return inner, end
    described, end = _inner_call(data, 0, table, prefix=prefix)
    described["proxy"] = None
    return described, end


def _args(raw: Any) -> Optional[dict[str, Any]]:
    """Call arguments as a name -> value map (a decoder gives a map or a list of {name, value}); None
    when they are given in no form read here. Fix pass 2 (review N1): an item without a value, or a
    name given twice, is not read (before, a missing value became None and a second name hid the first).
    Fix round 1g (review R1F-L1): dict keys and decoded entry names must be exact str."""
    if isinstance(raw, Mapping):
        if not all(_is_exact_str(key) for key in raw):
            return None
        return dict(raw)
    if isinstance(raw, (list, tuple)):
        out: dict[str, Any] = {}
        for item in raw:
            if (
                not isinstance(item, Mapping)
                or not all(_is_exact_str(key) for key in item)
                or "name" not in item
                or "value" not in item
                or not _is_exact_str(item["name"])
            ):
                return None
            name = item["name"]
            if name in out:
                return None
            out[name] = item["value"]
        return out
    return None


def _decoded_value(kind: str, value: Any) -> Any:
    """Fix pass 2 (review N1): one decoded argument, checked against the kind its layout names.
    PlannedCallUnreadable when it is not of that kind (a bool is not a number; text is not a number)."""
    if not isinstance(value, (bytes, bytearray, str, int, list, tuple)) and value is not None:
        value = getattr(value, "value", value)
    if kind in _BITS:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << _BITS[kind]:
            raise PlannedCallUnreadable(f"a decoded argument is not a {kind}")
        return value
    if kind == "vec_u16":
        if not isinstance(value, (list, tuple)):
            raise PlannedCallUnreadable("a decoded argument is not a list of u16")
        return [_decoded_value("u16", item) for item in value]
    if kind == "bytes":
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)
        if isinstance(value, str) and value[:2] in ("0x", "0X") and _HEX.match(value):
            return bytes.fromhex(value[2:])
        raise PlannedCallUnreadable("a decoded argument is not bytes")
    raise PlannedCallUnreadable(f"unknown argument kind {kind}")  # pragma: no cover


def _account_text(raw: Any) -> Optional[str]:
    raw = getattr(raw, "value", raw)
    if isinstance(raw, Mapping) and len(raw) == 1:
        return _account_text(next(iter(raw.values())))
    if isinstance(raw, (bytes, bytearray)) and len(raw) == 32:
        return "0x" + bytes(raw).hex()
    if isinstance(raw, str):
        return raw.lower() if _ACCOUNT_HEX.match(raw.lower()) else raw
    return None


def _proxy_type_text(raw: Any) -> Optional[str]:
    raw = getattr(raw, "value", raw)
    if raw is None:
        return None
    if isinstance(raw, Mapping) and len(raw) == 1:
        key = next(iter(raw))
        return key if _is_exact_str(key) else f"index {key}"
    if _is_exact_str(raw):
        return raw
    return f"index {raw}"  # a bare number is not trusted to be a proxy type: named, then refused


def _from_mapping(value: Mapping[str, Any], *, inside_proxy: bool = False) -> dict[str, Any]:
    if not all(_is_exact_str(key) for key in value):
        raise PlannedCallUnreadable("the decoded planned call carries a non-str key")
    module, function = value.get("call_module"), value.get("call_function")
    module = getattr(module, "name", module)
    function = getattr(function, "name", function)
    if not _is_exact_str(module) or not _is_exact_str(function) or not module or not function:
        raise PlannedCallUnreadable("the decoded planned call names no module or function")
    args = _args(value.get("call_args"))
    if module == "Proxy" and function == "proxy":
        if inside_proxy:
            return {"module": "Proxy", "function": "proxy"}  # nested proxy: named, then refused
        if args is None or set(args) != PROXY_ARGS:
            raise PlannedCallUnreadable("the decoded proxy call does not carry exactly real, force_proxy_type and call")
        inner = getattr(args["call"], "value", args["call"])
        if not isinstance(inner, Mapping):
            raise PlannedCallUnreadable("the decoded proxy call carries no readable inner call")
        real = _account_text(args["real"])
        if real is None:
            raise PlannedCallUnreadable("the decoded proxy call names no readable account")
        described = _from_mapping(inner, inside_proxy=True)
        described["proxy"] = {"real": real, "proxy_type": _proxy_type_text(args["force_proxy_type"])}
        return described
    described = {"module": module, "function": function}
    if module == "SubtensorModule" and function in LAYOUTS:
        names = {name for name, _kind in LAYOUTS[function]}
        if args is None or set(args) != names:
            raise PlannedCallUnreadable(f"the decoded {function} call does not carry exactly its arguments")
        # fix pass 2 (review N1): every value must be of its layout's kind, not only present by name
        values = {name: _decoded_value(kind, args[name]) for name, kind in LAYOUTS[function]}
        if function == PLAIN_FUNCTION and len(values["dests"]) != len(values["weights"]):
            raise PlannedCallUnreadable("the decoded set_mechanism_weights call has dests and weights of different lengths")
        described["args"] = _public_args(values)
    if not inside_proxy:
        described["proxy"] = None
    return described


def describe(raw: Any, table: Optional[CallTable] = None, *, no_table_reason: Optional[str] = None,
             decoded: bool = False) -> dict[str, Any]:
    """{"module", "function", "proxy": None | {"real", "proxy_type"}} of a planned call, with "args" for a
    known weights call and, when read from bytes, "spec_version" (of the table) and "encoded_sha256".
    An encoded call is read only with a table made from the chain's metadata (CallTable).
    Fix pass 2 (review N1): the encoded bytes are read first; a call given only in decoded form is read
    only when decoded=True (never for an SDK plan: describe_into). PlannedCallUnreadable when the call is
    missing or cannot be read."""
    if raw is None:
        raise PlannedCallUnreadable("the plan carries no call")
    try:
        data = call_bytes(raw)
    except PlannedCallUnreadable:
        mapping = raw if isinstance(raw, Mapping) else getattr(raw, "value", None)
        if not isinstance(mapping, Mapping):
            raise
        if not decoded:
            raise PlannedCallUnreadable(
                "the planned call is given only in decoded form: an SDK plan's call is read from its encoded bytes "
                "with the chain's call table, never from a decoded form") from None
        return _from_mapping(mapping)
    if not isinstance(table, CallTable):
        raise PlannedCallUnreadable(no_table_reason or "the planned call is encoded and no call table was read from "
                                    "the chain's metadata: it is not read")
    described, _end = _from_bytes(data, table)
    described["spec_version"] = table.spec_version
    described["encoded_sha256"] = hashlib.sha256(data).hexdigest()
    return described


def describe_into(report: dict, plan: Any, table: Optional[CallTable] = None, no_table_reason: Optional[str] = None) -> dict:
    """Put the decoded call of an SDK plan into its report under "call" (None when it cannot be read,
    with the reason under "call_unreadable"), and the table it was read with under "call_table".
    The report's own "call", if any, is replaced. Fix pass 2: only the encoded call is read (decoded=False)."""
    report["call_table"] = table.to_dict() if isinstance(table, CallTable) else None
    try:
        report["call"] = describe(getattr(plan, "call", None), table, no_table_reason=no_table_reason)
        report.pop("call_unreadable", None)
    except PlannedCallUnreadable as exc:
        report["call"] = None
        report["call_unreadable"] = str(exc)
    return report


def _same_real(expected: str, given: Any) -> bool:
    if not isinstance(given, str) or not given:
        return False
    if _ACCOUNT_HEX.match(given.lower()):
        key = account_id(expected)
        return key is not None and key.hex() == given.lower()[2:]
    return same_account(expected, given)


def _frozen(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(item) for item in value)
    return value


def weights_call_problems(call: Any, *, expected_function: str, proxy_for: Optional[str],
                          expected_args: Optional[Mapping[str, Any]] = None) -> list[str]:
    """What is wrong with a planned weights call ([] = nothing). Refused: a call that is missing or
    could not be read; another call than expected_function of SubtensorModule; with proxy_for: a
    call not wrapped in Proxy.proxy, a proxy type other than Weights, a proxy acting for another
    account than proxy_for; without proxy_for: any proxy wrapper. Fix pass 2 (review N1): with
    expected_args, a call whose arguments are not readable, or that carries another value for any of
    them (the subnet, the mechanism, the version key), is refused too."""
    if not isinstance(call, Mapping) or not all(_is_exact_str(key) for key in call):
        return [UNREADABLE]
    module, function = call.get("module"), call.get("function")
    if not _is_exact_str(module) or not _is_exact_str(function) or not module or not function:
        return [UNREADABLE]
    problems: list[str] = []
    # core build round 1 (R1-A6): the commitment-burn switch is named and refused, whatever else is asked
    problems += ["chain plan: " + text for text in forbidden_call_problems(module, function, call.get("args"))]
    if module != "SubtensorModule":
        problems.append(f"chain plan: the planned call is {module}.{function}, expected {expected_function}")
    elif function != expected_function:
        problems.append(f"chain plan: the planned call is {function}, expected {expected_function}")
    proxy = call.get("proxy")
    if proxy_for:
        if not isinstance(proxy, Mapping) or not all(_is_exact_str(key) for key in proxy):
            problems.append("chain plan: the planned call is not sent through the Weights proxy")
        else:
            proxy_type = proxy.get("proxy_type")
            if not _is_exact_str(proxy_type) or proxy_type != WEIGHTS_PROXY_TYPE_NAME:
                problems.append(f"chain plan: the planned proxy type is {proxy_type}, expected Weights")
            if not _same_real(proxy_for, proxy.get("real")):
                problems.append("chain plan: the planned proxy call acts for another account than the validator hotkey")
    elif proxy is not None:
        problems.append("chain plan: the planned call goes through a proxy, and no proxy was asked for")
    if expected_args is not None:
        args = call.get("args")
        if not isinstance(args, Mapping) or not all(_is_exact_str(key) for key in args):
            problems.append("chain plan: the arguments of the planned call could not be read; nothing is sent")
        else:
            for name, want in expected_args.items():
                if name not in args:
                    problems.append(f"chain plan: the planned call carries no {name}")
                elif _frozen(args[name]) != _frozen(want):
                    problems.append(f"chain plan: the planned call's {name} is {args[name]!r}, expected {want!r}")
    return problems


def _shape(call: Mapping[str, Any]) -> tuple:
    proxy = call.get("proxy")
    proxy_shape = None if not isinstance(proxy, Mapping) else (proxy.get("real"), proxy.get("proxy_type"))
    return call.get("module"), call.get("function"), proxy_shape


_PARTS = ("module", "function", "proxy", "arguments", "runtime spec version", "encoded bytes")


def _comparable(call: Mapping[str, Any]) -> tuple:
    """Fix pass 2 (review H2): everything of a call that two plans of the same intent must share: module,
    function, proxy, the arguments except VOLATILE_ARGS, the runtime spec version and, for a call without
    volatile arguments (the plain call), the exact encoded bytes."""
    function = call.get("function")
    args = call.get("args")
    if isinstance(args, Mapping):
        skip = VOLATILE_ARGS.get(str(function), frozenset())
        args = tuple(sorted((str(name), _frozen(value)) for name, value in args.items() if name not in skip))
    encoded = None if function in VOLATILE_ARGS else call.get("encoded_sha256")
    return _shape(call) + (args, call.get("spec_version"), encoded)


def sent_call_problems(checked: Any, planned_now: Any, *, stage: str = "planned at send time") -> list[str]:
    """Fix pass 1 (review H2): what is wrong at send time ([] = nothing). Refused: no checked call was
    handed to the send; the call the SDK plans now cannot be read; it is another call than the one
    checked. Fix pass 2: 'another call' is judged on the whole call (_comparable), not only on its module,
    function and proxy. stage names the call compared (the send-time plan, or the call the SDK asked to sign)."""
    if (
        not isinstance(checked, Mapping)
        or not all(_is_exact_str(key) for key in checked)
        or not _is_exact_str(checked.get("module"))
        or not _is_exact_str(checked.get("function"))
        or not checked.get("module")
        or not checked.get("function")
    ):
        return ["send: no checked planned call was handed to the send; nothing is signed"]
    if (
        not isinstance(planned_now, Mapping)
        or not all(_is_exact_str(key) for key in planned_now)
        or not _is_exact_str(planned_now.get("module"))
        or not _is_exact_str(planned_now.get("function"))
        or not planned_now.get("module")
        or not planned_now.get("function")
    ):
        return [f"send: the call {stage} could not be read; nothing is signed"]
    want, got = _comparable(checked), _comparable(planned_now)
    if want != got:
        differ = ", ".join(name for name, a, b in zip(_PARTS, want, got) if a != b)
        return [f"send: the call {stage} ({_shape(planned_now)}) is not the call that was checked "
                f"({_shape(checked)}): its {differ} differ; nothing is signed"]
    return []


def _hash_bytes32(value: Any) -> Optional[bytes]:
    """A 32-byte hash given as 0x-hex or bare hex text, or bytes; None otherwise."""
    if isinstance(value, (bytes, bytearray)) and len(value) == 32:
        return bytes(value)
    if isinstance(value, str):
        text = value[2:] if value[:2].lower() == "0x" else value
        if re.fullmatch(r"[0-9a-fA-F]{64}", text):
            return bytes.fromhex(text)
    return None


class CheckedSigner:
    """Fix pass 2 (review H2): the send's key as the SDK is handed it. At the signing step it reads the call
    at the start of the payload the SDK asks it to sign (with the call table of the send, so the runtime
    is the checked one) and signs only when that call passes weights_call_problems and is the checked
    call (sent_call_problems). Otherwise it raises PlanChangedAtSend and the key signs nothing; the
    reasons stay in .refused, so a caller sees them even when the SDK wraps the error.

    Only public attributes of the key are passed on (PUBLIC): a path that wants the private key itself
    cannot sign through this object. A payload it cannot read is refused (a payload longer than 256
    bytes is signed as its 32-byte hash, so its call cannot be read). [A] Not run with the real SDK: that
    SDK 11.3.2 accepts this object as its signer and hands sign() the unhashed payload is OWED."""

    PUBLIC = ("ss58_address", "public_key", "crypto_type", "ss58_format")

    def __init__(self, key: Any, *, table: Optional[CallTable], checked: Any, proxy_for: Optional[str],
                 genesis_pin: Optional[str] = None, spec_pin: Any = None, mainnet_allowed: bool = False,
                 mainnet_genesis: Optional[str] = None, compare_tail: bool = True) -> None:
        self._key = key
        self._table = table
        self._checked = checked
        self._proxy_for = proxy_for
        # fix round 1b (reviews M4): what the signed extensions of every payload are compared with
        self._genesis_pin = _hash_bytes32(genesis_pin)
        self._spec_pin = spec_pin if isinstance(spec_pin, int) and not isinstance(spec_pin, bool) else None
        self._mainnet_allowed = mainnet_allowed is True
        self._mainnet_genesis = _hash_bytes32(mainnet_genesis)
        #: the offline route hands the whole payload and its genesis/spec are compared here; the execute() route's
        #: backend compares them on the connected chain right before execute() (chain._legacy_route_pins_hold)
        self._compare_tail = compare_tail is True
        for name in self.PUBLIC:
            if hasattr(key, name):
                setattr(self, name, getattr(key, name))
        self.signed = 0
        self.refused: list[str] = []

    def __repr__(self) -> str:
        return f"CheckedSigner({getattr(self, 'ss58_address', '?')})"

    def payload_problems(self, payload: Any) -> list[str]:
        """What is wrong with the call at the start of a signing payload ([] = nothing)."""
        if not isinstance(self._checked, Mapping) or not self._checked.get("function"):
            return sent_call_problems(self._checked, None)
        if not isinstance(self._table, CallTable):
            return ["send: no call table of the chain's runtime is held at the signing step; nothing is signed"]
        try:
            data = call_bytes(payload)
            described, end = _from_bytes(data, self._table, prefix=True)
        except PlannedCallUnreadable as exc:
            return [f"send: the payload the SDK asked to sign does not start with a call read here ({exc}); a payload "
                    "longer than 256 bytes is signed as its hash and cannot be read; nothing is signed"]
        if end is None:
            return [f"send: the SDK asked to sign {described.get('module')}.{described.get('function')}, not a weights "
                    "call read here; nothing is signed"]
        described["spec_version"] = self._table.spec_version
        described["encoded_sha256"] = hashlib.sha256(data[:end]).hexdigest()
        problems = ["send: " + text[len("chain plan: "):] if text.startswith("chain plan: ") else text
                    for text in weights_call_problems(described, expected_function=str(self._checked["function"]),
                                                      proxy_for=self._proxy_for)]
        problems += sent_call_problems(self._checked, described, stage="the SDK asked to sign")
        problems += self._extension_problems(data[end:])
        return problems

    def _extension_problems(self, tail: bytes) -> list[str]:
        """Fix round 1b (reviews M4), on every signing route: the signed data after the call never carries
        mainnet's genesis unless this is a pinned finney send; when the backend knows the genesis to sign for, the
        signed data carries it and the checked runtime spec version."""
        problems: list[str] = []
        if self._mainnet_genesis is not None and self._mainnet_genesis in tail and not self._mainnet_allowed:
            problems.append("send: the payload is for mainnet and this send is not a pinned finney send; nothing is "
                            "signed")
        if self._genesis_pin is not None and self._compare_tail:
            if self._genesis_pin not in tail:
                problems.append("send: the payload does not carry the permitted genesis hash; nothing is signed")
            if self._spec_pin is not None and not 0 <= self._spec_pin < 1 << 32:
                problems.append("send: the checked runtime spec is not a u32; nothing is signed")
            elif self._spec_pin is not None and self._spec_pin.to_bytes(4, "little") not in tail:
                problems.append(f"send: the payload is not for runtime spec {self._spec_pin}; nothing is signed")
        return problems

    def sign(self, payload: Any) -> Any:
        """The SDK's signing step: payload as the SDK hands it. A payload that does not start with the checked call
        (a 32-byte hash of a longer payload included) is refused; fix pass 3: large payloads go through
        sign_unhashed (the offline-signing route), never through a hash check here."""
        problems = self.payload_problems(payload)
        if problems:
            self.refused = list(problems)
            raise PlanChangedAtSend(problems)
        self.signed += 1
        return self._key.sign(payload)

    def sign_unhashed(self, payload: Any) -> Any:
        """Fix pass 3 (the offline-signing route): payload is the WHOLE signing payload (the call first, then the
        extensions), BEFORE the >256-byte rule is applied. The call at its start is read and checked exactly as in
        sign(); only then are the bytes the key signs made from it (signing_bytes). A 32-byte hash handed in here
        does not start with a call and is refused: no hash is accepted in place of the payload it stands for."""
        problems = self.payload_problems(payload)
        if problems:
            self.refused = list(problems)
            raise PlanChangedAtSend(problems)
        self.signed += 1
        return self._key.sign(signing_bytes(call_bytes(payload)))
