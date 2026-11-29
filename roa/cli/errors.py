"""Exit codes of the roa command, and the errors that carry them (docs/14, section 6).

    0  done
    1  an unexpected error
    2  stopped by a safety rule
    3  something needed is missing, or nothing is running
    4  verify found a difference
    5  the user said no, or there was no terminal and no --yes
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_SAFETY = 2
EXIT_MISSING = 3
EXIT_DIFFERENT = 4
EXIT_DECLINED = 5


class Stop(Exception):
    """The command stops here, with a plain sentence for the user and an exit code."""

    code = EXIT_ERROR

    def __init__(self, message: str, rule: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.rule = rule


class SafetyStop(Stop):
    """A safety rule of docs/14 (S1 to S13) stops the command. Exit 2."""

    code = EXIT_SAFETY


class Missing(Stop):
    """Something the command needs is not there, or nothing is running. Exit 3."""

    code = EXIT_MISSING


class Different(Stop):
    """verify found a difference. Exit 4."""

    code = EXIT_DIFFERENT


class Declined(Stop):
    """The user said no, or there was no terminal and no --yes. Exit 5."""

    code = EXIT_DECLINED
