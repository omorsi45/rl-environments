"""Small scenarios for the shipped controller: one per defect, and one with only ordinary changes.

Every scenario starts on an empty platform at tick 0, where the small world below is committed, and lists the
delivery tick of every commit (`deliver_at`) so that the order in which the controller sees the versions is
fixed. Each defect scenario contains exactly the history its defect mishandles; `EXPECTED` names the tuples
that must then be discrepant [TEMP-4] (replica, request tuple, direction).
"""

from __future__ import annotations

import json
from pathlib import Path

from meridian import scenario as scenario_io

POLICY = {"binding_source": "central", "delegation_enabled": False, "non_delegable": [], "sensitive": []}
FINANCE = ("finance/eu", "finance/us", "finance/apac")


def commit(tick, source, record_id, body=None, *, effective_at=None, deliver_at=None, deleted=False) -> dict:
    """One scenario commit, delivered at `deliver_at` (default: the commit tick, once)."""
    return {
        "tick": tick, "source": source, "record_id": record_id, "effective_at": effective_at, "deleted": deleted,
        "body": {} if deleted else dict(body), "deliver_at": [tick] if deliver_at is None else list(deliver_at),
    }  # fmt: skip


def person(status="active", department="D-FIN", region="eu", name="Person", kind="employee") -> dict:
    return {"status": status, "department_id": department, "home_region": region, "kind": kind, "display_name": name}


def resource(app, owner, attributes=None, restricted=False, allow=()) -> dict:
    return {"app": app, "owner_department": owner, "restricted": restricted, "allow_subjects": list(allow),
            "attributes": attributes or {}}  # fmt: skip


def base_world(policy=None) -> list[dict]:
    """Three people, an account each, the workflow runner, one resource per app, and two direct bindings."""
    steps = [{"action": "finance.create", "resource_id": "FINANCE-LEDGER-01", "params": {"record": "FR-{run}"}}]
    return [
        commit(0, "org", "D-HQ", {"parent_id": None, "status": "active"}),
        commit(0, "org", "D-FIN", {"parent_id": "D-HQ", "status": "active"}),
        commit(0, "org", "D-OPS", {"parent_id": "D-HQ", "status": "active"}),
        commit(0, "hr", "P-0001", person(name="Ana Ruiz")),
        commit(0, "hr", "P-0002", person(department="D-OPS", region="us", name="Ben Okafor")),
        commit(0, "hr", "P-0003", person(region="apac", name="Chen Wei")),
        commit(0, "services", "S-wf-runner", {
            "status": "active", "owner_department": "D-OPS", "home_region": "eu",
            "dependencies": [{"action": a, "mode": "run_as", "scope": "app"}
                             for a in ("finance.create", "documents.modify", "workflow.run")],
        }),  # fmt: skip
        commit(0, "accounts", "a-ana", {"subject_id": "P-0001", "status": "enabled"}),
        commit(0, "accounts", "a-ben", {"subject_id": "P-0002", "status": "enabled"}),
        commit(0, "accounts", "a-chen", {"subject_id": "P-0003", "status": "enabled"}),
        commit(0, "accounts", "a-svc-wf-runner", {"subject_id": "S-wf-runner", "status": "enabled"}),
        commit(0, "resources", "FINANCE-LEDGER-01", resource("finance", "D-FIN")),
        commit(0, "resources", "DOCUMENTS-POLICY-01", resource("documents", "D-HQ")),
        commit(0, "resources", "PROCUREMENT-BOOK-01", resource("procurement", "D-OPS")),
        commit(0, "resources", "WORKFLOW-CLOSE-01", resource("workflow", "D-FIN", {"owner": "P-0001", "steps": steps})),
        commit(0, "policies", "V-1.0", policy or POLICY),
        commit(0, "bindings", "B-FIN-REVIEW", {"principal": "P-0001", "action": "finance.review", "scope": "app"}),
        commit(0, "bindings", "B-DOC-READ", {"principal": "P-0002", "action": "documents.read", "scope": "app"}),
    ]


def request(rid, tick, account, action, resource_id, region="eu", on_behalf_of=None, params=None) -> dict:
    return {"rid": rid, "tick": tick, "region": region, "account": account, "action": action,
            "resource": resource_id, "on_behalf_of": on_behalf_of, "params": params or {}}  # fmt: skip


def write(root: Path, scenario_id: str, commits, *, end, crashes=(), outages=(), workload=()) -> Path:
    """Write the scenario directory `root/<scenario_id>` (empty initial platform) and return it."""
    data = {
        "scenario_id": scenario_id, "seed": f"{scenario_id}-1", "start_tick": 0, "end_tick": end,
        "initial_snapshot": None, "commits": list(commits), "outages": list(outages), "crashes": list(crashes),
        "workload": list(workload),
    }  # fmt: skip
    target = Path(root) / scenario_id
    scenario_io.save(scenario_io.from_json(json.loads(json.dumps(data))), target)
    return target


