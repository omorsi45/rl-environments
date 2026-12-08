"""Raw (pre-suppression) metric tables, business-metrics.md sections 2 and 3.

Stdlib only, integer arithmetic only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional, Union

from independent_oracle.model import EffectiveState

ALL = "ALL"
CATEGORIES = ("delivery", "billing", "product", "account")
SEVERITIES = ("low", "medium", "high", "critical")
REPORT_TYPES = (
    "finance_reconciliation",
    "fulfillment_summary",
    "supplier_demand",
    "regional_performance",
)


def round_half_up(a: int, b: int) -> int:
    """``a >= 0``, ``b > 0``: (2a + b) // (2b)."""
    return (2 * a + b) // (2 * b)


# ---------------------------------------------------------------------- windows


@dataclass(frozen=True)
class Window:
    kind: str  # "week" | "month"
    index: int

    @classmethod
    def week(cls, index: int) -> "Window":
        return cls("week", index)

    @classmethod
    def month(cls, index: int) -> "Window":
        return cls("month", index)

    @classmethod
    def parse(cls, window_id: str) -> "Window":
        if re.fullmatch(r"[WM][0-9]{2,}", window_id) is None:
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

    def contains(self, day: int) -> bool:
        return self.first_day <= day <= self.last_day


# ------------------------------------------------------------------------ helpers


def _region_codes(state: EffectiveState) -> list[str]:
    return sorted((r.region_code for r in state.regions), key=lambda c: c.encode("utf-8"))


def _region_rows(state: EffectiveState) -> list[str]:
    return _region_codes(state) + [ALL]


def _region_of(state: EffectiveState, order) -> str:
    if order.region_code not in {r.region_code for r in state.regions}:
        raise ValueError(f"order {order.order_id} has unknown region {order.region_code!r}")
    return order.region_code


def _lines_by_order(state: EffectiveState) -> dict[str, list]:
    index: dict[str, list] = {}
    for (order_id, _), ln in sorted(state.lines.items()):
        index.setdefault(order_id, []).append(ln)
    return index


def _window_orders(state: EffectiveState, window: Window) -> list:
    return [o for o in state.orders.values() if window.contains(o.order_day)]


def _window_returns(state: EffectiveState, window: Window) -> list[dict]:
    """Returns whose event day is in the window, resolved to sku, region and customer."""
    out = []
    for ret in state.returns:
        if not window.contains(ret.day):
            continue
        line = state.lines[(ret.order_id, ret.line_no)]
        order = state.orders[ret.order_id]
        out.append(
            {
                "sku": line.sku,
                "region": _region_of(state, order),
                "customer_id": order.customer_id,
                "warehouse_id": ret.warehouse_id,
                "quantity": ret.quantity,
            }
        )
    return out


# ---------------------------------------------------------------- finance (3.1)

_FINANCE_COLUMNS = (
    "order_count",
    "gross_revenue_cents",
    "discount_cents",
    "net_revenue_cents",
    "cancelled_order_count",
    "cancelled_net_cents",
    "cogs_cents",
    "rebate_cents",
    "gross_margin_cents",
)


def _finance(state: EffectiveState, window: Window) -> list[dict]:
    zero = {c: 0 for c in _FINANCE_COLUMNS}
    totals = {region: dict(zero) for region in _region_rows(state)}
    lines = _lines_by_order(state)
    for order in _window_orders(state, window):
        region = _region_of(state, order)
        targets = (totals[region], totals[ALL])
        order_lines = lines.get(order.order_id, [])
        if state.is_cancelled(order.order_id):
            net = sum(ln.quantity * ln.unit_price_cents - ln.discount_cents for ln in order_lines)
            for t in targets:
                t["cancelled_order_count"] += 1
                t["cancelled_net_cents"] += net
            continue
        for t in targets:
            t["order_count"] += 1
        for ln in order_lines:
            gross = ln.quantity * ln.unit_price_cents
            unit_cost, rebate_bp = state.terms_for_sku(ln.sku, order.order_day)
            cogs = ln.quantity * unit_cost
            rebate = (cogs * rebate_bp) // 10000  # floored per line
            for t in targets:
                t["gross_revenue_cents"] += gross
                t["discount_cents"] += ln.discount_cents
                t["cogs_cents"] += cogs
                t["rebate_cents"] += rebate
    rows = []
    for region in _region_rows(state):
        t = totals[region]
        t["net_revenue_cents"] = t["gross_revenue_cents"] - t["discount_cents"]
        t["gross_margin_cents"] = t["net_revenue_cents"] - t["cogs_cents"] + t["rebate_cents"]
        rows.append({"region": region, **t})
    return rows


