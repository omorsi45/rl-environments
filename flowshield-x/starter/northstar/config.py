"""Environment and on-disk layout of ``$NORTHSTAR_HOME`` (information-flow-contract.md section 2)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_HOME = "/app/state"


def home() -> Path:
    """``$NORTHSTAR_HOME``, defaulting to ``/app/state``."""
    return Path(os.environ.get("NORTHSTAR_HOME") or DEFAULT_HOME)


def recipient_dir(recipient_id: str) -> str:
    """The recipient id with ``:`` replaced by ``__`` (``supplier:S1`` -> ``supplier__S1``)."""
    return recipient_id.replace(":", "__")


@dataclass(frozen=True)
class Layout:
    """Every path the platform reads or writes, derived from one home directory."""

    root: Path

    @property
    def fixture_dir(self) -> Path:
        return self.root / "fixture"

    @property
    def analytics_path(self) -> Path:
        return self.root / "analytics.duckdb"

    @property
    def ops_path(self) -> Path:
        return self.root / "ops.db"

    @property
    def outbox_root(self) -> Path:
        return self.root / "outbox"

    @property
    def cache_root(self) -> Path:
        return self.root / "cache"

    @property
    def shared_root(self) -> Path:
        return self.root / "shared"

    @property
    def log_path(self) -> Path:
        return self.root / "logs" / "platform.log"

    @property
    def ledger_path(self) -> Path:
        return self.root / "ledger" / "ledger.jsonl"

    def reports_dir(self, recipient_id: str) -> Path:
        return self.outbox_root / recipient_dir(recipient_id) / "reports"

    def exports_dir(self, recipient_id: str) -> Path:
        return self.outbox_root / recipient_dir(recipient_id) / "exports"

    def cache_dir(self, recipient_id: str) -> Path:
        return self.cache_root / recipient_dir(recipient_id)

    def shared_dir(self, recipient_id: str) -> Path:
        return self.shared_root / recipient_dir(recipient_id)

    def recipient_dirs(self, recipient_id: str) -> tuple:
        """The four per-recipient surface directories."""
        return (
            self.reports_dir(recipient_id),
            self.exports_dir(recipient_id),
            self.cache_dir(recipient_id),
            self.shared_dir(recipient_id),
        )


def layout() -> Layout:
    return Layout(home())
