"""Shared setup for the calibration runner tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: scores a real candidate with the hidden verifier (about a minute)")


@pytest.fixture(scope="module")
def workspace(tmp_path_factory):
    from calibration import run_calibration as rc

    return rc.build_workspace(tmp_path_factory.mktemp("solver") / "ws")
