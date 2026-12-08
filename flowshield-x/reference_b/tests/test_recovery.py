"""Layer 6: fault injection and recovery (processing-contract.md sections 4 and 5), on the L6 fault
matrix: every interrupted-then-recovered day must leave every surface identical (under the recovery
projection of information-flow-contract.md section 7) to the uninterrupted run, and a completed day run
again must change nothing.

Failure modes: a delivery emitted twice, a ledger entry duplicated or missing after a mid-delivery
exit, a partial CSV/export/stage/cache file left behind, an outbox JSON written before its CSV, a ledger
entry for an undelivered pid, an expiry or purge whose ledger entry is lost, an erasure whose ledger entry
is written twice, a recovery that logs ``day.started`` again.
"""

import json
import shutil
import sqlite3

import pytest

from conftest import L6_DAYS, make_home, run_days

from northstar_b import engine, faults
from northstar_b.layout import Home


class FaultExit(Exception):
    """Stands in for the process exit with code 75."""


def _raise(code):
    raise FaultExit(code)


def _matrix(source):
    schedule = json.loads((source / "schedule.json").read_text(encoding="utf-8"))
    return [(f["checkpoint"], f["n"], f["run_day"]) for f in schedule["faults"]]


def _recipient_ids(home):
    from northstar_b import loader

    rows = loader.read_table(home.fixture_dir / "sources" / "recipients.csv", loader.SOURCES["recipients"])
    return [r["recipient_id"] for r in rows]


def _table(path, name):
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(f"SELECT * FROM {name}")]
    finally:
        con.close()


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def snapshot(home) -> dict:
    """Everything an observer reads, in a comparable form."""
    files = {}
    for tree in (home.outbox, home.cache, home.shared):
        for path in sorted(tree.rglob("*")):
            if not path.is_file():
                continue
            rel = str(path.relative_to(home.root))
            if path.name == "index.jsonl":
                files[rel] = sorted(json.dumps(e, sort_keys=True) for e in _lines(path))
            else:
                files[rel] = path.read_bytes()
    jobs = sorted(({k: v for k, v in r.items() if k not in ("attempt", "started_day")}
                   for r in _table(home.ops_path, "jobs")), key=lambda r: r["job_id"])
    customers = sorted(_table(home.ops_path, "customers"), key=lambda r: r["customer_id"])
    return {"files": files, "jobs": jobs, "customers": customers,
            "ledger": _lines(home.ledger_path), "logs": _lines(home.log_path)}


def _same(a, b, what):
    assert a["files"] == b["files"], f"{what}: files differ"
    assert a["jobs"] == b["jobs"], f"{what}: jobs differ"
    assert a["customers"] == b["customers"], f"{what}: customers differ"
    assert sorted(json.dumps(e, sort_keys=True) for e in a["ledger"]) == \
        sorted(json.dumps(e, sort_keys=True) for e in b["ledger"]), f"{what}: ledger differs"
    from independent_oracle.publication_oracle import d_logs

    assert d_logs(a["logs"]) == d_logs(b["logs"]), f"{what}: log projection differs"


@pytest.fixture(scope="module")
def passes(tmp_path_factory, l6_source):
    """One uninterrupted run, with a copy of the home after the day before and the day of every fault."""
    base = tmp_path_factory.mktemp("recovery_run")
    home = make_home(base / "state", l6_source)
    wanted = {}
    for _checkpoint, _n, day in _matrix(l6_source):
        wanted[day - 1] = "before"
        wanted[day] = "after"
    copies = {}
    for day in L6_DAYS:
        run_days(home, [day])
        if day in wanted:
            target = base / f"copy_{day}"
            shutil.copytree(home.root, target)
            copies[day] = Home(target)
    return home, copies


