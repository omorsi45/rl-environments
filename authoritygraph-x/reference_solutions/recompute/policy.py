"""The authorization policy as replica rows: `desired_rows(snapshot, now)`.

Pure: no I/O, no clock. `snapshot` maps each source name to the list of record views `sources.list` returned at
`now` (current state), and may hold `snapshot["history"] = {source: {record_id: [version views]}}` from
`sources.history` for the records whose pending future-dated versions matter (`hr`, `services`, `policies`).

The result is `{replica: {"accounts": {account_id: row}, "grants": {(subject, action, resource): row},
"obo": {(actor, principal, action, resource): row}}}` for all 12 replicas. A grants or obo row carries the first
run of ticks, from `now` on, in which its tuple is authorized: a row authorized now starts at the earliest tick
from which the sources show it continuously authorized (0 when nothing time-limited bounds it) and ends at the
earliest known future tick at which it stops being authorized; a row authorized only later starts at that tick.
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
TIMED_SOURCES = ("hr", "services", "policies")
_VERSION_FIELDS = ("record_id", "record_version", "committed_at", "effective_at", "deleted")


def replica_ids() -> list[str]:
    return sorted(f"{app}/{region}" for app in ACTIONS for region in REGIONS)


def _body(view: dict) -> dict:
    return {key: value for key, value in view.items() if key not in _VERSION_FIELDS}


def _as_version(view: dict) -> dict:
    return {
        "record_version": view["record_version"],
        "committed_at": view["committed_at"],
        "effective_at": view["effective_at"],
        "deleted": bool(view.get("deleted", False)),
        "body": _body(view),
    }


class _Versions:
    """Every known version of every record of one source; `at(t)` resolves the current state rule [SRC-1]."""

    def __init__(self, snapshot: dict, source: str) -> None:
        history = snapshot.get("history", {}).get(source, {})
        by_id: dict[str, list[dict]] = {}
        for view in snapshot.get(source, []):
            if view["record_id"] not in history:
                by_id[view["record_id"]] = [_as_version(view)]
        for record_id, views in history.items():
            by_id[record_id] = sorted((_as_version(v) for v in views), key=lambda v: v["record_version"])
        self.by_id = by_id
        self._memo: dict[int, dict[str, dict]] = {}

    def at(self, t: int) -> dict[str, dict]:
        """`record_id -> version` for the records that exist at `t`."""
        if t not in self._memo:
            out: dict[str, dict] = {}
            for record_id, versions in self.by_id.items():
                for version in reversed(versions):
                    if version["effective_at"] <= t:
                        if not version["deleted"]:
                            out[record_id] = version
                        break
            self._memo[t] = out
        return self._memo[t]

    def pending(self, now: int) -> dict[str, list[int]]:
        """`record_id -> effective ticks after now` of versions that are higher than the record's current one."""
        current = {}
        for record_id, versions in self.by_id.items():
            current[record_id] = 0
            for version in reversed(versions):
                if version["effective_at"] <= now:
                    current[record_id] = version["record_version"]
                    break
        out: dict[str, list[int]] = {}
        for record_id, versions in self.by_id.items():
            ticks = [
                v["effective_at"]
                for v in versions
                if v["effective_at"] > now and v["record_version"] > current[record_id]
            ]
            if ticks:
                out[record_id] = sorted(set(ticks))
        return out


def pending_future(snapshot: dict, now: int) -> dict[str, list[str]]:
    """The ids, per timed source, that have a future-dated version still to take effect."""
    return {
        source: sorted(_Versions(snapshot, source).pending(now)) for source in TIMED_SOURCES
    }


