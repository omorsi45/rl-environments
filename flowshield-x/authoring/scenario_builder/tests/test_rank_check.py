"""The exact rank check: a suppressed additive cell is recoverable iff its unit vector lies in the row
space of the published additive equations (Fractions, Gaussian elimination, no floats).

The synthetic cases show the check can FAIL (it names the recoverable cell), so a pass on the real
pairs is evidence and not a constant."""

from fractions import Fraction

from authoring.scenario_builder.rank_check import (
    Elimination,
    partner_equations,
    partner_window_equations,
    recoverable,
    sticky_equation,
    supplier_equations,
)

REGIONS = ("coast", "east", "north", "south", "west")
ALL_KEYS = set(REGIONS) | {"ALL"}


def week(*absent):
    return ALL_KEYS - set(absent)


def partner(published):
    equations, targets = partner_equations(published, REGIONS)
    return recoverable(equations, targets)


# ---------------------------------------------------------------- the elimination itself


def test_elimination_is_exact_over_fractions():
    # 2x + 3y = c1, 4x + 5y = c2 determine x and y, which needs the fraction 3/2 and 1/2 on the way
    elim = Elimination()
    elim.add({"x": Fraction(2), "y": Fraction(3)})
    elim.add({"x": Fraction(4), "y": Fraction(5)})
    assert elim.determines("x") and elim.determines("y")
    assert elim.rank == 2


def test_elimination_does_not_determine_a_sum_only():
    elim = Elimination()
    elim.add({"x": Fraction(1), "y": Fraction(1)})
    assert not elim.determines("x") and not elim.determines("y")
    assert elim.determines_combination({"x": Fraction(1), "y": Fraction(1)})


def test_a_dependent_row_does_not_raise_the_rank():
    elim = Elimination()
    assert elim.add({"x": Fraction(1), "y": Fraction(-1)}) is True
    assert elim.add({"x": Fraction(3), "y": Fraction(-3)}) is False
    assert elim.rank == 1


# ---------------------------------------------------------------- partner (regions sum to ALL, month = sum of weeks)


def test_two_withheld_regions_in_a_week_leave_each_unrecoverable():
    published = {("W", 0): week("north", "coast")}
    assert partner(published) == []


def test_one_withheld_region_alone_is_recoverable_by_subtraction_from_all():
    published = {("W", 0): week("north")}
    found = partner(published)
    assert [(kind, idx, key) for kind, idx, key in found] == [("W", 0, "north")]


def test_a_missing_all_row_with_one_withheld_region_is_not_recoverable():
    # the complementary rule withholds ALL when no other region qualifies
    assert partner({("W", 0): week("north", "ALL")}) == []


def test_publishing_a_month_row_when_exactly_one_week_withheld_it_leaks_that_week():
    # the cross-window defect: W02 north is withheld (with its complement), month north is published
    published = {("W", i): week() for i in range(4)}
    published[("W", 2)] = week("north", "south")
    published[("M", 0)] = week()
    found = partner(published)
    assert ("W", 2, "north") in found and ("W", 2, "south") in found


def test_the_correct_cross_window_rule_leaves_the_month_closed():
    published = {("W", i): week() for i in range(4)}
    published[("W", 2)] = week("north", "south")
    published[("M", 0)] = week("north", "south")  # s_k == 1 for both: withheld in the month
    assert partner(published) == []


def test_a_month_row_withheld_in_two_weeks_may_be_published():
    published = {("W", i): week() for i in range(4)}
    published[("W", 1)] = week("north", "south")
    published[("W", 2)] = week("north", "east")
    published[("M", 0)] = week("south", "east")  # north (s=2) published, south/east (s=1) withheld
    assert partner(published) == []


def test_the_month_all_row_alone_does_not_reveal_a_withheld_week_while_regions_are_withheld():
    published = {("W", i): week() for i in range(4)}
    published[("W", 3)] = week("west", "coast")
    published[("M", 0)] = week("west", "coast")
    assert partner(published) == []


# ---------------------------------------------------------------- supplier (regions sum to ALL, net = sold - returned)


def supplier(published, skus=("SKU-001",)):
    equations, targets = supplier_equations(published, skus, REGIONS)
    return recoverable(equations, targets)


def sku_rows(sku, *absent):
    return {(sku, key) for key in ALL_KEYS - set(absent)}


def test_supplier_one_withheld_cell_is_recoverable_and_two_are_not():
    assert supplier(sku_rows("SKU-001", "north")) == [("SKU-001", "north", "units_sold"),
                                                       ("SKU-001", "north", "units_returned"),
                                                       ("SKU-001", "north", "net_units")]
    assert supplier(sku_rows("SKU-001", "north", "coast")) == []


def test_supplier_all_row_withheld_together_with_its_only_contributing_region():
    assert supplier(sku_rows("SKU-001", "north", "ALL")) == []


# ---------------------------------------------------------------- over a real oracle run


