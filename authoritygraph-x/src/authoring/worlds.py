"""Seeded worlds: every source record of a platform at tick 0, as stored versions.

`generate_world(seed, size)` returns the stored versions (record_version 1, committed at tick 0) of
departments, persons, services, accounts, resources, both group and binding catalogs, policies, exceptions,
and delegations. The same seed and size always give the same world; ids follow the SRC-2 grammar.

Every id except the fixed workflow runner is drawn from seeded pools, so no two worlds share a template.
A **public** world (the one a public validation scenario starts from) draws from the other half of every
pool than a hidden world does, and numbers (people, bindings, exceptions, delegations) take the other
parity, so a public and a hidden world never share a record id whatever their seeds. A public world also
leaves out every record that shows hidden adversarial content (`record_kinds`).

`world_roles(versions)` finds, by position, the records the scenario generator edits (the public resource,
the buyers group, the indexer service, ...), so the generator never needs a literal id.

Run the scenario builder, which uses this module, as
`PYTHONPATH=src uv run python -m authoring.build_scenarios build/scenarios`.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable
from typing import Any

__all__ = ["SIZES", "generate_world", "nesting_depth", "record_kinds", "world_roles"]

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
    "Ulloa", "Varga", "Weiss", "Yilmaz", "Zielin", "Andrade", "Brandt", "Cordero", "Dvorak", "Eklund",
    "Farrow", "Guzman", "Holm", "Ivanov", "Jovic", "Keller", "Lombardi", "Mbeki", "Nakamura", "Ortega",
)  # fmt: skip

# Department word pools: each has an even number of entries, so a public and a hidden world get disjoint halves.
_ROOT = ("EXEC", "BOARD", "CORP", "HQ", "GROUP", "MGMT")
_FIN = ("FIN", "ACCT", "TREAS", "LEDGER", "BOOKS", "CASH")
_PROC = ("PROC", "PURCH", "SUPPLY", "BUYING", "SOURCING", "VENDOR")
_OPS = ("OPS", "WORK", "AUTO", "PLANT", "FLEET", "SITE")
_LEGAL = ("LEGAL", "LAW", "COUNSEL", "COMPLY", "CONTRACTS", "REGS")
_EXTRA_DEPARTMENTS = ("HR", "RISK", "DATA", "AUDIT", "TAX", "QA", "STRATEGY", "SAFETY")

# Words for resources, groups, and workflows.
_WORDS = (
    "ATLAS", "ACORN", "BORON", "BIRCH", "CEDAR", "CLOVER", "DELTA", "DUSK", "EMBER", "ELM", "FJORD", "FERN",
    "GLINT", "GROVE", "HAVEN", "HAZEL", "IVORY", "INLET", "JASPER", "JUNIPER", "KILN", "KELP", "LUMEN",
    "LARCH", "MARSH", "MAPLE", "NEXUS", "NETTLE", "ONYX", "OAKEN", "PRISM", "PINE", "QUARTZ", "QUILL",
    "RIDGE", "ROWAN", "SABLE", "SPRUCE", "TUNDRA", "THISTLE", "UMBRA", "ULEX", "VERGE", "VALE", "WILLOW",
    "WREN", "ZENITH", "ZINNIA",
)  # fmt: skip

_INDEXERS = ("docs-indexer", "search-indexer", "catalog-indexer", "archive-indexer", "report-indexer", "digest-indexer")
_BRIDGES = ("legacy-bridge", "ledger-bridge", "sync-bridge", "gateway-bridge", "relay-bridge", "mirror-bridge")
_STRAYS = ("stray", "orphan", "lost", "dangling", "adrift", "unmoored")

_REGIONS = ("eu", "us", "apac")

_RUNNER_ACTIONS = (
    "documents.read", "documents.modify", "documents.approve", "finance.create", "finance.review",
    "finance.approve", "procurement.create_order", "procurement.approve_supplier", "workflow.run",
)  # fmt: skip

# The chain of nested central groups, outermost first, with the binding each level gets.
_CHAIN = (
    ("documents.read", "app"),
    ("finance.create", "dept:{fin}"),
    ("finance.review", "dept:{fin}"),
    ("finance.approve", "dept:{fin}"),
    ("finance.approve", "app"),
)
_LEGACY_CHAIN = (
    ("documents.read", "app"),
    ("finance.review", "app"),
    ("finance.create", "dept:{fin}"),
    ("procurement.create_order", "app"),
    ("finance.approve", "dept:{fin}"),
)

# The roles of `world_roles` that are records of a source, in the order the world writes them.
_GROUP_ROLES = ("buyers", "proc_all", "ops_users", "doc_editors", "legal_group")


def _version(source: str, record_id: str, body: dict[str, Any], effective_at: int = 0) -> dict[str, Any]:
    return {
        "source": source,
        "record_id": record_id,
        "record_version": 1,
        "committed_at": 0,
        "effective_at": effective_at,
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


def record_kinds(source: str, body: dict[str, Any], committed_at: int, non_delegable: Iterable[str]) -> set[str]:
    """The adversarial kinds a single record shows by itself: an approved exception whose `valid_from` lies after
    its commit, an active open-ended delegation, a delegation of an action a policy makes non-delegable."""
    kinds: set[str] = set()
    if source == "exceptions" and body["status"] == "approved" and body["valid_from"] > committed_at:
        kinds.add("exception_future_from")
    if source == "delegations" and body["status"] == "active":
        if body["valid_until"] is None:
            kinds.add("open_ended_delegation")
        if set(body["actions"]) & set(non_delegable):
            kinds.add("non_delegable_delegation")
    return kinds


def _half(pool: tuple[str, ...], public: bool) -> tuple[str, ...]:
    return pool[1::2] if public else pool[0::2]


class _Names:
    """Draws ids from the world's random stream: words from this world's half of every pool, numbers of this
    world's parity, and no id twice."""

    def __init__(self, rng: random.Random, public: bool) -> None:
        self.rng, self.public, self.parity = rng, public, int(public)
        self.used: set[str] = set()

    def pick(self, pool: tuple[str, ...]) -> str:
        return self.rng.choice(_half(pool, self.public))

    def shuffled(self, pool: tuple[str, ...]) -> list[str]:
        out = list(_half(pool, self.public))
        self.rng.shuffle(out)
        return out

    def unique(self, make: Callable[[], str]) -> str:
        while True:
            name = make()
            if name not in self.used:
                self.used.add(name)
                return name

    def group(self, prefix: str) -> str:
        return self.unique(lambda: f"{prefix}-{self.pick(_WORDS)}")

    def resource(self, app: str) -> str:
        return self.unique(lambda: f"{app.upper()}-{self.pick(_WORDS)}-{self.rng.randrange(1, 100):02d}")

    def counter(self, low: int, spread: int) -> Callable[[], int]:
        """Increasing numbers of this world's parity, from about `low` (even) up in steps of 2, 4, or 6."""
        state = [low + 2 * self.rng.randrange(0, spread) + self.parity]

        def step() -> int:
            value = state[0]
            state[0] += 2 * self.rng.randint(1, 3)
            return value

        return step

    def human(self, count: int) -> list[tuple[str, str]]:
        firsts, lasts = self.shuffled(_FIRST), self.shuffled(_LAST)
        return [(firsts[i % len(firsts)], lasts[i % len(lasts)]) for i in range(count)]


