"""The evidence files of the incident, derived from the observation log of the recorded run.

Formats are those of `operations.md` (section "Evidence files"). Nothing here is written by hand except the
audit shipper outages and operator notes of `schedule`, which are ops log entries about the platform, not
about the controller; everything else is read from what the run recorded.
"""

from __future__ import annotations

from typing import Any

from authoring.incident import schedule as S
from meridian.constants import REGIONS, audit_app

__all__ = [
    "acks",
    "audit",
    "audit_segments",
    "controller_log",
    "deliveries",
    "events",
    "ops",
    "replica_changes",
    "versions",
]

_VERSION_KEYS = ("source", "record_id", "record_version", "committed_at", "effective_at", "deleted", "body")


def _of(log: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [record for record in log if record["k"] == kind]


def versions(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every stored version the run committed (the history starts from an empty platform), in commit order."""
    initial = [{key: r[key] for key in _VERSION_KEYS} for r in _of(log, "init_version")]
    return initial + [{key: r[key] for key in _VERSION_KEYS} for r in _of(log, "commit")]


def events(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ("seq", "source", "record_id", "record_version", "committed_at", "effective_at", "deleted")
    return [{key: r[key] for key in keys} for r in _of(log, "commit")]


def deliveries(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"seq": r["seq"], "attempt": r["attempt"], "tick": r["t"], "invocation": r["invocation"]}
            for r in _of(log, "deliver")]  # fmt: skip


def replica_changes(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"chg": r["chg"], "tick": r["t"], "invocation": r["invocation"], "replica": r["replica"], "op": r["op"],
         "args": r["args"]}  # fmt: skip
        for r in _of(log, "cmd")
        if r["chg"] is not None and r["ok"]
    ]


def acks(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": r["ack_id"], "tick": r["t"], "replica": r["replica"], "applied_seq": r["applied_seq"]}
            for r in _of(log, "ack")]  # fmt: skip


def controller_log(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    lines = [r for r in _of(log, "cmd") if r["op"] == "log" and r["ok"]]
    return [
        {"line": n, "tick": r["t"], "invocation": r["invocation"], "level": r["args"]["level"],
         "message": r["args"]["message"]}  # fmt: skip
        for n, r in enumerate(lines, start=1)
    ]


def ops(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ops log: crashes and restarts, replica outages, audit shipper outages, policy publications, notes.

    Entries of one tick follow the phases of the tick: notes, publications (commit phase), outages
    (availability phase), audit shipping, then the controller's crash or restart.
    """
    entries: list[tuple[int, int, dict[str, Any]]] = []
    for tick, text in S.NOTES:
        entries.append((tick, 0, {"kind": "note", "text": text}))
    for r in _of(log, "commit"):
        if r["source"] == "policies":
            entries.append((r["t"], 1, {"kind": "policy_published", "record_id": r["record_id"]}))
    for r in _of(log, "outage"):
        kind = "replica_outage_end" if r["available"] else "replica_outage_start"
        entries.append((r["t"], 2, {"kind": kind, "replica": r["replica"]}))
    for gap in S.AUDIT_GAPS:
        entries.append((gap["start"], 3, {"kind": "audit_shipper_outage_start", "region": gap["region"]}))
        entries.append((gap["end"], 3, {"kind": "audit_shipper_outage_end", "region": gap["region"]}))
    pending_restart = False
    for r in log:
        if r["k"] == "end_invocation" and r["status"] == "crash":
            entries.append((r["t"], 4, {"kind": "controller_crash", "invocation": r["invocation"],
                                        "reason": r["reason"]}))  # fmt: skip
        elif r["k"] == "restart":
            pending_restart = True
        elif r["k"] == "invoke" and pending_restart:
            entries.append((r["t"], 5, {"kind": "controller_restart", "invocation": r["invocation"]}))
            pending_restart = False
    entries.sort(key=lambda entry: (entry[0], entry[1]))
    return [{"id": n, "tick": tick, **entry} for n, (tick, _, entry) in enumerate(entries, start=1)]


def _lost(region: str, tick: int) -> bool:
    return any(g["region"] == region and g["start"] <= tick < g["end"] for g in S.AUDIT_GAPS)


def audit(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The retained audit records: from `AUDIT_RETENTION_FROM`, without the records a shipper outage lost."""
    return [
        {"id": r["rid"], "tick": r["t"], "region": r["region"], "app": audit_app(r["action"]),
         "account": r["account"], "action": r["action"], "resource": r["resource"],
         "on_behalf_of": r["on_behalf_of"], "params": r["params"], "origin": r["origin"], "outcome": r["outcome"]}
        for r in _of(log, "request")
        if r["t"] >= S.AUDIT_RETENTION_FROM and not _lost(r["region"], r["t"])
    ]  # fmt: skip


def audit_segments(records: list[dict[str, Any]], end_tick: int) -> list[dict[str, Any]]:
    """One segment per region and retained hour that no shipper outage touched, with its record count."""
    counts: dict[tuple[str, int], int] = {}
    for record in records:
        key = (record["region"], record["tick"] // 60)
        counts[key] = counts.get(key, 0) + 1
    out = []
    for hour in range(S.AUDIT_RETENTION_FROM // 60, (end_tick - 1) // 60 + 1):
        for region in REGIONS:
            if any(_lost(region, t) for t in range(hour * 60, hour * 60 + 60)):
                continue
            out.append({"id": f"{region}:{hour}", "region": region, "hour": hour, "count": counts.get((region, hour), 0)})
    return out
