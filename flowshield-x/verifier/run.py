"""Entry point of the trusted verifier: ``python3 -I -S verifier/run.py``.

Isolated mode puts neither this directory nor ``PYTHONPATH`` on ``sys.path``, so the repository root is
inserted here before anything else is imported. Stdlib only; the candidate is only ever a subprocess.

The reward is strict binary and is written on EVERY path: ``reward.txt`` is set to ``0`` before anything
runs, so a crash, a timeout kill or a missing candidate can never leave a run without a reward, and the
final value replaces it only after ``reward.json`` and ``ctrf.json`` are written.
"""

import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

DEFAULT_REWARD_DIR = "/logs/verifier"
DEFAULT_CANDIDATE = "python3 -m northstar"


def _parser():
    import argparse

    parser = argparse.ArgumentParser(prog="run.py", description="Grade a candidate platform; writes reward.txt.")
    parser.add_argument("--home", help="work directory for the scenario and every candidate home "
                                       "(default: a fresh temporary directory)")
    parser.add_argument("--candidate-cmd", default=None,
                        help=f"command that starts the candidate (default: $CANDIDATE_CMD or {DEFAULT_CANDIDATE!r})")
    parser.add_argument("--candidate-cwd", default=None, help="working directory of the candidate command")
    parser.add_argument("--scenario", default="l6", choices=("l6", "short"),
                        help="l6 is the real grade; short is a fast smoke path of the harness")
    parser.add_argument("--pairs", default="all", help="all, none, or a comma separated list such as P6,P7")
    parser.add_argument("--reward-dir", default=None,
                        help=f"where reward.txt is written (default: $REWARD or {DEFAULT_REWARD_DIR})")
    parser.add_argument("--jobs", type=int, default=0, help="parallel candidate runs (default: cpu count, max 8)")
    parser.add_argument("--timeout", type=float, default=600.0, help="seconds allowed per candidate command")
    parser.add_argument("--list-groups", action="store_true", help="print the nine group names and exit")
    return parser


def _pairs_of(text: str):
    if text == "all":
        return None
    if text == "none":
        return ()
    return tuple(p.strip() for p in text.split(",") if p.strip())


def main(argv=None) -> int:
    args = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    from verifier import report

    if args.list_groups:
        print(json.dumps(list(report.ALL_GROUP_NAMES)))
        return 0
    reward_dir = Path(args.reward_dir or os.environ.get("REWARD") or DEFAULT_REWARD_DIR)
    try:
        report.write_reward(reward_dir, 0)  # a reward exists before anything can go wrong
    except OSError as exc:
        print(f"run.py: cannot write the reward to {reward_dir}: {exc}", file=sys.stderr)
        return 2
    started = int(time.time() * 1000)
    results, run, timing = [], {}, None
    try:
        from verifier import grading
        from verifier.driver import Candidate

        home = Path(args.home) if args.home else Path(tempfile.mkdtemp(prefix="flowshield-grade-"))
        command = args.candidate_cmd or os.environ.get("CANDIDATE_CMD") or DEFAULT_CANDIDATE
        candidate = Candidate.parse(command, cwd=args.candidate_cwd, timeout=args.timeout)
        jobs = args.jobs or min(8, os.cpu_count() or 4)
        outcome = grading.grade(grading.GradeConfig(home=home, candidate=candidate, scenario=args.scenario,
                                                    pairs=_pairs_of(args.pairs), jobs=jobs))
        results, run, timing = outcome.results, outcome.run, outcome.timing
    except BaseException as exc:  # noqa: BLE001 - whatever happened, the reward is 0 and says why
        run = {"error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-4000:]}
        results = []
        if isinstance(exc, KeyboardInterrupt):
            report.write_outputs(reward_dir, results, run, timing, started, int(time.time() * 1000))
            raise
    reward = report.write_outputs(reward_dir, results, run, timing, started, int(time.time() * 1000))
    print(f"reward: {reward}")
    for name in report.ALL_GROUP_NAMES:
        passed = next((r.passed for r in results if r.name == name), False)
        print(f"  {'pass' if passed else 'FAIL'}  {name}")
    if "error" in run:
        print(f"run.py: the grade could not complete: {run['error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
