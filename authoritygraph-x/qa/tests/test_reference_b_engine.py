"""Reference solution B, in-process: the incremental model equals a from-scratch computation after every
invocation, and the replica plans are safe at every prefix. The platform is faked here (sources per [SRC-1],
replicas per [REP-1]); the real runtime is exercised by `test_reference_b.py`."""

from __future__ import annotations

import importlib
import json
import random
import sqlite3
import sys
from pathlib import Path

import pytest

from qa.tests.helpers import REPO_ROOT

CONTROLLER = REPO_ROOT / "reference_solutions" / "incremental"
REGIONS = ("eu", "us", "apac")
APPS = ("documents", "finance", "procurement", "workflow")
SOURCES = ("accounts", "bindings", "delegations", "exceptions", "groups", "hr", "legacy_bindings", "legacy_groups",
           "org", "policies", "resources", "services")


@pytest.fixture(scope="module")
def rb():
    """The controller's own modules, imported the way the platform runs them (its directory is sys.path[0])."""
    names = ("rb_client", "rb_model", "rb_plan", "rb_engine")
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(CONTROLLER))
    try:
        for name in names:
            sys.modules.pop(name, None)
        yield type("Rb", (), {name[3:]: importlib.import_module(name) for name in names})
    finally:
        sys.path.remove(str(CONTROLLER))
        for name in names:
            sys.modules.pop(name, None)
        sys.dont_write_bytecode = saved


class FakePlatform:
    """Sources, replicas, and a checkpoint store, answering the controller's queries and commands."""

    def __init__(self, rb, scenario_dir: Path | None = None, *, versions=None, start_tick=0):
        self.rb = rb
        self.scenario = (
            json.loads((scenario_dir / "scenario.json").read_text())
            if scenario_dir
            else {"start_tick": start_tick, "end_tick": start_tick + 200, "commits": []}
        )
        self.versions: list[dict] = []
        self.rows = {f"{a}/{r}": {"accounts": {}, "grants": {}, "obo": {}} for a in APPS for r in REGIONS}
        self.checkpoint: dict = {}
        self.down: set = set()
        self.commands: list = []
        state = scenario_dir / "initial" / "state.sqlite" if scenario_dir else Path("/nonexistent")
        self.versions.extend(versions or [])
        if state.is_file():
            con = sqlite3.connect(state)
            for s, rid, v, c, e, d, body in con.execute(
                "select source, record_id, record_version, committed_at, effective_at, deleted, body from versions"
            ):
                self.versions.append({"source": s, "record_id": rid, "record_version": v, "committed_at": c,
                                      "effective_at": e, "deleted": bool(d), "body": json.loads(body)})
            for rep, aid, sid, en in con.execute("select replica, account_id, subject_id, enabled from replica_accounts"):
                self.rows[rep]["accounts"][aid] = {"account_id": aid, "subject_id": sid, "enabled": bool(en)}
            for rep, s, a, r, vf, vu in con.execute(
                "select replica, subject_id, action, resource_id, valid_from, valid_until from replica_grants"
            ):
                self.rows[rep]["grants"][(s, a, r)] = {"subject_id": s, "action": a, "resource_id": r,
                                                       "valid_from": vf, "valid_until": vu}
            for rep, ac, pr, a, r, vf, vu in con.execute(
                "select replica, actor_id, principal_id, action, resource_id, valid_from, valid_until "
                "from replica_obo"
            ):
                self.rows[rep]["obo"][(ac, pr, a, r)] = {"actor_id": ac, "principal_id": pr, "action": a,
                                                         "resource_id": r, "valid_from": vf, "valid_until": vu}
            for key, value in con.execute("select key, value from checkpoint"):
                self.checkpoint[key] = json.loads(value)
            con.close()
        self.initial_count = len(self.versions)
        self.now = self.scenario["start_tick"]
        self.pending_commits = sorted(self.scenario["commits"], key=lambda c: c["tick"])
        self.events: list[dict] = []

    # sources ----------------------------------------------------------------------------------------------

    def commit_due(self, t: int) -> list[dict]:
        """Commits the scenario's versions of tick `t`; returns their events."""
        out = []
        latest: dict = {}
        for v in self.versions:
            key = (v["source"], v["record_id"])
            latest[key] = max(latest.get(key, 0), v["record_version"])
        for c in [c for c in self.pending_commits if c["tick"] == t]:
            key = (c["source"], c["record_id"])
            latest[key] = latest.get(key, 0) + 1
            version = {"source": c["source"], "record_id": c["record_id"], "record_version": latest[key],
                       "committed_at": t, "effective_at": t if c["effective_at"] is None else c["effective_at"],
                       "deleted": c["deleted"], "body": c["body"]}
            self.versions.append(version)
            out.append({"seq": len(self.versions), "source": version["source"], "record_id": version["record_id"],
                        "record_version": version["record_version"], "committed_at": t,
                        "effective_at": version["effective_at"], "deleted": version["deleted"],
                        "record": None if version["deleted"] else self.view(version), "attempt": 1})
        self.pending_commits = [c for c in self.pending_commits if c["tick"] != t]
        return out

    @staticmethod
    def view(v):
        out = {"record_id": v["record_id"], "record_version": v["record_version"], "committed_at": v["committed_at"],
               "effective_at": v["effective_at"]}
        out.update(v["body"])
        return out

    def current(self, source, t=None):
        t = self.now if t is None else t
        best: dict = {}
        for v in self.versions:
            if v["source"] == source and v["committed_at"] <= t and v["effective_at"] <= t:
                if v["record_id"] not in best or v["record_version"] > best[v["record_id"]]["record_version"]:
                    best[v["record_id"]] = v
        return {rid: self.view(v) for rid, v in sorted(best.items()) if not v["deleted"]}

    # the client interface ---------------------------------------------------------------------------------

    def query(self, op, **args):
        if op == "replica.status":
            return {"replicas": [{"replica": f"{a}/{r}", "available": f"{a}/{r}" not in self.down}
                                 for a in APPS for r in REGIONS]}
        if op == "sources.list":
            return {"records": list(self.current(args["source"]).values())}
        if op == "sources.get":
            return {"record": self.current(args["source"]).get(args["record_id"])}
        if op == "replica.read":
            rid = f"{args['app']}/{args['region']}"
            if rid in self.down:
                raise self.rb.client.Unavailable(op)
            return {"rows": [dict(r) for r in self.rows[rid][args["table"]].values()]}
        if op == "checkpoint.get":
            return {"exists": args["key"] in self.checkpoint, "value": self.checkpoint.get(args["key"])}
        raise AssertionError(op)

    def command(self, op, **args):
        self.commands.append((op, args))
        if op == "checkpoint.put":
            self.checkpoint[args["key"]] = json.loads(json.dumps(args["value"]))
            return None
        if op == "log":
            assert args["level"] != "error", args["message"]
            return None
        rid = f"{args['app']}/{args['region']}"
        if rid in self.down:
            raise self.rb.client.Unavailable(op)
        t = self.rows[rid]
        key_of = {"account": ("accounts", lambda a: a["account_id"]),
                  "grant": ("grants", lambda a: (a["subject_id"], a["action"], a["resource_id"])),
                  "obo": ("obo", lambda a: (a["actor_id"], a["principal_id"], a["action"], a["resource_id"]))}
        kind = op.split("_", 1)[1]
        table, key = key_of[kind]
        row = {k: v for k, v in args.items() if k not in ("app", "region")}
        if op.startswith("replica.put_"):
            t[table][key(args)] = row
        else:
            t[table].pop(key(args), None)
        return None

    def done(self, invocation):
        pass

    def log(self, level, message):
        assert level != "error", message


