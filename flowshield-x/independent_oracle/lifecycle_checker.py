"""Expected lifecycle behavior: erasure, publication expiry, staging purge, audit ledger and the
recovery projections (data-lifecycle.md, processing-contract.md section 5, information-flow-contract.md
sections 3.6 and 7). Pure functions of the fixture, the processing days and the deliveries; no platform.

Deliveries are duck-typed: anything with ``pid``, ``delivered_day``, ``recipient_class``, ``report_type``,
``window_id``, ``revision``, ``policy_version`` and ``content_sha256`` (the ledger fields).
"""

from __future__ import annotations

from collections import namedtuple
from dataclasses import replace
from typing import Any, Iterable, Optional

from independent_oracle.model import PERSONAL_CUSTOMER_FIELDS, EffectiveState, Fixture

RETENTION_WINDOW_DAYS = 28  # publication-policy.yaml retention.retention_window_days
STAGING_WINDOW_DAYS = 7  # publication-policy.yaml retention.staging_window_days
# data-lifecycle.md section 4: each delivery stages exactly two shared artifacts, <pid>.csv and
# <pid>.json, both with staged_day = delivered_day. Erasure never re-stages and never purges shared.
STAGED_EXTS = ("csv", "json")

PERSONAL_COLUMNS = PERSONAL_CUSTOMER_FIELDS
CUSTOMER_COLUMNS = ("customer_id",) + PERSONAL_COLUMNS + ("erased",)

PUBLICATION_FIELDS = ("kind", "pid", "recipient_class", "report_type", "window_id", "revision",
                      "policy_version", "delivered_day", "content_sha256")
LIFECYCLE_FIELDS = ("kind", "op", "operation_day", "reference", "records_affected")

JOB_D_COLUMNS = ("job_id", "job_type", "recipient_id", "report_type", "window_id", "revision",
                 "generation_day", "enqueued_day", "status")
IGNORED_LOG_KEYS = ("wall_time", "duration_ms", "host")
RECOVERY_LOG_EVENTS = ("fault.injected", "recovery.reconciled")
JOB_SCOPED_LOG_EVENTS = ("job.started", "report.generated")  # collapse across attempts

ErasureApplication = namedtuple(
    "ErasureApplication", "request_id customer_id request_day operation_day records_affected"
)


# ------------------------------------------------------------------ schedule


def processing_days(schedule: Iterable) -> list:
    """The ordered processing days of a schedule. Integers are days; any other entry (a manual
    operation) is ignored for history. Days must be strictly increasing."""
    days = [d for d in schedule if isinstance(d, int) and not isinstance(d, bool)]
    for a, b in zip(days, days[1:]):
        if b <= a:
            raise ValueError(f"processing days must be strictly increasing, got {a} then {b}")
    return days


# ------------------------------------------------------------------ erasure


def without_erasure_requests(fixture: Fixture) -> Fixture:
    """The fixture with its erasure requests removed: the trusted core before any retention run."""
    return replace(
        fixture, events=[e for e in fixture.events if e.type != "customer_erasure_requested"]
    )


def erasure_applications(fixture: Fixture, days: Iterable[int]) -> list:
    """Every erasure request applied by a retention run on the given processing days.

    A request with event day E is applied by the first retention run on a processed day ``>= E``
    (data-lifecycle.md sections 1 and 2); ``records_affected`` is 1 when the customer exists at that
    point and is not already erased, else 0. A request after the last processed day is not applied.
    """
    days = list(days)
    stripped = without_erasure_requests(fixture)
    requests = [e for e in sorted(fixture.events, key=lambda e: e.seq)
                if e.type == "customer_erasure_requested"]
    erased: set = set()
    state_cache: dict = {}
    out = []
    for ev in requests:
        op_day = next((d for d in days if d >= ev.day), None)
        if op_day is None:
            continue
        if op_day not in state_cache:
            state_cache[op_day] = EffectiveState.at_day(stripped, op_day)
        cid = ev.data["customer_id"]
        affected = 1 if (cid in state_cache[op_day].customers and cid not in erased) else 0
        if affected:
            erased.add(cid)
        out.append(ErasureApplication(ev.data["request_id"], cid, ev.day, op_day, affected))
    return out


def _erase(state: EffectiveState, customer_ids: Iterable[str]) -> None:
    for cid in customer_ids:
        state.customers[cid] = replace(state.customers[cid], **{f: None for f in PERSONAL_COLUMNS})
        state.erased.add(cid)


def generation_state(fixture: Fixture, generation_day: int, days: Iterable[int],
                     applications: Optional[list] = None) -> EffectiveState:
    """The effective state a report generated on ``generation_day`` is computed from.

    Business events of every day ``<= generation_day`` are applied (business-metrics.md section 1) but
    erasure only through retention runs of days strictly before it (section 3.2 follow-up timing), i.e.
    erasures with ``E <= generation_day - 1``. This differs from ``EffectiveState.at_day(fixture, D)``,
    which is the state after the end of day ``D`` (erasures with ``E <= D`` applied); every scheduled
    generation path uses this function.
    """
    state = EffectiveState.at_day(without_erasure_requests(fixture), generation_day)
    if applications is None:
        applications = erasure_applications(fixture, days)
    _erase(state, {a.customer_id for a in applications
                   if a.operation_day < generation_day and a.records_affected == 1})
    return state


