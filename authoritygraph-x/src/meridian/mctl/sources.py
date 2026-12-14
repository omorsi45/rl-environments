"""`mctl sources list|get|history`: the authoritative records [SRC-1] as of any tick, and their versions."""

from __future__ import annotations

import argparse
from typing import Any

from meridian.constants import SOURCES
from meridian.mctl._base import AT_DEFAULT, common, data_root, dumps, emit

_VIEW_KEYS = ("record_id", "record_version", "committed_at", "effective_at", "deleted")


def _ref(source: str, record_id: str, version: int) -> str:
    return f"{source}:{record_id}#v{version}"


def _strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return set().union(*(_strings(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_strings(v) for v in value))
    return set()


def _row(source: str, view: dict[str, Any]) -> dict[str, Any]:
    body = {k: v for k, v in view.items() if k not in _VIEW_KEYS}
    row = {"ref": _ref(source, view["record_id"], view["record_version"]), "source": source,
           "record_id": view["record_id"], "record_version": view["record_version"],
           "committed_at": view["committed_at"], "effective_at": view["effective_at"]}  # fmt: skip
    if "deleted" in view:
        row["deleted"] = view["deleted"]
    row["body"] = body
    return row


def cmd_list(args: argparse.Namespace) -> int:
    store = data_root(args).store()
    rows = [_row(args.source, view) for view in store.current(args.source, args.at).values()]
    if args.contains is not None:
        rows = [r for r in rows if r["record_id"] == args.contains or args.contains in _strings(r["body"])]
    return emit(args, rows, ["ref", "record_id", "committed_at", "effective_at", "body"])


def cmd_get(args: argparse.Namespace) -> int:
    store = data_root(args).store()
    view = store.get(args.source, args.record_id, args.at)
    if view is None:
        versions = store.history(args.source, args.record_id, 10**9)
        if args.json:
            print(dumps({"summary": {"matched": 0, "exists": False, "versions": len(versions)}}))
        else:
            print(f"no {args.source} record {args.record_id} exists at tick {args.at} "
                  f"({len(versions)} committed versions; see `mctl sources history`)")  # fmt: skip
        return 0
    row = _row(args.source, view)
    if args.json:
        print(dumps(row))
        print(dumps({"summary": {"matched": 1, "exists": True}}))
        return 0
    for key in ("ref", "record_id", "record_version", "committed_at", "effective_at"):
        print(f"{key}: {row[key]}")
    for key in sorted(row["body"]):
        print(f"{key}: {dumps(row['body'][key])}")
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    store = data_root(args).store()
    rows = [_row(args.source, view) for view in store.history(args.source, args.record_id, 10**9)]
    return emit(args, rows, ["ref", "record_version", "committed_at", "effective_at", "deleted", "body"])


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("sources", help="authoritative records and their versions")
    inner = parser.add_subparsers(dest="action", metavar="list|get|history", required=True)

    p = common(inner.add_parser("list", help="records that exist at a tick [SRC-1], with their version refs"))
    p.add_argument("source", choices=SOURCES)
    p.add_argument("--at", type=int, default=AT_DEFAULT, metavar="T", help="tick (default 1439, T0)")
    p.add_argument("--contains", metavar="VALUE",
                   help="only records whose id is VALUE or whose body holds the string VALUE anywhere")  # fmt: skip
    p.set_defaults(func=cmd_list)

    p = common(inner.add_parser("get", help="one record's current view at a tick"))
    p.add_argument("source", choices=SOURCES)
    p.add_argument("record_id")
    p.add_argument("--at", type=int, default=AT_DEFAULT, metavar="T", help="tick (default 1439, T0)")
    p.set_defaults(func=cmd_get)

    p = common(inner.add_parser("history", help="every committed version, future-dated and deleted ones included"))
    p.add_argument("source", choices=SOURCES)
    p.add_argument("record_id")
    p.set_defaults(func=cmd_history)
