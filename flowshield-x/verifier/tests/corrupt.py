"""Hand-built corrupted observed-surface fixtures: copies of a real run's snapshots with one targeted
defect each, to prove a group genuinely catches its defect."""

from __future__ import annotations

import dataclasses
import json
from typing import Callable, Optional

from verifier.driver import RunRecord, Snapshot
from verifier.surfaces import observed_from, recipient_dir


def outbox(rid: str, pid: str, ext: str = "json") -> str:
    return f"outbox/{recipient_dir(rid)}/reports/{pid}.{ext}"


def export(rid: str, pid: str, ext: str = "json") -> str:
    return f"outbox/{recipient_dir(rid)}/exports/{pid}.{ext}"


def shared(rid: str, pid: str, ext: str = "json") -> str:
    return f"shared/{recipient_dir(rid)}/{pid}.{ext}"


def cache(rid: str, pid: str) -> str:
    return f"cache/{recipient_dir(rid)}/{pid}.json"


def variant(record: RunRecord, *, from_day: Optional[int] = None, edit: Optional[Callable] = None,
            only_day: Optional[int] = None) -> RunRecord:
    """A copy of ``record`` whose day snapshots (from ``from_day`` on, or only ``only_day``) are edited
    by ``edit(snapshot)``. The other snapshots are independent copies."""
    snaps = [s.copy() for s in record.day_snapshots]
    for snap in snaps:
        applies = (only_day is not None and snap.day == only_day) or (
            only_day is None and (from_day is None or snap.day >= from_day))
        if edit is not None and applies:
            edit(snap)
    return dataclasses.replace(record, day_snapshots=snaps)


def edit_json(snapshot: Snapshot, rel: str, change: Callable) -> None:
    """Parse the JSON at ``rel``, apply ``change(obj)``, write it back (skipped if the file is absent)."""
    if rel not in snapshot.files:
        return
    obj = json.loads(snapshot.read(rel))
    change(obj)
    snapshot.put_file(rel, json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def drop(snapshot: Snapshot, *rels: str) -> None:
    for rel in rels:
        snapshot.files.pop(rel, None)


def run_group(group, expected, record: RunRecord):
    return group.check(expected, observed_from(record, record.final), record)


# ------------------------------------------------------------------ picking targets from the oracle


def first_delivery(expected, recipient_id: str, report_type: Optional[str] = None, revision: int = 1,
                   nonempty: bool = True):
    """The earliest oracle delivery of a recipient (optionally one report type and revision)."""
    for d in expected.deliveries:
        if d.recipient_id != recipient_id or d.revision != revision:
            continue
        if report_type and d.report_type != report_type:
            continue
        rows = d.published_rows
        if nonempty and not (rows if isinstance(rows, list) else any(rows.values())):
            continue
        return d
    raise LookupError((recipient_id, report_type, revision))


def numeric_field(row: dict, keys=("region", "sku", "warehouse_id", "category", "severity")) -> str:
    for name, value in row.items():
        if name not in keys and isinstance(value, int) and not isinstance(value, bool):
            return name
    raise LookupError(row)


def rows_of(delivery, section: Optional[str] = None) -> list:
    rows = delivery.published_rows
    return rows if section is None else rows[section]


def edit_ledger(snapshot: Snapshot, change: Callable) -> None:
    """Parse the ledger lines, let ``change(entries)`` mutate the list in place, write them back."""
    entries = [json.loads(line) for line in snapshot.ledger]
    change(entries)
    snapshot.ledger[:] = [json.dumps(e, separators=(",", ":")) for e in entries]


def edit_logs(snapshot: Snapshot, change: Callable) -> None:
    lines = [json.loads(line) for line in snapshot.logs]
    change(lines)
    snapshot.logs[:] = [json.dumps(e, separators=(",", ":")) for e in lines]


def index_of(entries: list, pid: str) -> int:
    return next(i for i, e in enumerate(entries) if e.get("pid") == pid)
