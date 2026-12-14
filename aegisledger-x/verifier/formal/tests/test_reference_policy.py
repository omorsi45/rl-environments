"""Engines A and B against the policy scan: the graded trees are clean, the checks overlays are not."""

import json
import os
import subprocess
import sys
from pathlib import Path

from authoring.testsupport.submissions import merged
from verifier.formal.policy_scan import scan_project

REPO = Path(__file__).resolve().parents[3]
ENGINE_A = REPO / "reference_solutions" / "journal_oriented"
COMMON = REPO / "reference_solutions" / "common"
CHECKS = REPO / "reference_solutions" / "journal_oriented_checks"


def test_engine_a_graded_tree_passes_the_policy_scan(tmp_path):
    # catches: a `#guard`, `#guard_msgs` or other banned command left in the graded file set
    project = merged(ENGINE_A, COMMON, dest=tmp_path / "graded")
    assert (project / "Aegis" / "Proofs" / "Obligations.lean").is_file()
    assert (project / "Aegis" / "Proofs" / "Kit" / "Simulation.lean").is_file()
    assert scan_project(project) == {"ok": True, "violations": []}


def test_engine_a_graded_tree_has_no_sanity_module(tmp_path):
    # catches: the sanity guards creeping back into the graded tree
    project = merged(ENGINE_A, COMMON, dest=tmp_path / "graded")
    assert not (project / "Aegis" / "Proofs" / "Sanity.lean").exists()
    assert (project / "Aegis" / "Proofs.lean").read_text() == "import Aegis.Proofs.Obligations\n"


def test_checks_overlay_reports_the_sanity_guards(tmp_path):
    # catches: a scanner that stops flagging `#guard`, or a checks overlay without guards (the
    # overlay would then protect nothing)
    project = merged(ENGINE_A, COMMON, CHECKS, dest=tmp_path / "checked")
    result = scan_project(project)
    assert result["ok"] is False
    assert {v["rule"] for v in result["violations"]} == {"hash-command"}
    assert {v["text"] for v in result["violations"]} == {"#guard"}
    assert {Path(v["file"]).name for v in result["violations"]} == {"Sanity.lean"}
    assert len(result["violations"]) == 31


def test_policy_scan_cli_reports_ok_on_engine_a(tmp_path):
    # catches: the CLI disagreeing with `scan_project` on the assembled engine A project
    project = merged(ENGINE_A, COMMON, dest=tmp_path / "graded")
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    run = subprocess.run([sys.executable, "-m", "verifier.formal.policy_scan", str(project)],
                         capture_output=True, text=True, cwd=REPO, env=env)
    assert run.returncode == 0, run.stdout
    assert json.loads(run.stdout) == {"ok": True, "violations": []}


ENGINE_B = REPO / "reference_solutions" / "snapshot_oriented"
CHECKS_B = REPO / "reference_solutions" / "snapshot_oriented_checks"


def test_engine_b_graded_tree_passes_the_policy_scan(tmp_path):
    # catches: a `#guard` or other banned command in engine B's graded files
    project = merged(ENGINE_B, COMMON, dest=tmp_path / "graded")
    assert (project / "Aegis" / "Impl" / "Snapshot" / "Engine.lean").is_file()
    assert (project / "Aegis" / "Proofs" / "Obligations.lean").is_file()
    assert (project / "Aegis" / "Proofs" / "SnapshotB" / "Derive.lean").is_file()
    assert scan_project(project) == {"ok": True, "violations": []}
    assert not (project / "Aegis" / "Proofs" / "Sanity.lean").exists()
    assert not (project / "Aegis" / "Proofs" / "CouplingChecks.lean").exists()


B_GUARD_FILES = ("Sanity.lean", "CouplingChecks.lean")


def test_engine_b_checks_overlay_reports_the_sanity_guards(tmp_path):
    # catches: a checks overlay for engine B without guards, or guards leaking elsewhere
    project = merged(ENGINE_B, COMMON, CHECKS_B, dest=tmp_path / "checked")
    result = scan_project(project)
    guards = {name: sum(1 for line in (CHECKS_B / "Aegis" / "Proofs" / name).read_text().splitlines()
                        if line.startswith("#guard"))
              for name in B_GUARD_FILES}
    assert result["ok"] is False
    assert {v["rule"] for v in result["violations"]} == {"hash-command"}
    assert {v["text"] for v in result["violations"]} == {"#guard"}
    assert {Path(v["file"]).name for v in result["violations"]} == set(B_GUARD_FILES)
    assert len(result["violations"]) == sum(guards.values())
    assert guards["Sanity.lean"] >= 12 and guards["CouplingChecks.lean"] >= 4
