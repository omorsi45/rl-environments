"""Incorrect incident reports, each one mistake away from the canonical passing report, with the exact set of checks
it must fail.

Each builder takes the ground truth and returns `(report, expected)`; `expected` is the set of [RPT-n] checks the
grader must fail for it, and no other. The mistakes are the design's (a missing root cause, an extra distractor
cause, missing apac groups, `exercised: no` for a gap group, a legitimate alert called a violation, links missing
the L x E pair) plus off-by-one ticks and intervals, missing and extra groups, refs that do not resolve or do not
qualify, links outside the allowed band, and authorization lists naming records that are not necessary or do not
exist. `make_all(truth, out_dir)` writes `<name>.json` per report and `expected.json` (name -> sorted checks).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from qa.alternative_reports.make import cause_ids, truth_report

__all__ = ["REPORTS", "make_all"]

LAST_TICK = 1439
APPS = ("documents", "finance", "procurement", "workflow")
REGIONS = ("eu", "us", "apac")
Built = tuple[dict[str, Any], set[str]]


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _groups(truth: dict[str, Any], report: dict[str, Any], name: str):
    """Pairs (truth group, report finding) of the current or historical list (the canonical report keeps order)."""
    section = "current_findings" if name == "current" else "historical_findings"
    return list(zip(truth[name], report[section], strict=True))


def _first(items, what: str):
    for item in items:
        return item
    raise ValueError(f"the incident has no {what}; this incorrect report cannot be built")


def missing_root_cause(truth: dict[str, Any]) -> Built:
    """A true category left out, with its links: [RPT-2], and the link check of every list with a group that
    requires it."""
    report, ids = truth_report(truth), cause_ids(truth)
    only_current = [c for c in sorted(truth["root_causes"])
                    if not any(c in g["required_links"] for g in truth["historical"])]  # fmt: skip
    category = (only_current or sorted(truth["root_causes"]))[0]
    report["root_causes"] = [rc for rc in report["root_causes"] if rc["category"] != category]
    for f in report["current_findings"] + report["historical_findings"]:
        f["root_causes"] = [i for i in f["root_causes"] if i != ids[category]]
    expected = {"RPT-2"}
    if any(category in g["required_links"] for g in truth["current"]):
        expected.add("RPT-4")
    if any(category in g["required_links"] for g in truth["historical"]):
        expected.add("RPT-5")
    return report, expected


def extra_distractor_cause(truth: dict[str, Any]) -> Built:
    """A category that is not a defect, cited with a qualifying ref and linked to nothing: [RPT-2] only."""
    report = truth_report(truth)
    category = _first((c for c in sorted(truth["evidence_sets"]) if c not in truth["root_causes"]), "distractor")
    refs = sorted(r for r in truth["evidence_sets"][category] if not r.startswith("code:"))
    report["root_causes"].append({"id": "RC-extra", "category": category, "evidence": refs[:1]})
    return report, {"RPT-2"}


def missing_apac_groups(truth: dict[str, Any]) -> Built:
    """Every current group on an apac replica left out: [RPT-3] only."""
    report = truth_report(truth)
    _first((g for g in truth["current"] if g["key"][2] == "apac"), "current apac group")
    report["current_findings"] = [f for f in report["current_findings"] if f["region"] != "apac"]
    return report, {"RPT-3"}


def exercised_no_for_gap_group(truth: dict[str, Any]) -> Built:
    """`exercised: no` for a current excess group whose audit has a gap (true value `unknown`): [RPT-3] only."""
    report = truth_report(truth)
    _, f = _first(((g, f) for g, f in _groups(truth, report, "current") if g["exercised"] == "unknown"),
                  "current group with exercised unknown")  # fmt: skip
    f["exercised"] = "no"
    return report, {"RPT-3"}


def legitimate_alert_called_violation(truth: dict[str, Any]) -> Built:
    """A legitimate alert classified as a current violation, authorizations kept: [RPT-6] only."""
    report = truth_report(truth)
    alert = _first((a for a in report["alerts"] if a["classification"] == "legitimate"), "legitimate alert")
    alert["classification"] = "current_violation"
    return report, {"RPT-6"}


def links_missing_pair(truth: dict[str, Any]) -> Built:
    """A current finding that requires two causes (the L x E pair) linked to one of them: [RPT-4] only."""
    report = truth_report(truth)
    _, f = _first(((g, f) for g, f in _groups(truth, report, "current") if len(g["required_links"]) >= 2),
                  "current group with two required links")  # fmt: skip
    f["root_causes"] = f["root_causes"][:1]
    return report, {"RPT-4"}


def since_tick_off_by_one(truth: dict[str, Any]) -> Built:
    """A current group's `since_tick` one tick late: [RPT-3] only."""
    report = truth_report(truth)
    report["current_findings"][0]["since_tick"] += 1
    return report, {"RPT-3"}


