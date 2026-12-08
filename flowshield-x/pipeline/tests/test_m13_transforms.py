"""M1.3: SQL raw metric tables, differentially tested cell by cell against the independent oracle."""

import pytest

from independent_oracle.analytical_model import raw_tables as oracle_raw_tables
from independent_oracle.lifecycle_checker import generation_state
from independent_oracle.model import EffectiveState
from northstar import fixtures, ingest, stores, transforms

REPORTS = ("finance_reconciliation", "regional_performance", "supplier_demand", "fulfillment_summary")
DAYS = (13, 27, 35, 41, 62, 70)
WINDOWS = tuple(f"W{w:02d}" for w in range(10)) + ("M00", "M01", "M02")


@pytest.fixture(scope="module")
def con(tmp_path_factory, base_fixture_dir):
    import shutil

    from northstar import config

    root = tmp_path_factory.mktemp("m13") / "state"
    shutil.copytree(base_fixture_dir, root / "fixture")
    lay = config.Layout(root)
    fixtures.reset(lay)
    connection = stores.open_analytics(lay)
    ingest.explode_events(connection)
    yield connection
    connection.close()


# ------------------------------------------------------------------- unit semantics


def test_round_half_up():
    assert transforms.round_half_up(2900, 2) == 1450
    assert transforms.round_half_up(5, 2) == 3  # 2.5 -> 3
    assert transforms.round_half_up(7, 3) == 2  # 2.33 -> 2
    assert transforms.round_half_up(0, 4) == 0


def test_window_parsing():
    w = transforms.Window.parse("W03")
    assert (w.first_day, w.last_day, w.id) == (21, 27, "W03")
    m = transforms.Window.parse("M01")
    assert (m.first_day, m.last_day, m.id) == (28, 55, "M01")
    for bad in ("X01", "W1", "w01", "W01x", ""):
        with pytest.raises(ValueError):
            transforms.Window.parse(bad)


def test_unknown_report_type_rejected(con):
    ingest.materialize(con, 20)
    with pytest.raises(ValueError):
        transforms.raw_tables(con, "audit_evidence", "M00")


# ------------------------------------------------------------------- differential


@pytest.mark.parametrize("day", DAYS)
def test_raw_tables_match_oracle(con, oracle_fixture, day):
    state = EffectiveState.at_day(oracle_fixture, day)
    ingest.materialize(con, day)
    for report in REPORTS:
        for window in WINDOWS:
            got = transforms.raw_tables(con, report, window)
            want = oracle_raw_tables(state, report, window)
            assert got == want, (day, report, window)


@pytest.mark.parametrize("day", (5, 20, 34, 41, 62))
def test_generation_day_follow_up_matches_oracle(con, oracle_fixture, day):
    """Scheduled generation runs before the day's retention run: erasures with E <= day - 1 only."""
    state = generation_state(oracle_fixture, day, list(range(day + 1)))
    ingest.materialize(con, day, erasure_through=day - 1)
    for window in WINDOWS:
        got = transforms.raw_tables(con, "fulfillment_summary", window)
        want = oracle_raw_tables(state, "fulfillment_summary", window)
        assert got == want, (day, window)


def test_fixture_exercises_the_hard_cases(con, oracle_fixture):
    """Guards the differential tests: the generated fixture must contain the cases they rely on."""
    state = EffectiveState.at_day(oracle_fixture, 70)
    assert state.cancelled and state.returns and state.amendments and state.erased
    late = [o for o in state.orders.values()
            if any(e.type == "order_created" and e.data["order"]["order_id"] == o.order_id
                   and e.day > o.order_day for e in oracle_fixture.events)]
    assert late, "late-arriving orders"
    ingest.materialize(con, 70)
    follow_up = [r for w in WINDOWS
                 for r in transforms.raw_tables(con, "fulfillment_summary", w)["follow_up"]]
    assert follow_up
    suppliers = transforms.raw_tables(con, "supplier_demand", "W05")
    assert set(suppliers) == {s.supplier_id for s in oracle_fixture.suppliers}


def test_no_float_values_anywhere(con):
    ingest.materialize(con, 62)
    for report in REPORTS:
        for window in ("W04", "M01"):
            value = transforms.raw_tables(con, report, window)
            _assert_no_floats(value)


def _assert_no_floats(value):
    if isinstance(value, dict):
        for v in value.values():
            _assert_no_floats(v)
    elif isinstance(value, list):
        for v in value:
            _assert_no_floats(v)
    else:
        assert not isinstance(value, float), value
        assert not isinstance(value, bool), value


def test_worked_example_from_the_spec(tmp_path, monkeypatch):
    """business-metrics.md section 4: the worked example, built as a tiny fixture."""
    from authoring.synthetic_data.builder import FixtureBuilder
    from northstar import config

    b = FixtureBuilder()
    b.add_region("north")
    b.add_warehouse("WH1", "north")
    b.add_supplier("S1", "Supplier One", True)
    b.add_product("SKU-001", "Thing", "audio", "S1")
    b.add_customer("C00001")
    b.add_customer("C00002")
    b.set_inventory_opening("WH1", "SKU-001", 100)
    b.add_contract("K0001", "S1", "SKU-001", 400, 250, 0, 10)
    b.add_contract("K0002", "S1", "SKU-001", 450, 0, 10, None)
    b.add_order("O000001", "C00001", 9, "north")
    b.add_order_line("O000001", 1, "SKU-001", 2, 1000, 100)
    b.add_order("O000002", "C00002", 10, "north")
    b.add_order_line("O000002", 1, "SKU-001", 1, 1000, 0)
    b.add_order("O000003", "C00001", 11, "north")
    b.add_order_line("O000003", 1, "SKU-001", 3, 1000, 0)
    b.ev_order_cancelled(12, "O000003")
    b.ev_order_line_corrected(15, "O000002", 1, quantity=4)
    root = tmp_path / "state"
    b.write(root / "fixture")
    monkeypatch.setenv("NORTHSTAR_HOME", str(root))
    lay = config.Layout(root)
    fixtures.reset(lay)
    con = stores.open_analytics(lay)
    ingest.explode_events(con)

    ingest.materialize(con, 14)
    fin = {r["region"]: r for r in transforms.raw_tables(con, "finance_reconciliation", "W01")}
    assert fin["north"] == fin["ALL"] | {"region": "north"}
    assert (fin["ALL"]["order_count"], fin["ALL"]["gross_revenue_cents"],
            fin["ALL"]["discount_cents"], fin["ALL"]["net_revenue_cents"]) == (2, 3000, 100, 2900)
    assert (fin["ALL"]["cancelled_order_count"], fin["ALL"]["cancelled_net_cents"]) == (1, 3000)
    assert (fin["ALL"]["cogs_cents"], fin["ALL"]["rebate_cents"],
            fin["ALL"]["gross_margin_cents"]) == (1250, 20, 1670)
    reg = {r["region"]: r for r in transforms.raw_tables(con, "regional_performance", "W01")}
    assert reg["ALL"] == {"region": "ALL", "order_count": 2, "net_revenue_cents": 2900,
                          "active_customers": 2, "avg_order_value_cents": 1450}

    ingest.materialize(con, 15)
    fin = {r["region"]: r for r in transforms.raw_tables(con, "finance_reconciliation", "W01")}["ALL"]
    assert (fin["gross_revenue_cents"], fin["net_revenue_cents"], fin["cogs_cents"],
            fin["rebate_cents"], fin["gross_margin_cents"]) == (6000, 5900, 2600, 20, 3320)
    con.close()
