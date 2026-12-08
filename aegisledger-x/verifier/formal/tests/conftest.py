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

REPO = Path(__file__).resolve().parents[3]
TRUSTED_BUILD = ["lake", "build", "--wfail", "Aegis.Spec", "Aegis.Runtime"]


def aegis_build() -> Path:
    value = os.environ.get("AEGIS_BUILD")
    if not value:
        raise RuntimeError("AEGIS_BUILD is not set; run the tests through `make test-formal`")
    path = Path(value)
    path.mkdir(parents=True, exist_ok=True)
    return path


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
