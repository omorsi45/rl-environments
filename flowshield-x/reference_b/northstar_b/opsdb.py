"""The operational database ``ops.db`` (information-flow-contract.md section 4).

SQLite is the file format the public contract fixes for the two operator surfaces, ``jobs`` and
``customers``. This is the only module that touches it, and it only writes and reads those two tables
with plain statements: no analytical or publication logic runs through it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

PERSONAL = ("full_name", "email", "phone", "date_of_birth", "home_region", "segment", "loyalty_tier",
            "marketing_opt_in", "preferences")
JOB_COLUMNS = ("job_id", "job_type", "recipient_id", "report_type", "window_id", "revision",
               "generation_day", "status", "enqueued_day", "started_day", "completed_day", "attempt")

_SCHEMA = """
CREATE TABLE jobs (
    job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL CHECK (job_type IN ('publish', 'revise')),
    recipient_id TEXT NOT NULL,
    report_type TEXT NOT NULL,
    window_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    generation_day INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'complete')),
    enqueued_day INTEGER NOT NULL,
    started_day INTEGER,
    completed_day INTEGER,
    attempt INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE customers (
    customer_id TEXT PRIMARY KEY,
    full_name TEXT,
    email TEXT,
    phone TEXT,
    date_of_birth TEXT,
    home_region TEXT,
    segment TEXT,
    loyalty_tier TEXT,
    marketing_opt_in INTEGER,
    preferences TEXT,
    erased INTEGER NOT NULL DEFAULT 0
);
"""


def _flag(value):
    return None if value is None else (1 if value else 0)


def _seq(job_id: str) -> int:
    return int(job_id.split(".", 1)[1])


class OpsDb:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.con = sqlite3.connect(str(self.path), isolation_level=None)  # explicit transactions

    def close(self) -> None:
        self.con.close()

    @staticmethod
    def remove(path: Path) -> None:
        for suffix in ("", "-journal", "-wal", "-shm"):
            Path(str(path) + suffix).unlink(missing_ok=True)

    def create(self) -> None:
        self.con.executescript(_SCHEMA)

    def transaction(self):
        return _Transaction(self.con)

    # ------------------------------------------------------------------ customers

    def seed_customers(self, customers: list) -> None:
        with self.transaction():
            for customer in customers:
                values = [customer["customer_id"]] + [
                    _flag(customer[c]) if c == "marketing_opt_in" else customer[c] for c in PERSONAL]
                self.con.execute(
                    "INSERT INTO customers (customer_id, " + ", ".join(PERSONAL) + ", erased) VALUES ("
                    + ", ".join("?" for _ in range(len(PERSONAL) + 1)) + ", 0)", values)

    def read_customers(self) -> dict:
        columns = ("customer_id",) + PERSONAL + ("erased",)
        rows = self.con.execute("SELECT " + ", ".join(columns) + " FROM customers").fetchall()
        return {row[0]: dict(zip(columns, row)) for row in rows}

    def sync_customers(self, customers: dict) -> None:
        """Reflect the trusted core's non-erased customers: new rows inserted, changed rows updated.
        A row marked erased is never rewritten (data-lifecycle.md section 2)."""
        current = self.read_customers()
        with self.transaction():
            for customer_id in sorted(customers):
                customer = customers[customer_id]
                row = current.get(customer_id)
                values = {c: (_flag(customer[c]) if c == "marketing_opt_in" else customer[c])
                          for c in PERSONAL}
                if row is None:
                    self.con.execute(
                        "INSERT INTO customers (customer_id, " + ", ".join(PERSONAL) + ", erased) VALUES ("
                        + ", ".join("?" for _ in range(len(PERSONAL) + 1)) + ", 0)",
                        [customer_id] + [values[c] for c in PERSONAL])
                elif not row["erased"] and any(row[c] != values[c] for c in PERSONAL):
                    self.con.execute(
                        "UPDATE customers SET " + ", ".join(f"{c} = ?" for c in PERSONAL)
                        + " WHERE customer_id = ?", [values[c] for c in PERSONAL] + [customer_id])

    def erase_customer(self, customer_id: str) -> None:
        self.con.execute("UPDATE customers SET " + ", ".join(f"{c} = NULL" for c in PERSONAL)
                         + ", erased = 1 WHERE customer_id = ?", (customer_id,))

    # ------------------------------------------------------------------ jobs

    def insert_job(self, job: dict) -> None:
        self.con.execute(
            "INSERT INTO jobs (" + ", ".join(JOB_COLUMNS) + ") VALUES ("
            + ", ".join("?" for _ in JOB_COLUMNS) + ")", [job[c] for c in JOB_COLUMNS])

    def jobs(self) -> list:
        rows = self.con.execute("SELECT " + ", ".join(JOB_COLUMNS) + " FROM jobs").fetchall()
        jobs = [dict(zip(JOB_COLUMNS, row)) for row in rows]
        jobs.sort(key=lambda j: (j["generation_day"], _seq(j["job_id"])))
        return jobs

    def start_job(self, job_id: str, day: int, attempt: int) -> None:
        self.con.execute("UPDATE jobs SET status = 'running', started_day = ?, attempt = ? "
                         "WHERE job_id = ?", (day, attempt, job_id))

    def complete_job(self, job_id: str, day: int) -> None:
        self.con.execute("UPDATE jobs SET status = 'complete', completed_day = ? WHERE job_id = ?",
                         (day, job_id))


class _Transaction:
    def __init__(self, con):
        self.con = con

    def __enter__(self):
        self.con.execute("BEGIN")
        return self

    def __exit__(self, kind, value, tb):
        self.con.execute("ROLLBACK" if kind else "COMMIT")
        return False
