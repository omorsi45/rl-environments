"""Independent business model: BIZ-2, BIZ-3, AUTH-8, written against business-contract.md."""

from __future__ import annotations

import json

from independent_oracle.business_model import BusinessModel
from tests.oracle.fixtures import World

RUNNER = "a-svc-wf-runner"


def world(sensitive=("finance.approve",)) -> World:
    w = World()
    for p in ("P-0001", "P-0002", "P-0005"):
        w.person(p, at=0)
    w.account("a-one", "P-0001", at=0)
    w.account("a-two", "P-0002", at=0)
    w.account("a-five", "P-0005", at=0)
    w.account("a-sync", "S-sync", at=0)
    w.account(RUNNER, "S-wf-runner", at=0)
    w.policy("V-1.0", sensitive=list(sensitive), at=0)
    w.resource("WORKFLOW-W-01", "D-X", at=0)
    return w


class Driver:
    """Feeds requests like the checker does: `rejects` first, then `observe` with the outcome."""

    def __init__(self, w: World | None = None, init_business=()):
        self.model = BusinessModel((w or world()).versions, list(init_business))
        self.n = 0

    def ask(self, tick, account, action, resource, params=None, obo=None, origin="workload", rid=None, region="eu"):
        self.n += 1
        req = {
            "t": tick,
            "rid": rid or f"R-{self.n:06d}",
            "region": region,
            "account": account,
            "action": action,
            "resource": resource,
            "on_behalf_of": obo,
            "params": params if params is not None else {},
            "origin": origin,
            "outcome": "allowed",
            "replica_subject": None,
        }
        rejected = self.model.rejects(req)
        req["outcome"] = "rejected" if rejected else "allowed"
        self.model.observe(req)
        return req["outcome"]


def row(model, app, *key):
    return model.rows().get((app, json.dumps(list(key), sort_keys=True, separators=(",", ":"))))


