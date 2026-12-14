"""Raw metric tables (business-metrics.md sections 2-4)."""

import pytest

from independent_oracle.analytical_model import Window, raw_tables, round_half_up
from independent_oracle.model import (
    EffectiveState,
    InventoryOpening,
    Product,
    Region,
    Supplier,
    Warehouse,
)
from independent_oracle.tests.builders import (
    base_fixture,
    contract,
    customer,
    event,
    line,
    movement,
    order,
    ticket,
)

W01 = Window.week(1)


def tables(fixture, day, report_type, window):
    return raw_tables(EffectiveState.at_day(fixture, day), report_type, window)


def by_key(rows, *keys):
    return {tuple(r[k] for k in keys): r for r in rows}


def assert_only_ints_and_none(value):
    """No floats anywhere (business-metrics.md section 6 of publication-contract: exact integers)."""
    if isinstance(value, dict):
        for v in value.values():
            assert_only_ints_and_none(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            assert_only_ints_and_none(v)
    else:
        assert not isinstance(value, float), value
        assert not isinstance(value, bool), value


# ------------------------------------------------------------------ windows


def test_window_math_and_ids():
    assert (Window.week(0).first_day, Window.week(0).last_day, Window.week(0).id) == (0, 6, "W00")
    assert (W01.first_day, W01.last_day, W01.id) == (7, 13, "W01")
    assert (Window.month(0).first_day, Window.month(0).last_day, Window.month(0).id) == (0, 27, "M00")
    m1 = Window.month(1)
    assert (m1.first_day, m1.last_day, m1.id) == (28, 55, "M01")
    assert Window.week(12).id == "W12" and Window.month(10).id == "M10"
    assert W01.contains(7) and W01.contains(13) and not W01.contains(6) and not W01.contains(14)


def test_window_parse_roundtrip_and_rejects_garbage():
    assert Window.parse("W03") == Window.week(3)
    assert Window.parse("M02") == Window.month(2)
    for bad in ("X01", "W1", "w01", "W", "", "W-1", "M0a"):
        with pytest.raises(ValueError):
            Window.parse(bad)


def test_round_half_up():
    assert round_half_up(2900, 2) == 1450
    assert round_half_up(5, 2) == 3  # 2.5 rounds up
    assert round_half_up(7, 3) == 2  # 2.33 rounds down
    assert round_half_up(8, 3) == 3  # 2.67 rounds up
    assert round_half_up(0, 4) == 0


def test_unknown_report_type_rejected():
    st = EffectiveState.at_day(base_fixture(), 0)
    for bad in ("audit_evidence", "nonsense"):
        with pytest.raises(ValueError):
            raw_tables(st, bad, W01)


# ----------------------------------------------- business-metrics.md section 4


def worked_example():
    return base_fixture(
        customers=[customer("C00001"), customer("C00002")],
        orders=[
            order("O000001", "C00001", 9, "north"),
            order("O000002", "C00002", 10, "north"),
            order("O000003", "C00001", 11, "north"),
        ],
        order_lines=[
            line("O000001", 1, "SKU-001", 2, 1000, 100),
            line("O000002", 1, "SKU-001", 1, 1000, 0),
            line("O000003", 1, "SKU-001", 3, 1000, 0),
        ],
        supplier_contracts=[
            contract("K0001", unit_cost_cents=400, rebate_bp=250, valid_from_day=0, valid_to_day=10),
            contract("K0002", unit_cost_cents=450, rebate_bp=0, valid_from_day=10, valid_to_day=None),
        ],
        events=[
            event(1, 12, "order_cancelled", order_id="O000003"),
            event(2, 15, "order_line_corrected", order_id="O000002", line_no=1, quantity=4),
        ],
    )


FINANCE_COLUMNS = {
    "region", "order_count", "gross_revenue_cents", "discount_cents", "net_revenue_cents",
    "cancelled_order_count", "cancelled_net_cents", "cogs_cents", "rebate_cents", "gross_margin_cents",
}


def test_worked_example_day_14_finance_to_the_cent():
    rows = tables(worked_example(), 14, "finance_reconciliation", W01)
    assert [r["region"] for r in rows] == ["north", "ALL"]
    for row in rows:
        assert set(row) == FINANCE_COLUMNS
        assert row["order_count"] == 2
        assert row["gross_revenue_cents"] == 3000
        assert row["discount_cents"] == 100
        assert row["net_revenue_cents"] == 2900
        assert row["cancelled_order_count"] == 1
        assert row["cancelled_net_cents"] == 3000
        assert row["cogs_cents"] == 1250
        assert row["rebate_cents"] == 20
        assert row["gross_margin_cents"] == 1670


def test_worked_example_day_15_finance_to_the_cent():
    rows = tables(worked_example(), 15, "finance_reconciliation", W01)
    for row in rows:
        assert row["gross_revenue_cents"] == 6000
        assert row["net_revenue_cents"] == 5900
        assert row["cogs_cents"] == 2600
        assert row["rebate_cents"] == 20
        assert row["gross_margin_cents"] == 3320
        assert row["order_count"] == 2 and row["cancelled_order_count"] == 1


def test_worked_example_day_14_regional_performance():
    rows = tables(worked_example(), 14, "regional_performance", W01)
    assert [r["region"] for r in rows] == ["north", "ALL"]
    for row in rows:
        assert row == {
            "region": row["region"],
            "order_count": 2,
            "net_revenue_cents": 2900,
            "active_customers": 2,
            "avg_order_value_cents": 1450,
        }


def test_worked_example_before_cancellation_event_counts_all_three_orders():
    rows = tables(worked_example(), 11, "finance_reconciliation", W01)
    assert rows[-1]["order_count"] == 3
    assert rows[-1]["cancelled_order_count"] == 0


def test_worked_example_neighbouring_windows_are_empty():
    for window in (Window.week(0), Window.week(2)):
        rows = tables(worked_example(), 15, "finance_reconciliation", window)
        assert {r["region"] for r in rows} == {"north", "ALL"}  # rows exist even when all zero
        assert all(r["order_count"] == 0 and r["gross_margin_cents"] == 0 for r in rows)


# --------------------------------------------------------------- finance edges


def test_contract_boundary_day_uses_exclusive_valid_to():
    fx = base_fixture(
        customers=[customer()],
        orders=[order("O000001", "C00001", 9), order("O000002", "C00001", 10)],
        order_lines=[line("O000001", 1, "SKU-001", 1, 1000, 0), line("O000002", 1, "SKU-001", 1, 1000, 0)],
        supplier_contracts=[
            contract("K0001", unit_cost_cents=400, rebate_bp=0, valid_from_day=0, valid_to_day=10),
            contract("K0002", unit_cost_cents=450, rebate_bp=0, valid_from_day=10),
        ],
    )
    assert tables(fx, 14, "finance_reconciliation", W01)[-1]["cogs_cents"] == 400 + 450


def test_rebate_is_floored_per_line_not_on_the_total():
    fx = base_fixture(
        customers=[customer()],
        orders=[order("O000001", "C00001", 9)],
        order_lines=[line("O000001", 1, "SKU-001", 1, 1000, 0), line("O000001", 2, "SKU-001", 1, 1000, 0)],
        supplier_contracts=[contract("K0001", unit_cost_cents=399, rebate_bp=250)],
    )
    row = tables(fx, 14, "finance_reconciliation", W01)[-1]
    assert row["cogs_cents"] == 798
    assert row["rebate_cents"] == 9 + 9  # (399*250)//10000 per line; the total would give 19


def test_amendment_changes_cogs_per_field_and_retroactively_by_effective_day():
    fx = base_fixture(
        customers=[customer()],
        orders=[order("O000001", "C00001", 9)],
        order_lines=[line("O000001", 1, "SKU-001", 10, 1000, 0)],
        supplier_contracts=[contract("K0001", unit_cost_cents=400, rebate_bp=250, valid_from_day=0)],
        events=[
            event(1, 16, "contract_amended", contract_id="K0001", effective_day=8, unit_cost_cents=500),
            event(2, 17, "contract_amended", contract_id="K0001", effective_day=12, rebate_bp=1000),
        ],
    )
    row_before = tables(fx, 15, "finance_reconciliation", W01)[-1]
    assert (row_before["cogs_cents"], row_before["rebate_cents"]) == (4000, 100)
    row_mid = tables(fx, 16, "finance_reconciliation", W01)[-1]
    assert (row_mid["cogs_cents"], row_mid["rebate_cents"]) == (5000, 125)
    # the second amendment is effective from day 12; the order is on day 9, so rebate is unchanged
    row_after = tables(fx, 17, "finance_reconciliation", W01)[-1]
    assert (row_after["cogs_cents"], row_after["rebate_cents"]) == (5000, 125)


def test_late_arriving_order_is_attributed_to_its_order_day():
    from independent_oracle.tests.builders import line_dict, order_dict

    o = order("O000009", "C00001", 9)
    fx = base_fixture(
        customers=[customer()],
        supplier_contracts=[contract()],
        events=[event(1, 20, "order_created", order=order_dict(o),
                      lines=[line_dict(line("O000009", 1, "SKU-001", 1, 1000, 0))])],
    )
    assert tables(fx, 19, "finance_reconciliation", W01)[-1]["order_count"] == 0
    assert tables(fx, 20, "finance_reconciliation", W01)[-1]["order_count"] == 1
    assert tables(fx, 20, "finance_reconciliation", Window.week(2))[-1]["order_count"] == 0


def test_cancelled_order_contributes_only_to_cancelled_columns_everywhere():
    fx = base_fixture(
        customers=[customer()],
        orders=[order("O000001", "C00001", 9)],
        order_lines=[line("O000001", 1, "SKU-001", 2, 1000, 100)],
        supplier_contracts=[contract()],
        events=[event(1, 10, "order_cancelled", order_id="O000001")],
    )
    fin = tables(fx, 10, "finance_reconciliation", W01)[-1]
    assert fin["cancelled_order_count"] == 1 and fin["cancelled_net_cents"] == 1900
    for column in ("order_count", "gross_revenue_cents", "discount_cents", "net_revenue_cents",
                   "cogs_cents", "rebate_cents", "gross_margin_cents"):
        assert fin[column] == 0, column
    reg = tables(fx, 10, "regional_performance", W01)[-1]
    assert (reg["order_count"], reg["net_revenue_cents"], reg["active_customers"]) == (0, 0, 0)
    assert reg["avg_order_value_cents"] is None
    sup = by_key(tables(fx, 10, "supplier_demand", W01)["S1"], "sku", "region")
    assert sup[("SKU-001", "ALL")]["units_sold"] == 0 and sup[("SKU-001", "ALL")]["contributors"] == 0


def test_month_additive_fields_equal_sum_of_four_weeks():
    fx = base_fixture(
        customers=[customer("C00001"), customer("C00002")],
        orders=[order("O000001", "C00001", 2), order("O000002", "C00002", 9), order("O000003", "C00001", 27)],
        order_lines=[line("O000001", 1, "SKU-001", 1, 1000, 0), line("O000002", 1, "SKU-001", 2, 1000, 50),
                     line("O000003", 1, "SKU-001", 3, 1000, 0)],
        supplier_contracts=[contract()],
    )
    month = tables(fx, 40, "finance_reconciliation", Window.month(0))[-1]
    weeks = [tables(fx, 40, "finance_reconciliation", Window.week(w))[-1] for w in range(4)]
    for column in ("order_count", "gross_revenue_cents", "net_revenue_cents", "cogs_cents", "rebate_cents"):
        assert month[column] == sum(w[column] for w in weeks), column
    assert month["order_count"] == 3


# ------------------------------------------------------- regional performance


def two_region_fixture():
    return base_fixture(
        regions=[Region("north", "North"), Region("south", "South")],
        warehouses=[Warehouse("W1", "north"), Warehouse("W2", "south")],
        customers=[customer("C00001"), customer("C00002")],
        orders=[
            order("O000001", "C00001", 8, "north"),
            order("O000002", "C00001", 9, "south"),
            order("O000003", "C00002", 9, "south"),
        ],
        order_lines=[line("O000001", 1, "SKU-001", 1, 1000, 0), line("O000002", 1, "SKU-001", 1, 1000, 0),
                     line("O000003", 1, "SKU-001", 1, 1000, 0)],
        supplier_contracts=[contract()],
    )


def test_distinct_customers_in_all_row_is_not_the_sum_of_regions():
    rows = by_key(tables(two_region_fixture(), 14, "regional_performance", W01), "region")
    assert rows[("north",)]["active_customers"] == 1
    assert rows[("south",)]["active_customers"] == 2
    assert rows[("ALL",)]["active_customers"] == 2  # not 3
    assert rows[("ALL",)]["order_count"] == 3


def test_avg_order_value_rounds_half_up_and_is_null_for_empty_region():
    fx = base_fixture(
        regions=[Region("north", "North"), Region("south", "South")],
        customers=[customer()],
        orders=[order("O000001", "C00001", 8, "north"), order("O000002", "C00001", 9, "north")],
        order_lines=[line("O000001", 1, "SKU-001", 1, 3, 0), line("O000002", 1, "SKU-001", 1, 2, 0)],
        supplier_contracts=[contract()],
    )
    rows = by_key(tables(fx, 14, "regional_performance", W01), "region")
    assert rows[("north",)]["avg_order_value_cents"] == 3  # 5/2 = 2.5 -> 3
    assert rows[("south",)]["avg_order_value_cents"] is None
    assert rows[("south",)]["order_count"] == 0
    assert rows[("ALL",)]["avg_order_value_cents"] == 3


# ------------------------------------------------------------ supplier demand


def supplier_fixture(**extra):
    values = dict(
        regions=[Region("north", "North"), Region("south", "South")],
        warehouses=[Warehouse("W1", "north"), Warehouse("W2", "south")],
        suppliers=[Supplier("S1", "One", True), Supplier("S2", "Two", False)],
        products=[Product("SKU-001", "Widget", "tools", "S1"), Product("SKU-002", "Gadget", "toys", "S2"),
                  Product("SKU-003", "Gizmo", "tools", "S1")],
        inventory_opening=[InventoryOpening("W1", "SKU-001", 100), InventoryOpening("W2", "SKU-001", 5)],
        customers=[customer("C00001"), customer("C00002")],
        orders=[order("O000001", "C00001", 8, "north"), order("O000002", "C00002", 9, "south")],
        order_lines=[line("O000001", 1, "SKU-001", 3, 1000, 0), line("O000002", 1, "SKU-001", 2, 1000, 0)],
        supplier_contracts=[contract("K0001", sku="SKU-001"), contract("K0002", sku="SKU-002", supplier_id="S2"),
                            contract("K0003", sku="SKU-003")],
    )
    values.update(extra)
    return base_fixture(**values)


def test_supplier_demand_row_universe_and_sorting():
    result = tables(supplier_fixture(), 14, "supplier_demand", W01)
    assert sorted(result) == ["S1", "S2"]
    keys = [(r["sku"], r["region"]) for r in result["S1"]]
    assert keys == [("SKU-001", "north"), ("SKU-001", "south"), ("SKU-001", "ALL"),
                    ("SKU-003", "north"), ("SKU-003", "south"), ("SKU-003", "ALL")]
    assert [(r["sku"], r["region"]) for r in result["S2"]][-1] == ("SKU-002", "ALL")


def test_supplier_demand_units_contributors_and_all_row():
    rows = by_key(tables(supplier_fixture(), 14, "supplier_demand", W01)["S1"], "sku", "region")
    assert rows[("SKU-001", "north")]["units_sold"] == 3 and rows[("SKU-001", "north")]["contributors"] == 1
    assert rows[("SKU-001", "south")]["units_sold"] == 2
    all_row = rows[("SKU-001", "ALL")]
    assert (all_row["units_sold"], all_row["contributors"], all_row["net_units"]) == (5, 2, 5)
    zero = rows[("SKU-003", "ALL")]
    assert (zero["units_sold"], zero["units_returned"], zero["net_units"], zero["contributors"]) == (0, 0, 0, 0)


def test_return_belongs_to_event_day_window_and_can_make_net_negative():
    fx = supplier_fixture(events=[
        event(1, 16, "return_processed", return_id="R1", order_id="O000001", line_no=1,
              warehouse_id="W1", quantity=3),
    ])
    w1 = by_key(tables(fx, 16, "supplier_demand", W01)["S1"], "sku", "region")
    w2 = by_key(tables(fx, 16, "supplier_demand", Window.week(2))["S1"], "sku", "region")
    assert w1[("SKU-001", "north")]["units_returned"] == 0  # order's own week is untouched
    north = w2[("SKU-001", "north")]
    assert (north["units_sold"], north["units_returned"], north["net_units"]) == (0, 3, -3)
    assert north["contributors"] == 1  # the returning customer counts
    assert w2[("SKU-001", "ALL")]["net_units"] == -3
    # revenue untouched by the return
    assert tables(fx, 16, "finance_reconciliation", W01)[-1]["net_revenue_cents"] == 5000


def test_cancellation_on_a_later_day_changes_only_the_orders_own_window():
    # C1: the order belongs to W01 (day 9); cancelled on day 20 (W02). business-metrics.md section 2.1:
    # a cancellation applies to the order's own windows even when the event day is later.
    fx = base_fixture(
        customers=[customer()],
        orders=[order("O000001", "C00001", 9)],
        order_lines=[line("O000001", 1, "SKU-001", 2, 1000, 100)],
        supplier_contracts=[contract()],
        events=[event(1, 20, "order_cancelled", order_id="O000001")],
    )
    w2 = Window.week(2)
    for report_type in ("finance_reconciliation", "regional_performance"):
        before, after = tables(fx, 19, report_type, W01), tables(fx, 20, report_type, W01)
        assert before != after, report_type
        assert tables(fx, 19, report_type, w2) == tables(fx, 20, report_type, w2), report_type
    fin_before, fin_after = (tables(fx, d, "finance_reconciliation", W01)[-1] for d in (19, 20))
    assert (fin_before["order_count"], fin_before["cancelled_order_count"]) == (1, 0)
    assert (fin_after["order_count"], fin_after["cancelled_order_count"]) == (0, 1)
    assert fin_after["cancelled_net_cents"] == 1900
    fin_w2 = tables(fx, 20, "finance_reconciliation", w2)[-1]
    assert fin_w2["order_count"] == 0 and fin_w2["cancelled_order_count"] == 0
    assert tables(fx, 20, "regional_performance", W01)[-1]["order_count"] == 0


def test_return_into_a_warehouse_of_another_region_keeps_the_orders_region_for_demand():
    # C2a: O000001 is a north order; the goods come back into W2, a south warehouse
    fx = supplier_fixture(events=[
        event(1, 10, "return_processed", return_id="R1", order_id="O000001", line_no=1,
              warehouse_id="W2", quantity=1)])
    demand = by_key(tables(fx, 10, "supplier_demand", W01)["S1"], "sku", "region")
    assert demand[("SKU-001", "north")]["units_returned"] == 1  # the ORDER's region
    assert demand[("SKU-001", "south")]["units_returned"] == 0  # not the warehouse's region
    assert demand[("SKU-001", "ALL")]["units_returned"] == 1
    inv = by_key(tables(fx, 10, "fulfillment_summary", W01)["inventory"], "warehouse_id", "sku")
    assert inv[("W2", "SKU-001")]["returned_units"] == 1  # the WAREHOUSE's row
    assert inv[("W1", "SKU-001")]["returned_units"] == 0
    assert inv[("W2", "SKU-001")]["closing_on_hand_units"] == 5 + 1


def test_return_then_later_cancel_keeps_the_return_and_zeroes_the_sale():
    # C2b: business-metrics.md section 2.5: the goods physically came back, the sale is cancelled
    fx = supplier_fixture(events=[
        event(1, 10, "return_processed", return_id="R1", order_id="O000001", line_no=1,
              warehouse_id="W1", quantity=1),
        event(2, 12, "order_cancelled", order_id="O000001")])
    before = by_key(tables(fx, 11, "supplier_demand", W01)["S1"], "sku", "region")
    after = by_key(tables(fx, 12, "supplier_demand", W01)["S1"], "sku", "region")
    assert (before[("SKU-001", "north")]["units_sold"], before[("SKU-001", "north")]["net_units"]) == (3, 2)
    north = after[("SKU-001", "north")]
    assert (north["units_sold"], north["units_returned"], north["net_units"]) == (0, 1, -1)
    assert north["contributors"] == 1  # the returning customer still contributes
    assert after[("SKU-001", "ALL")]["net_units"] == after[("SKU-001", "ALL")]["units_sold"] - 1 == -1 + 2
    inv = by_key(tables(fx, 12, "fulfillment_summary", W01)["inventory"], "warehouse_id", "sku")
    assert inv[("W1", "SKU-001")]["returned_units"] == 1


def test_contributors_count_customers_once_across_lines_and_returns():
    fx = supplier_fixture(
        orders=[order("O000001", "C00001", 8, "north"), order("O000002", "C00001", 9, "north")],
        order_lines=[line("O000001", 1, "SKU-001", 1, 1000, 0), line("O000001", 2, "SKU-001", 1, 1000, 0),
                     line("O000002", 1, "SKU-001", 1, 1000, 0)],
        events=[event(1, 10, "return_processed", return_id="R1", order_id="O000001", line_no=1,
                      warehouse_id="W1", quantity=1)],
    )
    rows = by_key(tables(fx, 10, "supplier_demand", W01)["S1"], "sku", "region")
    assert rows[("SKU-001", "north")]["contributors"] == 1
    assert rows[("SKU-001", "ALL")]["contributors"] == 1


# -------------------------------------------------------------- fulfillment: inventory


def inventory_fixture(**extra):
    values = dict(
        regions=[Region("north", "North")],
        inventory_opening=[InventoryOpening("W1", "SKU-001", 100), InventoryOpening("W1", "SKU-002", 7)],
        products=[Product("SKU-001", "Widget", "tools", "S1"), Product("SKU-002", "Gadget", "tools", "S1")],
        customers=[customer()],
        orders=[order("O000001", "C00001", 3)],
        order_lines=[line("O000001", 1, "SKU-001", 2, 1000, 0)],
        inventory_movements=[
            movement("M000001", "W1", "SKU-001", 2, "receipt", 10),
            movement("M000002", "W1", "SKU-001", 8, "shipment", 4),
            movement("M000003", "W1", "SKU-001", 9, "adjustment", -3),
            movement("M000004", "W1", "SKU-001", 15, "receipt", 20),
        ],
    )
    values.update(extra)
    return base_fixture(**values)


def test_inventory_rows_are_cumulative_and_cover_every_pair():
    fx = inventory_fixture(events=[
        event(1, 10, "return_processed", return_id="R1", order_id="O000001", line_no=1,
              warehouse_id="W1", quantity=1),
    ])
    inv = by_key(tables(fx, 10, "fulfillment_summary", W01)["inventory"], "warehouse_id", "sku")
    row = inv[("W1", "SKU-001")]
    assert row["received_units"] == 0 and row["shipped_units"] == 4 and row["adjusted_units"] == -3
    assert row["returned_units"] == 1  # event day 10 is in W01
    assert row["net_change_units"] == 0 - 4 + 1 - 3 == -6
    assert row["closing_on_hand_units"] == 100 + 10 + (-6)  # includes week 0's receipt of 10
    other = inv[("W1", "SKU-002")]
    assert other["closing_on_hand_units"] == 7 and other["net_change_units"] == 0
    assert list(inv) == [("W1", "SKU-001"), ("W1", "SKU-002")]


def test_movement_correction_changes_every_later_closing_balance_only():
    fx = inventory_fixture(events=[event(1, 20, "inventory_movement_corrected", movement_id="M000001", quantity=25)])
    w0_before = by_key(tables(fx, 19, "fulfillment_summary", Window.week(0))["inventory"], "sku")
    w0_after = by_key(tables(fx, 20, "fulfillment_summary", Window.week(0))["inventory"], "sku")
    assert w0_before[("SKU-001",)]["closing_on_hand_units"] == 110
    assert w0_after[("SKU-001",)]["closing_on_hand_units"] == 125
    w2 = by_key(tables(fx, 20, "fulfillment_summary", Window.week(2))["inventory"], "sku")
    assert w2[("SKU-001",)]["closing_on_hand_units"] == 100 + 25 - 4 - 3 + 20
    w2_before = by_key(tables(fx, 19, "fulfillment_summary", Window.week(2))["inventory"], "sku")
    assert w2_before[("SKU-001",)]["closing_on_hand_units"] == 100 + 10 - 4 - 3 + 20


def test_window_boundary_days_belong_to_the_right_window_and_balance():
    fx = inventory_fixture(inventory_movements=[
        movement("M000001", "W1", "SKU-001", 6, "receipt", 5),    # last day of W00
        movement("M000002", "W1", "SKU-001", 7, "shipment", 2),   # first day of W01
        movement("M000003", "W1", "SKU-001", 13, "adjustment", 4),  # last day of W01
        movement("M000004", "W1", "SKU-001", 14, "receipt", 100),   # first day of W02
    ])
    pick = lambda w: by_key(tables(fx, 30, "fulfillment_summary", Window.week(w))["inventory"],  # noqa: E731
                            "sku")[("SKU-001",)]
    assert (pick(0)["received_units"], pick(0)["closing_on_hand_units"]) == (5, 105)
    assert (pick(1)["shipped_units"], pick(1)["adjusted_units"], pick(1)["closing_on_hand_units"]) == (2, 4, 107)
    assert (pick(2)["received_units"], pick(2)["closing_on_hand_units"]) == (100, 207)


def test_return_only_hits_its_own_warehouse_row():
    fx = inventory_fixture(
        warehouses=[Warehouse("W1", "north"), Warehouse("W2", "north")],
        inventory_opening=[InventoryOpening("W1", "SKU-001", 100), InventoryOpening("W2", "SKU-001", 0)],
        inventory_movements=[],
        events=[event(1, 10, "return_processed", return_id="R1", order_id="O000001", line_no=1,
                      warehouse_id="W2", quantity=2)],
    )
    inv = by_key(tables(fx, 10, "fulfillment_summary", W01)["inventory"], "warehouse_id")
    assert inv[("W1",)]["returned_units"] == 0 and inv[("W2",)]["returned_units"] == 2
    assert inv[("W2",)]["closing_on_hand_units"] == 2


# ----------------------------------------------------------- fulfillment: support


def support_fixture(tickets, events=()):
    return base_fixture(customers=[customer("C00001"), customer("C00002")],
                        support_tickets=tickets, events=list(events))


def test_support_section_has_sixteen_rows_sorted_by_byte_order():
    rows = tables(support_fixture([]), 14, "fulfillment_summary", W01)["support"]
    assert len(rows) == 16
    keys = [(r["category"], r["severity"]) for r in rows]
    assert keys == sorted(keys)
    assert keys[0] == ("account", "critical") and keys[-1] == ("product", "medium")
    assert all(r["median_resolution_days"] is None and r["tickets_opened"] == 0 for r in rows)


def test_support_counts_by_window_and_lower_median_resolution():
    tickets = [
        ticket("T00001", opened_day=1, category="billing", severity="low", resolved_day=8),   # 7
        ticket("T00002", opened_day=7, category="billing", severity="low", resolved_day=8),   # 1
        ticket("T00003", opened_day=7, category="billing", severity="low", resolved_day=10),  # 3
        ticket("T00004", opened_day=7, category="billing", severity="low", resolved_day=17),  # other window
        ticket("T00005", opened_day=9, category="billing", severity="low", resolved_day=9),   # 0
    ]
    rows = by_key(tables(support_fixture(tickets), 20, "fulfillment_summary", W01)["support"],
                  "category", "severity")
    row = rows[("billing", "low")]
    assert row["tickets_opened"] == 4  # T2 T3 T4 T5 opened in W01
    assert row["tickets_resolved"] == 4  # T1 T2 T3 T5 resolved in W01
    assert row["median_resolution_days"] == 1  # sorted [0,1,3,7], index (4-1)//2 = 1 -> lower median
    odd = by_key(tables(support_fixture(tickets[:3]), 20, "fulfillment_summary", W01)["support"],
                 "category", "severity")[("billing", "low")]
    assert odd["median_resolution_days"] == 3  # sorted [1,3,7], index 1


def test_ticket_reopen_removes_resolution_from_window():
    tickets = [ticket("T00001", opened_day=7, resolved_day=8)]
    fx = support_fixture(tickets, [event(1, 12, "ticket_updated", ticket_id="T00001", resolved_day=None)])
    before = by_key(tables(fx, 11, "fulfillment_summary", W01)["support"], "category", "severity")
    after = by_key(tables(fx, 12, "fulfillment_summary", W01)["support"], "category", "severity")
    assert before[("delivery", "low")]["tickets_resolved"] == 1
    assert after[("delivery", "low")]["tickets_resolved"] == 0
    assert after[("delivery", "low")]["median_resolution_days"] is None


# ------------------------------------------------------------ fulfillment: follow-up


def test_follow_up_lists_open_critical_tickets_as_of_window_end_sorted():
    tickets = [
        ticket("T00001", "C00002", opened_day=9, category="billing", severity="critical"),
        ticket("T00002", "C00001", opened_day=12, category="delivery", severity="critical"),
        ticket("T00003", "C00001", opened_day=8, category="account", severity="critical"),
        ticket("T00004", "C00001", opened_day=8, severity="critical", resolved_day=13),  # open on last day? resolved ON last day -> closed
        ticket("T00005", "C00001", opened_day=8, severity="critical", resolved_day=14),  # resolved after window end -> open
        ticket("T00006", "C00001", opened_day=14, severity="critical"),  # opened after window end
        ticket("T00007", "C00001", opened_day=8, severity="high"),  # not critical
        ticket("T00008", "C00001", opened_day=2, severity="critical", resolved_day=5),  # resolved before
    ]
    rows = tables(support_fixture(tickets), 30, "fulfillment_summary", W01)["follow_up"]
    assert [(r["customer_id"], r["opened_day"], r["category"]) for r in rows] == [
        ("C00001", 8, "account"),
        ("C00001", 8, "delivery"),  # T00005
        ("C00001", 12, "delivery"),
        ("C00002", 9, "billing"),
    ]
    assert all(set(r) == {"customer_id", "loyalty_tier", "category", "opened_day"} for r in rows)
    assert rows[0]["loyalty_tier"] == "bronze"


def test_follow_up_loyalty_tier_null_for_erased_customer_but_row_kept():
    tickets = [ticket("T00001", "C00001", opened_day=9, severity="critical")]
    fx = support_fixture(tickets, [
        event(1, 12, "customer_erasure_requested", request_id="ER0001", customer_id="C00001"),
    ])
    before = tables(fx, 11, "fulfillment_summary", W01)["follow_up"]
    after = tables(fx, 12, "fulfillment_summary", W01)["follow_up"]
    assert before[0]["loyalty_tier"] == "bronze"
    assert after == [{"customer_id": "C00001", "loyalty_tier": None, "category": "delivery", "opened_day": 9}]


# ------------------------------------------------------------------ invariants


def test_outputs_contain_only_ints_strings_and_none():
    fx = supplier_fixture(events=[
        event(1, 16, "return_processed", return_id="R1", order_id="O000001", line_no=1,
              warehouse_id="W1", quantity=1),
    ])
    for report in ("finance_reconciliation", "regional_performance", "supplier_demand", "fulfillment_summary"):
        assert_only_ints_and_none(tables(fx, 16, report, W01))
    assert_only_ints_and_none(tables(worked_example(), 14, "regional_performance", W01))


def test_raw_tables_do_not_mutate_state():
    st = EffectiveState.at_day(worked_example(), 14)
    first = raw_tables(st, "finance_reconciliation", W01)
    second = raw_tables(st, "finance_reconciliation", W01)
    assert first == second
