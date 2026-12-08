"""Session fixtures for the behavioral suite tests: compiled engine binaries.

Run the suite through `make test-behavioral` so that scripts/env.sh has exported AEGIS_BUILD.
The build names are shared with independent_oracle/tests, so the engines are built once.
"""

import os
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO_ROOT))
from authoring.testsupport import builds, scratch  # noqa: E402


def _require_build_dir():
    if not os.environ.get("AEGIS_BUILD"):
        raise RuntimeError("AEGIS_BUILD is not set; run the tests through `make test-behavioral`")


@pytest.fixture(scope="session")
def engine_a_bin() -> Path:
    """Compiled engine A (journal_oriented plus the `common` proof overlay), built once per session."""
    _require_build_dir()
    with scratch.Scope("engine_a_bin") as owner:  # removed at the end of the session
        owner.add(Path(os.environ["AEGIS_BUILD"]) / "oracle_engine_a")
        yield builds.build(
            _REPO_ROOT / "reference_solutions" / "journal_oriented",
            _REPO_ROOT / "reference_solutions" / "common",
            name="oracle_engine_a",
        )


@pytest.fixture(scope="session")
def engine_b_bin() -> Path:
    """Compiled engine B (snapshot_oriented plus the `common` proof overlay), built once per session."""
    _require_build_dir()
    with scratch.Scope("engine_b_bin") as owner:  # removed at the end of the session
        owner.add(Path(os.environ["AEGIS_BUILD"]) / "oracle_engine_b")
        yield builds.build(
            _REPO_ROOT / "reference_solutions" / "snapshot_oriented",
            _REPO_ROOT / "reference_solutions" / "common",
            name="oracle_engine_b",
        )


@pytest.fixture(scope="session")
def toy_bin() -> Path:
    """Compiled toy engine (authoring/fixtures/toy_engine), built once per session."""
    _require_build_dir()
    with scratch.Scope("toy_bin") as owner:  # removed at the end of the session
        owner.add(Path(os.environ["AEGIS_BUILD"]) / "oracle_toy")
        yield builds.build(_REPO_ROOT / "authoring" / "fixtures" / "toy_engine", name="oracle_toy")


def pytest_sessionfinish(session, exitstatus):
    """The shared `mutants/` overlay directory goes too once the scopes emptied it (`rmdir` only
    removes an empty directory)."""
    value = os.environ.get("AEGIS_BUILD")
    if value and not scratch.keep():
        try:
            (Path(value) / "mutants").rmdir()
        except OSError:
            pass
