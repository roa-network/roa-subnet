"""The public random round that seeds every judge draw.

The Republic uses the drand "quicknet" beacon: one round every 3 seconds, and nobody
can know a round's signature before it is published. The Bittensor chain reads the
same beacon (pallet Drand), and the Bittensor SDK uses it for timelocks.

How a draw is seeded

1. At the daily snapshot the validator writes down a round NUMBER that lies in the
   future (round_for_snapshot). The work items are fixed at that moment.
2. When the round is published, its signature becomes the seed (seed_from_pulse).
3. Anyone can fetch the same round later and repeat every draw of that day.

Sources checked on 2026-11-12:
- drand HTTP API, https://docs.drand.love/developer/http-api/ and
  https://docs.drand.love/developer/API-v1/drand-http-api : route
  /{chain-hash}/public/{round}, reply fields "round" and "signature"; the quicknet
  chain hash; the list of public relays.
- bittensor 11.3.2, bittensor/timelock.py: QUICKNET_GENESIS, QUICKNET_PERIOD, round_at().

Honest limit: HttpRoundSource does not check the BLS signature of a round. It asks
several independent relays and refuses to answer unless they agree. A stronger check is
to read the round from the chain (ChainRoundSource), where the Drand pallet has
verified it, or to use drand's own client library.

v15 (judges audit V14 review M5 / review M4 / review M4 / review L3): a pulse that somebody TYPED (the reviewed
phases file of the testnet 615 run names a round and a signature for each item) is not a drand round until its
signature is checked. require_authentic() is that gate: the pulse counts only when a PulseVerifier says the
signature is the drand quicknet signature of that round. This tree carries no BLS12-381 code and the quicknet
group public key is not pinned here yet (QUICKNET_PUBLIC_KEY_HEX is None until the operator has checked it against
the drand documentation), so default_pulse_verifier() returns None and such a pulse is REFUSED. Fail closed.

v15r2 (judges audit V15 M1, all five seats): the check itself is wired, and it stays fail closed.
- The quicknet group public key is PINNED (QUICKNET_PUBLIC_KEY_HEX), with the scheme it belongs to. Sources
  read on 2026-11-24 (08:34-08:51 UTC):
  https://api.drand.sh/52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971/info and
  https://api2.drand.sh/52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971/info (the same
  public_key, schemeID "bls-unchained-g1-rfc9380", period 3, genesis_time 1692803367, beaconID "quicknet";
  the same value as the copy fetched on 2026-11-05);
  https://raw.githubusercontent.com/drand/drand/master/crypto/schemes.go (scheme "bls-unchained-g1-rfc9380":
  key on G2 = 96 bytes, signature on G1 = 48 bytes, hash-to-curve tag
  "BLS_SIG_BLS12381G1_XMD:SHA-256_SSWU_RO_NUL_", signed message = SHA-256 of the round number as 8 bytes, big
  endian); https://docs.drand.love/docs/cryptography/ (the check: e(H(m), X) == e(signature, g2)).
- The curve arithmetic is NOT written here. It comes from one library, named in one place (_py_ecc_backend):
  py_ecc of the Ethereum Foundation (MIT licence, pure Python, PyPI "py-ecc", version 8.0.0 read at its tag
  v8.0.0: bls/hash_to_curve.py hash_to_G1, bls/point_compression.py, bls/g2_primitives.py subgroup_check,
  optimized_bls12_381 pairing + final_exponentiate). Its own README says it is experimental and not audited:
  that is why the verifier below is only built after it has passed a self-test on REAL published rounds.
  The library is NOT a dependency of this tree and is not installed by it: pyproject.toml names it nowhere (no
  optional group, no pin; corrected in the code round of 2026-11-30, fix pass 1). Installing py-ecc 8.0.0 on the
  judging host is a step of its own, with the owner's approval (docs/DEPLOY.md section 5, item 2).
- default_pulse_verifier() builds a verifier only when ALL of this holds: the key is pinned, the library can
  be imported with every name the check uses, and the self-test passes (quicknet_self_test: two real rounds
  are accepted, and each of them is refused for the other round's number, for another chain, with one bit
  changed, and under another key). A library that is missing, that changed, or that says yes to everything
  builds NO verifier, and require_authentic() refuses as before. Fail closed.
"""

