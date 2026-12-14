"""Fixtures of the public tests: the `aegis` binary under test.

`AEGIS_BIN=<path>` tests that binary as it is. Otherwise the tests run `lake build` in the
repository first (so they always test the current sources) and use `.lake/build/bin/aegis`.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


@pytest.fixture(scope="session")
def aegis_bin() -> Path:
    if os.environ.get("AEGIS_BIN"):
        binary = Path(os.environ["AEGIS_BIN"])
        if not binary.is_file():
            pytest.fail(f"AEGIS_BIN={binary} is not a file")
        return binary
    build = subprocess.run(["lake", "build"], cwd=REPO, capture_output=True, text=True)
    if build.returncode != 0:
        pytest.fail(f"lake build failed (exit {build.returncode}):\n{build.stdout[-4000:]}\n{build.stderr[-2000:]}")
    import aegis_cli
    return aegis_cli.default_binary()
