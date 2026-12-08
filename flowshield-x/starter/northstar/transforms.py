"""Raw (pre-suppression) metric tables as DuckDB SQL (business-metrics.md section 3).

Every function reads the ``eff_*`` tables that ``ingest.materialize`` built for the processing day and
returns plain Python values (integers, strings, ``None``). All arithmetic is exact integer arithmetic
in the database; no float is ever produced.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Union

ALL = "ALL"
CATEGORIES = ("delivery", "billing", "product", "account")
SEVERITIES = ("low", "medium", "high", "critical")
REPORT_TYPES = (
    "finance_reconciliation", "fulfillment_summary", "supplier_demand", "regional_performance",
)

FINANCE_COLUMNS = (
    "order_count", "gross_revenue_cents", "discount_cents", "net_revenue_cents",
    "cancelled_order_count", "cancelled_net_cents", "cogs_cents", "rebate_cents",
    "gross_margin_cents",
)
INVENTORY_COLUMNS = (
    "received_units", "shipped_units", "returned_units", "adjusted_units", "net_change_units",
    "closing_on_hand_units",
)


class TransformError(ValueError):
    """The effective state violates a precondition of the metric definitions."""


def round_half_up(a: int, b: int) -> int:
    """``a >= 0``, ``b > 0``: ``(2a + b) // (2b)``."""
    return (2 * a + b) // (2 * b)


@dataclass(frozen=True)
class Window:
    kind: str  # "week" or "month"
    index: int

    @classmethod
    def parse(cls, window_id: str) -> "Window":
        if re.fullmatch(r"[WM][0-9]{2,}", window_id or "") is None:
            raise ValueError(f"bad window id {window_id!r}")
        window = cls("week" if window_id[0] == "W" else "month", int(window_id[1:]))
        if window.id != window_id:
            raise ValueError(f"bad window id {window_id!r}")
        return window

    @property
    def length(self) -> int:
        return 7 if self.kind == "week" else 28

    @property
    def first_day(self) -> int:
        return self.index * self.length

    @property
    def last_day(self) -> int:
        return self.first_day + self.length - 1

    @property
    def id(self) -> str:
        return ("W" if self.kind == "week" else "M") + "%02d" % self.index


# ------------------------------------------------------------------- shared window tables


