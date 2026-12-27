"""Facts the register takes from the chain and the member history, never from a filer.

TESTNET ASSUMPTION (testnet 615, L0) - what a reader must trust the Clerk for:
- The Clerk makes one ChainRead from a finalized block of the network named in IntroParams
  and passes it to every lodge / cancel / bind / expire call. The filer supplies only the
  signed envelope; no block number, day or registration block ever comes from the filer.
- Every chained entry carries the Clerk's signed attestation (ROA-INTRO-CLERK/1, key pinned
  in IntroParams.clerk) over its seq, kind, day, block, prev and ALL its fields. Replay
  therefore never trusts an unsigned field: lodge introducer / coldkey / operator group /
  key type, bind groups, key types, newcomer_uid and registration_block are all Clerk-signed
  chain / member-list reads. A rewritten or invented entry (a "phantom" lodge) needs the
  Clerk key. The signature proves "the Clerk said so", not that the Clerk read correctly.
- Trusted, not re-checkable offline: the lodge block; registration_block (re-checkable on
  chain as BlockAtRegistration(netuid, newcomer_uid) while that UID is not recycled); the
  operator groups; and the history checks that run only on the live path: the newcomer
  hotkey never was a member (lodge), and the newcomer's coldkey / operator group was not a
  member at or before the lodge block (bind, not-new-controller). A reader cannot re-run
  these without the Clerk's member history.
- A pending (lodged, not yet bound) card's envelope is private; a reader sees only the
  Clerk-attested lodge entry, i.e. the Clerk's signed statement that it holds a signed card.
- Completeness (fix round 3): every UTC day from the first has a day file carrying the
  Clerk's signed checkpoint (ROA-INTRO-CHECKPOINT/1), so without the Clerk key no day can
  be added, emptied or dropped in the middle; the reader passes the Clerk address and the
  params sha256 it trusts (never read from the files) and through_day to refuse a series
  that stops early. A whole series re-issued BY the Clerk key is still only detectable
  against an earlier copy or an external anchor (not built here).
- bind requires ChainRead.uid_of (one read gives UID + registration block).

MemberHistory is required at lodge and bind. A caller that cannot produce it gets a
refusal (history-missing): the register fails closed instead of treating an unknown past
as an empty one.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .errors import IntroError

_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def check_day(value: Any) -> None:
    if not isinstance(value, str) or not _DAY_RE.fullmatch(value):
        raise IntroError("bad-schema", "day must look like 2026-11-21")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise IntroError("bad-schema", f"day {value!r} is not a calendar date") from None


def check_block(value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise IntroError("bad-schema", "block must be a whole number >= 0")


@dataclass(frozen=True)
class ChainRead:
    """One finalized chain read made by the Clerk.

    block: the finalized block the call is filed at (the lodge block of a card).
    day: the UTC day of that block.
    registration_block_of(hotkey): BlockAtRegistration of the hotkey's current UID, or None.
    uid_of(hotkey): the hotkey's current UID from the same read (REQUIRED at bind, refused
    with chain-read-missing otherwise; it must equal the member list's UID, so
    registration_block and newcomer_uid come from one read).
    """

    block: int
    day: str
    registration_block_of: Callable[[str], int | None]
    uid_of: Callable[[str], int | None] | None = None

    def __post_init__(self) -> None:
        check_block(self.block)
        check_day(self.day)
        if not callable(self.registration_block_of):
            raise IntroError("chain-read-missing", "registration_block_of must be callable")
        if self.uid_of is not None and not callable(self.uid_of):
            raise IntroError("chain-read-missing", "uid_of must be callable")


@dataclass(frozen=True)
class HistoryRecord:
    """One hotkey that is or was on the member list, with its first registration block
    (None when the Clerk does not know it; unknown counts as old)."""

    hotkey: str
    coldkey: str
    operator_group: str = ""
    first_block: int | None = None


class MemberHistory:
    """Every hotkey ever on the member list (current and pruned), from the Clerk's records."""

    def __init__(self, records: Iterable[HistoryRecord] = ()) -> None:
        self._records = tuple(records)
        for item in self._records:
            if not isinstance(item, HistoryRecord):
                raise IntroError("history-missing", "member history holds HistoryRecord items only")
        self.hotkeys = frozenset(r.hotkey for r in self._records)
        self.coldkeys = frozenset(r.coldkey for r in self._records)

    def __iter__(self):
        return iter(self._records)


def need_chain(chain: Any) -> ChainRead:
    if not isinstance(chain, ChainRead):
        raise IntroError("chain-read-missing", "pass the Clerk's ChainRead; blocks never come from the filer")
    return chain


def need_history(history: Any) -> MemberHistory:
    if not isinstance(history, MemberHistory):
        raise IntroError("history-missing")
    return history


def controller_of(coldkey: str, operator_group: str = "") -> str:
    """A display label of a controller: its declared operator group, else its coldkey.
    Limits never count by this label: see same_controller (one coldkey is never split)."""
    return f"group:{operator_group}" if operator_group else f"coldkey:{coldkey}"


def same_controller(cold_a: str, group_a: str, cold_b: str, group_b: str) -> bool:
    """Two keys share a controller when they share a coldkey OR a declared operator group."""
    return cold_a == cold_b or bool(group_a and group_a == group_b)
