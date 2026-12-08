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


def test_t1_clean_process_passes_with_both_checks(reference_bin, tmp_path):
    trace = run_scenario(reference_bin, [clean(*T1)], tmp_path / "w", check_each_op=True,
                         check_commit_bound=True)
    assert trace.failures == []
    assert trace.exit_codes == [0]
    assert len(trace.responses[0]) == len(T1)


def test_torn_commit_then_commit_passes(reference_bin, tmp_path):
    scenario = [
        {"ops": ["commit 1 0=1,1=2"], "crash": {"op": 0, "k": 1, "torn": True}},
        clean("commit 2 0=5", "audit", "read 0"),
    ]
    trace = run_scenario(reference_bin, scenario, tmp_path / "w", check_each_op=True,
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


def test_recover_with_k_exits_3_and_passes(reference_bin, tmp_path):
    scenario = [
        clean("commit 1 0=1"),
        {"recover": {"k": 0, "torn": False}},
        {"recover": {"k": 1, "torn": True}},
        {"recover": {"k": None, "torn": False}},
        clean("audit", "read 0"),
    ]
    trace = run_scenario(reference_bin, scenario, tmp_path / "w", check_each_op=True)
    assert trace.failures == []
    assert trace.exit_codes == [0, 3, 3, 0, 0]


def test_crash_op_beyond_the_op_count_is_a_clean_run(reference_bin, tmp_path):
    scenario = [{"ops": ["commit 1 0=1"], "crash": {"op": 5, "k": 0, "torn": False}}, clean("audit")]
    trace = run_scenario(reference_bin, scenario, tmp_path / "w")
    assert trace.failures == []
    assert trace.exit_codes == [0, 0]


def test_parse_error_lines_and_blank_lines_are_not_events(reference_bin, tmp_path):
    scenario = [clean("bogus", "", "commit 1 0=1", "commit 01 0=1", "read 0")]
    trace = run_scenario(reference_bin, scenario, tmp_path / "w", check_each_op=True)
    assert trace.failures == []
    assert trace.responses[0][0] == {"error": "parse"}
    assert len(trace.responses[0]) == 4


def test_crash_index_counts_parsed_operations_only(reference_bin, tmp_path):
    scenario = [
        {"ops": ["bogus", "commit 1 0=1", "read 0"], "crash": {"op": 1, "k": 0, "torn": False}},
        clean("audit"),
    ]
    trace = run_scenario(reference_bin, scenario, tmp_path / "w", check_each_op=True)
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


# ----------------------------------------------------------------------------- Task 5 fixes

T3_PREFIX = ["commit 1 0=1", "commit 2 0=2", "compact 2"]


def _disk(binary, data):
    import json
    out = subprocess.run([str(binary), "inspect", "--data", str(data)], capture_output=True, text=True)
    return json.loads(out.stdout)["files"]


def test_run_scenario_survives_a_failing_scratch_directory(engine_a_bin, tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(scenario_runner.tempfile, "mkdtemp", broken)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1")], tmp_path / "w")
    assert len(trace.failures) == 1
    assert trace.failures[0].startswith("infrastructure:")
    assert "disk full" in trace.failures[0]


@pytest.mark.parametrize("scenario", [
    ["commit 1 0=1"],  # a process that is not a dict
    [None],
    "not a list",
    [{"ops": ["audit"], "crash": {"op": 0, "k": 0}}],  # crash without torn
    [{"ops": ["audit"], "crash": {"op": 0, "torn": False}}],  # crash without k
    [{"ops": ["audit"], "crash": {"k": 0, "torn": False}}],  # crash without op
    [{"ops": ["audit"], "crash": {"op": 0, "k": 0, "torn": False, "extra": 1}}],
    [{"ops": ["audit"], "crash": {"op": -1, "k": 0, "torn": False}}],
    [{"ops": ["audit"], "crash": {"op": 0, "k": True, "torn": False}}],
    [{"ops": ["audit"], "crash": {"op": 0, "k": 0, "torn": 1}}],
    [{"ops": ["audit"], "crash": 3}],
    [{"ops": ["audit"], "crash": None, "extra": 1}],  # unknown key
    [{"ops": ["audit"], "crash": None, "checks": 1}],  # checks must be a bool
    [{"crash": None}],  # no ops
    [{"ops": "audit", "crash": None}],
    [{"ops": [1], "crash": None}],
    [{"ops": ["audit"], "recover": {"k": None, "torn": False}}],  # both kinds at once
    [{"recover": {"k": 0}}],
    [{"recover": {"torn": False}}],
    [{"recover": {"k": None, "torn": True}}],
    [{"recover": {"k": 0, "torn": False, "extra": 1}}],
    [{"recover": None}],
    [{"recover": {"k": -1, "torn": False}}],
])
def test_invalid_scenario_specs_are_failures_not_exceptions(engine_a_bin, tmp_path, scenario):
    trace = run_scenario(engine_a_bin, scenario, tmp_path / "w")
    assert len(trace.failures) == 1
    assert trace.failures[0].startswith("invalid scenario spec:")
    assert trace.exit_codes == []  # nothing ran


def test_t3_prefix_crash_in_compact_leaves_stale_journal_then_clean_process_passes(engine_a_bin, tmp_path):
    """A crash between compaction's two replaces leaves entries the new horizon already covers on
    the disk. Right after a crash the disk need not be faithful (contract section 8): the next
    clean process boots, cleans up, and every one of its quiescent points is checked."""
    work = tmp_path / "w"
    crash = {"ops": T3_PREFIX, "crash": {"op": 2, "k": 1, "torn": False}}
    follow_up = clean("commit 3 1=3", "commit 4 0=4", "compact 4", "read 0", "audit")
    only_crash = run_scenario(engine_a_bin, [crash], work)
    assert only_crash.failures == []
    files = _disk(engine_a_bin, work / "data")
    assert "ok horizon 2" in files[0]  # the new base is on the disk
    assert any(line.startswith("ok txn 1 ") or line.startswith("ok txn 2 ") for line in files[1])  # stale
    trace = run_scenario(engine_a_bin, [crash, follow_up], tmp_path / "w2", check_each_op=True,
                         check_commit_bound=True)
    assert trace.failures == []
    assert trace.exit_codes == [3, 0]


@pytest.mark.slow
def test_trace_writes_counts_engine_b_recovery_writes_on_the_first_op(engine_b_bin, tmp_path):
    """Engine B's recovery always issues its three replaces; a new commit appends two entries."""
    data = tmp_path / "data"
    data.mkdir()
    ops = ["commit 1 0=1", "commit 2 0=2"]
    assert trace_writes(engine_b_bin, data, ops, 0) == 5
    assert trace_writes(engine_b_bin, data, ops, 1) == 2
    assert list(data.iterdir()) == []


@pytest.mark.slow
def test_t3_prefix_crash_in_compact_leaves_stale_deltas_on_engine_b_then_clean_process_passes(engine_b_bin, tmp_path):
    """Engine B's compaction appends the image at the target, replaces the manifest (the commit
    point), then the images and the deltas. A crash right after the manifest leaves deltas the new
    horizon covers on the disk; the next clean process cleans them up and every quiescent point is
    checked."""
    work = tmp_path / "w"
    crash = {"ops": T3_PREFIX, "crash": {"op": 2, "k": 2, "torn": False}}
    follow_up = clean("commit 3 1=3", "commit 4 0=4", "compact 4", "read 0", "audit")
    only_crash = run_scenario(engine_b_bin, [crash], work)
    assert only_crash.failures == []
    files = _disk(engine_b_bin, work / "data")
    assert files[0] == ["ok horizon 2"]
    assert "ok image 2 0:2" in files[1]
    assert {"ok txn 1 1 0:1", "ok txn 2 2 0:2"} <= set(files[2])  # stale
    trace = run_scenario(engine_b_bin, [crash, follow_up], tmp_path / "w2", check_each_op=True,
                         check_commit_bound=True)
    assert trace.failures == []
    assert trace.exit_codes == [3, 0]
    assert trace.responses[1][-2:] == [{"value": 4}, {"receipts": [
        {"seq": n, "txn": n, "digest": digest(n, (pair,))}
        for n, pair in ((1, (0, 1)), (2, (0, 2)), (3, (1, 3)), (4, (0, 4)))]}]


def test_commit_bound_check_covers_rejected_and_duplicate_commits(reference_bin, tmp_path, monkeypatch):
    seen = []

    def spy(before, after, n_pairs):
        seen.append(n_pairs)
        return None

    monkeypatch.setattr(scenario_runner, "_bound_problem", spy)
    ops = ["commit 1 0=1", "commit 1 0=2,1=2", "commit 3 -", "commit 4 0=1,0=2", "commit 5 0=1", "read 0"]
    trace = run_scenario(reference_bin, [clean(*ops)], tmp_path / "w", check_commit_bound=True)
    assert trace.failures == []
    # op 0 skipped; duplicate (2 pairs), rejected empty (0), rejected repeated key (2), committed (1)
    assert seen == [2, 0, 2, 1]


def test_commit_bound_violation_on_a_duplicate_is_reported(engine_a_bin, tmp_path, monkeypatch):
    monkeypatch.setattr(scenario_runner, "_bound_problem", lambda b, a, n: "forced")
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1", "commit 1 0=2")], tmp_path / "w",
                         check_commit_bound=True)
    assert len(trace.failures) == 1
    assert "process 0 op 1" in trace.failures[0]
    assert "commit write bound" in trace.failures[0]


def test_commit_bound_trace_writes_check_covers_a_rejected_commit(engine_a_bin, tmp_path, monkeypatch):
    calls = []
    real = scenario_runner.trace_writes

    def spy(binary, data, ops, i):
        calls.append(i)
        return real(binary, data, ops, i)

    monkeypatch.setattr(scenario_runner, "trace_writes", spy)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1", "commit 2 -")], tmp_path / "w",
                         check_commit_bound=True)
    assert trace.failures == []
    assert calls == [1]


