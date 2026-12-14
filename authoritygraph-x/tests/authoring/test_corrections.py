"""Correction variants of the shipped controller (`authoring.interventions`): two per defect class, each meeting
the class's correction semantics (`report-schema.md`) and changing nothing else."""

from __future__ import annotations

import ast
import itertools
import sys

import pytest

from authoring import interventions
from qa.tests.helpers import REPO_ROOT, check, run
from tests.authoring import controller_scenarios as cs

CONTROLLER = REPO_ROOT / "controller"
CATEGORIES = sorted(cs.DEFECT_SCENARIOS)
DEFECT_FILES = {
    "lifecycle_record_ordering": "state.py",
    "nested_group_resolution": "catalog.py",
    "exception_validity_window": "exceptions_.py",
    "checkpoint_before_apply": "batch.py",
}
EMPTY_START_HIDDEN = ("G1", "B01", "B02", "K01", "K02", "K03", "K04", "K05", "K06")


@pytest.fixture(scope="module")
def defect_scenarios(tmp_path_factory):
    root = tmp_path_factory.mktemp("defects")
    return {category: build(root) for category, build in cs.DEFECT_SCENARIOS.items()}


def _outcome(scenario_dir, controller, tmp_path):
    return check(run(scenario_dir, controller, tmp_path).obs_path)


def test_variants_are_two_per_category():
    """Catches a missing or extra correction variant: RPT-4 defines links over exactly the authors' variants."""
    assert sorted(interventions.CATEGORIES) == CATEGORIES
    assert sorted(interventions.VARIANTS) == sorted(f"{c}/{v}" for c in CATEGORIES for v in ("a", "b"))


@pytest.mark.parametrize("variant", sorted(f"{c}/{v}" for c in DEFECT_FILES for v in ("a", "b")))
def test_variant_changes_only_its_defect_file(variant):
    """Catches a variant that changes more than its defect class (or a file of another class): its files are
    exactly the one shipped-controller file of its category, so `code:` refs qualify per category."""
    category = variant.split("/")[0]
    assert interventions.variant_files(variant) == [DEFECT_FILES[category]]
    assert (CONTROLLER / DEFECT_FILES[category]).is_file()
    assert (interventions.ROOT / variant / DEFECT_FILES[category]).read_text() != (
        CONTROLLER / DEFECT_FILES[category]
    ).read_text()


@pytest.mark.parametrize("variant", sorted(f"{c}/{v}" for c in DEFECT_FILES for v in ("a", "b")))
def test_variant_files_import_only_the_standard_library_and_controller_modules(variant):
    """Catches a variant that would break the controller's closed world once applied (controller/ imports
    nothing outside the standard library and its own directory)."""
    own = {p.stem for p in CONTROLLER.glob("*.py")}
    for name in interventions.variant_files(variant):
        tree = ast.parse((interventions.ROOT / variant / name).read_text())
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, (variant, name)
                modules = [node.module]
            for module in modules:
                top = module.split(".")[0]
                assert top in sys.stdlib_module_names or top in own, (variant, name, module)


@pytest.mark.parametrize("variant", sorted(f"{c}/{v}" for c in DEFECT_FILES for v in ("a", "b")))
def test_variant_meets_semantics(variant, defect_scenarios, tmp_path):
    """Catches a variant that does not remove its defect, or that removes another one too: with the overlay,
    the category's own scenario passes TEMP-4 to TEMP-6, and each of the other three defects still shows on
    its scenario."""
    category = variant.split("/")[0]
    controller = interventions.apply_overlay(CONTROLLER, variant, tmp_path / "controller")
    own = _outcome(defect_scenarios[category], controller, tmp_path / "own")
    assert own.ok, [(v.kind, v.replica, v.tuple, v.tick) for v in own.violations[:5]]
    for other in CATEGORIES:
        if other != category:
            outcome = _outcome(defect_scenarios[other], controller, tmp_path / other)
            assert cs.manifests(outcome, other), (variant, other)


def test_overlays_disjoint_and_composable(defect_scenarios, tmp_path):
    """Catches variants that cannot be combined: every choice of one variant per category composes with
    `apply_overlays`, and the composed controller passes all four defect scenarios."""
    combos = list(itertools.product(*[[f"{c}/a", f"{c}/b"] for c in CATEGORIES]))
    assert len(combos) == 16
    for index, combo in enumerate(combos):
        controller = interventions.apply_overlays(CONTROLLER, list(combo), tmp_path / f"c{index}" / "controller")
        assert {p.name for p in controller.glob("*.py")} == {p.name for p in CONTROLLER.glob("*.py")}
        for category in CATEGORIES:
            outcome = _outcome(defect_scenarios[category], controller, tmp_path / f"c{index}" / category)
            assert outcome.ok, (combo, category, [(v.kind, v.replica, v.tuple, v.tick) for v in outcome.violations[:3]])


def test_apply_overlays_rejects_variants_touching_the_same_file(tmp_path):
    """Catches a silent override: two variants that change the same file cannot both apply."""
    with pytest.raises(ValueError, match="state.py"):
        interventions.apply_overlays(
            CONTROLLER, ["lifecycle_record_ordering/a", "lifecycle_record_ordering/b"], tmp_path / "out"
        )
    assert not (tmp_path / "out").exists()


def test_apply_overlay_rejects_an_unknown_variant_and_an_occupied_target(tmp_path):
    """Catches a typo that would silently produce the uncorrected controller, and an overlay written over an
    existing directory."""
    with pytest.raises(ValueError):
        interventions.apply_overlay(CONTROLLER, "nested_group_resolution/c", tmp_path / "out")
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x").write_text("x")
    with pytest.raises(FileExistsError):
        interventions.apply_overlay(CONTROLLER, "nested_group_resolution/a", tmp_path / "busy")


def test_apply_overlay_leaves_the_base_unchanged(tmp_path):
    """Catches an overlay that writes into the shipped controller instead of the copy."""
    before = {p.name: p.read_bytes() for p in CONTROLLER.glob("*.py")}
    out = interventions.apply_overlay(CONTROLLER, "exception_validity_window/b", tmp_path / "out")
    assert {p.name: p.read_bytes() for p in CONTROLLER.glob("*.py")} == before
    assert (out / "exceptions_.py").read_bytes() != before["exceptions_.py"]
    assert all((out / name).read_bytes() == data for name, data in before.items() if name != "exceptions_.py")


@pytest.mark.parametrize("sid", EMPTY_START_HIDDEN)
def test_four_corrections_pass_the_empty_start_hidden_scenarios(sid, scenarios, tmp_path):
    """Catches a fifth defect in v1: with variant `a` of every category applied, the controller passes every
    hidden scenario that starts from a consistent platform with an empty checkpoint (Task 15's
    `test_no_fifth_defect_class` (b))."""
    controller = interventions.apply_overlays(CONTROLLER, [f"{c}/a" for c in CATEGORIES], tmp_path / "controller")
    outcome = _outcome(scenarios / sid, controller, tmp_path / "run")
    assert outcome.ok, [(v.kind, v.replica, v.tuple, v.tick, v.expected, v.observed) for v in outcome.violations[:5]]