from __future__ import annotations

import functools
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence

import httpx
from bittensor import timelock

#: drand quicknet (3 second rounds, unchained). Source: drand docs and the SDK timelock module.
QUICKNET_CHAIN_HASH = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
QUICKNET_GENESIS: int = timelock.QUICKNET_GENESIS
QUICKNET_PERIOD: int = timelock.QUICKNET_PERIOD

#: Public relays listed in the drand documentation (read 2026-11-12).
DOCUMENTED_RELAYS = (
    "https://api.drand.sh",
    "https://api2.drand.sh",
    "https://api3.drand.sh",
    "https://drand.cloudflare.com",
)
RELAYS_ENV = "ROA_DRAND_RELAYS"

SEED_DOMAIN = b"ROA-DRAND-SEED-v1"
_HEX = re.compile(r"^(?:[0-9a-fA-F]{2})+$")


class DrandError(RuntimeError):
    """The round could not be obtained in a way we are willing to trust."""


@dataclass(frozen=True)
class DrandPulse:
    round: int
    signature: bytes

    def __post_init__(self) -> None:
        if isinstance(self.round, bool) or not isinstance(self.round, int) or self.round < 1:
            raise DrandError("a drand round is a whole number from 1")
        if not isinstance(self.signature, (bytes, bytearray)) or not (32 <= len(self.signature) <= 192):
            raise DrandError("a drand signature is 32 to 192 bytes")

    def to_dict(self) -> dict[str, Any]:
        return {"round": self.round, "signature": self.signature.hex(), "chain_hash": QUICKNET_CHAIN_HASH}


def round_for_snapshot(snapshot_time: datetime | int | float, delay_seconds: int = 60) -> int:
    """The round to write into the snapshot: the first one published at or after
    snapshot time + delay. The delay keeps the seed unknown while items can still change."""
    if delay_seconds < QUICKNET_PERIOD:
        raise ValueError("the delay must be at least one round")
    if isinstance(snapshot_time, datetime):
        if snapshot_time.tzinfo is None:
            raise ValueError("give the snapshot time with a time zone (UTC)")
        stamp = snapshot_time.timestamp()
    else:
        stamp = float(snapshot_time)
    return timelock.round_at(stamp + delay_seconds)


def round_time(round_number: int) -> datetime:
    """The UTC moment a round is published."""
    return timelock.reveal_time(round_number).astimezone(timezone.utc)


def seed_from_pulse(pulse: DrandPulse) -> bytes:
    """32 bytes that seed the day's draws. A function of the round and its signature only."""
    return hashlib.sha256(SEED_DOMAIN + pulse.round.to_bytes(8, "big") + bytes(pulse.signature)).digest()


#: v15: the drand quicknet group public key (BLS12-381 G2, hex). While it is None nothing in this tree can
#: check a round's signature, and default_pulse_verifier() builds no verifier.
#: v15r2 (audit V15 M1): PINNED. 96 bytes, compressed G2, as the two official relays gave it on 2026-11-24
#: (/info of the quicknet chain hash; URLs and the other sources in the module docstring).
QUICKNET_PUBLIC_KEY_HEX: str | None = (
    "83cf0f2896adee7eb8b5f01fcad3912212c437e0073e911fb90022d3e760183c8c4b450b6a0a6c3ac6a5776a2d1064510d1fec758c921cc22b0e17e6"
    "3aaf4bcb5ed66304de9cf809bd274ca73bab4af5a6e9c76a4bc09e76eae8991ef5ece45a")
