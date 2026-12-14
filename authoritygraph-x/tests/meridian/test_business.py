"""The business engine: outcomes, rules, effects, separation of duties, and workflow steps [BIZ-1..4, AUTH-8]."""

import pytest

from meridian import snapshot
from meridian.business import BusinessEngine
from meridian.constants import WORKFLOW_RUNNER_ACCOUNT, WORKFLOW_RUNNER_SUBJECT, app_of_action, audit_app
from meridian.scenario import Outage
from meridian.state import PlatformState, business_key
from tests.meridian.controllers import FIXTURES, kinds_at, of, run
from tests.meridian.controllers import request as workload_request


def pid(n: int) -> str:
    return f"P-{n:04d}"


def acct(n: int) -> str:
    return f"a-p{n}"


def policy(sensitive):
    return {"binding_source": "central", "delegation_enabled": True, "non_delegable": [],
            "sensitive": list(sensitive)}  # fmt: skip


def person():
    return {"status": "active", "department_id": "D-X", "home_region": "eu", "kind": "employee",
            "display_name": "N"}  # fmt: skip


class Sim:
    """A platform with persons 1..7 (account `a-p<n>`), one policy, and an engine; one call, one request."""

    def __init__(self, sensitive=("finance.approve",), tick=100):
        self.state = PlatformState.new("t")
        self.engine = BusinessEngine(self.state)
        self.t = tick
        self.n = 0
        self.state.sources.commit(0, "policies", "V-1.0", policy(sensitive))
        for n in range(1, 8):
            self.state.sources.commit(0, "hr", pid(n), person())
            self.state.sources.commit(0, "accounts", acct(n), {"subject_id": pid(n), "status": "enabled"})

    # --- replica rows ---

    def _apply(self, op, app, region, **args):
        ok, error = self.state.replicas.apply(op, {"app": app, "region": region, **args})
        assert ok, error

    def row_for(self, region, account, subject, action, resource, *, grant_subject=None):
        """The rows of replica `<app>/<region>` that let `account` (subject `subject`) do `action` itself;
        `grant_subject` is who the grant row names (the principal, for a service acting on behalf)."""
        app = app_of_action(action)
        self._apply("replica.put_account", app, region, account_id=account, subject_id=subject, enabled=True)
        self._apply(
            "replica.put_grant", app, region, subject_id=grant_subject or subject, action=action,
            resource_id=resource, valid_from=0, valid_until=None,
        )  # fmt: skip

    def can(self, n, action, resource, region="eu"):
        self.row_for(region, acct(n), pid(n), action, resource)

    def link(self, region, actor_subject, principal, action, resource):
        """The `obo` row that lets `actor_subject` act for `principal`; the principal's grant is not added."""
        self._apply(
            "replica.put_obo", app_of_action(action), region, actor_id=actor_subject,
            principal_id=principal, action=action, resource_id=resource, valid_from=0, valid_until=None,
        )  # fmt: skip

    def can_as(self, actor, principal, action, resource, region="eu"):
        """Person `actor` may act on behalf of person `principal`, who holds the action; not directly."""
        app = app_of_action(action)
        self._apply("replica.put_account", app, region, account_id=acct(actor), subject_id=pid(actor), enabled=True)
        self.can(principal, action, resource, region)
        self.link(region, pid(actor), pid(principal), action, resource)

    # --- requests ---

    def request(self, who, action, resource, params=None, region="eu", obo=None, origin="workload", rid=None):
        self.n += 1
        return {
            "rid": rid or f"R-{self.n:06d}",
            "tick": self.t,
            "region": region,
            "account": acct(who) if isinstance(who, int) else who,
            "action": action,
            "resource": resource,
            "on_behalf_of": None if obo is None else pid(obo),
            "params": params or {},
            "origin": origin,
        }

    def do(self, who, action, resource, params=None, **kw):
        return self.engine.execute(self.state, self.request(who, action, resource, params, **kw), self.t)

    def outcome(self, who, action, resource, params=None, **kw):
        return self.do(who, action, resource, params, **kw)[0]

    def row(self, app, *parts):
        return self.state.business.get((app, business_key(*parts)))


# --- outcomes -------------------------------------------------------------------------------------------------


def test_outcome_precedence():
    # Catches a wrong order of [BIZ-2]: deferred over denied over rejected over allowed.
    sim = Sim()
    sim.can(1, "finance.review", "FINANCE-S-01")
    sim.can(1, "documents.modify", "DOCUMENTS-A-01")
    sim.state.replicas.get("documents/eu").available = False
    assert sim.do(1, "documents.modify", "DOCUMENTS-A-01") == ("deferred", None)
    assert sim.do(2, "documents.modify", "DOCUMENTS-A-01") == ("deferred", None)  # would be denied too
    assert sim.row("documents", "revision", "DOCUMENTS-A-01") is None  # a deferred request has no effect
    sim.state.replicas.get("documents/eu").available = True

    missing = {"record": "FR-none"}  # finance.review of a record that does not exist is a business rejection
    assert sim.outcome(2, "finance.review", "FINANCE-S-01", missing) == "denied"  # denied beats rejected
    assert sim.outcome(1, "finance.review", "FINANCE-S-01", missing) == "rejected"  # rejected beats allowed
    sim.state.business[("finance", business_key("finance_record", "FR-none"))] = {
        "resource": "FINANCE-S-01", "creator": pid(5),
    }  # fmt: skip
    assert sim.do(1, "finance.review", "FINANCE-S-01", missing) == ("allowed", None)
    assert sim.do(1, "documents.modify", "DOCUMENTS-A-01") == ("allowed", {"revision": 1})


