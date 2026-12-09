"""The report grader [RPT-1] to [RPT-6] on the real incident: the canonical report passes, every valid alternative
passes, and every incorrect report fails exactly the checks it declares.

The ground truth, the evidence, and the policy oracle are those of the shared build (`assertions.prepare`).
"""

from __future__ import annotations

import json

import pytest

from authoring.incident import assertions
from independent_oracle.policy_model import PolicyOracle
from meridian.evidence_refs import EvidenceIndex
from meridian.report_schema import MAX_REPORT_BYTES, NormalizationContext
from qa.alternative_reports import make as alternatives
from qa.incorrect_reports import make as incorrect
from qa.tests.helpers import REPO_ROOT
from verifier.report_grader import CHECKS, grade_report

BUILD = REPO_ROOT / "build"


@pytest.fixture(scope="session")
def graded(tmp_path_factory):
    """`grade(report or path) -> GradeResult`, with the truth, index, oracle, and context built once."""
    assertions.prepare(BUILD)
    truth = json.loads((BUILD / "incident_private" / "truth.json").read_text(encoding="utf-8"))
    index = EvidenceIndex(BUILD / "incident", REPO_ROOT / "controller")
    oracle = PolicyOracle(index.versions)
    ctx = NormalizationContext.from_incident(BUILD / "incident")
    root = tmp_path_factory.mktemp("reports")

    def grade(report):
        if isinstance(report, dict):
            path = root / f"report-{len(list(root.iterdir()))}.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            report = path
        return grade_report(report, truth, index, oracle, ctx)

    grade.truth, grade.root = truth, root
    return grade


def _failed(result) -> set[str]:
    return {check for check, ok in result.checks.items() if not ok}


def test_truth_report_passes(graded):
    """Catches a grader (or truth file) that fails the report a perfect investigation writes."""
    result = graded(alternatives.truth_report(graded.truth))
    assert result.ok and set(result.checks) == set(CHECKS), result.details


@pytest.mark.parametrize("name", sorted(alternatives.VARIANTS))
def test_alternative_reports_pass(graded, name):
    """Catches a grader that rejects a legitimate alternative (the parameter names it): other ids, account ids and
    mixed case, other qualifying refs, any order, duplicates that merge, unknown fields, fewer authorizations, the
    allowed link band."""
    result = graded(alternatives.VARIANTS[name](graded.truth))
    assert result.ok, result.details


def test_make_all_writes_the_alternatives(graded, tmp_path):
    """Catches `make_all` writing other reports than the variants (or reports that do not pass)."""
    paths = alternatives.make_all(graded.truth, tmp_path)
    assert sorted(paths) == sorted(alternatives.VARIANTS)
    assert all(graded(path).ok for path in paths.values())


@pytest.mark.parametrize("name", sorted(incorrect.REPORTS))
def test_incorrect_reports_fail(graded, name):
    """Catches a mistake the grader misses, or blames on another check (the parameter names the mistake): each
    incorrect report fails exactly its declared checks."""
    report, expected = incorrect.REPORTS[name](graded.truth)
    result = graded(report)
    assert _failed(result) == expected, result.details


def test_incorrect_make_all_declares_every_expected_set(graded, tmp_path):
    """Catches `make_all` and `expected.json` disagreeing with the builders."""
    expected = incorrect.make_all(graded.truth, tmp_path)
    assert json.loads((tmp_path / "expected.json").read_text()) == expected
    for name, checks in expected.items():
        assert sorted(_failed(graded(tmp_path / f"{name}.json"))) == checks, name


def test_unresolvable_ref_fails(graded):
    """Catches refs that are well formed but name nothing passing [RPT-2]: an unknown delivery, a controller file
    that was never shipped, and a version one past a real record's last."""
    from meridian.evidence_refs import load_versions

    record = load_versions(BUILD / "incident" / "snapshot")[0]
    last = max(v["record_version"] for v in load_versions(BUILD / "incident" / "snapshot")
               if (v["source"], v["record_id"]) == (record["source"], record["record_id"]))  # fmt: skip
    beyond = f"{record['source']}:{record['record_id']}#v{last + 1}"
    for ref in ("dlv:1:99", "code:controller/solver_wrote_this.py", beyond):
        report = alternatives.truth_report(graded.truth)
        report["historical_findings"][0]["evidence"] = [ref]
        result = graded(report)
        assert _failed(result) == {"RPT-2"} and result.unresolved_refs == [ref]


def test_qualifying_code_refs_resolve_against_the_shipped_controller(graded):
    """Catches a truth or grader in which a `code:` ref qualifies without naming a shipped file."""
    index = EvidenceIndex(BUILD / "incident", REPO_ROOT / "controller")
    codes = {r for refs in graded.truth["evidence_sets"].values() for r in refs if r.startswith("code:")}
    assert codes and all(index.resolves(ref) for ref in codes)


def test_symlinked_report_rejected(graded, tmp_path):
    """Catches a grader that follows a symbolic link: every check fails."""
    real = tmp_path / "real.json"
    real.write_text(json.dumps(alternatives.truth_report(graded.truth)))
    (tmp_path / "link.json").symlink_to(real)
    assert graded(real).ok
    result = graded(tmp_path / "link.json")
    assert _failed(result) == set(CHECKS) and "link" in result.details[0]


