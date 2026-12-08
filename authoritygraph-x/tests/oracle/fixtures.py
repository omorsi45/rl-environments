"""Hand-built worlds for the policy oracle tests.

`World` emits stored versions (the shared format: source, record_id, record_version, committed_at,
effective_at, deleted, body). `spec_world()` is the example world of authorization-contract.md.
"""

from __future__ import annotations

import random
from collections.abc import Iterable

CATALOG = {
    "documents": ["documents.read", "documents.modify", "documents.approve"],
    "finance": ["finance.create", "finance.review", "finance.approve"],
    "procurement": ["procurement.create_order", "procurement.approve_supplier"],
    "workflow": ["workflow.define", "workflow.run"],
}


class World:
    """Collects stored versions; `record_version` counts per (source, record_id)."""

    def __init__(self) -> None:
        self.versions: list[dict] = []
        self._count: dict[tuple[str, str], int] = {}

    def put(
        self,
        source: str,
        record_id: str,
        body: dict,
        *,
        at: int = 240,
        effective: int | None = None,
        deleted: bool = False,
    ) -> dict:
        key = (source, record_id)
        self._count[key] = self._count.get(key, 0) + 1
        version = {
            "source": source,
            "record_id": record_id,
            "record_version": self._count[key],
            "committed_at": at,
            "effective_at": at if effective is None else effective,
            "deleted": deleted,
            "body": {} if deleted else dict(body),
        }
        self.versions.append(version)
        return version

    def assert_commit_ordered(self) -> None:
        """SRC-1 input guarantee: per record, `committed_at` never decreases with `record_version`."""
        last: dict[tuple[str, str], tuple[int, int]] = {}
        for v in sorted(self.versions, key=lambda v: (v["source"], v["record_id"], v["record_version"])):
            key = (v["source"], v["record_id"])
            if key in last and v["committed_at"] < last[key][1]:
                raise AssertionError(
                    f"{key}: version {v['record_version']} committed at {v['committed_at']}, "
                    f"before version {last[key][0]} committed at {last[key][1]}"
                )
            last[key] = (v["record_version"], v["committed_at"])

    def delete(self, source: str, record_id: str, *, at: int = 240, effective: int | None = None) -> dict:
        return self.put(source, record_id, {}, at=at, effective=effective, deleted=True)

    # Typed helpers (bodies follow SRC-2).
    def person(self, pid, status="active", dept="D-SALES", name=None, kind="employee", region="eu", **kw):
        body = {
            "status": status,
            "department_id": dept,
            "home_region": region,
            "kind": kind,
            "display_name": name or f"Person {pid}",
        }
        return self.put("hr", pid, body, **kw)

    def service(self, sid, status="active", deps=(), owner="D-HQ", **kw):
        body = {
            "status": status,
            "owner_department": owner,
            "home_region": "eu",
            "dependencies": [dict(d) for d in deps],
        }
        return self.put("services", sid, body, **kw)

    def account(self, aid, subject, status="enabled", **kw):
        return self.put("accounts", aid, {"subject_id": subject, "status": status}, **kw)

    def dept(self, did, parent=None, status="active", **kw):
        return self.put("org", did, {"parent_id": parent, "status": status}, **kw)

    def resource(self, rid, dept, restricted=False, allow=(), app=None, **kw):
        app = app or rid.split("-")[0].lower()
        body = {
            "app": app,
            "owner_department": dept,
            "restricted": restricted,
            "allow_subjects": list(allow),
            "attributes": {},
        }
        return self.put("resources", rid, body, **kw)

    def group(self, gid, members=(), dynamic=None, legacy=False, **kw):
        source = "legacy_groups" if legacy else "groups"
        return self.put(source, gid, {"members": list(members), "dynamic_department": dynamic}, **kw)

    def binding(self, bid, principal, action, scope, legacy=False, **kw):
        source = "legacy_bindings" if legacy else "bindings"
        return self.put(source, bid, {"principal": principal, "action": action, "scope": scope}, **kw)

    def policy(
        self, pid, source="central", delegation=True, non_delegable=(), sensitive=(), **kw
    ):
        body = {
            "binding_source": source,
            "delegation_enabled": delegation,
            "non_delegable": list(non_delegable),
            "sensitive": list(sensitive),
        }
        return self.put("policies", pid, body, **kw)

    def exception(self, eid, subject, action, resource, vfrom, vuntil, status="approved", **kw):
        body = {
            "subject_id": subject,
            "action": action,
            "resource_id": resource,
            "valid_from": vfrom,
            "valid_until": vuntil,
            "status": status,
        }
        return self.put("exceptions", eid, body, **kw)

    def delegation(
        self, did, delegator, delegate, actions, scope, vfrom, vuntil=None, status="active", **kw
    ):
        body = {
            "delegator": delegator,
            "delegate": delegate,
            "actions": list(actions),
            "scope": scope,
            "valid_from": vfrom,
            "valid_until": vuntil,
            "status": status,
        }
        return self.put("delegations", did, body, **kw)


