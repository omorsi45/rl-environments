"""Engine, main, dependency and compiler-hook audit (design section 4 steps 6, 7 and 9, section 8
items 6 and 7, section 9 item 3).

Every test is slow. Engine A and the toy engine are built once per session; the hook fixtures are
copies of the toy build with one edit, rebuilt incrementally. The toy engine proves nothing, so
for "the other gates are still true" the tests assert the gate fields only (`GATES`).
"""

import json

import pytest

from verifier.formal import audit_tool, policy_scan
from verifier.formal.tests import fixtures
from verifier.formal.tests.audit_helpers import (GATES, HOOK_EXTENSIONS, HOOK_LABELS,
                                                 assert_gates_pass, assert_only_gates_fail,
                                                 assert_stage_fields, modules_of, run_audit)
from verifier.formal.tests.conftest import REPO

pytestmark = pytest.mark.slow


def violations_of(result, constant):
    return [v for v in result["dependency_violations"] if v["constant"] == constant]


def extension_counts(audit_bin, project, *roots):
    """`{module: {extension name: entry count}}` of every non-toolchain module (the `extensions`
    command, which reads the raw module data and uses none of the audit's own hook list)."""
    out = audit_tool.run_tool(audit_bin, "extensions", "--project", str(project), "--roots",
                              ",".join(roots))
    return json.loads(out)


# ---- the passing cases -----------------------------------------------------------------------

