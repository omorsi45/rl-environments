"""Layer 1: the effective state (business-metrics.md section 1, data-catalog.md section 4), compared with
the independent oracle's EffectiveState / generation_state on the L6 fixture and the base fixture.

Failure modes: an event applied out of seq order, a correction that replaces the wrong field, a return
dated to the order day, a contract amendment that ignores effective_day, a profile update that reaches an
erased customer, an erasure applied on the wrong generation day.
"""

import dataclasses

import pytest

from northstar_b import core as ncore
from northstar_b import loader

DAYS = (0, 6, 7, 20, 35, 36, 56, 57, 69)


def _norm_customer(c):
    return dataclasses.asdict(c)


def _my_state(directory, day, erased_on=None, erased_before=None):
    fixture = loader.load_fixture(directory)
    state = ncore.Core(fixture, erased_on or {})
    state.advance_to(day)
    if erased_before is not None:
        state.erase_applied_before(erased_before)
    return state


def _compare(mine, theirs):
    assert {k: dict(v) for k, v in mine.customers.items()} == \
        {k: _norm_customer(v) for k, v in theirs.customers.items()}
    assert set(mine.erased) == set(theirs.erased)
    assert {k: (o["customer_id"], o["order_day"], o["region_code"], o["channel"])
            for k, o in mine.orders.items()} == \
        {k: (o.customer_id, o.order_day, o.region_code, o.channel) for k, o in theirs.orders.items()}
    assert set(mine.cancelled) == set(theirs.cancelled)
    got_lines = {(oid, no): (ln["sku"], ln["quantity"], ln["unit_price_cents"], ln["discount_cents"])
                 for oid, by_no in mine.lines.items() for no, ln in by_no.items()}
    want_lines = {k: (ln.sku, ln.quantity, ln.unit_price_cents, ln.discount_cents)
                  for k, ln in theirs.lines.items()}
    assert got_lines == want_lines
    assert sorted((r["return_id"], r["order_id"], r["line_no"], r["warehouse_id"], r["quantity"], r["day"])
                  for r in mine.returns) == \
        sorted((r.return_id, r.order_id, r.line_no, r.warehouse_id, r.quantity, r.day)
               for r in theirs.returns)
    assert {k: (m["warehouse_id"], m["sku"], m["movement_day"], m["movement_type"], m["quantity"])
            for k, m in mine.movements.items()} == \
        {k: (m.warehouse_id, m.sku, m.movement_day, m.movement_type, m.quantity)
         for k, m in theirs.movements.items()}
    assert {k: (t["customer_id"], t["order_id"], t["opened_day"], t["category"], t["severity"],
                t["resolved_day"], t["confidential_note"]) for k, t in mine.tickets.items()} == \
        {k: (t.customer_id, t.order_id, t.opened_day, t.category, t.severity, t.resolved_day,
             t.confidential_note) for k, t in theirs.tickets.items()}
    for sku in sorted({k["sku"] for k in mine.contracts.values()}):
        for day in range(0, 75, 3):
            assert mine.terms_for_sku(sku, day) == theirs.terms_for_sku(sku, day), (sku, day)


@pytest.mark.parametrize("day", DAYS)
def test_effective_state_without_erasure_matches_the_oracle(l6_source, l6_oracle_fixture, day):
    from independent_oracle.lifecycle_checker import without_erasure_requests
    from independent_oracle.model import EffectiveState

    theirs = EffectiveState.at_day(without_erasure_requests(l6_oracle_fixture), day)
    _compare(_my_state(l6_source, day), theirs)


@pytest.mark.parametrize("day", (35, 56, 57, 60, 69))
def test_generation_state_applies_erasure_only_through_the_previous_retention_run(
        l6_source, l6_oracle_fixture, day):
    """Failure mode: erasing on the generation day itself (the follow-up tier must still show)."""
    from independent_oracle.lifecycle_checker import erasure_applications, generation_state

    days = list(range(70))
    applications = erasure_applications(l6_oracle_fixture, days)
    theirs = generation_state(l6_oracle_fixture, day, days, applications)
    erased_on = {a.customer_id: a.operation_day for a in applications if a.records_affected == 1}
    assert erased_on, "the L6 fixture must erase a customer"
    _compare(_my_state(l6_source, day, erased_on, erased_before=day), theirs)


def test_a_profile_update_after_erasure_is_ignored(l6_source, l6_oracle_fixture):
    """Failure mode: a later profile update re-populating an erased customer's personal fields."""
    from independent_oracle.lifecycle_checker import erasure_applications

    days = list(range(70))
    applications = erasure_applications(l6_oracle_fixture, days)
    erased_on = {a.customer_id: a.operation_day for a in applications if a.records_affected == 1}
    state = _my_state(l6_source, 69, erased_on, erased_before=70)
    for cid in erased_on:
        assert all(state.customers[cid][f] is None for f in ncore.PERSONAL)
        assert cid in state.erased


def test_the_base_fixture_also_matches(base_fixture_dir):
    from independent_oracle.loader import load_fixture
    from independent_oracle.lifecycle_checker import without_erasure_requests
    from independent_oracle.model import EffectiveState

    oracle = without_erasure_requests(load_fixture(base_fixture_dir))
    for day in (0, 21, 62):
        _compare(_my_state(base_fixture_dir, day), EffectiveState.at_day(oracle, day))
