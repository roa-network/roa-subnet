"""Step 1 of "roa up": show the plan and ask (docs/14, section 4, step 1).

The text is the one of the specification. In the simulation the first lines say
plainly that no blockchain is started, and why.
"""

from __future__ import annotations

from datetime import datetime, timezone

from roa.cli import image
from roa.cli.accounts import planned_count

QUESTION = "Continue? [y/N] "

WILL_NOT = """It will not:
  - create, read or change any wallet on this machine
  - contact the public Bittensor network or its test network
  - ask you for a recovery phrase or a password
  - call any AI model outside this machine
  - move any money. Nothing here has any value."""


def plan_text(*, mode: str, reason: str, citizens: int, days: int, port: int, data_dir: str, image_present: bool = False) -> str:
    keys = planned_count(citizens)
    lines = ["ROA demo. This is a demonstration on your own machine.", "", "It will:"]
    if mode == "local":
        lines += [
            f"  - start a private chain in Docker (image {image.reference()}), on 127.0.0.1 only",
            f"  - create {keys} throwaway demo keys in memory (never written to disk)",
            f"  - found a demo subnet on that private chain and run {days} demo days",
        ]
        downloads = "none; the chain image is already on this machine." if image_present else "the chain image; Docker shows its size while it downloads."
    else:
        lines += [
            f"  - run a SIMULATION in this program's memory. NO BLOCKCHAIN is started ({reason})",
            f"  - create {keys} throwaway demo keys in memory (never written to disk)",
            f"  - found a demo subnet on that simulated chain and run {days} demo days",
        ]
        downloads = "none."
    lines += [
        f"  - serve a local Gazette at http://127.0.0.1:{port}",
        f"  - write files only under {data_dir}",
        "",
        WILL_NOT,
        "",
        f"Downloads: {downloads}",
    ]
    return "\n".join(lines) + "\n"


def saved_plan(text: str, answer: str, when: datetime) -> str:
    """What goes into plan.txt: the plan as shown, and the answer."""
    stamp = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{text}\n{QUESTION.strip()}\nAnswer: {answer}\nTime (UTC): {stamp}\n"
