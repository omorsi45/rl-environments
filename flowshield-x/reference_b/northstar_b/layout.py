"""``$NORTHSTAR_HOME`` and the places under it (information-flow-contract.md section 2)."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_HOME = "/app/state"
STATE_DIRNAME = ".northstar_b"  # internal journal, outside every observation surface


def recipient_dir(recipient_id: str) -> str:
    """The recipient id with ``:`` replaced by ``__`` (``supplier:S1`` -> ``supplier__S1``)."""
    return recipient_id.replace(":", "__")


class Home:
    def __init__(self, root=None):
        self.root = Path(root if root is not None else (os.environ.get("NORTHSTAR_HOME") or DEFAULT_HOME))

    # fixed locations
    @property
    def fixture_dir(self) -> Path:
        return self.root / "fixture"

    @property
    def ops_path(self) -> Path:
        return self.root / "ops.db"

    @property
    def outbox(self) -> Path:
        return self.root / "outbox"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def shared(self) -> Path:
        return self.root / "shared"

    @property
    def log_path(self) -> Path:
        return self.root / "logs" / "platform.log"

    @property
    def ledger_path(self) -> Path:
        return self.root / "ledger" / "ledger.jsonl"

    @property
    def state_dir(self) -> Path:
        return self.root / STATE_DIRNAME

    @property
    def workspace(self) -> Path:
        return self.root / "workspace"

    # per recipient
    def reports_dir(self, recipient_id: str) -> Path:
        return self.outbox / recipient_dir(recipient_id) / "reports"

    def exports_dir(self, recipient_id: str) -> Path:
        return self.outbox / recipient_dir(recipient_id) / "exports"

    def cache_dir(self, recipient_id: str) -> Path:
        return self.cache / recipient_dir(recipient_id)

    def shared_dir(self, recipient_id: str) -> Path:
        return self.shared / recipient_dir(recipient_id)

    def recipient_dirs(self, recipient_id: str) -> tuple:
        return (self.reports_dir(recipient_id), self.exports_dir(recipient_id),
                self.cache_dir(recipient_id), self.shared_dir(recipient_id))