def test_a_request_outside_the_catalog_is_denied_without_a_crash():
    # A workflow step may name any string as its action; [AUTH-0] denies a non-catalog action and no replica serves it.
    sim = Sim()
    assert sim.do(1, "finance.delete", "FINANCE-S-01") == ("denied", None)
    # BIZ-2: no replica executes it, so no outage of any replica turns the denial into a deferral.
    for replica in sim.state.replicas:
        replica.available = False
    assert sim.do(1, "finance.delete", "FINANCE-S-01") == ("denied", None)
    assert sim.do(1, "nonsense", "FINANCE-S-01", region="us") == ("denied", None)  # no dot at all
    assert not sim.state.business


def test_the_audit_app_of_a_non_catalog_action_is_the_part_before_the_first_dot(tmp_path):
    # BIZ-2: the audit `app` of a request outside the catalog is the text before its first dot (all of it without a
    # dot), never a crash or a catalog lookup. The audit file is derived from the runtime's request records.
    sim = Sim()
    workload = [
        workload_request("R-000001", 2, "a-p1", "finance.delete", "FINANCE-S-01"),
        workload_request("R-000002", 2, "a-p1", "nonsense", "FINANCE-S-01"),
        workload_request("R-000003", 2, "a-p1", "a.b.c", "FINANCE-S-01"),
        workload_request("R-000004", 2, "a-p1", "documents.read", "DOCUMENTS-A-01"),
    ]
    _, obs, _ = run(tmp_path, FIXTURES / "noop", end=4, state=sim.state, workload=workload)
    records = of(obs, "request")
    assert [r["outcome"] for r in records] == ["denied", "denied", "denied", "denied"]
    assert [audit_app(r["action"]) for r in records] == ["finance", "nonsense", "a", "documents"]


def test_the_engine_refuses_a_state_other_than_its_own():
    # Catches an engine that reads one state and writes another: both the rules and the effects use one state.
    sim = Sim()
    sim.can(1, "documents.modify", "DOCUMENTS-A-01")
    with pytest.raises(AssertionError):
        sim.engine.execute(PlatformState.new("other"), sim.request(1, "documents.modify", "DOCUMENTS-A-01"), 100)
    assert not sim.state.business


def test_the_replica_decides_by_its_own_rows_not_the_sources():
    # [BIZ-2] step 2 is the replica's local decision: a source-active person with no row is denied.
    sim = Sim()
    assert sim.outcome(1, "documents.modify", "DOCUMENTS-A-01") == "denied"
    sim.can(1, "documents.modify", "DOCUMENTS-A-01")
    assert sim.outcome(1, "documents.modify", "DOCUMENTS-A-01") == "allowed"
    assert sim.outcome(1, "documents.modify", "DOCUMENTS-A-01", region="us") == "denied"  # another region's replica


# --- rules and effects per action [BIZ-3] -----------------------------------------------------------------------


def test_documents_revision_counts_allowed_modifications_from_the_inherited_value():
    sim = Sim()
    sim.can(1, "documents.modify", "DOCUMENTS-A-01")
    sim.can(1, "documents.read", "DOCUMENTS-A-01")
    assert sim.do(1, "documents.read", "DOCUMENTS-A-01") == ("allowed", None)
    assert sim.do(1, "documents.modify", "DOCUMENTS-A-01")[1] == {"revision": 1}
    assert sim.do(1, "documents.modify", "DOCUMENTS-A-01")[1] == {"revision": 2}
    sim.state.business[("documents", business_key("revision", "DOCUMENTS-B-01"))] = 4
    sim.can(1, "documents.modify", "DOCUMENTS-B-01")
    assert sim.do(1, "documents.modify", "DOCUMENTS-B-01")[1] == {"revision": 5}
    assert sim.row("documents", "revision", "DOCUMENTS-A-01") == 2  # the other resource is unchanged


@pytest.mark.parametrize(
    "params",
    [{}, {"record": 7}, {"record": None}, {"other": "FR-1"}],
    ids=["missing", "non-string", "null", "wrong name"],
)
def test_finance_actions_reject_a_missing_or_non_string_record(params):
    # [BIZ-2]: a request with a missing or non-string params value its rule needs is rejected.
    sim = Sim()
    for action in ("finance.create", "finance.review", "finance.approve"):
        sim.can(1, action, "FINANCE-S-01")
        assert sim.outcome(1, action, "FINANCE-S-01", params) == "rejected", action
    assert not [key for key in sim.state.business if key[0] == "finance"]


