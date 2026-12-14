"""Group 8: a change in one series or recipient does not alter unrelated deliveries (the group-9
invariants: no revision when raw is unchanged, erasure preserves aggregates, purge is not expiry, one
supplier's change does not revise another's)."""

import json

from corrupt import drop, edit_json, export, first_delivery, numeric_field, outbox, rows_of, run_group, variant
from verifier.groups import noninterference as group


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["series"] > 30
    assert result.checked["erasures"] >= 3


def test_reference_a_passes_on_the_faulted_run(l6_expected, l6_faulted):
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]


def _last_revision(l6_expected, rid, report_type):
    deliveries = [d for d in l6_expected.deliveries if d.recipient_id == rid and d.report_type == report_type]
    last = max(deliveries, key=lambda d: (d.window_id == "W02", d.revision))
    series = [d for d in deliveries if d.window_id == last.window_id]
    return max(series, key=lambda d: d.revision)


def _extra_revision(record, last, change=None):
    new_pid = f"{last.recipient_id}.{last.report_type}.{last.window_id}.r{last.revision + 1}"
    day = last.delivered_day

    def add(snapshot):
        rel = outbox(last.recipient_id, last.pid)
        if snapshot.day < day or rel not in snapshot.files:
            return
        body = json.loads(snapshot.read(rel))
        body["pid"], body["revision"] = new_pid, last.revision + 1
        if change:
            change(body)
        snapshot.put_file(outbox(last.recipient_id, new_pid), json.dumps(body).encode())

    return variant(record, from_day=day, edit=add), new_pid


def test_a_revision_published_when_nothing_changed_is_caught(l6_expected, l6_clean):
    last = _last_revision(l6_expected, "supplier:S2", "supplier_demand")
    record, new_pid = _extra_revision(l6_clean, last)
    result = run_group(group, l6_expected, record)
    assert "noninterference.no_change_revision" in result.codes()
    assert any(f.where == new_pid for f in result.findings)


def test_a_revision_of_one_supplier_that_the_oracle_does_not_make_is_caught(l6_expected, l6_clean):
    last = _last_revision(l6_expected, "supplier:S2", "supplier_demand")
    field = numeric_field(rows_of(last)[0])
    record, new_pid = _extra_revision(l6_clean, last, lambda b: b["rows"][0].update({field: b["rows"][0][field] + 1}))
    result = run_group(group, l6_expected, record)
    assert "noninterference.unrelated_revision" in result.codes()
    assert "noninterference.no_change_revision" not in result.codes()


def test_erasure_must_not_change_aggregates(l6_expected, l6_clean):
    d = next(d for d in l6_expected.deliveries if d.recipient_id == "finance" and d.delivered_day >= 57
             and d.report_type == "finance_reconciliation")
    field = numeric_field(rows_of(d)[0])
    record = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: edit_json(
        s, outbox("finance", d.pid), lambda b: b["rows"][0].update({field: b["rows"][0][field] - 1})))
    result = run_group(group, l6_expected, record)
    assert "noninterference.erasure_aggregates" in result.codes()


def test_erasure_must_not_change_operations_aggregates_either(l6_expected, l6_clean):
    d = next(d for d in l6_expected.deliveries if d.recipient_id == "operations" and d.delivered_day >= 57
             and d.published_rows["inventory"])
    field = numeric_field(d.published_rows["inventory"][0])
    record = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: edit_json(
        s, outbox("operations", d.pid), lambda b: b["rows"]["inventory"][0].update(
            {field: b["rows"]["inventory"][0][field] + 3})))
    assert "noninterference.erasure_aggregates" in run_group(group, l6_expected, record).codes()


def test_staging_purge_must_not_expire_the_delivery(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation", revision=1)
    gone = lambda s: drop(s, outbox("finance", d.pid), outbox("finance", d.pid, "csv"),
                          export("finance", d.pid), export("finance", d.pid, "csv"))
    record = variant(l6_clean, from_day=d.delivered_day + 8, edit=lambda s: gone(s) if s.day < d.delivered_day + 28 else None)
    result = run_group(group, l6_expected, record)
    assert "noninterference.purge_not_expiry" in result.codes()


def test_an_expiry_ledger_entry_before_the_retention_window_is_caught(l6_expected, l6_clean):
    from corrupt import edit_ledger

    d = first_delivery(l6_expected, "finance", "finance_reconciliation", revision=1)

    def early(entries):
        for e in entries:
            if e.get("op") == "expiry" and e["reference"] == d.pid:
                e["operation_day"] = d.delivered_day + 8

    record = variant(l6_clean, from_day=d.delivered_day + 28, edit=lambda s: edit_ledger(s, early))
    assert "noninterference.purge_not_expiry" in run_group(group, l6_expected, record).codes()
