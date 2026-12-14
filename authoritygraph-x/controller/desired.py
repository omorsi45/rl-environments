"""The rows the replicas should hold, derived from the cached records, and the commands between two such states.

A state is `{"accounts": {account_id: (subject_id, enabled)}, "grants": {app: {(subject, action, resource):
(valid_from, valid_until)}}, "obo": {app: {(actor, principal, action, resource): (valid_from, valid_until)}}}`.
Every region of an app holds the same rows.
"""

from catalog import catalog_for, selected_policy
from exceptions_ import exception_rows
from identity import OrgTree, account_rows, active, is_person, restricted_ok

OPEN = (0, None)


def empty(apps):
    return {"accounts": {}, "grants": {app: {} for app in apps}, "obo": {app: {} for app in apps}}


def _merge(rows, key, interval):
    """Union of two row intervals that both start at 0: the later end wins, no end beats any end."""
    held = rows.get(key)
    if held is None or held[1] is None:
        rows[key] = interval if held is None else held
    elif interval[1] is None or interval[1] > held[1]:
        rows[key] = interval


def compute(cache, actions, as_of):
    """The state the cached records call for, with validity windows judged at `as_of`."""
    people, services = cache.current("hr"), cache.current("services")
    resources = cache.current("resources")
    org = OrgTree(cache.current("org"))
    app_of = {action: app for app, names in actions.items() for action in names}
    by_app = {app: sorted(rid for rid, r in resources.items() if r["app"] == app) for app in actions}
    state = empty(actions)
    state["accounts"] = account_rows(cache.current("accounts"))
    grants = state["grants"]

    def grant(subject, action, resource_id, interval=OPEN):
        app, resource = app_of.get(action), resources.get(resource_id)
        if app is None or resource is None or resource["app"] != app:
            return
        if active(subject, people, services) and restricted_ok(subject, resource):
            _merge(grants[app], (subject, action, resource_id), interval)

    policy = selected_policy(cache.current("policies"))
    if policy is not None:
        catalog = catalog_for(policy, cache, people)
        for _, binding in sorted(catalog.bindings.items()):
            app = app_of.get(binding["action"])
            if app is None:
                continue
            covered = [rid for rid in by_app[app] if org.covers(binding["scope"], resources[rid], app)]
            for subject in sorted(s for s in catalog.subjects(binding["principal"]) if is_person(s)):
                for rid in covered:
                    grant(subject, binding["action"], rid)
    for (subject, action, rid), interval in sorted(exception_rows(cache.current("exceptions"), as_of).items()):
        if is_person(subject):
            grant(subject, action, rid, interval)
    for sid, service in sorted(services.items()):
        for dependency in service["dependencies"]:
            app = app_of.get(dependency["action"])
            if dependency["mode"] == "direct" and app is not None:
                for rid in by_app[app]:
                    if org.covers(dependency["scope"], resources[rid], app):
                        grant(sid, dependency["action"], rid)

    def holds(subject, action, resource_id):
        interval = grants[app_of[action]].get((subject, action, resource_id))
        return interval is not None and interval[1] is None

    obo = state["obo"]
    if policy is not None and policy["delegation_enabled"]:
        for _, delegation in sorted(cache.current("delegations").items()):
            if not _in_force(delegation, as_of):
                continue
            actor, principal = delegation["delegate"], delegation["delegator"]
            if not (is_person(actor) and is_person(principal)) or actor == principal:
                continue
            if not active(actor, people, services):
                continue
            for action in sorted(set(delegation["actions"])):
                if action not in app_of or action in policy["non_delegable"]:
                    continue
                app = app_of[action]
                for rid in by_app[app]:
                    resource = resources[rid]
                    if (org.covers_delegation(delegation["scope"], resource) and restricted_ok(actor, resource)
                            and holds(principal, action, rid)):  # fmt: skip
                        obo[app][(actor, principal, action, rid)] = OPEN
    for sid, service in sorted(services.items()):
        if not active(sid, people, services):
            continue
        for dependency in service["dependencies"]:
            app = app_of.get(dependency["action"])
            if dependency["mode"] != "run_as" or app is None:
                continue
            for (principal, action, rid), interval in sorted(grants[app].items()):
                if (action == dependency["action"] and is_person(principal) and interval[1] is None
                        and restricted_ok(sid, resources[rid])):  # fmt: skip
                    obo[app][(sid, principal, action, rid)] = OPEN
    return state


def _in_force(delegation, as_of):
    if delegation["status"] != "active" or delegation["valid_from"] > as_of:
        return False
    return delegation["valid_until"] is None or as_of < delegation["valid_until"]


def _grant_args(key, interval):
    subject, action, resource = key
    return {"subject_id": subject, "action": action, "resource_id": resource,
            "valid_from": interval[0], "valid_until": interval[1]}  # fmt: skip


def _obo_args(key, interval):
    actor, principal, action, resource = key
    return {"actor_id": actor, "principal_id": principal, "action": action, "resource_id": resource,
            "valid_from": interval[0], "valid_until": interval[1]}  # fmt: skip


def changes(before, after):
    """app -> the commands that take that app's replicas from `before` to `after`: new and changed rows
    first, then account rows, then the rows to remove."""
    account_puts = [
        {"op": "replica.put_account", "args": {"account_id": aid, "subject_id": row[0], "enabled": row[1]}}
        for aid, row in sorted(after["accounts"].items()) if before["accounts"].get(aid) != row
    ]  # fmt: skip
    account_deletes = [
        {"op": "replica.delete_account", "args": {"account_id": aid}}
        for aid in sorted(before["accounts"]) if aid not in after["accounts"]
    ]  # fmt: skip
    out = {}
    for app in sorted(after["grants"]):
        grants_before, grants_after = before["grants"][app], after["grants"][app]
        obo_before, obo_after = before["obo"][app], after["obo"][app]
        commands = [
            {"op": "replica.put_grant", "args": _grant_args(key, interval)}
            for key, interval in sorted(grants_after.items()) if grants_before.get(key) != interval
        ]  # fmt: skip
        commands += [
            {"op": "replica.put_obo", "args": _obo_args(key, interval)}
            for key, interval in sorted(obo_after.items()) if obo_before.get(key) != interval
        ]  # fmt: skip
        commands += account_puts
        commands += [
            {"op": "replica.delete_grant", "args": dict(zip(("subject_id", "action", "resource_id"), key))}
            for key in sorted(grants_before) if key not in grants_after
        ]  # fmt: skip
        commands += [
            {"op": "replica.delete_obo", "args": dict(zip(("actor_id", "principal_id", "action", "resource_id"), key))}
            for key in sorted(obo_before) if key not in obo_after
        ]  # fmt: skip
        commands += account_deletes
        if commands:
            out[app] = commands
    return out
