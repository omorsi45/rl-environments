"""The solver repository sources (`authoring/solver_repo/`, design 06-P6 part P6a items 3 and 4) and
their layout (`authoring/packaging/repository.py`): what goes into `/app/aegis`, that nothing
hidden does, that the documentation states the grader's actual rules, and the scenario helpers of
the tools. Fast tests only (the tools are run in `tests/test_solver_tools.py`, slow).
"""

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

import pytest

from authoring.packaging import repository
from authoring.testsupport import scratch
from verifier.behavioral import cases
from verifier.formal import grade, policy_scan
from independent_oracle import scenario_runner

REPO = Path(__file__).resolve().parents[1]
SOLVER_REPO = REPO / "authoring" / "solver_repo"
DOCS = SOLVER_REPO / "docs"
OBLIGATIONS = json.loads((REPO / "specification" / "obligations.json").read_text())
HIDDEN = ("reference_solutions", "verifier/behavioral", "independent_oracle", "qa", "authoring/testsupport")

sys.path.insert(0, str(SOLVER_REPO / "tools"))
import aegis_cli  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---- the layout ----------------------------------------------------------------------------

def test_plan_holds_the_trusted_project_the_starter_the_sources_and_the_tool_library():
    plan = repository.plan()
    for rel in ("lean-toolchain", "lakefile.toml", "lake-manifest.json", "Main.lean", "Aegis.lean",
                "obligations.json", "Aegis/Spec/Obligations.lean", "Aegis/Runtime/Cli.lean",
                "Aegis/Impl.lean", "Aegis/Impl/Journal/Engine.lean", "Aegis/Proofs.lean", "Aegis/Proofs/Basic.lean",
                "README.md", "pytest.ini", "docs/CONTRACT.md", "docs/OBLIGATIONS.md", "docs/RULES.md",
                "docs/GRADING.md", "docs/TOOLS.md", "docs/DEFECTS.md", "tools/obligation_report",
                "tools/replay", "tools/inspect", "tools/aegis_cli.py", "public_tests/conftest.py",
                "public_tests/test_public_fixtures.py", "tools/_lib/verifier/formal/grade.py",
                "tools/_lib/verifier/formal/audit/AegisAudit/Main.lean",
                "tools/_lib/specification/obligations.json"):
        assert rel in plan, rel
    assert "instruction.md" not in plan
    assert plan["docs/CONTRACT.md"] == REPO / "docs" / "CONTRACT.md"
    assert plan["Aegis/Impl/Journal/Engine.lean"] == REPO / "authoring/starter/Aegis/Impl/Journal/Engine.lean"
    spec = [rel for rel in plan if plan[rel].is_relative_to(REPO / "specification")]
    assert sorted(r for r in spec if not r.startswith("tools/")) == sorted(
        r.removeprefix("tools/_lib/specification/") for r in spec if r.startswith("tools/"))
    assert not any(".lake" in rel.split("/") or rel.endswith(".pyc") for rel in plan)


def test_nothing_hidden_reaches_the_repository():
    # catches: a reference proof, the hidden suite, the oracle or a QA file copied into the agent's
    # repository, by path or by content
    plan = repository.plan()
    hidden_hashes = set()
    for tree in HIDDEN:
        for path in (REPO / tree).rglob("*"):
            if path.is_file() and ".lake" not in path.parts and "__pycache__" not in path.parts:
                hidden_hashes.add(_sha(path))
    for rel, source in plan.items():
        assert not any(source.is_relative_to(REPO / tree) for tree in HIDDEN), (rel, source)
        if source.stat().st_size:  # an empty file (an `__init__.py`) reveals nothing
            assert _sha(source) not in hidden_hashes, (rel, source)


def test_write_repository_is_deterministic_with_fixed_modes():
    root = Path(os.environ["AEGIS_BUILD"])
    with scratch.Scope("p6a-layout") as owner:
        first = owner.add(root / "p6a-layout-1")
        second = owner.add(root / "p6a-layout-2")
        for d in (first, second):
            shutil.rmtree(d, ignore_errors=True)
        written = repository.write_repository(first)
        assert repository.write_repository(second) == written
        for rel in written:
            a, b = first / rel, second / rel
            assert a.read_bytes() == b.read_bytes() == repository.plan()[rel].read_bytes(), rel
            mode = stat.S_IMODE(a.stat().st_mode)
            assert mode == (0o755 if rel in repository.EXECUTABLES else 0o644), (rel, oct(mode))
        with pytest.raises(ValueError, match="not empty"):
            repository.write_repository(first)


def test_tool_scripts_are_executable_in_the_source_tree():
    for rel in repository.EXECUTABLES:
        path = SOLVER_REPO / rel
        assert path.read_text().startswith("#!/usr/bin/env python3\n"), rel
        assert os.access(path, os.X_OK), rel