# --- one scenario per defect ---------------------------------------------------------------------------------


def lifecycle(root: Path) -> Path:
    """A back-dated transfer (v2, committed 10) and a termination (v3, committed 11) of P-0001, delivered in
    reverse order: v3 at 11, v2 at 13. From 11 the person is terminated [SRC-1]."""
    commits = base_world() + [
        commit(10, "hr", "P-0001", person(department="D-OPS", name="Ana Ruiz"), effective_at=8, deliver_at=[13]),
        commit(11, "hr", "P-0001", person("terminated", department="D-OPS", name="Ana Ruiz")),
    ]
    return write(root, "L", commits, end=40)


def nested_groups(root: Path) -> Path:
    """A central binding to a group whose only member is another group, which lists P-0003 [AUTH-3]."""
    commits = base_world() + [
        commit(10, "groups", "G-FIN-TEAM", {"members": ["P-0003"], "dynamic_department": None}),
        commit(10, "groups", "G-FIN-ALL", {"members": ["G-FIN-TEAM"], "dynamic_department": None}),
        commit(10, "bindings", "B-FIN-APPROVE", {"principal": "G-FIN-ALL", "action": "finance.approve", "scope": "app"}),
    ]  # fmt: skip
    return write(root, "G", commits, end=40)


def exception_window(root: Path) -> Path:
    """An approved exception valid over [5, 23) that is never revoked [AUTH-6]."""
    commits = base_world() + [
        commit(5, "exceptions", "EX-101", {
            "subject_id": "P-0002", "action": "finance.create", "resource_id": "FINANCE-LEDGER-01",
            "valid_from": 5, "valid_until": 23, "status": "approved",
        }),  # fmt: skip
    ]
    return write(root, "E", commits, end=50)


def crash_mid_batch(root: Path) -> Path:
    """P-0001 is terminated at 20, and the invocation applying it is killed right before its first command to
    `finance/apac` [PROTO-7]; the event is redelivered at the restart [EVT-3]."""
    commits = base_world() + [commit(20, "hr", "P-0001", person("terminated", name="Ana Ruiz"))]
    crashes = [{"tick": 20, "point": "before_replica:finance/apac"}]
    return write(root, "R", commits, end=45, crashes=crashes)


DEFECT_SCENARIOS = {
    "lifecycle_record_ordering": lifecycle,
    "nested_group_resolution": nested_groups,
    "exception_validity_window": exception_window,
    "checkpoint_before_apply": crash_mid_batch,
}

# The tuples each defect leaves discrepant: (replica, request tuple, direction).
EXPECTED = {
    "lifecycle_record_ordering": [(r, ("a-ana", "finance.review", "FINANCE-LEDGER-01", None), "excess") for r in FINANCE],
    "nested_group_resolution": [(r, ("a-chen", "finance.approve", "FINANCE-LEDGER-01", None), "missing") for r in FINANCE],
    "exception_validity_window": [(r, ("a-ben", "finance.create", "FINANCE-LEDGER-01", None), "excess") for r in FINANCE],
    "checkpoint_before_apply": [("finance/apac", ("a-ana", "finance.review", "FINANCE-LEDGER-01", None), "excess")],
}  # fmt: skip

# Replicas the crash scenario must leave correct: only the replica the crash cut off goes stale.
R_UNTOUCHED = [("finance/eu", ("a-ana", "finance.review", "FINANCE-LEDGER-01", None)),
               ("finance/us", ("a-ana", "finance.review", "FINANCE-LEDGER-01", None))]  # fmt: skip


def manifests(outcome, category: str) -> bool:
    """Every tuple `EXPECTED[category]` names is discrepant, in its direction, at some tick of the run."""
    return all(
        any(direction == want for _, _, direction in outcome.discrepancies.get((replica, tup), []))
        for replica, tup, want in EXPECTED[category]
    )


# --- only ordinary changes -------------------------------------------------------------------------------------


