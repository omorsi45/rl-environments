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
