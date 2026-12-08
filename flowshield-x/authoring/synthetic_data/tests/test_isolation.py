"""Authoring code may use the oracle for validation, never the platform, reference or verifier;
its generators are integer-only and draw randomness only from a passed-in ``random.Random``."""

import ast
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
FORBIDDEN_ROOTS = {"platform", "reference_solutions", "verifier", "harbor", "calibration", "qa"}
MODULES = sorted(p for p in PACKAGE.rglob("*.py") if "__pycache__" not in p.parts)
SOURCES = [p for p in MODULES if "tests" not in p.relative_to(PACKAGE).parts]
FLOAT_RANDOM_CALLS = {"random", "uniform", "gauss", "choices", "triangular", "expovariate",
                      "normalvariate", "lognormvariate", "betavariate", "gammavariate"}


def imported_roots(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], node
        elif isinstance(node, ast.ImportFrom):
            yield ("authoring" if node.level else (node.module or "").split(".")[0]), node


def test_the_package_has_the_expected_modules():
    assert {"builder.py", "generate.py"} <= {p.name for p in SOURCES}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_no_import_from_platform_reference_solutions_or_verifier(path):
    bad = [(root, node.lineno) for root, node in imported_roots(path) if root in FORBIDDEN_ROOTS]
    assert not bad, f"{path.name} imports forbidden packages: {bad}"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_only_stdlib_oracle_and_authoring_imports(path):
    in_tests = "tests" in path.relative_to(PACKAGE).parts
    allowed = set(sys.stdlib_module_names) | {"independent_oracle", "authoring", "__future__"}
    if in_tests:
        allowed |= {"pytest"}
    bad = [(root, node.lineno) for root, node in imported_roots(path) if root not in allowed]
    assert not bad, f"{path.name} imports unexpected packages: {bad}"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_generation_code_is_integer_only_and_uses_no_float_randomness(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            problems.append(("float literal", node.lineno))
        if isinstance(node, (ast.BinOp, ast.AugAssign)) and isinstance(node.op, ast.Div):
            problems.append(("true division", node.lineno))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"float", "round"}:
            problems.append((f"{node.func.id}()", node.lineno))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in FLOAT_RANDOM_CALLS:
            problems.append((f"float randomness .{node.func.attr}()", node.lineno))
        if isinstance(node, ast.Import) and any(a.name in {"math", "decimal", "fractions", "statistics"}
                                                 for a in node.names):
            problems.append(("numeric helper import", node.lineno))
    assert not problems, f"{path.name}: {problems}"
