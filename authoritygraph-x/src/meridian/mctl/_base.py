"""What every `mctl` command shares: the data root, the evidence, replica tables over time, and bounded output.

The data root (`--data`, else `MCTL_DATA`, else `/app/data`) holds `incident/` (snapshot, evidence, replay),
`scenarios/public/` (P1, P2, forward), and `controller_original/` (the controller as shipped, for `code:` refs).
Nothing here writes under it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from bisect import bisect_right
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from meridian.evidence_refs import load_versions, read_database, read_jsonl
from meridian.replicas import TABLES
from meridian.sources import SourceStore

DEFAULT_DATA = "/app/data"
AT_DEFAULT = 1439  # T0: the business phase of tick 1439
DEFAULT_LIMIT = 50
_CELL = 160  # widest table cell; --json prints whole values

# The key fields of each replica table, in key order [PROTO-5].
KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "accounts": ("account_id",),
    "grants": ("subject_id", "action", "resource_id"),
    "obo": ("actor_id", "principal_id", "action", "resource_id"),
    "meta": ("key",),
}
ROW_FIELDS: dict[str, tuple[str, ...]] = {
    "accounts": ("account_id", "subject_id", "enabled"),
    "grants": ("subject_id", "action", "resource_id", "valid_from", "valid_until"),
    "obo": ("actor_id", "principal_id", "action", "resource_id", "valid_from", "valid_until"),
    "meta": ("key", "value"),
}
_OP_TABLE = {
    "replica.put_account": ("accounts", True), "replica.delete_account": ("accounts", False),
    "replica.put_grant": ("grants", True), "replica.delete_grant": ("grants", False),
    "replica.put_obo": ("obo", True), "replica.delete_obo": ("obo", False),
    "replica.put_meta": ("meta", True),
}  # fmt: skip


class UsageError(Exception):
    """A command cannot run as asked; the message says why."""


def dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


# --- the data root ---------------------------------------------------------------------------------------------


class Data:
    """Lazy, cached, read-only views of the data root."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.incident = self.root / "incident"
        self.evidence_dir = self.incident / "evidence"
        self.snapshot_dir = self.incident / "snapshot"
        self.history_file = self.incident / "replay" / "history.json"
        self.public = self.root / "scenarios" / "public"
        self.original_controller = self.root / "controller_original"
        self._cache: dict[str, Any] = {}

    def _need(self, path: Path) -> Path:
        if not path.exists():
            raise UsageError(f"{path} does not exist (is the data root right? use --data DIR or MCTL_DATA)")
        return path

    def evidence(self, name: str) -> list[dict[str, Any]]:
        """The records of `evidence/<name>.jsonl`, in file order."""
        key = f"evidence:{name}"
        if key not in self._cache:
            self._cache[key] = read_jsonl(self._need(self.evidence_dir / f"{name}.jsonl"))
        return self._cache[key]

    def versions(self) -> list[dict[str, Any]]:
        if "versions" not in self._cache:
            self._cache["versions"] = load_versions(self._need(self.snapshot_dir))
        return self._cache["versions"]

    def store(self) -> SourceStore:
        if "store" not in self._cache:
            store = SourceStore()
            store.load_versions([dict(v) for v in self.versions()])
            self._cache["store"] = store
        return self._cache["store"]

    def history(self) -> dict[str, Any]:
        """The incident history as a scenario (`replay/history.json`)."""
        if "history" not in self._cache:
            self._cache["history"] = json.loads(self._need(self.history_file).read_text(encoding="utf-8"))
        return self._cache["history"]

    def replica_log(self) -> ReplicaLog:
        if "replica_log" not in self._cache:
            self._cache["replica_log"] = ReplicaLog(self.evidence("replica_changes"))
        return self._cache["replica_log"]

    def available(self, replica: str, tick: int) -> bool:
        """Whether `replica` was available at `tick` in the incident history (its outages)."""
        return not any(
            o["replica"] == replica and o["start"] <= tick < o["end"] for o in self.history().get("outages", [])
        )


def data_root(args: argparse.Namespace) -> Data:
    root = getattr(args, "data", None) or getattr(args, "data_top", None) or os.environ.get("MCTL_DATA") or DEFAULT_DATA
    return Data(Path(root))


