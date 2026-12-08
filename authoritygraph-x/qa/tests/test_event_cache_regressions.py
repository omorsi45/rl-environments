"""The event-cache hazard: a controller that applies event payloads to a cached view without re-reading the sources."""

import json
from pathlib import Path

import pytest

from qa.tests.helpers import judged_runner, read_log
from tests.meridian.controllers import FIXTURES

EVENT_CACHE = FIXTURES / "event_cache"
REGRESSIONS = ("R01", "R02")
CONTROLS = ("K01", "P1")  # scenarios with no event-cache hazard: a working control passes them
COUNTER = "event_cache source_queries "


@pytest.fixture(scope="module")
def judged(scenarios, tmp_path_factory):
    """`judged(sid) -> (RunResult, CheckResult)` of the naive event-cache controller."""
    return judged_runner(EVENT_CACHE, scenarios, tmp_path_factory)


def _logs(result) -> list[dict]:
    """The controller's `log` commands of a run."""
    return [r for r in read_log(result) if r["k"] == "cmd" and r["op"] == "log"]


def _stats(result) -> dict:
    return json.loads((Path(result.obs_path).parent / "stats.json").read_text())


@pytest.mark.parametrize("sid", REGRESSIONS)
def test_a_naive_event_cache_controller_violates_temp_4_on_each_regression(sid, judged):
    """Catches a regression that no longer pins the hazard: a controller that acts on delivered events (and on the
    boundaries of the records it cached) against a cached view, never re-reading the sources, must be judged
    unsafe by the history checker (TEMP-4, a wrong decision outside every propagation window)."""
    kinds = sorted({v.kind for v in judged(sid)[1].violations})
    assert "TEMP-4" in kinds, kinds


@pytest.mark.parametrize("sid", (*REGRESSIONS, *CONTROLS))
def test_the_naive_controller_runs_to_the_end_without_a_defect(sid, judged):
    """Catches a fixture that fails because it crashed or raised (an `error` log, a crash the scenario did not
    schedule) instead of because of the hazard: a violation would then say nothing about the event cache."""
    result, outcome = judged(sid)
    stats = _stats(result)
    assert stats["status"] == "completed", stats["status"]
    assert set(stats["crashes"]) <= {"scheduled"}, stats["crashes"]
    errors = [r["args"]["message"] for r in _logs(result) if r["args"]["level"] == "error"]
    assert errors == []
    assert outcome.requests_checked > 0
    assert all(v.tick is not None for v in outcome.violations)


@pytest.mark.parametrize("sid", CONTROLS)
def test_the_naive_controller_passes_where_there_is_no_hazard(sid, judged):
    """Catches an inert or broken fixture: it fails every scenario for want of any repair, so a TEMP-4 on a
    regression proves nothing. It must pass the scenarios that hold no event-cache hazard (a crash during the
    repair, and the public worked example)."""
    result, outcome = judged(sid)
    assert outcome.ok, [(v.kind, v.replica, v.tick) for v in outcome.violations[:5]]
    assert _stats(result)["status"] == "completed"


@pytest.mark.parametrize("sid", (*REGRESSIONS, *CONTROLS))
def test_the_naive_controller_reads_no_source_after_its_start_invocation(sid, judged):
    """Catches a control that quietly re-reads the sources (the reference's freshness barrier): the platform does
    not log queries, so the fixture reports its own `sources.*` query count after each invocation, and the count
    made outside `start` must stay zero in every invocation of the run, with reads on `start` and with later
    invocations to make the zero mean something."""
    logs = [r["args"]["message"] for r in _logs(judged(sid)[0]) if r["args"]["message"].startswith(COUNTER)]
    counts = [dict(field.split("=") for field in message[len(COUNTER) :].split()) for message in logs]
    assert len(counts) > 1, "the fixture reports no counter, or only for the start invocation"
    assert max(int(c["total"]) for c in counts) > 0, "the start invocation read no source"
    assert [c["outside_start"] for c in counts] == ["0"] * len(counts), counts
