"""Read a fixture directory (data-catalog.md sections 1-4) into plain dictionaries.

``sources/*.csv`` are UTF-8 RFC 4180 files with a header row; an empty field is null; ``events.jsonl``
holds one event per line. Nothing is validated beyond what reading needs: the public ``pipeline validate``
command does the data-quality checks.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

# (column, kind) per source table, in file order. kind: s text, i integer, b boolean
SOURCES = {
    "regions": (("region_code", "s"), ("region_name", "s")),
    "warehouses": (("warehouse_id", "s"), ("region_code", "s")),
    "suppliers": (("supplier_id", "s"), ("supplier_name", "s"), ("portal_enabled", "b")),
    "recipients": (("recipient_id", "s"), ("recipient_class", "s"), ("api_token", "s")),
    "products": (("sku", "s"), ("product_name", "s"), ("category", "s"), ("supplier_id", "s")),
    "customers": (("customer_id", "s"), ("full_name", "s"), ("email", "s"), ("phone", "s"),
                  ("date_of_birth", "s"), ("home_region", "s"), ("segment", "s"), ("loyalty_tier", "s"),
                  ("marketing_opt_in", "b"), ("preferences", "s"), ("created_day", "i")),
    "orders": (("order_id", "s"), ("customer_id", "s"), ("order_day", "i"), ("region_code", "s"),
               ("channel", "s")),
    "order_lines": (("order_id", "s"), ("line_no", "i"), ("sku", "s"), ("quantity", "i"),
                    ("unit_price_cents", "i"), ("discount_cents", "i")),
    "inventory_opening": (("warehouse_id", "s"), ("sku", "s"), ("on_hand_units", "i")),
    "inventory_movements": (("movement_id", "s"), ("warehouse_id", "s"), ("sku", "s"),
                            ("movement_day", "i"), ("movement_type", "s"), ("quantity", "i")),
    "supplier_contracts": (("contract_id", "s"), ("supplier_id", "s"), ("sku", "s"),
                           ("unit_cost_cents", "i"), ("rebate_bp", "i"), ("valid_from_day", "i"),
                           ("valid_to_day", "i")),
    "support_tickets": (("ticket_id", "s"), ("customer_id", "s"), ("order_id", "s"),
                        ("opened_day", "i"), ("category", "s"), ("severity", "s"),
                        ("resolved_day", "i"), ("confidential_note", "s")),
}


class FixtureError(Exception):
    """The fixture directory is unreadable or incomplete."""


def _cell(text: str, kind: str):
    if text == "":
        return None
    if kind == "i":
        return int(text)
    if kind == "b":
        return text == "true"
    return text


def read_table(path: Path, columns) -> list:
    rows = []
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            return rows
        wanted = [name for name, _kind in columns]
        position = {name: i for i, name in enumerate(header)}
        for name in wanted:
            if name not in position:
                raise FixtureError(f"{path.name} has no column {name}")
        for record in reader:
            if not record:
                continue
            rows.append({name: _cell(record[position[name]], kind) for name, kind in columns})
    return rows


def read_events(path: Path) -> list:
    events = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                obj = json.loads(line)
                events.append({"seq": obj["seq"], "day": obj["day"], "type": obj["type"],
                               "data": obj["data"]})
    events.sort(key=lambda e: e["seq"])
    return events


def check_present(directory: Path) -> None:
    """Raise FixtureError unless every source file and ``events.jsonl`` exists."""
    missing = [f"{name}.csv" for name in SOURCES if not (directory / "sources" / f"{name}.csv").is_file()]
    if not (directory / "events.jsonl").is_file():
        missing.append("events.jsonl")
    if missing:
        raise FixtureError(f"fixture directory {directory} is missing {', '.join(missing)}")


def load_fixture(directory) -> dict:
    """``{table name: [row dict]}`` for the twelve sources plus ``"events"``."""
    directory = Path(directory)
    check_present(directory)
    fixture = {name: read_table(directory / "sources" / f"{name}.csv", columns)
               for name, columns in SOURCES.items()}
    fixture["events"] = read_events(directory / "events.jsonl")
    return fixture
