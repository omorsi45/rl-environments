"""Building the published report of one series on one generation day.

A ``Builder`` binds the effective state of the day (``Core``), a view of the delivery history and the
lifecycle operations done so far. ``build`` returns the published rows, the withheld set, the policy
version and the number of rows the report would have had without suppression.
"""

from __future__ import annotations

from collections import namedtuple

from northstar_b import canon, metrics, publish
from northstar_b.windows import Window

CADENCE_RANK = {"weekly": 0, "monthly": 1, "audit": 2}
ALL = "ALL"

# recipient class -> [(report_type, cadence)] (publication-contract.md section 1)
REPORTS_OF_CLASS = {
    "finance": [("finance_reconciliation", "weekly"), ("finance_reconciliation", "monthly")],
    "operations": [("fulfillment_summary", "weekly")],
    "partner": [("regional_performance", "weekly"), ("regional_performance", "monthly")],
    "supplier": [("supplier_demand", "weekly")],
    "audit": [("audit_evidence", "audit")],
}

Spec = namedtuple("Spec", "recipient_id recipient_class report_type cadence")
Built = namedtuple("Built", "rows withheld policy suppressed_count")


def specs_for(recipients: list) -> list:
    """Every (recipient, report type, cadence) of the deployment, in recipient order."""
    out = []
    for recipient in recipients:
        for report_type, cadence in REPORTS_OF_CLASS[recipient["recipient_class"]]:
            out.append(Spec(recipient["recipient_id"], recipient["recipient_class"], report_type, cadence))
    return out


def window_of(spec: Spec, index: int) -> Window:
    return Window.week(index) if spec.cadence == "weekly" else Window.month(index)


def row_count(rows) -> int:
    return sum(len(part) for part in rows.values()) if isinstance(rows, dict) else len(rows)


class LifecycleLog:
    """The lifecycle operations done so far, as audit rows (data-lifecycle.md sections 2-4)."""

    def __init__(self, state):
        self.state = state

    def rows(self, up_to_day: int) -> list:
        out = []
        for erasure in self.state.erasures:
            out.append({"op": "erasure", "operation_day": erasure["applied_day"],
                        "reference": erasure["request_id"], "records_affected": erasure["records_affected"]})
        for pid in self.state.order:
            record = self.state.records[pid]
            if record.expired:
                out.append({"op": "expiry", "operation_day": record.expired_day, "reference": pid,
                            "records_affected": 1})
        for purge in self.state.purges:
            out.append({"op": "staging_purge", "operation_day": purge["operation_day"],
                        "reference": f"day:{purge['staged_day']}", "records_affected": purge["records_affected"]})
        return [row for row in out if row["operation_day"] <= up_to_day]


class Builder:
    def __init__(self, core, history, lifecycle: LifecycleLog):
        self.core = core
        self.history = history  # .latest(series_key) -> record with .rows / .withheld, or None
        self.lifecycle = lifecycle
        self._tables: dict = {}

    def raw(self, report_type: str, window: Window):
        key = (report_type, window.id)
        if key not in self._tables:
            if report_type == "finance_reconciliation":
                self._tables[key] = metrics.finance_table(self.core, window)
            elif report_type == "fulfillment_summary":
                self._tables[key] = metrics.fulfillment_table(self.core, window)
            elif report_type == "regional_performance":
                self._tables[key] = metrics.regional_table(self.core, window)
            elif report_type == "supplier_demand":
                self._tables[key] = metrics.supplier_tables(self.core, window)
            else:
                raise ValueError(f"no raw table for {report_type!r}")
        return self._tables[key]

    def _weeks_absent(self, spec: Spec, month: Window, table: list) -> list:
        universe = {row["region"] for row in table}
        absent = []
        for offset in range(4):
            week = Window.week(4 * month.index + offset)
            latest = self.history.latest((spec.recipient_id, spec.report_type, week.id))
            shown = {row["region"] for row in latest.rows} if latest is not None else set()
            absent.append(universe - shown)
        return absent

    def build(self, spec: Spec, window: Window, day: int, prior) -> Built:
        """``prior`` is the most recent delivery of the series (None before the first one)."""
        policy = publish.policy_version(day)
        sticky = prior.withheld if prior is not None else frozenset()
        kind = spec.report_type
        if kind == "audit_evidence":
            rows = self.audit_rows(window)
            return Built(rows, frozenset(), policy, 0)
        if kind == "finance_reconciliation":
            rows = self.raw(kind, window)
            return Built(rows, frozenset(), policy, 0)
        if kind == "fulfillment_summary":
            rows = self.raw(kind, window)
            return Built(rows, frozenset(), policy, 0)
        if kind == "regional_performance":
            table = self.raw(kind, window)
            absent = self._weeks_absent(spec, window, table) if window.kind == "month" else None
            rows, withheld = publish.publish_partner(table, policy, absent, sticky)
            return Built(rows, frozenset(withheld), policy, len(table) - len(rows))
        if kind == "supplier_demand":
            table = self.raw(kind, window)[spec.recipient_id.split(":", 1)[1]]
            rows, withheld = publish.publish_supplier(table, policy, sticky)
            return Built(rows, frozenset(withheld), policy, len(table) - len(rows))
        raise ValueError(f"unknown report type {kind!r}")

    # ------------------------------------------------------------------ audit_evidence

    def audit_rows(self, window: Window) -> dict:
        """The cumulative evidence set up to the month end (publication-contract.md section 7)."""
        cutoff = window.last
        deliveries = []
        for pid in self.history_order():
            record = self.history_record(pid)
            if Window.parse(record.window_id).last <= cutoff:
                deliveries.append({"pid": record.pid, "recipient_class": record.recipient_class,
                                   "report_type": record.report_type, "window_id": record.window_id,
                                   "revision": record.revision, "delivered_day": record.delivered_day,
                                   "policy_version": record.policy_version, "row_count": record.row_count,
                                   "content_sha256": record.content_sha256})
        deliveries.sort(key=lambda r: (r["delivered_day"], r["pid"].encode("utf-8")))
        lifecycle = self.lifecycle.rows(cutoff)
        lifecycle.sort(key=lambda r: (r["op"], r["operation_day"], r["reference"].encode("utf-8")))
        return {"deliveries": deliveries, "lifecycle": lifecycle}

    def history_order(self):
        return self.history.order

    def history_record(self, pid: str):
        return self.history.records[pid]


def make_record(spec: Spec, window: Window, revision: int, day: int, built: Built, job_id: str):
    """The delivery record (and its digest) of a built report."""
    from northstar_b.state import Record

    pid = f"{spec.recipient_id}.{spec.report_type}.{window.id}.r{revision}"
    return Record(pid=pid, recipient_id=spec.recipient_id, recipient_class=spec.recipient_class,
                  report_type=spec.report_type, window_id=window.id, revision=revision,
                  policy_version=built.policy, delivered_day=day, row_count=row_count(built.rows),
                  suppressed_row_count=built.suppressed_count,
                  content_sha256=canon.content_sha256(pid, built.policy, revision, built.rows, window.id),
                  rows=built.rows, withheld=built.withheld, job_id=job_id)
