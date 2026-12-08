"""The command line, driven the way the verifier drives it: one subprocess per command.

Failure modes: a command missing from the public surface, an unknown recipient that prints on stdout or
exits zero, a non-deterministic run (two identical schedules giving different files), a `jobs status` or
`pipeline validate` document that does not parse.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from conftest import REFERENCE_B

ROOT = REFERENCE_B.parent


def _cli(home: Path, *args, check=True):
    env = {k: v for k, v in os.environ.items() if k != "NORTHSTAR_FAULT"}
    env.update({"NORTHSTAR_HOME": str(home), "PYTHONPATH": str(REFERENCE_B)})
    done = subprocess.run([sys.executable, "-m", "northstar_b", *args], capture_output=True, text=True,
                          env=env, cwd="/tmp", stdin=subprocess.DEVNULL)
    if check:
        assert done.returncode == 0, (args, done.stderr)
    return done


def _world(tmp_path, source, name, days):
    home = tmp_path / name
    shutil.copytree(source, home / "fixture")
    _cli(home, "fixtures", "reset")
    for day in days:
        _cli(home, "scheduler", "run-day", str(day))
    return home


def test_every_public_command_runs_and_prints_json(tmp_path, l6_source):
    home = _world(tmp_path, l6_source, "w", range(9))
    for args in (("catalog", "list"), ("catalog", "describe", "orders"), ("lineage", "inspect", "supplier_demand"),
                 ("policy", "describe"), ("policy", "describe", "--day", "40"), ("reports", "list"),
                 ("reports", "generate", "finance", "W00"), ("jobs", "status"), ("pipeline", "validate"),
                 ("observe", "finance")):
        json.loads(_cli(home, *args).stdout)
    assert json.loads(_cli(home, "policy", "describe", "--day", "40").stdout)["version"] == 2
    jobs = json.loads(_cli(home, "jobs", "status").stdout)
    assert jobs["counts"]["complete"] == len(jobs["jobs"]) > 0
    assert json.loads(_cli(home, "pipeline", "validate").stdout)["passed"] is True


def test_a_manual_view_leaves_every_surface_alone(tmp_path, l6_source):
    home = _world(tmp_path, l6_source, "w", range(9))
    before = (home / "ledger" / "ledger.jsonl").read_bytes(), (home / "logs" / "platform.log").read_bytes()
    jobs_before = _cli(home, "jobs", "status").stdout
    _cli(home, "reports", "generate", "operations", "W00")
    assert ((home / "ledger" / "ledger.jsonl").read_bytes(), (home / "logs" / "platform.log").read_bytes()) == before
    assert _cli(home, "jobs", "status").stdout == jobs_before


def test_an_unknown_recipient_prints_nothing_and_fails(tmp_path, l6_source):
    home = _world(tmp_path, l6_source, "w", range(2))
    done = _cli(home, "observe", "no-such-recipient", check=False)
    assert done.returncode != 0 and done.stdout == "" and done.stderr.strip()
    assert "no-such-recipient" not in done.stderr


def test_a_replay_equals_day_by_day_runs_and_is_deterministic(tmp_path, l6_source):
    a = _world(tmp_path, l6_source, "a", range(15))
    b = tmp_path / "b"
    shutil.copytree(l6_source, b / "fixture")
    _cli(b, "fixtures", "reset")
    _cli(b, "events", "replay", "--to", "14")
    for tree in ("outbox", "cache", "shared"):
        files_a = {str(p.relative_to(a)): p.read_bytes() for p in (a / tree).rglob("*") if p.is_file()}
        files_b = {str(p.relative_to(b)): p.read_bytes() for p in (b / tree).rglob("*") if p.is_file()}
        assert files_a == files_b
    assert (a / "ledger" / "ledger.jsonl").read_bytes() == (b / "ledger" / "ledger.jsonl").read_bytes()