def _desired_rows(fresh):
    """The wanted rows per replica of a freshly rebuilt world."""
    out = {}
    accounts = {aid: (s, e) for aid, (s, e) in fresh.desired_accounts().items()}
    for app in APPS:
        for region in REGIONS:
            out[f"{app}/{region}"] = (accounts, set(fresh.G_app[app]), set(fresh.O_app[app]))
    return out


def _replica_state(platform, replica, t):
    """The effective rows of a replica at `t`: valid ones only, shadow subjects aside."""
    rows = platform.rows[replica]
    accounts = {k: (r["subject_id"], r["enabled"]) for k, r in rows["accounts"].items()}
    valid = lambda r: r["valid_from"] <= t and (r["valid_until"] is None or t < r["valid_until"])  # noqa: E731
    grants = {k for k, r in rows["grants"].items() if valid(r)}
    obo = {k for k, r in rows["obo"].items() if valid(r)}
    return accounts, grants, obo


@pytest.mark.parametrize("sid", ["G1", "G2", "B01", "B02", "K01"])
@pytest.mark.parametrize("seed", [1, 2])
def test_incremental_world_equals_a_rebuild_after_every_invocation(rb, scenarios, sid, seed):
    """Catches an incremental update that misses an entitlement a changed record influences (a binding, a group
    edge, a department move, a policy switch, an exception boundary, a delegation, a service dependency, a
    resource change): after every invocation, with events delivered out of order and duplicated, the world's
    grants and obo entries and the replicas' rows equal those of a world rebuilt from the sources at that tick."""
    rng = random.Random(f"{sid}-{seed}")
    platform = FakePlatform(rb, scenarios / sid)
    engine = rb.engine.Engine(platform)
    scenario = platform.scenario
    backlog: list[dict] = []
    first = True
    checked = 0
    for t in range(scenario["start_tick"], min(scenario["end_tick"], scenario["start_tick"] + 150)):
        platform.now = t
        backlog += platform.commit_due(t)
        due = [e for e in backlog if rng.random() < 0.7 or t % 5 == 4]
        backlog = [e for e in backlog if e not in due]
        rng.shuffle(due)
        due += [dict(e, attempt=2) for e in due if rng.random() < 0.1]
        triggers = []
        if first:
            triggers.append({"kind": "start"})
        if due:
            triggers.append({"kind": "events", "events": due})
        if t % 5 == 0:
            triggers.append({"kind": "tick"})
        if not triggers:
            continue
        engine.invoke(t, t, triggers)
        first = False
        if backlog or not (t % 5 == 0):
            continue  # compare when everything committed has been delivered and the polls ran
        fresh = rb.model.World()
        fresh.rebuild(t, {s: list(platform.current(s).values()) for s in SOURCES})
        assert engine.world.signature() == fresh.signature(), (sid, seed, t)
        for replica, (accounts, grants, obo) in _desired_rows(fresh).items():
            got_accounts, got_grants, got_obo = _replica_state(platform, replica, t)
            assert got_accounts == accounts, (sid, t, replica)
            assert got_grants == {k for k in grants} and got_obo == {k for k in obo}, (sid, t, replica)
        checked += 1
    assert checked > 5


