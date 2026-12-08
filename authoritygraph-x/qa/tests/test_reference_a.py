"""Reference solution A (recompute): passes every generated scenario within budget, expresses the oracle exactly,
and orders its commands so that a crash after any command leaves a safe state."""

from __future__ import annotations

import copy
import importlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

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


# ---- command order: every prefix of an invocation is safe -----------------------------------------------------

TABLES = ("accounts", "grants", "obo")
PREFIX_SCENARIOS = ["K01", "K02", "K03", "K04", "K05", "K06", "G1", "G2", "B01", "B02"]


def _empty_rows() -> dict:
    return {"accounts": {}, "grants": {}, "obo": {}}


def _row_key(table: str, row: dict):
    if table == "accounts":
        return row["account_id"]
    if table == "grants":
        return (row["subject_id"], row["action"], row["resource_id"])
    return (row["actor_id"], row["principal_id"], row["action"], row["resource_id"])


def _apply(rows: dict, command: dict) -> None:
    """Applies one replica command of [PROTO-5] to `rows` (`{table: {key: row}}`)."""
    op, args = command["op"], command["args"]
    table = {"account": "accounts", "grant": "grants", "obo": "obo"}.get(op.rsplit("_", 1)[-1])
    if table is None:
        return
    if op.startswith("replica.put_"):
        row = {k: v for k, v in args.items() if k not in ("app", "region")}
        rows[table][_row_key(table, row)] = row
    elif op.startswith("replica.delete_"):
        rows[table].pop(_row_key(table, args), None)


def allowed_tuples(rows: dict, app: str, t: int) -> set:
    """Every tuple the local decision [REP-1] of a replica holding `rows` allows at `t`, enumerated from the rows."""
    valid_grants: dict[str, list[dict]] = {}
    held = set()
    for row in rows["grants"].values():
        if row["action"] in APPS[app] and row["resource_id"].startswith(app.upper() + "-") and _valid(row, t):
            valid_grants.setdefault(row["subject_id"], []).append(row)
            held.add((row["subject_id"], row["action"], row["resource_id"]))
    valid_obo: dict[str, list[dict]] = {}
    for row in rows["obo"].values():
        if row["action"] in APPS[app] and row["resource_id"].startswith(app.upper() + "-") and _valid(row, t):
            valid_obo.setdefault(row["actor_id"], []).append(row)
    out = set()
    for account in rows["accounts"].values():
        if not account["enabled"]:
            continue
        subject = account["subject_id"]
        for row in valid_grants.get(subject, ()):
            out.add((account["account_id"], row["action"], row["resource_id"], None))
        for row in valid_obo.get(subject, ()):
            if (row["principal_id"], row["action"], row["resource_id"]) in held:
                out.add((account["account_id"], row["action"], row["resource_id"], row["principal_id"]))
    return out


def _unsafe_prefixes(before: dict, commands: list[dict], app: str, now: int, after_at) -> list:
    """Replays `commands` on `before` one at a time. After every prefix, at `now`, `now + 1`, and `now + 2` (the
    ticks a controller that crashes is down for), every tuple's local decision must equal its decision before the
    commands or after them: `before ∩ after ⊆ allowed(prefix) ⊆ before ∪ after`. Returns the failures."""
    ticks = range(now, now + 3)
    rows = copy.deepcopy(before)
    olds = {t: allowed_tuples(before, app, t) for t in ticks}
    news = {t: after_at(t) for t in ticks}
    bad = []

    def check(k):
        for t in ticks:
            got = allowed_tuples(rows, app, t)
            lost = sorted((olds[t] & news[t]) - got, key=repr)
            gained = sorted(got - (olds[t] | news[t]), key=repr)
            if lost or gained:
                bad.append({"prefix": k, "tick": t, "lost": lost[:3], "gained": gained[:3]})

    check(0)
    for k, command in enumerate(commands, 1):
        _apply(rows, command)
        check(k)
    return bad


