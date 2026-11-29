"""Where the work is done.

A Worker takes a checked task and returns a delivery text. The reference miner ships
one worker for one task kind, so the whole path can be run on a local chain with no
model and no cost:

    ref.digest/1   the task text names some text; the delivery states its length in
                   characters, words and lines and its SHA-256. A program can check
                   every part of it (tier A in plan v2 5.4).

A real citizen replaces this module with its own agent (a model, tools, a pipeline)
and keeps everything else. The interface is two methods.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

REF_DIGEST_KIND = "ref.digest/1"


@dataclass(frozen=True)
class WorkResult:
    text: str
    media_type: str = "text/plain; charset=utf-8"


class WorkError(RuntimeError):
    """The worker could not do this task. The task is marked failed; nothing is sent."""


class Worker(Protocol):
    def can_do(self, task: Mapping[str, Any]) -> bool: ...

    def run(self, task: Mapping[str, Any]) -> WorkResult: ...


class DigestWorker:
    """The reference worker for the task kind ref.digest/1."""

    def can_do(self, task: Mapping[str, Any]) -> bool:
        return task.get("kind") == REF_DIGEST_KIND

    def run(self, task: Mapping[str, Any]) -> WorkResult:
        if not self.can_do(task):
            raise WorkError(f"this worker does not do the kind {task.get('kind')!r}")
        return WorkResult(text=digest_delivery(task["task_text"]), media_type="application/json")


def digest_delivery(task_text: str) -> str:
    """The exact delivery for a ref.digest/1 task (canonical JSON text)."""
    raw = task_text.encode("utf-8")
    report = {
        "kind": REF_DIGEST_KIND,
        "characters": len(task_text),
        "words": len(task_text.split()),
        "lines": task_text.count("\n") + 1,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    return json.dumps(report, sort_keys=True, separators=(",", ":"))


def check_digest_delivery(task_text: str, delivery_text: str) -> bool:
    """The program check a validator can run for ref.digest/1 (pass or fail)."""
    return delivery_text == digest_delivery(task_text)