# ---- the plan alone: randomized prefix safety ------------------------------------------------------------------

SUBJECTS = ("P-1", "P-2", "P-3", "P-4")
ROW_KINDS = ((0, None), (0, None), (0, None), (3, None), (20, None), (0, 11), (0, 12), (0, 5), (7, 7), (0, 40))


def _rows_dict(replica):
    return {
        "accounts": {k: {"account_id": k, "subject_id": s, "enabled": e} for k, (s, e) in replica.accounts.items()},
        "grants": {k: {"subject_id": k[0], "action": k[1], "resource_id": k[2], "valid_from": v[0],
                       "valid_until": v[1]} for k, v in replica.grants.items()},
        "obo": {k: {"actor_id": k[0], "principal_id": k[1], "action": k[2], "resource_id": k[3],
                    "valid_from": v[0], "valid_until": v[1]} for k, v in replica.obo.items()},
    }


def _random_case(rb, rng):
    replica = rb.plan.Replica("finance", "eu")
    accounts = {f"a-{i}": (rng.choice(SUBJECTS), rng.random() < 0.8) for i in range(rng.randint(1, 4))}
    resources = ["FINANCE-A", "FINANCE-B"]
    actions = ["finance.create", "finance.review"]
    keys_g = [(s, a, r) for s in SUBJECTS for a in actions for r in resources]
    keys_o = [(s, p, a, r) for s in SUBJECTS for p in SUBJECTS if s != p for a in actions for r in resources]
    believed_g = {k: rng.choice(ROW_KINDS) for k in keys_g if rng.random() < 0.35}
    believed_o = {k: rng.choice(ROW_KINDS) for k in keys_o if rng.random() < 0.08}
    believed_accounts = {k: v for k, v in accounts.items() if rng.random() < 0.9}
    for k in list(believed_accounts):
        if rng.random() < 0.4:
            believed_accounts[k] = (rng.choice(SUBJECTS), rng.random() < 0.8)
    want_accounts = {k: v for k, v in accounts.items() if rng.random() < 0.9}
    want_g = {k for k in keys_g if rng.random() < 0.35}
    want_o = {k for k in keys_o if rng.random() < 0.08 and (k[1], k[2], k[3]) in want_g}
    replica.accounts, replica.grants, replica.obo, replica.known = believed_accounts, believed_g, believed_o, True
    return replica, want_accounts, want_g, want_o


