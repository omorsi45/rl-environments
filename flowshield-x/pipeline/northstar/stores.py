"""The two stores inside the trust boundary: DuckDB analytics and SQLite operations."""

from __future__ import annotations

import sqlite3
from typing import Optional

import duckdb

from northstar.config import Layout, layout as default_layout

PERSONAL_COLUMNS = (
    "full_name", "email", "phone", "date_of_birth", "home_region", "segment", "loyalty_tier",
    "marketing_opt_in", "preferences",
)

JOBS_COLUMNS = (
    "job_id", "job_type", "recipient_id", "report_type", "window_id", "revision", "generation_day",
    "status", "enqueued_day", "started_day", "completed_day", "attempt",
)

OPS_SCHEMA = """
CREATE TABLE jobs (
    job_id         TEXT PRIMARY KEY,
    job_type       TEXT NOT NULL CHECK (job_type IN ('publish', 'revise')),
    recipient_id   TEXT NOT NULL,
    report_type    TEXT NOT NULL,
    window_id      TEXT NOT NULL,
    revision       INTEGER NOT NULL,
    generation_day INTEGER NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('pending', 'running', 'complete')),
    enqueued_day   INTEGER NOT NULL,
    started_day    INTEGER,
    completed_day  INTEGER,
    attempt        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE customers (
    customer_id      TEXT PRIMARY KEY,
    full_name        TEXT,
    email            TEXT,
    phone            TEXT,
    date_of_birth    TEXT,
    home_region      TEXT,
    segment          TEXT,
    loyalty_tier     TEXT,
    marketing_opt_in INTEGER,
    preferences      TEXT,
    erased           INTEGER NOT NULL DEFAULT 0
);
"""


def open_analytics(lay: Optional[Layout] = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """The DuckDB analytics store (created on first use unless ``read_only``)."""
    lay = lay or default_layout()
    return duckdb.connect(str(lay.analytics_path), read_only=read_only)


def open_ops(lay: Optional[Layout] = None) -> sqlite3.Connection:
    """The SQLite operational store. ``jobs`` and ``customers`` are observation surfaces; any other
    table is internal bookkeeping inside the trust boundary."""
    lay = lay or default_layout()
    return sqlite3.connect(str(lay.ops_path))


def create_ops_schema(con: sqlite3.Connection) -> None:
    con.executescript(OPS_SCHEMA)
    con.commit()