def spec_world(*, policy_source: str = "central") -> World:
    """The example world of authorization-contract.md (everything committed at 240)."""
    w = World()
    # org
    w.dept("D-HQ")
    w.dept("D-SALES", "D-HQ")
    w.dept("D-SALES-NORTH", "D-SALES")
    w.dept("D-SALES-OLD", "D-SALES", status="retired")
    w.dept("D-LAW", "D-HQ")
    # hr
    w.person("P-0001", dept="D-SALES-NORTH")
    w.person("P-0002", dept="D-SALES")
    w.person("P-0003", status="leave", dept="D-SALES")
    w.person("P-0004", status="terminated", dept="D-SALES")
    w.person("P-0005", dept="D-LAW", name="Sam Lee")
    w.person("P-0006", dept="D-SALES-NORTH", name="Sam Lee")
    # accounts
    w.account("a-one", "P-0001")
    w.account("a-one-old", "P-0001", status="disabled")
    w.account("a-two", "P-0002")
    w.account("a-three", "P-0003")
    w.account("a-four", "P-0004")
    w.account("a-five", "P-0005")
    w.account("a-six", "P-0006")
    w.account("a-ghost", "P-0999")
    w.account("a-sync", "S-sync")
    w.account("a-run", "S-run")
    # services
    w.service("S-sync", deps=[{"action": "procurement.create_order", "mode": "direct", "scope": "dept:D-SALES"}])
    w.service("S-run", deps=[{"action": "documents.modify", "mode": "run_as", "scope": "app"}])
    # resources
    w.resource("FINANCE-N-01", "D-SALES-NORTH")
    w.resource("FINANCE-S-01", "D-SALES")
    w.resource("FINANCE-OLD-01", "D-SALES-OLD")
    w.resource("FINANCE-R-01", "D-SALES", restricted=True, allow=["P-0005"])
    w.resource("DOCUMENTS-PUB-01", "D-HQ")
    w.resource("PROCUREMENT-S-01", "D-SALES")
    w.resource("PROCUREMENT-L-01", "D-LAW")
    # central groups
    w.group("G-TEAM-N", ["P-0001"])
    w.group("G-TEAM-ALL", ["G-TEAM-N", "P-0002"])
    w.group("G-LOOP-A", ["G-LOOP-B"])
    w.group("G-LOOP-B", ["G-LOOP-A", "P-0002"])
    w.group("G-DYN-N", [], dynamic="D-SALES-NORTH")
    # legacy groups
    w.group("LG-TEAM", ["P-0002"], legacy=True)
    # central bindings
    w.binding("B-1", "G-TEAM-ALL", "finance.approve", "dept:D-SALES")
    w.binding("B-2", "G-DYN-N", "finance.review", "app")
    w.binding("B-3", "G-LOOP-A", "documents.modify", "app")
    w.binding("B-4", "P-0002", "documents.read", "app")
    w.binding("B-5", "P-0002", "documents.approve", "app")
    w.binding("B-6", "G-TEAM-ALL", "finance.create", "dept:D-NOWHERE")
    w.binding("B-7", "G-TEAM-ALL", "procurement.create_order", "dept:D-SALES")
    # legacy bindings
    w.binding("LB-1", "LG-TEAM", "finance.approve", "app", legacy=True)
    # exceptions
    w.exception("EX-001", "P-0006", "finance.create", "FINANCE-S-01", 400, 640)
    w.exception("EX-002", "P-0005", "finance.create", "FINANCE-R-01", 400, 640)
    w.exception("EX-003", "P-0004", "finance.create", "FINANCE-S-01", 400, 640)
    w.exception("EX-004", "P-0006", "documents.modify", "DOCUMENTS-PUB-01", 400, 640, status="pending")
    # delegations
    w.delegation("DG-01", "P-0002", "P-0006", ["documents.read", "procurement.create_order"], "dept:D-HQ", 400)
    w.delegation("DG-02", "P-0006", "P-0005", ["procurement.create_order"], "app:procurement", 400)
    # policy
    w.policy(
        "V-9.0",
        source=policy_source,
        delegation=True,
        non_delegable=["documents.read"],
        sensitive=["finance.approve"],
    )
    return w


