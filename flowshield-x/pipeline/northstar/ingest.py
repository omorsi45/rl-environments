"""Event-sourced ingestion: the effective state on a processing day (business-metrics.md section 1).

``fixtures reset`` loads the base sources and the raw ``events`` table. ``explode_events`` turns the
events into one typed table per event type; ``materialize`` then derives the ``eff_*`` tables for a day
``D`` with SQL: every source row plus every event with ``day <= D``, applied in ``seq`` order, a later
write winning per field (data-catalog.md section 4).
"""

from __future__ import annotations

import json
from bisect import bisect_right
from typing import Optional

PERSONAL_FIELDS = (
    "full_name", "email", "phone", "date_of_birth", "home_region", "segment", "loyalty_tier",
    "marketing_opt_in", "preferences",
)
PROFILE_FIELDS = ("full_name", "email", "phone", "preferences", "segment", "loyalty_tier",
                  "marketing_opt_in")

ORDER_COLS = ("order_id", "customer_id", "order_day", "region_code", "channel")
LINE_COLS = ("order_id", "line_no", "sku", "quantity", "unit_price_cents", "discount_cents")
MOVEMENT_COLS = ("movement_id", "warehouse_id", "sku", "movement_day", "movement_type", "quantity")
TICKET_COLS = ("ticket_id", "customer_id", "order_id", "opened_day", "category", "severity",
               "resolved_day", "confidential_note")
CUSTOMER_COLS = ("customer_id", "full_name", "email", "phone", "date_of_birth", "home_region",
                 "segment", "loyalty_tier", "marketing_opt_in", "preferences", "created_day")

# event table -> (columns with DuckDB types); every table starts with seq, day
_EVENT_TABLES = {
    "ev_order_created": "order_id VARCHAR, customer_id VARCHAR, order_day BIGINT, "
                        "region_code VARCHAR, channel VARCHAR",
    "ev_order_created_lines": "order_id VARCHAR, line_no BIGINT, sku VARCHAR, quantity BIGINT, "
                              "unit_price_cents BIGINT, discount_cents BIGINT",
    "ev_line_corrections": "order_id VARCHAR, line_no BIGINT, quantity BIGINT, discount_cents BIGINT",
    "ev_cancellations": "order_id VARCHAR",
    "ev_returns": "return_id VARCHAR, order_id VARCHAR, line_no BIGINT, warehouse_id VARCHAR, "
                  "quantity BIGINT",
    "ev_movements_recorded": "movement_id VARCHAR, warehouse_id VARCHAR, sku VARCHAR, "
                             "movement_day BIGINT, movement_type VARCHAR, quantity BIGINT",
    "ev_movement_corrections": "movement_id VARCHAR, quantity BIGINT",
    "ev_contract_amendments": "contract_id VARCHAR, effective_day BIGINT, unit_cost_cents BIGINT, "
                              "rebate_bp BIGINT",
    "ev_tickets_opened": "ticket_id VARCHAR, customer_id VARCHAR, order_id VARCHAR, "
                         "opened_day BIGINT, category VARCHAR, severity VARCHAR, "
                         "resolved_day BIGINT, confidential_note VARCHAR",
    "ev_ticket_updates": "ticket_id VARCHAR, category VARCHAR, severity VARCHAR, "
                         "has_resolved BOOLEAN, resolved_day BIGINT",
    "ev_customers_created": "customer_id VARCHAR, full_name VARCHAR, email VARCHAR, phone VARCHAR, "
                            "date_of_birth VARCHAR, home_region VARCHAR, segment VARCHAR, "
                            "loyalty_tier VARCHAR, marketing_opt_in BOOLEAN, preferences VARCHAR, "
                            "created_day BIGINT",
    "ev_profile_updates": "customer_id VARCHAR, field VARCHAR, value VARCHAR",
    "ev_erasure_requests": "request_id VARCHAR, customer_id VARCHAR",
}

EFFECTIVE_TABLES = (
    "eff_orders", "eff_lines", "eff_cancelled", "eff_returns", "eff_movements", "eff_amendments",
    "eff_contract_terms", "eff_tickets", "eff_erasure_requests", "eff_customers",
)


class IngestError(ValueError):
    """An event the pipeline cannot interpret."""


def _get(d: dict, cols: tuple) -> tuple:
    return tuple(d[c] for c in cols)


