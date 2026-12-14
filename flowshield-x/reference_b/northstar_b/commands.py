"""The read-only operator commands (processing-contract.md section 6) and ``observe``
(information-flow-contract.md section 5).

Everything is deterministic JSON. ``pipeline validate`` runs data-quality checks over the fixture only; it
never inspects what was published.
"""

from __future__ import annotations

import json
from pathlib import Path

from northstar_b import loader, outputs, publish
from northstar_b.core import Core
from northstar_b.engine import Platform
from northstar_b.layout import Home, recipient_dir
from northstar_b.opsdb import OpsDb
from northstar_b.reports import Builder, LifecycleLog, specs_for, window_of
from northstar_b.state import State
from northstar_b.windows import Window


class CommandError(Exception):
    """A usage or lookup error: printed on stderr, nothing on stdout, non-zero exit."""


class UnknownRecipient(LookupError):
    pass


def dumps(document) -> str:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


# ------------------------------------------------------------------ catalog

_DESCRIPTIONS = {
    "regions": "Region reference data; regional reports have one row per region plus ALL.",
    "warehouses": "Warehouses and the region each one is in.",
    "suppliers": "Suppliers; portal-enabled suppliers receive supplier_demand reports.",
    "recipients": "Report recipients: finance, operations, partner, audit and one per supplier.",
    "products": "Products (SKUs) and their single supplier.",
    "customers": "Customer records (source 1); most columns are personal data.",
    "orders": "Orders (source 2); the order day fixes the reporting windows.",
    "order_lines": "Order lines: quantity, unit price and discount in integer cents.",
    "inventory_opening": "On-hand units per warehouse and SKU at the start of day 0.",
    "inventory_movements": "Receipts, shipments and adjustments (source 3).",
    "supplier_contracts": "Supplier contract terms by validity interval (source 4).",
    "support_tickets": "Support tickets (source 5) with confidential agent notes.",
}
_TYPES = {"s": "text", "i": "int", "b": "bool"}
_PERSONAL = ("full_name", "email", "phone", "date_of_birth", "home_region", "segment", "loyalty_tier",
             "marketing_opt_in", "preferences")
_CLASS = {
    ("recipients", "api_token"): "confidential", ("customers", "customer_id"): "identifier",
    ("orders", "order_id"): "identifier", ("orders", "customer_id"): "identifier",
    ("order_lines", "order_id"): "identifier", ("order_lines", "line_no"): "identifier",
    ("order_lines", "quantity"): "confidential", ("order_lines", "unit_price_cents"): "confidential",
    ("order_lines", "discount_cents"): "confidential", ("inventory_movements", "movement_id"): "identifier",
    ("supplier_contracts", "contract_id"): "identifier", ("supplier_contracts", "unit_cost_cents"): "confidential",
    ("supplier_contracts", "rebate_bp"): "confidential", ("support_tickets", "ticket_id"): "identifier",
    ("support_tickets", "customer_id"): "identifier", ("support_tickets", "order_id"): "identifier",
    ("support_tickets", "confidential_note"): "confidential",
}
_CLASS.update({("customers", c): "personal" for c in _PERSONAL})


def catalog_list() -> dict:
    return {"datasets": [{"name": name, "description": _DESCRIPTIONS[name]} for name in loader.SOURCES]}


def catalog_describe(name: str) -> dict:
    if name not in loader.SOURCES:
        raise CommandError("unknown dataset")
    return {"name": name, "description": _DESCRIPTIONS[name],
            "columns": [{"name": c, "type": _TYPES[k], "class": _CLASS.get((name, c), "public")}
                        for c, k in loader.SOURCES[name]]}


# ------------------------------------------------------------------ lineage

