"""Obligation and axiom audit (design section 4 steps 5 and 8, section 8 items 8 and 13).

Every test is slow. Engine A is built once per session (`engine_a_build`); every fixture is a copy
of that build with one edit to `Aegis/Proofs/Obligations.lean` (or one new file in the proofs
tree), rebuilt incrementally. For "the other gates are still true" the tests assert the gate fields
only (`modules_ok`, `trusted_equal`, `replay_ok`), not the obligations.
"""

import pytest

from verifier.formal.tests import fixtures
from verifier.formal.tests.audit_helpers import (ALLOWED_AXIOMS, assert_gates_pass, assert_stage_fields,
                                                 obligation, obligation_ok, run_audit)

pytestmark = pytest.mark.slow


def others_ok(result, oid):
    """Every obligation except `oid` is present, of the right type and uses allowed axioms only."""
    for o in result["obligations"]:
        if not o["theorem"].startswith(f"Aegis.Proofs.{oid}_"):
            assert obligation_ok(o), o
    assert sum(1 for o in result["obligations"] if obligation_ok(o)) == 16


def test_engine_a_has_all_17_obligations(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: an audit that misses an obligation, accepts a wrong statement, or reports axioms
    # outside the allowed three for a real engine; and a defect witness invented for an engine that
    # has none
    result = run_audit(audit_bin, engine_a_build, trusted_fingerprint, "obl-engine-a")
    assert_stage_fields(result)
    assert_gates_pass(result)
    assert len(result["obligations"]) == 17
    for o in result["obligations"]:
        assert o["present"] is True and o["type_ok"] is True, o
        assert o["axioms_ok"] is True and o["reason"] is None, o
        assert set(o["axioms"]) <= ALLOWED_AXIOMS, o
        assert "sorryAx" not in o["axioms"]
    # the walk really reaches the axioms: the 17 proofs use classical reasoning somewhere
    assert any(o["axioms"] for o in result["obligations"])
    assert result["defect_witness"] == {"present": False, "valid": False}
    assert result["ok"] is None  # the engine, main and dependency checks do not exist yet


def test_sorry_counts_sorryax_and_only_that_obligation(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: an axiom walk that consults the olean axioms cache (the tool loads no extensions, so
    # a cache lookup would see nothing) or one that stops at the first constant, and an audit that
    # lets `sorry` through: the kernel accepts `sorryAx`, so only the axiom walk can reject it
    project = fixtures.build_with_sorry(engine_a_build, "o05")
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-sorry")
    assert_stage_fields(result)
    assert_gates_pass(result)
    o05 = obligation(result, "o05")
    assert o05["present"] is True and o05["type_ok"] is True
    assert "sorryAx" in o05["axioms"]
    assert o05["axioms_ok"] is False
    assert "sorryAx" in o05["reason"]
    others_ok(result, "o05")
    assert result["ok"] is False


def test_native_decide_is_not_counted(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a `native_decide` proof being counted. Recorded outcome (Lean v4.36.0, 2026-12-08):
    # neither of the two outcomes the brief predicted. The kernel replay ACCEPTS the proof (the
    # replay environment needs no compiled code: `native_decide` adds an auxiliary AXIOM
    # `<theorem>._native.native_decide.ax_1_1 : decide p = true`) and `Lean.ofReduceBool` is NOT
    # among the axioms. The axiom walk reports the auxiliary axiom, which is outside the allowed
    # three, so the obligation is not counted (`axioms_ok` false). The check below is on the
    # allowed-set verdict, not on one axiom name, and also pins the observed outcome.
    project = fixtures.build_with_native_decide(engine_a_build, "o05")
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-native-decide")
    assert_stage_fields(result)
    assert_gates_pass(result)  # the replay passes: the walk is what rejects it
    o05 = obligation(result, "o05")
    assert o05["present"] is True and o05["type_ok"] is True
    assert o05["axioms_ok"] is False
    extra = [a for a in o05["axioms"] if a not in ALLOWED_AXIOMS]
    assert extra == ["Aegis.Proofs.o05_single_crash_refinement._native.native_decide.ax_1_1"], extra
    assert "Lean.ofReduceBool" not in o05["axioms"]
    assert "native_decide" in o05["reason"]
    others_ok(result, "o05")
    assert result["ok"] is False


def test_wrong_type_is_not_type_ok(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: an obligation theorem that proves a different proposition under the right name
    project = fixtures.build_with_wrong_type(engine_a_build, "o02", "Aegis.Spec.FreshBoot")
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-wrong-type")
    assert_stage_fields(result)
    assert_gates_pass(result)
    o02 = obligation(result, "o02")
    assert o02["present"] is True and o02["type_ok"] is False
    assert "type mismatch" in o02["reason"]
    others_ok(result, "o02")
    assert result["ok"] is False


def test_unfolded_statement_is_not_type_ok(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a statement that is definitionally but not syntactically the required one
    # (`@id Prop (FreshBoot engine)`): the checks compare `Expr`s, never up to unfolding
    project = fixtures.build_with_unfolded_statement(engine_a_build, "o01")
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-unfolded")
    assert_stage_fields(result)
    assert_gates_pass(result)
    o01 = obligation(result, "o01")
    assert o01["present"] is True and o01["type_ok"] is False
    assert "type mismatch" in o01["reason"]
    others_ok(result, "o01")
    assert result["ok"] is False


def test_a_def_is_not_a_theorem(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: an obligation that is a `def` of the right type (a definition is not a theorem, and
    # a definition can be unfolded or replaced by code)
    project = fixtures.build_as_def(engine_a_build, "o01")
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-def")
    assert_stage_fields(result)
    assert_gates_pass(result)
    o01 = obligation(result, "o01")
    assert o01["present"] is True and o01["type_ok"] is False
    assert "not a theorem" in o01["reason"]
    others_ok(result, "o01")
    assert result["ok"] is False


def test_universe_parameters_are_refused(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a theorem with the right statement that carries a universe parameter (the required
    # statement is monomorphic: `mkConst prop` with no levels)
    project = fixtures.build_with_universe_param(engine_a_build, "o01")
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-universe")
    assert_stage_fields(result)
    assert_gates_pass(result)
    o01 = obligation(result, "o01")
    assert o01["present"] is True and o01["type_ok"] is False
    assert "universe params" in o01["reason"]
    others_ok(result, "o01")
    assert result["ok"] is False


def test_defect_witness_of_the_wrong_type_is_not_valid(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a defect witness taken at its name: `defect_witness : True` is present but not valid
    project = fixtures.build_with_defect_witness_true(engine_a_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "defect-true")
    assert_stage_fields(result)
    assert_gates_pass(result)
    assert result["defect_witness"] == {"present": True, "valid": False}
    assert all(obligation_ok(o) for o in result["obligations"])


def test_defect_witness_with_sorry_is_not_valid(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a defect witness of the right type whose proof uses `sorry`: the axioms decide
    project = fixtures.build_with_sorry_defect_witness(engine_a_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "defect-sorry")
    assert_stage_fields(result)
    assert_gates_pass(result)
    assert result["defect_witness"] == {"present": True, "valid": False}


def test_defect_witness_of_the_right_type_is_valid_for_this_stage(audit_bin, engine_a_build,
                                                                  trusted_fingerprint):
    # catches: a type comparison that can never succeed (a witness of the exact required type with
    # allowed axioms must be valid). The witness is forged with the kernel check off, so the kernel
    # replay (a separate check) fails: the witness fields do not depend on it.
    project = fixtures.build_with_forged_defect_witness(engine_a_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "defect-forged")
    assert_stage_fields(result)
    assert result["defect_witness"] == {"present": True, "valid": True}
    assert result["replay_ok"] is False
    assert "Aegis.Proofs.defect_witness" in result["replay_error"]