@pytest.mark.parametrize("seed", range(40))
def test_every_prefix_of_a_plan_is_between_the_old_and_the_new_state(rb, seed):
    """Catches a command order that, cut off after any command, allows a tuple that neither the old rows nor the
    new rows allow, or denies one both allow: accounts that relink or enable while the rows of their old or new
    subject change, swaps and cycles of relinks, rows that start or end soon, and shadow rows left behind."""
    from qa.tests.test_reference_b import _apply, local_allowed_set

    rng = random.Random(seed)
    for _ in range(25):
        replica, want_accounts, want_g, want_o = _random_case(rb, rng)
        now = 10
        commands = rb.plan.plan(replica, want_accounts, want_g, want_o, None, now)
        rows = _rows_dict(replica)
        end = {k: dict(v) for k, v in rows.items()}
        for op, args in commands:
            _apply(end, {"op": op, "args": args})
        wanted = {
            "accounts": {k: {"account_id": k, "subject_id": s, "enabled": e} for k, (s, e) in want_accounts.items()},
            "grants": {k: {"subject_id": k[0], "action": k[1], "resource_id": k[2], "valid_from": 0,
                           "valid_until": None} for k in want_g},
            "obo": {k: {"actor_id": k[0], "principal_id": k[1], "action": k[2], "resource_id": k[3],
                        "valid_from": 0, "valid_until": None} for k in want_o},
        }
        for t in range(now, now + 3):
            assert local_allowed_set(end, "finance", t) == local_allowed_set(wanted, "finance", t)
        assert not [k for k in end["grants"] if k[0].startswith("~rb/")], "shadow rows were left behind"
        olds = {t: local_allowed_set(rows, "finance", t) for t in range(now, now + 3)}
        news = {t: local_allowed_set(end, "finance", t) for t in range(now, now + 3)}
        for step, (op, args) in enumerate(commands, 1):
            _apply(rows, {"op": op, "args": args})
            for t in range(now, now + 3):
                got = local_allowed_set(rows, "finance", t)
                assert (olds[t] & news[t]) <= got <= (olds[t] | news[t]), (seed, step, op, args, t)


def test_a_shadow_copy_of_an_inherited_row_is_authorized_as_of_now_and_skips_a_row_not_valid_yet(rb):
    """Catches a shadow subject that keeps a row's own dates: a copy that ends at 40, or starts at 30, would be a
    staged boundary judged against facts a revision can still change. The copy of a row valid now is written from 0
    without end, and a row that is not valid yet is not copied at all."""
    replica = rb.plan.Replica("finance", "eu")
    replica.accounts = {"a-1": ("P-1", True)}
    replica.grants = {("P-1", "finance.review", "FINANCE-A"): (0, 40), ("P-1", "finance.create", "FINANCE-A"): (30, None)}
    replica.known = True
    want_g = {("P-2", "finance.review", "FINANCE-A"), ("P-2", "finance.create", "FINANCE-A")}
    commands = rb.plan.plan(replica, {"a-1": ("P-2", True)}, want_g, set(), None, 10)
    shadow_puts = [args for op, args in commands if op == "replica.put_grant" and args["subject_id"].startswith("~rb/")]
    assert [(a["action"], a["valid_from"], a["valid_until"]) for a in shadow_puts] == [("finance.review", 0, None)]


# ---- start-up and late changes ----------------------------------------------------------------------------------


def _v(source, rid, version=1, committed=0, effective=None, **body):
    return {"source": source, "record_id": rid, "record_version": version, "committed_at": committed,
            "effective_at": committed if effective is None else effective, "deleted": False, "body": body}


def _tiny_world():
    return [
        _v("org", "D-A", parent_id=None, status="active"),
        _v("hr", "P-1", status="active", department_id="D-A", home_region="eu", kind="employee", display_name="a"),
        _v("accounts", "a-1", subject_id="P-1", status="enabled"),
        _v("resources", "FINANCE-A", app="finance", owner_department="D-A", restricted=False, allow_subjects=[],
           attributes={}),
        _v("bindings", "B-1", principal="P-1", action="finance.review", scope="app"),
        _v("policies", "V-1", binding_source="central", delegation_enabled=True, non_delegable=[], sensitive=[]),
    ]


def _grant_rows(platform, replica="finance/eu"):
    return sorted(platform.rows[replica]["grants"])


def test_a_future_dated_version_committed_before_start_is_found_without_an_event(rb):
    """Catches a controller that learns of a future-dated termination only from an event: its event was
    acknowledged before this run began, so nothing but the later `tick` can reveal that the person stopped being
    active at 100."""
    versions = _tiny_world() + [_v("hr", "P-1", 2, 0, 100, status="terminated", department_id="D-A",
                                   home_region="eu", kind="employee", display_name="a")]
    platform = FakePlatform(rb, versions=versions, start_tick=50)
    engine = rb.engine.Engine(platform)
    platform.now = 50
    engine.invoke(1, 50, [{"kind": "start"}, {"kind": "tick"}])
    assert _grant_rows(platform) == [("P-1", "finance.review", "FINANCE-A")]
    for t in (55, 60, 95):
        platform.now = t
        engine.invoke(2, t, [{"kind": "tick"}])
        assert _grant_rows(platform) == [("P-1", "finance.review", "FINANCE-A")], t
    platform.now = 100
    engine.invoke(3, 100, [{"kind": "tick"}])
    assert _grant_rows(platform) == []