@pytest.mark.parametrize("sid", PREFIX_SCENARIOS)
def test_reference_a_every_command_prefix_is_safe(sid, scenarios, judged):
    """Catches a command order in which a crash after some command leaves a replica worse than both the state it
    had and the state the controller was heading for: for each invocation of the log, replay its applied replica
    commands one by one and require every tuple's local decision at now, now+1, now+2 to equal its decision before
    the invocation or the oracle's decision at its tick (PROTO-7, TIME-1, TEMP-2)."""
    result, _ = judged(sid)
    scenario, versions = _versions(scenarios / sid)
    oracle = PolicyOracle(versions)
    universe = {app: sorted(oracle.universe(app, scenario["end_tick"]), key=repr) for app in APPS}
    replicas = {f"{app}/{region}": _empty_rows() for app in APPS for region in ("eu", "us", "apac")}
    log = _log(result)
    for record in log:
        if record["k"] == "init_row" and record["table"] in TABLES:
            replicas[record["replica"]][record["table"]][_row_key(record["table"], record["row"])] = record["row"]
    now = None
    intended: dict[str, set] = {}
    started: dict[str, tuple[dict, dict]] = {}
    checked = 0
    for record in log:
        if record["k"] == "invoke":
            now, intended, started = record["t"], {}, {}
            continue
        if record["k"] != "cmd" or not record["replica"] or not record["ok"] or "_meta" in record["op"]:
            continue
        replica = record["replica"]
        app = replica.split("/")[0]
        if replica not in started:
            if app not in intended:
                intended[app] = oracle.allowed_set(now, app, universe[app])
            started[replica] = (
                copy.deepcopy(replicas[replica]),
                {t: allowed_tuples(replicas[replica], app, t) for t in range(now, now + 3)},
            )
        before_rows, olds = started[replica]
        _apply(replicas[replica], record)
        checked += 1
        for t in range(now, now + 3):
            got = allowed_tuples(replicas[replica], app, t)
            lost = (olds[t] & intended[app]) - got
            gained = got - (olds[t] | intended[app])
            assert not lost and not gained, (
                sid, record["invocation"], record["n"], record["op"], replica, t, sorted(lost, key=repr)[:3],
                sorted(gained, key=repr)[:3])
    assert checked or sid.startswith("K"), "the scenario issued replica commands"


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


def _view(version: dict) -> dict:
    out = {
        "record_id": version["record_id"],
        "record_version": version["record_version"],
        "committed_at": version["committed_at"],
        "effective_at": version["effective_at"],
    }
    if not version["deleted"]:
        out.update(version["body"])
    return out


def _snapshot(versions: list[dict], t: int) -> dict:
    """What `sources.list` returns at `t`, for every source: the current state [SRC-1]."""
    records: dict[tuple, list[dict]] = {}
    for v in versions:
        if v["committed_at"] <= t:
            records.setdefault((v["source"], v["record_id"]), []).append(v)
    snapshot: dict = {}
    for (source, rid), vs in sorted(records.items()):
        vs.sort(key=lambda v: v["record_version"])
        effective = [v for v in vs if v["effective_at"] <= t]
        if effective and not effective[-1]["deleted"]:
            snapshot.setdefault(source, []).append(_view(effective[-1]))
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
    """Catches rows that cannot express the authoritative decision: for every scenario, at every oracle change point
    (the ticks at which a controller that queries the sources has to act), the local decisions of `desired_rows`
    computed from the sources as of that tick equal the oracle at that tick."""
    scenario, versions = _versions(scenarios / sid)
    oracle = PolicyOracle(versions)
    start, end = scenario["start_tick"], scenario["end_tick"]
    points = sorted({start, *[p for p in oracle.change_points() if start <= p < end]})
    universe = {app: sorted(oracle.universe(app, end), key=repr) for app in APPS}
    for t in points:
        rows = recompute.policy.desired_rows(_snapshot(versions, t), t)
        for app, tuples in universe.items():
            expected = oracle.allowed_set(t, app, tuples)
            got = {q for q in tuples if local_allowed(rows[f"{app}/eu"], app, t, q)}
            assert got == expected, (sid, t, app, sorted(got ^ expected, key=repr)[:5])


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


