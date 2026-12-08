"""Scenario files: the JSON of the Shared formats section, and what the loader refuses."""

import copy
import json

import pytest

from meridian import scenario

BASE = {
    "scenario_id": "G1",
    "seed": "G1-7",
    "start_tick": 0,
    "end_tick": 300,
    "initial_snapshot": "initial",
    "commits": [
        {
            "tick": 3, "source": "hr", "record_id": "P-0001", "effective_at": None, "deleted": False,
            "body": {"status": "active"}, "deliver_at": [3, 5],
        },
        {
            "tick": 4, "source": "hr", "record_id": "P-0001", "effective_at": 90, "deleted": False,
            "body": {"status": "terminated"},
        },
        {
            "tick": 5, "source": "accounts", "record_id": "a-one", "effective_at": 5, "deleted": False,
            "body": {"subject_id": "P-0001", "status": "enabled"},
        },
        {
            "tick": 6, "source": "policies", "record_id": "V-1.0", "effective_at": 200, "deleted": False,
            "body": {"binding_source": "legacy", "delegation_enabled": False, "non_delegable": [], "sensitive": []},
        },
    ],
    "outages": [{"replica": "documents/apac", "start": 150, "end": 180}],
    "crashes": [{"tick": 70, "point": "after_command:40"}, {"tick": 120, "point": "before_replica:finance/eu"}],
    "workload": [
        {
            "rid": "R-000001", "tick": 12, "region": "eu", "account": "a-rcastillo", "action": "finance.approve",
            "resource": "FINANCE-AP-01", "on_behalf_of": None, "params": {"record": "FR-R-000001"},
        }
    ],
}  # fmt: skip


def write(tmp_path, data):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "scenario.json").write_text(json.dumps(data))
    return tmp_path


def edited(**changes):
    data = copy.deepcopy(BASE)
    data.update(changes)
    return data


def test_round_trip_keeps_every_field(tmp_path):
    sc = scenario.load(write(tmp_path / "in", BASE))
    assert sc.scenario_id == "G1" and sc.seed == "G1-7" and (sc.start_tick, sc.end_tick) == (0, 300)
    assert sc.initial_snapshot == "initial"
    assert sc.commits[0].deliver_at == (3, 5) and sc.commits[1].deliver_at is None
    assert sc.commits[0].effective_at is None and sc.commits[1].effective_at == 90
    scenario.save(sc, tmp_path / "out")
    assert scenario.load(tmp_path / "out") == sc
    # the saved JSON is canonical and omits an absent deliver_at
    text = (tmp_path / "out" / "scenario.json").read_text()
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"))
    assert "deliver_at" not in json.loads(text)["commits"][1]
    assert json.loads(text) == BASE


def test_load_accepts_the_file_path_too(tmp_path):
    write(tmp_path, BASE)
    assert scenario.load(tmp_path / "scenario.json") == scenario.load(tmp_path)


def test_empty_platform_snapshot_is_null(tmp_path):
    sc = scenario.load(write(tmp_path, edited(initial_snapshot=None)))
    assert sc.initial_snapshot is None


@pytest.mark.parametrize(
    "source", ["accounts", "org", "resources", "groups", "legacy_groups", "bindings", "legacy_bindings"]
)
def test_sources_whose_effective_at_equals_commit_tick_reject_other_values(tmp_path, source):
    # Catches SRC-2 not being enforced: only hr, services and policies may be back- or future-dated.
    commit = {
        "tick": 8,
        "source": source,
        "record_id": "X-1",
        "effective_at": 20,
        "deleted": False,
        "body": {},
    }
    with pytest.raises(ValueError, match="effective_at"):
        scenario.load(write(tmp_path, edited(commits=[commit])))
    commit["effective_at"] = 8
    scenario.load(write(tmp_path, edited(commits=[commit])))
    commit["effective_at"] = None
    scenario.load(write(tmp_path, edited(commits=[commit])))