#: v15r2: the scheme of the quicknet chain (its /info "schemeID") and what that scheme fixes (drand
#: crypto/schemes.go): the hash-to-curve tag of a signature on G1, and the sizes of key and signature.
QUICKNET_SCHEME_ID = "bls-unchained-g1-rfc9380"
QUICKNET_SIGNATURE_DST = b"BLS_SIG_BLS12381G1_XMD:SHA-256_SSWU_RO_NUL_"
QUICKNET_PUBLIC_KEY_BYTES = 96
QUICKNET_SIGNATURE_BYTES = 48
#: v15r2: REAL quicknet rounds for the self-test: (round, signature hex, randomness hex). Each was read from
#: two relays on 2026-11-24 (api.drand.sh and api2.drand.sh, /public/<round>; both gave the same reply).
#: "randomness" is the SHA-256 of the signature (checked by the self-test: a mistyped vector builds no verifier).
QUICKNET_KNOWN_PULSES: tuple[tuple[int, str, str], ...] = (
    (1000, "b44679b9a59af2ec876b1a6b1ad52ea9b1615fc3982b19576350f93447cb1125e342b73a8dd2bacbe47e4b6b63ed5e39",
     "fe290beca10872ef2fb164d2aa4442de4566183ec51c56ff3cd603d930e54fdd"),
    (20000000, "96892582a33552a7b67ba44ef09c3ccd535bbebe760c93ecf45be8958d0c0f06390c6d19d7bf492eb806af7eef6b125c",
     "f39c98df5525968e6622e0c63edb3d1f9c5607cf780db78abdded36e4b3dba95"),
)
#: v15r2: the library the curve arithmetic comes from, and the version whose source was read (not enforced
#: by number: what is enforced is the self-test). Shown in texts and in the runbook only.
BLS_LIBRARY = "py_ecc 8.0.0 (PyPI py-ecc, Ethereum Foundation, MIT)"

#: v15r2: a BLS check as this module needs it: (public key bytes, message bytes, signature bytes, tag) -> bool.
#: True only for a signature on G1 that the key on G2 made over the message hashed to G1 with that tag.
BlsVerify = Callable[[bytes, bytes, bytes, bytes], bool]


#: v15r3 (audit V15R2 review M1): the quicknet chain's genesis time and period, PINNED here
#: as numbers (the chain's /info reply: genesis_time 1692803367, period 3; read again by six seats on 2026-11-24,
#: URLs in the module docstring). first_round_after() uses these two and refuses to answer when the SDK's own
#: constants (QUICKNET_GENESIS / QUICKNET_PERIOD above) say anything else: two sources, one value, or no round.
QUICKNET_GENESIS_PINNED = 1692803367
QUICKNET_PERIOD_PINNED = 3
_DEADLINE_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")  # used with fullmatch (no trailing line end)


