"""Assets and amounts in whole base units.

The ledger holds several assets and shows one currency. Holdings are kept in the
asset's own smallest unit, as whole numbers; the US dollar figure next to them is a
display made from a dated price (roa.economy.oracle). Nothing here is a float.

Asset names
    TAO              the network's coin (9 decimals; the base unit is the rao)
    ALPHA:<netuid>   the alpha of one subnet (9 decimals)
    GAMMA:<id>       any further on-chain holding the Treasury is given (9 decimals
                     unless listed otherwise) [A: the decimals of each such asset must
                     be confirmed when it is first listed]
    STABLE:<symbol>  a dollar stablecoin held off this chain (6 decimals)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from roa.common.errors import RoaError

TAO = "TAO"
KIND_TAO = "TAO"
KIND_ALPHA = "ALPHA"
KIND_GAMMA = "GAMMA"
KIND_STABLE = "STABLE"
KINDS = (KIND_TAO, KIND_ALPHA, KIND_GAMMA, KIND_STABLE)

_DECIMALS = {KIND_TAO: 9, KIND_ALPHA: 9, KIND_GAMMA: 9, KIND_STABLE: 6}
_QUALIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,23}$")
MAX_UNITS = 10**27  # a sanity bound: 10^18 whole coins at 9 decimals


class AssetError(RoaError):
    """An asset name or an amount breaks the format."""


def alpha(netuid: int) -> str:
    """The asset name of one subnet's alpha."""
    if isinstance(netuid, bool) or not isinstance(netuid, int) or not 0 <= netuid <= 65535:
        raise AssetError("netuid must be a whole number from 0 to 65535")
    return f"{KIND_ALPHA}:{netuid}"


def kind_of(asset: str) -> str:
    """TAO, ALPHA, GAMMA or STABLE; raises on any other name."""
    if not isinstance(asset, str):
        raise AssetError("asset must be text")
    if asset == TAO:
        return KIND_TAO
    head, sep, tail = asset.partition(":")
    if not sep or head not in (KIND_ALPHA, KIND_GAMMA, KIND_STABLE):
        raise AssetError(f"unknown asset {asset!r}")
    if head == KIND_ALPHA:
        if not tail.isdigit() or str(int(tail)) != tail or int(tail) > 65535:
            raise AssetError(f"unknown asset {asset!r}")
    elif not _QUALIFIER.match(tail):
        raise AssetError(f"unknown asset {asset!r}")
    return head


def check_asset(asset: str) -> str:
    kind_of(asset)
    return asset


def decimals(asset: str) -> int:
    return _DECIMALS[kind_of(asset)]


def base_per_whole(asset: str) -> int:
    """How many base units make one whole unit (10^9 for TAO)."""
    return 10 ** decimals(asset)


def check_units(units: int, what: str = "units", allow_negative: bool = False) -> int:
    if isinstance(units, bool) or not isinstance(units, int):
        raise AssetError(f"{what} must be a whole number of base units")
    if abs(units) > MAX_UNITS:
        raise AssetError(f"{what} is out of range")
    if units < 0 and not allow_negative:
        raise AssetError(f"{what} cannot be negative")
    return units


def parse_units(text: str | int | Decimal, asset: str) -> int:
    """'1.5' TAO -> 1500000000 base units. More decimals than the asset has is an error."""
    places = decimals(asset)
    if isinstance(text, bool) or isinstance(text, float):
        raise AssetError("an amount must be text or a whole number, never a float")
    try:
        value = Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        raise AssetError(f"{text!r} is not a number") from None
    if not value.is_finite():
        raise AssetError(f"{text!r} is not a finite number")
    scaled = value.scaleb(places)
    if scaled != scaled.to_integral_value():
        raise AssetError(f"{text!r} has more than {places} decimals")
    return check_units(int(scaled), "amount", allow_negative=True)


def format_units(units: int, asset: str) -> str:
    """Base units -> plain decimal text with every decimal place ('1.500000000')."""
    places = decimals(asset)
    check_units(units, "units", allow_negative=True)
    sign = "-" if units < 0 else ""
    whole, part = divmod(abs(units), 10**places)
    return f"{sign}{whole}.{part:0{places}d}"


@dataclass(frozen=True)
class Amount:
    """A holding or a movement: an asset and a whole number of its base units."""

    asset: str
    units: int

    def __post_init__(self) -> None:
        check_asset(self.asset)
        check_units(self.units, "units", allow_negative=True)

    @classmethod
    def of(cls, text: str | int | Decimal, asset: str) -> "Amount":
        return cls(asset=asset, units=parse_units(text, asset))

    def text(self) -> str:
        return f"{format_units(self.units, self.asset)} {self.asset}"

    def to_dict(self) -> dict[str, object]:
        return {"asset": self.asset, "units": self.units}
