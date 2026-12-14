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


def test_scenarios_stamp_changes_with_any_meridian_or_authoring_source(tmp_path, monkeypatch):
    """Catches a stamp that watches one file (workload.py): a change in the runtime, snapshot, sources, the
    generator, or a regression spec changes what a built scenario looks like (or is judged against), so the
    scenarios must be rebuilt."""
    from qa.tests import helpers

    files = {
        "src/authoring/generator.py": "a = 1\n",
        "src/independent_oracle/policy_model/oracle.py": "o = 1\n",
        "src/meridian/runtime.py": "r = 1\n",
        "src/meridian/snapshot.py": "s = 1\n",
        "src/meridian/workload.py": "w = 1\n",
        "qa/regressions/R01/spec.json": "{}\n",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(helpers, "REPO_ROOT", tmp_path)
    base = helpers.sources_stamp()
    for name in files:
        path = tmp_path / name
        path.write_text(files[name] + "# edited\n")
        assert helpers.sources_stamp() != base, name
        path.write_text(files[name])
    assert helpers.sources_stamp() == base


def test_the_scenarios_fixture_is_defined_once_in_the_root_conftest():
    """Catches duplicated fixtures (two conftest files building the same directory with their own copy of the
    code that decides when to rebuild): one definition in the repository root, none below it."""
    root = Path(__file__).resolve().parents[2]
    definitions = [
        p.relative_to(root).as_posix()
        for p in [*root.glob("conftest.py"), *root.glob("tests/**/conftest.py"), *root.glob("qa/**/conftest.py")]
        if "def scenarios(" in p.read_text(encoding="utf-8")
    ]
    assert definitions == ["conftest.py"], definitions
