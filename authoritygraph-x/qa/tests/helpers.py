"""Helpers the QA tests share: run a controller on a scenario and judge the observation log."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from independent_oracle.business_model import BusinessModel
from independent_oracle.history_checker import CheckResult, check_log
from independent_oracle.policy_model import PolicyOracle
from meridian.constants import INVOCATION_CPU_S, MSG_LIMIT, SCENARIO_CPU_S
from meridian.runtime import RunResult, run_scenario

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_DIR = REPO_ROOT / "build" / "scenarios"
_STAMP_FILE = ".stamp"
# Everything a built scenario depends on: the authoring package, the platform it is built on (sources, snapshot,
# workload, runtime), the oracle that records its expectations, and the regression specs. Any change there rebuilds
# the scenarios.
_STAMPED = (("src", "authoring"), ("src", "independent_oracle"), ("src", "meridian"), ("qa", "regressions"))
_STAMPED_SUFFIXES = (".py", ".json")
# The solver's tools inside `src/meridian` (as `authoring.ground_truth.SOLVER_TOOL_PATHS`): no build uses them.
_SOLVER_TOOL_PATHS = ("mctl", "report_schema.py", "evidence_refs.py")


def run(scenario_dir: Path, controller_dir: Path, tmp_path: Path) -> RunResult:
    """Run `controller_dir` on the scenario; each call writes its own `run-<n>` directory under `tmp_path`."""
    out = Path(tmp_path) / f"run-{len(list(Path(tmp_path).glob('run-*')))}"
    return run_scenario(Path(scenario_dir), Path(controller_dir), out)


def check(obs_path: Path) -> CheckResult:
    """Judge an observation log with the independent policy oracle and business model."""
    return check_log(obs_path, PolicyOracle, BusinessModel)


def run_and_check(scenario_dir: Path, controller_dir: Path, tmp_path: Path) -> CheckResult:
    """Run `controller_dir` on `scenario_dir`, then check the log: [TEMP-4] to [TEMP-6] and the business outcomes."""
    return check(run(scenario_dir, controller_dir, tmp_path).obs_path)


def judged_runner(controller_dir: Path, scenarios: Path, tmp_path_factory):
    """`judged(sid) -> (RunResult, CheckResult)`: one run and one judgement per scenario, cached by the caller's
    module-scoped fixture."""
    cache: dict = {}

    def get(sid: str):
        if sid not in cache:
            result = run(scenarios / sid, controller_dir, tmp_path_factory.mktemp(sid))
            cache[sid] = (result, check(result.obs_path))
        return cache[sid]

    return get


def read_log(result: RunResult) -> list[dict]:
    """The observation log of a run, one record per line."""
    return [json.loads(line) for line in Path(result.obs_path).read_text().splitlines()]


def assert_passes_within_budget(result: RunResult, outcome: CheckResult) -> None:
    """The scenario is judged ok, the run completed, and the design budgets hold: under 10% of the scenario CPU,
    under 10% of the invocation CPU, under 25% of the message limit."""
    stats = json.loads((Path(result.obs_path).parent / "stats.json").read_text())
    assert outcome.ok, [(v.kind, v.replica, v.tuple, v.tick, v.expected, v.observed) for v in outcome.violations[:5]]
    assert stats["status"] == "completed"
    assert stats["crashes"].get("budget_cpu", 0) == 0
    assert stats["cpu_seconds"] < 0.10 * SCENARIO_CPU_S, stats["cpu_seconds"]
    assert stats["max_invocation_cpu_seconds"] < 0.10 * INVOCATION_CPU_S, stats["max_invocation_cpu_seconds"]
    assert stats["max_invocation_messages"] < 0.25 * MSG_LIMIT, stats["max_invocation_messages"]


def checkpoint_commands_of(result: RunResult, prefix: str) -> list[dict]:
    """The checkpoint commands of a run; every one is a `checkpoint.put` of a key under `prefix`, and there is at
    least one."""
    commands = [r for r in read_log(result) if r["k"] == "cmd" and r["op"].startswith("checkpoint.")]
    assert commands, "the controller records its progress"
    assert all(r["op"] == "checkpoint.put" and r["args"]["key"].startswith(prefix) for r in commands)
    return commands


def scenario_versions(scenario_dir: Path) -> tuple[dict, list[dict]]:
    """The scenario and every version of every source record: the initial ones and the scenario's commits."""
    scenario = json.loads((scenario_dir / "scenario.json").read_text())
    versions: list[dict] = []
    con = sqlite3.connect(scenario_dir / "initial" / "state.sqlite")
    for row in con.execute(
        "select source, record_id, record_version, committed_at, effective_at, deleted, body from versions"
    ):
        versions.append(
            {
                "source": row[0],
                "record_id": row[1],
                "record_version": row[2],
                "committed_at": row[3],
                "effective_at": row[4],
                "deleted": bool(row[5]),
                "body": json.loads(row[6]),
            }
        )
    con.close()
    latest = {}
    for v in versions:
        key = (v["source"], v["record_id"])
        latest[key] = max(latest.get(key, 0), v["record_version"])
    for commit in sorted(scenario["commits"], key=lambda c: c["tick"]):
        key = (commit["source"], commit["record_id"])
        latest[key] = latest.get(key, 0) + 1
        versions.append(
            {
                "source": commit["source"],
                "record_id": commit["record_id"],
                "record_version": latest[key],
                "committed_at": commit["tick"],
                "effective_at": commit["tick"] if commit["effective_at"] is None else commit["effective_at"],
                "deleted": commit["deleted"],
                "body": commit["body"],
            }
        )
    return scenario, versions


def sources_stamp() -> str:
    """A digest of the code a built scenario depends on, so a stale `build/scenarios` is rebuilt."""
    digest = hashlib.sha256()
    for parts in _STAMPED:
        root = REPO_ROOT.joinpath(*parts)
        for path in sorted(p for p in root.rglob("*") if p.suffix in _STAMPED_SUFFIXES and p.is_file()):
            if parts == ("src", "meridian") and path.relative_to(root).parts[0] in _SOLVER_TOOL_PATHS:
                continue  # the solver tools: no scenario build uses them
            digest.update(str(path.relative_to(REPO_ROOT)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def ensure_scenarios(root: Path = SCENARIOS_DIR) -> Path:
    """Build `root` with `authoring.build_scenarios` when it is absent or was built from other code."""
    from authoring import build_scenarios

    stamp = sources_stamp()
    marker = root / _STAMP_FILE
    if not (marker.is_file() and marker.read_text() == stamp and (root / "P2" / "expectations.json").is_file()):
        build_scenarios.main(root)
        marker.write_text(stamp)
    return root
