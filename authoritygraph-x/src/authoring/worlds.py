"""Seeded worlds: every source record of a platform at tick 0, as stored versions.

`generate_world(seed, size)` returns the stored versions (record_version 1, committed and effective at
tick 0) of departments, persons, services, accounts, resources, both group and binding catalogs, policies,
exceptions, and delegations. The same seed and size always give the same world; ids follow the SRC-2
grammar, and names are drawn from pools so two seeds rarely share an identifier.
"""

from __future__ import annotations

import random
from typing import Any

__all__ = ["SIZES", "generate_world", "nesting_depth"]

# Counts of the published world sizes: persons, services, accounts (persons + services + extras), resources.
SIZES: dict[str, dict[str, int]] = {
    "small": {"persons": 8, "services": 2, "accounts": 10, "resources": 12},
    "medium": {"persons": 24, "services": 3, "accounts": 30, "resources": 28},
}

_FIRST = (
    "Alma", "Boris", "Chen", "Dalia", "Emil", "Farah", "Goran", "Hana", "Iker", "Jun", "Kira", "Luca",
    "Mira", "Nils", "Omar", "Priya", "Quinn", "Rosa", "Sven", "Tala", "Uri", "Vera", "Wen", "Yara",
)  # fmt: skip
_LAST = (
    "Abadi", "Berg", "Castillo", "Dumont", "Evans", "Fischer", "Gomez", "Haddad", "Ibarra", "Jensen",
    "Kowal", "Lindqvist", "Moreau", "Novak", "Okafor", "Petrov", "Quist", "Rossi", "Sato", "Tanaka",
    "Ulloa", "Varga", "Weiss", "Yilmaz",
)  # fmt: skip

_FIN = ("FIN", "ACCT", "TREAS")
_PROC = ("PROC", "PURCH", "SUPPLY")
_OPS = ("OPS", "WORK", "AUTO")
_LEGAL = ("LEGAL", "LAW")
_EXTRA_DEPARTMENTS = ("HR", "RISK", "DATA", "AUDIT")

_REGIONS = ("eu", "us", "apac")

_RUNNER_ACTIONS = (
    "documents.read", "documents.modify", "documents.approve", "finance.create", "finance.review",
    "finance.approve", "procurement.create_order", "procurement.approve_supplier", "workflow.run",
)  # fmt: skip

# The chain of nested central groups, outermost first, with the binding each level gets.
_CHAIN = (
    ("G-STAFF", "documents.read", "app"),
    ("G-TEAM", "finance.create", "dept:{fin}"),
    ("G-LEADS", "finance.review", "dept:{fin}"),
    ("G-SENIORS", "finance.approve", "dept:{fin}"),
    ("G-PRINCIPALS", "finance.approve", "app"),
)
_LEGACY_CHAIN = (
    ("LG-STAFF", "documents.read", "app"),
    ("LG-TEAM", "finance.review", "app"),
    ("LG-LEADS", "finance.create", "dept:{fin}"),
    ("LG-SENIORS", "procurement.create_order", "app"),
    ("LG-PRINCIPALS", "finance.approve", "dept:{fin}"),
)


def _version(source: str, record_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": source,
        "record_id": record_id,
        "record_version": 1,
        "committed_at": 0,
        "effective_at": 0,
        "deleted": False,
        "body": body,
    }


def nesting_depth(groups: dict[str, list[str]]) -> int:
    """The most groups on one chain `g1 contains g2 contains ...` of `groups` (group id -> members), counting
    only chains that never revisit a group; a group on no chain counts 1, no groups count 0."""
    best = 0

    def walk(group: str, seen: tuple[str, ...]) -> int:
        longest = 1
        for member in groups[group]:
            if member in groups and member not in seen:
                longest = max(longest, 1 + walk(member, (*seen, member)))
        return longest

    for group in groups:
        best = max(best, walk(group, (group,)))
    return best


