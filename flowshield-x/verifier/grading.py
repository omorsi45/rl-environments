"""M2.5: grade one candidate end to end. Builds the scenario and the paired worlds, drives the candidate
over them (in parallel; the candidate is only ever a subprocess), computes the oracle's expectation and
runs all nine groups.

Scenarios: ``l6`` is the flagship 70-day world with the whole fault matrix (the real grade); ``short``
is a 22-day world with one fault, a documented fast path for smoke tests of the harness itself.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from authoring.scenario_builder.l6 import build_l6
from authoring.scenario_builder.pairs import write_pairs
from authoring.synthetic_data.generate import generate_base
from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import expected_surfaces

from verifier.driver import Candidate, Schedule, run_schedule
from verifier.groups import run_groups
from verifier.groups import relational
from verifier.relational import PairEvidence, PairSpec, pair_dirs

SCENARIOS = ("l6", "short")
SHORT_SEED = 20240601
SHORT_DAYS = 22
SHORT_FAULT = {"run_day": 14, "checkpoint": "publication.delivered", "n": 2}
OBSERVE_DAYS = {"l6": (35, 56), "short": ()}


@dataclass
class GradeConfig:
    home: Path
    candidate: Candidate
    scenario: str = "l6"
    pairs: Optional[tuple] = None  # None: every pair; (): none; ("P6", "P7"): just those
    jobs: int = 4
    pairs_dir: Optional[Path] = None  # prebuilt pairs; built from the authoring code when None


@dataclass
class GradeOutcome:
    results: list
    run: dict = field(default_factory=dict)
    timing: dict = field(default_factory=dict)  # wall-clock only: never part of a determinism comparison


def prepare_scenario(name: str, directory: Path) -> dict:
    """Write the scenario fixture into ``directory``; returns its schedule JSON."""
    directory.mkdir(parents=True, exist_ok=True)
    if name == "l6":
        build_l6().write(directory)
        return json.loads((directory / "schedule.json").read_text(encoding="utf-8"))
    if name == "short":
        generate_base(SHORT_SEED, days=SHORT_DAYS).write(directory)
        return {"days": list(range(SHORT_DAYS)), "faults": [dict(SHORT_FAULT)]}
    raise ValueError(f"unknown scenario {name!r} (expected one of {SCENARIOS})")


def _failures_of(records) -> list:
    return [{"kind": f.kind, "day": f.day, "message": f.message} for r in records for f in r.failures]


def grade(config: GradeConfig) -> GradeOutcome:
    started = time.monotonic()
    work = Path(config.home)
    work.mkdir(parents=True, exist_ok=True)
    scenario_dir = work / "scenario"
    schedule_json = prepare_scenario(config.scenario, scenario_dir)
    days = list(schedule_json["days"])
    last = days[-1]
    observe_days = OBSERVE_DAYS[config.scenario]
    faulted = Schedule.from_json(schedule_json, with_faults=True, rerun_days=(last,), observe_days=observe_days)
    clean = Schedule.from_json(schedule_json, with_faults=False, rerun_days=(last,), observe_days=observe_days)
    has_faults = bool(faulted.faults)

    specs: list = []
    all_pair_ids: list = []
    if config.pairs != ():
        pairs_dir = config.pairs_dir
        if pairs_dir is None:
            pairs_dir = work / "pairs"
            write_pairs(pairs_dir)
        all_specs = [PairSpec.load(p) for p in pair_dirs(pairs_dir)]
        all_pair_ids = [s.pair_id for s in all_specs]
        specs = all_specs if config.pairs is None else [s for s in all_specs if s.pair_id in config.pairs]

    candidate = config.candidate
    with ThreadPoolExecutor(max_workers=max(1, config.jobs)) as pool:
        main_future = pool.submit(run_schedule, candidate, work / "run_main" / "home", scenario_dir, faulted)
        base_future = (pool.submit(run_schedule, candidate, work / "run_clean" / "home", scenario_dir, clean)
                       if has_faults else None)
        world_futures = [(spec, world, pool.submit(run_schedule, candidate,
                                                   work / "pairs_runs" / spec.pair_id / world / "home",
                                                   spec.world_dir(world), spec.schedule()))
                         for spec in specs for world in ("A", "B")]
        oracle_future = pool.submit(lambda: expected_surfaces(load_fixture(scenario_dir), days))
        record = main_future.result()
        baseline = base_future.result() if base_future else None
        expected = oracle_future.result()
        records = {(spec.pair_id, world): future.result() for spec, world, future in world_futures}

    record.baseline = baseline
    results = run_groups(expected, record)
    evidence = [PairEvidence(spec, records[(spec.pair_id, "A")], records[(spec.pair_id, "B")]) for spec in specs]
    results.append(relational.check(evidence))
    every_record = [record] + ([baseline] if baseline else []) + list(records.values())
    failures = _failures_of(every_record)
    return GradeOutcome(results, {
        "scenario": config.scenario, "days": len(days), "faults": len(faulted.faults),
        "pairs": [s.pair_id for s in specs], "expected_pairs": all_pair_ids,
        "full_pairs": config.pairs is None, "candidate_failures": failures[:20],
        "candidate_failure_count": len(failures),
    }, {"wall_seconds": round(time.monotonic() - started, 1)})
