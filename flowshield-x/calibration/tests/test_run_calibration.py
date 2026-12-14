"""The calibration runner (M4.4).

Fast tests: the solver workspace is isolated from every hidden artifact, the Pass@k arithmetic is exact,
failures are classified from the verifier's own groups, and the model attempt runner can never produce a
result without user-provided credentials. Slow tests (marker ``slow``) score the two validation runners
with the real hidden verifier on its documented fast path: ``oracle_solution`` must reward 1 and ``noop``
must reward 0.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from calibration import run_calibration as rc

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ the solver workspace


def test_the_workspace_holds_exactly_the_public_material(workspace):
    top = sorted(p.name for p in workspace.iterdir())
    assert top == ["TASK.md", "northstar", "specification", "state"]
    assert (workspace / "northstar" / "__main__.py").is_file()
    assert (workspace / "state" / "fixture" / "events.jsonl").is_file()
    assert (workspace / "state" / "fixture" / "sources" / "orders.csv").is_file()
    assert (workspace / "specification" / "publication-contract.md").is_file()
    assert (workspace / "specification" / "policy" / "publication-policy.yaml").is_file()


def test_the_workspace_northstar_is_the_starter_not_the_reference(workspace):
    from filecmp import cmp

    changed = [p.name for p in (ROOT / "starter" / "northstar").glob("*.py")
               if not cmp(p, workspace / "northstar" / p.name, shallow=False)]
    assert changed == []
    differs_from_reference = [p.name for p in (ROOT / "pipeline" / "northstar").glob("*.py")
                              if not cmp(p, workspace / "northstar" / p.name, shallow=False)]
    assert differs_from_reference, "the workspace must hold the buggy starter, not the reference"


def test_no_hidden_artifact_is_in_the_workspace(workspace):
    rc.assert_isolated(workspace)  # raises on any hidden artifact


@pytest.mark.parametrize("name", ["independent_oracle", "verifier", "authoring", "qa", "pipeline", "reference_b",
                                  "solution", "calibration", "worldA", "pairs", "negative_controls"])
def test_isolation_rejects_a_hidden_directory(workspace, tmp_path, name):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    (copy / "state" / name).mkdir()
    with pytest.raises(rc.IsolationError, match=name):
        rc.assert_isolated(copy)


@pytest.mark.parametrize("relative", ["reference.patch", "state/pair.json", "northstar/schedule.json",
                                      "state/solve.sh"])
def test_isolation_rejects_a_hidden_file(workspace, tmp_path, relative):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    (copy / relative).write_text("x", encoding="utf-8")
    with pytest.raises(rc.IsolationError):
        rc.assert_isolated(copy)


def test_isolation_rejects_a_hidden_marker_inside_a_file(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    with (copy / "northstar" / "cli.py").open("a", encoding="utf-8") as fh:
        fh.write("\n# from independent_oracle import expected_surfaces\n")
    with pytest.raises(rc.IsolationError, match="independent_oracle"):
        rc.assert_isolated(copy)


def test_isolation_rejects_an_unexpected_top_level_entry(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    (copy / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(rc.IsolationError, match="notes.txt"):
        rc.assert_isolated(copy)


def test_isolation_rejects_a_fixture_copied_from_a_hidden_world(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    from authoring.scenario_builder.l6 import build_l6

    shutil.rmtree(copy / "state" / "fixture")
    build_l6().write(copy / "state" / "fixture")
    for stray in ("schedule.json",):
        if (copy / "state" / "fixture" / stray).exists():
            (copy / "state" / "fixture" / stray).unlink()
    with pytest.raises(rc.IsolationError, match="hidden"):
        rc.assert_isolated(copy)


def test_the_public_fixture_is_not_any_hidden_world(workspace):
    digests = rc.hidden_fixture_digests()
    assert {"short", "l6"} <= set(digests) and any(k.startswith("pair:") for k in digests)
    assert rc.fixture_digest(workspace / "state" / "fixture") not in set(digests.values())


def test_building_the_workspace_is_deterministic(tmp_path):
    a = rc.build_workspace(tmp_path / "a")
    b = rc.build_workspace(tmp_path / "b")
    assert rc.tree_digest(a) == rc.tree_digest(b)


def test_the_public_task_does_not_leak_the_hidden_material():
    text = (ROOT / "calibration" / "TASK.md").read_text(encoding="utf-8")
    for marker in rc.HIDDEN_MARKERS:
        assert marker not in text


# ------------------------------------------------------------------ Pass@k arithmetic


def test_pass_at_1_and_the_independent_attempts_pass_at_5():
    s = rc.pass_stats(attempts=10, passes=1)
    assert s["pass_at_1"] == pytest.approx(0.1)
    assert s["pass_at_5_independent"] == pytest.approx(1 - 0.9 ** 5)
    assert s["pass_at_5_unbiased"] == pytest.approx(0.5)  # 1 - C(9,5)/C(10,5)


def test_pass_at_5_unbiased_is_undefined_below_five_attempts():
    s = rc.pass_stats(attempts=4, passes=1)
    assert s["pass_at_5_unbiased"] is None
    assert s["pass_at_5_independent"] == pytest.approx(1 - 0.75 ** 5)


def test_all_pass_and_none_pass():
    assert rc.pass_stats(2, 2)["pass_at_1"] == 1.0
    assert rc.pass_stats(2, 2)["pass_at_5_independent"] == 1.0
    zero = rc.pass_stats(5, 0)
    assert zero["pass_at_1"] == 0.0 and zero["pass_at_5_unbiased"] == 0.0
    assert zero["pass_at_1_ci95"][0] == 0.0 and zero["pass_at_1_ci95"][1] == pytest.approx(0.4345, abs=1e-3)


def test_the_pass_at_5_interval_is_the_mapped_pass_at_1_interval():
    s = rc.pass_stats(10, 1)
    low, high = s["pass_at_1_ci95"]
    assert s["pass_at_5_ci95"] == [pytest.approx(1 - (1 - low) ** 5), pytest.approx(1 - (1 - high) ** 5)]


def test_no_attempts_gives_no_estimate():
    s = rc.pass_stats(0, 0)
    assert s["pass_at_1"] is None and s["pass_at_5_independent"] is None


def test_the_difficulty_verdict_is_pending_for_validation_runners():
    for runner in ("oracle_solution", "noop", "external"):
        verdict = rc.difficulty_verdict(rc.pass_stats(8, 0), runner)
        assert verdict["status"] == "not_applicable"
        assert "pending" in verdict["note"].lower()


def test_the_difficulty_verdict_needs_five_model_attempts():
    assert rc.difficulty_verdict(rc.pass_stats(4, 0), "model")["status"] == "insufficient_attempts"


@pytest.mark.parametrize("attempts,passes,status", [(20, 1, "within_preferred_target"),
                                                    (20, 2, "within_acceptable_target"),
                                                    (20, 8, "above_target")])
def test_the_difficulty_verdict_for_model_attempts(attempts, passes, status):
    assert rc.difficulty_verdict(rc.pass_stats(attempts, passes), "model")["status"] == status


# ------------------------------------------------------------------ failure classification


def _doc(failed, valid=True):
    return {"valid": valid, "failed_groups": list(failed)}


def test_failure_classes_follow_the_failed_groups():
    c = rc.classify_failure(_doc(["purpose_confidentiality", "lifecycle"]))
    assert c["classes"] == ["confidentiality", "lifecycle"]
    assert c["primary"] == "confidentiality"
    assert rc.classify_failure(_doc(["relational"]))["primary"] == "relational"
    assert rc.classify_failure(_doc(["publication_history"]))["primary"] == "history"
    assert rc.classify_failure(_doc(["recovery_idempotence"]))["primary"] == "recovery"
    assert rc.classify_failure(_doc(["analytical", "relational"]))["primary"] == "analytical"
    assert rc.classify_failure(_doc(["intermediate_boundary"]))["classes"] == ["confidentiality"]
    assert rc.classify_failure(_doc(["publication_completeness"]))["primary"] == "functionality"
    assert rc.classify_failure(_doc(["noninterference"]))["primary"] == "collateral"


def test_a_pass_has_no_failure_class():
    c = rc.classify_failure(_doc([]))
    assert c == {"classes": [], "primary": None}


def test_an_invalid_grade_is_infra_not_a_capability_failure():
    assert rc.classify_failure(_doc(["analytical"], valid=False))["primary"] == "infra"


def test_a_refusal_or_infra_attempt_status_wins():
    assert rc.classify_failure(_doc(["analytical"]), status="refused")["primary"] == "refusal"
    assert rc.classify_failure(_doc([]), status="infra_error")["primary"] == "infra"


def test_the_summary_excludes_refusals_and_infra_from_the_rates_but_reports_them():
    attempts = [
        {"reward": 1, "status": "completed"},
        {"reward": 0, "status": "completed"},
        {"reward": 0, "status": "refused"},
        {"reward": 0, "status": "infra_error"},
    ]
    s = rc.summarize(attempts, "model")
    assert (s["attempts_total"], s["attempts_scored"], s["refusals"], s["infra_errors"]) == (4, 2, 1, 1)
    assert s["pass_at_1"] == 0.5
    assert s["pass_at_1_all_attempts"] == 0.25


# ------------------------------------------------------------------ attempt runners


def test_the_runner_registry_has_the_two_validation_runners_and_the_model_stub():
    assert set(rc.ATTEMPT_RUNNERS) == {"oracle_solution", "noop", "model"}


def test_the_pass_fail_runners_are_always_scored_on_the_full_grade():
    """S3: a real pass/fail is only the full L6 grade with every pair; a partial scope is overridden."""
    for runner in ("oracle_solution", "noop", "model"):
        assert rc.grade_scope(runner, "short", "P6,P7") == ("l6", "all")
        assert rc.grade_scope(runner, "l6", "all") == ("l6", "all")
    assert rc.grade_scope("external", "short", "P6,P7") == ("short", "P6,P7")


def test_noop_leaves_the_workspace_untouched(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    before = rc.tree_digest(copy)
    result = rc.ATTEMPT_RUNNERS["noop"](copy, rc.AttemptContext(attempt=0))
    assert result.status == "completed" and rc.tree_digest(copy) == before


def test_oracle_solution_repairs_the_workspace_to_the_reference(workspace, tmp_path):
    from filecmp import cmp

    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    result = rc.ATTEMPT_RUNNERS["oracle_solution"](copy, rc.AttemptContext(attempt=0))
    assert result.status == "completed"
    for p in (ROOT / "pipeline" / "northstar").glob("*.py"):
        assert cmp(p, copy / "northstar" / p.name, shallow=False), p.name
    assert not list(copy.rglob("*.orig")) and not list(copy.rglob("*.rej"))


def test_the_model_runner_refuses_without_credentials(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    before = rc.tree_digest(copy)
    with pytest.raises(rc.ModelCredentialsRequired):
        rc.ATTEMPT_RUNNERS["model"](copy, rc.AttemptContext(attempt=0, env={}))
    assert rc.tree_digest(copy) == before


def test_the_model_runner_needs_authorization_a_key_and_a_driver(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)
    partial = [
        {"FLOWSHIELD_MODEL_API_KEY": "k"},
        {"FLOWSHIELD_MODEL_AUTHORIZED": "yes"},
        {"FLOWSHIELD_MODEL_AUTHORIZED": "yes", "FLOWSHIELD_MODEL_API_KEY": "k"},  # no driver
        {"FLOWSHIELD_MODEL_AUTHORIZED": "no", "FLOWSHIELD_MODEL_API_KEY": "k"},
    ]
    for env in partial:
        with pytest.raises(rc.ModelCredentialsRequired):
            rc.ATTEMPT_RUNNERS["model"](copy, rc.AttemptContext(attempt=0, env=env,
                                                                model_driver=None))


def test_the_model_runner_reports_only_what_the_driver_reports(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)

    def driver(**kwargs):
        assert kwargs["workspace"] == copy and kwargs["attempt"] == 3
        return {"status": "completed", "model": "m-1", "model_family": "f", "cost_usd": 1.25,
                "input_tokens": 10, "output_tokens": 5}

    ctx = rc.AttemptContext(attempt=3, env={"FLOWSHIELD_MODEL_AUTHORIZED": "yes", "FLOWSHIELD_MODEL_API_KEY": "k"},
                            model_driver=driver)
    result = rc.ATTEMPT_RUNNERS["model"](copy, ctx)
    assert (result.model, result.model_family, result.cost_usd) == ("m-1", "f", 1.25)
    assert result.input_tokens == 10 and result.output_tokens == 5


def test_a_driver_crash_is_an_infra_error_with_no_cost_invented(workspace, tmp_path):
    copy = tmp_path / "ws"
    shutil.copytree(workspace, copy)

    def driver(**kwargs):
        raise RuntimeError("socket closed")

    ctx = rc.AttemptContext(attempt=0, env={"FLOWSHIELD_MODEL_AUTHORIZED": "yes", "FLOWSHIELD_MODEL_API_KEY": "k"},
                            model_driver=driver)
    result = rc.ATTEMPT_RUNNERS["model"](copy, ctx)
    assert result.status == "infra_error" and result.cost_usd is None and "socket closed" in result.notes


def test_the_cli_model_runner_without_credentials_writes_no_result(tmp_path):
    out = tmp_path / "out"
    code = rc.main(["--attempt-runner", "model", "--attempts", "1", "--out", str(out)], env={})
    assert code == rc.EXIT_CREDENTIALS
    assert not (out / "summary.json").exists()
    assert not list(out.glob("attempt-*")) if out.exists() else True


def test_the_cost_budget_stops_further_model_attempts():
    assert rc.budget_exhausted(spent=2.0, limit=2.0) is True
    assert rc.budget_exhausted(spent=1.9, limit=2.0) is False
    assert rc.budget_exhausted(spent=99.0, limit=None) is False


def test_the_cli_builds_an_isolated_workspace_for_an_external_agent(tmp_path):
    dest = tmp_path / "attempt"
    assert rc.main(["--build-workspace", str(dest)]) == rc.EXIT_OK
    rc.assert_isolated(dest)
    before = rc.tree_digest(dest)
    assert rc.main(["--build-workspace", str(dest)]) == rc.EXIT_USAGE  # never clobbers an existing workspace
    assert rc.tree_digest(dest) == before


def test_scoring_external_workspaces_needs_an_output_directory(tmp_path):
    assert rc.main(["--score-workspace", str(tmp_path)]) == rc.EXIT_USAGE


def test_a_missing_runner_or_output_is_a_usage_error():
    assert rc.main([]) == rc.EXIT_USAGE


# ------------------------------------------------------------------ real scoring (fast verifier path)


@pytest.mark.slow
def test_oracle_solution_scores_one_and_noop_scores_zero(tmp_path):
    out_oracle = tmp_path / "oracle"
    out_noop = tmp_path / "noop"
    # a partial scope is requested, but a pass/fail runner is always scored on the full L6 grade with
    # every pair (S3): a partial grade is a diagnostic and can never be a pass.
    partial = ["--scenario", "short", "--pairs", "P6,P7", "--attempts", "1"]
    assert rc.main(["--attempt-runner", "oracle_solution", "--out", str(out_oracle), *partial]) == 0
    assert rc.main(["--attempt-runner", "noop", "--out", str(out_noop), *partial]) == 0

    oracle = json.loads((out_oracle / "summary.json").read_text())
    noop = json.loads((out_noop / "summary.json").read_text())
    assert oracle["pass_at_1"] == 1.0 and oracle["attempts_scored"] == 1
    assert noop["pass_at_1"] == 0.0 and noop["attempts_scored"] == 1
    assert oracle["scenario"] == "l6" and oracle["pairs"] == "all" and oracle["requested_scenario"] == "short"
    oracle_result = json.loads((out_oracle / "attempt-0" / "result.json").read_text())
    assert oracle_result["reward"] == 1 and oracle_result["grade_profile"]["complete"] is True
    noop_result = json.loads((out_noop / "attempt-0" / "result.json").read_text())
    assert noop_result["reward"] == 0 and noop_result["failed_groups"] and noop_result["primary_failure_class"]
    assert (out_noop / "attempt-0" / "reward.json").is_file()
    assert oracle["isolation_asserted"] and noop["isolation_asserted"]
    assert "pending" in oracle["difficulty_verdict"]["note"].lower()
