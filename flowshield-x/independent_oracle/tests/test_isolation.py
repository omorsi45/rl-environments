"""The oracle is independent and stdlib-only, and its metric/hash code is integer-only."""

import ast
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {"platform", "reference_solutions", "verifier"}
ALLOWED_OUTSIDE_STDLIB = {"independent_oracle", "pytest"}  # pytest only inside tests/
MODULES = sorted(p for p in PACKAGE.rglob("*.py") if "__pycache__" not in p.parts)


def imported_roots(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], node
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import: stays inside the package
                yield "independent_oracle", node
            else:
                yield (node.module or "").split(".")[0], node


def test_the_package_has_modules_to_check():
    names = {p.name for p in MODULES}
    assert {"model.py", "loader.py", "analytical_model.py", "canonical.py"} <= names


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_no_import_from_platform_reference_solutions_or_verifier(path):
    bad = [(root, node.lineno) for root, node in imported_roots(path) if root in FORBIDDEN_ROOTS]
    assert not bad, f"{path.name} imports forbidden packages: {bad}"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_only_stdlib_imports(path):
    in_tests = "tests" in path.relative_to(PACKAGE).parts
    allowed = set(sys.stdlib_module_names) | {"independent_oracle", "__future__"}
    if in_tests:
        allowed |= ALLOWED_OUTSIDE_STDLIB
    bad = [(root, node.lineno) for root, node in imported_roots(path)
           if root not in allowed or (root == "pytest" and not in_tests)]
    assert not bad, f"{path.name} imports non-stdlib modules: {bad}"


def test_no_text_reference_to_forbidden_packages_in_source_imports():
    # belt and braces for dynamic imports such as importlib.import_module("platform....")
    for path in MODULES:
        if path.name == "test_isolation.py":
            continue
        text = path.read_text(encoding="utf-8")
        for forbidden in ("import_module(", "__import__("):
            assert forbidden not in text, f"{path.name} uses dynamic import"


@pytest.mark.parametrize("name", ["analytical_model.py", "canonical.py", "model.py"])
def test_metric_and_hash_code_is_integer_only(name):
    tree = ast.parse((PACKAGE / name).read_text(encoding="utf-8"))
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            problems.append(("float literal", node.lineno))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            problems.append(("true division", node.lineno))
        if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Div):
            problems.append(("true division", node.lineno))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"float", "round"}:
            problems.append((f"{node.func.id}()", node.lineno))
        if isinstance(node, ast.Import) and any(a.name in {"math", "decimal", "fractions", "statistics"}
                                                 for a in node.names):
            problems.append(("numeric helper import", node.lineno))
    assert not problems, f"{name}: {problems}"