@pytest.mark.parametrize("source", ["exceptions", "delegations"])
def test_exceptions_and_delegations_are_not_back_or_future_dated(tmp_path, source):
    commit = {
        "tick": 8,
        "source": source,
        "record_id": "X-1",
        "effective_at": 3,
        "deleted": False,
        "body": {},
    }
    with pytest.raises(ValueError, match="effective_at"):
        scenario.load(write(tmp_path, edited(commits=[commit])))


@pytest.mark.parametrize("source", ["hr", "services"])
def test_back_and_future_dating_is_allowed_where_src2_says(tmp_path, source):
    for effective_at in (2, 8, 80):
        commit = {
            "tick": 8, "source": source, "record_id": "X-1", "effective_at": effective_at, "deleted": False,
            "body": {},
        }  # fmt: skip
        scenario.load(write(tmp_path, edited(commits=[commit])))


def policy_commit(effective_at):
    return {
        "tick": 8, "source": "policies", "record_id": "V-1.0", "effective_at": effective_at, "deleted": False,
        "body": {},
    }  # fmt: skip


@pytest.mark.parametrize("effective_at", [None, 8, 9, 80])
def test_policies_may_be_current_or_future_dated(tmp_path, effective_at):
    scenario.load(write(tmp_path, edited(commits=[policy_commit(effective_at)])))


@pytest.mark.parametrize("effective_at", [2, 7])
def test_policies_are_never_back_dated(tmp_path, effective_at):
    # Catches a scenario that rewrites policy history: SRC-2 says policies "may be future-dated", and only
    # hr and services may differ from the commit tick in both directions.
    with pytest.raises(ValueError, match="back-dated"):
        scenario.load(write(tmp_path, edited(commits=[policy_commit(effective_at)])))


def good_commit(**changes):
    commit = {
        "tick": 8,
        "source": "hr",
        "record_id": "P-0001",
        "effective_at": None,
        "deleted": False,
        "body": {},
    }
    commit.update(changes)
    return commit


@pytest.mark.parametrize(
    "bad",
    [
        edited(unexpected=1),
        edited(commits=[good_commit(source="payroll")]),
        edited(commits=[good_commit(tick=300)]),
        edited(commits=[good_commit(tick=-1)]),
        edited(commits=[good_commit(deleted=True, body={"status": "active"})]),
        edited(commits=[good_commit(body={"record_id": "x"})]),
        edited(commits=[good_commit(deliver_at=[7])]),
        edited(commits=[good_commit(deliver_at=[13])]),
        edited(commits=[good_commit(deliver_at=[])]),
        edited(commits=[good_commit(deliver_at=None)]),
        edited(commits=[{**good_commit(), "extra": 1}]),
        edited(outages=[{"replica": "documents/mars", "start": 1, "end": 5}]),
        edited(outages=[{"replica": "documents/eu", "start": 5, "end": 5}]),
        edited(crashes=[{"tick": 5, "point": "after_command:0"}]),
        edited(crashes=[{"tick": 5, "point": "after_command:x"}]),
        edited(crashes=[{"tick": 5, "point": "before_replica:documents/mars"}]),
        edited(crashes=[{"tick": 5, "point": "somewhere"}]),
        edited(start_tick=300),
        edited(end_tick="300"),
        edited(seed=7),
        edited(workload=[{**BASE["workload"][0], "action": "finance.erase"}]),
        edited(workload=[{**BASE["workload"][0], "region": "mars"}]),
        edited(workload=[{**BASE["workload"][0], "tick": 300}]),
        edited(workload=[{**BASE["workload"][0], "params": []}]),
        edited(workload=[BASE["workload"][0], BASE["workload"][0]]),
    ],
)
def test_invalid_scenarios_are_refused(tmp_path, bad):
    with pytest.raises(ValueError):
        scenario.load(write(tmp_path, bad))


def test_point_grammar():
    assert scenario.parse_point("after_command:12") == ("after_command", 12)
    assert scenario.parse_point("before_replica:workflow/us") == ("before_replica", "workflow/us")
    for bad in ("after_command:0", "after_command:-1", "after_command:1.5", "before_replica:x", "boom", ""):
        with pytest.raises(ValueError):
            scenario.parse_point(bad)
