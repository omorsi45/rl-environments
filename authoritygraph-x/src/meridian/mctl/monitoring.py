"""`mctl alerts`, `mctl tickets`, `mctl metrics`: monitoring alerts, helpdesk tickets, per-app hourly metrics.

Alerts are leads from rules that see only the audit record and the sources; tickets are user reports, not
verified (`operations.md`).
"""

from __future__ import annotations

import argparse

from meridian.constants import APPS
from meridian.mctl._base import common, data_root, emit, in_range, replica_arg


def cmd_alerts(args: argparse.Namespace) -> int:
    rows = []
    for alert in data_root(args).evidence("alerts"):
        if args.rule is not None and alert["rule"] != args.rule:
            continue
        if args.replica is not None and alert["replica"] != args.replica:
            continue
        if not in_range(alert["tick"], args.start, args.end):
            continue
        rows.append({"ref": f"alert:{alert['id']}", **alert, "audit_ref": f"audit:{alert['audit']}"})
    return emit(args, rows, ["ref", "tick", "rule", "replica", "account", "action", "resource", "on_behalf_of",
                             "audit_ref", "text"])  # fmt: skip


def cmd_tickets(args: argparse.Namespace) -> int:
    rows = []
    for ticket in data_root(args).evidence("tickets"):
        if args.app is not None and ticket["app"] != args.app:
            continue
        if args.subject is not None and ticket["subject"] != args.subject:
            continue
        if args.account is not None and ticket["account"] != args.account:
            continue
        if not in_range(ticket["tick"], args.start, args.end):
            continue
        rows.append({"ref": f"ticket:{ticket['id']}", **ticket})
    return emit(args, rows, ["ref", "tick", "subject", "account", "app", "action", "requests", "text"])


def cmd_metrics(args: argparse.Namespace) -> int:
    rows = []
    for metric in data_root(args).evidence("metrics"):
        if args.app is not None and metric["app"] != args.app:
            continue
        if args.hour is not None and metric["hour"] != args.hour:
            continue
        rows.append({"ref": f"metric:{metric['id']}", **metric})
    return emit(args, rows, ["ref", "app", "hour", "requests", "allowed", "denied", "rejected", "deferred",
                             "runs_started", "runs_failed"])  # fmt: skip


def register(sub: argparse._SubParsersAction) -> None:
    p = common(sub.add_parser("alerts", help="monitoring alerts (refs alert:)"))
    p.add_argument("--rule", metavar="RULE")
    p.add_argument("--replica", type=replica_arg, metavar="APP/REGION")
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.set_defaults(func=cmd_alerts)

    p = common(sub.add_parser("tickets", help="helpdesk tickets (refs ticket:)"))
    p.add_argument("--app", choices=APPS)
    p.add_argument("--subject", metavar="S")
    p.add_argument("--account", metavar="A")
    p.add_argument("--from", dest="start", type=int, metavar="T", help="first tick (inclusive)")
    p.add_argument("--to", dest="end", type=int, metavar="T", help="last tick (inclusive)")
    p.set_defaults(func=cmd_tickets)

    p = common(sub.add_parser("metrics", help="per-app hourly metrics (refs metric:)"))
    p.add_argument("--app", choices=APPS)
    p.add_argument("--hour", type=int, metavar="H")
    p.set_defaults(func=cmd_metrics)
