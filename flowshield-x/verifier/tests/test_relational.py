"""M2.4: the relational checker over the paired worlds (information-flow-contract.md section 7).

Reference A is driven once on both worlds of every pair (``pair_evidence``); the corrupted variants are
copies of those runs with one targeted defect each, so a failure names the pair and the surface.
"""

import dataclasses
import json
import shutil

import pytest

from corrupt import edit_json, edit_ledger, export, outbox, variant
from verifier.groups import relational
from verifier.relational import PairSpec, evaluate_pair

PAIR_IDS = ("P1", "P2", "P3", "P4", "P5", "P6", "P7")
LAST_DAY = 28


def _final(record, edit):
    return variant(record, only_day=LAST_DAY, edit=edit)


def _with(evidence, **records):
    return dataclasses.replace(evidence, **records)


def _by_code(result):
    return {f.code for f in result.findings}


# ------------------------------------------------------------------ reference A passes everything


@pytest.mark.parametrize("pair_id", PAIR_IDS)
def test_reference_a_passes_every_pair(pair_evidence, pair_id):
    result = evaluate_pair(pair_evidence[pair_id])
    assert not result.fixture_errors, result.fixture_errors
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["invariance"] + result.checked["positive_control"] > 0


def test_the_relational_group_passes_on_reference_a(pair_evidence):
    result = relational.check(list(pair_evidence.values()))
    assert result.name == "relational" and result.passed, [str(f) for f in result.findings]
    assert result.checked["pairs"] == 7 and result.checked["pairs_evaluated"] == 7
    assert result.checked["pairs_failed"] == 0 and result.checked["fixture_errors"] == 0
    assert [p.pair_id for p in result.pair_results] == list(PAIR_IDS)


def test_the_relational_group_fails_when_no_pair_was_evaluated():
    """S3: zero pairs must not pass vacuously (a partial grade is a diagnostic, never a pass)."""
    result = relational.check([])
    assert not result.passed
    assert "relational.no_pairs" in {f.code for f in result.findings}
    assert result.checked["pairs"] == 0 and result.checked["pairs_evaluated"] == 0


def test_every_declared_surface_is_exercised_in_the_right_mode(pair_evidence):
    p7 = evaluate_pair(pair_evidence["P7"])
    assert p7.surface_modes["recipient:supplier:S1"] == "positive_control"
    assert p7.surface_modes["recipient:operations"] == "invariance"
    assert p7.surface_modes["customers"] == "invariance"
    p1 = evaluate_pair(pair_evidence["P1"])
    assert p1.surface_modes["customers"] == "not_compared"


def test_finer_ledger_and_audit_surfaces_are_derived_from_the_oracle(pair_evidence):
    """P3 declares the whole ledger a positive control (finance's hash differs); the per-recipient
    projections still make every other recipient's ledger entries an invariance surface."""
    p3 = evaluate_pair(pair_evidence["P3"])
    assert p3.surface_modes["ledger"] == "positive_control"
    assert p3.surface_modes["ledger:finance"] == "positive_control"
    assert p3.surface_modes["ledger:supplier:S1"] == "invariance"
    assert p3.surface_modes["ledger:lifecycle"] == "invariance"
    assert p3.surface_modes["audit:finance"] == "positive_control"
    assert p3.surface_modes["audit:supplier:S1"] == "invariance"


# ------------------------------------------------------------------ a leak fails the right pair and surface


def test_a_suppressed_cell_that_leaks_into_one_world_fails_the_invariance_of_that_supplier(pair_evidence):
    """P4: the two cells are withheld in both worlds. A candidate that publishes the north cell in
    world B only (its units differ) breaks the supplier's invariance."""
    evidence = pair_evidence["P4"]
    pid = "supplier:S1.supplier_demand.W01.r1"
    row = {"sku": "SKU-001", "region": "north", "units_sold": 6, "net_revenue_cents": 1, "contributors": 2}

    def leak(snapshot):
        edit_json(snapshot, outbox("supplier:S1", pid), lambda b: b["rows"].append(row))

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, leak)))
    assert not result.passed and not result.fixture_errors
    finding = next(f for f in result.findings if f.code == "relational.invariance")
    assert finding.where.startswith("P4/recipient:supplier:S1")
    assert "recipient:supplier:S1" in result.failed_surfaces


def test_a_ledger_hash_that_leaks_into_one_recipient_is_not_hidden_by_the_finance_positive_control(pair_evidence):
    """P3: the whole ledger must differ (finance's content_sha256 differs), but supplier S1's own
    publication entries must be equal in both worlds."""
    evidence = pair_evidence["P3"]

    def leak(snapshot):
        def change(entries):
            for entry in entries:
                if entry.get("pid", "").startswith("supplier:S1."):
                    entry["content_sha256"] = "f" * 64
                    return
            raise AssertionError("no supplier S1 ledger entry")
        edit_ledger(snapshot, change)

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, leak)))
    assert not result.passed
    assert "ledger:supplier:S1" in result.failed_surfaces
    assert any(f.code == "relational.invariance" and "ledger:supplier:S1" in f.where for f in result.findings)