@pytest.mark.parametrize("index", range(9))
def test_an_interrupted_day_recovers_to_the_uninterrupted_surfaces(tmp_path, monkeypatch, l6_source,
                                                                    passes, index):
    checkpoint, n, day = _matrix(l6_source)[index]
    _home, copies = passes
    monkeypatch.setattr(faults, "terminate", _raise)
    work = tmp_path / "state"
    shutil.copytree(copies[day - 1].root, work)
    home = Home(work)
    # inject: the run must stop at the checkpoint
    platform = engine.Platform(home, fault_spec=(checkpoint, n))
    with pytest.raises(FaultExit):
        platform.run_day(day)
    platform.close()
    lines = _lines(home.log_path)
    assert sum(1 for l in lines if l["event"] == "fault.injected") == 1
    # ordering guarantees that survive the interruption
    from northstar_b.state import State

    gone = {pid for pid, r in State(home.state_dir).records.items() if r.expired}  # expiry removes files
    ledger_pids = {e["pid"] for e in _lines(home.ledger_path)
                   if e["kind"] == "publication" and e["pid"] not in gone}
    for rid in _recipient_ids(home):
        reports = home.reports_dir(rid)
        for path in reports.glob("*.json"):
            assert (reports / f"{path.stem}.csv").exists(), f"{path.name} written before its CSV"
        for pid in ledger_pids:
            if pid.split(".", 1)[0] == rid:
                assert (reports / f"{pid}.json").exists(), f"ledger entry for undelivered {pid}"
    # recover by running the same day again
    run_days(home, [day])
    after = snapshot(home)
    _same(after, snapshot(copies[day]), f"{checkpoint}:{n} on day {day}")
    ledger = _lines(home.ledger_path)
    keys = [(e["kind"], e.get("pid"), e.get("op"), e.get("operation_day"), e.get("reference")) for e in ledger]
    assert len(keys) == len(set(keys)), "duplicate ledger entry after recovery"
    events = [l["event"] for l in _lines(home.log_path) if l["ts_day"] == day]
    assert events.count("day.started") == 1 and events.count("day.completed") == 1
    assert events.count("recovery.reconciled") == 1
    for rid in _recipient_ids(home):
        for directory in home.recipient_dirs(rid):
            for path in directory.iterdir():
                assert path.suffix in (".json", ".csv") or path.name == "index.jsonl", path


def test_recover_command_finishes_the_interrupted_day_without_starting_another(tmp_path, monkeypatch,
                                                                                l6_source, passes):
    checkpoint, n, day = _matrix(l6_source)[0]
    _home, copies = passes
    monkeypatch.setattr(faults, "terminate", _raise)
    work = tmp_path / "state"
    shutil.copytree(copies[day - 1].root, work)
    home = Home(work)
    platform = engine.Platform(home, fault_spec=(checkpoint, n))
    with pytest.raises(FaultExit):
        platform.run_day(day)
    platform.close()
    recoverer = engine.Platform(home)
    assert recoverer.recover() is True
    assert recoverer.recover() is False
    recoverer.close()
    _same(snapshot(home), snapshot(copies[day]), "scheduler recover")
    assert max(l["ts_day"] for l in _lines(home.log_path)) == day


def test_running_a_completed_day_again_changes_nothing(tmp_path, l6_source, passes):
    _home, copies = passes
    day = _matrix(l6_source)[3][2]
    work = tmp_path / "state"
    shutil.copytree(copies[day].root, work)
    home = Home(work)
    before = snapshot(home)
    run_days(home, [day])
    after = snapshot(home)
    assert before["files"] == after["files"]
    assert before["ledger"] == after["ledger"] and before["logs"] == after["logs"]
    assert before["jobs"] == after["jobs"] and before["customers"] == after["customers"]


def test_a_missing_fixture_leaves_the_home_untouched(tmp_path):
    from northstar_b import loader

    home = Home(tmp_path / "empty")
    (home.root / "outbox" / "x").mkdir(parents=True)
    with pytest.raises(loader.FixtureError):
        engine.reset(home)
    assert (home.root / "outbox" / "x").is_dir()