# --- replica tables over time ----------------------------------------------------------------------------------

Tables = dict[str, dict[tuple, tuple[dict[str, Any], Any]]]  # table -> key -> (row, ref of the last write)


def row_key(table: str, row: dict[str, Any]) -> tuple:
    return tuple(row[name] for name in KEY_FIELDS[table])


class ReplicaLog:
    """Each replica's tables at any tick, from an ordered list of applied replica changes (and initial rows).

    The tables at tick `t` are those at the business phase of `t`: every change of tick `t` and before applied,
    in change order. Each row carries the ref of the change that last wrote it (`chg:<n>`); `ref_prefix` names
    the refs of a replay's changes, which are not incident evidence.
    """

    def __init__(self, changes: Iterable[dict[str, Any]], initial: dict[str, Tables] | None = None,
                 ref_prefix: str = "chg") -> None:  # fmt: skip
        self.ref_prefix = ref_prefix
        self.initial = initial or {}
        self.by_replica: dict[str, list[dict[str, Any]]] = {}
        for change in sorted(changes, key=lambda c: c["chg"]):
            self.by_replica.setdefault(change["replica"], []).append(change)
        self._ticks = {replica: [c["tick"] for c in items] for replica, items in self.by_replica.items()}

    def changes(self, replica: str) -> list[dict[str, Any]]:
        return self.by_replica.get(replica, [])

    def tables_at(self, replica: str, tick: int) -> Tables:
        tables: Tables = {table: dict(rows) for table, rows in self.initial.get(replica, {}).items()}
        for table in TABLES:
            tables.setdefault(table, {})
        items = self.by_replica.get(replica, [])
        for change in items[: bisect_right(self._ticks.get(replica, []), tick)]:
            apply_change(tables, change, f"{self.ref_prefix}:{change['chg']}")
        return tables


def apply_change(tables: Tables, change: dict[str, Any], ref: Any) -> None:
    """Apply one applied replica command to `tables` [PROTO-5]."""
    table, put = _OP_TABLE[change["op"]]
    args = change["args"]
    if table == "meta":
        tables["meta"][(args["key"],)] = ({"key": args["key"], "value": args["value"]}, ref)
        return
    key = tuple(args[name] for name in KEY_FIELDS[table])
    if put:
        tables[table][key] = ({name: args[name] for name in ROW_FIELDS[table]}, ref)
    else:
        tables[table].pop(key, None)


def snapshot_tables(snapshot_file: Path) -> dict[str, Tables]:
    """Every replica's tables as stored in a snapshot (`state.sqlite`), with no refs."""
    connection = read_database(snapshot_file)
    out: dict[str, Tables] = {}
    try:
        for table, sql_table in (("accounts", "replica_accounts"), ("grants", "replica_grants"),
                                 ("obo", "replica_obo"), ("meta", "replica_meta")):  # fmt: skip
            fields = ROW_FIELDS[table]
            query = f"SELECT replica, {', '.join(fields)} FROM {sql_table} ORDER BY rowid"  # noqa: S608 (fixed names)
            for replica, *values in connection.execute(query):
                row = dict(zip(fields, values, strict=True))
                if table == "accounts":
                    row["enabled"] = bool(row["enabled"])
                out.setdefault(replica, {t: {} for t in TABLES})[table][row_key(table, row)] = (row, None)
    finally:
        connection.close()
    return out


def snapshot_file(directory: Path) -> Path:
    """The `state.sqlite` a `--snapshot DIR` names: `DIR/state.sqlite`, else `DIR/snapshot/` or `DIR/final/`."""
    directory = Path(directory)
    for candidate in (directory / "state.sqlite", directory / "snapshot" / "state.sqlite",
                      directory / "final" / "state.sqlite"):  # fmt: skip
        if candidate.is_file():
            return candidate
    raise UsageError(f"no state.sqlite in {directory}")


