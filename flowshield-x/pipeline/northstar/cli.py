"""The ``northstar`` command line (processing-contract.md section 6).

Run as ``python -m northstar <command>``; every command reads ``$NORTHSTAR_HOME`` and is deterministic.
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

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

    scheduler = top.add_parser("scheduler", help="run the daily cycle")
    sched = scheduler.add_subparsers(dest="action", required=True)
    run_day = sched.add_parser("run-day", help="run one day's cycle (recovering an interruption)")
    run_day.add_argument("day", type=_day)
    sched.add_parser("recover", help="recover an interrupted day without starting a new one")

    fixtures = top.add_parser("fixtures", help="fixture management")
    fix = fixtures.add_subparsers(dest="action", required=True)
    fix.add_parser("reset", help="reset $NORTHSTAR_HOME to the initial fixture state")

    events = top.add_parser("events", help="event processing")
    ev = events.add_subparsers(dest="action", required=True)
    replay = ev.add_parser("replay", help="advance processing to a day")
    replay.add_argument("--to", dest="to_day", type=_day, required=True)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    from northstar import fixtures, scheduler  # imported late: cheap `--help`

    try:
        if args.command == "scheduler" and args.action == "run-day":
            scheduler.run_day(args.day)
        elif args.command == "scheduler" and args.action == "recover":
            scheduler.recover()
        elif args.command == "fixtures":
            fixtures.reset()
        elif args.command == "events":
            scheduler.replay(args.to_day)
    except (scheduler.SchedulerError, fixtures.FixtureMissing) as exc:
        print(f"northstar: {exc}", file=sys.stderr)
        return EXIT_USAGE
    return 0
