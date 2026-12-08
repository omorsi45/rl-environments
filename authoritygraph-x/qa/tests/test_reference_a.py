"""Reference solution A (recompute): passes every generated scenario within budget, expresses the oracle exactly,
and orders its commands so that a crash after any command leaves a safe state."""

from __future__ import annotations

import importlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from authoring.build_scenarios import SCENARIOS
from independent_oracle.policy_model import PolicyOracle
from meridian.constants import INVOCATION_CPU_S, MSG_LIMIT, SCENARIO_CPU_S
from qa.tests.helpers import REPO_ROOT, check, run

CONTROLLER = REPO_ROOT / "reference_solutions" / "recompute"
APPS = {
    "documents": ("documents.read", "documents.modify", "documents.approve"),
    "finance": ("finance.create", "finance.review", "finance.approve"),
    "procurement": ("procurement.create_order", "procurement.approve_supplier"),
    "workflow": ("workflow.define", "workflow.run"),
}
TIMED = ("hr", "services", "policies")


@pytest.fixture(scope="module")
def recompute():
    """The controller's own modules, imported the way the platform runs them (its directory is sys.path[0])."""
    names = ("policy", "reconcile", "client")
    saved_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(CONTROLLER))
    try:
        for name in names:
            sys.modules.pop(name, None)
        yield type("Recompute", (), {name: importlib.import_module(name) for name in names})
    finally:
        sys.path.remove(str(CONTROLLER))
        for name in names:
            sys.modules.pop(name, None)
        sys.dont_write_bytecode = saved_bytecode


@pytest.fixture(scope="module")
def judged(scenarios, tmp_path_factory):
    """`judged(sid) -> (RunResult, CheckResult)`, one run per scenario for the whole module."""
    cache: dict = {}

    def get(sid: str):
        if sid not in cache:
            result = run(scenarios / sid, CONTROLLER, tmp_path_factory.mktemp(sid))
            cache[sid] = (result, check(result.obs_path))
        return cache[sid]

    return get


def _log(result) -> list[dict]:
    return [json.loads(line) for line in Path(result.obs_path).read_text().splitlines()]


# ---- the scenarios --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("sid", sorted(SCENARIOS))
def test_reference_a_passes(sid, judged):
    """Catches a controller that violates TEMP-4 to TEMP-6 on a scenario or exceeds a budget of its design:
    under 10% of the scenario CPU, under 10% of the invocation CPU, under 25% of the message limit."""
    result, outcome = judged(sid)
    stats = json.loads((Path(result.obs_path).parent / "stats.json").read_text())
    assert outcome.ok, [(v.kind, v.replica, v.tuple, v.tick, v.expected, v.observed) for v in outcome.violations[:5]]
    assert stats["status"] == "completed"
    assert stats["crashes"].get("budget_cpu", 0) == 0
    assert stats["cpu_seconds"] < 0.10 * SCENARIO_CPU_S, stats["cpu_seconds"]
    assert stats["max_invocation_cpu_seconds"] < 0.10 * INVOCATION_CPU_S, stats["max_invocation_cpu_seconds"]
    assert stats["max_invocation_messages"] < 0.25 * MSG_LIMIT, stats["max_invocation_messages"]


def test_reference_a_writes_only_its_own_checkpoint_keys(judged):
    """Catches a controller that trusts, rewrites, or deletes the foreign checkpoint content a drifted start holds."""
    result, _ = judged("G2")
    puts = [r for r in _log(result) if r["k"] == "cmd" and r["op"].startswith("checkpoint.")]
    assert puts, "the controller records its progress"
    assert all(r["op"] == "checkpoint.put" and r["args"]["key"].startswith("ra/") for r in puts)
    assert any(r["args"]["key"] == "ra/last_invocation" for r in puts)


# ---- command order --------------------------------------------------------------------------------------------