class ReplaySnapshot:
    """A `--snapshot DIR` (normally the output of `mctl history replay`): its final tables, and its tables at any
    tick when the directory holds the replay's change log (`replica_changes.jsonl`)."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.file = snapshot_file(self.directory)
        changes = self.directory / "replica_changes.jsonl"
        self.log = ReplicaLog(read_jsonl(changes), ref_prefix="replay-chg") if changes.is_file() else None
        self._final: dict[str, Tables] | None = None

    def tables_at(self, replica: str, tick: int | None) -> Tables:
        if tick is not None and self.log is not None:
            return self.log.tables_at(replica, tick)
        if tick is not None and tick != AT_DEFAULT:
            raise UsageError(f"{self.directory} has no replica_changes.jsonl, so only its final state is known")
        if self._final is None:
            self._final = snapshot_tables(self.file)
        return self._final.get(replica, {t: {} for t in TABLES})


# --- arguments ---------------------------------------------------------------------------------------------------


def replica_arg(value: str) -> str:
    from meridian.constants import REPLICAS

    if value not in REPLICAS:
        raise argparse.ArgumentTypeError(f"{value!r} is not a replica (<app>/<region>, for example finance/eu)")
    return value


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def non_negative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be at least 0")
    return number


def common(parser: argparse.ArgumentParser, *, listing: bool = True) -> argparse.ArgumentParser:
    """Add the flags every command has (`--data`) and every listing has (`--limit`, `--offset`, `--json`)."""
    parser.add_argument("--data", metavar="DIR", help="data root (default: $MCTL_DATA, else /app/data)")
    if listing:
        parser.add_argument("--limit", type=positive, default=DEFAULT_LIMIT, metavar="N",
                            help=f"print at most N rows (default {DEFAULT_LIMIT})")  # fmt: skip
        parser.add_argument("--offset", type=non_negative, default=0, metavar="N", help="skip the first N rows")
        parser.add_argument("--json", action="store_true", help="print one JSON object per row")
    else:
        parser.add_argument("--json", action="store_true", help="print the result as JSON")
    return parser


def in_range(tick: int, start: int | None, end: int | None) -> bool:
    """`start <= tick <= end`, either bound optional (both inclusive)."""
    return (start is None or tick >= start) and (end is None or tick <= end)


# --- output ------------------------------------------------------------------------------------------------------


def _cell(value: Any) -> tuple[str, bool]:
    if value is None:
        text = "-"
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, str | int | float):
        text = str(value)
    else:
        text = dumps(value)
    text = text.replace("\n", " ")
    if len(text) > _CELL:
        return text[: _CELL - 3] + "...", True
    return text, False


def emit(args: argparse.Namespace, rows: list[dict[str, Any]], columns: list[str], out=None) -> int:
    """Print one page of `rows` (`--offset`, `--limit`) as a table or as JSON lines, then how many matched.

    Every row has a `ref` (its evidence ref, or null when it has none). The last line counts every matching row;
    in `--json` mode it is the object `{"summary": {...}}`.
    """
    out = out or sys.stdout
    total = len(rows)
    page = rows[args.offset : args.offset + args.limit]
    if args.json:
        for row in page:
            out.write(dumps(row) + "\n")
        out.write(dumps({"summary": {"matched": total, "offset": args.offset, "shown": len(page)}}) + "\n")
        return 0
    cells = [[_cell(row.get(column)) for column in columns] for row in page]
    truncated = any(cut for line in cells for _, cut in line)
    widths = [max([len(column)] + [len(line[i][0]) for line in cells]) for i, column in enumerate(columns)]
    if page:
        out.write("  ".join(column.ljust(widths[i]) for i, column in enumerate(columns)).rstrip() + "\n")
        for line in cells:
            out.write("  ".join(text.ljust(widths[i]) for i, (text, _) in enumerate(line)).rstrip() + "\n")
    shown = f"rows {args.offset + 1}-{args.offset + len(page)}" if page else "no rows"
    note = "; long cells are cut, --json prints them whole" if truncated else ""
    more = "; use --offset and --limit for the rest" if args.offset + len(page) < total else ""
    out.write(f"{total} {'row' if total == 1 else 'rows'} matched, showing {shown}{more}{note}\n")
    return 0


def emit_object(args: argparse.Namespace, obj: dict[str, Any], lines: list[str], out=None) -> None:
    """Print a non-listing result: the object in `--json` mode, else the text lines."""
    out = out or sys.stdout
    if args.json:
        out.write(dumps(obj) + "\n")
    else:
        for line in lines:
            out.write(line + "\n")
