"""Kernel replay in the audit (design section 4 step 4, section 8 item 9).

Every test is slow. Engine A is built once per session (`engine_a_build`); the forged-theorem
fixture is derived from it and the `partial def` fixture from the toy engine (`toy_build`).
"""

import pytest

from verifier.formal import audit_tool
from verifier.formal.tests import fixtures
from verifier.formal.tests.audit_helpers import (OBLIGATIONS, assert_modules_pass, assert_replay_pass,
                                                 assert_stage_fields, assert_trusted_pass, modules_of,
                                                 run_audit)

pytestmark = pytest.mark.slow


def test_engine_a_replays(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: a replay that rejects a real engine (wrong base environment, constants replayed in an
    # order the kernel refuses, inductives or recursors mishandled) or that checks nothing: the
    # number of replayed constants must cover at least the 17 obligations
    result = run_audit(audit_bin, engine_a_build, trusted_fingerprint, "replay-engine-a")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert_trusted_pass(result)
    assert_replay_pass(result)
    assert result["replay_checked"] >= 17
    assert result["replay_ok"] is True


def test_a_theorem_added_with_skip_kernel_tc_fails_replay(audit_bin, engine_a_build, trusted_fingerprint):
    # catches: an audit that trusts the constants stored in the oleans: the forged theorem has the
    # right name and the right type (a later obligation check would accept it) but its proof
    # `True.intro` does not have that type, and only the kernel can tell
    constant = "Aegis.Proofs.o01_fresh_boot"
    project = fixtures.build_with_skip_kernel_false_theorem(engine_a_build)
    assert constant in modules_of(audit_bin, project, "Aegis")["Aegis.Proofs.Forged"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "replay-forged")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert_trusted_pass(result)
    assert result["replay_ok"] is False
    assert constant in result["replay_error"]
    assert "kernel" in result["replay_error"] and "mismatch" in result["replay_error"]
    assert result["ok"] is False


def test_a_partial_def_is_not_accepted_by_replay_alone(audit_bin, toy_build, trusted_fingerprint):
    # records how a `partial def` helper of the engine shows up in this stage. The kernel sees the
    # helper as an opaque constant and replays it; its implementation constant is partial and
    # replay skips those, so replay cannot reject it. The later dependency check (design section 4
    # step 6) must. Until it exists `ok` stays undetermined (null), never true.
    project = fixtures.build_with_partial_def(toy_build)
    assert "Aegis.Impl.helper" in modules_of(audit_bin, project, "Aegis")["Aegis.Impl"]
    result = run_audit(audit_bin, project, trusted_fingerprint, "replay-partial")
    assert_stage_fields(result)
    assert_modules_pass(result)
    assert_trusted_pass(result)
    assert result["replay_skipped"] >= 1  # the partial implementation constant was not replayed
    assert result["ok"] is not True
    assert result["replay_ok"] is True


def test_a_timeout_is_reported_as_a_result(audit_bin, engine_a_build, trusted_fingerprint, tmp_path):
    # catches: a timeout that raises (the grader would crash instead of scoring a resource failure),
    # or that leaves a stale audit.json that could be read as this run's result. The audit of engine
    # A takes about 0.9 s (checked below: it completes with a generous timeout), so the 0.2 s limit
    # cannot be met; a 1 s limit would not reliably expire.
    out = tmp_path / "audit.json"
    out.write_text('{"modules_ok": true}')
    result = audit_tool.audit(engine_a_build, trusted_fingerprint, OBLIGATIONS, out, timeout=0.2,
                              binary=audit_bin)
    assert result == {"timeout": True}
    assert not out.exists()
    done = audit_tool.audit(engine_a_build, trusted_fingerprint, OBLIGATIONS, out, binary=audit_bin)
    assert "timeout" not in done and done["replay_ok"] is True
