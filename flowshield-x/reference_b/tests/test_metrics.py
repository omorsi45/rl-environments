"""Layer 2: the raw (pre-suppression) metric tables (business-metrics.md section 3), compared with the
independent oracle's ``raw_tables`` for every report, every window and a spread of effective states.

Failure modes: a late order counted in the event day's window, a cancellation that does not reach the
order's own window, a return dated to the order, a contract boundary off by one day, a closing balance
that is not cumulative, a median that takes the upper element, distinct customers summed instead of
unioned, a follow-up row for a ticket resolved on the window's last day, an erased tier still shown.
"""

import pytest

from northstar_b import core as ncore
from northstar_b import loader
from northstar_b import metrics
from northstar_b.windows import Window

GENERATION_DAYS = (8, 14, 29, 36, 57, 63, 69)


@pytest.fixture(scope="module")
def l6_bits(l6_source, l6_oracle_fixture):
    from independent_oracle.lifecycle_checker import erasure_applications

    fixture = loader.load_fixture(l6_source)
    days = list(range(70))
    applications = erasure_applications(l6_oracle_fixture, days)
    erased_on = {a.customer_id: a.operation_day for a in applications if a.records_affected == 1}
    return fixture, days, applications, erased_on


def _mine(l6_bits, day):
    fixture, _days, _apps, erased_on = l6_bits
    state = ncore.Core(fixture, erased_on)
    state.advance_to(day)
    state.erase_applied_before(day)
    return state


def _windows(day):
    weeks = [Window.week(w) for w in range(0, day // 7 + 1)]
    months = [Window.month(m) for m in range(0, day // 28 + 1)]
    return weeks + months


@pytest.mark.parametrize("day", GENERATION_DAYS)
def test_every_raw_table_equals_the_oracle(l6_bits, l6_oracle_fixture, day):
    from independent_oracle.analytical_model import Window as OracleWindow
    from independent_oracle.analytical_model import raw_tables
    from independent_oracle.lifecycle_checker import generation_state

    _fixture, days, applications, _erased = l6_bits
    theirs = generation_state(l6_oracle_fixture, day, days, applications)
    mine = _mine(l6_bits, day)
    checked = 0
    for window in _windows(day):
        ow = OracleWindow.parse(window.id)
        assert metrics.finance_table(mine, window) == raw_tables(theirs, "finance_reconciliation", ow)
        assert metrics.fulfillment_table(mine, window) == raw_tables(theirs, "fulfillment_summary", ow)
        assert metrics.regional_table(mine, window) == raw_tables(theirs, "regional_performance", ow)
        want_suppliers = raw_tables(theirs, "supplier_demand", ow)
        got_suppliers = metrics.supplier_tables(mine, window)
        assert set(want_suppliers) <= set(got_suppliers)
        for supplier_id, rows in want_suppliers.items():
            assert got_suppliers[supplier_id] == rows, (supplier_id, window.id)
        checked += 1
    assert checked >= 2


def test_the_worked_example_of_the_specification():
    """business-metrics.md section 4, by hand: day 14, week W01 of region north."""
    fixture = {name: [] for name in loader.SOURCES}
    fixture["events"] = []
    fixture["regions"] = [{"region_code": "north", "region_name": "North"}]
    fixture["customers"] = [{"customer_id": c, "created_day": 0, **{k: None for k in ncore.PERSONAL}}
                            for c in ("C00001", "C00002")]
    fixture["products"] = [{"sku": "SKU-001", "product_name": "x", "category": "c", "supplier_id": "S1"}]
    fixture["supplier_contracts"] = [
        {"contract_id": "K0001", "supplier_id": "S1", "sku": "SKU-001", "unit_cost_cents": 400,
         "rebate_bp": 250, "valid_from_day": 0, "valid_to_day": 10},
        {"contract_id": "K0002", "supplier_id": "S1", "sku": "SKU-001", "unit_cost_cents": 450,
         "rebate_bp": 0, "valid_from_day": 10, "valid_to_day": None}]
    fixture["orders"] = [
        {"order_id": "O000001", "customer_id": "C00001", "order_day": 9, "region_code": "north", "channel": "web"},
        {"order_id": "O000002", "customer_id": "C00002", "order_day": 10, "region_code": "north", "channel": "web"},
        {"order_id": "O000003", "customer_id": "C00001", "order_day": 11, "region_code": "north", "channel": "web"}]
    fixture["order_lines"] = [
        {"order_id": "O000001", "line_no": 1, "sku": "SKU-001", "quantity": 2, "unit_price_cents": 1000, "discount_cents": 100},
        {"order_id": "O000002", "line_no": 1, "sku": "SKU-001", "quantity": 1, "unit_price_cents": 1000, "discount_cents": 0},
        {"order_id": "O000003", "line_no": 1, "sku": "SKU-001", "quantity": 3, "unit_price_cents": 1000, "discount_cents": 0}]
    fixture["events"] = [
        {"seq": 1, "day": 12, "type": "order_cancelled", "data": {"order_id": "O000003"}},
        {"seq": 2, "day": 15, "type": "order_line_corrected",
         "data": {"order_id": "O000002", "line_no": 1, "quantity": 4}}]
    window = Window.week(1)
    state = ncore.Core(fixture)
    state.advance_to(14)
    north = next(r for r in metrics.finance_table(state, window) if r["region"] == "north")
    assert (north["order_count"], north["gross_revenue_cents"], north["discount_cents"],
            north["net_revenue_cents"], north["cancelled_order_count"], north["cancelled_net_cents"],
            north["cogs_cents"], north["rebate_cents"], north["gross_margin_cents"]) == \
        (2, 3000, 100, 2900, 1, 3000, 1250, 20, 1670)
    regional = next(r for r in metrics.regional_table(state, window) if r["region"] == "north")
    assert regional == {"region": "north", "order_count": 2, "net_revenue_cents": 2900,
                        "active_customers": 2, "avg_order_value_cents": 1450}
    state.advance_to(15)
    north = next(r for r in metrics.finance_table(state, window) if r["region"] == "north")
    assert (north["gross_revenue_cents"], north["net_revenue_cents"], north["cogs_cents"],
            north["rebate_cents"], north["gross_margin_cents"]) == (6000, 5900, 2600, 20, 3320)
