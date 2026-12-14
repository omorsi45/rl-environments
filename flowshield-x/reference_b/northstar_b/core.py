"""The trusted core: the effective state of a processing day, built by replaying the business events.

``Core(fixture, erased_on)`` starts from the loaded sources. ``advance_to(day)`` applies, in ``seq``
order, every event with ``event.day <= day`` that has not been applied yet (business-metrics.md section
1). Erasure is not an event effect: it is applied by retention runs, so the caller passes ``erased_on``
(customer id -> the day of the retention run that erased it) and calls ``erase_applied_before(bound)`` to
null the personal fields of every customer erased by a retention run strictly before ``bound``.
A profile update dated after its customer's erasing run is ignored (data-catalog.md section 4).
"""

from __future__ import annotations

PERSONAL = ("full_name", "email", "phone", "date_of_birth", "home_region", "segment", "loyalty_tier",
            "marketing_opt_in", "preferences")
_NEVER = 1 << 60


def _byte_key(text: str) -> bytes:
    return text.encode("utf-8")


class Core:
    def __init__(self, fixture: dict, erased_on: dict | None = None):
        self.erased_on = dict(erased_on or {})
        self.day = -1
        self.regions = sorted((r["region_code"] for r in fixture["regions"]), key=_byte_key)
        self.warehouse_region = {w["warehouse_id"]: w["region_code"] for w in fixture["warehouses"]}
        self.suppliers = {s["supplier_id"]: dict(s) for s in fixture["suppliers"]}
        self.products = {p["sku"]: dict(p) for p in fixture["products"]}
        self.opening = {(o["warehouse_id"], o["sku"]): o["on_hand_units"]
                        for o in fixture["inventory_opening"]}
        self.customers = {c["customer_id"]: dict(c) for c in fixture["customers"]}
        self.erased: set = set()
        self.orders: dict = {}
        self.orders_by_day: dict = {}
        self.lines: dict = {}
        self.cancelled: set = set()
        self.returns: list = []
        self.movements = {m["movement_id"]: dict(m) for m in fixture["inventory_movements"]}
        self.contracts = {k["contract_id"]: dict(k) for k in fixture["supplier_contracts"]}
        self.contracts_by_sku: dict = {}
        for contract in self.contracts.values():
            self.contracts_by_sku.setdefault(contract["sku"], []).append(contract)
        self.amendments: dict = {}  # contract id -> [(effective_day, cost or None, rebate or None)] in seq order
        self.tickets = {t["ticket_id"]: dict(t) for t in fixture["support_tickets"]}
        self.erasure_requests: list = []
        for order in fixture["orders"]:
            self._add_order(dict(order))
        for line in fixture["order_lines"]:
            self.lines.setdefault(line["order_id"], {})[line["line_no"]] = dict(line)
        self._pending = list(fixture["events"])  # already in seq order
        self._cursor = 0
        self._totals: dict = {}

    # ------------------------------------------------------------------ replay

    def advance_to(self, day: int) -> None:
        """Apply every not yet applied event with ``event.day <= day`` (the log is in seq order and its
        days never decrease, so the unapplied events form a prefix of the rest)."""
        events = self._pending
        while self._cursor < len(events) and events[self._cursor]["day"] <= day:
            self._apply(events[self._cursor])
            self._cursor += 1
        self.day = max(self.day, day)

    def erase_applied_before(self, bound: int) -> None:
        """Null the personal fields of every customer a retention run before day ``bound`` erased."""
        for customer_id, run_day in self.erased_on.items():
            if run_day < bound and customer_id in self.customers:
                self._erase(customer_id)

    def _erase(self, customer_id: str) -> None:
        for column in PERSONAL:
            self.customers[customer_id][column] = None
        self.erased.add(customer_id)

    def _add_order(self, order: dict) -> None:
        self.orders[order["order_id"]] = order
        self.orders_by_day.setdefault(order["order_day"], []).append(order["order_id"])

    def _apply(self, event: dict) -> None:
        getattr(self, "_on_" + event["type"])(event["day"], event["data"])

    # ------------------------------------------------------------------ events

    def _on_order_created(self, day, data):
        order = dict(data["order"])
        self._add_order(order)
        self.lines[order["order_id"]] = {line["line_no"]: dict(line) for line in data["lines"]}
        self._totals.pop(order["order_id"], None)

    def _on_order_line_corrected(self, day, data):
        line = self.lines[data["order_id"]][data["line_no"]]
        if "quantity" in data and data["quantity"] is not None:
            line["quantity"] = data["quantity"]
        if "discount_cents" in data and data["discount_cents"] is not None:
            line["discount_cents"] = data["discount_cents"]
        self._totals.pop(data["order_id"], None)

    def _on_order_cancelled(self, day, data):
        self.cancelled.add(data["order_id"])

    def _on_return_processed(self, day, data):
        if data["order_id"] in self.cancelled:
            return  # a return against an already cancelled order is rejected
        self.returns.append({"return_id": data["return_id"], "order_id": data["order_id"],
                             "line_no": data["line_no"], "warehouse_id": data["warehouse_id"],
                             "quantity": data["quantity"], "day": day})

    def _on_inventory_movement_recorded(self, day, data):
        movement = dict(data["movement"])
        self.movements[movement["movement_id"]] = movement

    def _on_inventory_movement_corrected(self, day, data):
        self.movements[data["movement_id"]]["quantity"] = data["quantity"]

    def _on_contract_amended(self, day, data):
        self.amendments.setdefault(data["contract_id"], []).append(
            (data["effective_day"], data.get("unit_cost_cents"), data.get("rebate_bp")))
        self._totals.clear()

    def _on_ticket_opened(self, day, data):
        ticket = dict(data["ticket"])
        self.tickets[ticket["ticket_id"]] = ticket

    def _on_ticket_updated(self, day, data):
        ticket = self.tickets[data["ticket_id"]]
        for column in ("category", "severity", "resolved_day"):
            if column in data:
                ticket[column] = data[column]

    def _on_customer_created(self, day, data):
        self.customers[data["customer"]["customer_id"]] = dict(data["customer"])

    def _on_customer_profile_updated(self, day, data):
        customer_id = data["customer_id"]
        if self.erased_on.get(customer_id, _NEVER) < day:
            return  # erased by an earlier retention run: ignored
        customer = self.customers.get(customer_id)
        if customer is None:
            return
        for column, value in data["fields"].items():
            if column in PERSONAL:
                customer[column] = value

    def _on_customer_erasure_requested(self, day, data):
        self.erasure_requests.append({"request_id": data["request_id"],
                                      "customer_id": data["customer_id"], "day": day})

    # ------------------------------------------------------------------ contract terms

    def terms_for_sku(self, sku: str, day: int):
        """``(unit_cost_cents, rebate_bp)`` of the contract governing ``sku`` on ``day``, with every
        amendment already in the effective state whose effective day has been reached."""
        for contract in self.contracts_by_sku.get(sku, ()):
            end = contract["valid_to_day"]
            if contract["valid_from_day"] <= day and (end is None or day < end):
                cost, rebate = contract["unit_cost_cents"], contract["rebate_bp"]
                for effective_day, new_cost, new_rebate in self.amendments.get(contract["contract_id"], ()):
                    if effective_day <= day:
                        if new_cost is not None:
                            cost = new_cost
                        if new_rebate is not None:
                            rebate = new_rebate
                return cost, rebate
        raise KeyError(f"no contract for {sku} on day {day}")

    # ------------------------------------------------------------------ order arithmetic

    def order_totals(self, order_id: str):
        """``(gross, discount, cogs, rebate)`` in cents over every line of the order, priced with the
        contract terms of the order's own day (business-metrics.md sections 2.2 and 2.6)."""
        cached = self._totals.get(order_id)
        if cached is None:
            order_day = self.orders[order_id]["order_day"]
            gross = discount = cogs = rebate = 0
            for line in self.lines.get(order_id, {}).values():
                quantity = line["quantity"]
                gross += quantity * line["unit_price_cents"]
                discount += line["discount_cents"]
                cost, rebate_bp = self.terms_for_sku(line["sku"], order_day)
                line_cogs = quantity * cost
                cogs += line_cogs
                rebate += (line_cogs * rebate_bp) // 10000
            cached = self._totals[order_id] = (gross, discount, cogs, rebate)
        return cached
