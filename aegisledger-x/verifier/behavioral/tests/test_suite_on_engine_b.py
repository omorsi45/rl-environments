"""The hidden behavioral suite against engine B (snapshot-oriented), the independent alternative
reference engine: every case of every family passes, with the commit write bound checked.

The tests that use engine B are slow: they build it (`make test-fast` does not)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from independent_oracle import scenario_runner
from verifier.behavioral import cases, property_cases, run_suite

_REPO_ROOT = Path(__file__).resolve().parents[3]

FAMILIES = {"fixed", "single", "second", "interrupted", "property"}


@pytest.fixture(scope="module")
def engine_b_results(engine_b_bin, tmp_path_factory):
    out = tmp_path_factory.mktemp("suite-b") / "results.json"
    result = subprocess.run(
        [sys.executable, "-m", "verifier.behavioral.run_suite", "--bin", str(engine_b_bin), "--out", str(out)],
        capture_output=True, text=True, cwd=_REPO_ROOT, timeout=run_suite.DEFAULT_BUDGET_SECONDS + 600)
    return result, json.loads(out.read_text())


@pytest.mark.slow
def test_suite_passes_on_engine_b(engine_b_results):
    result, data = engine_b_results
    print(result.stdout)  # shown with `pytest -s`: per-family counts and seconds
    assert data["failures"] == [], data["failures"][:5]
    assert data["passed"] == data["total"]
    assert data["total"] >= 1000
    assert result.returncode == 0
    assert set(data["families"]) == FAMILIES
    assert all(fam["passed"] == fam["total"] > 0 for fam in data["families"].values()), data["families"]
    assert data["capped"] == []  # engine B stays under the default --max-writes (at most 7 writes per event)
    # engine B's recovery always issues three writes, so its crash families are larger than engine
    # A's (630 to 697 s on the authoring host); the limit is the default budget of the run, which
    # is also the grader's (2400 s)
    limit = float(os.environ.get("AEGIS_SUITE_B_MAX_SECONDS", str(run_suite.DEFAULT_BUDGET_SECONDS)))
    print(f"suite wall time: {data['seconds']} s (limit {limit} s, AEGIS_SUITE_B_MAX_SECONDS)")
    assert data["seconds"] <= limit, f"{data['seconds']} s > {limit} s"


def test_the_suite_checks_the_commit_write_bound():
    """The clean processes of the fixed and property families and every post-crash write process
    are run with the commit write bound check on."""
    assert all(c.flags.get("check_commit_bound") is True for c in cases.fixed_cases())
    assert property_cases._CLEAN_FLAGS["check_commit_bound"] is True
    follow_ups = cases._follow_ups(["commit 1 0=1", "commit 2 0=2"], 1, boot=True)
    assert all(follow_ups[kind][-2]["checks"] is True for kind in ("direct", "recover-first"))


@pytest.mark.slow
def test_a_commit_bound_violation_after_a_crash_on_engine_b_is_reported(engine_b_bin, tmp_path, monkeypatch):
    """The bound check really runs against engine B: a forced violation is reported."""
    monkeypatch.setattr(scenario_runner, "_bound_problem", lambda before, after, n_pairs: "forced")
    work = tmp_path / "w"
    work.mkdir()
    single = list(cases.single_crash_cases(engine_b_bin, work, only="single:T1:op1:k0:plain:same:direct"))
    assert len(single) == 1
    problems = cases.run_case(engine_b_bin, single[0], tmp_path / "run")
    assert problems and "commit write bound" in problems[0], problems
    monkeypatch.undo()
    assert cases.run_case(engine_b_bin, single[0], tmp_path / "run2") == []
