"""Which series exist and how one report is built from the effective state (processing-contract.md
section 3, publication-contract.md sections 1, 3 and 5).

``build_report`` is the single place a published report is computed: the scheduler calls it to decide
whether a revision is due and the worker calls it to render the delivery, so both always agree.
"""

from __future__ import annotations

from collections import namedtuple
from typing import Any, Optional

from northstar import publish
from northstar.opsdb import History
from northstar.transforms import Window

# recipient class -> [(report_type, cadence)] (publication-contract.md section 1)
REPORTS_OF_CLASS = {
    "finance": (("finance_reconciliation", "weekly"), ("finance_reconciliation", "monthly")),
    "operations": (("fulfillment_summary", "weekly"),),
    "partner": (("regional_performance", "weekly"), ("regional_performance", "monthly")),
    "supplier": (("supplier_demand", "weekly"),),
    "audit": (("audit_evidence", "audit"),),
}
CADENCE_RANK = {"weekly": 0, "monthly": 1, "audit": 2}

Spec = namedtuple("Spec", "recipient_id recipient_class report_type cadence")
Built = namedtuple("Built", "rows suppressed policy table_rows")


def specs(recipients) -> list:
    out = []
    for recipient_id, recipient_class in recipients:
        if recipient_class not in REPORTS_OF_CLASS:
            raise ValueError(f"unknown recipient class {recipient_class!r}")
        for report_type, cadence in REPORTS_OF_CLASS[recipient_class]:
            out.append(Spec(recipient_id, recipient_class, report_type, cadence))
    return out


def window_of(cadence: str, index: int) -> Window:
    return Window("week" if cadence == "weekly" else "month", index)


def cadence_of_window(window_id: str) -> str:
    return "weekly" if window_id.startswith("W") else "monthly"


def first_generation_index(cadence: str, day: int) -> Optional[int]:
    """The window first generated on ``day``: weekly ``7w + 7``, monthly and audit ``28m + 28``."""
    length = 7 if cadence == "weekly" else 28
    if day >= length and day % length == 0:
        return day // length - 1
    return None


def row_count(rows: Any) -> int:
    return sum(len(v) for v in rows.values()) if isinstance(rows, dict) else len(rows)


def series_key(spec: Spec, window_id: str) -> tuple:
    return (spec.recipient_id, spec.report_type, window_id)


def weeks_absent(history: History, recipient_id: str, month: Window, table: list) -> list:
    """The four per-week sets of publication-contract.md section 3.4 step 2: the row keys of the month
    table absent from each constituent week's latest delivered revision (all keys for a week with no
    delivery)."""
    universe = {r["region"] for r in table}
    absent = []
    for i in range(4):
        week = Window("week", 4 * month.index + i)
        latest = history.latest((recipient_id, "regional_performance", week.id))
        published = {r["region"] for r in latest.rows} if latest is not None else set()
        absent.append(universe - published)
    return absent


def build_report(rt, history: History, spec: Spec, window: Window, day: int) -> Built:
    """The published rows of a metric report (anything but ``audit_evidence``) for ``window`` on the
    effective state of ``day``, under that day's policy and the sticky suppressed set carried from the
    latest delivery of the series."""
    policy = publish.policy_for_day(window.first_day)
    table = rt.raw(spec.report_type, window.id)
    if spec.report_type == "supplier_demand":
        table = table[spec.recipient_id.split(":", 1)[1]]
    prior = history.latest(series_key(spec, window.id))
    sticky = prior.suppressed if prior is not None else frozenset()
    cross_window = None
    if spec.report_type == "regional_performance" and window.kind == "month":
        cross_window = weeks_absent(history, spec.recipient_id, window, table)
    rows, suppressed = publish.publish_rows(table, spec.report_type, policy, sticky, cross_window)
    counted = spec.report_type in ("supplier_demand", "regional_performance")
    return Built(rows, suppressed, policy, row_count(table) if counted else None)
