"""Shared helpers for the starter / reference.patch tests."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STARTER_DIR = ROOT / "starter"
REFERENCE_DIR = ROOT / "pipeline"
SOLUTION_DIR = ROOT / "solution"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info", "tests")


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: scores L6 plus all paired worlds (about 2 minutes each)")


def copy_starter(dest: Path) -> Path:
    """A fresh copy of the starter workspace (the directory that holds ``northstar/``)."""
    shutil.copytree(STARTER_DIR, dest, ignore=IGNORE)
    return dest


def score_tree(workspace: Path, scenario: str, *, all_pairs: bool = False, validate: bool = False):
    """Run the hidden verifier on ``PYTHONPATH=<workspace> python -m northstar``.

    ``all_pairs`` runs every paired world; otherwise no pair is run. Returns
    ``(reward, failing_group_names, run_summary, validate_document_or_None)``.
    """
    from qa import harness
    from verifier import grading, report
    from verifier.driver import Candidate

    work = Path(tempfile.mkdtemp(prefix="flowshield-starter-"))
    try:
        candidate = Candidate.parse(harness.candidate_command(workspace), cwd=ROOT)
        outcome = grading.grade(grading.GradeConfig(home=work, candidate=candidate, scenario=scenario,
                                                    pairs=None if all_pairs else (), jobs=4))
        reward = report.reward_of(outcome.results)
        if "error" in outcome.run:
            reward = 0
        failing = [r.name for r in outcome.results if not r.passed]
        document = None
        if validate:
            import json

            done = candidate.run("validate", ["pipeline", "validate"], work / "run_main" / "home")
            try:
                document = json.loads(done.stdout)
            except ValueError:
                document = {"passed": False, "raw": done.stdout[-400:] + done.stderr[-400:]}
            document["_exit"] = done.exit_code
        return reward, failing, outcome.run, document
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def starter_short(tmp_path_factory):
    workspace = copy_starter(tmp_path_factory.mktemp("starter") / "ws")
    return score_tree(workspace, "short", validate=True)


@pytest.fixture(scope="module")
def starter_l6(tmp_path_factory):
    workspace = copy_starter(tmp_path_factory.mktemp("starter-l6") / "ws")
    return score_tree(workspace, "l6", all_pairs=True)
