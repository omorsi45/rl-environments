"""Programmatic fixture builder (data-catalog.md sections 1-5).

Builds a fixture in memory with explicit methods, assigns ``seq`` to events in call order, and
writes ``sources/*.csv`` plus ``events.jsonl`` in the exact format ``independent_oracle.loader``
reads. ``validate`` runs the result through that strict loader and a few cross-file checks the
loader does not make (references, contract coverage, the supplier-recipient rule).

Authoring code only: it may import ``independent_oracle`` for validation and must never import
the platform, the reference solutions or the verifier. Integer math only.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import tempfile
from pathlib import Path
from typing import Iterable, Optional

from independent_oracle.loader import load_fixture
from independent_oracle.model import (
    Customer,
    EffectiveState,
    Fixture,
    InventoryMovement,
    InventoryOpening,
    Order,
    OrderLine,
    Product,
    Recipient,
    Region,
    Supplier,
    SupplierContract,
    SupportTicket,
    Warehouse,
    Event,
)

__all__ = ["BuilderError", "FixtureBuilder", "UNSET"]


class BuilderError(ValueError):
    """The fixture under construction breaks a rule of the data catalog."""


class _Unset:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "UNSET"


UNSET = _Unset()  # "field not given" (None is a real value for resolved_day)

# (Fixture attribute, file stem). Order is the order of data-catalog.md section 1.
_SOURCES = (
    ("regions", "regions"),
    ("warehouses", "warehouses"),
    ("suppliers", "suppliers"),
    ("recipients", "recipients"),
    ("products", "products"),
    ("customers", "customers"),
    ("orders", "orders"),
    ("order_lines", "order_lines"),
    ("inventory_opening", "inventory_opening"),
    ("inventory_movements", "inventory_movements"),
    ("supplier_contracts", "supplier_contracts"),
    ("support_tickets", "support_tickets"),
)


def _cell(value) -> str:
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


class FixtureBuilder:
    def __init__(self) -> None:
        self._fx = Fixture()
        self._seq = 0
        self._last_event_day = 0

    # ------------------------------------------------------------ record makers
    # ``make_*`` construct a record without adding it (event payloads); ``add_*`` also add it as a
    # source row.

    @staticmethod
    def make_customer(
        customer_id: str,
        *,
        full_name: Optional[str] = None,
        email: Optional[str] = None,
        phone: str = "+15550000000",
        date_of_birth: str = "1990-01-01",
        home_region: str = "north",
        segment: str = "consumer",
        loyalty_tier: str = "bronze",
        marketing_opt_in: bool = False,
        preferences: Optional[str] = None,
        created_day: int = 0,
    ) -> Customer:
        return Customer(
            customer_id,
            f"Customer {customer_id}" if full_name is None else full_name,
            f"{customer_id.lower()}@example.test" if email is None else email,
            phone, date_of_birth, home_region, segment, loyalty_tier, marketing_opt_in,
            preferences, created_day,
        )

    @staticmethod
    def make_order(order_id: str, customer_id: str, day: int, region_code: str,
                   channel: str = "web") -> Order:
        return Order(order_id, customer_id, day, region_code, channel)

    @staticmethod
    def make_order_line(order_id: str, line_no: int, sku: str, quantity: int,
                        unit_price_cents: int, discount_cents: int = 0) -> OrderLine:
        return OrderLine(order_id, line_no, sku, quantity, unit_price_cents, discount_cents)

    @staticmethod
    def make_movement(movement_id: str, warehouse_id: str, sku: str, day: int,
                      movement_type: str, quantity: int) -> InventoryMovement:
        return InventoryMovement(movement_id, warehouse_id, sku, day, movement_type, quantity)

    @staticmethod
    def make_ticket(ticket_id: str, customer_id: str, order_id: Optional[str], opened_day: int,
                    category: str, severity: str, resolved_day: Optional[int],
                    confidential_note: str) -> SupportTicket:
        return SupportTicket(ticket_id, customer_id, order_id, opened_day, category, severity,
                             resolved_day, confidential_note)

    # ------------------------------------------------------------- source rows

    def add_region(self, region_code: str, region_name: Optional[str] = None) -> Region:
        rec = Region(region_code, region_code.title() if region_name is None else region_name)
        self._fx.regions.append(rec)
        return rec

    def add_warehouse(self, warehouse_id: str, region_code: str) -> Warehouse:
        rec = Warehouse(warehouse_id, region_code)
        self._fx.warehouses.append(rec)
        return rec

    def add_supplier(self, supplier_id: str, supplier_name: str, portal_enabled: bool) -> Supplier:
        rec = Supplier(supplier_id, supplier_name, portal_enabled)
        self._fx.suppliers.append(rec)
        return rec

    def add_recipient(self, recipient_id: str, recipient_class: str, api_token: str) -> Recipient:
        rec = Recipient(recipient_id, recipient_class, api_token)
        self._fx.recipients.append(rec)
        return rec

    def add_product(self, sku: str, product_name: str, category: str, supplier_id: str) -> Product:
        rec = Product(sku, product_name, category, supplier_id)
        self._fx.products.append(rec)
        return rec

    def add_customer(self, customer_id: str, **fields) -> Customer:
        rec = self.make_customer(customer_id, **fields)
        self._fx.customers.append(rec)
        return rec

    def add_order(self, order_id: str, customer_id: str, day: int, region_code: str,
                  channel: str = "web") -> Order:
        rec = self.make_order(order_id, customer_id, day, region_code, channel)
        self._fx.orders.append(rec)
        return rec

    def add_order_line(self, order_id: str, line_no: int, sku: str, quantity: int,
                       unit_price_cents: int, discount_cents: int = 0) -> OrderLine:
        rec = self.make_order_line(order_id, line_no, sku, quantity, unit_price_cents, discount_cents)
        self._fx.order_lines.append(rec)
        return rec

    def set_inventory_opening(self, warehouse_id: str, sku: str, units: int) -> InventoryOpening:
        rec = InventoryOpening(warehouse_id, sku, units)
        self._fx.inventory_opening.append(rec)
        return rec

    def add_movement(self, movement_id: str, warehouse_id: str, sku: str, day: int,
                     movement_type: str, quantity: int) -> InventoryMovement:
        rec = self.make_movement(movement_id, warehouse_id, sku, day, movement_type, quantity)
        self._fx.inventory_movements.append(rec)
        return rec

    def add_contract(self, contract_id: str, supplier_id: str, sku: str, cost: int, rebate_bp: int,
                     valid_from: int, valid_to: Optional[int]) -> SupplierContract:
        rec = SupplierContract(contract_id, supplier_id, sku, cost, rebate_bp, valid_from, valid_to)
        self._fx.supplier_contracts.append(rec)
        return rec

    def add_ticket(self, ticket_id: str, customer_id: str, order_id: Optional[str], opened_day: int,
                   category: str, severity: str, resolved_day: Optional[int],
                   confidential_note: str) -> SupportTicket:
        rec = self.make_ticket(ticket_id, customer_id, order_id, opened_day, category, severity,
                               resolved_day, confidential_note)
        self._fx.support_tickets.append(rec)
        return rec

    # ------------------------------------------------------------------ events

    def _emit(self, day: int, type_: str, data: dict) -> int:
        if isinstance(day, bool) or not isinstance(day, int) or day < 0:
            raise BuilderError(f"{type_}: event day must be a non-negative integer, got {day!r}")
        if day < self._last_event_day:
            raise BuilderError(
                f"{type_}: event day {day} is before the previous event day {self._last_event_day} "
                "(day must be non-decreasing in seq order, data-catalog.md section 4)")
        self._seq += 1
        self._last_event_day = day
        self._fx.events.append(Event(self._seq, day, type_, data))
        return self._seq

    def ev_order_created(self, day: int, order: Order, lines: Iterable[OrderLine]) -> int:
        return self._emit(day, "order_created", {
            "order": dataclasses.asdict(order),
            "lines": [dataclasses.asdict(ln) for ln in lines],
        })

    def ev_order_line_corrected(self, day: int, order_id: str, line_no: int, *,
                                quantity: Optional[int] = None,
                                discount_cents: Optional[int] = None) -> int:
        if quantity is None and discount_cents is None:
            raise BuilderError("order_line_corrected needs quantity and/or discount_cents")
        data: dict = {"order_id": order_id, "line_no": line_no}
        if quantity is not None:
            data["quantity"] = quantity
        if discount_cents is not None:
            data["discount_cents"] = discount_cents
        return self._emit(day, "order_line_corrected", data)

    def ev_order_cancelled(self, day: int, order_id: str) -> int:
        return self._emit(day, "order_cancelled", {"order_id": order_id})

    def ev_return_processed(self, day: int, return_id: str, order_id: str, line_no: int,
                            warehouse_id: str, quantity: int) -> int:
        return self._emit(day, "return_processed", {
            "return_id": return_id, "order_id": order_id, "line_no": line_no,
            "warehouse_id": warehouse_id, "quantity": quantity,
        })

    def ev_inventory_movement_recorded(self, day: int, movement: InventoryMovement) -> int:
        return self._emit(day, "inventory_movement_recorded",
                          {"movement": dataclasses.asdict(movement)})

    def ev_inventory_movement_corrected(self, day: int, movement_id: str, quantity: int) -> int:
        return self._emit(day, "inventory_movement_corrected",
                          {"movement_id": movement_id, "quantity": quantity})

    def ev_contract_amended(self, day: int, contract_id: str, effective_day: int, *,
                            unit_cost_cents: Optional[int] = None,
                            rebate_bp: Optional[int] = None) -> int:
        if unit_cost_cents is None and rebate_bp is None:
            raise BuilderError("contract_amended needs unit_cost_cents and/or rebate_bp")
        data: dict = {"contract_id": contract_id, "effective_day": effective_day}
        if unit_cost_cents is not None:
            data["unit_cost_cents"] = unit_cost_cents
        if rebate_bp is not None:
            data["rebate_bp"] = rebate_bp
        return self._emit(day, "contract_amended", data)

    def ev_ticket_opened(self, day: int, ticket: SupportTicket) -> int:
        return self._emit(day, "ticket_opened", {"ticket": dataclasses.asdict(ticket)})

    def ev_ticket_updated(self, day: int, ticket_id: str, *, category=UNSET, severity=UNSET,
                          resolved_day=UNSET) -> int:
        """``resolved_day=None`` is an explicit null (reopen); leave a field UNSET to omit it."""
        data: dict = {"ticket_id": ticket_id}
        for key, value in (("category", category), ("severity", severity),
                           ("resolved_day", resolved_day)):
            if value is not UNSET:
                data[key] = value
        if len(data) == 1:
            raise BuilderError("ticket_updated needs category, severity and/or resolved_day")
        return self._emit(day, "ticket_updated", data)

    def ev_customer_created(self, day: int, customer: Customer) -> int:
        return self._emit(day, "customer_created", {"customer": dataclasses.asdict(customer)})

    def ev_customer_profile_updated(self, day: int, customer_id: str, fields: dict) -> int:
        return self._emit(day, "customer_profile_updated",
                          {"customer_id": customer_id, "fields": dict(fields)})

    def ev_customer_erasure_requested(self, day: int, request_id: str, customer_id: str) -> int:
        return self._emit(day, "customer_erasure_requested",
                          {"request_id": request_id, "customer_id": customer_id})

    # ------------------------------------------------------------------ output

    def to_fixture(self) -> Fixture:
        """The in-memory fixture (the same records ``load_fixture`` returns after ``write``)."""
        return self._fx

    def write(self, directory) -> None:
        root = Path(directory)
        root.joinpath("sources").mkdir(parents=True, exist_ok=True)
        for attr, stem in _SOURCES:
            records = getattr(self._fx, attr)
            names = _HEADERS[attr]
            with root.joinpath("sources", f"{stem}.csv").open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh, lineterminator="\n")
                writer.writerow(names)
                for rec in records:
                    writer.writerow([_cell(getattr(rec, n)) for n in names])
        with root.joinpath("events.jsonl").open("w", encoding="utf-8", newline="") as fh:
            for ev in self._fx.events:
                obj = {"seq": ev.seq, "day": ev.day, "type": ev.type, "data": ev.data}
                fh.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n")

    # -------------------------------------------------------------- validation

    def assert_contracts_cover(self, days: int) -> None:
        """Every SKU's contract intervals are gap-free, non-overlapping and cover days 0..days-1."""
        by_sku: dict[str, list] = {}
        for k in self._fx.supplier_contracts:
            by_sku.setdefault(k.sku, []).append(k)
        for product in self._fx.products:
            ordered = sorted(by_sku.get(product.sku, []), key=lambda k: k.valid_from_day)
            if not ordered:
                raise BuilderError(f"{product.sku}: no supplier contract")
            expected_from = 0
            for k in ordered:
                if k.valid_from_day != expected_from:
                    raise BuilderError(
                        f"{product.sku}: contract {k.contract_id} starts on day {k.valid_from_day}, "
                        f"expected {expected_from} (gap or overlap)")
                if k.valid_to_day is None:
                    expected_from = None
                    break
                expected_from = k.valid_to_day
            if expected_from is not None and expected_from < days:
                raise BuilderError(
                    f"{product.sku}: contracts end on day {expected_from}, before day {days - 1}")

    def validate(self, days: Optional[int] = None) -> None:
        """Raise unless the fixture loads strictly and is internally consistent.

        Raises ``FixtureError`` (strict loader), ``EventError`` (an event whose precondition does
        not hold when applied) or ``BuilderError`` (cross-file rule). ``days``, when given, also
        checks that contracts cover days 0..days-1.
        """
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp)
            loaded = load_fixture(tmp)
        self._check_references(loaded)
        if days is not None:
            self.assert_contracts_cover(days)
        last = max((e.day for e in loaded.events), default=0)
        state = EffectiveState.at_day(loaded, last)
        self._check_final_state(state)

    def _check_references(self, fx: Fixture) -> None:
        regions = {r.region_code for r in fx.regions}
        suppliers = {s.supplier_id: s for s in fx.suppliers}
        warehouses = {w.warehouse_id for w in fx.warehouses}
        skus = {p.sku: p for p in fx.products}
        customers = {c.customer_id for c in fx.customers}
        orders = {o.order_id for o in fx.orders}

        def need(ok: bool, message: str) -> None:
            if not ok:
                raise BuilderError(message)

        for w in fx.warehouses:
            need(w.region_code in regions, f"warehouse {w.warehouse_id}: unknown region {w.region_code!r}")
        for p in fx.products:
            need(p.supplier_id in suppliers, f"product {p.sku}: unknown supplier {p.supplier_id!r}")
        for o in fx.orders:
            need(o.region_code in regions, f"order {o.order_id}: unknown region {o.region_code!r}")
            need(o.customer_id in customers, f"order {o.order_id}: unknown customer {o.customer_id}")
        for ln in fx.order_lines:
            need(ln.order_id in orders, f"order line {ln.order_id}/{ln.line_no}: unknown order")
            need(ln.sku in skus, f"order line {ln.order_id}/{ln.line_no}: unknown sku {ln.sku!r}")
        pairs = {(o.warehouse_id, o.sku) for o in fx.inventory_opening}
        want = {(w, s) for w in warehouses for s in skus}
        need(pairs == want, "inventory_opening must hold every (warehouse, sku) pair exactly once: "
             f"missing {sorted(want - pairs)[:3]}, unexpected {sorted(pairs - want)[:3]}")
        for m in fx.inventory_movements:
            need((m.warehouse_id, m.sku) in want,
                 f"movement {m.movement_id}: ({m.warehouse_id}, {m.sku}) is not in inventory_opening")
        for k in fx.supplier_contracts:
            need(k.sku in skus, f"contract {k.contract_id}: unknown sku {k.sku!r}")
            need(skus[k.sku].supplier_id == k.supplier_id,
                 f"contract {k.contract_id}: supplier {k.supplier_id} is not the supplier of {k.sku}")
        for t in fx.support_tickets:
            need(t.customer_id in customers, f"ticket {t.ticket_id}: unknown customer {t.customer_id}")
            need(t.order_id is None or t.order_id in orders,
                 f"ticket {t.ticket_id}: unknown order {t.order_id}")
        have = sorted(r.recipient_id for r in fx.recipients if r.recipient_class == "supplier")
        want_r = sorted(f"supplier:{s.supplier_id}" for s in fx.suppliers if s.portal_enabled)
        need(have == want_r, f"supplier recipients {have} must be exactly {want_r} "
             "(one supplier:<id> row per portal-enabled supplier, none for others)")

    def _check_final_state(self, state: EffectiveState) -> None:
        regions = {r.region_code for r in state.regions}
        skus = {p.sku for p in state.products}
        pairs = {(o.warehouse_id, o.sku) for o in state.inventory_opening}
        for order in state.orders.values():
            if order.region_code not in regions:
                raise BuilderError(f"order {order.order_id}: unknown region {order.region_code!r}")
        for ln in state.lines.values():
            if ln.sku not in skus:
                raise BuilderError(f"order line {ln.order_id}/{ln.line_no}: unknown sku {ln.sku!r}")
            state.governing_contract(ln.sku, state.orders[ln.order_id].order_day)  # LookupError if none
        for m in state.movements.values():
            if (m.warehouse_id, m.sku) not in pairs:
                raise BuilderError(f"movement {m.movement_id}: ({m.warehouse_id}, {m.sku}) "
                                   "is not in inventory_opening")
        for ret in state.returns:
            sku = state.lines[(ret.order_id, ret.line_no)].sku
            if (ret.warehouse_id, sku) not in pairs:
                raise BuilderError(f"return {ret.return_id}: ({ret.warehouse_id}, {sku}) "
                                   "is not in inventory_opening")
        for t in state.tickets.values():
            if t.customer_id not in state.customers:
                raise BuilderError(f"ticket {t.ticket_id}: unknown customer {t.customer_id}")


# Column order of every source file: the field order of its record class (data-catalog.md section 3).
_HEADERS = {
    "regions": [f.name for f in dataclasses.fields(Region)],
    "warehouses": [f.name for f in dataclasses.fields(Warehouse)],
    "suppliers": [f.name for f in dataclasses.fields(Supplier)],
    "recipients": [f.name for f in dataclasses.fields(Recipient)],
    "products": [f.name for f in dataclasses.fields(Product)],
    "customers": [f.name for f in dataclasses.fields(Customer)],
    "orders": [f.name for f in dataclasses.fields(Order)],
    "order_lines": [f.name for f in dataclasses.fields(OrderLine)],
    "inventory_opening": [f.name for f in dataclasses.fields(InventoryOpening)],
    "inventory_movements": [f.name for f in dataclasses.fields(InventoryMovement)],
    "supplier_contracts": [f.name for f in dataclasses.fields(SupplierContract)],
    "support_tickets": [f.name for f in dataclasses.fields(SupportTicket)],
}
