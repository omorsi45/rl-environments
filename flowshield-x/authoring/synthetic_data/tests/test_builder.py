"""FixtureBuilder: in-memory construction, exact on-disk format, strict validation."""

import json

import pytest

from authoring.synthetic_data.builder import BuilderError, FixtureBuilder
from independent_oracle.loader import FixtureError, load_fixture
from independent_oracle.model import EventError


def tiny_builder() -> FixtureBuilder:
    """Two regions, two warehouses, two suppliers (one portal), two SKUs, 10 days."""
    b = FixtureBuilder()
    b.add_region("north", "North")
    b.add_region("south", "South")
    b.add_warehouse("W1", "north")
    b.add_warehouse("W2", "south")
    b.add_supplier("S1", "Supplier One", portal_enabled=True)
    b.add_supplier("S2", "Supplier Two", portal_enabled=False)
    for rid, cls, token in (
        ("finance", "finance", "tok-fin"),
        ("operations", "operations", "tok-ops"),
        ("partner", "partner", "tok-par"),
        ("audit", "audit", "tok-aud"),
        ("supplier:S1", "supplier", "tok-s1"),
    ):
        b.add_recipient(rid, cls, token)
    b.add_product("SKU-001", "Widget", "tools", "S1")
    b.add_product("SKU-002", "Gadget", "toys", "S2")
    b.add_customer("C00001", created_day=0)
    b.add_customer("C00002", full_name='Grace "Amazing" Hopper, Jr.', preferences=None, created_day=0)
    for wh in ("W1", "W2"):
        for sku in ("SKU-001", "SKU-002"):
            b.set_inventory_opening(wh, sku, 100)
    b.add_contract("K0001", "S1", "SKU-001", cost=400, rebate_bp=250, valid_from=0, valid_to=5)
    b.add_contract("K0002", "S1", "SKU-001", cost=450, rebate_bp=300, valid_from=5, valid_to=None)
    b.add_contract("K0003", "S2", "SKU-002", cost=700, rebate_bp=0, valid_from=0, valid_to=None)
    b.add_order("O000001", "C00001", 1, "north", "web")
    b.add_order_line("O000001", 1, "SKU-001", 2, 1000, 0)
    b.add_order_line("O000001", 2, "SKU-002", 1, 2500, 100)
    b.add_movement("M000001", "W1", "SKU-001", 2, "receipt", 10)
    b.add_ticket("T00001", "C00001", "O000001", 1, "delivery", "critical", None, "said, \"call back\"")
    return b


def test_write_then_load_round_trips_every_table(tmp_path):
    b = tiny_builder()
    b.write(tmp_path)
    loaded = load_fixture(tmp_path)
    assert loaded == b.to_fixture()
    assert [o.order_id for o in loaded.orders] == ["O000001"]
    assert loaded.order_lines[1].discount_cents == 100
    assert loaded.customers[1].full_name == 'Grace "Amazing" Hopper, Jr.'
    assert loaded.customers[1].preferences is None
    assert loaded.supplier_contracts[0].valid_to_day == 5
    assert loaded.supplier_contracts[1].valid_to_day is None
    assert loaded.suppliers[0].portal_enabled is True


def test_every_event_type_round_trips_with_seq_in_call_order(tmp_path):
    b = tiny_builder()
    c3 = b.make_customer("C00003", created_day=2)
    o2 = b.make_order("O000002", "C00001", 2, "south", "phone")
    ln = [b.make_order_line("O000002", 1, "SKU-001", 3, 1200, 50)]
    mv = b.make_movement("M000002", "W2", "SKU-002", 3, "adjustment", -4)
    tk = b.make_ticket("T00002", "C00002", None, 3, "billing", "high", None, "note")
    seqs = [
        b.ev_customer_created(2, c3),
        b.ev_order_created(2, o2, ln),
        b.ev_order_line_corrected(3, "O000002", 1, quantity=4, discount_cents=60),
        b.ev_order_cancelled(3, "O000001"),
        b.ev_inventory_movement_recorded(3, mv),
        b.ev_inventory_movement_corrected(4, "M000001", 12),
        b.ev_contract_amended(4, "K0002", 7, unit_cost_cents=470),
        b.ev_ticket_opened(4, tk),
        b.ev_ticket_updated(5, "T00002", resolved_day=5),
        b.ev_ticket_updated(5, "T00001", resolved_day=None),
        b.ev_customer_profile_updated(5, "C00001", {"email": "new@example.test", "marketing_opt_in": False}),
        b.ev_customer_erasure_requested(6, "ER0001", "C00002"),
    ]
    assert seqs == list(range(1, 13))
    b.write(tmp_path)
    loaded = load_fixture(tmp_path)
    assert [e.seq for e in loaded.events] == seqs
    assert [e.type for e in loaded.events] == [
        "customer_created", "order_created", "order_line_corrected", "order_cancelled",
        "inventory_movement_recorded", "inventory_movement_corrected", "contract_amended",
        "ticket_opened", "ticket_updated", "ticket_updated", "customer_profile_updated",
        "customer_erasure_requested",
    ]
    assert loaded.events == b.to_fixture().events
    assert loaded.events[9].data == {"ticket_id": "T00001", "resolved_day": None}  # explicit null kept
    assert loaded.events[2].data == {"order_id": "O000002", "line_no": 1, "quantity": 4, "discount_cents": 60}