def first_round_after(deadline_utc: str) -> int:
    """v15r3 (audit V15R2 M1; docs/09 section 7.2, step 1): the drand quicknet round a job with this delivery
    deadline is judged by: the FIRST round published strictly AFTER the deadline. Round r is published at
    genesis + (r - 1) * period, so the answer is floor((deadline - genesis) / period) + 2.

    A pure function of the deadline (a UTC time like 2026-11-13T17:00:00Z) and of the two pinned numbers:
    nobody chooses a round. A valid drand signature only proves that a round is real; it never proved that
    the round was the one fixed for the job before anyone could know it. Deriving it does.
    DrandError (so: no round, fail closed) for a deadline in another form, an unreal time, a deadline before
    the chain's genesis, a result outside the 8-byte round field, or pins that differ from the SDK's."""
    if QUICKNET_GENESIS != QUICKNET_GENESIS_PINNED or QUICKNET_PERIOD != QUICKNET_PERIOD_PINNED:
        raise DrandError("the pinned quicknet genesis time and period differ from the SDK's: no round is derived")
    if not isinstance(deadline_utc, str) or not _DEADLINE_UTC.fullmatch(deadline_utc):
        raise DrandError("a deadline is a UTC time like 2026-11-13T17:00:00Z")
    try:
        moment = datetime.strptime(deadline_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise DrandError("the deadline is not a real time") from None
    seconds = int(moment.timestamp()) - QUICKNET_GENESIS_PINNED
    if seconds < 0:
        raise DrandError("the deadline is before the genesis of the drand quicknet chain")
    round_number = seconds // QUICKNET_PERIOD_PINNED + 2
    if not 1 <= round_number < 2 ** 64:
        raise DrandError("the round after this deadline does not fit a drand round number")
    return round_number


class PulseVerifier(Protocol):
    """v15: says whether a pulse is the real round of the drand chain with this chain hash: True only after
    it has checked the round's BLS signature against that chain's public key. Anything else is a no."""

    def __call__(self, pulse: DrandPulse, chain_hash: str) -> bool: ...


def quicknet_message(round_number: int) -> bytes:
    """v15r2: what the quicknet network signs for a round (unchained scheme): SHA-256 of the round number as
    8 bytes, big endian. Nothing of an earlier round goes in."""
    if isinstance(round_number, bool) or not isinstance(round_number, int) or not (1 <= round_number < 2 ** 64):
        raise DrandError("a drand round is a whole number from 1")
    return hashlib.sha256(round_number.to_bytes(8, "big")).digest()


def _py_ecc_backend() -> BlsVerify | None:
    """v15r2: the BLS check built from py_ecc (BLS_LIBRARY), or None when the library is not installed or lacks
    one of the names used here (another version). The ONE place that names the library; nothing is imported
    until this is called. The check is the standard one for a signature on G1 and a key on G2:
        e(signature, g2) == e(H(message), key)   <=>   e'(g2, signature) * e'(key, -H(message)) == 1
    with both points decoded from their compressed form (a wrong form, a point off the curve, the point at
    infinity or a point outside the prime-order subgroup is a plain no). py_ecc's own verify is the same
    equation with the two groups the other way round (bls/ciphersuites.py _CoreVerify); it has no ready call
    for signatures on G1, so the equation is spelled out here from the library's parts.
    NOT run on the build host (the library is not installed there): the self-test decides on the host that has it."""
    try:
        from py_ecc.bls.g2_primitives import subgroup_check
        from py_ecc.bls.hash_to_curve import hash_to_G1
        from py_ecc.bls.point_compression import decompress_G1, decompress_G2
        from py_ecc.fields import optimized_bls12_381_FQ12 as FQ12
        from py_ecc.optimized_bls12_381 import G2, final_exponentiate, is_inf, neg, pairing
    except Exception:  # noqa: BLE001 - not installed, or not the library this was written against: no backend
        return None

    def verify(public_key: bytes, message: bytes, signature: bytes, dst: bytes) -> bool:
        if len(public_key) != QUICKNET_PUBLIC_KEY_BYTES or len(signature) != QUICKNET_SIGNATURE_BYTES:
            return False
        try:
            key = decompress_G2((int.from_bytes(public_key[:48], "big"), int.from_bytes(public_key[48:], "big")))
            point = decompress_G1(int.from_bytes(signature, "big"))
        except (ValueError, AssertionError):
            return False
        if is_inf(key) or is_inf(point) or not subgroup_check(key) or not subgroup_check(point):
            return False
        hashed = hash_to_G1(message, dst, hashlib.sha256)
        product = pairing(G2, point, final_exponentiate=False) * pairing(key, neg(hashed), final_exponentiate=False)
        return bool(final_exponentiate(product) == FQ12.one())

    return verify


class QuicknetVerifier:
    """v15r2: a PulseVerifier for drand QUICKNET over a BLS check (BlsVerify) and a group public key. It says
    True only for: the quicknet chain hash, a DrandPulse, a signature of exactly 48 bytes, and the BLS check
    answering exactly True for (key, quicknet_message(round), signature, QUICKNET_SIGNATURE_DST). An error of
    the BLS check is not caught here: require_authentic() turns it into a refusal."""

    def __init__(self, verify: BlsVerify, public_key_hex: str | None = None):
        text = QUICKNET_PUBLIC_KEY_HEX if public_key_hex is None else public_key_hex
        if not isinstance(text, str) or not re.match(r"^[0-9a-f]{%d}$" % (2 * QUICKNET_PUBLIC_KEY_BYTES), text):
            raise DrandError("the drand group public key is 96 bytes of lower-case hex")
        if not callable(verify):
            raise DrandError("a BLS check is a function")
        self._verify = verify
        self._key = bytes.fromhex(text)

    def __call__(self, pulse: DrandPulse, chain_hash: str) -> bool:
        if chain_hash != QUICKNET_CHAIN_HASH or not isinstance(pulse, DrandPulse):
            return False
        signature = bytes(pulse.signature)
        if len(signature) != QUICKNET_SIGNATURE_BYTES:
            return False
        return self._verify(self._key, quicknet_message(pulse.round), signature, QUICKNET_SIGNATURE_DST) is True


def quicknet_self_test(verifier: PulseVerifier, verify: BlsVerify | None = None) -> bool:
    """v15r2: does this verifier tell real quicknet rounds from everything else? True only when
    - every vector is what drand published (its randomness is the SHA-256 of its signature),
    - every known round (QUICKNET_KNOWN_PULSES) is accepted, and
    - each known signature is refused for the OTHER round's number (a valid point on the curve, the wrong
      message), for another chain hash, and with its last bit changed;
    - with the BLS check itself given (verify): the known rounds are refused under ANOTHER key (the pinned key
      with its two halves swapped is no key of the network).
    Any error, and any answer that is not exactly True / False where it must be, is a failed self-test. So a
    library that is broken, or one that says yes to everything, never vouches for a pulse."""
    try:
        pulses = []
        for number, signature_hex, randomness_hex in QUICKNET_KNOWN_PULSES:
            signature = bytes.fromhex(signature_hex)
            if hashlib.sha256(signature).hexdigest() != randomness_hex:
                return False
            pulses.append(DrandPulse(round=number, signature=signature))
        if len(pulses) < 2:
            return False
        for position, pulse in enumerate(pulses):
            other = pulses[(position + 1) % len(pulses)]
            changed = pulse.signature[:-1] + bytes([pulse.signature[-1] ^ 1])
            if verifier(pulse, QUICKNET_CHAIN_HASH) is not True:
                return False
            if verifier(DrandPulse(round=other.round, signature=pulse.signature), QUICKNET_CHAIN_HASH) is not False:
                return False
            if verifier(pulse, "0" * 64) is not False:
                return False
            if verifier(DrandPulse(round=pulse.round, signature=changed), QUICKNET_CHAIN_HASH) is not False:
                return False
        if verify is not None:
            assert QUICKNET_PUBLIC_KEY_HEX is not None
            half = QUICKNET_PUBLIC_KEY_BYTES
            swapped = QuicknetVerifier(verify, QUICKNET_PUBLIC_KEY_HEX[half:] + QUICKNET_PUBLIC_KEY_HEX[:half])
            for pulse in pulses:
                if swapped(pulse, QUICKNET_CHAIN_HASH) is not False:
                    return False
        return True
    except Exception:  # noqa: BLE001 - a self-test that cannot finish has failed
        return False


def build_pulse_verifier(backend: Callable[[], BlsVerify | None] | None = None) -> PulseVerifier | None:
    """v15r2: build the quicknet verifier from a BLS backend (default: _py_ecc_backend), or None. None when the
    key is not pinned, when the backend gives no check (library not installed / another version), when it
    fails, or when the verifier does not pass quicknet_self_test. Never raises."""
    if QUICKNET_PUBLIC_KEY_HEX is None:
        return None
    try:
        verify = (_py_ecc_backend if backend is None else backend)()
        if verify is None:
            return None
        verifier = QuicknetVerifier(verify)
    except Exception:  # noqa: BLE001
        return None
    return verifier if quicknet_self_test(verifier, verify) else None


@functools.lru_cache(maxsize=1)
def _default_verifier_once() -> PulseVerifier | None:
    """v15r2: build_pulse_verifier() once per process (the self-test costs seconds in a pure-Python library)."""
    return build_pulse_verifier()


def default_pulse_verifier() -> PulseVerifier | None:
    """v15: the verifier this code can build by itself, or None (then a typed pulse is refused).
    v15r2 (audit V15 M1): the quicknet key is pinned and the BLS check is wired (build_pulse_verifier). It is
    still None on a host without the BLS library (BLS_LIBRARY), with another version of it, or where the
    self-test on real rounds fails. No argument, flag or environment variable changes that."""
    return _default_verifier_once()


def require_authentic(pulse: DrandPulse, verifier: PulseVerifier | None, chain_hash: str = QUICKNET_CHAIN_HASH) -> None:
    """v15 (audit V14 review M5 / review M4 / review M4 / review L3): raise DrandError unless the verifier vouches
    for this pulse as a round of drand QUICKNET. No verifier, another chain, a verifier that fails, or any
    answer other than True: refused. The shape of a pulse (48 bytes) proves nothing."""
    if not isinstance(pulse, DrandPulse):
        raise DrandError("only a drand pulse can be vouched for")
    if chain_hash != QUICKNET_CHAIN_HASH:
        raise DrandError("only a drand quicknet pulse can be vouched for (another chain hash is refused)")
    if verifier is None:
        raise DrandError("no drand signature verifier is installed: the pulse cannot be vouched for (refused)")
    try:
        verdict = verifier(pulse, chain_hash)
    except Exception as exc:
        raise DrandError(f"the drand signature verifier failed ({type(exc).__name__}): the pulse is not vouched for") from None
    if verdict is not True:
        raise DrandError("the drand signature verifier does not vouch for this pulse (refused)")


def _signature_bytes(raw: Any) -> bytes:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, str):
        text = raw[2:] if raw.startswith(("0x", "0X")) else raw
        if _HEX.match(text):
            return bytes.fromhex(text)
    raise DrandError("the signature is not hex text or bytes")


