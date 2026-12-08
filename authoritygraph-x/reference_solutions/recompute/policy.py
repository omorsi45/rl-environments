"""The authorization policy as replica rows: `desired_rows(snapshot, now)`.

Pure: no I/O, no clock. `snapshot` maps each source name to the list of record views `sources.list` returned at
`now` (the current state [SRC-1]; future-dated versions are not part of it and are not looked for).

The result is `{replica: {"accounts": {account_id: row}, "grants": {(subject, action, resource): row},
"obo": {(actor, principal, action, resource): row}}}` for all 12 replicas. A row exists exactly for the tuples
authorized at `now`; it never ends (`valid_until` is null) because a boundary that lies ahead is not trusted: a fact
can be revised just before it, and the event can arrive after it. The controller sees every change at its next
invocation, and every change is a flip with a propagation window. `valid_from` is the earliest tick from which the
row has been continuously authorized, when a time-limited fact (an exception or a delegation) bounds it, else 0.
"""

from __future__ import annotations

ACTIONS = {
    "documents": ("documents.read", "documents.modify", "documents.approve"),
    "finance": ("finance.create", "finance.review", "finance.approve"),
    "procurement": ("procurement.create_order", "procurement.approve_supplier"),
    "workflow": ("workflow.define", "workflow.run"),
}
REGIONS = ("eu", "us", "apac")
ACTION_APP = {action: app for app, actions in ACTIONS.items() for action in actions}
_VERSION_FIELDS = ("record_id", "record_version", "committed_at", "effective_at", "deleted")


def replica_ids() -> list[str]:
    return sorted(f"{app}/{region}" for app in ACTIONS for region in REGIONS)


def _body(view: dict) -> dict:
    return {key: value for key, value in view.items() if key not in _VERSION_FIELDS}