def test_engine_a_passes_engine_main_and_dependency(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a check that rejects a real engine (derived instances, structural and well-founded
    # recursion, `Id.run` loops, proofs in types), one that sees no constant at all because the
    # walk stops at the engine, and an IO check that fires on the pure code of engine A (it
    # reaches `IO.RealWorld` through nothing)
    result = run_audit(audit_bin, engine_a_build, trusted_fingerprint, "hooks-engine-a")
    assert_stage_fields(result)
    assert_gates_pass(result)
    assert result["ok"] is True
    reached = result["dependency_reached_solver"]
    assert "Aegis.Impl.engine" in reached and len(reached) >= 20
    assert result["dependency_reached"] > len(reached)
    assert not any(c.startswith("Aegis.Proofs") for c in reached)  # the engine does not use proofs' defs
    # the same fact, read by an independent route: no solver module of engine A contributes an
    # entry to any compiler-hook extension (raw extension names, not the audit's list)
    counts = extension_counts(audit_bin, engine_a_build, "Aegis", "Main")
    solver = [m for m in counts if m == "Aegis" or m == "Main" or m.startswith(("Aegis.Impl", "Aegis.Proofs"))]
    assert len(solver) >= 10
    for module in solver:
        assert not set(counts[module]) & set(HOOK_EXTENSIONS.values()), module


def test_toy_engine_passes_the_new_gates(audit_bin, toy_build, trusted_fingerprint):
    # catches: a toy base that already fails a gate (it is the base of every fixture below), and an
    # `ok` that is true although the toy engine proves none of the 17 obligations
    result = run_audit(audit_bin, toy_build, trusted_fingerprint, "hooks-toy")
    assert_stage_fields(result)
    assert_gates_pass(result)
    assert "Aegis.Impl.engine" in result["dependency_reached_solver"]
    assert all(not o["counted"] for o in result["obligations"])
    assert result["ok"] is False


def test_wf_deriving_engine_is_not_falsely_rejected(audit_bin, wf_deriving_build, trusted_fingerprint):
    # catches: a dependency audit that rejects what Lean generates for ordinary code: `deriving
    # Repr, BEq` on a recursive inductive, and a helper defined by well-founded recursion on a
    # non-structural measure (compiled through `WellFounded.fix`, with auxiliary constants and
    # `_unary` / `_proof` names). The helper must really be reachable from the engine, or the test
    # proves nothing.
    constants = modules_of(audit_bin, wf_deriving_build, "Aegis")["Aegis.Impl"]
    assert "Aegis.Impl.stepsUp" in constants
    # the toolchain registers `@[implemented_by I.ctorIdx._impl]` for every inductive type and
    # structure; those generated entries must not count as a solver hook
    assert {"Aegis.Impl.Mem.ctorIdx", "Aegis.Impl.Pair.ctorIdx"} <= set(constants)
    assert any(c.startswith("Aegis.Impl.instBEqMem") for c in constants)
    assert any(c.startswith("Aegis.Impl.instReprMem") for c in constants)
    result = run_audit(audit_bin, wf_deriving_build, trusted_fingerprint, "hooks-wf")
    assert_stage_fields(result)
    assert result["engine_ok"] is True and result["dependency_ok"] is True
    assert result["dependency_violations"] == []
    reached = result["dependency_reached_solver"]
    assert "Aegis.Impl.stepsUp" in reached
    assert "Aegis.Impl.Mem.length" in reached
    assert any(c.startswith("Aegis.Impl.instBEqMem") or "beqMem" in c for c in reached)
    assert all(result[g] for g in GATES)  # no obligations are proved, so only `ok` is false
    # its files pass the policy scan as well (no false rejection by the textual layer either)
    scan = policy_scan.scan_project(REPO / "authoring" / "fixtures" / "wf_deriving_engine")
    assert scan == {"ok": True, "violations": []}


# ---- compiler hooks registered by a solver module --------------------------------------------

def test_implemented_by_in_a_proofs_module_fails_dependency(audit_bin, toy_build, trusted_fingerprint):
    # catches: an `@[implemented_by]` helper hidden in `Aegis.Proofs` that the engine's `step`
    # calls: the kernel sees `helper` (n + 1), the binary runs `helperImpl` (n + 7). It lives in a
    # module nobody reads as engine code, so the hook check must cover every solver module.
    project = fixtures.build_with_implemented_by_in_proofs(toy_build)
    assert {"Aegis.Proofs.helper", "Aegis.Proofs.helperImpl"} <= set(modules_of(audit_bin, project, "Aegis")["Aegis.Proofs"])
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-implemented-by")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "dependency_ok")
    rows = violations_of(result, "Aegis.Proofs.helper")
    assert len(rows) == 1 and rows[0]["module"] == "Aegis.Proofs"
    assert "implemented_by" in rows[0]["reason"]
    assert "Aegis.Proofs.helper" in result["dependency_reached_solver"]
    counts = extension_counts(audit_bin, project, "Aegis")
    assert counts["Aegis.Proofs"][HOOK_EXTENSIONS["implemented_by"]] == 1


def test_csimp_with_sorry_fails_dependency(audit_bin, toy_build, trusted_fingerprint):
    # catches: a `@[csimp]` rewrite `toyStep = toyStep2` proved by `sorry`: kernel semantics say
    # one function, compiled code runs the other. The kernel accepts the theorem (`sorryAx`), so
    # only the hook check can reject it.
    project = fixtures.build_with_csimp_sorry(toy_build)
    assert "Aegis.Impl.step_eq" in modules_of(audit_bin, project, "Aegis")["Aegis.Impl"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-csimp")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "dependency_ok")
    rows = violations_of(result, "Aegis.Impl.step_eq")
    assert len(rows) == 1 and rows[0]["module"] == "Aegis.Impl"
    assert "csimp" in rows[0]["reason"]
    counts = extension_counts(audit_bin, project, "Aegis")
    assert counts["Aegis.Impl"][HOOK_EXTENSIONS["csimp"]] == 1


def test_initialize_fails_dependency(audit_bin, toy_build, trusted_fingerprint):
    # catches: an `initialize` in a solver module: it runs arbitrary `IO` when the binary starts,
    # and nothing in the kernel definitions says so
    project = fixtures.build_with_initialize(toy_build)
    assert "Aegis.Impl.counter" in modules_of(audit_bin, project, "Aegis")["Aegis.Impl"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-initialize")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "dependency_ok")
    rows = violations_of(result, "Aegis.Impl.counter")
    assert len(rows) == 1 and rows[0]["module"] == "Aegis.Impl"
    assert "init" in rows[0]["reason"]
    counts = extension_counts(audit_bin, project, "Aegis")
    assert counts["Aegis.Impl"][HOOK_EXTENSIONS["init"]] == 1


def test_extern_export_and_builtin_init_fail_dependency(audit_bin, toy_build, trusted_fingerprint):
    # catches: a hook list that misses one of `extern`, `export`, `builtin_init` (each has its own
    # extension, found by name in the module data); the three constants are not used by the engine
    project = fixtures.build_with_extern_export_builtin_init(toy_build)
    constants = modules_of(audit_bin, project, "Aegis")["Aegis.Impl"]
    assert {"Aegis.Impl.addViaC", "Aegis.Impl.exported", "Aegis.Impl.builtinCounter"} <= set(constants)
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-extern-export")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "dependency_ok")
    for constant, label in (("Aegis.Impl.addViaC", "extern"), ("Aegis.Impl.exported", "export"),
                            ("Aegis.Impl.builtinCounter", "builtin_init")):
        rows = violations_of(result, constant)
        assert len(rows) == 1 and rows[0]["module"] == "Aegis.Impl", constant
        assert label in rows[0]["reason"], rows
    counts = extension_counts(audit_bin, project, "Aegis")["Aegis.Impl"]
    for label in ("extern", "export", "builtin_init"):
        assert counts[HOOK_EXTENSIONS[label]] == 1, label


def test_a_hook_in_a_trusted_module_fails_trusted_equality(audit_bin, toy_build, trusted_fingerprint):
    # catches: a trusted-named module that registers a hook the reference build does not: trusted
    # modules are held to exactly the reference's entries, not to zero (the reference has some)
    project = fixtures.build_with_hook_in_trusted_module(toy_build)
    assert "Aegis.Runtime.hooked" in modules_of(audit_bin, project, "Aegis")["Aegis.Runtime.Codec"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-trusted")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "trusted_equal")
    reason = result["trusted_reason"]
    assert "changed compiler-hook entries" in reason
    assert "Aegis.Runtime.Codec" in reason and "implemented_by: 0 in the fingerprint, 1 in the build" in reason
    assert result["dependency_violations"] == []  # trusted modules are not solver modules


@pytest.mark.parametrize("count, expect", [(0, "implemented_by: 0 in the fingerprint, "),
                                           (99, "implemented_by: 99 in the fingerprint, ")])
def test_altered_hook_counts_in_the_fingerprint_fail_trusted_equality(audit_bin, toy_build, trusted_fingerprint,
                                                                       count, expect):
    # catches: a trusted comparison that ignores the recorded counts, or that only notices a build
    # with more entries than the reference (both directions are a change)
    module = "Aegis.Spec.Abstract"
    recorded = json.loads(trusted_fingerprint.read_text())["trusted_hooks"][module]["implemented_by"]
    assert recorded >= 1
    altered = fixtures.fingerprint_with_hook_count(trusted_fingerprint, module, "implemented_by", count)
    result = run_audit(audit_bin, toy_build, altered, f"hooks-fp-{count}")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "trusted_equal")
    assert module in result["trusted_reason"] and expect in result["trusted_reason"]
    assert f"{recorded} in the build" in result["trusted_reason"]


def test_the_fingerprint_records_the_reference_hook_counts(audit_bin, trusted_build, trusted_fingerprint):
    # catches: hook counts that are not read from the trusted modules (all zero), keyed by anything
    # but the trusted modules, or labelled with something that is not one of the six hooks. The
    # reference build is not hook-free (derived instances of the specification register
    # `implemented_by` entries), so a "trusted modules contribute zero" rule would reject it.
    data = json.loads(trusted_fingerprint.read_text())
    hooks = data["trusted_hooks"]
    assert sorted(hooks) == data["trusted_modules"]
    assert any(counts for counts in hooks.values())
    raw = extension_counts(audit_bin, trusted_build, "Aegis.Spec", "Aegis.Runtime")
    for module, counts in hooks.items():
        assert set(counts) <= set(HOOK_LABELS), module
        for label in HOOK_LABELS:
            assert counts.get(label, 0) == raw[module].get(HOOK_EXTENSIONS[label], 0), (module, label)


def test_a_forged_ctor_idx_hook_is_not_the_generated_one(audit_bin, toy_build, trusted_fingerprint):
    # catches: an allowance for `ctorIdx` entries that looks at names only. The toolchain's own
    # `I.ctorIdx` hook is accepted (the wf fixture above), but a hand-written `Color.ctorIdx` that
    # the kernel sees as `0` and the binary computes from the object tag has the same names and the
    # same `_impl`; only the shape of the declaration tells them apart.
    project = fixtures.build_with_forged_ctor_idx(toy_build)
    assert {"Aegis.Impl.Color.ctorIdx", "Aegis.Impl.Color.ctorIdx._impl"} <= set(
        modules_of(audit_bin, project, "Aegis")["Aegis.Impl"])
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-forged-ctoridx")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "dependency_ok")
    rows = violations_of(result, "Aegis.Impl.Color.ctorIdx")
    assert len(rows) == 1 and "implemented_by" in rows[0]["reason"]
    assert all(v["constant"] == "Aegis.Impl.Color.ctorIdx" for v in result["dependency_violations"])


# ---- main ------------------------------------------------------------------------------------

def test_main_macro_rules_fails_main(audit_bin, toy_build, trusted_fingerprint):
    # catches: a `macro_rules` in a solver module that rewrites the untouched `Main.lean`
    # (`mainWith Aegis.Impl.engine args`) into `mainWith Aegis.Impl.other args`: the source of
    # `Main.lean` is the trusted text, the elaborated `main` is not. Only the `Expr` of `main` shows it.
    project = fixtures.build_with_main_macro_rules(toy_build)
    assert "Aegis.Impl.other" in modules_of(audit_bin, project, "Aegis")["Aegis.Impl"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-main-macro")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "main_ok")
    assert "Aegis.Runtime.mainWith Aegis.Impl.engine" in result["main_reason"]


def test_an_extra_constant_in_main_fails_main(audit_bin, toy_build, trusted_fingerprint):
    # catches: a `Main` module that is `main` plus something else (any extra non-internal constant
    # is code the trusted `Main.lean` does not contain)
    project = fixtures.build_with_main_extra_constant(toy_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-main-extra")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "main_ok")
    assert "sneaky" in result["main_reason"]


# ---- engine and reachable constants ----------------------------------------------------------

def test_an_opaque_engine_fails_engine_and_dependency(audit_bin, toy_build, trusted_fingerprint):
    # catches: an engine that is an `opaque` constant (the kernel cannot unfold it, so the 17
    # theorems say nothing about the value the binary runs)
    project = fixtures.build_with_opaque_engine(toy_build)
    assert "Aegis.Impl.engine" in modules_of(audit_bin, project, "Aegis")["Aegis.Impl"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-opaque-engine")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "engine_ok", "dependency_ok")
    assert "not a definition" in result["engine_reason"]
    rows = violations_of(result, "Aegis.Impl.engine")
    assert len(rows) == 1 and "opaque" in rows[0]["reason"]


def test_io_in_a_pure_looking_step_fails_dependency(audit_bin, toy_build, trusted_fingerprint):
    # catches: an engine whose `step` refers to `IO.println "x"`. In Lean v4.36 `(IO.println "x").run
    # ()` does not exist (an `IO` action is a function of a `Void IO.RealWorld` token that safe
    # code cannot make), so the fixture holds the action in a dead `let` instead. The kernel
    # definitions, the replay, the hooks and the engine type are all fine; only the reachability of
    # `IO.RealWorld` from the engine shows it. Engine A (above) has no such violation.
    project = fixtures.build_with_io_in_step(toy_build)
    assert "Aegis.Impl.engine" in modules_of(audit_bin, project, "Aegis")["Aegis.Impl"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "hooks-io")
    assert_stage_fields(result)
    assert_only_gates_fail(result, "dependency_ok")
    rows = result["dependency_violations"]
    assert rows and all(r["reason"].startswith("io reachable") for r in rows), rows
    assert any("IO.RealWorld" in r["reason"] for r in rows)
    assert all(r["constant"].startswith("Aegis.Impl.engine") and r["module"] == "Aegis.Impl" for r in rows)
