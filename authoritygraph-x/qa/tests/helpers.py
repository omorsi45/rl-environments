"""Helpers the QA tests share: run a controller on a scenario and judge the observation log."""

from __future__ import annotations

import hashlib
from pathlib import Path

from independent_oracle.business_model import BusinessModel
from independent_oracle.history_checker import CheckResult, check_log
from independent_oracle.policy_model import PolicyOracle
from meridian.runtime import RunResult, run_scenario

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_DIR = REPO_ROOT / "build" / "scenarios"
_STAMP_FILE = ".stamp"
# Everything a built scenario depends on: the authoring package, the platform it is built on (sources, snapshot,
# workload, runtime), and the oracle that records its expectations. Any change there rebuilds the scenarios.
_STAMPED = (("src", "authoring"), ("src", "independent_oracle"), ("src", "meridian"))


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


def sources_stamp() -> str:
    """A digest of the code a built scenario depends on, so a stale `build/scenarios` is rebuilt."""
    digest = hashlib.sha256()
    for parts in _STAMPED:
        root = REPO_ROOT.joinpath(*parts)
        for path in sorted([root] if root.is_file() else root.rglob("*.py")):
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