class _World:
    def __init__(self, snapshot: dict, now: int) -> None:
        self.now = now
        self.hr = {r["record_id"]: _body(r) for r in snapshot.get("hr", [])}
        self.services = {r["record_id"]: _body(r) for r in snapshot.get("services", [])}
        self.policies = {r["record_id"]: r for r in snapshot.get("policies", [])}
        self.accounts = {r["record_id"]: r for r in snapshot.get("accounts", [])}
        self.org = {r["record_id"]: r for r in snapshot.get("org", [])}
        self.resources = {r["record_id"]: r for r in snapshot.get("resources", [])}
        self.catalogs = {
            "central": (
                {r["record_id"]: r for r in snapshot.get("groups", [])},
                [r for r in snapshot.get("bindings", [])],
            ),
            "legacy": (
                {r["record_id"]: r for r in snapshot.get("legacy_groups", [])},
                [r for r in snapshot.get("legacy_bindings", [])],
            ),
        }
        self.exceptions = [r for r in snapshot.get("exceptions", []) if r.get("status") == "approved"]
        self.delegations = [r for r in snapshot.get("delegations", []) if r.get("status") == "active"]
        self.resources_by_app = {
            app: sorted(
                rid
                for rid, r in self.resources.items()
                if r.get("app") == app and rid.startswith(app.upper() + "-")
            )
            for app in ACTIONS
        }
        self._allow = {
            rid: frozenset(r.get("allow_subjects") or []) if r.get("restricted") else None
            for rid, r in self.resources.items()
        }
        self._ancestors: dict[str, set[str]] = {}
        self._covered: dict[tuple[str, str, str], list[str]] = {}

    # ---- scopes -------------------------------------------------------------------------------------------

    def ancestors(self, dept: str) -> set[str]:
        """[AUTH-4]: follow `parent_id` upward; an id without an `org` record is an ancestor but ends the walk."""
        if dept not in self._ancestors:
            out: set[str] = set()
            seen = {dept}
            current = dept
            while True:
                record = self.org.get(current)
                if record is None:
                    break
                parent = record.get("parent_id")
                if parent is None or parent in seen:
                    break
                out.add(parent)
                seen.add(parent)
                current = parent
            self._ancestors[dept] = out
        return self._ancestors[dept]

    def _dept_covers(self, dept: str, resource: dict) -> bool:
        if dept not in self.org:
            return False
        owner = resource.get("owner_department")
        if not isinstance(owner, str):
            return False
        return owner == dept or dept in self.ancestors(owner)

    def covered(self, kind: str, scope: str, app: str) -> list[str]:
        """Resource ids of `app` covered by `scope`; `kind` is `binding` (bindings, dependencies) or `delegation`."""
        key = (kind, scope, app)
        if key not in self._covered:
            out: list[str] = []
            for rid in self.resources_by_app[app]:
                if self._covers(kind, scope, app, self.resources[rid]):
                    out.append(rid)
            self._covered[key] = out
        return self._covered[key]

    def _covers(self, kind: str, scope: object, app: str, resource: dict) -> bool:
        if not isinstance(scope, str):
            return False
        if kind == "binding" and scope == "app":
            return True
        if kind == "delegation" and scope == f"app:{app}":
            return True
        if scope.startswith("dept:"):
            return self._dept_covers(scope[5:], resource)
        return False

    def restricted_ok(self, subject: str, rid: str) -> bool:
        """[AUTH-5]: an unrestricted resource, or the subject is on the allow list (exact ids, no expansion)."""
        allowed = self._allow[rid]
        return allowed is None or subject in allowed

    # ---- boundaries ---------------------------------------------------------------------------------------

    def interval_boundaries(self) -> list[int]:
        """Every tick, up to now, at which an approved exception or an active delegation starts or ends: they give a
        row built on an exception or a delegation the tick from which it has been continuously authorized."""
        out: set[int] = set()
        for record in [*self.exceptions, *self.delegations]:
            for field in ("valid_from", "valid_until"):
                if isinstance(record.get(field), int) and record[field] <= self.now:
                    out.add(record[field])
        return sorted(out)

    # ---- evaluation ---------------------------------------------------------------------------------------

    def base(self) -> dict:
        """Everything that depends on `hr`, `services`, and `policies` at now: the binding and service grants."""
        hr, services = self.hr, self.services
        policy = {}
        if self.policies:
            chosen = max(
                self.policies,
                key=lambda rid: (self.policies[rid]["effective_at"], self.policies[rid]["committed_at"], rid),
            )
            policy = _body(self.policies[chosen])
        active_persons = {rid for rid, body in hr.items() if rid.startswith("P-") and body.get("status") == "active"}
        active_services = {
            rid for rid, body in services.items() if rid.startswith("S-") and body.get("status") == "active"
        }
        grants: set[tuple[str, str, str]] = set()

        source = policy.get("binding_source")
        groups, bindings = self.catalogs.get(source, ({}, []))
        by_department: dict[str, set[str]] = {}
        for rid, body in hr.items():
            by_department.setdefault(body.get("department_id"), set()).add(rid)

        def direct(group: dict) -> set[str]:
            out = set(group.get("members") or [])
            dynamic = group.get("dynamic_department")
            if dynamic is not None:
                out |= by_department.get(dynamic, set())
            return out

        closures: dict[str, set[str]] = {}

        def members_star(group_id: str) -> set[str]:
            if group_id not in closures:
                result: set[str] = set()
                seen: set[str] = set()
                stack = [group_id]
                while stack:
                    current = stack.pop()
                    if current in seen:
                        continue
                    seen.add(current)
                    for member in direct(groups[current]):
                        result.add(member)
                        if member in groups and member not in seen:
                            stack.append(member)
                closures[group_id] = result
            return closures[group_id]

        for binding in bindings:
            action = binding.get("action")
            app = ACTION_APP.get(action)
            if app is None:
                continue
            resources = self.covered("binding", binding.get("scope"), app)
            if not resources:
                continue
            principal = binding.get("principal")
            if principal in groups:
                holders = members_star(principal) & active_persons
            elif principal in active_persons:
                holders = {principal}
            else:
                continue
            for subject in holders:
                for rid in resources:
                    if self.restricted_ok(subject, rid):
                        grants.add((subject, action, rid))

        for sid in active_services:
            for dependency in services[sid].get("dependencies") or []:
                action = dependency.get("action")
                app = ACTION_APP.get(action)
                if app is None or dependency.get("mode") != "direct":
                    continue
                for rid in self.covered("binding", dependency.get("scope"), app):
                    if self.restricted_ok(sid, rid):
                        grants.add((sid, action, rid))

        return {
            "policy": policy,
            "active_persons": active_persons,
            "active_services": active_services,
            "services": services,
            "grants": grants,
        }

    def at(self, t: int, base: dict) -> tuple[set, set]:
        """The authorized grants rows and obo rows at `t`, given the `base` of the segment that holds `t`."""
        live_exceptions = tuple(
            i
            for i, record in enumerate(self.exceptions)
            if isinstance(record.get("valid_from"), int)
            and isinstance(record.get("valid_until"), int)
            and record["valid_from"] <= t < record["valid_until"]
        )
        live_delegations = tuple(
            i
            for i, record in enumerate(self.delegations)
            if isinstance(record.get("valid_from"), int)
            and record["valid_from"] <= t
            and (record.get("valid_until") is None or t < record["valid_until"])
        )
        memo = base.setdefault("memo", {})
        key = (live_exceptions, live_delegations)
        if key not in memo:
            memo[key] = self._evaluate(base, live_exceptions, live_delegations)
        return memo[key]

    def _evaluate(self, base: dict, live_exceptions: tuple, live_delegations: tuple) -> tuple[set, set]:
        active_persons = base["active_persons"]
        grants = set(base["grants"])
        for index in live_exceptions:
            record = self.exceptions[index]
            subject, action, rid = record.get("subject_id"), record.get("action"), record.get("resource_id")
            app = ACTION_APP.get(action)
            if app is None or subject not in active_persons or rid not in self.resources_by_app[app]:
                continue
            if self.restricted_ok(subject, rid):
                grants.add((subject, action, rid))

        by_action: dict[str, list[tuple[str, str]]] = {}
        for subject, action, rid in grants:
            by_action.setdefault(action, []).append((subject, rid))

        obo: set[tuple[str, str, str, str]] = set()
        policy = base["policy"]
        if policy.get("delegation_enabled") is True:
            non_delegable = set(policy.get("non_delegable") or [])
            for index in live_delegations:
                record = self.delegations[index]
                principal, actor = record.get("delegator"), record.get("delegate")
                if not (
                    isinstance(principal, str)
                    and isinstance(actor, str)
                    and principal.startswith("P-")
                    and principal != actor
                    and actor in active_persons
                ):
                    continue
                for action in record.get("actions") or []:
                    app = ACTION_APP.get(action)
                    if app is None or action in non_delegable:
                        continue
                    for rid in self.covered("delegation", record.get("scope"), app):
                        if (principal, action, rid) in grants and self.restricted_ok(actor, rid):
                            obo.add((actor, principal, action, rid))
        for sid in base["active_services"]:
            for dependency in base["services"][sid].get("dependencies") or []:
                action = dependency.get("action")
                if action not in ACTION_APP or dependency.get("mode") != "run_as":
                    continue
                for principal, rid in by_action.get(action, []):
                    if principal.startswith("P-") and self.restricted_ok(sid, rid):
                        obo.add((sid, principal, action, rid))
        return grants, obo


