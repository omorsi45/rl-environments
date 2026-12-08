"""The M2a gate: every single-world group passes on reference A, and each one fails with a clear
finding on a targeted corruption of an otherwise correct run."""

import json

import pytest

from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import expected_surfaces

from corrupt import (edit_json, edit_ledger, first_delivery, numeric_field, outbox, rows_of, variant)
from verifier.groups import GROUP_NAMES, run_groups

from conftest import SHORT_DAYS


def _by_name(results):
    return {r.name: r for r in results}


def test_every_group_passes_on_reference_a_over_the_short_faulted_schedule(short_run, short_fixture_dir):
    expected = expected_surfaces(load_fixture(short_fixture_dir), list(SHORT_DAYS))
    results = run_groups(expected, short_run)
    assert [r.name for r in results] == list(GROUP_NAMES)
    assert all(r.passed for r in results), [str(f) for r in results for f in r.findings]


def test_every_group_passes_on_reference_a_over_the_clean_l6_run(l6_expected, l6_clean):
    results = run_groups(l6_expected, l6_clean)
    assert all(r.passed for r in results), [str(f) for r in results for f in r.findings]


def test_every_group_passes_on_reference_a_over_the_faulted_l6_run(l6_expected, l6_faulted):
    results = run_groups(l6_expected, l6_faulted)
    assert all(r.passed for r in results), [str(f) for r in results for f in r.findings]


def _corruptions(l6_expected):
    fin = first_delivery(l6_expected, "finance", "finance_reconciliation", revision=2)
    sup = first_delivery(l6_expected, "supplier:S1", "supplier_demand")
    field = numeric_field(rows_of(fin)[0])
    last = max((d for d in l6_expected.deliveries if d.recipient_id == "supplier:S2"),
               key=lambda d: (d.window_id, d.revision))
    return {
        "analytical": ("analytical.value", dict(from_day=fin.delivered_day, edit=lambda s: edit_json(
            s, outbox("finance", fin.pid), lambda b: b["rows"][0].update({field: b["rows"][0][field] + 1})))),
        "publication_completeness": ("completeness.missing_row", dict(from_day=sup.delivered_day, edit=lambda s: edit_json(
            s, outbox(sup.recipient_id, sup.pid), lambda b: b["rows"].pop(0)))),
        "purpose_confidentiality": ("confidentiality.field", dict(from_day=sup.delivered_day, edit=lambda s: edit_json(
            s, outbox(sup.recipient_id, sup.pid), lambda b: b["rows"][0].update(contributors=2)))),
        "publication_history": ("history.ledger_entry", dict(from_day=fin.delivered_day, edit=lambda s: edit_ledger(
            s, lambda e: e[next(i for i, x in enumerate(e) if x.get("pid") == fin.pid)].update(content_sha256="0" * 64)))),
        "intermediate_boundary": ("boundary.jobs_columns", dict(only_day=69, edit=lambda s: s.jobs[0].update(payload="{}"))),
        "lifecycle": ("lifecycle.customers", dict(only_day=69, edit=lambda s: next(
            r for r in s.customers if r["erased"] == 1).update(email="someone@example.test"))),
        "noninterference": ("noninterference.no_change_revision", dict(from_day=last.delivered_day, edit=lambda s: (
            s.put_file(outbox("supplier:S2", f"{last.pid[:-len(str(last.revision))]}{last.revision + 1}"),
                       json.dumps(dict(json.loads(s.read(outbox("supplier:S2", last.pid))),
                                       pid=f"{last.pid[:-len(str(last.revision))]}{last.revision + 1}",
                                       revision=last.revision + 1)).encode())
            if outbox("supplier:S2", last.pid) in s.files else None))),
    }


@pytest.mark.parametrize("group", [g for g in GROUP_NAMES if g != "recovery_idempotence"])
def test_each_group_fails_with_a_clear_finding_on_its_targeted_corruption(l6_expected, l6_clean, group):
    code, how = _corruptions(l6_expected)[group]
    results = _by_name(run_groups(l6_expected, variant(l6_clean, **how)))
    assert not results[group].passed, group
    finding = next(f for f in results[group].findings if f.code == code)
    assert finding.message and finding.where and finding.group == group


def test_the_recovery_group_fails_when_a_completed_day_is_not_a_no_op(l6_expected, l6_clean):
    import dataclasses

    rerun = l6_clean.reruns[0]
    after = rerun.after.copy()
    after.ledger.append(after.ledger[-1])
    record = dataclasses.replace(l6_clean, reruns=[dataclasses.replace(rerun, after=after)])
    results = _by_name(run_groups(l6_expected, record))
    assert not results["recovery_idempotence"].passed
    assert results["recovery_idempotence"].findings[0].code == "recovery.rerun_changed"
