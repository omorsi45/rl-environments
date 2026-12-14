"""`mctl events search`: the event feed and every delivery of each event (ticks, attempts, invocations)."""

from __future__ import annotations

import argparse

from meridian.constants import SOURCES
from meridian.mctl._base import common, data_root, emit, in_range, positive


def cmd_search(args: argparse.Namespace) -> int:
    data = data_root(args)
    deliveries: dict[int, list[dict]] = {}
    for d in data.evidence("deliveries"):
        deliveries.setdefault(d["seq"], []).append(
            {"ref": f"dlv:{d['seq']}:{d['attempt']}", "attempt": d["attempt"], "tick": d["tick"],
             "invocation": d["invocation"]}  # fmt: skip
        )
    rows = []
    for e in data.evidence("events"):
        if args.source is not None and e["source"] != args.source:
            continue
        if args.record is not None and e["record_id"] != args.record:
            continue
        delivered = deliveries.get(e["seq"], [])
        if args.min_attempt is not None and not any(d["attempt"] >= args.min_attempt for d in delivered):
            continue
        if (args.start is not None or args.end is not None) and not (
            in_range(e["committed_at"], args.start, args.end)
            or any(in_range(d["tick"], args.start, args.end) for d in delivered)
        ):
            continue
        rows.append({
            "ref": f"evt:{e['seq']}", "seq": e["seq"], "source": e["source"], "record_id": e["record_id"],
            "record_version": e["record_version"],
            "version_ref": f"{e['source']}:{e['record_id']}#v{e['record_version']}",
            "committed_at": e["committed_at"], "effective_at": e["effective_at"], "deleted": e["deleted"],
            "deliveries": delivered,
            "delivered": " ".join(f"{d['ref']}@{d['tick']}/inv{d['invocation']}" for d in delivered) or "-",
        })  # fmt: skip
    return emit(args, rows, ["ref", "version_ref", "committed_at", "effective_at", "deleted", "delivered"])


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("events", help="the event feed and its deliveries")
    inner = parser.add_subparsers(dest="action", metavar="search", required=True)
    p = common(inner.add_parser(
        "search", help="events and their deliveries (refs evt: and dlv:)",
        description="Events in seq order. --from/--to keep an event committed or delivered within [FROM, TO].",
    ))  # fmt: skip
    p.add_argument("--source", choices=SOURCES)
    p.add_argument("--record", metavar="ID", help="record id")
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.add_argument("--min-attempt", type=positive, metavar="N", help="only events with a delivery of attempt >= N")
    p.set_defaults(func=cmd_search)
