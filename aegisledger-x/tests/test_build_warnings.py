"""Grading builds tolerate warnings: a solver's `sorry` must not cost the binary.

`AEGIS_WFAIL=1` turns warnings into failures (authoring). The default does not."""

import os
import shutil
import subprocess
import uuid

import pytest

from authoring.testsupport import scratch
from conftest import aegis_build, repo_root

SORRY = "namespace Aegis.Proofs\ntheorem t : True := by sorry\nend Aegis.Proofs\n"


@pytest.fixture
def sorry_solution(tmp_path):
    sol = tmp_path / "sorry_engine"
    shutil.copytree(repo_root() / "authoring" / "fixtures" / "toy_engine", sol)
    (sol / "Aegis" / "Proofs.lean").write_text(SORRY)
    name = "sorry-" + uuid.uuid4().hex[:8]
    with scratch.Scope("sorry_solution") as owner:
        owner.add(aegis_build() / name)
        yield sol, name


def build(sol, name, wfail):
    env = dict(os.environ, AEGIS_BUILD_NAME=name)
    env.pop("AEGIS_WFAIL", None)
    if wfail:
        env["AEGIS_WFAIL"] = "1"
    return subprocess.run(
        ["sh", str(repo_root() / "scripts" / "build_solution.sh"), str(sol)],
        capture_output=True,
        text=True,
        env=env,
    )


@pytest.mark.slow
def test_sorry_builds_and_yields_a_binary_by_default(sorry_solution):
    sol, name = sorry_solution
    result = build(sol, name, wfail=False)
    assert result.returncode == 0, result.stderr
    binary = result.stdout.strip().splitlines()[-1]
    assert os.access(binary, os.X_OK)
    assert "sorry" in result.stderr  # the warning is still shown


@pytest.mark.slow
def test_sorry_fails_the_build_with_aegis_wfail(sorry_solution):
    sol, name = sorry_solution
    result = build(sol, name, wfail=True)
    assert result.returncode != 0
    assert "lake build failed" in result.stderr