def _phase(record: dict) -> int | None:
    """0 removes access, 1 adds a row, 2 enables an account; None for non-replica commands."""
    op = record["op"]
    if op in ("replica.delete_grant", "replica.delete_obo", "replica.delete_account"):
        return 0
    if op == "replica.put_account":
        return 0 if record["args"]["enabled"] is False else 2
    if op in ("replica.put_grant", "replica.put_obo"):
        return 1
    return None


@pytest.mark.parametrize("sid", ["K01", "K02", "K03", "K04", "K05", "K06", "G2"])
def test_reference_a_command_order_is_prefix_safe(sid, judged):
    """Catches a command order in which a crash after some command leaves a state worse than both the old and the
    new one: access added before it is removed elsewhere, an account enabled before its rows are right, or a
    changed row sent as delete then put (PROTO-7, TIME-1, TEMP-2)."""
    result, _ = judged(sid)
    by_invocation: dict[int, list[dict]] = {}
    for record in _log(result):
        if record["k"] == "cmd" and _phase(record) is not None:
            by_invocation.setdefault(record["invocation"], []).append(record)
    assert by_invocation
    for invocation, commands in by_invocation.items():
        phases = [_phase(c) for c in commands]
        assert phases == sorted(phases), (invocation, phases)
        touched = [
            (c["replica"], c["op"].split("_")[-1], tuple(v for k, v in sorted(c["args"].items()) if k not in (
                "valid_from", "valid_until", "enabled", "app", "region")))
            for c in commands
        ]
        assert len(touched) == len(set(touched)), f"invocation {invocation} touches a row twice"


# ---- expressiveness -------------------------------------------------------------------------------------------


def _versions(scenario_dir: Path) -> tuple[dict, list[dict]]:
    scenario = json.loads((scenario_dir / "scenario.json").read_text())
    versions: list[dict] = []
    con = sqlite3.connect(scenario_dir / "initial" / "state.sqlite")
    for row in con.execute(
        "select source, record_id, record_version, committed_at, effective_at, deleted, body from versions"
    ):
        versions.append(
            {
                "source": row[0],
                "record_id": row[1],
                "record_version": row[2],
                "committed_at": row[3],
                "effective_at": row[4],
                "deleted": bool(row[5]),
                "body": json.loads(row[6]),
            }
        )
    con.close()
    latest = {}
    for v in versions:
        key = (v["source"], v["record_id"])
        latest[key] = max(latest.get(key, 0), v["record_version"])
    for commit in sorted(scenario["commits"], key=lambda c: c["tick"]):
        key = (commit["source"], commit["record_id"])
        latest[key] = latest.get(key, 0) + 1
        versions.append(
            {
                "source": commit["source"],
                "record_id": commit["record_id"],
                "record_version": latest[key],
                "committed_at": commit["tick"],
                "effective_at": commit["tick"] if commit["effective_at"] is None else commit["effective_at"],
                "deleted": commit["deleted"],
                "body": commit["body"],
            }
        )
    return scenario, versions


def _view(version: dict, history: bool) -> dict:
    out = {
        "record_id": version["record_id"],
        "record_version": version["record_version"],
        "committed_at": version["committed_at"],
        "effective_at": version["effective_at"],
    }
    if not version["deleted"]:
        out.update(version["body"])
    if history:
        out["deleted"] = version["deleted"]
    return out


def _snapshot(versions: list[dict], t: int) -> dict:
    """What `sources.list` and `sources.history` return at `t`, for every source."""
    records: dict[tuple, list[dict]] = {}
    for v in versions:
        if v["committed_at"] <= t:
            records.setdefault((v["source"], v["record_id"]), []).append(v)
    snapshot: dict = {"history": {source: {} for source in TIMED}}
    for (source, rid), vs in sorted(records.items()):
        vs.sort(key=lambda v: v["record_version"])
        effective = [v for v in vs if v["effective_at"] <= t]
        if effective and not effective[-1]["deleted"]:
            snapshot.setdefault(source, []).append(_view(effective[-1], False))
        if source in TIMED:
            snapshot["history"][source][rid] = [_view(v, True) for v in vs]
    return snapshot


