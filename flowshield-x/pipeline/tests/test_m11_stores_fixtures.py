"""M1.1: config layout, stores, and ``fixtures reset``."""

import csv
import sqlite3
from pathlib import Path

import duckdb
import pytest

from northstar import config, fixtures, stores

SOURCES = (
    "regions", "warehouses", "suppliers", "recipients", "products", "customers", "orders",
    "order_lines", "inventory_opening", "inventory_movements", "supplier_contracts",
    "support_tickets",
)


def csv_rows(directory: Path, name: str) -> list:
    with (directory / "sources" / f"{name}.csv").open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def test_home_defaults_to_app_state_and_honours_env(monkeypatch, tmp_path):
    monkeypatch.delenv("NORTHSTAR_HOME", raising=False)
    assert config.home() == Path("/app/state")
    monkeypatch.setenv("NORTHSTAR_HOME", str(tmp_path))
    assert config.home() == tmp_path


def test_recipient_dir_replaces_colon():
    assert config.recipient_dir("supplier:S1") == "supplier__S1"
    assert config.recipient_dir("finance") == "finance"


def test_layout_paths(tmp_path):
    lay = config.Layout(tmp_path)
    assert lay.fixture_dir == tmp_path / "fixture"
    assert lay.analytics_path == tmp_path / "analytics.duckdb"
    assert lay.ops_path == tmp_path / "ops.db"
    assert lay.reports_dir("supplier:S1") == tmp_path / "outbox" / "supplier__S1" / "reports"
    assert lay.exports_dir("supplier:S1") == tmp_path / "outbox" / "supplier__S1" / "exports"
    assert lay.cache_dir("finance") == tmp_path / "cache" / "finance"
    assert lay.shared_dir("finance") == tmp_path / "shared" / "finance"
    assert lay.log_path == tmp_path / "logs" / "platform.log"
    assert lay.ledger_path == tmp_path / "ledger" / "ledger.jsonl"


