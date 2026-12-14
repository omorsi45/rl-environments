"""M2.1: the driver runs a candidate through a day schedule, injects faults, snapshots every surface
after each day and records (never raises on) a candidate crash."""

import sys

import pytest

from verifier.driver import Candidate, Schedule, run_schedule

from conftest import FAULT, SHORT_DAYS


def test_candidate_parses_env_assignments_and_resolves_the_command():
    candidate = Candidate.parse("PYTHONPATH=pipeline /usr/bin/python3 -m northstar", cwd="/tmp")
    assert candidate.env == {"PYTHONPATH": "pipeline"}
    assert candidate.argv == ("/usr/bin/python3", "-m", "northstar")


def test_schedule_loads_the_l6_schedule_json_shape():
    schedule = Schedule.from_json({
        "days": [0, 1, 2],
        "faults": [{"checkpoint": "publication.rendered", "n": 1, "run_day": 1}],
    })
    assert schedule.days == (0, 1, 2)
    assert schedule.faults == {1: ("publication.rendered", 1)}


def test_the_driver_completes_every_day_without_a_failure(short_run):
    assert short_run.failures == []
    assert [s.day for s in short_run.day_snapshots] == list(SHORT_DAYS)
    assert all(r.exit_code == 0 for r in short_run.commands
               if r.kind in ("run-day", "recover", "rerun") and r.fault is None)


def test_the_driver_hides_the_schedule_and_writes_only_the_fixture(short_run):
    fixture = short_run.home / "fixture"
    assert sorted(p.name for p in fixture.iterdir()) == ["events.jsonl", "sources"]


def test_snapshots_grow_by_prefix(short_run):
    snaps = short_run.day_snapshots
    for before, after in zip(snaps, snaps[1:]):
        assert after.ledger[:len(before.ledger)] == before.ledger  # append-only
        assert after.logs[:len(before.logs)] == before.logs
    assert len(snaps[-1].ledger) > len(snaps[0].ledger)
    # a delivered file keeps its bytes from the day it appears (no expiry inside 22 days)
    first, last = snaps[8], snaps[-1]
    delivered = [rel for rel in first.files if rel.startswith("outbox/") and "/reports/" in rel]
    assert delivered
    assert all(last.files[rel] == first.files[rel] for rel in delivered)
    # jobs and customers are captured structurally
    assert last.jobs and last.customers
    assert {"job_id", "status", "attempt"} <= set(last.jobs[0])


def test_a_fault_day_exits_75_then_recovers_and_is_snapshotted(short_run):
    checkpoint, n, day = FAULT
    fault = [f for f in short_run.faults if f.day == day]
    assert len(fault) == 1
    assert fault[0].checkpoint == checkpoint and fault[0].n == n
    assert fault[0].fault_result.exit_code == 75
    assert fault[0].recovery_result.exit_code == 0
    assert fault[0].fired is True
    assert fault[0].after_fault.kind == "fault" and fault[0].after_fault.day == day
    assert any(
        '"event":"fault.injected"' in line for line in short_run.day_snapshots[day].logs)


def test_rerunning_a_completed_day_is_recorded_for_the_idempotence_check(short_run):
    assert len(short_run.reruns) == 1
    rerun = short_run.reruns[0]
    assert rerun.day == SHORT_DAYS[-1]
    assert rerun.result.exit_code == 0
    assert rerun.before.ledger == rerun.after.ledger
    assert rerun.before.files == rerun.after.files


def test_observe_is_captured_for_every_recipient_at_the_end(short_run):
    assert set(short_run.observe) >= {"finance", "operations", "partner", "audit", "supplier:S1"}
    assert short_run.observe["finance"].exit_code == 0
    assert short_run.observe_unknown.exit_code != 0
    assert short_run.observe_unknown.stdout == ""


def test_a_crashing_candidate_is_recorded_as_failures_not_raised(tmp_path, short_fixture_dir):
    crashing = Candidate(argv=(sys.executable, "-c", "import sys; sys.exit(3)"), env={}, cwd=None)
    schedule = Schedule(days=(0, 1, 2))
    record = run_schedule(crashing, tmp_path / "home", short_fixture_dir, schedule)
    assert record.failures  # the crash is a finding, grading still has a record to work with
    kinds = {f.kind for f in record.failures}
    assert "crash" in kinds
    assert len(record.day_snapshots) == 3  # a snapshot is still taken after every day
    assert record.commands[0].exit_code == 3


def test_a_missing_candidate_binary_is_a_failure_not_an_exception(tmp_path, short_fixture_dir):
    missing = Candidate(argv=("/nonexistent/candidate-binary",), env={}, cwd=None)
    record = run_schedule(missing, tmp_path / "home", short_fixture_dir, Schedule(days=(0,)))
    assert any(f.kind == "crash" for f in record.failures)


def test_a_hanging_candidate_times_out_as_a_failure(tmp_path, short_fixture_dir):
    hanging = Candidate(argv=(sys.executable, "-c", "import time; time.sleep(30)"), env={}, cwd=None,
                        timeout=0.5)
    record = run_schedule(hanging, tmp_path / "home", short_fixture_dir, Schedule(days=(0,)))
    assert any(f.kind == "timeout" for f in record.failures)


def test_the_home_must_be_fresh(tmp_path, candidate, short_fixture_dir):
    home = tmp_path / "home"
    home.mkdir()
    (home / "stale").write_text("x")
    with pytest.raises(ValueError):
        run_schedule(candidate, home, short_fixture_dir, Schedule(days=(0,)))