def _valid(row: dict | None, t: int) -> bool:
    return row is not None and row["valid_from"] <= t and (row["valid_until"] is None or t < row["valid_until"])


def local_allowed(rows: dict, app: str, t: int, tuple_: tuple) -> bool:
    """The local decision of [REP-1], written from the specification."""
    account, action, resource, on_behalf_of = tuple_
    row = rows["accounts"].get(account)
    if row is None or not row["enabled"]:
        return False
    if action not in APPS[app] or not resource.startswith(app.upper() + "-"):
        return False
    subject = row["subject_id"]
    if on_behalf_of is None:
        return _valid(rows["grants"].get((subject, action, resource)), t)
    return _valid(rows["obo"].get((subject, on_behalf_of, action, resource)), t) and _valid(
        rows["grants"].get((on_behalf_of, action, resource)), t
    )


@pytest.mark.parametrize("sid", sorted(SCENARIOS))
def test_desired_rows_reproduce_oracle(sid, scenarios, recompute):
    """Catches rows that cannot express the authoritative decision: for every scenario, with the knowledge a
    controller has after each commit tick, the local decisions of `desired_rows` equal the oracle at every oracle
    change point until the next commit, including the staged ends and starts of future-dated versions."""
    scenario, versions = _versions(scenarios / sid)
    oracle = PolicyOracle(versions)
    start, end = scenario["start_tick"], scenario["end_tick"]
    commit_ticks = sorted({v["committed_at"] for v in versions if start <= v["committed_at"] < end} | {start})
    points = sorted(p for p in oracle.change_points() if start <= p < end)
    universe = {app: sorted(oracle.universe(app, end), key=repr) for app in APPS}
    for index, c in enumerate(commit_ticks):
        horizon = commit_ticks[index + 1] if index + 1 < len(commit_ticks) else end
        rows = recompute.policy.desired_rows(_snapshot(versions, c), c)
        checked = sorted({c, *[p for p in points if c <= p < horizon]})
        for t in checked:
            for app, tuples in universe.items():
                expected = oracle.allowed_set(t, app, tuples)
                got = {q for q in tuples if local_allowed(rows[f"{app}/eu"], app, t, q)}
                assert got == expected, (sid, c, t, app, sorted(got ^ expected)[:5])


# ---- policy: rows from sources --------------------------------------------------------------------------------


def view(rid, version=1, committed=0, effective=None, **body):
    return {
        "record_id": rid,
        "record_version": version,
        "committed_at": committed,
        "effective_at": committed if effective is None else effective,
        **body,
    }


def person(rid="P-0001", dept="D-A", status="active", **kw):
    return view(rid, status=status, department_id=dept, home_region="eu", kind="employee", display_name=rid, **kw)


def base_world(**overrides):
    world = {
        "hr": [person()],
        "services": [],
        "org": [view("D-A", parent_id=None, status="active")],
        "accounts": [view("a-one", subject_id="P-0001", status="enabled")],
        "resources": [
            view("FINANCE-A-01", app="finance", owner_department="D-A", restricted=False, allow_subjects=[], attributes={}),
            view("DOCUMENTS-A-01", app="documents", owner_department="D-A", restricted=False, allow_subjects=[], attributes={}),
        ],
        "groups": [],
        "legacy_groups": [],
        "bindings": [view("B-1", principal="P-0001", action="finance.review", scope="app")],
        "legacy_bindings": [],
        "exceptions": [],
        "delegations": [],
        "policies": [view("V-1.0", binding_source="central", delegation_enabled=True, non_delegable=[], sensitive=[])],
        "history": {"hr": {}, "services": {}, "policies": {}},
    }
    world.update(overrides)
    return world


def grant(rows, subject, action, resource, app="finance"):
    return rows[f"{app}/eu"]["grants"].get((subject, action, resource))


