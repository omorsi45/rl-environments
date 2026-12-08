"""M1.5 (scheduler, jobs, scheduler-decided revisions), differentially tested against the independent
oracle's publication history on the L6 flagship scenario."""

import json

import pytest

from support import L6_DAYS, make_world, read_deliveries, read_jobs, run_days

from independent_oracle.lifecycle_checker import project_jobs_for_recovery
from northstar import scheduler


def _metric_recipient(recipient_id):
    """Operations (follow-up tiers change with erasure) and audit (lifecycle rows) depend on the
    retention run, which M1.6 adds and its tests cover; the other recipients depend on the scheduler
    alone."""
    return recipient_id not in ("operations", "audit")


def test_job_set_matches_oracle_history(l6_run, l6_oracle):
    """Failure mode: a wrong enqueue order, a missing or extra revision job, a wrong job id."""
    _, expected = l6_oracle
    rows = [r for r in read_jobs(l6_run) if _metric_recipient(r["recipient_id"])]
    want = [_job_row(d) for d in expected.deliveries if _metric_recipient(d.recipient_id)]
    assert len(rows) == len(want) > 100
    # job ids count every recipient's jobs of the day, so they shift while operations differs
    # (until M1.6): compare the jobs by what they are, the ids are checked in full by test_m16
    assert _without_id(project_jobs_for_recovery(rows)) == _without_id(project_jobs_for_recovery(want))
    assert all(r["status"] == "complete" for r in rows)
    assert all(r["completed_day"] == r["generation_day"] == r["enqueued_day"] for r in rows)


def _without_id(projected):
    return {row[1:] for row in projected}


def _job_row(d):
    return {"job_id": d.job_id, "job_type": d.job_type, "recipient_id": d.recipient_id,
            "report_type": d.report_type, "window_id": d.window_id, "revision": d.revision,
            "generation_day": d.delivered_day, "enqueued_day": d.delivered_day, "status": "complete"}


def test_deliveries_match_oracle_history(l6_run, l6_oracle):
    """Failure mode: right jobs but wrong pid, revision, delivered day, policy version or content."""
    _, expected = l6_oracle
    got = {r["pid"]: r for r in read_deliveries(l6_run) if _metric_recipient(r["recipient_id"])}
    want = {d.pid: d for d in expected.deliveries if _metric_recipient(d.recipient_id)}
    assert set(got) == set(want)
    for pid, d in want.items():
        r = got[pid]
        assert (r["revision"], r["delivered_day"], r["policy_version"], r["content_sha256"],
                r["row_count"], r["suppressed_row_count"]) == (
            d.revision, d.delivered_day, d.policy_version, d.content_sha256, d.row_count,
            d.suppressed_row_count), pid
        assert json.loads(r["rows_json"]) == d.published_rows, pid


def test_job_ids_are_generation_day_and_zero_based_enqueue_position(l6_run):
    by_day = {}
    for row in read_jobs(l6_run):
        day, seq = row["job_id"].split(".")
        assert int(day) == row["generation_day"]
        by_day.setdefault(int(day), []).append(int(seq))
    for day, seqs in by_day.items():
        assert sorted(seqs) == list(range(len(seqs))), day


def test_a_fully_masked_change_enqueues_nothing(l6_run, l6_oracle):
    """D23: on day 60 (supplier S1 W00) and day 61 (partner W01) a raw table changes but every changed
    cell is suppressed, so the series gets no job; the unrelated finance series next to it does."""
    jobs = read_jobs(l6_run)

    def series_jobs(recipient, report_type, window, day):
        return [j for j in jobs if (j["recipient_id"], j["report_type"], j["window_id"],
                                    j["generation_day"]) == (recipient, report_type, window, day)]

    assert series_jobs("supplier:S1", "supplier_demand", "W00", 60) == []
    assert series_jobs("partner", "regional_performance", "W01", 61) == []
    assert series_jobs("finance", "finance_reconciliation", "W00", 60)
    assert series_jobs("finance", "finance_reconciliation", "W01", 61)


def test_replaying_a_completed_day_is_a_noop(tmp_path, l6_source):
    """Failure mode: re-running a day duplicates jobs and deliveries."""
    lay = make_world(tmp_path / "state", l6_source)
    run_days(lay, range(0, 15))
    before = (read_jobs(lay), read_deliveries(lay))
    scheduler.run_day(14, lay)
    assert (read_jobs(lay), read_deliveries(lay)) == before


def test_days_must_advance(tmp_path, l6_source):
    lay = make_world(tmp_path / "state", l6_source)
    run_days(lay, (0, 1, 2, 4, 5))
    with pytest.raises(scheduler.SchedulerError):
        scheduler.run_day(3, lay)  # never run, and earlier than the last completed day
