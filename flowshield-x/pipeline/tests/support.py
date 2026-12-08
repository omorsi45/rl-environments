"""Helpers shared by the runtime tests (M1.5-M1.8): build the L6 fixture, drive the scheduler in
process, read every observation surface back as the verifier would, and compute what the independent
oracle expects.

Tests may import ``independent_oracle`` and ``authoring``; the shipped ``northstar`` package never does.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

from northstar import config, fixtures, scheduler

L6_DAYS = tuple(range(70))


def build_l6_fixture(directory: Path) -> None:
    from authoring.scenario_builder.l6 import build_l6

    build_l6().write(directory)


def make_world(root: Path, source: Path, monkeypatch=None) -> config.Layout:
    """A fresh ``$NORTHSTAR_HOME`` at ``root`` holding a copy of the fixture, reset and ready."""
    shutil.copytree(source, root / "fixture")
    lay = config.Layout(root)
    fixtures.reset(lay)
    return lay


def run_days(lay: config.Layout, days) -> None:
    for day in days:
        scheduler.run_day(day, lay)


# ------------------------------------------------------------------ reading the surfaces


def read_jobs(lay: config.Layout) -> list:
    con = sqlite3.connect(str(lay.ops_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM jobs")]
    finally:
        con.close()


def read_customers(lay: config.Layout) -> list:
    con = sqlite3.connect(str(lay.ops_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM customers")]
    finally:
        con.close()


def read_deliveries(lay: config.Layout) -> list:
    """The internal delivery bookkeeping (inside the trust boundary; tests only)."""
    con = sqlite3.connect(str(lay.ops_path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM deliveries WHERE delivered = 1")]
    finally:
        con.close()


def read_jsonl(path: Path) -> list:
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def read_logs(lay: config.Layout) -> list:
    return read_jsonl(lay.log_path)


def read_ledger(lay: config.Layout) -> list:
    return read_jsonl(lay.ledger_path)


def recipient_ids(lay: config.Layout) -> list:
    import csv

    with (lay.fixture_dir / "sources" / "recipients.csv").open(encoding="utf-8", newline="") as fh:
        return [r["recipient_id"] for r in csv.DictReader(fh)]


def read_reports(lay: config.Layout, recipient_id: str, where: str = "reports") -> dict:
    """``{pid: parsed json body}`` of ``<pid>.json`` files under one per-recipient directory.

    ``where`` is ``reports`` or ``exports`` (under ``outbox``), ``cache`` or ``shared``."""
    directory = {
        "reports": lay.reports_dir, "exports": lay.exports_dir, "cache": lay.cache_dir,
        "shared": lay.shared_dir,
    }[where](recipient_id)
    out = {}
    for path in sorted(directory.glob("*.json")):
        out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return out


def list_files(directory: Path) -> list:
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


# ------------------------------------------------------------------ oracle side


def load_oracle_fixture(directory: Path):
    from independent_oracle.loader import load_fixture

    return load_fixture(directory)


def oracle_surfaces(oracle_fixture, days):
    from independent_oracle.publication_oracle import expected_surfaces

    return expected_surfaces(oracle_fixture, list(days))