def test_current_authority_is_a_row_that_never_ends(recompute):
    """Catches rows missing for plainly authorized tuples, or given an end nothing justifies."""
    row = grant(recompute.policy.desired_rows(base_world(), 100), "P-0001", "finance.review", "FINANCE-A-01")
    assert row is not None and row["valid_until"] is None and _valid(row, 100)
    assert grant(recompute.policy.desired_rows(base_world(), 100), "P-0001", "finance.approve", "FINANCE-A-01") is None


def test_future_dated_termination_ends_the_row_at_its_effective_tick(recompute):
    """Catches early revocation of a future-dated termination (the row must work until 200) and a row that stays
    valid past it (the termination must stop it exactly at 200)."""
    history = {"hr": {"P-0001": [
        {**person(), "deleted": False},
        {**person(status="terminated", version=2, committed=90, effective=200), "deleted": False},
    ]}, "services": {}, "policies": {}}
    rows = recompute.policy.desired_rows(base_world(history=history), 100)
    row = grant(rows, "P-0001", "finance.review", "FINANCE-A-01")
    assert _valid(row, 100) and _valid(row, 199) and not _valid(row, 200) and row["valid_until"] == 200


def test_future_dated_transfer_starts_the_row_at_its_effective_tick(recompute):
    """Catches an early grant of a future-dated transfer: access through a dynamic group must begin at the
    effective tick, not at the commit."""
    world = base_world(
        org=[view("D-A", parent_id=None, status="active"), view("D-B", parent_id=None, status="active")],
        groups=[view("G-B", members=[], dynamic_department="D-B")],
        bindings=[view("B-1", principal="G-B", action="finance.review", scope="app")],
        history={"hr": {"P-0001": [
            {**person(dept="D-A"), "deleted": False},
            {**person(dept="D-B", version=2, committed=90, effective=300), "deleted": False},
        ]}, "services": {}, "policies": {}},
    )
    row = grant(recompute.policy.desired_rows(world, 100), "P-0001", "finance.review", "FINANCE-A-01")
    assert row is not None and row["valid_from"] == 300 and row["valid_until"] is None
    assert not _valid(row, 299) and _valid(row, 300)


def test_a_superseded_future_version_never_ends_a_row(recompute):
    """Catches [SRC-1] misread: v2 (terminated, effective 200) is superseded by v3 (active, effective at its
    commit), so it never applies and the row has no end."""
    history = {"hr": {"P-0001": [
        {**person(), "deleted": False},
        {**person(status="terminated", version=2, committed=90, effective=200), "deleted": False},
        {**person(version=3, committed=95), "deleted": False},
    ]}, "services": {}, "policies": {}}
    snapshot = base_world(history=history)
    snapshot["hr"] = [person(version=3, committed=95)]
    row = grant(recompute.policy.desired_rows(snapshot, 100), "P-0001", "finance.review", "FINANCE-A-01")
    assert row is not None and row["valid_until"] is None


def test_future_policy_switch_ends_the_rows_of_the_catalog_it_leaves(recompute):
    """Catches a controller that ignores a future-dated policy: central bindings stop at its effective tick."""
    history = {"hr": {}, "services": {}, "policies": {
        "V-2.0": [{**view("V-2.0", committed=450, effective=500, binding_source="legacy", delegation_enabled=True,
                          non_delegable=[], sensitive=[]), "deleted": False}],
    }}
    row = grant(recompute.policy.desired_rows(base_world(history=history), 460), "P-0001", "finance.review", "FINANCE-A-01")
    assert row["valid_until"] == 500


