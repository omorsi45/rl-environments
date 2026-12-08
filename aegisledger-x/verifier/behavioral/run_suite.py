"""Run the hidden behavioral suite against a compiled engine and write a results JSON.

    python -m verifier.behavioral.run_suite --bin PATH --out PATH [--only PREFIX] [--work DIR]

Results: {"passed": N, "total": M, "failures": [{"case": id, "message": text}], "seconds": S,
"families": {name: {"passed": n, "total": m, "seconds": s}}, "deduplicated": k}. Failures whose
message starts with `infrastructure:` are verifier-side problems; they count as failures. Exit
code 0 iff every case passed, 1 if some failed, 2 for a usage problem or when no case was
selected. `--only` filters by case id prefix; because deduplication keeps the first of several equal
crashed states, a filtered run may include states that a full run deduplicates away, so case ids can
differ between filtered and full runs. `--work DIR` is only a parent: the run uses (and removes) its own `behavioral-<pid>`
subdirectory and never touches anything else in DIR.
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
from . import property_cases as property_module


@dataclass
class Results:
    total: int = 0
    passed: int = 0
    deduplicated: int = 0
    failures: list = field(default_factory=list)
    families: dict = field(default_factory=dict)
    seconds: dict = field(default_factory=dict)  # family -> seconds spent making and running its cases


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
    iterator = iter(case_iter)
    while True:
        began = time.monotonic()  # includes the time the generator takes to make the next case
        case = next(iterator, None)
        if case is None:
            break
        name = cases_module.family(case.case_id)
        key = cases_module.dedup_key(case)
        if key is not None and key in seen:
            first_id, first_message = seen[key]
            results.deduplicated += 1
            message = None if first_message is None else f"same state as {first_id}, which failed: {first_message}"
            _record(results, case.case_id, message)
        else:
            try:
                problems = run_case(binary, case, Path(work) / "case")
            except Exception as exc:  # a verifier bug is a reported failure, never a crash of the suite
                problems = [f"infrastructure: unexpected {type(exc).__name__}: {exc}"]
            message = problems[0] if problems else None
            if key is not None:
                seen[key] = (case.case_id, message)
            _record(results, case.case_id, message)
        results.seconds[name] = results.seconds.get(name, 0.0) + time.monotonic() - began
    return results


def _wanted(family_name, only):
    return family_name.startswith(only) or only.startswith(family_name)


def all_cases(binary, work, only=""):
    """Every case family, filtered by case id prefix. The families share nothing but the binary;
    each builds its crashed states under its own subdirectory of `work`."""
    work = Path(work)
    if _wanted("fixed", only):
        for case in cases_module.fixed_cases():
            if case.case_id.startswith(only):
                yield case
    if _wanted("single", only):
        yield from cases_module.single_crash_cases(binary, work / "single", only=only)
    if _wanted("second", only):
        yield from cases_module.second_crash_cases(binary, work / "second", only=only)
    if _wanted("interrupted", only):
        yield from cases_module.interrupted_recovery_cases(binary, work / "interrupted", only=only)
    if _wanted("property", only):
        for case in property_module.property_cases(binary, work / "property"):
            if case.case_id.startswith(only):
                yield case


def main(argv=None):
    parser = argparse.ArgumentParser(prog="verifier.behavioral.run_suite", description=__doc__.split("\n")[0])
    parser.add_argument("--bin", required=True, help="compiled engine binary")
    parser.add_argument("--out", required=True, help="results JSON path")
    parser.add_argument("--only", default="", help="run only cases whose id starts with this prefix (a filtered run may include states "
                             "a full run deduplicates away, so case ids can differ between the two)")
    parser.add_argument("--work", default=None,
                        help="parent of the scratch directory (default $AEGIS_BUILD); the run uses behavioral-<pid> in it")
    args = parser.parse_args(argv)

    binary = Path(args.bin).resolve()
    if args.work is not None:
        parent = Path(args.work).resolve()
    elif os.environ.get("AEGIS_BUILD"):
        parent = Path(os.environ["AEGIS_BUILD"])
    else:
        print("run_suite: set AEGIS_BUILD (run through make) or pass --work", file=sys.stderr)
        return 2
    work = parent / f"behavioral-{os.getpid()}"
    if not binary.is_file():
        print(f"run_suite: no such binary: {binary}", file=sys.stderr)
        return 2

    started = time.monotonic()
    try:
        work.mkdir(parents=True)  # a fresh directory of our own: an existing --work is never wiped
    except FileExistsError:  # a leftover of an earlier process with this pid: ours to replace
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
    try:
        results = run_cases(binary, all_cases(binary, work, args.only), work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    seconds = round(time.monotonic() - started, 2)

    families = {name: dict(fam, seconds=round(results.seconds.get(name, 0.0), 2))
                for name, fam in results.families.items()}
    out = {"passed": results.passed, "total": results.total, "failures": results.failures,
           "seconds": seconds, "families": families, "deduplicated": results.deduplicated}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1) + "\n")

    for name, fam in families.items():
        print(f"{name}: {fam['passed']}/{fam['total']} passed in {fam['seconds']}s")
    print(f"total: {results.passed}/{results.total} passed, {results.deduplicated} deduplicated, {seconds}s")
    for failure in results.failures[:10]:
        print(f"FAIL {failure['case']}: {failure['message']}")
    if results.total == 0:
        print("run_suite: no case selected", file=sys.stderr)
        return 2
    return 0 if results.passed == results.total else 1


if __name__ == "__main__":
    sys.exit(main())