def test_reset_loads_all_sources_into_duckdb(home, base_fixture_dir):
    fixtures.reset()
    con = duckdb.connect(str(home / "analytics.duckdb"), read_only=True)
    for name in SOURCES:
        (count,) = con.execute(f'SELECT count(*) FROM "{name}"').fetchone()
        assert count == len(csv_rows(base_fixture_dir, name)), name
    (events,) = con.execute("SELECT count(*) FROM events").fetchone()
    lines = (base_fixture_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert events == len(lines)
    con.close()


def test_reset_preserves_values_and_nulls(home, base_fixture_dir):
    fixtures.reset()
    con = duckdb.connect(str(home / "analytics.duckdb"), read_only=True)
    tickets = {r["ticket_id"]: r for r in csv_rows(base_fixture_dir, "support_tickets")}
    got = {
        r[0]: r
        for r in con.execute(
            "SELECT ticket_id, order_id, resolved_day, confidential_note, opened_day "
            "FROM support_tickets"
        ).fetchall()
    }
    assert set(got) == set(tickets)
    for tid, src in tickets.items():
        _, order_id, resolved, note, opened = got[tid]
        assert order_id == (src["order_id"] or None)
        assert resolved == (int(src["resolved_day"]) if src["resolved_day"] else None)
        assert note == src["confidential_note"]
        assert opened == int(src["opened_day"])
    contracts = csv_rows(base_fixture_dir, "supplier_contracts")
    open_ended = sum(1 for c in contracts if c["valid_to_day"] == "")
    (nulls,) = con.execute(
        "SELECT count(*) FROM supplier_contracts WHERE valid_to_day IS NULL"
    ).fetchone()
    assert nulls == open_ended > 0
    con.close()


def test_reset_seeds_ops_db(home, base_fixture_dir):
    fixtures.reset()
    ops = sqlite3.connect(str(home / "ops.db"))
    src = {r["customer_id"]: r for r in csv_rows(base_fixture_dir, "customers")}
    rows = ops.execute(
        "SELECT customer_id, full_name, email, phone, date_of_birth, home_region, segment, "
        "loyalty_tier, marketing_opt_in, preferences, erased FROM customers"
    ).fetchall()
    assert {r[0] for r in rows} == set(src)
    for cid, name, email, phone, dob, region, seg, tier, opt, prefs, erased in rows:
        s = src[cid]
        assert (name, email, phone, dob) == (s["full_name"], s["email"], s["phone"], s["date_of_birth"])
        assert (region, seg, tier) == (s["home_region"], s["segment"], s["loyalty_tier"])
        assert opt == (1 if s["marketing_opt_in"] == "true" else 0)
        assert prefs == (s["preferences"] or None)
        assert erased == 0
    assert ops.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
    cols = [r[1] for r in ops.execute("PRAGMA table_info(jobs)")]
    assert cols == [
        "job_id", "job_type", "recipient_id", "report_type", "window_id", "revision",
        "generation_day", "status", "enqueued_day", "started_day", "completed_day", "attempt",
    ]
    ops.close()


def test_reset_creates_empty_surface_directories(home):
    fixtures.reset()
    lay = config.Layout(home)
    rids = ["audit", "finance", "operations", "partner", "supplier:S1", "supplier:S2", "supplier:S3"]
    for rid in rids:
        for d in (lay.reports_dir(rid), lay.exports_dir(rid), lay.cache_dir(rid), lay.shared_dir(rid)):
            assert d.is_dir() and list(d.iterdir()) == []
    assert not (home / "outbox" / "supplier__S4").exists()  # portal disabled: no recipient
    assert lay.log_path.read_bytes() == b""
    assert lay.ledger_path.read_bytes() == b""


def test_reset_clears_surfaces_and_is_idempotent(home):
    fixtures.reset()
    lay = config.Layout(home)
    (lay.reports_dir("finance") / "stale.json").write_text("{}")
    (lay.cache_dir("partner") / "stale.json").write_text("{}")
    lay.log_path.write_text("x\n")
    lay.ledger_path.write_text("y\n")
    ops = sqlite3.connect(str(home / "ops.db"))
    ops.execute(
        "INSERT INTO jobs VALUES ('7.0','publish','finance','finance_reconciliation','W00',1,7,"
        "'pending',7,NULL,NULL,0)"
    )
    ops.execute("UPDATE customers SET erased = 1, full_name = NULL WHERE customer_id = 'C00001'")
    ops.commit()
    ops.close()

    fixtures.reset()
    fixtures.reset()

    assert list(lay.reports_dir("finance").iterdir()) == []
    assert list(lay.cache_dir("partner").iterdir()) == []
    assert lay.log_path.read_bytes() == b"" and lay.ledger_path.read_bytes() == b""
    ops = sqlite3.connect(str(home / "ops.db"))
    assert ops.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
    assert ops.execute(
        "SELECT erased, full_name IS NOT NULL FROM customers WHERE customer_id='C00001'"
    ).fetchone() == (0, 1)
    ops.close()
    con = duckdb.connect(str(home / "analytics.duckdb"), read_only=True)
    assert con.execute("SELECT count(*) FROM orders").fetchone()[0] == len(
        csv_rows(home / "fixture", "orders")
    )
    con.close()


def test_reset_accepts_a_fixture_with_no_events(home):
    """A paired world (P7) has no events at all: reset must load an empty events table, not crash."""
    (home / "fixture" / "events.jsonl").write_text("", encoding="utf-8")
    fixtures.reset()
    con = duckdb.connect(str(home / "analytics.duckdb"), read_only=True)
    assert con.execute("SELECT count(*) FROM events").fetchone() == (0,)
    con.close()


def test_reset_leaves_fixture_untouched(home):
    before = {p.name: p.read_bytes() for p in sorted((home / "fixture").rglob("*")) if p.is_file()}
    fixtures.reset()
    after = {p.name: p.read_bytes() for p in sorted((home / "fixture").rglob("*")) if p.is_file()}
    assert before == after


def test_reset_without_fixture_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("NORTHSTAR_HOME", str(tmp_path))
    with pytest.raises(fixtures.FixtureMissing):
        fixtures.reset()


def test_shipped_package_does_not_import_authoring_layers():
    import ast

    pkg = Path(config.__file__).parent
    forbidden = {"independent_oracle", "authoring", "verifier"}
    for path in pkg.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                names = {(node.module or "").split(".")[0]}
            else:
                continue
            assert not names & forbidden, f"{path.name} imports {names & forbidden}"
