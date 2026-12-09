"""`mctl logs controller|ops|acks`: the controller's log lines, the ops log, and ack telemetry."""

from __future__ import annotations

import argparse

from meridian.mctl._base import common, data_root, emit, in_range, replica_arg


def cmd_controller(args: argparse.Namespace) -> int:
    needle = None if args.grep is None else (args.grep.lower() if args.ignore_case else args.grep)
    rows = []
    for line in data_root(args).evidence("controller_log"):
        if not in_range(line["tick"], args.start, args.end):
            continue
        if args.invocation is not None and line["invocation"] != args.invocation:
            continue
        if args.level is not None and line["level"] != args.level:
            continue
        if needle is not None and needle not in (line["message"].lower() if args.ignore_case else line["message"]):
            continue
        rows.append({"ref": f"ctl:{line['line']}", **line})
    return emit(args, rows, ["ref", "tick", "invocation", "level", "message"])


def cmd_ops(args: argparse.Namespace) -> int:
    rows = []
    for entry in data_root(args).evidence("ops"):
        if args.kind is not None and entry["kind"] != args.kind:
            continue
        if not in_range(entry["tick"], args.start, args.end):
            continue
        details = {k: v for k, v in entry.items() if k not in ("id", "tick", "kind")}
        rows.append({"ref": f"ops:{entry['id']}", **entry, "details": details})
    return emit(args, rows, ["ref", "tick", "kind", "details"])


def cmd_acks(args: argparse.Namespace) -> int:
    rows = []
    for ack in data_root(args).evidence("acks"):
        if args.replica is not None and ack["replica"] != args.replica:
            continue
        if not in_range(ack["tick"], args.start, args.end):
            continue
        rows.append({"ref": f"ack:{ack['id']}", **ack})
    return emit(args, rows, ["ref", "tick", "replica", "applied_seq"])


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("logs", help="controller log, ops log, ack telemetry")
    inner = parser.add_subparsers(dest="action", metavar="controller|ops|acks", required=True)

    p = common(inner.add_parser("controller", help="controller log lines (refs ctl:)"))
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.add_argument("--grep", metavar="TEXT", help="only lines whose message contains TEXT")
    p.add_argument("-i", "--ignore-case", action="store_true", help="--grep ignores case")
    p.add_argument("--invocation", type=int, metavar="N")
    p.add_argument("--level", metavar="L")
    p.set_defaults(func=cmd_controller)

    p = common(inner.add_parser("ops", help="ops log entries (refs ops:)"))
    p.add_argument("--kind", metavar="K", help="controller_crash, controller_restart, replica_outage_start, ...")
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.set_defaults(func=cmd_ops)

    p = common(inner.add_parser("acks", help="ack telemetry (refs ack:)"))
    p.add_argument("--replica", type=replica_arg, metavar="APP/REGION")
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.set_defaults(func=cmd_acks)
