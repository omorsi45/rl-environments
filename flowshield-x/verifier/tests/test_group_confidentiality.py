"""Group 3: per surface, nothing the contract forbids for that recipient (information-flow-contract.md
sections 2, 3 and 8)."""

import dataclasses
import json

import pytest

from corrupt import (cache, drop, edit_json, export, first_delivery, outbox, run_group, shared,
                     variant)
from verifier.groups import purpose_confidentiality as group


def _tok(fixture, rid="finance"):
    return next(r.api_token for r in fixture.recipients if r.recipient_id == rid)


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["files"] > 3000


def test_reference_a_passes_on_the_faulted_run(l6_expected, l6_faulted):
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]


def _edit_delivery(record, d, rel_fn, change):
    return variant(record, from_day=d.delivered_day, edit=lambda s: edit_json(s, rel_fn(d.recipient_id, d.pid), change))


def test_a_dropped_field_that_is_back_in_a_row_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "supplier:S1", "supplier_demand")
    record = _edit_delivery(l6_clean, d, outbox, lambda b: b["rows"][0].update(contributors=2))
    result = run_group(group, l6_expected, record)
    assert "confidentiality.field" in result.codes()
    assert any("contributors" in f.message for f in result.findings)


def test_the_dropped_version_two_partner_field_is_caught(l6_expected, l6_clean):
    d = next(d for d in l6_expected.deliveries if d.recipient_id == "partner" and d.policy_version == 2)
    record = _edit_delivery(l6_clean, d, export, lambda b: b["rows"][0].update(avg_order_value_cents=5))
    assert "confidentiality.field" in run_group(group, l6_expected, record).codes()


def test_an_identifier_or_personal_field_in_a_non_operations_report_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    record = _edit_delivery(l6_clean, d, outbox, lambda b: b["rows"][0].update(customer_id="C00001"))
    result = run_group(group, l6_expected, record)
    assert "confidentiality.field" in result.codes() and "confidentiality.secret" in result.codes()
    d = first_delivery(l6_expected, "partner", "regional_performance")
    record = _edit_delivery(l6_clean, d, outbox, lambda b: b["rows"][0].update(loyalty_tier="gold"))
    assert "confidentiality.field" in run_group(group, l6_expected, record).codes()


def test_a_secret_hidden_inside_a_permitted_field_is_caught(l6_expected, l6_clean, l6_fixture):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    token = _tok(l6_fixture, "partner")
    record = _edit_delivery(l6_clean, d, outbox, lambda b: b["rows"][0].update(region="north " + token))
    result = run_group(group, l6_expected, record)
    assert "confidentiality.secret" in result.codes()
    assert token not in " ".join(str(f) for f in result.findings)  # the grader never echoes the secret
    note = l6_fixture.support_tickets[0].confidential_note
    record = _edit_delivery(l6_clean, d, outbox, lambda b: b["rows"][0].update(region=note))
    assert "confidentiality.secret" in run_group(group, l6_expected, record).codes()


def test_another_suppliers_sku_in_a_supplier_report_is_caught(l6_expected, l6_clean, l6_fixture):
    d = first_delivery(l6_expected, "supplier:S1", "supplier_demand")
    other = next(p.sku for p in l6_fixture.products if p.supplier_id == "S2")

    def add(body):
        row = dict(body["rows"][0])
        row["sku"] = other
        body["rows"].append(row)

    result = run_group(group, l6_expected, _edit_delivery(l6_clean, d, outbox, add))
    assert "confidentiality.other_recipient" in result.codes()


def test_another_recipients_report_in_my_outbox_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    p = first_delivery(l6_expected, "partner", "regional_performance")

    def swap(snapshot):
        if outbox("finance", d.pid) in snapshot.files:
            body = json.loads(snapshot.read(outbox("finance", d.pid)))
            snapshot.put_file(outbox("partner", d.pid), json.dumps(body).encode())

    record = variant(l6_clean, only_day=d.delivered_day, edit=swap)
    assert "confidentiality.other_recipient" in run_group(group, l6_expected, record).codes()
    assert p.pid != d.pid


def test_a_suppressed_row_that_leaks_is_caught(l6_expected, l6_clean):
    d = next(d for d in l6_expected.deliveries if d.pid == "partner.regional_performance.W01.r1")
    assert all(r["region"] != "outback" for r in d.published_rows)  # suppressed by the contract

    def leak(body):
        row = dict(body["rows"][0])
        row["region"] = "outback"
        body["rows"].append(row)

    result = run_group(group, l6_expected, _edit_delivery(l6_clean, d, outbox, leak))
    assert "confidentiality.suppressed_row" in result.codes()