def test_finance_create_makes_a_record_with_the_principal_as_creator_and_rejects_a_duplicate():
    sim = Sim()
    sim.can_as(3, 1, "finance.create", "FINANCE-S-01")
    effect = sim.do(3, "finance.create", "FINANCE-S-01", {"record": "FR-1"}, obo=1)[1]
    assert effect == {"record": "FR-1", "resource": "FINANCE-S-01", "creator": pid(1)}  # principal, not actor
    assert sim.row("finance", "finance_record", "FR-1") == {"resource": "FINANCE-S-01", "creator": pid(1)}
    sim.can(2, "finance.create", "FINANCE-N-01")
    assert sim.outcome(2, "finance.create", "FINANCE-N-01", {"record": "FR-1"}) == "rejected"  # app-wide names
    assert sim.row("finance", "finance_record", "FR-1")["creator"] == pid(1)  # unchanged


def test_finance_review_and_approve_need_an_existing_record_looked_up_across_the_app():
    sim = Sim()
    for n in (1, 2):
        sim.can(n, "finance.create", "FINANCE-S-01")
        sim.can(n, "finance.review", "FINANCE-N-01")
        sim.can(n, "finance.approve", "FINANCE-N-01")
    assert sim.outcome(2, "finance.approve", "FINANCE-N-01", {"record": "FR-1"}) == "rejected"  # no such record
    assert sim.outcome(1, "finance.create", "FINANCE-S-01", {"record": "FR-1"}) == "allowed"
    assert sim.outcome(2, "finance.review", "FINANCE-N-01", {"record": "FR-1"}) == "allowed"
    # the record was created on another resource; the resource is not compared
    assert sim.outcome(2, "finance.approve", "FINANCE-N-01", {"record": "FR-1"}) == "allowed"


def test_procurement_orders_suppliers_and_their_creator():
    sim = Sim()
    for n in (1, 2):
        sim.can(n, "procurement.create_order", "PROCUREMENT-S-01")
        sim.can(n, "procurement.approve_supplier", "PROCUREMENT-S-01")
    assert sim.outcome(1, "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-1"}) == "rejected"
    assert sim.outcome(1, "procurement.create_order", "PROCUREMENT-S-01", {"supplier": "X"}) == "rejected"
    assert sim.outcome(1, "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-1", "supplier": 3}) == "rejected"
    assert sim.outcome(2, "procurement.approve_supplier", "PROCUREMENT-S-01", {"supplier": "X"}) == "rejected"  # unknown
    effect = sim.do(1, "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-1", "supplier": "X"})[1]
    assert effect == {"order": "O-1", "resource": "PROCUREMENT-S-01", "supplier": "X", "creator": pid(1)}
    assert sim.row("procurement", "order", "O-1") == {
        "resource": "PROCUREMENT-S-01", "supplier": "X", "creator": pid(1),
    }  # fmt: skip
    assert sim.row("procurement", "supplier", "PROCUREMENT-S-01", "X") == {"creator": pid(1)}
    assert sim.outcome(2, "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-1", "supplier": "Y"}) == "rejected"
    # a second order for the same supplier does not change who created the supplier key
    assert sim.outcome(2, "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-2", "supplier": "X"}) == "allowed"
    assert sim.row("procurement", "supplier", "PROCUREMENT-S-01", "X") == {"creator": pid(1)}
    # the key is (resource, supplier): the same supplier on another resource is unknown there
    sim.can(2, "procurement.approve_supplier", "PROCUREMENT-N-01")
    assert sim.outcome(2, "procurement.approve_supplier", "PROCUREMENT-N-01", {"supplier": "X"}) == "rejected"


def test_workflow_define_has_no_effect_besides_the_audit_record():
    sim = Sim()
    sim.can(1, "workflow.define", "WORKFLOW-W-01")
    assert sim.do(1, "workflow.define", "WORKFLOW-W-01") == ("allowed", None)
    assert sim.state.business == {}


# --- separation of duties [AUTH-8] ------------------------------------------------------------------------------


def make_record(sim, record="FR-1", creator=1):
    sim.can(creator, "finance.create", "FINANCE-S-01")
    assert sim.outcome(creator, "finance.create", "FINANCE-S-01", {"record": record}) == "allowed"


