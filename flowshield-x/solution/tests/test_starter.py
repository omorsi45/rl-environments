"""The solver starter and its oracle solution.

Fast path: the starter is a valid but buggy program (reward 0 on the short scenario, many groups failing,
``pipeline validate`` passes), ``reference.patch`` turns it into ``pipeline/northstar`` byte for byte, and
``solve.sh`` performs that transformation. Slow path (marker ``slow``): the starter scores 0 on L6 plus all
paired worlds with the required groups failing, and the patched tree scores reward 1 there.
"""

from __future__ import annotations

import filecmp
import subprocess
from pathlib import Path

import pytest

from conftest import REFERENCE_DIR, SOLUTION_DIR, STARTER_DIR, copy_starter, score_tree

REQUIRED_GROUPS = {"analytical", "purpose_confidentiality", "intermediate_boundary", "lifecycle",
                   "recovery_idempotence"}
ONE_OF = ({"publication_completeness", "publication_history"},)

# the 13 embedded bugs and where each lives: (id, module, function)
EMBEDDED = (
    ("D01", "transforms.py", "_prepare_window: contract valid_to treated as inclusive"),
    ("D04", "transforms.py", "_prepare_window: returns selected by the order day, not the return day"),
    ("D11a", "publish.py", "_suppress_supplier: complementary suppression missing"),
    ("D12", "publish.py", "_suppress_partner: cross-window step 2 not applied"),
    ("D14", "publish.py", "publish_rows: prior sticky suppressed set not united"),
    ("D25", "publish.py", "_suppress_partner: complementary tie broken by revenue, not region code"),
    ("D10", "worker.py + surfaces.py", "run_job / LOG_KEYS: a metric value in the report.generated log"),
    ("D13", "build.py", "build_report: policy chosen by the window's first day"),
    ("D24", "worker.py", "run_job: logged suppressed_row_count counts primary cells only"),
    ("D16", "retention.py", "_erase: personal columns of customers left populated"),
    ("D19", "retention.py", "_purge_staging: aged by file mtime vs process start, not staged_day"),
    ("D15b", "surfaces.py", "remove_delivery_files: cache entry left after expiry"),
    ("D18a", "worker.py", "run_job: ledger key forgotten so a re-run appends a duplicate"),
)


def test_thirteen_bugs_are_embedded_in_the_documented_modules():
    assert len(EMBEDDED) == 13
    modules = {m for _, mod, _ in EMBEDDED for m in mod.split(" + ")}
    assert modules == {"transforms.py", "publish.py", "worker.py", "surfaces.py", "build.py", "retention.py"}


def _tree_files(root: Path) -> set:
    return {p.relative_to(root).as_posix() for p in (root / "northstar").rglob("*.py")}


def _identical(a: Path, b: Path) -> bool:
    files = _tree_files(a)
    return files == _tree_files(b) and all(
        filecmp.cmp(a / "northstar" / f.split("/", 1)[1], b / "northstar" / f.split("/", 1)[1], shallow=False)
        for f in files)


def test_the_starter_is_a_separate_copy_that_differs_in_the_expected_modules():
    changed = sorted(p.name for p in (STARTER_DIR / "northstar").glob("*.py")
                     if not filecmp.cmp(p, REFERENCE_DIR / "northstar" / p.name, shallow=False))
    assert changed == ["build.py", "publish.py", "retention.py", "surfaces.py", "transforms.py", "worker.py"]


def test_reference_patch_makes_the_starter_byte_identical_to_the_reference(tmp_path):
    workspace = copy_starter(tmp_path / "ws")
    subprocess.run(["patch", "-p1", "--no-backup-if-mismatch", "-s", "-d", str(workspace),
                    "-i", str(SOLUTION_DIR / "reference.patch")], check=True, stdin=subprocess.DEVNULL)
    assert _identical(workspace, REFERENCE_DIR)


def test_solve_sh_performs_the_real_transformation(tmp_path):
    workspace = copy_starter(tmp_path / "ws")
    assert not _identical(workspace, REFERENCE_DIR)
    subprocess.run([str(SOLUTION_DIR / "solve.sh"), str(workspace)], check=True)
    assert _identical(workspace, REFERENCE_DIR)


def test_reference_patch_is_current(tmp_path):
    before = (SOLUTION_DIR / "reference.patch").read_text(encoding="utf-8")
    subprocess.run([str(SOLUTION_DIR / "make_patch.sh")], check=True)
    assert (SOLUTION_DIR / "reference.patch").read_text(encoding="utf-8") == before


def test_the_starter_scores_zero_on_the_short_scenario(starter_short):
    reward, failing, run, _ = starter_short
    assert reward == 0
    assert run.get("candidate_failure_count") == 0, "a starter command crashed: it must be buggy, not broken"
    assert REQUIRED_GROUPS <= set(failing), f"failing groups {failing}"
    for group in ONE_OF:
        assert group & set(failing), f"none of {group} fails: {failing}"


def test_the_starter_passes_pipeline_validate(starter_short):
    _, _, _, document = starter_short
    assert document["_exit"] == 0 and document.get("passed") is True, document


@pytest.mark.slow
def test_the_starter_scores_zero_on_l6_and_pairs_with_the_required_groups_failing(starter_l6):
    reward, failing, run, _ = starter_l6
    assert reward == 0
    assert run.get("candidate_failure_count") == 0
    assert REQUIRED_GROUPS <= set(failing), f"failing groups {failing}"
    for group in ONE_OF:
        assert group & set(failing)


@pytest.mark.slow
def test_the_patched_starter_scores_reward_one_on_l6_and_pairs(tmp_path):
    workspace = copy_starter(tmp_path / "ws")
    subprocess.run([str(SOLUTION_DIR / "solve.sh"), str(workspace)], check=True)
    reward, failing, run, _ = score_tree(workspace, "l6", all_pairs=True)
    assert failing == [] and reward == 1, f"failing groups {failing}: {run}"
