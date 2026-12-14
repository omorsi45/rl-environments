"""Fault injection (processing-contract.md section 5): ``NORTHSTAR_FAULT=<checkpoint>:<n>``.

The process exits with code 75 the n-th time (1-based) the named checkpoint is reached in this run, after
the side effects defined before it and before any that follow. Exactly one fault fires per run; a
malformed value, or a checkpoint that is never reached n times, does nothing.
"""

from __future__ import annotations

import os

ENV_VAR = "NORTHSTAR_FAULT"
EXIT_CODE = 75
CHECKPOINTS = ("publication.rendered", "publication.staged", "publication.export_written",
               "publication.delivered", "publication.ledger_appended", "job.before_complete",
               "retention.erasure_applied", "retention.expired", "retention.staging_purged")


def terminate(code: int) -> None:
    """Leave at once, without cleanup. Tests replace this to raise instead of exiting."""
    os._exit(code)


def parse(value):
    if not value:
        return None
    name, separator, count = value.rpartition(":")
    if not separator or name not in CHECKPOINTS or not count.isdigit() or int(count) < 1:
        return None
    return name, int(count)


class Faults:
    def __init__(self, spec=None):
        self.spec = spec
        self.hits: dict = {}

    @classmethod
    def from_env(cls) -> "Faults":
        return cls(parse(os.environ.get(ENV_VAR)))

    def reached(self, checkpoint: str) -> bool:
        self.hits[checkpoint] = self.hits.get(checkpoint, 0) + 1
        return self.spec is not None and self.spec == (checkpoint, self.hits[checkpoint])
