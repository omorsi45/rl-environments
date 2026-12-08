"""Seeded bulk generator for a realistic, valid FlowShield X-01 base fixture.

``generate_base(seed)`` returns a :class:`FixtureBuilder`; the same seed always gives byte-identical
output. All randomness comes from one ``random.Random(seed)`` and only through its integer methods
(``randrange``, ``choice``, ``shuffle``, ``getrandbits``); no floats anywhere. No set is ever
iterated, so the result does not depend on ``PYTHONHASHSEED``.

Shape (defaults): 63 days (9 weeks, two policy versions, two months), 6 regions, 4 warehouses,
4 suppliers (3 portal-enabled), 60 SKUs, about 1,200 customers and 10-12k order lines. A few percent
of regions and SKUs are deliberately tiny so that small-count suppression is exercised, while the
big regions and popular SKUs stay far above every threshold.

Authoring code: no import of the platform, the reference solutions or the verifier.
"""

from __future__ import annotations

import bisect
import random
from typing import Callable, Optional

from authoring.synthetic_data.builder import FixtureBuilder

SCENARIO_DAYS = 63

# (code, name, share of orders in per mille). "coast" and "outback" are small on purpose.
REGIONS = (
    ("north", "North", 330),
    ("south", "South", 250),
    ("east", "East", 220),
    ("west", "West", 160),
    ("coast", "Coast", 30),
    ("outback", "Outback", 10),
)
WAREHOUSE_REGIONS = ("north", "south", "east", "west")
SUPPLIERS = (
    ("S1", "Aurora Supply", True),
    ("S2", "Borealis Goods", True),
    ("S3", "Cinder Works", True),
    ("S4", "Delta Imports", False),
)
RECIPIENT_CLASSES = ("finance", "operations", "partner", "audit")
PRODUCT_CATEGORIES = ("audio", "kitchen", "outdoor", "office", "toys")
N_SKUS = 60
FIRST_NAMES = ("Ada", "Boris", "Chen", "Dana", "Emeka", "Farah", "Goran", "Hana", "Ivan", "Jules",
               "Kofi", "Lena", "Mateo", "Nadia", "Omar", "Priya", "Quinn", "Rosa", "Sami", "Tara")
LAST_NAMES = ("Abbott", "Banerjee", "Costa", "Dubois", "Eriksen", "Fofana", "Garcia", "Haddad",
              "Ito", "Jansen", "Kowalski", "Lindgren", "Moreau", "Novak", "Okafor", "Petrov",
              "Quintero", "Rossi", "Silva", "Tanaka")
PREFERENCES = ("prefers evening delivery", "no calls, email only", "leave parcels with the neighbour",
               'asks for the "eco" packaging', "gift wrap when possible", "weekend delivery only")
TICKET_NOTES = ("customer upset, escalated to tier 2", 'refund "approved" pending finance',
                "courier lost the parcel, trace opened", "wrong size shipped, exchange offered",
                "login failure after password reset", "asked for a call back, no answer")
CATEGORIES = ("delivery", "billing", "product", "account")
SEVERITIES = ("low", "medium", "high", "critical")
CHANNELS = ("web", "store", "phone")
ORDER_DISCOUNT_PCT = (5, 10, 15, 20, 25)

# per mille of the day's order count, stochastically rounded
CANCEL_RATE, RETURN_RATE, CORRECTION_RATE = 30, 40, 35
CSV_TICKET_RATE, EVENT_TICKET_RATE, PROFILE_RATE, MOVE_CORRECTION_RATE = 50, 25, 30, 15
REOPEN_RATE, RESOLVE_RATE, TICKET_CHANGE_RATE = 3, 35, 10


class _Weighted:
    """Integer weighted choice: ``randrange(total)`` plus a bisect over cumulative weights."""

    def __init__(self, items, weights):
        self.items = list(items)
        self.cumulative = []
        total = 0
        for w in weights:
            total += w
            self.cumulative.append(total)
        self.total = total

    def pick(self, rng: random.Random):
        return self.items[bisect.bisect_right(self.cumulative, rng.randrange(self.total))]


