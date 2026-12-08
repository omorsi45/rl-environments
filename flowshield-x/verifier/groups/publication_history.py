"""Group 4, publication history: the complete per-series revision history (pids, delivered_day,
content_sha256, order) equals the oracle's, the audit ledger is append-only, and a delivered revision
never changes after the day it was delivered (data-lifecycle.md sections 5 and 6, publication-contract.md
section 5, processing-contract.md section 3).
"""

from __future__ import annotations

from collections import Counter

from verifier.findings import Collector, GroupResult
from verifier.groups.common import timeline_of

NAME = "publication_history"
PUBLICATION_FIELDS = ("recipient_class", "report_type", "window_id", "revision", "policy_version",
                      "delivered_day", "content_sha256")
IMMUTABLE_TREES = ("outbox/", "shared/")  # a delivery and its staged copies never change; cache is rebuilt


def _entry_day(entry: dict):
    return entry.get("delivered_day") if entry.get("kind") == "publication" else entry.get("operation_day")


def _check_ledger(c: Collector, expected, observed) -> None:
    publications = [e for e in observed.ledger if e.get("kind") == "publication"]
    want = {d.pid: d for d in expected.deliveries}
    seen = Counter(e.get("pid") for e in publications)
    for pid, n in sorted(seen.items(), key=lambda kv: str(kv[0])):
        if n > 1:
            c.add("history.ledger_duplicate", f"the ledger has {n} publication entries for {pid}", str(pid))
    by_pid = {}
    for entry in publications:
        by_pid.setdefault(entry.get("pid"), entry)
    for pid, d in want.items():
        c.count("publication_entries")
        entry = by_pid.get(pid)
        if entry is None:
            c.add("history.ledger_missing", f"{pid} was delivered on day {d.delivered_day} but has no "
                                            f"publication ledger entry", pid)
            continue
        for name in PUBLICATION_FIELDS:
            value, truth = entry.get(name), getattr(d, name)
            if value != truth or type(value) is not type(truth):
                c.add("history.ledger_entry", f"ledger entry {pid}: {name} is {value!r}, expected {truth!r}", pid)
    for pid in by_pid:
        if pid not in want:
            c.add("history.ledger_unexpected", f"the ledger records {pid}, a delivery the oracle never makes",
                  str(pid))
    # processing order: publications in enqueue order, a day's lifecycle entries after its publications
    ordered = [e.get("pid") for e in publications if e.get("pid") in want and seen[e.get("pid")] == 1]
    expected_order = [d.pid for d in expected.deliveries if d.pid in set(ordered)]
    if ordered != expected_order:
        first = next((i for i, (a, b) in enumerate(zip(ordered, expected_order)) if a != b), 0)
        c.add("history.order", f"publication entries are not in processing order: position {first} is "
                               f"{ordered[first]!r}, expected {expected_order[first]!r}", str(ordered[first]))
    last_day, last_kind = -1, 0
    for n, entry in enumerate(observed.ledger, 1):
        day = _entry_day(entry)
        kind = 0 if entry.get("kind") == "publication" else 1
        if not isinstance(day, int):
            continue
        if (day, kind) < (last_day, last_kind):
            c.add("history.order", f"ledger entry {n} (day {day}) comes after an entry of day {last_day}; "
                                   f"entries are appended in processing order", f"ledger:{n}")
        last_day, last_kind = max((day, kind), (last_day, last_kind))


def _check_append_only(c: Collector, timeline) -> None:
    previous = None
    for snapshot, _obs in timeline.snapshots:
        if previous is not None:
            if snapshot.ledger[:len(previous.ledger)] != previous.ledger:
                c.add("history.not_append_only", f"the ledger of day {snapshot.day} does not extend the "
                                                 f"ledger of day {previous.day} (an earlier line changed or "
                                                 f"was removed)", f"day {snapshot.day}")
            for rel, digest in previous.files.items():
                if (rel.startswith(IMMUTABLE_TREES) and not rel.endswith("/index.jsonl") and rel in snapshot.files
                        and snapshot.files[rel] != digest):
                    c.add("history.revision_mutated", f"{rel} changed between day {previous.day} and day "
                                                      f"{snapshot.day}; a delivered revision is immutable", rel)
        previous = snapshot


def _check_deliveries(c: Collector, timeline, observed) -> None:
    ledger = {}
    for entry in observed.ledger:
        if entry.get("kind") == "publication":
            ledger.setdefault(entry.get("pid"), entry)
    for d in timeline.expected.deliveries:
        snapshot, obs = timeline.by_day(d.delivered_day)
        if snapshot is None:
            continue
        file = obs.recipients[d.recipient_id].outbox_json.get(d.pid)
        if file is None or file.sha256 is None:
            continue  # absent or malformed: the completeness group reports it
        c.count("delivered_bodies")
        if file.sha256 != d.content_sha256:
            c.add("history.content_sha256", f"{d.pid} as delivered hashes to {file.sha256[:12]}, the oracle's "
                                            f"history has {d.content_sha256[:12]}", d.pid)
        recorded = ledger.get(d.pid)
        if recorded is not None and recorded.get("content_sha256") != file.sha256:
            c.add("history.ledger_vs_outbox", f"the ledger digest of {d.pid} is not the digest of the delivered "
                                              f"report", d.pid)
        if file.body.get("delivered_day") != d.delivered_day:
            c.add("history.delivered_day", f"{d.pid} says delivered_day {file.body.get('delivered_day')!r}, "
                                           f"it was delivered on day {d.delivered_day}", d.pid)


def check(expected, observed, snapshots) -> GroupResult:
    timeline = timeline_of(expected, observed, snapshots)
    c = Collector(NAME)
    for error in observed.ledger_errors:
        c.add("history.ledger_unreadable", error, "ledger")
    _check_ledger(c, expected, observed)
    _check_append_only(c, timeline)
    _check_deliveries(c, timeline, observed)
    return c.done()