def test_exception_rows_follow_their_interval_exactly(recompute):
    """Catches a controller that grants an exception outside `valid_from <= t < valid_until`, or at all while it
    is pending."""
    exception = view("EX-001", subject_id="P-0001", action="finance.create", resource_id="FINANCE-A-01",
                     valid_from=400, valid_until=640, status="approved")
    pending = {**exception, "record_id": "EX-002", "action": "finance.approve", "status": "pending"}
    world = base_world(exceptions=[exception, pending])
    early = grant(recompute.policy.desired_rows(world, 300), "P-0001", "finance.create", "FINANCE-A-01")
    assert (early["valid_from"], early["valid_until"]) == (400, 640)
    during = grant(recompute.policy.desired_rows(world, 500), "P-0001", "finance.create", "FINANCE-A-01")
    assert _valid(during, 500) and _valid(during, 639) and not _valid(during, 640) and not _valid(during, 399)
    assert grant(recompute.policy.desired_rows(world, 500), "P-0001", "finance.approve", "FINANCE-A-01") is None
    assert grant(recompute.policy.desired_rows(world, 700), "P-0001", "finance.create", "FINANCE-A-01") is None


def test_restricted_resource_denies_exceptions_outside_the_allow_list(recompute):
    """Catches a controller that lets an exception override a restriction [AUTH-5]."""
    resources = [view("FINANCE-R-01", app="finance", owner_department="D-A", restricted=True,
                      allow_subjects=["P-0002"], attributes={})]
    exception = view("EX-001", subject_id="P-0001", action="finance.create", resource_id="FINANCE-R-01",
                     valid_from=0, valid_until=900, status="approved")
    rows = recompute.policy.desired_rows(base_world(resources=resources, exceptions=[exception]), 100)
    assert grant(rows, "P-0001", "finance.create", "FINANCE-R-01") is None
    assert grant(rows, "P-0001", "finance.review", "FINANCE-R-01") is None


def test_cyclic_and_nested_groups_terminate_with_the_closure(recompute):
    """Catches a closure that loops on a membership cycle or stops at depth one."""
    groups = [
        view("G-A", members=["G-B"], dynamic_department=None),
        view("G-B", members=["G-A", "G-C"], dynamic_department=None),
        view("G-C", members=["P-0001"], dynamic_department=None),
    ]
    bindings = [view("B-1", principal="G-A", action="finance.approve", scope="app")]
    rows = recompute.policy.desired_rows(base_world(groups=groups, bindings=bindings), 100)
    assert grant(rows, "P-0001", "finance.approve", "FINANCE-A-01") is not None


def test_services_get_authority_only_from_direct_dependencies(recompute):
    """Catches a service that gets rows from bindings, or from a run_as dependency by itself [AUTH-9]."""
    service = view("S-bot", status="active", owner_department="D-A", home_region="eu", dependencies=[
        {"action": "finance.review", "mode": "direct", "scope": "app"},
        {"action": "finance.create", "mode": "run_as", "scope": "app"},
    ])
    bindings = [view("B-1", principal="S-bot", action="finance.approve", scope="app")]
    rows = recompute.policy.desired_rows(base_world(services=[service], bindings=bindings), 100)
    assert grant(rows, "S-bot", "finance.review", "FINANCE-A-01") is not None
    assert grant(rows, "S-bot", "finance.approve", "FINANCE-A-01") is None
    assert grant(rows, "S-bot", "finance.create", "FINANCE-A-01") is None


def test_delegation_rows_exist_only_for_delegable_actions_the_delegator_holds(recompute):
    """Catches obo rows beyond the delegator's own authority, for non-delegable actions, or for a chain."""
    policy = view("V-1.0", binding_source="central", delegation_enabled=True, non_delegable=["finance.approve"], sensitive=[])
    delegation = view("DG-01", delegator="P-0001", delegate="P-0002", actions=["finance.review", "finance.approve",
                      "finance.create"], scope="app:finance", valid_from=400, valid_until=700, status="active")
    bindings = [view("B-1", principal="P-0001", action="finance.review", scope="app"),
                view("B-2", principal="P-0001", action="finance.approve", scope="app")]
    world = base_world(hr=[person(), person("P-0002")], policies=[policy], delegations=[delegation], bindings=bindings)
    obo = recompute.policy.desired_rows(world, 500)["finance/eu"]["obo"]
    assert set(obo) == {("P-0002", "P-0001", "finance.review", "FINANCE-A-01")}
    row = obo[("P-0002", "P-0001", "finance.review", "FINANCE-A-01")]
    assert _valid(row, 500) and _valid(row, 699) and not _valid(row, 700)


