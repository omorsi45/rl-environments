"""The behavioral suite must reject each engine A mutant (design 02-P2 section 8 item 11).

Each mutant is an overlay under qa/incorrect_controls/<name>: a copy of engine A's Engine.lean
with one change, built over reference_solutions/journal_oriented.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from authoring.testsupport import builds
from verifier.behavioral import property_cases, run_suite

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONTROLS = _REPO_ROOT / "qa" / "incorrect_controls"
_ENGINE_A = _REPO_ROOT / "reference_solutions" / "journal_oriented"
MUTANTS = ("a_journal_first", "a_keeps_stale", "a_dup_journal_only")


def _build_mutant(name):
    return builds.build(_ENGINE_A, _CONTROLS / name, name=name)


def failures_for(failures, name):
    return {f["case"] for f in failures[name]}


@pytest.fixture(scope="module")
def failures(tmp_path_factory):
    """Failing cases of the whole suite for every mutant: {mutant: [{"case", "message"}]}."""
    out = {}
    for name in MUTANTS:
        binary = _build_mutant(name)
        results = tmp_path_factory.mktemp(name) / "results.json"
        proc = subprocess.run(
            [sys.executable, "-m", "verifier.behavioral.run_suite", "--bin", str(binary), "--out", str(results)],
            capture_output=True, text=True, cwd=_REPO_ROOT, timeout=1200)
        assert proc.returncode == 1, (name, proc.returncode, proc.stdout[-2000:], proc.stderr[-2000:])
        out[name] = json.loads(results.read_text())["failures"]
    return out


def test_every_mutant_overlay_changes_engine_a_in_exactly_one_place_and_has_empty_proofs():
    original = (_ENGINE_A / "Aegis/Impl/Journal/Engine.lean").read_text().splitlines()
    for name in MUTANTS:
        mutant = (_CONTROLS / name / "Aegis/Impl/Journal/Engine.lean").read_text().splitlines()
        assert len(mutant) == len(original), name
        changed = [i for i, (a, b) in enumerate(zip(original, mutant)) if a != b]
        assert len(changed) == 1, (name, changed)
        proofs = (_CONTROLS / name / "Aegis/Proofs.lean").read_text()
        assert proofs.split() == ["namespace", "Aegis.Proofs", "end", "Aegis.Proofs"], name


def test_a_journal_first_fails_a_single_case_on_t2_or_t3(failures):
    ids = [f["case"] for f in failures["a_journal_first"]]
    assert any(i.startswith(("single:T2:", "single:T3:")) for i in ids), ids[:10]


def test_a_keeps_stale_fails_with_a_durable_state_message(failures):
    messages = [f["message"] for f in failures["a_keeps_stale"]]
    assert messages
    assert any("not faithful" in m for m in messages), messages[:5]


def test_a_dup_journal_only_fails_the_duplicate_of_a_compacted_id(failures):
    fails = {f["case"] for f in failures["a_dup_journal_only"]}
    assert "fixed:duplicate-of-a-compacted-id-returns-the-original-receipt" in fails
    assert any(c.startswith("single:T2:") for c in fails)


@pytest.mark.xfail(strict=True, reason=(
    "known miss: with derandomize=True and 150 examples no history crashes a compaction (c >= 1) between "
    "its journal and base writes (0 of 150 examples; 32 of 150 crash some compaction, 4 of 150 hit the "
    "cut with one random seed). The structured families catch this mutant. strict: a generator "
    "that starts catching it turns this into a failure so the marker gets removed."))
def test_property_family_reports_a_shrunk_scenario_on_a_journal_first(tmp_path):
    """The property family alone must catch a compaction that writes its journal before its base
    (a crash between the two writes of a compaction)."""
    binary = _build_mutant("a_journal_first")
    out = list(property_cases.property_cases(binary, tmp_path / "prop"))
    assert [c.case_id for c in out] == ["property:shrunk"]
    results = run_suite.run_cases(binary, out, tmp_path)
    assert results.passed == 0 and results.failures[0]["case"] == "property:shrunk"
    assert "shrunk scenario: " in results.failures[0]["message"]


def test_a_named_single_case_fails_for_at_least_one_mutant(failures):
    named = {f["case"] for fs in failures.values() for f in fs if f["case"].startswith("single:")}
    assert named, "no mutant failed any single: case"
    assert any(c.startswith("single:T2:op9:") for c in failures_for(failures, "a_dup_journal_only"))

