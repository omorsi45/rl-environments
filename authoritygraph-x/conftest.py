"""Fixtures shared by every test of the repository."""

from pathlib import Path

import pytest

from qa.tests.helpers import ensure_scenarios


@pytest.fixture(scope="session")
def scenarios() -> Path:
    """`build/scenarios`, built once per session when absent or built from other code."""
    return ensure_scenarios()