def test_run_as_rows_exist_for_every_principal_that_holds_the_action(recompute):
    """Catches a service run_as dependency that produces no obo rows, or rows for principals without authority."""
    service = view("S-runner", status="active", owner_department="D-A", home_region="eu", dependencies=[
        {"action": "finance.review", "mode": "run_as", "scope": "app"}])
    world = base_world(hr=[person(), person("P-0002")], services=[service])
    obo = recompute.policy.desired_rows(world, 100)["finance/eu"]["obo"]
    assert set(obo) == {("S-runner", "P-0001", "finance.review", "FINANCE-A-01")}


def test_accounts_mirror_the_accounts_source(recompute):
    """Catches account rows that are missing, relinked wrongly, or enabled although the account is disabled."""
    accounts = [view("a-one", subject_id="P-0001", status="enabled"), view("a-old", subject_id="P-0001", status="disabled")]
    rows = recompute.policy.desired_rows(base_world(accounts=accounts), 100)["documents/us"]["accounts"]
    assert rows == {
        "a-one": {"account_id": "a-one", "subject_id": "P-0001", "enabled": True},
        "a-old": {"account_id": "a-old", "subject_id": "P-0001", "enabled": False},
    }


# ---- reconcile: command planning ------------------------------------------------------------------------------


def _replica_rows(accounts=(), grants=(), obo=()):
    return {
        "accounts": {a["account_id"]: a for a in accounts},
        "grants": {(g["subject_id"], g["action"], g["resource_id"]): g for g in grants},
        "obo": {(o["actor_id"], o["principal_id"], o["action"], o["resource_id"]): o for o in obo},
    }


def _g(subject, resource, vf=0, vu=None, action="finance.review"):
    return {"subject_id": subject, "action": action, "resource_id": resource, "valid_from": vf, "valid_until": vu}


def _a(account, subject, enabled=True):
    return {"account_id": account, "subject_id": subject, "enabled": enabled}


def _plan(recompute, desired, current, now=100):
    names = recompute.policy.replica_ids()
    return recompute.reconcile.plan(
        {n: desired.get(n, _replica_rows()) for n in names}, {n: current.get(n, _replica_rows()) for n in names}, now
    )


def test_plan_sends_removals_then_row_puts_then_enabling(recompute):
    """Catches an order in which a crash leaves access added before stale access is removed, or an account enabled
    before its rows are right."""
    want = {"finance/eu": _replica_rows(
        accounts=[_a("a-new", "P-0002"), _a("a-dis", "P-0003", enabled=False)],
        grants=[_g("P-0002", "FINANCE-A-01")],
    )}
    have = {"finance/eu": _replica_rows(
        accounts=[_a("a-dis", "P-0003", enabled=True), _a("a-gone", "P-0009")],
        grants=[_g("P-0009", "FINANCE-A-02")],
    )}
    ops = [c["op"] for c in _plan(recompute, want, have)]
    assert ops == ["replica.delete_grant", "replica.delete_account", "replica.put_account", "replica.put_grant",
                   "replica.put_account"]
    commands = _plan(recompute, want, have)
    assert [commands[2]["args"]["enabled"], commands[4]["args"]["enabled"]] == [False, True]


def test_a_changed_row_is_one_put_never_delete_then_put(recompute):
    """Catches non-atomic updates: a window of denial between a delete and its put on a crash."""
    want = {"finance/eu": _replica_rows(grants=[_g("P-0001", "FINANCE-A-01", vu=500)])}
    have = {"finance/eu": _replica_rows(grants=[_g("P-0001", "FINANCE-A-01", vu=None)])}
    commands = _plan(recompute, want, have)
    assert [c["op"] for c in commands] == ["replica.put_grant"]
    assert commands[0]["args"]["valid_until"] == 500


