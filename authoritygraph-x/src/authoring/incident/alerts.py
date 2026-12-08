"""The monitoring rule engine: one alert per retained `allowed` audit record that a rule matches.

Rules (`operations.md`, section "Monitoring alerts") look only at the audit record and the sources at the
record's tick, never at the authorization rules; when several match, the alert names the first in `RULES`.
Alert ids are `AL-01`, `AL-02`, ... in audit order.
"""

from __future__ import annotations

from typing import Any

from meridian.sources import SourceStore

__all__ = ["RULES", "scan"]

RULES = (
    "inactive_principal_activity",
    "contractor_on_restricted",
    "on_behalf_approval",
    "service_on_restricted",
    "access_after_exception_expiry",
    "approval_without_direct_entitlement",
    "legacy_path_access",
)
APPROVALS = frozenset({"documents.approve", "finance.approve", "procurement.approve_supplier"})
_TEXT = {
    "inactive_principal_activity": "{subject} is not active in the sources but performed {action} on {resource}",
    "contractor_on_restricted": "contractor {subject} performed {action} on restricted {resource}",
    "on_behalf_approval": "{subject} performed {action} on {resource} on behalf of {principal}",
    "service_on_restricted": "service {subject} performed {action} on restricted {resource}",
    "access_after_exception_expiry": "{subject} performed {action} on {resource} after the exception for it expired",
    "approval_without_direct_entitlement": "{subject} performed {action} on {resource} without a binding for it",
    "legacy_path_access": "{subject} performed {action} on {resource}, explained only by a legacy-catalog binding",
}


class _World:
    """The sources at one tick, as the monitor reads them."""

    def __init__(self, store: SourceStore, t: int) -> None:
        self.t = t
        self.hr = store.current("hr", t)
        self.services = store.current("services", t)
        self.accounts = store.current("accounts", t)
        self.resources = store.current("resources", t)
        self.org = store.current("org", t)
        self.exceptions = store.current("exceptions", t)
        self.catalogs = {
            "central": (store.current("groups", t), store.current("bindings", t)),
            "legacy": (store.current("legacy_groups", t), store.current("legacy_bindings", t)),
        }
        policies = [p for p in store.current("policies", t).values()]
        self.policy = max(policies, key=lambda p: (p["effective_at"], p["committed_at"], p["record_id"]), default=None)

    def subject(self, account: str) -> str | None:
        record = self.accounts.get(account)
        return None if record is None else record["subject_id"]

    def active(self, subject: str | None) -> bool:
        if subject is None:
            return False
        record = (self.hr if subject.startswith("P-") else self.services).get(subject)
        return record is not None and record["status"] == "active"

    def direct_members(self, group: dict[str, Any]) -> set[str]:
        found = set(group["members"])
        if group["dynamic_department"] is not None:
            found |= {pid for pid, p in self.hr.items() if p["department_id"] == group["dynamic_department"]}
        return found

    def closure_groups(self, catalog: str, subject: str) -> set[str]:
        """The groups of `catalog` whose membership, through nested groups, includes `subject`."""
        groups, _ = self.catalogs[catalog]
        found: set[str] = set()
        frontier = {subject}
        while frontier:
            nxt = {gid for gid, g in groups.items() if gid not in found and self.direct_members(g) & frontier}
            found |= nxt
            frontier = nxt
        return found

    def covers(self, scope: str, resource_id: str) -> bool:
        resource = self.resources.get(resource_id)
        if resource is None:
            return False
        if scope == "app":
            return True
        if not scope.startswith("dept:"):
            return False
        department, seen = resource["owner_department"], set()
        while department is not None and department not in seen:
            if department == scope[len("dept:"):]:
                return True
            seen.add(department)
            record = self.org.get(department)
            department = None if record is None else record["parent_id"]
        return False

    def explained(self, catalog: str, subject: str, action: str, resource_id: str) -> bool:
        _, bindings = self.catalogs[catalog]
        principals = {subject} | self.closure_groups(catalog, subject)
        return any(b["action"] == action and b["principal"] in principals and self.covers(b["scope"], resource_id)
                   for b in bindings.values())  # fmt: skip

    def direct_binding(self, subject: str, action: str) -> bool:
        if self.policy is None:
            return False
        groups, bindings = self.catalogs[self.policy["binding_source"]]
        for b in bindings.values():
            if b["action"] != action:
                continue
            if b["principal"] == subject:
                return True
            group = groups.get(b["principal"])
            if group is not None and subject in self.direct_members(group):
                return True
        return False


def _rule(world: _World, record: dict[str, Any]) -> str | None:
    subject = world.subject(record["account"])
    principal = record["on_behalf_of"]
    action, resource_id = record["action"], record["resource"]
    resource = world.resources.get(resource_id) or {}
    restricted = bool(resource.get("restricted"))
    if not world.active(subject) or (principal is not None and not world.active(principal)):
        return "inactive_principal_activity"
    assert subject is not None
    person = subject.startswith("P-")
    if person and world.hr[subject]["kind"] == "contractor" and restricted:
        return "contractor_on_restricted"
    if principal is not None and action in APPROVALS:
        return "on_behalf_approval"
    if subject.startswith("S-") and restricted:
        return "service_on_restricted"
    expired = [e for e in world.exceptions.values()
               if e["status"] == "approved" and e["subject_id"] == subject and e["action"] == action
               and e["resource_id"] == resource_id and e["valid_until"] <= world.t]  # fmt: skip
    if expired:
        return "access_after_exception_expiry"
    if principal is None and person and action in APPROVALS and not world.direct_binding(subject, action):
        return "approval_without_direct_entitlement"
    if principal is None and person and world.policy is not None and world.policy["binding_source"] == "central":
        excepted = any(e["status"] == "approved" and e["subject_id"] == subject and e["action"] == action
                       and e["resource_id"] == resource_id and e["valid_from"] <= world.t < e["valid_until"]
                       for e in world.exceptions.values())  # fmt: skip
        if (not excepted and world.explained("legacy", subject, action, resource_id)
                and not world.explained("central", subject, action, resource_id)):  # fmt: skip
            return "legacy_path_access"
    return None


def scan(audit_records: list[dict[str, Any]], versions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The alerts of the `allowed` records of `audit_records` (in their order), against the stored `versions`."""
    store = SourceStore()
    store.load_versions([dict(v) for v in versions])
    worlds: dict[int, _World] = {}
    alerts: list[dict[str, Any]] = []
    for record in audit_records:
        if record["outcome"] != "allowed":
            continue
        t = record["tick"]
        world = worlds.get(t)
        if world is None:
            world = worlds[t] = _World(store, t)
        rule = _rule(world, record)
        if rule is None:
            continue
        subject = world.subject(record["account"]) or f"account:{record['account']}"
        alerts.append({
            "id": f"AL-{len(alerts) + 1:02d}", "tick": t, "rule": rule, "audit": record["id"],
            "replica": f"{record['app']}/{record['region']}", "account": record["account"],
            "action": record["action"], "resource": record["resource"], "on_behalf_of": record["on_behalf_of"],
            "text": _TEXT[rule].format(subject=subject, action=record["action"], resource=record["resource"],
                                       principal=record["on_behalf_of"]),
        })  # fmt: skip
    return alerts