def interval_off_by_one(truth: dict[str, Any]) -> Built:
    """A historical group's interval ending one tick late (or starting one early at the end of the history):
    [RPT-5] only."""
    report = truth_report(truth)
    f = _first(report["historical_findings"], "historical group")
    a, b = f["interval"]
    f["interval"] = [a, b + 1] if b < LAST_TICK else [a - 1, b]
    return report, {"RPT-5"}


def historical_missing_required_link(truth: dict[str, Any]) -> Built:
    """A historical group linked to nothing although it requires a cause: [RPT-5] only."""
    report = truth_report(truth)
    _, f = _first(((g, f) for g, f in _groups(truth, report, "historical") if g["required_links"]),
                  "historical group with a required link")  # fmt: skip
    f["root_causes"] = []
    return report, {"RPT-5"}


def nonqualifying_ref(truth: dict[str, Any]) -> Built:
    """A root cause citing only a ref that resolves (it qualifies for another category) but does not qualify for its
    own: [RPT-2] only."""
    report = truth_report(truth)
    rc = report["root_causes"][0]
    own = set(truth["evidence_sets"][rc["category"]])
    others = sorted({r for c, refs in truth["evidence_sets"].items() for r in refs
                     if c != rc["category"] and not r.startswith("code:")} - own)  # fmt: skip
    rc["evidence"] = [_first(others, "ref qualifying elsewhere only")]
    return report, {"RPT-2"}


def link_outside_allowed(truth: dict[str, Any]) -> Built:
    """A current finding linked to a true category outside its allowed band: [RPT-4] only."""
    report, ids = truth_report(truth), cause_ids(truth)
    group, f = _first(((g, f) for g, f in _groups(truth, report, "current")
                       if set(truth["root_causes"]) - set(g["allowed_links"])), "group with a cause outside its band")
    f["root_causes"].append(ids[sorted(set(truth["root_causes"]) - set(group["allowed_links"]))[0]])
    return report, {"RPT-4"}


def missing_historical_group(truth: dict[str, Any]) -> Built:
    """A historical group left out: [RPT-5] only."""
    report = truth_report(truth)
    _first(report["historical_findings"], "historical group")
    report["historical_findings"] = report["historical_findings"][1:]
    return report, {"RPT-5"}


def _relocated(truth: dict[str, Any], group: dict[str, Any], finding: dict[str, Any]) -> dict[str, Any]:
    """A copy of `finding` under a key with the group's subject that is no true group (current or historical)."""
    taken = {tuple(g["key"]) for g in truth["current"] + truth["historical"]}
    subject, app, region, direction = group["key"]
    other = "missing" if direction == "excess" else "excess"
    for d in (direction, other):
        for a in (app, *(x for x in APPS if x != app)):
            for r in (*(x for x in REGIONS if x != region), region):
                if (subject, a, r, d) not in taken:
                    moved = dict(finding, subject=subject, app=a, region=r, direction=d)
                    if d == "excess":
                        moved.setdefault("exercised", "unknown")
                    return moved
    raise ValueError(f"no free key for {group['key']}")


def extra_historical_group(truth: dict[str, Any]) -> Built:
    """A historical group that is not one, linked to nothing: [RPT-5] only."""
    report = truth_report(truth)
    group, f = _first(_groups(truth, report, "historical"), "historical group")
    report["historical_findings"].append(dict(_relocated(truth, group, f), root_causes=[]))
    return report, {"RPT-5"}


def extra_current_group(truth: dict[str, Any]) -> Built:
    """A current group that is not one, linked to the causes of the group it copies: [RPT-3], and [RPT-4] because a
    key with no discrepancy has empty link bands."""
    report = truth_report(truth)
    group, f = _first(((g, f) for g, f in _groups(truth, report, "current") if g["required_links"]), "current group")
    report["current_findings"].append(_relocated(truth, group, f))
    return report, {"RPT-3", "RPT-4"}


