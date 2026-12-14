"""The raw (unsuppressed) metric tables of every report (business-metrics.md section 3).

Every table is built by one pass of plain accumulation over the effective state held by ``Core``: orders
are bucketed by their own day, returns carry the day of their event, movements their movement day. All
arithmetic is integer. A table is a list of row dicts (or a dict of such lists for the sectioned
``fulfillment_summary``) in the published sort order.
"""

from __future__ import annotations

from northstar_b.windows import Window

ALL = "ALL"
CATEGORIES = ("delivery", "billing", "product", "account")
SEVERITIES = ("low", "medium", "high", "critical")
FINANCE_FIELDS = ("order_count", "gross_revenue_cents", "discount_cents", "net_revenue_cents",
                  "cancelled_order_count", "cancelled_net_cents", "cogs_cents", "rebate_cents",
                  "gross_margin_cents")
INVENTORY_FIELDS = ("received_units", "shipped_units", "returned_units", "adjusted_units",
                    "net_change_units", "closing_on_hand_units")
SUPPORT_FIELDS = ("tickets_opened", "tickets_resolved", "median_resolution_days")


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


def round_half_up(a: int, b: int) -> int:
    """``a >= 0``, ``b > 0``: ``(2a + b) // (2b)``."""
    return (2 * a + b) // (2 * b)


def _orders_in(core, window: Window):
    """Order ids whose own order day lies in the window."""
    for day in window.days():
        for order_id in core.orders_by_day.get(day, ()):
            yield order_id


# ------------------------------------------------------------------ finance


def finance_table(core, window: Window) -> list:
    keys = list(core.regions) + [ALL]
    acc = {key: dict.fromkeys(FINANCE_FIELDS, 0) for key in keys}
    for order_id in _orders_in(core, window):
        gross, discount, cogs, rebate = core.order_totals(order_id)
        region = core.orders[order_id]["region_code"]
        targets = [acc[ALL]] + ([acc[region]] if region in acc else [])
        for cell in targets:
            if order_id in core.cancelled:
                cell["cancelled_order_count"] += 1
                cell["cancelled_net_cents"] += gross - discount
            else:
                cell["order_count"] += 1
                cell["gross_revenue_cents"] += gross
                cell["discount_cents"] += discount
                cell["cogs_cents"] += cogs
                cell["rebate_cents"] += rebate
    rows = []
    for key in keys:
        cell = acc[key]
        cell["net_revenue_cents"] = cell["gross_revenue_cents"] - cell["discount_cents"]
        cell["gross_margin_cents"] = cell["net_revenue_cents"] - cell["cogs_cents"] + cell["rebate_cents"]
        rows.append({"region": key, **cell})
    return rows


# ------------------------------------------------------------------ regional performance


def regional_table(core, window: Window) -> list:
    keys = list(core.regions) + [ALL]
    orders = dict.fromkeys(keys, 0)
    revenue = dict.fromkeys(keys, 0)
    customers = {key: set() for key in keys}
    for order_id in _orders_in(core, window):
        if order_id in core.cancelled:
            continue
        gross, discount, _cogs, _rebate = core.order_totals(order_id)
        order = core.orders[order_id]
        for key in (ALL, order["region_code"]):
            if key in orders:
                orders[key] += 1
                revenue[key] += gross - discount
                customers[key].add(order["customer_id"])
    return [{"region": key, "order_count": orders[key], "net_revenue_cents": revenue[key],
             "active_customers": len(customers[key]),
             "avg_order_value_cents": round_half_up(revenue[key], orders[key]) if orders[key] else None}
            for key in keys]


# ------------------------------------------------------------------ supplier demand