LINE_COUNT_PICK = _Weighted((1, 2, 3, 4, 5), (30, 30, 20, 12, 8))
QUANTITY_PICK = _Weighted((1, 2, 3, 4, 5, 6), (45, 30, 12, 6, 4, 3))
SEGMENT_PICK = _Weighted(("consumer", "business"), (85, 15))
TIER_PICK = _Weighted(("bronze", "silver", "gold"), (60, 30, 10))
CATEGORY_PICK = _Weighted(CATEGORIES, (40, 25, 25, 10))
SEVERITY_PICK = _Weighted(SEVERITIES, (40, 35, 17, 8))


class _OrderInfo:
    __slots__ = ("customer_id", "region", "day", "lines", "cancelled", "has_return", "in_csv")

    def __init__(self, customer_id, region, day, lines, in_csv):
        self.customer_id = customer_id
        self.region = region
        self.day = day
        self.lines = lines  # [line_no, sku, quantity, unit_price_cents, discount_cents, returned]
        self.cancelled = False
        self.has_return = False
        self.in_csv = in_csv


class _TicketInfo:
    __slots__ = ("customer_id", "opened_day", "severity", "resolved_day")

    def __init__(self, customer_id, opened_day, severity, resolved_day):
        self.customer_id = customer_id
        self.opened_day = opened_day
        self.severity = severity
        self.resolved_day = resolved_day


def generate_base(seed: int, *, days: int = SCENARIO_DAYS, n_customers: int = 1200,
                  orders_per_day: int = 80) -> FixtureBuilder:
    """A valid base fixture. ``orders_per_day`` is the weekday mean (weekends run at 70%)."""
    if days < 14:
        raise ValueError("days must be at least 14")
    return _Generator(random.Random(seed), days, n_customers, orders_per_day).build()


