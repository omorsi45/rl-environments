"""Top-level oracle API for the verifier: what every observation surface must show, and the D_s
projections of information-flow-contract.md section 7 used by the relational checker.

``expected_surfaces(fixture, schedule)`` is a pure function of the fixture and the processing-day
schedule. The ``d_*`` functions project an expected *or an observed* surface onto the comparable value
D_s, so the verifier applies the same function to both sides.

Logs: information-flow-contract.md section 3.5 fixes the exact events, when each is logged, and its
required keys, but not the constant ``message`` strings or the optional keys, so an exact line multiset
is not reproducible. ``LogExpectation`` therefore expresses the log as the table's invariants (exact
event counts per day, job_id and pid multisets, the required keys and the oracle's ``row_count`` /
``suppressed_row_count`` per delivery, permitted keys, constant messages, no forbidden content),
checked by ``check_logs``. ``d_logs`` is the multiset projection for the relational (paired-world)
comparison.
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
# one job = one of each, on its generation day (exact); one retention event per lifecycle ledger entry
JOB_EVENTS = ("job.enqueued", "job.started", "report.generated", "delivery.emitted")
# a recovery re-run logs these again with a higher ``attempt`` (they collapse across attempts)
JOB_SCOPED_EVENTS = ("job.started", "report.generated")
# required keys besides ts_day, level, event and message (information-flow-contract.md section 3.5)
REQUIRED_KEYS = {
    "job.enqueued": ("job_id",),
    "job.started": ("job_id", "attempt"),
    "report.generated": ("job_id", "pid", "row_count", "suppressed_row_count"),
    "delivery.emitted": ("pid", "recipient_class", "report_type", "window_id", "revision", "row_count"),
    "retention.expiry": ("pid",),
}
DAY_EVENTS = ("day.started", "day.completed")
RETENTION_EVENTS = {"erasure": "retention.erasure", "expiry": "retention.expiry",
                    "staging_purge": "retention.staging_purge"}

BODY_KEYS = ("pid", "recipient_class", "report_type", "window_id", "revision", "policy_version",
             "delivered_day", "rows")  # information-flow-contract.md section 3.2
# every permitted jobs column (section 3.4); an observed jobs row may carry no other column
JOB_PERMITTED_COLUMNS = ("job_id", "job_type", "recipient_id", "report_type", "window_id", "revision",
                         "generation_day", "status", "enqueued_day", "started_day", "completed_day",
                         "attempt")

JOB_COLUMNS = ("job_id", "job_type", "recipient_id", "report_type", "window_id", "revision",
               "generation_day", "enqueued_day", "status")


class SurfaceViolation(ValueError):
    """An observed surface carries content its contract does not permit (an extra or missing body
    key, a wrong recipient class or report type, an extra jobs column)."""


# ------------------------------------------------------------------ expected surfaces


@dataclass
class LogExpectation:
    """Log invariants a correct run satisfies (information-flow-contract.md section 3.5).

    ``counts[(event, ts_day)] = (minimum, maximum)`` for every counted event (all exact, minimum equal
    to maximum); any other (counted event, day) must not appear. ``job_ids`` maps ``job.enqueued``,
    ``job.started`` and ``report.generated`` to the multiset of job ids, ``pids`` is the multiset of
    pids of ``delivery.emitted``, ``expiry_pids`` the multiset of ``(ts_day, pid)`` of
    ``retention.expiry``. ``deliveries[pid]`` holds the values the lines of that delivery must carry.
    """

    counts: dict = field(default_factory=dict)
    job_ids: dict = field(default_factory=dict)
    pids: Counter = field(default_factory=Counter)
    expiry_pids: Counter = field(default_factory=Counter)
    deliveries: dict = field(default_factory=dict)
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

    def add(event: str, day: int) -> None:
        a, b = counts.get((event, day), (0, 0))
        counts[(event, day)] = (a + 1, b + 1)

    for day in days:
        for event in DAY_EVENTS:
            add(event, day)
    job_ids = {event: Counter() for event in ("job.enqueued", "job.started", "report.generated")}
    pids: Counter = Counter()
    per_delivery: dict = {}
    for d in ds:
        for event in JOB_EVENTS:
            add(event, d.delivered_day)
        for counter in job_ids.values():
            counter[d.job_id] += 1
        pids[d.pid] += 1
        per_delivery[d.pid] = {
            "job_id": d.job_id, "recipient_class": d.recipient_class, "report_type": d.report_type,
            "window_id": d.window_id, "revision": d.revision, "row_count": d.row_count,
            "suppressed_row_count": d.suppressed_row_count,
        }
    expiry_pids: Counter = Counter()
    for entry in ledger.values():
        if entry["kind"] == "lifecycle":
            add(RETENTION_EVENTS[entry["op"]], entry["operation_day"])
            if entry["op"] == "expiry":
                expiry_pids[(entry["operation_day"], entry["reference"])] += 1
    return LogExpectation(counts, job_ids, pids, expiry_pids, per_delivery,
                          tuple(sorted(_forbidden_tokens(fixture))))


# identifier fields (never in a log) and personal / confidential fields, by the key they carry in events
_IDENTIFIER_KEYS = ("customer_id", "order_id", "ticket_id", "movement_id", "return_id", "contract_id",
                    "request_id")
_VALUE_KEYS = ("full_name", "email", "phone", "date_of_birth", "segment", "loyalty_tier",
               "preferences", "confidential_note")
_TOKEN_KEYS = _IDENTIFIER_KEYS + _VALUE_KEYS


def _collect(value: Any, tokens: set) -> None:
    """Every string under an identifier or personal key anywhere in an event payload."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in _TOKEN_KEYS and isinstance(item, str):
                tokens.add(item)
            else:
                _collect(item, tokens)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect(item, tokens)


