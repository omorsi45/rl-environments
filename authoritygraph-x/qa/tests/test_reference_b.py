"""Reference solution B (incremental): passes every generated scenario within budget."""

from __future__ import annotations

import copy

import pytest

from authoring.build_scenarios import SCENARIOS
from independent_oracle.policy_model import PolicyOracle
from qa.tests.helpers import (
    REPO_ROOT,
    assert_passes_within_budget,
    checkpoint_commands_of,
    judged_runner,
    read_log,
    scenario_versions,
)

CONTROLLER = REPO_ROOT / "reference_solutions" / "incremental"


@pytest.fixture(scope="module")
def judged(scenarios, tmp_path_factory):
    """`judged(sid) -> (RunResult, CheckResult)`, one run per scenario for the whole module."""
    return judged_runner(CONTROLLER, scenarios, tmp_path_factory)


_log = read_log


def _controller_logs(result) -> list[dict]:
    """The controller's own `log` commands of a run."""
    return [r for r in _log(result) if r["k"] == "cmd" and r["op"] == "log"]


@pytest.mark.parametrize("sid", sorted(SCENARIOS))
def test_reference_b_passes(sid, judged):
    """Catches a controller that violates TEMP-4 to TEMP-6 on a scenario or exceeds a budget of its design:
    under 10% of the scenario CPU, under 10% of the invocation CPU, under 25% of the message limit."""
    result, outcome = judged(sid)
    assert_passes_within_budget(result, outcome)


@pytest.mark.parametrize("sid", sorted(SCENARIOS))
def test_reference_b_logs_no_error_and_starts_over_only_on_a_start_trigger(sid, judged):
    """Catches a defect masked by the full re-reconcile that follows an `error` log: no completed invocation of
    any scenario logs at `error`, and an invocation takes the `start` path exactly when the platform sent it a
    `start` trigger (an invocation that was killed may not have logged its path)."""
    result, _ = judged(sid)
    log = _log(result)
    logs = _controller_logs(result)
    assert not [r for r in logs if r["args"]["level"] == "error"], [r["args"] for r in logs][:3]
    done = {r["invocation"] for r in log if r["k"] == "end_invocation" and r["status"] == "done"}
    paths = {r["invocation"]: r["args"]["message"] for r in logs if r["args"]["message"].startswith("path=")}
    for r in log:
        if r["k"] == "invoke" and r["invocation"] in done:
            started = any(trigger["kind"] == "start" for trigger in r["triggers"])
            assert paths.get(r["invocation"], "").startswith("path=start") == started, (r["invocation"], paths)
    assert len(done & set(paths)) == len(done), "every completed invocation logs the path it took"


def test_reference_b_writes_only_its_own_checkpoint_keys(judged):
    """Catches a controller that trusts, rewrites, or deletes the foreign checkpoint content a drifted start holds."""
    result, _ = judged("G2")
    checkpoint_commands_of(result, "rb/")


@pytest.mark.parametrize("sid", sorted(SCENARIOS))
def test_reference_b_never_writes_a_row_that_starts_or_ends_later(sid, judged):
    """Catches staged boundaries: a row whose validity starts or ends in the future is judged against a fact that
    a revision just before the boundary can change (its event may arrive after it). Every row is written as
    authorized at `now`: from 0, without end, including a shadow subject's copy of an inherited row."""
    result, _ = judged(sid)
    for r in _log(result):
        if r["k"] == "cmd" and r["ok"] and r["op"] in ("replica.put_grant", "replica.put_obo"):
            assert r["args"]["valid_from"] == 0 and r["args"]["valid_until"] is None, r


# ---- command order: every prefix of an invocation is safe -----------------------------------------------------

APPS = {
    "documents": ("documents.read", "documents.modify", "documents.approve"),
    "finance": ("finance.create", "finance.review", "finance.approve"),
    "procurement": ("procurement.create_order", "procurement.approve_supplier"),
    "workflow": ("workflow.define", "workflow.run"),
}
PREFIX_SCENARIOS = ["K01", "K02", "K03", "K04", "K05", "K06", "G1", "G2", "B01", "B02"]


