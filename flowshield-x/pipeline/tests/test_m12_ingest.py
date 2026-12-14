"""M1.2: event-sourced effective state, differentially tested against the independent oracle."""

import pytest

from independent_oracle.lifecycle_checker import generation_state
from independent_oracle.model import EffectiveState
from northstar import fixtures, ingest, stores

DAYS = (0, 5, 13, 20, 27, 34, 35, 41, 55, 62)
EXTRA_DAYS = 70  # past the last fixture day, to cover "all events applied"


@pytest.fixture(scope="module")
def con(tmp_path_factory, base_fixture_dir):
    import shutil

    from northstar import config

    root = tmp_path_factory.mktemp("m12") / "state"
    shutil.copytree(base_fixture_dir, root / "fixture")
    lay = config.Layout(root)
    fixtures.reset(lay)
    connection = stores.open_analytics(lay)
    ingest.explode_events(connection)
    yield connection
    connection.close()


def table(con, name, order_by):
    return [tuple(r) for r in con.execute(f"SELECT * FROM {name} ORDER BY {order_by}").fetchall()]


def oracle_orders(state):
    return sorted((o.order_id, o.customer_id, o.order_day, o.region_code, o.channel)
                  for o in state.orders.values())


def oracle_lines(state):
    return sorted((l.order_id, l.line_no, l.sku, l.quantity, l.unit_price_cents, l.discount_cents)
                  for l in state.lines.values())


def oracle_movements(state):
    return sorted((m.movement_id, m.warehouse_id, m.sku, m.movement_day, m.movement_type, m.quantity)
                  for m in state.movements.values())


def oracle_tickets(state):
    return sorted((t.ticket_id, t.customer_id, t.order_id, t.opened_day, t.category, t.severity,
                   t.resolved_day, t.confidential_note) for t in state.tickets.values())


PERSONAL = ("full_name", "email", "phone", "date_of_birth", "home_region", "segment",
            "loyalty_tier", "marketing_opt_in", "preferences")


def oracle_customers(state):
    return sorted(
        (c.customer_id,) + tuple(getattr(c, f) for f in PERSONAL)
        + (c.created_day, 1 if c.customer_id in state.erased else 0)
        for c in state.customers.values()
    )


@pytest.mark.parametrize("day", DAYS + (EXTRA_DAYS,))
def test_effective_rows_match_oracle(con, oracle_fixture, day):
    state = EffectiveState.at_day(oracle_fixture, day)
    ingest.materialize(con, day)
    assert table(con, "eff_orders", "order_id") == oracle_orders(state)
    assert table(con, "eff_lines", "order_id, line_no") == oracle_lines(state)
    assert table(con, "eff_cancelled", "order_id") == sorted((o,) for o in state.cancelled)
    assert table(con, "eff_returns", "return_id") == sorted(
        (r.return_id, r.order_id, r.line_no, r.warehouse_id, r.quantity, r.day) for r in state.returns
    )
    assert table(con, "eff_movements", "movement_id") == oracle_movements(state)
    assert table(con, "eff_tickets", "ticket_id") == oracle_tickets(state)
    assert table(con, "eff_customers", "customer_id") == oracle_customers(state)
    assert table(con, "eff_erasure_requests", "request_id") == sorted(
        (e.request_id, e.customer_id, e.day) for e in state.erasure_requests
    )


@pytest.mark.parametrize("day", DAYS + (EXTRA_DAYS,))
def test_contract_terms_match_oracle_on_every_day(con, oracle_fixture, day):
    state = EffectiveState.at_day(oracle_fixture, day)
    ingest.materialize(con, day)
    terms = ingest.load_contract_terms(con)
    skus = sorted({c.sku for c in oracle_fixture.supplier_contracts})
    last = EXTRA_DAYS
    for sku in skus:
        for x in range(0, last + 1):
            try:
                expected = state.terms_for_sku(sku, x)
            except LookupError:
                expected = None
            assert terms.get((sku, x)) == expected, (sku, x)


def test_amendments_actually_change_terms(con, oracle_fixture):
    """Guards the differential test: the fixture must contain amendments that move a term."""
    state = EffectiveState.at_day(oracle_fixture, EXTRA_DAYS)
    changed = 0
    for cid, amendments in state.amendments.items():
        base = state.contracts[cid]
        for a in amendments:
            if (a.unit_cost_cents, a.rebate_bp) != (None, None):
                changed += 1
    assert changed > 0


@pytest.mark.parametrize("day", (5, 13, 34, 35, 62))
def test_generation_state_erases_only_through_previous_day(con, oracle_fixture, day):
    days = list(range(day + 1))
    expected = generation_state(oracle_fixture, day, days)
    ingest.materialize(con, day, erasure_through=day - 1)
    assert table(con, "eff_customers", "customer_id") == oracle_customers(expected)


def test_erasure_is_exercised_and_nulls_personal_fields(con, oracle_fixture):
    state = EffectiveState.at_day(oracle_fixture, EXTRA_DAYS)
    assert state.erased, "fixture must contain applied erasures"
    ingest.materialize(con, EXTRA_DAYS)
    cid = sorted(state.erased)[0]
    row = con.execute("SELECT * FROM eff_customers WHERE customer_id = ?", [cid]).fetchone()
    assert row[0] == cid and row[-1] == 1
    assert all(v is None for v in row[1:10])  # every personal column null
    assert row[10] is not None  # created_day is public


def test_erasure_day_boundary(con, oracle_fixture):
    state = EffectiveState.at_day(oracle_fixture, EXTRA_DAYS)
    first = min(state.erasure_requests, key=lambda r: (r.day, r.request_id))
    ingest.materialize(con, first.day, erasure_through=first.day - 1)
    assert con.execute("SELECT erased FROM eff_customers WHERE customer_id = ?",
                       [first.customer_id]).fetchone() == (0,)
    ingest.materialize(con, first.day, erasure_through=first.day)
    assert con.execute("SELECT erased FROM eff_customers WHERE customer_id = ?",
                       [first.customer_id]).fetchone() == (1,)


def test_materialize_is_repeatable(con):
    ingest.materialize(con, 35)
    first = table(con, "eff_lines", "order_id, line_no")
    ingest.materialize(con, 62)
    ingest.materialize(con, 35)
    assert table(con, "eff_lines", "order_id, line_no") == first


def test_explode_events_is_idempotent(con):
    before = con.execute("SELECT count(*) FROM ev_order_created").fetchone()
    ingest.explode_events(con)
    assert con.execute("SELECT count(*) FROM ev_order_created").fetchone() == before
