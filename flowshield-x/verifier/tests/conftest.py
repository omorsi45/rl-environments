"""Shared fixtures for the verifier tests.

The verifier itself is stdlib-only and never imports the candidate. These tests may import the oracle
and the authoring tools, and drive reference A (``pipeline/``) as a subprocess exactly as the grader
drives a candidate: ``PYTHONPATH=pipeline <abs .venv/bin/python> -m northstar``.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, Path(__file__).resolve().parent):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

SEED = 20240601
SHORT_DAYS = tuple(range(22))  # days 0..21: weekly series W00..W02 generated on days 7, 14, 21
FAULT = ("publication.delivered", 2, 14)  # checkpoint, n, run_day


def reference_command() -> str:
    python = ROOT / ".venv" / "bin" / "python"
    return f"PYTHONPATH=pipeline {shlex.quote(str(python))} -m northstar"


@pytest.fixture(scope="session")
def candidate():
    from verifier.driver import Candidate

    return Candidate.parse(reference_command(), cwd=ROOT)


@pytest.fixture(scope="session")
def short_fixture_dir(tmp_path_factory):
    """A generated 22-day base fixture (``sources/`` + ``events.jsonl``)."""
    from authoring.synthetic_data.generate import generate_base

    directory = tmp_path_factory.mktemp("short_fixture")
    generate_base(SEED, days=len(SHORT_DAYS)).write(directory)
    return directory


@pytest.fixture(scope="session")
def short_schedule():
    from verifier.driver import Schedule

    return Schedule(days=SHORT_DAYS, faults={FAULT[2]: (FAULT[0], FAULT[1])},
                    rerun_days=frozenset({SHORT_DAYS[-1]}))


@pytest.fixture(scope="session")
def short_run(tmp_path_factory, candidate, short_fixture_dir, short_schedule):
    """Reference A over the short schedule, with one fault, driven once for the whole session."""
    from verifier.driver import run_schedule

    home = tmp_path_factory.mktemp("short_run") / "home"
    return run_schedule(candidate, home, short_fixture_dir, short_schedule)


# ------------------------------------------------------------------ the L6 flagship world

L6_DAYS = tuple(range(70))


def _cached_run(key: str, build):
    """Build a ``RunRecord``, or reuse a pickled one when ``VERIFIER_RUN_CACHE`` names a directory
    (development convenience only: a candidate run is about 35 s)."""
    import os
    import pickle

    cache_dir = os.environ.get("VERIFIER_RUN_CACHE")
    if cache_dir:
        path = Path(cache_dir) / f"{key}.pickle"
        if path.is_file():
            return pickle.loads(path.read_bytes())
    record = build()
    if cache_dir:
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
        record.blobs.memo.clear()
        record.__dict__.pop("_timeline", None)
        Path(cache_dir, f"{key}.pickle").write_bytes(pickle.dumps(record))
    return record


@pytest.fixture(scope="session")
def l6_fixture_dir(tmp_path_factory):
    from authoring.scenario_builder.l6 import build_l6

    directory = tmp_path_factory.mktemp("l6_fixture")
    build_l6().write(directory)
    return directory


@pytest.fixture(scope="session")
def l6_schedule_json(l6_fixture_dir):
    import json

    return json.loads((l6_fixture_dir / "schedule.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def l6_fixture(l6_fixture_dir):
    from independent_oracle.loader import load_fixture

    return load_fixture(l6_fixture_dir)


@pytest.fixture(scope="session")
def l6_expected(l6_fixture):
    from independent_oracle.publication_oracle import expected_surfaces

    return expected_surfaces(l6_fixture, list(L6_DAYS))


@pytest.fixture(scope="session")
def l6_clean(tmp_path_factory, candidate, l6_fixture_dir, l6_schedule_json):
    """The uninterrupted L6 run on reference A (every day, nothing injected)."""
    from verifier.driver import Schedule, run_schedule

    def build():
        schedule = Schedule.from_json(l6_schedule_json, with_faults=False, rerun_days=(L6_DAYS[-1],),
                                      observe_days=(35, 56))
        return run_schedule(candidate, tmp_path_factory.mktemp("l6_clean") / "home", l6_fixture_dir, schedule)

    return _cached_run("l6_clean", build)


@pytest.fixture(scope="session")
def l6_faulted(tmp_path_factory, candidate, l6_fixture_dir, l6_schedule_json, l6_clean):
    """The same schedule with the whole fault matrix injected (one fault per run day, then recovery)."""
    from verifier.driver import Schedule, run_schedule

    def build():
        schedule = Schedule.from_json(l6_schedule_json, with_faults=True, observe_days=(35, 56))
        record = run_schedule(candidate, tmp_path_factory.mktemp("l6_faulted") / "home", l6_fixture_dir,
                              schedule)
        return record

    record = _cached_run("l6_faulted", build)
    record.baseline = l6_clean
    return record


# ------------------------------------------------------------------ the paired worlds


def _run_pairs(candidate, pairs_dir, workdir):
    from verifier.relational import run_pairs

    return run_pairs(candidate, pairs_dir, workdir, jobs=4)


@pytest.fixture(scope="session")
def pairs_dir(tmp_path_factory):
    from authoring.scenario_builder.pairs import write_pairs

    directory = tmp_path_factory.mktemp("pairs")
    write_pairs(directory)
    return directory


@pytest.fixture(scope="session")
def pair_evidence(tmp_path_factory, candidate, pairs_dir):
    """Reference A driven on both worlds of every pair: ``{pair id: PairEvidence}``."""
    evidence = _run_pairs(candidate, pairs_dir, tmp_path_factory.mktemp("pair_runs"))
    return {e.spec.pair_id: e for e in evidence}


@pytest.fixture(scope="session")
def noop_candidate():
    from verifier.driver import Candidate

    return Candidate.parse(f"{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'verifier' / 'trusted' / 'noop_candidate.py'))}",
                           cwd=ROOT)


@pytest.fixture(scope="session")
def noop_pair_evidence(tmp_path_factory, noop_candidate, pairs_dir):
    """The no-op stub candidate on the P6 and P7 pairs (enough to prove a constant answer fails)."""
    from verifier.relational import run_pairs

    return run_pairs(noop_candidate, pairs_dir, tmp_path_factory.mktemp("noop_pair_runs"), jobs=4,
                     only=("P6", "P7"))
