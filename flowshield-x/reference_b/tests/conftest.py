"""Shared fixtures for the reference B tests.

The shipped ``northstar_b`` package never imports ``northstar`` (reference A), ``independent_oracle`` or
``verifier``. These tests may import ``independent_oracle`` and ``authoring`` for differential checks, so
the repository root and the reference_b directory are put on ``sys.path`` here.
"""

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE_B = ROOT / "reference_b"
for entry in (ROOT, REFERENCE_B, Path(__file__).resolve().parent):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

SEED = 20240601
L6_DAYS = tuple(range(70))


@pytest.fixture(scope="session")
def base_fixture_dir(tmp_path_factory):
    """A generated base fixture written once as ``sources/*.csv`` + ``events.jsonl``."""
    from authoring.synthetic_data.generate import generate_base

    directory = tmp_path_factory.mktemp("base_fixture")
    generate_base(SEED).write(directory)
    return directory


@pytest.fixture(scope="session")
def l6_source(tmp_path_factory):
    """The L6 flagship fixture (sources, events, schedule) written once."""
    from authoring.scenario_builder.l6 import build_l6

    directory = tmp_path_factory.mktemp("l6_source")
    build_l6().write(directory)
    return directory


@pytest.fixture(scope="session")
def l6_oracle_fixture(l6_source):
    from independent_oracle.loader import load_fixture

    return load_fixture(l6_source)


@pytest.fixture(scope="session")
def l6_expected(l6_oracle_fixture):
    """What the independent oracle says every surface must show after the 70 L6 days."""
    from independent_oracle.publication_oracle import expected_surfaces

    return expected_surfaces(l6_oracle_fixture, list(L6_DAYS))


def make_home(root: Path, source: Path):
    """A fresh ``$NORTHSTAR_HOME`` at ``root`` holding a copy of the fixture, reset and ready."""
    from northstar_b import engine
    from northstar_b.layout import Home

    shutil.copytree(source, root / "fixture")
    home = Home(root)
    engine.reset(home)
    return home


def run_days(home, days, fault_spec=None) -> None:
    """Run each day the way the command line does: one platform (one process) per day."""
    from northstar_b import engine

    for day in days:
        platform = engine.Platform(home, fault_spec=fault_spec)
        try:
            platform.run_day(day)
        finally:
            platform.close()


@pytest.fixture(scope="session")
def l6_home(tmp_path_factory, l6_source):
    """One uninterrupted run of the whole L6 schedule."""
    base = tmp_path_factory.mktemp("l6_run")
    home = make_home(base / "state", l6_source)
    run_days(home, L6_DAYS)
    return home
