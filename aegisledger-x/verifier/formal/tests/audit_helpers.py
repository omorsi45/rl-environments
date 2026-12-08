"""Helpers shared by the audit tests (`test_audit_trusted.py`, `test_audit_replay.py`)."""

import json
import uuid
from pathlib import Path

from verifier.formal import audit_tool
from verifier.formal.tests.conftest import REPO, aegis_build

OBLIGATIONS = REPO / "specification" / "obligations.json"
# the design fields later tasks fill in; they are present and null until then
LATER_FIELDS = ("engine_ok", "main_ok", "dependency_ok", "dependency_violations")
OBLIGATION_KEYS = {"theorem", "present", "type_ok", "axioms", "axioms_ok", "counted", "reason"}
DEFECT_KEYS = {"present", "type_ok", "axioms_ok", "valid"}
ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
REPLAY_FIELDS = ("replay_ok", "replay_error", "replay_error_kind", "replay_checked", "replay_skipped",
                 "replay_obligations_checked")


def run_audit(audit_bin, project, fingerprint, name="audit"):
    out = aegis_build() / "fixtures" / f"{name}-{uuid.uuid4().hex[:8]}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    result = audit_tool.audit(project, fingerprint, OBLIGATIONS, out, binary=audit_bin)
    assert "timeout" not in result, result
    assert json.loads(out.read_text()) == result
    return result


def assert_stage_fields(result):
    """The shape of this stage's output: every field is present, the fields of later stages are
    null, and `ok` is false when a check of this stage failed and null (undetermined: the checks
    of later stages do not exist yet) when none did."""
    assert set(result) >= {"ok", "modules_ok", "modules_reason", "trusted_equal", "trusted_reason",
                           *REPLAY_FIELDS, *LATER_FIELDS}
    for field in LATER_FIELDS:
        assert result[field] is None, field
    obligations = result["obligations"]
    if obligations is None:
        # the environment was not loaded (the import itself failed): nothing can be audited, and
        # that is a failed module check
        assert result["defect_witness"] is None
        assert result["modules_ok"] is False and result["trusted_equal"] is False
        assert result["trusted_reason"] == "the environment was not loaded"
        failed = True
    else:
        assert [o["theorem"] for o in obligations] == [e["theorem"] for e in
                                                       json.loads(OBLIGATIONS.read_text())]
        assert all(set(o) == OBLIGATION_KEYS for o in obligations)
        assert set(result["defect_witness"]) == DEFECT_KEYS
        # `counted` is exactly "present, right type, allowed axioms and the replay succeeded"
        for o in obligations:
            assert o["counted"] is bool(obligation_ok(o) and result["replay_ok"]), o
            if not result["replay_ok"]:
                assert "replay failed" in o["reason"], o
        failed = not (result["modules_ok"] and result["trusted_equal"] and result["replay_ok"]
                      and all(obligation_ok(o) for o in obligations))
    assert result["ok"] is (False if failed else None), result["ok"]
    # the kind of a replay error is present exactly when there is an error
    assert (result["replay_error_kind"] is None) == result["replay_ok"], result["replay_error_kind"]
    assert result["replay_error_kind"] in (None, "kernel", "deep_recursion", "other")


def obligation_ok(o):
    return o["present"] and o["type_ok"] and o["axioms_ok"]


def obligation(result, oid):
    """The entry of `result["obligations"]` whose theorem is `Aegis.Proofs.<oid>_...`."""
    hits = [o for o in result["obligations"] if o["theorem"].startswith(f"Aegis.Proofs.{oid}_")]
    assert len(hits) == 1, oid
    return hits[0]


def assert_gates_pass(result):
    """The gate fields (not the obligations) are all true."""
    assert_modules_pass(result)
    assert_trusted_pass(result)
    assert_replay_pass(result)


def assert_modules_pass(result):
    assert result["modules_ok"] is True and result["modules_reason"] is None


def assert_trusted_pass(result):
    assert result["trusted_equal"] is True and result["trusted_reason"] is None


def assert_replay_pass(result):
    assert result["replay_ok"] is True and result["replay_error"] is None
    assert isinstance(result["replay_checked"], int) and result["replay_checked"] > 0


def trusted_names(fingerprint):
    return {c["name"] for c in json.loads(Path(fingerprint).read_text())["constants"]}


def modules_of(audit_bin, project, *roots):
    """`{module: [constant names]}` of every `Aegis.*` module imported by the root modules `roots`
    of the build at `project` (the `modules` command of the tool)."""
    args = ["modules", "--project", str(project)]
    if roots:
        args += ["--roots", ",".join(roots)]
    return json.loads(audit_tool.run_tool(audit_bin, *args))["aegis"]
