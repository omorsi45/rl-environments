"""Shared helpers for the AegisLedger X-MFE tests.

Run the suite through `make test-python` so that `scripts/env.sh` has exported
AEGIS_BUILD and put the venv on PATH.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent


def repo_root() -> Path:
    """Root of the checkout (or worktree) that holds these tests."""
    return _REPO_ROOT


def aegis_build() -> Path:
    """The build directory exported by scripts/env.sh. Created if missing."""
    value = os.environ.get("AEGIS_BUILD")
    if not value:
        raise RuntimeError("AEGIS_BUILD is not set; run the tests through `make test-python`")
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path


def assemble_script() -> Path:
    """The assembler under test. AEGIS_ASSEMBLE_SCRIPT points the tests at a scratch
    copy (used to check that each refusal test fails when its check is removed)."""
    override = os.environ.get("AEGIS_ASSEMBLE_SCRIPT")
    if override:
        return Path(override)
    return repo_root() / "verifier" / "formal" / "assemble.py"


def load_assemble():
    """Import the assembler as a module so a test can drive main() in process."""
    spec = importlib.util.spec_from_file_location("assemble_under_test", assemble_script())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_assemble(args, env=None):
    """Run the assembler with `args`; return the CompletedProcess.

    `env` replaces the child environment when given; otherwise the current one is used.
    """
    script = assemble_script()
    return subprocess.run(
        [sys.executable, str(script), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        env=env,
    )


@pytest.fixture(scope="session")
def toy_bin():
    """Path of the compiled toy-engine binary (a runtime fixture, not a reference engine).

    Built once per session through scripts/build_solution.sh, whose last stdout line is the
    binary path. AEGIS_BUILD_NAME keeps the output apart from a solution with the same name.
    """
    aegis_build()  # fail early with a clear message when AEGIS_BUILD is not set
    env = dict(os.environ, AEGIS_BUILD_NAME="toy_engine_cli")
    result = subprocess.run(
        ["sh", str(repo_root() / "scripts" / "build_solution.sh"),
         str(repo_root() / "authoring" / "fixtures" / "toy_engine")],
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(f"toy engine build failed:\n{result.stdout}\n{result.stderr}")
    binary = Path(result.stdout.strip().splitlines()[-1])
    if not binary.is_file():
        raise RuntimeError(f"toy engine binary not found: {binary}")
    return binary


def build_fixture(fixture: str, build_name: str, extra_env=None) -> Path:
    """Build `authoring/fixtures/<fixture>` through scripts/build_solution.sh and return the binary."""
    aegis_build()
    env = dict(os.environ, AEGIS_BUILD_NAME=build_name, **(extra_env or {}))
    result = subprocess.run(
        ["sh", str(repo_root() / "scripts" / "build_solution.sh"),
         str(repo_root() / "authoring" / "fixtures" / fixture)],
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{fixture} build failed:\n{result.stdout}\n{result.stderr}")
    binary = Path(result.stdout.strip().splitlines()[-1])
    if not binary.is_file():
        raise RuntimeError(f"{fixture} binary not found: {binary}")
    return binary


@pytest.fixture(scope="session")
def down_bin():
    """Compiled down-engine binary: boot fails whenever file 3 is non-empty. Built once per session."""
    return build_fixture("down_engine", "down_engine_cli")
