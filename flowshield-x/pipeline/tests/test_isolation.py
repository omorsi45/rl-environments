"""The shipped ``northstar`` package is a self-contained platform: it never imports the independent
oracle, the authoring tools or the verifier, never reads the clock or a random source, never touches the
network, and never computes with floats (processing-contract.md section 1 and section 7)."""

import ast
import os
import subprocess
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
PACKAGE = PIPELINE / "northstar"

FORBIDDEN_PROJECT = ("independent_oracle", "authoring", "verifier", "reference_solutions", "qa")
FORBIDDEN_NONDETERMINISTIC = ("random", "secrets", "uuid", "time", "datetime")
FORBIDDEN_NETWORK = ("socket", "http", "urllib", "requests", "ssl", "ftplib", "smtplib", "asyncio",
                     "flask", "fastapi", "uvicorn", "aiohttp")


def _imports(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_no_forbidden_imports_anywhere_in_the_package():
    modules = sorted(PACKAGE.glob("*.py"))
    assert len(modules) >= 18
    for path in modules:
        imported = _imports(path)
        for group in (FORBIDDEN_PROJECT, FORBIDDEN_NONDETERMINISTIC, FORBIDDEN_NETWORK):
            assert not imported & set(group), (path.name, imported & set(group))


def test_no_float_arithmetic_in_the_package():
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, float):
                raise AssertionError(f"{path.name}:{node.lineno} float literal")
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "float":
                raise AssertionError(f"{path.name}:{node.lineno} float() call")


def test_importing_the_cli_loads_no_verification_code():
    code = ("import sys; import northstar.cli, northstar.scheduler, northstar.observe, "
            "northstar.commands; bad = [m for m in sys.modules if m.split('.')[0] in "
            f"{FORBIDDEN_PROJECT!r}]; print(bad); sys.exit(1 if bad else 0)")
    env = dict(os.environ, PYTHONPATH=str(PIPELINE))
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                          cwd=str(PIPELINE))
    assert done.returncode == 0, done.stdout + done.stderr
