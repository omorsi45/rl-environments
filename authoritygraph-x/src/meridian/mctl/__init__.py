"""`mctl`: the investigation and verification tool (`specification/tools.md`).

`main(argv)` parses the command line and runs one command; it returns the exit status (0 success, 1 a negative
result such as a failed validation, 2 a usage error). Every command reads the data root and never changes it.
"""

from __future__ import annotations

import argparse
import sys

from meridian.mctl import (
    audit,
    events,
    explain,
    history,
    logs,
    monitoring,
    replica,
    report,
    simulate,
    sources,
    validate,
)
from meridian.mctl._base import UsageError

__all__ = ["main", "parser"]

_MODULES = (sources, events, replica, audit, logs, monitoring, explain, history, simulate, validate, report)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="mctl", description="Investigate the incident evidence and check controllers and reports.",
        epilog="Every listing prints at most 50 rows by default (--limit, --offset), --json prints one JSON object "
        "per row, and every row prints its evidence ref. `mctl <command> --help` lists a command's flags.",
    )  # fmt: skip
    top.add_argument("--data", dest="data_top", metavar="DIR", help="data root (default: $MCTL_DATA, else /app/data)")
    sub = top.add_subparsers(dest="command", metavar="<command>", required=True)
    for module in _MODULES:
        module.register(sub)
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return args.func(args)
    except UsageError as exc:
        sys.stderr.write(f"mctl: {exc}\n")
        return 2
    except BrokenPipeError:  # output piped into a pager or head that closed early
        return 0