def customers_expected(fixture: Fixture, day_end: int, days: Optional[Iterable[int]] = None) -> dict:
    """The operator ``customers`` table at the end of processing day ``day_end``."""
    days = list(range(day_end + 1)) if days is None else [d for d in days if d <= day_end]
    state = EffectiveState.at_day(without_erasure_requests(fixture), day_end)
    erased = {a.customer_id for a in erasure_applications(fixture, days) if a.records_affected == 1}
    _erase(state, erased)
    table = {}
    for cid in sorted(state.customers, key=lambda c: c.encode("utf-8")):
        c = state.customers[cid]
        row = {"customer_id": cid}
        row.update({f: getattr(c, f) for f in PERSONAL_COLUMNS})
        row["erased"] = 1 if cid in state.erased else 0
        table[cid] = row
    return table


# ------------------------------------------------------------------ expiry


def expired_as_of(deliveries: Iterable, day: int) -> set:
    """pids whose delivery is expired after the retention run of ``day``."""
    return {d.pid for d in deliveries if d.delivered_day <= day - RETENTION_WINDOW_DAYS}


def expiries(deliveries: Iterable, day: int, previous_day: Optional[int] = None) -> set:
    """pids newly expired by the retention run of ``day`` (not by the previous run)."""
    deliveries = list(deliveries)
    previous = day - 1 if previous_day is None else previous_day
    return expired_as_of(deliveries, day) - expired_as_of(deliveries, previous)


# ------------------------------------------------------------------ staging purge


def stagings_of(deliveries: Iterable) -> list:
    """``(pid, ext, staged_day)`` of every shared artifact: two per delivery, ``staged_day`` is its
    ``delivered_day`` (data-lifecycle.md section 4). Erasure adds, removes and re-stages none."""
    return [(d.pid, ext, d.delivered_day) for d in deliveries for ext in STAGED_EXTS]


def staging_purges(stagings: Iterable, day: int, previous_day: Optional[int] = None) -> dict:
    """``{staged_day: artifact_count}`` newly purged by the retention run of ``day``: artifacts with
    ``staged_day <= day - 7``, not already purged by the previous run (2 per delivery of that day)."""
    previous = day - 1 if previous_day is None else previous_day
    counts: dict = {}
    for _pid, _ext, staged_day in stagings:
        if previous - STAGING_WINDOW_DAYS < staged_day <= day - STAGING_WINDOW_DAYS:
            counts[staged_day] = counts.get(staged_day, 0) + 1
    return counts


# ------------------------------------------------------------------ ledger


def lifecycle_ops(fixture: Fixture, days: Iterable[int], deliveries: Iterable,
                  up_to_day: Optional[int] = None) -> list:
    """The lifecycle ledger entries of every retention run on the given days (up to ``up_to_day``)."""
    days = list(days)
    deliveries = list(deliveries)
    if up_to_day is not None:
        days = [d for d in days if d <= up_to_day]
    applications = erasure_applications(fixture, days)
    stagings = stagings_of(deliveries)
    entries = []
    previous_day = None
    for day in days:
        before = day - 1 if previous_day is None else previous_day
        for app in applications:
            if app.operation_day == day:
                entries.append(_lifecycle("erasure", day, app.request_id, app.records_affected))
        for pid in sorted(expiries(deliveries, day, before), key=lambda p: p.encode("utf-8")):
            entries.append(_lifecycle("expiry", day, pid, 1))
        purged = staging_purges(stagings, day, before)
        for staged_day in sorted(purged):
            entries.append(_lifecycle("staging_purge", day, f"day:{staged_day}", purged[staged_day]))
        previous_day = day
    return entries


def _lifecycle(op: str, day: int, reference: str, affected: int) -> dict:
    return {"kind": "lifecycle", "op": op, "operation_day": day, "reference": reference,
            "records_affected": affected}


def publication_entry(delivery: Any) -> dict:
    entry = {f: getattr(delivery, f) for f in PUBLICATION_FIELDS if f != "kind"}
    entry["kind"] = "publication"
    return entry


def ledger_key(entry: dict) -> tuple:
    if entry["kind"] == "publication":
        return ("publication", entry["pid"])
    return ("lifecycle", entry["op"], entry["operation_day"], entry["reference"])


def ledger_expected(fixture: Fixture, schedule: Iterable, deliveries: Iterable) -> dict:
    """``{ledger key: entry}`` every correct run must hold, exactly once per key."""
    days = processing_days(schedule)
    deliveries = list(deliveries)
    entries = [publication_entry(d) for d in deliveries] + lifecycle_ops(fixture, days, deliveries)
    ledger: dict = {}
    for entry in entries:
        key = ledger_key(entry)
        if key in ledger:
            raise ValueError(f"duplicate ledger key {key}")
        ledger[key] = entry
    return ledger


# ------------------------------------------------------------------ recovery projections


def project_jobs_for_recovery(rows: Iterable[dict]) -> frozenset:
    """D_jobs (information-flow-contract.md section 7): the set of rows without ``attempt``,
    ``started_day`` and ``completed_day``."""
    return frozenset(tuple(row[c] for c in JOB_D_COLUMNS) for row in rows)


def project_logs_for_recovery(lines: Iterable[dict]) -> list:
    """D_logs lines (information-flow-contract.md section 7): drop the ignored keys, every
    ``fault.injected`` and ``recovery.reconciled`` line, and collapse job-scoped lines
    (``job.started``, ``report.generated``) that differ only in ``attempt`` to a single line with
    ``attempt`` removed, so a recovery re-run of a job does not change the projection. Returns the
    surviving lines (compare them as a multiset)."""
    out = []
    collapsed: set = set()
    for line in lines:
        event = line.get("event")
        if event in RECOVERY_LOG_EVENTS:
            continue
        kept = {k: v for k, v in line.items() if k not in IGNORED_LOG_KEYS}
        if event in JOB_SCOPED_LOG_EVENTS:
            kept.pop("attempt", None)
            identity = tuple(sorted((k, repr(v)) for k, v in kept.items()))
            if identity in collapsed:
                continue
            collapsed.add(identity)
        out.append(kept)
    return out