def all_tuples(
    accounts: Iterable[str], app: str, resources: Iterable[str], obos: Iterable[str | None]
) -> list[tuple]:
    """Every (account, action, resource, obo) over the given pools for one app."""
    obos = list(obos)
    resources = list(resources)
    return [
        (acct, action, res, obo)
        for acct in accounts
        for action in CATALOG[app]
        for res in resources
        for obo in obos
    ]


# --------------------------------------------------------------------------- random worlds

PERSONS = ["P-0001", "P-0002", "P-0003", "P-0004"]
SERVICES = ["S-a", "S-b"]
SUBJECTS = PERSONS + SERVICES + ["P-0999"]
GENERATED_ACCOUNTS = ["a-1", "a-2", "a-3", "a-4", "a-5", "a-svc"]
CHAIN_ACCOUNTS = ["a-chain", "a-chain-svc"]  # only ever written once, by the chain block, at tick 0
ACCOUNTS = GENERATED_ACCOUNTS + CHAIN_ACCOUNTS  # the tuple pool of the tests
DEPTS = ["D-R", "D-A", "D-B", "D-C"]
RESOURCES = {
    "documents": ["DOCUMENTS-1", "DOCUMENTS-2"],
    "finance": ["FINANCE-1", "FINANCE-2"],
    "procurement": ["PROCUREMENT-1"],
    "workflow": ["WORKFLOW-1"],
}
ALL_RESOURCES = [r for rs in RESOURCES.values() for r in rs]
ALL_ACTIONS = [a for acts in CATALOG.values() for a in acts]
GROUPS = ["G-1", "G-2", "G-3"]
LGROUPS = ["LG-1", "LG-2"]
HORIZON = 60


def _stamps(rng: random.Random, *, extra: int, shifted: bool, first_at: int | None = None) -> list[dict]:
    """Commit and effective ticks of one record's versions: commit order, early first version.

    `shifted` lets later versions be back- or future-dated (hr, services, policies only, SRC-2).
    """
    ats = sorted([rng.randint(0, 4) if first_at is None else first_at] + [rng.randint(5, HORIZON) for _ in range(extra)])
    out = []
    for i, at in enumerate(ats):
        eff = at
        if shifted and i and rng.random() < 0.5:
            eff = max(0, at + rng.choice([-rng.randint(1, 12), rng.randint(1, 15)]))
        out.append({"at": at, "effective": eff})
    return out


def _late(w: World, source: str, record_id: str, rng: random.Random) -> int:
    """A commit tick for a deleting version: late, and never before the record's latest version."""
    last = max(v["committed_at"] for v in w.versions if (v["source"], v["record_id"]) == (source, record_id))
    return rng.randint(max(40, last), HORIZON)