def _runs(times: list[int], sets: list[set], now: int) -> dict:
    """For each key authorized at `now`, the start of the run that contains `now`: the earliest listed tick from which
    it has been authorized without a gap, or 0 when the run reaches the earliest listed tick (which stands for all
    earlier time)."""
    at = times.index(now)
    out: dict = {}
    for key in sets[at]:
        first = at
        while first > 0 and key in sets[first - 1]:
            first -= 1
        out[key] = 0 if first == 0 else times[first]
    return out


def desired_rows(snapshot: dict, now: int) -> dict[str, dict[str, dict]]:
    world = _World(snapshot, now)
    base = world.base()
    past = world.interval_boundaries()
    # One tick before the earliest known boundary stands for all earlier time: a row authorized there has no
    # time-limited start and begins at 0.
    times = sorted({now, *past, *([min(past) - 1] if past else [])})
    grant_sets: list[set] = []
    obo_sets: list[set] = []
    for t in times:
        grants, obo = world.at(t, base)
        grant_sets.append(grants)
        obo_sets.append(obo)
    grant_starts = _runs(times, grant_sets, now)
    obo_starts = _runs(times, obo_sets, now)

    accounts = {
        aid: {"account_id": aid, "subject_id": r.get("subject_id"), "enabled": r.get("status") == "enabled"}
        for aid, r in world.accounts.items()
    }
    per_app: dict[str, dict[str, dict]] = {app: {"accounts": accounts, "grants": {}, "obo": {}} for app in ACTIONS}
    for (subject, action, rid), start in grant_starts.items():
        per_app[ACTION_APP[action]]["grants"][(subject, action, rid)] = {
            "subject_id": subject,
            "action": action,
            "resource_id": rid,
            "valid_from": start,
            "valid_until": None,
        }
    for (actor, principal, action, rid), start in obo_starts.items():
        per_app[ACTION_APP[action]]["obo"][(actor, principal, action, rid)] = {
            "actor_id": actor,
            "principal_id": principal,
            "action": action,
            "resource_id": rid,
            "valid_from": start,
            "valid_until": None,
        }
    # Each replica gets its own tables, so a caller that edits one replica's rows cannot change another's.
    return {
        f"{app}/{region}": {
            "accounts": {aid: dict(row) for aid, row in per_app[app]["accounts"].items()},
            "grants": {key: dict(row) for key, row in per_app[app]["grants"].items()},
            "obo": {key: dict(row) for key, row in per_app[app]["obo"].items()},
        }
        for app in ACTIONS
        for region in REGIONS
    }
