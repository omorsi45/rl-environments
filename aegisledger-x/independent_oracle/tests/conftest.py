"""Session fixtures for the oracle tests: compiled engine binaries.

Run the suite through `make test-oracle` so that scripts/env.sh has exported AEGIS_BUILD.
"""

import os
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))
from authoring.testsupport import builds, scratch  # noqa: E402


def _require_build_dir():
    if not os.environ.get("AEGIS_BUILD"):
        raise RuntimeError("AEGIS_BUILD is not set; run the tests through `make test-oracle`")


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


@pytest.fixture(params=["a", pytest.param("b", marks=pytest.mark.slow)])
def reference_bin(request) -> Path:
    """A reference engine as a positive control: engine A, and engine B (marked slow, so that
    `make test-fast` does not build it)."""
    return request.getfixturevalue(f"engine_{request.param}_bin")


@pytest.fixture(scope="session")
def toy_bin() -> Path:
    """Compiled toy engine (authoring/fixtures/toy_engine), built once per session."""
    _require_build_dir()
    with scratch.Scope("toy_bin") as owner:  # removed at the end of the session
        owner.add(Path(os.environ["AEGIS_BUILD"]) / "oracle_toy")
        yield builds.build(_REPO_ROOT / "authoring" / "fixtures" / "toy_engine", name="oracle_toy")