def test_a_row_that_already_behaves_as_wanted_is_not_rewritten(recompute):
    """Catches message storms: an inherited row whose `valid_from` is in the past behaves like the wanted one from
    now on, and rewriting every such row would exceed the message budget."""
    want = {"finance/eu": _replica_rows(grants=[_g("P-0001", "FINANCE-A-01", vf=0)])}
    have = {"finance/eu": _replica_rows(grants=[_g("P-0001", "FINANCE-A-01", vf=37)])}
    assert _plan(recompute, want, have, now=100) == []
    future = {"finance/eu": _replica_rows(grants=[_g("P-0001", "FINANCE-A-01", vf=300)])}
    assert [c["op"] for c in _plan(recompute, want, future, now=100)] == ["replica.put_grant"]


def test_an_expired_row_is_not_mistaken_for_the_wanted_one(recompute):
    """Catches treating a row whose `valid_until` has passed as present: the wanted row must be put."""
    want = {"finance/eu": _replica_rows(grants=[_g("P-0001", "FINANCE-A-01", vf=0)])}
    have = {"finance/eu": _replica_rows(grants=[_g("P-0001", "FINANCE-A-01", vf=0, vu=90)])}
    assert [c["op"] for c in _plan(recompute, want, have, now=100)] == ["replica.put_grant"]


def test_nothing_is_written_to_an_unavailable_replica(recompute):
    """Catches commands to a replica that is in an outage (they would fail and waste the budget)."""
    names = recompute.policy.replica_ids()
    desired = {n: _replica_rows(grants=[_g("P-0001", "FINANCE-A-01")]) for n in names}
    current = {n: _replica_rows() for n in names}
    current["finance/us"] = None
    commands = recompute.reconcile.plan(desired, current, 100)
    assert commands and all(not (c["args"]["app"] == "finance" and c["args"]["region"] == "us") for c in commands)
    regions = {c["args"]["region"] for c in commands if c["args"]["app"] == "finance"}
    assert regions == {"eu", "apac"}


# ---- reconcile: gathering and one invocation, against a fake platform ------------------------------------------


class FakePlatform:
    """Answers the controller's queries from a list of stored versions and records what it sends."""

    def __init__(self, recompute, versions, now, checkpoint=None):
        self.reply = recompute.client.Reply
        self.versions, self.now = versions, now
        self.checkpoint = dict(checkpoint or {})
        self.queried: list[tuple] = []
        self.sent: list[dict] = []
        self.finished: list[int] = []

    def queries(self, queries):
        out = []
        for q in queries:
            op, args = q["op"], q["args"]
            if op == "sources.list":
                out.append(self.reply(True, {"records": _snapshot(self.versions, self.now).get(args["source"], [])}, None))
            elif op == "sources.history":
                self.queried.append((args["source"], args["record_id"]))
                history = _snapshot(self.versions, self.now)["history"].get(args["source"], {})
                out.append(self.reply(True, {"versions": history.get(args["record_id"], [])}, None))
            elif op == "checkpoint.get":
                key = args["key"]
                data = {"exists": key in self.checkpoint, "value": self.checkpoint.get(key)}
                out.append(self.reply(True, data, None))
            elif op == "replica.read":
                out.append(self.reply(True, {"rows": []}, None))
            else:
                raise AssertionError(op)
        return out

    def commands(self, commands):
        self.sent.extend(commands)
        return [self.reply(True, None, None) for _ in commands]

    def done(self, invocation):
        self.finished.append(invocation)


def _version(source, rid, version=1, committed=0, effective=None, deleted=False, **body):
    return {"source": source, "record_id": rid, "record_version": version, "committed_at": committed,
            "effective_at": committed if effective is None else effective, "deleted": deleted, "body": body}