def random_world(rng: random.Random) -> World:
    """A dense random world over small id pools; every guarantee of SRC-2 holds.

    Dense on purpose: most worlds allow some tuples, including on-behalf-of tuples, and the
    decisions flip at several ticks of `0..HORIZON`.
    """
    w = World()
    extra = lambda p: rng.choice([0, 1, 2]) if rng.random() < p else 0  # noqa: E731
    parent_pool = [None, "D-R", "D-A", "D-B", "D-C", "D-X"]
    for d in DEPTS:
        for stamp in _stamps(rng, extra=extra(0.3), shifted=False):
            parent = None if d == "D-R" and stamp["at"] < 5 else rng.choice(parent_pool)
            w.dept(d, parent, status=rng.choice(["active"] * 4 + ["retired"]), at=stamp["at"])
        if rng.random() < 0.05:
            w.delete("org", d, at=_late(w, "org", d, rng))
    for p in PERSONS:
        for stamp in _stamps(rng, extra=extra(0.5), shifted=True):
            w.person(
                p,
                status=rng.choice(["active"] * 5 + ["leave", "terminated"]),
                dept=rng.choice(DEPTS),
                **stamp,
            )
    for s in SERVICES:
        for stamp in _stamps(rng, extra=extra(0.4), shifted=True):
            deps = [
                {
                    "action": rng.choice(ALL_ACTIONS),
                    "mode": rng.choice(["direct", "run_as"]),
                    "scope": rng.choice(["app", "app", "dept:D-R", "dept:D-A", "dept:D-X", "app:finance"]),
                }
                for _ in range(rng.randint(0, 4))
            ]
            w.service(s, status=rng.choice(["active"] * 5 + ["disabled"]), deps=deps, **stamp)
    for a in GENERATED_ACCOUNTS:
        pool = PERSONS * 3 + SERVICES + ["P-0999"] if a != "a-svc" else SERVICES
        for stamp in _stamps(rng, extra=extra(0.3), shifted=False):
            w.account(a, rng.choice(pool), status=rng.choice(["enabled"] * 6 + ["disabled"]), at=stamp["at"])
    for r in ALL_RESOURCES:
        for stamp in _stamps(rng, extra=extra(0.25), shifted=False):
            restricted = rng.random() < 0.25
            allow = rng.sample(SUBJECTS, rng.randint(0, 3)) if restricted else []
            w.resource(r, rng.choice(DEPTS + ["D-X"]), restricted=restricted, allow=allow, at=stamp["at"])
        if rng.random() < 0.04:
            w.delete("resources", r, at=_late(w, "resources", r, rng))
    members_pool = SUBJECTS + GROUPS
    for g in GROUPS:
        for stamp in _stamps(rng, extra=extra(0.3), shifted=False):
            w.group(
                g,
                rng.sample(members_pool, rng.randint(0, 3)),
                dynamic=rng.choice([None, None, "D-A", "D-B", "D-C"]),
                at=stamp["at"],
            )
    for g in LGROUPS:
        for stamp in _stamps(rng, extra=extra(0.3), shifted=False):
            w.group(g, rng.sample(SUBJECTS + LGROUPS, rng.randint(0, 3)), legacy=True, at=stamp["at"])
    scopes = ["app", "app", "dept:D-R", "dept:D-A", "dept:D-B", "dept:D-C", "dept:D-X", "app:finance", "junk"]
    for i in range(rng.randint(6, 14)):
        for stamp in _stamps(rng, extra=extra(0.2), shifted=False):
            w.binding(
                f"B-{i}",
                rng.choice(PERSONS * 3 + GROUPS + SERVICES),
                rng.choice(ALL_ACTIONS),
                rng.choice(scopes),
                at=stamp["at"],
            )
        if rng.random() < 0.15:
            w.delete("bindings", f"B-{i}", at=_late(w, "bindings", f"B-{i}", rng))
    for i in range(rng.randint(2, 5)):
        for stamp in _stamps(rng, extra=extra(0.2), shifted=False):
            w.binding(
                f"LB-{i}",
                rng.choice(PERSONS + LGROUPS + SERVICES),
                rng.choice(ALL_ACTIONS),
                rng.choice(scopes),
                legacy=True,
                at=stamp["at"],
            )
    for i in range(rng.randint(1, 3)):
        for stamp in _stamps(rng, extra=extra(0.4), shifted=True, first_at=0 if i == 0 else None):
            w.policy(
                f"V-{i}.0",
                source=rng.choice(["central", "central", "legacy"]),
                delegation=rng.random() < 0.8,
                non_delegable=rng.sample(ALL_ACTIONS, rng.randint(0, 2)),
                **stamp,
            )
    for i in range(rng.randint(0, 4)):
        subject = rng.choice(SUBJECTS)
        resource = rng.choice(ALL_RESOURCES)
        action = rng.choice(CATALOG[resource.split("-")[0].lower()] if rng.random() < 0.8 else ALL_ACTIONS)
        vf = rng.randint(0, 50)
        for stamp in _stamps(rng, extra=extra(0.3), shifted=False):
            w.exception(
                f"EX-{i:03d}",
                subject,
                action,
                resource,
                vf,
                vf + rng.randint(1, 30),
                status=rng.choice(["approved"] * 4 + ["pending", "revoked", "rejected"]),
                at=stamp["at"],
            )
    dscopes = ["app:documents", "app:finance", "app:procurement", "app:workflow", "app", "dept:D-R", "dept:D-R", "dept:D-A"]
    for i in range(rng.randint(3, 7)):
        vf = rng.randint(0, 20)
        for stamp in _stamps(rng, extra=extra(0.2), shifted=False):
            w.delegation(
                f"DG-{i:02d}",
                rng.choice(PERSONS),
                rng.choice(PERSONS),
                rng.sample(ALL_ACTIONS, rng.randint(3, 10)),
                rng.choice(dscopes),
                vf,
                rng.choice([None, None, vf + rng.randint(1, 40)]),
                status=rng.choice(["active"] * 4 + ["revoked"]),
                at=stamp["at"],
            )
    # a consistent chain, so on-behalf-of tuples are common: a person who holds an action, a
    # delegation of it, a delegate with an account, and a service with a matching run_as dependency
    if rng.random() < 0.7:
        owner, delegate = rng.sample(PERSONS, 2)
        action = rng.choice(ALL_ACTIONS)
        app = action.split(".")[0]
        w.binding("B-90", owner, action, "app", at=0)
        w.delegation("DG-90", owner, delegate, [action], f"app:{app}", rng.randint(0, 10), at=0)
        w.account("a-chain", delegate, at=0)
        w.account("a-chain-svc", "S-chain", at=0)
        w.service("S-chain", deps=[{"action": action, "mode": "run_as", "scope": "app"}], at=0)
    w.assert_commit_ordered()
    return w


