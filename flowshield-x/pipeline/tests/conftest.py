"""Shared fixtures for the pipeline tests.

The shipped ``northstar`` package never imports ``independent_oracle``, ``authoring`` or ``verifier``;
these tests may, for differential checks, so the repository root is put on ``sys.path`` here.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PIPELINE = ROOT / "pipeline"
# ``northstar`` is installed editable (``pip install -e pipeline``). On macOS hosts that flag every
# file under the venv ``hidden``, Python skips the editable ``.pth`` file, so put the source
# directory on the path explicitly as well: the tests then never depend on the ``.pth``.
for entry in (ROOT, PIPELINE):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

SEED = 20240601


@pytest.fixture(scope="session")
def base_fixture_dir(tmp_path_factory):
    """A generated 63-day base fixture written once as ``sources/*.csv`` + ``events.jsonl``."""
    from authoring.synthetic_data.generate import generate_base

    directory = tmp_path_factory.mktemp("base_fixture")
    generate_base(SEED).write(directory)
    return directory


@pytest.fixture(scope="session")
def oracle_fixture(base_fixture_dir):
    """The same fixture as the independent oracle loads it."""
    from independent_oracle.loader import load_fixture

    return load_fixture(base_fixture_dir)


@pytest.fixture()
def home(tmp_path, monkeypatch, base_fixture_dir):
    """A fresh ``$NORTHSTAR_HOME`` holding a copy of the generated fixture in ``fixture/``."""
    import shutil

    root = tmp_path / "state"
    shutil.copytree(base_fixture_dir, root / "fixture")
    monkeypatch.setenv("NORTHSTAR_HOME", str(root))
    return root