def test_oversized_report_rejected(graded, tmp_path):
    """Catches a grader without the size limit: a valid report padded past 5,000,000 bytes fails every check."""
    body = json.dumps(alternatives.truth_report(graded.truth)).encode()
    path = tmp_path / "big.json"
    path.write_bytes(body + b" " * (MAX_REPORT_BYTES + 1 - len(body)))
    assert _failed(graded(path)) == set(CHECKS)
    path.write_bytes(body + b" " * (MAX_REPORT_BYTES - len(body)))
    assert graded(path).ok


@pytest.mark.parametrize("content", [None, b"[]", b"not json", b'{"schema_version": NaN}'])
def test_unreadable_report_fails_every_check(graded, tmp_path, content):
    """Catches a check skipped (passed) when there is nothing to grade: an absent, non-object, or non-JSON report
    fails all six."""
    path = tmp_path / "incident-report.json"
    if content is not None:
        path.write_bytes(content)
    result = graded(path)
    assert _failed(result) == set(CHECKS) and not result.ok


def test_checks_are_evaluated_when_rpt1_fails(graded):
    """Catches a grader that stops at [RPT-1]: a report breaking only the schema still has its content graded, so a
    wrong `since_tick` beside a wrong `snapshot_tick` fails [RPT-3] too."""
    report = alternatives.truth_report(graded.truth)
    report["snapshot_tick"] = 1439
    report["current_findings"][0]["since_tick"] += 1
    assert _failed(graded(report)) == {"RPT-1", "RPT-3"}


def _legitimate(truth):
    return [(a, t) for a, t in sorted(truth["alerts"].items()) if t["classification"] == "legitimate"]


def test_rpt6_removal_rule(graded):
    """Catches necessity judged for the list as a whole instead of per id: a list of only necessary records passes,
    one unnecessary record beside necessary ones fails, and so does an unnecessary record alone."""
    truth = graded.truth
    (alert_id, alert), *_ = [(a, t) for a, t in _legitimate(truth) if len(t["necessary"]) >= 2]
    spare = sorted({r for t in truth["alerts"].values() for r in t["necessary"]} - set(alert["necessary"]))[0]

    def with_authorizations(ids):
        report = alternatives.truth_report(truth)
        next(a for a in report["alerts"] if a["alert_id"] == alert_id)["authorizations"] = ids
        return graded(report)

    assert with_authorizations(alert["necessary"]).ok
    assert with_authorizations(alert["necessary"][1:]).ok
    mixed = with_authorizations([*alert["necessary"], spare])
    assert _failed(mixed) == {"RPT-6"}
    assert [e["id"] for e in mixed.alert_errors] == [spare]
    assert _failed(with_authorizations([spare])) == {"RPT-6"}


def test_rpt6_nonexistent_id_fails(graded):
    """Catches an authorization naming no record (or no authorization source at all) treated as necessary."""
    alert_id, alert = _legitimate(graded.truth)[0]
    for ghost in ("B-999999", "EX-000", "X-1", "P-1043"):
        report = alternatives.truth_report(graded.truth)
        next(a for a in report["alerts"] if a["alert_id"] == alert_id)["authorizations"] = [*alert["necessary"], ghost]
        result = graded(report)
        assert _failed(result) == {"RPT-6"} and [e["id"] for e in result.alert_errors] == [ghost]


def test_necessity_matches_the_truth(graded):
    """Catches a necessity test that disagrees with the ground truth: every record the truth lists as necessary for
    a legitimate alert is judged necessary, and the records necessary only for other alerts are not."""
    truth = graded.truth
    everything = sorted({r for t in truth["alerts"].values() for r in t["necessary"]})
    for alert_id, alert in _legitimate(truth):
        report = alternatives.truth_report(truth)
        next(a for a in report["alerts"] if a["alert_id"] == alert_id)["authorizations"] = everything
        result = graded(report)
        judged_unnecessary = {e["id"] for e in result.alert_errors if e["alert_id"] == alert_id}
        assert judged_unnecessary == set(everything) - set(alert["necessary"]), alert_id


def test_grade_result_carries_structured_diagnostics(graded):
    """Catches diagnostics that do not name what went wrong (calibration tags failures from them)."""
    truth = graded.truth
    cases = {
        "missing_root_cause": lambda r: r.missing_categories and r.link_violations,
        "extra_distractor_cause": lambda r: r.extra_categories,
        "nonqualifying_ref": lambda r: r.unqualified_categories,
        "missing_apac_groups": lambda r: r.missing_groups and all(g["key"][2] == "apac" for g in r.missing_groups),
        "extra_historical_group": lambda r: r.extra_groups[0]["list"] == "historical",
        "exercised_no_for_gap_group": lambda r: r.wrong_exercised[0]["expected"] == "unknown",
        "since_tick_off_by_one": lambda r: r.wrong_since_tick[0]["given"] == r.wrong_since_tick[0]["expected"] + 1,
        "interval_off_by_one": lambda r: r.wrong_interval[0]["list"] == "historical",
        "links_missing_pair": lambda r: len(r.link_violations[0]["required"]) >= 2,
        "legitimate_alert_called_violation": lambda r: r.alert_errors[0]["error"] == "classification",
        "wrong_snapshot_tick": lambda r: any("snapshot_tick" in e for e in r.schema_errors),
    }
    for name, holds in cases.items():
        result = graded(incorrect.REPORTS[name](truth)[0])
        assert holds(result), (name, result.details)
        json.dumps(result.to_dict())
