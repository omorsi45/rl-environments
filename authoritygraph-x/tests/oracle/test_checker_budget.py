"""The checker's time budget on a medium world: 12 replicas, 48 accounts, 54 resources, 360 ticks,
400 commits, 3000 commands, 1000 requests, judged with the real policy oracle and business model."""

from __future__ import annotations

import random
import time

from independent_oracle.business_model import BusinessModel
from independent_oracle.history_checker import check_log
from independent_oracle.policy_model import PolicyOracle
from tests.oracle.fixtures import CATALOG, MEDIUM_APPS, MEDIUM_END, MEDIUM_START, medium_world
from tests.oracle.synthetic_logs import LogBuilder

REGIONS = ("eu", "us", "apac")
COMMANDS, REQUESTS = 3000, 1000
BUDGET_SECONDS = 60


def build_medium_log(path):
    """A recompute-style controller over the medium world: rows follow the oracle at every commit
    tick (a few updates are skipped, so some tuples drift), padded with `applied_seq` writes."""
    w = medium_world()
    oracle = PolicyOracle(w.versions)
    b = LogBuilder(MEDIUM_START, MEDIUM_END)
    b.add_world(w)
    rng = random.Random("medium-log")
    subject_of = {v["record_id"]: v["body"]["subject_id"] for v in w.versions if v["source"] == "accounts"}
    current: dict[str, dict[str, set]] = {}  # replica -> kind -> set of row keys
    universes = {app: oracle.universe(app, MEDIUM_END) for app in MEDIUM_APPS}
    ticks = sorted({v["committed_at"] for v in w.versions if v["committed_at"] >= MEDIUM_START})
    count = 0

    def desired(app, t):
        accounts, grants, obos = set(), set(), set()
        for q in oracle.allowed_set(t, app, universes[app]):
            account, action, resource, obo = q
            s = subject_of[account]
            accounts.add(account)
            if obo is None:
                grants.add((s, action, resource))
            else:
                obos.add((s, obo, action, resource))
                grants.add((obo, action, resource))
        return accounts, grants, obos

    start = {app: desired(app, MEDIUM_START) for app in MEDIUM_APPS}
    for app in MEDIUM_APPS:
        for region in REGIONS:
            r = f"{app}/{region}"
            accounts, grants, obos = start[app]
            current[r] = {"accounts": set(accounts), "grants": set(grants), "obo": set(obos)}
            for a in accounts:
                b.init_account(r, a, subject_of[a])
            for g in grants:
                b.init_grant(r, *g)
            for o in obos:
                b.init_obo(r, *o)
    for t in ticks:
        for app in MEDIUM_APPS:
            accounts, grants, obos = desired(app, t)
            for region in REGIONS:
                r = f"{app}/{region}"
                have = current[r]
                for a in sorted(accounts - have["accounts"]):
                    b.put_account(t, r, a, subject_of[a])
                    count += 1
                for g in sorted(grants - have["grants"]):
                    if rng.random() < 0.03:
                        continue  # a missed update
                    b.put_grant(t, r, *g)
                    count += 1
                    have["grants"].add(g)
                for g in sorted(have["grants"] - grants):
                    if rng.random() < 0.03:
                        continue  # a stale row
                    b.delete_grant(t, r, *g)
                    count += 1
                    have["grants"].discard(g)
                for o in sorted(obos - have["obo"]):
                    b.put_obo(t, r, *o)
                    count += 1
                    have["obo"].add(o)
                for o in sorted(have["obo"] - obos):
                    b.delete_obo(t, r, *o)
                    count += 1
                    have["obo"].discard(o)
                have["accounts"] |= accounts
    assert count <= COMMANDS, count
    replicas = sorted(current)
    while count < COMMANDS:  # the controller's applied_seq acknowledgements
        t = rng.choice(ticks)
        b.command(t, "replica.put_meta", rng.choice(replicas), key="applied_seq", value=str(count))
        count += 1
    model = BusinessModel(w.versions, [])
    accounts = sorted(subject_of)
    resources = {app: [v["record_id"] for v in w.versions if v["source"] == "resources" and v["record_id"].startswith(app.upper())] for app in MEDIUM_APPS}
    rids = {}
    for i in range(REQUESTS):
        t = rng.randint(MEDIUM_START, MEDIUM_END - 1)
        rids[i] = t
    for n, (i, t) in enumerate(sorted(rids.items(), key=lambda kv: (kv[1], kv[0]))):
        action = rng.choice([a for acts in CATALOG.values() for a in acts])
        app = action.split(".")[0]
        params = {"record": f"FR-{rng.randint(1, 40)}", "order": f"O-{n}", "supplier": f"SUP-{rng.randint(1, 5)}"}
        req = {"t": t, "rid": f"R-{n:06d}", "region": rng.choice(REGIONS), "account": rng.choice(accounts),
               "action": action, "resource": rng.choice(resources[app]), "on_behalf_of": None,
               "params": params, "origin": "workload"}
        if not oracle.allowed(t, req["account"], action, req["resource"], None):
            outcome = "denied"
        else:
            outcome = "rejected" if model.rejects(req) else "allowed"
        req["outcome"] = outcome
        model.observe(req)
        b.request(t, req["rid"], req["region"], req["account"], action, req["resource"], None, params, "workload", outcome)
    return b.write(path), w


def test_checker_budget(tmp_path):
    path, w = build_medium_log(tmp_path / "observation.jsonl")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert sum('"k":"cmd"' in line for line in lines) >= COMMANDS
    assert sum('"k":"request"' in line for line in lines) == REQUESTS
    begun = time.perf_counter()
    result = check_log(
        path,
        lambda versions: PolicyOracle(versions),
        lambda versions, init: BusinessModel(versions, init),
    )
    elapsed = time.perf_counter() - begun
    print(f"check_log on the medium world: {elapsed:.1f} s, {sum(map(len, result.discrepancies.values()))} intervals")
    assert elapsed < BUDGET_SECONDS
    assert result.requests_checked > 500
    assert result.discrepancies  # the skipped updates drift, so the walk really tracked tuples
