"""Effective-state semantics (data-catalog.md section 4, business-metrics.md section 2)."""

import pytest

from independent_oracle.model import EffectiveState, EventError
from independent_oracle.tests.builders import (
    base_fixture,
    contract,
    customer,
    customer_dict,
    event,
    line,
    line_dict,
    movement,
    movement_dict,
    order,
    order_dict,
    ticket,
    ticket_dict,
)


def state_at(fixture, day):
    return EffectiveState.at_day(fixture, day)


# ---------------------------------------------------------------- orders


def test_order_created_appears_only_from_its_event_day():
    o = order("O000010", order_day=5)
    fx = base_fixture(
        customers=[customer()],
        events=[event(1, 5, "order_created", order=order_dict(o), lines=[line_dict(line("O000010"))])],
    )
    assert "O000010" not in state_at(fx, 4).orders
    assert "O000010" in state_at(fx, 5).orders
    assert state_at(fx, 5).lines[("O000010", 1)].quantity == 2


def test_late_order_keeps_its_own_order_day():
    o = order("O000010", order_day=3)
    fx = base_fixture(
        customers=[customer()],
        events=[event(1, 8, "order_created", order=order_dict(o), lines=[line_dict(line("O000010"))])],
    )
    st = state_at(fx, 8)
    assert st.orders["O000010"].order_day == 3  # attributed by order_day, not the event day
    assert "O000010" not in state_at(fx, 7).orders


def test_line_corrections_last_write_wins_per_field_in_seq_order():
    fx = base_fixture(
        customers=[customer()],
        orders=[order()],
        order_lines=[line(quantity=2, discount_cents=100)],
        events=[
            event(1, 10, "order_line_corrected", order_id="O000001", line_no=1, quantity=3, discount_cents=10),
            event(2, 11, "order_line_corrected", order_id="O000001", line_no=1, quantity=5),
            event(3, 12, "order_line_corrected", order_id="O000001", line_no=1, discount_cents=0),
        ],
    )
    assert state_at(fx, 9).lines[("O000001", 1)].quantity == 2
    mid = state_at(fx, 10).lines[("O000001", 1)]
    assert (mid.quantity, mid.discount_cents) == (3, 10)
    mid = state_at(fx, 11).lines[("O000001", 1)]
    assert (mid.quantity, mid.discount_cents) == (5, 10)  # discount untouched by seq 2
    last = state_at(fx, 12).lines[("O000001", 1)]
    assert (last.quantity, last.discount_cents) == (5, 0)


def test_events_apply_in_seq_order_even_if_listed_out_of_order():
    fx = base_fixture(
        customers=[customer()],
        orders=[order()],
        order_lines=[line(quantity=2)],
        events=[
            event(2, 10, "order_line_corrected", order_id="O000001", line_no=1, quantity=7),
            event(1, 10, "order_line_corrected", order_id="O000001", line_no=1, quantity=3),
        ],
    )
    assert state_at(fx, 10).lines[("O000001", 1)].quantity == 7


def test_cancellation_marks_order_and_keeps_its_order_day():
    fx = base_fixture(
        customers=[customer()],
        orders=[order(order_day=2)],
        order_lines=[line()],
        events=[event(1, 20, "order_cancelled", order_id="O000001")],
    )
    assert state_at(fx, 19).cancelled == set()
    st = state_at(fx, 20)
    assert st.cancelled == {"O000001"}
    assert st.orders["O000001"].order_day == 2


def test_cancelling_twice_is_a_precondition_violation():
    fx = base_fixture(
        customers=[customer()],
        orders=[order()],
        order_lines=[line()],
        events=[
            event(1, 10, "order_cancelled", order_id="O000001"),
            event(2, 11, "order_cancelled", order_id="O000001"),
        ],
    )
    with pytest.raises(EventError):
        state_at(fx, 11)


def test_event_for_unknown_order_is_rejected():
    fx = base_fixture(events=[event(1, 1, "order_cancelled", order_id="O999999")])
    with pytest.raises(EventError):
        state_at(fx, 1)


def test_return_is_recorded_on_the_event_day_not_the_order_day():
    fx = base_fixture(
        customers=[customer()],
        orders=[order(order_day=2)],
        order_lines=[line()],
        events=[event(1, 30, "return_processed", return_id="R1", order_id="O000001", line_no=1,
                      warehouse_id="W1", quantity=1)],
    )
    assert state_at(fx, 29).returns == []
    (ret,) = state_at(fx, 30).returns
    assert (ret.return_id, ret.day, ret.quantity, ret.warehouse_id) == ("R1", 30, 1, "W1")


