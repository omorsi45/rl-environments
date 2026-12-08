"""Tests for the scenario runner, written from sections 6 to 9 of docs/CONTRACT.md."""

import subprocess

import pytest

from independent_oracle import history_checker, scenario_runner
from independent_oracle.abstract_model import digest
from independent_oracle.scenario_runner import TraceError, entry_weight, run_scenario, trace_writes

T1 = [
    "commit 1 0=1,1=2",
    "commit 2 0=3",
    "commit 1 0=9",
    "commit 3 -",
    "snapshot",
    "commit 4 1=5",
    "read 0",
    "audit",
]


def clean(*ops):
    return {"ops": list(ops), "crash": None}


def test_entry_weights_follow_the_contract():
    assert entry_weight("ok txn 1 7 1:10,2:20") == 3
    assert entry_weight("ok txn 1 7 -") == 1
    assert entry_weight("ok image 4 1:10,2:20,3:30") == 4
    assert entry_weight("ok image 4 -") == 1
    assert entry_weight("ok receipt 1 7 123") == 1
    assert entry_weight("ok pin 3") == 1
    assert entry_weight("ok horizon 2") == 1
    assert entry_weight("bad") == 0
    assert entry_weight("ok pin 03") == 0  # an undecodable line is a bad slot, not an entry


def test_t1_clean_process_passes_with_both_checks(engine_a_bin, tmp_path):
    trace = run_scenario(engine_a_bin, [clean(*T1)], tmp_path / "w", check_each_op=True,
                         check_commit_bound=True)
    assert trace.failures == []
    assert trace.exit_codes == [0]
    assert len(trace.responses[0]) == len(T1)


def test_torn_commit_then_commit_passes_on_engine_a(engine_a_bin, tmp_path):
    scenario = [
        {"ops": ["commit 1 0=1,1=2"], "crash": {"op": 0, "k": 1, "torn": True}},
        clean("commit 2 0=5", "audit", "read 0"),
    ]
    trace = run_scenario(engine_a_bin, scenario, tmp_path / "w", check_each_op=True,
                         check_commit_bound=True)
    assert trace.failures == []
    assert trace.exit_codes == [3, 0]
    assert trace.responses[0] == []


def test_toy_engine_fails_t1_naming_process_and_op(toy_bin, tmp_path):
    trace = run_scenario(toy_bin, [clean(*T1)], tmp_path / "w")
    assert trace.failures
    assert "process 0 op 0" in trace.failures[0]


