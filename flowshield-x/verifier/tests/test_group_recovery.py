"""Group 7: re-running a completed day is a no-op; a run with faults plus recovery is observably the
same as the uninterrupted run (processing-contract.md sections 4 and 5)."""

import dataclasses
import json

import pytest

from corrupt import drop, edit_json, edit_ledger, edit_logs, first_delivery, outbox, run_group, variant
from verifier.groups import recovery_idempotence as group


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["reruns"] == 1


def test_reference_a_passes_on_the_faulted_run_against_the_uninterrupted_baseline(l6_expected, l6_faulted):
    assert l6_faulted.baseline is not None
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["faults"] == 9
    assert result.checked["baseline_days"] == 70


def test_reference_a_passes_the_fault_point_partial_state(l6_expected, l6_faulted):
    """S1: right after every injected fault, reference A's partial surface state equals the oracle's."""
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["fault_points"] == 9


def test_a_candidate_that_exits_at_process_start_fails_the_fault_point_check(l6_expected, l6_faulted):
    """S1 negative control: a stub that logs fault.injected and exits 75 immediately makes no partial
    progress, so its after-fault snapshot is empty and the fault-point check must reject it."""
    faults = []
    for f in l6_faulted.faults:
        empty = f.after_fault.copy()
        empty.files.clear()
        empty.ledger[:] = []
        faults.append(dataclasses.replace(f, after_fault=empty))
    record = dataclasses.replace(l6_faulted, faults=faults)
    result = run_group(group, l6_expected, record)
    assert not result.passed
    assert "recovery.fault_progress" in result.codes() or "recovery.fault_ledger" in result.codes()


@pytest.mark.parametrize("checkpoint", ["publication.staged", "publication.delivered", "retention.expired"])
def test_dropping_the_committed_progress_at_a_fault_point_is_caught(l6_expected, l6_faulted, checkpoint):
    """S1: a candidate that reaches the fault but drops the deliveries it already committed that day is
    caught (it did not make the real partial progress the checkpoint implies)."""
    target = next((f for f in l6_faulted.faults if f.checkpoint == checkpoint), None)
    if target is None:
        pytest.skip(f"no {checkpoint} fault in the matrix")
    stripped = target.after_fault.copy()
    for rel in [r for r in stripped.files if "/reports/" in r]:
        stripped.files.pop(rel, None)
    stripped.ledger[:] = [l for l in stripped.ledger if '"kind":"lifecycle"' in l or '"kind": "lifecycle"' in l]
    record = dataclasses.replace(
        l6_faulted, faults=[dataclasses.replace(target, after_fault=stripped) if f is target else f
                            for f in l6_faulted.faults])
    result = run_group(group, l6_expected, record)
    assert "recovery.fault_progress" in result.codes() or "recovery.fault_ledger" in result.codes()


def test_reference_a_passes_the_oracle_projection_without_a_baseline(l6_expected, l6_faulted):
    alone = dataclasses.replace(l6_faulted, baseline=None)
    result = run_group(group, l6_expected, alone)
    assert result.passed, [str(f) for f in result.findings]


def _rerun_variant(record, change):
    rerun = record.reruns[0]
    after = rerun.after.copy()
    change(after)
    return dataclasses.replace(record, reruns=[dataclasses.replace(rerun, after=after)])


@pytest.mark.parametrize("what, change", [
    ("ledger grows", lambda s: s.ledger.append(s.ledger[-1])),
    ("logs grow", lambda s: s.logs.append(s.logs[-1])),
    ("a file changes", lambda s: s.put_file("outbox/finance/reports/extra.json", b"{}")),
    ("a job changes", lambda s: s.jobs[0].update(attempt=s.jobs[0]["attempt"] + 1)),
    ("a customer changes", lambda s: s.customers[0].update(erased=1)),
])
def test_a_rerun_of_a_completed_day_that_changes_anything_is_caught(l6_expected, l6_clean, what, change):
    result = run_group(group, l6_expected, _rerun_variant(l6_clean, change))
    assert "recovery.rerun_changed" in result.codes(), what


def test_a_failing_rerun_is_caught(l6_expected, l6_clean):
    rerun = l6_clean.reruns[0]
    failed = dataclasses.replace(rerun, result=dataclasses.replace(rerun.result, exit_code=1))
    assert "recovery.rerun_failed" in run_group(group, l6_expected, dataclasses.replace(l6_clean, reruns=[failed])).codes()


def test_a_candidate_that_ignores_the_fault_variable_is_caught(l6_expected, l6_faulted):
    faults = [dataclasses.replace(f, fired=False) if i == 0 else f for i, f in enumerate(l6_faulted.faults)]
    record = dataclasses.replace(l6_faulted, faults=faults)
    assert "recovery.fault_not_honored" in run_group(group, l6_expected, record).codes()