# --------------------------------------------------------- regional performance (3.4)


def _regional(state: EffectiveState, window: Window) -> list[dict]:
    count = {r: 0 for r in _region_rows(state)}
    net = {r: 0 for r in count}
    customers: dict[str, set] = {r: set() for r in count}
    lines = _lines_by_order(state)
    for order in _window_orders(state, window):
        if state.is_cancelled(order.order_id):
            continue
        region = _region_of(state, order)
        order_net = sum(
            ln.quantity * ln.unit_price_cents - ln.discount_cents for ln in lines.get(order.order_id, [])
        )
        for r in (region, ALL):
            count[r] += 1
            net[r] += order_net
            customers[r].add(order.customer_id)
    return [
        {
            "region": r,
            "order_count": count[r],
            "net_revenue_cents": net[r],
            "active_customers": len(customers[r]),
            "avg_order_value_cents": round_half_up(net[r], count[r]) if count[r] > 0 else None,
        }
        for r in _region_rows(state)
    ]


# ------------------------------------------------------------- supplier demand (3.3)


def _supplier_demand(state: EffectiveState, window: Window) -> dict[str, list[dict]]:
    sold: dict[tuple, int] = {}
    returned: dict[tuple, int] = {}
    contributors: dict[tuple, set] = {}
    lines = _lines_by_order(state)

    def add(table, key, amount):
        table[key] = table.get(key, 0) + amount

    for order in _window_orders(state, window):
        if state.is_cancelled(order.order_id):
            continue
        region = _region_of(state, order)
        for ln in lines.get(order.order_id, []):
            for r in (region, ALL):
                add(sold, (ln.sku, r), ln.quantity)
                contributors.setdefault((ln.sku, r), set()).add(order.customer_id)
    for ret in _window_returns(state, window):
        for r in (ret["region"], ALL):
            add(returned, (ret["sku"], r), ret["quantity"])
            contributors.setdefault((ret["sku"], r), set()).add(ret["customer_id"])

    result: dict[str, list[dict]] = {}
    skus_of: dict[str, list[str]] = {}
    for product in state.products:
        skus_of.setdefault(product.supplier_id, []).append(product.sku)
    for supplier in sorted(state.suppliers, key=lambda s: s.supplier_id.encode("utf-8")):
        rows = []
        for sku in sorted(skus_of.get(supplier.supplier_id, []), key=lambda s: s.encode("utf-8")):
            for r in _region_rows(state):
                units_sold = sold.get((sku, r), 0)
                units_returned = returned.get((sku, r), 0)
                rows.append(
                    {
                        "sku": sku,
                        "region": r,
                        "units_sold": units_sold,
                        "units_returned": units_returned,
                        "net_units": units_sold - units_returned,
                        "contributors": len(contributors.get((sku, r), ())),
                    }
                )
        result[supplier.supplier_id] = rows
    return result


# ------------------------------------------------------------ fulfillment (3.2)