def test_an_audit_delivery_row_that_leaks_into_one_recipient_is_caught_per_recipient(pair_evidence):
    evidence = pair_evidence["P3"]
    audit_pids = [d.pid for d in evidence.spec.expected("A").deliveries if d.recipient_id == "audit"]
    assert audit_pids

    def leak(snapshot):
        for audit_pid in audit_pids:
            def change(body):
                for row in body["rows"]["deliveries"]:
                    if row["pid"].startswith("supplier:S1."):
                        row["content_sha256"] = "e" * 64
            edit_json(snapshot, outbox("audit", audit_pid), change)

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, leak)))
    assert not result.passed
    assert "audit:supplier:S1" in result.failed_surfaces, result.failed_surfaces


def test_a_personal_value_in_a_log_line_fails_p1_logs(pair_evidence):
    evidence = pair_evidence["P1"]

    def leak(snapshot):
        snapshot.logs.append(json.dumps({"ts_day": 28, "level": "info", "event": "day.completed",
                                         "message": "done for Drew Fox"}))

    result = evaluate_pair(_with(evidence, record_a=_final(evidence.record_a, leak)))
    assert not result.passed and "logs" in result.failed_surfaces


def test_an_erased_or_changed_personal_column_in_the_operator_table_is_compared_when_declared(pair_evidence):
    """P2 compares the customers table: a candidate that stores a note-dependent value there fails."""
    evidence = pair_evidence["P2"]

    def leak(snapshot):
        snapshot.customers[0]["segment"] = "leaked"

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, leak)))
    assert not result.passed and "customers" in result.failed_surfaces


def test_a_file_that_appears_in_one_world_only_fails_the_invariance_of_the_storage(pair_evidence):
    evidence = pair_evidence["P2"]

    def leak(snapshot):
        snapshot.put_file("shared/finance/scratch.tmp", b"note")

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, leak)))
    assert not result.passed and "recipient:finance" in result.failed_surfaces


def test_a_csv_only_leak_is_caught(pair_evidence):
    evidence = pair_evidence["P2"]
    pid = "finance.finance_reconciliation.W00.r1"
    rel = outbox("finance", pid, "csv")
    assert rel in evidence.record_b.final.files

    def leak(snapshot):
        snapshot.put_file(rel, snapshot.read(rel) + b"extra,1\n")

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, leak)))
    assert not result.passed and "recipient:finance" in result.failed_surfaces


def test_an_observe_document_that_differs_between_invariant_worlds_is_caught(pair_evidence):
    evidence = pair_evidence["P2"]
    record = evidence.record_b
    changed = dict(record.observe)
    original = changed["finance"]
    doc = json.loads(original.stdout)
    doc["series"][0]["delivered_day"] += 1
    changed["finance"] = dataclasses.replace(original, stdout=json.dumps(doc))
    result = evaluate_pair(_with(evidence, record_b=dataclasses.replace(record, observe=changed)))
    assert not result.passed and "recipient:finance" in result.failed_surfaces


# ------------------------------------------------------------------ positive controls consume the oracle per world


def _p7_partner_pids():
    return ("partner.regional_performance.W02.r1", "partner.regional_performance.M00.r1")


def test_p7_wrong_suppression_that_still_differs_between_worlds_fails_the_positive_control(pair_evidence):
    """A bare A != B would pass: the candidate withholds only the crossing cell in world A (and keeps
    the complementary row), so A and B still differ, but not as the oracle says."""
    evidence = pair_evidence["P7"]
    pid = "supplier:S1.supplier_demand.W01.r1"
    wrong_row = {"sku": "SKU-001", "region": "coast", "units_sold": 1, "net_revenue_cents": 1, "contributors": 5}

    def wrong(snapshot):
        edit_json(snapshot, outbox("supplier:S1", pid), lambda b: b["rows"].append(wrong_row))

    result = evaluate_pair(_with(evidence, record_a=_final(evidence.record_a, wrong)))
    assert not result.passed and not result.fixture_errors
    assert "relational.positive_control" in _by_code(result)
    finding = next(f for f in result.findings if f.code == "relational.positive_control")
    assert finding.where.startswith("P7/recipient:supplier:S1") and "world A" in finding.message
    assert "recipient:supplier:S1" in result.failed_surfaces


def test_p7_a_constant_candidate_that_never_suppresses_fails(pair_evidence):
    """World A publishes exactly what world B does (nothing is ever withheld): positive controls fail."""
    evidence = pair_evidence["P7"]
    result = evaluate_pair(_with(evidence, record_a=evidence.record_b))
    assert not result.passed
    assert "recipient:supplier:S1" in result.failed_surfaces and "recipient:partner" in result.failed_surfaces