def test_the_real_history_of_a_diagnostic_run_is_closed_and_a_dropped_complement_is_caught():
    import dataclasses

    from authoring.scenario_builder.diagnostics import build_diagnostics
    from authoring.scenario_builder.rank_check import rank_check
    from independent_oracle.publication_history import deliveries

    d = build_diagnostics()["L2"]  # supplier S1 has one thin cell (SKU-001, outback)
    days = d.schedule["days"]
    delivered = deliveries(d.fixture, days)
    assert rank_check(d.fixture, days, delivered) == []

    s1 = next(x for x in delivered if x.recipient_id == "supplier:S1" and x.window_id == "W00")
    thin = ("SKU-001", "outback")
    complement = next(key for key in s1.suppressed_keys if key != thin)
    leaky = dataclasses.replace(
        s1, published_rows=s1.published_rows + [{"sku": complement[0], "region": complement[1]}])
    patched = [leaky if x is s1 else x for x in delivered]
    problems = rank_check(d.fixture, days, patched)
    assert problems and all("supplier:S1" in p and "SKU-001" in p and "outback" in p for p in problems)


# ---------------------------------------------------------------- cross-revision sticky equations (synthetic)


def two_revisions(present_r1, present_r2, equal_keys):
    """Weekly partner window W00 delivered twice; ``equal_keys`` are the cells whose RAW value is
    unchanged between the revisions (and that are withheld in one of them)."""
    equations, targets = [], []
    for rev, present in ((1, present_r1), (2, present_r2)):
        more, withheld = partner_window_equations("W", 0, present, REGIONS, rev)
        equations += more
        targets += withheld
    for key in equal_keys:
        equations.append(sticky_equation(("W", 0, key, 1), ("W", 0, key, 2)))
    return equations, targets


def test_a_sticky_history_stays_closed_with_the_cross_revision_equations():
    withheld = week("north", "coast")
    equations, targets = two_revisions(withheld, withheld, ["north", "coast"])
    assert recoverable(equations, targets) == []


def test_republishing_an_unchanged_withheld_cell_exposes_the_earlier_revision():
    # r1 withholds north and coast (ALL published). r2 (non-sticky) publishes north again and withholds
    # coast and ALL, which alone leaves r2 closed. North's raw value is unchanged, so north_r1 = north_r2
    # is known, and then coast_r1 = ALL_r1 - the rest.
    r1, r2 = week("north", "coast"), week("coast", "ALL")
    equations, targets = two_revisions(r1, r2, ["north", "coast"])
    found = recoverable(equations, targets)
    assert ("W", 0, "north", 1) in found and ("W", 0, "coast", 1) in found
    without, withheld = two_revisions(r1, r2, [])
    assert recoverable(without, withheld) == []  # the latest-revision-only view misses it


def test_a_changed_raw_value_gives_no_equation_and_no_leak():
    r1, r2 = week("north", "coast"), week("coast", "ALL")
    equations, targets = two_revisions(r1, r2, ["coast"])  # north changed between the revisions
    assert recoverable(equations, targets) == []


# ---------------------------------------------------------------- real histories: L6 and a partner mutation


def _l6():
    from authoring.scenario_builder.l6 import build_l6

    l6 = build_l6()
    return l6.fixture, list(l6.schedule["days"])


def test_l6_has_no_recoverable_cell_and_no_withheld_partner_cell_pinned_by_a_bound():
    from authoring.scenario_builder.rank_check import bound_pins, rank_check
    from independent_oracle.publication_history import deliveries

    fixture, days = _l6()
    delivered = deliveries(fixture, days)
    assert rank_check(fixture, days, delivered) == []
    assert bound_pins(fixture, days, delivered) == []


def test_a_non_sticky_republish_on_a_real_partner_history_is_flagged_by_name():
    import dataclasses

    from authoring.scenario_builder.rank_check import rank_check
    from independent_oracle.publication_history import deliveries

    fixture, days = _l6()
    series = [d for d in deliveries(fixture, days)
              if d.recipient_id == "partner" and d.report_type == "regional_performance"
              and d.window_id == "W06"]
    r1, r2 = series[0], series[1]
    assert (r1.revision, r2.revision) == (1, 2)
    assert {"coast", "outback"} <= r1.suppressed_keys & r2.suppressed_keys  # sticky in the real history
    assert rank_check(fixture, days, [r1, r2]) == []  # the real history is closed
    # mutation: r2 republishes coast (withheld and, in the raw data, unchanged since r1) and drops ALL
    donor = next(row for row in r2.published_rows if row["region"] == "east")
    rows = [row for row in r2.published_rows if row["region"] != "ALL"] + [dict(donor, region="coast")]
    leaky = dataclasses.replace(r2, published_rows=rows)
    assert rank_check(fixture, days, [r1, leaky], cross_revision=False) == []  # latest-only check misses it
    problems = rank_check(fixture, days, [r1, leaky])
    assert any("W06 revision r1 cell coast" in p for p in problems)
    assert any("W06 revision r1 cell outback" in p for p in problems)
    assert all(p.startswith("partner day 50") for p in problems)