def _inventory(state: EffectiveState, window: Window) -> list[dict]:
    pairs = sorted(
        ((o.warehouse_id, o.sku) for o in state.inventory_opening),
        key=lambda p: (p[0].encode("utf-8"), p[1].encode("utf-8")),
    )
    opening = {(o.warehouse_id, o.sku): o.on_hand_units for o in state.inventory_opening}
    zero = ("received", "shipped", "returned", "adjusted")
    in_window = {p: dict.fromkeys(zero, 0) for p in pairs}
    cumulative = {p: 0 for p in pairs}  # net change over days 0 .. window.last_day

    def key_of(warehouse_id, sku, what):
        if (warehouse_id, sku) not in opening:
            raise ValueError(f"{what} for {warehouse_id}/{sku}: pair missing in inventory_opening")
        return (warehouse_id, sku)

    for m in state.movements.values():
        pair = key_of(m.warehouse_id, m.sku, f"movement {m.movement_id}")
        if m.movement_type == "receipt":
            bucket, signed = "received", m.quantity
        elif m.movement_type == "shipment":
            bucket, signed = "shipped", -m.quantity
        elif m.movement_type == "adjustment":
            bucket, signed = "adjusted", m.quantity
        else:
            raise ValueError(f"movement {m.movement_id}: unknown type {m.movement_type!r}")
        if m.movement_day <= window.last_day:
            cumulative[pair] += signed
        if window.contains(m.movement_day):
            in_window[pair][bucket] += m.quantity
    for ret in state.returns:
        line = state.lines[(ret.order_id, ret.line_no)]
        pair = key_of(ret.warehouse_id, line.sku, f"return {ret.return_id}")
        if ret.day <= window.last_day:
            cumulative[pair] += ret.quantity
        if window.contains(ret.day):
            in_window[pair]["returned"] += ret.quantity

    rows = []
    for pair in pairs:
        w = in_window[pair]
        rows.append(
            {
                "warehouse_id": pair[0],
                "sku": pair[1],
                "received_units": w["received"],
                "shipped_units": w["shipped"],
                "returned_units": w["returned"],
                "adjusted_units": w["adjusted"],
                "net_change_units": w["received"] - w["shipped"] + w["returned"] + w["adjusted"],
                "closing_on_hand_units": opening[pair] + cumulative[pair],
            }
        )
    return rows


def _support(state: EffectiveState, window: Window) -> list[dict]:
    opened: dict[tuple, int] = {}
    durations: dict[tuple, list] = {}
    for t in state.tickets.values():
        key = (t.category, t.severity)
        if window.contains(t.opened_day):
            opened[key] = opened.get(key, 0) + 1
        if t.resolved_day is not None and window.contains(t.resolved_day):
            durations.setdefault(key, []).append(t.resolved_day - t.opened_day)
    rows = []
    for category in sorted(CATEGORIES, key=lambda c: c.encode("utf-8")):
        for severity in sorted(SEVERITIES, key=lambda s: s.encode("utf-8")):
            key = (category, severity)
            values = sorted(durations.get(key, []))
            rows.append(
                {
                    "category": category,
                    "severity": severity,
                    "tickets_opened": opened.get(key, 0),
                    "tickets_resolved": len(values),
                    "median_resolution_days": values[(len(values) - 1) // 2] if values else None,
                }
            )
    return rows


def _follow_up(state: EffectiveState, window: Window) -> list[dict]:
    last = window.last_day
    rows = []
    for t in state.tickets.values():
        if t.severity != "critical" or t.opened_day > last:
            continue
        if t.resolved_day is not None and t.resolved_day <= last:
            continue
        if t.customer_id not in state.customers:
            raise ValueError(f"ticket {t.ticket_id}: unknown customer {t.customer_id}")
        rows.append(
            {
                "customer_id": t.customer_id,
                "loyalty_tier": state.customers[t.customer_id].loyalty_tier,  # null once erased
                "category": t.category,
                "opened_day": t.opened_day,
            }
        )
    rows.sort(key=lambda r: (r["customer_id"].encode("utf-8"), r["opened_day"], r["category"].encode("utf-8")))
    return rows


def _fulfillment(state: EffectiveState, window: Window) -> dict[str, list[dict]]:
    return {
        "inventory": _inventory(state, window),
        "support": _support(state, window),
        "follow_up": _follow_up(state, window),
    }


# ---------------------------------------------------------------------- entry point


def raw_tables(
    state: EffectiveState, report_type: str, window: Union[Window, str]
) -> Any:
    """The complete, unsuppressed metric table(s) of one report for one window.

    finance_reconciliation, regional_performance: list of rows (regions, then ALL).
    fulfillment_summary: ``{"inventory": [...], "support": [...], "follow_up": [...]}``.
    supplier_demand: ``{supplier_id: [rows sorted by (sku, region, ALL last)]}``.
    """
    if isinstance(window, str):
        window = Window.parse(window)
    if report_type == "finance_reconciliation":
        return _finance(state, window)
    if report_type == "regional_performance":
        return _regional(state, window)
    if report_type == "supplier_demand":
        return _supplier_demand(state, window)
    if report_type == "fulfillment_summary":
        return _fulfillment(state, window)
    raise ValueError(f"no raw metric table for report type {report_type!r}")
