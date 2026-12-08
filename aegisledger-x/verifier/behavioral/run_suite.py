"""Run the hidden behavioral suite against a compiled engine and write a results JSON.

    python -m verifier.behavioral.run_suite --bin PATH --out PATH [--only PREFIX] [--work DIR]

Results: {"passed": N, "total": M, "failures": [{"case": id, "message": text}], "seconds": S,
"families": {name: {"passed": n, "total": m}}, "deduplicated": k}. Failures whose message starts
with `infrastructure:` are verifier-side problems; they count as failures. Exit code 0 iff every
case passed, 1 if some failed, 2 for a usage problem or when no case was selected.
"""

import argparse
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import cases as cases_module


@dataclass
class Results:
    total: int = 0
    passed: int = 0
    deduplicated: int = 0
    failures: list = field(default_factory=list)
    families: dict = field(default_factory=dict)


def _record(results, case_id, message):
    fam = results.families.setdefault(cases_module.family(case_id), {"passed": 0, "total": 0})
    fam["total"] += 1
    results.total += 1
    if message is None:
        fam["passed"] += 1
        results.passed += 1
    else:
        results.failures.append({"case": case_id, "message": message})


def run_cases(binary, case_iter, work, run_case=cases_module.run_case):
    """Run every case; crashed states with identical disk, candidates and follow-up run once and
    the others take the first one's outcome (counted in `deduplicated`)."""
    results = Results()
    seen = {}  # dedup key -> (first case id, failure message or None)
    for case in case_iter:
        key = cases_module.dedup_key(case)
        if key is not None and key in seen:
            first_id, first_message = seen[key]
            results.deduplicated += 1
            message = None if first_message is None else f"same state as {first_id}, which failed: {first_message}"
            _record(results, case.case_id, message)
            continue
        try:
            problems = run_case(binary, case, Path(work) / "case")
        except Exception as exc:  # a verifier bug is a reported failure, never a crash of the suite
            problems = [f"infrastructure: unexpected {type(exc).__name__}: {exc}"]
        message = problems[0] if problems else None
        if key is not None:
            seen[key] = (case.case_id, message)
        _record(results, case.case_id, message)
    return results


def all_cases(binary, work, only=""):
    """Every case family present in `cases`, filtered by case id prefix."""
    for case in cases_module.fixed_cases():
        if case.case_id.startswith(only):
            yield case
    yield from cases_module.single_crash_cases(binary, Path(work) / "states", only=only)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="verifier.behavioral.run_suite", description=__doc__.split("\n")[0])
    parser.add_argument("--bin", required=True, help="compiled engine binary")
    parser.add_argument("--out", required=True, help="results JSON path")
    parser.add_argument("--only", default="", help="run only cases whose id starts with this prefix")
    parser.add_argument("--work", default=None, help="scratch directory (default $AEGIS_BUILD/behavioral-<pid>)")
    args = parser.parse_args(argv)

    binary = Path(args.bin).resolve()
    if args.work is not None:
        work = Path(args.work).resolve()
    elif os.environ.get("AEGIS_BUILD"):
        work = Path(os.environ["AEGIS_BUILD"]) / f"behavioral-{os.getpid()}"
    else:
        print("run_suite: set AEGIS_BUILD (run through make) or pass --work", file=sys.stderr)
        return 2
    if not binary.is_file():
        print(f"run_suite: no such binary: {binary}", file=sys.stderr)
        return 2

    started = time.monotonic()
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        results = run_cases(binary, all_cases(binary, work, args.only), work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    seconds = round(time.monotonic() - started, 2)

    out = {"passed": results.passed, "total": results.total, "failures": results.failures,
           "seconds": seconds, "families": results.families, "deduplicated": results.deduplicated}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1) + "\n")

    for name, fam in results.families.items():
        print(f"{name}: {fam['passed']}/{fam['total']}")
    print(f"total: {results.passed}/{results.total} passed, {results.deduplicated} deduplicated, {seconds}s")
    for failure in results.failures[:10]:
        print(f"FAIL {failure['case']}: {failure['message']}")
    if results.total == 0:
        print("run_suite: no case selected", file=sys.stderr)
        return 2
    return 0 if results.passed == results.total else 1


if __name__ == "__main__":
    sys.exit(main())
