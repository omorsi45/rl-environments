"""From a raw metric table to the published rows (publication-contract.md).

The policy constants are the authoritative values of ``specification/policy/publication-policy.yaml``.
Suppression works on the *set of withheld row keys*: a key is a region string for the partner report and
a ``(sku, region)`` pair for a supplier table. The published rows are the table's rows whose key is not in
the final withheld set, reduced to the published fields.
"""

from __future__ import annotations

ALL = "ALL"
POLICY_EFFECTIVE_DAYS = ((0, 1), (35, 2))
K_SUPPLIER = {1: 3, 2: 5}
K_PARTNER = {1: 5, 2: 8}
RETENTION_WINDOW_DAYS = 28
STAGING_WINDOW_DAYS = 7
PARTNER_FIELDS = {
    1: ("order_count", "net_revenue_cents", "active_customers", "avg_order_value_cents"),
    2: ("order_count", "net_revenue_cents", "active_customers"),
}
SUPPLIER_FIELDS = ("units_sold", "units_returned", "net_units")


def policy_version(day: int) -> int:
    """The version with the greatest ``effective_day <= day``."""
    if day < 0:
        raise ValueError(f"negative day {day}")
    version = 1
    for effective_day, number in POLICY_EFFECTIVE_DAYS:
        if effective_day <= day:
            version = number
    return version


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


def _weakest(candidates):
    """The candidate with the fewest contributors, ties broken by ascending region code."""
    return min(candidates, key=lambda c: (c[0], _bytes(c[1])))


# ------------------------------------------------------------------ partner (regional_performance)


def partner_withheld(table: list, version: int, weeks_absent) -> set:
    """close(primary, cross-window, complementary) of one regional table, without the sticky union."""
    k = K_PARTNER[version]
    active = {row["region"]: row["active_customers"] for row in table}
    withheld = {key for key, n in active.items() if 0 < n < k}
    if weeks_absent is not None:
        for key in active:
            if sum(1 for week in weeks_absent if key in week) == 1:
                withheld.add(key)
    regions = [key for key in active if key != ALL]
    if sum(1 for key in regions if key in withheld) == 1:
        candidates = [(active[key], key) for key in regions if key not in withheld and active[key] >= 1]
        withheld.add(_weakest(candidates)[1] if candidates else ALL)
    return withheld


def publish_partner(table: list, version: int, weeks_absent, sticky) -> tuple:
    """``(published rows, withheld keys)`` for one regional table. ``weeks_absent`` is None for a weekly
    report, else the four per-week sets of keys absent from the constituent weekly deliveries."""
    withheld = partner_withheld(table, version, weeks_absent) | set(sticky)
    fields = PARTNER_FIELDS[version]
    rows = [{"region": row["region"], **{f: row[f] for f in fields}}
            for row in table if row["region"] not in withheld]
    return rows, withheld


# ------------------------------------------------------------------ supplier (supplier_demand)


def supplier_withheld(table: list, version: int) -> set:
    k = K_SUPPLIER[version]
    withheld = {(row["sku"], row["region"]) for row in table if 0 < row["contributors"] < k}
    by_sku: dict = {}
    for row in table:
        if row["region"] != ALL:
            by_sku.setdefault(row["sku"], []).append(row)
    for sku, regional in by_sku.items():
        if sum(1 for row in regional if (sku, row["region"]) in withheld) == 1:
            candidates = [(row["contributors"], row["region"]) for row in regional
                          if (sku, row["region"]) not in withheld and row["contributors"] >= 1]
            withheld.add((sku, _weakest(candidates)[1] if candidates else ALL))
    return withheld


def publish_supplier(table: list, version: int, sticky) -> tuple:
    withheld = supplier_withheld(table, version) | set(sticky)
    rows = [{"sku": row["sku"], "region": row["region"], **{f: row[f] for f in SUPPLIER_FIELDS}}
            for row in table if (row["sku"], row["region"]) not in withheld]
    return rows, withheld