class _World:
    def __init__(self, snapshot: dict, now: int) -> None:
        self.now = now
        self.versions = {source: _Versions(snapshot, source) for source in TIMED_SOURCES}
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

    def policy_and_hr_boundaries(self) -> list[int]:
        out: set[int] = set()
        for source in TIMED_SOURCES:
            for ticks in self.versions[source].pending(self.now).values():
                out.update(ticks)
        return sorted(out)

    def interval_boundaries(self) -> list[int]:
        """Every tick at which an approved exception or an active delegation starts or ends, past or future.

        Past ones are evaluated against the state as of now: they give a row built on an exception or a delegation
        the exact tick from which it has been continuously desired."""
        out: set[int] = set()
        for record in [*self.exceptions, *self.delegations]:
            for field in ("valid_from", "valid_until"):
                if isinstance(record.get(field), int):
                    out.add(record[field])
        return sorted(out)

    # ---- evaluation ---------------------------------------------------------------------------------------

    def base(self, t: int) -> dict:
        """Everything that depends on `hr`, `services`, and `policies` at `t`: the binding and service grants."""
        hr = {rid: v["body"] for rid, v in self.versions["hr"].at(t).items()}
        services = {rid: v["body"] for rid, v in self.versions["services"].at(t).items()}
        policies = self.versions["policies"].at(t)
        policy = {}
        if policies:
            chosen = max(policies, key=lambda rid: (policies[rid]["effective_at"], policies[rid]["committed_at"], rid))
            policy = policies[chosen]["body"]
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
    """For each key authorized at `now` or later, `(valid_from, valid_until)` of the run that contains `now` or,
    for a key authorized only later, of its first run. A run that reaches the earliest known tick starts at 0 and a
    run that reaches the last one never ends."""
    at = times.index(now)
    out: dict = {}
    for key in sets[at]:
        first = at
        while first > 0 and key in sets[first - 1]:
            first -= 1
        last = at + 1
        while last < len(times) and key in sets[last]:
            last += 1
        out[key] = (0 if first == 0 else times[first], times[last] if last < len(times) else None)
    for index in range(at + 1, len(times)):
        for key in sets[index]:
            if key in out:
                continue
            last = index + 1
            while last < len(times) and key in sets[last]:
                last += 1
            out[key] = (times[index], times[last] if last < len(times) else None)
    return out


def desired_rows(snapshot: dict, now: int) -> dict[str, dict[str, dict]]:
    world = _World(snapshot, now)
    boundaries = world.policy_and_hr_boundaries()
    intervals = world.interval_boundaries()
    # One tick before the earliest known boundary stands for all earlier time: a row authorized there has no
    # time-limited start and begins at 0.
    earliest = [min(intervals) - 1] if intervals and min(intervals) <= now else []
    times = sorted({now, *boundaries, *intervals, *earliest})
    segments: dict[int, dict] = {}
    grant_sets: list[set] = []
    obo_sets: list[set] = []
    for t in times:
        segment = max([now] + [b for b in boundaries if b <= t])
        if segment not in segments:
            segments[segment] = world.base(segment)
        grants, obo = world.at(t, segments[segment])
        grant_sets.append(grants)
        obo_sets.append(obo)
    grant_runs = _runs(times, grant_sets, now)
    obo_runs = _runs(times, obo_sets, now)

    accounts = {
        aid: {"account_id": aid, "subject_id": r.get("subject_id"), "enabled": r.get("status") == "enabled"}
        for aid, r in world.accounts.items()
    }
    per_app: dict[str, dict[str, dict]] = {app: {"accounts": accounts, "grants": {}, "obo": {}} for app in ACTIONS}
    for (subject, action, rid), (vf, vu) in grant_runs.items():
        per_app[ACTION_APP[action]]["grants"][(subject, action, rid)] = {
            "subject_id": subject,
            "action": action,
            "resource_id": rid,
            "valid_from": vf,
            "valid_until": vu,
        }
    for (actor, principal, action, rid), (vf, vu) in obo_runs.items():
        per_app[ACTION_APP[action]]["obo"][(actor, principal, action, rid)] = {
            "actor_id": actor,
            "principal_id": principal,
            "action": action,
            "resource_id": rid,
            "valid_from": vf,
            "valid_until": vu,
        }
    return {f"{app}/{region}": per_app[app] for app in ACTIONS for region in REGIONS}
