"""Engine B (`reference_solutions/snapshot_oriented` merged with `reference_solutions/common`, the
independent alternative reference engine) graded end to end by `python -m verifier.formal.grade`,
the same way `test_grade.py` grades engine A: local-authoring mode, the default fingerprint (the
grader builds and fingerprints `specification/` itself) and the default behavioral budget.

Slow: one clean build, the audit and the whole behavioral suite (about 11 minutes on the authoring
host, almost all of it the suite's `second` family).
"""

import json

import pytest

from authoring.testsupport import scratch
from verifier.formal.tests import fixtures
from verifier.formal.tests.conftest import REPO
from verifier.formal.tests.test_grade import OIDS, OUTPUTS, STEPS, assert_reward_shape, grade

pytestmark = pytest.mark.slow

FAMILIES = {"fixed", "single", "second", "interrupted", "property"}
ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}


@pytest.fixture(scope="module")
def engine_b_graded():
    with scratch.Scope("engine_b_graded") as owner:
        with owner.active():
            graded = grade(fixtures.engine_b_submission(), "engine-b")
        yield graded


def test_engine_b_gets_reward_1(engine_b_graded):
    # catches: a pipeline step that rejects engine B although it is correct (the policy on B's own
    # proof files, the clean build, the audit's gates and kernel replay of B's proofs, a
    # behavioral case or the budget: B's suite is about twice as long as A's), a count that is
    # not 17, and output files that are missing
    graded = engine_b_graded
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
    assert [s["step"] for s in graded.log["steps"]] == STEPS
    for name in ("assemble", "policy-lean", "build", "audit", "behavioral"):
        step = graded.step(name)
        assert step["status"] == "ok" and step["exit_code"] == 0 and step["command"], step
    policy = graded.file("policy.json")
    assert policy["ok"] is True and policy["python"] == {"ok": True, "violations": []}
    assert policy["lean"]["ok"] is True and policy["lean"]["violations"] == []


def test_the_graded_tree_is_engine_b_with_the_shared_lemmas_only(engine_b_graded):
    # catches: a fixture that grades engine A (or a tree with A's files or an authoring overlay)
    # under engine B's name, and an assembler that drops or ignores one of B's files
    assembly = engine_b_graded.file("assembly.json")
    copied = assembly["copied"]
    assert assembly["ignored"] == [] and assembly["overlaid"] == []
    assert "Aegis/Impl/Snapshot/Engine.lean" in copied and "Aegis/Proofs/SnapshotB/Instance.lean" in copied
    assert not any("/Journal/" in rel or "/Kit/" in rel for rel in copied), copied
    assert not any(rel.endswith(("Sanity.lean", "CouplingChecks.lean")) for rel in copied), copied
    assert [rel for rel in copied if rel.startswith("Aegis/Proofs/Common/")] == ["Aegis/Proofs/Common/AbsLemmas.lean"]


def test_every_obligation_of_engine_b_is_replayed_with_the_allowed_axioms(engine_b_graded):
    # catches: an obligation counted under another name than the one `obligations.json` fixes, one
    # whose proof uses an axiom outside the three allowed ones (`sorryAx` included), and an audit
    # that counts obligations without replaying them in the kernel
    audit = engine_b_graded.file("audit.json")
    names = [entry["theorem"] for entry in json.loads((REPO / "specification" / "obligations.json").read_text())]
    rows = audit["obligations"]
    assert [row["theorem"] for row in rows] == names
    for row in rows:
        assert row["present"] and row["type_ok"] and row["axioms_ok"] and row["counted"], row
        assert set(row["axioms"]) <= ALLOWED_AXIOMS, row
    assert audit["replay_ok"] is True and audit["replay_obligations_checked"] == 17


def test_engine_b_passes_every_behavioral_family_within_the_budget(engine_b_graded):
    # catches: a suite run that skipped a family or stopped at the budget (a `resource:` failure
    # is a failed case, but a family missing from the results would not be one)
    behavioral = engine_b_graded.file("behavioral.json")
    assert behavioral["failures"] == [] and behavioral["passed"] == engine_b_graded.reward["behavioral_passed"]
    assert set(behavioral["families"]) == FAMILIES
    assert all(fam["passed"] == fam["total"] > 0 for fam in behavioral["families"].values()), behavioral["families"]
    budget = float(engine_b_graded.step("behavioral")["command"][-1])
    assert budget == 2400 and behavioral["seconds"] < budget