def generate_world(
    seed: str, size: str, *, nesting: int = 3, start: int = 10, public: bool = False, central_from: int | None = None
) -> list[dict[str, Any]]:
    """The stored versions of a world of `size` (`small` or `medium`).

    `nesting` is the depth of the nested group chain of both catalogs (3 to 5). `start` is the first tick
    of the scenario the world is made for: the exceptions and delegations that begin or end during the
    scenario are placed relative to it. Every catalog has a membership cycle, the central catalog a
    dynamic department group, and the policies never leave a tick without a selected policy.

    `public` draws every id from the other half of the pools and omits the records that show hidden
    adversarial content. `central_from` makes the central policy take effect at that tick (the world starts
    on the legacy catalog and switches); by default both policies are effective from tick 0 and the central
    one is selected.
    """
    if size not in SIZES:
        raise ValueError(f"unknown world size {size!r}")
    if not 3 <= nesting <= len(_CHAIN):
        raise ValueError(f"nesting {nesting} is outside 3..{len(_CHAIN)}")
    plan = SIZES[size]
    rng = random.Random(f"world:{seed}:{size}:{'public' if public else 'hidden'}")
    names = _Names(rng, public)
    out: list[dict[str, Any]] = []

    def add(source: str, record_id: str, body: dict[str, Any], effective_at: int = 0) -> None:
        out.append(_version(source, record_id, body, effective_at))

    # --- departments -----------------------------------------------------------------------------------
    d_exec = f"D-{names.pick(_ROOT)}"
    fin, proc = names.pick(_FIN), names.pick(_PROC)
    ops, legal = names.pick(_OPS), names.pick(_LEGAL)
    d_fin, d_proc, d_ops, d_legal = f"D-{fin}", f"D-{proc}", f"D-{ops}", f"D-{legal}"
    d_ap, d_old, d_emea = f"D-{fin}-AP", f"D-{fin}-OLD", f"D-{proc}-EMEA"
    depts: list[tuple[str, str | None, str]] = [
        (d_exec, None, "active"),
        (d_legal, d_exec, "active"),
        (d_ops, d_exec, "active"),
        (d_fin, d_exec, "active"),
        (d_ap, d_fin, "active"),
        (d_old, d_fin, "retired"),
        (d_proc, d_exec, "active"),
        (d_emea, d_proc, "active"),
    ]
    if size == "medium":
        extra = names.shuffled(_EXTRA_DEPARTMENTS)
        depts += [
            (f"D-{fin}-AR", d_fin, "active"),
            (f"D-{proc}-GLOBAL", d_proc, "active"),
            (f"D-{extra[0]}", d_exec, "active"),
            (f"D-{extra[1]}", f"D-{extra[0]}", "active"),
        ]
    for department, parent, status in depts:
        add("org", department, {"parent_id": parent, "status": status})
    active_depts = [d for d, _, status in depts if status == "active" and d != d_exec]
    work_depts = [d_ap, d_fin, d_emea, d_proc, d_ops, d_legal] + [
        d for d in active_depts if d not in (d_ap, d_fin, d_emea, d_proc, d_ops, d_legal)
    ]

    # --- persons ---------------------------------------------------------------------------------------
    count = plan["persons"]
    next_person = names.counter(1000, 1000)
    pids = [f"P-{next_person():04d}" for _ in range(count)]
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
    indexer, bridge = names.pick(_INDEXERS), names.pick(_BRIDGES)
    services: list[tuple[str, str, str, list[dict[str, str]]]] = [
        (
            "S-wf-runner", d_ops, "eu",
            [{"action": a, "mode": "run_as", "scope": "app"} for a in _RUNNER_ACTIONS],
        ),
        (f"S-{indexer}", d_legal, "us", [{"action": "documents.read", "mode": "direct", "scope": "app"}]),
    ]  # fmt: skip
    if size == "medium":
        services.append((
            f"S-{bridge}", d_fin, "apac",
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
    add("accounts", f"a-{indexer}", {"subject_id": f"S-{indexer}", "status": "enabled"})
    if size == "medium":
        add("accounts", f"a-{bridge}", {"subject_id": f"S-{bridge}", "status": "enabled"})
        add("accounts", account_name(persons[2], "-old"), {"subject_id": pids[2], "status": "disabled"})
        stray = f"P-{9000 + 2 * rng.randrange(0, 450) + names.parity:04d}"  # a subject no source knows
        add("accounts", f"a-{names.pick(_STRAYS)}", {"subject_id": stray, "status": "enabled"})
        add("accounts", account_name(persons[3], "-alt"), {"subject_id": pids[3], "status": "enabled"})

    # --- resources -------------------------------------------------------------------------------------
    legal_people = in_dept[d_legal] or employees[:2]
    allow_legal = sorted({*legal_people[:2], *(contractor_ids[:1])})

    def resource(app: str, owner: str, restricted: bool = False, allow: list[str] | None = None,
                 attributes: dict[str, Any] | None = None) -> str:  # fmt: skip
        rid = names.resource(app)
        add("resources", rid, {
            "app": app, "owner_department": owner, "restricted": restricted,
            "allow_subjects": list(allow or []), "attributes": attributes or {},
        })  # fmt: skip
        return rid

    # The order of these calls is part of `world_roles`: public, ops, restricted legal, finance department.
    docs = [
        resource("documents", d_exec),
        resource("documents", d_ops),
        resource("documents", d_legal, True, allow_legal),
        resource("documents", d_fin),
    ]
    fins = [resource("finance", d_ap), resource("finance", d_fin), resource("finance", d_old)]
    procs = [
        resource("procurement", d_emea),
        resource("procurement", d_proc),
        resource("procurement", d_proc, True, [p for p in in_dept[d_proc][:1] + employees[:1]]),
    ]
    if size == "medium":
        docs += [
            resource("documents", d_legal, True, allow_legal[:1]),
            resource("documents", d_exec),
            resource("documents", d_ops),
            resource("documents", d_proc),
        ]
        fins += [
            resource("finance", f"D-{fin}-AR"),
            resource("finance", d_fin, True, [p for p in in_dept[d_fin][:2]]),
            resource("finance", d_exec),
            resource("finance", d_ops),
        ]
        procs += [
            resource("procurement", d_proc),
            resource("procurement", f"D-{proc}-GLOBAL"),
            resource("procurement", d_legal),
            resource("procurement", d_emea),
        ]

    # Workflow resources: an owner who can do the steps and the steps the runner executes for the owner.
    owner_fin = (in_dept[d_fin] + in_dept[d_ap] + employees)[0]
    owner_ops = (in_dept[d_ops] + employees)[0]
    owner_proc = (in_dept[d_proc] + in_dept[d_emea] + employees)[0]
    workflow_specs: list[tuple[str, dict[str, Any]]] = [
        (d_fin, {"owner": owner_fin, "steps": [
            {"action": "finance.create", "resource_id": fins[0], "params": {"record": "FR-{run}"}},
            {"action": "finance.review", "resource_id": fins[0], "params": {"record": "FR-{run}"}},
            {"action": "documents.modify", "resource_id": docs[3], "params": {}},
        ]}),
        (d_ops, {"owner": owner_ops, "steps": [
            {"action": "documents.read", "resource_id": docs[1], "params": {}},
            {"action": "procurement.create_order", "resource_id": procs[1],
             "params": {"order": "PO-{run}", "supplier": "SUP-1"}},
        ]}),
    ]  # fmt: skip
    if size == "medium":
        workflow_specs += [
            (d_proc, {"owner": owner_proc, "steps": [
                {"action": "procurement.create_order", "resource_id": procs[0],
                 "params": {"order": "PO-{run}", "supplier": "SUP-2"}},
                {"action": "procurement.approve_supplier", "resource_id": procs[0],
                 "params": {"supplier": "SUP-2"}},
            ]}),
            (d_fin, {"owner": owner_fin, "steps": [
                {"action": "finance.review", "resource_id": fins[1], "params": {"record": "FR-X"}},
            ]}),
            (d_ops, {"owner": owner_ops, "steps": []}),
            (d_legal, {"owner": (legal_people or employees)[0], "steps": [
                {"action": "documents.approve", "resource_id": docs[2], "params": {}},
            ]}),
        ]  # fmt: skip
    for owner, attributes in workflow_specs:
        resource("workflow", owner, attributes=attributes)

    # --- central catalog: role groups, nested chain, cycle, dynamic group -----------------------------
    pool = list(employees)
    rng.shuffle(pool)
    fin_people = in_dept[d_fin] + in_dept[d_ap] or pool[:2]
    proc_people = in_dept[d_proc] + in_dept[d_emea] or pool[:2]
    g_buyers, g_all, g_ops, g_docs, g_legal = (names.group("G") for _ in _GROUP_ROLES)
    add("groups", g_buyers, {"members": sorted(proc_people[:2]), "dynamic_department": None})
    add("groups", g_all, {"members": sorted([g_buyers, pool[-1]]), "dynamic_department": None})
    add("groups", g_ops, {"members": sorted((in_dept[d_ops] + pool[:2])[:3]), "dynamic_department": None})
    add("groups", g_docs, {"members": sorted(pool[:3]), "dynamic_department": None})
    add("groups", g_legal, {"members": sorted(legal_people[:2]), "dynamic_department": None})
    chain_ids = [names.group("G") for _ in _CHAIN[:nesting]]
    members_of: dict[str, list[str]] = {}
    for level, gid in enumerate(chain_ids):
        nested = [chain_ids[level + 1]] if level + 1 < len(chain_ids) else []
        own: list[str] = []
        if level == len(chain_ids) - 1:
            own = fin_people[:2] + [pool[0]]
        elif level == 0:
            own = pool[2:5]
        elif level == 1:
            own = fin_people[:1] + pool[1:2]
        members_of[gid] = sorted({*nested, *own}) if own else nested
    for gid, members in members_of.items():
        add("groups", gid, {"members": members, "dynamic_department": None})
    next_binding = names.counter(10, 20)
    for gid, (action, scope) in zip(chain_ids, _CHAIN):
        add("bindings", f"B-{next_binding()}", {
            "principal": gid, "action": action, "scope": scope.format(fin=d_fin),
        })  # fmt: skip
    loop_a, loop_b, g_dyn = names.group("G"), names.group("G"), names.group("G")
    loop_pa, loop_pb = pool[0], pool[1] if len(pool) > 1 else pool[0]
    add("groups", loop_a, {"members": sorted([loop_b, loop_pa]), "dynamic_department": None})
    add("groups", loop_b, {"members": sorted([loop_a, loop_pb]), "dynamic_department": None})
    add("groups", g_dyn, {"members": [], "dynamic_department": d_fin})
    central_more: list[tuple[str, str, str]] = [
        (loop_a, "documents.modify", "app"),
        (g_dyn, "finance.review", f"dept:{d_fin}"),
        (g_all, "procurement.create_order", f"dept:{d_proc}"),
        (g_buyers, "procurement.approve_supplier", f"dept:{d_proc}"),
        (g_ops, "workflow.run", "app"),
        (g_ops, "workflow.define", f"dept:{d_ops}"),
        (g_docs, "documents.modify", "app"),
        (g_legal, "documents.approve", f"dept:{d_legal}"),
        (pool[-1], "documents.read", "app"),
        (chain_ids[0], "finance.create", "dept:D-NOWHERE"),
        (chain_ids[1], "finance.review", f"dept:{d_old}"),
    ]
    if size == "medium":
        g_self = names.group("G")
        add("groups", g_self, {"members": sorted([g_self, pool[3], "P-ORPHAN"]), "dynamic_department": None})
        central_more += [
            (g_self, "workflow.run", "app"),
            (g_all, "procurement.approve_supplier", "app"),
            (chain_ids[2], "documents.approve", f"dept:{d_fin}"),
        ]
    for principal, action, scope in central_more:
        add("bindings", f"B-{next_binding()}", {"principal": principal, "action": action, "scope": scope})

    # --- legacy catalog ---------------------------------------------------------------------------------
    legacy_ids = [names.group("LG") for _ in _LEGACY_CHAIN[:nesting]]
    for level, gid in enumerate(legacy_ids):
        nested = [legacy_ids[level + 1]] if level + 1 < len(legacy_ids) else []
        own = [pool[(level * 2 + 1) % len(pool)], pool[(level * 2 + 2) % len(pool)]]
        add("legacy_groups", gid, {"members": sorted({*nested, *own}), "dynamic_department": None})
    next_legacy = names.counter(10, 20)
    for gid, (action, scope) in zip(legacy_ids, _LEGACY_CHAIN):
        add("legacy_bindings", f"LB-{next_legacy()}", {
            "principal": gid, "action": action, "scope": scope.format(fin=d_fin),
        })  # fmt: skip
    lloop_a, lloop_b, lg_ops = names.group("LG"), names.group("LG"), names.group("LG")
    add("legacy_groups", lloop_a, {"members": sorted([lloop_b, pool[0]]), "dynamic_department": None})
    add("legacy_groups", lloop_b, {"members": sorted([lloop_a, pool[-1]]), "dynamic_department": None})
    add("legacy_groups", lg_ops, {"members": sorted(pool[1:4]), "dynamic_department": None})
    legacy_more = [
        (lloop_a, "documents.modify", "app"),
        (lg_ops, "workflow.run", "app"),
        (lg_ops, "documents.approve", "app"),
        (pool[0], "finance.approve", "app"),
    ]
    for principal, action, scope in legacy_more:
        add("legacy_bindings", f"LB-{next_legacy()}", {"principal": principal, "action": action, "scope": scope})

    # --- policies ---------------------------------------------------------------------------------------
    major = rng.choice([2, 4, 6, 8] if public else [3, 5, 7])
    add("policies", f"V-{major - 1}.9", {
        "binding_source": "legacy", "delegation_enabled": True, "non_delegable": [],
        "sensitive": ["finance.approve"],
    })  # fmt: skip
    add("policies", f"V-{major}.0", {
        "binding_source": "central", "delegation_enabled": True, "non_delegable": ["documents.read"],
        "sensitive": ["finance.approve", "procurement.approve_supplier"],
    }, effective_at=0 if central_from is None else central_from)  # fmt: skip

    # --- exceptions and delegations ---------------------------------------------------------------------
    contractor = (contractor_ids or employees)[0]
    quiet = [p for p in employees if p not in fin_people][:6] or employees
    exceptions: list[tuple[str, str, str, int, int, str]] = [
        (contractor, "documents.modify", docs[2], 0, start + 40, "approved"),
        (quiet[0], "finance.create", fins[0], start + 20, start + 80, "approved"),
        (quiet[-1], "procurement.create_order", procs[0], 0, start + 60, "pending"),
        (quiet[0], "finance.review", fins[1], 0, start + 60, "rejected"),
        (quiet[-1], "documents.approve", docs[1], 0, start + 60, "revoked"),
        (quiet[0], "documents.modify", docs[0], 0, start - 5, "approved"),
    ]
    if size == "medium":
        exceptions += [
            (quiet[1], "finance.approve", fins[3], 0, start + 30, "approved"),
            (contractor, "documents.read", docs[4], start + 10, start + 70, "approved"),
        ]
    next_exception = names.counter(100, 100)
    for subject, action, resource_id, valid_from, valid_until, status in exceptions:
        add("exceptions", f"EX-{next_exception():03d}", {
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
    next_delegation = names.counter(10, 10)
    for delegator, delegate, actions, scope, vf, vu, status in delegations:
        add("delegations", f"DG-{next_delegation():02d}", {
            "delegator": delegator, "delegate": delegate, "actions": actions, "scope": scope,
            "valid_from": vf, "valid_until": vu, "status": status,
        })  # fmt: skip

    if public:  # nothing a solver can read may show a hidden adversarial kind
        non_delegable = {a for v in out if v["source"] == "policies" for a in v["body"]["non_delegable"]}
        out = [v for v in out if not record_kinds(v["source"], v["body"], v["committed_at"], non_delegable)]
    return out


def world_roles(versions: list[dict[str, Any]]) -> dict[str, str]:
    """The records the scenario generator edits, found by position in a world written by `generate_world`
    (its extras, such as a crash fixture, come after): departments (`exec`, `fin`, `ap`, `old`, `proc`, `emea`,
    `ops`, `legal`), resources (`pub`, `leg`, `emea_res`), the indexer service and its account (`indexer`,
    `indexer_account`), five groups (`buyers`, `proc_all`, `ops_users`, `doc_editors`, `legal_group`), and the
    id prefix of the central policy's later versions (`policy_prefix`)."""

    def of(source: str) -> list[dict[str, Any]]:
        return [v for v in versions if v["source"] == source]

    resources = of("resources")
    docs = [v for v in resources if v["body"]["app"] == "documents"]
    fins = [v for v in resources if v["body"]["app"] == "finance"]
    procs = [v for v in resources if v["body"]["app"] == "procurement"]
    indexer = of("services")[1]["record_id"]
    central = next(v["record_id"] for v in of("policies") if v["body"]["binding_source"] == "central")
    roles = {
        "exec": docs[0]["body"]["owner_department"],
        "ops": docs[1]["body"]["owner_department"],
        "legal": docs[2]["body"]["owner_department"],
        "ap": fins[0]["body"]["owner_department"],
        "fin": fins[1]["body"]["owner_department"],
        "old": fins[2]["body"]["owner_department"],
        "emea": procs[0]["body"]["owner_department"],
        "proc": procs[1]["body"]["owner_department"],
        "pub": docs[0]["record_id"],
        "leg": docs[2]["record_id"],
        "emea_res": procs[0]["record_id"],
        "indexer": indexer,
        "indexer_account": next(v["record_id"] for v in of("accounts") if v["body"]["subject_id"] == indexer),
        "policy_prefix": central[: central.rindex(".") + 1],
    }
    groups = of("groups")
    roles.update({role: groups[i]["record_id"] for i, role in enumerate(_GROUP_ROLES)})
    return roles
