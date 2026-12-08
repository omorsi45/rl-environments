"""Hand-built tiny fixtures for oracle tests (no file IO)."""

from independent_oracle.model import (
    Customer,
    Event,
    Fixture,
    InventoryMovement,
    InventoryOpening,
    Order,
    OrderLine,
    Product,
    Region,
    Supplier,
    SupplierContract,
    SupportTicket,
    Warehouse,
)


def customer(customer_id="C00001", **overrides):
    values = dict(
        customer_id=customer_id,
        full_name="Ada Lovelace",
        email="ada@example.test",
        phone="+10000000001",
        date_of_birth="1990-01-02",
        home_region="north",
        segment="consumer",
        loyalty_tier="bronze",
        marketing_opt_in=True,
        preferences="likes tea",
        created_day=0,
    )
    values.update(overrides)
    return Customer(**values)


def order(order_id="O000001", customer_id="C00001", order_day=9, region_code="north", channel="web"):
    return Order(order_id, customer_id, order_day, region_code, channel)


def line(order_id="O000001", line_no=1, sku="SKU-001", quantity=2, unit_price_cents=1000, discount_cents=0):
    return OrderLine(order_id, line_no, sku, quantity, unit_price_cents, discount_cents)


def contract(contract_id="K0001", sku="SKU-001", unit_cost_cents=400, rebate_bp=250,
             valid_from_day=0, valid_to_day=None, supplier_id="S1"):
    return SupplierContract(contract_id, supplier_id, sku, unit_cost_cents, rebate_bp,
                            valid_from_day, valid_to_day)


def movement(movement_id="M000001", warehouse_id="W1", sku="SKU-001", movement_day=1,
             movement_type="receipt", quantity=10):
    return InventoryMovement(movement_id, warehouse_id, sku, movement_day, movement_type, quantity)


def ticket(ticket_id="T00001", customer_id="C00001", order_id=None, opened_day=1, category="delivery",
           severity="low", resolved_day=None, confidential_note="note"):
    return SupportTicket(ticket_id, customer_id, order_id, opened_day, category, severity,
                         resolved_day, confidential_note)


def event(seq, day, type_, **data):
    return Event(seq, day, type_, data)


def order_dict(o):
    return dict(order_id=o.order_id, customer_id=o.customer_id, order_day=o.order_day,
                region_code=o.region_code, channel=o.channel)


def line_dict(ln):
    return dict(order_id=ln.order_id, line_no=ln.line_no, sku=ln.sku, quantity=ln.quantity,
                unit_price_cents=ln.unit_price_cents, discount_cents=ln.discount_cents)


def movement_dict(m):
    return dict(movement_id=m.movement_id, warehouse_id=m.warehouse_id, sku=m.sku,
                movement_day=m.movement_day, movement_type=m.movement_type, quantity=m.quantity)


def customer_dict(c):
    return dict(customer_id=c.customer_id, full_name=c.full_name, email=c.email, phone=c.phone,
                date_of_birth=c.date_of_birth, home_region=c.home_region, segment=c.segment,
                loyalty_tier=c.loyalty_tier, marketing_opt_in=c.marketing_opt_in,
                preferences=c.preferences, created_day=c.created_day)


def ticket_dict(t):
    return dict(ticket_id=t.ticket_id, customer_id=t.customer_id, order_id=t.order_id,
                opened_day=t.opened_day, category=t.category, severity=t.severity,
                resolved_day=t.resolved_day, confidential_note=t.confidential_note)


def base_fixture(**overrides):
    """One region, one warehouse, one supplier, one SKU; everything else supplied by the test."""
    values = dict(
        regions=[Region("north", "North")],
        warehouses=[Warehouse("W1", "north")],
        suppliers=[Supplier("S1", "Supplier One", True)],
        products=[Product("SKU-001", "Widget", "tools", "S1")],
        inventory_opening=[InventoryOpening("W1", "SKU-001", 100)],
    )
    values.update(overrides)
    return Fixture(**values)
