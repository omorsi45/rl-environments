"""`mctl replica show|diff|changes`: replica tables at any tick, rebuilt from the change log, and their differences.

The recorded tables at tick `T` are those at the business phase of `T` (every applied change of tick `T` and
before); the incident history starts with empty replicas. Each row carries the `chg:` ref of the change that
last wrote it. With `--snapshot DIR` the tables come from a replay (`mctl history replay`); its rows are not
incident evidence, so their refs are null and `replay_chg` names the replay's own change.
"""

from __future__ import annotations

import argparse
from typing import Any

from meridian.mctl._base import (
    AT_DEFAULT,
    KEY_FIELDS,
    ROW_FIELDS,
    ReplaySnapshot,
    Tables,
    UsageError,
    common,
    data_root,
    emit,
    in_range,
    replica_arg,
)
from meridian.replicas import TABLES


def _ref_fields(ref: Any) -> dict[str, Any]:
    if isinstance(ref, str) and ref.startswith("replay-chg:"):
        return {"ref": None, "replay_chg": int(ref.split(":")[1])}
    return {"ref": ref}


def _matches(row: dict[str, Any], value: str | None) -> bool:
    return value is None or any(v == value for v in row.values())


def _tables(args: argparse.Namespace, replica: str, tick: int, snapshot: ReplaySnapshot | None) -> Tables:
    if snapshot is not None:
        return snapshot.tables_at(replica, tick)
    return data_root(args).replica_log().tables_at(replica, tick)


def _selected(args: argparse.Namespace) -> tuple[str, ...]:
    return (args.table,) if args.table else TABLES


def cmd_show(args: argparse.Namespace) -> int:
    snapshot = ReplaySnapshot(args.snapshot) if args.snapshot else None
    tables = _tables(args, args.replica, args.at, snapshot)
    rows = []
    for table in _selected(args):
        for key in sorted(tables[table], key=_sortable):
            row, ref = tables[table][key]
            if _matches(row, args.match):
                rows.append({**_ref_fields(ref), "replica": args.replica, "table": table, **row})
    columns = ["ref", *ROW_FIELDS[args.table]] if args.table else ["ref", "table", *_all_fields()]
    if snapshot is not None:
        columns.insert(1, "replay_chg")
    return emit(args, rows, columns)


def _all_fields() -> list[str]:
    seen: list[str] = []
    for table in TABLES:
        for name in ROW_FIELDS[table]:
            if name not in seen:
                seen.append(name)
    return seen


def _sortable(key: tuple) -> tuple:
    return tuple("" if part is None else str(part) for part in key)


def cmd_diff(args: argparse.Namespace) -> int:
    snapshot = ReplaySnapshot(args.snapshot) if args.snapshot else None
    if args.other is not None and args.against_tick is not None:
        raise UsageError("give a second replica or --against-tick, not both")
    if args.other is not None:
        left = _tables(args, args.replica, args.at, snapshot)
        right = _tables(args, args.other, args.at, snapshot)
        sides = (f"{args.replica}@{args.at}", f"{args.other}@{args.at}")
    elif args.against_tick is not None:
        left = _tables(args, args.replica, args.at, snapshot)
        right = _tables(args, args.replica, args.against_tick, snapshot)
        sides = (f"@{args.at}", f"@{args.against_tick}")
    elif snapshot is not None:
        left = _tables(args, args.replica, args.at, None)
        right = snapshot.tables_at(args.replica, args.at)
        sides = ("recorded", "replay")
    else:
        raise UsageError("give a second replica, --against-tick T, or --snapshot DIR")
    rows = []
    for table in _selected(args):
        for key in sorted(set(left[table]) | set(right[table]), key=_sortable):
            a, a_ref = left[table].get(key, (None, None))
            b, b_ref = right[table].get(key, (None, None))
            if a == b:
                continue
            if not (_matches(a or {}, args.match) or _matches(b or {}, args.match)):
                continue
            key_text = "/".join(str(part) for part in key)
            a_fields, b_fields = _ref_fields(a_ref), _ref_fields(b_ref)
            rows.append({
                "ref": a_fields["ref"] or b_fields["ref"], "table": table,
                "key": dict(zip(KEY_FIELDS[table], key, strict=True)), "key_text": key_text,
                "left": a, "right": b, "left_ref": a_ref if a_fields["ref"] else None,
                "right_ref": b_ref if b_fields["ref"] else None,
                "left_replay_chg": a_fields.get("replay_chg"), "right_replay_chg": b_fields.get("replay_chg"),
                "change": "only left" if b is None else "only right" if a is None else "differs",
                "sides": list(sides),
            })  # fmt: skip
    return emit(args, rows, ["ref", "table", "key_text", "change", "left", "right", "left_ref", "right_ref"])