def test_trace_writes_counts_recovery_writes_only_on_the_first_op(engine_a_bin, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    ops = ["commit 1 0=1", "commit 2 0=2"]
    assert trace_writes(engine_a_bin, data, ops, 0) == 2
    assert trace_writes(engine_a_bin, data, ops, 1) == 1
    assert list(data.iterdir()) == []  # the trace runs on a copy


def test_trace_writes_raises_trace_error_on_failure(engine_a_bin, tmp_path):
    with pytest.raises(TraceError):
        trace_writes(engine_a_bin, tmp_path / "missing", ["commit 1 0=1"], 0)
    data = tmp_path / "data"
    data.mkdir()
    with pytest.raises(TraceError):
        trace_writes(engine_a_bin, data, ["commit 1 0=1"], 5)  # no such op


def test_altered_observation_is_a_failure(engine_a_bin, tmp_path, monkeypatch):
    real = subprocess.run

    def altered(cmd, *args, **kwargs):
        result = real(cmd, *args, **kwargs)
        if cmd[1] == "run" and "--crash-op" not in cmd:
            result.stdout = result.stdout.replace('{"value":1}', '{"value":2}')
        return result

    monkeypatch.setattr(scenario_runner.subprocess, "run", altered)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1", "read 0")], tmp_path / "w")
    assert len(trace.failures) == 1
    assert "process 0 op 1" in trace.failures[0]


def test_recover_with_k_exits_3_and_passes(engine_a_bin, tmp_path):
    scenario = [
        clean("commit 1 0=1"),
        {"recover": {"k": 0, "torn": False}},
        {"recover": {"k": 1, "torn": True}},
        {"recover": {"k": None, "torn": False}},
        clean("audit", "read 0"),
    ]
    trace = run_scenario(engine_a_bin, scenario, tmp_path / "w", check_each_op=True)
    assert trace.failures == []
    assert trace.exit_codes == [0, 3, 3, 0, 0]


def test_crash_op_beyond_the_op_count_is_a_clean_run(engine_a_bin, tmp_path):
    scenario = [{"ops": ["commit 1 0=1"], "crash": {"op": 5, "k": 0, "torn": False}}, clean("audit")]
    trace = run_scenario(engine_a_bin, scenario, tmp_path / "w")
    assert trace.failures == []
    assert trace.exit_codes == [0, 0]


def test_parse_error_lines_and_blank_lines_are_not_events(engine_a_bin, tmp_path):
    scenario = [clean("bogus", "", "commit 1 0=1", "commit 01 0=1", "read 0")]
    trace = run_scenario(engine_a_bin, scenario, tmp_path / "w", check_each_op=True)
    assert trace.failures == []
    assert trace.responses[0][0] == {"error": "parse"}
    assert len(trace.responses[0]) == 4


def test_crash_index_counts_parsed_operations_only(engine_a_bin, tmp_path):
    scenario = [
        {"ops": ["bogus", "commit 1 0=1", "read 0"], "crash": {"op": 1, "k": 0, "torn": False}},
        clean("audit"),
    ]
    trace = run_scenario(engine_a_bin, scenario, tmp_path / "w", check_each_op=True)
    assert trace.failures == []
    assert trace.exit_codes == [3, 0]
    # the crash is on parsed op 1 (`read 0`): the parse error and the commit were answered
    assert trace.responses[0] == [
        {"error": "parse"},
        {"committed": {"seq": 1, "txn": 1, "digest": digest(1, ((0, 1),))}},
    ]


def test_candidate_cap_is_reported_as_infrastructure(engine_a_bin, tmp_path, monkeypatch):
    monkeypatch.setattr(history_checker, "CAP", 1)
    scenario = [{"ops": ["commit 1 0=1"], "crash": {"op": 0, "k": 0, "torn": False}}]
    trace = run_scenario(engine_a_bin, scenario, tmp_path / "w")
    assert len(trace.failures) == 1
    assert trace.failures[0].startswith("infrastructure:")


def test_unexpected_exit_code_is_a_failure(engine_a_bin, tmp_path, monkeypatch):
    real = subprocess.run

    def exit_one(cmd, *args, **kwargs):
        result = real(cmd, *args, **kwargs)
        if cmd[1] == "run":
            result.returncode = 1
        return result

    monkeypatch.setattr(scenario_runner.subprocess, "run", exit_one)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1")], tmp_path / "w")
    assert len(trace.failures) == 1
    assert "process 0" in trace.failures[0]
    assert "exit" in trace.failures[0]


def test_a_missing_binary_is_a_failure_not_an_exception(tmp_path):
    trace = run_scenario(tmp_path / "no-such-binary", [clean("commit 1 0=1")], tmp_path / "w")
    assert len(trace.failures) == 1


def test_commit_bound_violations_are_reported():
    before = [["ok txn 1 1 0:1"], [], [], []]
    assert scenario_runner._bound_problem(before, [["ok txn 1 1 0:1", "ok txn 2 2 0:2"], [], [], []], 1) is None
    # appended weight 5 > 1 + 3
    heavy = [["ok txn 1 1 0:1", "ok image 2 0:1,1:1,2:2,3:3"], [], [], []]
    assert "weight" in scenario_runner._bound_problem(before, heavy, 1)
    # a file rewritten instead of appended to
    assert "append" in scenario_runner._bound_problem(before, [["ok txn 1 1 0:2"], [], [], []], 1)
    # a file shortened
    assert "append" in scenario_runner._bound_problem(before, [[], [], [], []], 1)


def test_each_op_check_reports_an_unfaithful_disk_naming_the_op(engine_a_bin, tmp_path, monkeypatch):
    monkeypatch.setattr(history_checker.Checker, "faithful", lambda self, files: False)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1", "read 0")], tmp_path / "w",
                         check_each_op=True)
    assert len(trace.failures) == 1
    assert "process 0 op 0" in trace.failures[0]
    assert "faithful" in trace.failures[0]


def test_end_of_process_check_runs_without_the_option(engine_a_bin, tmp_path, monkeypatch):
    monkeypatch.setattr(history_checker.Checker, "faithful", lambda self, files: False)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1")], tmp_path / "w")
    assert len(trace.failures) == 1
    assert "end of the process" in trace.failures[0]


def test_commit_bound_check_runs_on_later_commits_only(engine_a_bin, tmp_path, monkeypatch):
    seen = []

    def spy(before, after, n_pairs):
        seen.append(n_pairs)
        return "forced"

    monkeypatch.setattr(scenario_runner, "_bound_problem", spy)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1", "commit 2 0=1,1=2")], tmp_path / "w",
                         check_commit_bound=True)
    assert seen == [2]  # the first op of the process carries recovery writes and is skipped
    assert "process 0 op 1" in trace.failures[0]
    assert "commit write bound" in trace.failures[0]