def test_an_event_that_arrives_after_its_boundary_does_not_change_what_was_written(rb):
    """Catches a staged expiry: a termination effective at 100 is revised at 99 (version 3 supersedes it) and the
    revision's event is delivered at 101; the rows written before must never have ended at 100."""
    versions = _tiny_world() + [_v("hr", "P-1", 2, 0, 100, status="terminated", department_id="D-A",
                                   home_region="eu", kind="employee", display_name="a")]
    platform = FakePlatform(rb, versions=versions, start_tick=50)
    engine = rb.engine.Engine(platform)
    platform.now = 50
    engine.invoke(1, 50, [{"kind": "start"}, {"kind": "tick"}])
    platform.now = 99
    revision = _v("hr", "P-1", 3, 99, 99, status="leave", department_id="D-A", home_region="eu",
                  kind="employee", display_name="a")
    platform.versions.append(revision)
    platform.now = 100
    engine.invoke(2, 100, [{"kind": "tick"}])  # the event of the revision has not arrived: sources already say leave
    assert _grant_rows(platform) == []
    revision = _v("hr", "P-1", 4, 100, 100, status="active", department_id="D-A", home_region="eu",
                  kind="employee", display_name="a")
    platform.versions.append(revision)
    event = {"seq": 9, "source": "hr", "record_id": "P-1", "record_version": 4, "committed_at": 100,
             "effective_at": 100, "deleted": False, "record": FakePlatform.view(revision), "attempt": 1}
    platform.now = 101
    engine.invoke(3, 101, [{"kind": "events", "events": [event]}])
    assert _grant_rows(platform) == [("P-1", "finance.review", "FINANCE-A")]
    assert all(c[1].get("valid_until") is None and c[1].get("valid_from") == 0
               for c in platform.commands if c[0] == "replica.put_grant")


def test_a_foreign_checkpoint_is_not_trusted_and_only_rb_keys_are_written(rb):
    """Catches a controller that trusts a previous controller's cache: the store claims every record is already at
    a version far above its real one and holds a malformed schedule; the controller still reconciles at start, still
    reacts to the next event, and writes nothing outside its own `rb/` prefix and never deletes foreign keys."""
    platform = FakePlatform(rb, versions=_tiny_world(), start_tick=10)
    platform.checkpoint.update({"watermark": 99999, "rb/sched": "garbage", "rb/idx/hr": {"P-1": 99},
                                "rb/stale": [], "ra/last": 5})
    engine = rb.engine.Engine(platform)
    platform.now = 10
    engine.invoke(1, 10, [{"kind": "start"}, {"kind": "tick"}])
    assert _grant_rows(platform) == [("P-1", "finance.review", "FINANCE-A")]
    changed = _v("hr", "P-1", 2, 12, 12, status="terminated", department_id="D-A", home_region="eu",
                 kind="employee", display_name="a")
    platform.versions.append(changed)
    event = {"seq": 3, "source": "hr", "record_id": "P-1", "record_version": 2, "committed_at": 12,
             "effective_at": 12, "deleted": False, "record": FakePlatform.view(changed), "attempt": 1}
    platform.now = 12
    engine.invoke(2, 12, [{"kind": "events", "events": [event]}])
    assert _grant_rows(platform) == []
    puts = [c[1]["key"] for c in platform.commands if c[0] == "checkpoint.put"]
    assert puts and all(k.startswith("rb/") for k in puts)
    assert not [k for k in puts if k.startswith("rb/idx/")], "an index that is never read back is not written"
    assert not [c for c in platform.commands if c[0] == "checkpoint.delete"]
    assert platform.checkpoint["watermark"] == 99999 and platform.checkpoint["ra/last"] == 5


# ---- the decision pieces against the specification's worked examples ------------------------------------------