def test_return_on_cancelled_order_is_rejected():
    fx = base_fixture(
        customers=[customer()],
        orders=[order()],
        order_lines=[line()],
        events=[
            event(1, 10, "order_cancelled", order_id="O000001"),
            event(2, 11, "return_processed", return_id="R1", order_id="O000001", line_no=1,
                  warehouse_id="W1", quantity=1),
        ],
    )
    # a clear rejection (data-catalog.md section 4 precondition), not a silent ignore
    with pytest.raises(EventError, match="return R1 on already-cancelled order O000001"):
        state_at(fx, 11)
    assert state_at(fx, 10).returns == []


# ---------------------------------------------------------------- inventory


def test_movement_recorded_then_corrected():
    m = movement("M000002", movement_day=4, quantity=10)
    fx = base_fixture(
        inventory_movements=[movement("M000001", movement_day=1, quantity=5)],
        events=[
            event(1, 5, "inventory_movement_recorded", movement=movement_dict(m)),
            event(2, 9, "inventory_movement_corrected", movement_id="M000002", quantity=12),
        ],
    )
    assert "M000002" not in state_at(fx, 4).movements
    assert state_at(fx, 5).movements["M000002"].quantity == 10
    assert state_at(fx, 9).movements["M000002"].quantity == 12
    assert state_at(fx, 9).movements["M000002"].movement_day == 4
    assert state_at(fx, 9).movements["M000001"].quantity == 5  # untouched


def test_correction_of_source_movement():
    fx = base_fixture(
        inventory_movements=[movement("M000001", quantity=5)],
        events=[event(1, 3, "inventory_movement_corrected", movement_id="M000001", quantity=6)],
    )
    assert state_at(fx, 2).movements["M000001"].quantity == 5
    assert state_at(fx, 3).movements["M000001"].quantity == 6


# ---------------------------------------------------------------- contracts


def _contract_fixture():
    return base_fixture(
        supplier_contracts=[
            contract("K0001", unit_cost_cents=400, rebate_bp=250, valid_from_day=0, valid_to_day=10),
            contract("K0002", unit_cost_cents=450, rebate_bp=0, valid_from_day=10, valid_to_day=None),
        ],
    )


def test_governing_contract_has_exclusive_valid_to():
    st = state_at(_contract_fixture(), 0)
    assert st.governing_contract("SKU-001", 9).contract_id == "K0001"
    assert st.governing_contract("SKU-001", 10).contract_id == "K0002"
    assert st.governing_contract("SKU-001", 500).contract_id == "K0002"


def test_contract_amendment_takes_highest_seq_among_effective_and_per_field():
    fx = _contract_fixture()
    fx.events = [
        event(1, 5, "contract_amended", contract_id="K0001", effective_day=8, unit_cost_cents=500),
        event(2, 6, "contract_amended", contract_id="K0001", effective_day=5, unit_cost_cents=450),
        event(3, 7, "contract_amended", contract_id="K0001", effective_day=6, rebate_bp=100),
    ]
    st = state_at(fx, 7)
    # before any amendment is effective: base terms
    assert st.contract_terms("K0001", 4) == (400, 250)
    # day 5: only seq 2 is effective (effective_day 5)
    assert st.contract_terms("K0001", 5) == (450, 250)
    # day 6: rebate from seq 3 now effective; cost still seq 2
    assert st.contract_terms("K0001", 6) == (450, 100)
    # day 8: seq 1 is effective too, but seq 2 has the higher seq, so cost stays 450
    assert st.contract_terms("K0001", 8) == (450, 100)
    # untouched contract
    assert st.contract_terms("K0002", 12) == (450, 0)


def test_amendment_is_invisible_before_its_event_day_even_if_effective_earlier():
    fx = _contract_fixture()
    fx.events = [event(1, 20, "contract_amended", contract_id="K0001", effective_day=3,
                       unit_cost_cents=999)]
    assert state_at(fx, 19).contract_terms("K0001", 5) == (400, 250)
    assert state_at(fx, 20).contract_terms("K0001", 5) == (999, 250)  # retroactive from event day on