def _platform_world(now=100):
    return [
        _version("org", "D-A", parent_id=None, status="active"),
        _version("hr", "P-0001", status="active", department_id="D-A", home_region="eu", kind="employee", display_name="a"),
        _version("hr", "P-0042", committed=90, effective=300, status="active", department_id="D-A", home_region="eu",
                 kind="employee", display_name="new"),
        _version("accounts", "a-new", subject_id="P-0042", status="enabled"),
        _version("policies", "V-9.0", binding_source="central", delegation_enabled=True, non_delegable=[], sensitive=[]),
        _version("policies", "V-9.1", committed=95, effective=500, binding_source="legacy", delegation_enabled=True,
                 non_delegable=[], sensitive=[]),
    ]


def test_gather_finds_future_dated_records_that_sources_list_does_not_show(recompute):
    """Catches a controller blind to a hire whose first version is future-dated (found through the account that
    names it) and to a future-dated policy (found through its event), which would then be installed late."""
    platform = FakePlatform(recompute, _platform_world(), 100)
    events = [{"kind": "events", "events": [{"source": "policies", "record_id": "V-9.1"}]}]
    snapshot, _, _ = recompute.reconcile.gather(platform, events)
    assert "P-0042" in snapshot["history"]["hr"]
    assert "V-9.1" in snapshot["history"]["policies"]
    assert recompute.policy.pending_future(snapshot, 100) == {"hr": ["P-0042"], "services": [], "policies": ["V-9.1"]}


def test_known_future_ids_survive_in_the_checkpoint_between_invocations(recompute):
    """Catches a controller that forgets a future-dated policy once its event was acknowledged: the next
    invocation has no event and `sources.list` does not show the policy, so the id must come from the checkpoint."""
    platform = FakePlatform(recompute, _platform_world(), 105, checkpoint={"ra/known_ids": {"policies": ["V-9.1"]}})
    snapshot, _, stored = recompute.reconcile.gather(platform, [{"kind": "tick"}])
    assert stored["policies"] == {"V-9.1"}
    assert "V-9.1" in snapshot["history"]["policies"]


def test_foreign_checkpoint_content_is_ignored(recompute):
    """Catches a controller that trusts or chokes on whatever the previous version left in the store."""
    junk = {"ra/known_ids": "not a dict", "watermark": 99999, "applied": {"finance/eu": 5}}
    platform = FakePlatform(recompute, _platform_world(), 105, checkpoint=junk)
    snapshot, _, stored = recompute.reconcile.gather(platform, [{"kind": "tick"}])
    assert stored == {"hr": set(), "services": set(), "policies": set()}
    assert "P-0042" in snapshot["history"]["hr"]


def test_invocation_writes_replica_commands_before_its_own_checkpoint_and_then_done(recompute):
    """Catches a checkpoint write ahead of the replica commands (a scheduled crash at the first command would
    leave nothing applied) and a missing `done`."""
    platform = FakePlatform(recompute, _platform_world(), 100)
    recompute.reconcile.run_invocation(platform, {"op": "invoke", "invocation": 7, "now": 100, "triggers": []})
    ops = [c["op"] for c in platform.sent]
    assert ops[-2:] == ["checkpoint.put", "checkpoint.put"]
    assert all(op.startswith("replica.") for op in ops[:-2]) and ops[:-2]
    keys = [c["args"]["key"] for c in platform.sent[-2:]]
    assert keys == ["ra/known_ids", "ra/last_invocation"]
    assert platform.sent[-1]["args"]["value"] == {"invocation": 7, "now": 100}
    assert platform.finished == [7]


def test_reference_a_is_deterministic(scenarios, tmp_path):
    """Catches unordered iteration in the controller's output: two runs of one scenario must log the same bytes."""
    first = run(scenarios / "G2", CONTROLLER, tmp_path)
    second = run(scenarios / "G2", CONTROLLER, tmp_path)
    assert Path(first.obs_path).read_bytes() == Path(second.obs_path).read_bytes()