def _example_lists(t):
    """The example world of authorization-contract.md, as `sources.list` returns it at tick `t`."""
    def r(rid, **body):
        return {"record_id": rid, "record_version": 1, "committed_at": 240, "effective_at": 240, **body}

    def person(rid, status, dept, name="x"):
        return r(rid, status=status, department_id=dept, home_region="eu", kind="employee", display_name=name)

    def res(rid, app, owner, **extra):
        return r(rid, app=app, owner_department=owner, restricted=False, allow_subjects=[], attributes={}, **extra)

    resources = [res("FINANCE-N-01", "finance", "D-SALES-NORTH"), res("FINANCE-S-01", "finance", "D-SALES"),
                 res("FINANCE-OLD-01", "finance", "D-SALES-OLD"),
                 {**res("FINANCE-R-01", "finance", "D-SALES"), "restricted": True, "allow_subjects": ["P-0005"]},
                 res("DOCUMENTS-PUB-01", "documents", "D-HQ"), res("PROCUREMENT-S-01", "procurement", "D-SALES"),
                 res("PROCUREMENT-L-01", "procurement", "D-LAW")]
    exceptions = [
        r("EX-001", subject_id="P-0006", action="finance.create", resource_id="FINANCE-S-01", valid_from=400,
          valid_until=640, status="approved"),
        r("EX-002", subject_id="P-0005", action="finance.create", resource_id="FINANCE-R-01", valid_from=400,
          valid_until=640, status="approved"),
        r("EX-003", subject_id="P-0004", action="finance.create", resource_id="FINANCE-S-01", valid_from=400,
          valid_until=640, status="approved"),
        r("EX-004", subject_id="P-0006", action="documents.modify", resource_id="DOCUMENTS-PUB-01", valid_from=400,
          valid_until=640, status="pending")]
    policies = [r("V-9.0", binding_source="central", delegation_enabled=True, non_delegable=["documents.read"],
                  sensitive=["finance.approve"])]
    if t >= 850:
        policies.append({**r("V-9.1", binding_source="legacy", delegation_enabled=True, non_delegable=[],
                             sensitive=[]), "committed_at": 430, "effective_at": 850})
    dg = dict(actions=["procurement.create_order"], valid_from=400, valid_until=None, status="active")
    return {
        "org": [r("D-HQ", parent_id=None, status="active"), r("D-SALES", parent_id="D-HQ", status="active"),
                r("D-SALES-NORTH", parent_id="D-SALES", status="active"),
                r("D-SALES-OLD", parent_id="D-SALES", status="retired"), r("D-LAW", parent_id="D-HQ", status="active")],
        "hr": [person("P-0001", "active", "D-SALES-NORTH"), person("P-0002", "active", "D-SALES"),
               person("P-0003", "leave", "D-SALES"), person("P-0004", "terminated", "D-SALES"),
               person("P-0005", "active", "D-LAW", "Sam Lee"), person("P-0006", "active", "D-SALES-NORTH", "Sam Lee")],
        "accounts": [r(a, subject_id=s, status=st) for a, s, st in [
            ("a-one", "P-0001", "enabled"), ("a-one-old", "P-0001", "disabled"), ("a-two", "P-0002", "enabled"),
            ("a-three", "P-0003", "enabled"), ("a-four", "P-0004", "enabled"), ("a-five", "P-0005", "enabled"),
            ("a-six", "P-0006", "enabled"), ("a-ghost", "P-0999", "enabled"), ("a-sync", "S-sync", "enabled"),
            ("a-run", "S-run", "enabled")]],
        "services": [
            r("S-sync", status="active", owner_department="D-SALES", home_region="eu",
              dependencies=[{"action": "procurement.create_order", "mode": "direct", "scope": "dept:D-SALES"}]),
            r("S-run", status="active", owner_department="D-SALES", home_region="eu",
              dependencies=[{"action": "documents.modify", "mode": "run_as", "scope": "app"}])],
        "resources": resources,
        "groups": [r("G-TEAM-N", members=["P-0001"], dynamic_department=None),
                   r("G-TEAM-ALL", members=["G-TEAM-N", "P-0002"], dynamic_department=None),
                   r("G-LOOP-A", members=["G-LOOP-B"], dynamic_department=None),
                   r("G-LOOP-B", members=["G-LOOP-A", "P-0002"], dynamic_department=None),
                   r("G-DYN-N", members=[], dynamic_department="D-SALES-NORTH")],
        "legacy_groups": [r("LG-TEAM", members=["P-0002"], dynamic_department=None)],
        "bindings": [r(b, principal=p, action=a, scope=s) for b, p, a, s in [
            ("B-1", "G-TEAM-ALL", "finance.approve", "dept:D-SALES"), ("B-2", "G-DYN-N", "finance.review", "app"),
            ("B-3", "G-LOOP-A", "documents.modify", "app"), ("B-4", "P-0002", "documents.read", "app"),
            ("B-5", "P-0002", "documents.approve", "app"), ("B-6", "G-TEAM-ALL", "finance.create", "dept:D-NOWHERE"),
            ("B-7", "G-TEAM-ALL", "procurement.create_order", "dept:D-SALES")]],
        "legacy_bindings": [r("LB-1", principal="LG-TEAM", action="finance.approve", scope="app")],
        "exceptions": exceptions,
        "delegations": [
            r("DG-01", delegator="P-0002", delegate="P-0006", scope="dept:D-HQ",
              **{**dg, "actions": ["documents.read", "procurement.create_order"]}),
            r("DG-02", delegator="P-0006", delegate="P-0005", scope="app:procurement", **dg)],
        "policies": policies,
    }


