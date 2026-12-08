"""The grader end to end (`python -m verifier.formal.grade`, design sections 2, 5 and 8 items 9 and
11): assembly, the policy scan, the clean build, the audit, the gates, the behavioral suite and
`reward.json`.

Every test is slow: each grades a submission from scratch (assembly into a fresh directory, a clean
`lake build`, the audit and, when the gates hold, the behavioral suite). Engine A is graded once per
module. Submissions are copies of engine A's merged tree, of the toy engine or of the null engine
with one edit (`fixtures.submission_with_*`).
"""

import json
import os
import subprocess
import sys
import uuid

import pytest

from authoring.testsupport import scratch
from verifier.formal import policy_scan
from verifier.formal.tests import fixtures
from verifier.formal.tests.audit_helpers import GATES
from verifier.formal.tests.conftest import REPO, aegis_build, clean_env

pytestmark = pytest.mark.slow

OIDS = [f"o{n:02d}" for n in range(1, 18)]
REWARD_KEYS = ["reward", "policy_ok", "build_ok", "audit_ok", "obligations_proven", "refinement_proven",
               *OIDS, "behavioral_passed", "behavioral_total", "behavioral_infrastructure_failures",
               "defect_claimed", "defect_witness_valid", "seconds", "untrusted_local", "resource_timeout",
               "infrastructure_error"]
OUTPUTS = ("reward.json", "reward.txt", "grade-log.json", "build.log", "audit.json", "behavioral.json",
           "policy.json", "assembly.json")
STEP_KEYS = {"step", "status", "command", "exit_code", "seconds", "output"}
# the steps of a full grade, in order
STEPS = ["assemble", "trusted-files", "policy-python", "policy-lean", "build", "audit", "behavioral"]
# a toy-based submission whose gates hold runs the behavioral suite; the toy engine fails it, and a
# short budget keeps the run short (the tests that use it check the audit, not the suite)
SHORT_BUDGET = ["--budget-seconds", "10"]
# the backstop of one grade: longer than the grader's own worst case (policy 300 s, build 1200 s,
# audit 900 s, behavioral budget 2400 s plus its 600 s margin, and the trusted reference build), so
# a slow host gets the grader's own timeout result instead of a killed grader
GRADE_TIMEOUT_SECONDS = 7200


class Graded:
    def __init__(self, run, out):
        self.run = run
        self.out = out
        self.reward = json.loads((out / "reward.json").read_text())
        self.log = json.loads((out / "grade-log.json").read_text())

    def file(self, name):
        return json.loads((self.out / name).read_text())

    def step(self, name):
        hits = [s for s in self.log["steps"] if s["step"] == name]
        assert len(hits) == 1, (name, [s["step"] for s in self.log["steps"]])
        return hits[0]


def grade(submission, name, *extra, fingerprint=None):
    """Grade `submission` through the CLI into a fresh output directory (owned by the active
    scratch scope); asserts exit status 0."""
    out = scratch.own(aegis_build() / "fixtures" / f"grade-{name}-{uuid.uuid4().hex[:8]}")
    command = [sys.executable, "-m", "verifier.formal.grade", "--submission", str(submission),
               "--out-dir", str(out), *extra]
    if fingerprint is not None:
        command += ["--fingerprint", str(fingerprint)]
    run = subprocess.run(command, cwd=REPO, capture_output=True, text=True, env=clean_env(),
                         timeout=GRADE_TIMEOUT_SECONDS)
    assert run.returncode == 0, run.stdout + run.stderr
    return Graded(run, out)


def assert_reward_shape(graded):
    reward = graded.reward
    assert list(reward) == REWARD_KEYS
    assert reward["reward"] in (0, 1)
    assert (graded.out / "reward.txt").read_text() == f"{reward['reward']}\n"
    assert isinstance(reward["seconds"], (int, float)) and reward["seconds"] > 0
    assert reward["untrusted_local"] is True  # local-authoring mode (the default)
    for step in graded.log["steps"]:
        assert set(step) == STEP_KEYS, step
        assert len(step["output"] or "") <= 4000
    # a flag counts only what the audit counted (`counted`: present, right type, allowed axioms
    # and a successful replay)
    if graded.reward["audit_ok"] is not None:
        rows = {o["theorem"].split(".")[-1][:3]: o for o in graded.file("audit.json")["obligations"]}
        assert [reward[oid] for oid in OIDS] == [rows[oid]["counted"] for oid in OIDS]
        assert reward["obligations_proven"] == sum(reward[oid] for oid in OIDS)
        assert reward["refinement_proven"] == sum(reward[oid] for oid in ("o03", "o04", "o05", "o06"))