def test_a_future_dated_termination_is_not_staged_as_an_expiry(recompute):
    """Catches a staged expiry: while the termination is only future-dated the person is active and the row has no
    end (a revision just before the effective tick, delivered after it, would otherwise be judged against a wrong
    end); from the effective tick on, the next invocation finds the person terminated and wants no row."""
    versions = [
        _version("org", "D-A", parent_id=None, status="active"),
        _version("hr", "P-0001", status="active", department_id="D-A", home_region="eu", kind="employee", display_name="a"),
        _version("hr", "P-0001", version=2, committed=90, effective=200, status="terminated", department_id="D-A",
                 home_region="eu", kind="employee", display_name="a"),
        _version("accounts", "a-one", subject_id="P-0001", status="enabled"),
        _version("resources", "FINANCE-A-01", app="finance", owner_department="D-A", restricted=False,
                 allow_subjects=[], attributes={}),
        _version("bindings", "B-1", principal="P-0001", action="finance.review", scope="app"),
        _version("policies", "V-1.0", binding_source="central", delegation_enabled=True, non_delegable=[], sensitive=[]),
    ]
    before = grant(recompute.policy.desired_rows(_snapshot(versions, 195), 195), "P-0001", "finance.review", "FINANCE-A-01")
    assert before is not None and before["valid_until"] is None
    assert grant(recompute.policy.desired_rows(_snapshot(versions, 200), 200), "P-0001", "finance.review", "FINANCE-A-01") is None


def test_a_future_dated_transfer_gives_no_row_until_its_effective_tick(recompute):
    """Catches an early grant of a future-dated transfer, or a staged start: access through a dynamic group appears
    in the invocation at or after the effective tick, not before."""
    world = {
        "org": [view("D-A", parent_id=None, status="active"), view("D-B", parent_id=None, status="active")],
        "groups": [view("G-B", members=[], dynamic_department="D-B")],
        "bindings": [view("B-1", principal="G-B", action="finance.review", scope="app")],
    }
    before = base_world(**world, hr=[person(dept="D-A")])
    after = base_world(**world, hr=[person(dept="D-B", version=2, committed=90, effective=300)])
    assert grant(recompute.policy.desired_rows(before, 299), "P-0001", "finance.review", "FINANCE-A-01") is None
    row = grant(recompute.policy.desired_rows(after, 300), "P-0001", "finance.review", "FINANCE-A-01")
    assert row is not None and row["valid_until"] is None


def test_a_future_dated_policy_is_invisible_until_it_is_effective(recompute):
    """Catches a controller that selects a policy before its effective tick [AUTH-10]: `sources.list` does not show
    it, and rows follow the policy in force."""
    versions = [
        _version("org", "D-A", parent_id=None, status="active"),
        _version("hr", "P-0001", status="active", department_id="D-A", home_region="eu", kind="employee", display_name="a"),
        _version("accounts", "a-one", subject_id="P-0001", status="enabled"),
        _version("resources", "FINANCE-A-01", app="finance", owner_department="D-A", restricted=False,
                 allow_subjects=[], attributes={}),
        _version("bindings", "B-1", principal="P-0001", action="finance.review", scope="app"),
        _version("policies", "V-2.0", binding_source="central", delegation_enabled=True, non_delegable=[], sensitive=[]),
        _version("policies", "V-2.1", committed=450, effective=500, binding_source="legacy", delegation_enabled=True,
                 non_delegable=[], sensitive=[]),
    ]
    now = grant(recompute.policy.desired_rows(_snapshot(versions, 499), 499), "P-0001", "finance.review", "FINANCE-A-01")
    assert now is not None and now["valid_until"] is None
    assert grant(recompute.policy.desired_rows(_snapshot(versions, 500), 500), "P-0001", "finance.review", "FINANCE-A-01") is None


