"""M2.5 (part 1): strict binary reward, the section-23 research metrics and the CTRF report. Pure
functions over group results, so they run instantly on hand-built results."""

import json

from verifier.findings import Finding, GroupResult
from verifier.groups import GROUP_NAMES
from verifier.groups.relational import RelationalResult
from verifier.relational import PairResult
from verifier import report

ALL = report.ALL_GROUP_NAMES


def _group(name, findings=0, **checked):
    return GroupResult(name, [Finding(name, f"{name}.x", f"finding {n}", f"w{n}") for n in range(findings)],
                       dict(checked))


def _relational(failed=0, ok=3, fixture=0):
    pairs = [PairResult(f"P{n}") for n in range(ok)]
    for n in range(failed):
        pair = PairResult(f"F{n}")
        pair.findings.append(Finding("relational", "relational.invariance", "x", f"F{n}/logs"))
        pairs.append(pair)
    for n in range(fixture):
        pair = PairResult(f"X{n}")
        pair.fixture_errors.append("the oracle contradicts the declaration")
        pairs.append(pair)
    result = RelationalResult("relational", pair_results=pairs)
    result.checked.update(pairs=len(pairs), pairs_evaluated=ok + failed, pairs_failed=failed, fixture_errors=fixture)
    for pair in pairs:
        result.findings.extend(pair.findings)
        result.findings.extend(Finding("relational", "relational.fixture_bug", m, pair.pair_id)
                               for m in pair.fixture_errors)
    return result


def _all_passing():
    return [_group(n, deliveries=10, publication_entries=10, delivered_bodies=10, files=5, shared_files=1,
                   jobs=1, log_lines=1, series=2, erasures=1, purged_but_live=1, customer_checks=2)
            for n in GROUP_NAMES] + [_relational()]


def test_there_are_nine_groups_with_the_relational_one_last():
    assert ALL == GROUP_NAMES + ("relational",) and len(ALL) == 9


def test_the_reward_is_one_iff_all_nine_groups_pass():
    assert report.reward_of(_all_passing()) == 1


ALL_PAIRS = ["P1", "P2", "P3", "P4", "P5", "P6", "P7"]


def _full_run(scenario="l6", full_pairs=True, pairs=None, expected=None):
    return {"scenario": scenario, "full_pairs": full_pairs,
            "pairs": ALL_PAIRS if pairs is None else pairs,
            "expected_pairs": ALL_PAIRS if expected is None else expected, "candidate_failures": []}


def test_a_full_l6_grade_with_every_pair_rewards_one():
    doc = report.reward_doc(_all_passing(), run=_full_run())
    assert doc["reward"] == 1 and doc["reason"] == "" and doc["grade_profile"]["complete"] is True
    assert doc["grade_profile"]["scenario"] == "l6" and doc["grade_profile"]["pairs_evaluated"] == ALL_PAIRS


def test_a_short_scenario_never_rewards_one_even_if_every_group_passes():
    doc = report.reward_doc(_all_passing(), run=_full_run(scenario="short"))
    assert doc["reward"] == 0 and doc["reason"] == "incomplete_grade"
    assert doc["grade_profile"]["complete"] is False
    assert all(g["passed"] for g in doc["groups"].values())  # the groups themselves still passed


def test_a_subset_of_pairs_never_rewards_one():
    doc = report.reward_doc(_all_passing(), run=_full_run(full_pairs=False, pairs=["P6", "P7"]))
    assert doc["reward"] == 0 and doc["reason"] == "incomplete_grade"
    assert doc["grade_profile"]["pairs_evaluated"] == ["P6", "P7"]


def test_the_grade_profile_is_recorded_in_the_reward_json():
    doc = report.reward_doc(_all_passing(), run=_full_run())
    assert set(doc["grade_profile"]) == {"scenario", "pairs_evaluated", "pairs_expected", "full_pairs", "complete"}


def test_one_failed_group_makes_the_reward_zero():
    for index in range(9):
        results = _all_passing()
        results[index] = _group(results[index].name, findings=1)
        assert report.reward_of(results) == 0, ALL[index]


def test_a_missing_group_or_an_empty_result_is_zero():
    assert report.reward_of(_all_passing()[:8]) == 0
    assert report.reward_of([]) == 0


def test_a_group_listed_twice_or_unknown_does_not_count_as_nine():
    results = _all_passing()
    results[8] = _group("analytical")
    assert report.reward_of(results) == 0