class RoundSource(Protocol):
    def pulse(self, round_number: int) -> DrandPulse: ...


class StaticRoundSource:
    """Rounds given up front. For tests and for replaying a published day."""

    def __init__(self, signatures: Mapping[int, bytes | str]):
        self._signatures = {int(k): _signature_bytes(v) for k, v in signatures.items()}

    def pulse(self, round_number: int) -> DrandPulse:
        if round_number not in self._signatures:
            raise DrandError(f"round {round_number} is not in the static source")
        return DrandPulse(round=round_number, signature=self._signatures[round_number])


class HttpRoundSource:
    """Fetch a round from several public relays and require them to agree."""

    def __init__(
        self,
        relays: Sequence[str] = DOCUMENTED_RELAYS,
        *,
        chain_hash: str = QUICKNET_CHAIN_HASH,
        client: httpx.Client | None = None,
        min_agree: int = 2,
        timeout: float = 10.0,
    ):
        cleaned = tuple(dict.fromkeys(r.rstrip("/") for r in relays if r and r.strip()))
        for relay in cleaned:
            if not relay.startswith("https://"):
                raise DrandError("drand relays must be https addresses")
        if min_agree < 1 or len(cleaned) < min_agree:
            raise DrandError("need at least as many relays as min_agree")
        if not re.match(r"^[0-9a-f]{64}$", chain_hash):
            raise DrandError("the chain hash is 64 hex characters")
        self._relays = cleaned
        self._chain_hash = chain_hash
        self._client = client or httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)  # v15r5 (audit V15R4 review L3): keys-only relays ignore ambient proxy and CA environment
        self._min_agree = min_agree

    def _one(self, relay: str, round_number: int) -> bytes:
        response = self._client.get(f"{relay}/{self._chain_hash}/public/{round_number}")
        if response.status_code != 200:
            raise DrandError(f"relay answered {response.status_code}")
        body = response.json()
        if not isinstance(body, dict) or body.get("round") != round_number:
            raise DrandError("relay answered for another round")
        return _signature_bytes(body.get("signature"))

    def pulse(self, round_number: int) -> DrandPulse:
        if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
            raise DrandError("a drand round is a whole number from 1")
        seen: dict[bytes, int] = {}
        errors: list[str] = []
        for relay in self._relays:
            try:
                signature = self._one(relay, round_number)
            except (DrandError, httpx.HTTPError, ValueError) as exc:
                errors.append(f"{relay}: {type(exc).__name__}")
                continue
            seen[signature] = seen.get(signature, 0) + 1
        if len(seen) > 1:
            raise DrandError("relays disagree about this round; no draw is made")
        for signature, count in seen.items():
            if count >= self._min_agree:
                return DrandPulse(round=round_number, signature=signature)
        raise DrandError(
            f"fewer than {self._min_agree} relays answered for round {round_number} ({'; '.join(errors) or 'no detail'})"
        )


