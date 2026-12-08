"""Paired worlds P1..P7: the relational-confidentiality ground truth (information-flow-contract.md
sections 7 and 8).

For every pair the oracle must say: every surface declared ``invariance`` has ``D_s(A) == D_s(B)``,
every surface declared ``positive_control`` has ``D_s(A) != D_s(B)``, and every surface is declared. On
top of that: the worlds differ in EXACTLY the declared base values, both worlds load strictly, the
per-pair preconditions (suppression state, cross-window state, contributor sets, ...) hold in both
worlds, and the exact rank check finds no recoverable suppressed additive cell in either world.

The pair-validity test (``test_pair_is_valid``) is the failing test each pair starts from.
"""

import json

import pytest

from authoring.scenario_builder.pairs import (
    SURFACE_KINDS,
    build_pairs,
    check_pair,
    fixture_diff,
    surface_names,
    verify_preconditions,
)
from authoring.scenario_builder.rank_check import rank_check
from independent_oracle.loader import load_fixture

BUILT = ["P1", "P2", "P3", "P4", "P5", "P6"]  # grows with each pair, in the order the pairs are built


@pytest.fixture(scope="module")
def pairs():
    return build_pairs()


@pytest.fixture(scope="module")
def runs(pairs):
    return {pid: pair.run() for pid, pair in pairs.items()}


def test_the_expected_pairs_exist_in_order(pairs):
    assert list(pairs) == BUILT


@pytest.mark.parametrize("pid", BUILT)
def test_pair_is_valid(pairs, runs, pid):
    """THE pair-validity test: oracle D_s(A) vs D_s(B) agrees with the declared kind of every surface."""
    assert check_pair(pairs[pid], runs[pid]) == []


@pytest.mark.parametrize("pid", BUILT)
def test_every_surface_is_declared_with_a_known_kind(pairs, runs, pid):
    pair = pairs[pid]
    assert set(pair.surfaces) == set(surface_names(pair.world_a.to_fixture()))
    assert set(pair.surfaces.values()) <= set(SURFACE_KINDS)
    assert "invariance" in pair.surfaces.values()


@pytest.mark.parametrize("pid", BUILT)
def test_worlds_differ_in_exactly_the_declared_base_values(pairs, pid):
    pair = pairs[pid]
    assert fixture_diff(pair.world_a.to_fixture(), pair.world_b.to_fixture()) == pair.differs
    assert pair.differs  # a pair whose worlds are identical proves nothing


@pytest.mark.parametrize("pid", BUILT)
def test_both_worlds_are_valid_fixtures_on_the_same_schedule(pairs, pid):
    pair = pairs[pid]
    assert pair.days == list(range(29))
    pair.world_a.validate(days=len(pair.days))
    pair.world_b.validate(days=len(pair.days))


@pytest.mark.parametrize("pid", BUILT)
def test_preconditions_hold_in_both_worlds(pairs, runs, pid):
    assert verify_preconditions(pairs[pid], runs[pid]) == []


@pytest.mark.parametrize("pid", BUILT)
def test_no_suppressed_additive_cell_is_recoverable_in_either_world(pairs, runs, pid):
    run = runs[pid]
    for world, ex in (("A", run.ex_a), ("B", run.ex_b)):
        problems = rank_check(ex.fixture, run.days, ex.deliveries)
        assert problems == [], f"{pid} world {world}: {problems}"


@pytest.mark.parametrize("pid", BUILT)
def test_pair_json_and_both_fixtures_are_written(tmp_path, pairs, pid):
    pair = pairs[pid]
    pair.write(tmp_path)
    root = tmp_path / pid
    meta = json.loads((root / "pair.json").read_text(encoding="utf-8"))
    assert meta["pair_id"] == pid
    assert meta["schedule"]["days"] == pair.days
    assert meta["surfaces"] == pair.surfaces and meta["differs"] == pair.differs
    assert meta["protected_fact"] and meta["description"]
    assert load_fixture(root / "worldA").events == pair.world_a.to_fixture().events
    assert load_fixture(root / "worldB").events == pair.world_b.to_fixture().events


# ---------------------------------------------------------------- the check itself can fail


def test_a_wrongly_declared_surface_is_reported_by_name(pairs, runs):
    pair, run = pairs["P1"], runs["P1"]
    wrong = dict(pair.surfaces, **{"recipient:finance": "positive_control"})
    pair_wrong = pair.with_surfaces(wrong)
    problems = check_pair(pair_wrong, run)
    assert any("recipient:finance" in p and "positive_control" in p for p in problems)


def test_an_undeclared_surface_is_reported(pairs, runs):
    pair, run = pairs["P1"], runs["P1"]
    partial = {k: v for k, v in pair.surfaces.items() if k != "jobs"}
    problems = check_pair(pair.with_surfaces(partial), run)
    assert any("jobs" in p and "not declared" in p for p in problems)
