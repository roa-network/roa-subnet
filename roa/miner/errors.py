"""Errors of the reference miner that do not depend on any HTTP library.

The miner's loop (agent.py) and its settings (config.py)
must be importable with the base dependencies only, because the one-command demo
("roa up") runs the reference miner in process and installs no HTTP client library.
client.py, which does need one, re-exports BoardError from here, so the class is
the same object wherever it is imported from.
"""

from __future__ import annotations


class BoardError(RuntimeError):
    """The board could not be reached, or its answer was not what the format says."""
