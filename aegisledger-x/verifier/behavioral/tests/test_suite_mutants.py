"""The behavioral suite must reject each engine A mutant (design 02-P2 section 8 item 11).

Each mutant is a patch under qa/incorrect_controls/<name>/mutation.json (one exact text of engine
A's Engine.lean replaced by another) plus an empty Aegis/Proofs.lean; authoring.testsupport.mutants
applies it to engine A's current file and the result is built over
reference_solutions/journal_oriented. The tests that build and run a mutant are marked `slow`.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from authoring.testsupport import builds, mutants, scratch
from verifier.behavioral import property_cases, run_suite

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONTROLS = _REPO_ROOT / "qa" / "incorrect_controls"
_ENGINE_A = _REPO_ROOT / "reference_solutions" / "journal_oriented"
MUTANTS = ("a_journal_first", "a_keeps_stale", "a_dup_journal_only")


def _owned_by(owner, name):
    """Hand the overlay and the build directory of mutant `name` to the scratch scope `owner`."""
    root = Path(os.environ["AEGIS_BUILD"])
    owner.add(root / "mutants" / name)
    owner.add(root / name)


def _build_mutant(name, owner):
    _owned_by(owner, name)
    return builds.build(_ENGINE_A, mutants.materialize(name), name=name)


def failures_for(failures, name):
    return {f["case"] for f in failures[name]}


@pytest.fixture(scope="module")
def failures(tmp_path_factory):
    """Failing cases of the whole suite for every mutant: {mutant: [{"case", "message"}]}."""
    out = {}
    with scratch.Scope("mutant-builds") as owner:  # the builds go when the module ends
        for name in MUTANTS:
            binary = _build_mutant(name, owner)
            results = tmp_path_factory.mktemp(name) / "results.json"
            proc = subprocess.run(
                [sys.executable, "-m", "verifier.behavioral.run_suite", "--bin", str(binary), "--out", str(results)],
                capture_output=True, text=True, cwd=_REPO_ROOT, timeout=1200)
            assert proc.returncode == 1, (name, proc.returncode, proc.stdout[-2000:], proc.stderr[-2000:])
            out[name] = json.loads(results.read_text())["failures"]
        yield out


def test_every_mutation_finds_its_text_exactly_once_in_engine_a_and_has_empty_proofs():
    for name in MUTANTS:
        mutation = mutants.load_mutation(name)
        assert mutation["file"] == "Aegis/Impl/Journal/Engine.lean"
        original = (_ENGINE_A / mutation["file"]).read_text(encoding="utf-8")
        assert mutation["find"] and original.count(mutation["find"]) == 1, name
        assert mutation["replace"] != mutation["find"], name
        assert sorted(p.relative_to(_CONTROLS / name).as_posix() for p in (_CONTROLS / name).rglob("*")
                      if p.is_file()) == ["Aegis/Proofs.lean", "mutation.json"], name  # no full copy of Engine.lean
        proofs = (_CONTROLS / name / "Aegis/Proofs.lean").read_text()
        assert proofs.split() == ["namespace", "Aegis.Proofs", "end", "Aegis.Proofs"], name


def test_materialize_applies_the_single_replacement_to_engine_a_and_adds_empty_proofs():
    with scratch.Scope("overlays") as owner:
        for name in MUTANTS:
            mutation = mutants.load_mutation(name)
            _owned_by(owner, name)
            overlay = mutants.materialize(name)
            original = (_ENGINE_A / mutation["file"]).read_text(encoding="utf-8")
            mutated = (overlay / mutation["file"]).read_text(encoding="utf-8")
            assert mutated == original.replace(mutation["find"], mutation["replace"])
            assert mutated != original
            assert (overlay / "Aegis/Proofs.lean").read_text().split() == ["namespace", "Aegis.Proofs", "end", "Aegis.Proofs"]


def test_a_find_that_does_not_occur_exactly_once_fails_loudly(monkeypatch):
    monkeypatch.setattr(mutants, "load_mutation", lambda name: {"file": "f", "find": "x", "replace": "y"})
    for original in ("no match here", "x and x"):
        with pytest.raises(ValueError, match="exactly once"):
            mutants.apply("anything", original)
    assert mutants.apply("anything", "one x only") == "one y only"


@pytest.mark.slow
def test_a_journal_first_fails_a_single_case_on_t2_or_t3(failures):
    ids = [f["case"] for f in failures["a_journal_first"]]
    assert any(i.startswith(("single:T2:", "single:T3:")) for i in ids), ids[:10]


@pytest.mark.slow
def test_a_keeps_stale_fails_with_a_durable_state_message(failures):
    messages = [f["message"] for f in failures["a_keeps_stale"]]
    assert messages
    assert any("not faithful" in m for m in messages), messages[:5]


@pytest.mark.slow
def test_a_dup_journal_only_fails_the_duplicate_of_a_compacted_id(failures):
    fails = {f["case"] for f in failures["a_dup_journal_only"]}
    assert "fixed:duplicate-of-a-compacted-id-returns-the-original-receipt" in fails
    assert any(c.startswith("single:T2:") for c in fails)


@pytest.mark.slow
def test_property_family_reports_a_shrunk_scenario_on_a_journal_first(tmp_path):
    """The property family alone must catch a compaction that writes its journal before its base
    (a crash between the two writes of a compaction). The generator tracks the horizon, so most
    drawn compactions are accepted, and a crashing process prefers an accepted compaction that
    moves it as its crash op."""
    with scratch.Scope("a_journal_first") as owner:
        binary = _build_mutant("a_journal_first", owner)
        out = list(property_cases.property_cases(binary, tmp_path / "prop"))
        assert [c.case_id for c in out] == ["property:shrunk"]
        results = run_suite.run_cases(binary, out, tmp_path)
    assert results.passed == 0 and results.failures[0]["case"] == "property:shrunk"
    assert "shrunk scenario: " in results.failures[0]["message"]


@pytest.mark.slow
def test_a_named_single_case_fails_for_at_least_one_mutant(failures):
    named = {f["case"] for fs in failures.values() for f in fs if f["case"].startswith("single:")}
    assert named, "no mutant failed any single: case"
    assert any(c.startswith("single:T2:op9:") for c in failures_for(failures, "a_dup_journal_only"))

