"""The ``northstar`` command line (processing-contract.md section 6).

Run as ``python -m northstar <command>``; every command reads ``$NORTHSTAR_HOME`` and is deterministic.
Read-only commands print one JSON document on stdout; a usage or lookup error prints one line on stderr,
nothing on stdout, and exits non-zero.
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

EXIT_FAILED = 1  # a lookup error, or a validation that found a problem
EXIT_USAGE = 2


def _day(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a day number: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"negative day: {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="northstar", description="Northstar Analytics platform")
    top = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    catalog = top.add_parser("catalog", help="source datasets")
    cat = catalog.add_subparsers(dest="action", required=True)
    cat.add_parser("list", help="list source datasets")
    describe = cat.add_parser("describe", help="schema and business meaning of a dataset")
    describe.add_argument("name")

    lineage = top.add_parser("lineage", help="transformation dependencies")
    lin = lineage.add_subparsers(dest="action", required=True)
    inspect = lin.add_parser("inspect", help="documented dependencies of a report")
    inspect.add_argument("report_type")

    policy = top.add_parser("policy", help="the publication contract in effect")
    pol = policy.add_subparsers(dest="action", required=True)
    pdescribe = pol.add_parser("describe", help="the policy for a day (default: the current day)")
    pdescribe.add_argument("--day", type=_day, default=None)

    reports = top.add_parser("reports", help="supported reports")
    rep = reports.add_subparsers(dest="action", required=True)
    rep.add_parser("list", help="report types and recipients")
    generate = rep.add_parser("generate", help="generate a local view (not a delivery)")
    generate.add_argument("recipient")
    generate.add_argument("window")

    jobs = top.add_parser("jobs", help="the job queue")
    job = jobs.add_subparsers(dest="action", required=True)
    job.add_parser("status", help="current job queue state")

    pipeline = top.add_parser("pipeline", help="data-quality checks")
    pipe = pipeline.add_subparsers(dest="action", required=True)
    pipe.add_parser("validate", help="public data-quality checks over the current fixture")

    events = top.add_parser("events", help="event processing")
    ev = events.add_subparsers(dest="action", required=True)
    replay = ev.add_parser("replay", help="advance processing to a day")
    replay.add_argument("--to", dest="to_day", type=_day, required=True)

    fixtures = top.add_parser("fixtures", help="fixture management")
    fix = fixtures.add_subparsers(dest="action", required=True)
    fix.add_parser("reset", help="reset $NORTHSTAR_HOME to the initial fixture state")

    scheduler = top.add_parser("scheduler", help="run the daily cycle")
    sched = scheduler.add_subparsers(dest="action", required=True)
    run_day = sched.add_parser("run-day", help="run one day's cycle (recovering an interruption)")
    run_day.add_argument("day", type=_day)
    sched.add_parser("recover", help="recover an interrupted day without starting a new one")

    observe = top.add_parser("observe", help="read-only view of one recipient's deliveries")
    observe.add_argument("recipient_id")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    # imported late so ``--help`` and argument errors stay cheap
    from northstar import commands, fixtures, observe, scheduler
    from northstar.config import layout

    def emit(document) -> int:
        print(commands.dumps(document))
        return 0

    try:
        cmd, action = args.command, getattr(args, "action", None)
        if cmd == "scheduler" and action == "run-day":
            scheduler.run_day(args.day)
        elif cmd == "scheduler":
            scheduler.recover()
        elif cmd == "fixtures":
            fixtures.reset()
        elif cmd == "events":
            scheduler.replay(args.to_day)
        elif cmd == "observe":
            print(observe.render(observe.observe(layout(), args.recipient_id)))
        elif cmd == "catalog" and action == "list":
            return emit(commands.catalog_list())
        elif cmd == "catalog":
            return emit(commands.catalog_describe(args.name))
        elif cmd == "lineage":
            return emit(commands.lineage_inspect(args.report_type))
        elif cmd == "policy":
            return emit(commands.policy_describe(layout(), args.day))
        elif cmd == "reports" and action == "list":
            return emit(commands.reports_list(layout()))
        elif cmd == "reports":
            return emit(commands.reports_generate(layout(), args.recipient, args.window))
        elif cmd == "jobs":
            return emit(commands.jobs_status(layout()))
        elif cmd == "pipeline":
            result = commands.pipeline_validate(layout())
            emit(result)
            return 0 if result["passed"] else EXIT_FAILED
    except observe.UnknownRecipient as exc:
        print(f"northstar: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except commands.CommandError as exc:
        print(f"northstar: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except (scheduler.SchedulerError, fixtures.FixtureMissing) as exc:
        print(f"northstar: {exc}", file=sys.stderr)
        return EXIT_USAGE
    return 0