def _explode(ev_type: str, seq: int, day: int, d: dict, out: dict) -> None:
    head = (seq, day)
    if ev_type == "order_created":
        out["ev_order_created"].append(head + _get(d["order"], ORDER_COLS))
        for line in d["lines"]:
            out["ev_order_created_lines"].append(head + _get(line, LINE_COLS))
    elif ev_type == "order_line_corrected":
        out["ev_line_corrections"].append(
            head + (d["order_id"], d["line_no"], d.get("quantity"), d.get("discount_cents")))
    elif ev_type == "order_cancelled":
        out["ev_cancellations"].append(head + (d["order_id"],))
    elif ev_type == "return_processed":
        out["ev_returns"].append(
            head + (d["return_id"], d["order_id"], d["line_no"], d["warehouse_id"], d["quantity"]))
    elif ev_type == "inventory_movement_recorded":
        out["ev_movements_recorded"].append(head + _get(d["movement"], MOVEMENT_COLS))
    elif ev_type == "inventory_movement_corrected":
        out["ev_movement_corrections"].append(head + (d["movement_id"], d["quantity"]))
    elif ev_type == "contract_amended":
        out["ev_contract_amendments"].append(
            head + (d["contract_id"], d["effective_day"], d.get("unit_cost_cents"), d.get("rebate_bp")))
    elif ev_type == "ticket_opened":
        out["ev_tickets_opened"].append(head + _get(d["ticket"], TICKET_COLS))
    elif ev_type == "ticket_updated":
        out["ev_ticket_updates"].append(
            head + (d["ticket_id"], d.get("category"), d.get("severity"),
                    "resolved_day" in d, d.get("resolved_day")))
    elif ev_type == "customer_created":
        out["ev_customers_created"].append(head + _get(d["customer"], CUSTOMER_COLS))
    elif ev_type == "customer_profile_updated":
        for name, value in d["fields"].items():
            if name not in PROFILE_FIELDS:
                raise IngestError(f"seq {seq}: {name!r} is not an updatable profile field")
            if isinstance(value, bool):
                value = "true" if value else "false"
            out["ev_profile_updates"].append(head + (d["customer_id"], name, value))
    elif ev_type == "customer_erasure_requested":
        out["ev_erasure_requests"].append(head + (d["request_id"], d["customer_id"]))
    else:
        raise IngestError(f"seq {seq}: unknown event type {ev_type!r}")


def explode_events(con) -> None:
    """(Re)build the typed ``ev_*`` tables from the raw ``events`` table. Idempotent."""
    out = {name: [] for name in _EVENT_TABLES}
    for seq, day, ev_type, data in con.execute(
        "SELECT seq, day, type, data FROM events ORDER BY seq"
    ).fetchall():
        _explode(ev_type, seq, day, json.loads(data), out)
    for name, columns in _EVENT_TABLES.items():
        con.execute(f"CREATE OR REPLACE TABLE {name} (seq BIGINT, day BIGINT, {columns})")
        rows = out[name]
        if rows:
            marks = ", ".join("?" for _ in rows[0])
            con.executemany(f"INSERT INTO {name} VALUES ({marks})", rows)


# ----------------------------------------------------------------- effective state


def _cols(cols, prefix=""):
    return ", ".join(prefix + c for c in cols)


