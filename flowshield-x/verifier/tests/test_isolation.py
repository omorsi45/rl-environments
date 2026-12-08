"""The verifier is the trusted grader: stdlib only (plus the oracle and authoring packages, which are
themselves stdlib only), never the candidate package, and runnable isolated (``python3 -I -S``)."""

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERIFIER = ROOT / "verifier"

ALLOWED_PROJECT = {"verifier", "independent_oracle", "authoring"}
FORBIDDEN = {"northstar", "reference_solutions", "pipeline", "duckdb", "yaml", "fastapi", "pytest",
             "requests", "httpx", "hypothesis", "uvicorn"}


def _modules() -> list:
    return sorted(p for p in VERIFIER.rglob("*.py") if "tests" not in p.relative_to(VERIFIER).parts)


def _imports(path: Path) -> set:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_the_verifier_imports_only_the_stdlib_the_oracle_and_authoring():
    modules = _modules()
    assert len(modules) >= 5
    for path in modules:
        for name in _imports(path):
            assert name not in FORBIDDEN, (path.name, name)
            assert name in sys.stdlib_module_names or name in ALLOWED_PROJECT, (path.name, name)


def test_the_verifier_never_imports_or_names_the_candidate_package():
    for path in _modules():
        assert "northstar" not in _imports(path)
        source = path.read_text(encoding="utf-8")
        assert "import northstar" not in source and "from northstar" not in source


def test_run_py_lists_its_groups_isolated_without_pythonpath():
    done = subprocess.run([sys.executable, "-I", "-S", str(VERIFIER / "run.py"), "--list-groups"],
                          capture_output=True, text=True, cwd="/", env={}, timeout=120)
    assert done.returncode == 0, done.stderr
    names = json.loads(done.stdout)
    assert names == ["analytical", "publication_completeness", "purpose_confidentiality",
                     "publication_history", "intermediate_boundary", "lifecycle",
                     "recovery_idempotence", "noninterference", "relational"]


def test_a_group_that_raises_fails_closed_and_the_others_still_run(l6_expected, l6_clean, monkeypatch):
    from verifier import groups

    def boom(expected, observed, snapshots):
        raise RuntimeError("grader bug")

    monkeypatch.setattr(groups, "GROUPS", ((groups.GROUPS[0][0], boom),) + groups.GROUPS[1:])
    results = groups.run_groups(l6_expected, l6_clean)
    assert [r.name for r in results] == list(groups.GROUP_NAMES)
    assert not results[0].passed and results[0].findings[0].code == "analytical.grader_error"
    assert all(r.passed for r in results[1:3])


def test_a_run_with_no_snapshots_fails_every_group(l6_expected, l6_clean):
    import dataclasses

    from verifier.groups import GROUP_NAMES, run_groups

    results = run_groups(l6_expected, dataclasses.replace(l6_clean, day_snapshots=[]))
    assert [r.name for r in results] == list(GROUP_NAMES) and not any(r.passed for r in results)