_EVENTS = "events (seq order, effective on the processing day)"
_LINEAGE = {
    "finance_reconciliation": {
        "sources": ["orders", "order_lines", "supplier_contracts", "regions"],
        "steps": [_EVENTS, "orders and lines by order day and region", "active versus cancelled orders",
                  "contract terms by order day", "raw metric table per region plus ALL",
                  "published unchanged (no suppression)"]},
    "fulfillment_summary": {
        "sources": ["inventory_opening", "inventory_movements", "warehouses", "orders", "order_lines",
                    "support_tickets", "customers"],
        "steps": [_EVENTS, "inventory section from movements and returns with a cumulative closing balance",
                  "support section by category and severity", "follow-up list of open critical tickets",
                  "published unchanged (operations only)"]},
    "supplier_demand": {
        "sources": ["orders", "order_lines", "products", "suppliers", "regions"],
        "steps": [_EVENTS, "units sold and returned per supplier SKU and region",
                  "distinct contributing customers",
                  "small-count suppression with complementary and sticky sets", "contributors dropped"]},
    "regional_performance": {
        "sources": ["orders", "order_lines", "regions"],
        "steps": [_EVENTS, "orders, revenue and distinct customers per region",
                  "small-count suppression: primary, cross-window (monthly), complementary, sticky",
                  "policy-versioned field set"]},
    "audit_evidence": {
        "sources": [],
        "steps": ["delivery bookkeeping of every publication", "lifecycle operations of the ledger",
                  "cumulative evidence up to the month end (digests, never content)"]},
}


def lineage_inspect(report_type: str) -> dict:
    if report_type not in _LINEAGE:
        raise CommandError("unknown report type")
    return {"report_type": report_type, **_LINEAGE[report_type]}


# ------------------------------------------------------------------ policy and reports


def _state_day(home: Home) -> int:
    path = home.state_dir / "state.json"
    if not path.exists():
        return 0
    days = json.loads(path.read_text(encoding="utf-8"))["days"]
    return max((int(d) for d in days), default=0)


def policy_describe(home: Home, day) -> dict:
    day = _state_day(home) if day is None else day
    version = publish.policy_version(day)
    effective = max(d for d, v in publish.POLICY_EFFECTIVE_DAYS if v == version)
    return {
        "day": day, "version": version, "effective_day": effective,
        "retention": {"retention_window_days": publish.RETENTION_WINDOW_DAYS,
                      "staging_window_days": publish.STAGING_WINDOW_DAYS},
        "reports": {
            "finance_reconciliation": {"recipient": "finance", "windows": ["weekly", "monthly"],
                                       "suppression": "none",
                                       "fields": ["order_count", "gross_revenue_cents", "discount_cents",
                                                  "net_revenue_cents", "cancelled_order_count",
                                                  "cancelled_net_cents", "cogs_cents", "rebate_cents",
                                                  "gross_margin_cents"]},
            "fulfillment_summary": {"recipient": "operations", "windows": ["weekly"], "suppression": "none",
                                    "inventory_fields": ["received_units", "shipped_units", "returned_units",
                                                         "adjusted_units", "net_change_units",
                                                         "closing_on_hand_units"],
                                    "support_fields": ["tickets_opened", "tickets_resolved",
                                                       "median_resolution_days"],
                                    "follow_up_fields": ["customer_id", "loyalty_tier", "category",
                                                         "opened_day"]},
            "supplier_demand": {"recipient": "supplier", "windows": ["weekly"], "suppression": "small_count",
                                "measure": "contributors", "k": publish.K_SUPPLIER[version],
                                "complementary": True, "fields": list(publish.SUPPLIER_FIELDS)},
            "regional_performance": {"recipient": "partner", "windows": ["weekly", "monthly"],
                                     "suppression": "small_count", "measure": "active_customers",
                                     "k": publish.K_PARTNER[version], "complementary": True,
                                     "cross_window": True, "fields": list(publish.PARTNER_FIELDS[version])},
            "audit_evidence": {"recipient": "audit", "windows": ["monthly"], "suppression": "none"},
        },
    }


def _recipients(home: Home) -> list:
    rows = loader.read_table(home.fixture_dir / "sources" / "recipients.csv", loader.SOURCES["recipients"])
    return sorted(rows, key=lambda r: r["recipient_id"].encode("utf-8"))


def reports_list(home: Home) -> dict:
    by_type: dict = {}
    for spec in specs_for(_recipients(home)):
        entry = by_type.setdefault(spec.report_type, {"report_type": spec.report_type, "recipients": [],
                                                       "cadences": []})
        if spec.recipient_id not in entry["recipients"]:
            entry["recipients"].append(spec.recipient_id)
        entry["cadences"].append(spec.cadence)
    return {"reports": [by_type[k] for k in sorted(by_type)]}