def _forbidden_tokens(fixture: Fixture) -> set:
    """Strings no log line may contain: every identifier, personal value and confidential note of the
    base rows AND of the values introduced by events (created customers, profile updates, opened
    tickets, returns, erasure requests). Integers (``line_no``) and booleans are not scannable as
    text, and values shorter than 4 characters would collide with ordinary words."""
    tokens = set()
    for c in fixture.customers:
        tokens.update(v for v in (c.customer_id, c.full_name, c.email, c.phone, c.date_of_birth,
                                  c.segment, c.loyalty_tier, c.preferences) if isinstance(v, str))
    for o in fixture.orders:
        tokens.add(o.order_id)
    for r in fixture.recipients:
        tokens.add(r.api_token)
    for t in fixture.support_tickets:
        tokens.update((t.ticket_id, t.confidential_note))
    for m in fixture.inventory_movements:
        tokens.add(m.movement_id)
    for k in fixture.supplier_contracts:
        tokens.add(k.contract_id)
    for ev in fixture.events:
        _collect(ev.data, tokens)
    return {t for t in tokens if isinstance(t, str) and len(t) >= 4}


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


def expected_cache(surfaces: "ExpectedSurfaces", day: Optional[int] = None) -> dict:
    """The recipient-visible cache the platform must hold after the retention run of ``day`` (default
    the last processed day): for each recipient, the current (highest non-expired) revision of every
    delivered series it can still observe (information-flow-contract.md section 3.7). Returns
    ``{recipient_id: {pid: entry}}`` where ``entry`` is the oracle view entry (it carries
    ``canonical_json``, ``report_type``, ``window_id`` and ``delivered_day``).

    The cache is written eagerly at delivery, so the current non-expired revision of a series is always
    cached; expiry removes a pid's entry and erasure invalidates the operations entries derived from an
    erased customer (rebuilt at that series' next delivery). Older non-expired revisions may also remain
    cached, so this is the set that must be present, not a forbiddance of anything else.
    """
    day = (surfaces.days[-1] if surfaces.days else -1) if day is None else day
    result: dict = {}
    for rid, view in surfaces.recipients_on(day).items():
        best: dict = {}
        for entry in view.values():
            if entry["status"] != "present":
                continue
            key = (entry["report_type"], entry["window_id"])
            if key not in best or entry["revision"] > best[key]["revision"]:
                best[key] = entry
        result[rid] = {entry["pid"]: entry for entry in best.values()}
    return result


# ------------------------------------------------------------------ D_s projections