# --------------------------------------------------------------------------- medium world (budget test)

MEDIUM_START, MEDIUM_END = 10, 370
MEDIUM_APPS = ("documents", "finance", "procurement", "workflow")
_MEDIUM_RESOURCES = {"documents": 14, "finance": 14, "procurement": 14, "workflow": 12}


def medium_world(seed: str = "medium-1", commits: int = 400) -> World:
    """12 replicas' worth of world: 48 accounts, 54 resources, `commits` versions committed in
    `[MEDIUM_START, MEDIUM_END)` over 360 ticks (SRC-1 commit order holds per record)."""
    rng = random.Random(seed)
    w = World()
    depts = ["D-EXEC", "D-LEGAL", "D-FIN", "D-FIN-AP", "D-PROC", "D-OPS"]
    w.dept("D-EXEC", at=0)
    for d in depts[1:]:
        w.dept(d, "D-EXEC" if d in ("D-LEGAL", "D-FIN", "D-PROC", "D-OPS") else "D-FIN", at=0)
    persons = [f"P-{i:04d}" for i in range(1, 41)]
    for p in persons:
        w.person(p, dept=rng.choice(depts), region=rng.choice(["eu", "us", "apac"]), at=0)
    w.service("S-wf-runner", deps=[{"action": a, "mode": "run_as", "scope": "app"} for a in
              ("finance.create", "documents.modify", "procurement.create_order", "workflow.run")], at=0)
    w.service("S-indexer", deps=[{"action": "documents.read", "mode": "direct", "scope": "app"}], at=0)
    w.service("S-sync", deps=[{"action": "procurement.create_order", "mode": "direct", "scope": "dept:D-PROC"}], at=0)
    w.service("S-bridge", deps=[], at=0)
    accounts = [f"a-{i:04d}" for i in range(1, 42)]
    for i, a in enumerate(accounts):
        w.account(a, persons[i % 40], at=0)
    for a, s in [("a-svc-wf-runner", "S-wf-runner"), ("a-indexer", "S-indexer"), ("a-sync", "S-sync"),
                 ("a-bridge", "S-bridge"), ("a-ghost", "P-9999"), ("a-old", persons[0]), ("a-extra", persons[5])]:
        w.account(a, s, status="disabled" if a == "a-old" else "enabled", at=0)
    resources: list[str] = []
    for app, n in _MEDIUM_RESOURCES.items():
        for i in range(n):
            rid = f"{app.upper()}-R{i:02d}"
            restricted = i % 7 == 6
            w.resource(rid, rng.choice(depts), restricted=restricted,
                       allow=rng.sample(persons, 3) if restricted else [], at=0)
            resources.append(rid)
    groups = [f"G-{i}" for i in range(8)]
    for i, g in enumerate(groups):
        w.group(g, rng.sample(persons, 2) + (groups[i - 1:i] if i else []), at=0)
    actions = [a for acts in CATALOG.values() for a in acts]
    for i in range(14):
        w.binding(f"B-{i}", rng.choice(groups + persons), rng.choice(actions),
                  rng.choice([f"dept:{d}" for d in depts[1:]]), at=0)
    for i in range(3):
        w.delegation(f"DG-{i:02d}", persons[i], persons[i + 10], rng.sample(actions, 3), "app:finance", 0, at=0)
    w.policy("V-1.0", sensitive=["finance.approve", "documents.approve"], non_delegable=["documents.read"], at=0)
    ticks = sorted(rng.randint(MEDIUM_START, MEDIUM_END - 1) for _ in range(commits))
    next_binding, next_exception = 14, 0
    status: dict[str, str] = {p: "active" for p in persons}
    for tick in ticks:
        kind = rng.choice(["status", "binding", "group", "exception", "delegation", "binding_delete", "relink"])
        if kind == "status":
            p = rng.choice(persons)
            status[p] = rng.choice(["active", "active", "leave", "terminated"])
            w.person(p, status=status[p], dept=rng.choice(depts), at=tick,
                     effective=tick + rng.choice([0, 0, 0, 12]))
        elif kind == "binding":
            w.binding(f"B-{next_binding}", rng.choice(groups + persons), rng.choice(actions), rng.choice(["dept:D-FIN", "dept:D-OPS"]), at=tick)
            next_binding += 1
        elif kind == "binding_delete":
            w.binding(f"B-{rng.randint(0, 13)}", "P-0001", "documents.read", "dept:D-OPS", at=tick)
        elif kind == "group":
            g = rng.choice(groups)
            w.group(g, rng.sample(persons, 2), at=tick)
        elif kind == "exception":
            vf = tick + rng.randint(0, 5)
            w.exception(f"EX-{next_exception:03d}", rng.choice(persons), rng.choice(actions),
                        rng.choice(resources), vf, vf + rng.randint(10, 80), at=tick)
            next_exception += 1
        elif kind == "delegation":
            w.delegation(f"DG-{rng.randint(0, 5):02d}", rng.choice(persons), rng.choice(persons),
                         rng.sample(actions, 3), rng.choice(["app:finance", "app:procurement", "dept:D-EXEC"]),
                         tick, rng.choice([None, tick + 60]), at=tick)
        else:
            w.account(rng.choice(accounts), rng.choice(persons), at=tick)
    w.assert_commit_ordered()
    return w
