from pathlib import Path

import pytest

from qa.tests.helpers import ensure_scenarios


@pytest.fixture(scope="session")
def scenarios() -> Path:
    """`build/scenarios`, built once per session when absent or stale (never needed by the unit tests)."""
    return ensure_scenarios()