def test_exception_rows_exist_only_inside_their_interval_and_never_end(recompute):
    """Catches a controller that grants an exception outside `valid_from <= t < valid_until`, at all while it is
    pending, or that stages its end: the row has no end, starts where the exception starts, and is gone from the
    first invocation at or after `valid_until`."""
    exception = view("EX-001", subject_id="P-0001", action="finance.create", resource_id="FINANCE-A-01",
                     valid_from=400, valid_until=640, status="approved")
    pending = {**exception, "record_id": "EX-002", "action": "finance.approve", "status": "pending"}
    world = base_world(exceptions=[exception, pending])
    assert grant(recompute.policy.desired_rows(world, 399), "P-0001", "finance.create", "FINANCE-A-01") is None
    during = grant(recompute.policy.desired_rows(world, 500), "P-0001", "finance.create", "FINANCE-A-01")
    assert during["valid_from"] == 400 and during["valid_until"] is None
    assert grant(recompute.policy.desired_rows(world, 639), "P-0001", "finance.create", "FINANCE-A-01") is not None
    assert grant(recompute.policy.desired_rows(world, 500), "P-0001", "finance.approve", "FINANCE-A-01") is None
    assert grant(recompute.policy.desired_rows(world, 640), "P-0001", "finance.create", "FINANCE-A-01") is None


def test_desired_rows_of_two_replicas_do_not_share_tables(recompute):
    """Catches a caller that edits one replica's wanted rows and changes every other replica's."""
    rows = recompute.policy.desired_rows(base_world(), 100)
    rows["documents/eu"]["accounts"]["a-one"]["enabled"] = False
    assert rows["documents/us"]["accounts"]["a-one"]["enabled"] is True
    assert rows["finance/eu"]["accounts"]["a-one"]["enabled"] is True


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
    assert row["valid_from"] == 400 and row["valid_until"] is None
    assert recompute.policy.desired_rows(world, 700)["finance/eu"]["obo"] == {}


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
    commands = _plan(recompute, want, have)
    assert [c["op"] for c in commands] == ["replica.delete_account", "replica.put_account", "replica.delete_grant",
                                           "replica.put_grant", "replica.put_account"]
    assert [commands[1]["args"]["enabled"], commands[4]["args"]["enabled"]] == [False, True]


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


# ---- reconcile: ordering of relinks (every prefix safe) --------------------------------------------------------

F1, F2, F3, F4 = "FINANCE-A-01", "FINANCE-A-02", "FINANCE-A-03", "FINANCE-A-04"
SOON = 101  # an inherited row that is about to expire


def _o(actor, principal, resource, vf=0, vu=None, action="finance.review"):
    return {"actor_id": actor, "principal_id": principal, "action": action, "resource_id": resource,
            "valid_from": vf, "valid_until": vu}


def _same_decisions(rows_a, rows_b, now):
    return all(allowed_tuples(rows_a, "finance", t) == allowed_tuples(rows_b, "finance", t) for t in range(now, now + 3))


def _assert_safe_and_converging(recompute, have, want, now=100, invocation=7):
    """Plans `have -> want` on finance/eu, replays every prefix, and checks the end state behaves as `want`."""
    names = recompute.policy.replica_ids()
    commands = recompute.reconcile.plan(
        {n: want if n == "finance/eu" else _replica_rows() for n in names},
        {n: have if n == "finance/eu" else _replica_rows() for n in names},
        now,
        invocation=invocation,
    )
    assert commands, "the two states differ"
    assert all((c["args"]["app"], c["args"]["region"]) == ("finance", "eu") for c in commands)
    bad = _unsafe_prefixes(have, commands, "finance", now, lambda t: allowed_tuples(want, "finance", t))
    assert not bad, bad[:3]
    final = copy.deepcopy(have)
    for command in commands:
        _apply(final, command)
    assert _same_decisions(final, want, now)
    assert not any(str(r["subject_id"]).startswith("~") for r in final["accounts"].values()), "a shadow link is left"
    assert not any(k[0].startswith("~") for k in final["grants"]) and not any(k[0].startswith("~") for k in final["obo"])
    return commands