def test_resume_continues_from_a_forked_trace(reference_bin, tmp_path):
    import shutil
    first = run_scenario(reference_bin, [clean("commit 1 0=1")], tmp_path / "a")
    assert first.failures == []
    shutil.copytree(tmp_path / "a" / "data", tmp_path / "b" / "data")
    second = run_scenario(reference_bin, [clean("commit 1 0=2", "audit")], tmp_path / "b", resume=first)
    assert second.failures == []
    assert second.exit_codes == [0, 0]
    assert first.exit_codes == [0]  # the original trace is not changed
    # the resumed checker knew commit 1 was committed: a duplicate was expected and accepted
    assert "duplicate" in second.responses[1][0]


def test_resume_failure_names_the_continued_process_number(engine_a_bin, tmp_path, monkeypatch):
    import shutil
    first = run_scenario(engine_a_bin, [clean("commit 1 0=1")], tmp_path / "a")
    shutil.copytree(tmp_path / "a" / "data", tmp_path / "b" / "data")
    monkeypatch.setattr(history_checker.Checker, "faithful", lambda self, files: False)
    second = run_scenario(engine_a_bin, [clean("audit")], tmp_path / "b", resume=first)
    assert "process 1" in second.failures[0]


def test_resume_without_a_data_directory_is_an_infrastructure_failure(engine_a_bin, tmp_path):
    first = run_scenario(engine_a_bin, [clean("commit 1 0=1")], tmp_path / "a")
    trace = run_scenario(engine_a_bin, [clean("audit")], tmp_path / "nowhere", resume=first)
    assert len(trace.failures) == 1
    assert trace.failures[0].startswith("infrastructure:")


