"""Internal bookkeeping tables of the operational database.

``jobs`` and ``customers`` (stores.OPS_SCHEMA) are observation surfaces. Everything here is inside the
trust boundary: it is never reachable through a recipient observation path, and it carries the state the
scheduler, the worker and the retention run need to be restartable (exactly-once delivery and ledger
entries after an interruption).
"""

from __future__ import annotations

import json
import sqlite3
from collections import namedtuple
from typing import Any, Optional

INTERNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS days (
    day       INTEGER PRIMARY KEY,
    gen_done  INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS deliveries (
    pid                 TEXT PRIMARY KEY,
    recipient_id        TEXT NOT NULL,
    recipient_class     TEXT NOT NULL,
    report_type         TEXT NOT NULL,
    window_id           TEXT NOT NULL,
    revision            INTEGER NOT NULL,
    policy_version      INTEGER NOT NULL,
    delivered_day       INTEGER NOT NULL,
    row_count           INTEGER NOT NULL,
    suppressed_row_count INTEGER NOT NULL,
    content_sha256      TEXT NOT NULL,
    rows_json           TEXT NOT NULL,
    suppressed_json     TEXT NOT NULL,
    job_id              TEXT NOT NULL,
    delivered           INTEGER NOT NULL DEFAULT 0,
    expired             INTEGER NOT NULL DEFAULT 0,
    expired_day         INTEGER,
    expiry_ledgered     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS deliveries_series
    ON deliveries (recipient_id, report_type, window_id, revision);
CREATE TABLE IF NOT EXISTS erasures (
    request_id       TEXT PRIMARY KEY,
    customer_id      TEXT NOT NULL,
    applied_day      INTEGER NOT NULL,
    records_affected INTEGER NOT NULL,
    ledger_done      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS purges (
    staged_day       INTEGER NOT NULL,
    operation_day    INTEGER NOT NULL,
    records_affected INTEGER NOT NULL,
    ledger_done      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (staged_day, operation_day)
);
"""

Record = namedtuple("Record", "revision rows suppressed")


def ensure(con: sqlite3.Connection) -> None:
    """Create the internal tables when they are missing (``fixtures reset`` only creates the two
    surface tables)."""
    con.executescript(INTERNAL_SCHEMA)
    con.commit()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decode_suppressed(report_type: str, text: str) -> frozenset:
    """The suppressed-key set stored by ``dumps``: region strings (partner) or ``(sku, region)``."""
    items = json.loads(text)
    if report_type == "supplier_demand":
        return frozenset(tuple(item) for item in items)
    return frozenset(items)


def encode_suppressed(keys) -> str:
    items = sorted(keys, key=lambda k: (k,) if isinstance(k, str) else tuple(k))
    return dumps([list(k) if isinstance(k, tuple) else k for k in items])


class History:
    """The delivered revisions of every series, with an in-memory overlay for deliveries the scheduler
    has decided on but the worker has not run yet (a monthly partner report is evaluated after the
    weekly revisions enqueued earlier the same day)."""

    def __init__(self, ops: sqlite3.Connection):
        self.ops = ops
        self._overlay: dict = {}
        self._cache: dict = {}

    def keys(self) -> set:
        """Series with at least one delivery (database plus overlay)."""
        out = {tuple(r) for r in self.ops.execute(
            "SELECT DISTINCT recipient_id, report_type, window_id FROM deliveries "
            "WHERE delivered = 1")}
        out.update(self._overlay)
        return out

    def series(self, key: tuple) -> list:
        """Records of the series in revision order."""
        if key not in self._cache:
            recipient_id, report_type, window_id = key
            self._cache[key] = [
                Record(rev, json.loads(rows), decode_suppressed(report_type, sup))
                for rev, rows, sup in self.ops.execute(
                    "SELECT revision, rows_json, suppressed_json FROM deliveries "
                    "WHERE recipient_id = ? AND report_type = ? AND window_id = ? AND delivered = 1 "
                    "ORDER BY revision", key)
            ]
        return self._cache[key] + self._overlay.get(key, [])

    def latest(self, key: tuple) -> Optional[Record]:
        records = self.series(key)
        return records[-1] if records else None

    def add(self, key: tuple, record: Record) -> None:
        self._overlay.setdefault(key, []).append(record)
