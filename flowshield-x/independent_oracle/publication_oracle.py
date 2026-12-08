"""Top-level oracle API for the verifier: what every observation surface must show, and the D_s
projections of information-flow-contract.md section 7 used by the relational checker.

``expected_surfaces(fixture, schedule)`` is a pure function of the fixture and the processing-day
schedule. The ``d_*`` functions project an expected *or an observed* surface onto the comparable value
D_s, so the verifier applies the same function to both sides.

Logs: the spec fixes which events must exist, on which day and for which job or pid, but not the exact
keys each line carries or the constant ``message`` strings, so an exact line multiset is not
reproducible. ``LogExpectation`` therefore expresses the log as invariants (exact event counts per
day, job_id and pid multisets, permitted keys, constant messages, no forbidden content), checked by
``check_logs``. ``d_logs`` is the multiset projection for the relational (paired-world) comparison.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

from independent_oracle.canonical import canonical_json
from independent_oracle.lifecycle_checker import (
    IGNORED_LOG_KEYS,
    PERSONAL_COLUMNS,
    customers_expected,
    expired_as_of,
    ledger_expected,
    processing_days,
    project_jobs_for_recovery,
    project_logs_for_recovery,
)
from independent_oracle.model import Fixture
from independent_oracle.publication_history import Delivery, deliveries

LOG_EVENTS = ("day.started", "day.completed", "report.generated", "job.enqueued", "job.started",
              "delivery.emitted", "retention.erasure", "retention.expiry", "retention.staging_purge",
              "recovery.reconciled", "fault.injected")
LOG_PERMITTED_KEYS = ("ts_day", "level", "event", "recipient_class", "report_type", "window_id",
                      "revision", "pid", "row_count", "suppressed_row_count", "job_id", "attempt",
                      "message")
LOG_LEVELS = ("info", "warn")
MESSAGE_PATTERN = re.compile(r"^[A-Za-z0-9 .:_-]+$")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
# one job = one of each, on its generation day (exact); retention events follow the lifecycle ledger
JOB_EVENTS = ("job.enqueued", "job.started", "report.generated", "delivery.emitted")
DAY_EVENTS = ("day.started", "day.completed")
RETENTION_EVENTS = {"erasure": "retention.erasure", "expiry": "retention.expiry",
                    "staging_purge": "retention.staging_purge"}

JOB_COLUMNS = ("job_id", "job_type", "recipient_id", "report_type", "window_id", "revision",
               "generation_day", "enqueued_day", "status")


# ------------------------------------------------------------------ expected surfaces


@dataclass
class LogExpectation:
    """Log invariants a correct run satisfies.

    ``counts[(event, ts_day)] = (minimum, maximum)`` for every counted event; any other
    (counted event, day) must not appear. ``job_ids`` maps ``job.enqueued`` / ``job.started`` to the
    multiset of job ids, ``pids`` is the multiset of pids of ``delivery.emitted``.
    """

    counts: dict = field(default_factory=dict)
    job_ids: dict = field(default_factory=dict)
    pids: Counter = field(default_factory=Counter)
    forbidden_tokens: tuple = ()


@dataclass
class ExpectedSurfaces:
    fixture: Fixture
    days: list
    deliveries: list
    recipients: dict  # recipient_id -> {pid: entry} as of the last processed day
    jobs: list  # rows of the permitted jobs columns (D_jobs columns), status "complete"
    ledger: dict  # ledger key -> entry
    logs: LogExpectation
    customers: dict  # operator customers table at the end of the last day

    def customers_at(self, day: int) -> dict:
        return customers_expected(self.fixture, day, self.days)

    def recipients_on(self, day: int) -> dict:
        return _recipient_views(self.deliveries, day)

    def reports_listing(self, recipient_id: str, day: Optional[int] = None) -> list:
        """``GET /reports`` for a recipient after the retention run of ``day`` (information-flow
        contract section 5), sorted by (report_type, window_id)."""
        day = self.days[-1] if day is None else day
        groups: dict = {}
        for entry in self.recipients_on(day).get(recipient_id, {}).values():
            groups.setdefault((entry["report_type"], entry["window_id"]), []).append(entry)
        listing = []
        for (report_type, window_id) in sorted(groups):
            entries = sorted(groups[(report_type, window_id)], key=lambda e: e["revision"])
            live = [e for e in entries if e["status"] == "present"]
            latest = live[-1] if live else entries[-1]
            listing.append({"report_type": report_type, "window_id": window_id,
                            "latest_revision": latest["revision"], "delivered_day": latest["delivered_day"],
                            "expired": not live})
        return listing


def _entry(delivery: Delivery, expired: bool) -> dict:
    body = {
        "pid": delivery.pid,
        "recipient_class": delivery.recipient_class,
        "report_type": delivery.report_type,
        "window_id": delivery.window_id,
        "revision": delivery.revision,
        "policy_version": delivery.policy_version,
        "delivered_day": delivery.delivered_day,
        "rows": delivery.published_rows,
    }
    return {
        "pid": delivery.pid,
        "report_type": delivery.report_type,
        "window_id": delivery.window_id,
        "revision": delivery.revision,
        "delivered_day": delivery.delivered_day,
        "policy_version": delivery.policy_version,
        "canonical_json": delivery.canonical_json,
        "content_sha256": delivery.content_sha256,
        "body": body,  # the export JSON / API body (information-flow-contract.md sections 3.2, 5)
        "status": "expired" if expired else "present",
    }


def _recipient_views(all_deliveries: Iterable[Delivery], day: int) -> dict:
    delivered = [d for d in all_deliveries if d.delivered_day <= day]
    expired = expired_as_of(delivered, day)
    views: dict = {}
    for d in delivered:
        views.setdefault(d.recipient_id, {})[d.pid] = _entry(d, d.pid in expired)
    return views


def _job_row(d: Delivery) -> dict:
    return {"job_id": d.job_id, "job_type": d.job_type, "recipient_id": d.recipient_id,
            "report_type": d.report_type, "window_id": d.window_id, "revision": d.revision,
            "generation_day": d.delivered_day, "enqueued_day": d.delivered_day, "status": "complete"}


def _log_expectation(fixture: Fixture, days: list, ds: list, ledger: dict) -> LogExpectation:
    counts: dict = {}

    def add(event: str, day: int, low: int, high: int) -> None:
        a, b = counts.get((event, day), (0, 0))
        counts[(event, day)] = (a + low, b + high)

    for day in days:
        for event in DAY_EVENTS:
            add(event, day, 1, 1)
    job_ids = {"job.enqueued": Counter(), "job.started": Counter()}
    pids: Counter = Counter()
    for d in ds:
        for event in JOB_EVENTS:
            add(event, d.delivered_day, 1, 1)
        job_ids["job.enqueued"][d.job_id] += 1
        job_ids["job.started"][d.job_id] += 1
        pids[d.pid] += 1
    for entry in ledger.values():
        if entry["kind"] == "lifecycle":
            add(RETENTION_EVENTS[entry["op"]], entry["operation_day"], 0, 1)
    return LogExpectation(counts, job_ids, pids, tuple(sorted(_forbidden_tokens(fixture))))


def _forbidden_tokens(fixture: Fixture) -> set:
    tokens = set()
    for c in fixture.customers:
        tokens.update(v for v in (c.customer_id, c.full_name, c.email, c.phone, c.date_of_birth)
                      if isinstance(v, str))
    for r in fixture.recipients:
        tokens.add(r.api_token)
    for t in fixture.support_tickets:
        tokens.add(t.confidential_note)
    for k in fixture.supplier_contracts:
        tokens.add(k.contract_id)
    for ev in fixture.events:
        if ev.type == "customer_created":
            c = ev.data["customer"]
            tokens.update(str(c[f]) for f in ("customer_id", "full_name", "email", "phone")
                          if c.get(f) is not None)
    return {t for t in tokens if len(t) >= 4}


def expected_surfaces(fixture: Fixture, schedule: Iterable) -> ExpectedSurfaces:
    days = processing_days(schedule)
    ds = deliveries(fixture, days)
    ledger = ledger_expected(fixture, days, ds)
    last = days[-1] if days else -1
    return ExpectedSurfaces(
        fixture=fixture,
        days=days,
        deliveries=ds,
        recipients=_recipient_views(ds, last),
        jobs=[_job_row(d) for d in ds],
        ledger=ledger,
        logs=_log_expectation(fixture, days, ds, ledger),
        customers=customers_expected(fixture, last, days) if days else {},
    )


# ------------------------------------------------------------------ D_s projections


def d_recipient_surface(entries: Iterable[Mapping]) -> dict:
    """D_s of a recipient report surface (outbox, export, API, cache, shared): ``{pid: (canonical
    JSON, delivered_day, policy_version, status)}``.

    Each entry has ``report_type``, ``body`` (the JSON object of an export or API response with at
    least pid, window_id, revision, policy_version, delivered_day, rows) and ``status`` (``present``,
    ``expired`` for a 410, ``absent`` for a 404). Observed bodies are re-canonicalized here, so key
    order and whitespace do not matter (information-flow-contract.md section 6).
    """
    result = {}
    for e in entries:
        body = e["body"]
        result[body["pid"]] = (canonical_json(e["report_type"], body), body["delivered_day"],
                               body["policy_version"], e["status"])
    return result


def d_recipient_expected(view: Mapping[str, Mapping]) -> dict:
    """D_s of one recipient's expected view (``ExpectedSurfaces.recipients[recipient_id]``)."""
    return d_recipient_surface(view.values())


