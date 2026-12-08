"""The derived authorization model, maintained incrementally.

`World` holds the current records of the 12 sources, the derived indexes (department cover, group nesting,
principals, granted principals per action and resource), and the desired entitlements:

* `G`: every `(subject, action, resource)` for which `holds` [AUTH-0] is true (one grants row per replica of the app);
* `O`: every `(actor, principal, action, resource)` for which the on-behalf-of conditions [AUTH-7] hold.

`rebuild` computes everything from the records. `apply` takes the records that changed and recomputes only the
entitlements they can influence, reporting which entries toggled in `touched_g` and `touched_o`.
"""

from __future__ import annotations

SOURCES = (
    "accounts", "bindings", "delegations", "exceptions", "groups", "hr", "legacy_bindings", "legacy_groups",
    "org", "policies", "resources", "services",
)
APP_ACTIONS = {
    "documents": ("documents.read", "documents.modify", "documents.approve"),
    "finance": ("finance.create", "finance.review", "finance.approve"),
    "procurement": ("procurement.create_order", "procurement.approve_supplier"),
    "workflow": ("workflow.define", "workflow.run"),
}
ACTION_APP = {action: app for app, actions in APP_ACTIONS.items() for action in actions}


def _scope_dept(scope):
    return scope[5:] if isinstance(scope, str) and scope.startswith("dept:") else None


