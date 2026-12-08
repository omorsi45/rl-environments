"""From a raw metric table to the published report (publication-contract.md sections 2, 3, 5.2, 6).

Policy selection, field drops, small-count suppression (primary, complementary, cross-window) and
the sticky suppressed set. Stdlib only, integer arithmetic only.

Row keys used for suppressed sets:
    regional_performance : the region code string, ``"ALL"`` included
    supplier_demand      : the tuple ``(sku, region)``, ``region == "ALL"`` for the SKU total
"""

from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence

from independent_oracle.canonical import sort_rows

ALL = "ALL"

# publication-policy.yaml, authoritative values (a test cross-checks them against the file)
POLICY_EFFECTIVE_DAYS = ((0, 1), (35, 2))  # (effective_day, version)
K_SUPPLIER = {1: 3, 2: 5}
K_PARTNER = {1: 5, 2: 8}
PARTNER_COLUMNS = {
    1: ("region", "order_count", "net_revenue_cents", "active_customers", "avg_order_value_cents"),
    2: ("region", "order_count", "net_revenue_cents", "active_customers"),
}
SUPPLIER_COLUMNS = ("sku", "region", "units_sold", "units_returned", "net_units")


def policy_for_day(day: int) -> int:
    """The version with the greatest ``effective_day <= day`` (publication-contract.md section 2)."""
    if day < 0:
        raise ValueError(f"negative day {day}")
    version = None
    for effective_day, v in POLICY_EFFECTIVE_DAYS:
        if effective_day <= day:
            version = v
    return version


def _region_bytes(region: str) -> bytes:
    return region.encode("utf-8")


# ---------------------------------------------------------------- supplier (3.3)


def _supplier_key(row: dict) -> tuple:
    return (row["sku"], row["region"])


def _suppress_supplier(rows: list, k: int) -> set:
    """close(primary, complementary) for one supplier table; no cross-window, no sticky."""
    primary = {_supplier_key(r) for r in rows if 0 < r["contributors"] < k}
    suppressed = set(primary)
    region_rows_by_sku: dict[str, list] = {}
    for row in rows:
        if row["region"] != ALL:
            region_rows_by_sku.setdefault(row["sku"], []).append(row)
    for sku, region_rows in region_rows_by_sku.items():
        withheld = [r for r in region_rows if _supplier_key(r) in primary]
        if len(withheld) != 1:
            continue
        candidates = [
            r for r in region_rows if _supplier_key(r) not in primary and r["contributors"] >= 1
        ]
        if candidates:
            pick = min(candidates, key=lambda r: (r["contributors"], _region_bytes(r["region"])))
            suppressed.add(_supplier_key(pick))
        else:
            suppressed.add((sku, ALL))
    return suppressed


# ---------------------------------------------------------------- partner (3.4)


def _isolated_by_one_week(weekly_absent: Sequence[Iterable[str]]) -> set:
    """Keys ``k`` with ``s_k == 1``: absent (suppressed) in exactly one of the four constituent weeks.

    ``weekly_absent`` holds the four per-week sets of keys absent from that week's latest delivered
    revision (publication-contract.md section 3.4 step 2). ``s_k == 0`` and ``s_k >= 2`` isolate no
    single weekly cell, so only ``s_k == 1`` keys are returned.
    """
    if isinstance(weekly_absent, (set, frozenset, str)):
        raise ValueError("cross-window needs the four per-week absent sets")
    weeks = [set(w) for w in weekly_absent]
    if len(weeks) != 4:
        raise ValueError(f"cross-window needs the 4 constituent weeks, got {len(weeks)}")
    counts: dict = {}
    for week in weeks:
        for key in week:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, s_k in counts.items() if s_k == 1}


def _suppress_partner(rows: list, k: int, weekly_absent: Optional[Any]) -> set:
    primary = {r["region"] for r in rows if 0 < r["active_customers"] < k}
    suppressed = set(primary)
    if weekly_absent is not None:
        isolated = _isolated_by_one_week(weekly_absent)
        suppressed |= {r["region"] for r in rows if r["region"] in isolated}
    region_rows = [r for r in rows if r["region"] != ALL]
    withheld = [r for r in region_rows if r["region"] in suppressed]
    if len(withheld) == 1:
        candidates = [
            r for r in region_rows if r["region"] not in suppressed and r["active_customers"] >= 1
        ]
        if candidates:
            pick = min(candidates, key=lambda r: (r["active_customers"], _region_bytes(r["region"])))
            suppressed.add(pick["region"])
        else:
            suppressed.add(ALL)
    return suppressed


# ---------------------------------------------------------------- entry point


def publish(
    raw_table: Any,
    report_type: str,
    policy_version: int,
    prior_suppressed_keys: Optional[Iterable] = None,
    cross_window_absent: Optional[Any] = None,
) -> tuple:
    """Return ``(published_rows, suppressed_keys)`` for one report.

    ``raw_table``: rows of the raw table (finance, partner, one supplier's table) or, for
    ``fulfillment_summary``, the ``{"inventory","support","follow_up"}`` dict. ``prior_suppressed_keys``
    is the suppressed set of the previous revision of the same series (sticky, section 5.2).
    ``cross_window_absent`` is for monthly ``regional_performance`` only: the four per-week sets of
    keys absent from each constituent week's latest delivered revision; a month row is suppressed
    only for a key absent in exactly one week. ``None`` for weekly reports and all other report types.
    The input is never mutated; published rows are new dicts in published order.
    """
    if policy_version not in K_SUPPLIER:
        raise ValueError(f"unknown policy version {policy_version!r}")
    prior = set(prior_suppressed_keys or ())

    if report_type == "finance_reconciliation":
        rows = [dict(r) for r in raw_table]
        return sort_rows(report_type, None, rows), set()

    if report_type == "fulfillment_summary":
        published = {
            section: sort_rows(report_type, section, [dict(r) for r in raw_table[section]])
            for section in ("inventory", "support", "follow_up")
        }
        return published, set()

    if report_type == "supplier_demand":
        suppressed = _suppress_supplier(raw_table, K_SUPPLIER[policy_version]) | prior
        rows = [
            {c: r[c] for c in SUPPLIER_COLUMNS}
            for r in raw_table
            if _supplier_key(r) not in suppressed
        ]
        return sort_rows(report_type, None, rows), suppressed

    if report_type == "regional_performance":
        suppressed = _suppress_partner(raw_table, K_PARTNER[policy_version], cross_window_absent) | prior
        columns = PARTNER_COLUMNS[policy_version]
        rows = [{c: r[c] for c in columns} for r in raw_table if r["region"] not in suppressed]
        return sort_rows(report_type, None, rows), suppressed

    raise ValueError(f"unknown report type {report_type!r}")