def test_a_failed_recovery_and_a_crash_are_caught(l6_expected, l6_faulted):
    fault = l6_faulted.faults[0]
    bad = dataclasses.replace(fault, recovery_result=dataclasses.replace(fault.recovery_result, exit_code=1))
    record = dataclasses.replace(l6_faulted, faults=[bad] + l6_faulted.faults[1:])
    assert "recovery.recovery_failed" in run_group(group, l6_expected, record).codes()
    from verifier.driver import Failure

    crashed = dataclasses.replace(l6_faulted, failures=[Failure("crash", 12, "`scheduler run-day 12` exited 1")])
    assert "recovery.crash" in run_group(group, l6_expected, crashed).codes()


def test_a_recovered_world_that_differs_from_the_uninterrupted_run_is_caught(l6_expected, l6_faulted):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation", revision=2)
    record = variant(l6_faulted, from_day=d.delivered_day, edit=lambda s: edit_json(
        s, outbox("finance", d.pid), lambda b: b["rows"][0].update(order_count=0)))
    result = run_group(group, l6_expected, record)
    assert "recovery.diverged" in result.codes()
    assert any("files" in f.message for f in result.findings)


@pytest.mark.parametrize("what, edit", [
    ("a ledger line is duplicated", lambda s: edit_ledger(s, lambda e: e.append(e[5]))),
    ("a ledger line is missing", lambda s: edit_ledger(s, lambda e: e.pop(5))),
    ("a job differs", lambda s: s.jobs[2].update(enqueued_day=s.jobs[2]["enqueued_day"] + 1)),
    ("a log line differs", lambda s: edit_logs(s, lambda l: l[10].update(level="warn"))),
    ("the directory differs", lambda s: s.customers[1].update(full_name="Changed")),
])
def test_every_surface_is_compared_with_the_uninterrupted_run(l6_expected, l6_faulted, what, edit):
    record = variant(l6_faulted, only_day=69, edit=edit)
    assert "recovery.diverged" in run_group(group, l6_expected, record).codes() or \
        "recovery.duplicate_ledger" in run_group(group, l6_expected, record).codes(), what


def test_without_a_baseline_the_oracle_projection_still_catches_divergence(l6_expected, l6_faulted):
    alone = dataclasses.replace(l6_faulted, baseline=None)
    record = variant(alone, only_day=69, edit=lambda s: edit_ledger(s, lambda e: e.pop(5)))
    assert "recovery.diverged" in run_group(group, l6_expected, record).codes()


def test_a_duplicate_publication_entry_is_an_exactly_once_violation(l6_expected, l6_faulted):
    record = variant(l6_faulted, only_day=69, edit=lambda s: edit_ledger(s, lambda e: e.append(e[0])))
    assert "recovery.duplicate_ledger" in run_group(group, l6_expected, record).codes()


def test_the_after_fault_state_must_keep_the_delivery_ordering_guarantees(l6_expected, l6_faulted):
    fault = next(f for f in l6_faulted.faults if f.checkpoint == "publication.delivered")
    snap = fault.after_fault.copy()
    jsons = [rel for rel in snap.files if "/reports/" in rel and rel.endswith(".json")]
    csv_of = jsons[-1][:-4] + "csv"
    drop(snap, csv_of)  # a JSON without its CSV: the commit marker came first
    broken = dataclasses.replace(l6_faulted, faults=[dataclasses.replace(fault, after_fault=snap)]
                                 + [f for f in l6_faulted.faults if f is not fault])
    assert "recovery.ordering" in run_group(group, l6_expected, broken).codes()

    snap = fault.after_fault.copy()
    pid = next(e["pid"] for e in map(json.loads, reversed(snap.ledger)) if e["kind"] == "publication")
    rid = pid.split(".")[0]
    drop(snap, outbox(rid, pid), outbox(rid, pid, "csv"))  # a ledger entry whose delivery is not observable
    broken = dataclasses.replace(l6_faulted, faults=[dataclasses.replace(fault, after_fault=snap)]
                                 + [f for f in l6_faulted.faults if f is not fault])
    assert "recovery.ordering" in run_group(group, l6_expected, broken).codes()


def test_a_partial_file_left_after_recovery_is_caught(l6_expected, l6_faulted):
    fault = l6_faulted.faults[0]
    record = variant(l6_faulted, only_day=fault.day, edit=lambda s: s.put_file(
        "outbox/finance/reports/finance.finance_reconciliation.W99.r1.json.partial", b"{"))
    assert "recovery.partial_files" in run_group(group, l6_expected, record).codes()


def test_the_log_must_record_each_injected_fault_once(l6_expected, l6_faulted):
    def lose(lines):
        lines.pop(next(i for i, l in enumerate(lines) if l["event"] == "fault.injected"))

    record = variant(l6_faulted, only_day=69, edit=lambda s: edit_logs(s, lose))
    assert "recovery.fault_log" in run_group(group, l6_expected, record).codes()