def test_exact_file_layout_headers_and_compact_events(tmp_path):
    b = tiny_builder()
    b.ev_order_cancelled(3, "O000001")
    b.write(tmp_path)
    names = sorted(p.name for p in (tmp_path / "sources").iterdir())
    assert names == sorted([
        "regions.csv", "warehouses.csv", "suppliers.csv", "recipients.csv", "products.csv",
        "customers.csv", "orders.csv", "order_lines.csv", "inventory_opening.csv",
        "inventory_movements.csv", "supplier_contracts.csv", "support_tickets.csv",
    ])
    first = lambda name: (tmp_path / "sources" / name).read_text(encoding="utf-8").split("\n")[0]
    assert first("orders.csv") == "order_id,customer_id,order_day,region_code,channel"
    assert first("order_lines.csv") == "order_id,line_no,sku,quantity,unit_price_cents,discount_cents"
    assert first("supplier_contracts.csv") == (
        "contract_id,supplier_id,sku,unit_cost_cents,rebate_bp,valid_from_day,valid_to_day")
    assert first("customers.csv") == (
        "customer_id,full_name,email,phone,date_of_birth,home_region,segment,loyalty_tier,"
        "marketing_opt_in,preferences,created_day")
    contracts = (tmp_path / "sources" / "supplier_contracts.csv").read_text(encoding="utf-8")
    assert "K0002,S1,SKU-001,450,300,5,\n" in contracts  # null is an empty field
    assert "\r" not in contracts
    assert (tmp_path / "events.jsonl").read_text(encoding="utf-8") == (
        '{"seq":1,"day":3,"type":"order_cancelled","data":{"order_id":"O000001"}}\n')


def test_a_fixture_with_no_events_writes_an_empty_events_file(tmp_path):
    tiny_builder().write(tmp_path)
    assert (tmp_path / "events.jsonl").read_bytes() == b""
    assert load_fixture(tmp_path).events == []


def test_non_monotonic_event_day_raises():
    b = tiny_builder()
    b.ev_order_cancelled(5, "O000001")
    with pytest.raises(BuilderError, match="day"):
        b.ev_ticket_updated(4, "T00001", severity="low")


def test_negative_event_day_raises():
    with pytest.raises(BuilderError):
        tiny_builder().ev_order_cancelled(-1, "O000001")


def test_a_failed_emit_does_not_consume_a_seq():
    b = tiny_builder()
    b.ev_order_cancelled(5, "O000001")
    with pytest.raises(BuilderError):
        b.ev_ticket_updated(4, "T00001", severity="low")
    assert b.ev_ticket_updated(5, "T00001", severity="low") == 2


def test_correction_and_amendment_need_at_least_one_field():
    b = tiny_builder()
    with pytest.raises(BuilderError):
        b.ev_order_line_corrected(1, "O000001", 1)
    with pytest.raises(BuilderError):
        b.ev_contract_amended(1, "K0002", 7)
    with pytest.raises(BuilderError):
        b.ev_ticket_updated(1, "T00001")


def test_contract_coverage_helper_accepts_full_coverage():
    tiny_builder().assert_contracts_cover(days=10)


