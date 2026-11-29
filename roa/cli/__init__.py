"""The ``roa`` command: the one-command demonstration of docs/14-QUICKSTART-ONE-COMMAND.md.

    roa up        start the demonstration on this machine (sections 5 and 7 of the spec)
    roa status    mode, block, demo day, addresses
    roa verify    rebuild a day's ranking and vector from the published evidence file
    roa down      stop what "up" started; with --purge, ask, then delete the data directory
    roa doctor    check the machine only (step 0); changes nothing
    roa version   versions, the chain image, the hash of the scoring parameters
    roa demo      the scenarios of the second release (listed; not built yet)

The program is ``roa.cli.main:main`` (console script ``roa`` of the package roa-subnet;
``python -m roa.cli`` runs the same). Nothing is imported here, so importing the package
runs no key code and no network code (rules S5 and S9).
"""

from __future__ import annotations