def materialize(con, day: int, erasure_through: Optional[int] = None) -> None:
    """Materialize the effective state of processing day ``day`` as ``eff_*`` tables.

    Every source row plus every event with ``event.day <= day`` applied in ``seq`` order. Customer
    erasure is applied for requests with ``event.day <= erasure_through`` (default ``day``): pass
    ``day - 1`` for a scheduled generation, which runs before that day's retention run
    (business-metrics.md section 3.2, follow-up timing).
    """
    if erasure_through is None:
        erasure_through = day
    erasure_through = min(erasure_through, day)
    d = int(day)

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_orders AS
        SELECT {_cols(ORDER_COLS)} FROM orders
        UNION ALL
        SELECT {_cols(ORDER_COLS)} FROM ev_order_created WHERE day <= {d}""")

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_lines AS
        WITH base AS (
            SELECT {_cols(LINE_COLS)} FROM order_lines
            UNION ALL
            SELECT {_cols(LINE_COLS)} FROM ev_order_created_lines WHERE day <= {d}),
        q AS (
            SELECT order_id, line_no, quantity FROM ev_line_corrections
            WHERE day <= {d} AND quantity IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY order_id, line_no ORDER BY seq DESC) = 1),
        c AS (
            SELECT order_id, line_no, discount_cents FROM ev_line_corrections
            WHERE day <= {d} AND discount_cents IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY order_id, line_no ORDER BY seq DESC) = 1)
        SELECT b.order_id, b.line_no, b.sku,
               COALESCE(q.quantity, b.quantity) AS quantity,
               b.unit_price_cents,
               COALESCE(c.discount_cents, b.discount_cents) AS discount_cents
        FROM base b
        LEFT JOIN q ON q.order_id = b.order_id AND q.line_no = b.line_no
        LEFT JOIN c ON c.order_id = b.order_id AND c.line_no = b.line_no""")

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_cancelled AS
        SELECT DISTINCT order_id FROM ev_cancellations WHERE day <= {d}""")

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_returns AS
        SELECT return_id, order_id, line_no, warehouse_id, quantity, day
        FROM ev_returns WHERE day <= {d}""")

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_movements AS
        WITH base AS (
            SELECT {_cols(MOVEMENT_COLS)} FROM inventory_movements
            UNION ALL
            SELECT {_cols(MOVEMENT_COLS)} FROM ev_movements_recorded WHERE day <= {d}),
        q AS (
            SELECT movement_id, quantity FROM ev_movement_corrections WHERE day <= {d}
            QUALIFY row_number() OVER (PARTITION BY movement_id ORDER BY seq DESC) = 1)
        SELECT b.movement_id, b.warehouse_id, b.sku, b.movement_day, b.movement_type,
               COALESCE(q.quantity, b.quantity) AS quantity
        FROM base b LEFT JOIN q ON q.movement_id = b.movement_id""")

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_amendments AS
        SELECT seq, contract_id, effective_day, unit_cost_cents, rebate_bp
        FROM ev_contract_amendments WHERE day <= {d}""")

    # Terms of every contract as a sequence of segments [from_day, to_day): a new segment starts at
    # valid_from_day and at every amendment effective_day. Within a segment each field is the value of
    # the highest-seq amendment (effective_day <= from_day) that sets it, else the base value.
    con.execute("""
        CREATE OR REPLACE TABLE eff_contract_terms AS
        WITH points AS (
            SELECT contract_id, valid_from_day AS from_day FROM supplier_contracts
            UNION
            SELECT contract_id, effective_day FROM eff_amendments),
        segs AS (
            SELECT p.contract_id, p.from_day,
                   COALESCE(lead(p.from_day) OVER (PARTITION BY p.contract_id ORDER BY p.from_day),
                            k.valid_to_day) AS to_day
            FROM points p JOIN supplier_contracts k USING (contract_id)),
        cost AS (
            SELECT s.contract_id, s.from_day, a.unit_cost_cents
            FROM segs s JOIN eff_amendments a
              ON a.contract_id = s.contract_id AND a.effective_day <= s.from_day
             AND a.unit_cost_cents IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY s.contract_id, s.from_day ORDER BY a.seq DESC) = 1),
        reb AS (
            SELECT s.contract_id, s.from_day, a.rebate_bp
            FROM segs s JOIN eff_amendments a
              ON a.contract_id = s.contract_id AND a.effective_day <= s.from_day
             AND a.rebate_bp IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY s.contract_id, s.from_day ORDER BY a.seq DESC) = 1)
        SELECT s.contract_id, k.sku, k.supplier_id, s.from_day, s.to_day,
               COALESCE(cost.unit_cost_cents, k.unit_cost_cents) AS unit_cost_cents,
               COALESCE(reb.rebate_bp, k.rebate_bp) AS rebate_bp
        FROM segs s
        JOIN supplier_contracts k USING (contract_id)
        LEFT JOIN cost ON cost.contract_id = s.contract_id AND cost.from_day = s.from_day
        LEFT JOIN reb ON reb.contract_id = s.contract_id AND reb.from_day = s.from_day""")

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_tickets AS
        WITH base AS (
            SELECT {_cols(TICKET_COLS)} FROM support_tickets
            UNION ALL
            SELECT {_cols(TICKET_COLS)} FROM ev_tickets_opened WHERE day <= {d}),
        cat AS (
            SELECT ticket_id, category FROM ev_ticket_updates
            WHERE day <= {d} AND category IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY ticket_id ORDER BY seq DESC) = 1),
        sev AS (
            SELECT ticket_id, severity FROM ev_ticket_updates
            WHERE day <= {d} AND severity IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY ticket_id ORDER BY seq DESC) = 1),
        res AS (
            SELECT ticket_id, resolved_day FROM ev_ticket_updates
            WHERE day <= {d} AND has_resolved
            QUALIFY row_number() OVER (PARTITION BY ticket_id ORDER BY seq DESC) = 1)
        SELECT b.ticket_id, b.customer_id, b.order_id, b.opened_day,
               COALESCE(cat.category, b.category) AS category,
               COALESCE(sev.severity, b.severity) AS severity,
               CASE WHEN res.ticket_id IS NOT NULL THEN res.resolved_day ELSE b.resolved_day END
                   AS resolved_day,
               b.confidential_note
        FROM base b
        LEFT JOIN cat ON cat.ticket_id = b.ticket_id
        LEFT JOIN sev ON sev.ticket_id = b.ticket_id
        LEFT JOIN res ON res.ticket_id = b.ticket_id""")

    con.execute(f"""
        CREATE OR REPLACE TABLE eff_erasure_requests AS
        SELECT request_id, customer_id, day FROM ev_erasure_requests WHERE day <= {d}""")

    _materialize_customers(con, d, erasure_through)


def _materialize_customers(con, d: int, erasure_through: int) -> None:
    updates = ", ".join(
        f"""u_{f} AS (
            SELECT customer_id, value FROM ev_profile_updates
            WHERE day <= {d} AND field = '{f}'
            QUALIFY row_number() OVER (PARTITION BY customer_id ORDER BY seq DESC) = 1)"""
        for f in PROFILE_FIELDS
    )
    joins = " ".join(
        f"LEFT JOIN u_{f} ON u_{f}.customer_id = b.customer_id" for f in PROFILE_FIELDS
    )

    def field(f: str) -> str:
        if f not in PROFILE_FIELDS:  # date_of_birth and home_region have no profile update
            return f"b.{f}"
        if f == "marketing_opt_in":
            return (f"CASE WHEN u_{f}.customer_id IS NOT NULL THEN u_{f}.value = 'true' "
                    f"ELSE b.{f} END")
        return f"CASE WHEN u_{f}.customer_id IS NOT NULL THEN u_{f}.value ELSE b.{f} END"

    # A customer is erased by the first request (day <= erasure_through) that finds the customer
    # already present: a source row, or created by an earlier-seq customer_created event.
    con.execute(f"""
        CREATE OR REPLACE TABLE eff_customers AS
        WITH base AS (
            SELECT {_cols(CUSTOMER_COLS)} FROM customers
            UNION ALL
            SELECT {_cols(CUSTOMER_COLS)} FROM ev_customers_created WHERE day <= {d}),
        {updates},
        erased AS (
            SELECT DISTINCT e.customer_id
            FROM ev_erasure_requests e
            WHERE e.day <= {erasure_through}
              AND (e.customer_id IN (SELECT customer_id FROM customers)
                   OR EXISTS (SELECT 1 FROM ev_customers_created c
                              WHERE c.customer_id = e.customer_id AND c.seq < e.seq)))
        SELECT b.customer_id,
               {", ".join(f"CASE WHEN x.customer_id IS NULL THEN {field(f)} END AS {f}"
                          for f in PERSONAL_FIELDS)},
               b.created_day,
               CASE WHEN x.customer_id IS NULL THEN 0 ELSE 1 END AS erased
        FROM base b {joins}
        LEFT JOIN erased x ON x.customer_id = b.customer_id""")


class ContractTerms:
    """``(unit_cost_cents, rebate_bp)`` of the contract governing a SKU on a day."""

    def __init__(self, segments: list):
        by_sku: dict = {}
        for sku, from_day, to_day, cost, rebate in segments:
            by_sku.setdefault(sku, []).append((from_day, to_day, cost, rebate))
        self._starts = {sku: [s[0] for s in sorted(rows)] for sku, rows in by_sku.items()}
        self._rows = {sku: sorted(rows) for sku, rows in by_sku.items()}

    def get(self, key, default=None):
        sku, day = key
        starts = self._starts.get(sku)
        if not starts:
            return default
        i = bisect_right(starts, day) - 1
        if i < 0:
            return default
        from_day, to_day, cost, rebate = self._rows[sku][i]
        if to_day is not None and day >= to_day:
            return default
        return (cost, rebate)


def load_contract_terms(con) -> ContractTerms:
    rows = con.execute(
        "SELECT sku, from_day, to_day, unit_cost_cents, rebate_bp FROM eff_contract_terms"
    ).fetchall()
    return ContractTerms(rows)
