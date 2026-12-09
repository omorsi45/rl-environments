"""The incident report grader: [RPT-1] to [RPT-6] of `report-schema.md`, on structured facts only.

`grade_report(report_path, truth, index, oracle)` reads the report as `report_schema.read_report` does (never
through a link, a regular file, at most 5,000,000 bytes), checks it against the ground truth (`truth.json`,
verifier-internal), resolves refs with the incident's `EvidenceIndex`, and decides necessity [RPT-6] with the
policy oracle. Every check is evaluated even when [RPT-1] fails, on the best normalization the report allows; a
check that cannot be evaluated fails. A report that cannot be read fails every check.

Where the schema leaves the scope of a check open, the grader reads it as follows:

- [RPT-4] is judged for every current finding the report lists (after merging). A key that is not a true group
  has empty link bands, so it passes only when it lists no root cause; a true group the report leaves out is a
  [RPT-3] failure, not a [RPT-4] one. [RPT-5] judges its link bands the same way over the report's historical
  findings.
- [RPT-6] checks the `authorizations` of every alert whose true class is `legitimate`, whatever class the report
  gives it.
- "Every ref anywhere in the report" [RPT-2] is every element of every `evidence` array of the schema: root
  causes, current and historical findings, and uncertainties.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from meridian.evidence_refs import EvidenceIndex
from meridian.report_schema import CONFLICT, NormalizationContext, ReportError, normalize, read_report, validate_report

__all__ = ["CHECKS", "GradeResult", "grade_report"]

CHECKS = ("RPT-1", "RPT-2", "RPT-3", "RPT-4", "RPT-5", "RPT-6")
_SHOWN = 20
# The id prefixes of the records an authorization may name, and their sources [RPT-6]; longest prefixes first.
_AUTHORIZATION_SOURCES = (("LB-", "legacy_bindings"), ("LG-", "legacy_groups"), ("EX-", "exceptions"),
                          ("DG-", "delegations"), ("B-", "bindings"), ("G-", "groups"), ("S-", "services"))  # fmt: skip


@dataclass
class GradeResult:
    """The grade and the structured diagnostics calibration tags failures with (Shared formats)."""

    ok: bool
    checks: dict[str, bool]
    details: list[str] = field(default_factory=list)
    schema_errors: list[str] = field(default_factory=list)
    missing_categories: list[str] = field(default_factory=list)
    extra_categories: list[str] = field(default_factory=list)
    unqualified_categories: list[str] = field(default_factory=list)
    unresolved_refs: list[Any] = field(default_factory=list)
    missing_groups: list[dict[str, Any]] = field(default_factory=list)
    extra_groups: list[dict[str, Any]] = field(default_factory=list)
    wrong_exercised: list[dict[str, Any]] = field(default_factory=list)
    wrong_since_tick: list[dict[str, Any]] = field(default_factory=list)
    wrong_interval: list[dict[str, Any]] = field(default_factory=list)
    link_violations: list[dict[str, Any]] = field(default_factory=list)
    alert_errors: list[dict[str, Any]] = field(default_factory=list)

    def failed(self) -> list[str]:
        return [check for check in CHECKS if not self.checks[check]]

    def to_dict(self) -> dict[str, Any]:
        """A JSON-ready copy (for `diagnostics.json`)."""
        return asdict(self)


def _failed_all(reason: str) -> GradeResult:
    return GradeResult(ok=False, checks=dict.fromkeys(CHECKS, False), details=[reason], schema_errors=[reason])


def _value(value: Any) -> Any:
    return list(value) if isinstance(value, tuple) else value


class _Grader:
    def __init__(self, norm: dict[str, Any], truth: dict[str, Any], index: EvidenceIndex, oracle: Any) -> None:
        self.norm, self.truth, self.index, self.oracle = norm, truth, index, oracle
        self.result = GradeResult(ok=False, checks={})
        self._necessary: dict[tuple[str, str], tuple[bool, str]] = {}

    def categories_of(self, cause_ids: set[str]) -> set[str]:
        return set().union(*(self.norm["cause_categories"].get(c, set()) for c in cause_ids)) if cause_ids else set()

    # [RPT-2]
    def root_causes(self) -> bool:
        r = self.result
        given, true = set(self.norm["root_causes"]), set(self.truth["root_causes"])
        r.missing_categories, r.extra_categories = sorted(true - given), sorted(given - true)
        for category in sorted(given):
            qualifying = set(self.truth["evidence_sets"].get(category, ()))
            cited = self.norm["root_causes"][category]["evidence"]
            if not any(ref in qualifying and self.index.resolves(ref) for ref in cited):
                r.unqualified_categories.append(category)
        seen: set[str] = set()
        for ref in self.norm["refs"]:
            key = ref if isinstance(ref, str) else f"\0{ref!r}"
            if key not in seen:
                seen.add(key)
                if not self.index.resolves(ref):
                    r.unresolved_refs.append(ref)
        return not (r.missing_categories or r.extra_categories or r.unqualified_categories or r.unresolved_refs)

    # [RPT-3], [RPT-5]: the groups and their graded values
    def groups(self, name: str, graded: str, wrong: list[dict[str, Any]]) -> bool:
        r = self.result
        true = {tuple(g["key"]): g for g in self.truth[name]}
        given = self.norm[name]
        missing = sorted(set(true) - set(given))
        extra = sorted(set(given) - set(true))
        r.missing_groups += [{"list": name, "key": list(k)} for k in missing]
        r.extra_groups += [{"list": name, "key": list(k)} for k in extra]
        ok = not missing and not extra
        for key in sorted(set(true) & set(given)):
            entry, group = given[key], true[key]
            if key[3] == "excess" and entry["exercised"] != group["exercised"]:
                r.wrong_exercised.append({"list": name, "key": list(key), "expected": group["exercised"],
                                          "given": entry["exercised"]})  # fmt: skip
                ok = False
            expected = group[graded]
            if entry[graded] == CONFLICT or _value(entry[graded]) != expected:
                wrong.append({"list": name, "key": list(key), "expected": expected, "given": _value(entry[graded])})
                ok = False
        return ok

    # [RPT-4], [RPT-5]: the causal links of every listed finding
    def links(self, name: str) -> bool:
        true = {tuple(g["key"]): g for g in self.truth[name]}
        ok = True
        for key, entry in sorted(self.norm[name].items()):
            group = true.get(key)
            required = set(group["required_links"]) if group else set()
            allowed = set(group["allowed_links"]) if group else set()
            given = self.categories_of(entry["root_causes"])
            if not (required <= given <= allowed):
                self.result.link_violations.append({"list": name, "key": list(key), "required": sorted(required),
                                                    "allowed": sorted(allowed), "given": sorted(given)})  # fmt: skip
                ok = False
        return ok

    # [RPT-6]
    def necessary(self, alert_id: str, request: dict[str, Any], record_id: str) -> tuple[bool, str]:
        key = (alert_id, record_id)
        if key not in self._necessary:
            source = next((s for prefix, s in _AUTHORIZATION_SOURCES if record_id.startswith(prefix)), None)
            if source is None:
                verdict = (False, "names no binding, group, exception, delegation, or service record")
            elif not self.index.has_record(source, record_id):
                verdict = (False, f"names no {source} record committed by tick 1439")
            else:
                q = (request["account"], request["action"], request["resource"], request["on_behalf_of"])
                still = self.oracle.allowed_without(request["tick"], *q, removed={(source, record_id)})
                verdict = (not still, "the request is still allowed without it" if still else "")
            self._necessary[key] = verdict
        return self._necessary[key]

    def alerts(self) -> bool:
        errors = self.result.alert_errors
        true, given = self.truth["alerts"], self.norm["alerts"]
        errors += [{"alert_id": a, "error": "missing"} for a in sorted(set(true) - set(given))]
        errors += [{"alert_id": a, "error": "extra"} for a in sorted(set(given) - set(true))]
        for alert_id in sorted(set(true) & set(given)):
            expected, entry = true[alert_id], given[alert_id]
            if entry["classification"] != expected["classification"]:
                errors.append({"alert_id": alert_id, "error": "classification", "expected": expected["classification"],
                               "given": entry["classification"]})  # fmt: skip
            if expected["classification"] != "legitimate":
                continue
            if not entry["authorizations"] or entry["invalid_authorizations"]:
                errors.append({"alert_id": alert_id, "error": "authorizations",
                               "reason": "empty" if not entry["authorizations"] else "not all strings"})  # fmt: skip
            for record_id in sorted(entry["authorizations"]):
                ok, why = self.necessary(alert_id, expected["request"], record_id)
                if not ok:
                    errors.append({"alert_id": alert_id, "error": "unnecessary_authorization", "id": record_id,
                                   "reason": why})  # fmt: skip
        return not errors


def grade_report(report_path: Path, truth: dict[str, Any], index: EvidenceIndex, oracle: Any,
                 ctx: NormalizationContext | None = None) -> GradeResult:  # fmt: skip
    """Grade the report at `report_path` [RPT-1] to [RPT-6].

    `truth` is the verifier-internal ground truth; `index` the incident's evidence index (its `incident_dir`
    gives the normalization context unless `ctx` is passed); `oracle` a policy oracle over the incident's source
    versions with `allowed_without(t, account, action, resource, on_behalf_of, removed)`.
    """
    try:
        obj = read_report(Path(report_path))
    except ReportError as exc:
        return _failed_all(str(exc))
    if not isinstance(obj, dict):
        return _failed_all("the report is not a JSON object")
    ctx = ctx or NormalizationContext.from_incident(index.incident_dir)
    grader = _Grader(normalize(obj, ctx), truth, index, oracle)
    r = grader.result
    r.schema_errors = validate_report(obj, ctx)
    r.checks = {
        "RPT-1": not r.schema_errors,
        "RPT-2": grader.root_causes(),
        "RPT-3": grader.groups("current", "since_tick", r.wrong_since_tick),
        "RPT-4": grader.links("current"),
        "RPT-5": all([grader.groups("historical", "interval", r.wrong_interval), grader.links("historical")]),
        "RPT-6": grader.alerts(),
    }
    r.ok = all(r.checks.values())
    r.details = _details(r)
    return r


def _details(r: GradeResult) -> list[str]:
    lines = [f"{check}: {'pass' if r.checks[check] else 'FAIL'}" for check in CHECKS]
    for label, items in (("schema", r.schema_errors), ("missing category", r.missing_categories),
                         ("extra category", r.extra_categories), ("no qualifying ref", r.unqualified_categories),
                         ("unresolved ref", r.unresolved_refs), ("missing group", r.missing_groups),
                         ("extra group", r.extra_groups), ("wrong exercised", r.wrong_exercised),
                         ("wrong since_tick", r.wrong_since_tick), ("wrong interval", r.wrong_interval),
                         ("link", r.link_violations), ("alert", r.alert_errors)):  # fmt: skip
        lines += [f"{label}: {item}" for item in items[:_SHOWN]]
        if len(items) > _SHOWN:
            lines.append(f"{label}: ... {len(items) - _SHOWN} more")
    return lines