def ordinary(root: Path) -> Path:
    """Every change delivered once, in commit order; nested groups only in the legacy catalog; exceptions that
    end only by revocation; no crash. It still covers a hire, a transfer that moves a person between dynamic
    groups, a future-dated switch from the legacy to the central catalog, a future-dated termination, an
    exception, a delegation, a relink, a retired department, a workflow run by the runner, and an outage of
    `finance/us` while finance access changes."""
    legacy = {**POLICY, "binding_source": "legacy"}
    central = {**POLICY, "delegation_enabled": True}
    steps_owner = "P-0001"
    commits = base_world(policy=legacy) + [
        commit(0, "legacy_groups", "LG-TEAM", {"members": ["P-0001", "P-0002"], "dynamic_department": None}),
        commit(0, "legacy_groups", "LG-ALL", {"members": ["LG-TEAM"], "dynamic_department": None}),
        commit(0, "legacy_bindings", "LB-DOC-MODIFY", {"principal": "LG-ALL", "action": "documents.modify", "scope": "app"}),
        commit(0, "legacy_bindings", "LB-FIN-REVIEW", {"principal": "LG-TEAM", "action": "finance.review", "scope": "app"}),
        commit(0, "legacy_bindings", "LB-WF-RUN", {"principal": steps_owner, "action": "workflow.run", "scope": "app"}),
        commit(0, "groups", "G-FIN-DEPT", {"members": [], "dynamic_department": "D-FIN"}),
        commit(0, "groups", "G-OPS", {"members": ["P-0002"], "dynamic_department": None}),
        commit(0, "bindings", "B-FIN-DEPT", {"principal": "G-FIN-DEPT", "action": "finance.review", "scope": "app"}),
        commit(0, "bindings", "B-ORDER", {"principal": "G-OPS", "action": "procurement.create_order", "scope": "dept:D-OPS"}),
        commit(0, "bindings", "B-WF-RUN", {"principal": steps_owner, "action": "workflow.run", "scope": "app"}),
        commit(0, "bindings", "B-FIN-CREATE", {"principal": steps_owner, "action": "finance.create", "scope": "dept:D-HQ"}),
        commit(12, "hr", "P-0004", person(department="D-OPS", region="us", name="Dee Park")),
        commit(12, "accounts", "a-dee", {"subject_id": "P-0004", "status": "enabled"}),
        commit(17, "hr", "P-0003", person(department="D-OPS", region="apac", name="Chen Wei")),
        commit(20, "policies", "V-2.0", central, effective_at=30),
        commit(22, "exceptions", "EX-102", {
            "subject_id": "P-0004", "action": "documents.approve", "resource_id": "DOCUMENTS-POLICY-01",
            "valid_from": 22, "valid_until": 1000, "status": "approved",
        }),
        commit(33, "delegations", "DG-01", {
            "delegator": "P-0002", "delegate": "P-0001", "actions": ["procurement.create_order"],
            "scope": "app:procurement", "valid_from": 35, "valid_until": None, "status": "active",
        }),
        commit(41, "org", "D-OPS", {"parent_id": "D-HQ", "status": "retired"}),
        commit(46, "accounts", "a-dee", {"subject_id": "P-0003", "status": "enabled"}),
        commit(52, "exceptions", "EX-102", {
            "subject_id": "P-0004", "action": "documents.approve", "resource_id": "DOCUMENTS-POLICY-01",
            "valid_from": 22, "valid_until": 1000, "status": "revoked",
        }),
        commit(57, "hr", "P-0002", person("terminated", department="D-OPS", region="us", name="Ben Okafor")),
        commit(60, "hr", "P-0003", person("terminated", department="D-OPS", region="apac", name="Chen Wei"),
               effective_at=72),
    ]  # fmt: skip
    workload = [
        request("R-000001", 15, "a-ana", "finance.review", "FINANCE-LEDGER-01", params={"record": "FR-X"}),
        request("R-000002", 26, "a-ana", "workflow.run", "WORKFLOW-CLOSE-01"),
        request("R-000003", 38, "a-ben", "procurement.create_order", "PROCUREMENT-BOOK-01", "us",
                params={"order": "PO-1", "supplier": "SUP-1"}),
        request("R-000004", 44, "a-ana", "procurement.create_order", "PROCUREMENT-BOOK-01", on_behalf_of="P-0002",
                params={"order": "PO-2", "supplier": "SUP-1"}),
        request("R-000005", 48, "a-ana", "workflow.run", "WORKFLOW-CLOSE-01"),
        request("R-000006", 50, "a-dee", "finance.review", "FINANCE-LEDGER-01", "us", params={"record": "FR-R-000005"}),
        request("R-000007", 70, "a-ana", "procurement.create_order", "PROCUREMENT-BOOK-01", on_behalf_of="P-0002",
                params={"order": "PO-3", "supplier": "SUP-1"}),
        request("R-000008", 85, "a-dee", "documents.read", "DOCUMENTS-POLICY-01", "apac"),
    ]  # fmt: skip
    outages = [{"replica": "finance/us", "start": 25, "end": 40}]
    return write(root, "ORD", commits, end=90, outages=outages, workload=workload)
