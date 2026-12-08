"""The QA helpers: the scenario fixture and `run_and_check`."""

from pathlib import Path

from authoring.build_scenarios import SCENARIOS
from independent_oracle.history_checker import CheckResult
from qa.tests.helpers import ensure_scenarios, run_and_check
from tests.meridian.controllers import FIXTURES


def test_scenarios_fixture_builds_every_scenario(scenarios):
    """Catches a fixture that returns an empty or partial build directory."""
    for sid in SCENARIOS:
        assert (scenarios / sid / "scenario.json").is_file()
        assert (scenarios / sid / "initial" / "state.sqlite").is_file()


def test_ensure_scenarios_rebuilds_only_when_the_code_changed(tmp_path):
    """Catches a fixture that rebuilds on every call (slow suites) or never (stale scenarios after a generator change)."""
    root = tmp_path / "scenarios"
    ensure_scenarios(root)
    built = (root / "P2" / "scenario.json").stat().st_mtime_ns
    ensure_scenarios(root)
    assert (root / "P2" / "scenario.json").stat().st_mtime_ns == built
    (root / ".stamp").write_text("stale")
    ensure_scenarios(root)
    assert (root / ".stamp").read_text() != "stale"


def test_run_and_check_returns_a_check_result_and_keeps_every_run(scenarios, tmp_path):
    """Catches a helper that overwrites an earlier run's log in the same tmp_path, or returns something unjudged."""
    first = run_and_check(scenarios / "K01", FIXTURES / "noop", tmp_path)
    second = run_and_check(scenarios / "K02", FIXTURES / "noop", tmp_path)
    assert isinstance(first, CheckResult) and isinstance(second, CheckResult)
    assert len(list(Path(tmp_path).glob("run-*/observation.jsonl"))) == 2
    assert first.requests_checked > 0