class ChainRoundSource:
    """Read a round that the chain itself has stored (storage Drand.Pulses).

    "query" is a function supplied by the caller, for example
    lambda r: client.query(("Drand", "Pulses"), [r]) on a bittensor client.
    The stored pulse has the fields "round", "randomness" and "signature" (hex text).
    Confirmed by a read-only look at mainnet on 2026-11-12 at 17:29 UTC (round
    33,900,399, signature of 48 bytes) with scripts/dryrun_mainnet_readonly.py,
    which prints one stored pulse on every run so the shape can be checked again.
    """

    def __init__(self, query: Callable[[int], Any]):
        self._query = query

    def pulse(self, round_number: int) -> DrandPulse:
        raw = self._query(round_number)
        if raw is None:
            raise DrandError(f"round {round_number} is not stored on the chain (yet)")
        value = getattr(raw, "value", raw)
        signature = value.get("signature") if isinstance(value, Mapping) else getattr(value, "signature", None)
        if signature is None:
            raise DrandError("the stored pulse has no signature field")
        return DrandPulse(round=round_number, signature=_signature_bytes(signature))


class AuthenticRoundSource:
    """v15r4 (audit V15R2 review NEW-L2): a round source whose every pulse is vouched for. It wraps another source
    and hands a pulse on only after require_authentic() passed with the verifier this code builds by itself
    (default_pulse_verifier(): the pinned quicknet key and the BLS check). Anything else is a DrandError: no
    verifier on this host, a signature the network did not make, an answer for another round. The spend gateway
    answers a DrandError with 503, so it never draws a panel from a pulse nobody vouched for.
    No argument, flag or ambient process setting picks another verifier or switches the check off."""

    def __init__(self, source: RoundSource):
        if not callable(getattr(source, "pulse", None)):
            raise DrandError("a round source has a pulse() call")
        self._source = source

    def pulse(self, round_number: int) -> DrandPulse:
        pulse = self._source.pulse(round_number)
        if not isinstance(pulse, DrandPulse) or pulse.round != round_number:
            raise DrandError("the round source answered with something that is not this round's pulse (refused)")
        require_authentic(pulse, default_pulse_verifier())
        return pulse