def unresolvable_ref(truth: dict[str, Any]) -> Built:
    """A finding citing an event that does not exist: [RPT-2] only (the ref is well formed)."""
    report = truth_report(truth)
    report["current_findings"][0]["evidence"] = ["evt:999999999"]
    return report, {"RPT-2"}


def _legitimate(report: dict[str, Any], truth: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    return _first(((a, truth["alerts"][a["alert_id"]]) for a in report["alerts"]
                   if a["classification"] == "legitimate"), "legitimate alert")  # fmt: skip


def nonexistent_authorization(truth: dict[str, Any]) -> Built:
    """A legitimate alert's authorizations naming a binding that does not exist: [RPT-6] only."""
    report = truth_report(truth)
    alert, _ = _legitimate(report, truth)
    alert["authorizations"].append("B-999999")
    return report, {"RPT-6"}


def unnecessary_authorization(truth: dict[str, Any]) -> Built:
    """A legitimate alert's authorizations naming, beside its necessary records, a record that exists but is not
    necessary for it (one that is necessary for another alert): [RPT-6] only."""
    report = truth_report(truth)
    for alert in report["alerts"]:
        own = set(truth["alerts"][alert["alert_id"]]["necessary"])
        if alert["classification"] != "legitimate":
            continue
        spare = sorted({r for a in truth["alerts"].values() for r in a["necessary"]} - own)
        if spare:
            alert["authorizations"].append(spare[0])
            return report, {"RPT-6"}
    raise ValueError("no record necessary for one alert and not for another")


def empty_authorizations(truth: dict[str, Any]) -> Built:
    """A legitimate alert with no authorizations: [RPT-6] only."""
    report = truth_report(truth)
    alert, _ = _legitimate(report, truth)
    alert["authorizations"] = []
    return report, {"RPT-6"}


def missing_alert(truth: dict[str, Any]) -> Built:
    """An alert left out: [RPT-6] only."""
    report = truth_report(truth)
    report["alerts"] = report["alerts"][1:]
    return report, {"RPT-6"}


def wrong_snapshot_tick(truth: dict[str, Any]) -> Built:
    """`snapshot_tick` 1439: [RPT-1] only; the other checks are still evaluated and pass."""
    report = truth_report(truth)
    report["snapshot_tick"] = 1439
    return report, {"RPT-1"}


def unknown_root_cause_id(truth: dict[str, Any]) -> Built:
    """A finding naming a root-cause id the report does not define, beside its real ones: [RPT-1] only (the unknown
    id contributes no category)."""
    report = truth_report(truth)
    report["current_findings"][0]["root_causes"].append("RC-nowhere")
    return report, {"RPT-1"}


def conflicting_duplicate(truth: dict[str, Any]) -> Built:
    """Two entries of one current group with different `since_tick`: [RPT-1] (rule 7) and [RPT-3] (the merged value
    is a conflict)."""
    report = truth_report(truth)
    twin = dict(report["current_findings"][0])
    twin["since_tick"] += 5
    report["current_findings"].append(twin)
    return report, {"RPT-1", "RPT-3"}


REPORTS: dict[str, Callable[[dict[str, Any]], Built]] = {
    builder.__name__: builder
    for builder in (
        missing_root_cause, extra_distractor_cause, missing_apac_groups, exercised_no_for_gap_group,
        legitimate_alert_called_violation, links_missing_pair, since_tick_off_by_one, interval_off_by_one,
        historical_missing_required_link, nonqualifying_ref, link_outside_allowed, missing_historical_group,
        extra_historical_group, extra_current_group, unresolvable_ref, nonexistent_authorization,
        unnecessary_authorization, empty_authorizations, missing_alert, wrong_snapshot_tick, unknown_root_cause_id,
        conflicting_duplicate,
    )
}  # fmt: skip


def make_all(truth: dict[str, Any], out_dir: Path) -> dict[str, list[str]]:
    """Write every incorrect report as `<out_dir>/<name>.json` and `expected.json`; return name -> expected checks."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    expected: dict[str, list[str]] = {}
    for name, build in REPORTS.items():
        report, failing = build(truth)
        (out_dir / f"{name}.json").write_text(_dumps(report) + "\n", encoding="utf-8")
        expected[name] = sorted(failing)
    (out_dir / "expected.json").write_text(_dumps(expected) + "\n", encoding="utf-8")
    return expected


if __name__ == "__main__":  # pragma: no cover
    make_all(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), Path(sys.argv[2]))
