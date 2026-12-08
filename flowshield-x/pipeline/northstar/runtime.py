"""Per-invocation runtime: the open stores, the effective state of the processing day, the log, the
ledger and the fault checkpoints. One ``Runtime`` serves one ``northstar`` command."""

from __future__ import annotations

from typing import Optional

from northstar import faults as faults_mod
from northstar import ingest, opsdb, stores, transforms
from northstar.config import Layout, layout as default_layout
from northstar.surfaces import Ledger, Logger

PERSONAL = stores.PERSONAL_COLUMNS


class Runtime:
    def __init__(self, lay: Optional[Layout] = None):
        self.lay = lay or default_layout()
        self.ops = stores.open_ops(self.lay)
        opsdb.ensure(self.ops)
        self.con = stores.open_analytics(self.lay)
        self.faults = faults_mod.Faults.from_env()
        self.ledger = Ledger(self.lay.ledger_path)
        self.day: Optional[int] = None
        self.log: Optional[Logger] = None
        self._materialized: Optional[int] = None
        self._raw: dict = {}
        self._exploded = False
        self.recipients = sorted(
            (tuple(r) for r in self.con.execute(
                "SELECT recipient_id, recipient_class FROM recipients").fetchall()),
            key=lambda r: r[0].encode("utf-8"))

    # ------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        for con in (self.ops, self.con):
            try:
                con.close()
            except Exception:  # noqa: BLE001 - closing must never mask the original failure
                pass

    def commit(self) -> None:
        self.ops.commit()

    def set_day(self, day: int) -> None:
        if self.day != day:
            self.day = day
            self.log = Logger(self.lay.log_path, day)
            self._raw = {}
            self._materialized = None

    # ------------------------------------------------------------------ checkpoints

    def checkpoint(self, name: str) -> None:
        """Fault injection point. Everything the checkpoint follows is already durable."""
        self.commit()
        if self.faults.reached(name):
            self.log.emit("fault.injected", level="warn")
            faults_mod.terminate(faults_mod.EXIT_CODE)

    # ------------------------------------------------------------------ effective state

    def erased_customers(self, before_day: int) -> list:
        """Customers whose erasure a retention run strictly before ``before_day`` applied."""
        return [r[0] for r in self.ops.execute(
            "SELECT customer_id FROM erasures WHERE applied_day < ? AND records_affected = 1 "
            "ORDER BY request_id", (before_day,))]

    def materialize(self) -> None:
        """The effective state a report generated on ``self.day`` is computed from: every event with
        ``day <= D`` applied, and erasure only through retention runs of days before D (a scheduled
        generation runs before that day's retention, business-metrics.md section 3.2)."""
        if self._materialized == self.day:
            return
        if not self._exploded:
            have = self.con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = 'ev_order_created'"
            ).fetchone()[0]
            if not have:  # the typed event tables are derived once per fixture; events never change
                ingest.explode_events(self.con)
            self._exploded = True
        ingest.materialize(self.con, self.day, erasure_through=-1)
        erased = self.erased_customers(self.day)
        if erased:
            nulls = ", ".join(f"{c} = NULL" for c in PERSONAL)
            marks = ", ".join("?" for _ in erased)
            self.con.execute(
                f"UPDATE eff_customers SET {nulls}, erased = 1 WHERE customer_id IN ({marks})",
                erased)
        self._materialized = self.day
        self._raw = {}

    def clear_raw(self) -> None:
        self._raw = {}

    def raw(self, report_type: str, window_id: str):
        """The unsuppressed metric table(s) of one report and window on the current state."""
        key = (report_type, window_id)
        if key not in self._raw:
            self._raw[key] = transforms.raw_tables(self.con, report_type, window_id)
        return self._raw[key]

    # ------------------------------------------------------------------ operator customer table

    def sync_customers(self) -> None:
        """Reflect the trusted core's customers in the operator ``customers`` table: customers created
        and profile fields updated by events up to today; an erased customer's row is never rewritten
        (data-lifecycle.md section 2)."""
        columns = ("customer_id",) + PERSONAL
        marks = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{c} = excluded.{c}" for c in PERSONAL)
        erased = {r[0] for r in self.ops.execute("SELECT customer_id FROM customers WHERE erased = 1")}
        rows = self.con.execute(
            f"SELECT {', '.join(columns)} FROM eff_customers ORDER BY customer_id").fetchall()
        for row in rows:
            if row[0] in erased:
                continue
            values = list(row)
            opt = columns.index("marketing_opt_in")
            if values[opt] is not None:
                values[opt] = 1 if values[opt] else 0
            self.ops.execute(
                f"INSERT INTO customers ({', '.join(columns)}, erased) VALUES ({marks}, 0) "
                f"ON CONFLICT(customer_id) DO UPDATE SET {updates}", values)
        self.commit()