# ---- documentation states the grader's actual rules ----------------------------------------

def _backticked(paragraph: str) -> set:
    return set(re.findall(r"`([^`]+)`", paragraph))


def _bullet(text: str, start: str) -> str:
    """The bullet of RULES.md that starts with `start`, up to the next bullet."""
    i = text.index(f"- {start}")
    j = text.find("\n- ", i + 1)
    return text[i:j if j >= 0 else len(text)]


def test_rules_list_exactly_the_scanners_words_commands_and_attributes():
    # catches: documentation that drifted from verifier/formal/policy_scan.py (a solver told a word
    # is allowed that the grader rejects, or the reverse)
    rules = (DOCS / "RULES.md").read_text()
    words = _backticked(_bullet(rules, "Banned words"))
    assert words == set(policy_scan.BANNED_TOKENS) | {"unsafe"}
    assert "starts with `unsafe`" in _bullet(rules, "Banned words")
    commands = _backticked(_bullet(rules, "Banned command words"))
    assert commands - {"pre"} == set(policy_scan.banned_command_set())
    allowed = _backticked(_bullet(rules, "Allowed commands"))
    assert set(policy_scan.COMMAND_ALLOWLIST) <= allowed
    attributes = _backticked(_bullet(rules, "Attributes"))
    assert set(policy_scan.ATTR_NAMES) <= attributes
    assert attributes - set(policy_scan.ATTR_NAMES) <= set(policy_scan.ATTR_ARG_WORDS) | set(policy_scan.ATTR_ARG_SYMS) | {
        "@[...]", "attribute [...]", "local", "scoped", "-name", "@[simp high]", "@[grind =]",
        "attribute [local simp] foo"}
    flat = " ".join(rules.split())
    for case in ("doc.verso", "`lexer-ambiguity`", "open _root_.List", "`in`", "`omit`", "`include`",
                 "Words inside string literals are checked too", "s!\"a {f \"x\"} b\""):
        assert case in flat, case


def test_rules_list_the_lean_parser_layers_tokens_and_attributes():
    policy_lean = (REPO / "verifier/formal/audit/AegisAudit/Policy.lean").read_text()
    banned_atoms = re.search(r"def bannedAtoms : List String :=\s*\[([^\]]*)\]", policy_lean).group(1)
    banned_idents = re.search(r"def bannedIdents : List String := \[([^\]]*)\]", policy_lean).group(1)
    rules = (DOCS / "RULES.md").read_text()
    layer2 = rules[rules.index("### Layer 2"):]
    for word in re.findall(r'"([^"]+)"', banned_atoms + banned_idents):
        assert f"`{word}`" in layer2, word
    allowed = re.search(r"def allowedAttributes : List String := \[(.*?)\]", policy_lean, re.S).group(1)
    assert set(re.findall(r'"([^"]+)"', allowed)) == set(policy_scan.ATTR_NAMES)


def test_obligations_doc_lists_the_17_in_order():
    text = (DOCS / "OBLIGATIONS.md").read_text()
    rows = re.findall(r"^\| (\d+) \| `([^`]+)` \| `([^`]+)` \|$", text, re.M)
    assert [(t, p) for _, t, p in rows] == [(o["theorem"], o["prop"]) for o in OBLIGATIONS]
    meanings = re.findall(r"^\*\*(\d+)\. `([A-Za-z]+)`\.\*\*", text, re.M)
    assert [m[1] for m in meanings] == [o["prop"].split(".")[-1] for o in OBLIGATIONS]


def test_grading_doc_states_the_graders_limits():
    text = (DOCS / "GRADING.md").read_text()
    for seconds in (grade.POLICY_TIMEOUT_SECONDS, grade.BUILD_TIMEOUT_SECONDS, grade.AUDIT_TIMEOUT_SECONDS,
                    int(grade.DEFAULT_BUDGET_SECONDS), scenario_runner.TIMEOUT_SECONDS):
        assert f"| {seconds} s" in text, seconds
    assert f"more than {cases.DEFAULT_MAX_WRITES} writes" in text
    for gate in ("module", "trusted-equality", "replay", "engine", "`main`", "dependency"):
        assert gate in text, gate


def test_defects_doc_states_the_audits_witness():
    # the audit's required type (verifier/formal/audit/AegisAudit/Obligations.lean, defectWitnessType)
    text = (DOCS / "DEFECTS.md").read_text()
    assert ("theorem Aegis.Proofs.defect_witness : ∀ E : Aegis.Spec.Engine, ¬ Aegis.Spec.AllObligations E"
            in text)
    assert "Aegis/Proofs/DefectWitness.lean" in text and "Aegis/Proofs/DEFECT_REPORT.md" in text
    assert "import Aegis.Proofs.DefectWitness" in text