def _prepare_window(con, window: Window) -> None:
    """Window-scoped working tables. Membership (business-metrics.md section 2.1): orders by their
    ``order_day``; returns by the event day; terms by the order day (section 2.6)."""
    f, last = window.first_day, window.last_day
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE w_orders AS
        SELECT o.order_id, o.customer_id, o.order_day, o.region_code AS region,
               (c.order_id IS NOT NULL) AS cancelled
        FROM eff_orders o LEFT JOIN eff_cancelled c ON c.order_id = o.order_id
        WHERE o.order_day BETWEEN {f} AND {last}""")
    unknown = con.execute(
        "SELECT w.order_id FROM w_orders w LEFT JOIN regions r ON r.region_code = w.region "
        "WHERE r.region_code IS NULL LIMIT 1").fetchone()
    if unknown:
        raise TransformError(f"order {unknown[0]} has an unknown region")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE w_lines AS
        SELECT w.order_id, w.customer_id, w.region, w.cancelled, l.line_no, l.sku, l.quantity,
               l.discount_cents,
               l.quantity * l.unit_price_cents AS gross,
               l.quantity * l.unit_price_cents - l.discount_cents AS net,
               l.quantity * t.unit_cost_cents AS cogs,
               (l.quantity * t.unit_cost_cents * t.rebate_bp) // 10000 AS rebate,
               (t.contract_id IS NULL) AS no_terms
        FROM w_orders w
        JOIN eff_lines l ON l.order_id = w.order_id
        LEFT JOIN eff_contract_terms t
          ON t.sku = l.sku AND t.from_day <= w.order_day
         AND (t.to_day IS NULL OR w.order_day <= t.to_day)""")
    missing = con.execute(
        "SELECT order_id, sku FROM w_lines WHERE NOT cancelled AND no_terms LIMIT 1").fetchone()
    if missing:
        raise TransformError(f"no governing contract for {missing[1]} (order {missing[0]})")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE w_returns AS
        SELECT l.sku, o.region_code AS region, o.customer_id, r.warehouse_id, r.quantity
        FROM eff_returns r
        JOIN eff_lines l ON l.order_id = r.order_id AND l.line_no = r.line_no
        JOIN eff_orders o ON o.order_id = r.order_id
        WHERE o.order_day BETWEEN {f} AND {last}""")


def _by_bytes(value: str) -> bytes:
    return value.encode("utf-8")


def _region_order(region: str) -> tuple:
    return (region == ALL, _by_bytes(region))


def _dicts(cursor) -> list:
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


# ------------------------------------------------------------------- finance (3.1)


def _finance(con) -> list:
    cursor = con.execute("""
        WITH u AS (SELECT region_code AS rk FROM regions UNION ALL SELECT 'ALL'),
        ox AS (SELECT region AS rk, cancelled FROM w_orders
               UNION ALL SELECT 'ALL', cancelled FROM w_orders),
        oagg AS (
            SELECT rk, count(*) FILTER (WHERE NOT cancelled)::BIGINT AS order_count,
                       count(*) FILTER (WHERE cancelled)::BIGINT AS cancelled_order_count
            FROM ox GROUP BY rk),
        lx AS (SELECT region AS rk, cancelled, gross, discount_cents, net, cogs, rebate FROM w_lines
               UNION ALL
               SELECT 'ALL', cancelled, gross, discount_cents, net, cogs, rebate FROM w_lines),
        lagg AS (
            SELECT rk,
                   sum(gross) FILTER (WHERE NOT cancelled)::BIGINT AS gross_revenue_cents,
                   sum(discount_cents) FILTER (WHERE NOT cancelled)::BIGINT AS discount_cents,
                   sum(net) FILTER (WHERE cancelled)::BIGINT AS cancelled_net_cents,
                   sum(cogs) FILTER (WHERE NOT cancelled)::BIGINT AS cogs_cents,
                   sum(rebate) FILTER (WHERE NOT cancelled)::BIGINT AS rebate_cents
            FROM lx GROUP BY rk)
        SELECT u.rk AS region,
               COALESCE(oagg.order_count, 0) AS order_count,
               COALESCE(lagg.gross_revenue_cents, 0) AS gross_revenue_cents,
               COALESCE(lagg.discount_cents, 0) AS discount_cents,
               COALESCE(lagg.gross_revenue_cents, 0) - COALESCE(lagg.discount_cents, 0)
                   AS net_revenue_cents,
               COALESCE(oagg.cancelled_order_count, 0) AS cancelled_order_count,
               COALESCE(lagg.cancelled_net_cents, 0) AS cancelled_net_cents,
               COALESCE(lagg.cogs_cents, 0) AS cogs_cents,
               COALESCE(lagg.rebate_cents, 0) AS rebate_cents,
               COALESCE(lagg.gross_revenue_cents, 0) - COALESCE(lagg.discount_cents, 0)
                   - COALESCE(lagg.cogs_cents, 0) + COALESCE(lagg.rebate_cents, 0)
                   AS gross_margin_cents
        FROM u LEFT JOIN oagg ON oagg.rk = u.rk LEFT JOIN lagg ON lagg.rk = u.rk""")
    return sorted(_dicts(cursor), key=lambda r: _region_order(r["region"]))


# ------------------------------------------------------------------- regional (3.4)


def _regional(con) -> list:
    cursor = con.execute("""
        WITH u AS (SELECT region_code AS rk FROM regions UNION ALL SELECT 'ALL'),
        order_net AS (
            SELECT w.order_id, w.customer_id, w.region, COALESCE(sum(l.net), 0)::BIGINT AS net
            FROM w_orders w LEFT JOIN w_lines l ON l.order_id = w.order_id
            WHERE NOT w.cancelled GROUP BY w.order_id, w.customer_id, w.region),
        ox AS (SELECT region AS rk, order_id, customer_id, net FROM order_net
               UNION ALL SELECT 'ALL', order_id, customer_id, net FROM order_net),
        agg AS (
            SELECT rk, count(*)::BIGINT AS order_count, sum(net)::BIGINT AS net_revenue_cents,
                   count(DISTINCT customer_id)::BIGINT AS active_customers
            FROM ox GROUP BY rk)
        SELECT u.rk AS region,
               COALESCE(agg.order_count, 0) AS order_count,
               COALESCE(agg.net_revenue_cents, 0) AS net_revenue_cents,
               COALESCE(agg.active_customers, 0) AS active_customers,
               CASE WHEN COALESCE(agg.order_count, 0) > 0
                    THEN (2 * agg.net_revenue_cents + agg.order_count) // (2 * agg.order_count)
               END AS avg_order_value_cents
        FROM u LEFT JOIN agg ON agg.rk = u.rk""")
    return sorted(_dicts(cursor), key=lambda r: _region_order(r["region"]))


# ------------------------------------------------------------------- supplier demand (3.3)


def _supplier_demand(con) -> dict:
    cursor = con.execute("""
        WITH regs AS (SELECT region_code AS rk FROM regions UNION ALL SELECT 'ALL'),
        ev AS (
            SELECT sku, region AS rk, customer_id, quantity AS sold, 0 AS returned
            FROM w_lines WHERE NOT cancelled
            UNION ALL
            SELECT sku, 'ALL', customer_id, quantity, 0 FROM w_lines WHERE NOT cancelled
            UNION ALL
            SELECT sku, region, customer_id, 0, quantity FROM w_returns
            UNION ALL
            SELECT sku, 'ALL', customer_id, 0, quantity FROM w_returns),
        agg AS (
            SELECT sku, rk, sum(sold)::BIGINT AS units_sold, sum(returned)::BIGINT AS units_returned,
                   count(DISTINCT customer_id)::BIGINT AS contributors
            FROM ev GROUP BY sku, rk)
        SELECT p.supplier_id, p.sku, regs.rk AS region,
               COALESCE(agg.units_sold, 0) AS units_sold,
               COALESCE(agg.units_returned, 0) AS units_returned,
               COALESCE(agg.units_sold, 0) - COALESCE(agg.units_returned, 0) AS net_units,
               COALESCE(agg.contributors, 0) AS contributors
        FROM products p CROSS JOIN regs
        LEFT JOIN agg ON agg.sku = p.sku AND agg.rk = regs.rk""")
    rows = _dicts(cursor)  # fetch before the next statement reuses the connection's result
    result = {sid: [] for (sid,) in con.execute("SELECT supplier_id FROM suppliers").fetchall()}
    for row in rows:
        result.setdefault(row.pop("supplier_id"), []).append(row)
    for sid in result:
        result[sid].sort(key=lambda r: (_by_bytes(r["sku"]), _region_order(r["region"])))
    return {sid: result[sid] for sid in sorted(result, key=_by_bytes)}


# ------------------------------------------------------------------- fulfillment (3.2)


def _inventory(con, window: Window) -> list:
    f, last = window.first_day, window.last_day
    orphan = con.execute("""
        WITH ev AS (
            SELECT warehouse_id, sku FROM eff_movements
            UNION ALL
            SELECT r.warehouse_id, l.sku FROM eff_returns r
            JOIN eff_lines l ON l.order_id = r.order_id AND l.line_no = r.line_no)
        SELECT ev.warehouse_id, ev.sku FROM ev
        LEFT JOIN inventory_opening i ON i.warehouse_id = ev.warehouse_id AND i.sku = ev.sku
        WHERE i.sku IS NULL LIMIT 1""").fetchone()
    if orphan:
        raise TransformError(f"inventory event for {orphan[0]}/{orphan[1]}: not in inventory_opening")
    cursor = con.execute(f"""
        WITH ev AS (
            SELECT warehouse_id, sku, movement_day AS day,
                   CASE movement_type WHEN 'receipt' THEN 'received' WHEN 'shipment' THEN 'shipped'
                        WHEN 'adjustment' THEN 'adjusted'
                        ELSE error('unknown movement_type ' || movement_type) END AS kind,
                   quantity
            FROM eff_movements
            UNION ALL
            SELECT r.warehouse_id, l.sku, r.day, 'returned', r.quantity
            FROM eff_returns r
            JOIN eff_lines l ON l.order_id = r.order_id AND l.line_no = r.line_no),
        agg AS (
            SELECT i.warehouse_id, i.sku, i.on_hand_units,
                   COALESCE(sum(ev.quantity) FILTER (WHERE ev.kind = 'received'
                            AND ev.day BETWEEN {f} AND {last}), 0)::BIGINT AS received_units,
                   COALESCE(sum(ev.quantity) FILTER (WHERE ev.kind = 'shipped'
                            AND ev.day BETWEEN {f} AND {last}), 0)::BIGINT AS shipped_units,
                   COALESCE(sum(ev.quantity) FILTER (WHERE ev.kind = 'returned'
                            AND ev.day BETWEEN {f} AND {last}), 0)::BIGINT AS returned_units,
                   COALESCE(sum(ev.quantity) FILTER (WHERE ev.kind = 'adjusted'
                            AND ev.day BETWEEN {f} AND {last}), 0)::BIGINT AS adjusted_units,
                   COALESCE(sum(CASE WHEN ev.kind = 'shipped' THEN -ev.quantity ELSE ev.quantity END)
                            FILTER (WHERE ev.day <= {last}), 0)::BIGINT AS cumulative
            FROM inventory_opening i
            LEFT JOIN ev ON ev.warehouse_id = i.warehouse_id AND ev.sku = i.sku
            GROUP BY i.warehouse_id, i.sku, i.on_hand_units)
        SELECT warehouse_id, sku, received_units, shipped_units, returned_units, adjusted_units,
               received_units - shipped_units + returned_units + adjusted_units AS net_change_units,
               on_hand_units + cumulative AS closing_on_hand_units
        FROM agg""")
    return sorted(_dicts(cursor), key=lambda r: (_by_bytes(r["warehouse_id"]), _by_bytes(r["sku"])))


def _support(con, window: Window) -> list:
    f, last = window.first_day, window.last_day
    cats = ", ".join(f"('{c}')" for c in CATEGORIES)
    sevs = ", ".join(f"('{s}')" for s in SEVERITIES)
    cursor = con.execute(f"""
        WITH u AS (SELECT c.category, s.severity
                   FROM (VALUES {cats}) AS c(category) CROSS JOIN (VALUES {sevs}) AS s(severity)),
        opened AS (
            SELECT category, severity, count(*)::BIGINT AS tickets_opened FROM eff_tickets
            WHERE opened_day BETWEEN {f} AND {last} GROUP BY category, severity),
        resolved AS (
            SELECT category, severity, resolved_day - opened_day AS dur,
                   row_number() OVER (PARTITION BY category, severity
                                      ORDER BY resolved_day - opened_day) AS rn,
                   count(*) OVER (PARTITION BY category, severity) AS n
            FROM eff_tickets WHERE resolved_day IS NOT NULL AND resolved_day BETWEEN {f} AND {last}),
        med AS (
            SELECT category, severity, max(n)::BIGINT AS tickets_resolved,
                   max(dur) FILTER (WHERE rn = (n - 1) // 2 + 1) AS median_resolution_days
            FROM resolved GROUP BY category, severity)
        SELECT u.category, u.severity,
               COALESCE(opened.tickets_opened, 0) AS tickets_opened,
               COALESCE(med.tickets_resolved, 0) AS tickets_resolved,
               med.median_resolution_days
        FROM u LEFT JOIN opened USING (category, severity) LEFT JOIN med USING (category, severity)""")
    return sorted(_dicts(cursor), key=lambda r: (_by_bytes(r["category"]), _by_bytes(r["severity"])))


def _follow_up(con, window: Window) -> list:
    last = window.last_day
    cursor = con.execute(f"""
        SELECT t.customer_id, c.loyalty_tier, t.category, t.opened_day,
               (c.customer_id IS NULL) AS unknown_customer
        FROM eff_tickets t LEFT JOIN eff_customers c ON c.customer_id = t.customer_id
        WHERE t.severity = 'critical' AND t.opened_day <= {last}
          AND (t.resolved_day IS NULL OR t.resolved_day > {last})""")
    rows = _dicts(cursor)
    for row in rows:
        if row.pop("unknown_customer"):
            raise TransformError(f"follow-up ticket references unknown customer {row['customer_id']}")
    rows.sort(key=lambda r: (_by_bytes(r["customer_id"]), r["opened_day"], _by_bytes(r["category"])))
    return rows


# ------------------------------------------------------------------- entry point


def raw_tables(con, report_type: str, window: Union[Window, str]) -> Any:
    """The complete, unsuppressed metric table(s) of one report for one window, from the effective
    state last materialized on ``con``.

    finance_reconciliation, regional_performance: list of rows (regions in byte order, then ALL).
    fulfillment_summary: ``{"inventory": [...], "support": [...], "follow_up": [...]}``.
    supplier_demand: ``{supplier_id: [rows sorted by (sku, region, ALL last)]}``.
    """
    if isinstance(window, str):
        window = Window.parse(window)
    if report_type not in REPORT_TYPES:
        raise ValueError(f"no raw metric table for report type {report_type!r}")
    if report_type == "fulfillment_summary":
        return {
            "inventory": _inventory(con, window),
            "support": _support(con, window),
            "follow_up": _follow_up(con, window),
        }
    _prepare_window(con, window)
    if report_type == "finance_reconciliation":
        return _finance(con)
    if report_type == "regional_performance":
        return _regional(con)
    return _supplier_demand(con)
