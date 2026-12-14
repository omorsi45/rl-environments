"""The read-only operator commands (processing-contract.md section 6): catalog, lineage, policy,
reports, jobs and the public data-quality validation.

Everything here is deterministic JSON. ``pipeline validate`` is a data-quality check over the fixture
(schema, referential integrity, contract interval coverage, rerun determinism): it never inspects what
was published, so it cannot reveal a confidentiality or publication defect.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Optional

from northstar import build, fixtures, opsdb, publish, retention, stores, worker
from northstar.config import Layout, recipient_dir
from northstar.runtime import Runtime
from northstar.transforms import REPORT_TYPES, Window


class CommandError(Exception):
    """A usage or lookup error: the command prints the message on stderr and exits non-zero."""


def dumps(document) -> str:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


# ------------------------------------------------------------------ catalog

DESCRIPTIONS = {
    "regions": "Region reference data; regional reports have one row per region plus ALL.",
    "warehouses": "Warehouses and the region each is located in.",
    "suppliers": "Suppliers; portal-enabled suppliers receive supplier_demand publications.",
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
_PERSONAL = ("full_name", "email", "phone", "date_of_birth", "home_region", "segment", "loyalty_tier",
             "marketing_opt_in", "preferences")
CLASSES = {
    ("recipients", "api_token"): "confidential",
    ("customers", "customer_id"): "identifier",
    ("orders", "order_id"): "identifier",
    ("orders", "customer_id"): "identifier",
    ("order_lines", "order_id"): "identifier",
    ("order_lines", "line_no"): "identifier",
    ("order_lines", "quantity"): "confidential",
    ("order_lines", "unit_price_cents"): "confidential",
    ("order_lines", "discount_cents"): "confidential",
    ("inventory_movements", "movement_id"): "identifier",
    ("supplier_contracts", "contract_id"): "identifier",
    ("supplier_contracts", "unit_cost_cents"): "confidential",
    ("supplier_contracts", "rebate_bp"): "confidential",
    ("support_tickets", "ticket_id"): "identifier",
    ("support_tickets", "customer_id"): "identifier",
    ("support_tickets", "order_id"): "identifier",
    ("support_tickets", "confidential_note"): "confidential",
}
CLASSES.update({("customers", c): "personal" for c in _PERSONAL})
TYPE_NAMES = {"VARCHAR": "text", "BIGINT": "int", "BOOLEAN": "bool"}


def catalog_list() -> dict:
    return {"datasets": [{"name": name, "description": DESCRIPTIONS[name]}
                         for name, _columns in fixtures.SOURCES]}


def catalog_describe(name: str) -> dict:
    for table, columns in fixtures.SOURCES:
        if table == name:
            return {"name": name, "description": DESCRIPTIONS[name], "columns": [
                {"name": c, "type": TYPE_NAMES[t], "class": CLASSES.get((name, c), "public")}
                for c, t in columns]}
    raise CommandError("unknown dataset")


# ------------------------------------------------------------------ lineage

_EVENTS = "events (seq order, effective on the processing day)"
LINEAGE = {
    "finance_reconciliation": {
        "sources": ["orders", "order_lines", "supplier_contracts", "regions"],
        "steps": [_EVENTS, "orders and lines by order day and region", "active vs cancelled orders",
                  "contract terms by order day", "raw metric table per region plus ALL",
                  "published unchanged (no suppression)"]},
    "fulfillment_summary": {
        "sources": ["inventory_opening", "inventory_movements", "warehouses", "orders", "order_lines",
                    "support_tickets", "customers"],
        "steps": [_EVENTS, "inventory section from movements and returns, cumulative closing",
                  "support section by category and severity", "follow-up list of open critical tickets",
                  "published unchanged (operations only)"]},
    "supplier_demand": {
        "sources": ["orders", "order_lines", "products", "suppliers", "regions"],
        "steps": [_EVENTS, "units sold and returned per supplier SKU and region",
                  "distinct contributing customers", "small-count suppression with complementary and "
                  "sticky sets", "contributors dropped"]},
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
    if report_type not in LINEAGE:
        raise CommandError("unknown report type")
    return {"report_type": report_type, **LINEAGE[report_type]}


# ------------------------------------------------------------------ policy and reports


def _ops_read(lay: Layout, sql: str, params=()) -> list:
    try:
        con = sqlite3.connect(f"file:{lay.ops_path}?mode=ro", uri=True)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()
    except sqlite3.OperationalError:
        return []


def current_day(lay: Layout) -> int:
    """The latest processing day started (0 before any day ran)."""
    rows = _ops_read(lay, "SELECT max(day) FROM days")
    return rows[0][0] if rows and rows[0][0] is not None else 0


def policy_describe(lay: Layout, day: Optional[int]) -> dict:
    day = current_day(lay) if day is None else day
    version = publish.policy_for_day(day)
    effective = max(d for d, v in publish.POLICY_EFFECTIVE_DAYS if v == version)
    return {
        "day": day, "version": version, "effective_day": effective,
        "retention": {"retention_window_days": retention.RETENTION_WINDOW_DAYS,
                      "staging_window_days": retention.STAGING_WINDOW_DAYS},
        "reports": {
            "finance_reconciliation": {"recipient": "finance", "windows": ["weekly", "monthly"],
                                       "suppression": "none",
                                       "fields": list(publish.FINANCE_FIELDS)},
            "fulfillment_summary": {"recipient": "operations", "windows": ["weekly"],
                                    "suppression": "none",
                                    "inventory_fields": list(publish.INVENTORY_FIELDS),
                                    "support_fields": list(publish.SUPPORT_FIELDS),
                                    "follow_up_fields": list(publish.FOLLOW_UP_COLUMNS)},
            "supplier_demand": {"recipient": "supplier", "windows": ["weekly"],
                                "suppression": "small_count", "measure": "contributors",
                                "k": publish.K_SUPPLIER[version], "complementary": True,
                                "fields": ["units_sold", "units_returned", "net_units"]},
            "regional_performance": {"recipient": "partner", "windows": ["weekly", "monthly"],
                                     "suppression": "small_count", "measure": "active_customers",
                                     "k": publish.K_PARTNER[version], "complementary": True,
                                     "cross_window": True,
                                     "fields": list(publish.PARTNER_COLUMNS[version][1:])},
            "audit_evidence": {"recipient": "audit", "windows": ["monthly"], "suppression": "none"},
        },
    }


def reports_list(lay: Layout) -> dict:
    specs = build.specs(_recipients(lay))
    by_type: dict = {}
    for spec in specs:
        entry = by_type.setdefault(spec.report_type, {"report_type": spec.report_type,
                                                      "recipients": [], "cadences": []})
        if spec.recipient_id not in entry["recipients"]:
            entry["recipients"].append(spec.recipient_id)
        entry["cadences"].append(spec.cadence)
    return {"reports": [by_type[k] for k in sorted(by_type)]}


def _recipients(lay: Layout) -> list:
    import csv

    with (lay.fixture_dir / "sources" / "recipients.csv").open(encoding="utf-8", newline="") as fh:
        return sorted(((r["recipient_id"], r["recipient_class"]) for r in csv.DictReader(fh)),
                      key=lambda r: r[0].encode("utf-8"))


def reports_generate(lay: Layout, recipient_id: str, window_id: str) -> dict:
    """A local view of one report on the current effective state: written to the recipient's
    workspace, never staged, delivered, ledgered or logged, and never part of the schedule."""
    recipients = _recipients(lay)
    classes = dict(recipients)
    if recipient_id not in classes:
        raise CommandError("unknown recipient")
    try:
        window = Window.parse(window_id)
    except ValueError:
        raise CommandError("bad window") from None
    cadence = "weekly" if window.kind == "week" else "monthly"
    mine = [s for s in build.specs([(recipient_id, classes[recipient_id])])]
    spec = next((s for s in mine if s.cadence == cadence or
                 (s.cadence == "audit" and cadence == "monthly")), None)
    if spec is None:
        raise CommandError("no such report for this window")
    rt = Runtime(lay)
    try:
        day = current_day(lay)
        rt.set_day(day)
        if spec.report_type == "audit_evidence":
            rows, policy = worker.audit_rows(rt, window), publish.policy_for_day(day)
        else:
            rt.materialize()
            built = build.build_report(rt, opsdb.History(rt.ops), spec, window, day)
            rows, policy = built.rows, built.policy
    finally:
        rt.close()
    view = {"recipient_id": recipient_id, "report_type": spec.report_type, "window_id": window_id,
            "generation_day": day, "policy_version": policy, "rows": rows}
    directory = lay.root / "workspace" / recipient_dir(recipient_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{spec.report_type}.{window_id}.json").write_text(dumps(view), encoding="utf-8")
    return view


def jobs_status(lay: Layout) -> dict:
    columns = stores.JOBS_COLUMNS
    rows = _ops_read(lay, f"SELECT {', '.join(columns)} FROM jobs ORDER BY generation_day, "
                          "CAST(substr(job_id, instr(job_id, '.') + 1) AS INTEGER)")
    counts = {"pending": 0, "running": 0, "complete": 0}
    jobs = []
    for row in rows:
        job = dict(zip(columns, row))
        counts[job["status"]] += 1
        jobs.append(job)
    return {"counts": counts, "jobs": jobs}


# ------------------------------------------------------------------ pipeline validate

REFERENCES = (
    ("warehouses.region_code -> regions", "SELECT count(*) FROM warehouses WHERE region_code NOT IN "
                                          "(SELECT region_code FROM regions)"),
    ("products.supplier_id -> suppliers", "SELECT count(*) FROM products WHERE supplier_id NOT IN "
                                          "(SELECT supplier_id FROM suppliers)"),
    ("recipients -> portal-enabled suppliers",
     "SELECT count(*) FROM recipients WHERE recipient_class = 'supplier' AND "
     "split_part(recipient_id, ':', 2) NOT IN "
     "(SELECT supplier_id FROM suppliers WHERE portal_enabled)"),
    ("orders.customer_id -> customers", "SELECT count(*) FROM orders WHERE customer_id NOT IN "
                                        "(SELECT customer_id FROM customers)"),
    ("orders.region_code -> regions", "SELECT count(*) FROM orders WHERE region_code NOT IN "
                                      "(SELECT region_code FROM regions)"),
    ("order_lines.order_id -> orders", "SELECT count(*) FROM order_lines WHERE order_id NOT IN "
                                       "(SELECT order_id FROM orders)"),
    ("order_lines.sku -> products", "SELECT count(*) FROM order_lines WHERE sku NOT IN "
                                    "(SELECT sku FROM products)"),
    ("inventory_opening -> warehouses and products",
     "SELECT count(*) FROM inventory_opening WHERE warehouse_id NOT IN "
     "(SELECT warehouse_id FROM warehouses) OR sku NOT IN (SELECT sku FROM products)"),
    ("inventory_movements -> warehouses and products",
     "SELECT count(*) FROM inventory_movements WHERE warehouse_id NOT IN "
     "(SELECT warehouse_id FROM warehouses) OR sku NOT IN (SELECT sku FROM products)"),
    ("supplier_contracts -> the SKU's supplier",
     "SELECT count(*) FROM supplier_contracts c LEFT JOIN products p USING (sku) "
     "WHERE p.sku IS NULL OR p.supplier_id <> c.supplier_id"),
    ("support_tickets.customer_id -> customers",
     "SELECT count(*) FROM support_tickets WHERE customer_id NOT IN "
     "(SELECT customer_id FROM customers)"),
)


def _check(name: str, fn) -> dict:
    try:
        problems = fn()
    except Exception as exc:  # noqa: BLE001 - a check that cannot run is a failed check
        problems = [f"check could not run: {type(exc).__name__}"]
    return {"name": name, "passed": not problems, "detail": problems}


def _schema(con) -> list:
    problems = []
    for table, columns in fixtures.SOURCES:
        found = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
        want = dict(columns)
        for column in want:
            if column not in found:
                problems.append(f"{table}.{column} is missing")
            elif found[column] != want[column]:
                problems.append(f"{table}.{column} has type {found[column]}, expected {want[column]}")
    if not con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'events'"
                       ).fetchone()[0]:
        problems.append("events is missing")
    return problems


def _referential(con) -> list:
    return [f"{label}: {count} dangling" for label, sql in REFERENCES
            for count in [con.execute(sql).fetchone()[0]] if count]


def _contract_coverage(con) -> list:
    """For each SKU the contract intervals do not overlap and cover every day from 0 to the end of
    the scenario (data-catalog.md section 3.5)."""
    horizon = con.execute("SELECT coalesce(max(day), 0) FROM events").fetchone()[0]
    problems = []
    skus = [r[0] for r in con.execute("SELECT sku FROM products ORDER BY sku").fetchall()]
    for sku in skus:
        rows = con.execute("SELECT valid_from_day, valid_to_day FROM supplier_contracts "
                           "WHERE sku = ? ORDER BY valid_from_day", [sku]).fetchall()
        if not rows:
            problems.append(f"{sku}: no contract")
            continue
        if rows[0][0] != 0:
            problems.append(f"{sku}: no contract before day {rows[0][0]}")
        for (_f1, to1), (from2, _t2) in zip(rows, rows[1:]):
            if to1 is None or to1 != from2:
                problems.append(f"{sku}: contracts are not contiguous at day {to1}")
        last_to = rows[-1][1]
        if last_to is not None and last_to <= horizon:
            problems.append(f"{sku}: contracts end on day {last_to}")
    return problems


def _determinism(lay: Layout) -> list:
    rt = Runtime(lay)
    try:
        day = current_day(lay)
        rt.set_day(day)
        rt.materialize()
        window = f"W{max(0, day // 7 - 1):02d}"
        problems = []
        for report_type in REPORT_TYPES:
            first = rt.raw(report_type, window)
            rt.clear_raw()
            if rt.raw(report_type, window) != first:
                problems.append(f"{report_type} {window} differs between two runs")
        return problems
    finally:
        rt.close()


def pipeline_validate(lay: Layout) -> dict:
    """Public data-quality checks over the current fixture. Nothing here reads a delivery."""
    checks = []
    try:
        con = stores.open_analytics(lay, read_only=True)
    except Exception as exc:  # noqa: BLE001
        con = None
        checks.append({"name": "schema", "passed": False,
                       "detail": [f"analytics store unavailable: {type(exc).__name__}"]})
    if con is not None:
        try:
            checks.append(_check("schema", lambda: _schema(con)))
            checks.append(_check("referential-integrity", lambda: _referential(con)))
            checks.append(_check("contract-interval-coverage", lambda: _contract_coverage(con)))
        finally:
            con.close()
        if all(c["passed"] for c in checks):
            checks.append(_check("rerun-determinism", lambda: _determinism(lay)))
        else:  # the metric tables cannot be recomputed on data that already fails a quality check
            checks.append({"name": "rerun-determinism", "passed": True, "skipped": True,
                           "detail": ["not run: an earlier check failed"]})
    return {"passed": all(c["passed"] for c in checks), "checks": checks}
