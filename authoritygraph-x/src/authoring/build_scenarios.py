"""Build every scenario directory: `scenario.json`, `initial/state.sqlite`, and for the public ones the
recorded expectations.

    PYTHONPATH=src uv run python -m authoring.build_scenarios build/scenarios

Only `P1` and `P2` are public (`PUBLIC`). Everything else is hidden verifier content and must never be copied
into anything shipped to the solver.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from authoring.generator import initial_rows, initial_state, initial_world, make_scenario, stored_versions
from authoring.presets import PRESETS, drift, foreign_checkpoint
from independent_oracle.history_checker import record_expectations
from independent_oracle.policy_model import PolicyOracle
from meridian import scenario as scenario_io
from meridian import snapshot

__all__ = ["PUBLIC", "SCENARIOS", "Spec", "main"]

PUBLIC: tuple[str, ...] = ("P1", "P2")


@dataclass(frozen=True)
class Spec:
    preset: str
    seed: str
    start: int
    variant: int = 0
    crash_k: int = 1


def _specs() -> dict[str, Spec]:
    specs = {
        "G1": Spec("G1", "G1-7", 10),
        "G2": Spec("G2", "G2-11", 10),
        "B01": Spec("B", "B01-3", 10, variant=0),
        "B02": Spec("B", "B02-5", 10, variant=1),
    }
    for k in range(1, 7):  # one 60-tick world, a crash after the k-th command of the invocation that applies the change
        specs[f"K{k:02d}"] = Spec("K", "K-1", 5, crash_k=k)
    specs["P1"] = Spec("P1", "P1-10", 10)
    specs["P2"] = Spec("P2", "P2-10", 10)
    return specs


SCENARIOS: dict[str, Spec] = _specs()


def build_one(scenario_id: str, out_dir: Path) -> Path:
    """Write one scenario under `out_dir/<id>/` and return that directory."""
    spec = SCENARIOS[scenario_id]
    preset = PRESETS[spec.preset]
    start, end = spec.start, spec.start + preset.horizon
    world = initial_world(spec.preset, spec.seed, start)
    rows = initial_rows(world, start)
    checkpoint = None
    if preset.drifted:
        rows = drift(rows, spec.seed)
        checkpoint = foreign_checkpoint(spec.seed)
    data = make_scenario(
        scenario_id, spec.seed, spec.preset, start, end, world, rows, variant=spec.variant, crash_k=spec.crash_k
    )
    target = Path(out_dir) / scenario_id
    snapshot.save(initial_state(world, rows, checkpoint, spec.seed, start), target / "initial")
    scenario_io.save(scenario_io.from_json(data), target)
    if scenario_id in PUBLIC:
        versions = stored_versions(world, data["commits"])
        record_expectations(
            PolicyOracle(versions), versions, start, end, target / "expectations.json", scenario_id=scenario_id
        )
    return target


def main(out_dir: Path) -> None:
    """Write every scenario directory under `out_dir`."""
    for scenario_id in SCENARIOS:
        build_one(scenario_id, Path(out_dir))


if __name__ == "__main__":  # pragma: no cover
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "build/scenarios"))