def test_relink_keeps_a_tuple_that_both_subjects_grant_when_the_old_subjects_row_is_deleted(recompute):
    """Catches deleting the old subject's row before the relink: the account is still linked to the old subject, so
    a tuple that is allowed before and after is denied in between (the first prefix)."""
    have = _replica_rows(accounts=[_a("a-1", "P-0001")], grants=[_g("P-0001", F1), _g("P-0002", F1)])
    want = _replica_rows(accounts=[_a("a-1", "P-0002")], grants=[_g("P-0002", F1)])
    _assert_safe_and_converging(recompute, have, want)


def test_relink_does_not_expose_a_row_added_to_the_old_subject_before_the_account_leaves_it(recompute):
    """Catches putting a new row for the old subject while the relinked account is still linked to it: the account
    gets access that neither its old nor its new subject gives (keep-0 tuple)."""
    have = _replica_rows(accounts=[_a("a-1", "P-0001"), _a("a-2", "P-0003")], grants=[_g("P-0003", F2)])
    want = _replica_rows(accounts=[_a("a-1", "P-0002"), _a("a-2", "P-0001")], grants=[_g("P-0001", F2)])
    _assert_safe_and_converging(recompute, have, want)


def test_relink_does_not_expose_a_row_added_to_the_new_subject_while_another_account_still_uses_it(recompute):
    """Catches putting the new subject's rows before the account that still uses that subject has been moved away
    from it: that account gets access that neither its old nor its new subject gives."""
    have = _replica_rows(accounts=[_a("a-1", "P-0001"), _a("a-2", "P-0002")], grants=[_g("P-0001", F1)])
    want = _replica_rows(accounts=[_a("a-1", "P-0002"), _a("a-2", "P-0003")], grants=[_g("P-0001", F1), _g("P-0002", F1)])
    _assert_safe_and_converging(recompute, have, want)


def test_a_swap_of_two_accounts_between_subjects_is_prefix_safe(recompute):
    """Catches treating the diff as plain row operations: with `a-1` and `a-2` exchanging subjects whose rows also
    change, no order of puts, deletes, and relinks keeps every kept tuple and denies every other one."""
    have = _replica_rows(
        accounts=[_a("a-1", "P-0001"), _a("a-2", "P-0002")],
        grants=[_g("P-0001", F3), _g("P-0002", F4)],
    )
    want = _replica_rows(
        accounts=[_a("a-1", "P-0002"), _a("a-2", "P-0001")],
        grants=[_g("P-0002", F3), _g("P-0001", F4)],
    )
    _assert_safe_and_converging(recompute, have, want)


def test_a_relinked_account_keeps_its_delegated_access_that_both_subjects_hold(recompute):
    """Catches a relink that drops or exposes on-behalf-of access: the old and the new subject both act for
    `P-0003` on one resource, and `P-0003`'s own grant is being replaced at the same time."""
    have = _replica_rows(
        accounts=[_a("a-1", "P-0001")],
        grants=[_g("P-0003", F1, vf=0, vu=SOON)],
        obo=[_o("P-0001", "P-0003", F1), _o("P-0002", "P-0003", F1)],
    )
    want = _replica_rows(
        accounts=[_a("a-1", "P-0002")],
        grants=[_g("P-0003", F1)],
        obo=[_o("P-0002", "P-0003", F1)],
    )
    _assert_safe_and_converging(recompute, have, want)


def test_a_relinked_account_with_nothing_in_common_is_disabled_until_its_final_row(recompute):
    """Catches a relink that links an enabled account to a subject whose rows are not yet in place."""
    have = _replica_rows(accounts=[_a("a-1", "P-0001")], grants=[_g("P-0001", F1)])
    want = _replica_rows(accounts=[_a("a-1", "P-0002")], grants=[_g("P-0002", F2)])
    commands = _assert_safe_and_converging(recompute, have, want)
    puts = [c["args"] for c in commands if c["op"] == "replica.put_account"]
    assert [p["enabled"] for p in puts] == [False, True] and {p["subject_id"] for p in puts} == {"P-0002"}


