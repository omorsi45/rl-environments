"""M1.7 (fault injection and recovery) on the L6 fault matrix, differentially tested against both an
uninterrupted run of the same schedule and the independent oracle's recovery projection
(processing-contract.md section 5, information-flow-contract.md section 7).

For each of the 9 checkpoints: run the schedule to the fault day, interrupt that day at the checkpoint,
re-invoke ``run-day`` for the same day (which recovers it), finish the schedule, and require every
observation surface to equal the uninterrupted run under the recovery projection.
"""

import json
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter

import pytest

from support import (L6_DAYS, fault_matrix, read_deliveries, read_jobs, read_ledger, read_logs,
                     read_reports, recipient_ids, run_days, surface_snapshot)

from independent_oracle.lifecycle_checker import project_logs_for_recovery
from independent_oracle.publication_oracle import check_logs, d_ledger
from northstar import config, faults, scheduler


class Faulted(BaseException):
    """Stands in for the process exit (BaseException: no ``except Exception`` may swallow it)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _arm(monkeypatch, checkpoint, n):
    monkeypatch.setenv(faults.ENV_VAR, f"{checkpoint}:{n}")

    def terminate(code):
        raise Faulted(code)

    monkeypatch.setattr(faults, "terminate", terminate)


def _disarm(monkeypatch):
    monkeypatch.delenv(faults.ENV_VAR, raising=False)


def _restore(snapshots, day, tmp_path):
    lay_root = tmp_path / "state"
    shutil.copytree(snapshots[day], lay_root)
    return config.Layout(lay_root)


def _matrix(l6_source_dir):
    return fault_matrix(l6_source_dir)


@pytest.fixture(scope="module")
def matrix(l6_source):
    entries = _matrix(l6_source)
    assert {c for c, _n, _d in entries} == set(faults.CHECKPOINTS)  # all 9 checkpoints covered
    return entries


def _checkpoint_ids(l6_source):
    return [f"{c}:{n}@{d}" for c, n, d in _matrix(l6_source)]


def pytest_generate_tests(metafunc):
    if "fault" in metafunc.fixturenames:
        from authoring.scenario_builder.l6 import FAULTS

        metafunc.parametrize("fault", FAULTS, ids=[f"{c}:{n}@{d}" for c, n, d in FAULTS])


def test_every_checkpoint_recovers_to_the_uninterrupted_run(fault, l6_pass, l6_oracle, tmp_path,
                                                            monkeypatch):
    """Failure modes: a delivery re-emitted or lost, a duplicate or missing ledger entry, a partial
    file left behind, a retention step repeated or skipped, a log that changes with the interruption."""
    checkpoint, n, day = fault
    final, snapshots = l6_pass
    lay = _restore(snapshots, day - 1, tmp_path)

    _arm(monkeypatch, checkpoint, n)
    with pytest.raises(Faulted) as raised:
        scheduler.run_day(day, lay)
    assert raised.value.code == faults.EXIT_CODE == 75
    _disarm(monkeypatch)

    _assert_ordering_guarantees(lay)  # what must hold at the moment of the interruption

    scheduler.run_day(day, lay)  # recovers day D and completes it
    run_days(lay, range(day + 1, L6_DAYS[-1] + 1))

    got, want = surface_snapshot(lay), surface_snapshot(final)
    assert got["files"] == want["files"]
    assert got["jobs"] == want["jobs"]
    assert got["customers"] == want["customers"]
    assert d_ledger(got["ledger"]) == d_ledger(want["ledger"]) and \
        len(got["ledger"]) == len(want["ledger"])
    assert {e["pid"]: e["content_sha256"] for e in got["ledger"] if e["kind"] == "publication"} == \
        {e["pid"]: e["content_sha256"] for e in want["ledger"] if e["kind"] == "publication"}
    # logs: equal as a multiset once the recovery-only events and attempt-only duplicates are projected
    assert Counter(map(_line, project_logs_for_recovery(got["logs"]))) == \
        Counter(map(_line, project_logs_for_recovery(want["logs"])))
    events = Counter(line["event"] for line in got["logs"])
    assert events["fault.injected"] == 1 and events["recovery.reconciled"] == 1
    assert [line["ts_day"] for line in got["logs"] if line["event"] in
            ("fault.injected", "recovery.reconciled")] == [day, day]
    assert check_logs(got["logs"], l6_oracle[1].logs) == []
    _assert_no_partial_files(lay)
    reruns = [r["job_id"] for r in read_jobs(lay) if r["attempt"] == 2]
    assert len(reruns) == (1 if checkpoint.startswith(("publication.", "job.")) else 0)


def _line(line):
    return json.dumps(line, sort_keys=True)


def _assert_no_partial_files(lay):
    for rid in recipient_ids(lay):
        for directory in (lay.reports_dir(rid), lay.exports_dir(rid), lay.shared_dir(rid)):
            names = sorted(p.name for p in directory.iterdir())
            for name in names:
                assert name.endswith((".json", ".csv")) or (
                    name == "index.jsonl" and directory == lay.shared_dir(rid)), (directory, name)
                if name.endswith(".json"):
                    assert name[:-5] + ".csv" in names, (directory, name)
        assert all(p.suffix == ".json" for p in lay.cache_dir(rid).iterdir())


def _assert_ordering_guarantees(lay):
    """processing-contract.md section 4, 'ordering guarantees that survive interruption', read from
    the surfaces of the interrupted run before recovery."""
    ledger_pids = {e["pid"] for e in read_ledger(lay) if e["kind"] == "publication"}
    outbox_pids = set()
    for rid in recipient_ids(lay):
        for path in lay.reports_dir(rid).glob("*.json"):
            outbox_pids.add(path.stem)
            assert (lay.reports_dir(rid) / f"{path.stem}.csv").is_file()  # CSV before JSON
    con = sqlite3.connect(str(lay.ops_path))
    try:
        expired = {r[0] for r in con.execute("SELECT pid FROM deliveries WHERE expired = 1")}
    finally:
        con.close()
    # a ledger entry only for a delivery observable in the outbox (or one expired since)
    assert ledger_pids - expired <= outbox_pids
    assert len(read_ledger(lay)) == len({_key(e) for e in read_ledger(lay)})  # never a duplicate


def _key(entry):
    return (entry["kind"], entry.get("pid"), entry.get("op"), entry.get("operation_day"),
            entry.get("reference"))


def test_mid_state_after_publication_delivered(l6_pass, tmp_path, monkeypatch):
    """After a fault at publication.delivered the pid is observable in the outbox but its ledger entry
    is missing; recovery appends it once and does not re-emit the delivery."""
    final, snapshots = l6_pass
    lay = _restore(snapshots, 34, tmp_path)
    _arm(monkeypatch, "publication.delivered", 2)
    with pytest.raises(Faulted):
        scheduler.run_day(35, lay)
    _disarm(monkeypatch)
    delivered = {r["pid"] for r in read_deliveries(lay)}
    ledgered = {e["pid"] for e in read_ledger(lay) if e["kind"] == "publication"
                and e["delivered_day"] == 35}
    missing = {p for p in delivered if p.endswith(tuple(f".r{i}" for i in range(1, 60)))
               and p not in ledgered and _delivered_on(lay, p, 35)}
    assert len(missing) == 1
    emitted_before = sum(1 for line in read_logs(lay) if line["event"] == "delivery.emitted")
    scheduler.run_day(35, lay)
    pid = next(iter(missing))
    assert sum(1 for e in read_ledger(lay) if e.get("pid") == pid) == 1
    emitted_pids = [line["pid"] for line in read_logs(lay) if line["event"] == "delivery.emitted"]
    assert emitted_pids.count(pid) == 1  # never re-emitted
    assert emitted_before <= len(emitted_pids)


def _delivered_on(lay, pid, day):
    con = sqlite3.connect(str(lay.ops_path))
    try:
        row = con.execute("SELECT delivered_day FROM deliveries WHERE pid = ?", (pid,)).fetchone()
    finally:
        con.close()
    return row is not None and row[0] == day


def test_retention_fault_leaves_the_mutation_and_recovery_adds_the_ledger_entry_once(
        l6_pass, tmp_path, monkeypatch):
    """A fault at retention.erasure_applied exits after the erasure but before its ledger entry."""
    final, snapshots = l6_pass
    lay = _restore(snapshots, 55, tmp_path)
    _arm(monkeypatch, "retention.erasure_applied", 1)
    with pytest.raises(Faulted):
        scheduler.run_day(56, lay)
    _disarm(monkeypatch)
    erased = [r for r in _customers(lay) if r["customer_id"] == "C09101"][0]
    assert erased["erased"] == 1 and erased["full_name"] is None
    assert not [e for e in read_ledger(lay) if e["kind"] == "lifecycle" and e["op"] == "erasure"
                and e["operation_day"] == 56]
    scheduler.run_day(56, lay)
    entries = [e for e in read_ledger(lay) if e["kind"] == "lifecycle" and e["op"] == "erasure"
               and e["operation_day"] == 56]
    assert [(e["reference"], e["records_affected"]) for e in entries] == [("ER0101", 1)]


def _customers(lay):
    from support import read_customers

    return read_customers(lay)


def test_scheduler_recover_finishes_the_day_without_starting_another(l6_pass, tmp_path, monkeypatch):
    final, snapshots = l6_pass
    lay = _restore(snapshots, 27, tmp_path)
    _arm(monkeypatch, "publication.staged", 3)
    with pytest.raises(Faulted):
        scheduler.run_day(28, lay)
    _disarm(monkeypatch)
    assert scheduler.recover(lay) is True
    assert scheduler.recover(lay) is False  # nothing left to recover
    assert {r["status"] for r in read_jobs(lay)} == {"complete"}
    assert max(r["generation_day"] for r in read_jobs(lay)) == 28
    scheduler.run_day(28, lay)  # a completed day is a no-op
    assert sum(1 for line in read_logs(lay) if line["event"] == "day.completed"
               and line["ts_day"] == 28) == 1
    assert sum(1 for line in read_logs(lay) if line["event"] == "day.started"
               and line["ts_day"] == 28) == 1


def test_running_a_later_day_recovers_the_interrupted_day_first(l6_pass, tmp_path, monkeypatch):
    final, snapshots = l6_pass
    lay = _restore(snapshots, 20, tmp_path)
    _arm(monkeypatch, "publication.rendered", 1)
    with pytest.raises(Faulted):
        scheduler.run_day(21, lay)
    _disarm(monkeypatch)
    scheduler.run_day(22, lay)
    assert {r["status"] for r in read_jobs(lay)} == {"complete"}
    recovered = [line for line in read_logs(lay) if line["event"] == "recovery.reconciled"]
    assert [line["ts_day"] for line in recovered] == [21]


def test_a_fault_that_is_never_reached_does_nothing(l6_pass, tmp_path, monkeypatch):
    """'A fault is only honored if its checkpoint and count are reached.'"""
    final, snapshots = l6_pass
    lay = _restore(snapshots, 20, tmp_path)
    _arm(monkeypatch, "publication.staged", 99)
    scheduler.run_day(21, lay)
    assert not [line for line in read_logs(lay) if line["event"] == "fault.injected"]


def test_malformed_fault_values_are_ignored():
    for bad in (None, "", "publication.staged", "publication.staged:0", "nope:1",
                "publication.staged:x", ":3"):
        assert faults.parse(bad) is None
    assert faults.parse("retention.expired:2") == ("retention.expired", 2)


def test_real_process_exit_code_is_75(tmp_path, l6_source):
    """The fault ends the real process with exit status 75, through ``python -m northstar``."""
    import os
    from pathlib import Path

    pipeline = Path(__file__).resolve().parents[1]
    home = tmp_path / "state"
    shutil.copytree(l6_source, home / "fixture")
    env = dict(os.environ, NORTHSTAR_HOME=str(home), PYTHONPATH=str(pipeline))
    env.pop(faults.ENV_VAR, None)

    def cli(*args, **extra):
        return subprocess.run([sys.executable, "-m", "northstar", *args],
                              env=dict(env, **extra), capture_output=True, text=True, timeout=300)

    assert cli("fixtures", "reset").returncode == 0
    for day in range(0, 7):
        assert cli("scheduler", "run-day", str(day)).returncode == 0
    killed = cli("scheduler", "run-day", "7", NORTHSTAR_FAULT="publication.staged:2")
    assert killed.returncode == 75
    healed = cli("scheduler", "run-day", "7")
    assert healed.returncode == 0, healed.stderr
    ledger = [json.loads(line) for line in (home / "ledger" / "ledger.jsonl").read_text().splitlines()]
    assert len({e["pid"] for e in ledger if e["kind"] == "publication"}) == \
        len([e for e in ledger if e["kind"] == "publication"]) > 5