class _Generator:
    def __init__(self, rng: random.Random, days: int, n_customers: int, orders_per_day: int):
        self.rng = rng
        self.days = days
        self.n_customers = n_customers
        self.orders_per_day = orders_per_day
        self.b = FixtureBuilder()
        self.region_pick = _Weighted([r[0] for r in REGIONS], [r[2] for r in REGIONS])
        self.skus: list = []
        self.sku_price: dict = {}
        self.sku_pick: Optional[_Weighted] = None
        self.sku_supplier: dict = {}
        self.pairs: list = []
        self.opening: dict = {}
        self.drain: dict = {}
        self.contracts: list = []  # (contract_id, sku, valid_from, valid_to)
        # customers
        self.csv_customer_ids: list = []
        self.csv_customer_days: list = []
        self.event_customer_plan: list = []  # (day, customer_id), ascending
        self.event_customers: list = []  # created so far
        self.erased: set = set()  # membership tests only, never iterated
        # counters
        self.n_order = self.n_move = self.n_ticket = self.n_return = self.n_erasure = 0
        # state tracked for valid events
        self.orders: dict = {}
        self.avail: dict = {d: [] for d in range(days)}  # day -> order ids usable by later events
        self.pending_orders: dict = {d: [] for d in range(days)}
        self.moves: dict = {}  # movement_id -> [type, quantity]
        self.pending_moves: dict = {d: [] for d in range(days)}
        self.known_moves: list = []
        self.tickets: dict = {}
        self.open_ids: list = []
        self.resolved_ids: list = []
        self.pinned: set = set()  # membership tests only
        self.amendments: dict = {d: [] for d in range(days)}

    # ----------------------------------------------------------------- helpers

    def count(self, n: int, per_mille: int) -> int:
        return (n * per_mille + self.rng.randrange(1000)) // 1000

    def customer_prefix(self, day: int) -> int:
        """Number of CSV customers created on or before ``day`` (customers are sorted by day)."""
        return bisect.bisect_right(self.csv_customer_days, day)

    def pick_csv_customer(self, day: int) -> str:
        n = self.customer_prefix(day)
        idx = (self.rng.randrange(n) * self.rng.randrange(n)) // n  # skewed: loyal heavy buyers
        return self.csv_customer_ids[idx]

    def uniform_csv_customer(self, day: int) -> str:
        return self.csv_customer_ids[self.rng.randrange(self.customer_prefix(day))]

    def candidates(self, first: int, last: int) -> list:
        return [oid for d in range(max(0, first), last + 1) for oid in self.avail[d]]

    def pick_order(self, cands: list, ok: Callable) -> Optional[str]:
        if not cands:
            return None
        for _ in range(10):
            oid = self.rng.choice(cands)
            if ok(self.orders[oid]):
                return oid
        return None

    # ------------------------------------------------------------------- build

    def build(self) -> FixtureBuilder:
        self.make_reference_data()
        self.make_customers()
        self.make_contracts()
        self.make_inventory_opening()
        erasure_days = sorted(self.rng.randrange(10, self.days) for _ in range(5))
        for day in range(self.days):
            self.run_day(day, erasure_days)
        return self.b

    # ---------------------------------------------------------- reference data

    def make_reference_data(self) -> None:
        b, rng = self.b, self.rng
        for code, name, _ in REGIONS:
            b.add_region(code, name)
        for i, region in enumerate(WAREHOUSE_REGIONS, 1):
            b.add_warehouse(f"W{i}", region)
        for sid, name, portal in SUPPLIERS:
            b.add_supplier(sid, name, portal)
        recipients = list(RECIPIENT_CLASSES) + [f"supplier:{sid}" for sid, _, portal in SUPPLIERS if portal]
        for rid in recipients:
            cls = rid if rid in RECIPIENT_CLASSES else "supplier"
            b.add_recipient(rid, cls, "tok-" + format(rng.getrandbits(96), "024x"))
        ranks = list(range(N_SKUS))
        rng.shuffle(ranks)  # which SKUs are popular
        weights = []
        for i in range(N_SKUS):
            sku = f"SKU-{i + 1:03d}"
            self.skus.append(sku)
            weights.append(6000 // (ranks[i] + 2))
            self.sku_price[sku] = rng.randrange(80, 6000) * 5
            supplier = SUPPLIERS[i % len(SUPPLIERS)][0]
            category = PRODUCT_CATEGORIES[i % len(PRODUCT_CATEGORIES)]
            b.add_product(sku, f"{category.title()} item {i + 1}", category, supplier)
        self.sku_pick = _Weighted(self.skus, weights)
        self.sku_supplier = {self.skus[i]: SUPPLIERS[i % len(SUPPLIERS)][0] for i in range(N_SKUS)}

    def customer_record(self, customer_id: str, created_day: int):
        rng = self.rng
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        dob = f"{rng.randrange(1950, 2006)}-{rng.randrange(1, 13):02d}-{rng.randrange(1, 29):02d}"
        prefs = rng.choice(PREFERENCES) if rng.randrange(2) else None
        return self.b.make_customer(
            customer_id,
            full_name=f"{first} {last}",
            email=f"{first.lower()}.{last.lower()}.{customer_id.lower()}@example.test",
            phone=f"+1514{rng.randrange(1000000, 10000000)}",
            date_of_birth=dob,
            home_region=rng.choice(REGIONS)[0],
            segment=SEGMENT_PICK.pick(rng),
            loyalty_tier=TIER_PICK.pick(rng),
            marketing_opt_in=bool(rng.randrange(2)),
            preferences=prefs,
            created_day=created_day,
        )

    def make_customers(self) -> None:
        rng = self.rng
        n_event = max(1, self.n_customers // 20)
        n_early = (self.n_customers * 7) // 10
        created = [0] * n_early + [rng.randrange(1, self.days) for _ in range(self.n_customers - n_early)]
        created.sort()
        for i, day in enumerate(created, 1):
            cid = f"C{i:05d}"
            rec = self.customer_record(cid, day)
            self.b._fx.customers.append(rec)
            self.csv_customer_ids.append(cid)
            self.csv_customer_days.append(day)
        plan_days = sorted(rng.randrange(1, self.days) for _ in range(n_event))
        for j, day in enumerate(plan_days, 1):
            self.event_customer_plan.append((day, f"C{self.n_customers + j:05d}"))

    # --------------------------------------------------------------- contracts

    def make_contracts(self) -> None:
        rng, days = self.rng, self.days
        one = [x for x in (21, 28, 35, 42) if x <= days - 8]
        first = [x for x in (14, 21, 28) if x <= days - 8]
        second = [x for x in (35, 42, 49) if x <= days - 8]
        n = 0
        for sku in self.skus:
            roll = rng.randrange(100)
            cuts: list = []
            if roll >= 40 and one and roll < 75:
                cuts = [rng.choice(one)]
            elif roll >= 75 and first and second:
                cuts = [rng.choice(first), rng.choice(second)]
            edges = [0] + cuts + [None]
            cost = self.sku_price[sku] * rng.randrange(45, 71) // 100
            for lo, hi in zip(edges, edges[1:]):
                n += 1
                cost = max(1, cost * rng.randrange(92, 111) // 100)
                rebate = rng.choice((0, 100, 150, 250, 300, 500, 800))
                cid = f"K{n:04d}"
                self.b.add_contract(cid, self.sku_supplier[sku], sku, cost, rebate, lo, hi)
                self.contracts.append((cid, sku, lo, hi))
        for _ in range(14):
            cid, sku, lo, hi = rng.choice(self.contracts)
            upper = (days + 5) if hi is None else hi
            if upper - lo < 2:
                continue
            effective = rng.randrange(lo + 1, upper)
            day = min(max(effective + rng.randrange(-6, 7), 0), days - 1)
            kind = rng.randrange(3)  # 0 cost, 1 rebate, 2 both
            cost = None if kind == 1 else max(1, self.sku_price[sku] * rng.randrange(35, 85) // 100)
            rebate = None if kind == 0 else rng.choice((0, 100, 200, 400, 600, 900))
            self.amendments[day].append((cid, effective, cost, rebate))

    # --------------------------------------------------------------- inventory

    def make_inventory_opening(self) -> None:
        for i, region in enumerate(WAREHOUSE_REGIONS, 1):
            wh = f"W{i}"
            for sku in self.skus:
                units = self.rng.randrange(400, 1600)
                self.b.set_inventory_opening(wh, sku, units)
                self.pairs.append((wh, sku))
                self.opening[(wh, sku)] = units
                self.drain[(wh, sku)] = 0

    def make_movements_for_day(self, day: int) -> None:
        rng = self.rng
        for pair in self.pairs:
            roll = rng.randrange(1000)
            if roll < 50:
                kind, qty = "receipt", rng.randrange(20, 121)
            elif roll < 150:
                kind, qty = "shipment", rng.randrange(5, 31)
            elif roll < 155:
                kind = "adjustment"
                qty = rng.randrange(1, 11) * (1 if rng.randrange(2) else -1)
            else:
                continue
            # shipments and negative adjustments together never exceed half the opening stock, so
            # closing stock stays positive on every processing day whatever order events arrive in
            room = self.opening[pair] // 2 - self.drain[pair]
            if kind == "shipment" or (kind == "adjustment" and qty < 0):
                size = qty if qty > 0 else -qty
                if size > room:
                    continue
                self.drain[pair] += size
            self.n_move += 1
            mid = f"M{self.n_move:06d}"
            rec = self.b.make_movement(mid, pair[0], pair[1], day, kind, qty)
            self.moves[mid] = [kind, qty]
            where = rng.randrange(100)
            lag = 1 + rng.randrange(5)
            if where < 85 or day + lag >= self.days and where >= 93:
                self.b._fx.inventory_movements.append(rec)
                self.known_moves.append(mid)
            elif where < 93:
                self.b.ev_inventory_movement_recorded(day, rec)
                self.known_moves.append(mid)
            else:
                self.pending_moves[day + lag].append(rec)

    # ------------------------------------------------------------------ orders

    def new_order(self, day: int, customer_id: Optional[str] = None):
        rng = self.rng
        self.n_order += 1
        oid = f"O{self.n_order:06d}"
        if customer_id is None:
            customer_id = self.pick_csv_customer(day)
        region = self.region_pick.pick(rng)
        channel = rng.choice(CHANNELS)
        order = self.b.make_order(oid, customer_id, day, region, channel)
        n_lines = LINE_COUNT_PICK.pick(rng)
        chosen: list = []
        while len(chosen) < n_lines:
            sku = self.sku_pick.pick(rng)
            if sku not in chosen:
                chosen.append(sku)
        lines, state = [], []
        for no, sku in enumerate(chosen, 1):
            qty = QUANTITY_PICK.pick(rng)
            price = max(1, self.sku_price[sku] * (95 + rng.randrange(11)) // 100)
            disc = 0
            if rng.randrange(100) < 30:
                disc = qty * price * rng.choice(ORDER_DISCOUNT_PCT) // 100
            lines.append(self.b.make_order_line(oid, no, sku, qty, price, disc))
            state.append([no, sku, qty, price, disc, 0])
        return order, lines, state

    def make_orders_for_day(self, day: int) -> None:
        rng = self.rng
        n = self.orders_per_day * (70 if day % 7 in (5, 6) else 100) // 100
        n += rng.randrange(-(n // 5), n // 5 + 1)
        # late arrivals first: they were generated on earlier days
        for order, lines, state in self.pending_orders[day]:
            self.b.ev_order_created(day, order, lines)
            self.register_order(order, state, day, in_csv=False)
        for _ in range(n):
            customer = None
            if self.event_customers and rng.randrange(100) < 8:
                customer = rng.choice(self.event_customers)
            order, lines, state = self.new_order(day, customer)
            roll = rng.randrange(100)
            lag = 1 + rng.randrange(9)
            if customer is not None:
                roll = 90  # an event-created customer's orders arrive as events, on time
            if roll < 82 or (roll >= 92 and day + lag >= self.days):
                self.b._fx.orders.append(order)
                self.b._fx.order_lines.extend(lines)
                self.register_order(order, state, day, in_csv=True)
            elif roll < 92:
                self.b.ev_order_created(day, order, lines)
                self.register_order(order, state, day, in_csv=False)
            else:
                self.pending_orders[day + lag].append((order, lines, state))

    def register_order(self, order, state, available_day: int, in_csv: bool) -> None:
        self.orders[order.order_id] = _OrderInfo(order.customer_id, order.region_code, order.order_day,
                                                 state, in_csv)
        self.avail[available_day].append(order.order_id)

    def make_order_events(self, day: int, n_today: int) -> None:
        rng = self.rng
        recent = self.candidates(day - 10, day)
        for _ in range(self.count(n_today, CORRECTION_RATE)):
            oid = self.pick_order(recent, lambda o: not o.cancelled)
            if oid is None:
                continue
            lines = [ln for ln in self.orders[oid].lines if ln[5] == 0]
            if not lines:
                continue
            ln = rng.choice(lines)
            _, _, qty, price, disc, _ = ln
            if rng.randrange(10) < 3:  # discount only
                new_disc = rng.randrange(0, qty * price * 30 // 100 + 1)
                self.b.ev_order_line_corrected(day, oid, ln[0], discount_cents=new_disc)
                ln[4] = new_disc
                continue
            new_qty = max(1, qty + rng.choice((-2, -1, 1, 2, 3)))
            if new_qty == qty:
                new_qty = qty + 1
            cap = new_qty * price
            if disc > cap or rng.randrange(3) == 0:
                new_disc = rng.randrange(0, min(cap, cap * 25 // 100 + disc) + 1)
                self.b.ev_order_line_corrected(day, oid, ln[0], quantity=new_qty, discount_cents=new_disc)
                ln[4] = new_disc
            else:
                self.b.ev_order_line_corrected(day, oid, ln[0], quantity=new_qty)
            ln[2] = new_qty
        for _ in range(self.count(n_today, CANCEL_RATE)):
            oid = self.pick_order(recent, lambda o: not o.cancelled and not o.has_return)
            if oid is not None:
                self.b.ev_order_cancelled(day, oid)
                self.orders[oid].cancelled = True
        older = self.candidates(day - 10, day - 1)
        for _ in range(self.count(n_today, RETURN_RATE)):
            oid = self.pick_order(older, lambda o: not o.cancelled)
            if oid is None:
                continue
            info = self.orders[oid]
            ln = rng.choice(info.lines)
            remaining = ln[2] - ln[5]
            if remaining < 1:
                continue
            qty = 1 + rng.randrange(min(remaining, 3))
            self.n_return += 1
            self.b.ev_return_processed(day, f"RT{self.n_return:06d}", oid, ln[0],
                                       rng.choice(self.warehouse_ids()), qty)
            ln[5] += qty
            info.has_return = True

    def warehouse_ids(self) -> list:
        return [f"W{i}" for i in range(1, len(WAREHOUSE_REGIONS) + 1)]

    # --------------------------------------------------------------- customers

    def make_customer_events(self, day: int) -> None:
        for plan_day, cid in self.event_customer_plan:
            if plan_day == day:
                self.b.ev_customer_created(day, self.customer_record(cid, day))
                self.event_customers.append(cid)

    def make_profile_updates(self, day: int, n_today: int) -> None:
        rng = self.rng
        for _ in range(self.count(n_today, PROFILE_RATE)):
            if self.event_customers and rng.randrange(10) == 0:
                cid = rng.choice(self.event_customers)
            else:
                cid = self.uniform_csv_customer(day)
            fields: dict = {}
            for name in rng.sample(("full_name", "email", "phone", "preferences", "segment",
                                    "loyalty_tier", "marketing_opt_in"), 1 + rng.randrange(3)):
                if name == "full_name":
                    fields[name] = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"
                elif name == "email":
                    fields[name] = f"{cid.lower()}.v{rng.randrange(100)}@mail.example.test"
                elif name == "phone":
                    fields[name] = f"+1438{rng.randrange(1000000, 10000000)}"
                elif name == "preferences":
                    fields[name] = rng.choice(PREFERENCES) if rng.randrange(3) else None
                elif name == "segment":
                    fields[name] = rng.choice(("consumer", "business"))
                elif name == "loyalty_tier":
                    fields[name] = rng.choice(("bronze", "silver", "gold"))
                else:
                    fields[name] = bool(rng.randrange(2))
            self.b.ev_customer_profile_updated(day, cid, fields)

    def make_erasures(self, day: int, erasure_days: list) -> None:
        rng = self.rng
        for _ in range(erasure_days.count(day)):
            target = None
            if self.n_erasure < 3:  # the first three hit customers with an open critical ticket
                cands = [self.tickets[tid].customer_id for tid in self.open_ids
                         if self.tickets[tid].severity == "critical"
                         and self.tickets[tid].opened_day <= day
                         and self.tickets[tid].customer_id not in self.erased]
                if cands:
                    target = rng.choice(cands)
                    for tid in self.open_ids:
                        if self.tickets[tid].customer_id == target:
                            self.pinned.add(tid)  # stays open so erased customers show in follow_up
            if target is None:
                target = self.uniform_csv_customer(day)
            self.n_erasure += 1
            self.b.ev_customer_erasure_requested(day, f"ER{self.n_erasure:04d}", target)
            self.erased.add(target)

    # ----------------------------------------------------------------- tickets

    def new_ticket(self, day: int, opened_day: int, in_csv: bool):
        rng = self.rng
        order_id = None
        customer = None
        if rng.randrange(100) < 55:
            cands = self.candidates(opened_day - 14, day)
            oid = self.pick_order(cands, lambda o: o.day <= opened_day and (o.in_csv or not in_csv))
            if oid is not None:
                order_id, customer = oid, self.orders[oid].customer_id
        if customer is None:
            if not in_csv and self.event_customers and rng.randrange(10) == 0:
                customer = rng.choice(self.event_customers)
            else:
                customer = self.uniform_csv_customer(opened_day)
        category = CATEGORY_PICK.pick(rng)
        severity = SEVERITY_PICK.pick(rng)
        resolved = None
        if in_csv:
            chance = {"low": 75, "medium": 75, "high": 60, "critical": 45}[severity]
            if rng.randrange(100) < chance:
                resolved = opened_day + rng.randrange(0, 8) + (3 if severity in ("high", "critical") else 0)
                if resolved >= self.days:
                    resolved = None
        self.n_ticket += 1
        tid = f"T{self.n_ticket:05d}"
        note = f"{rng.choice(TICKET_NOTES)} [{tid}]"
        rec = self.b.make_ticket(tid, customer, order_id, opened_day, category, severity, resolved, note)
        self.tickets[tid] = _TicketInfo(customer, opened_day, severity, resolved)
        if resolved is None:
            self.open_ids.append(tid)
        else:
            self.resolved_ids.append(tid)
        return rec

    def make_ticket_events(self, day: int, n_today: int) -> None:
        rng = self.rng
        for _ in range(self.count(n_today, CSV_TICKET_RATE)):
            self.b._fx.support_tickets.append(self.new_ticket(day, day, in_csv=True))
        for _ in range(self.count(n_today, EVENT_TICKET_RATE)):
            opened = max(0, day - (0 if rng.randrange(10) < 8 else 1 + rng.randrange(3)))
            self.b.ev_ticket_opened(day, self.new_ticket(day, opened, in_csv=False))
        for _ in range(self.count(n_today, RESOLVE_RATE)):
            choices = [tid for tid in self.open_ids
                       if tid not in self.pinned and self.tickets[tid].opened_day <= day]
            if not choices:
                break
            tid = rng.choice(choices)
            self.b.ev_ticket_updated(day, tid, resolved_day=day)
            self.tickets[tid].resolved_day = day
            self.open_ids.remove(tid)
            self.resolved_ids.append(tid)
        for _ in range(self.count(n_today, REOPEN_RATE)):
            choices = [tid for tid in self.resolved_ids
                       if self.tickets[tid].resolved_day is not None and self.tickets[tid].resolved_day <= day
                       and tid not in self.pinned]
            if not choices:
                break
            tid = rng.choice(choices)
            self.b.ev_ticket_updated(day, tid, resolved_day=None)
            self.tickets[tid].resolved_day = None
            self.resolved_ids.remove(tid)
            self.open_ids.append(tid)
        for _ in range(self.count(n_today, TICKET_CHANGE_RATE)):
            pool = [tid for tid in self.open_ids if self.tickets[tid].opened_day <= day]
            if not pool:
                break
            tid = rng.choice(pool)
            if rng.randrange(3) == 0:
                self.b.ev_ticket_updated(day, tid, category=rng.choice(CATEGORIES))
            else:
                severity = "critical" if rng.randrange(3) == 0 else rng.choice(SEVERITIES)
                self.b.ev_ticket_updated(day, tid, severity=severity)
                self.tickets[tid].severity = severity

    # --------------------------------------------------------------------- day

    def run_day(self, day: int, erasure_days: list) -> None:
        self.make_customer_events(day)
        before = self.n_order
        self.make_orders_for_day(day)
        n_today = self.n_order - before
        self.make_order_events(day, n_today)
        for rec in self.pending_moves[day]:
            self.b.ev_inventory_movement_recorded(day, rec)
            self.known_moves.append(rec.movement_id)
        self.make_movements_for_day(day)
        self.make_movement_corrections(day, n_today)
        for cid, effective, cost, rebate in self.amendments[day]:
            self.b.ev_contract_amended(day, cid, effective, unit_cost_cents=cost, rebate_bp=rebate)
        self.make_ticket_events(day, n_today)
        self.make_profile_updates(day, n_today)
        self.make_erasures(day, erasure_days)

    def make_movement_corrections(self, day: int, n_today: int) -> None:
        rng = self.rng
        for _ in range(self.count(n_today, MOVE_CORRECTION_RATE)):
            if not self.known_moves:
                break
            mid = rng.choice(self.known_moves)
            kind, qty = self.moves[mid]
            if kind == "receipt":  # more stock: never pushes closing on-hand negative
                new_qty = qty + 1 + rng.randrange(10)
            elif kind == "shipment" and qty > 1:  # fewer units shipped
                new_qty = max(1, qty - 1 - rng.randrange(5))
            else:
                continue
            self.b.ev_inventory_movement_corrected(day, mid, new_qty)
            self.moves[mid][1] = new_qty