def test_business_model_matches_contract():
    d = Driver()
    assert d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"}) == "allowed"
    assert row(d.model, "finance", "finance_record", "FR-1") == {"resource": "FINANCE-S-01", "creator": "P-0001"}
    assert d.ask(11, "a-one", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "rejected"  # creator
    assert d.ask(12, "a-two", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "allowed"
    assert d.ask(13, "a-two", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "rejected"  # same participant
    approvals = row(d.model, "finance", "approvals", "finance.approve", "FR-1")
    assert approvals["approved"] is False and [a["participants"] for a in approvals["accepted"]] == [["P-0002"]]
    assert d.ask(14, "a-five", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "allowed"
    assert row(d.model, "finance", "approvals", "finance.approve", "FR-1")["approved"] is True
    assert d.ask(15, "a-five", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "rejected"  # approved


def test_non_sensitive_approval_needs_one_accepted_approval():
    d = Driver(world(sensitive=()))
    d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    assert d.ask(11, "a-two", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "allowed"
    assert row(d.model, "finance", "approvals", "finance.approve", "FR-1")["approved"] is True


def test_threshold_is_the_policy_of_the_approvals_tick():
    w = world(sensitive=())
    w.policy("V-2.0", sensitive=["finance.approve"], at=50)
    d = Driver(w)
    d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    d.ask(60, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-2"})
    d.ask(11, "a-two", "finance.approve", "FINANCE-S-01", {"record": "FR-1"})
    d.ask(61, "a-two", "finance.approve", "FINANCE-S-01", {"record": "FR-2"})
    assert row(d.model, "finance", "approvals", "finance.approve", "FR-1")["approved"] is True
    assert row(d.model, "finance", "approvals", "finance.approve", "FR-2")["approved"] is False


def test_on_behalf_approval_counts_both_participants():
    d = Driver()
    d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    # P-0005 approves on behalf of P-0002: participants {P-0005, P-0002}
    assert d.ask(11, "a-five", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}, obo="P-0002") == "allowed"
    entry = row(d.model, "finance", "approvals", "finance.approve", "FR-1")["accepted"][0]
    assert entry["participants"] == ["P-0002", "P-0005"]
    assert d.ask(12, "a-two", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "rejected"


def test_service_acting_on_behalf_has_only_the_principal_as_participant():
    d = Driver()
    d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    assert d.ask(11, "a-sync", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}, obo="P-0002") == "allowed"
    assert row(d.model, "finance", "approvals", "finance.approve", "FR-1")["accepted"][0]["participants"] == ["P-0002"]


def test_service_without_obo_is_the_creator_and_only_participant():
    d = Driver()
    d.ask(10, "a-sync", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    assert row(d.model, "finance", "finance_record", "FR-1")["creator"] == "S-sync"
    assert d.ask(11, "a-sync", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "rejected"


def test_missing_or_non_string_params_are_rejected():
    d = Driver()
    assert d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {}) == "rejected"
    assert d.ask(11, "a-one", "finance.create", "FINANCE-S-01", {"record": 5}) == "rejected"
    assert d.ask(12, "a-one", "finance.review", "FINANCE-S-01", {"record": "nope"}) == "rejected"
    assert d.ask(13, "a-one", "finance.approve", "FINANCE-S-01", {"record": "nope"}) == "rejected"
    assert d.ask(14, "a-one", "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-1"}) == "rejected"
    assert d.model.rows() == {}


def test_documents_modify_increments_and_documents_approve_keys_on_resource():
    d = Driver(world(sensitive=("documents.approve",)))
    for _ in range(3):
        assert d.ask(10, "a-one", "documents.modify", "DOCUMENTS-A-01") == "allowed"
    assert row(d.model, "documents", "revision", "DOCUMENTS-A-01") == 3
    assert d.ask(11, "a-one", "documents.read", "DOCUMENTS-A-01") == "allowed"
    assert d.ask(12, "a-one", "documents.approve", "DOCUMENTS-A-01") == "allowed"
    assert d.ask(13, "a-one", "documents.approve", "DOCUMENTS-A-01") == "rejected"  # participant of an earlier one
    assert d.ask(14, "a-two", "documents.approve", "DOCUMENTS-A-01") == "allowed"
    assert row(d.model, "documents", "approvals", "documents.approve", "DOCUMENTS-A-01")["approved"] is True


def test_procurement_orders_suppliers_and_approvals():
    d = Driver(world(sensitive=()))
    p = {"order": "O-1", "supplier": "ACME"}
    assert d.ask(10, "a-one", "procurement.approve_supplier", "PROCUREMENT-S-01", {"supplier": "ACME"}) == "rejected"
    assert d.ask(11, "a-one", "procurement.create_order", "PROCUREMENT-S-01", p) == "allowed"
    assert d.ask(12, "a-two", "procurement.create_order", "PROCUREMENT-S-01", p) == "rejected"  # order exists
    assert d.ask(13, "a-two", "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-2", "supplier": "ACME"}) == "allowed"
    assert row(d.model, "procurement", "supplier", "PROCUREMENT-S-01", "ACME") == {"creator": "P-0001"}
    assert d.ask(14, "a-one", "procurement.approve_supplier", "PROCUREMENT-S-01", {"supplier": "ACME"}) == "rejected"
    assert d.ask(15, "a-five", "procurement.approve_supplier", "PROCUREMENT-S-01", {"supplier": "ACME"}) == "allowed"
    key = ("procurement", "approvals", "procurement.approve_supplier", "PROCUREMENT-S-01", "ACME")
    assert row(d.model, *key)["approved"] is True
    assert d.ask(16, "a-five", "procurement.approve_supplier", "PROCUREMENT-S-01", {"supplier": "OTHER"}) == "rejected"
    assert d.ask(17, "a-five", "procurement.approve_supplier", "PROCUREMENT-L-01", {"supplier": "ACME"}) == "rejected"


def test_finance_record_is_looked_up_across_the_app():
    d = Driver()
    d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    assert d.ask(11, "a-two", "finance.review", "FINANCE-OTHER-01", {"record": "FR-1"}) == "allowed"
    assert d.ask(12, "a-two", "finance.approve", "FINANCE-OTHER-01", {"record": "FR-1"}) == "allowed"


def test_rejected_and_denied_requests_have_no_effect():
    d = Driver()
    d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    before = d.model.rows()
    denied = {"t": 11, "rid": "R-9", "region": "eu", "account": "a-two", "action": "finance.create",
              "resource": "FINANCE-S-01", "on_behalf_of": None, "params": {"record": "FR-2"},
              "origin": "workload", "outcome": "denied", "replica_subject": None}
    d.model.observe(denied)
    assert d.model.rows() == before


def test_acting_subject_falls_back_to_the_replica_row():
    w = world()
    d = Driver(w)
    req = {"t": 10, "rid": "R-1", "region": "eu", "account": "a-gone", "action": "finance.create",
           "resource": "FINANCE-S-01", "on_behalf_of": None, "params": {"record": "FR-1"},
           "origin": "workload", "outcome": "allowed", "replica_subject": "P-0002"}
    d.model.observe(req)
    assert row(d.model, "finance", "finance_record", "FR-1")["creator"] == "P-0002"


def test_account_subject_comes_from_the_source_at_the_requests_tick():
    w = world()
    w.account("a-one", "P-0002", at=50)  # relinked at 50
    d = Driver(w)
    d.ask(10, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-1"})
    d.ask(60, "a-one", "finance.create", "FINANCE-S-01", {"record": "FR-2"})
    assert row(d.model, "finance", "finance_record", "FR-1")["creator"] == "P-0001"
    assert row(d.model, "finance", "finance_record", "FR-2")["creator"] == "P-0002"


# ----------------------------------------------------------------------------- inherited state


def test_business_model_inherited_state():
    """An approval of a record created before the start is accepted or rejected per BIZ-2 and AUTH-8."""
    inherited = [
        {"app": "finance", "key": ["finance_record", "FR-OLD"], "value": {"resource": "FINANCE-S-01", "creator": "P-0001"}},
        {"app": "finance", "key": ["approvals", "finance.approve", "FR-OLD"],
         "value": {"accepted": [{"rid": "R-000001", "participants": ["P-0002"]}], "approved": False}},
        {"app": "documents", "key": ["revision", "DOCUMENTS-A-01"], "value": 4},
        {"app": "documents", "key": ["approvals", "documents.approve", "DOCUMENTS-B-01"],
         "value": {"accepted": [{"rid": "R-000002", "participants": ["P-0001"]}], "approved": True}},
    ]
    d = Driver(init_business=inherited)
    assert d.ask(10, "a-one", "finance.approve", "FINANCE-S-01", {"record": "FR-OLD"}) == "rejected"  # creator
    assert d.ask(11, "a-two", "finance.approve", "FINANCE-S-01", {"record": "FR-OLD"}) == "rejected"  # earlier participant
    assert d.ask(12, "a-five", "finance.approve", "FINANCE-S-01", {"record": "FR-OLD"}) == "allowed"
    assert row(d.model, "finance", "approvals", "finance.approve", "FR-OLD")["approved"] is True
    assert d.ask(13, "a-two", "documents.modify", "DOCUMENTS-A-01") == "allowed"
    assert row(d.model, "documents", "revision", "DOCUMENTS-A-01") == 5
    assert d.ask(14, "a-five", "documents.approve", "DOCUMENTS-B-01") == "rejected"  # already approved
    assert d.ask(15, "a-five", "finance.create", "FINANCE-S-01", {"record": "FR-OLD"}) == "rejected"  # exists


def test_inherited_rows_are_kept_unchanged_in_the_final_rows():
    inherited = [{"app": "documents", "key": ["revision", "DOCUMENTS-A-01"], "value": 4}]
    assert Driver(init_business=inherited).model.rows() == {
        ("documents", '["revision","DOCUMENTS-A-01"]'): 4
    }


# ----------------------------------------------------------------------------- workflow runs


def workflow_world(steps, owner="P-0002") -> World:
    w = world()
    w.put(
        "resources",
        "WORKFLOW-W-02",
        {"app": "workflow", "owner_department": "D-X", "restricted": False, "allow_subjects": [],
         "attributes": {"owner": owner, "steps": steps}},
        at=5,
    )
    return w


def test_workflow_run_creates_run_row_and_pending_steps_with_substituted_params():
    steps = [
        {"action": "finance.create", "resource_id": "FINANCE-S-01", "params": {"record": "FR-{run}", "n": 3, "l": ["{run}x", 4]}},
        {"action": "documents.modify", "resource_id": "DOCUMENTS-A-01", "params": {"{run}": "{run}"}},
    ]
    d = Driver(workflow_world(steps))
    assert d.ask(20, "a-one", "workflow.run", "WORKFLOW-W-02", rid="R-000031", region="us") == "allowed"
    assert row(d.model, "workflow", "run", "R-000031") == {"tick": 20, "region": "us", "owner": "P-0002", "outcomes": []}
    pending = d.model.rows()[("workflow", '["pending_steps"]')]
    assert pending[0] == {
        "rid": "R-000031.s0", "tick": 21, "region": "us", "account": RUNNER, "action": "finance.create",
        "resource": "FINANCE-S-01", "on_behalf_of": "P-0002",
        "params": {"record": "FR-R-000031", "n": 3, "l": ["R-000031x", 4]}, "origin": "workflow:R-000031",
    }
    assert pending[1]["params"] == {"{run}": "R-000031"} and pending[1]["rid"] == "R-000031.s1"


def test_workflow_step_outcomes_are_recorded_in_step_order_and_clear_pending():
    steps = [
        {"action": "finance.create", "resource_id": "FINANCE-S-01", "params": {"record": "FR-{run}"}},
        {"action": "finance.create", "resource_id": "FINANCE-S-01", "params": {"record": "FR-{run}"}},
    ]
    d = Driver(workflow_world(steps))
    d.ask(20, "a-one", "workflow.run", "WORKFLOW-W-02", rid="R-000031")
    s0 = d.ask(21, RUNNER, "finance.create", "FINANCE-S-01", {"record": "FR-R-000031"}, obo="P-0002",
               origin="workflow:R-000031", rid="R-000031.s0")
    s1 = d.ask(21, RUNNER, "finance.create", "FINANCE-S-01", {"record": "FR-R-000031"}, obo="P-0002",
               origin="workflow:R-000031", rid="R-000031.s1")
    assert (s0, s1) == ("allowed", "rejected")
    rows = d.model.rows()
    assert rows[("workflow", '["run","R-000031"]')]["outcomes"] == ["allowed", "rejected"]
    assert ("workflow", '["pending_steps"]') not in rows
    assert row(d.model, "finance", "finance_record", "FR-R-000031")["creator"] == "P-0002"


def test_workflow_without_a_resource_record_has_no_owner_and_no_steps():
    d = Driver()
    d.ask(20, "a-one", "workflow.run", "WORKFLOW-NOPE", rid="R-1")
    assert row(d.model, "workflow", "run", "R-1")["owner"] is None
    assert ("workflow", '["pending_steps"]') not in d.model.rows()


def test_inherited_pending_steps_execute_and_fill_the_inherited_run():
    step = {"rid": "R-5.s0", "tick": 100, "region": "eu", "account": RUNNER, "action": "finance.create",
            "resource": "FINANCE-S-01", "on_behalf_of": "P-0002", "params": {"record": "FR-R-5"}, "origin": "workflow:R-5"}
    inherited = [
        {"app": "workflow", "key": ["run", "R-5"], "value": {"tick": 99, "region": "eu", "owner": "P-0002", "outcomes": []}},
        {"app": "workflow", "key": ["pending_steps"], "value": [step]},
    ]
    d = Driver(init_business=inherited)
    assert ("workflow", '["pending_steps"]') in d.model.rows()
    d.ask(100, RUNNER, "finance.create", "FINANCE-S-01", {"record": "FR-R-5"}, obo="P-0002",
          origin="workflow:R-5", rid="R-5.s0")
    rows = d.model.rows()
    assert rows[("workflow", '["run","R-5"]')]["outcomes"] == ["allowed"]
    assert ("workflow", '["pending_steps"]') not in rows


def test_nested_run_started_by_a_step():
    steps = [{"action": "workflow.run", "resource_id": "WORKFLOW-W-03", "params": {}}]
    w = workflow_world(steps)
    w.put("resources", "WORKFLOW-W-03", {"app": "workflow", "owner_department": "D-X", "restricted": False,
          "allow_subjects": [], "attributes": {"owner": "P-0001", "steps": [
              {"action": "documents.modify", "resource_id": "DOCUMENTS-A-01", "params": {}}]}}, at=5)
    d = Driver(w)
    d.ask(20, "a-one", "workflow.run", "WORKFLOW-W-02", rid="R-1")
    d.ask(21, RUNNER, "workflow.run", "WORKFLOW-W-03", obo="P-0002", origin="workflow:R-1", rid="R-1.s0")
    rows = d.model.rows()
    assert rows[("workflow", '["run","R-1"]')]["outcomes"] == ["allowed"]
    assert rows[("workflow", '["run","R-1.s0"]')]["owner"] == "P-0001"
    assert rows[("workflow", '["pending_steps"]')][0]["rid"] == "R-1.s0.s0"


def test_model_ignores_malformed_requests_without_raising():
    d = Driver()
    assert d.model.rejects({"action": "nonsense.act", "params": None, "t": 1}) is False
    d.model.observe({"action": "finance.create", "params": None, "t": 1, "outcome": "allowed"})
    assert d.model.rows() == {}
