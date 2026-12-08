"""Policy selection and the two group catalogs (legacy and central) with their bindings."""


def selected_policy(policies):
    """The policy in force: the greatest by (effective_at, committed_at, record_id), or None."""
    if not policies:
        return None
    return max(policies.values(), key=lambda p: (p["effective_at"], p["committed_at"], p["record_id"]))


class Catalog:
    """Groups and bindings of one catalog; `members[g]` is every id group `g` includes."""

    def __init__(self, name, groups, bindings, members):
        self.name = name
        self.groups = groups
        self.bindings = bindings
        self.members = members

    def subjects(self, principal):
        """The ids a binding whose principal is `principal` applies to."""
        if principal in self.groups:
            return self.members[principal]
        return {principal}


def _direct(group, people):
    """The group's listed members plus, for a department group, every person currently in that department."""
    found = set(group["members"])
    department = group.get("dynamic_department")
    if department is not None:
        found |= {pid for pid, person in people.items() if person["department_id"] == department}
    return found


def _expand(group_id, groups, people):
    found, stack, seen = set(), [group_id], {group_id}
    while stack:
        for member in _direct(groups[stack.pop()], people):
            found.add(member)
            if member in groups and member not in seen:
                seen.add(member)
                stack.append(member)
    return found


def _closure(group_id, groups, people, seen):
    """Every id `group_id` includes, through member groups to any depth; `seen` stops cycles."""
    seen.add(group_id)
    found = set()
    for member in sorted(_direct(groups[group_id], people)):
        found.add(member)
        if member in groups and member not in seen:
            found |= _closure(member, groups, people, seen)
    return found


def legacy_catalog(cache, people):
    groups = cache.current("legacy_groups")
    members = {gid: _expand(gid, groups, people) for gid in groups}
    return Catalog("legacy", groups, cache.current("legacy_bindings"), members)


def central_catalog(cache, people):
    groups = cache.current("groups")
    members = {gid: _closure(gid, groups, people, set()) for gid in groups}
    return Catalog("central", groups, cache.current("bindings"), members)


def catalog_for(policy, cache, people):
    """The catalog the policy's `binding_source` names."""
    if policy["binding_source"] == "central":
        return central_catalog(cache, people)
    return legacy_catalog(cache, people)
