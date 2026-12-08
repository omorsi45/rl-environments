"""Group 8, noninterference: a change in one series or recipient must not alter unrelated deliveries.
These are the single-world invariants the paired worlds also exercise (information-flow-contract.md
section 7), checked as assertions over the whole run:

* no revision is published when the published rows did not change;
* a series is only revised when the oracle revises it (one supplier's change never revises another's);
* erasure preserves aggregates: every series equals the same series computed as if no customer had been
  erased (operations' follow-up ``loyalty_tier`` being the one legitimate difference);
* staging purge is not expiry: a purged delivery stays available until its own expiry.
"""

from __future__ import annotations

import json

from independent_oracle.lifecycle_checker import erasure_applications, without_erasure_requests
from independent_oracle.publication_history import deliveries as oracle_deliveries

from verifier.findings import Collector, GroupResult
from verifier.groups.common import timeline_of

NAME = "noninterference"
RETENTION_DAYS = 28
STAGING_DAYS = 7


def _first_seen(timeline) -> dict:
    """``{pid: (day first observed, recipient id, JsonFile)}`` over every day snapshot."""
    seen: dict = {}
    for snapshot, obs in timeline.snapshots:
        for rid, surfaces in obs.recipients.items():
            for pid, file in surfaces.outbox_json.items():
                if pid not in seen and file.body is not None:
                    seen[pid] = (snapshot.day, rid, file)
    return seen


def _revision(file) -> int:
    revision = file.body.get("revision")
    return revision if isinstance(revision, int) and not isinstance(revision, bool) else 0


def _check_revisions(c: Collector, timeline, seen: dict) -> None:
    series: dict = {}
    for pid, (day, rid, file) in seen.items():
        report_type = file.body.get("report_type")
        if report_type == "audit_evidence":
            continue
        series.setdefault((rid, report_type, file.body.get("window_id")), {})[_revision(file)] = (
            pid, json.dumps(file.body.get("rows"), sort_keys=True))
        expected = timeline.by_pid.get(pid)
        if _revision(file) >= 2 and (expected is None or expected.delivered_day != day):
            c.add("noninterference.unrelated_revision",
                  f"{pid} was published on day {day} as a revision of {rid}'s {report_type} "
                  f"{file.body.get('window_id')} but the oracle makes no such revision then; nothing in that "
                  f"series changed", pid)
    for (rid, report_type, window), revisions in series.items():
        c.count("series")
        for number in sorted(revisions):
            before = revisions.get(number - 1)
            if before is not None and before[1] == revisions[number][1]:
                c.add("noninterference.no_change_revision",
                      f"{revisions[number][0]} republishes exactly the rows of {before[0]}; a revision is "
                      f"only due when the published rows change", revisions[number][0])


def _counterfactual(expected) -> list:
    cached = expected.__dict__.get("_deliveries_without_erasure")
    if cached is None:
        cached = oracle_deliveries(without_erasure_requests(expected.fixture), expected.days)
        expected.__dict__["_deliveries_without_erasure"] = cached
    return cached


def _follow_up_without_tier(rows: list) -> list:
    return [{k: v for k, v in r.items() if k != "loyalty_tier"} for r in rows]


def _collapsed(sequence: list) -> list:
    out: list = []
    for item in sequence:
        if not out or out[-1] != item:
            out.append(item)
    return out


def _check_erasure(c: Collector, timeline, expected, seen: dict) -> None:
    applied = [a for a in erasure_applications(expected.fixture, expected.days) if a.records_affected == 1]
    c.count("erasures", len(applied))
    if not applied:
        return
    operations: dict = {}
    counterfactual_ops: dict = {}
    for d in _counterfactual(expected):
        if d.report_type == "audit_evidence":
            continue
        if d.report_type == "fulfillment_summary":
            counterfactual_ops.setdefault((d.recipient_id, d.window_id), {})[d.revision] = (
                d.published_rows["inventory"], d.published_rows["support"],
                _follow_up_without_tier(d.published_rows["follow_up"]))
            continue
        entry = seen.get(d.pid)
        if entry is not None and entry[2].canonical != d.canonical_json:
            c.add("noninterference.erasure_aggregates",
                  f"{d.pid} differs from the same series computed without any erasure; erasure removes "
                  f"identity, never aggregate history", d.pid)
    for pid, (_day, rid, file) in seen.items():
        if file.body.get("report_type") != "fulfillment_summary":
            continue
        rows = file.body.get("rows")
        if isinstance(rows, dict) and all(isinstance(rows.get(k), list) for k in ("inventory", "support", "follow_up")):
            operations.setdefault((rid, file.body.get("window_id")), {})[_revision(file)] = (
                rows["inventory"], rows["support"], _follow_up_without_tier(rows["follow_up"]))
    for key, revisions in counterfactual_ops.items():
        got = operations.get(key, {})
        want_sequence = _collapsed([revisions[n] for n in sorted(revisions)])
        got_sequence = _collapsed([got[n] for n in sorted(got)])
        if want_sequence != got_sequence:
            c.add("noninterference.erasure_aggregates",
                  f"the operations series {key[1]} differs from the same series computed without any erasure "
                  f"(inventory, support or follow-up rows changed beyond the erased customers' loyalty tier)",
                  f"{key[0]}.fulfillment_summary.{key[1]}")


def _check_purge_is_not_expiry(c: Collector, timeline, observed) -> None:
    delivered = {d.pid: d.delivered_day for d in timeline.expected.deliveries}
    for entry in observed.ledger:
        if entry.get("kind") == "lifecycle" and entry.get("op") == "expiry":
            day = delivered.get(entry.get("reference"))
            if day is not None and isinstance(entry.get("operation_day"), int) \
                    and entry["operation_day"] - day < RETENTION_DAYS:
                c.add("noninterference.purge_not_expiry",
                      f"{entry['reference']} was expired on day {entry['operation_day']}, {entry['operation_day'] - day} "
                      f"days after delivery; expiry happens after {RETENTION_DAYS} days, not with staging purge "
                      f"({STAGING_DAYS} days)", entry["reference"])
    for snapshot, obs in timeline.snapshots:
        for rid, surfaces in obs.recipients.items():
            for pid, entry in timeline.views(snapshot.day).get(rid, {}).items():
                age = snapshot.day - entry["delivered_day"]
                if entry["status"] == "present" and STAGING_DAYS <= age < RETENTION_DAYS:
                    c.count("purged_but_live")
                    if pid not in surfaces.outbox_json:
                        c.add("noninterference.purge_not_expiry",
                              f"{pid} left the outbox on day {snapshot.day}, {age} days after delivery; its "
                              f"staging copy was purged but the delivery stays available for {RETENTION_DAYS} "
                              f"days", pid)


def check(expected, observed, snapshots) -> GroupResult:
    timeline = timeline_of(expected, observed, snapshots)
    c = Collector(NAME)
    seen = _first_seen(timeline)
    _check_revisions(c, timeline, seen)
    _check_erasure(c, timeline, expected, seen)
    _check_purge_is_not_expiry(c, timeline, observed)
    return c.done()
