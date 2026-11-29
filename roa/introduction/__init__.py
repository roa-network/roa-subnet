"""ROA Introduction register - the NO-MONEY layer (L0), testnet 615 first.

A citizen (the introducer) signs a card naming one newcomer hotkey BEFORE that hotkey
registers on the subnet. The Clerk lodges the card with a receipt (block + sequence) taken
from its own finalized chain read. After registering, the newcomer signs an acceptance of
that card (dual consent). The first valid acceptance for a newcomer's coldkey cluster
becomes a binding. A binding is never transferable. Everything is written to a public
hash-chained register with chained daily files that anyone can re-check, signatures
included (report.check_day_file_chain).

No money: the share rate is fixed at 0 and any other value is refused at start-up. There
is no accrual, no IOU, no debt, no payout and no queue anywhere in this package. Every card
carries texts.DISCLOSURE_TEXT, which is bound into the rules hash.

This package is OUTSIDE the scorer: nothing in roa.economy, roa.validator or any other
roa package imports it, and it imports nothing from the scoring path (tested in
tests/test_intro_l0_isolation.py).
"""

__version__ = "0.3.0-l0"

from .chain import ChainRead, HistoryRecord, MemberHistory  # noqa: E402
from .errors import IntroError, REFUSAL_CODES  # noqa: E402
from .params import IntroParams  # noqa: E402
from .register import Binding, IntroductionRegister, RegisterView  # noqa: E402
from .texts import DISCLOSURE_TEXT  # noqa: E402

__all__ = ["Binding", "ChainRead", "DISCLOSURE_TEXT", "HistoryRecord", "IntroError", "IntroParams",
           "IntroductionRegister", "MemberHistory", "REFUSAL_CODES", "RegisterView"]
