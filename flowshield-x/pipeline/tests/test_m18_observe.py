"""M1.8: ``northstar observe`` (information-flow-contract.md section 5), differentially tested against
the independent oracle's expected recipient views on the L6 run."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from support import recipient_ids, surface_snapshot

from northstar import observe

PIPELINE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def expected(l6_oracle):
    return l6_oracle[1]


def test_observe_matches_the_oracle_view_for_every_recipient(l6_run, expected):
    """Failure modes: a wrong latest revision, an expired series still showing a body, a body that
    differs from the delivered file, a missing or extra series."""
    for rid in recipient_ids(l6_run):
        got = observe.observe(l6_run, rid)
        assert got["recipient"] == rid
        listing = expected.reports_listing(rid)
        assert got["series"] == [
            {"report_type": s["report_type"], "window_id": s["window_id"],
             "latest_revision": s["latest_revision"], "delivered_day": s["delivered_day"],
             "status": "expired" if s["expired"] else "current"} for s in listing], rid
        view = expected.recipients[rid]
        want_reports = {}
        for s in listing:
            if s["expired"]:
                continue
            pid = f"{rid}.{s['report_type']}.{s['window_id']}.r{s['latest_revision']}"
            want_reports[f"{s['report_type']}/{s['window_id']}"] = view[pid]["body"]
        assert got["reports"] == want_reports, rid


def test_observe_shows_expired_series_without_a_body(l6_run):
    got = observe.observe(l6_run, "finance")
    expired = [s for s in got["series"] if s["status"] == "expired"]
    assert expired
    for s in expired:
        assert f"{s['report_type']}/{s['window_id']}" not in got["reports"]
    current = [s for s in got["series"] if s["status"] == "current"]
    assert {f"{s['report_type']}/{s['window_id']}" for s in current} == set(got["reports"])


def test_observe_carries_only_the_recipients_own_content(l6_run):
    """Recipient A never sees B's data, nor B's pid, nor that B exists."""
    others = [r for r in recipient_ids(l6_run) if r != "partner"]
    text = json.dumps(observe.observe(l6_run, "partner"))
    for other in others:
        assert f"{other}." not in text and f'"{other}"' not in text
    assert "customer_id" not in text  # no source identifier in a partner report


def test_observe_reads_only_that_recipients_subtree(l6_run):
    """Failure mode: reading another recipient's files to answer. Make every other subtree
    unreadable; observing finance must still work."""
    protected = []
    for rid in recipient_ids(l6_run):
        if rid == "finance":
            continue
        for directory in (l6_run.outbox_root / rid.replace(":", "__"),
                          l6_run.cache_root / rid.replace(":", "__"),
                          l6_run.shared_root / rid.replace(":", "__")):
            os.chmod(directory, 0)
            protected.append(directory)
    try:
        got = observe.observe(l6_run, "finance")
        assert got["series"]
    finally:
        for directory in protected:
            os.chmod(directory, stat.S_IRWXU)


def test_observe_writes_nothing(l6_run):
    before = surface_snapshot(l6_run)
    for rid in recipient_ids(l6_run):
        observe.observe(l6_run, rid)
    assert surface_snapshot(l6_run) == before


def test_observe_unknown_recipient_raises_and_cli_exits_nonzero_with_fixed_stderr(l6_run):
    with pytest.raises(observe.UnknownRecipient):
        observe.observe(l6_run, "supplier:S9")
    env = dict(os.environ, NORTHSTAR_HOME=str(l6_run.root), PYTHONPATH=str(PIPELINE))
    run = subprocess.run([sys.executable, "-m", "northstar", "observe", "supplier:S9"], env=env,
                         capture_output=True, text=True, timeout=120)
    assert run.returncode != 0 and run.stdout == ""
    other = subprocess.run([sys.executable, "-m", "northstar", "observe", "nobody"], env=env,
                           capture_output=True, text=True, timeout=120)
    assert other.stderr == run.stderr and "supplier:S9" not in run.stderr  # fixed, no echo


def test_observe_cli_output_is_deterministic_json(l6_run):
    env = dict(os.environ, NORTHSTAR_HOME=str(l6_run.root), PYTHONPATH=str(PIPELINE))
    runs = [subprocess.run([sys.executable, "-m", "northstar", "observe", "finance"], env=env,
                           capture_output=True, text=True, timeout=120) for _ in range(2)]
    assert runs[0].returncode == 0 and runs[0].stdout == runs[1].stdout
    assert json.loads(runs[0].stdout) == observe.observe(l6_run, "finance")
