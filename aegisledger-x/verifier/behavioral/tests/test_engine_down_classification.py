"""An engine that cannot boot while the suite traces its writes is an engine failure, not an
infrastructure failure (docs/CONTRACT.md section 6: failing to boot on a reachable disk is a defect
of the engine). Found with the task's starter, whose recovery refuses a torn append: its second-crash
and interrupted-recovery cases were reported as `infrastructure:` failures, which made the grader
flag `infrastructure_error` for a plain solver failure.

The fake binary below answers every command as an engine that cannot boot: `{"down":true}` on
stdout, exit 4.
"""

from pathlib import Path

import pytest

from independent_oracle import scenario_runner
from independent_oracle.scenario_runner import EngineDown, TraceError, trace_writes
from verifier.behavioral import cases, property_cases


@pytest.fixture
def down_binary(tmp_path):
    script = Path(tmp_path) / "down"
    script.write_text('#!/bin/sh\necho \'{"down":true}\'\nexit 4\n')
    script.chmod(0o755)
    return script


@pytest.fixture
def data(tmp_path):
    path = Path(tmp_path) / "data"
    path.mkdir()
    return path


def test_a_traced_run_of_a_down_engine_raises_engine_down(down_binary, data):
    with pytest.raises(EngineDown, match="^engine down"):
        trace_writes(down_binary, data, ["audit"], 0)
    assert issubclass(EngineDown, TraceError)  # callers that catch TraceError still catch it


def test_a_traced_recover_of_a_down_engine_raises_engine_down(down_binary, data):
    with pytest.raises(EngineDown, match="^engine down"):
        cases._recovery_writes(down_binary, data)


def test_engine_down_is_reported_without_the_infrastructure_prefix():
    down = EngineDown("engine down: the traced run exited 4")
    assert cases.infra(down) == str(down)
    assert property_cases._trace_failure("the writes", down) == str(down)
    # other trace problems stay verifier-side, and timeouts keep their prefix
    assert cases.infra(TraceError("traced run exited 9")).startswith("infrastructure:")
    assert cases.infra(TraceError("timeout: x")) == "timeout: x"


def test_second_crash_cases_of_a_down_engine_are_engine_failures(down_binary, tmp_path, monkeypatch):
    # a crashed state whose next boot fails: the second crash's trace must not be infrastructure
    start = cases.Start(tmp_path / "data", scenario_runner.Trace(), ((), (), (), ()), [])
    (tmp_path / "data").mkdir()
    state = cases.CrashedState("T1:op0:k0:plain:same", "T1", 0, start)
    monkeypatch.setattr(cases, "_distinct", lambda states, *a: iter([state]))
    monkeypatch.setattr(cases, "_crashed_states", lambda *a, **k: iter([]))
    out = list(cases.second_crash_cases(down_binary, tmp_path / "w"))
    assert out, "no case"
    for case in out:
        assert case.start.failures and not case.start.failures[0].startswith("infrastructure:"), case


def test_the_commit_bound_trace_of_a_down_engine_is_an_engine_failure(down_binary, data, monkeypatch):
    # _check_commit_bound traces the process again; a boot failure there is the engine's
    def snap(m):
        return [[], [], [], []]
    with pytest.raises(scenario_runner._Fail) as raised:
        scenario_runner._check_commit_bound(down_binary, data, ["commit 1 0=1", "commit 2 0=2"], 0, 1,
                                            ("commit", 2, ((0, 2),)), snap)
    assert not str(raised.value).startswith(("infrastructure:", "timeout:")), raised.value