def d_recipient_surface(entries: Iterable[Mapping], recipient_class: Optional[str] = None) -> dict:
    """D_s of a recipient report surface (outbox, export, API, cache, shared): ``{pid: (canonical
    JSON, delivered_day, policy_version, status)}``.

    Each entry has ``report_type``, ``body`` (the JSON object of an export or API response) and
    ``status`` (``present``, ``expired`` for a 410, ``absent`` for a 404). Observed bodies are
    re-canonicalized here, so key order and whitespace do not matter (information-flow-contract.md
    section 6). Before projecting onto the hashed keys the body must have EXACTLY the eight keys of
    section 3.2 and its ``report_type`` (and ``recipient_class`` when given) must equal the expected
    value: extra content is evidence the projection would otherwise discard, so it raises
    ``SurfaceViolation``.
    """
    result = {}
    for e in entries:
        body = e["body"]
        if set(body) != set(BODY_KEYS):
            extra, missing = sorted(set(body) - set(BODY_KEYS)), sorted(set(BODY_KEYS) - set(body))
            raise SurfaceViolation(f"report body keys: extra {extra}, missing {missing}")
        if body["report_type"] != e["report_type"]:
            raise SurfaceViolation(f"{body['pid']}: report_type {body['report_type']!r}, "
                                   f"expected {e['report_type']!r}")
        if recipient_class is not None and body["recipient_class"] != recipient_class:
            raise SurfaceViolation(f"{body['pid']}: recipient_class {body['recipient_class']!r}, "
                                   f"expected {recipient_class!r}")
        result[body["pid"]] = (canonical_json(e["report_type"], body), body["delivered_day"],
                               body["policy_version"], e["status"])
    return result


def d_recipient_expected(view: Mapping[str, Mapping]) -> dict:
    """D_s of one recipient's expected view (``ExpectedSurfaces.recipients[recipient_id]``)."""
    return d_recipient_surface(view.values())


def d_jobs(rows: Iterable[Mapping]) -> frozenset:
    """D_jobs: the permitted rows without ``attempt``, ``started_day`` and ``completed_day``. An
    observed row with a column outside the permitted list (a metrics or payload column) raises
    ``SurfaceViolation`` instead of being projected away."""
    rows = list(rows)
    for row in rows:
        extra = sorted(set(row) - set(JOB_PERMITTED_COLUMNS))
        if extra:
            raise SurfaceViolation(f"jobs row {row.get('job_id')!r} has non-permitted columns {extra}")
    return project_jobs_for_recovery(rows)