def test_per_process_checks_turn_the_commit_bound_on_for_that_process_only(engine_a_bin, tmp_path, monkeypatch):
    seen = []

    def spy(before, after, n_pairs):
        seen.append(n_pairs)
        return None

    monkeypatch.setattr(scenario_runner, "_bound_problem", spy)
    checked = {"ops": ["commit 1 0=1", "commit 2 0=1,1=2"], "crash": None, "checks": True}
    trace = run_scenario(engine_a_bin, [checked, clean("commit 3 0=1", "commit 4 0=1,1=2,2=3")], tmp_path / "w")
    assert trace.failures == []
    assert seen == [2]  # the second process is not checked


def test_per_process_checks_turn_the_each_op_check_on_for_that_process_only(engine_a_bin, tmp_path, monkeypatch):
    monkeypatch.setattr(history_checker.Checker, "faithful", lambda self, files: False)
    checked = {"ops": ["commit 1 0=1", "read 0"], "crash": None, "checks": True}
    trace = run_scenario(engine_a_bin, [checked], tmp_path / "w")
    assert len(trace.failures) == 1 and "process 0 op 0" in trace.failures[0]  # after the op, not at the end
    plain = run_scenario(engine_a_bin, [clean("commit 1 0=1", "read 0")], tmp_path / "w2")
    assert len(plain.failures) == 1 and "end of the process" in plain.failures[0]


def _sleeper(tmp_path):
    script = tmp_path / "sleeper"
    script.write_text("#!/bin/sh\nexec sleep 30\n")  # exec: no grandchild keeps the pipes open
    script.chmod(0o755)
    return script


def test_a_candidate_process_that_runs_too_long_is_a_timeout_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(scenario_runner, "TIMEOUT_SECONDS", 1)
    trace = run_scenario(_sleeper(tmp_path), [clean("commit 1 0=1")], tmp_path / "w")
    assert len(trace.failures) == 1
    assert trace.failures[0].startswith("timeout: process 0:"), trace.failures
    recover = run_scenario(_sleeper(tmp_path), [{"recover": {"k": None, "torn": False}}], tmp_path / "w2")
    assert recover.failures[0].startswith("timeout: process 0:"), recover.failures


def test_a_timeout_while_tracing_the_commit_bound_keeps_its_prefix(engine_a_bin, tmp_path, monkeypatch):
    def hang(binary, data, ops, i):
        raise scenario_runner.TraceError("timeout: traced run ran longer than 1 s")

    monkeypatch.setattr(scenario_runner, "trace_writes", hang)
    trace = run_scenario(engine_a_bin, [clean("commit 1 0=1", "commit 2 0=2")], tmp_path / "w",
                         check_commit_bound=True)
    assert trace.failures[0].startswith("timeout: process 0 op 1:"), trace.failures
