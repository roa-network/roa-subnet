"""Until the validation mechanism starts, the whole miner row is burned.

owner decision 2026-11-13 item 14 (2026-11-13): burn 100% of the miner emission until the validation
mechanism starts. What the chain allows, read in its own documents on 2026-11-13:

    the emission vector cannot do it   the miner slot may not go below 0.33, and burn
                                       plus recycle may not go above 0.33
                                       (docs: concepts/emission-weights)
    the weight row can                 under Null the single permit holder's row is the
                                       miner row; a row that names only the burn UID sends
                                       100% of the miner row there (owner-coldkey UID: the
                                       chain burns it, Option B; Reserve UID: its stake is
                                       burned weekly, Option A; economy/burn.py)
    an EMPTY row must never happen     "an empty or all-zero valid row distributes miner
                                       rewards equally across every registered UID"
                                       (docs: guides/null-consensus). With registration by
                                       proof of work (free of TAO) an empty row would pay
                                       every newcomer for registering.

Two modes, decided per day:

    burn-all   the network configuration has no validation start, or the day is before
               its start day. The row is {burn UID: 65535} and nothing else.
    earned     on and after the start day of a valid, signed start record.

The start record (roa.validation-start/1) is signed by TWO different keys - the record
signer and the validator Operator - never by one key alone. It names the netuid, the
start day, the parameter file in force, the burn UID and the evidence of every launch
gate. Its hash goes into the network configuration (validation_start.record_sha256) and
into every evidence file from that day on.

Registration route never matters here: a UID registered by proof of work and a UID
registered by burning TAO are the same to every rule in this package (the scoring
inputs do not even carry the route).

Launch-day order (PLAN-V31 12.5, fixed by the v3.1 fix pass, audits C4, X1, X2, K6): the
burn route is the owner UID itself (no extra registration). Read the permit holder first;
set the burn row and read it back from the chain BEFORE the start call; only after the
row reads back - and after the testnet chain tests G1.19 and G1.22 passed - may the
proof-of-work door (network_pow_registration_allowed) be opened. roa/economy/launch.py
holds those two gates (start-call and pow-open) and the CLI refuses to print either
owner command until its gate passes.

The gate names below are gate G-V of the plan (PLAN-V31 2.2 and 13.2), item by item, plus
the owner's own written GO (audit K3); the plan's gate list stays the authority and this
list must equal it.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Mapping, Sequence

from roa.common.canonical import hash_canonical, is_sha256_hex
from roa.common.errors import RoaError
from roa.common.keys import is_valid_ss58
from roa.economy import signed as S

START_SCHEMA = "roa.validation-start/1"
START_BUNDLE_SCHEMA = "roa.validation-start-bundle/1"
MODE_BURN_ALL = "pre-validation-burn-all"
MODE_EARNED = "earned"
BURN_ALL_NOTE = (
    "pre-validation: 100% of the miner row is burned through the burn UID until the "
    "validation mechanism starts (owner decision 2026-11-13 item 14); the scores are informative only"
)
REQUIRED_GATES = (
    "tests-green",
    "audits-pass",
    "testnet-run",
    "burn-row-read-back",
    "judges-funded",
    "operator-terms-signed",
    # v3.1 fix pass (audit K3): gate G-V of PLAN-V31 2.2 / 13.2, item by item
    "l1-stack-ready",  # scorer, router with caps, Entrant lane, ledger close, evidence hash, outside recompute, appeals stage 1
    "wave-l1-documents-final",
    "chain-tests-g1-15-17-20",
    "chain-tests-g2-11-15",
    "chain-tests-g1-19-g1-22",  # hard gate (audit X1)
    "judge-families-3-live-incl-local",
    "verifier-bench-5-or-standby-rule",
    "owner-go",  # the hash of the owner's own written GO for V-START
)
ROLE_SIGNER = "record-signer"
ROLE_OPERATOR = "operator"


class ValidationStartError(RoaError):
    """A validation-start record is malformed, unsigned, or the row breaks burn-all mode."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationStartError(message)


def _day(value: Any, what: str) -> str:
    _need(isinstance(value, str), f"{what} must be a day written YYYY-MM-DD")
    try:
        parsed = _dt.date.fromisoformat(value)
    except ValueError:
        raise ValidationStartError(f"{what} must be a day written YYYY-MM-DD") from None
    _need(parsed.isoformat() == value, f"{what} must be a day written YYYY-MM-DD")
    return value


def parse_config_entry(raw: Any) -> dict[str, str] | None:
    """The network configuration's validation_start: null, or {day, record_sha256}."""
    if raw is None:
        return None
    _need(isinstance(raw, Mapping), "validation_start must be null or an object")
    _need(set(raw) == {"day", "record_sha256"}, "validation_start must hold exactly: day, record_sha256")
    _need(is_sha256_hex(raw["record_sha256"]), "validation_start.record_sha256 must be 64 lower-case hex characters")
    return {"day": _day(raw["day"], "validation_start.day"), "record_sha256": raw["record_sha256"]}


def mode_for_day(validation_start: Mapping[str, str] | None, day: str) -> tuple[bool, str | None]:
    """(burn_all, start_record_sha256) for one epoch day. Burn-all is the default."""
    _day(day, "the epoch day")
    entry = parse_config_entry(validation_start)
    if entry is None or day < entry["day"]:
        return True, None
    return False, entry["record_sha256"]


