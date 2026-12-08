from pathlib import Path

import pytest

from qa.tests.helpers import ensure_scenarios


@pytest.fixture(scope="session")
def scenarios() -> Path:
    return ensure_scenarios()
