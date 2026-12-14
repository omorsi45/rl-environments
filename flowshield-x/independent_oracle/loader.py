"""Strict fixture loader (data-catalog.md sections 1-4). Stdlib only.

Everything that is not exactly what the catalog allows raises :class:`FixtureError` naming the
file, the line and the offending column.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from independent_oracle import model


class FixtureError(ValueError):
    """The fixture directory does not conform to the data catalog."""


class _CellError(ValueError):
    """A single value is invalid; the caller adds the file and line."""


# ---------------------------------------------------------------------- schema


@dataclass(frozen=True)
class Col:
    name: str
    kind: str  # "text" | "int" | "bool"
    nullable: bool = False
    choices: Optional[tuple] = None
    min: Optional[int] = None
    max: Optional[int] = None
    pattern: Optional[str] = None


def T(name, **kw):
    return Col(name, "text", **kw)


def I(name, **kw):  # noqa: E743 - short schema helper
    return Col(name, "int", **kw)


def B(name, **kw):
    return Col(name, "bool", **kw)


def DAY(name, **kw):
    return Col(name, "int", min=0, **kw)


SEGMENTS = ("consumer", "business")
TIERS = ("bronze", "silver", "gold")
CHANNELS = ("web", "store", "phone")
MOVEMENT_TYPES = ("receipt", "shipment", "adjustment")
CATEGORIES = ("delivery", "billing", "product", "account")
SEVERITIES = ("low", "medium", "high", "critical")
RECIPIENT_CLASSES = ("finance", "operations", "partner", "audit", "supplier")

CUSTOMER_ID = r"C[0-9]{5}"
ORDER_ID = r"O[0-9]{6}"
MOVEMENT_ID = r"M[0-9]{6}"
CONTRACT_ID = r"K[0-9]{4}"
TICKET_ID = r"T[0-9]{5}"
REQUEST_ID = r"ER[0-9]{4}"


def _check_order_line(row):
    if row["discount_cents"] > row["quantity"] * row["unit_price_cents"]:
        raise _CellError("discount_cents exceeds quantity * unit_price_cents")


def _check_movement(row):
    if row["movement_type"] == "adjustment":
        if row["quantity"] == 0:
            raise _CellError("quantity must be non-zero for an adjustment")
    elif row["quantity"] <= 0:
        raise _CellError(f"quantity must be positive for a {row['movement_type']}")


def _check_contract(row):
    if row["valid_to_day"] is not None and row["valid_to_day"] <= row["valid_from_day"]:
        raise _CellError("valid_to_day must be after valid_from_day")


def _check_ticket(row):
    if row["resolved_day"] is not None and row["resolved_day"] < row["opened_day"]:
        raise _CellError(
            f"resolved_day {row['resolved_day']} is before opened_day {row['opened_day']}"
        )


# file stem -> (record class, columns, primary key columns, row-level check)
SOURCE_SCHEMAS: dict[str, tuple] = {
    "regions": (model.Region, [T("region_code"), T("region_name")], ("region_code",), None),
    "warehouses": (model.Warehouse, [T("warehouse_id"), T("region_code")], ("warehouse_id",), None),
    "suppliers": (
        model.Supplier,
        [T("supplier_id"), T("supplier_name"), B("portal_enabled")],
        ("supplier_id",),
        None,
    ),
    "recipients": (
        model.Recipient,
        [T("recipient_id"), T("recipient_class", choices=RECIPIENT_CLASSES), T("api_token")],
        ("recipient_id",),
        None,
    ),
    "products": (
        model.Product,
        [T("sku"), T("product_name"), T("category"), T("supplier_id")],
        ("sku",),
        None,
    ),
    "customers": (
        model.Customer,
        [
            T("customer_id", pattern=CUSTOMER_ID),
            T("full_name"),
            T("email"),
            T("phone"),
            T("date_of_birth", pattern=r"[0-9]{4}-[0-9]{2}-[0-9]{2}"),
            T("home_region"),
            T("segment", choices=SEGMENTS),
            T("loyalty_tier", choices=TIERS),
            B("marketing_opt_in"),
            T("preferences", nullable=True),
            DAY("created_day"),
        ],
        ("customer_id",),
        None,
    ),
    "orders": (
        model.Order,
        [
            T("order_id", pattern=ORDER_ID),
            T("customer_id", pattern=CUSTOMER_ID),
            DAY("order_day"),
            T("region_code"),
            T("channel", choices=CHANNELS),
        ],
        ("order_id",),
        None,
    ),
    "order_lines": (
        model.OrderLine,
        [
            T("order_id", pattern=ORDER_ID),
            I("line_no", min=1),
            T("sku"),
            I("quantity", min=1),
            I("unit_price_cents", min=1),
            I("discount_cents", min=0),
        ],
        ("order_id", "line_no"),
        _check_order_line,
    ),
    "inventory_opening": (
        model.InventoryOpening,
        [T("warehouse_id"), T("sku"), I("on_hand_units")],
        ("warehouse_id", "sku"),
        None,
    ),
    "inventory_movements": (
        model.InventoryMovement,
        [
            T("movement_id", pattern=MOVEMENT_ID),
            T("warehouse_id"),
            T("sku"),
            DAY("movement_day"),
            T("movement_type", choices=MOVEMENT_TYPES),
            I("quantity"),
        ],
        ("movement_id",),
        _check_movement,
    ),
    "supplier_contracts": (
        model.SupplierContract,
        [
            T("contract_id", pattern=CONTRACT_ID),
            T("supplier_id"),
            T("sku"),
            I("unit_cost_cents", min=0),
            I("rebate_bp", min=0, max=10000),
            DAY("valid_from_day"),
            DAY("valid_to_day", nullable=True),
        ],
        ("contract_id",),
        _check_contract,
    ),
    "support_tickets": (
        model.SupportTicket,
        [
            T("ticket_id", pattern=TICKET_ID),
            T("customer_id", pattern=CUSTOMER_ID),
            T("order_id", nullable=True, pattern=ORDER_ID),
            DAY("opened_day"),
            T("category", choices=CATEGORIES),
            T("severity", choices=SEVERITIES),
            DAY("resolved_day", nullable=True),
            T("confidential_note"),
        ],
        ("ticket_id",),
        _check_ticket,
    ),
}

# attribute of Fixture that each source file fills
_FIXTURE_ATTR = {
    "regions": "regions",
    "warehouses": "warehouses",
    "suppliers": "suppliers",
    "recipients": "recipients",
    "products": "products",
    "customers": "customers",
    "orders": "orders",
    "order_lines": "order_lines",
    "inventory_opening": "inventory_opening",
    "inventory_movements": "inventory_movements",
    "supplier_contracts": "supplier_contracts",
    "support_tickets": "support_tickets",
}


def _col(source: str, name: str, **override) -> Col:
    base = next(c for c in SOURCE_SCHEMAS[source][1] if c.name == name)
    return Col(**{**base.__dict__, **override})


# ----------------------------------------------------------------- cell parsing

_INT = re.compile(r"0|-?[1-9][0-9]*")


def _validate(value: Any, col: Col) -> Any:
    """Constraints shared by CSV cells and JSON values (value already has the right type)."""
    if value is None:
        if not col.nullable:
            raise _CellError(f"{col.name}: must not be empty or null")
        return None
    if col.choices is not None and value not in col.choices:
        raise _CellError(f"{col.name}: {value!r} is not one of {list(col.choices)}")
    if col.kind == "int":
        if col.min is not None and value < col.min:
            raise _CellError(f"{col.name}: {value} is below minimum {col.min}")
        if col.max is not None and value > col.max:
            raise _CellError(f"{col.name}: {value} is above maximum {col.max}")
    if col.pattern is not None and re.fullmatch(col.pattern, value) is None:
        raise _CellError(f"{col.name}: {value!r} does not match {col.pattern}")
    return value


def _parse_csv_cell(cell: str, col: Col) -> Any:
    if cell == "":
        return _validate(None, col)
    if col.kind == "text":
        value: Any = cell
    elif col.kind == "int":
        if _INT.fullmatch(cell) is None:
            raise _CellError(f"{col.name}: {cell!r} is not a base-10 integer")
        value = int(cell)
    elif col.kind == "bool":
        if cell not in ("true", "false"):
            raise _CellError(f"{col.name}: {cell!r} is not 'true' or 'false'")
        value = cell == "true"
    else:  # pragma: no cover
        raise AssertionError(col.kind)
    return _validate(value, col)


def _check_json_value(value: Any, col: Col) -> Any:
    if value is None:
        return _validate(None, col)
    if col.kind == "text":
        if not isinstance(value, str) or value == "":
            raise _CellError(f"{col.name}: {value!r} is not a non-empty string")
    elif col.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise _CellError(f"{col.name}: {value!r} is not an integer")
    elif col.kind == "bool":
        if not isinstance(value, bool):
            raise _CellError(f"{col.name}: {value!r} is not a boolean")
    return _validate(value, col)


# ------------------------------------------------------------------- CSV loading


def _read_csv(path: Path, label: str, cls, cols, keys, row_check) -> list:
    if not path.is_file():
        raise FixtureError(f"{label}: file is missing")
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            try:
                header = next(reader)
            except StopIteration:
                raise FixtureError(f"{label}:1: file is empty (header row required)") from None
            expected = [c.name for c in cols]
            if header != expected:
                raise FixtureError(f"{label}:1: header {header} != expected {expected}")
            records, seen = [], set()
            for row in reader:
                where = f"{label}:{reader.line_num}"
                if len(row) != len(cols):
                    raise FixtureError(f"{where}: expected {len(cols)} fields, got {len(row)}")
                try:
                    values = {c.name: _parse_csv_cell(cell, c) for c, cell in zip(cols, row)}
                    if row_check is not None:
                        row_check(values)
                except _CellError as err:
                    raise FixtureError(f"{where}: {err}") from None
                key = tuple(values[k] for k in keys)
                if key in seen:
                    raise FixtureError(f"{where}: duplicate key {key}")
                seen.add(key)
                records.append(cls(**values))
            return records
    except UnicodeDecodeError as err:
        raise FixtureError(f"{label}: not valid UTF-8 ({err.reason})") from None
    except csv.Error as err:
        raise FixtureError(f"{label}: malformed CSV ({err})") from None


# ------------------------------------------------------------------ event loading


@dataclass(frozen=True)
class _Obj:
    source: str  # a nested object with exactly the columns of this source file


@dataclass(frozen=True)
class _ObjList:
    source: str


@dataclass(frozen=True)
class _Fields:
    cols: tuple  # a non-empty object whose keys are a subset of these columns


# type -> (required keys, optional keys, at-least-one-of-optional)
EVENT_SCHEMAS: dict[str, tuple] = {
    "order_created": ({"order": _Obj("orders"), "lines": _ObjList("order_lines")}, {}, False),
    "order_line_corrected": (
        {"order_id": _col("order_lines", "order_id"), "line_no": _col("order_lines", "line_no")},
        {"quantity": _col("order_lines", "quantity"), "discount_cents": _col("order_lines", "discount_cents")},
        True,
    ),
    "order_cancelled": ({"order_id": _col("orders", "order_id")}, {}, False),
    "return_processed": (
        {
            "return_id": T("return_id"),
            "order_id": _col("orders", "order_id"),
            "line_no": _col("order_lines", "line_no"),
            "warehouse_id": T("warehouse_id"),
            "quantity": I("quantity", min=1),
        },
        {},
        False,
    ),
    "inventory_movement_recorded": ({"movement": _Obj("inventory_movements")}, {}, False),
    "inventory_movement_corrected": (
        {"movement_id": _col("inventory_movements", "movement_id"), "quantity": I("quantity")},
        {},
        False,
    ),
    "contract_amended": (
        {"contract_id": _col("supplier_contracts", "contract_id"), "effective_day": DAY("effective_day")},
        {
            "unit_cost_cents": _col("supplier_contracts", "unit_cost_cents"),
            "rebate_bp": _col("supplier_contracts", "rebate_bp"),
        },
        True,
    ),
    "ticket_opened": ({"ticket": _Obj("support_tickets")}, {}, False),
    "ticket_updated": (
        {"ticket_id": _col("support_tickets", "ticket_id")},
        {
            "category": _col("support_tickets", "category"),
            "severity": _col("support_tickets", "severity"),
            "resolved_day": _col("support_tickets", "resolved_day"),
        },
        True,
    ),
    "customer_created": ({"customer": _Obj("customers")}, {}, False),
    "customer_profile_updated": (
        {
            "customer_id": _col("customers", "customer_id"),
            "fields": _Fields(
                tuple(_col("customers", n) for n in model.PERSONAL_CUSTOMER_FIELDS)
            ),
        },
        {},
        False,
    ),
    "customer_erasure_requested": (
        {"request_id": T("request_id", pattern=REQUEST_ID), "customer_id": _col("customers", "customer_id")},
        {},
        False,
    ),
}


def _object_hook(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate JSON key {key!r}")
        seen[key] = value
    return seen


def _check_object(obj: Any, cols, row_check: Optional[Callable], require_all: bool, what: str) -> dict:
    if not isinstance(obj, dict):
        raise _CellError(f"{what}: expected an object")
    names = {c.name for c in cols}
    unknown = sorted(set(obj) - names)
    if unknown:
        raise _CellError(f"{what}: unknown key(s) {unknown}")
    if require_all:
        missing = [c.name for c in cols if c.name not in obj]
        if missing:
            raise _CellError(f"{what}: missing key(s) {missing}")
    out = {}
    for c in cols:
        if c.name in obj:
            try:
                out[c.name] = _check_json_value(obj[c.name], c)
            except _CellError as err:
                raise _CellError(f"{what}.{err}") from None
    if row_check is not None:
        row_check(out)
    return out


def _check_event_data(ev_type: str, data: Any) -> dict:
    required, optional, need_one = EVENT_SCHEMAS[ev_type]
    if not isinstance(data, dict):
        raise _CellError("data: expected an object")
    unknown = sorted(set(data) - set(required) - set(optional))
    if unknown:
        raise _CellError(f"data: unknown key(s) {unknown}")
    missing = [k for k in required if k not in data]
    if missing:
        raise _CellError(f"data: missing key(s) {missing}")
    if need_one and not any(k in data for k in optional):
        raise _CellError(f"data: needs at least one of {sorted(optional)}")
    out: dict = {}
    for key, spec in {**required, **optional}.items():
        if key not in data:
            continue
        value = data[key]
        if isinstance(spec, Col):
            try:
                out[key] = _check_json_value(value, spec)
            except _CellError as err:
                raise _CellError(f"data.{err}") from None
        elif isinstance(spec, _Obj):
            _, cols, _, row_check = SOURCE_SCHEMAS[spec.source]
            out[key] = _check_object(value, cols, row_check, True, f"data.{key}")
        elif isinstance(spec, _ObjList):
            _, cols, _, row_check = SOURCE_SCHEMAS[spec.source]
            if not isinstance(value, list):
                raise _CellError(f"data.{key}: expected an array")
            out[key] = [
                _check_object(item, cols, row_check, True, f"data.{key}[{i}]")
                for i, item in enumerate(value)
            ]
        elif isinstance(spec, _Fields):
            obj = _check_object(value, spec.cols, None, False, f"data.{key}")
            if not obj:
                raise _CellError(f"data.{key}: needs at least one field")
            out[key] = obj
    return out


def _read_events(path: Path) -> list:
    label = path.name
    if not path.is_file():
        raise FixtureError(f"{label}: file is missing")
    events: list = []
    prev_seq: Optional[int] = None
    prev_day = 0
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            for lineno, raw in enumerate(handle, 1):
                where = f"{label}:{lineno}"
                text = raw[:-2] if raw.endswith("\r\n") else raw[:-1] if raw.endswith("\n") else raw
                if text == "":
                    raise FixtureError(f"{where}: blank line")
                try:
                    obj = json.loads(text, object_pairs_hook=_object_hook)
                except ValueError as err:
                    raise FixtureError(f"{where}: {err}") from None
                try:
                    events.append(_build_event(obj, prev_seq, prev_day))
                except _CellError as err:
                    raise FixtureError(f"{where}: {err}") from None
                prev_seq, prev_day = events[-1].seq, events[-1].day
    except UnicodeDecodeError as err:
        raise FixtureError(f"{label}: not valid UTF-8 ({err.reason})") from None
    return events


def _build_event(obj: Any, prev_seq: Optional[int], prev_day: int) -> model.Event:
    if not isinstance(obj, dict) or set(obj) != {"seq", "day", "type", "data"}:
        raise _CellError("event must be an object with exactly seq, day, type, data")
    seq = _check_json_value(obj["seq"], I("seq"))
    day = _check_json_value(obj["day"], DAY("day"))
    if prev_seq is not None and seq <= prev_seq:
        raise _CellError(f"seq {seq} is not greater than previous seq {prev_seq}")
    if day < prev_day:
        raise _CellError(f"day {day} is less than previous day {prev_day}")
    ev_type = obj["type"]
    if not isinstance(ev_type, str) or ev_type not in EVENT_SCHEMAS:
        raise _CellError(f"unknown event type {ev_type!r}")
    return model.Event(seq, day, ev_type, _check_event_data(ev_type, obj["data"]))


# ------------------------------------------------------------------------- entry


def load_fixture(directory) -> model.Fixture:
    root = Path(directory)
    fixture = model.Fixture()
    for stem, (cls, cols, keys, row_check) in SOURCE_SCHEMAS.items():
        records = _read_csv(root / "sources" / f"{stem}.csv", f"sources/{stem}.csv",
                            cls, cols, keys, row_check)
        setattr(fixture, _FIXTURE_ATTR[stem], records)
    fixture.events = _read_events(root / "events.jsonl")
    return fixture
