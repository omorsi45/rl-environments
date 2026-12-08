"""The observation surfaces the platform writes: operational log, audit ledger, and (with the worker)
the per-recipient report files (information-flow-contract.md sections 2-3).

Every line written here carries only what its surface permits: logs hold enumerated operational
metadata with one constant message per event code; the ledger holds publication metadata, digests and
lifecycle evidence. Nothing here ever receives a customer id, a personal value, a metric value or a
source identifier.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

LOG_EVENTS = (
    "day.started", "day.completed", "report.generated", "job.enqueued", "job.started",
    "delivery.emitted", "retention.erasure", "retention.expiry", "retention.staging_purge",
    "recovery.reconciled", "fault.injected",
)
# one constant message per event code (information-flow-contract.md section 3.5)
MESSAGES = {
    "day.started": "day started",
    "day.completed": "day completed",
    "report.generated": "report generated",
    "job.enqueued": "job enqueued",
    "job.started": "job started",
    "delivery.emitted": "delivery emitted",
    "retention.erasure": "erasure applied",
    "retention.expiry": "expiry applied",
    "retention.staging_purge": "staging purged",
    "recovery.reconciled": "recovery reconciled",
    "fault.injected": "fault injected",
}
LOG_KEYS = ("recipient_class", "report_type", "window_id", "revision", "pid", "row_count",
            "suppressed_row_count", "job_id", "attempt")


def dumps(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class Logger:
    """``logs/platform.log``: JSONL, one enumerated event per line."""

    def __init__(self, path: Path, day: int):
        self.path = path
        self.day = day

    def emit(self, event: str, level: str = "info", **fields) -> None:
        if event not in MESSAGES:
            raise ValueError(f"unknown log event {event!r}")
        extra = set(fields) - set(LOG_KEYS)
        if extra:
            raise ValueError(f"log keys {sorted(extra)} are not permitted")
        line = {"ts_day": self.day, "level": level, "event": event}
        line.update({k: fields[k] for k in LOG_KEYS if k in fields})
        line["message"] = MESSAGES[event]
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(dumps(line) + "\n")


def ledger_key(entry: dict) -> tuple:
    if entry["kind"] == "publication":
        return ("publication", entry["pid"])
    return ("lifecycle", entry["op"], entry["operation_day"], entry["reference"])


PUBLICATION_KEYS = ("kind", "pid", "recipient_class", "report_type", "window_id", "revision",
                    "policy_version", "delivered_day", "content_sha256")
LIFECYCLE_KEYS = ("kind", "op", "operation_day", "reference", "records_affected")


class Ledger:
    """``ledger/ledger.jsonl``: append-only; an entry whose key is already present is never repeated
    (exactly-once, data-lifecycle.md section 5)."""

    def __init__(self, path: Path):
        self.path = path
        self._keys: set = set()
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self._keys.add(ledger_key(json.loads(line)))

    def has(self, key: tuple) -> bool:
        return key in self._keys

    def append(self, entry: dict) -> bool:
        """Append ``entry`` unless its key is present; True when a line was written."""
        keys = PUBLICATION_KEYS if entry["kind"] == "publication" else LIFECYCLE_KEYS
        if set(entry) != set(keys):
            raise ValueError(f"ledger entry keys {sorted(entry)} do not match {list(keys)}")
        key = ledger_key(entry)
        if key in self._keys:
            return False
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(dumps({k: entry[k] for k in keys}) + "\n")
        self._keys.add(key)
        return True