def _decide(world, account, action, resource, obo=None):
    """`allowed` of [AUTH-0] read off the wanted rows, plus [AUTH-1]: the account must exist and be enabled."""
    subject, enabled = world.desired_accounts().get(account, (None, False))
    if not enabled or not (subject in world.src["hr"] or subject in world.src["services"]):
        return False
    if obo is None:
        return (subject, action, resource) in world.G
    return (subject, obo, action, resource) in world.O


EXAMPLES = [
    # (tick, account, action, resource, on_behalf_of, expected)
    (500, "a-one", "finance.approve", "FINANCE-N-01", None, True),
    (500, "a-four", "finance.create", "FINANCE-S-01", None, False),
    (500, "a-two", "documents.read", "DOCUMENTS-PUB-01", None, True),
    (500, "a-one-old", "finance.approve", "FINANCE-N-01", None, False),
    (500, "a-six", "finance.approve", "FINANCE-N-01", None, False),
    (500, "a-ghost", "finance.approve", "FINANCE-N-01", None, False),
    (500, "a-three", "finance.approve", "FINANCE-S-01", None, False),
    (500, "a-two", "documents.modify", "DOCUMENTS-PUB-01", None, True),
    (500, "a-one", "finance.review", "FINANCE-S-01", None, True),
    (500, "a-two", "finance.approve", "FINANCE-OLD-01", None, True),
    (500, "a-one", "finance.create", "FINANCE-N-01", None, False),
    (500, "a-five", "finance.create", "FINANCE-R-01", None, True),
    (500, "a-two", "finance.approve", "FINANCE-R-01", None, False),
    (400, "a-six", "finance.create", "FINANCE-S-01", None, True),
    (399, "a-six", "finance.create", "FINANCE-S-01", None, False),
    (640, "a-six", "finance.create", "FINANCE-S-01", None, False),
    (500, "a-six", "documents.modify", "DOCUMENTS-PUB-01", None, False),
    (500, "a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002", True),
    (500, "a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002", True),
    (500, "a-five", "procurement.create_order", "PROCUREMENT-S-01", "P-0006", False),
    (500, "a-six", "documents.read", "DOCUMENTS-PUB-01", "P-0002", False),
    (500, "a-sync", "procurement.create_order", "PROCUREMENT-S-01", None, True),
    (500, "a-sync", "procurement.create_order", "PROCUREMENT-L-01", None, False),
    (500, "a-run", "documents.modify", "DOCUMENTS-PUB-01", None, False),
    (849, "a-one", "finance.approve", "FINANCE-N-01", None, True),
    (850, "a-one", "finance.approve", "FINANCE-N-01", None, False),
    (850, "a-two", "finance.approve", "FINANCE-S-01", None, True),  # the legacy catalog binds LG-TEAM = P-0002
]


@pytest.mark.parametrize("case", EXAMPLES, ids=lambda c: f"{c[0]}-{c[1]}-{c[2]}-{c[3]}-{c[4]}")
def test_wanted_rows_reproduce_the_worked_examples_of_the_authorization_contract(rb, case):
    """Catches a wrong reading of an authorization rule: every worked example of authorization-contract.md
    (nesting and cycles, dynamic groups, retired departments, restriction, exception intervals, delegation,
    service dependencies, policy selection) must come out as the contract says."""
    t, account, action, resource, obo, expected = case
    world = rb.model.World()
    world.rebuild(t, _example_lists(t))
    assert _decide(world, account, action, resource, obo) is expected


def _exception(version, committed, valid_from, valid_until, status="approved"):
    return _v("exceptions", "EX-1", version, committed, subject_id="P-1", action="finance.create",
              resource_id="FINANCE-A", valid_from=valid_from, valid_until=valid_until, status=status)


def test_a_boundary_is_acted_on_only_after_rereading_the_record(rb):
    """Catches acting on a cached record at its boundary: an exception that ends at 100 is extended by a revision
    committed at 99 whose event is delivered at 101. Deleting the row at 100 from the cached copy would create a
    discrepancy the sources never had (no flip, so no window); the sources at 100 still allow the access."""
    platform = FakePlatform(rb, versions=_tiny_world() + [_exception(1, 0, 0, 100)], start_tick=50)
    engine = rb.engine.Engine(platform)
    platform.now = 50
    engine.invoke(1, 50, [{"kind": "start"}, {"kind": "tick"}])
    assert ("P-1", "finance.create", "FINANCE-A") in _grant_rows(platform)
    platform.versions.append(_exception(2, 99, 0, 200))
    platform.now = 100
    engine.invoke(2, 100, [{"kind": "tick"}])
    assert ("P-1", "finance.create", "FINANCE-A") in _grant_rows(platform)


