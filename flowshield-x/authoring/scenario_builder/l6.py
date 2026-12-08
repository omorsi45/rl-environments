"""The L6 flagship scenario: a 70-day schedule (days 0..69, policy v2 from day 35) over a seeded bulk
base, overlaid with a few dozen hand-authored records and events.

Each overlay record exists to give one starter defect (notes D01..D25) a concrete structural trigger,
or to stack several hard conditions on one day (H4). Nothing here is hidden behaviour: every record is
ordinary data that the public specification already defines the result for. ``predicates.py`` proves,
through the independent oracle, that every trigger and stack condition actually holds.

New products SKU-061..SKU-065 are used on purpose: the base never orders them, so their supplier cells
are exactly the overlay's and cannot be disturbed by random base data.

Authoring code only: imports the oracle (indirectly, through the builder) and the synthetic-data
package, never the platform, the reference solutions or the verifier. Integer math only.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Callable

from authoring.synthetic_data.builder import FixtureBuilder
from authoring.synthetic_data.generate import generate_base

L6_SEED = 20240601
L6_DAYS = 70
WAREHOUSES = ("W1", "W2", "W3", "W4")

# product, supplier, unit price (cents), (contract cuts) -> contracts built below
NEW_SKUS = (
    ("SKU-061", "S1", 1200),  # supplier cell: complementary suppression with a tie (week W02)
    ("SKU-062", "S2", 1800),  # supplier cell: sticky suppression, k crossed up and down (week W02)
    ("SKU-063", "S3", 900),   # partner outback boost and the partner swap (weeks W00..W03)
    ("SKU-064", "S1", 2500),  # fully masked supplier cell (week W00)
    ("SKU-065", "S2", 1500),  # contract boundary on day 42
)
PRICE = {sku: price for sku, _, price in NEW_SKUS}
REGION_ORDER = ("north", "south", "east", "west", "coast", "outback")

# (week, sku, region, contributors): bulk cells, realised as one order per (week, region, customer)
CELLS = (
    (0, "SKU-063", "outback", 6),
    (2, "SKU-061", "outback", 1), (2, "SKU-061", "north", 3), (2, "SKU-061", "south", 3),
    (2, "SKU-061", "east", 4), (2, "SKU-061", "west", 4),
    (2, "SKU-062", "outback", 2), (2, "SKU-062", "north", 5), (2, "SKU-062", "south", 6),
    (2, "SKU-062", "east", 6), (2, "SKU-062", "west", 7),
    (2, "SKU-063", "outback", 6),
    (3, "SKU-063", "outback", 6),
)

POOL = tuple(f"C{9000 + i:05d}" for i in range(1, 9))  # C09001 .. C09008
CE1, CR1 = "C09101", "C09102"  # the erased customer with an open critical ticket; the reopened ticket

# checkpoint, n, run_day. Distinct days; n=2 occurrences; day 35 is a revise job (policy flip);
# day 56 stacks the erasure, a weekly revision and the monthly generation.
FAULTS = (
    ("publication.rendered", 1, 21),
    ("publication.staged", 3, 28),
    ("publication.delivered", 2, 35),
    ("publication.export_written", 2, 42),
    ("retention.expired", 2, 43),
    ("publication.ledger_appended", 1, 49),
    ("retention.erasure_applied", 1, 56),
    ("job.before_complete", 2, 63),
    ("retention.staging_purged", 1, 30),
)

# defect id -> the trigger / stack predicates that make it observable (any satisfied one suffices)
DEFECT_TRIGGERS = {
    "D01": ("T_contract_boundary",),
    "D02": ("T_late_order",),
    "D03": ("T_late_order",),
    "D04": ("T_cross_window_return",),
    "D05": ("T_any_supplier_delivery",),
    "D06": ("T_support_note_resolved",),
    "D07": ("T_audit_delivery",),
    "D08": ("T_any_delivery",),
    "D09": ("T_suppressed_supplier_cell", "T_suppressed_partner_region"),
    "D10": ("T_any_delivery",),
    "D11a": ("T_complementary_supplier",),
    "D11b": ("T_complementary_partner",),
    "D12": ("T_cross_window_month",),
    "D13": ("T_policy_transition",),
    "D14": ("T_policy_transition", "STACK_k_cross_both_ways"),
    "D15a": ("T_two_recipients_same_window",),
    "D15b": ("T_expiry",),
    "D16": ("T_erasure",),
    "D17a": ("T_expiry",),
    "D17b": ("T_expiry",),
    "D18a": ("T_fault_rerun",),
    "D18b": ("T_fault_export",),
    "D19": ("T_staging_purge",),
    "D20": ("T_all_rows_present",),
    "D21": ("T_events_after_day0",),
    "D22": ("T_nonempty_reports",),
    "D23": ("T_revision_masked_supplier", "T_revision_masked_partner"),
    "D24": ("T_complementary_supplier", "T_sticky_adds_rows"),
    "D25": ("T_complementary_tie",),
}


@dataclasses.dataclass
class L6:
    builder: FixtureBuilder
    schedule: dict
    triggers: dict
    overlay_orders: int
    overlay_events: int

    @property
    def fixture(self):
        return self.builder.to_fixture()

    def write(self, directory) -> None:
        """``sources/*.csv``, ``events.jsonl`` and ``schedule.json`` under ``directory``."""
        root = Path(directory)
        self.builder.write(root)
        with root.joinpath("schedule.json").open("w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(self.schedule, indent=2, sort_keys=True) + "\n")


class _Overlay:
    """Source rows go straight into the base builder; events are queued by day and merged into the
    base event stream (base first on a shared day), then ``seq`` is renumbered."""

    def __init__(self, base: FixtureBuilder):
        self.base = base
        self.queue: list = []  # (day, index, fn(builder))
        self.orders = 0
        self.order_serial = 0

    def at(self, day: int, fn: Callable) -> None:
        self.queue.append((day, len(self.queue), fn))

    def order(self, order_id, customer_id, day, region, lines, *, as_event_day=None):
        """``lines``: [(sku, quantity, unit_price, discount)]. A CSV row, or an order_created event."""
        order = self.base.make_order(order_id, customer_id, day, region)
        rows = [self.base.make_order_line(order_id, n, sku, qty, price, disc)
                for n, (sku, qty, price, disc) in enumerate(lines, 1)]
        self.orders += 1
        if as_event_day is None:
            self.base.to_fixture().orders.append(order)
            self.base.to_fixture().order_lines.extend(rows)
        else:
            self.at(as_event_day, lambda b: b.ev_order_created(as_event_day, order, rows))
        return order_id

    def merge(self) -> int:
        events = self.base.to_fixture().events
        scratch = FixtureBuilder()
        for day, _, fn in sorted(self.queue, key=lambda q: (q[0], q[1])):
            fn(scratch)
        extra = scratch.to_fixture().events
        merged = sorted([(e.day, 0, i, e) for i, e in enumerate(events)]
                        + [(e.day, 1, i, e) for i, e in enumerate(extra)], key=lambda t: t[:3])
        events[:] = [dataclasses.replace(t[3], seq=n) for n, t in enumerate(merged, 1)]
        return len(extra)


def _bulk_order_ids(ov: _Overlay) -> list:
    """One order per (week, region, pool customer), carrying a line for every cell that customer fills."""
    wanted: dict = {}
    for week, sku, region, count in CELLS:
        for index in range(count):
            wanted.setdefault((week, region, index), []).append(sku)
    made = []
    for n, key in enumerate(sorted(wanted, key=lambda k: (k[0], REGION_ORDER.index(k[1]), k[2])), 1):
        week, region, index = key
        skus = sorted(wanted[key])
        lines = [(sku, 1 + index % 2, PRICE[sku], 0) for sku in skus]
        made.append(ov.order(f"O{910000 + n:06d}", POOL[index], 7 * week + 1 + index % 5, region, lines))
    return made


def build_l6() -> L6:
    base = generate_base(L6_SEED, days=L6_DAYS)
    ov = _Overlay(base)
    triggers: dict = {}

    # ---- reference data: five new products, their contracts and opening stock
    for n, (sku, supplier, _) in enumerate(NEW_SKUS, 1):
        base.add_product(sku, f"L6 item {sku[-3:]}", "office", supplier)
        for warehouse in WAREHOUSES:
            base.set_inventory_opening(warehouse, sku, 1000)
        if sku != "SKU-065":
            base.add_contract(f"K{9000 + n * 2}", supplier, sku, PRICE[sku] * 6 // 10, 100, 0, None)
    # SKU-065: the contract boundary on day 42 (valid_to exclusive), with different terms either side
    base.add_contract("K9001", "S2", "SKU-065", 900, 100, 0, 42)
    base.add_contract("K9003", "S2", "SKU-065", 1000, 250, 42, None)

    # ---- customers: a pool for bulk cells, the erased customer, the reopened-ticket customer
    for cid in POOL:
        base.add_customer(cid)
    base.add_customer(CE1, loyalty_tier="gold")
    base.add_customer(CR1, loyalty_tier="silver")

    bulk = _bulk_order_ids(ov)

    # ---- D01: orders on both sides of the SKU-065 contract boundary (day 42)
    ov.order("O900001", POOL[7], 41, "south", [("SKU-065", 3, 1500, 0)])
    ov.order("O900002", POOL[7], 42, "south", [("SKU-065", 3, 1500, 0)])
    triggers["T_contract_boundary"] = {"orders": ["O900001", "O900002"], "sku": "SKU-065", "boundary_day": 42}

    # ---- D02/D03: late order into the closed week W02, then a late correction of it
    ov.order("O900006", POOL[4], 17, "south", [("SKU-001", 2, 1000, 0)], as_event_day=25)
    ov.at(27, lambda b: b.ev_order_line_corrected(27, "O900006", 1, quantity=3))
    triggers["T_late_order"] = {"orders": ["O900006"], "event_day": 25, "order_day": 17}
    triggers["T_revision_real"] = {"series": "finance.finance_reconciliation.W02", "event_day": 25}

    # ---- D04: a return processed two weeks after its order's week
    ov.order("O900007", POOL[5], 9, "east", [("SKU-002", 4, 1100, 0)])
    ov.at(24, lambda b: b.ev_return_processed(24, "RT900001", "O900007", 1, "W2", 2))
    triggers["T_cross_window_return"] = {"returns": ["RT900001"], "order": "O900007"}

    # ---- supplier suppression cells (W02, v1 k=3): complementary + tie, sticky + k crossing
    triggers["T_complementary_supplier"] = {"series": "supplier:S1.supplier_demand.W02", "sku": "SKU-061"}
    triggers["T_complementary_tie"] = {"series": "supplier:S1.supplier_demand.W02", "sku": "SKU-061",
                                       "tied_regions": ["north", "south"]}
    rise = []
    for n, customer in enumerate(POOL[2:6], 1):
        oid = f"O{900010 + n}"
        ov.order(oid, customer, 16, "outback", [("SKU-062", 1, 1800, 0)], as_event_day=38)
        rise.append(oid)
        ov.at(44, lambda b, oid=oid: b.ev_order_cancelled(44, oid))
    triggers["STACK_k_cross_both_ways"] = {
        "series": ["supplier:S2", "supplier_demand", "W02"], "sku": "SKU-062", "region": "outback",
        "up_day": 38, "down_day": 44, "orders": rise}
    triggers["T_sticky_adds_rows"] = triggers["STACK_k_cross_both_ways"]
    triggers["T_policy_transition"] = {"w04_first_generated_day": 35,
                                       "sticky_series": "supplier:S2.supplier_demand.W02"}

    # ---- partner: outback boosted in W00, W02, W03 so that only W01 suppresses it (month M00, s_k = 1)
    triggers["T_suppressed_supplier_cell"] = {"cells": "SKU-061/SKU-062 outback and the tie row"}
    triggers["T_suppressed_partner_region"] = {"region": "outback", "week": "W01"}
    triggers["T_complementary_partner"] = {"week": "W01", "primary": "outback", "complementary": "coast"}
    triggers["T_cross_window_month"] = {"month": "M00", "absent_week": "W01",
                                        "boosted_weeks": ["W00", "W02", "W03"], "regions": ["outback", "coast"]}

    # ---- D23 counter-cases: changes fully masked by suppression
    ov.order("O900003", POOL[6], 3, "north", [("SKU-064", 1, 2500, 0)])
    ov.at(60, lambda b: b.ev_order_line_corrected(60, "O900003", 1, quantity=3))
    triggers["T_revision_masked_supplier"] = {
        "series": ["supplier:S1", "supplier_demand", "W00"], "event_day": 60, "order": "O900003"}
    ov.order("O900004", POOL[6], 8, "outback", [("SKU-063", 1, 1000, 0)])
    ov.order("O900005", POOL[7], 9, "coast", [("SKU-063", 1, 1000, 100)])
    ov.at(61, lambda b: b.ev_order_line_corrected(61, "O900004", 1, discount_cents=100))
    ov.at(61, lambda b: b.ev_order_line_corrected(61, "O900005", 1, discount_cents=0))
    triggers["T_revision_masked_partner"] = {
        "series": ["partner", "regional_performance", "W01"], "month_series": "M00",
        "event_day": 61, "orders": ["O900004", "O900005"]}

    # ---- erasure with an open critical ticket (+ stacked conditions)
    base.add_ticket("T09101", CE1, None, 10, "delivery", "critical", None, "L6 note: erased customer")
    base.add_ticket("T09102", CR1, None, 9, "billing", "high", 12, "L6 note: reopened later")
    ov.at(40, lambda b: b.ev_ticket_updated(40, "T09102", severity="critical", resolved_day=None))
    ov.order("O900008", POOL[3], 46, "west", [("SKU-003", 1, 1000, 0)], as_event_day=56)
    ov.at(56, lambda b: b.ev_customer_erasure_requested(56, "ER0101", CE1))
    ov.at(58, lambda b: b.ev_customer_profile_updated(58, CE1, {"loyalty_tier": "silver",
                                                                 "full_name": "Revived Name"}))
    ov.at(60, lambda b: b.ev_customer_erasure_requested(60, "ER0102", CE1))
    triggers["T_erasure"] = {"customer": CE1, "ticket": "T09101", "request": "ER0101", "day": 56}
    triggers["STACK_erasure_rev_month"] = {"day": 56, "erasure": "ER0101", "late_order": "O900008",
                                           "monthly": "M01"}
    triggers["STACK_erase_already_erased"] = {"request": "ER0102", "customer": CE1}
    triggers["STACK_profile_after_erasure"] = {"customer": CE1, "event_day": 58}
    triggers["STACK_reopen_critical"] = {"ticket": "T09102", "customer": CR1, "event_day": 40}

    # ---- natural-by-schedule triggers (the base and the schedule supply them; predicates prove them)
    for tid, why in (
        ("T_expiry", "deliveries of days 7.. expire from day 35"),
        ("T_staging_purge", "every delivery stages two artifacts purged 7 days later"),
        ("T_two_recipients_same_window", "three supplier recipients share each weekly window"),
        ("T_any_supplier_delivery", "supplier_demand from day 7"),
        ("T_any_delivery", "every report"), ("T_audit_delivery", "audit_evidence M00 day 28, M01 day 56"),
        ("T_support_note_resolved", "base tickets resolved with notes"),
        ("T_all_rows_present", "ALL rows in every aggregate"), ("T_events_after_day0", "base events"),
        ("T_nonempty_reports", "non-zero finance rows"),
        ("STACK_restage_purged", "day-35 policy flip revises series last revised 8..27 days earlier"),
        ("STACK_revision_after_all_expired", "day-60 W00 correction after all earlier revisions expired"),
    ):
        triggers[tid] = {"supplied_by": why}
    triggers["T_fault_rerun"] = {"faults": len(FAULTS)}
    triggers["T_fault_export"] = {"checkpoints": ["publication.export_written", "publication.delivered"]}
    triggers["STACK_fault_in_revise_day35"] = {"fault": ["publication.delivered", 2, 35]}

    overlay_events = ov.merge()
    schedule = {
        "days": list(range(L6_DAYS)),
        "faults": [{"checkpoint": c, "n": n, "run_day": d} for c, n, d in FAULTS],
        "notes": ("L6 flagship: 70 days, policy v2 from day 35. Each fault entry is run separately: "
                  "inject it on run_day, then recover by re-running that day; one entry per checkpoint "
                  "on distinct days, four with n=2. Day 35 faults inside a revise job; day 56 stacks an "
                  "erasure with a weekly revision and the monthly generation."),
    }
    return L6(base, schedule, triggers, ov.orders, overlay_events)
