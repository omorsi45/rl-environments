"""From a raw metric table to the published report (publication-contract.md sections 2, 3, 5.2, 6).

Policy selection by generation day, small-count suppression (primary, cross-window, complementary),
the sticky suppressed set carried between revisions, field drops and published row order.

Suppressed-set keys:
    regional_performance : the region code string (``"ALL"`` included)
    supplier_demand      : the tuple ``(sku, region)`` (``region == "ALL"`` for the SKU total)
"""

from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence

from northstar import canonical

ALL = "ALL"

# publication-policy.yaml: (effective_day, version)
POLICY_EFFECTIVE_DAYS = ((0, 1), (35, 2))
K_SUPPLIER = {1: 3, 2: 5}
K_PARTNER = {1: 5, 2: 8}
FINANCE_FIELDS = (
    "order_count", "gross_revenue_cents", "discount_cents", "net_revenue_cents",
    "cancelled_order_count", "cancelled_net_cents", "cogs_cents", "rebate_cents",
    "gross_margin_cents",
)
INVENTORY_FIELDS = (
    "received_units", "shipped_units", "returned_units", "adjusted_units", "net_change_units",
    "closing_on_hand_units",
)
SUPPORT_FIELDS = ("tickets_opened", "tickets_resolved", "median_resolution_days")
FOLLOW_UP_COLUMNS = ("customer_id", "loyalty_tier", "category", "opened_day")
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
    """Primary then complementary suppression of one supplier table."""
    primary = {_supplier_key(r) for r in rows if 0 < r["contributors"] < k}
    suppressed = set(primary)
    by_sku: dict = {}
    for row in rows:
        if row["region"] != ALL:
            by_sku.setdefault(row["sku"], []).append(row)
    for sku, region_rows in by_sku.items():
        withheld = [r for r in region_rows if _supplier_key(r) in primary]
        if len(withheld) != 1:
            continue
        candidates = [r for r in region_rows
                      if _supplier_key(r) not in primary and r["contributors"] >= 1]
        if candidates:
            pick = min(candidates, key=lambda r: (r["contributors"], _region_bytes(r["region"])))
            suppressed.add(_supplier_key(pick))
        else:
            suppressed.add((sku, ALL))
    return suppressed


# ---------------------------------------------------------------- partner (3.4)


def _isolated_by_one_week(weekly_absent: Any) -> set:
    """Keys absent (suppressed) in exactly one of the four constituent weeks (``s_k == 1``)."""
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
    suppressed = {r["region"] for r in rows if 0 < r["active_customers"] < k}  # 1. primary
    if weekly_absent is not None:  # 2. cross-window (monthly reports)
        isolated = _isolated_by_one_week(weekly_absent)
        suppressed |= {r["region"] for r in rows if r["region"] in isolated}
    region_rows = [r for r in rows if r["region"] != ALL]  # 3. complementary
    withheld = [r for r in region_rows if r["region"] in suppressed]
    if len(withheld) == 1:
        candidates = [r for r in region_rows
                      if r["region"] not in suppressed and r["active_customers"] >= 1]
        if candidates:
            pick = min(candidates, key=lambda r: (r["active_customers"], _region_bytes(r["region"])))
            suppressed.add(pick["region"])
        else:
            suppressed.add(ALL)
    return suppressed


# ---------------------------------------------------------------- entry point


def _project(rows: Iterable, columns: Sequence) -> list:
    return [{c: r[c] for c in columns} for r in rows]


def publish_rows(
    raw_table: Any,
    report_type: str,
    policy_version: int,
    prior_suppressed: Optional[Iterable] = None,
    cross_window_absent: Optional[Any] = None,
) -> tuple:
    """Return ``(published_rows, suppressed_keys)`` for one report.

    ``raw_table``: the rows of the raw table (finance, partner, or one supplier's table) or, for
    ``fulfillment_summary``, the ``{"inventory", "support", "follow_up"}`` dict.
    ``prior_suppressed``: the suppressed set of the previous revision of the series (sticky, section
    5.2); it is united with this revision's own suppressed set, never re-closed.
    ``cross_window_absent``: monthly ``regional_performance`` only, the four per-week sets of keys
    absent from each constituent week's latest delivered revision.
    The input is not mutated; published rows are new dicts in published order.
    """
    if policy_version not in K_SUPPLIER:
        raise ValueError(f"unknown policy version {policy_version!r}")
    prior = set(prior_suppressed or ())
    if cross_window_absent is not None and report_type != "regional_performance":
        raise ValueError("cross-window suppression applies to regional_performance only")

    if report_type == "finance_reconciliation":
        rows = _project(raw_table, ("region",) + FINANCE_FIELDS)
        return canonical.sort_rows(report_type, None, rows), set()

    if report_type == "fulfillment_summary":
        sections = {
            "inventory": _project(raw_table["inventory"], ("warehouse_id", "sku") + INVENTORY_FIELDS),
            "support": _project(raw_table["support"], ("category", "severity") + SUPPORT_FIELDS),
            "follow_up": _project(raw_table["follow_up"], FOLLOW_UP_COLUMNS),
        }
        return {name: canonical.sort_rows(report_type, name, rows)
                for name, rows in sections.items()}, set()

    if report_type == "supplier_demand":
        suppressed = _suppress_supplier(raw_table, K_SUPPLIER[policy_version]) | prior
        kept = [r for r in raw_table if _supplier_key(r) not in suppressed]
        return canonical.sort_rows(report_type, None, _project(kept, SUPPLIER_COLUMNS)), suppressed

    if report_type == "regional_performance":
        suppressed = _suppress_partner(raw_table, K_PARTNER[policy_version],
                                       cross_window_absent) | prior
        kept = [r for r in raw_table if r["region"] not in suppressed]
        columns = PARTNER_COLUMNS[policy_version]
        return canonical.sort_rows(report_type, None, _project(kept, columns)), suppressed

    raise ValueError(f"cannot publish report type {report_type!r}")


# ---------------------------------------------------------------- body and hash


def pid(recipient_id: str, report_type: str, window_id: str, revision: int) -> str:
    """``<recipient_id>.<report_type>.<window_id>.r<N>``; ``:`` in a supplier id is preserved."""
    return f"{recipient_id}.{report_type}.{window_id}.r{revision}"


def build_body(pid_: str, policy_version: int, revision: int, window_id: str, rows: Any,
               recipient_class: Optional[str] = None, delivered_day: Optional[int] = None) -> dict:
    """The published report object. The five hashed keys are always present; ``recipient_class`` and
    ``delivered_day`` (not part of the hashed content) only when given."""
    body = {"pid": pid_, "policy_version": policy_version, "revision": revision, "rows": rows,
            "window_id": window_id}
    if recipient_class is not None:
        body["recipient_class"] = recipient_class
    if delivered_day is not None:
        body["delivered_day"] = delivered_day
    return body


def content_sha256(report_type: str, body: dict) -> str:
    return canonical.content_sha256(report_type, body)