def test_terms_for_sku_uses_governing_contract_of_the_day():
    st = state_at(_contract_fixture(), 0)
    assert st.terms_for_sku("SKU-001", 9) == (400, 250)
    assert st.terms_for_sku("SKU-001", 10) == (450, 0)


def test_missing_governing_contract_is_an_error():
    st = state_at(base_fixture(supplier_contracts=[contract(valid_from_day=5)]), 0)
    with pytest.raises(LookupError):
        st.governing_contract("SKU-001", 2)


# ---------------------------------------------------------------- tickets


def test_ticket_opened_and_updated_including_reopen():
    t = ticket("T00002", opened_day=3, severity="high", resolved_day=None)
    fx = base_fixture(
        customers=[customer()],
        events=[
            event(1, 3, "ticket_opened", ticket=ticket_dict(t)),
            event(2, 6, "ticket_updated", ticket_id="T00002", severity="critical", resolved_day=6),
            event(3, 9, "ticket_updated", ticket_id="T00002", resolved_day=None),
        ],
    )
    assert "T00002" not in state_at(fx, 2).tickets
    assert state_at(fx, 3).tickets["T00002"].severity == "high"
    mid = state_at(fx, 6).tickets["T00002"]
    assert (mid.severity, mid.resolved_day) == ("critical", 6)
    reopened = state_at(fx, 9).tickets["T00002"]
    assert (reopened.severity, reopened.resolved_day) == ("critical", None)  # explicit null reopens


# ---------------------------------------------------------------- customers


def test_customer_created_and_profile_updated():
    c2 = customer("C00002", loyalty_tier="bronze")
    fx = base_fixture(
        customers=[customer()],
        events=[
            event(1, 4, "customer_created", customer=customer_dict(c2)),
            event(2, 6, "customer_profile_updated", customer_id="C00002",
                  fields={"loyalty_tier": "gold", "preferences": None}),
        ],
    )
    assert "C00002" not in state_at(fx, 3).customers
    assert state_at(fx, 4).customers["C00002"].loyalty_tier == "bronze"
    updated = state_at(fx, 6).customers["C00002"]
    assert updated.loyalty_tier == "gold"
    assert updated.preferences is None
    assert updated.email == "ada@example.test"


def test_erasure_nulls_personal_fields_and_ignores_later_updates():
    fx = base_fixture(
        customers=[customer()],
        events=[
            event(1, 5, "customer_profile_updated", customer_id="C00001", fields={"loyalty_tier": "silver"}),
            event(2, 8, "customer_erasure_requested", request_id="ER0001", customer_id="C00001"),
            event(3, 9, "customer_profile_updated", customer_id="C00001", fields={"loyalty_tier": "gold"}),
        ],
    )
    before = state_at(fx, 7)
    assert before.erased == set()
    assert before.customers["C00001"].loyalty_tier == "silver"
    for day in (8, 9, 30):
        st = state_at(fx, day)
        c = st.customers["C00001"]
        assert st.erased == {"C00001"}
        assert c.customer_id == "C00001"
        assert c.created_day == 0  # public field kept
        for personal in ("full_name", "email", "phone", "date_of_birth", "home_region", "segment",
                         "loyalty_tier", "marketing_opt_in", "preferences"):
            assert getattr(c, personal) is None, personal
    assert [r.request_id for r in state_at(fx, 8).erasure_requests] == ["ER0001"]


def test_erasure_of_unknown_customer_is_recorded_but_erases_nobody():
    fx = base_fixture(
        customers=[customer()],
        events=[event(1, 2, "customer_erasure_requested", request_id="ER0002", customer_id="C99999")],
    )
    st = state_at(fx, 2)
    assert st.erased == set()
    assert [r.customer_id for r in st.erasure_requests] == ["C99999"]


# ---------------------------------------------------------------- isolation


def test_at_day_does_not_mutate_the_fixture_and_is_repeatable():
    fx = base_fixture(
        customers=[customer()],
        orders=[order()],
        order_lines=[line(quantity=2)],
        events=[event(1, 3, "order_line_corrected", order_id="O000001", line_no=1, quantity=9)],
    )
    assert state_at(fx, 3).lines[("O000001", 1)].quantity == 9
    assert state_at(fx, 2).lines[("O000001", 1)].quantity == 2
    assert fx.order_lines[0].quantity == 2


def test_unknown_event_type_is_rejected():
    fx = base_fixture(events=[event(1, 1, "order_teleported")])
    with pytest.raises(EventError):
        state_at(fx, 1)