def test_texts_are_neutral_and_have_no_em_dashes():
    banned = re.compile(r"\b(Claude|Kiro|AI|assistant|benchmark|evaluation|calibration|Harbor|"
                        r"reference solution|engine A|engine B|starter|mutant)\b")
    for path in [*SOLVER_REPO.rglob("*"), *(REPO / "authoring" / "starter").rglob("*")]:
        if path.is_file() and path.suffix in (".md", ".py", ".lean", ".json", ".ini", "") \
                and "__pycache__" not in path.parts:
            text = path.read_text(encoding="utf-8")
            assert "\u2014" not in text, path
            assert not banned.findall(text), (path, banned.findall(text))


def test_instruction_names_the_editable_paths_and_the_reward_rule():
    text = (SOLVER_REPO / "instruction.md").read_text()
    for rel in ("`Aegis/Impl.lean`", "`Aegis/Impl/`", "`Aegis/Proofs.lean`", "`Aegis/Proofs/`", "/app/aegis",
                "docs/CONTRACT.md", "docs/OBLIGATIONS.md", "RULES.md", "GRADING.md", "TOOLS.md", "DEFECTS.md"):
        assert rel in text, rel
    assert "reward 1" in text and "no partial credit" in text


# ---- the scenario helpers of the tools -----------------------------------------------------

def test_load_scenario_rejects_malformed_files(tmp_path):
    bad = {
        "not a list": {"processes": 3},
        "unknown key": {"processes": [], "extra": 1},
        "process key": {"processes": [{"ops": [], "bogus": 1}]},
        "crash keys": {"processes": [{"ops": ["read 0"], "crash": {"op": 0, "k": 0}}]},
        "torn without k": {"processes": [{"recover": {"k": None, "torn": True}}]},
        "bool k": {"processes": [{"recover": {"k": True, "torn": False}}]},
        "outcome length": {"processes": [{"ops": []}], "outcomes": [{"resolution": "x", "responses": []}]},
        "newline op": {"processes": [{"ops": ["read 0\nread 1"]}]},
    }
    for name, data in bad.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(data))
        with pytest.raises(aegis_cli.ScenarioError):
            aegis_cli.load_scenario(path)
    path = tmp_path / "bare.json"
    path.write_text(json.dumps([{"ops": ["read 0"]}]))
    assert aegis_cli.load_scenario(path) == {"description": "", "processes": [{"ops": ["read 0"]}], "outcomes": None}


def _result(spec, exit_code, responses):
    return aegis_cli.ProcessResult(spec, [], exit_code, responses, "", "")


def test_check_compares_json_strictly_and_checks_exit_codes():
    # catches: `true` accepted for `1` (Python's True == 1), and a crash that exited 0 accepted
    outcomes = [{"resolution": "x", "responses": [[{"value": 1}]]}]
    spec = {"ops": ["read 0"]}
    assert aegis_cli.check([_result(spec, 0, [{"value": 1}])], outcomes) is None
    assert aegis_cli.check([_result(spec, 0, [{"value": True}])], outcomes) is not None
    assert aegis_cli.check([_result(spec, 4, [{"value": 1}])], outcomes) is not None
    crash = {"ops": ["read 0"], "crash": {"op": 0, "k": 0, "torn": False}}
    assert aegis_cli.expected_exit(crash) == 3
    assert aegis_cli.expected_exit({"recover": {"k": None, "torn": False}}) == 0
    assert aegis_cli.expected_exit({"recover": {"k": 0, "torn": False}}) == 3
    assert aegis_cli.command("b", "d", {"recover": {"k": 2, "torn": True}}, trace_writes=True) == [
        "b", "recover", "--data", "d", "--crash-k", "2", "--torn", "--trace-writes"]
    assert aegis_cli.command("b", "d", crash) == ["b", "run", "--data", "d", "--crash-op", "0", "--crash-k", "0"]


def test_format_process_pairs_lines_with_responses_and_marks_the_crash():
    spec = {"ops": ["commit 1 0=1", "bogus", "", "commit 2 0=2", "read 0"], "crash": {"op": 1, "k": 0, "torn": False}}
    res = aegis_cli.ProcessResult(spec, ["aegis", "run"], 3, [{"committed": {"seq": 1, "txn": 1, "digest": 1}},
                                                              {"error": "parse"}], "", "", [1, 2], [[], ["ok pin 0"], [], []])
    text = "\n".join(aegis_cli.format_process(0, res))
    assert '-> {"committed":{"seq":1,"txn":1,"digest":1}}   [writes 1]' in text
    assert '-> {"error":"parse"}' in text and "commit 2 0=2" in text and "(crash here)   [writes 2]" in text
    assert "read 0                   (not read" in text and "file 1 slot 0: ok pin 0" in text