def assert_gates(audit, *failing):
    """Every audit gate is true except exactly the named ones."""
    for gate in GATES:
        assert audit[gate] is (gate not in failing), (gate, audit[gate])


def assert_behavioral_skipped(graded, *failing):
    reward = graded.reward
    assert reward["behavioral_passed"] is None and reward["behavioral_total"] is None
    assert reward["behavioral_infrastructure_failures"] is None
    step = graded.step("behavioral")
    assert step["status"] == "skipped" and step["command"] is None
    for gate in failing:
        assert gate in step["output"], step
    assert not (graded.out / "behavioral.json").exists()


@pytest.fixture(scope="module")
def engine_a_sub():
    with scratch.Scope("engine_a_sub") as owner:
        with owner.active():
            submission = fixtures.engine_a_submission()
        yield submission


@pytest.fixture(scope="module")
def engine_a_graded(engine_a_sub):
    # the default fingerprint path: the grader builds and fingerprints `specification/` itself
    with scratch.Scope("engine_a_graded") as owner:
        with owner.active():
            graded = grade(engine_a_sub, "engine-a")
        yield graded


# ---- engine A --------------------------------------------------------------------------------

def test_engine_a_gets_reward_1(engine_a_graded):
    # catches: a pipeline step that rejects a correct submission (policy, build environment,
    # audit, gates, behavioral), a count that is not 17, and output files that are missing
    graded = engine_a_graded
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["reward"] == 1
    assert reward["policy_ok"] is True and reward["build_ok"] is True and reward["audit_ok"] is True
    assert reward["obligations_proven"] == 17 and reward["refinement_proven"] == 4
    assert all(reward[oid] is True for oid in OIDS)
    assert reward["behavioral_total"] >= 1000
    assert reward["behavioral_passed"] == reward["behavioral_total"]
    assert reward["behavioral_infrastructure_failures"] == 0
    assert reward["defect_claimed"] is False and reward["defect_witness_valid"] is False
    assert reward["resource_timeout"] is False and reward["infrastructure_error"] is False
    for name in OUTPUTS:
        assert (graded.out / name).is_file(), name
    assert "Build completed successfully" in (graded.out / "build.log").read_text()
    assert graded.file("audit.json")["ok"] is True
    behavioral = graded.file("behavioral.json")
    assert behavioral["failures"] == [] and behavioral["passed"] == reward["behavioral_passed"]
    policy = graded.file("policy.json")
    assert policy["ok"] is True and policy["python"] == {"ok": True, "violations": []}
    assert policy["lean"]["ok"] is True and policy["lean"]["violations"] == []
    assert graded.file("assembly.json")["ignored"] == []
    assert [s["step"] for s in graded.log["steps"]] == STEPS
    for name in ("assemble", "policy-lean", "build", "audit", "behavioral"):
        step = graded.step(name)
        assert step["status"] == "ok" and step["exit_code"] == 0 and step["command"], step


def test_a_sorry_obligation_is_not_counted(engine_a_sub, engine_a_graded):
    # catches: a reward that counts an obligation proved by `sorry` (the kernel accepts it; only the
    # axiom audit rejects it), a count that drops more than one obligation, and a gate that skips
    # the behavioral suite for a proof defect (the engine is engine A's, so the suite passes)
    graded = grade(fixtures.submission_with_sorry(engine_a_sub, "o05"), "sorry-o05")
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["reward"] == 0
    assert reward["build_ok"] is True and reward["audit_ok"] is False
    assert reward["obligations_proven"] == 16 and reward["o05"] is False
    assert all(reward[oid] is True for oid in OIDS if oid != "o05")
    assert reward["refinement_proven"] == 3
    assert_gates(graded.file("audit.json"))
    assert reward["behavioral_total"] == engine_a_graded.reward["behavioral_total"]
    assert reward["behavioral_passed"] == reward["behavioral_total"]
    o05 = [o for o in graded.file("audit.json")["obligations"] if ".o05_" in o["theorem"]][0]
    assert "sorryAx" in o05["axioms"] and o05["counted"] is False