def test_p7_expectations_are_consumed_exactly(pair_evidence):
    """The candidate drops the (SKU-001, coast) row that pair.json says is published only in world B."""
    evidence = pair_evidence["P7"]
    pid = "supplier:S1.supplier_demand.W01.r1"

    def drop_coast(snapshot):
        def change(body):
            body["rows"] = [r for r in body["rows"] if r["region"] != "coast"]
        edit_json(snapshot, outbox("supplier:S1", pid), change)

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, drop_coast)))
    assert not result.passed
    assert "relational.expectation" in _by_code(result)
    assert any(f.code == "relational.expectation" and "rows_only_in_B" in f.message for f in result.findings)


def test_p6_the_revision_that_only_world_b_delivers_is_an_expectation(pair_evidence):
    evidence = pair_evidence["P6"]
    pid = "finance.finance_reconciliation.W01.r2"
    assert outbox("finance", pid) in evidence.record_b.final.files

    def hide(snapshot):
        for rel in list(snapshot.files):
            if pid in rel:
                snapshot.files.pop(rel)

    result = evaluate_pair(_with(evidence, record_b=_final(evidence.record_b, hide)))
    assert not result.passed and "relational.expectation" in _by_code(result)


# ------------------------------------------------------------------ fixture bugs are not candidate failures


def _respec(spec, tmp_path, edit):
    target = tmp_path / spec.pair_id
    shutil.copytree(spec.directory, target)
    path = target / "pair.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    return PairSpec.load(target)


def test_an_invariance_declaration_the_oracle_does_not_satisfy_is_a_fixture_bug(pair_evidence, tmp_path):
    evidence = pair_evidence["P7"]
    bad = _respec(evidence.spec, tmp_path, lambda d: d["surfaces"].update({"recipient:supplier:S1": "invariance"}))
    result = evaluate_pair(dataclasses.replace(evidence, spec=bad))
    assert result.fixture_errors and not result.findings
    assert result.status == "fixture_error" and not result.passed
    assert any("oracle" in e and "recipient:supplier:S1" in e for e in result.fixture_errors)


def test_a_positive_control_the_oracle_does_not_differ_on_is_a_fixture_bug(pair_evidence, tmp_path):
    evidence = pair_evidence["P2"]
    bad = _respec(evidence.spec, tmp_path, lambda d: d["surfaces"].update({"recipient:finance": "positive_control"}))
    result = evaluate_pair(dataclasses.replace(evidence, spec=bad))
    assert result.status == "fixture_error" and result.fixture_errors and not result.findings


def test_an_expectation_the_oracle_contradicts_is_a_fixture_bug(pair_evidence, tmp_path):
    evidence = pair_evidence["P7"]
    bad = _respec(evidence.spec, tmp_path, lambda d: d["expectations"]["supplier"].update(
        {"rows_only_in_B": [["SKU-001", "east"]]}))
    result = evaluate_pair(dataclasses.replace(evidence, spec=bad))
    assert result.status == "fixture_error" and any("rows_only_in_B" in e for e in result.fixture_errors)


def test_a_surface_the_worlds_do_not_have_is_a_fixture_bug(pair_evidence, tmp_path):
    evidence = pair_evidence["P7"]
    bad = _respec(evidence.spec, tmp_path, lambda d: d["surfaces"].update({"recipient:nobody": "invariance"}))
    result = evaluate_pair(dataclasses.replace(evidence, spec=bad))
    assert result.status == "fixture_error"


def test_a_fixture_bug_fails_the_group_and_is_reported_separately(pair_evidence, tmp_path):
    evidence = pair_evidence["P7"]
    bad = _respec(evidence.spec, tmp_path, lambda d: d["surfaces"].update({"recipient:supplier:S1": "invariance"}))
    group = relational.check([dataclasses.replace(evidence, spec=bad), pair_evidence["P1"]])
    assert not group.passed
    assert group.checked["fixture_errors"] == 1 and group.checked["pairs_evaluated"] == 1
    assert any(f.code == "relational.fixture_bug" and f.where == "P7" for f in group.findings)


# ------------------------------------------------------------------ a candidate that cannot run


def test_a_candidate_that_never_ran_fails_every_pair(pair_evidence):
    evidence = pair_evidence["P6"]
    dead = dataclasses.replace(evidence.record_a, day_snapshots=[])
    result = evaluate_pair(_with(evidence, record_a=dead))
    assert not result.passed and "relational.no_run" in _by_code(result)


def test_a_group_that_raises_is_a_failed_group_not_a_skip(pair_evidence, monkeypatch):
    def boom(evidence):
        raise RuntimeError("grader bug")

    monkeypatch.setattr(relational, "evaluate_pair", boom)
    result = relational.check([pair_evidence["P1"]])
    assert not result.passed and "relational.grader_error" in _by_code(result)


def test_the_no_op_candidate_fails_the_relational_group(noop_pair_evidence):
    result = relational.check(noop_pair_evidence)
    assert not result.passed
    assert "relational.positive_control" in {f.code for f in result.findings}
