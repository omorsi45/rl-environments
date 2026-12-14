"""The oracle's single ``d_logs_expected`` definition and its observed counterpart (R-A2)."""

from pathlib import Path

import pytest

from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import d_logs_expected, d_logs_observed, expected_surfaces
from independent_oracle.tests.test_oracle_api import faithful_log

MINI = Path(__file__).resolve().parent / "fixtures" / "mini"
SCHEDULE = list(range(60))


@pytest.fixture(scope="module")
def fixture():
    return load_fixture(MINI)


@pytest.fixture(scope="module")
def surfaces(fixture):
    return expected_surfaces(fixture, SCHEDULE)




def test_d_logs_expected_is_stable(fixture):
    assert d_logs_expected(fixture, SCHEDULE) == d_logs_expected(fixture, SCHEDULE)
    assert hash(d_logs_expected(fixture, SCHEDULE)) == hash(d_logs_expected(fixture, SCHEDULE))


def test_d_logs_expected_equals_the_projection_of_a_hand_built_conforming_log(fixture, surfaces):
    lines = faithful_log(surfaces)
    assert d_logs_observed(lines) == d_logs_expected(fixture, SCHEDULE)


def test_the_projection_drops_recovery_noise_and_collapses_attempt_only_lines(fixture, surfaces):
    lines = faithful_log(surfaces)
    job = next(l for l in lines if l["event"] == "job.started")
    rerun = [dict(l, attempt=2) for l in lines
             if l["event"] in ("job.started", "report.generated") and l["job_id"] == job["job_id"]]
    noisy = lines + rerun + [
        {"ts_day": 14, "level": "warn", "event": "fault.injected", "message": "Fault injected"},
        {"ts_day": 14, "level": "info", "event": "recovery.reconciled", "message": "Recovered"}]
    noisy = [dict(l, wall_time="t", duration_ms=3) for l in noisy]
    assert d_logs_observed(noisy) == d_logs_expected(fixture, SCHEDULE)


def test_a_missing_or_extra_line_changes_the_projection(fixture, surfaces):
    lines = faithful_log(surfaces)
    expected = d_logs_expected(fixture, SCHEDULE)
    victim = next(i for i, l in enumerate(lines) if l["event"] == "delivery.emitted")
    assert d_logs_observed(lines[:victim] + lines[victim + 1:]) != expected
    assert d_logs_observed(lines + [dict(lines[victim])]) != expected
    wrong = dict(lines[victim], row_count=lines[victim]["row_count"] + 1)
    assert d_logs_observed(lines[:victim] + [wrong] + lines[victim + 1:]) != expected
