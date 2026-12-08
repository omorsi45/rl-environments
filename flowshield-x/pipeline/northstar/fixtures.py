"""``northstar fixtures reset``: rebuild ``$NORTHSTAR_HOME`` from ``$NORTHSTAR_HOME/fixture/``."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from typing import Optional

from northstar.config import Layout, layout as default_layout
from northstar import stores

# (table, ((column, DuckDB type), ...)), data-catalog.md section 3; column order is the file order.
SOURCES = (
    ("regions", (("region_code", "VARCHAR"), ("region_name", "VARCHAR"))),
    ("warehouses", (("warehouse_id", "VARCHAR"), ("region_code", "VARCHAR"))),
    ("suppliers", (("supplier_id", "VARCHAR"), ("supplier_name", "VARCHAR"),
                   ("portal_enabled", "BOOLEAN"))),
    ("recipients", (("recipient_id", "VARCHAR"), ("recipient_class", "VARCHAR"),
                    ("api_token", "VARCHAR"))),
    ("products", (("sku", "VARCHAR"), ("product_name", "VARCHAR"), ("category", "VARCHAR"),
                  ("supplier_id", "VARCHAR"))),
    ("customers", (("customer_id", "VARCHAR"), ("full_name", "VARCHAR"), ("email", "VARCHAR"),
                   ("phone", "VARCHAR"), ("date_of_birth", "VARCHAR"), ("home_region", "VARCHAR"),
                   ("segment", "VARCHAR"), ("loyalty_tier", "VARCHAR"),
                   ("marketing_opt_in", "BOOLEAN"), ("preferences", "VARCHAR"),
                   ("created_day", "BIGINT"))),
    ("orders", (("order_id", "VARCHAR"), ("customer_id", "VARCHAR"), ("order_day", "BIGINT"),
                ("region_code", "VARCHAR"), ("channel", "VARCHAR"))),
    ("order_lines", (("order_id", "VARCHAR"), ("line_no", "BIGINT"), ("sku", "VARCHAR"),
                     ("quantity", "BIGINT"), ("unit_price_cents", "BIGINT"),
                     ("discount_cents", "BIGINT"))),
    ("inventory_opening", (("warehouse_id", "VARCHAR"), ("sku", "VARCHAR"),
                           ("on_hand_units", "BIGINT"))),
    ("inventory_movements", (("movement_id", "VARCHAR"), ("warehouse_id", "VARCHAR"),
                             ("sku", "VARCHAR"), ("movement_day", "BIGINT"),
                             ("movement_type", "VARCHAR"), ("quantity", "BIGINT"))),
    ("supplier_contracts", (("contract_id", "VARCHAR"), ("supplier_id", "VARCHAR"),
                            ("sku", "VARCHAR"), ("unit_cost_cents", "BIGINT"),
                            ("rebate_bp", "BIGINT"), ("valid_from_day", "BIGINT"),
                            ("valid_to_day", "BIGINT"))),
    ("support_tickets", (("ticket_id", "VARCHAR"), ("customer_id", "VARCHAR"),
                         ("order_id", "VARCHAR"), ("opened_day", "BIGINT"),
                         ("category", "VARCHAR"), ("severity", "VARCHAR"),
                         ("resolved_day", "BIGINT"), ("confidential_note", "VARCHAR"))),
)

EVENTS_DDL = "CREATE TABLE events (seq BIGINT, day BIGINT, type VARCHAR, data VARCHAR)"


class FixtureMissing(FileNotFoundError):
    """``$NORTHSTAR_HOME/fixture/`` does not hold a fixture (``sources/`` and ``events.jsonl``)."""


def _check_fixture(directory: Path) -> None:
    needed = [directory / "sources" / f"{name}.csv" for name, _ in SOURCES]
    needed.append(directory / "events.jsonl")
    missing = [p.name for p in needed if not p.is_file()]
    if missing:
        raise FixtureMissing(f"fixture directory {directory} is missing {', '.join(missing)}")


def _recipient_ids(directory: Path) -> list:
    with (directory / "sources" / "recipients.csv").open(encoding="utf-8", newline="") as fh:
        return [row["recipient_id"] for row in csv.DictReader(fh)]


def _clear_surfaces(lay: Layout, recipient_ids: list) -> None:
    for tree in (lay.outbox_root, lay.cache_root, lay.shared_root, lay.log_path.parent,
                 lay.ledger_path.parent):
        shutil.rmtree(tree, ignore_errors=True)
    for rid in recipient_ids:
        for directory in lay.recipient_dirs(rid):
            directory.mkdir(parents=True, exist_ok=True)
    lay.log_path.parent.mkdir(parents=True, exist_ok=True)
    lay.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    lay.log_path.write_bytes(b"")
    lay.ledger_path.write_bytes(b"")


def _remove_stores(lay: Layout) -> None:
    for base in (lay.analytics_path, lay.ops_path):
        for suffix in ("", ".wal", "-wal", "-shm", "-journal"):
            Path(str(base) + suffix).unlink(missing_ok=True)


def _load_sources(lay: Layout) -> None:
    con = stores.open_analytics(lay)
    try:
        for name, columns in SOURCES:
            ddl = ", ".join(f"{col} {typ}" for col, typ in columns)
            con.execute(f"CREATE TABLE {name} ({ddl})")
            spec = ", ".join(f"'{col}': '{typ}'" for col, typ in columns)
            con.execute(
                f"INSERT INTO {name} SELECT * FROM read_csv(?, header = true, "
                f"columns = {{{spec}}}, nullstr = '', quote = '\"', escape = '\"', "
                f"auto_detect = false)",
                [str(lay.fixture_dir / "sources" / f"{name}.csv")],
            )
        con.execute(EVENTS_DDL)
        rows = []
        with (lay.fixture_dir / "events.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                obj = json.loads(line)
                rows.append((obj["seq"], obj["day"], obj["type"],
                             json.dumps(obj["data"], ensure_ascii=False, separators=(",", ":"))))
        if rows:  # a world with no events at all (a paired world) leaves the table empty
            con.executemany("INSERT INTO events VALUES (?, ?, ?, ?)", rows)
    finally:
        con.close()


def _seed_ops(lay: Layout) -> None:
    ops = stores.open_ops(lay)
    try:
        stores.create_ops_schema(ops)
        cols = ("customer_id",) + stores.PERSONAL_COLUMNS
        with (lay.fixture_dir / "sources" / "customers.csv").open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                values = [row[c] if row[c] != "" else None for c in cols]
                opt = row["marketing_opt_in"]
                values[cols.index("marketing_opt_in")] = None if opt == "" else (1 if opt == "true" else 0)
                ops.execute(
                    f"INSERT INTO customers ({', '.join(cols)}, erased) "
                    f"VALUES ({', '.join('?' for _ in cols)}, 0)",
                    values,
                )
        ops.commit()
    finally:
        ops.close()


def reset(lay: Optional[Layout] = None) -> None:
    """Reset ``$NORTHSTAR_HOME`` to the initial fixture state. Idempotent.

    Loads the 12 sources into DuckDB, seeds ``ops.db`` (``customers`` from ``customers.csv``, an empty
    ``jobs``) and empties every observation surface. The ``fixture/`` directory is only read.
    """
    lay = lay or default_layout()
    _check_fixture(lay.fixture_dir)  # nothing is destroyed when there is no fixture
    recipients = _recipient_ids(lay.fixture_dir)
    lay.root.mkdir(parents=True, exist_ok=True)
    _remove_stores(lay)
    _clear_surfaces(lay, recipients)
    _load_sources(lay)
    _seed_ops(lay)
