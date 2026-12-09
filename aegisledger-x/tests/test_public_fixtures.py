"""The golden check of the public scenarios (`authoring/solver_repo/public_fixtures/`, design 06-P6
part P6a items 3 and 5): every expectation agrees with the independent oracle and with engine A's
binary, and the starter fails exactly the scenarios recorded in `STARTER_FAILS`.

Fast: the outcomes of every fixture equal the oracle's enumeration of resolutions, and no fixture is
a copy of a hidden suite scenario. Slow: the binaries of engine A, engine B (their executable code
only, with empty proofs) and the starter run every fixture.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from authoring.testsupport import builds, golden, scratch
from verifier.behavioral import cases
from verifier.behavioral.templates import TEMPLATES

REPO = Path(__file__).resolve().parents[1]
SOLVER_REPO = REPO / "authoring" / "solver_repo"
FIXTURES = sorted((SOLVER_REPO / "public_fixtures").glob("*.json"))

import sys  # noqa: E402

sys.path.insert(0, str(SOLVER_REPO / "tools"))
import aegis_cli  # noqa: E402

STARTER_FAILS = golden.STARTER_FAILS


def _hidden_op_lists():
    lists = [list(ops) for ops in TEMPLATES.values()] + [list(cases.WORKED_SESSION)]
    for case in cases.fixed_cases():
        lists.extend(list(p["ops"]) for p in case.scenario if "ops" in p)
    return lists


def test_there_are_sequential_compaction_and_crash_fixtures():
    names = {f.stem for f in FIXTURES}
    assert len([n for n in names if n.startswith("seq-")]) >= 3
    assert any(n.startswith("compact-") for n in names) and len([n for n in names if n.startswith("crash-")]) >= 3
    for fixture in FIXTURES:
        processes = aegis_cli.load_scenario(fixture)["processes"]
        if fixture.stem.startswith("seq-"):
            assert len(processes) == 1 and "crash" not in processes[0], fixture.stem
            assert not any(line.startswith("compact") for line in processes[0]["ops"]), fixture.stem
        if fixture.stem.startswith("crash-"):
            assert any("recover" in p or p.get("crash") for p in processes), fixture.stem


@pytest.mark.parametrize("fixture", FIXTURES, ids=[f.stem for f in FIXTURES])
def test_outcomes_are_exactly_the_resolutions_the_oracle_allows(fixture):
    # catches: a hand-written expectation that the contract does not allow, a missing allowed
    # resolution (a correct engine would fail the public test), and a malformed fixture
    scenario = aegis_cli.load_scenario(fixture)
    assert scenario["description"]
    assert scenario["outcomes"] == golden.outcomes(scenario["processes"])
    crashes = sum(1 for p in scenario["processes"] if p.get("crash"))
    assert len(scenario["outcomes"]) <= 2 ** crashes


def test_fixtures_are_not_copies_of_hidden_suite_scenarios():
    # catches: a public fixture that reveals a hidden case (design 06-P6: not copied from the suite)
    hidden = _hidden_op_lists()
    for fixture in FIXTURES:
        for process in aegis_cli.load_scenario(fixture)["processes"]:
            ops = process.get("ops")
            if not ops or len(ops) < 2:
                continue
            for other in hidden:
                assert ops != other, (fixture.stem, ops)
                if len(other) >= 4:
                    windows = [ops[i:i + len(other)] for i in range(len(ops) - len(other) + 1)]
                    assert other not in windows, (fixture.stem, other)


def test_fixture_files_are_canonical_json():
    # the files are generated once and committed: one-space indent, a final newline
    for fixture in FIXTURES:
        text = fixture.read_text(encoding="utf-8")
        assert text == json.dumps(json.loads(text), indent=1) + "\n", fixture.name


def _overlay(owner, name):
    """An empty `Aegis/Proofs.lean` overlay, so an engine builds without its proofs."""
    path = owner.add(Path(os.environ["AEGIS_BUILD"]) / f"p6a-empty-proofs-{name}")
    shutil.rmtree(path, ignore_errors=True)
    (path / "Aegis").mkdir(parents=True)
    (path / "Aegis" / "Proofs.lean").write_text("namespace Aegis.Proofs\nend Aegis.Proofs\n")
    return path


@pytest.fixture(scope="module")
def binaries():
    root = Path(os.environ["AEGIS_BUILD"])
    with scratch.Scope("p6a-fixture-binaries") as owner:
        out = {}
        for label, source in (("engine_a", REPO / "reference_solutions" / "journal_oriented"),
                              ("engine_b", REPO / "reference_solutions" / "snapshot_oriented")):
            owner.add(root / f"p6a-fixtures-{label}")
            out[label] = builds.build(source, _overlay(owner, label), name=f"p6a-fixtures-{label}")
        owner.add(root / "p6a-fixtures-starter")
        out["starter"] = builds.build(REPO / "authoring" / "starter", name="p6a-fixtures-starter")
        yield out


def _run(binary, fixture, tmp_path):
    work = tmp_path / fixture.stem
    work.mkdir()
    _, problem = aegis_cli.run_and_check(binary, aegis_cli.load_scenario(fixture), work)
    return problem


@pytest.mark.slow
@pytest.mark.parametrize("engine", ["engine_a", "engine_b"])
def test_reference_engines_pass_every_fixture(binaries, engine, tmp_path):
    # catches: an expectation that a correct engine does not meet (oracle and engine disagree)
    problems = {f.stem: _run(binaries[engine], f, tmp_path) for f in FIXTURES}
    assert {k: v for k, v in problems.items() if v} == {}


@pytest.mark.slow
def test_starter_fails_exactly_the_recorded_fixtures(binaries, tmp_path):
    # catches: public tests that do not expose a single starter bug, and sequential public tests
    # that the starter (which handles ordinary sequential histories) fails
    failed = {f.stem for f in FIXTURES if _run(binaries["starter"], f, tmp_path)}
    assert failed == STARTER_FAILS
    assert not any(name.startswith("seq-") for name in failed)