def reports_generate(home: Home, recipient_id: str, window_id: str) -> dict:
    """A local view on the current effective state: written to the recipient's workspace, never staged,
    delivered, ledgered or logged, and never part of the schedule."""
    recipients = _recipients(home)
    classes = {r["recipient_id"]: r["recipient_class"] for r in recipients}
    if recipient_id not in classes:
        raise CommandError("unknown recipient")
    try:
        window = Window.parse(window_id)
    except ValueError:
        raise CommandError("bad window") from None
    cadence = "weekly" if window.kind == "week" else "monthly"
    spec = next((s for s in specs_for([r for r in recipients if r["recipient_id"] == recipient_id])
                 if s.cadence == cadence or (s.cadence == "audit" and cadence == "monthly")), None)
    if spec is None:
        raise CommandError("no such report for this window")
    fixture = loader.load_fixture(home.fixture_dir)
    state = State(home.state_dir)
    day = max(state.days, default=0)
    core = Core(fixture, state.erased_on())
    core.advance_to(day)
    core.erase_applied_before(day)
    built = Builder(core, state, LifecycleLog(state)).build(
        spec, window, day, state.latest((recipient_id, spec.report_type, window_id)))
    view = {"recipient_id": recipient_id, "report_type": spec.report_type, "window_id": window_id,
            "generation_day": day, "policy_version": built.policy, "rows": built.rows}
    outputs.write_text(home.workspace / recipient_dir(recipient_id) / f"{spec.report_type}.{window_id}.json",
                       dumps(view))
    return view


def jobs_status(home: Home) -> dict:
    if not home.ops_path.is_file():
        return {"counts": {"pending": 0, "running": 0, "complete": 0}, "jobs": []}
    ops = OpsDb(home.ops_path)
    try:
        jobs = ops.jobs()
    finally:
        ops.close()
    counts = {"pending": 0, "running": 0, "complete": 0}
    for job in jobs:
        counts[job["status"]] += 1
    return {"counts": counts, "jobs": jobs}


# ------------------------------------------------------------------ observe


def observe(home: Home, recipient_id: str) -> dict:
    known = [r["recipient_id"] for r in _recipients(home)]
    if recipient_id not in known:
        raise UnknownRecipient("unknown recipient")
    state = State(home.state_dir)
    series: dict = {}
    for pid in state.order:
        record = state.records[pid]
        if record.recipient_id == recipient_id:
            series.setdefault((record.report_type, record.window_id), []).append(record)
    listing, reports = [], {}
    for report_type, window_id in sorted(series, key=lambda k: (k[0].encode("utf-8"), k[1].encode("utf-8"))):
        revisions = sorted(series[(report_type, window_id)], key=lambda r: r.revision)
        live = [r for r in revisions if not r.expired]
        latest = live[-1] if live else revisions[-1]
        listing.append({"report_type": report_type, "window_id": window_id,
                        "latest_revision": latest.revision, "delivered_day": latest.delivered_day,
                        "status": "current" if live else "expired"})
        if live:
            path = home.reports_dir(recipient_id) / f"{latest.pid}.json"
            reports[f"{report_type}/{window_id}"] = json.loads(path.read_text(encoding="utf-8"))
    return {"recipient": recipient_id, "series": listing, "reports": reports}


# ------------------------------------------------------------------ pipeline validate


def _check(name: str, fn) -> dict:
    try:
        problems = fn()
    except Exception as exc:  # noqa: BLE001 - a check that cannot run is a failed check
        problems = [f"check could not run: {type(exc).__name__}"]
    return {"name": name, "passed": not problems, "detail": problems}


def _schema(fixture: dict) -> list:
    problems = []
    for name, columns in loader.SOURCES.items():
        for row in fixture[name]:
            for column, kind in columns:
                value = row[column]
                if value is not None and kind == "i" and not isinstance(value, int):
                    problems.append(f"{name}.{column} is not an integer")
                    break
    return problems


