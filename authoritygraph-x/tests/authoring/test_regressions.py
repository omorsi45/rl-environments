"""The regression scenarios: replays of hazards found after the hidden scenarios were written."""

import json
from pathlib import Path

import pytest

from authoring import build_scenarios
from authoring.build_scenarios import PUBLIC, REGRESSIONS_DIR, SCENARIOS, _regressions

REPO = Path(__file__).resolve().parents[2]
FUZZ_INPUTS = {
    "R01": ("G2", "G2-6916", 20, 0, 150),
    "R02": ("G2", "G2-8029", 10, 0, 150),
}


def test_regressions_are_the_two_fuzz_specs_of_the_incremental_reference():
    """Catches a regression whose inputs drifted from the fuzz specs that broke a naive event-driven controller."""
    for sid, (preset, seed, start, variant, crash_k) in FUZZ_INPUTS.items():
        spec = SCENARIOS[sid]
        assert (spec.preset, spec.seed, spec.start, spec.variant, spec.crash_k) == (preset, seed, start, variant, crash_k)
        assert spec.why.strip(), f"{sid} names no hazard"
    assert REGRESSIONS_DIR == REPO / "qa" / "regressions"
    assert (REGRESSIONS_DIR / "README.md").is_file()


def test_main_builds_every_regression_deterministically_and_keeps_it_hidden(tmp_path):
    """Catches a regression that main() skips, that builds differently twice, or that is published like P1 and P2
    (recorded expectations are what makes a scenario public)."""
    first, second = tmp_path / "one", tmp_path / "two"
    build_scenarios.main(first)
    build_scenarios.main(second)
    for sid in FUZZ_INPUTS:
        assert sid not in PUBLIC
        files = sorted(p.relative_to(first / sid).as_posix() for p in (first / sid).rglob("*") if p.is_file())
        assert "scenario.json" in files and "initial/state.sqlite" in files, (sid, files)
        assert "expectations.json" not in files, sid
        assert files == sorted(p.relative_to(second / sid).as_posix() for p in (second / sid).rglob("*") if p.is_file())
        for name in files:
            assert (first / sid / name).read_bytes() == (second / sid / name).read_bytes(), (sid, name)
        assert json.loads((first / sid / "scenario.json").read_text())["scenario_id"] == sid


def _write_spec(root: Path, name: str, **fields) -> None:
    spec = {"id": name, "preset": "G2", "seed": "G2-1", "start": 10, "why": "a hazard"} | fields
    (root / name).mkdir(parents=True)
    (root / name / "spec.json").write_text(json.dumps({k: v for k, v in spec.items() if v is not None}))


def test_regression_loader_reads_defaults_and_ignores_directories_without_a_spec(tmp_path):
    """Catches a loader that needs every field (variant, crash_k default to 0 and 1) or trips over the README."""
    _write_spec(tmp_path, "R07")
    (tmp_path / "notes").mkdir()
    (tmp_path / "README.md").write_text("x")
    found = _regressions(tmp_path)
    assert list(found) == ["R07"]
    assert (found["R07"].variant, found["R07"].crash_k, found["R07"].why) == (0, 1, "a hazard")


@pytest.mark.parametrize(
    "fields",
    [
        {"id": "R99"},
        {"preset": "P1"},
        {"preset": "NOPE"},
        {"why": ""},
        {"why": None},
        {"seed": None},
        {"start": None},
        {"seed": 7},
        {"start": "10"},
        {"start": True},
    ],
    ids=[
        "id-not-dir-name",
        "public-preset",
        "unknown-preset",
        "empty-why",
        "missing-why",
        "missing-seed",
        "missing-start",
        "seed-not-a-string",
        "start-not-an-int",
        "start-a-bool",
    ],
)
def test_regression_loader_rejects_a_spec_that_is_public_unnamed_or_misplaced(tmp_path, fields):
    """Catches a regression that could be published, one that does not say what hazard it replays, and one that
    lacks its seed or start (a KeyError at import time, or a wrong type that builds a different world)."""
    _write_spec(tmp_path, "R07", **fields)
    with pytest.raises(ValueError):
        _regressions(tmp_path)


@pytest.mark.parametrize("name", ["R1", "R007", "r07", "RX7", "G07", "R07b", "R-07"])
def test_regression_loader_rejects_an_id_that_is_not_r_and_two_digits(tmp_path, name):
    """Catches a regression id that could shadow a built-in scenario family (G, B, K, P) or break the sorted
    id order the scenarios are listed in."""
    _write_spec(tmp_path, name, id=name)
    with pytest.raises(ValueError):
        _regressions(tmp_path)
