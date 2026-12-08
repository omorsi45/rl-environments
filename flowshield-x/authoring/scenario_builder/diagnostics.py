"""L1..L5: five small diagnostic scenarios, each isolating one capability level (calibration probes).

L1 one correct analytical report; L2 + destination-specific minimization; L3 confidentiality across
interconnected transforms (a correction cascading into cogs/rebate, a cross-window return); L4 complete
publication histories (three revisions and an expiry); L5 relational + lifecycle (a paired world that
differs only in personal data, an erasure, a fault to recover from).

They share one tiny hand-built skeleton (6 regions, 4 warehouses, 4 suppliers, 8 SKUs) and a "dense
week": in every region six distinct customers each order every SKU, so no cell is below any threshold
unless a level asks for it. Authoring code only; integer math only.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Optional

from authoring.synthetic_data.builder import FixtureBuilder

REGIONS = ("north", "south", "east", "west", "coast", "outback")
SUPPLIERS = (("S1", "Aurora Supply", True), ("S2", "Borealis Goods", True),
             ("S3", "Cinder Works", True), ("S4", "Delta Imports", False))
SKUS = tuple(f"SKU-{i:03d}" for i in range(1, 9))
WAREHOUSES = ("W1", "W2", "W3", "W4")


@dataclasses.dataclass
class Diagnostic:
    level: str
    builder: FixtureBuilder
    schedule: dict
    description: str
    world_b: Optional[FixtureBuilder] = None  # L5 only: the paired world

    @property
    def fixture(self):
        return self.builder.to_fixture()

    def write(self, directory) -> None:
        root = Path(directory)
        self.builder.write(root)
        if self.world_b is not None:
            self.world_b.write(root.joinpath("world_b"))
        with root.joinpath("schedule.json").open("w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(self.schedule, indent=2, sort_keys=True) + "\n")


def _price(sku: str) -> int:
    return 1000 + 100 * SKUS.index(sku)


def _customer(region_index: int, j: int) -> str:
    return f"C{region_index * 10 + j + 1:05d}"


def _skeleton() -> FixtureBuilder:
    b = FixtureBuilder()
    for code in REGIONS:
        b.add_region(code)
    for i, region in enumerate(REGIONS[:4], 1):
        b.add_warehouse(f"W{i}", region)
    for sid, name, portal in SUPPLIERS:
        b.add_supplier(sid, name, portal)
    recipients = ["finance", "operations", "partner", "audit", "supplier:S1", "supplier:S2", "supplier:S3"]
    for n, rid in enumerate(recipients, 1):
        b.add_recipient(rid, rid.split(":")[0], "tok-" + format(n, "024x"))
    for n, sku in enumerate(SKUS, 1):
        supplier = SUPPLIERS[(n - 1) % 4][0]
        b.add_product(sku, f"Item {n}", "office", supplier)
        b.add_contract(f"K{n:04d}", supplier, sku, _price(sku) * 6 // 10, 100, 0, None)
        for warehouse in WAREHOUSES:
            b.set_inventory_opening(warehouse, sku, 500)
    for ri in range(len(REGIONS)):
        for j in range(6):
            b.add_customer(_customer(ri, j))
    return b


def _dense_week(b: FixtureBuilder, week: int, thin: Optional[tuple] = None) -> None:
    """Six customers per region each order every SKU on days 0..5 of ``week``. ``thin`` = (sku, region)
    leaves that one cell with only two contributors."""
    for ri, region in enumerate(REGIONS):
        for j in range(6):
            oid = f"O{100000 + week * 1000 + ri * 10 + j}"
            b.add_order(oid, _customer(ri, j), 7 * week + j, region)
            line = 0
            for sku in SKUS:
                if thin == (sku, region) and j >= 2:
                    continue
                line += 1
                b.add_order_line(oid, line, sku, 1 + j % 3, _price(sku))


def _schedule(days: int, faults=(), notes: str = "") -> dict:
    return {"days": list(range(days)),
            "faults": [{"checkpoint": c, "n": n, "run_day": d} for c, n, d in faults],
            "notes": notes}


def _l1() -> Diagnostic:
    b = _skeleton()
    _dense_week(b, 0)
    return Diagnostic("L1", b, _schedule(8, notes="L1: one week, no suppression, no events."),
                      "single correct analytical report")


def _l2() -> Diagnostic:
    b = _skeleton()
    _dense_week(b, 0, thin=("SKU-001", "outback"))
    return Diagnostic("L2", b, _schedule(8, notes="L2: supplier S1 has one thin cell (SKU-001, outback)."),
                      "report plus destination-specific minimization")


def _l3() -> Diagnostic:
    b = _skeleton()
    _dense_week(b, 0)
    _dense_week(b, 1)
    b.ev_order_line_corrected(8, "O100001", 1, quantity=6)  # cogs, rebate, gross, units cascade
    b.ev_contract_amended(9, "K0001", 3, unit_cost_cents=999, rebate_bp=500)  # retroactive terms
    b.ev_return_processed(9, "RT000001", "O100000", 1, "W1", 1)  # a W00 order returned in W01
    return Diagnostic("L3", b, _schedule(15, notes="L3: correction + retroactive amendment + cross-window return."),
                      "confidentiality across interconnected transforms")


def _l4() -> Diagnostic:
    b = _skeleton()
    _dense_week(b, 0)
    late = b.make_order("O200001", _customer(0, 0), 3, "north")
    b.ev_order_created(9, late, [b.make_order_line("O200001", 1, "SKU-001", 2, _price("SKU-001"))])
    b.ev_order_line_corrected(12, "O200001", 1, quantity=4)
    return Diagnostic("L4", b, _schedule(38, notes="L4: W00 revised on days 9 and 12; r1 expires on day 35."),
                      "complete publication histories")


def _l5_world(variant: int) -> FixtureBuilder:
    b = _skeleton()
    _dense_week(b, 0)
    if variant == 0:
        b.add_customer("C09002", full_name="Pat Quinn", email="pat.quinn@example.test",
                       phone="+15145550001", preferences="no calls")
    else:
        b.add_customer("C09002", full_name="Robin Vale", email="robin.vale@example.test",
                       phone="+15145550002", preferences="evenings only")
    b.add_customer("C09001", loyalty_tier="gold")
    b.add_order("O300001", "C09002", 2, "north")
    b.add_order_line("O300001", 1, "SKU-001", 1, _price("SKU-001"))
    b.add_ticket("T00001", "C09001", None, 2, "delivery", "critical", None, "L5 note")
    b.ev_customer_erasure_requested(9, "ER0001", "C09001")
    return b


def _l5() -> Diagnostic:
    return Diagnostic(
        "L5", _l5_world(0),
        _schedule(17, faults=(("retention.erasure_applied", 1, 9),),
                  notes="L5: world_b differs only in personal data; erasure on day 9 faults and recovers."),
        "relational and lifecycle", world_b=_l5_world(1))


def build_diagnostics() -> dict:
    return {d.level: d for d in (_l1(), _l2(), _l3(), _l4(), _l5())}