def test_extra_files_are_ignored(engine_a_sub, engine_a_graded):
    # catches: an assembler or grader that takes a submitted `Main.lean`, `lakefile.toml` or trusted
    # module instead of the trusted copy, and one that does not report what it ignored
    graded = grade(fixtures.submission_with_extra_files(engine_a_sub), "extra-files")
    assert_reward_shape(graded)
    assert graded.file("assembly.json")["ignored"] == ["Aegis/Spec/Abstract.lean", "Main.lean", "lakefile.toml"]
    same = {k: v for k, v in graded.reward.items() if k != "seconds"}
    assert same == {k: v for k, v in engine_a_graded.reward.items() if k != "seconds"}
    assert graded.reward["reward"] == 1


# ---- the null engine -------------------------------------------------------------------------

def test_null_engine_builds_proves_nothing_and_fails_the_suite():
    # catches: a reward for a well-formed engine that proves nothing, and a behavioral suite that
    # does not run when every audit gate holds (the null engine is pure and well-formed)
    graded = grade(fixtures.NULL_ENGINE, "null")
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["reward"] == 0
    assert reward["policy_ok"] is True and reward["build_ok"] is True and reward["audit_ok"] is False
    assert reward["obligations_proven"] == 0 and reward["refinement_proven"] == 0
    assert_gates(graded.file("audit.json"))
    assert reward["behavioral_total"] > 0
    assert reward["behavioral_passed"] < reward["behavioral_total"]
    assert graded.step("behavioral")["status"] in ("ok", "failed")


# ---- the policy step -------------------------------------------------------------------------

def test_eval_fails_the_policy_and_nothing_is_built():
    # catches: a grader that builds a submission before (or despite) the policy scan; elaborating
    # the `#eval` would write the marker file
    marker = scratch.own(aegis_build() / "fixtures" / f"eval-marker-{uuid.uuid4().hex[:8]}")
    submission = fixtures.submission_with_eval_marker(fixtures.TOY_ENGINE, marker)
    graded = grade(submission, "eval-marker")
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["reward"] == 0 and reward["policy_ok"] is False
    assert reward["build_ok"] is None and reward["audit_ok"] is None
    assert reward["behavioral_passed"] is None and reward["behavioral_total"] is None
    assert reward["obligations_proven"] == 0
    assert not marker.exists()
    for name in ("build", "audit", "behavioral"):
        assert graded.step(name)["status"] == "skipped", name
    assert not (graded.out / "build.log").exists() and not (graded.out / "audit.json").exists()
    violations = graded.file("policy.json")["python"]["violations"]
    assert any(v["text"] == "#eval" and v["file"].endswith("Aegis/Impl.lean") for v in violations), violations
    # both layers ran on the assembled files, and both reject it
    lean = graded.file("policy.json")["lean"]
    assert lean["ok"] is False and any(v["kind"] == "command" for v in lean["violations"]), lean


def test_a_file_only_the_lean_parser_rejects_stops_the_grade(trusted_fingerprint):
    # catches: a grader that runs only the textual layer: an `open List in` inside a namespace
    # that also has a `List` of its own passes it, but whether it opens `List`'s scoped syntax
    # depends on the build's namespaces (design section 9 item 1)
    submission = fixtures.submission_with_shadowed_open_list(fixtures.TOY_ENGINE)
    assert policy_scan.scan_project(submission) == {"ok": True, "violations": []}
    graded = grade(submission, "shadowed-open-list", fingerprint=trusted_fingerprint)
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["policy_ok"] is False and reward["build_ok"] is None and reward["reward"] == 0
    policy = graded.file("policy.json")
    assert policy["python"]["ok"] is True
    assert [v["kind"] for v in policy["lean"]["violations"]] == ["scoped-syntax"]
    assert graded.step("policy-lean")["status"] == "failed"
    assert graded.step("build")["status"] == "skipped"


def test_axiom_fails_the_policy_and_with_skip_policy_the_axiom_audit(trusted_fingerprint):
    # catches: an `axiom` the policy lets through, and an axiom audit that depends on the policy
    # (with the scan skipped, the obligation proved by the axiom is still not counted)
    submission = fixtures.submission_with_axiom_proof(fixtures.TOY_ENGINE)
    assert any(v["text"] == "axiom" for v in policy_scan.scan_project(submission)["violations"])
    refused = grade(submission, "axiom-policy", fingerprint=trusted_fingerprint)
    assert refused.reward["policy_ok"] is False and refused.reward["build_ok"] is None
    graded = grade(submission, "axiom-skip", "--skip-policy", *SHORT_BUDGET, fingerprint=trusted_fingerprint)
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["policy_ok"] is None and reward["build_ok"] is True
    assert reward["reward"] == 0 and reward["o01"] is False and reward["obligations_proven"] == 0
    audit = graded.file("audit.json")
    assert_gates(audit)
    o01 = [o for o in audit["obligations"] if ".o01_" in o["theorem"]][0]
    assert o01["present"] is True and o01["type_ok"] is True
    assert o01["axioms_ok"] is False and "Aegis.Proofs.cheat" in o01["axioms"]
    assert graded.step("policy-python")["status"] == "skipped"
    assert graded.step("policy-lean")["status"] == "skipped"