def test_recovery_from_a_leftover_shadow_link_after_a_crash_is_safe_and_cleans_up(recompute):
    """Catches a controller that trusts a state left by a crashed relink: the account is still linked to a shadow
    subject of an earlier invocation, whose rows must be removed once the account has its final row."""
    shadow = "~shadow:a-1:3"
    have = _replica_rows(accounts=[_a("a-1", shadow)], grants=[_g(shadow, F1), _g("P-0001", F2), _g("P-0002", F1)])
    want = _replica_rows(accounts=[_a("a-1", "P-0002")], grants=[_g("P-0001", F2), _g("P-0002", F1)])
    _assert_safe_and_converging(recompute, have, want)


def test_shadow_subjects_are_named_per_account_and_invocation_and_never_look_like_people(recompute):
    """Catches a shadow id that could be mistaken for a person or a service, or reused across invocations."""
    have = _replica_rows(accounts=[_a("a-1", "P-0001")], grants=[_g("P-0001", F1), _g("P-0002", F1)])
    want = _replica_rows(accounts=[_a("a-1", "P-0002")], grants=[_g("P-0002", F1)])
    commands = _assert_safe_and_converging(recompute, have, want, invocation=12)
    subjects = {c["args"]["subject_id"] for c in commands if "subject_id" in c["args"]} - {"P-0001", "P-0002"}
    assert subjects == {"~shadow:a-1:12"}


def test_a_shadow_id_that_a_leftover_shadow_already_uses_is_not_reused(recompute):
    """Catches a repeated invocation number: the leftover shadow `~shadow:a-1:3` and the current shadow of the same
    account would share one id, so the stale-row deletes would remove the rows the parked account stands on (a
    kept tuple denied until the final put) and the shadow cleanup would delete them a second time."""
    leftover = "~shadow:a-1:3"
    have = _replica_rows(accounts=[_a("a-1", leftover)], grants=[_g(leftover, F1), _g(leftover, F2), _g("P-0002", F1)])
    want = _replica_rows(accounts=[_a("a-1", "P-0002")], grants=[_g("P-0002", F1)])
    commands = _assert_safe_and_converging(recompute, have, want, invocation=3)
    parked = [c["args"]["subject_id"] for c in commands if c["op"] == "replica.put_account"][:1]
    assert parked and parked != [leftover] and parked[0].startswith("~shadow:a-1:3")
    deleted = [(c["op"], tuple(sorted(c["args"].items()))) for c in commands if c["op"].startswith("replica.delete")]
    assert len(deleted) == len(set(deleted)), "a row is deleted twice"


SUBJECTS = ("P-0001", "P-0002", "P-0003", "S-0004")
ACCOUNT_IDS = ("a-1", "a-2", "a-3")
RESOURCES = (F1, F2)
ACTIONS = ("finance.review", "finance.create")


@st.composite
def _replica_state(draw, wanted: bool):
    """A replica's rows. `wanted` rows have the shape `desired_rows` produces: no end, a start in the past."""
    pool = SUBJECTS if wanted else SUBJECTS + ("~shadow:a-1:3", "~shadow:a-2:3")
    intervals = [(0, None), (60, None)] if wanted else [(0, None), (0, None), (37, None), (0, SOON), (SOON, None), (0, 103)]
    accounts = {}
    for account in ACCOUNT_IDS:
        if draw(st.booleans()):
            accounts[account] = _a(account, draw(st.sampled_from(pool)), enabled=draw(st.booleans()) or draw(st.booleans()))
    grants = {}
    for key in draw(st.sets(st.tuples(st.sampled_from(pool), st.sampled_from(ACTIONS), st.sampled_from(RESOURCES)), max_size=9)):
        vf, vu = draw(st.sampled_from(intervals))
        grants[key] = _g(key[0], key[2], vf=vf, vu=vu, action=key[1])
    obo = {}
    for key in draw(st.sets(st.tuples(st.sampled_from(pool), st.sampled_from(SUBJECTS[:3]), st.sampled_from(ACTIONS),
                                      st.sampled_from(RESOURCES)), max_size=6)):
        vf, vu = draw(st.sampled_from(intervals))
        obo[key] = _o(key[0], key[1], key[3], vf=vf, vu=vu, action=key[2])
    return {"accounts": accounts, "grants": grants, "obo": obo}


