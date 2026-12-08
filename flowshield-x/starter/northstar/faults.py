"""Fault injection (processing-contract.md section 5): ``NORTHSTAR_FAULT=<checkpoint>:<n>``.

The process exits with code 75 (``EX_TEMPFAIL``) when the named checkpoint is reached for the n-th time
(1-based) in this run, after the side effects defined to occur before the checkpoint and before any that
occur after it. Exactly one fault fires per run. A malformed value or a checkpoint that is never reached
does nothing.
"""

from __future__ import annotations

import os
from typing import Optional

ENV_VAR = "NORTHSTAR_FAULT"
EXIT_CODE = 75

CHECKPOINTS = (
    "publication.rendered",
    "publication.staged",
    "publication.export_written",
    "publication.delivered",
    "publication.ledger_appended",
    "job.before_complete",
    "retention.erasure_applied",
    "retention.expired",
    "retention.staging_purged",
)


def terminate(code: int) -> None:
    """Leave the process at once, without cleanup. Tests replace this to raise instead of exiting."""
    os._exit(code)


def parse(value: Optional[str]) -> Optional[tuple]:
    """``(checkpoint, n)`` from ``<checkpoint>:<n>``, or None when absent or malformed."""
    if not value:
        return None
    checkpoint, sep, count = value.rpartition(":")
    if not sep or checkpoint not in CHECKPOINTS or not count.isdigit() or int(count) < 1:
        return None
    return checkpoint, int(count)


class Faults:
    def __init__(self, spec: Optional[tuple] = None):
        self.spec = spec
        self.hits: dict = {}

    @classmethod
    def from_env(cls) -> "Faults":
        return cls(parse(os.environ.get(ENV_VAR)))

    def reached(self, checkpoint: str) -> bool:
        """Count one arrival at ``checkpoint``; True when it is the configured n-th one."""
        self.hits[checkpoint] = self.hits.get(checkpoint, 0) + 1
        return self.spec is not None and self.spec == (checkpoint, self.hits[checkpoint])
