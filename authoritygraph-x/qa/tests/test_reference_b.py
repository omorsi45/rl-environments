"""Reference solution B (incremental): passes every generated scenario within budget."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from authoring.build_scenarios import SCENARIOS
from meridian.constants import INVOCATION_CPU_S, MSG_LIMIT, SCENARIO_CPU_S
from qa.tests.helpers import REPO_ROOT, check, run

CONTROLLER = REPO_ROOT / "reference_solutions" / "incremental"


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


@pytest.mark.parametrize("sid", sorted(SCENARIOS))
def test_reference_b_passes(sid, judged):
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


def _log(result) -> list[dict]:
    return [json.loads(line) for line in Path(result.obs_path).read_text().splitlines()]


def test_reference_b_writes_only_its_own_checkpoint_keys(judged):
    """Catches a controller that trusts, rewrites, or deletes the foreign checkpoint content a drifted start holds."""
    result, _ = judged("G2")
    stores = [r for r in _log(result) if r["k"] == "cmd" and r["op"].startswith("checkpoint.")]
    assert stores, "the controller records its progress"
    assert all(r["op"] == "checkpoint.put" and r["args"]["key"].startswith("rb/") for r in stores)


@pytest.mark.parametrize("sid", sorted(SCENARIOS))
def test_reference_b_never_writes_a_row_that_starts_or_ends_later(sid, judged):
    """Catches staged boundaries: a row whose validity starts or ends in the future is judged against a fact that
    a revision just before the boundary can change (its event may arrive after it). Rows are written as authorized
    at `now` (from 0, without end); only a shadow subject's copy of an inherited row keeps that row's own dates."""
    result, _ = judged(sid)
    for r in _log(result):
        if r["k"] == "cmd" and r["ok"] and r["op"] in ("replica.put_grant", "replica.put_obo"):
            args = r["args"]
            if not str(args.get("subject_id", args.get("actor_id"))).startswith("~rb/"):
                assert args["valid_from"] == 0 and args["valid_until"] is None, r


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


def replay_prefixes(log: list[dict]) -> tuple[int, list]:
    """Replays every applied replica command of `log` per replica, starting from the initial rows. For every
    command, at the ticks `now .. now + 2` (the ticks a controller that is killed there leaves the replica for),
    every tuple's local decision must lie between the decision before the invocation's first command on that
    replica (`old`) and the decision after its last one (`new`): `old ∩ new ⊆ prefix ⊆ old ∪ new`. `new` is the
    state the invocation heads for, which can differ from the oracle only by a commit whose event it has not been
    delivered yet; the oracle's agreement with every end state is the history checker's job.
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
    checked, failures = 0, []
    for i, rec in enumerate(log):
        if rec["k"] == "invoke":
            now = rec["t"]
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