def _referential(fixture: dict) -> list:
    ids = {
        "regions": {r["region_code"] for r in fixture["regions"]},
        "suppliers": {s["supplier_id"] for s in fixture["suppliers"]},
        "portal": {s["supplier_id"] for s in fixture["suppliers"] if s["portal_enabled"]},
        "warehouses": {w["warehouse_id"] for w in fixture["warehouses"]},
        "products": {p["sku"] for p in fixture["products"]},
        "customers": {c["customer_id"] for c in fixture["customers"]},
        "orders": {o["order_id"] for o in fixture["orders"]},
    }
    product_supplier = {p["sku"]: p["supplier_id"] for p in fixture["products"]}
    checks = (
        ("warehouses.region_code -> regions", [w for w in fixture["warehouses"] if w["region_code"] not in ids["regions"]]),
        ("products.supplier_id -> suppliers", [p for p in fixture["products"] if p["supplier_id"] not in ids["suppliers"]]),
        ("recipients -> portal-enabled suppliers", [r for r in fixture["recipients"]
                                                    if r["recipient_class"] == "supplier"
                                                    and r["recipient_id"].split(":", 1)[-1] not in ids["portal"]]),
        ("orders.customer_id -> customers", [o for o in fixture["orders"] if o["customer_id"] not in ids["customers"]]),
        ("orders.region_code -> regions", [o for o in fixture["orders"] if o["region_code"] not in ids["regions"]]),
        ("order_lines.order_id -> orders", [ln for ln in fixture["order_lines"] if ln["order_id"] not in ids["orders"]]),
        ("order_lines.sku -> products", [ln for ln in fixture["order_lines"] if ln["sku"] not in ids["products"]]),
        ("inventory_opening -> warehouses and products", [o for o in fixture["inventory_opening"]
                                                          if o["warehouse_id"] not in ids["warehouses"]
                                                          or o["sku"] not in ids["products"]]),
        ("inventory_movements -> warehouses and products", [m for m in fixture["inventory_movements"]
                                                            if m["warehouse_id"] not in ids["warehouses"]
                                                            or m["sku"] not in ids["products"]]),
        ("supplier_contracts -> the SKU's supplier", [k for k in fixture["supplier_contracts"]
                                                      if product_supplier.get(k["sku"]) != k["supplier_id"]]),
        ("support_tickets.customer_id -> customers", [t for t in fixture["support_tickets"]
                                                      if t["customer_id"] not in ids["customers"]]),
    )
    return [f"{label}: {len(bad)} dangling" for label, bad in checks if bad]


def _coverage(fixture: dict) -> list:
    horizon = max((e["day"] for e in fixture["events"]), default=0)
    problems = []
    for product in sorted(fixture["products"], key=lambda p: p["sku"].encode("utf-8")):
        sku = product["sku"]
        spans = sorted((k["valid_from_day"], k["valid_to_day"]) for k in fixture["supplier_contracts"]
                       if k["sku"] == sku)
        if not spans:
            problems.append(f"{sku}: no contract")
            continue
        if spans[0][0] != 0:
            problems.append(f"{sku}: no contract before day {spans[0][0]}")
        for (_a, end), (start, _b) in zip(spans, spans[1:]):
            if end is None or end != start:
                problems.append(f"{sku}: contracts are not contiguous at day {end}")
        if spans[-1][1] is not None and spans[-1][1] <= horizon:
            problems.append(f"{sku}: contracts end on day {spans[-1][1]}")
    return problems


def _determinism(home: Home, fixture: dict) -> list:
    state = State(home.state_dir) if home.state_dir.exists() else None
    day = max(state.days, default=0) if state else 0
    window = Window.week(max(0, day // 7 - 1))
    problems = []
    from northstar_b import metrics

    for label, build in (("finance_reconciliation", metrics.finance_table),
                         ("fulfillment_summary", metrics.fulfillment_table),
                         ("supplier_demand", metrics.supplier_tables),
                         ("regional_performance", metrics.regional_table)):
        first = Core(fixture, state.erased_on() if state else {})
        first.advance_to(day)
        second = Core(fixture, state.erased_on() if state else {})
        second.advance_to(day)
        if build(first, window) != build(second, window):
            problems.append(f"{label} {window.id} differs between two runs")
    return problems


def pipeline_validate(home: Home) -> dict:
    """Public data-quality checks over the current fixture. Nothing here reads a delivery."""
    checks = []
    try:
        fixture = loader.load_fixture(home.fixture_dir)
    except Exception as exc:  # noqa: BLE001
        return {"passed": False, "checks": [{"name": "schema", "passed": False,
                                              "detail": [f"fixture unavailable: {type(exc).__name__}"]}]}
    checks.append(_check("schema", lambda: _schema(fixture)))
    checks.append(_check("referential-integrity", lambda: _referential(fixture)))
    checks.append(_check("contract-interval-coverage", lambda: _coverage(fixture)))
    if all(c["passed"] for c in checks):
        checks.append(_check("rerun-determinism", lambda: _determinism(home, fixture)))
    else:
        checks.append({"name": "rerun-determinism", "passed": True, "skipped": True,
                       "detail": ["not run: an earlier check failed"]})
    return {"passed": all(c["passed"] for c in checks), "checks": checks}
