"""M1.5: ``scheduler run-day`` through the real entry point, ``python -m northstar``."""

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from northstar import config, fixtures

PIPELINE = Path(__file__).resolve().parents[1]


def _northstar(home, *args, fault=None):
    env = dict(os.environ, NORTHSTAR_HOME=str(home), PYTHONPATH=str(PIPELINE))
    env.pop("NORTHSTAR_FAULT", None)
    if fault:
        env["NORTHSTAR_FAULT"] = fault
    return subprocess.run([sys.executable, "-m", "northstar", *args], env=env, capture_output=True,
                          text=True, timeout=300)


def test_run_day_through_python_dash_m(tmp_path, l6_source):
    """Failure mode: the module has no ``__main__`` (the verifier drives the CLI exactly this way)."""
    home = tmp_path / "state"
    shutil.copytree(l6_source, home / "fixture")
    assert _northstar(home, "fixtures", "reset").returncode == 0
    for day in range(0, 8):
        done = _northstar(home, "scheduler", "run-day", str(day))
        assert done.returncode == 0, done.stderr
    con = sqlite3.connect(str(home / "ops.db"))
    try:
        jobs = con.execute(
            "SELECT job_id, job_type, report_type, window_id, status FROM jobs ORDER BY job_id"
        ).fetchall()
    finally:
        con.close()
    assert jobs and all(j[1] == "publish" and j[3] == "W00" and j[4] == "complete" for j in jobs)
    assert {j[0].split(".")[0] for j in jobs} == {"7"}


def test_a_bad_day_is_a_usage_error(tmp_path, l6_source):
    home = tmp_path / "state"
    shutil.copytree(l6_source, home / "fixture")
    _northstar(home, "fixtures", "reset")
    bad = _northstar(home, "scheduler", "run-day", "notaday")
    assert bad.returncode != 0 and bad.stdout == ""
