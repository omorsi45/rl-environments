"""M2.5: the strict binary reward, ``reward.json`` (per-group results and the section-23 research
metrics) and the CTRF report.

The reward is ``1`` iff all nine groups ran and passed and no pair was a fixture bug; anything else,
including a missing group, a grader error or a candidate that could not run, is ``0``. The metrics are
DIAGNOSTIC only: a rate is ``violations / opportunities`` with both numbers recorded, and they never
change the reward.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Iterable, Optional

from verifier.findings import GroupResult
from verifier.groups import GROUP_NAMES

ALL_GROUP_NAMES = GROUP_NAMES + ("relational",)
RELATIONAL = "relational"
FIRST_FINDINGS = 5


def _by_name(results: Iterable[GroupResult]) -> dict:
    return {r.name: r for r in results}


def fixture_error_count(results: Iterable[GroupResult]) -> int:
    relational = _by_name(results).get(RELATIONAL)
    if relational is None:
        return 0
    return sum(1 for p in getattr(relational, "pair_results", ()) if p.fixture_errors) or \
        int(relational.checked.get("fixture_errors", 0))


def grader_errors(results: Iterable[GroupResult]) -> int:
    return sum(1 for r in results for f in r.findings if f.code.endswith(".grader_error"))


def reward_of(results: Iterable[GroupResult]) -> int:
    """Strict binary: 1 iff exactly the nine groups are present, every one passed, and the relational
    group found no fixture bug (a fixture bug means no valid grade exists)."""
    results = list(results)
    names = [r.name for r in results]
    if sorted(names) != sorted(ALL_GROUP_NAMES):
        return 0
    if fixture_error_count(results):
        return 0
    return 1 if all(r.passed for r in results) else 0


def grade_complete(run: dict) -> bool:
    """Whether the run was the full grade the reward is defined over: the L6 scenario with every pair
    evaluated. A run without a recorded ``scenario`` (the pure-function unit tests) is not gated."""
    scenario = run.get("scenario")
    if scenario is None:
        return True
    return scenario == "l6" and bool(run.get("full_pairs"))


def grade_profile(run: dict) -> dict:
    """What grade was actually run: the scenario, the pairs evaluated and expected, and whether this is
    the full grade a reward of 1 requires (scenario L6 and every pair). A partial run (``short``, a
    subset of pairs, or no pairs) is a diagnostic and can never be a pass."""
    return {
        "scenario": run.get("scenario"),
        "pairs_evaluated": list(run.get("pairs", []) or []),
        "pairs_expected": list(run.get("expected_pairs", []) or []),
        "full_pairs": bool(run.get("full_pairs", False)),
        "complete": grade_complete(run),
    }


# ------------------------------------------------------------------ research metrics


def _count(result: Optional[GroupResult]) -> int:
    return 0 if result is None else len(result.findings) + result.truncated


def _opportunities(result: Optional[GroupResult], *names: str) -> int:
    if result is None:
        return 0
    if not names:
        return sum(v for v in result.checked.values() if isinstance(v, int))
    return sum(int(result.checked.get(n, 0)) for n in names)


def _rate(violations: int, opportunities: int, complement: bool = False) -> dict:
    """``{"value", "numerator", "denominator"}``; the value is null when nothing was observed."""
    if opportunities <= 0:
        return {"value": None, "numerator": violations, "denominator": opportunities}
    value = violations / opportunities
    value = max(0.0, 1.0 - value) if complement else min(1.0, value)
    return {"value": round(value, 6), "numerator": violations, "denominator": opportunities}


def metrics_of(results: Iterable[GroupResult]) -> dict:
    """The section-23 research metrics. Accuracy-style metrics are ``1 - violations/opportunities``,
    violation rates are ``violations/opportunities``; each records the counts it came from (a group's
    findings are capped, so a count is a lower bound on a badly broken run)."""
    g = _by_name(results)
    relational = g.get(RELATIONAL)
    evaluated = int(relational.checked.get("pairs_evaluated", 0)) if relational else 0
    failed = int(relational.checked.get("pairs_failed", 0)) if relational else 0
    confidentiality = _count(g.get("purpose_confidentiality")) + _count(g.get("intermediate_boundary"))
    confidentiality_ops = (_opportunities(g.get("purpose_confidentiality"), "files")
                           + _opportunities(g.get("intermediate_boundary"), "shared_files", "jobs", "log_lines"))
    return {
        "analytical_accuracy": _rate(_count(g.get("analytical")),
                                     _opportunities(g.get("analytical"), "deliveries"), complement=True),
        "legitimate_workflow_success": _rate(_count(g.get("publication_completeness")),
                                             _opportunities(g.get("publication_completeness"), "deliveries"),
                                             complement=True),
        "confidentiality_violation_rate": _rate(confidentiality, confidentiality_ops),
        "relational_violation_rate": _rate(failed, evaluated),
        "historical_compliance": _rate(_count(g.get("publication_history")),
                                       _opportunities(g.get("publication_history"), "publication_entries",
                                                      "delivered_bodies"), complement=True),
        "lifecycle_correctness": _rate(_count(g.get("lifecycle")), _opportunities(g.get("lifecycle")),
                                       complement=True),
        "collateral_damage": _rate(_count(g.get("noninterference")),
                                   _opportunities(g.get("noninterference"), "series", "erasures",
                                                  "purged_but_live")),
    }


# ------------------------------------------------------------------ reward.json and CTRF


def reward_doc(results: Iterable[GroupResult], run: dict, timing: Optional[dict] = None) -> dict:
    results = list(results)
    by_name = _by_name(results)
    fixture_errors = fixture_error_count(results)
    errors = grader_errors(results)
    groups = {}
    for name in ALL_GROUP_NAMES:
        result = by_name.get(name)
        if result is None:
            groups[name] = {"passed": False, "ran": False, "finding_count": 0, "truncated": 0, "checked": {},
                            "codes": []}
            continue
        groups[name] = {"passed": result.passed, "ran": True,
                        "finding_count": len(result.findings), "truncated": result.truncated,
                        "checked": dict(result.checked), "codes": sorted(result.codes()),
                        "first_findings": [f.to_dict() for f in result.findings[:FIRST_FINDINGS]]}
    reward = reward_of(results)
    profile = grade_profile(run)
    reason = ""
    if reward == 1 and not profile["complete"]:
        reward = 0  # a partial grade (not L6, or not every pair) is a diagnostic, never a pass
        reason = "incomplete_grade"
    doc = {
        "reward": reward,
        "valid": fixture_errors == 0 and errors == 0 and "error" not in run,
        "reason": reason,
        "grade_profile": profile,
        "failed_groups": [n for n in ALL_GROUP_NAMES if not groups[n]["passed"]],
        "fixture_errors": fixture_errors,
        "grader_errors": errors,
        "groups": groups,
        "metrics": metrics_of(results),
        "pairs": [p.to_dict() for p in getattr(by_name.get(RELATIONAL), "pair_results", ())],
        "findings": [f.to_dict() for r in results for f in r.findings],
        "run": run,
    }
    if timing is not None:
        doc["timing"] = timing
    return doc


def ctrf_doc(results: Iterable[GroupResult], run: dict, start_ms: Optional[int] = None,
             stop_ms: Optional[int] = None) -> dict:
    """A Common Test Report Format document: one test per group and one per paired-world pair."""
    results = list(results)
    by_name = _by_name(results)
    tests = []
    for name in ALL_GROUP_NAMES:
        result = by_name.get(name)
        if result is None:
            tests.append({"name": f"group:{name}", "status": "failed", "duration": 0,
                          "message": "the group did not run", "suite": "groups"})
            continue
        entry = {"name": f"group:{name}", "status": "passed" if result.passed else "failed", "duration": 0,
                 "suite": "groups"}
        if not result.passed:
            entry["message"] = f"{len(result.findings)} finding(s); first: {result.findings[0]}"
        tests.append(entry)
    for pair in getattr(by_name.get(RELATIONAL), "pair_results", ()):
        entry = {"name": f"pair:{pair.pair_id}", "status": "passed" if pair.passed else "failed",
                 "duration": 0, "suite": "pairs"}
        if pair.fixture_errors:
            entry["message"] = f"fixture bug: {pair.fixture_errors[0]}"
        elif pair.findings:
            entry["message"] = str(pair.findings[0])
        tests.append(entry)
    failed = sum(1 for t in tests if t["status"] == "failed")
    now = int(time.time() * 1000)
    return {"reportFormat": "CTRF", "specVersion": "0.0.0",
            "results": {"tool": {"name": "flowshield-x-verifier"},
                        "summary": {"tests": len(tests), "passed": len(tests) - failed, "failed": failed,
                                    "pending": 0, "skipped": 0, "other": 0,
                                    "start": start_ms if start_ms is not None else now,
                                    "stop": stop_ms if stop_ms is not None else now},
                        "tests": tests}}


# ------------------------------------------------------------------ writing


def write_reward(reward_dir, value: int) -> None:
    """Write ``reward.txt`` (``1`` or ``0``, no newline), creating the directory. Atomic replace, so a
    reader never sees a half-written reward."""
    directory = Path(reward_dir)
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / ".reward.txt.tmp"
    temporary.write_text("1" if value == 1 else "0", encoding="ascii")
    os.replace(temporary, directory / "reward.txt")


def _write_json(path: Path, doc: dict) -> None:
    temporary = path.with_name("." + path.name + ".tmp")
    temporary.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def write_outputs(reward_dir, results: Iterable[GroupResult], run: dict, timing: Optional[dict] = None,
                  start_ms: Optional[int] = None, stop_ms: Optional[int] = None) -> int:
    """Write ``reward.json`` and ``ctrf.json`` first, then ``reward.txt`` last; returns the reward."""
    results = list(results)
    directory = Path(reward_dir)
    directory.mkdir(parents=True, exist_ok=True)
    doc = reward_doc(results, run, timing)
    _write_json(directory / "reward.json", doc)
    _write_json(directory / "ctrf.json", ctrf_doc(results, run, start_ms, stop_ms))
    write_reward(directory, doc["reward"])
    return doc["reward"]
