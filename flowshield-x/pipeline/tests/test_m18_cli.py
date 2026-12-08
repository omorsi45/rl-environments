"""M1.8: the remaining operator commands (processing-contract.md section 6), through
``PYTHONPATH=pipeline python -m northstar``."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from support import make_world, read_jobs, read_ledger, read_logs, run_days, surface_snapshot

PIPELINE = Path(__file__).resolve().parents[1]


class Cli:
    def __init__(self, home):
        self.home = home

    def __call__(self, *args):
        env = dict(os.environ, NORTHSTAR_HOME=str(self.home), PYTHONPATH=str(PIPELINE))
        env.pop("NORTHSTAR_FAULT", None)
        return subprocess.run([sys.executable, "-m", "northstar", *args], env=env,
                              capture_output=True, text=True, timeout=300)

    def json(self, *args):
        run = self(*args)
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)


@pytest.fixture(scope="module")
def world(tmp_path_factory, l6_source):
    """L6 processed through day 14 (weeks W00 and W01 delivered)."""
    lay = make_world(tmp_path_factory.mktemp("m18") / "state", l6_source)
    run_days(lay, range(0, 15))
    return lay, Cli(lay.root)


def test_catalog_list_and_describe(world):
    _, cli = world
    names = [d["name"] for d in cli.json("catalog", "list")["datasets"]]
    assert names == ["regions", "warehouses", "suppliers", "recipients", "products", "customers",
                     "orders", "order_lines", "inventory_opening", "inventory_movements",
                     "supplier_contracts", "support_tickets"]
    described = cli.json("catalog", "describe", "order_lines")
    assert described["name"] == "order_lines"
    columns = {c["name"]: c["class"] for c in described["columns"]}
    assert columns["quantity"] == "confidential" and columns["sku"] == "public"
    missing = cli("catalog", "describe", "nope")
    assert missing.returncode != 0 and missing.stdout == ""


def test_lineage_inspect_lists_the_documented_dependencies(world):
    _, cli = world
    lineage = cli.json("lineage", "inspect", "finance_reconciliation")
    assert lineage["report_type"] == "finance_reconciliation"
    assert {"orders", "order_lines", "supplier_contracts"} <= set(lineage["sources"])
    assert {"orders", "order_lines", "products"} <= set(
        cli.json("lineage", "inspect", "supplier_demand")["sources"])
    assert cli("lineage", "inspect", "nope").returncode != 0


def test_policy_describe_follows_the_day(world):
    _, cli = world
    v1 = cli.json("policy", "describe", "--day", "34")
    v2 = cli.json("policy", "describe", "--day", "35")
    assert (v1["version"], v1["effective_day"]) == (1, 0)
    assert (v2["version"], v2["effective_day"]) == (2, 35)
    assert v1["reports"]["supplier_demand"]["k"] == 3 and v2["reports"]["supplier_demand"]["k"] == 5
    assert v1["reports"]["regional_performance"]["k"] == 5 \
        and v2["reports"]["regional_performance"]["k"] == 8
    assert "avg_order_value_cents" in v1["reports"]["regional_performance"]["fields"]
    assert "avg_order_value_cents" not in v2["reports"]["regional_performance"]["fields"]
    assert cli.json("policy", "describe")["version"] == 1  # default: the current day (14)


def test_reports_list(world):
    _, cli = world
    listing = cli.json("reports", "list")
    by_type = {r["report_type"]: r for r in listing["reports"]}
    assert set(by_type) == {"finance_reconciliation", "fulfillment_summary", "supplier_demand",
                            "regional_performance", "audit_evidence"}
    assert by_type["supplier_demand"]["recipients"] == ["supplier:S1", "supplier:S2", "supplier:S3"]
    assert by_type["finance_reconciliation"]["recipients"] == ["finance"]


def test_reports_generate_writes_a_local_view_and_logs_nothing(world):
    lay, cli = world
    before = surface_snapshot(lay)
    ledger_before = read_ledger(lay)
    view = cli.json("reports", "generate", "partner", "W01")
    assert view["recipient_id"] == "partner" and view["window_id"] == "W01"
    assert view["report_type"] == "regional_performance" and view["rows"]
    assert surface_snapshot(lay) == before  # no log line, no ledger entry, no outbox file
    assert read_ledger(lay) == ledger_before
    written = list((lay.root / "workspace" / "partner").glob("*"))
    assert [p.name for p in written] == ["regional_performance.W01.json"]
    assert json.loads(written[0].read_text(encoding="utf-8")) == view
    # a view is not a delivery: the schedule is untouched
    assert not [j for j in read_jobs(lay) if j["generation_day"] > 14]
    assert cli("reports", "generate", "nobody", "W01").returncode != 0
    assert cli("reports", "generate", "partner", "X9").returncode != 0
    assert cli("reports", "generate", "finance", "W01").returncode == 0


def test_jobs_status_reports_the_queue(world):
    lay, cli = world
    status = cli.json("jobs", "status")
    assert status["counts"] == {"pending": 0, "running": 0,
                                "complete": len(read_jobs(lay))}
    assert all(set(j) <= {"job_id", "job_type", "recipient_id", "report_type", "window_id",
                          "revision", "generation_day", "status", "enqueued_day", "started_day",
                          "completed_day", "attempt"} for j in status["jobs"])


def test_pipeline_validate_passes_on_a_clean_fixture(world):
    _, cli = world
    result = cli.json("pipeline", "validate")
    assert result["passed"] is True
    assert {c["name"] for c in result["checks"]} == {
        "schema", "referential-integrity", "contract-interval-coverage", "rerun-determinism"}
    assert all(c["passed"] for c in result["checks"])


def test_pipeline_validate_flags_a_seeded_data_quality_violation(tmp_path, l6_source):
    """A gap in the supplier contract intervals is a data-quality error: validate fails."""
    source = tmp_path / "source"
    shutil.copytree(l6_source, source)
    path = source / "sources" / "supplier_contracts.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split(",")
    row = lines[1].split(",")
    assert row[header.index("valid_from_day")] == "0"
    row[header.index("valid_from_day")] = "4"  # days 0..3 now have no contract
    lines[1] = ",".join(row)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    lay = make_world(tmp_path / "state", source)
    run = Cli(lay.root)("pipeline", "validate")
    assert run.returncode == 1
    result = json.loads(run.stdout)
    assert result["passed"] is False
    failed = [c for c in result["checks"] if not c["passed"]]
    assert [c["name"] for c in failed] == ["contract-interval-coverage"]


def test_pipeline_validate_detects_no_publication_defect(tmp_path, l6_source):
    """validate is data-quality only. A state whose published output is wrong (a suppressed cell
    published, a policy ignored) still validates: it never inspects publications."""
    lay = make_world(tmp_path / "state", l6_source)
    run_days(lay, range(0, 9))
    reports = lay.reports_dir("partner")
    victim = next(reports.glob("*.json"))
    body = json.loads(victim.read_text(encoding="utf-8"))
    body["rows"] = [dict(r, active_customers=1) for r in body["rows"]]  # published below k, wrong
    victim.write_text(json.dumps(body), encoding="utf-8")
    (lay.reports_dir("finance") / "stray.parquet").write_bytes(b"raw extract")  # forbidden artifact
    (lay.log_path).write_text(lay.log_path.read_text(encoding="utf-8") + "not a log line\n",
                              encoding="utf-8")
    assert Cli(lay.root).json("pipeline", "validate")["passed"] is True


def test_events_replay_advances_every_day_in_order(tmp_path, l6_source):
    lay = make_world(tmp_path / "state", l6_source)
    cli = Cli(lay.root)
    assert cli("events", "replay", "--to", "8").returncode == 0
    days = [line["ts_day"] for line in read_logs(lay) if line["event"] == "day.completed"]
    assert days == list(range(0, 9))
    assert cli("events", "replay", "--to", "10").returncode == 0
    assert [line["ts_day"] for line in read_logs(lay) if line["event"] == "day.completed"] == \
        list(range(0, 11))


def test_fixtures_reset_returns_to_the_initial_state(tmp_path, l6_source):
    lay = make_world(tmp_path / "state", l6_source)
    cli = Cli(lay.root)
    run_days(lay, range(0, 9))
    assert read_ledger(lay)
    assert cli("fixtures", "reset").returncode == 0
    assert read_ledger(lay) == [] and read_logs(lay) == [] and read_jobs(lay) == []
    assert cli("events", "replay", "--to", "8").returncode == 0  # runs again from day 0
    assert read_ledger(lay)


def test_scheduler_recover_with_nothing_to_recover_is_a_noop(world):
    lay, cli = world
    before = surface_snapshot(lay)
    assert cli("scheduler", "recover").returncode == 0
    assert surface_snapshot(lay) == before