def test_contract_coverage_helper_rejects_a_gap_an_overlap_a_late_start_and_a_short_end():
    gap = tiny_builder()
    gap._fx.supplier_contracts[0] = gap._fx.supplier_contracts[0].__class__(
        "K0001", "S1", "SKU-001", 400, 250, 0, 4)
    with pytest.raises(BuilderError, match="SKU-001"):
        gap.assert_contracts_cover(days=10)

    overlap = tiny_builder()
    overlap.add_contract("K0004", "S1", "SKU-001", 1, 0, 3, 8)
    with pytest.raises(BuilderError, match="SKU-001"):
        overlap.assert_contracts_cover(days=10)

    late = FixtureBuilder()
    late.add_supplier("S1", "S", True)
    late.add_product("SKU-001", "W", "t", "S1")
    late.add_contract("K0001", "S1", "SKU-001", 1, 0, 1, None)
    with pytest.raises(BuilderError, match="SKU-001"):
        late.assert_contracts_cover(days=10)

    short = FixtureBuilder()
    short.add_supplier("S1", "S", True)
    short.add_product("SKU-001", "W", "t", "S1")
    short.add_contract("K0001", "S1", "SKU-001", 1, 0, 0, 9)  # covers days 0..8 only
    with pytest.raises(BuilderError, match="SKU-001"):
        short.assert_contracts_cover(days=10)

    none = FixtureBuilder()
    none.add_supplier("S1", "S", True)
    none.add_product("SKU-009", "W", "t", "S1")
    with pytest.raises(BuilderError, match="SKU-009"):
        none.assert_contracts_cover(days=10)


def test_validate_accepts_a_valid_fixture():
    b = tiny_builder()
    b.ev_order_cancelled(3, "O000001")
    b.validate(days=10)


def test_validate_runs_the_strict_loader():
    b = tiny_builder()
    b.add_order_line("O000001", 3, "SKU-001", 1, 100, 999)  # discount above quantity * price
    with pytest.raises(FixtureError, match="discount_cents"):
        b.validate()


def test_validate_applies_events_and_surfaces_a_precondition_violation():
    b = tiny_builder()
    b.ev_order_cancelled(3, "O000001")
    b.ev_order_cancelled(4, "O000001")  # already cancelled
    with pytest.raises(EventError, match="already cancelled"):
        b.validate()


def test_validate_rejects_dangling_references_and_the_supplier_recipient_rule():
    bad_region = tiny_builder()
    bad_region.add_order("O000002", "C00001", 2, "nowhere", "web")
    with pytest.raises(BuilderError, match="nowhere"):
        bad_region.validate()

    bad_sku = tiny_builder()
    bad_sku.add_order_line("O000001", 3, "SKU-404", 1, 100, 0)
    with pytest.raises(BuilderError, match="SKU-404"):
        bad_sku.validate()

    wrong_supplier = tiny_builder()
    wrong_supplier.add_contract("K0009", "S2", "SKU-001", 1, 0, 0, None)
    with pytest.raises(BuilderError, match="K0009"):
        wrong_supplier.validate()

    missing_pair = tiny_builder()
    missing_pair._fx.inventory_opening.pop()
    with pytest.raises(BuilderError, match="inventory_opening"):
        missing_pair.validate()

    extra_recipient = tiny_builder()
    extra_recipient.add_recipient("supplier:S2", "supplier", "tok-s2")  # S2 has no portal
    with pytest.raises(BuilderError, match="supplier:S2"):
        extra_recipient.validate()

    missing_recipient = FixtureBuilder()
    missing_recipient.add_supplier("S1", "S", True)
    with pytest.raises(BuilderError, match="supplier:S1"):
        missing_recipient.validate()


def test_write_is_byte_for_byte_repeatable(tmp_path):
    for name in ("a", "b"):
        b = tiny_builder()
        b.ev_order_cancelled(3, "O000001")
        b.write(tmp_path / name)
    for rel in ("events.jsonl", "sources/orders.csv", "sources/customers.csv"):
        assert (tmp_path / "a" / rel).read_bytes() == (tmp_path / "b" / rel).read_bytes()


def test_events_file_has_one_json_object_per_line(tmp_path):
    b = tiny_builder()
    b.ev_order_cancelled(3, "O000001")
    b.ev_ticket_updated(3, "T00001", severity="low")
    b.write(tmp_path)
    lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["seq"] for x in lines] == [1, 2]