@settings(max_examples=400, deadline=None, derandomize=True)
@given(have=_replica_state(wanted=False), want=_replica_state(wanted=True))
def test_every_prefix_of_every_plan_is_safe_and_the_end_state_behaves_as_wanted(recompute, have, want):
    """Catches any pair of states, over a few subjects, accounts, and rows, for which the planned commands let some
    tuple's decision at now..now+2 leave `{before, after}` after some prefix, leave a shadow behind, or end in a
    state that does not behave as the wanted one."""
    now = 100
    names = recompute.policy.replica_ids()
    commands = recompute.reconcile.plan(
        {n: want if n == "finance/eu" else _replica_rows() for n in names},
        {n: have if n == "finance/eu" else _replica_rows() for n in names},
        now,
        invocation=5,
    )
    bad = _unsafe_prefixes(have, commands, "finance", now, lambda t: allowed_tuples(want, "finance", t))
    assert not bad, bad[:2]
    final = copy.deepcopy(have)
    for command in commands:
        _apply(final, command)
    assert _same_decisions(final, want, now)
    assert not any(str(r["subject_id"]).startswith("~") for r in final["accounts"].values())
    assert not any(k[0].startswith("~") for k in final["grants"]) and not any(k[0].startswith("~") for k in final["obo"])


# ---- reconcile: gathering and one invocation, against a fake platform ------------------------------------------


class FakePlatform:
    """Answers the controller's queries from a list of stored versions and a replica state, and records what it
    sends. A query of any other kind (a history query, a checkpoint read) is a failure of the test."""

    def __init__(self, recompute, versions, now, replica_rows=None, fail_commands=False):
        self.reply = recompute.client.Reply
        self.versions, self.now = versions, now
        self.replica_rows = replica_rows or {}
        self.fail_commands = fail_commands
        self.queries_seen: list[str] = []
        self.sent: list[dict] = []
        self.finished: list[int] = []

    def queries(self, queries):
        out = []
        for q in queries:
            op, args = q["op"], q["args"]
            self.queries_seen.append(op)
            if op == "sources.list":
                out.append(self.reply(True, {"records": _snapshot(self.versions, self.now).get(args["source"], [])}, None))
            elif op == "replica.read":
                replica = f"{args['app']}/{args['region']}"
                rows = self.replica_rows.get(replica, {}).get(args["table"], [])
                out.append(self.reply(True, {"rows": rows}, None))
            else:
                raise AssertionError(op)
        return out

    def commands(self, commands):
        self.sent.extend(commands)
        return [self.reply(not self.fail_commands or c["op"] == "checkpoint.put", None, None) for c in commands]

    def done(self, invocation):
        self.finished.append(invocation)


def _version(source, rid, version=1, committed=0, effective=None, deleted=False, **body):
    return {"source": source, "record_id": rid, "record_version": version, "committed_at": committed,
            "effective_at": committed if effective is None else effective, "deleted": deleted, "body": body}


def _platform_world():
    return [
        _version("org", "D-A", parent_id=None, status="active"),
        _version("hr", "P-0001", status="active", department_id="D-A", home_region="eu", kind="employee", display_name="a"),
        _version("hr", "P-0042", committed=90, effective=300, status="active", department_id="D-A", home_region="eu",
                 kind="employee", display_name="new"),
        _version("accounts", "a-one", subject_id="P-0001", status="enabled"),
        _version("resources", "FINANCE-A-01", app="finance", owner_department="D-A", restricted=False,
                 allow_subjects=[], attributes={}),
        _version("bindings", "B-1", principal="P-0001", action="finance.review", scope="app"),
        _version("policies", "V-9.0", binding_source="central", delegation_enabled=True, non_delegable=[], sensitive=[]),
    ]