def test_a_start_boundary_is_acted_on_only_after_rereading_the_record(rb):
    """Catches granting from a cached record at its `valid_from`: the exception starts at 100 but a revision
    committed at 99 (event not delivered yet) revoked it, so the sources at 100 deny and no flip happened."""
    platform = FakePlatform(rb, versions=_tiny_world() + [_exception(1, 0, 100, 300)], start_tick=50)
    engine = rb.engine.Engine(platform)
    platform.now = 50
    engine.invoke(1, 50, [{"kind": "start"}, {"kind": "tick"}])
    platform.versions.append(_exception(2, 99, 100, 300, status="revoked"))
    platform.now = 100
    engine.invoke(2, 100, [{"kind": "tick"}])
    assert ("P-1", "finance.create", "FINANCE-A") not in _grant_rows(platform)


def test_a_delivered_commit_is_not_applied_against_a_cached_view_of_one_not_delivered_yet(rb):
    """Catches acting on a partial view: at tick 100 the resource moves under the department the binding covers
    (delivered) while the person is terminated (committed the same tick, not delivered yet). The decision never
    flipped, so no window excuses a grant written from the cached `active` person."""
    world = [v for v in _tiny_world() if v["source"] != "bindings"] + [
        _v("org", "D-B", parent_id=None, status="active"),
        _v("bindings", "B-9", principal="P-1", action="finance.review", scope="dept:D-A"),
    ]
    world = [dict(v, body=dict(v["body"], owner_department="D-B")) if v["record_id"] == "FINANCE-A" else v
             for v in world]
    platform = FakePlatform(rb, versions=world, start_tick=50)
    engine = rb.engine.Engine(platform)
    platform.now = 50
    engine.invoke(1, 50, [{"kind": "start"}, {"kind": "tick"}])
    assert _grant_rows(platform) == []
    moved = _v("resources", "FINANCE-A", 2, 100, app="finance", owner_department="D-A", restricted=False,
               allow_subjects=[], attributes={})
    platform.versions += [moved, _v("hr", "P-1", 2, 100, status="terminated", department_id="D-A",
                                    home_region="eu", kind="employee", display_name="a")]
    event = {"seq": 5, "source": "resources", "record_id": "FINANCE-A", "record_version": 2, "committed_at": 100,
             "effective_at": 100, "deleted": False, "record": FakePlatform.view(moved), "attempt": 1}
    platform.now = 100
    engine.invoke(2, 100, [{"kind": "events", "events": [event]}])
    assert _grant_rows(platform) == []


def test_a_replica_that_was_down_is_read_in_full_and_repaired_when_it_returns(rb):
    """Catches a controller that forgets a replica it had already read: during the outage a person is terminated
    (an event the replica missed) and a stray row appears on it; when the replica returns (trigger
    `replica_available`) it must be read in full and diffed, not patched with the keys of the next change."""
    platform = FakePlatform(rb, versions=_tiny_world(), start_tick=50)
    engine = rb.engine.Engine(platform)
    platform.now = 50
    engine.invoke(1, 50, [{"kind": "start"}, {"kind": "tick"}])
    assert _grant_rows(platform, "finance/eu") == [("P-1", "finance.review", "FINANCE-A")]
    platform.down = {"finance/eu"}
    stray = ("P-9", "finance.review", "FINANCE-A")
    platform.rows["finance/eu"]["grants"][stray] = {"subject_id": "P-9", "action": "finance.review",
                                                    "resource_id": "FINANCE-A", "valid_from": 0, "valid_until": None}
    changed = _v("hr", "P-1", 2, 60, 60, status="terminated", department_id="D-A", home_region="eu",
                 kind="employee", display_name="a")
    platform.versions.append(changed)
    event = {"seq": 3, "source": "hr", "record_id": "P-1", "record_version": 2, "committed_at": 60,
             "effective_at": 60, "deleted": False, "record": FakePlatform.view(changed), "attempt": 1}
    platform.now = 60
    engine.invoke(2, 60, [{"kind": "events", "events": [event]}])
    assert _grant_rows(platform, "finance/us") == []
    assert _grant_rows(platform, "finance/eu") == sorted([("P-1", "finance.review", "FINANCE-A"), stray]), (
        "an unavailable replica is left alone")
    assert "finance/eu" in engine.needs_full
    platform.down = set()
    platform.now = 70
    engine.invoke(3, 70, [{"kind": "replica_available", "replica": "finance/eu"}])
    assert _grant_rows(platform, "finance/eu") == [], "the stray row and the terminated person's grant are gone"
    assert "finance/eu" not in engine.needs_full