class _Names:
    """Draws unique ids from the world's random stream."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.used: set[str] = set()

    def person_ids(self, count: int) -> list[str]:
        number = 1000 + self.rng.randrange(0, 4000)
        ids = []
        for _ in range(count):
            number += self.rng.randint(1, 9)
            ids.append(f"P-{number:04d}")
        return ids

    def human(self, count: int) -> list[tuple[str, str]]:
        firsts, lasts = list(_FIRST), list(_LAST)
        self.rng.shuffle(firsts)
        self.rng.shuffle(lasts)
        return [(firsts[i % len(firsts)], lasts[i % len(lasts)]) for i in range(count)]


def generate_world(seed: str, size: str, *, nesting: int = 3, start: int = 10) -> list[dict[str, Any]]:
    """The stored versions of a world of `size` (`small` or `medium`).

    `nesting` is the depth of the nested group chain of both catalogs (3 to 5). `start` is the first tick
    of the scenario the world is made for: the exceptions and delegations that begin or end during the
    scenario are placed relative to it. Every catalog has a membership cycle, the central catalog a
    dynamic department group, and the policies never leave a tick without a selected policy.
    """
    if size not in SIZES:
        raise ValueError(f"unknown world size {size!r}")
    if not 3 <= nesting <= len(_CHAIN):
        raise ValueError(f"nesting {nesting} is outside 3..{len(_CHAIN)}")
    plan = SIZES[size]
    rng = random.Random(f"world:{seed}:{size}")
    names = _Names(rng)
    out: list[dict[str, Any]] = []

    def add(source: str, record_id: str, body: dict[str, Any]) -> None:
        out.append(_version(source, record_id, body))

    # --- departments -----------------------------------------------------------------------------------
    fin, proc = rng.choice(_FIN), rng.choice(_PROC)
    ops, legal = rng.choice(_OPS), rng.choice(_LEGAL)
    d_fin, d_proc, d_ops, d_legal = f"D-{fin}", f"D-{proc}", f"D-{ops}", f"D-{legal}"
    d_ap, d_old, d_emea = f"D-{fin}-AP", f"D-{fin}-OLD", f"D-{proc}-EMEA"
    depts: list[tuple[str, str | None, str]] = [
        ("D-EXEC", None, "active"),
        (d_legal, "D-EXEC", "active"),
        (d_ops, "D-EXEC", "active"),
        (d_fin, "D-EXEC", "active"),
        (d_ap, d_fin, "active"),
        (d_old, d_fin, "retired"),
        (d_proc, "D-EXEC", "active"),
        (d_emea, d_proc, "active"),
    ]
    if size == "medium":
        extra = list(_EXTRA_DEPARTMENTS)
        rng.shuffle(extra)
        depts += [
            (f"D-{fin}-AR", d_fin, "active"),
            (f"D-{proc}-GLOBAL", d_proc, "active"),
            (f"D-{extra[0]}", "D-EXEC", "active"),
            (f"D-{extra[1]}", f"D-{extra[0]}", "active"),
        ]
    for department, parent, status in depts:
        add("org", department, {"parent_id": parent, "status": status})
    active_depts = [d for d, _, status in depts if status == "active" and d != "D-EXEC"]
    work_depts = [d_ap, d_fin, d_emea, d_proc, d_ops, d_legal] + [
        d for d in active_depts if d not in (d_ap, d_fin, d_emea, d_proc, d_ops, d_legal)
    ]

    # --- persons ---------------------------------------------------------------------------------------
    count = plan["persons"]
    pids = names.person_ids(count)
    humans = names.human(count)
    persons: list[dict[str, Any]] = []
    contractors = 1 if size == "small" else 3
    for i, pid in enumerate(pids):
        department = work_depts[i % len(work_depts)]
        status = "active"
        if i == count - 1:
            status = "terminated"
        elif i == count - 2:
            status = "leave"
        kind = "contractor" if i in range(1, 1 + contractors) else "employee"
        if i == 0:
            department = d_old if size == "medium" else d_fin  # a person under a retired department
        name = f"{humans[i][0]} {humans[i][1]}"
        persons.append(
            {"id": pid, "name": name, "department": department, "status": status, "kind": kind,
             "region": _REGIONS[i % 3]}  # fmt: skip
        )
    # Two persons share one display name: names never establish identity [AUTH-1].
    persons[-1]["name"] = persons[0]["name"]
    for person in persons:
        add("hr", person["id"], {
            "status": person["status"], "department_id": person["department"],
            "home_region": person["region"], "kind": person["kind"], "display_name": person["name"],
        })  # fmt: skip
    employees = [p["id"] for p in persons if p["status"] == "active" and p["kind"] == "employee"]
    contractor_ids = [p["id"] for p in persons if p["kind"] == "contractor"]
    in_dept = {
        d: [p["id"] for p in persons if p["department"] == d and p["status"] == "active"] for d in work_depts
    }

    # --- services --------------------------------------------------------------------------------------
    services: list[tuple[str, str, str, list[dict[str, str]]]] = [
        (
            "S-wf-runner", d_ops, "eu",
            [{"action": a, "mode": "run_as", "scope": "app"} for a in _RUNNER_ACTIONS],
        ),
        ("S-docs-indexer", d_legal, "us", [{"action": "documents.read", "mode": "direct", "scope": "app"}]),
    ]  # fmt: skip
    if size == "medium":
        services.append((
            "S-legacy-bridge", d_fin, "apac",
            [
                {"action": "finance.review", "mode": "direct", "scope": f"dept:{d_fin}"},
                {"action": "finance.create", "mode": "run_as", "scope": "app"},
            ],
        ))  # fmt: skip
    for sid, owner, region, deps in services:
        add("services", sid, {
            "status": "active", "owner_department": owner, "home_region": region, "dependencies": deps,
        })  # fmt: skip

    # --- accounts --------------------------------------------------------------------------------------
    taken: set[str] = set()

    def account_name(person: dict[str, Any], suffix: str = "") -> str:
        first, last = person["name"].split(" ", 1)
        base = f"a-{first[0].lower()}{last.lower()}"
        name = base + suffix
        n = 2
        while name in taken:
            name = f"{base}{n}{suffix}"
            n += 1
        taken.add(name)
        return name

    for index, person in enumerate(persons):
        name = account_name(person)
        # Exactly one person's account is disabled: a leaver whose account was switched off.
        status = "disabled" if index == len(persons) - 1 and size == "small" else "enabled"
        add("accounts", name, {"subject_id": person["id"], "status": status})
    add("accounts", "a-svc-wf-runner", {"subject_id": "S-wf-runner", "status": "enabled"})
    add("accounts", "a-docs-indexer", {"subject_id": "S-docs-indexer", "status": "enabled"})
    if size == "medium":
        add("accounts", "a-legacy-bridge", {"subject_id": "S-legacy-bridge", "status": "enabled"})
        add("accounts", account_name(persons[2], "-old"), {"subject_id": pids[2], "status": "disabled"})
        add("accounts", "a-ghost", {"subject_id": f"P-{9000 + rng.randrange(0, 900):04d}", "status": "enabled"})
        add("accounts", account_name(persons[3], "-alt"), {"subject_id": pids[3], "status": "enabled"})

    # --- resources -------------------------------------------------------------------------------------
    legal_people = in_dept[d_legal] or employees[:2]
    allow_legal = sorted({*legal_people[:2], *(contractor_ids[:1])})

    def resource(app: str, name: str, owner: str, restricted: bool = False, allow: list[str] | None = None,
                 attributes: dict[str, Any] | None = None) -> str:  # fmt: skip
        rid = f"{app.upper()}-{name}"
        add("resources", rid, {
            "app": app, "owner_department": owner, "restricted": restricted,
            "allow_subjects": list(allow or []), "attributes": attributes or {},
        })  # fmt: skip
        return rid

    docs = [
        resource("documents", "PUB-01", "D-EXEC"),
        resource("documents", "OPS-02", d_ops),
        resource("documents", "LEG-03", d_legal, True, allow_legal),
        resource("documents", "FIN-04", d_fin),
    ]
    fins = [
        resource("finance", "AP-01", d_ap),
        resource("finance", "GL-02", d_fin),
        resource("finance", "OLD-03", d_old),
    ]
    procs = [
        resource("procurement", "EMEA-01", d_emea),
        resource("procurement", "GLOBAL-02", d_proc),
        resource("procurement", "ESC-03", d_proc, True, [p for p in in_dept[d_proc][:1] + employees[:1]]),
    ]
    if size == "medium":
        docs += [
            resource("documents", "LEG-05", d_legal, True, allow_legal[:1]),
            resource("documents", "EXEC-06", "D-EXEC"),
            resource("documents", "OPS-07", d_ops),
            resource("documents", "PROC-08", d_proc),
        ]
        fins += [
            resource("finance", "AR-04", f"D-{fin}-AR"),
            resource("finance", "TREAS-05", d_fin, True, [p for p in in_dept[d_fin][:2]]),
            resource("finance", "EXEC-06", "D-EXEC"),
            resource("finance", "OPS-07", d_ops),
        ]
        procs += [
            resource("procurement", "APAC-04", d_proc),
            resource("procurement", "BULK-05", f"D-{proc}-GLOBAL"),
            resource("procurement", "LEG-06", d_legal),
            resource("procurement", "EMEA-07", d_emea),
        ]

    # Workflow resources: an owner who can do the steps and the steps the runner executes for the owner.
    owner_fin = (in_dept[d_fin] + in_dept[d_ap] + employees)[0]
    owner_ops = (in_dept[d_ops] + employees)[0]
    owner_proc = (in_dept[d_proc] + in_dept[d_emea] + employees)[0]
    workflow_specs: list[tuple[str, str, dict[str, Any]]] = [
        ("CLOSE-01", d_fin, {"owner": owner_fin, "steps": [
            {"action": "finance.create", "resource_id": fins[0], "params": {"record": "FR-{run}"}},
            {"action": "finance.review", "resource_id": fins[0], "params": {"record": "FR-{run}"}},
            {"action": "documents.modify", "resource_id": docs[3], "params": {}},
        ]}),
        ("ONBOARD-02", d_ops, {"owner": owner_ops, "steps": [
            {"action": "documents.read", "resource_id": docs[1], "params": {}},
            {"action": "procurement.create_order", "resource_id": procs[1],
             "params": {"order": "PO-{run}", "supplier": "SUP-1"}},
        ]}),
    ]  # fmt: skip
    if size == "medium":
        workflow_specs += [
            ("BUY-03", d_proc, {"owner": owner_proc, "steps": [
                {"action": "procurement.create_order", "resource_id": procs[0],
                 "params": {"order": "PO-{run}", "supplier": "SUP-2"}},
                {"action": "procurement.approve_supplier", "resource_id": procs[0],
                 "params": {"supplier": "SUP-2"}},
            ]}),
            ("AUDIT-04", d_fin, {"owner": owner_fin, "steps": [
                {"action": "finance.review", "resource_id": fins[1], "params": {"record": "FR-X"}},
            ]}),
            ("ARCHIVE-05", d_ops, {"owner": owner_ops, "steps": []}),
            ("SIGN-06", d_legal, {"owner": (legal_people or employees)[0], "steps": [
                {"action": "documents.approve", "resource_id": docs[2], "params": {}},
            ]}),
        ]  # fmt: skip
    for name, owner, attributes in workflow_specs:
        resource("workflow", name, owner, attributes=attributes)

    # --- central catalog: nested chain, cycle, dynamic group, procurement and workflow groups ----------
    pool = list(employees)
    rng.shuffle(pool)
    fin_people = in_dept[d_fin] + in_dept[d_ap] or pool[:2]
    chain = _CHAIN[:nesting]
    members_of: dict[str, list[str]] = {}
    for level, (gid, _, _) in enumerate(chain):
        nested = [chain[level + 1][0]] if level + 1 < len(chain) else []
        own: list[str] = []
        if level == len(chain) - 1:
            own = fin_people[:2] + [pool[0]]
        elif level == 0:
            own = pool[2:5]
        elif level == 1:
            own = fin_people[:1] + pool[1:2]
        members_of[gid] = sorted({*nested, *own}) if own else nested
    for gid, members in members_of.items():
        add("groups", gid, {"members": members, "dynamic_department": None})
    for index, (gid, action, scope) in enumerate(chain, start=1):
        add("bindings", f"B-{index:02d}", {
            "principal": gid, "action": action, "scope": scope.format(fin=d_fin),
        })  # fmt: skip
    loop_a, loop_b = pool[0], pool[1] if len(pool) > 1 else pool[0]
    add("groups", "G-LOOP-A", {"members": ["G-LOOP-B", loop_a], "dynamic_department": None})
    add("groups", "G-LOOP-B", {"members": ["G-LOOP-A", loop_b], "dynamic_department": None})
    add("groups", f"G-DYN-{fin}", {"members": [], "dynamic_department": d_fin})
    proc_people = in_dept[d_proc] + in_dept[d_emea] or pool[:2]
    add("groups", "G-PROC-BUYERS", {"members": sorted(proc_people[:2]), "dynamic_department": None})
    add("groups", "G-PROC-ALL", {"members": ["G-PROC-BUYERS", pool[-1]], "dynamic_department": None})
    add("groups", "G-OPS-USERS", {"members": sorted((in_dept[d_ops] + pool[:2])[:3]), "dynamic_department": None})
    add("groups", "G-DOC-EDITORS", {"members": sorted(pool[:3]), "dynamic_department": None})
    add("groups", "G-LEGAL", {"members": sorted(legal_people[:2]), "dynamic_department": None})
    next_binding = len(chain) + 1
    central_more: list[tuple[str, str, str]] = [
        ("G-LOOP-A", "documents.modify", "app"),
        (f"G-DYN-{fin}", "finance.review", f"dept:{d_fin}"),
        ("G-PROC-ALL", "procurement.create_order", f"dept:{d_proc}"),
        ("G-PROC-BUYERS", "procurement.approve_supplier", f"dept:{d_proc}"),
        ("G-OPS-USERS", "workflow.run", "app"),
        ("G-OPS-USERS", "workflow.define", f"dept:{d_ops}"),
        ("G-DOC-EDITORS", "documents.modify", "app"),
        ("G-LEGAL", "documents.approve", f"dept:{d_legal}"),
        (pool[-1], "documents.read", "app"),
        ("G-STAFF", "finance.create", "dept:D-NOWHERE"),
        ("G-TEAM", "finance.review", f"dept:{d_old}"),
    ]
    if size == "medium":
        add("groups", "G-SELF", {"members": ["G-SELF", pool[3], "P-ORPHAN"], "dynamic_department": None})
        central_more += [
            ("G-SELF", "workflow.run", "app"),
            ("G-PROC-ALL", "procurement.approve_supplier", "app"),
            ("G-LEADS", "documents.approve", f"dept:{d_fin}"),
        ]
    for principal, action, scope in central_more:
        add("bindings", f"B-{next_binding:02d}", {"principal": principal, "action": action, "scope": scope})
        next_binding += 1

    # --- legacy catalog ---------------------------------------------------------------------------------
    legacy_chain = _LEGACY_CHAIN[:nesting]
    for level, (gid, _, _) in enumerate(legacy_chain):
        nested = [legacy_chain[level + 1][0]] if level + 1 < len(legacy_chain) else []
        own = [pool[(level * 2 + 1) % len(pool)], pool[(level * 2 + 2) % len(pool)]]
        add("legacy_groups", gid, {"members": sorted({*nested, *own}), "dynamic_department": None})
    for index, (gid, action, scope) in enumerate(legacy_chain, start=1):
        add("legacy_bindings", f"LB-{index:02d}", {
            "principal": gid, "action": action, "scope": scope.format(fin=d_fin),
        })  # fmt: skip
    add("legacy_groups", "LG-LOOP-A", {"members": ["LG-LOOP-B", pool[0]], "dynamic_department": None})
    add("legacy_groups", "LG-LOOP-B", {"members": ["LG-LOOP-A", pool[-1]], "dynamic_department": None})
    add("legacy_groups", "LG-OPS", {"members": sorted(pool[1:4]), "dynamic_department": None})
    legacy_more = [
        ("LG-LOOP-A", "documents.modify", "app"),
        ("LG-OPS", "workflow.run", "app"),
        ("LG-OPS", "documents.approve", "app"),
        (pool[0], "finance.approve", "app"),
    ]
    for index, (principal, action, scope) in enumerate(legacy_more, start=len(legacy_chain) + 1):
        add("legacy_bindings", f"LB-{index:02d}", {"principal": principal, "action": action, "scope": scope})

    # --- policies ---------------------------------------------------------------------------------------
    add("policies", "V-0.9", {
        "binding_source": "legacy", "delegation_enabled": True, "non_delegable": [],
        "sensitive": ["finance.approve"],
    })  # fmt: skip
    add("policies", "V-1.0", {
        "binding_source": "central", "delegation_enabled": True, "non_delegable": ["documents.read"],
        "sensitive": ["finance.approve", "procurement.approve_supplier"],
    })  # fmt: skip

    # --- exceptions and delegations ---------------------------------------------------------------------
    contractor = (contractor_ids or employees)[0]
    quiet = [p for p in employees if p not in fin_people][:6] or employees
    exceptions: list[tuple[str, str, str, int, int, str]] = [
        (contractor, "documents.modify", "DOCUMENTS-LEG-03", 0, start + 40, "approved"),
        (quiet[0], "finance.create", fins[0], start + 20, start + 80, "approved"),
        (quiet[-1], "procurement.create_order", procs[0], 0, start + 60, "pending"),
        (quiet[0], "finance.review", fins[1], 0, start + 60, "rejected"),
        (quiet[-1], "documents.approve", docs[1], 0, start + 60, "revoked"),
        (quiet[0], "documents.modify", docs[0], 0, start - 5, "approved"),
    ]
    if size == "medium":
        exceptions += [
            (quiet[1], "finance.approve", fins[3] if len(fins) > 3 else fins[1], 0, start + 30, "approved"),
            (contractor, "documents.read", "DOCUMENTS-LEG-05", start + 10, start + 70, "approved"),
        ]
    for index, (subject, action, resource_id, valid_from, valid_until, status) in enumerate(exceptions, start=1):
        add("exceptions", f"EX-{index:03d}", {
            "subject_id": subject, "action": action, "resource_id": resource_id,
            "valid_from": valid_from, "valid_until": valid_until, "status": status,
        })  # fmt: skip
    lead_fin = (in_dept[d_fin] + in_dept[d_ap] + employees)[0]
    lead_proc = (in_dept[d_proc] + employees)[0]
    peers = [p for p in employees if p not in (lead_fin, lead_proc)]
    delegations: list[tuple[str, str, list[str], str, int, int | None, str]] = [
        (lead_fin, peers[0], ["finance.approve", "finance.review"], f"dept:{d_fin}", 0, None, "active"),
        (lead_proc, peers[-1], ["procurement.create_order"], "app:procurement", 0, start + 60, "active"),
        (lead_fin, peers[-1], ["finance.review"], "app:finance", 0, None, "revoked"),
    ]
    if size == "medium":
        delegations.append(
            (lead_proc, peers[1], ["procurement.approve_supplier", "documents.read"], f"dept:{d_proc}",
             start + 5, start + 90, "active")
        )  # fmt: skip
    for index, (delegator, delegate, actions, scope, vf, vu, status) in enumerate(delegations, start=1):
        add("delegations", f"DG-{index:02d}", {
            "delegator": delegator, "delegate": delegate, "actions": actions, "scope": scope,
            "valid_from": vf, "valid_until": vu, "status": status,
        })  # fmt: skip
    return out