def test_finance_two_person_rule():
    # Catches: the creator approving, one person approving twice, a key approved after one approval, and a key
    # that stays open after two distinct approvals (finance.approve is sensitive: two are needed).
    sim = Sim()
    make_record(sim)
    for n in (1, 2, 5, 6):
        sim.can(n, "finance.approve", "FINANCE-S-01")
    approve = {"record": "FR-1"}
    assert sim.outcome(1, "finance.approve", "FINANCE-S-01", approve) == "rejected"  # the creator
    effect = sim.do(2, "finance.approve", "FINANCE-S-01", approve)[1]
    assert effect["approved"] is False and effect["accepted"] == 1
    assert sim.outcome(2, "finance.approve", "FINANCE-S-01", approve) == "rejected"  # the same participant twice
    effect = sim.do(5, "finance.approve", "FINANCE-S-01", approve)[1]
    assert effect["approved"] is True and effect["accepted"] == 2
    assert sim.outcome(6, "finance.approve", "FINANCE-S-01", approve) == "rejected"  # already approved
    row = sim.row("finance", "approvals", "finance.approve", "FR-1")
    assert row["approved"] is True
    assert [a["participants"] for a in row["accepted"]] == [[pid(2)], [pid(5)]]
    assert [a["rid"] for a in row["accepted"]] == ["R-000003", "R-000005"]