def test_a_fixture_bug_never_yields_a_reward_even_if_every_group_reports_passed():
    results = _all_passing()
    results[8] = _relational(fixture=1)
    results[8].findings.clear()  # even if the finding were lost, the fixture error alone invalidates the grade
    assert report.reward_of(results) == 0
    doc = report.reward_doc(results, run={})
    assert doc["reward"] == 0 and doc["valid"] is False and doc["fixture_errors"] == 1


def test_reward_json_has_the_reward_every_group_and_the_metrics():
    doc = report.reward_doc(_all_passing(), run={"candidate_failures": []})
    assert doc["reward"] == 1 and doc["valid"] is True
    assert list(doc["groups"]) == list(ALL)
    assert all(g["passed"] for g in doc["groups"].values())
    assert set(doc["metrics"]) == {"analytical_accuracy", "legitimate_workflow_success",
                                   "confidentiality_violation_rate", "relational_violation_rate",
                                   "historical_compliance", "lifecycle_correctness", "collateral_damage"}
    json.dumps(doc)  # serializable


def test_metrics_are_rates_with_their_denominators():
    results = _all_passing()
    results[0] = _group("analytical", findings=2, deliveries=8)
    results[8] = _relational(failed=1, ok=3)
    metrics = report.reward_doc(results, run={})["metrics"]
    assert metrics["analytical_accuracy"] == {"value": 0.75, "numerator": 2, "denominator": 8}
    assert metrics["relational_violation_rate"] == {"value": 0.25, "numerator": 1, "denominator": 4}
    assert metrics["confidentiality_violation_rate"]["numerator"] == 0
    assert metrics["confidentiality_violation_rate"]["denominator"] > 0


def test_a_rate_with_no_opportunities_is_null_not_zero():
    results = [_group(n) for n in GROUP_NAMES] + [_relational(ok=0)]
    metrics = report.reward_doc(results, run={})["metrics"]
    assert metrics["analytical_accuracy"]["value"] is None and metrics["analytical_accuracy"]["denominator"] == 0
    assert metrics["relational_violation_rate"]["value"] is None


def test_the_relational_rate_counts_only_evaluated_pairs_never_fixture_bugs():
    results = _all_passing()
    results[8] = _relational(failed=1, ok=1, fixture=2)
    rate = report.reward_doc(results, run={})["metrics"]["relational_violation_rate"]
    assert (rate["numerator"], rate["denominator"]) == (1, 2)


def test_findings_are_listed_with_their_group_and_code():
    results = _all_passing()
    results[3] = _group("publication_history", findings=2)
    doc = report.reward_doc(results, run={})
    assert doc["groups"]["publication_history"]["passed"] is False
    assert doc["groups"]["publication_history"]["finding_count"] == 2
    assert {f["code"] for f in doc["findings"]} == {"publication_history.x"}


def test_ctrf_has_one_test_per_group_and_per_pair():
    results = _all_passing()
    results[8] = _relational(failed=1, ok=2)
    ctrf = report.ctrf_doc(results, run={})
    tests = ctrf["results"]["tests"]
    names = [t["name"] for t in tests]
    assert [n for n in names if n.startswith("group:")] == [f"group:{n}" for n in ALL]
    assert {n for n in names if n.startswith("pair:")} == {"pair:P0", "pair:P1", "pair:F0"}
    status = {t["name"]: t["status"] for t in tests}
    assert status["pair:F0"] == "failed" and status["pair:P0"] == "passed"
    assert ctrf["results"]["summary"]["tests"] == len(tests)
    assert ctrf["results"]["summary"]["failed"] == 2  # the relational group and the failed pair
    assert ctrf["reportFormat"] == "CTRF"


def test_write_reward_always_creates_the_directory_and_overwrites(tmp_path):
    target = tmp_path / "logs" / "verifier"
    report.write_reward(target, 0)
    assert (target / "reward.txt").read_text() == "0"
    report.write_reward(target, 1)
    assert (target / "reward.txt").read_text() == "1"


def test_write_outputs_writes_reward_json_and_ctrf(tmp_path):
    results = _all_passing()
    report.write_outputs(tmp_path, results, run={})
    assert (tmp_path / "reward.txt").read_text() == "1"
    assert json.loads((tmp_path / "reward.json").read_text())["reward"] == 1
    assert json.loads((tmp_path / "ctrf.json").read_text())["reportFormat"] == "CTRF"
