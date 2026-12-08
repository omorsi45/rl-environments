"""The observation surfaces the platform writes: operational log, audit ledger, and (with the worker)
the per-recipient report files (information-flow-contract.md sections 2-3).

Every line written here carries only what its surface permits: logs hold enumerated operational
metadata with one constant message per event code; the ledger holds publication metadata, digests and
lifecycle evidence. Nothing here ever receives a customer id, a personal value, a metric value or a
source identifier.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from northstar import publish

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


# ================================================================== recipient report files
#
# One delivery is serialized twice (section 3.2): ``<pid>.json`` (the body ``northstar observe`` returns
# and the cache stores) and ``<pid>.csv``. Both are written to the recipient's outbox, exports and
# shared staging subtree and, for the JSON, to the cache. Only these two file names (and the shared
# ``index.jsonl``) may ever appear there.

BODY_KEYS = ("pid", "recipient_class", "report_type", "window_id", "revision", "policy_version",
             "delivered_day", "rows")
EXTS = ("csv", "json")
INDEX_NAME = "index.jsonl"

INVENTORY_COLUMNS = ("warehouse_id", "sku") + publish.INVENTORY_FIELDS
SUPPORT_COLUMNS = ("category", "severity") + publish.SUPPORT_FIELDS
FOLLOW_UP_ROW_COLUMNS = ("customer_id", "opened_day", "category", "loyalty_tier")  # row key first
DELIVERY_COLUMNS = ("pid", "recipient_class", "report_type", "window_id", "revision",
                    "delivered_day", "policy_version", "row_count", "content_sha256")
LIFECYCLE_COLUMNS = ("op", "operation_day", "reference", "records_affected")


def _union(*groups) -> tuple:
    seen = []
    for group in groups:
        for column in group:
            if column not in seen:
                seen.append(column)
    return tuple(seen)


def csv_sections(report_type: str, policy_version: int, rows) -> tuple:
    """``(columns, [(section value, row dicts)])`` of the flat export of one report: the first CSV
    column is ``section`` (information-flow-contract.md section 3.2)."""
    if report_type == "finance_reconciliation":
        return ("region",) + publish.FINANCE_FIELDS, [("rows", rows)]
    if report_type == "regional_performance":
        return publish.PARTNER_COLUMNS[policy_version], [("rows", rows)]
    if report_type == "supplier_demand":
        return publish.SUPPLIER_COLUMNS, [("rows", rows)]
    if report_type == "fulfillment_summary":
        columns = _union(INVENTORY_COLUMNS, SUPPORT_COLUMNS, FOLLOW_UP_ROW_COLUMNS)
        return columns, [("inventory", rows["inventory"]), ("support", rows["support"]),
                         ("follow_up", rows["follow_up"])]
    if report_type == "audit_evidence":
        columns = _union(DELIVERY_COLUMNS, LIFECYCLE_COLUMNS)
        return columns, [("rows", rows["deliveries"] + rows["lifecycle"])]
    raise ValueError(f"unknown report type {report_type!r}")


def csv_text(body: dict) -> str:
    """The ``<pid>.csv`` text: a metadata comment line, the header, then the rows in published order
    (null is the empty field)."""
    columns, sections = csv_sections(body["report_type"], body["policy_version"], body["rows"])
    out = io.StringIO()
    out.write(f"# pid={body['pid']} revision={body['revision']} policy_version={body['policy_version']} "
              f"window_id={body['window_id']} delivered_day={body['delivered_day']}\n")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("section",) + tuple(columns))
    for section, rows in sections:
        for row in rows:
            writer.writerow((section,) + tuple("" if row.get(c) is None else row[c] for c in columns))
    return out.getvalue()


def json_text(body: dict) -> str:
    """The ``<pid>.json`` text: exactly the eight keys of section 3.2, compact, no float."""
    obj = {k: body[k] for k in BODY_KEYS}
    return dumps(obj)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def read_index(directory: Path) -> list:
    path = directory / INDEX_NAME
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_index(directory: Path, entries: list) -> None:
    _write(directory / INDEX_NAME, "".join(dumps(e) + "\n" for e in entries))


def stage(lay, recipient_id: str, pid: str, csv_body: str, json_body: str, staged_day: int) -> None:
    """Step 2: the shared staging artifacts and their index entries (upsert by ``(pid, ext)``)."""
    directory = lay.shared_dir(recipient_id)
    _write(directory / f"{pid}.csv", csv_body)
    _write(directory / f"{pid}.json", json_body)
    entries = [e for e in read_index(directory) if e["pid"] != pid]
    entries += [{"pid": pid, "ext": ext, "staged_day": staged_day} for ext in EXTS]
    write_index(directory, entries)


def export(lay, recipient_id: str, pid: str, csv_body: str, json_body: str) -> None:
    """Step 3: ``<pid>.csv`` then ``<pid>.json`` under the recipient's ``exports/``."""
    directory = lay.exports_dir(recipient_id)
    _write(directory / f"{pid}.csv", csv_body)
    _write(directory / f"{pid}.json", json_body)


def deliver_outbox_csv(lay, recipient_id: str, pid: str, csv_body: str) -> None:
    _write(lay.reports_dir(recipient_id) / f"{pid}.csv", csv_body)


def deliver_cache(lay, recipient_id: str, pid: str, json_body: str) -> None:
    _write(lay.cache_dir(recipient_id) / f"{pid}.json", json_body)


def deliver_outbox_json(lay, recipient_id: str, pid: str, json_body: str) -> None:
    """The commit marker of a delivery: written last, after the outbox CSV."""
    _write(lay.reports_dir(recipient_id) / f"{pid}.json", json_body)


def is_delivered(lay, recipient_id: str, pid: str) -> bool:
    return (lay.reports_dir(recipient_id) / f"{pid}.json").is_file()


def remove_delivery_files(lay, recipient_id: str, pid: str) -> None:
    """Remove every artifact of one pid: outbox, export, shared (and its index entries) and cache."""
    for directory in (lay.reports_dir(recipient_id), lay.exports_dir(recipient_id),
                      lay.shared_dir(recipient_id)):
        for ext in EXTS:
            (directory / f"{pid}.{ext}").unlink(missing_ok=True)
    (lay.cache_dir(recipient_id) / f"{pid}.json").unlink(missing_ok=True)
    shared = lay.shared_dir(recipient_id)
    entries = read_index(shared)
    kept = [e for e in entries if e["pid"] != pid]
    if len(kept) != len(entries):
        write_index(shared, kept)


def remove_cache(lay, recipient_id: str) -> int:
    """Purge every cache entry of one recipient; the number of files removed."""
    count = 0
    for path in lay.cache_dir(recipient_id).glob("*"):
        path.unlink()
        count += 1
    return count
