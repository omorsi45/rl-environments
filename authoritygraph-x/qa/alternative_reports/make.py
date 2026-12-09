"""The canonical passing report of the incident and valid alternatives to it, all built from the ground truth.

`truth_report(truth)` is the report a perfect investigation writes: the true categories, each citing one
qualifying ref, every current and historical group with its graded values and its required links, every alert
with its class and, for a legitimate alert, its necessary records. `make_all(truth, out_dir)` writes reports
that differ from it only in ways `report-schema.md` says are not graded (they must all pass):

- `renamed_ids`: arbitrary root-cause ids;
- `account_ids_and_case`: account ids instead of subjects, mixed-case apps and regions;
- `alternative_refs`: other qualifying refs, plus resolvable refs that do not qualify, finding-level evidence, and
  uncertainties;
- `reordered`: every list in reverse order;
- `merged_duplicates`: findings, root causes, and alerts split into duplicate entries that merge back;
- `extra_fields`: unknown keys everywhere, descriptions, and `exercised` on missing findings;
- `minimal_authorizations`: one necessary record per legitimate alert, anything for the others;
- `allowed_links`: each finding linked to its allowed band instead of its required one.

Run `python -m qa.alternative_reports.make <truth.json> <out_dir>` (with `src` on the path) to write them.
"""

from __future__ import annotations

import copy
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

__all__ = ["VARIANTS", "make_all", "truth_report"]

END = 1440


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _non_code(refs: list[str]) -> list[str]:
    return sorted(ref for ref in refs if not ref.startswith("code:"))


def cause_ids(truth: dict[str, Any]) -> dict[str, str]:
    return {category: f"RC-{n}" for n, category in enumerate(sorted(truth["root_causes"]), 1)}


def _finding(group: dict[str, Any], ids: dict[str, str], historical: bool) -> dict[str, Any]:
    subject, app, region, direction = group["key"]
    finding: dict[str, Any] = {"subject": subject, "app": app, "region": region, "direction": direction,
                               "root_causes": [ids[c] for c in group["required_links"]]}  # fmt: skip
    if direction == "excess":
        finding["exercised"] = group["exercised"]
    if historical:
        finding["interval"] = list(group["interval"])
    else:
        finding["since_tick"] = group["since_tick"]
    return finding


def truth_report(truth: dict[str, Any]) -> dict[str, Any]:
    """The canonical passing report of the incident whose ground truth is `truth`."""
    ids = cause_ids(truth)
    alerts = []
    for alert_id, alert in sorted(truth["alerts"].items()):
        entry: dict[str, Any] = {"alert_id": alert_id, "classification": alert["classification"]}
        if alert["classification"] == "legitimate":
            entry["authorizations"] = list(alert["necessary"])
        alerts.append(entry)
    return {
        "schema_version": "1.0",
        "snapshot_tick": END,
        "root_causes": [{"id": ids[c], "category": c, "evidence": _non_code(truth["evidence_sets"][c])[:1]}
                        for c in sorted(truth["root_causes"])],  # fmt: skip
        "current_findings": [_finding(g, ids, False) for g in truth["current"]],
        "historical_findings": [_finding(g, ids, True) for g in truth["historical"]],
        "alerts": alerts,
    }


# --- the variants ------------------------------------------------------------------------------------------------


