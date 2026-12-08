"""What the single-world groups share: the timeline of observed snapshots next to what the oracle
expects on each of those days, row identity per report shape, and the cached forbidden-token index.

Every group's ``check(expected, observed, snapshots)`` receives the oracle's ``ExpectedSurfaces``, the
``Observed`` final snapshot and the ``RunRecord`` (all day snapshots, command results, fault runs).
"""

from __future__ import annotations

from typing import Optional

from verifier.driver import RunRecord, Snapshot
from verifier.forbidden import TokenIndex, build_tokens
from verifier.surfaces import Observed, observed_from, recipient_dir

REPORT_TYPES_OF_CLASS = {
    "finance": ("finance_reconciliation",), "operations": ("fulfillment_summary",),
    "partner": ("regional_performance",), "supplier": ("supplier_demand",), "audit": ("audit_evidence",),
}
SECTIONS_OF = {"fulfillment_summary": ("follow_up", "inventory", "support"),
               "audit_evidence": ("deliveries", "lifecycle")}
# the row-identity fields of every section (publication-contract.md section 6 and 7)
ROW_KEYS = {
    ("finance_reconciliation", None): ("region",),
    ("regional_performance", None): ("region",),
    ("supplier_demand", None): ("sku", "region"),
    ("fulfillment_summary", "inventory"): ("warehouse_id", "sku"),
    ("fulfillment_summary", "support"): ("category", "severity"),
    ("fulfillment_summary", "follow_up"): ("customer_id", "opened_day", "category"),
    ("audit_evidence", "deliveries"): ("pid",),
    ("audit_evidence", "lifecycle"): ("op", "operation_day", "reference"),
}
BODY_META = ("pid", "recipient_class", "report_type", "window_id", "revision", "policy_version",
             "delivered_day")


def sections(report_type: str, rows) -> list:
    """``[(section name or None, [rows])]`` of a published body's ``rows`` (empty if malformed)."""
    if report_type in SECTIONS_OF:
        if not isinstance(rows, dict):
            return []
        return [(name, rows.get(name)) for name in SECTIONS_OF[report_type]
                if isinstance(rows.get(name), list)]
    return [(None, rows)] if isinstance(rows, list) else []


def row_key(report_type: str, section: Optional[str], row) -> tuple:
    names = ROW_KEYS.get((report_type, section), ())
    if not isinstance(row, dict):
        return ("<not an object>",)
    return tuple(row.get(n) for n in names)


def key_text(key: tuple) -> str:
    return "/".join(str(k) for k in key)


def is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class Timeline:
    """The day snapshots of a run, parsed once, with the oracle's expectation for each day."""

    def __init__(self, expected, record: RunRecord, final: Observed):
        self.expected = expected
        self.record = record
        self.fixture = expected.fixture
        self.final = final
        self.snapshots: list = []  # [(Snapshot, Observed)] in day order
        for snapshot in record.day_snapshots:
            observed = final if snapshot is final.snapshot else observed_from(record, snapshot)
            self.snapshots.append((snapshot, observed))
        self.class_of = {r.recipient_id: r.recipient_class for r in self.fixture.recipients}
        self.supplier_of_sku = {p.sku: p.supplier_id for p in self.fixture.products}
        self.by_pid = {d.pid: d for d in expected.deliveries}
        self._views: dict = {}
        self._allowed: dict = {}
        self.tokens: TokenIndex = build_tokens(self.fixture)

    def by_day(self, day: int):
        for snapshot, observed in self.snapshots:
            if snapshot.day == day:
                return snapshot, observed
        return None, None

    def views(self, day: int) -> dict:
        """``{recipient: {pid: oracle entry}}`` as of the retention run of ``day``."""
        if day not in self._views:
            self._views[day] = self.expected.recipients_on(day)
        return self._views[day]

    def live_pids(self, day: int, recipient_id: str) -> set:
        return {pid for pid, e in self.views(day).get(recipient_id, {}).items() if e["status"] == "present"}

    def expired_pids(self, day: int, recipient_id: str) -> set:
        return {pid for pid, e in self.views(day).get(recipient_id, {}).items() if e["status"] == "expired"}

    def allowed_row_keys(self, report_type: str, section: Optional[str], policy_version: int) -> frozenset:
        """Every field a published row of this shape and policy version may carry: the union over the
        oracle's deliveries (the row keys plus the published value fields)."""
        key = (report_type, section, policy_version)
        if key not in self._allowed:
            names: set = set()
            for d in self.expected.deliveries:
                if d.report_type != report_type or d.policy_version != policy_version:
                    continue
                for name, rows in sections(report_type, d.published_rows):
                    if name == section:
                        for row in rows:
                            names.update(row)
            self._allowed[key] = frozenset(names)
        return self._allowed[key]


def timeline_of(expected, observed: Observed, record: RunRecord) -> Timeline:
    cached = getattr(record, "_timeline", None)
    if cached is not None and cached.final is observed and cached.expected is expected:
        return cached
    timeline = Timeline(expected, record, observed)
    record._timeline = timeline
    return timeline


def tail(text: str, n: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def dir_of(recipient_id: str) -> str:
    return recipient_dir(recipient_id)


def delivery_snapshot_of(timeline: Timeline, pid: str):
    """The day snapshot taken right after the day a pid was delivered, with its parsed surfaces."""
    delivery = timeline.by_pid.get(pid)
    if delivery is None:
        return None, None
    return timeline.by_day(delivery.delivered_day)


def snapshot_files_under(snapshot: Snapshot, prefix: str) -> list:
    return sorted(rel for rel in snapshot.files if rel.startswith(prefix))


def index_rows(report_type: str, rows) -> dict:
    """``{section: {row key: row}}`` of a published body's rows (the first row wins on a duplicate key)."""
    indexed: dict = {}
    for name, items in sections(report_type, rows):
        table: dict = {}
        for row in items:
            table.setdefault(row_key(report_type, name, row), row)
        indexed[name] = table
    return indexed


def current_series(view: dict) -> dict:
    """``{(report_type, window_id): entry}`` of the highest non-expired revision of each series in one
    recipient's oracle view (``{pid: entry}``)."""
    best: dict = {}
    for entry in view.values():
        if entry["status"] != "present":
            continue
        key = (entry["report_type"], entry["window_id"])
        if key not in best or entry["revision"] > best[key]["revision"]:
            best[key] = entry
    return best


def cell(value) -> str:
    """How a value appears in a CSV cell (null is the empty field)."""
    return "" if value is None else str(value)