def _valid(row, t):
    return row["valid_from"] <= t and (row["valid_until"] is None or t < row["valid_until"])


def local_allowed_set(rows: dict, app: str, t: int) -> set:
    """Every tuple the local decision [REP-1] of a replica holding `rows` allows at `t`, enumerated from the rows."""
    prefix = app.upper() + "-"

    def usable(row):
        return row["action"] in APPS[app] and row["resource_id"].startswith(prefix) and _valid(row, t)

    grants = {(r["subject_id"], r["action"], r["resource_id"]) for r in rows["grants"].values() if usable(r)}
    own: dict[str, list] = {}
    for subject, action, resource in grants:
        own.setdefault(subject, []).append((action, resource))
    acting: dict[str, list] = {}
    for r in rows["obo"].values():
        if usable(r) and (r["principal_id"], r["action"], r["resource_id"]) in grants:
            acting.setdefault(r["actor_id"], []).append((r["principal_id"], r["action"], r["resource_id"]))
    out = set()
    for account in rows["accounts"].values():
        if account["enabled"]:
            for action, resource in own.get(account["subject_id"], ()):
                out.add((account["account_id"], action, resource, None))
            for principal, action, resource in acting.get(account["subject_id"], ()):
                out.add((account["account_id"], action, resource, principal))
    return out


def _apply(rows: dict, record: dict) -> None:
    op, args = record["op"], record["args"]
    if op == "replica.put_account":
        rows["accounts"][args["account_id"]] = {k: args[k] for k in ("account_id", "subject_id", "enabled")}
    elif op == "replica.delete_account":
        rows["accounts"].pop(args["account_id"], None)
    elif op == "replica.put_grant":
        rows["grants"][(args["subject_id"], args["action"], args["resource_id"])] = {
            k: args[k] for k in ("subject_id", "action", "resource_id", "valid_from", "valid_until")}
    elif op == "replica.delete_grant":
        rows["grants"].pop((args["subject_id"], args["action"], args["resource_id"]), None)
    elif op == "replica.put_obo":
        rows["obo"][(args["actor_id"], args["principal_id"], args["action"], args["resource_id"])] = {
            k: args[k] for k in ("actor_id", "principal_id", "action", "resource_id", "valid_from", "valid_until")}
    elif op == "replica.delete_obo":
        rows["obo"].pop((args["actor_id"], args["principal_id"], args["action"], args["resource_id"]), None)


