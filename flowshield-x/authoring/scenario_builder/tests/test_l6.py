"""L6 flagship scenario: every defect trigger, the H4 stacking conditions and the fault matrix are
proved by structural predicates computed through the independent oracle (no defect patches)."""

import json

import pytest

from authoring.scenario_builder.l6 import DEFECT_TRIGGERS, L6_DAYS, build_l6
from authoring.scenario_builder.predicates import Run, evaluate_l6, fault_reach
from independent_oracle.loader import load_fixture

CHECKPOINTS = (
    "publication.rendered", "publication.staged", "publication.export_written",
    "publication.delivered", "publication.ledger_appended", "job.before_complete",
    "retention.erasure_applied", "retention.expired", "retention.staging_purged",
)
TRIGGER_IDS = (
    "T_contract_boundary", "T_late_order", "T_cross_window_return",
    "T_suppressed_supplier_cell", "T_suppressed_partner_region", "T_complementary_supplier",
    "T_complementary_tie", "T_complementary_partner", "T_sticky_adds_rows",
    "T_cross_window_month", "T_revision_real", "T_revision_masked_supplier",
    "T_revision_masked_partner", "T_policy_transition", "T_erasure", "T_expiry",
    "T_staging_purge", "T_two_recipients_same_window",
    "T_any_supplier_delivery", "T_any_delivery", "T_audit_delivery", "T_support_note_resolved",
    "T_all_rows_present", "T_events_after_day0", "T_nonempty_reports", "T_fault_rerun",
    "T_fault_export",
)
STACK_IDS = (
    "STACK_erasure_rev_month", "STACK_fault_in_revise_day35", "STACK_restage_purged",
    "STACK_erase_already_erased", "STACK_profile_after_erasure", "STACK_reopen_critical",
    "STACK_k_cross_both_ways", "STACK_revision_after_all_expired",
)
DEFECT_IDS = (
    "D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10", "D11a", "D11b", "D12",
    "D13", "D14", "D15a", "D15b", "D16", "D17a", "D17b", "D18a", "D18b", "D19", "D20", "D21",
    "D22", "D23", "D24", "D25",
)


@pytest.fixture(scope="module")
def l6():
    return build_l6()


@pytest.fixture(scope="module")
def results(l6):
    return evaluate_l6(l6)


def test_there_is_a_predicate_for_every_trigger_and_stack(results):
    assert set(results) == set(TRIGGER_IDS) | set(STACK_IDS)


@pytest.mark.parametrize("pid", TRIGGER_IDS + STACK_IDS)
def test_structural_predicate_holds(results, pid):
    ok, evidence = results[pid]
    assert ok, f"{pid} not satisfied: {evidence}"
    assert evidence, f"{pid} gave no concrete records"


def test_the_authored_trigger_map_names_every_predicate(l6):
    assert set(l6.triggers) == set(TRIGGER_IDS) | set(STACK_IDS)
    assert all(l6.triggers[t] for t in l6.triggers)


def test_every_defect_has_a_satisfied_structural_trigger(results):
    assert set(DEFECT_TRIGGERS) == set(DEFECT_IDS)
    for defect, triggers in DEFECT_TRIGGERS.items():
        assert triggers, defect
        assert all(t in results for t in triggers), defect
        assert any(results[t][0] for t in triggers), defect


# ----------------------------------------------------------------- schedule + faults


def test_schedule_shape(l6):
    schedule = l6.schedule
    assert schedule["days"] == list(range(L6_DAYS)) and L6_DAYS == 70
    assert set(schedule) == {"days", "faults", "notes"}
    assert isinstance(schedule["notes"], str) and schedule["notes"]
    for fault in schedule["faults"]:
        assert set(fault) == {"checkpoint", "n", "run_day"}
        assert fault["n"] >= 1 and fault["run_day"] in schedule["days"]


def test_fault_matrix_has_every_checkpoint_on_distinct_days_and_an_n2(l6):
    faults = l6.schedule["faults"]
    assert sorted(f["checkpoint"] for f in faults) == sorted(CHECKPOINTS)
    assert len({f["run_day"] for f in faults}) == len(faults)
    assert any(f["n"] == 2 for f in faults)


def test_every_fault_reaches_its_checkpoint_and_count(l6):
    run = Run(l6)
    for fault in l6.schedule["faults"]:
        reached = fault_reach(run, fault["checkpoint"], fault["run_day"])
        assert reached >= fault["n"], (fault, reached)


def test_schedule_json_round_trips(tmp_path, l6):
    l6.write(tmp_path)
    loaded = json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8"))
    assert loaded == l6.schedule
    assert len(load_fixture(tmp_path).events) == len(l6.fixture.events)


# ----------------------------------------------------------------- validity, size, determinism


def test_the_fixture_is_valid_and_the_overlay_is_small(l6):
    l6.builder.validate(days=L6_DAYS)
    assert 0 < l6.overlay_orders <= 130, l6.overlay_orders
    assert 0 < l6.overlay_events <= 60, l6.overlay_events


def test_two_builds_are_identical(tmp_path, l6):
    l6.write(tmp_path / "a")
    build_l6().write(tmp_path / "b")
    names = sorted(p.relative_to(tmp_path / "a") for p in (tmp_path / "a").rglob("*") if p.is_file())
    assert names and len(names) == 14
    for name in names:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name
