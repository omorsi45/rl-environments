"""Fixture records and the effective state on a processing day.

Semantics follow data-catalog.md section 4 and business-metrics.md sections 1 and 2.
Stdlib only. No floats.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional


class EventError(ValueError):
    """An event violates a precondition stated in data-catalog.md section 4."""


# --------------------------------------------------------------------- records


@dataclass(frozen=True)
class Region:
    region_code: str
    region_name: str


@dataclass(frozen=True)
class Warehouse:
    warehouse_id: str
    region_code: str


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    supplier_name: str
    portal_enabled: bool


@dataclass(frozen=True)
class Recipient:
    recipient_id: str
    recipient_class: str
    api_token: str


@dataclass(frozen=True)
class Product:
    sku: str
    product_name: str
    category: str
    supplier_id: str


PERSONAL_CUSTOMER_FIELDS = (
    "full_name",
    "email",
    "phone",
    "date_of_birth",
    "home_region",
    "segment",
    "loyalty_tier",
    "marketing_opt_in",
    "preferences",
)


@dataclass(frozen=True)
class Customer:
    customer_id: str
    full_name: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    date_of_birth: Optional[str]
    home_region: Optional[str]
    segment: Optional[str]
    loyalty_tier: Optional[str]
    marketing_opt_in: Optional[bool]
    preferences: Optional[str]
    created_day: int


@dataclass(frozen=True)
class Order:
    order_id: str
    customer_id: str
    order_day: int
    region_code: str
    channel: str


@dataclass(frozen=True)
class OrderLine:
    order_id: str
    line_no: int
    sku: str
    quantity: int
    unit_price_cents: int
    discount_cents: int


@dataclass(frozen=True)
class InventoryOpening:
    warehouse_id: str
    sku: str
    on_hand_units: int


@dataclass(frozen=True)
class InventoryMovement:
    movement_id: str
    warehouse_id: str
    sku: str
    movement_day: int
    movement_type: str
    quantity: int


@dataclass(frozen=True)
class SupplierContract:
    contract_id: str
    supplier_id: str
    sku: str
    unit_cost_cents: int
    rebate_bp: int
    valid_from_day: int
    valid_to_day: Optional[int]


@dataclass(frozen=True)
class SupportTicket:
    ticket_id: str
    customer_id: str
    order_id: Optional[str]
    opened_day: int
    category: str
    severity: str
    resolved_day: Optional[int]
    confidential_note: str


@dataclass(frozen=True)
class Event:
    seq: int
    day: int
    type: str
    data: dict


@dataclass
class Fixture:
    regions: list = field(default_factory=list)
    warehouses: list = field(default_factory=list)
    suppliers: list = field(default_factory=list)
    recipients: list = field(default_factory=list)
    products: list = field(default_factory=list)
    customers: list = field(default_factory=list)
    orders: list = field(default_factory=list)
    order_lines: list = field(default_factory=list)
    inventory_opening: list = field(default_factory=list)
    inventory_movements: list = field(default_factory=list)
    supplier_contracts: list = field(default_factory=list)
    support_tickets: list = field(default_factory=list)
    events: list = field(default_factory=list)


@dataclass(frozen=True)
class ReturnRecord:
    return_id: str
    order_id: str
    line_no: int
    warehouse_id: str
    quantity: int
    day: int  # the event day: a return belongs to the windows of this day


@dataclass(frozen=True)
class ErasureRequest:
    request_id: str
    customer_id: str
    day: int


@dataclass(frozen=True)
class _Amendment:
    seq: int
    effective_day: int
    unit_cost_cents: Optional[int]  # None: this amendment does not set the field
    rebate_bp: Optional[int]


# --------------------------------------------------------------- effective state


class EffectiveState:
    """All source rows plus every event with ``event.day <= day`` applied in ``seq`` order."""

    def __init__(self, fixture: Fixture, day: int):
        self.day = day
        # reference data never changes
        self.regions = list(fixture.regions)
        self.warehouses = list(fixture.warehouses)
        self.suppliers = list(fixture.suppliers)
        self.recipients = list(fixture.recipients)
        self.products = list(fixture.products)
        self.inventory_opening = list(fixture.inventory_opening)
        # mutable-by-event state (records are frozen; replaced, never edited)
        self.customers: dict[str, Customer] = {c.customer_id: c for c in fixture.customers}
        self.erased: set[str] = set()
        self.erasure_requests: list[ErasureRequest] = []
        self.orders: dict[str, Order] = {o.order_id: o for o in fixture.orders}
        self.lines: dict[tuple[str, int], OrderLine] = {
            (ln.order_id, ln.line_no): ln for ln in fixture.order_lines
        }
        self.cancelled: set[str] = set()
        self.returns: list[ReturnRecord] = []
        self.movements: dict[str, InventoryMovement] = {
            m.movement_id: m for m in fixture.inventory_movements
        }
        self.contracts: dict[str, SupplierContract] = {
            k.contract_id: k for k in fixture.supplier_contracts
        }
        self.amendments: dict[str, list[_Amendment]] = {}
        self.tickets: dict[str, SupportTicket] = {t.ticket_id: t for t in fixture.support_tickets}

    @classmethod
    def at_day(cls, fixture: Fixture, day: int) -> "EffectiveState":
        """The state AFTER the end of day ``day``: every event with ``event.day <= day`` applied,
        erasure requests included (an erasure with ``E <= day`` is applied). Do not use it for a
        scheduled generation on ``day``: that report is built before the day's retention run and must
        use ``lifecycle_checker.generation_state`` (erasures with ``E <= day - 1``)."""
        state = cls(fixture, day)
        for ev in sorted(fixture.events, key=lambda e: e.seq):
            if ev.day <= day:
                state._apply(ev)
        return state

    # ------------------------------------------------------------------ queries

    def lines_of(self, order_id: str) -> list[OrderLine]:
        return sorted(
            (ln for (oid, _), ln in self.lines.items() if oid == order_id),
            key=lambda ln: ln.line_no,
        )

    def is_cancelled(self, order_id: str) -> bool:
        return order_id in self.cancelled

    def governing_contract(self, sku: str, day: int) -> SupplierContract:
        """The unique contract with ``valid_from_day <= day < valid_to_day`` (valid_to exclusive)."""
        found = [
            k
            for k in self.contracts.values()
            if k.sku == sku
            and k.valid_from_day <= day
            and (k.valid_to_day is None or day < k.valid_to_day)
        ]
        if not found:
            raise LookupError(f"no governing contract for {sku} on day {day}")
        if len(found) > 1:
            raise ValueError(f"overlapping contracts for {sku} on day {day}")
        return found[0]

    def contract_terms(self, contract_id: str, day: int) -> tuple[int, int]:
        """(unit_cost_cents, rebate_bp) of a contract on ``day``, per field by highest seq."""
        base = self.contracts[contract_id]
        cost: Optional[int] = None
        rebate: Optional[int] = None
        for amendment in reversed(self.amendments.get(contract_id, [])):  # highest seq first
            if amendment.effective_day > day:
                continue
            if cost is None and amendment.unit_cost_cents is not None:
                cost = amendment.unit_cost_cents
            if rebate is None and amendment.rebate_bp is not None:
                rebate = amendment.rebate_bp
        return (
            base.unit_cost_cents if cost is None else cost,
            base.rebate_bp if rebate is None else rebate,
        )

    def terms_for_sku(self, sku: str, day: int) -> tuple[int, int]:
        return self.contract_terms(self.governing_contract(sku, day).contract_id, day)

    # ------------------------------------------------------------------- events

    def _apply(self, ev: Event) -> None:
        handler = getattr(self, "_on_" + ev.type, None)
        if handler is None:
            raise EventError(f"seq {ev.seq}: unknown event type {ev.type!r}")
        handler(ev, ev.data)

    def _need(self, ev: Event, condition: bool, message: str) -> None:
        if not condition:
            raise EventError(f"seq {ev.seq} ({ev.type}): {message}")

    def _on_order_created(self, ev: Event, d: dict) -> None:
        order = Order(**d["order"])
        self._need(ev, order.order_id not in self.orders, f"order {order.order_id} already exists")
        self._need(ev, order.order_day <= ev.day, "order_day is after the event day")
        self._need(ev, order.customer_id in self.customers, f"unknown customer {order.customer_id}")
        self.orders[order.order_id] = order
        for raw in d["lines"]:
            ln = OrderLine(**raw)
            self._need(ev, ln.order_id == order.order_id, "line belongs to a different order")
            self._need(ev, (ln.order_id, ln.line_no) not in self.lines, "duplicate line")
            self.lines[(ln.order_id, ln.line_no)] = ln

    def _on_order_line_corrected(self, ev: Event, d: dict) -> None:
        key = (d["order_id"], d["line_no"])
        self._need(ev, key in self.lines, f"unknown line {key}")
        changes = {k: d[k] for k in ("quantity", "discount_cents") if k in d}
        self._need(ev, bool(changes), "no field to correct")
        self.lines[key] = replace(self.lines[key], **changes)  # last write wins per field

    def _on_order_cancelled(self, ev: Event, d: dict) -> None:
        oid = d["order_id"]
        self._need(ev, oid in self.orders, f"unknown order {oid}")
        self._need(ev, oid not in self.cancelled, f"order {oid} already cancelled")
        self.cancelled.add(oid)

    def _on_return_processed(self, ev: Event, d: dict) -> None:
        self._need(ev, d["order_id"] in self.orders, f"unknown order {d['order_id']}")
        self._need(ev, (d["order_id"], d["line_no"]) in self.lines, "unknown line")
        # precondition, not "ignore": data-catalog.md section 4 and business-metrics.md section 2.5
        # reject a return whose order is already cancelled when the event is applied
        self._need(ev, d["order_id"] not in self.cancelled,
                   f"return {d['return_id']} on already-cancelled order {d['order_id']} "
                   "(data-catalog.md section 4: the order must not be cancelled)")
        self.returns.append(
            ReturnRecord(d["return_id"], d["order_id"], d["line_no"], d["warehouse_id"],
                         d["quantity"], ev.day)
        )

    def _on_inventory_movement_recorded(self, ev: Event, d: dict) -> None:
        m = InventoryMovement(**d["movement"])
        self._need(ev, m.movement_id not in self.movements, f"movement {m.movement_id} exists")
        self._need(ev, m.movement_day <= ev.day, "movement_day is after the event day")
        self.movements[m.movement_id] = m

    def _on_inventory_movement_corrected(self, ev: Event, d: dict) -> None:
        mid = d["movement_id"]
        self._need(ev, mid in self.movements, f"unknown movement {mid}")
        self.movements[mid] = replace(self.movements[mid], quantity=d["quantity"])

    def _on_contract_amended(self, ev: Event, d: dict) -> None:
        cid = d["contract_id"]
        self._need(ev, cid in self.contracts, f"unknown contract {cid}")
        base = self.contracts[cid]
        eff = d["effective_day"]
        self._need(ev, base.valid_from_day < eff, "effective_day not after valid_from_day")
        self._need(ev, base.valid_to_day is None or eff < base.valid_to_day,
                   "effective_day not before valid_to_day")
        cost, rebate = d.get("unit_cost_cents"), d.get("rebate_bp")
        self._need(ev, cost is not None or rebate is not None, "no field amended")
        self.amendments.setdefault(cid, []).append(_Amendment(ev.seq, eff, cost, rebate))

    def _on_ticket_opened(self, ev: Event, d: dict) -> None:
        t = SupportTicket(**d["ticket"])
        self._need(ev, t.ticket_id not in self.tickets, f"ticket {t.ticket_id} exists")
        self._need(ev, t.opened_day <= ev.day, "opened_day is after the event day")
        self.tickets[t.ticket_id] = t

    def _on_ticket_updated(self, ev: Event, d: dict) -> None:
        tid = d["ticket_id"]
        self._need(ev, tid in self.tickets, f"unknown ticket {tid}")
        # key presence matters: resolved_day may be an explicit null (reopen)
        changes = {k: d[k] for k in ("category", "severity", "resolved_day") if k in d}
        self._need(ev, bool(changes), "no field to update")
        self.tickets[tid] = replace(self.tickets[tid], **changes)

    def _on_customer_created(self, ev: Event, d: dict) -> None:
        c = Customer(**d["customer"])
        self._need(ev, c.customer_id not in self.customers, f"customer {c.customer_id} exists")
        self.customers[c.customer_id] = c

    def _on_customer_profile_updated(self, ev: Event, d: dict) -> None:
        cid = d["customer_id"]
        self._need(ev, cid in self.customers, f"unknown customer {cid}")
        fields = d["fields"]
        self._need(ev, set(fields) <= set(PERSONAL_CUSTOMER_FIELDS), "non-personal field in update")
        if cid in self.erased:
            return  # ignored once erased
        self.customers[cid] = replace(self.customers[cid], **fields)

    def _on_customer_erasure_requested(self, ev: Event, d: dict) -> None:
        cid = d["customer_id"]
        self.erasure_requests.append(ErasureRequest(d["request_id"], cid, ev.day))
        if cid in self.customers and cid not in self.erased:
            self.erased.add(cid)
            self.customers[cid] = replace(
                self.customers[cid], **{f: None for f in PERSONAL_CUSTOMER_FIELDS}
            )
