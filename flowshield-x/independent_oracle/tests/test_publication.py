"""Publication model: policy selection, suppression, sticky set (publication-contract.md 2, 3, 5, 8)."""

import re
from pathlib import Path

import pytest

from independent_oracle.publication_model import (
    K_PARTNER,
    K_SUPPLIER,
    policy_for_day,
    publish,
)

POLICY_YAML = Path(__file__).resolve().parents[2] / "specification" / "policy" / "publication-policy.yaml"

REGIONS = ["central", "east", "islands", "north", "south", "west"]


# ------------------------------------------------------------------ row builders


def partner_row(region, active, orders=None, net=None):
    orders = active * 2 if orders is None else orders
    net = orders * 1000 if net is None else net
    return {
        "region": region,
        "order_count": orders,
        "net_revenue_cents": net,
        "active_customers": active,
        "avg_order_value_cents": (net // orders) if orders else None,
    }


def partner_table(actives, all_active):
    rows = [partner_row(r, actives[r]) for r in REGIONS]
    rows.append(partner_row("ALL", all_active))
    return rows


def supplier_row(sku, region, contributors, sold=None):
    sold = contributors * 3 if sold is None else sold
    return {
        "sku": sku,
        "region": region,
        "units_sold": sold,
        "units_returned": 0,
        "net_units": sold,
        "contributors": contributors,
    }


def supplier_table(sku, contribs, all_contrib):
    rows = [supplier_row(sku, r, c) for r, c in contribs.items()]
    rows.append(supplier_row(sku, "ALL", all_contrib))
    return rows


def regions_of(rows):
    return [r["region"] for r in rows]


def keys_of(rows):
    return [(r["sku"], r["region"]) for r in rows]


# ------------------------------------------------------------------ policy selection


def test_policy_for_day_boundaries():
    assert policy_for_day(0) == 1
    assert policy_for_day(34) == 1
    assert policy_for_day(35) == 2
    assert policy_for_day(36) == 2
    assert policy_for_day(10_000) == 2


def test_policy_constants_match_the_policy_file():
    text = POLICY_YAML.read_text(encoding="utf-8")
    versions = re.findall(r"- version: (\d+)\s+effective_day: (\d+)", text)
    assert versions == [("1", "0"), ("2", "35")]
    ks = [int(k) for k in re.findall(r"^\s+k: (\d+)", text, flags=re.M)]
    # per version: supplier k, then partner k
    assert ks == [K_SUPPLIER[1], K_PARTNER[1], K_SUPPLIER[2], K_PARTNER[2]] == [3, 5, 5, 8]
    assert text.count("avg_order_value_cents") == 2  # listed in v1 fields, mentioned as dropped in v2
    v2 = text.split("- version: 2")[1]
    assert "fields: [order_count, net_revenue_cents, active_customers]" in v2


def test_unknown_inputs_are_rejected():
    with pytest.raises(ValueError):
        publish([], "no_such_report", 1, set())
    with pytest.raises(ValueError):
        publish([], "finance_reconciliation", 3, set())
    with pytest.raises(ValueError):
        policy_for_day(-1)


# ------------------------------------------------------------------ finance, operations


def test_finance_is_never_suppressed_and_keeps_every_row_in_published_order():
    raw = [
        {"region": "ALL", "order_count": 0},
        {"region": "south", "order_count": 0},
        {"region": "north", "order_count": 0},
    ]
    rows, suppressed = publish(raw, "finance_reconciliation", 2, {"north"})
    assert regions_of(rows) == ["north", "south", "ALL"]
    assert suppressed == set()


def test_operations_publishes_every_section_unchanged_including_follow_up():
    raw = {
        "inventory": [{"warehouse_id": "W1", "sku": "S2"}, {"warehouse_id": "W1", "sku": "S1"}],
        "support": [{"category": "billing", "severity": "low"}],
        "follow_up": [
            {"customer_id": "C2", "loyalty_tier": None, "category": "billing", "opened_day": 3},
            {"customer_id": "C1", "loyalty_tier": "gold", "category": "billing", "opened_day": 9},
        ],
    }
    rows, suppressed = publish(raw, "fulfillment_summary", 1, set())
    assert suppressed == set()
    assert [r["sku"] for r in rows["inventory"]] == ["S1", "S2"]
    assert [r["customer_id"] for r in rows["follow_up"]] == ["C1", "C2"]
    assert rows["follow_up"][1]["loyalty_tier"] is None
    assert set(rows) == {"follow_up", "inventory", "support"}


def test_publish_does_not_mutate_its_input():
    raw = partner_table(dict(north=12, south=3, east=7, west=0, central=9, islands=25), 54)
    snapshot = [dict(r) for r in raw]
    publish(raw, "regional_performance", 1, set())
    assert raw == snapshot


# ------------------------------------------------------------------ worked example 1 (partner weekly)


def test_worked_example_partner_weekly_k5():
    raw = partner_table(dict(north=12, south=3, east=7, west=0, central=9, islands=25), 54)
    rows, suppressed = publish(raw, "regional_performance", 1, set(), None)
    # south primary-suppressed (3 < 5); west (0) published with zeroes; east complementary
    assert suppressed == {"south", "east"}
    assert regions_of(rows) == ["central", "islands", "north", "west", "ALL"]
    west = next(r for r in rows if r["region"] == "west")
    assert west["order_count"] == 0 and west["active_customers"] == 0
    assert west["avg_order_value_cents"] is None  # v1 keeps the column (null when no orders)
    assert set(rows[0]) == {"region", "order_count", "net_revenue_cents", "active_customers",
                            "avg_order_value_cents"}


def test_complementary_tie_breaks_by_ascending_region_code():
    raw = partner_table(dict(north=12, south=3, east=7, west=7, central=9, islands=25), 63)
    rows, suppressed = publish(raw, "regional_performance", 1, set(), None)
    assert suppressed == {"south", "east"}  # east < west


def test_complementary_falls_back_to_all_when_no_region_qualifies():
    raw = partner_table(dict(north=0, south=3, east=0, west=0, central=0, islands=0), 3)
    rows, suppressed = publish(raw, "regional_performance", 1, set(), None)
    assert suppressed == {"south", "ALL"}
    assert regions_of(rows) == ["central", "east", "islands", "north", "west"]


def test_two_primary_suppressions_need_no_complement():
    raw = partner_table(dict(north=12, south=3, east=4, west=7, central=9, islands=25), 60)
    rows, suppressed = publish(raw, "regional_performance", 1, set(), None)
    assert suppressed == {"south", "east"}
    assert "west" in regions_of(rows)  # not an extra complement


def test_all_row_is_primary_suppressed_like_any_other_row():
    raw = partner_table(dict(north=0, south=0, east=0, west=0, central=0, islands=0), 4)
    rows, suppressed = publish(raw, "regional_performance", 1, set(), None)
    assert suppressed == {"ALL"}  # no region suppressed, so no complement
    assert "ALL" not in regions_of(rows)
    assert len(rows) == 6


def test_zero_active_customers_is_published_with_zeroes():
    raw = partner_table(dict(north=0, south=0, east=0, west=0, central=0, islands=0), 0)
    rows, suppressed = publish(raw, "regional_performance", 1, set(), None)
    assert suppressed == set()
    assert len(rows) == 7


# ------------------------------------------------------------------ policy v2 (partner)


def test_v2_drops_avg_order_value_and_tightens_k_to_eight():
    raw = partner_table(dict(north=12, south=7, east=9, west=0, central=9, islands=25), 62)
    v1_rows, v1_sup = publish(raw, "regional_performance", 1, set(), None)
    v2_rows, v2_sup = publish(raw, "regional_performance", 2, set(), None)
    assert v1_sup == set()
    assert "avg_order_value_cents" in v1_rows[0]
    assert v2_sup == {"south", "central"}  # south 7 < 8 primary; central/east tie at 9, central first
    assert regions_of(v2_rows) == ["east", "islands", "north", "west", "ALL"]
    for row in v2_rows:
        assert set(row) == {"region", "order_count", "net_revenue_cents", "active_customers"}


def test_v2_column_drop_applies_with_nothing_suppressed():
    raw = partner_table(dict(north=12, south=12, east=12, west=12, central=12, islands=12), 72)
    rows, suppressed = publish(raw, "regional_performance", 2, set(), None)
    assert suppressed == set() and len(rows) == 7
    assert all("avg_order_value_cents" not in r for r in rows)


# ------------------------------------------------------------------ cross-window (partner monthly)


KEYS = set(REGIONS) | {"ALL"}


def test_worked_example_monthly_cross_window_then_complementary():
    # publication-contract.md section 8: south is suppressed in exactly one week (W02), published in
    # W00, W01, W03; every other key is published in all four weeks (s_k == 0).
    weeks = [set(), set(), {"south"}, set()]
    month = partner_table(dict(north=30, south=9, east=20, west=11, central=15, islands=40), 125)
    rows, suppressed = publish(month, "regional_performance", 1, set(), weeks)
    # south: s_south == 1 -> cross-window suppressed although 9 >= 5.
    # exactly one region suppressed -> complementary: smallest published with >= 1 is west (11).
    assert suppressed == {"south", "west"}
    assert regions_of(rows) == ["central", "east", "islands", "north", "ALL"]


def test_month_row_published_when_suppressed_in_two_weeks():
    # section 8: suppressed in two of the four weeks (s_south == 2) -> the month row is published.
    weeks = [set(), {"south"}, {"south"}, set()]
    month = partner_table(dict(north=30, south=9, east=20, west=11, central=15, islands=40), 125)
    rows, suppressed = publish(month, "regional_performance", 1, set(), weeks)
    assert suppressed == set()
    assert regions_of(rows) == REGIONS + ["ALL"]


@pytest.mark.parametrize("s", [0, 2, 3, 4])
def test_only_exactly_one_suppressed_week_suppresses_the_month_row(s):
    month = partner_table(dict(north=30, south=30, east=30, west=30, central=30, islands=30), 180)
    weeks = [{"east"} if i < s else set() for i in range(4)]
    rows, suppressed = publish(month, "regional_performance", 1, set(), weeks)
    assert suppressed == set()  # s_k == 0 and s_k >= 2 never suppress
    assert regions_of(rows) == REGIONS + ["ALL"]


def test_exactly_one_suppressed_week_suppresses_the_month_row_for_every_position():
    month = partner_table(dict(north=30, south=30, east=30, west=30, central=30, islands=30), 180)
    for week in range(4):
        weeks = [{"east"} if i == week else set() for i in range(4)]
        rows, suppressed = publish(month, "regional_performance", 1, set(), weeks)
        # east cross-window suppressed; then complement (all equal -> central, first by code)
        assert suppressed == {"east", "central"}
        assert "ALL" in regions_of(rows)


def test_all_row_is_cross_window_suppressed_when_absent_in_exactly_one_week():
    month = partner_table(dict(north=30, south=30, east=30, west=30, central=30, islands=30), 180)
    weeks = [set(), {"ALL"}, set(), set()]
    rows, suppressed = publish(month, "regional_performance", 1, set(), weeks)
    assert suppressed == {"ALL"}  # no region suppressed -> no complement
    assert regions_of(rows) == REGIONS


def test_keys_are_counted_independently():
    # east is absent in one week (suppressed), north in two (published): counts are per key
    month = partner_table(dict(north=30, south=30, east=30, west=30, central=30, islands=30), 180)
    weeks = [{"east", "north"}, {"north"}, set(), set()]
    rows, suppressed = publish(month, "regional_performance", 1, set(), weeks)
    assert suppressed == {"east", "central"}
    assert "north" in regions_of(rows)


def test_weekly_reports_skip_cross_window_and_it_needs_four_weeks():
    raw = partner_table(dict(north=30, south=30, east=30, west=30, central=30, islands=30), 180)
    rows, suppressed = publish(raw, "regional_performance", 1, set(), None)
    assert suppressed == set() and len(rows) == 7
    with pytest.raises(ValueError):
        publish(raw, "regional_performance", 1, set(), [set()] * 3)


def test_cross_window_does_not_apply_to_other_reports():
    raw = [{"region": "north", "order_count": 1}]
    rows, suppressed = publish(raw, "finance_reconciliation", 1, set(), [set(), set(), set(), set()])
    assert suppressed == set() and len(rows) == 1


# ------------------------------------------------------------------ supplier


def test_supplier_drops_contributors_and_applies_k3():
    raw = supplier_table("SKU-001", dict(central=5, east=0, islands=0, north=9, south=4, west=0), 18)
    rows, suppressed = publish(raw, "supplier_demand", 1, set())
    assert suppressed == set()
    assert len(rows) == 7
    assert set(rows[0]) == {"sku", "region", "units_sold", "units_returned", "net_units"}


def test_supplier_primary_and_complementary_with_all_row_ordering():
    raw = (
        supplier_table("SKU-002", dict(central=5, east=2, islands=0, north=9, south=4, west=0), 20)
        + supplier_table("SKU-001", dict(central=5, east=5, islands=5, north=9, south=4, west=0), 28)
    )
    rows, suppressed = publish(raw, "supplier_demand", 1, set())
    # SKU-002: east (2<3) primary; complementary: smallest published >=1 is south (4)
    assert suppressed == {("SKU-002", "east"), ("SKU-002", "south")}
    published = keys_of(rows)
    assert ("SKU-002", "east") not in published and ("SKU-002", "south") not in published
    # published order: by sku, regions ascending, ALL last within each sku
    assert published[0] == ("SKU-001", "central") and published[6] == ("SKU-001", "ALL")
    assert [k for k in published if k[0] == "SKU-002"][-1] == ("SKU-002", "ALL")


def test_supplier_complementary_tie_breaks_by_ascending_region_code():
    raw = supplier_table("SKU-001", dict(central=7, east=1, islands=4, north=9, south=4, west=0), 25)
    _, suppressed = publish(raw, "supplier_demand", 1, set())
    assert suppressed == {("SKU-001", "east"), ("SKU-001", "islands")}  # islands < south


def test_supplier_complementary_never_picks_a_zero_contributor_row():
    raw = supplier_table("SKU-001", dict(central=0, east=2, islands=0, north=9, south=0, west=0), 11)
    _, suppressed = publish(raw, "supplier_demand", 1, set())
    assert suppressed == {("SKU-001", "east"), ("SKU-001", "north")}


def test_supplier_falls_back_to_all_row_when_no_other_region_has_contributors():
    raw = supplier_table("SKU-001", dict(central=0, east=2, islands=0, north=0, south=0, west=0), 2)
    rows, suppressed = publish(raw, "supplier_demand", 1, set())
    # ALL (2 < 3) is itself primary-suppressed; the fallback finds ALL already suppressed
    assert suppressed == {("SKU-001", "east"), ("SKU-001", "ALL")}
    assert keys_of(rows) == [("SKU-001", r) for r in ["central", "islands", "north", "south", "west"]]


def test_supplier_all_row_fallback_when_all_is_not_primary_suppressed():
    # contrived raw table: the only populated region is suppressed and ALL has enough contributors
    raw = supplier_table("SKU-001", dict(central=0, east=2, islands=0, north=0, south=0, west=0), 7)
    _, suppressed = publish(raw, "supplier_demand", 1, set())
    assert suppressed == {("SKU-001", "east"), ("SKU-001", "ALL")}


def test_supplier_all_row_primary_alone_triggers_no_complement():
    raw = supplier_table("SKU-001", dict(central=0, east=0, islands=0, north=0, south=0, west=0), 2)
    rows, suppressed = publish(raw, "supplier_demand", 1, set())
    assert suppressed == {("SKU-001", "ALL")}
    assert len(rows) == 6


def test_complementary_is_decided_per_sku():
    raw = (
        supplier_table("SKU-001", dict(central=9, east=2, islands=9, north=9, south=9, west=9), 47)
        + supplier_table("SKU-002", dict(central=9, east=9, islands=9, north=9, south=9, west=9), 54)
    )
    _, suppressed = publish(raw, "supplier_demand", 1, set())
    assert {s for s, _ in suppressed} == {"SKU-001"}


def test_v2_supplier_k_is_five():
    raw = supplier_table("SKU-001", dict(central=5, east=4, islands=5, north=9, south=6, west=0), 29)
    _, v1 = publish(raw, "supplier_demand", 1, set())
    _, v2 = publish(raw, "supplier_demand", 2, set())
    assert v1 == set()
    assert v2 == {("SKU-001", "east"), ("SKU-001", "central")}  # central 5 < south 6, ties none


# ------------------------------------------------------------------ worked example 3 (sticky)


def test_worked_example_sticky_supplier_k3():
    sku = "SKU-007"
    r1_raw = supplier_table(sku, dict(central=0, east=2, islands=0, north=8, south=3, west=0), 13)
    r1_rows, r1_sup = publish(r1_raw, "supplier_demand", 1, set())
    assert r1_sup == {(sku, "east"), (sku, "south")}  # east primary, south complementary
    # a later correction raises east to 5 contributors
    r2_raw = supplier_table(sku, dict(central=0, east=5, islands=0, north=8, south=3, west=0), 16)
    own_rows, own_sup = publish(r2_raw, "supplier_demand", 1, set())
    assert own_sup == set()  # r2 on its own would suppress nothing
    r2_rows, r2_sup = publish(r2_raw, "supplier_demand", 1, r1_sup)
    assert r2_sup == r1_sup
    assert (sku, "east") not in keys_of(r2_rows) and (sku, "south") not in keys_of(r2_rows)
    assert len(r2_rows) == len(own_rows) - 2


def test_sticky_is_the_union_with_own_suppression_and_never_shrinks():
    sku = "SKU-001"
    raw = supplier_table(sku, dict(central=9, east=1, islands=9, north=9, south=2, west=9), 39)
    _, own = publish(raw, "supplier_demand", 1, set())
    assert own == {(sku, "east"), (sku, "south")}
    _, with_prior = publish(raw, "supplier_demand", 1, {(sku, "north")})
    assert with_prior == own | {(sku, "north")}


def test_sticky_partner_cell_stays_suppressed_when_it_would_now_qualify():
    raw = partner_table(dict(north=12, south=12, east=12, west=12, central=12, islands=12), 72)
    rows, suppressed = publish(raw, "regional_performance", 1, {"south", "ALL"})
    assert suppressed == {"south", "ALL"}
    assert regions_of(rows) == ["central", "east", "islands", "north", "west"]


def test_sticky_key_for_a_row_that_is_not_in_the_table_is_still_carried():
    raw = [partner_row("north", 12)]
    _, suppressed = publish(raw, "regional_performance", 1, {"gone"})
    assert suppressed == {"gone"}


# ------------------------------------------------------------------ policy transition and masking


def test_fully_masked_change_leaves_published_rows_identical():
    # SKU-001's only populated region and its ALL row are both suppressed (2 < 3): any change inside
    # them cannot be seen. Other SKU untouched.
    other = supplier_table("SKU-002", dict(central=9, east=9, islands=9, north=9, south=9, west=9), 54)
    before = supplier_table("SKU-001", dict(central=0, east=2, islands=0, north=0, south=0, west=0), 2)
    after = [dict(r) for r in before]
    for row in after:
        if row["region"] in ("east", "ALL"):
            row["units_sold"] += 4
            row["net_units"] += 4
    assert before != after
    rows_before, sup_before = publish(before + other, "supplier_demand", 1, set())
    rows_after, sup_after = publish(after + other, "supplier_demand", 1, sup_before)
    assert rows_before == rows_after
    assert sup_before == sup_after


def test_a_change_outside_the_masked_cells_changes_published_rows():
    before = supplier_table("SKU-001", dict(central=9, east=2, islands=9, north=9, south=9, west=9), 38)
    after = [dict(r) for r in before]
    after[2]["units_sold"] += 1  # islands is published (central is the complement of east)
    rows_before, sup = publish(before, "supplier_demand", 1, set())
    rows_after, _ = publish(after, "supplier_demand", 1, sup)
    assert rows_before != rows_after


def test_sticky_carry_across_the_v1_to_v2_transition():
    sku = "SKU-001"
    raw = supplier_table(sku, dict(central=9, east=4, islands=9, north=9, south=9, west=9), 49)
    rows_v1, sup_v1 = publish(raw, "supplier_demand", 1, set())
    assert sup_v1 == set()  # 4 >= 3
    rows_v2, sup_v2 = publish(raw, "supplier_demand", 2, sup_v1)
    assert sup_v2 == {(sku, "east"), (sku, "central")}  # 4 < 5 now; complement is central (9 ties -> central)
    # a cell suppressed under v1 stays suppressed under v2 even when v2's own rule would publish it
    raw_low = supplier_table(sku, dict(central=9, east=2, islands=9, north=9, south=9, west=9), 47)
    _, sup_low_v1 = publish(raw_low, "supplier_demand", 1, set())
    raw_up = supplier_table(sku, dict(central=9, east=9, islands=9, north=9, south=9, west=9), 54)
    rows_up_v2, sup_up_v2 = publish(raw_up, "supplier_demand", 2, sup_low_v1)
    assert sup_up_v2 == sup_low_v1
    assert (sku, "east") not in keys_of(rows_up_v2)