def build_start_record(
    *,
    netuid: int,
    network: str,
    start_day: str,
    params_sha256: str,
    burn_uid: int,
    gates: Mapping[str, str],
    made_utc: str,
) -> dict[str, Any]:
    """The record that ends burn-all mode (not yet signed)."""
    _need(isinstance(netuid, int) and not isinstance(netuid, bool) and 0 < netuid <= 65535, "netuid must be 1..65535")
    _need(network in ("local", "test", "finney"), "network must be local, test or finney")
    _day(start_day, "start_day")
    _need(is_sha256_hex(params_sha256), "params_sha256 must be a hash")
    _need(isinstance(burn_uid, int) and not isinstance(burn_uid, bool) and 0 <= burn_uid <= 65535, "burn_uid must be 0..65535")
    missing = [name for name in REQUIRED_GATES if name not in gates]
    _need(not missing, "the start record lacks gate evidence for: " + ", ".join(missing))
    unknown = sorted(set(gates) - set(REQUIRED_GATES))
    _need(not unknown, "unknown gate names: " + ", ".join(unknown))
    for name, proof in gates.items():
        _need(is_sha256_hex(proof), f"the evidence of gate {name} must be a hash")
    return {
        "schema": START_SCHEMA,
        "netuid": netuid,
        "network": network,
        "start_day": start_day,
        "params_sha256": params_sha256,
        "burn_uid": burn_uid,
        "gates": dict(sorted(gates.items())),
        "made_utc": made_utc,
        "rule": "before start_day the whole miner row is burned; from start_day weights follow earned work",
    }


def start_record_sha256(record: Mapping[str, Any]) -> str:
    return hash_canonical(dict(record))


def sign_start(record: Mapping[str, Any], signer: Any) -> dict[str, Any]:
    _need(record.get("schema") == START_SCHEMA, f"not a {START_SCHEMA} document")
    return S.seal(record, S.DOMAIN_VALIDATION_START, signer).to_dict()


def start_bundle(record: Mapping[str, Any], signatures: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "schema": START_BUNDLE_SCHEMA,
        "record_sha256": start_record_sha256(record),
        "signatures": [dict(item) for item in signatures],
    }


def verify_start(
    published: Mapping[str, Any],
    signer_address: str,
    operator_address: str,
    signer_key_type: str = "sr25519",
    operator_key_type: str = "sr25519",
) -> dict[str, Any]:
    """Check a published start bundle offline: both signatures over the same record.

    The two addresses come from the reader's own notes, never from the file.
    """
    _need(isinstance(published, Mapping) and published.get("schema") == START_BUNDLE_SCHEMA, f"not a {START_BUNDLE_SCHEMA} file")
    _need(is_valid_ss58(signer_address) and is_valid_ss58(operator_address), "an address is not valid")
    _need(signer_address != operator_address, "the record signer and the Operator must be different keys")
    wanted = {signer_address: (ROLE_SIGNER, signer_key_type), operator_address: (ROLE_OPERATOR, operator_key_type)}
    signatures = published.get("signatures")
    _need(isinstance(signatures, list) and bool(signatures), "the file carries no signature")
    found: dict[str, dict[str, Any]] = {}
    for item in signatures:
        try:
            signed = S.parse(item)
        except S.SignedError as exc:
            raise ValidationStartError(f"a signature is malformed: {exc}") from None
        _need(signed.domain == S.DOMAIN_VALIDATION_START, "a signature is for another kind of record")
        _need(signed.payload_sha256 == published.get("record_sha256"), "a signature is over another record")
        if signed.signer in wanted:
            role, key_type = wanted[signed.signer]
            _need(S.verify(signed, key_type), f"the {role}'s signature does not hold")
            found[role] = signed.record()
    _need(ROLE_SIGNER in found, "the record signer's signature is missing")
    _need(ROLE_OPERATOR in found, "the Operator's signature is missing")
    record = found[ROLE_SIGNER]
    _need(record == found[ROLE_OPERATOR], "the two signatures are over different texts")
    _need(record.get("schema") == START_SCHEMA, f"the signed text is not a {START_SCHEMA} document")
    _need(start_record_sha256(record) == published["record_sha256"], "the record hash does not match")
    return record


def check_config_matches(record: Mapping[str, Any], config_entry: Mapping[str, str], netuid: int, burn_uid: int | None) -> None:
    """The configuration's validation_start must name exactly this verified record."""
    entry = parse_config_entry(config_entry)
    _need(entry is not None, "the configuration has no validation_start")
    assert entry is not None
    _need(entry["record_sha256"] == start_record_sha256(record), "the configuration names another start record")
    _need(entry["day"] == record["start_day"], "the configuration's start day is not the record's")
    _need(record["netuid"] == netuid, "the start record is for another netuid")
    _need(record["burn_uid"] == burn_uid, "the start record names another burn UID")


def check_burn_row(vector: Any, burn_uid: int | None) -> list[str]:
    """In burn-all mode the row must be exactly one entry: the burn UID. [] = holds."""
    if burn_uid is None:
        return ["burn-all mode needs the burn UID (burn_uid in the network configuration)"]
    if vector is None:
        return ["an empty row pays every registered UID the same: refused in burn-all mode"]
    uids = list(getattr(vector, "uids", ()))
    units = list(getattr(vector, "units", ()))
    if uids != [burn_uid]:
        return [f"in burn-all mode the row must name only the burn UID {burn_uid}; it names {uids[:8]}"]
    if len(units) != 1 or units[0] <= 0:
        return ["the burn UID's weight must be positive"]
    return []