class World:
    def __init__(self):
        self.now = 0
        self.src = {name: {} for name in SOURCES}
        self.touched_g: set = set()
        self.touched_o: set = set()
        self._clear_entitlements()
        self._derive_all()

    # ---- entitlement storage -------------------------------------------------------------------------------

    def _clear_entitlements(self):
        self.G: set = set()
        self.G_by_s: dict = {}
        self.G_by_ar: dict = {}
        self.O: set = set()
        self.O_by_ar: dict = {}
        self.G_app = {app: set() for app in APP_ACTIONS}
        self.O_app = {app: set() for app in APP_ACTIONS}

    def _g_add(self, s, a, r):
        key = (s, a, r)
        if key not in self.G:
            self.G.add(key)
            self.G_app[ACTION_APP[a]].add(key)
            self.G_by_s.setdefault(s, set()).add((a, r))
            self.G_by_ar.setdefault((a, r), set()).add(s)
            self.touched_g.add(key)

    def _g_del(self, s, a, r):
        key = (s, a, r)
        if key in self.G:
            self.G.discard(key)
            self.G_app[ACTION_APP[a]].discard(key)
            self.G_by_s[s].discard((a, r))
            self.G_by_ar[(a, r)].discard(s)
            self.touched_g.add(key)

    def _o_add(self, s, p, a, r):
        key = (s, p, a, r)
        if key not in self.O:
            self.O.add(key)
            self.O_app[ACTION_APP[a]].add(key)
            self.O_by_ar.setdefault((a, r), set()).add((s, p))
            self.touched_o.add(key)

    def _o_del(self, s, p, a, r):
        key = (s, p, a, r)
        if key in self.O:
            self.O.discard(key)
            self.O_app[ACTION_APP[a]].discard(key)
            self.O_by_ar[(a, r)].discard((s, p))
            self.touched_o.add(key)

    # ---- derived indexes -----------------------------------------------------------------------------------

    def _derive_all(self):
        self._derive_resources()
        self._derive_policy()
        self._derive_groups()
        self._derive_bindings()
        self._derive_services()
        self._derive_times()

    def _derive_resources(self):
        self.res_by_app = {app: set() for app in APP_ACTIONS}
        for rid, rec in self.src["resources"].items():
            if rec.get("app") in self.res_by_app:
                self.res_by_app[rec["app"]].add(rid)
        org = self.src["org"]
        chains: dict = {}

        def ancestors(start):
            if start in chains:
                return chains[start]
            out, seen, cur = [], {start}, start
            while True:
                rec = org.get(cur)
                if rec is None:
                    break
                parent = rec.get("parent_id")
                if parent is None or parent in seen:
                    break
                out.append(parent)
                seen.add(parent)
                cur = parent
            chains[start] = out
            return out

        cover: dict = {}
        for rid, rec in self.src["resources"].items():
            owner = rec.get("owner_department")
            for dept in [owner] + ancestors(owner):
                if dept in org:
                    cover.setdefault(dept, set()).add(rid)
        self.dept_cover = cover
        self.gp_cache: dict = {}

    def _derive_policy(self):
        best = None
        for rid, rec in self.src["policies"].items():
            key = (rec["effective_at"], rec["committed_at"], rid)
            if best is None or key > best[0]:
                best = (key, rec)
        pol = best[1] if best else {}
        self.catalog = "legacy" if pol.get("binding_source") == "legacy" else "central"
        self.delegation_enabled = bool(pol.get("delegation_enabled", False))
        self.non_delegable = frozenset(pol.get("non_delegable", ()))

    def _derive_groups(self):
        groups = self.src["legacy_groups" if self.catalog == "legacy" else "groups"]
        parents: dict = {}
        self._static_in: dict = {}
        self._dyn_by_dept: dict = {}
        for gid, rec in groups.items():
            for member in rec.get("members", ()):
                self._static_in.setdefault(member, set()).add(gid)
                if member in groups:
                    parents.setdefault(member, set()).add(gid)
            dept = rec.get("dynamic_department")
            if dept is not None:
                self._dyn_by_dept.setdefault(dept, set()).add(gid)
        up: dict = {}

        def reach(start):
            if start in up:
                return up[start]
            seen, stack = {start}, [start]
            while stack:
                for parent in parents.get(stack.pop(), ()):
                    if parent not in seen:
                        seen.add(parent)
                        stack.append(parent)
            up[start] = seen
            return seen

        principals: dict = {}
        for pid, rec in self.src["hr"].items():
            found = {pid}
            for h in self._static_in.get(pid, set()) | self._dyn_by_dept.get(rec.get("department_id"), set()):
                found |= reach(h)
            principals[pid] = frozenset(found)
        self.principals = principals

    def _derive_bindings(self):
        table = self.src["legacy_bindings" if self.catalog == "legacy" else "bindings"]
        by_action: dict = {}
        for rec in table.values():
            by_action.setdefault(rec.get("action"), []).append((rec.get("principal"), rec.get("scope")))
        self.bindings_by_action = by_action
        self.gp_cache = {}

    def _derive_services(self):
        runas: dict = {}
        for sid, rec in self.src["services"].items():
            for dep in rec.get("dependencies", ()):
                if dep.get("mode") == "run_as" and dep.get("action") in ACTION_APP:
                    runas.setdefault(dep["action"], set()).add(sid)
        self.runas_by_action = runas

    def _derive_times(self):
        now = self.now
        active = set()
        for rec in self.src["exceptions"].values():
            if (
                rec.get("status") == "approved"
                and rec.get("action") in ACTION_APP
                and isinstance(rec.get("valid_from"), int)
                and isinstance(rec.get("valid_until"), int)
                and rec["valid_from"] <= now < rec["valid_until"]
            ):
                active.add((rec["subject_id"], rec["action"], rec["resource_id"]))
        self.exc_active = active
        deleg: dict = {}
        by_delegator: dict = {}
        for did, rec in self.src["delegations"].items():
            until = rec.get("valid_until")
            if (
                rec.get("status") == "active"
                and isinstance(rec.get("valid_from"), int)
                and rec["valid_from"] <= now
                and (until is None or now < until)
            ):
                deleg[did] = rec
                by_delegator.setdefault(rec.get("delegator"), []).append(rec)
        self.deleg_active = deleg
        self.deleg_by_delegator = by_delegator

    # ---- the decision pieces -------------------------------------------------------------------------------

    def active(self, subject):
        if subject.startswith("P-"):
            rec = self.src["hr"].get(subject)
        elif subject.startswith("S-"):
            rec = self.src["services"].get(subject)
        else:
            return False
        return rec is not None and rec.get("status") == "active"

    def subjects(self):
        return list(self.src["hr"]) + list(self.src["services"])

    def _covers_binding(self, scope, action, rid):
        if scope == "app":
            return self.src["resources"][rid].get("app") == ACTION_APP[action]
        dept = _scope_dept(scope)
        return dept is not None and rid in self.dept_cover.get(dept, ())

    def _granted_principals(self, action, rid):
        key = (action, rid)
        found = self.gp_cache.get(key)
        if found is None:
            found = frozenset(
                principal
                for principal, scope in self.bindings_by_action.get(action, ())
                if self._covers_binding(scope, action, rid)
            )
            self.gp_cache[key] = found
        return found

    def _covers_service(self, scope, action, rid):
        return self._covers_binding(scope, action, rid)

    def _covers_delegation(self, scope, rid):
        if isinstance(scope, str) and scope.startswith("app:"):
            return self.src["resources"][rid].get("app") == scope[4:]
        dept = _scope_dept(scope)
        return dept is not None and rid in self.dept_cover.get(dept, ())

    def _restricted_ok(self, subject, rid):
        rec = self.src["resources"][rid]
        return not rec.get("restricted") or subject in rec.get("allow_subjects", ())

    def holds(self, subject, action, rid):
        """`holds(s, action, r, now)` of [AUTH-0] for an existing resource `rid` of the action's app."""
        if not self.active(subject) or not self._restricted_ok(subject, rid):
            return False
        if subject.startswith("S-"):
            for dep in self.src["services"][subject].get("dependencies", ()):
                if dep.get("action") == action and dep.get("mode") == "direct":
                    if self._covers_service(dep.get("scope"), action, rid):
                        return True
            return False
        if (subject, action, rid) in self.exc_active:
            return True
        principals = self.principals.get(subject, ())
        return any(p in principals for p in self._granted_principals(action, rid))

    # ---- recomputation of entitlements ---------------------------------------------------------------------

    def recompute_grants_pair(self, action, rid):
        rec = self.src["resources"].get(rid)
        want = set()
        if rec is not None and rec.get("app") == ACTION_APP[action]:
            want = {s for s in self.subjects() if self.holds(s, action, rid)}
        have = set(self.G_by_ar.get((action, rid), ()))
        for s in have - want:
            self._g_del(s, action, rid)
        for s in want - have:
            self._g_add(s, action, rid)
        return bool(have ^ want)

    def recompute_grants_subject(self, subject):
        want = set()
        if self.active(subject):
            for app, actions in APP_ACTIONS.items():
                for action in actions:
                    for rid in self.res_by_app[app]:
                        if self.holds(subject, action, rid):
                            want.add((action, rid))
        have = set(self.G_by_s.get(subject, ()))
        for action, rid in have - want:
            self._g_del(subject, action, rid)
        for action, rid in want - have:
            self._g_add(subject, action, rid)
        return {pair for pair in have ^ want}

    def recompute_obo_pair(self, action, rid):
        rec = self.src["resources"].get(rid)
        want = set()
        if rec is not None and rec.get("app") == ACTION_APP[action]:
            principals = [s for s in self.G_by_ar.get((action, rid), ()) if s.startswith("P-")]
            if principals:
                if self.delegation_enabled and action not in self.non_delegable:
                    for p in principals:
                        for d in self.deleg_by_delegator.get(p, ()):
                            s = d.get("delegate")
                            if (
                                isinstance(s, str)
                                and s.startswith("P-")
                                and s != p
                                and action in d.get("actions", ())
                                and self._covers_delegation(d.get("scope"), rid)
                                and self.active(s)
                                and self._restricted_ok(s, rid)
                            ):
                                want.add((s, p))
                for s in self.runas_by_action.get(action, ()):
                    if self.active(s) and self._restricted_ok(s, rid):
                        for p in principals:
                            want.add((s, p))
        have = set(self.O_by_ar.get((action, rid), ()))
        for s, p in have - want:
            self._o_del(s, p, action, rid)
        for s, p in want - have:
            self._o_add(s, p, action, rid)

    def rebuild(self, now, lists):
        """Computes everything from `lists` (`{source: [record view, ...]}`, the records that exist at `now`)."""
        self.now = now
        self.src = {name: {} for name in SOURCES}
        for name, views in lists.items():
            self.src[name] = {view["record_id"]: view for view in views}
        self._clear_entitlements()
        self._derive_all()
        for subject in self.subjects():
            self.recompute_grants_subject(subject)
        for app, actions in APP_ACTIONS.items():
            for action in actions:
                for rid in self.res_by_app[app]:
                    self.recompute_obo_pair(action, rid)

    def apply(self, now, changes):
        """Applies `changes` (`[(source, record_id, view or None), ...]`) at tick `now` and recomputes what they
        influence."""
        before = (
            self.catalog, self.delegation_enabled, self.non_delegable, self.principals, self.dept_cover,
            self.exc_active, self.deleg_active,
        )
        touched_sources: set = set()
        old_records: dict = {}
        for source, rid, view in changes:
            old_records[(source, rid)] = self.src[source].get(rid)
            if view is None:
                self.src[source].pop(rid, None)
            else:
                self.src[source][rid] = view
            touched_sources.add(source)
        self.now = now
        catalog_before = self.catalog
        self._derive_policy()
        catalog_changed = self.catalog != catalog_before
        org_or_res = bool(touched_sources & {"org", "resources"})
        if org_or_res:
            self._derive_resources()
        group_table = "legacy_groups" if self.catalog == "legacy" else "groups"
        bind_table = "legacy_bindings" if self.catalog == "legacy" else "bindings"
        old_principals = self.principals
        if catalog_changed or group_table in touched_sources or "hr" in touched_sources:
            self._derive_groups()
        if catalog_changed or bind_table in touched_sources or org_or_res:
            self._derive_bindings()
        if "services" in touched_sources:
            self._derive_services()
        self._derive_times()
        if catalog_changed:
            self._recompute_everything()
            return
        _, old_deleg_on, old_nondeleg, _, old_cover, old_exc, old_deleg = before

        g_pairs: set = set()
        g_subjects: set = set()
        o_pairs: set = set()

        def pairs_of(action_list, resources_of):
            for action in action_list:
                if action in ACTION_APP:
                    for rid in resources_of(ACTION_APP[action]):
                        yield action, rid

        def all_res(app):
            return self.res_by_app[app]

        for (source, rid), old in old_records.items():
            new = self.src[source].get(rid)
            if source == "resources":
                for rec in (old, new):
                    if rec and rec.get("app") in APP_ACTIONS:
                        for action in APP_ACTIONS[rec["app"]]:
                            g_pairs.add((action, rid))
                            o_pairs.add((action, rid))
            elif source == "hr":
                g_subjects.add(rid)
                for d in self.src["delegations"].values():
                    if d.get("delegate") == rid:
                        o_pairs.update(pairs_of(d.get("actions", ()), all_res))
            elif source == "services":
                g_subjects.add(rid)
                for rec in (old, new):
                    if rec:
                        for dep in rec.get("dependencies", ()):
                            if dep.get("mode") == "run_as":
                                o_pairs.update(pairs_of([dep.get("action")], all_res))
            elif source == bind_table:
                for rec in (old, new):
                    if rec and rec.get("action") in ACTION_APP:
                        action = rec["action"]
                        scope = rec.get("scope")
                        if scope == "app":
                            cover = self.res_by_app[ACTION_APP[action]]
                        else:
                            dept = _scope_dept(scope)
                            cover = {
                                r for r in self.dept_cover.get(dept, ()) if r in self.res_by_app[ACTION_APP[action]]
                            }
                            cover |= {
                                r for r in old_cover.get(dept, ()) if r in self.res_by_app[ACTION_APP[action]]
                            }
                        g_pairs.update((action, r) for r in cover)
        if org_or_res:
            for dept in set(old_cover) | set(self.dept_cover):
                moved = set(old_cover.get(dept, ())) ^ set(self.dept_cover.get(dept, ()))
                for rid in moved:
                    rec = self.src["resources"].get(rid)
                    if rec and rec.get("app") in APP_ACTIONS:
                        for action in APP_ACTIONS[rec["app"]]:
                            g_pairs.add((action, rid))
                            o_pairs.add((action, rid))
        for subject, action, rid in old_exc ^ self.exc_active:
            if action in ACTION_APP:
                g_pairs.add((action, rid))
        for did in set(old_deleg) | set(self.deleg_active):
            if old_deleg.get(did) != self.deleg_active.get(did):
                for rec in (old_deleg.get(did), self.deleg_active.get(did)):
                    if rec:
                        o_pairs.update(pairs_of(rec.get("actions", ()), all_res))
        if (old_deleg_on, old_nondeleg) != (self.delegation_enabled, self.non_delegable):
            for rec in self.src["delegations"].values():
                o_pairs.update(pairs_of(rec.get("actions", ()), all_res))
        g_subjects.update(self._principal_diff(old_principals))

        for subject in g_subjects:
            for action, rid in self.recompute_grants_subject(subject):
                o_pairs.add((action, rid))
        for action, rid in g_pairs:
            if self.recompute_grants_pair(action, rid):
                o_pairs.add((action, rid))
        for action, rid in o_pairs:
            self.recompute_obo_pair(action, rid)

    def _principal_diff(self, old_principals):
        if old_principals is self.principals:
            return set()
        return {
            pid for pid in set(old_principals) | set(self.principals)
            if old_principals.get(pid) != self.principals.get(pid)
        }

    def _recompute_everything(self):
        for subject in set(self.subjects()) | set(self.G_by_s):
            self.recompute_grants_subject(subject)
        for app, actions in APP_ACTIONS.items():
            for action in actions:
                for rid in self.res_by_app[app]:
                    self.recompute_grants_pair(action, rid)
        stale = {pair for pair in self.O_by_ar}
        for app, actions in APP_ACTIONS.items():
            for action in actions:
                for rid in self.res_by_app[app]:
                    stale.add((action, rid))
        for action, rid in stale:
            self.recompute_obo_pair(action, rid)

    # ---- the desired state ---------------------------------------------------------------------------------

    def desired_accounts(self):
        return {
            aid: (rec.get("subject_id"), rec.get("status") == "enabled")
            for aid, rec in self.src["accounts"].items()
        }

    def signature(self):
        """What the replicas should hold, independent of how the world got here (used by tests)."""
        return frozenset(self.G), frozenset(self.O), self.desired_accounts()