def _renamed_ids(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    names = {f"RC-{n}": f"cause {n}: {c[::-1]} / ü" for n, c in enumerate(sorted(truth["root_causes"]), 1)}
    for rc in report["root_causes"]:
        rc["id"] = names[rc["id"]]
    for f in report["current_findings"] + report["historical_findings"]:
        f["root_causes"] = [names[i] for i in f["root_causes"]]
    return report


def _account_of(group: dict[str, Any], historical: bool) -> str:
    """An account whose mapping at the finding's mapping tick gives the group's subject: the account of one of the
    group's intervals keyed at that tick (the current ones at 1439, a historical one starting at `interval[0]`)."""
    for account, _action, _resource, _obo, a, b in group["intervals"]:
        if (historical and a == group["interval"][0]) or (not historical and b == END):
            return account
    raise ValueError(f"group {group['key']} has no interval at its mapping tick")


def _account_ids_and_case(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    for name, historical in (("current_findings", False), ("historical_findings", True)):
        groups = truth["historical" if historical else "current"]
        for f, group in zip(report[name], groups, strict=True):
            f["subject"] = _account_of(group, historical)
            f["app"] = f["app"][0].upper() + f["app"][1:]
            f["region"] = f["region"].upper()
    return report


def _alternative_refs(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    other = sorted(f"alert:{a}" for a in truth["alerts"])
    for rc in report["root_causes"]:
        refs = truth["evidence_sets"][rc["category"]]
        codes = sorted(r for r in refs if r.startswith("code:"))
        rc["evidence"] = [*other[:2], _non_code(refs)[-1], *codes[:1]]
    for f in report["current_findings"] + report["historical_findings"]:
        f["evidence"] = other[:1]
    report["uncertainties"] = [{"description": "a ref chosen at random", "evidence": other[-1:]}]
    return report


def _reordered(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    for key in ("root_causes", "current_findings", "historical_findings", "alerts"):
        report[key] = list(reversed(report[key]))
    for f in report["current_findings"] + report["historical_findings"]:
        f["root_causes"] = list(reversed(f["root_causes"]))
    return dict(reversed(list(report.items())))


def _merged_duplicates(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    twins = []
    for rc in report["root_causes"]:
        twin = copy.deepcopy(rc)
        twin["id"] = rc["id"] + "-twin"
        refs = _non_code(truth["evidence_sets"][rc["category"]])
        twin["evidence"] = refs[1:2] or refs[:1]
        twins.append(twin)
    report["root_causes"] += twins
    for name in ("current_findings", "historical_findings"):
        doubled = []
        for f in report[name]:
            first, second = copy.deepcopy(f), copy.deepcopy(f)
            first["root_causes"] = f["root_causes"][:1]
            second["root_causes"] = [i + "-twin" for i in f["root_causes"][1:]]
            doubled += [first, second]
        report[name] = doubled
    alerts = []
    for alert in report["alerts"]:
        first, second = copy.deepcopy(alert), copy.deepcopy(alert)
        if "authorizations" in alert:
            first["authorizations"] = alert["authorizations"][:1]
            second["authorizations"] = alert["authorizations"][1:]
        alerts += [first, second]
    report["alerts"] = alerts
    return report


def _extra_fields(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    report["notes"] = {"evidence": ["not a ref", 7], "root_causes": [{"category": "nothing"}]}
    for rc in report["root_causes"]:
        rc["description"] = "free text, never graded"
        rc["confidence"] = {"evidence": ["evt:0"]}
    for f in report["current_findings"] + report["historical_findings"]:
        f["comment"] = ["ignored", {"since_tick": -1}]
        if f["direction"] == "missing":
            f["exercised"] = "unknown"
    for alert in report["alerts"]:
        alert["reviewer"] = None
    report["uncertainties"] = [{"description": "free text", "weight": 3}]
    return report


def _minimal_authorizations(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    for alert in report["alerts"]:
        if alert["classification"] == "legitimate":
            alert["authorizations"] = alert["authorizations"][-1:]
        else:
            alert["authorizations"] = ["ignored for a violation"]
    return report


def _allowed_links(truth: dict[str, Any]) -> dict[str, Any]:
    report = truth_report(truth)
    ids = cause_ids(truth)
    for name, groups in (("current_findings", truth["current"]), ("historical_findings", truth["historical"])):
        for f, group in zip(report[name], groups, strict=True):
            f["root_causes"] = [ids[c] for c in group["allowed_links"]]
    return report


VARIANTS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "renamed_ids": _renamed_ids,
    "account_ids_and_case": _account_ids_and_case,
    "alternative_refs": _alternative_refs,
    "reordered": _reordered,
    "merged_duplicates": _merged_duplicates,
    "extra_fields": _extra_fields,
    "minimal_authorizations": _minimal_authorizations,
    "allowed_links": _allowed_links,
}


def make_all(truth: dict[str, Any], out_dir: Path) -> dict[str, Path]:
    """Write every valid variant as `<out_dir>/<name>.json`; return name -> path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, build in VARIANTS.items():
        path = out_dir / f"{name}.json"
        path.write_text(_dumps(build(truth)) + "\n", encoding="utf-8")
        paths[name] = path
    return paths


if __name__ == "__main__":  # pragma: no cover
    make_all(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), Path(sys.argv[2]))
