"""Guard tests for the trust boundary.

* Trusted modules (`Aegis/Spec*`, `Aegis/Runtime*`) never import solver modules
  (`Aegis.Impl*`, `Aegis.Proofs*`), so the trusted part builds without any submission.
* `Main.lean` is exactly the one-line application, so the executable runs the engine
  that the proofs are about and nothing else.
* The trusted modules build alone from a copy of `specification/` that has no
  `Aegis/Impl*` or `Aegis/Proofs*` (slow: a real `lake build`).
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from authoring.testsupport import scratch
from conftest import aegis_build, repo_root

SOLVER_ROOTS = ("Aegis.Impl", "Aegis.Proofs")

EXPECTED_MAIN = [
    "import Aegis",
    "def main (args : List String) : IO UInt32 := Aegis.Runtime.mainWith Aegis.Impl.engine args",
]

# The command documented in the README and used by P4 to prebuild the trusted environment.
TRUSTED_BUILD = ["lake", "build", "--wfail", "Aegis.Spec", "Aegis.Runtime"]

_IMPORT_LINE = re.compile(r"^\s*(?:(?:public|meta|private)\s+)*import\s+(.*)$")


def _spec_dir() -> Path:
    return repo_root() / "specification"


def imported_modules(text: str) -> list:
    """Module names imported by a Lean source text (one or several per `import` line)."""
    modules = []
    for line in text.splitlines():
        match = _IMPORT_LINE.match(line)
        if match:
            modules.extend(match.group(1).split("--", 1)[0].split())
    return modules


def is_solver_module(name: str) -> bool:
    return any(name == root or name.startswith(root + ".") for root in SOLVER_ROOTS)


def trusted_files(spec_dir: Path) -> list:
    """Every .lean file of the trusted modules: Aegis/Spec*, Aegis/Runtime*."""
    aegis = spec_dir / "Aegis"
    files = []
    for stem in ("Spec", "Runtime"):
        top = aegis / f"{stem}.lean"
        if top.is_file():
            files.append(top)
        folder = aegis / stem
        if folder.is_dir():
            files.extend(sorted(folder.rglob("*.lean")))
    return files


def violations(spec_dir: Path) -> list:
    """`file: module` for each trusted file that imports a solver module."""
    found = []
    for path in trusted_files(spec_dir):
        for module in imported_modules(path.read_text(encoding="utf-8")):
            if is_solver_module(module):
                found.append(f"{path.relative_to(spec_dir)}: {module}")
    return found


def main_lines(text: str) -> list:
    """Non-blank lines of Main.lean with trailing whitespace removed."""
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def copy_trusted_only(spec_dir: Path, dest: Path) -> None:
    """Copy `spec_dir` to `dest` without any `.lake/` directory."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(spec_dir, dest, ignore=shutil.ignore_patterns(".lake"))


# ---- the guards over the real tree ------------------------------------------------

def test_there_are_trusted_files_to_check():
    names = {p.relative_to(_spec_dir()).as_posix() for p in trusted_files(_spec_dir())}
    assert "Aegis/Spec.lean" in names
    assert "Aegis/Runtime.lean" in names
    assert "Aegis/Spec/Obligations.lean" in names
    assert "Aegis/Runtime/Cli.lean" in names


def test_trusted_modules_do_not_import_solver_modules():
    assert violations(_spec_dir()) == []


def test_main_lean_is_exactly_the_one_line_application():
    text = (_spec_dir() / "Main.lean").read_text(encoding="utf-8")
    assert main_lines(text) == EXPECTED_MAIN


def test_specification_has_no_solver_modules():
    aegis = _spec_dir() / "Aegis"
    stray = [p.name for p in aegis.iterdir() if p.name.startswith(("Impl", "Proofs"))]
    assert stray == []


# ---- each guard fails when its condition is broken (scratch copies only) ----------

def _scratch_spec(tmp_path: Path) -> Path:
    scratch = tmp_path / "spec"
    copy_trusted_only(_spec_dir(), scratch)
    return scratch


@pytest.mark.parametrize("target", ["Spec/Storage.lean", "Runtime/Cli.lean", "Spec.lean", "Runtime.lean"])
@pytest.mark.parametrize("module", ["Aegis.Impl", "Aegis.Proofs", "Aegis.Impl.Deep", "Aegis.Proofs.Foo"])
def test_import_of_a_solver_module_is_detected(tmp_path, target, module):
    scratch = _scratch_spec(tmp_path)
    path = scratch / "Aegis" / target
    path.write_text(f"import {module}\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert violations(scratch) == [f"Aegis/{target}: {module}"]


def test_solver_import_on_a_multi_module_line_is_detected(tmp_path):
    scratch = _scratch_spec(tmp_path)
    path = scratch / "Aegis" / "Spec" / "System.lean"
    path.write_text("import Aegis.Spec.Storage Aegis.Proofs\n" + path.read_text(encoding="utf-8"),
                    encoding="utf-8")
    assert violations(scratch) == ["Aegis/Spec/System.lean: Aegis.Proofs"]


def test_lookalike_module_names_are_not_flagged():
    assert not is_solver_module("Aegis.Implementation")
    assert not is_solver_module("Aegis.ProofsX")
    assert is_solver_module("Aegis.Impl")
    assert is_solver_module("Aegis.Proofs.O01")


def test_a_changed_main_is_detected(tmp_path):
    scratch = _scratch_spec(tmp_path)
    main = scratch / "Main.lean"
    original = main.read_text(encoding="utf-8")
    assert main_lines(original) == EXPECTED_MAIN
    for broken in (
        original + "def extra : Nat := 0\n",
        original.replace("Aegis.Impl.engine", "Aegis.Runtime.nullEngine"),
        original.replace("import Aegis\n", ""),
    ):
        assert main_lines(broken) != EXPECTED_MAIN
    # trailing whitespace and blank lines are not a change
    assert main_lines(original.replace("\n", "  \n") + "\n\n") == EXPECTED_MAIN


# ---- the trusted-only build -------------------------------------------------------

@pytest.mark.slow
def test_trusted_modules_build_without_impl_and_proofs():
    with scratch.Scope("trusted-only") as owner:
        dest = owner.add(aegis_build() / "trusted-only")
        copy_trusted_only(_spec_dir(), dest)
        aegis = dest / "Aegis"
        assert not any(p.name.startswith(("Impl", "Proofs")) for p in aegis.iterdir())
        assert not (dest / ".lake").exists()
        assert shutil.which("lake"), "lake not on PATH: load scripts/env.sh (make test does)"
        result = subprocess.run(TRUSTED_BUILD, cwd=dest, capture_output=True, text=True, env=os.environ.copy())
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Build completed successfully" in result.stdout + result.stderr
