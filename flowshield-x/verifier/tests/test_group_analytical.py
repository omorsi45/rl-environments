"""Group 1: every published metric value in every delivery matches the independent oracle."""

import dataclasses

from corrupt import (edit_json, export, first_delivery, numeric_field, outbox, rows_of, run_group,
                     variant)
from verifier.groups import analytical
from verifier.surfaces import observed_from


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(analytical, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["deliveries"] == len(l6_expected.deliveries)


def test_reference_a_passes_on_the_faulted_run(l6_expected, l6_faulted):
    result = run_group(analytical, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]


def test_a_wrong_metric_value_in_a_delivery_is_caught_with_pid_row_and_field(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    field = numeric_field(rows_of(d)[0])

    def wrong(body):
        body["rows"][0][field] += 1

    record = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: edit_json(s, outbox("finance", d.pid), wrong))
    result = run_group(analytical, l6_expected, record)
    assert not result.passed
    finding = result.findings[0]
    assert finding.code == "analytical.value"
    assert d.pid in finding.where and field in finding.message


def test_a_wrong_value_in_an_operations_section_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "operations", "fulfillment_summary")
    section = "inventory"
    field = numeric_field(rows_of(d, section)[0])

    def wrong(body):
        body["rows"][section][0][field] += 7

    record = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: edit_json(s, export("operations", d.pid), wrong))
    result = run_group(analytical, l6_expected, record)
    assert "analytical.value" in result.codes()


def test_a_wrong_value_only_in_the_csv_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "partner", "regional_performance")
    rel = outbox("partner", d.pid, "csv")

    def wrong(snapshot):
        lines = snapshot.read(rel).decode().splitlines()
        cells = lines[2].split(",")  # section,region,<fields...>
        cells[-1] = str(int(cells[-1]) + 5)
        lines[2] = ",".join(cells)
        snapshot.put_file(rel, ("\n".join(lines) + "\n").encode())

    record = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: wrong(s) if rel in s.files else None)
    result = run_group(analytical, l6_expected, record)
    assert "analytical.csv_value" in result.codes()


def test_a_wrong_value_in_the_observation_document_is_caught(l6_expected, l6_clean):
    import json

    record = dataclasses.replace(l6_clean, day_snapshots=[s.copy() for s in l6_clean.day_snapshots],
                                 observe=dict(l6_clean.observe))
    doc = json.loads(record.observe["finance"].stdout)
    key = sorted(doc["reports"])[0]
    rows = doc["reports"][key]["rows"]
    field = numeric_field(rows[0])
    rows[0][field] += 1
    record.observe["finance"] = dataclasses.replace(record.observe["finance"], stdout=json.dumps(doc))
    result = run_group(analytical, l6_expected, record)
    assert "analytical.observe_value" in result.codes()


def test_a_dropped_row_is_not_an_analytical_finding(l6_expected, l6_clean):
    """Completeness owns missing rows; a value check only compares rows both sides publish."""
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    record = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: edit_json(s, outbox("finance", d.pid), lambda b: b["rows"].pop(0)))
    assert run_group(analytical, l6_expected, record).passed
