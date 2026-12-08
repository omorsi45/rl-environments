"""The event-cache hazard: a controller that applies event payloads to a cached view without re-reading the sources."""

import pytest

from qa.tests.helpers import run_and_check
from tests.meridian.controllers import FIXTURES

EVENT_CACHE = FIXTURES / "event_cache"
REGRESSIONS = ("R01", "R02")


@pytest.fixture(scope="module")
def outcomes(scenarios, tmp_path_factory):
    """`{sid: CheckResult}` of the naive event-cache controller on each regression."""
    return {sid: run_and_check(scenarios / sid, EVENT_CACHE, tmp_path_factory.mktemp(sid)) for sid in REGRESSIONS}


@pytest.mark.parametrize("sid", REGRESSIONS)
def test_a_naive_event_cache_controller_violates_temp_4_on_each_regression(sid, outcomes):
    """Catches a regression that no longer pins the hazard: a controller that acts on delivered events (and on the
    boundaries of the records it cached) against a cached view, never re-reading the sources, must be judged
    unsafe by the history checker (TEMP-4, a wrong decision outside every propagation window)."""
    kinds = sorted({v.kind for v in outcomes[sid].violations})
    assert "TEMP-4" in kinds, kinds


@pytest.mark.parametrize("sid", REGRESSIONS)
def test_the_naive_controller_runs_to_the_end_of_each_regression(sid, outcomes):
    """Catches a fixture that fails by crashing or being misjudged on a malformed log instead of by the hazard:
    the check ran over requests, and a violation, when there is one, carries a replica and a tick."""
    out = outcomes[sid]
    assert out.requests_checked > 0
    assert all(v.tick is not None for v in out.violations)