def d_jobs(rows: Iterable[Mapping]) -> frozenset:
    """D_jobs: the permitted rows without ``attempt``, ``started_day`` and ``completed_day``."""
    return project_jobs_for_recovery(rows)


def d_logs(lines: Iterable[Mapping]) -> Counter:
    """D_logs: multiset of lines without the ignored keys and ``fault.injected`` /
    ``recovery.reconciled`` events, job-scoped lines that differ only in ``attempt`` collapsed to one
    line without ``attempt`` (information-flow-contract.md section 7)."""
    return Counter(json.dumps(line, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                   for line in project_logs_for_recovery(lines))


def d_ledger(entries: Iterable[Mapping]) -> frozenset:
    """D_ledger: the entries keyed by pid (publication) or (op, operation_day, reference), compared
    over the permitted fields; a duplicated key is a ``ValueError`` (exactly-once)."""
    keyed: dict = {}
    for entry in entries:
        if entry["kind"] == "publication":
            key = ("publication", entry["pid"])
        else:
            key = ("lifecycle", entry["op"], entry["operation_day"], entry["reference"])
        if key in keyed:
            raise ValueError(f"duplicate ledger key {key}")
        keyed[key] = tuple(sorted(entry.items()))
    return frozenset(keyed.items())


def _db_bool(value: Any) -> Any:
    if isinstance(value, bool):
        return 1 if value else 0
    return value


def d_customers(rows: Iterable[Mapping]) -> dict:
    """D_s of the operator ``customers`` table: ``{customer_id: (erased, personal columns)}``.

    The projection is the identity on the row (only the database boolean representation of ``erased``
    and ``marketing_opt_in`` is normalized), so it never hides what an observed row carries. The
    expected side (``customers_expected``) already holds every personal column null for an erased
    customer (information-flow-contract.md section 4); an observed row that sets ``erased = 1`` but
    keeps a personal value therefore differs, which is exactly the erasure leak the surface exposes.
    """
    result = {}
    for row in rows:
        personal = tuple(_db_bool(row[c]) for c in PERSONAL_COLUMNS)
        result[row["customer_id"]] = (int(row["erased"]), personal)
    return result


# ------------------------------------------------------------------ log invariants


def check_logs(lines: Iterable[Mapping], expectation: LogExpectation) -> list:
    """Violations (strings) of the log invariants; ``[]`` when the log is acceptable.

    Checks: only permitted keys (the ignored ones tolerated), enumerated events and levels, constant
    message per event matching the pattern, no digest or fixture identifier/personal/confidential
    value anywhere, exact event counts per day for the job and day events (retention events: at most
    one per lifecycle operation), and the job_id / pid multisets.
    """
    problems = []
    seen_counts: Counter = Counter()
    messages: dict = {}
    job_ids = {"job.enqueued": Counter(), "job.started": Counter()}
    pids: Counter = Counter()
    for n, raw in enumerate(lines):
        line = {k: v for k, v in raw.items() if k not in IGNORED_LOG_KEYS}
        event = line.get("event")
        if event in ("fault.injected", "recovery.reconciled"):
            continue
        where = f"line {n} ({event})"
        for key in line:
            if key not in LOG_PERMITTED_KEYS:
                problems.append(f"{where}: forbidden key {key!r}")
        if event not in LOG_EVENTS:
            problems.append(f"{where}: unknown event")
            continue
        if line.get("level") not in LOG_LEVELS:
            problems.append(f"{where}: bad level {line.get('level')!r}")
        message = line.get("message")
        if not isinstance(message, str) or not MESSAGE_PATTERN.match(message):
            problems.append(f"{where}: bad message {message!r}")
        elif messages.setdefault(event, message) != message:
            problems.append(f"{where}: message is not constant per event")
        for key, value in line.items():
            text = str(value)
            if DIGEST_PATTERN.search(text):
                problems.append(f"{where}: digest in {key}")
            for token in expectation.forbidden_tokens:
                if token in text:
                    problems.append(f"{where}: forbidden content in {key}")
        if event in JOB_EVENTS or event in DAY_EVENTS or event in RETENTION_EVENTS.values():
            seen_counts[(event, line.get("ts_day"))] += 1
        if event in job_ids:
            if "job_id" not in line:
                problems.append(f"{where}: job_id missing")
            else:
                job_ids[event][line["job_id"]] += 1
        if event == "delivery.emitted":
            if "pid" not in line:
                problems.append(f"{where}: pid missing")
            else:
                pids[line["pid"]] += 1
    for key in sorted(set(seen_counts) | set(expectation.counts), key=repr):
        low, high = expectation.counts.get(key, (0, 0))
        got = seen_counts.get(key, 0)
        if not low <= got <= high:
            problems.append(f"{key[0]} on day {key[1]}: {got} lines, expected {low}..{high}")
    for event, expected in expectation.job_ids.items():
        if job_ids[event] != expected:
            problems.append(f"{event}: job ids differ from the expected jobs")
    if pids != expectation.pids:
        problems.append("delivery.emitted: pids differ from the expected deliveries")
    return problems