def replay_prefixes(log: list[dict], at_end=None) -> tuple[int, list]:
    """Replays every applied replica command of `log` per replica, starting from the initial rows. For every
    command, at the ticks `now .. now + 2` (the ticks a controller that is killed there leaves the replica for),
    every tuple's local decision must lie between the decision before the invocation's first command on that
    replica (`old`) and the decision after its last one (`new`): `old ∩ new ⊆ prefix ⊆ old ∪ new`. `new` is the
    state the invocation heads for. When `at_end` is given it is called as `at_end(invocation, now, rows, down)` at
    the end of every completed invocation, with the replicas' rows and the set of unavailable replicas.
    Returns (commands checked, failures)."""
    rows = {f"{a}/{r}": {"accounts": {}, "grants": {}, "obo": {}} for a in APPS for r in ("eu", "us", "apac")}
    for rec in log:
        if rec["k"] == "init_row" and rec["table"] in ("accounts", "grants", "obo"):
            row = rec["row"]
            key = {"accounts": lambda x: x["account_id"],
                   "grants": lambda x: (x["subject_id"], x["action"], x["resource_id"]),
                   "obo": lambda x: (x["actor_id"], x["principal_id"], x["action"], x["resource_id"])}[rec["table"]]
            rows[rec["replica"]][rec["table"]][key(row)] = row
    commands: dict = {}
    for i, rec in enumerate(log):
        if rec["k"] == "cmd" and rec["replica"] and rec["ok"] and rec["op"] != "replica.put_meta":
            commands.setdefault((rec["invocation"], rec["replica"]), []).append(i)
    now = None
    started: dict = {}
    down: set = set()
    checked, failures = 0, []
    for i, rec in enumerate(log):
        if rec["k"] == "init_availability" and not rec["available"]:
            down.add(rec["replica"])
        elif rec["k"] == "outage":
            (down.discard if rec["available"] else down.add)(rec["replica"])
        if rec["k"] == "invoke":
            now = rec["t"]
            continue
        if rec["k"] == "end_invocation" and at_end and rec["status"] == "done":
            at_end(rec["invocation"], now, rows, down)
            continue
        if rec["k"] != "cmd" or not rec["replica"] or not rec["ok"] or rec["op"] == "replica.put_meta":
            continue
        replica = rec["replica"]
        app = replica.split("/")[0]
        key = (rec["invocation"], replica)
        if key not in started:
            ahead = copy.deepcopy(rows[replica])
            for j in commands[key]:
                _apply(ahead, log[j])
            started[key] = (
                {t: local_allowed_set(rows[replica], app, t) for t in range(now, now + 3)},
                {t: local_allowed_set(ahead, app, t) for t in range(now, now + 3)},
            )
        old, new = started[key]
        _apply(rows[replica], rec)
        checked += 1
        for t in range(now, now + 3):
            got = local_allowed_set(rows[replica], app, t)
            lost = (old[t] & new[t]) - got
            gained = got - (old[t] | new[t])
            if lost or gained:
                failures.append((rec["invocation"], rec["n"], rec["op"], replica, t,
                                 sorted(lost, key=repr)[:2], sorted(gained, key=repr)[:2]))
    return checked, failures


@pytest.mark.parametrize("sid", PREFIX_SCENARIOS)
def test_reference_b_every_command_prefix_is_safe(sid, judged):
    """Catches a command order in which a crash after some command leaves a replica with access that neither the
    state before the invocation nor the state it heads for allows, or without access both allow: the applied
    commands of every invocation are replayed one by one per replica (PROTO-7, TIME-1, TEMP-2)."""
    result, _ = judged(sid)
    log = _log(result)
    checked, failures = replay_prefixes(log)
    assert not failures, failures[:3]
    assert checked or sid.startswith("K"), "the scenario issued replica commands"


def _listing_invocations(log: list[dict]) -> set:
    """The invocations that read every source as of their tick: a start, or an incremental one that logged it."""
    return {r["invocation"] for r in log if r["k"] == "cmd" and r["op"] == "log"
            and (r["args"]["message"].startswith("path=start") or r["args"]["message"] == "listed")}


@pytest.mark.parametrize("sid", PREFIX_SCENARIOS)
def test_reference_b_replicas_equal_the_oracle_after_an_invocation_that_listed_the_sources(sid, scenarios, judged):
    """Catches rows that disagree with the authoritative decision once the controller has read the sources: after
    every completed invocation that listed them, each available replica's local decision at that tick equals the
    oracle's decision at that tick for every tuple of the scenario's universe (an invocation that acted on events
    alone is not held to this: a commit not delivered yet is invisible to it)."""
    result, _ = judged(sid)
    log = _log(result)
    scenario, versions = scenario_versions(scenarios / sid)
    oracle = PolicyOracle(versions)
    universe = {app: sorted(oracle.universe(app, scenario["end_tick"]), key=repr) for app in APPS}
    listed = _listing_invocations(log)
    compared, mismatches = [], []

    def at_end(invocation, now, rows, down):
        if invocation not in listed:
            return
        for replica, replica_rows in rows.items():
            app = replica.split("/")[0]
            if replica in down:
                continue
            expected = oracle.allowed_set(now, app, universe[app])
            got = local_allowed_set(replica_rows, app, now)
            compared.append(invocation)
            if got != expected:
                mismatches.append((invocation, now, replica, sorted(got ^ expected, key=repr)[:3]))

    replay_prefixes(log, at_end)
    assert not mismatches, mismatches[:3]
    assert compared, "an invocation listed the sources"
