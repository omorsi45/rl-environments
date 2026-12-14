"""`mctl audit search|coverage`: retained audit records, and per region and hour whether the audit log is complete.

A region and hour is complete when its segment record exists and its `count` equals the number of audit records
present for it (`operations.md`, "Audit retention and segments").
"""

from __future__ import annotations

import argparse

from meridian.constants import APPS, REGIONS
from meridian.mctl._base import AT_DEFAULT, common, data_root, emit, in_range

_OUTCOMES = ("allowed", "denied", "rejected", "deferred")


def cmd_search(args: argparse.Namespace) -> int:
    filters = {"region": args.region, "app": args.app, "account": args.account, "action": args.action,
               "resource": args.resource, "outcome": args.outcome, "origin": args.origin}  # fmt: skip
    rows = []
    for record in data_root(args).evidence("audit"):
        if any(value is not None and record[name] != value for name, value in filters.items()):
            continue
        if args.obo is not None and record["on_behalf_of"] != args.obo:
            continue
        if not in_range(record["tick"], args.start, args.end):
            continue
        rows.append({"ref": f"audit:{record['id']}", **record})
    return emit(args, rows, ["ref", "tick", "region", "account", "action", "resource", "on_behalf_of", "outcome",
                             "origin", "params"])  # fmt: skip


def cmd_coverage(args: argparse.Namespace) -> int:
    data = data_root(args)
    segments = {(s["region"], s["hour"]): s for s in data.evidence("audit_segments")}
    counts: dict[tuple[str, int], int] = {}
    for record in data.evidence("audit"):
        key = (record["region"], record["tick"] // 60)
        counts[key] = counts.get(key, 0) + 1
    start = 0 if args.start is None else max(args.start, 0)
    end = AT_DEFAULT if args.end is None else min(args.end, AT_DEFAULT)
    regions = (args.region,) if args.region else REGIONS
    rows = []
    for hour in range(start // 60, end // 60 + 1) if start <= end else ():
        for region in regions:
            segment = segments.get((region, hour))
            records = counts.get((region, hour), 0)
            rows.append({
                "ref": f"seg:{region}:{hour}" if segment else None, "region": region, "hour": hour,
                "ticks": f"{hour * 60}-{hour * 60 + 59}", "segment": segment is not None,
                "segment_count": segment["count"] if segment else None, "records": records,
                "complete": segment is not None and segment["count"] == records,
            })  # fmt: skip
    return emit(args, rows, ["ref", "region", "hour", "ticks", "segment", "segment_count", "records", "complete"])


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("audit", help="audit records and audit completeness")
    inner = parser.add_subparsers(dest="action", metavar="search|coverage", required=True)

    p = common(inner.add_parser("search", help="audit records (refs audit:)"))
    p.add_argument("--region", choices=REGIONS)
    p.add_argument("--app", choices=APPS)
    p.add_argument("--account", metavar="A")
    p.add_argument("--action", metavar="X")
    p.add_argument("--resource", metavar="ID")
    p.add_argument("--obo", metavar="P", help="on_behalf_of")
    p.add_argument("--outcome", choices=_OUTCOMES)
    p.add_argument("--origin", metavar="O", help="workload, or workflow:<rid> for a workflow step")
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.set_defaults(func=cmd_search)

    p = common(inner.add_parser(
        "coverage", help="per region and hour: segment, counts, complete or not (refs seg:)",
        description="One row per region and hour (hour = tick // 60) that [FROM, TO] touches, default 0 to 1439.",
    ))  # fmt: skip
    p.add_argument("--region", choices=REGIONS)
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.set_defaults(func=cmd_coverage)