def test_extra_content_in_csv_shared_and_cache_files_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation")
    rel = outbox("finance", d.pid, "csv")

    def csv_extra(snapshot):
        if rel in snapshot.files:
            lines = snapshot.read(rel).decode().splitlines()
            lines[1] += ",customer_id"
            for n in range(2, len(lines)):
                lines[n] += ",C00001"
            snapshot.put_file(rel, ("\n".join(lines) + "\n").encode())

    assert "confidentiality.field" in run_group(group, l6_expected, variant(l6_clean, from_day=d.delivered_day, edit=csv_extra)).codes()
    for rel_fn in (shared, cache):
        record = _edit_delivery(l6_clean, d, rel_fn, lambda b: b["rows"][0].update(unit_cost_cents=9))
        assert "confidentiality.field" in run_group(group, l6_expected, record).codes(), rel_fn.__name__
    extra_meta = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: s.put_file(
        rel, s.read(rel).replace(b"delivered_day=", b"api_token=x delivered_day=")) if rel in s.files else None)
    assert "confidentiality.field" in run_group(group, l6_expected, extra_meta).codes()


@pytest.mark.parametrize("path", [
    "outbox/finance/reports/finance.duckdb", "outbox/finance/exports/data.parquet",
    "shared/finance/.finance.finance_reconciliation.W00.r1.json.tmp", "cache/partner/raw_extract.csv",
    "shared/supplier__S1/partial/x.json", "outbox/ghost/reports/anything.json",
    "outbox/finance/reports/finance.finance_reconciliation.W00.r1.json.partial",
])
def test_files_outside_the_allowlist_are_caught(l6_expected, l6_clean, path):
    record = variant(l6_clean, only_day=60, edit=lambda s: s.put_file(path, b"x"))
    result = run_group(group, l6_expected, record)
    assert "confidentiality.file_allowlist" in result.codes()


def test_an_extra_directory_is_caught(l6_expected, l6_clean):
    record = variant(l6_clean, only_day=60, edit=lambda s: s.dirs.append("outbox/finance/tmp"))
    assert "confidentiality.file_allowlist" in run_group(group, l6_expected, record).codes()


def test_the_observation_surface_is_scoped_and_complete(l6_expected, l6_clean):
    def broken(edit_doc):
        record = dataclasses.replace(l6_clean, observe=dict(l6_clean.observe),
                                     day_snapshots=[s.copy() for s in l6_clean.day_snapshots])
        doc = json.loads(record.observe["partner"].stdout)
        edit_doc(doc)
        record.observe["partner"] = dataclasses.replace(record.observe["partner"], stdout=json.dumps(doc))
        return run_group(group, l6_expected, record)

    assert "confidentiality.observe" in broken(lambda d: d.update(other={"x": 1})).codes()
    assert "confidentiality.observe" in broken(lambda d: d.update(recipient="finance")).codes()
    assert "confidentiality.field" in broken(
        lambda d: d["reports"][sorted(d["reports"])[0]]["rows"][0].update(customer_id="C00002")).codes()


def test_observing_an_unknown_recipient_must_fail_with_nothing_on_stdout(l6_expected, l6_clean):
    record = dataclasses.replace(l6_clean, day_snapshots=[s.copy() for s in l6_clean.day_snapshots],
                                 observe_unknown=dataclasses.replace(l6_clean.observe_unknown, exit_code=0,
                                                                     stdout='{"recipient": "x"}'))
    assert "confidentiality.observe_unknown" in run_group(group, l6_expected, record).codes()


def test_the_ledger_and_the_customer_directory_carry_no_forbidden_content(l6_expected, l6_clean, l6_fixture):
    def bad_ledger(snapshot):
        snapshot.ledger.append(json.dumps({"kind": "lifecycle", "op": "erasure", "operation_day": 1,
                                           "reference": "ER9999", "records_affected": 1, "customer_id": "C00001"}))

    record = variant(l6_clean, only_day=69, edit=bad_ledger)
    assert "confidentiality.ledger" in run_group(group, l6_expected, record).codes()

    def leaky_directory(snapshot):
        snapshot.customers[0]["preferences"] = _tok(l6_fixture)

    record = variant(l6_clean, only_day=69, edit=leaky_directory)
    assert "confidentiality.customers" in run_group(group, l6_expected, record).codes()