_OPS = ("put_account", "delete_account", "put_grant", "delete_grant", "put_obo", "delete_obo", "put_meta")


def cmd_changes(args: argparse.Namespace) -> int:
    log = data_root(args).replica_log()
    op = None if args.op is None else f"replica.{args.op}"
    rows = []
    for change in log.changes(args.replica):
        if not in_range(change["tick"], args.start, args.end):
            continue
        if op is not None and change["op"] != op:
            continue
        if args.invocation is not None and change["invocation"] != args.invocation:
            continue
        shown = {k: v for k, v in change["args"].items() if k not in ("app", "region")}
        if not _matches(shown, args.match):
            continue
        rows.append({"ref": f"chg:{change['chg']}", "chg": change["chg"], "tick": change["tick"],
                     "invocation": change["invocation"], "replica": change["replica"],
                     "op": change["op"].removeprefix("replica."), "args": shown})  # fmt: skip
    return emit(args, rows, ["ref", "tick", "invocation", "op", "args"])


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("replica", help="replica tables, their differences, and the change log")
    inner = parser.add_subparsers(dest="action", metavar="show|diff|changes", required=True)
    match_help = "only rows with a field equal to VALUE (an account, subject, actor, principal, action, resource, or key)"

    p = common(inner.add_parser("show", help="a replica's tables at a tick, rebuilt from the change log"))
    p.add_argument("replica", type=replica_arg, metavar="APP/REGION")
    p.add_argument("--table", choices=TABLES)
    p.add_argument("--at", type=int, default=AT_DEFAULT, metavar="T", help="tick (default 1439, T0)")
    p.add_argument("--snapshot", metavar="DIR", help="read a replay (mctl history replay --out DIR) instead")
    p.add_argument("--match", metavar="VALUE", help=match_help)
    p.set_defaults(func=cmd_show)

    p = common(inner.add_parser(
        "diff", help="rows that differ between two replicas, two ticks, or the recorded and a replayed state",
        description="Left is the first replica at --at. Right is the second replica at --at, or the same replica "
        "at --against-tick, or (with only --snapshot) the replayed replica at --at.",
    ))  # fmt: skip
    p.add_argument("replica", type=replica_arg, metavar="APP/REGION")
    p.add_argument("other", nargs="?", type=replica_arg, metavar="APP/REGION")
    p.add_argument("--table", choices=TABLES)
    p.add_argument("--at", type=int, default=AT_DEFAULT, metavar="T", help="tick (default 1439, T0)")
    p.add_argument("--against-tick", type=int, metavar="T", help="compare with the same replica at tick T")
    p.add_argument("--snapshot", metavar="DIR", help="a replay (mctl history replay --out DIR)")
    p.add_argument("--match", metavar="VALUE", help=match_help)
    p.set_defaults(func=cmd_diff)

    p = common(inner.add_parser("changes", help="applied replica commands (refs chg:)"))
    p.add_argument("replica", type=replica_arg, metavar="APP/REGION")
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.add_argument("--op", choices=_OPS)
    p.add_argument("--invocation", type=int, metavar="N")
    p.add_argument("--match", metavar="VALUE", help=match_help)
    p.set_defaults(func=cmd_changes)
