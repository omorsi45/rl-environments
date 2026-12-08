"""The ``northstar_b`` command line: the same commands as ``northstar`` (processing-contract.md section 6).

Read-only commands print one JSON document on stdout; a usage or lookup error prints one line on stderr,
nothing on stdout, and exits non-zero.
"""

from __future__ import annotations

import argparse
import sys

EXIT_FAILED = 1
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
    parser = argparse.ArgumentParser(prog="northstar_b", description="Northstar Analytics platform (reference B)")
    top = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    catalog = top.add_parser("catalog", help="source datasets")
    cat = catalog.add_subparsers(dest="action", required=True)
    cat.add_parser("list", help="list source datasets")
    cat.add_parser("describe", help="schema and meaning of a dataset").add_argument("name")

    lineage = top.add_parser("lineage", help="transformation dependencies")
    lineage.add_subparsers(dest="action", required=True).add_parser(
        "inspect", help="documented dependencies of a report").add_argument("report_type")

    policy = top.add_parser("policy", help="the publication contract in effect")
    policy.add_subparsers(dest="action", required=True).add_parser(
        "describe", help="the policy for a day").add_argument("--day", type=_day, default=None)

    reports = top.add_parser("reports", help="supported reports")
    rep = reports.add_subparsers(dest="action", required=True)
    rep.add_parser("list", help="report types and recipients")
    generate = rep.add_parser("generate", help="generate a local view (not a delivery)")
    generate.add_argument("recipient")
    generate.add_argument("window")

    top.add_parser("jobs", help="the job queue").add_subparsers(dest="action", required=True).add_parser(
        "status", help="current job queue state")
    top.add_parser("pipeline", help="data-quality checks").add_subparsers(dest="action", required=True).add_parser(
        "validate", help="public data-quality checks over the current fixture")
    events = top.add_parser("events", help="event processing")
    events.add_subparsers(dest="action", required=True).add_parser(
        "replay", help="advance processing to a day").add_argument("--to", dest="to_day", type=_day, required=True)
    top.add_parser("fixtures", help="fixture management").add_subparsers(dest="action", required=True).add_parser(
        "reset", help="reset $NORTHSTAR_HOME to the initial fixture state")

    scheduler = top.add_parser("scheduler", help="run the daily cycle")
    sched = scheduler.add_subparsers(dest="action", required=True)
    sched.add_parser("run-day", help="run one day's cycle").add_argument("day", type=_day)
    sched.add_parser("recover", help="recover an interrupted day without starting a new one")

    top.add_parser("observe", help="read-only view of one recipient's deliveries").add_argument("recipient_id")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    from northstar_b import commands, engine, loader
    from northstar_b.layout import Home

    home = Home()

    def emit(document) -> int:
        print(commands.dumps(document))
        return 0

    try:
        cmd, action = args.command, getattr(args, "action", None)
        if cmd == "fixtures":
            engine.reset(home)
        elif cmd == "scheduler" or cmd == "events":
            platform = engine.Platform(home)
            try:
                if cmd == "events":
                    platform.replay(args.to_day)
                elif action == "run-day":
                    platform.run_day(args.day)
                else:
                    platform.recover()
            finally:
                platform.close()
        elif cmd == "observe":
            print(commands.dumps(commands.observe(home, args.recipient_id)))
        elif cmd == "catalog" and action == "list":
            return emit(commands.catalog_list())
        elif cmd == "catalog":
            return emit(commands.catalog_describe(args.name))
        elif cmd == "lineage":
            return emit(commands.lineage_inspect(args.report_type))
        elif cmd == "policy":
            return emit(commands.policy_describe(home, args.day))
        elif cmd == "reports" and action == "list":
            return emit(commands.reports_list(home))
        elif cmd == "reports":
            return emit(commands.reports_generate(home, args.recipient, args.window))
        elif cmd == "jobs":
            return emit(commands.jobs_status(home))
        elif cmd == "pipeline":
            result = commands.pipeline_validate(home)
            emit(result)
            return 0 if result["passed"] else EXIT_FAILED
    except (commands.UnknownRecipient, commands.CommandError) as exc:
        print(f"northstar_b: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except (engine.SchedulerError, loader.FixtureError) as exc:
        print(f"northstar_b: {exc}", file=sys.stderr)
        return EXIT_USAGE
    return 0