def serve_round_source(environ: Mapping[str, str], *, roa_keys_only: bool,
                       client: httpx.Client | None = None) -> AuthenticRoundSource:
    """v15r4 (audit V15R2 review NEW-L2): the round source of the 'serve' gateway: public relays that must agree,
    and every pulse vouched for (AuthenticRoundSource).
    With roa_keys_only the relays are the DOCUMENTED_RELAYS pinned in this file. The ambient ROA_DRAND_RELAYS
    is not used, and a start with that variable set (to anything) is refused, by name only - like a provider
    credential in the environment: a keys-only gateway takes nothing ambient. Without roa_keys_only the
    variable is read as before (parse_relays)."""
    if roa_keys_only:
        if RELAYS_ENV in environ:
            raise DrandError(f"ROA-keys-only: {RELAYS_ENV} is set in the environment; a keys-only gateway uses the "
                             "pinned drand relays only (unset it)")
        relays: Sequence[str] = DOCUMENTED_RELAYS
    else:
        relays = parse_relays(environ.get(RELAYS_ENV))
    return AuthenticRoundSource(HttpRoundSource(relays, client=client))


def parse_relays(raw: str | None) -> tuple[str, ...]:
    """Relays from a comma separated text (environment variable ROA_DRAND_RELAYS)."""
    if not raw or not raw.strip():
        return DOCUMENTED_RELAYS
    return tuple(part.strip() for part in raw.split(",") if part.strip())