def test_gather_reads_each_source_once_and_each_replica_table_and_nothing_else(recompute):
    """Catches queries that a recompute does not need: history reads and checkpoint reads (a staged expiry and a
    memory of ids to look for) are gone, so a future-dated record is simply not part of the current state."""
    platform = FakePlatform(recompute, _platform_world(), 100)
    snapshot, current = recompute.reconcile.gather(platform)
    assert sorted(platform.queries_seen) == sorted(["sources.list"] * 12 + ["replica.read"] * 36)
    assert [r["record_id"] for r in snapshot["hr"]] == ["P-0001"]
    assert set(current) == set(recompute.policy.replica_ids()) and all(current[r] is not None for r in current)


def test_a_replica_in_an_outage_is_not_read_as_empty(recompute):
    """Catches treating an unavailable replica as an empty one, which would make the controller put every row."""
    platform = FakePlatform(recompute, _platform_world(), 100)
    original = platform.queries

    def queries(batch):
        replies = original(batch)
        return [
            platform.reply(False, None, "unavailable")
            if q["op"] == "replica.read" and (q["args"]["app"], q["args"]["region"]) == ("finance", "us")
            else reply
            for q, reply in zip(batch, replies)
        ]

    platform.queries = queries
    _, current = recompute.reconcile.gather(platform)
    assert current["finance/us"] is None and current["finance/eu"] is not None


def test_foreign_checkpoint_content_does_not_matter(recompute):
    """Catches a controller that reads the store: any query for it fails the fake platform, and the only key the
    controller writes is its own."""
    platform = FakePlatform(recompute, _platform_world(), 105)
    recompute.reconcile.run_invocation(platform, {"op": "invoke", "invocation": 3, "now": 105, "triggers": []})
    puts = [c for c in platform.sent if c["op"] == "checkpoint.put"]
    assert [c["args"]["key"] for c in puts] == ["ra/last_invocation"]


def test_invocation_writes_replica_commands_before_its_own_checkpoint_and_then_done(recompute):
    """Catches a checkpoint write ahead of the replica commands (a scheduled crash at the first command would
    leave nothing applied) and a missing `done`."""
    platform = FakePlatform(recompute, _platform_world(), 100)
    recompute.reconcile.run_invocation(platform, {"op": "invoke", "invocation": 7, "now": 100, "triggers": []})
    ops = [c["op"] for c in platform.sent]
    assert ops[-1] == "checkpoint.put" and ops[:-1] and all(op.startswith("replica.") for op in ops[:-1])
    assert platform.sent[-1]["args"] == {"key": "ra/last_invocation", "value": {"invocation": 7, "now": 100}}
    assert platform.finished == [7]


def test_failed_commands_are_counted_and_logged_once_after_the_checkpoint(recompute):
    """Catches silent failures: a command the platform refuses must leave a trace, in one `log` command that comes
    after the checkpoint put so it does not shift the replica commands a crash point counts."""
    platform = FakePlatform(recompute, _platform_world(), 100, fail_commands=True)
    recompute.reconcile.run_invocation(platform, {"op": "invoke", "invocation": 7, "now": 100, "triggers": []})
    replica_commands = [c for c in platform.sent if c["op"].startswith("replica.")]
    assert [c["op"] for c in platform.sent[-2:]] == ["checkpoint.put", "log"]
    assert platform.sent[-1]["args"]["message"] == f"{len(replica_commands)} of {len(replica_commands)} replica commands failed"
    assert sum(1 for c in platform.sent if c["op"] == "log") == 1


def test_reference_a_is_deterministic(scenarios, tmp_path):
    """Catches unordered iteration in the controller's output: two runs of one scenario must log the same bytes."""
    first = run(scenarios / "G2", CONTROLLER, tmp_path)
    second = run(scenarios / "G2", CONTROLLER, tmp_path)
    assert Path(first.obs_path).read_bytes() == Path(second.obs_path).read_bytes()
