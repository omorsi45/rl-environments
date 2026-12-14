"""Group 2: every delivery the oracle requires exists, with the right pids and revisions and the full
permitted row set (no over-suppression, no missing series)."""

import dataclasses
import json

import pytest

from corrupt import (drop, edit_json, export, first_delivery, outbox, rows_of, run_group, shared,
                     variant)
from verifier.groups import publication_completeness as group


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["deliveries"] == len(l6_expected.deliveries)
    assert result.checked["rows"] > 1000


def test_reference_a_passes_on_the_faulted_run(l6_expected, l6_faulted):
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]


def test_a_missing_delivery_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "supplier:S2", "supplier_demand")
    record = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: drop(s, outbox(d.recipient_id, d.pid), outbox(d.recipient_id, d.pid, "csv"),
                                         export(d.recipient_id, d.pid), export(d.recipient_id, d.pid, "csv")))
    result = run_group(group, l6_expected, record)
    assert "completeness.missing_delivery" in result.codes()
    assert any(f.where == d.pid for f in result.findings)


def test_a_missing_csv_or_export_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation", revision=1)
    csv_gone = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: drop(s, outbox("finance", d.pid, "csv")))
    assert "completeness.missing_csv" in run_group(group, l6_expected, csv_gone).codes()
    export_gone = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: drop(s, export("finance", d.pid)))
    assert "completeness.missing_export" in run_group(group, l6_expected, export_gone).codes()


def test_a_delivery_the_oracle_does_not_expect_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    ghost = "finance.finance_reconciliation.W99.r1"

    def add(snapshot):
        body = json.loads(snapshot.read(outbox("finance", d.pid))) if outbox("finance", d.pid) in snapshot.files else None
        if body:
            body["pid"], body["window_id"] = ghost, "W99"
            snapshot.put_file(outbox("finance", ghost), json.dumps(body).encode())

    record = variant(l6_clean, only_day=d.delivered_day, edit=add)
    assert "completeness.unexpected_delivery" in run_group(group, l6_expected, record).codes()


def test_an_over_suppressed_row_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "supplier:S1", "supplier_demand")
    gone = rows_of(d)[0]
    record = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: edit_json(
        s, outbox(d.recipient_id, d.pid), lambda b: b["rows"].pop(0)))
    result = run_group(group, l6_expected, record)
    assert "completeness.missing_row" in result.codes()
    assert any(gone["sku"] in f.message for f in result.findings)


def test_a_row_missing_from_the_csv_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    rel = outbox("finance", d.pid, "csv")

    def cut(snapshot):
        if rel in snapshot.files:
            lines = snapshot.read(rel).decode().splitlines()
            del lines[2]
            snapshot.put_file(rel, ("\n".join(lines) + "\n").encode())

    record = variant(l6_clean, from_day=d.delivered_day, edit=cut)
    assert "completeness.csv_missing_row" in run_group(group, l6_expected, record).codes()


def test_wrong_metadata_and_a_malformed_report_are_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "partner", "regional_performance")
    wrong = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: edit_json(
        s, outbox("partner", d.pid), lambda b: b.update(policy_version=b["policy_version"] + 1)))
    assert "completeness.metadata" in run_group(group, l6_expected, wrong).codes()
    broken = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: s.put_file(outbox("partner", d.pid), b"{not json") if outbox("partner", d.pid) in s.files else None)
    assert "completeness.malformed_report" in run_group(group, l6_expected, broken).codes()


def test_a_missing_section_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "operations", "fulfillment_summary")
    record = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: edit_json(
        s, outbox("operations", d.pid), lambda b: b["rows"].pop("support")))
    assert "completeness.malformed_report" in run_group(group, l6_expected, record).codes()


@pytest.mark.parametrize("what", ["series", "report", "revision"])
def test_the_observation_document_must_list_every_series(l6_expected, l6_clean, what):
    record = dataclasses.replace(l6_clean, observe=dict(l6_clean.observe),
                                 day_snapshots=[s.copy() for s in l6_clean.day_snapshots])
    doc = json.loads(record.observe["supplier:S1"].stdout)
    if what == "series":
        doc["series"].pop(0)
    elif what == "report":
        doc["reports"].pop(sorted(doc["reports"])[0])
    else:
        doc["series"][0]["latest_revision"] += 1
    record.observe["supplier:S1"] = dataclasses.replace(record.observe["supplier:S1"], stdout=json.dumps(doc))
    result = run_group(group, l6_expected, record)
    assert {"series": "completeness.observe_series", "report": "completeness.observe_report",
            "revision": "completeness.observe_series"}[what] in result.codes()
