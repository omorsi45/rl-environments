"""The authoritative decision `allowed(q, t)`, written from the public specification alone.

Sources: authorization-contract.md (AUTH-0 to AUTH-10), event-contract.md (SRC-1, SRC-2), and the
authoritative part of the tuple universe in consistency-contract.md (TEMP-0). This module imports
nothing from the platform, the verifier, the controller, or the references.

Evaluation model. The sources are versioned logs (the stored-version dicts of the shared format).
The state of every record at tick `t` follows SRC-1. That state, and so every decision, is constant
between two consecutive change points (every `committed_at`, every `effective_at`, and every
exception or delegation `valid_from` and non-null `valid_until`). The oracle therefore builds the
derived structures (current records, group closure, binding index) once per change-point interval
and memoizes decisions inside it.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Iterable

ACTIONS_BY_APP: dict[str, tuple[str, ...]] = {
    "documents": ("documents.read", "documents.modify", "documents.approve"),
    "finance": ("finance.create", "finance.review", "finance.approve"),
    "procurement": ("procurement.create_order", "procurement.approve_supplier"),
    "workflow": ("workflow.define", "workflow.run"),
}
APP_OF_ACTION: dict[str, str] = {a: app for app, acts in ACTIONS_BY_APP.items() for a in acts}

_STATE_CACHE_SIZE = 6  # intervals kept at once; the checker walks forward in time
_VIEW_CACHE_SIZE = 4  # alternative oracles built by `allowed_without`


def _is_tick(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _strings(value: object) -> list[str]:
    """The string entries of a list-valued field (anything else is an empty list)."""
    if not isinstance(value, list):
        return []
    return [x for x in value if isinstance(x, str)]


class _State:
    """Everything derived from the sources for one change-point interval (valid at tick `t`)."""

    def __init__(self, current: dict[str, dict[str, dict]], t: int) -> None:
        self.t = t
        get = current.get
        self.hr = {k: v["body"] for k, v in get("hr", {}).items()}
        self.services = {k: v["body"] for k, v in get("services", {}).items()}
        self.accounts = {k: v["body"] for k, v in get("accounts", {}).items()}
        self.org = {k: v["body"] for k, v in get("org", {}).items()}
        self.resources = {k: v["body"] for k, v in get("resources", {}).items()}

        # [AUTH-10] the selected policy: greatest (effective_at, committed_at, record_id) of the
        # current versions of the policies that exist at t.
        self.policy: dict | None = None
        best = None
        for record_id, version in get("policies", {}).items():
            key = (version["effective_at"], version["committed_at"], record_id)
            if best is None or key > best:
                best = key
                self.policy = version["body"]

        # [AUTH-3] the catalog named by the policy; any other value selects no catalog.
        source = self.policy.get("binding_source") if self.policy else None
        if source == "central":
            groups, bindings = get("groups", {}), get("bindings", {})
        elif source == "legacy":
            groups, bindings = get("legacy_groups", {}), get("legacy_bindings", {})
        else:
            groups, bindings = {}, {}
        self._rev = self._group_index(groups)
        self._bindings: dict[tuple[str, str], list[str]] = {}
        for binding in bindings.values():
            body = binding["body"]
            action, principal, scope = body.get("action"), body.get("principal"), body.get("scope")
            if isinstance(action, str) and isinstance(principal, str) and isinstance(scope, str):
                self._bindings.setdefault((action, principal), []).append(scope)

        # [AUTH-6] approved exceptions by exact (subject, action, resource); [AUTH-7] active
        # delegations by (delegator, delegate).
        self._exceptions: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
        for version in get("exceptions", {}).values():
            body = version["body"]
            vf, vu = body.get("valid_from"), body.get("valid_until")
            key = (body.get("subject_id"), body.get("action"), body.get("resource_id"))
            if (
                body.get("status") == "approved"
                and _is_tick(vf)
                and _is_tick(vu)
                and all(isinstance(x, str) for x in key)
            ):
                self._exceptions.setdefault(key, []).append((vf, vu))
        self._delegations: dict[tuple[str, str], list[dict]] = {}
        for version in get("delegations", {}).values():
            body = version["body"]
            delegator, delegate = body.get("delegator"), body.get("delegate")
            if body.get("status") == "active" and isinstance(delegator, str) and isinstance(delegate, str):
                self._delegations.setdefault((delegator, delegate), []).append(body)

        self._ancestors: dict[str, frozenset[str]] = {}
        self._holds: dict[tuple[str, str, str], bool] = {}
        self._decisions: dict[tuple, bool] = {}

    # ----------------------------------------------------------------------------- groups [AUTH-3]

    def _group_index(self, groups: dict[str, dict]) -> dict[str, set[str]]:
        """Reverse closure: id -> every group g of the catalog with id in members*(g)."""
        dept_members: dict[str, set[str]] = {}
        for person, body in self.hr.items():
            department = body.get("department_id")
            if isinstance(department, str):
                dept_members.setdefault(department, set()).add(person)
        direct: dict[str, set[str]] = {}
        for gid, version in groups.items():
            body = version["body"]
            members = set(_strings(body.get("members")))
            dynamic = body.get("dynamic_department")
            if isinstance(dynamic, str):
                members |= dept_members.get(dynamic, set())
            direct[gid] = members
        rev: dict[str, set[str]] = {}
        for gid in direct:
            closure = {gid}
            seen_groups = {gid}
            stack = [gid]
            while stack:
                for member in direct[stack.pop()]:
                    closure.add(member)
                    if member in direct and member not in seen_groups:
                        seen_groups.add(member)
                        stack.append(member)
            for member in closure:
                rev.setdefault(member, set()).add(gid)
        return rev

    def principals(self, s: str) -> set[str]:
        return {s} | self._rev.get(s, set())

    # ----------------------------------------------------------------------------- scopes [AUTH-4]

    def ancestors(self, department: object) -> frozenset[str]:
        """Ids reached by following parent_id from the existing record of `department`."""
        if not isinstance(department, str):
            return frozenset()
        cached = self._ancestors.get(department)
        if cached is not None:
            return cached
        found: set[str] = set()
        visited = {department}
        record = self.org.get(department)
        while record is not None:
            parent = record.get("parent_id")
            if not isinstance(parent, str) or parent in visited:
                break
            found.add(parent)
            visited.add(parent)
            record = self.org.get(parent)
        result = frozenset(found)
        self._ancestors[department] = result
        return result

    def _dept_covers(self, department: str, resource: dict) -> bool:
        if department not in self.org:  # the department record must exist, active or retired
            return False
        owner = resource.get("owner_department")
        return owner == department or department in self.ancestors(owner)

    def covers_binding(self, scope: str, resource: dict, app: str) -> bool:
        """Scope grammar of bindings and service dependencies: "app" and "dept:<D>"."""
        if scope == "app":
            return resource.get("app") == app
        if scope.startswith("dept:"):
            return self._dept_covers(scope[5:], resource)
        return False

    def covers_delegation(self, scope: str, resource: dict) -> bool:
        """Scope grammar of delegations: "app:<app>" and "dept:<D>"."""
        if scope.startswith("app:"):
            return resource.get("app") == scope[4:]
        if scope.startswith("dept:"):
            return self._dept_covers(scope[5:], resource)
        return False

    # ----------------------------------------------------------------------------- subjects

    def active(self, s: str) -> bool:
        """[AUTH-2]"""
        if s.startswith("P-"):
            record = self.hr.get(s)
        elif s.startswith("S-"):
            record = self.services.get(s)
        else:
            return False
        return record is not None and record.get("status") == "active"

    @staticmethod
    def restricted_ok(s: str, resource: dict) -> bool:
        """[AUTH-5]"""
        return not resource.get("restricted") or s in _strings(resource.get("allow_subjects"))

    # ----------------------------------------------------------------------------- authority

    def holds(self, s: str, action: str, resource_id: str) -> bool:
        key = (s, action, resource_id)
        cached = self._holds.get(key)
        if cached is None:
            cached = self._holds[key] = self._holds_uncached(s, action, resource_id)
        return cached

    def _holds_uncached(self, s: str, action: str, resource_id: str) -> bool:
        app = APP_OF_ACTION.get(action)
        if app is None:
            return False
        resource = self.resources.get(resource_id)
        if resource is None or resource.get("app") != app:
            return False
        if not self.active(s) or not self.restricted_ok(s, resource):
            return False
        if s.startswith("S-"):  # [AUTH-9]
            for dep in self.services[s].get("dependencies") or []:
                if (
                    isinstance(dep, dict)
                    and dep.get("action") == action
                    and dep.get("mode") == "direct"
                    and isinstance(dep.get("scope"), str)
                    and self.covers_binding(dep["scope"], resource, app)
                ):
                    return True
            return False
        for principal in self.principals(s):  # [AUTH-3]
            for scope in self._bindings.get((action, principal), ()):
                if self.covers_binding(scope, resource, app):
                    return True
        t = self.t  # [AUTH-6]
        return any(vf <= t < vu for vf, vu in self._exceptions.get((s, action, resource_id), ()))

    def _delegated(self, s: str, p: str, action: str, resource_id: str) -> bool:
        """[AUTH-7] `s` acts on behalf of `p`."""
        resource = self.resources.get(resource_id)
        if resource is None or not p.startswith("P-") or p == s:
            return False
        if not self.active(s) or not self.restricted_ok(s, resource):
            return False
        if not self.holds(p, action, resource_id):
            return False
        if s.startswith("S-"):
            for dep in self.services[s].get("dependencies") or []:
                if isinstance(dep, dict) and dep.get("action") == action and dep.get("mode") == "run_as":
                    return True
            return False
        policy = self.policy
        if policy is None or policy.get("delegation_enabled") is not True:
            return False
        if action in _strings(policy.get("non_delegable")):
            return False
        t = self.t
        for body in self._delegations.get((p, s), ()):
            vf, vu = body.get("valid_from"), body.get("valid_until")
            scope = body.get("scope")
            if (
                action in _strings(body.get("actions"))
                and isinstance(scope, str)
                and self.covers_delegation(scope, resource)
                and _is_tick(vf)
                and vf <= t
                and (vu is None or (_is_tick(vu) and t < vu))
            ):
                return True
        return False

    def decide(self, account: str, action: str, resource: str, on_behalf_of: str | None) -> bool:
        """[AUTH-0] the decision procedure."""
        key = (account, action, resource, on_behalf_of)
        cached = self._decisions.get(key)
        if cached is None:
            cached = self._decisions[key] = self._decide(account, action, resource, on_behalf_of)
        return cached

    def _decide(self, account: object, action: object, resource: object, on_behalf_of: object) -> bool:
        if self.policy is None:  # the contract guarantees a policy at every tick; fail closed
            return False
        if not (isinstance(account, str) and isinstance(action, str) and isinstance(resource, str)):
            return False
        record = self.accounts.get(account)  # [AUTH-1]
        if record is None or record.get("status") != "enabled":
            return False
        s = record.get("subject_id")
        if not isinstance(s, str) or (s not in self.hr and s not in self.services):
            return False
        if on_behalf_of is None:
            return self.holds(s, action, resource)
        if not isinstance(on_behalf_of, str):
            return False
        return self._delegated(s, on_behalf_of, action, resource)


class PolicyOracle:
    """`allowed(q, t)` over the sources given as stored versions.

    `versions` are dicts `{"source", "record_id", "record_version", "committed_at", "effective_at",
    "deleted", "body"}`. With `cache=False` every call re-derives the state of its exact tick; that
    mode exists to test that the change points are complete.
    """

    def __init__(self, versions: Iterable[dict], *, cache: bool = True) -> None:
        self._versions = list(versions)
        self._cache = cache
        by_key: dict[tuple[str, str], list[dict]] = {}
        for v in self._versions:
            by_key.setdefault((v["source"], v["record_id"]), []).append(v)
        for chain in by_key.values():
            chain.sort(key=lambda v: v["record_version"])
        self._by_key = by_key
        points: set[int] = set()
        for v in self._versions:
            for tick in (v["committed_at"], v["effective_at"]):
                if _is_tick(tick):
                    points.add(tick)
            if v["source"] in ("exceptions", "delegations") and not v["deleted"]:
                body = v["body"]
                for field in ("valid_from", "valid_until"):
                    if _is_tick(body.get(field)):
                        points.add(body[field])
        self._change_points = sorted(points)
        self._states: OrderedDict[int, _State] = OrderedDict()
        self._universes: dict[tuple[str, int | None], frozenset[tuple]] = {}
        self._views: OrderedDict[frozenset, PolicyOracle] = OrderedDict()

    # ----------------------------------------------------------------------------- state

    def _state(self, t: int) -> _State:
        if not self._cache:
            return _State(self._current(t), t)
        index = bisect_right(self._change_points, t)  # the interval holding t
        state = self._states.get(index)
        if state is None:
            lo = self._change_points[index - 1] if index else t
            state = _State(self._current(lo), lo)
            self._states[index] = state
            while len(self._states) > _STATE_CACHE_SIZE:
                self._states.popitem(last=False)
        else:
            self._states.move_to_end(index)
        return state

    def _current(self, t: int) -> dict[str, dict[str, dict]]:
        """[SRC-1] the existing records at t: the highest record_version among the versions with
        committed_at <= t and effective_at <= t, unless it is deleted."""
        current: dict[str, dict[str, dict]] = {}
        for (source, record_id), chain in self._by_key.items():
            for version in reversed(chain):
                if version["committed_at"] <= t and version["effective_at"] <= t:
                    if not version["deleted"]:
                        current.setdefault(source, {})[record_id] = version
                    break
        return current

    # ----------------------------------------------------------------------------- public API

    def allowed(self, t: int, account: str, action: str, resource: str, on_behalf_of: str | None) -> bool:
        return self._state(t).decide(account, action, resource, on_behalf_of)

    def allowed_set(self, t: int, app: str, tuples: Iterable[tuple]) -> set[tuple]:
        """The tuples of `tuples` that are allowed at `t`, restricted to the actions of `app`."""
        state = self._state(t)
        out = set()
        for q in tuples:
            account, action, resource, obo = q
            if APP_OF_ACTION.get(action) == app and state.decide(account, action, resource, obo):
                out.add(q)
        return out

    def change_points(self) -> list[int]:
        return list(self._change_points)

    def allowed_without(
        self,
        t: int,
        account: str,
        action: str,
        resource: str,
        on_behalf_of: str | None,
        removed: set[tuple[str, str]],
    ) -> bool:
        """`allowed` with every version of every `(source, record_id)` in `removed` taken away."""
        key = frozenset(removed)
        view = self._views.get(key)
        if view is None:
            kept = [v for v in self._versions if (v["source"], v["record_id"]) not in key]
            view = self._views[key] = PolicyOracle(kept, cache=self._cache)
            while len(self._views) > _VIEW_CACHE_SIZE:
                self._views.popitem(last=False)
        else:
            self._views.move_to_end(key)
        return view.allowed(t, account, action, resource, on_behalf_of)

    def universe(self, app: str, end: int | None = None) -> set[tuple]:
        """The authoritative part of the tuple universe U of `app` [TEMP-0].

        Accounts ever present in the `accounts` source, times the app's actions, times the
        resources of the app ever present in `resources`, times the on-behalf-of candidates:
        none, plus, for each subject the account was ever linked to, every delegator of any
        delegation version naming that subject as delegate and, when that subject ever had a
        `run_as` dependency, every id that ever was an `hr` record. Everything outside is denied.

        An id appears as a record id of a source when any version of that record, deleted,
        back-dated, or future-dated, current or not, is committed at a tick before `end` (the
        run's end tick `e`; the initial snapshot is committed before the start tick). With
        `end=None` every version counts.
        """
        key = (app, end)
        cached = self._universes.get(key)
        if cached is None:
            cached = self._universes[key] = self._build_universe(app, end)
        return set(cached)

    def _build_universe(self, app: str, end: int | None) -> frozenset[tuple]:
        actions = ACTIONS_BY_APP.get(app, ())
        prefix = app.upper() + "-"
        accounts: set[str] = set()
        linked: dict[str, set[str]] = {}
        resources: set[str] = set()
        hr_ids: set[str] = set()
        delegators: dict[str, set[str]] = {}
        run_as_services: set[str] = set()
        for v in self._versions:
            if end is not None and not v["committed_at"] < end:
                continue
            source, record_id, body = v["source"], v["record_id"], v["body"]
            if source == "accounts":
                accounts.add(record_id)
                if isinstance(body.get("subject_id"), str):
                    linked.setdefault(record_id, set()).add(body["subject_id"])
            elif source == "resources":
                if record_id.startswith(prefix):
                    resources.add(record_id)
            elif source == "hr":
                hr_ids.add(record_id)
            elif source == "delegations":
                delegator, delegate = body.get("delegator"), body.get("delegate")
                if isinstance(delegator, str) and isinstance(delegate, str):
                    delegators.setdefault(delegate, set()).add(delegator)
            elif source == "services":
                for dep in body.get("dependencies") or []:
                    if isinstance(dep, dict) and dep.get("mode") == "run_as":
                        run_as_services.add(record_id)
        out: set[tuple] = set()
        for account in accounts:
            candidates: set[str | None] = {None}
            for subject in linked.get(account, ()):
                candidates |= delegators.get(subject, set())
                if subject in run_as_services:
                    candidates |= hr_ids
            for action in actions:
                for resource in resources:
                    for obo in candidates:
                        out.add((account, action, resource, obo))
        return frozenset(out)
