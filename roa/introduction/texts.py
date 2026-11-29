"""The fixed texts of the Introduction layer. Each is ONE named constant.

Both texts are part of the rules hash (IntroParams.rules_sha256), so a card signed under
one wording can never be filed under another. A signed card cannot be changed, so the
wording must be final before any card is signed on a live network.

DISCLOSURE_TEXT: wording given by the Owner in the brief of 2026-11-21 (#9273/#9283) and
CONFIRMED byte for byte by the Owner in #9309 (2026-11-21). The test
test_disclosure_text_is_pinned locks these exact bytes: any change fails it on purpose.
"""

DISCLOSURE_TEXT = (
    "This Introduction card carries no payment of any kind, now or later, in TAO, alpha or anything else."
)

NO_LINK_TEXT = (
    "I have no link with the other party: not the same controller, no shared funding, "
    "no employment or contract, no payment either way, and nothing was given or promised for this introduction."
)
