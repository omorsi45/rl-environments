"""Audit loading, the module whitelist and trusted equality (design section 4 steps 1-3 and 9).

Every test is slow (real Lean builds or imports). Engine A is built once per session
(`engine_a_build`); fixtures that change a trusted source file or the module graph start from the
toy engine's build (`toy_build`), which has no proofs, so they rebuild in seconds.
"""

import json
import shutil
import uuid
from pathlib import Path

import pytest

from authoring.testsupport import scratch
from verifier.formal import audit_tool
from verifier.formal.tests import fixtures
from verifier.formal.tests.audit_helpers import (OBLIGATIONS, assert_modules_pass, assert_replay_pass,
                                                 assert_stage_fields, assert_trusted_pass, modules_of,
                                                 run_audit, trusted_names)
from verifier.formal.tests.conftest import aegis_build

pytestmark = pytest.mark.slow


# ---- the passing cases -----------------------------------------------------------------------

def test_engine_a_passes_modules_and_trusted_equality(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a whitelist that rejects the solver modules of a real engine (Aegis.Impl.*,
    # Aegis.Proofs.*), or a trusted comparison that differs between the specification-only build
    # that made the fingerprint and the full build of a submission
    result = run_audit(audit_bin, engine_a_build, trusted_fingerprint, "engine-a")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert_trusted_pass(result)
    assert_replay_pass(result)


def test_toy_engine_passes_too(audit_bin, toy_build, trusted_fingerprint):
    # catches: a toy-engine base that is not equal to the pristine trusted build (it is the base of
    # the build fixtures below, so a failure here would make every one of their results
    # meaningless)
    result = run_audit(audit_bin, toy_build, trusted_fingerprint, "toy")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert_trusted_pass(result)
    assert_replay_pass(result)


# ---- the fingerprint differs from the build --------------------------------------------------

def test_an_altered_fingerprint_entry_fails_trusted_equality(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a comparison that checks names only, not the serialization
    constant = "Aegis.Runtime.parseNat"
    assert constant in trusted_names(trusted_fingerprint)
    altered = fixtures.fingerprint_with_altered_entry(trusted_fingerprint, constant)
    result = run_audit(audit_bin, engine_a_build, altered, "fp-altered")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "altered" in result["trusted_reason"] and constant in result["trusted_reason"]


def test_a_removed_fingerprint_entry_fails_trusted_equality(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a comparison that only looks up fingerprint entries in the build and never looks for
    # a trusted constant the fingerprint does not list (the build then has an extra constant)
    constant = "Aegis.Spec.WholeSystemRefinement"
    assert constant in trusted_names(trusted_fingerprint)
    removed = fixtures.fingerprint_without_entry(trusted_fingerprint, constant)
    result = run_audit(audit_bin, engine_a_build, removed, "fp-removed")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "extra" in result["trusted_reason"] and constant in result["trusted_reason"]


def test_an_extra_fingerprint_entry_fails_trusted_equality(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a comparison that never reports a trusted constant missing from the build
    constant = "Aegis.Spec.NoSuchTrustedConstant"
    assert constant not in trusted_names(trusted_fingerprint)
    extra = fixtures.fingerprint_with_extra_entry(trusted_fingerprint, constant)
    result = run_audit(audit_bin, engine_a_build, extra, "fp-extra")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "missing" in result["trusted_reason"] and constant in result["trusted_reason"]


def test_a_fingerprint_of_another_lean_version_fails_trusted_equality(audit_bin, toy_build,
                                                                      trusted_fingerprint):
    # catches: comparing serializations made by a different Lean as if they were comparable
    data = json.loads(Path(trusted_fingerprint).read_text())
    data["lean_version"] = "0.0.1"
    other = scratch.own(aegis_build() / "fixtures" / f"fp-version-{uuid.uuid4().hex[:8]}.json")
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text(json.dumps(data))
    result = run_audit(audit_bin, toy_build, other, "fp-version")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "0.0.1" in result["trusted_reason"]


# ---- the build differs from the specification ------------------------------------------------

def test_an_altered_trusted_definition_fails_trusted_equality(audit_bin, toy_build, trusted_fingerprint):
    # catches: a check that is satisfied by a tampered trusted module (here one digit literal of
    # the trusted number parser) because it compares only the fingerprint file with itself
    constant = "Aegis.Runtime.parseNat"
    assert constant in trusted_names(trusted_fingerprint)
    project = fixtures.build_with_altered_trusted_literal(toy_build)
    result = run_audit(audit_bin, project, trusted_fingerprint, "build-altered")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "altered" in result["trusted_reason"] and constant in result["trusted_reason"]


def test_an_extra_constant_in_a_trusted_module_fails_trusted_equality(audit_bin, toy_build,
                                                                      trusted_fingerprint):
    # catches: a check that compares only the constants the fingerprint knows and so lets a trusted
    # module gain a definition (for example a lemma or an instance the solver can then use)
    constant = "Aegis.Runtime.sneakyExtra"
    assert constant not in trusted_names(trusted_fingerprint)
    project = fixtures.build_with_extra_trusted_constant(toy_build)
    assert constant in modules_of(audit_bin, project)["Aegis.Runtime.Codec"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "build-extra")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "extra" in result["trusted_reason"] and constant in result["trusted_reason"]


def test_an_extra_trusted_module_without_constants_fails_trusted_equality(audit_bin, toy_build,
                                                                         trusted_fingerprint):
    # catches: a check that compares constants only: a trusted module that defines nothing (here
    # `Aegis.Runtime.Hooks`, a comment, imported by `Aegis.Runtime`) leaves every constant equal,
    # but the set of trusted modules differs from the fingerprint's
    module = "Aegis.Runtime.Hooks"
    project = fixtures.build_with_extra_trusted_module(toy_build)
    assert modules_of(audit_bin, project)[module] == []
    result = run_audit(audit_bin, project, trusted_fingerprint, "build-extra-module")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "module" in result["trusted_reason"] and module in result["trusted_reason"]
    assert "constant" not in result["trusted_reason"]  # every constant is still equal


def test_a_changed_import_of_a_trusted_module_fails_trusted_equality(audit_bin, toy_build,
                                                                     trusted_fingerprint):
    # catches: a trusted-equality check that compares constants and module names only: the build's
    # `Aegis.Runtime` imports less than the fingerprint says (the same fixture shape as an import
    # added to the build, without a rebuild)
    extra = fixtures.fingerprint_with_extra_import(trusted_fingerprint, "Aegis.Runtime", "Aegis.Spec")
    result = run_audit(audit_bin, toy_build, extra, "fp-extra-import")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert "Aegis.Runtime" in result["trusted_reason"] and "Aegis.Spec" in result["trusted_reason"]
    assert "imports" in result["trusted_reason"]
    assert "constant" not in result["trusted_reason"]


def test_a_fingerprint_module_missing_from_the_build_fails_trusted_equality(audit_bin, toy_build,
                                                                           trusted_fingerprint):
    # catches: the same check in the other direction: the fingerprint lists a trusted module the
    # build does not have
    module = "Aegis.NoSuchTrusted"
    assert module not in json.loads(Path(trusted_fingerprint).read_text())["trusted_modules"]
    extra = fixtures.fingerprint_with_extra_module(trusted_fingerprint, module)
    result = run_audit(audit_bin, toy_build, extra, "fp-extra-module")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert result["trusted_equal"] is False
    assert module in result["trusted_reason"]


# ---- the module whitelist ------------------------------------------------------------------------

def test_a_module_outside_the_whitelist_fails_modules_ok(audit_bin, toy_build, trusted_fingerprint):
    # catches: a whitelist that accepts any `Aegis.*` module (a solver cannot add one through the
    # assembler, but a wrongly assembled tree could)
    project = fixtures.build_with_extra_module(toy_build)
    assert (project / ".lake" / "build" / "lib" / "lean" / "Aegis" / "Extra.olean").is_file()
    result = run_audit(audit_bin, project, trusted_fingerprint, "extra-module")
    assert_stage_fields(result)
    assert result["modules_ok"] is False
    assert "Aegis.Extra" in result["modules_reason"]
    assert_trusted_pass(result)


def test_a_project_module_with_a_core_name_fails_modules_ok(audit_bin, toy_build, trusted_fingerprint):
    # catches: a whitelist by name prefix alone: a project module called `Lean.Evil` starts with the
    # core prefix `Lean` but is not a toolchain module. The toolchain library comes first on the
    # search path, so the import itself fails; that must read as a failed audit, with the module
    # named, and not as a pass or a crash.
    project = fixtures.build_with_core_named_module(toy_build)
    assert (project / ".lake" / "build" / "lib" / "lean" / "Lean" / "Evil.olean").is_file()
    result = run_audit(audit_bin, project, trusted_fingerprint, "core-named")
    assert_stage_fields(result)
    assert result["modules_ok"] is False
    assert "Lean.Evil" in result["modules_reason"]
    assert result["trusted_equal"] is False and result["trusted_reason"]


def test_a_build_that_cannot_be_loaded_fails_both_checks(audit_bin, toy_build, trusted_fingerprint):
    # catches: a tool that crashes (no audit.json) or passes when the environment cannot be loaded;
    # a missing module olean of the submission must read as a failed audit
    project = scratch.own(aegis_build() / "fixtures" / f"unloadable-{uuid.uuid4().hex[:8]}")
    project.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(toy_build, project, symlinks=True)
    victim = project / ".lake" / "build" / "lib" / "lean" / "Aegis" / "Proofs.olean"
    assert victim.is_file()
    victim.unlink()
    result = run_audit(audit_bin, project, trusted_fingerprint, "unloadable")
    assert_stage_fields(result)
    assert result["modules_ok"] is False and "importing Aegis and Main failed" in result["modules_reason"]
    assert result["trusted_equal"] is False and result["trusted_reason"]
    assert result["replay_ok"] is False and "not loaded" in result["replay_error"]


def test_a_module_named_implx_fails_modules_ok(audit_bin, toy_build, trusted_fingerprint):
    # catches: a whitelist that matches `Aegis.Impl*` by string prefix instead of by name
    # components: `Aegis.ImplX` is not under `Aegis.Impl`, so its constant is not a solver constant
    # and the module is not allowed (and it is not replayed as one either)
    constant = "Aegis.ImplX.value"
    project = fixtures.build_with_implx_module(toy_build)
    assert constant in modules_of(audit_bin, project, "Aegis")["Aegis.ImplX"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "implx")
    assert_stage_fields(result)
    assert result["modules_ok"] is False
    assert "Aegis.ImplX" in result["modules_reason"]
    assert_trusted_pass(result)
    assert_replay_pass(result)


# ---- inputs -------------------------------------------------------------------------------------

def test_a_missing_fingerprint_is_an_error_and_leaves_no_stale_output(audit_bin, toy_build, tmp_path):
    # catches: a stale audit.json from an earlier run being read as this run's result when the tool
    # fails on its input
    out = tmp_path / "audit.json"
    out.write_text('{"modules_ok": true, "trusted_equal": true}')
    with pytest.raises(RuntimeError, match="fingerprint"):
        audit_tool.audit(toy_build, tmp_path / "no-such-fingerprint.json", OBLIGATIONS, out,
                         binary=audit_bin)
    assert not out.exists()
