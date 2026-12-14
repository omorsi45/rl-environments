"""The delivery history a correct platform produces for a fixture and a day schedule.

Scheduler rules of processing-contract.md sections 2-3 and the revision-due rule of
publication-contract.md section 5.1: a series is first generated the day after its window closes; on
every later day it is re-evaluated *inside the scheduler* and a revision exists iff the published rows
(under that day's policy and the sticky suppressed set) differ from its latest delivery. A series whose
published rows did not change leaves no delivery, no job, no ledger entry and no log line.

Stdlib only, integer arithmetic only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

from independent_oracle.analytical_model import Window, raw_tables
from independent_oracle.canonical import canonical_json, content_sha256, sort_rows
from independent_oracle.lifecycle_checker import (
    erasure_applications,
    generation_state,
    lifecycle_ops,
    processing_days,
)
from independent_oracle.model import Fixture
from independent_oracle.publication_model import policy_for_day, publish

ALL = "ALL"
CADENCE_RANK = {"weekly": 0, "monthly": 1, "audit": 2}

# recipient class -> [(report_type, cadence), ...] (publication-contract.md section 1)
REPORTS_OF_CLASS = {
    "finance": [("finance_reconciliation", "weekly"), ("finance_reconciliation", "monthly")],
    "operations": [("fulfillment_summary", "weekly")],
    "partner": [("regional_performance", "weekly"), ("regional_performance", "monthly")],
    "supplier": [("supplier_demand", "weekly")],
    "audit": [("audit_evidence", "audit")],
}

DELIVERY_ROW_FIELDS = ("pid", "recipient_class", "report_type", "window_id", "revision",
                       "delivered_day", "policy_version", "row_count", "content_sha256")


@dataclass(frozen=True)
class Delivery:
    recipient_id: str
    recipient_class: str
    report_type: str
    window_id: str
    revision: int
    delivered_day: int  # equals the generation day: the job runs on the day it is enqueued
    policy_version: int
    published_rows: Any  # list of rows, or the sectioned dict for fulfillment_summary / audit_evidence
    content_sha256: str
    pid: str
    job_id: str
    job_type: str  # "publish" (first delivery of a series) or "revise"
    suppressed_keys: frozenset  # the sticky suppressed set of this revision
    row_count: int
    suppressed_row_count: int

    @property
    def generation_day(self) -> int:
        return self.delivered_day

    @property
    def series_key(self) -> tuple:
        return (self.recipient_id, self.report_type, self.window_id)

    def body(self) -> dict:
        return {"pid": self.pid, "policy_version": self.policy_version, "revision": self.revision,
                "rows": self.published_rows, "window_id": self.window_id}

    @property
    def canonical_json(self) -> str:
        return canonical_json(self.report_type, self.body())


@dataclass(frozen=True)
class _Spec:
    recipient_id: str
    recipient_class: str
    report_type: str
    cadence: str


def _specs(fixture: Fixture) -> list:
    specs = []
    for recipient in fixture.recipients:
        if recipient.recipient_class not in REPORTS_OF_CLASS:
            raise ValueError(f"unknown recipient class {recipient.recipient_class!r}")
        for report_type, cadence in REPORTS_OF_CLASS[recipient.recipient_class]:
            specs.append(_Spec(recipient.recipient_id, recipient.recipient_class, report_type, cadence))
    return specs


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


def _row_count(rows: Any) -> int:
    return sum(len(v) for v in rows.values()) if isinstance(rows, dict) else len(rows)


def _window_for(cadence: str, index: int) -> Window:
    return Window.week(index) if cadence == "weekly" else Window.month(index)


def _first_generation_index(cadence: str, day: int) -> Optional[int]:
    """Window index first generated on ``day``: weekly 7w+7, monthly and audit 28m+28."""
    length = 7 if cadence == "weekly" else 28
    if day >= length and day % length == 0:
        return day // length - 1
    return None


class _Rawtables:
    """Raw tables per (state, report, window), shared by every recipient and every later day with an
    unchanged effective state."""

    def __init__(self, fixture: Fixture, days: list):
        self.fixture = fixture
        self.days = days
        self.applications = erasure_applications(fixture, days)
        self.business_events = sorted(e.day for e in fixture.events
                                      if e.type != "customer_erasure_requested")
        self._states: dict = {}
        self._tables: dict = {}

    def state_key(self, day: int) -> tuple:
        n_events = sum(1 for d in self.business_events if d <= day)
        n_erased = sum(1 for a in self.applications if a.operation_day < day and a.records_affected)
        return (n_events, n_erased)

    def table(self, day: int, report_type: str, window: Window) -> Any:
        key = (self.state_key(day), report_type, window.id)
        if key not in self._tables:
            state_key = key[0]
            if state_key not in self._states:
                self._states[state_key] = generation_state(self.fixture, day, self.days,
                                                           self.applications)
            self._tables[key] = raw_tables(self._states[state_key], report_type, window)
        return self._tables[key]


def deliveries(fixture: Fixture, schedule: Iterable) -> list:
    """Every delivery of the run, in the order the worker emits them (day, then job order)."""
    days = processing_days(schedule)
    specs = _specs(fixture)
    raws = _Rawtables(fixture, days)
    out: list = []
    series: dict = {}  # (recipient_id, report_type, window_id) -> [Delivery]
    windows_of: dict = {spec: [] for spec in specs}  # spec -> window ids already generated

    for day in days:
        candidates = []
        for spec in specs:
            rank = CADENCE_RANK[spec.cadence]
            first = _first_generation_index(spec.cadence, day)
            if first is not None:
                candidates.append((rank, first, _bytes(spec.recipient_id), spec, "publish"))
            if spec.cadence != "audit":  # audit_evidence is never revised
                for window_id in windows_of[spec]:
                    candidates.append((rank, Window.parse(window_id).index,
                                       _bytes(spec.recipient_id), spec, "revise"))
        candidates.sort(key=lambda c: c[:3])

        seq = 0
        for rank, index, _rid, spec, job_type in candidates:
            window = _window_for(spec.cadence, index)
            key = (spec.recipient_id, spec.report_type, window.id)
            history = series.get(key, [])
            prior = history[-1] if history else None
            built = _build(fixture, days, raws, series, out, spec, window, day, prior)
            rows, suppressed, policy, table_rows = built
            if job_type == "revise" and rows == prior.published_rows:
                continue  # nothing observable: no job, no delivery, no ledger, no log
            revision = len(history) + 1
            pid = f"{spec.recipient_id}.{spec.report_type}.{window.id}.r{revision}"
            body = {"pid": pid, "policy_version": policy, "revision": revision, "rows": rows,
                    "window_id": window.id}
            delivery = Delivery(
                recipient_id=spec.recipient_id, recipient_class=spec.recipient_class,
                report_type=spec.report_type, window_id=window.id, revision=revision,
                delivered_day=day, policy_version=policy, published_rows=rows,
                content_sha256=content_sha256(spec.report_type, body), pid=pid,
                job_id=f"{day}.{seq}", job_type=job_type, suppressed_keys=frozenset(suppressed),
                row_count=_row_count(rows),
                suppressed_row_count=table_rows - _row_count(rows) if table_rows is not None else 0,
            )
            seq += 1
            series.setdefault(key, []).append(delivery)
            if job_type == "publish":
                windows_of[spec].append(window.id)
            out.append(delivery)
    return out


def _build(fixture, days, raws, series, out, spec, window, day, prior):
    """``(published rows, suppressed keys, policy version, raw row count)`` of one evaluation."""
    policy = policy_for_day(day)
    if spec.report_type == "audit_evidence":
        return _audit_rows(fixture, days, window, out), set(), policy, None
    table = raws.table(day, spec.report_type, window)
    if spec.report_type == "supplier_demand":
        table = table[spec.recipient_id.split(":", 1)[1]]
    sticky = prior.suppressed_keys if prior is not None else frozenset()
    cross_window = None
    if spec.report_type == "regional_performance" and window.kind == "month":
        cross_window = _weeks_absent(series, spec.recipient_id, window, table)
    rows, suppressed = publish(table, spec.report_type, policy, sticky, cross_window)
    table_rows = _row_count(table) if spec.report_type in ("supplier_demand", "regional_performance") else None
    return rows, suppressed, policy, table_rows


def _weeks_absent(series: dict, recipient_id: str, month: Window, table: list) -> list:
    """The four per-week sets (s_k input): keys of the month table absent from each constituent week's latest delivered revision."""
    universe = {r["region"] for r in table}
    absent = []
    for i in range(4):
        week_id = Window.week(4 * month.index + i).id
        history = series.get((recipient_id, "regional_performance", week_id))
        published = {r["region"] for r in history[-1].published_rows} if history else set()
        absent.append(universe - published)
    return absent


def _audit_rows(fixture: Fixture, days: list, window: Window, out: list) -> dict:
    """publication-contract.md section 7: cumulative evidence up to the month end."""
    cutoff = window.last_day
    delivered = []
    for d in out:
        if Window.parse(d.window_id).last_day <= cutoff:
            delivered.append({f: getattr(d, f) for f in DELIVERY_ROW_FIELDS})
    lifecycle = [
        {f: entry[f] for f in ("op", "operation_day", "reference", "records_affected")}
        for entry in lifecycle_ops(fixture, days, out, up_to_day=cutoff)
    ]
    return {
        "deliveries": sort_rows("audit_evidence", "deliveries", delivered),
        "lifecycle": sort_rows("audit_evidence", "lifecycle", lifecycle),
    }
