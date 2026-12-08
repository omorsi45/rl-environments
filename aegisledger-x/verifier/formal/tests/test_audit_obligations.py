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
        assert o["counted"] is True, o
        assert set(o["axioms"]) <= ALLOWED_AXIOMS, o
        assert "sorryAx" not in o["axioms"]
    # the walk really reaches the axioms: the 17 proofs use classical reasoning somewhere
    assert any(o["axioms"] for o in result["obligations"])
    assert result["defect_witness"] == {"present": False, "type_ok": False, "axioms_ok": False,
                                        "valid": False}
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
    assert o05["counted"] is False
    others_ok(result, "o05")
    assert result["ok"] is False


def test_native_decide_is_not_counted(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a `native_decide` proof being counted. Lean v4.36.0 adds an auxiliary AXIOM
    # `<theorem>._native.native_decide.ax_1_1 : decide p = true` (NOT `Lean.ofReduceBool`); the
    # kernel replay accepts the proof, and the allowed-axiom set check rejects the auxiliary axiom,
    # so the obligation is not counted (`axioms_ok` false, `counted` false). The check is on the
    # allowed-set verdict, not on one axiom name; the exact name is pinned only to record the
    # observed outcome.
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
    assert o05["counted"] is False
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
    assert result["defect_witness"] == {"present": True, "type_ok": False, "axioms_ok": True,
                                        "valid": False}
    assert all(obligation_ok(o) for o in result["obligations"])


def test_defect_witness_with_sorry_is_not_valid(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a defect witness of the right type whose proof uses `sorry`: the axioms decide
    project = fixtures.build_with_sorry_defect_witness(engine_a_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "defect-sorry")
    assert_stage_fields(result)
    assert_gates_pass(result)
    # the statement is elaborated from source, so it must match the required type (type_ok), while
    # `sorryAx` makes the axioms not ok
    assert result["defect_witness"] == {"present": True, "type_ok": True, "axioms_ok": False,
                                        "valid": False}


def test_forged_defect_witness_has_the_right_type_but_is_not_valid(audit_bin, engine_a_build,
                                                                   trusted_fingerprint):
    # catches: a type comparison that can never succeed (type_ok must be true for a witness whose
    # type is the elaborated statement `Aegis.Proofs.defectStmt`), and a `valid` that ignores the
    # kernel replay. The witness is forged with the kernel check off: type and axioms are fine, the
    # replay fails, so `valid` is false.
    project = fixtures.build_with_forged_defect_witness(engine_a_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "defect-forged")
    assert_stage_fields(result)
    assert result["defect_witness"] == {"present": True, "type_ok": True, "axioms_ok": True,
                                        "valid": False}
    assert result["replay_ok"] is False
    assert "Aegis.Proofs.defect_witness" in result["replay_error"]


def test_replay_failure_means_no_obligation_is_counted(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a grader that counts obligations whose statement and axioms look fine while the
    # kernel replay of the build failed (a forged theorem under `skipKernelTC`): every row is
    # `counted` false and says why
    project = fixtures.build_with_skip_kernel_false_theorem(engine_a_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-replay-failed")
    assert_stage_fields(result)
    assert result["replay_ok"] is False
    assert len(result["obligations"]) == 17
    for o in result["obligations"]:
        assert obligation_ok(o), o  # statement and axioms alone look fine
        assert o["counted"] is False, o
        assert "replay failed" in o["reason"], o
    assert result["ok"] is False


def test_a_missing_obligation_is_reported(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: an audit that skips an obligation the build does not define
    project = fixtures.build_without_obligation(engine_a_build, "o07")
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-missing")
    assert_stage_fields(result)
    assert_gates_pass(result)
    o07 = obligation(result, "o07")
    assert o07["present"] is False and o07["type_ok"] is False
    assert o07["axioms"] is None and o07["axioms_ok"] is False
    assert o07["counted"] is False
    assert "missing" in o07["reason"]
    others_ok(result, "o07")
    assert result["ok"] is False


def test_metadata_in_a_statement_does_not_change_the_comparison(audit_bin, engine_a_build,
                                                                trusted_fingerprint):
    # catches: a type comparison that is not up to `mdata` (o01 is stated under `no_index`, o02 with
    # `no_index` nested in the argument; both elaborate to types holding mdata nodes)
    project = fixtures.build_with_mdata_statements(engine_a_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "obl-mdata")
    assert_stage_fields(result)
    assert_gates_pass(result)
    for oid in ("o01", "o02"):
        o = obligation(result, oid)
        assert o["type_ok"] is True and o["counted"] is True, o
    assert all(o["counted"] for o in result["obligations"])
