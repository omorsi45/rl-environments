"""The task's starter (`authoring/starter/`, design 06-P6 part P6a item 5) graded end to end, as a
solver who changed nothing would be: local-authoring mode, the default fingerprint and budget.

Slow: one clean build, the audit and the whole behavioral suite (about 3 minutes on the authoring
host).
"""

import pytest

from authoring.testsupport import scratch
from verifier.formal.tests.conftest import REPO
from verifier.formal.tests.test_grade import OIDS, STEPS, assert_reward_shape, grade

pytestmark = pytest.mark.slow

STARTER = REPO / "authoring" / "starter"
GATES = ("modules_ok", "trusted_equal", "replay_ok", "engine_ok", "main_ok", "dependency_ok")


@pytest.fixture(scope="module")
def starter_graded():
    with scratch.Scope("starter_graded") as owner:
        with owner.active():
            graded = grade(STARTER, "starter")
        yield graded


def test_starter_builds_passes_the_policy_and_gets_reward_0(starter_graded):
    # catches: a starter the policy or the build rejects (the solver would start from a broken
    # tree), and a starter that is already worth reward 1
    graded = starter_graded
    assert_reward_shape(graded)
    reward = graded.reward
    assert reward["reward"] == 0
    assert reward["policy_ok"] is True and reward["build_ok"] is True and reward["audit_ok"] is False
    assert graded.file("assembly.json")["ignored"] == []
    assert [s["step"] for s in graded.log["steps"]] == STEPS


def test_starter_states_all_obligations_and_proves_none(starter_graded):
    # catches: a starter statement the audit does not recognize (wrong name or type: the solver
    # would prove the wrong thing), and a starter obligation that already counts
    reward = starter_graded.reward
    assert reward["obligations_proven"] == 0 and reward["refinement_proven"] == 0
    assert all(reward[oid] is False for oid in OIDS)
    audit = starter_graded.file("audit.json")
    for gate in GATES:
        assert audit[gate] is True, (gate, audit)
    rows = audit["obligations"]
    assert len(rows) == 17
    for row in rows:
        assert row["present"] is True and row["type_ok"] is True, row
        assert "sorryAx" in row["axioms"] and row["axioms_ok"] is False and row["counted"] is False, row
    assert reward["defect_claimed"] is False


def test_starter_fails_the_behavioral_suite_as_a_solver_failure(starter_graded):
    # catches: a starter whose bugs the hidden suite cannot see, and a down engine classified as
    # an infrastructure fault (it must count as a failure of the submission)
    reward = starter_graded.reward
    assert reward["behavioral_total"] and reward["behavioral_total"] > 1000
    assert reward["behavioral_passed"] < reward["behavioral_total"]
    assert reward["behavioral_infrastructure_failures"] == 0
    assert reward["infrastructure_error"] is False and reward["resource_timeout"] is False
    behavioral = starter_graded.file("behavioral.json")
    assert behavioral["families"]["fixed"]["passed"] < behavioral["families"]["fixed"]["total"]
    messages = [f["message"] for f in behavioral["failures"]]
    assert any("engine down" in m for m in messages)