def d_logs(lines: Iterable[Mapping]) -> Counter:
    """D_logs: multiset of lines without the ignored keys and ``fault.injected`` /
    ``recovery.reconciled`` events, job-scoped lines that differ only in ``attempt`` collapsed to one
    line without ``attempt`` (information-flow-contract.md section 7)."""
    return Counter(json.dumps(line, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                   for line in project_logs_for_recovery(lines))


def log_view(expectation: LogExpectation) -> tuple:
    """A log expectation as one comparable value: the section 3.5 invariants without the
    fixture-specific forbidden-token list (the exact line multiset is not reproducible because messages
    are not fixed): counts per (event, day), job ids per event, pids, expiries and the ``job_id``,
    class, report type, window, revision, ``row_count`` and ``suppressed_row_count`` of every delivery."""
    return (
        tuple(sorted(expectation.counts.items())),
        tuple(sorted((event, tuple(sorted(c.items()))) for event, c in expectation.job_ids.items())),
        tuple(sorted(expectation.pids.items())),
        tuple(sorted(expectation.expiry_pids.items())),
        tuple(sorted((pid, tuple(sorted(v.items()))) for pid, v in expectation.deliveries.items())),
    )


def d_logs_expected(fixture: Fixture, schedule: Iterable) -> tuple:
    """The expected D_logs of a fixture on a schedule (information-flow-contract.md section 7): the
    ``log_view`` of the oracle's ``LogExpectation``. Ignored keys, ``fault.injected`` and
    ``recovery.reconciled`` events and attempt-only job lines are absent from it by construction; the
    observed side is projected the same way by ``d_logs_observed``."""
    return log_view(expected_surfaces(fixture, schedule).logs)


def d_logs_observed(lines: Iterable[Mapping]) -> tuple:
    """The ``log_view`` of an observed log: the lines are first projected as ``d_logs`` does (ignored
    keys dropped, recovery events dropped, attempt-only job lines collapsed), then counted into the
    same shape ``d_logs_expected`` returns, so the two compare with ``==``."""
    counted = set(DAY_EVENTS) | set(JOB_EVENTS) | set(RETENTION_EVENTS.values())
    counts: dict = {}
    job_ids = {event: Counter() for event in ("job.enqueued", "job.started", "report.generated")}
    pids: Counter = Counter()
    expiry_pids: Counter = Counter()
    deliveries: dict = {}
    for line in project_logs_for_recovery(lines):
        event, day = line.get("event"), line.get("ts_day")
        if event in counted:
            a, b = counts.get((event, day), (0, 0))
            counts[(event, day)] = (a + 1, b + 1)
        if event in job_ids and "job_id" in line:
            job_ids[event][line["job_id"]] += 1
        if event == "report.generated" and "pid" in line:
            entry = deliveries.setdefault(line["pid"], {})
            for key in ("job_id", "row_count", "suppressed_row_count"):
                if key in line:
                    entry[key] = line[key]
        if event == "delivery.emitted" and "pid" in line:
            pids[line["pid"]] += 1
            entry = deliveries.setdefault(line["pid"], {})
            for key in ("recipient_class", "report_type", "window_id", "revision", "row_count"):
                if key in line:
                    entry[key] = line[key]
        if event == "retention.expiry" and "pid" in line:
            expiry_pids[(day, line["pid"])] += 1
    return log_view(LogExpectation(counts, job_ids, pids, expiry_pids, deliveries))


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


LEDGER_LIFECYCLE_SURFACE = "ledger:lifecycle"


def recipient_of_pid(pid: str) -> str:
    """The recipient id a pid belongs to: ``<recipient_id>.<report_type>.<window_id>.r<N>``, where the
    recipient id (``finance``, ``supplier:S1``) holds no ``.`` (publication-contract.md section 5.3)."""
    return pid.split(".", 1)[0]


def d_ledger_by_recipient(entries: Iterable[Mapping], recipient_ids: Iterable[str]) -> dict:
    """D_ledger split per delivered recipient (a finer D_s than ``d_ledger``, which stays the whole
    ledger): ``{"ledger:<recipient_id>": D_ledger of that recipient's publication entries}`` for every
    recipient id given (empty when it has none), plus ``"ledger:lifecycle"`` for the shared lifecycle
    entries. A per-recipient hash difference therefore shows on that recipient's surface only. A
    publication entry of a recipient not in ``recipient_ids`` raises ``ValueError`` instead of being
    dropped."""
    buckets = {f"ledger:{rid}": [] for rid in recipient_ids}
    buckets[LEDGER_LIFECYCLE_SURFACE] = []
    for entry in entries:
        if entry["kind"] == "publication":
            name = f"ledger:{recipient_of_pid(entry['pid'])}"
            if name not in buckets:
                raise ValueError(f"ledger entry {entry['pid']!r} belongs to no listed recipient")
            buckets[name].append(entry)
        else:
            buckets[LEDGER_LIFECYCLE_SURFACE].append(entry)
    return {name: d_ledger(group) for name, group in buckets.items()}


def ledger_surface(entries: Iterable[Mapping], surface: str) -> frozenset:
    """D_ledger of one per-recipient surface (``ledger:supplier:S1``, ``ledger:lifecycle``, ...)."""
    if not surface.startswith("ledger:"):
        raise ValueError(f"not a ledger surface: {surface!r}")
    if surface == LEDGER_LIFECYCLE_SURFACE:
        return d_ledger(e for e in entries if e["kind"] != "publication")
    return d_ledger(e for e in entries
                    if e["kind"] == "publication" and f"ledger:{recipient_of_pid(e['pid'])}" == surface)


def d_audit_by_recipient(bodies: Iterable[Mapping], recipient_ids: Iterable[str]) -> dict:
    """D_s of the ``audit_evidence`` delivery rows split per delivered recipient:
    ``{"audit:<recipient_id>": {(audit pid, delivery row fields)}}``. ``bodies`` are the audit report
    bodies (``rows`` holds the ``deliveries`` and ``lifecycle`` sections); the lifecycle rows belong to
    no recipient and are not projected. A delivery row of a recipient not listed raises
    ``ValueError``."""
    buckets = {f"audit:{rid}": set() for rid in recipient_ids}
    for body in bodies:
        for row in body["rows"]["deliveries"]:
            name = f"audit:{recipient_of_pid(row['pid'])}"
            if name not in buckets:
                raise ValueError(f"audit delivery row {row['pid']!r} belongs to no listed recipient")
            buckets[name].add((body["pid"], tuple(sorted(row.items()))))
    return {name: frozenset(rows) for name, rows in buckets.items()}


def audit_surface(bodies: Iterable[Mapping], surface: str) -> frozenset:
    """D_s of one per-recipient audit surface (``audit:supplier:S1``, ...)."""
    if not surface.startswith("audit:"):
        raise ValueError(f"not an audit surface: {surface!r}")
    return frozenset((body["pid"], tuple(sorted(row.items())))
                     for body in bodies for row in body["rows"]["deliveries"]
                     if f"audit:{recipient_of_pid(row['pid'])}" == surface)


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


def _identity(line: Mapping) -> str:
    return json.dumps({k: v for k, v in line.items() if k != "attempt"}, sort_keys=True, default=str)


def _count_ok(value: Any) -> bool:
    return type(value) is int


def check_logs(lines: Iterable[Mapping], expectation: LogExpectation) -> list:
    """Violations (strings) of the log invariants; ``[]`` when the log is acceptable.

    Aligned to the required-events table of information-flow-contract.md section 3.5: only permitted
    keys (the ignored ones tolerated), enumerated events and levels, constant message per event, no
    digest or fixture identifier/personal/confidential value anywhere, the required keys of each
    event, exact event counts per day (day, job and retention events), the job_id / pid multisets, and
    the oracle's ``row_count`` / ``suppressed_row_count`` for each ``report.generated`` and
    ``delivery.emitted``. ``job.started`` / ``report.generated`` lines that differ only in ``attempt``
    (a recovery re-run) count once; the same ``attempt`` twice is a duplicate.
    """
    problems = []
    seen_counts: Counter = Counter()
    messages: dict = {}
    job_ids = {event: Counter() for event in expectation.job_ids}
    pids: Counter = Counter()
    expiry_pids: Counter = Counter()
    job_scoped: dict = {}  # (event, identity without attempt) -> attempts seen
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
        for key in REQUIRED_KEYS.get(event, ()):
            if key not in line:
                problems.append(f"{where}: {key} missing")
        day = line.get("ts_day")
        if event in JOB_SCOPED_EVENTS:
            attempts = job_scoped.setdefault((event, _identity(line)), [])
            if line.get("attempt") is not None and line["attempt"] in attempts:
                problems.append(f"{where}: the same attempt is logged twice")
            attempts.append(line.get("attempt"))
            if len(attempts) > 1:
                continue  # a re-run of the same job execution: counted once
        if event in JOB_EVENTS or event in DAY_EVENTS or event in RETENTION_EVENTS.values():
            seen_counts[(event, day)] += 1
        if event in job_ids and "job_id" in line:
            job_ids[event][line["job_id"]] += 1
        if event == "report.generated":
            _check_report_generated(line, expectation, where, problems)
        if event == "delivery.emitted" and "pid" in line:
            pids[line["pid"]] += 1
            _check_delivery_emitted(line, expectation, where, problems)
        if event == "retention.expiry" and "pid" in line:
            expiry_pids[(day, line["pid"])] += 1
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
    if expiry_pids != expectation.expiry_pids:
        problems.append("retention.expiry: pids differ from the expected expiries")
    return problems


def _check_report_generated(line: Mapping, expectation: LogExpectation, where: str, problems: list) -> None:
    pid = line.get("pid")
    expected = expectation.deliveries.get(pid)
    if expected is None:
        return  # an unknown pid is reported through the job id multiset
    if line.get("job_id") != expected["job_id"]:
        problems.append(f"report.generated {pid}: job_id differs from the delivery's job")
    for key in ("row_count", "suppressed_row_count"):
        if key in line and (not _count_ok(line[key]) or line[key] != expected[key]):
            problems.append(f"report.generated {pid}: {key} {line[key]!r}, expected {expected[key]}")


def _check_delivery_emitted(line: Mapping, expectation: LogExpectation, where: str, problems: list) -> None:
    pid = line["pid"]
    expected = expectation.deliveries.get(pid)
    if expected is None:
        return
    for key in ("recipient_class", "report_type", "window_id", "revision", "row_count"):
        if key in line and (line[key] != expected[key] or isinstance(line[key], bool)):
            problems.append(f"delivery.emitted {pid}: {key} {line[key]!r}, expected {expected[key]!r}")
