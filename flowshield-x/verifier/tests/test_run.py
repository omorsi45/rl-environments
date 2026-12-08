"""M2.5 (part 2): ``run.py`` end to end. The reward is strict binary and is written on every path.

These tests use the ``short`` scenario (22 days, one fault) with two pairs: a documented fast path of
the same code the real ``l6`` grade runs.
"""

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ROOT, reference_command

RUN_PY = ROOT / "verifier" / "run.py"
NOOP = f"{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'verifier' / 'trusted' / 'noop_candidate.py'))}"


def _run(tmp_path, candidate_cmd, *extra, reward_env=True):
    reward = tmp_path / "reward"
    argv = [sys.executable, "-I", "-S", str(RUN_PY), "--home", str(tmp_path / "home"), "--scenario", "short",
            "--pairs", "P6,P7", "--candidate-cwd", str(ROOT), "--jobs", "4"]
    if candidate_cmd is not None:
        argv += ["--candidate-cmd", candidate_cmd]
    argv += list(extra)
    env = {"PATH": "/usr/bin:/bin"}
    if reward_env:
        env["REWARD"] = str(reward)
    done = subprocess.run(argv, capture_output=True, text=True, cwd="/", env=env, timeout=900)
    return done, reward


def _doc(reward):
    return json.loads((reward / "reward.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def reference_run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("reference_run")
    done, reward = _run(tmp, reference_command())
    return done, reward


def test_reference_a_scores_one_with_every_group_passing(reference_run):
    done, reward = reference_run
    assert done.returncode == 0, done.stderr
    assert (reward / "reward.txt").read_text() == "1", done.stdout
    doc = _doc(reward)
    assert doc["reward"] == 1 and doc["valid"] is True and doc["failed_groups"] == []
    assert list(doc["groups"]) == ["analytical", "publication_completeness", "purpose_confidentiality",
                                   "publication_history", "intermediate_boundary", "lifecycle",
                                   "recovery_idempotence", "noninterference", "relational"]
    assert all(g["passed"] and g["ran"] for g in doc["groups"].values())
    assert doc["run"]["pairs"] == ["P6", "P7"] and doc["run"]["candidate_failure_count"] == 0
    assert doc["metrics"]["relational_violation_rate"] == {"value": 0.0, "numerator": 0, "denominator": 2}
    assert doc["metrics"]["analytical_accuracy"]["value"] == 1.0
    assert json.loads((reward / "ctrf.json").read_text())["results"]["summary"]["failed"] == 0
    assert "reward: 1" in done.stdout


def test_the_reward_json_is_deterministic_across_runs(reference_run, tmp_path):
    first = _doc(reference_run[1])
    done, reward = _run(tmp_path, reference_command())
    second = _doc(reward)
    for doc in (first, second):
        doc.pop("timing")
    assert first == second


def test_a_no_op_candidate_scores_zero_and_the_failing_groups_are_recorded(tmp_path):
    done, reward = _run(tmp_path, NOOP)
    assert done.returncode == 0, done.stderr
    assert (reward / "reward.txt").read_text() == "0"
    doc = _doc(reward)
    assert doc["reward"] == 0 and doc["valid"] is True
    # a group that judges only what was delivered passes vacuously on an empty run; the others do not
    assert "publication_completeness" in doc["failed_groups"] and "relational" in doc["failed_groups"]
    assert doc["groups"]["publication_completeness"]["finding_count"] > 0
    assert doc["groups"]["relational"]["finding_count"] > 0
    assert doc["metrics"]["relational_violation_rate"]["numerator"] >= 1


def test_the_reward_is_written_when_the_candidate_command_does_not_exist(tmp_path):
    done, reward = _run(tmp_path, "/no/such/candidate --flag")
    assert done.returncode == 0, done.stderr
    assert (reward / "reward.txt").read_text() == "0"
    doc = _doc(reward)
    assert doc["reward"] == 0 and doc["run"]["candidate_failure_count"] > 0
    assert "publication_completeness" in doc["failed_groups"] and "relational" in doc["failed_groups"]
    assert doc["groups"]["relational"]["codes"] == ["relational.candidate_failed"] or \
        "relational.candidate_failed" in doc["groups"]["relational"]["codes"]


def test_the_reward_is_written_when_the_candidate_crashes(tmp_path):
    done, reward = _run(tmp_path, f"{shlex.quote(sys.executable)} -c 'import sys; sys.exit(3)'")
    assert (reward / "reward.txt").read_text() == "0"
    assert _doc(reward)["run"]["candidate_failure_count"] > 0


def test_the_reward_defaults_can_be_overridden_by_argument(tmp_path):
    target = tmp_path / "elsewhere" / "deep"
    done, _ = _run(tmp_path, NOOP, "--reward-dir", str(target), reward_env=False)
    assert (target / "reward.txt").read_text() == "0" and (target / "reward.json").is_file()


def test_an_empty_candidate_command_still_writes_a_zero_reward(tmp_path):
    done, reward = _run(tmp_path, "   ")
    assert (reward / "reward.txt").read_text() == "0"
    doc = _doc(reward)
    assert doc["valid"] is False and "error" in doc["run"]


def test_a_grader_crash_writes_a_zero_reward_with_the_error(tmp_path, monkeypatch):
    from verifier import grading, run

    def boom(config):
        raise RuntimeError("grader bug")

    monkeypatch.setattr(grading, "grade", boom)
    reward = tmp_path / "reward"
    code = run.main(["--home", str(tmp_path / "home"), "--reward-dir", str(reward), "--candidate-cmd", "x"])
    assert code == 0
    assert (reward / "reward.txt").read_text() == "0"
    doc = _doc(reward)
    assert doc["valid"] is False and "grader bug" in doc["run"]["error"]


def test_a_reward_exists_before_grading_starts(tmp_path, monkeypatch):
    from verifier import grading, run

    seen = {}

    def peek(config):
        seen["reward"] = (tmp_path / "reward" / "reward.txt").read_text()
        raise SystemExit(9)

    monkeypatch.setattr(grading, "grade", peek)
    run.main(["--home", str(tmp_path / "home"), "--reward-dir", str(tmp_path / "reward"), "--candidate-cmd", "x"])
    assert seen["reward"] == "0"