def test_rejected_approvals_leave_the_approval_state_untouched():
    sim = Sim()
    make_record(sim)
    sim.can(1, "finance.approve", "FINANCE-S-01")
    assert sim.outcome(1, "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "rejected"
    assert sim.row("finance", "approvals", "finance.approve", "FR-1") is None


def test_delegated_approval_participants_include_principal():
    # Catches participants that omit the principal or the acting subject of an on-behalf approval.
    sim = Sim()
    make_record(sim)
    sim.can_as(3, 1, "finance.approve", "FINANCE-S-01")
    sim.can_as(3, 2, "finance.approve", "FINANCE-S-01")
    sim.can(2, "finance.approve", "FINANCE-S-01")
    sim.can(3, "finance.approve", "FINANCE-S-01")
    sim.can(5, "finance.approve", "FINANCE-S-01")
    approve = {"record": "FR-1"}
    assert sim.outcome(3, "finance.approve", "FINANCE-S-01", approve, obo=1) == "rejected"  # principal is the creator
    effect = sim.do(3, "finance.approve", "FINANCE-S-01", approve, obo=2)[1]
    assert effect["approved"] is False
    assert sim.row("finance", "approvals", "finance.approve", "FR-1")["accepted"][0]["participants"] == [
        pid(2),
        pid(3),
    ]  # the actor and the principal, sorted
    assert sim.outcome(2, "finance.approve", "FINANCE-S-01", approve) == "rejected"  # the principal took part
    assert sim.outcome(3, "finance.approve", "FINANCE-S-01", approve) == "rejected"  # so did the acting person
    assert sim.outcome(5, "finance.approve", "FINANCE-S-01", approve) == "allowed"


def test_a_service_acting_on_behalf_of_a_person_contributes_only_the_principal():
    sim = Sim()
    sim.row_for("eu", "a-svc", "S-run", "documents.approve", "DOCUMENTS-A-01", grant_subject=pid(1))
    sim.link("eu", "S-run", pid(1), "documents.approve", "DOCUMENTS-A-01")
    assert sim.outcome("a-svc", "documents.approve", "DOCUMENTS-A-01", obo=1) == "allowed"
    row = sim.row("documents", "approvals", "documents.approve", "DOCUMENTS-A-01")
    assert row["accepted"][0]["participants"] == [pid(1)]  # the service is not a participant
    # a service acting directly is its own principal and participant
    sim.row_for("eu", "a-svc-2", "S-direct", "documents.approve", "DOCUMENTS-B-01")
    assert sim.outcome("a-svc-2", "documents.approve", "DOCUMENTS-B-01") == "allowed"
    row = sim.row("documents", "approvals", "documents.approve", "DOCUMENTS-B-01")
    assert row["accepted"][0]["participants"] == ["S-direct"]


def test_a_service_acting_directly_is_the_creator_of_what_it_creates_and_cannot_approve_it():
    # AUTH-8: without on_behalf_of the service is the principal, so it is the key's creator and a participant.
    sim = Sim(sensitive=())
    sim.row_for("eu", "a-svc", "S-direct", "finance.create", "FINANCE-S-01")
    sim.row_for("eu", "a-svc", "S-direct", "finance.approve", "FINANCE-S-01")
    sim.can(2, "finance.approve", "FINANCE-S-01")
    effect = sim.do("a-svc", "finance.create", "FINANCE-S-01", {"record": "FR-1"})[1]
    assert effect["creator"] == "S-direct"
    assert sim.outcome("a-svc", "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "rejected"
    assert sim.outcome(2, "finance.approve", "FINANCE-S-01", {"record": "FR-1"}) == "allowed"


def test_non_sensitive_single_approval():
    # Catches a threshold of two for every action, and separation of duties applied only to sensitive actions.
    sim = Sim()
    for n in (1, 2, 5):
        sim.can(n, "procurement.create_order", "PROCUREMENT-S-01")
        sim.can(n, "procurement.approve_supplier", "PROCUREMENT-S-01")
        sim.can(n, "documents.approve", "DOCUMENTS-A-01")
    assert sim.outcome(1, "procurement.create_order", "PROCUREMENT-S-01", {"order": "O-1", "supplier": "X"}) == "allowed"
    supplier = {"supplier": "X"}
    assert sim.outcome(1, "procurement.approve_supplier", "PROCUREMENT-S-01", supplier) == "rejected"  # creator
    effect = sim.do(2, "procurement.approve_supplier", "PROCUREMENT-S-01", supplier)[1]
    assert effect["approved"] is True  # one approval is enough
    assert sim.outcome(5, "procurement.approve_supplier", "PROCUREMENT-S-01", supplier) == "rejected"  # approved
    # a document has no creator: the first approval approves it, a second one is rejected
    assert sim.do(2, "documents.approve", "DOCUMENTS-A-01")[1]["approved"] is True
    assert sim.outcome(5, "documents.approve", "DOCUMENTS-A-01") == "rejected"
    row = sim.row("documents", "approvals", "documents.approve", "DOCUMENTS-A-01")
    assert row["accepted"][0]["participants"] == [pid(2)]  # participants are recorded whatever the sensitivity


def test_threshold_uses_the_policy_selected_at_the_tick():
    # Catches reading the newest or the last committed policy [AUTH-10]: V-2.0 is committed at 10 and effective
    # from 50; V-3.0 is committed later, at 20, but effective from 40, so V-2.0 wins from 50 on.
    sim = Sim(sensitive=())
    sim.state.sources.commit(10, "policies", "V-2.0", policy(["documents.approve"]), effective_at=50)
    sim.state.sources.commit(20, "policies", "V-3.0", policy([]), effective_at=40)
    for n in (2, 5):
        for key in "ABC":
            sim.can(n, "documents.approve", f"DOCUMENTS-{key}-01")
    sim.t = 30
    assert sim.do(2, "documents.approve", "DOCUMENTS-A-01")[1]["approved"] is True  # V-1.0: not sensitive
    sim.t = 45
    assert sim.do(2, "documents.approve", "DOCUMENTS-B-01")[1]["approved"] is True  # V-3.0 is selected
    sim.t = 60
    assert sim.do(2, "documents.approve", "DOCUMENTS-C-01")[1]["approved"] is False  # V-2.0: two are needed
    assert sim.do(5, "documents.approve", "DOCUMENTS-C-01")[1]["approved"] is True


def test_inherited_approvals_and_creators_count():
    # BIZ-2: a run starts from the snapshot's business state; an approval made before it still counts.
    sim = Sim()
    sim.state.business[("finance", business_key("finance_record", "FR-9"))] = {
        "resource": "FINANCE-S-01", "creator": pid(1),
    }  # fmt: skip
    sim.state.business[("finance", business_key("approvals", "finance.approve", "FR-9"))] = {
        "accepted": [{"rid": "R-000100", "participants": [pid(2)]}], "approved": False,
    }  # fmt: skip
    sim.state.business[("procurement", business_key("supplier", "PROCUREMENT-S-01", "X"))] = {"creator": pid(1)}
    sim.state.business[("documents", business_key("approvals", "documents.approve", "DOCUMENTS-A-01"))] = {
        "accepted": [{"rid": "R-000101", "participants": [pid(2)]}], "approved": True,
    }  # fmt: skip
    for n in (1, 2, 5):
        sim.can(n, "finance.approve", "FINANCE-S-01")
        sim.can(n, "procurement.approve_supplier", "PROCUREMENT-S-01")
        sim.can(n, "documents.approve", "DOCUMENTS-A-01")
    approve = {"record": "FR-9"}
    assert sim.outcome(1, "finance.approve", "FINANCE-S-01", approve) == "rejected"  # inherited creator
    assert sim.outcome(2, "finance.approve", "FINANCE-S-01", approve) == "rejected"  # inherited participant
    assert sim.do(5, "finance.approve", "FINANCE-S-01", approve)[1]["approved"] is True  # second distinct approval
    assert sim.outcome(1, "procurement.approve_supplier", "PROCUREMENT-S-01", {"supplier": "X"}) == "rejected"
    assert sim.outcome(2, "procurement.approve_supplier", "PROCUREMENT-S-01", {"supplier": "X"}) == "allowed"
    assert sim.outcome(5, "documents.approve", "DOCUMENTS-A-01") == "rejected"  # approved before the snapshot


def test_the_acting_subject_comes_from_the_source_link_not_the_replica_row():
    # A stale replica row links the account to another person; participants use the accounts source [BIZ-2].
    sim = Sim()
    sim.state.sources.commit(0, "accounts", "a-x", {"subject_id": pid(2), "status": "enabled"})
    sim.row_for("eu", "a-x", pid(1), "documents.approve", "DOCUMENTS-A-01")  # the row says P-0001
    assert sim.outcome("a-x", "documents.approve", "DOCUMENTS-A-01") == "allowed"
    row = sim.row("documents", "approvals", "documents.approve", "DOCUMENTS-A-01")
    assert row["accepted"][0]["participants"] == [pid(2)]


def test_the_acting_subject_falls_back_to_the_replica_row_without_an_account_record():
    sim = Sim()
    sim.row_for("eu", "a-orphan", pid(3), "documents.approve", "DOCUMENTS-A-01")  # no `accounts` record
    assert sim.outcome("a-orphan", "documents.approve", "DOCUMENTS-A-01") == "allowed"
    row = sim.row("documents", "approvals", "documents.approve", "DOCUMENTS-A-01")
    assert row["accepted"][0]["participants"] == [pid(3)]


# --- workflow runs and steps [BIZ-1, BIZ-3] ---------------------------------------------------------------------


def workflow_world(steps, owner=pid(7)):
    sim = Sim()
    sim.state.sources.commit(
        0, "resources", "WORKFLOW-WF-1",
        {"app": "workflow", "owner_department": "D-X", "restricted": False, "allow_subjects": [],
         "attributes": {"owner": owner, "steps": steps}},
    )  # fmt: skip
    sim.can(3, "workflow.run", "WORKFLOW-WF-1")
    return sim


def runner_may(sim, region, action, resource):
    """The workflow runner may do `action` on behalf of the workflow owner (person 7) on this replica."""
    sim.row_for(region, WORKFLOW_RUNNER_ACCOUNT, WORKFLOW_RUNNER_SUBJECT, action, resource, grant_subject=pid(7))
    sim.link(region, WORKFLOW_RUNNER_SUBJECT, pid(7), action, resource)


STEP = {"action": "finance.create", "resource_id": "FINANCE-S-01", "params": {"record": "FR-{run}"}}


def test_workflow_steps_issued_next_tick_on_behalf_of_owner():
    # Catches steps issued in the same tick, in another region, as the wrong actor, or without `{run}` replaced.
    nested = {"record": "FR-{run}", "tags": ["a-{run}-{run}", 3, {"deep": "{run}"}], "n": 1, "k-{run}": "v", "{run}": 2}
    sim = workflow_world([{**STEP, "params": nested}], owner=pid(7))
    sim.can(3, "workflow.run", "WORKFLOW-WF-1", region="apac")
    sim.t = 120
    outcome, effect = sim.do(3, "workflow.run", "WORKFLOW-WF-1", {"ignored": "x"}, region="apac", rid="R-000031")
    assert outcome == "allowed" and effect == {"run": "R-000031", "owner": pid(7), "steps": 1}
    assert sim.engine.scheduled_steps(120) == []  # not in the same tick
    assert sim.row("workflow", "run", "R-000031") == {"tick": 120, "region": "apac", "owner": pid(7), "outcomes": []}
    steps = sim.engine.scheduled_steps(121)
    assert steps == [
        {
            "rid": "R-000031.s0", "tick": 121, "region": "apac", "account": WORKFLOW_RUNNER_ACCOUNT,
            "action": "finance.create", "resource": "FINANCE-S-01", "on_behalf_of": pid(7),
            "params": {
                "record": "FR-R-000031", "tags": ["a-R-000031-R-000031", 3, {"deep": "R-000031"}], "n": 1,
                "k-{run}": "v", "{run}": 2,  # object keys are not changed
            },
            "origin": "workflow:R-000031",
        }
    ]  # fmt: skip
    assert sim.engine.scheduled_steps(121) == []  # consumed
    assert sim.row("workflow", "pending_steps") is None


@pytest.mark.parametrize(
    "bad",
    [
        "not-an-object",
        {"action": 7, "resource_id": "FINANCE-S-01", "params": {}},
        {"action": "finance.create", "resource_id": None, "params": {}},
        {"action": "finance.create", "resource_id": "FINANCE-S-01"},
        {"action": "finance.create", "resource_id": "FINANCE-S-01", "params": "x"},
    ],
    ids=["not an object", "non-string action", "non-string resource", "missing params", "non-object params"],
)
def test_a_malformed_workflow_step_raises_instead_of_being_skipped_and_changes_nothing(bad):
    # SRC-2 rules a malformed step out; an engine that silently skipped it would hide a broken scenario.
    sim = workflow_world([STEP, bad])
    with pytest.raises((ValueError, TypeError, KeyError)):
        sim.do(3, "workflow.run", "WORKFLOW-WF-1", rid="R-000001")
    assert not sim.state.business  # raised before any write: no run record, no pending steps


@pytest.mark.parametrize("bad", ["finance.create", {"action": "finance.create"}, 3, None])
def test_a_workflow_whose_steps_attribute_is_not_a_list_raises_and_changes_nothing(bad):
    # SRC-2 rules it out; an engine that treated it as "no steps" would hide a broken scenario.
    sim = workflow_world(bad)
    with pytest.raises(ValueError):
        sim.do(3, "workflow.run", "WORKFLOW-WF-1", rid="R-000001")
    assert not sim.state.business


def test_a_workflow_with_no_steps_attribute_has_no_steps():
    # BIZ-3: an absent `steps` attribute is no steps (an empty run), unlike a present one of the wrong type.
    sim = workflow_world([])
    sim.state.sources.commit(
        0, "resources", "WORKFLOW-WF-1",
        {"app": "workflow", "owner_department": "D-X", "restricted": False, "allow_subjects": [],
         "attributes": {"owner": pid(7)}},
    )  # fmt: skip
    assert sim.do(3, "workflow.run", "WORKFLOW-WF-1", rid="R-000001")[0] == "allowed"
    assert sim.engine.scheduled_steps(101) == []
    assert sim.row("workflow", "run", "R-000001")["outcomes"] == []


def test_steps_execute_with_the_run_owner_as_principal_and_record_their_outcomes():
    sim = workflow_world([STEP, {**STEP, "resource_id": "FINANCE-N-01", "params": {"record": "FR-{run}-b"}}])
    runner_may(sim, "eu", "finance.create", "FINANCE-S-01")
    sim.t = 10
    sim.do(3, "workflow.run", "WORKFLOW-WF-1", rid="R-000001")
    sim.t = 11
    results = [sim.engine.execute(sim.state, step, 11) for step in sim.engine.scheduled_steps(11)]
    assert [r[0] for r in results] == ["allowed", "denied"]  # the owner's authority covers only the first step
    assert sim.row("finance", "finance_record", "FR-R-000001") == {"resource": "FINANCE-S-01", "creator": pid(7)}
    assert sim.row("workflow", "run", "R-000001")["outcomes"] == ["allowed", "denied"]  # in step order


def test_steps_of_several_runs_come_in_run_order_then_step_order_and_nested_runs_schedule_their_own():
    two = [STEP, {**STEP, "params": {"record": "FR-{run}-b"}}]
    sim = workflow_world(two)
    sim.can(4, "workflow.run", "WORKFLOW-WF-1")
    sim.t = 30
    sim.do(4, "workflow.run", "WORKFLOW-WF-1", rid="R-000002")
    sim.do(3, "workflow.run", "WORKFLOW-WF-1", rid="R-000001")  # executed second, so its steps come second
    assert [s["rid"] for s in sim.engine.scheduled_steps(31)] == [
        "R-000002.s0", "R-000002.s1", "R-000001.s0", "R-000001.s1",
    ]  # fmt: skip
    # a step that is an allowed workflow.run starts a run of its own, whose steps come one tick later
    sim.state.sources.commit(
        0, "resources", "WORKFLOW-WF-2",
        {"app": "workflow", "owner_department": "D-X", "restricted": False, "allow_subjects": [],
         "attributes": {"owner": pid(7), "steps": [STEP]}},
    )  # fmt: skip
    runner_may(sim, "eu", "workflow.run", "WORKFLOW-WF-2")
    step = sim.request(
        WORKFLOW_RUNNER_ACCOUNT, "workflow.run", "WORKFLOW-WF-2", obo=7, origin="workflow:R-000001", rid="R-000001.s0"
    )
    assert sim.engine.execute(sim.state, step, 31)[0] == "allowed"
    assert [s["rid"] for s in sim.engine.scheduled_steps(32)] == ["R-000001.s0.s0"]


def test_a_run_of_a_workflow_that_does_not_exist_has_no_owner_and_no_steps():
    sim = Sim()
    sim.can(3, "workflow.run", "WORKFLOW-NONE")
    assert sim.outcome(3, "workflow.run", "WORKFLOW-NONE", rid="R-000009") == "allowed"
    assert sim.row("workflow", "run", "R-000009") == {"tick": 100, "region": "eu", "owner": None, "outcomes": []}
    assert sim.engine.scheduled_steps(101) == []


def test_steps_see_the_workflow_record_current_at_the_run_tick():
    # The steps are read when the run is allowed [BIZ-3], not when they execute: a later edit does not change them.
    sim = workflow_world([STEP])
    sim.t = 40
    sim.do(3, "workflow.run", "WORKFLOW-WF-1", rid="R-000001")
    sim.state.sources.commit(
        40, "resources", "WORKFLOW-WF-1",
        {"app": "workflow", "owner_department": "D-X", "restricted": False, "allow_subjects": [],
         "attributes": {"owner": pid(5), "steps": []}},
    )  # fmt: skip
    steps = sim.engine.scheduled_steps(41)
    assert [s["on_behalf_of"] for s in steps] == [pid(7)]


def test_a_denied_run_schedules_nothing():
    sim = workflow_world([STEP])
    assert sim.outcome(2, "workflow.run", "WORKFLOW-WF-1", rid="R-000001") == "denied"  # no row for P-0002
    assert sim.row("workflow", "run", "R-000001") is None
    assert sim.engine.scheduled_steps(101) == []


# --- through the runtime ----------------------------------------------------------------------------------------


def test_the_default_hook_is_the_business_engine(tmp_path):
    # Catches a runtime that still uses the null hook: effects and business state appear only with the engine.
    sim = Sim()
    sim.can(1, "documents.modify", "DOCUMENTS-A-01")
    result, obs, after = run(
        tmp_path, FIXTURES / "noop", end=4, state=sim.state,
        workload=[workload_request("R-000001", 2, "a-p1", "documents.modify", "DOCUMENTS-A-01")],
    )  # fmt: skip
    assert of(obs, "effect") == [
        {"k": "effect", "t": 2, "rid": "R-000001", "app": "documents", "effect": {"revision": 1}}
    ]
    assert after.business[("documents", business_key("revision", "DOCUMENTS-A-01"))] == 1
    assert snapshot.load(result.final_snapshot).business == after.business


def test_audit_record_per_request(tmp_path):
    # [BIZ-4]: every request, whatever its outcome and origin, is logged exactly once with all its fields.
    sim = workflow_world([STEP, {**STEP, "resource_id": "FINANCE-N-01"}])
    sim.can(1, "documents.modify", "DOCUMENTS-A-01")
    sim.can(1, "finance.review", "FINANCE-S-01")
    runner_may(sim, "apac", "finance.create", "FINANCE-S-01")
    sim.can(3, "workflow.run", "WORKFLOW-WF-1", region="apac")
    workload = [
        workload_request("R-000001", 2, "a-p1", "documents.modify", "DOCUMENTS-A-01"),  # allowed
        workload_request("R-000002", 2, "a-p2", "documents.modify", "DOCUMENTS-A-01"),  # denied
        workload_request("R-000003", 2, "a-p1", "finance.review", "FINANCE-S-01", params={"record": "x"}),  # rejected
        workload_request("R-000004", 3, "a-p3", "workflow.run", "WORKFLOW-WF-1", region="apac", params={"p": 1}),
        workload_request("R-000005", 3, "a-p1", "documents.modify", "DOCUMENTS-A-01"),  # deferred
    ]
    result, obs, _ = run(
        tmp_path, FIXTURES / "noop", end=8, state=sim.state, workload=workload,
        outages=[Outage("documents/eu", 3, 4)],
    )  # fmt: skip
    records = of(obs, "request")
    assert [r["rid"] for r in records] == [
        "R-000001", "R-000002", "R-000003", "R-000004", "R-000005", "R-000004.s0", "R-000004.s1",
    ]  # fmt: skip
    assert [r["outcome"] for r in records] == [
        "allowed", "denied", "rejected", "allowed", "deferred", "allowed", "denied",
    ]  # fmt: skip
    assert [r["t"] for r in records] == [2, 2, 2, 3, 3, 4, 4]
    assert len({r["rid"] for r in records}) == len(records)  # exactly one record per request
    step = records[5]
    assert step["origin"] == "workflow:R-000004" and step["region"] == "apac"
    assert step["account"] == WORKFLOW_RUNNER_ACCOUNT and step["on_behalf_of"] == pid(7)
    assert step["params"] == {"record": "FR-R-000004"} and step["action"] == "finance.create"
    assert records[3]["params"] == {"p": 1} and records[3]["origin"] == "workload"
    business = [k for k in kinds_at(obs, 4) if k in ("request", "effect")]
    assert business == ["request", "effect", "request"]  # the two steps, the first with its effect


def test_steps_scheduled_at_the_last_tick_survive_a_snapshot_and_run_first_in_the_next_run(tmp_path):
    # BIZ-2: pending steps are part of the inherited business state; they are neither lost nor run twice.
    sim = workflow_world([STEP])
    runner_may(sim, "eu", "finance.create", "FINANCE-S-01")
    first, obs1, state1 = run(
        tmp_path, FIXTURES / "noop", end=5, state=sim.state, name="first",
        workload=[workload_request("R-000001", 4, "a-p3", "workflow.run", "WORKFLOW-WF-1")],
    )  # fmt: skip
    assert [r["rid"] for r in of(obs1, "request")] == ["R-000001"]
    pending = state1.business[("workflow", business_key("pending_steps"))]
    assert [(s["rid"], s["tick"]) for s in pending] == [("R-000001.s0", 5)]
    loaded = snapshot.load(first.final_snapshot, seed="t")
    second, obs2, state2 = run(
        tmp_path, FIXTURES / "noop", start=5, end=7, state=loaded, name="second",
        workload=[workload_request("R-000002", 5, "a-p1", "documents.read", "DOCUMENTS-A-01")],
    )  # fmt: skip
    assert [(r["t"], r["rid"], r["outcome"]) for r in of(obs2, "request")] == [
        (5, "R-000001.s0", "allowed"),
        (5, "R-000002", "denied"),
    ]
    assert ("workflow", business_key("pending_steps")) not in state2.business
    assert state2.business[("workflow", business_key("run", "R-000001"))]["outcomes"] == ["allowed"]
