"""Reference B must be a genuinely independent implementation of the public contract.

Failure mode: a shipped module that imports reference A (``northstar``), the oracle, the verifier or a
SQL/dataframe engine would make the "second valid implementation" a copy of one of them, so its pass
would prove nothing about the verifier grading observable behavior.
"""

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "northstar_b"
FORBIDDEN = {"northstar", "independent_oracle", "verifier", "authoring", "qa", "duckdb", "pandas",
             "polars", "pyarrow", "sqlalchemy", "apsw"}
# sqlite3 is the file format of the two ops.db surface tables the public contract names; only the one
# module that writes them may import it, and no analytical code may.
SQLITE_MODULE = "opsdb.py"


def _imports(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_the_package_exists_and_has_modules():
    assert sorted(PACKAGE.glob("*.py")), "northstar_b has no modules"


def test_no_module_imports_a_forbidden_package():
    for path in sorted(PACKAGE.glob("*.py")):
        bad = _imports(path) & FORBIDDEN
        assert not bad, f"{path.name} imports {sorted(bad)}"


def test_only_the_ops_db_module_touches_sqlite():
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name != SQLITE_MODULE:
            assert "sqlite3" not in _imports(path), f"{path.name} imports sqlite3"


def test_no_module_mentions_a_sql_engine_in_code():
    """No dynamic import tricks: the forbidden names never appear in an ``__import__`` or importlib call."""
    for path in sorted(PACKAGE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for needle in ("__import__(", "importlib.import_module("):
            assert needle not in text, f"{path.name} uses {needle}"
        for name in ("duckdb", "northstar.", "independent_oracle", "verifier"):
            assert f"import {name}" not in text and f"from {name}" not in text, f"{path.name} {name}"


def test_package_has_no_third_party_dependency():
    import sys

    stdlib = set(sys.stdlib_module_names)
    for path in sorted(PACKAGE.glob("*.py")):
        for name in _imports(path):
            assert name in stdlib or name == "northstar_b", f"{path.name} imports {name}"
