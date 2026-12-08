"""Shared fixtures of the formal verifier tests.

Run the tests through `make test-formal` so that `scripts/env.sh` has exported AEGIS_BUILD and put
`lake` on PATH.
"""

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from authoring.testsupport import builds
from authoring.testsupport.submissions import merged

REPO = Path(__file__).resolve().parents[3]
TRUSTED_BUILD = ["lake", "build", "--wfail", "Aegis.Spec", "Aegis.Runtime"]


def aegis_build() -> Path:
    value = os.environ.get("AEGIS_BUILD")
    if not value:
        raise RuntimeError("AEGIS_BUILD is not set; run the tests through `make test-formal`")
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path


def clean_env() -> dict:
    """The caller's environment without the keep-lake switch (audit and grading builds are clean
    unless a test says otherwise)."""
    return {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}


def build_submission(submission: Path, name: str) -> Path:
    """Build `submission` through `scripts/build_solution.sh` as `$AEGIS_BUILD/<name>-<uuid>` (the
    name is made unique) and return that project directory. Raises RuntimeError on a failed build."""
    unique = f"{name}-{uuid.uuid4().hex[:8]}"
    binary = builds.build(submission, name=unique)
    project = aegis_build() / unique
    assert Path(binary) == project / ".lake" / "build" / "bin" / "aegis", binary
    assert (project / ".lake" / "build" / "lib" / "lean" / "Main.olean").is_file()
    return project


def derived_build(base_build: Path, name: str, edit) -> Path:
    """Copy the finished build `base_build` to `$AEGIS_BUILD/fixtures/<name>-<uuid>`, call
    `edit(copy)` (which changes source files in the copy and raises on a missing anchor), and run
    an incremental `lake build` there (the copy keeps the `.lake` of the base, so only the edited
    modules and their importers rebuild; this is what `AEGIS_KEEP_LAKE=1` does for the script).
    Asserts the build exited 0; returns the copy."""
    dest = aegis_build() / "fixtures" / f"{name}-{uuid.uuid4().hex[:8]}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(base_build, dest, symlinks=True)
    edit(dest)
    built = subprocess.run(["lake", "build"], cwd=dest, capture_output=True, text=True,
                           env=clean_env(), timeout=3000)
    assert built.returncode == 0, built.stdout + built.stderr
    return dest


@pytest.fixture(scope="session")
def audit_bin():
    """The built `aegis-audit` executable (built once per session)."""
    from verifier.formal import audit_tool
    return audit_tool.build_audit()


@pytest.fixture(scope="session")
def trusted_build():
    """A trusted-only build of `specification/` (no `Aegis.Impl*`, no `Aegis.Proofs*`), built once
    per session under a unique directory of `$AEGIS_BUILD`."""
    assert shutil.which("lake"), "lake not on PATH: load scripts/env.sh (make test does)"
    dest = aegis_build() / f"trusted-ref-{uuid.uuid4().hex[:8]}"
    shutil.copytree(REPO / "specification", dest, ignore=shutil.ignore_patterns(".lake"))
    env = {k: v for k, v in os.environ.items() if k != "AEGIS_KEEP_LAKE"}
    result = subprocess.run(TRUSTED_BUILD, cwd=dest, capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    return dest


@pytest.fixture(scope="session")
def engine_a_build():
    """Engine A (`journal_oriented` plus `common`) built once per session: the project directory
    of a full build with the 17 proofs."""
    root = aegis_build() / "fixtures"
    root.mkdir(parents=True, exist_ok=True)
    submission = merged(REPO / "reference_solutions" / "journal_oriented",
                        REPO / "reference_solutions" / "common",
                        dest=root / f"engine-a-submission-{uuid.uuid4().hex[:8]}")
    return build_submission(submission, "p4-engine-a")


@pytest.fixture(scope="session")
def toy_build():
    """The toy engine (`authoring/fixtures/toy_engine`) built once per session. It has no proofs,
    so fixtures that edit the trusted modules or the module graph start from it and rebuild fast."""
    return build_submission(REPO / "authoring" / "fixtures" / "toy_engine", "p4-toy")


@pytest.fixture(scope="session")
def wf_deriving_build():
    """The fixture engine with a recursive `deriving Repr, BEq` memory type and a well-founded
    helper (`authoring/fixtures/wf_deriving_engine`), built once per session."""
    return build_submission(REPO / "authoring" / "fixtures" / "wf_deriving_engine", "p4-wf")


@pytest.fixture(scope="session")
def trusted_fingerprint(audit_bin, trusted_build, tmp_path_factory):
    """The trusted fingerprint of the pristine `specification/` build, with the real spec hash and
    toolchain."""
    from verifier.formal import audit_tool
    out = tmp_path_factory.mktemp("trusted-fingerprint") / "trusted-fingerprint.json"
    toolchain = (REPO / "specification" / "lean-toolchain").read_text().strip()
    return audit_tool.fingerprint(trusted_build, out, audit_tool.spec_hash(REPO / "specification"),
                                  toolchain, binary=audit_bin)
