"""Import independence check (Global Constraints of the plan).

``scan_imports`` walks every ``.py`` file under a repository root, resolves absolute imports with
``ast`` and applies the five independence rules. Relative imports are not resolved: by construction
they stay inside their own package.
"""

import ast
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = frozenset({".venv", "build", "harbor", ".superpowers", ".git", "__pycache__"})
STDLIB = frozenset(sys.stdlib_module_names)

ORACLE = ("src", "independent_oracle")
HISTORY_CHECKER = ("src", "independent_oracle", "history_checker")
MERIDIAN = ("src", "meridian")
RECOMPUTE = ("reference_solutions", "recompute")
INCREMENTAL = ("reference_solutions", "incremental")
CONTROLLER = ("controller",)


class Violation(NamedTuple):
    path: str
    line: int
    module: str
    rule: str


def _under(parts: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    return parts[: len(prefix)] == prefix


def _hits(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _imports(tree: ast.AST):
    """Yield (lineno, module, candidates): `candidates` adds `module.name` for `from module import name`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, [alias.name]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module, [node.module] + [f"{node.module}.{a.name}" for a in node.names]


def _own_names(directory: Path) -> frozenset[str]:
    """Top-level module and package names that live directly in `directory`."""
    names = set()
    for child in directory.iterdir():
        if child.suffix == ".py":
            names.add(child.stem)
        elif child.is_dir() and child.name != "__pycache__":
            names.add(child.name)
    return frozenset(names)


def _forbidden(candidates: list[str], prefixes: tuple[str, ...]) -> str | None:
    for name in candidates:
        for prefix in prefixes:
            if _hits(name, prefix):
                return name
    return None


def _check_closed(module: str, own_package: str | None, own: frozenset[str]) -> bool:
    """True when `module` is standard library or inside the own directory (closed-world rules)."""
    top = module.split(".")[0]
    if top in STDLIB:
        return True
    if own_package is not None and _hits(module, own_package):
        return True
    return top in own


def scan_imports(root: Path) -> list[Violation]:
    found: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if SKIP_DIRS.intersection(rel.parts):
            continue
        parts = rel.parts
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        closed_pkg = None
        if _under(parts, RECOMPUTE) or _under(parts, INCREMENTAL):
            closed_pkg = ".".join(parts[:2])
        elif _under(parts, CONTROLLER):
            closed_pkg = "controller"
        own = _own_names(path.parent) if closed_pkg else frozenset()
        for lineno, module, candidates in _imports(tree):

            def add(rule: str, name: str) -> None:
                found.append(Violation(rel.as_posix(), lineno, name, rule))

            if _under(parts, ORACLE):
                name = _forbidden(
                    candidates, ("meridian", "verifier", "authoring", "controller", "reference_solutions")
                )
                if name:
                    add("oracle-independent", name)
            if _under(parts, HISTORY_CHECKER):
                name = _forbidden(
                    candidates, ("independent_oracle.policy_model", "independent_oracle.business_model")
                )
                if name:
                    add("history-checker-independent", name)
            if _under(parts, MERIDIAN):
                name = _forbidden(
                    candidates,
                    (
                        "independent_oracle.policy_model",
                        "independent_oracle.business_model",
                        "verifier",
                        "authoring",
                    ),
                )
                if name:
                    add("meridian-independent", name)
            if closed_pkg and not _check_closed(module, closed_pkg, own):
                add("closed-world", module)
    return found


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_independence_rules_hold():
    violations = scan_imports(REPO_ROOT)
    assert violations == []


@pytest.mark.parametrize(
    ("rel", "source", "rule", "module"),
    [
        (
            "src/independent_oracle/a.py",
            "import meridian.constants\n",
            "oracle-independent",
            "meridian.constants",
        ),
        ("src/independent_oracle/a.py", "from verifier import x\n", "oracle-independent", "verifier"),
        (
            "src/independent_oracle/a.py",
            "from reference_solutions import x\n",
            "oracle-independent",
            "reference_solutions",
        ),
        ("src/independent_oracle/a.py", "import authoring\n", "oracle-independent", "authoring"),
        ("src/independent_oracle/a.py", "import controller.main\n", "oracle-independent", "controller.main"),
        (
            "src/independent_oracle/history_checker/a.py",
            "from independent_oracle.policy_model import allowed\n",
            "history-checker-independent",
            "independent_oracle.policy_model",
        ),
        (
            "src/independent_oracle/history_checker/a.py",
            "from independent_oracle import business_model\n",
            "history-checker-independent",
            "independent_oracle.business_model",
        ),
        ("src/meridian/a.py", "import verifier.bundle\n", "meridian-independent", "verifier.bundle"),
        ("src/meridian/a.py", "from authoring import incident\n", "meridian-independent", "authoring"),
        (
            "src/meridian/a.py",
            "from independent_oracle.policy_model import x\n",
            "meridian-independent",
            "independent_oracle.policy_model",
        ),
        (
            "src/meridian/a.py",
            "from independent_oracle import business_model\n",
            "meridian-independent",
            "independent_oracle.business_model",
        ),
        ("reference_solutions/recompute/a.py", "import meridian\n", "closed-world", "meridian"),
        (
            "reference_solutions/recompute/a.py",
            "import reference_solutions.incremental\n",
            "closed-world",
            "reference_solutions.incremental",
        ),
        (
            "reference_solutions/incremental/a.py",
            "from independent_oracle import x\n",
            "closed-world",
            "independent_oracle",
        ),
        ("reference_solutions/incremental/a.py", "import pytest\n", "closed-world", "pytest"),
        ("controller/a.py", "import meridian.constants\n", "closed-world", "meridian.constants"),
        (
            "controller/a.py",
            "from reference_solutions.recompute import x\n",
            "closed-world",
            "reference_solutions.recompute",
        ),
    ],
)
def test_scanner_flags_each_forbidden_import(tmp_path, rel, source, rule, module):
    _write(tmp_path, rel, source)
    assert scan_imports(tmp_path) == [Violation(rel, 1, module, rule)]


@pytest.mark.parametrize(
    "files",
    [
        {"src/independent_oracle/a.py": "import json\nfrom independent_oracle import b\nfrom . import c\n"},
        {"src/independent_oracle/history_checker/a.py": "from independent_oracle import events\n"},
        {
            "src/meridian/a.py": (
                "import sqlite3\nfrom meridian import constants\nfrom independent_oracle import history_checker\n"
            )
        },
        {
            "reference_solutions/recompute/a.py": (
                "import json\nimport b\nfrom reference_solutions.recompute import b\n"
            ),
            "reference_solutions/recompute/b.py": "",
        },
        {
            "controller/a.py": "import sys\nfrom controller import b\nimport pkg.mod\n",
            "controller/b.py": "",
            "controller/pkg/__init__.py": "",
            "controller/pkg/mod.py": "",
        },
        {"tests/a.py": "import pytest\nimport meridian\nimport verifier\n"},
        {"harbor/x/a.py": "import meridian\n"},
        {".venv/lib/a.py": "import meridian\n"},
        {"build/a.py": "import meridian\n"},
        {"src/independent_oracle/.superpowers/a.py": "import meridian\n"},
    ],
)
def test_scanner_accepts_allowed_and_skipped_imports(tmp_path, files):
    for rel, source in files.items():
        _write(tmp_path, rel, source)
    assert scan_imports(tmp_path) == []


def test_scanner_reports_only_the_offending_file(tmp_path):
    _write(tmp_path, "src/independent_oracle/ok.py", "import json\n")
    _write(tmp_path, "src/independent_oracle/bad.py", "import json\n\nimport meridian\n")
    assert scan_imports(tmp_path) == [
        Violation("src/independent_oracle/bad.py", 3, "meridian", "oracle-independent")
    ]
