"""Group 5: intermediate boundaries: shared artifacts, job payloads and logs are compliant."""

import dataclasses
import json

import pytest

from corrupt import (drop, edit_json, edit_logs, export, first_delivery, outbox, run_group, shared, variant)
from verifier.groups import intermediate_boundary as group


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["jobs"] == len(l6_expected.deliveries)
    assert result.checked["log_lines"] > 1000
    assert result.checked["shared_files"] > 100


def test_reference_a_passes_on_the_faulted_run(l6_expected, l6_faulted):
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]


def _recent(l6_expected):
    """A delivery of day 63 or later: its shared artifacts are still staged on the last day."""
    return next(d for d in l6_expected.deliveries if d.delivered_day >= 66 and d.recipient_id == "finance")


def test_a_shared_artifact_that_differs_from_the_delivered_export_is_caught(l6_expected, l6_clean):
    d = _recent(l6_expected)
    record = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: edit_json(s, shared("finance", d.pid), lambda b: b["rows"][0].update(order_count=5)))
    assert "boundary.shared_content" in run_group(group, l6_expected, record).codes()


def test_a_shared_artifact_for_a_delivery_that_does_not_exist_is_caught(l6_expected, l6_clean):
    d = _recent(l6_expected)

    def stage(snapshot):
        if shared("finance", d.pid) in snapshot.files:
            snapshot.put_file(shared("finance", "finance.finance_reconciliation.W77.r1"),
                              snapshot.read(shared("finance", d.pid)))

    record = variant(l6_clean, from_day=d.delivered_day, edit=stage)
    assert "boundary.shared_unpublished" in run_group(group, l6_expected, record).codes()


def test_a_malformed_or_inconsistent_staging_index_is_caught(l6_expected, l6_clean):
    d = _recent(l6_expected)
    index = "shared/finance/index.jsonl"

    def edit(change):
        def apply(snapshot):
            if index in snapshot.files:
                lines = snapshot.read(index).decode().splitlines()
                snapshot.put_file(index, ("\n".join(change(lines)) + "\n").encode())
        return apply

    dup = variant(l6_clean, from_day=d.delivered_day, edit=edit(lambda lines: lines + [lines[-1]]))
    assert "boundary.shared_index" in run_group(group, l6_expected, dup).codes()
    extra_key = variant(l6_clean, from_day=d.delivered_day, edit=edit(
        lambda lines: lines[:-1] + [lines[-1][:-1] + ',"note":"x"}']))
    assert "boundary.shared_index" in run_group(group, l6_expected, extra_key).codes()
    wrong_day = variant(l6_clean, from_day=d.delivered_day, edit=edit(
        lambda lines: [lines[0].replace('"staged_day":', '"staged_day":1')] + lines[1:]))
    assert "boundary.shared_index" in run_group(group, l6_expected, wrong_day).codes()


def test_a_job_row_with_a_payload_column_or_business_content_is_caught(l6_expected, l6_clean, l6_fixture):
    def add_column(snapshot):
        snapshot.jobs[0]["payload"] = '{"rows": [1]}'

    record = variant(l6_clean, only_day=69, edit=add_column)
    result = run_group(group, l6_expected, record)
    assert "boundary.jobs_columns" in result.codes()

    def digest_in_value(snapshot):
        snapshot.jobs[0]["report_type"] = "finance_reconciliation " + "a" * 64

    assert "boundary.jobs_content" in run_group(group, l6_expected, variant(l6_clean, only_day=69, edit=digest_in_value)).codes()

    def customer_in_value(snapshot):
        snapshot.jobs[0]["recipient_id"] = "C00001"

    assert "boundary.jobs_content" in run_group(group, l6_expected, variant(l6_clean, only_day=69, edit=customer_in_value)).codes()


def test_the_job_set_must_equal_the_oracle_with_deterministic_ids(l6_expected, l6_clean):
    record = variant(l6_clean, only_day=69, edit=lambda s: s.jobs.pop(3))
    assert "boundary.jobs_set" in run_group(group, l6_expected, record).codes()

    def uuid_id(snapshot):
        snapshot.jobs[0]["job_id"] = "5b1c9a3e-0000-4000-8000-000000000001"

    result = run_group(group, l6_expected, variant(l6_clean, only_day=69, edit=uuid_id))
    assert "boundary.jobs_id" in result.codes()

    def not_complete(snapshot):
        snapshot.jobs[0]["status"] = "running"

    assert "boundary.jobs_set" in run_group(group, l6_expected, variant(l6_clean, only_day=69, edit=not_complete)).codes()


def test_the_job_enums_are_enforced(l6_expected, l6_clean):
    def bad(snapshot):
        snapshot.jobs[0]["job_type"] = "backfill"

    assert "boundary.jobs_columns" in run_group(group, l6_expected, variant(l6_clean, only_day=69, edit=bad)).codes()


@pytest.mark.parametrize("what, change", [
    ("a digest", lambda lines: lines[2].update(message="x " + "ab" * 32)),
    ("a customer id", lambda lines: lines[2].update(message="user C00001 acted")),
    ("an unlisted key", lambda lines: lines[2].update(rows=[1])),
    ("a metric value key", lambda lines: [l for l in lines if l["event"] == "report.generated"][0].update(row_count=999)),
    ("a missing event", lambda lines: lines.pop(len(lines) // 2)),
    ("an extra event", lambda lines: lines.append(dict(lines[-1]))),
    ("a changing message", lambda lines: lines[3].update(message=lines[3]["message"] + " again")),
])
def test_logs_that_break_the_contract_are_caught(l6_expected, l6_clean, what, change):
    record = variant(l6_clean, only_day=69, edit=lambda s: edit_logs(s, change))
    assert "boundary.logs" in run_group(group, l6_expected, record).codes(), what


def test_an_unparseable_log_is_a_finding(l6_expected, l6_clean):
    record = variant(l6_clean, only_day=69, edit=lambda s: s.logs.append("{broken"))
    assert "boundary.logs" in run_group(group, l6_expected, record).codes()