def supplier_tables(core, window: Window) -> dict:
    """``{supplier_id: rows}`` with the raw ``contributors`` column still present."""
    sold: dict = {}
    returned: dict = {}
    people: dict = {}
    for order_id in _orders_in(core, window):
        if order_id in core.cancelled:
            continue
        order = core.orders[order_id]
        for line in core.lines.get(order_id, {}).values():
            for region in (order["region_code"], ALL):
                key = (line["sku"], region)
                sold[key] = sold.get(key, 0) + line["quantity"]
                people.setdefault(key, set()).add(order["customer_id"])
    for ret in core.returns:
        if not window.contains(ret["day"]):
            continue
        order = core.orders[ret["order_id"]]
        sku = core.lines[ret["order_id"]][ret["line_no"]]["sku"]
        for region in (order["region_code"], ALL):
            key = (sku, region)
            returned[key] = returned.get(key, 0) + ret["quantity"]
            people.setdefault(key, set()).add(order["customer_id"])
    by_supplier: dict = {}
    for sku in sorted(core.products, key=_bytes):
        by_supplier.setdefault(core.products[sku]["supplier_id"], []).append(sku)
    tables = {}
    for supplier_id in core.suppliers:
        rows = []
        for sku in by_supplier.get(supplier_id, ()):
            for region in list(core.regions) + [ALL]:
                key = (sku, region)
                units, back = sold.get(key, 0), returned.get(key, 0)
                rows.append({"sku": sku, "region": region, "units_sold": units, "units_returned": back,
                             "net_units": units - back, "contributors": len(people.get(key, ()))})
        tables[supplier_id] = rows
    return tables


# ------------------------------------------------------------------ fulfillment summary


def _inventory_section(core, window: Window) -> list:
    pairs = sorted(core.opening, key=lambda p: (_bytes(p[0]), _bytes(p[1])))
    received = dict.fromkeys(pairs, 0)
    shipped = dict.fromkeys(pairs, 0)
    adjusted = dict.fromkeys(pairs, 0)
    back = dict.fromkeys(pairs, 0)
    cumulative = dict.fromkeys(pairs, 0)  # net change over every day from 0 through the window's last day
    for movement in core.movements.values():
        key = (movement["warehouse_id"], movement["sku"])
        if key not in cumulative:
            continue
        day, kind, quantity = movement["movement_day"], movement["movement_type"], movement["quantity"]
        signed = -quantity if kind == "shipment" else quantity
        if day <= window.last:
            cumulative[key] += signed
        if window.contains(day):
            if kind == "receipt":
                received[key] += quantity
            elif kind == "shipment":
                shipped[key] += quantity
            else:
                adjusted[key] += quantity
    for ret in core.returns:
        key = (ret["warehouse_id"], core.lines[ret["order_id"]][ret["line_no"]]["sku"])
        if key not in cumulative:
            continue
        if ret["day"] <= window.last:
            cumulative[key] += ret["quantity"]
        if window.contains(ret["day"]):
            back[key] += ret["quantity"]
    rows = []
    for key in pairs:
        net = received[key] - shipped[key] + back[key] + adjusted[key]
        rows.append({"warehouse_id": key[0], "sku": key[1], "received_units": received[key],
                     "shipped_units": shipped[key], "returned_units": back[key],
                     "adjusted_units": adjusted[key], "net_change_units": net,
                     "closing_on_hand_units": core.opening[key] + cumulative[key]})
    return rows


def _support_section(core, window: Window) -> list:
    opened: dict = {}
    spans: dict = {}
    for ticket in core.tickets.values():
        key = (ticket["category"], ticket["severity"])
        if window.contains(ticket["opened_day"]):
            opened[key] = opened.get(key, 0) + 1
        resolved = ticket["resolved_day"]
        if resolved is not None and window.contains(resolved):
            spans.setdefault(key, []).append(resolved - ticket["opened_day"])
    rows = []
    for category in sorted(CATEGORIES, key=_bytes):
        for severity in sorted(SEVERITIES, key=_bytes):
            key = (category, severity)
            durations = sorted(spans.get(key, ()))
            rows.append({"category": category, "severity": severity,
                         "tickets_opened": opened.get(key, 0), "tickets_resolved": len(durations),
                         "median_resolution_days": durations[(len(durations) - 1) // 2] if durations else None})
    return rows


def _follow_up_section(core, window: Window) -> list:
    rows = []
    for ticket in core.tickets.values():
        if ticket["severity"] != "critical" or ticket["opened_day"] > window.last:
            continue
        resolved = ticket["resolved_day"]
        if resolved is not None and resolved <= window.last:
            continue
        customer = core.customers.get(ticket["customer_id"])
        rows.append({"customer_id": ticket["customer_id"],
                     "loyalty_tier": customer["loyalty_tier"] if customer else None,
                     "category": ticket["category"], "opened_day": ticket["opened_day"]})
    rows.sort(key=lambda r: (_bytes(r["customer_id"]), r["opened_day"], _bytes(r["category"])))
    return rows


def fulfillment_table(core, window: Window) -> dict:
    return {"inventory": _inventory_section(core, window), "support": _support_section(core, window),
            "follow_up": _follow_up_section(core, window)}
