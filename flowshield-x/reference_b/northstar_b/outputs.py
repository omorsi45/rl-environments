"""What the platform writes for observers: the operational log, the audit ledger and the per-recipient
delivery files (information-flow-contract.md sections 2, 3 and 6).

Every line and file written here carries only what its surface permits. The log holds enumerated
operational metadata with one constant message per event code; the ledger holds publication metadata,
digests and lifecycle evidence; the delivery files hold the published report and nothing else.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from northstar_b import canon

# ------------------------------------------------------------------ log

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


def _line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class Logger:
    """``logs/platform.log``: JSONL, one enumerated event per line."""

    def __init__(self, path: Path):
        self.path = path
        self.day = 0

    def emit(self, event: str, level: str = "info", **fields) -> None:
        if event not in MESSAGES:
            raise ValueError(f"unknown log event {event!r}")
        unknown = set(fields) - set(LOG_KEYS)
        if unknown:
            raise ValueError(f"log keys {sorted(unknown)} are not permitted")
        line = {"ts_day": self.day, "level": level, "event": event}
        for key in LOG_KEYS:
            if key in fields:
                line[key] = fields[key]
        line["message"] = MESSAGES[event]
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(_line(line) + "\n")


# ------------------------------------------------------------------ ledger

PUBLICATION_KEYS = ("kind", "pid", "recipient_class", "report_type", "window_id", "revision",
                    "policy_version", "delivered_day", "content_sha256")
LIFECYCLE_KEYS = ("kind", "op", "operation_day", "reference", "records_affected")


def _ledger_key(entry: dict) -> tuple:
    if entry["kind"] == "publication":
        return ("publication", entry["pid"])
    return ("lifecycle", entry["op"], entry["operation_day"], entry["reference"])


class Ledger:
    """``ledger/ledger.jsonl``: append-only, and an entry whose key is already there is never repeated."""

    def __init__(self, path: Path):
        self.path = path
        self._keys = set()
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self._keys.add(_ledger_key(json.loads(line)))

    def has(self, key: tuple) -> bool:
        return key in self._keys

    def publication_key(self, pid: str) -> tuple:
        return ("publication", pid)

    def lifecycle_key(self, op: str, day: int, reference: str) -> tuple:
        return ("lifecycle", op, day, reference)

    def append(self, entry: dict) -> bool:
        keys = PUBLICATION_KEYS if entry["kind"] == "publication" else LIFECYCLE_KEYS
        key = _ledger_key(entry)
        if key in self._keys:
            return False
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(_line({k: entry[k] for k in keys}) + "\n")
        self._keys.add(key)
        return True


# ------------------------------------------------------------------ delivery files

BODY_KEYS = ("pid", "recipient_class", "report_type", "window_id", "revision", "policy_version",
             "delivered_day", "rows")
INDEX_NAME = "index.jsonl"
EXTENSIONS = ("csv", "json")

_FINANCE_COLUMNS = ("region", "order_count", "gross_revenue_cents", "discount_cents", "net_revenue_cents",
                    "cancelled_order_count", "cancelled_net_cents", "cogs_cents", "rebate_cents",
                    "gross_margin_cents")
_PARTNER_COLUMNS = {
    1: ("region", "order_count", "net_revenue_cents", "active_customers", "avg_order_value_cents"),
    2: ("region", "order_count", "net_revenue_cents", "active_customers"),
}
_SUPPLIER_COLUMNS = ("sku", "region", "units_sold", "units_returned", "net_units")
_INVENTORY_COLUMNS = ("warehouse_id", "sku", "received_units", "shipped_units", "returned_units",
                      "adjusted_units", "net_change_units", "closing_on_hand_units")
_SUPPORT_COLUMNS = ("category", "severity", "tickets_opened", "tickets_resolved", "median_resolution_days")
_FOLLOW_UP_COLUMNS = ("customer_id", "opened_day", "category", "loyalty_tier")
_DELIVERY_COLUMNS = ("pid", "recipient_class", "report_type", "window_id", "revision", "delivered_day",
                     "policy_version", "row_count", "content_sha256")
_LIFECYCLE_COLUMNS = ("op", "operation_day", "reference", "records_affected")


def _union(*groups) -> tuple:
    seen = []
    for group in groups:
        seen.extend(c for c in group if c not in seen)
    return tuple(seen)


def _sections(body: dict):
    """``(columns, [(section name, rows)])`` of one report's flat export."""
    kind, rows = body["report_type"], body["rows"]
    if kind == "finance_reconciliation":
        return _FINANCE_COLUMNS, [("rows", rows)]
    if kind == "regional_performance":
        return _PARTNER_COLUMNS[body["policy_version"]], [("rows", rows)]
    if kind == "supplier_demand":
        return _SUPPLIER_COLUMNS, [("rows", rows)]
    if kind == "fulfillment_summary":
        return (_union(_INVENTORY_COLUMNS, _SUPPORT_COLUMNS, _FOLLOW_UP_COLUMNS),
                [("inventory", rows["inventory"]), ("support", rows["support"]),
                 ("follow_up", rows["follow_up"])])
    if kind == "audit_evidence":
        return (_union(_DELIVERY_COLUMNS, _LIFECYCLE_COLUMNS),
                [("rows", rows["deliveries"] + rows["lifecycle"])])
    raise ValueError(f"unknown report type {kind!r}")


def json_text(body: dict) -> str:
    """The ``<pid>.json`` text: the eight keys of section 3.2, canonical and compact."""
    return canon.dumps({key: body[key] for key in BODY_KEYS})


def csv_text(body: dict) -> str:
    columns, sections = _sections(body)
    out = io.StringIO()
    out.write(f"# pid={body['pid']} revision={body['revision']} policy_version={body['policy_version']} "
              f"window_id={body['window_id']} delivered_day={body['delivered_day']}\n")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("section",) + tuple(columns))
    for section, rows in sections:
        for row in rows:
            writer.writerow((section,) + tuple("" if row.get(c) is None else row[c] for c in columns))
    return out.getvalue()


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def read_index(directory: Path) -> list:
    path = directory / INDEX_NAME
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_index(directory: Path, entries: list) -> None:
    write_text(directory / INDEX_NAME, "".join(_line(e) + "\n" for e in entries))
