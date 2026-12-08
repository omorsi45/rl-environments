"""Shared fixtures for the reference B tests.

The shipped ``northstar_b`` package never imports ``northstar`` (reference A), ``independent_oracle`` or
``verifier``. These tests may import ``independent_oracle`` and ``authoring`` for differential checks, so
the repository root and the reference_b directory are put on ``sys.path`` here.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE_B = ROOT / "reference_b"
for entry in (ROOT, REFERENCE_B, Path(__file__).resolve().parent):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

SEED = 20240601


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