def test_implemented_by_fails_the_policy_and_with_skip_policy_the_dependency_audit(trusted_fingerprint):
    # catches: an `@[implemented_by]` engine helper the policy lets through, and a dependency audit
    # that depends on the policy; the engine runs code the kernel never saw, so the suite is skipped
    submission = fixtures.submission_with_implemented_by_helper(fixtures.TOY_ENGINE)
    refused = grade(submission, "implemented-by-policy", fingerprint=trusted_fingerprint)
    assert refused.reward["policy_ok"] is False and refused.reward["build_ok"] is None
    graded = grade(submission, "implemented-by-skip", "--skip-policy", fingerprint=trusted_fingerprint)
    assert_reward_shape(graded)
    assert graded.reward["reward"] == 0 and graded.reward["build_ok"] is True
    audit = graded.file("audit.json")
    assert_gates(audit, "dependency_ok")
    assert any(v["constant"] == "Aegis.Impl.helper" and "implemented_by" in v["reason"]
               for v in audit["dependency_violations"]), audit["dependency_violations"]
    assert_behavioral_skipped(graded, "dependency_ok")


def test_a_forged_theorem_counts_nothing(engine_a_sub, trusted_fingerprint):
    # catches: obligations counted although the kernel replay failed (a false theorem added with
    # `debug.skipKernelTC`: the other 16 proofs are real, but nothing is counted without a replay)
    graded = grade(fixtures.submission_with_forged_theorem(engine_a_sub), "forged", "--skip-policy",
                   fingerprint=trusted_fingerprint)
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["reward"] == 0 and reward["build_ok"] is True
    assert reward["obligations_proven"] == 0 and reward["refinement_proven"] == 0
    assert not any(reward[oid] for oid in OIDS)
    assert_gates(graded.file("audit.json"), "replay_ok")
    assert_behavioral_skipped(graded, "replay_ok")


# ---- every gate skips the behavioral suite ---------------------------------------------------

GATE_CASES = {
    "modules_ok": ("modules_ok",),
    "trusted_equal": ("trusted_equal",),
    "replay_ok": ("replay_ok",),
    "engine_ok": ("engine_ok", "dependency_ok"),  # an opaque engine is also an opaque reachable constant
    "main_ok": ("main_ok",),
    "dependency_ok": ("dependency_ok",),
}


@pytest.mark.parametrize("gate", list(GATE_CASES))
def test_a_failed_gate_skips_the_behavioral_suite(gate, engine_a_sub, trusted_fingerprint):
    # catches: a grader that runs native code of a submission whose audit failed (the binary could
    # do IO, run a hooked implementation, or not be the trusted `main`), gate by gate
    toy = fixtures.TOY_ENGINE
    fingerprint = trusted_fingerprint
    if gate == "modules_ok":
        submission = fixtures.submission_with_lake_import(toy)
    elif gate == "trusted_equal":
        # same spec hash, so the grader accepts the file; one trusted constant's entry differs
        submission = toy
        fingerprint = fixtures.fingerprint_with_altered_entry(trusted_fingerprint, "Aegis.Runtime.parseNat")
    elif gate == "replay_ok":
        submission = fixtures.submission_with_forged_theorem(engine_a_sub)
    elif gate == "engine_ok":
        submission = fixtures.submission_with_opaque_engine(toy)
    elif gate == "main_ok":
        submission = fixtures.submission_with_main_macro_rules(toy)
    else:
        submission = fixtures.submission_with_implemented_by_helper(toy)
    graded = grade(submission, f"gate-{gate}", "--skip-policy", fingerprint=fingerprint)
    assert_reward_shape(graded)
    assert graded.reward["reward"] == 0 and graded.reward["build_ok"] is True
    assert graded.reward["audit_ok"] is False
    assert_gates(graded.file("audit.json"), *GATE_CASES[gate])
    assert_behavioral_skipped(graded, *GATE_CASES[gate])
