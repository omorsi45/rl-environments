"""L1..L5 reduced scenarios: each isolates one capability level, loads strictly, runs through the
oracle, and shows the phenomenon of its level."""

import json
from collections import Counter

import pytest

from authoring.scenario_builder.diagnostics import build_diagnostics
from independent_oracle.analytical_model import Window
from independent_oracle.lifecycle_checker import erasure_applications, lifecycle_ops
from independent_oracle.loader import load_fixture
from independent_oracle.publication_history import deliveries


@pytest.fixture(scope="module")
def diagnostics():
    return build_diagnostics()


@pytest.fixture(scope="module")
def runs(diagnostics):
    return {level: deliveries(d.fixture, d.schedule["days"]) for level, d in diagnostics.items()}


def series(ds, recipient, report_type, window):
    return [d for d in ds if d.series_key == (recipient, report_type, window)]


def test_five_levels(diagnostics):
    assert list(diagnostics) == ["L1", "L2", "L3", "L4", "L5"]


@pytest.mark.parametrize("level", ["L1", "L2", "L3", "L4", "L5"])
def test_each_level_is_valid_loads_and_has_a_schedule(tmp_path, diagnostics, runs, level):
    d = diagnostics[level]
    d.builder.validate(days=len(d.schedule["days"]))
    d.write(tmp_path)
    assert json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8")) == d.schedule
    assert load_fixture(tmp_path).events == d.fixture.events
    assert d.schedule["days"] == list(range(len(d.schedule["days"])))
    assert set(d.schedule) == {"days", "faults", "notes"}
    assert runs[level]  # the oracle delivers something


def test_l1_single_correct_report_has_no_suppression_and_no_later_events(diagnostics, runs):
    d, ds = diagnostics["L1"], runs["L1"]
    assert d.schedule["days"] == list(range(8)) and d.schedule["faults"] == []
    assert d.fixture.events == []
    assert {x.revision for x in ds} == {1} and {x.delivered_day for x in ds} == {7}
    assert all(not x.suppressed_keys for x in ds)
    assert {x.recipient_id for x in ds} == {"finance", "operations", "partner",
                                            "supplier:S1", "supplier:S2", "supplier:S3"}


def test_l2_one_supplier_is_minimized_while_finance_is_complete(diagnostics, runs):
    ds = runs["L2"]
    s1 = series(ds, "supplier:S1", "supplier_demand", "W00")[0]
    assert ("SKU-001", "outback") in s1.suppressed_keys and len(s1.suppressed_keys) >= 2  # + complementary
    assert all(not x.suppressed_keys for x in ds if x.recipient_id != "supplier:S1")
    fin = series(ds, "finance", "finance_reconciliation", "W00")[0]
    assert len(fin.published_rows) == 7  # six regions + ALL, nothing withheld


def test_l3_a_correction_cascades_into_cogs_and_rebate_and_a_return_crosses_windows(diagnostics, runs):
    d, ds = diagnostics["L3"], runs["L3"]
    fin = series(ds, "finance", "finance_reconciliation", "W00")
    first, last = fin[0].published_rows[-1], fin[-1].published_rows[-1]
    assert len(fin) >= 3
    assert first["cogs_cents"] != last["cogs_cents"] and first["rebate_cents"] != last["rebate_cents"]
    returns = [e for e in d.fixture.events if e.type == "return_processed"]
    orders = {o.order_id: o for o in d.fixture.orders}
    assert any(e.day // 7 > orders[e.data["order_id"]].order_day // 7 for e in returns)
    sup = series(ds, "supplier:S1", "supplier_demand", "W01")
    assert any(r["units_returned"] > 0 for x in sup for r in x.published_rows)


def test_l4_a_series_has_three_revisions_and_an_expiry(diagnostics, runs):
    d, ds = diagnostics["L4"], runs["L4"]
    fin = series(ds, "finance", "finance_reconciliation", "W00")
    assert [x.revision for x in fin] == list(range(1, len(fin) + 1)) and len(fin) >= 3
    assert len({x.delivered_day for x in fin}) == len(fin) and len({x.content_sha256 for x in fin}) == len(fin)
    ledger = lifecycle_ops(d.fixture, d.schedule["days"], ds)
    expired = [e for e in ledger if e["op"] == "expiry"]
    assert any(e["reference"] == fin[0].pid for e in expired)
    assert Counter(e["op"] for e in ledger)["staging_purge"] >= 1


def test_l5_paired_world_erasure_and_fault(diagnostics, runs):
    d, ds = diagnostics["L5"], runs["L5"]
    assert d.world_b is not None
    other = deliveries(d.world_b.to_fixture(), d.schedule["days"])
    assert [(x.pid, x.content_sha256) for x in ds] == [(x.pid, x.content_sha256) for x in other]
    differing = [c for c in ("full_name", "email", "phone", "preferences")
                 if [getattr(x, c) for x in d.fixture.customers]
                 != [getattr(x, c) for x in d.world_b.to_fixture().customers]]
    assert differing  # the worlds do differ in protected personal data
    apps = erasure_applications(d.fixture, d.schedule["days"])
    assert len(apps) == 1 and apps[0].records_affected == 1
    ops = series(ds, "operations", "fulfillment_summary", "W00")
    tiers = [[r["loyalty_tier"] for r in x.published_rows["follow_up"]] for x in ops]
    assert any(t == ["gold"] for t in tiers) and any(t == [None] for t in tiers)
    assert [(f["checkpoint"], f["run_day"]) for f in d.schedule["faults"]] == [
        ("retention.erasure_applied", apps[0].operation_day)]
