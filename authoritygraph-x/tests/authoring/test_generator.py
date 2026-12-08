"""World and scenario generator: what every built scenario must satisfy, judged from the files it writes.

Each test targets one way the generator can go wrong and says which bug it catches.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from authoring import build_scenarios
from authoring.build_scenarios import PUBLIC, SCENARIOS
from authoring.generator import (
    Builder,
    PlacementError,
    initial_rows,
    initial_world,
    make_scenario,
    stored_versions,
)
from authoring.presets import ADVERSARIAL_KINDS, CHANGE_KINDS, PRESETS, detect_kinds, drift, foreign_checkpoint
from authoring.worlds import generate_world, nesting_depth
from independent_oracle.history_checker import RecordedOracle
from independent_oracle.history_checker.checker import versions_digest
from independent_oracle.policy_model import PolicyOracle
from meridian import scenario as scenario_io
from meridian import snapshot
from qa.tests.helpers import run_and_check
from tests.meridian.controllers import FIXTURES

ALL_IDS = tuple(SCENARIOS)
NOOP = FIXTURES / "noop"
APPS = ("documents", "finance", "procurement", "workflow")
REGIONS = ("eu", "us", "apac")


def load_json(scenarios: Path, sid: str) -> dict:
    return json.loads((scenarios / sid / "scenario.json").read_text(encoding="utf-8"))


def world_of(sid: str) -> list[dict]:
    spec = SCENARIOS[sid]
    return initial_world(spec.preset, spec.seed, spec.start)


def failure_events(data: dict) -> list[int]:
    """Crash ticks, outage starts, and outage ends, sorted (written here, not taken from the generator)."""
    return sorted(
        [c["tick"] for c in data["crashes"]] + [t for o in data["outages"] for t in (o["start"], o["end"])]
    )


# --- worlds ----------------------------------------------------------------------------------------------

ID_FORMATS = {
    "hr": r"P-\d{4}",
    "services": r"S-[a-z][a-z-]*",
    "accounts": r"a-[a-z0-9-]+",
    "org": r"D-[A-Z0-9]+(-[A-Z0-9]+)*",
    "groups": r"G-[A-Z0-9-]+",
    "legacy_groups": r"LG-[A-Z0-9-]+",
    "bindings": r"B-\d+",
    "legacy_bindings": r"LB-\d+",
    "policies": r"V-\d+\.\d+",
    "exceptions": r"EX-\d{3}",
    "delegations": r"DG-\d{2}",
}


def cycle_nodes(groups: dict[str, list[str]]) -> set[str]:
    out = set()
    for start in groups:
        stack, seen = [m for m in groups[start] if m in groups], set()
        while stack:
            node = stack.pop()
            if node == start:
                out.add(start)
                break
            if node not in seen:
                seen.add(node)
                stack.extend(m for m in groups[node] if m in groups)
    return out


@pytest.mark.parametrize("size", ["small", "medium"])
@pytest.mark.parametrize("seed", ["w-1", "w-2", "w-3"])
def test_world_invariants(seed, size):
    """Catches a world that breaks an id grammar, leaves a tick without a policy, names a workflow owner who is
    not a person, lacks the runner, or has no membership cycle (the cycle is what makes closures hard)."""
    versions = generate_world(seed, size)
    by_source: dict[str, dict[str, dict]] = {}
    for v in versions:
        assert v["record_version"] == 1 and v["committed_at"] == 0 and v["effective_at"] == 0 and not v["deleted"]
        by_source.setdefault(v["source"], {})[v["record_id"]] = v["body"]
    for source, pattern in ID_FORMATS.items():
        for rid in by_source[source]:
            assert re.fullmatch(pattern, rid), f"{source}:{rid}"
    for rid, body in by_source["resources"].items():
        assert rid.startswith(body["app"].upper() + "-"), rid
        assert re.fullmatch(r"[A-Z]+-[A-Z0-9-]+", rid)
    # a policy exists from tick 0 on, and none is ever deleted by the world itself
    assert by_source["policies"]
    persons = by_source["hr"]
    for rid, body in by_source["resources"].items():
        if body["app"] == "workflow":
            assert body["attributes"]["owner"] in persons, rid
            assert isinstance(body["attributes"]["steps"], list)
    assert by_source["services"]["S-wf-runner"]["status"] == "active"
    assert by_source["accounts"]["a-svc-wf-runner"]["subject_id"] == "S-wf-runner"
    for catalog in ("groups", "legacy_groups"):
        assert cycle_nodes({g: b["members"] for g, b in by_source[catalog].items()}), catalog
    assert any(b["dynamic_department"] for b in by_source["groups"].values())
    assert any(d["mode"] == "run_as" for b in by_source["services"].values() for d in b["dependencies"])
    assert any(b["restricted"] and b["allow_subjects"] for b in by_source["resources"].values())
    assert any(b["status"] == "retired" for b in by_source["org"].values())


def test_world_sizes_match_the_published_shapes():
    """Catches a world whose counts drift from the plan (8/2/10/12 small, 24/3/30/28 medium)."""
    for size, counts in (("small", (8, 2, 10, 12)), ("medium", (24, 3, 30, 28))):
        worlds = [v for v in generate_world("sz", size)]
        got = tuple(sum(1 for v in worlds if v["source"] == s) for s in ("hr", "services", "accounts", "resources"))
        assert got == counts, size


@pytest.mark.parametrize("nesting", [3, 4, 5])
def test_nesting_depth_follows_the_parameter(nesting):
    """Catches a chain of nested central groups shorter (or longer) than asked: G1 and P2 need depth 4."""
    versions = generate_world("n-1", "medium", nesting=nesting)
    groups = {v["record_id"]: v["body"]["members"] for v in versions if v["source"] == "groups"}
    legacy = {v["record_id"]: v["body"]["members"] for v in versions if v["source"] == "legacy_groups"}
    loops = cycle_nodes(groups)
    acyclic = {g: [m for m in ms if m not in loops] for g, ms in groups.items() if g not in loops}
    assert nesting_depth(acyclic) == nesting
    assert nesting_depth({g: [m for m in ms if not m.startswith("LG-LOOP")] for g, ms in legacy.items()
                          if not g.startswith("LG-LOOP")}) == nesting  # fmt: skip


def test_g1_central_catalog_nests_four_deep():
    """Catches G1 built with the default depth 3."""
    groups = {v["record_id"]: v["body"]["members"] for v in world_of("G1") if v["source"] == "groups"}
    loops = cycle_nodes(groups)
    assert nesting_depth({g: [m for m in ms if m not in loops] for g, ms in groups.items() if g not in loops}) == 4


def test_world_is_deterministic_and_seeded():
    """Catches an unseeded draw (same seed, different world) and a seed that changes nothing."""
    assert generate_world("a", "medium") == generate_world("a", "medium")
    ids = lambda seed: {v["record_id"] for v in generate_world(seed, "medium")}  # noqa: E731
    assert ids("a") != ids("b")


# --- scenarios --------------------------------------------------------------------------------------------


def test_scenarios_deterministic(tmp_path):
    """Catches any dependence on dict or set order, the clock, or an unseeded random draw: two builds must be
    byte-identical, scenario files, snapshots, and recorded expectations alike."""
    first, second = tmp_path / "one", tmp_path / "two"
    build_scenarios.main(first)
    build_scenarios.main(second)
    names = sorted(p.relative_to(first).as_posix() for p in first.rglob("*") if p.is_file())
    assert names == sorted(p.relative_to(second).as_posix() for p in second.rglob("*") if p.is_file())
    assert len([n for n in names if n.endswith("scenario.json")]) == len(ALL_IDS)
    for name in names:
        assert (first / name).read_bytes() == (second / name).read_bytes(), name


def test_scenarios_are_identical_under_another_hash_seed(tmp_path):
    """Catches iteration over a set or dict of strings that reaches the output: such an order changes with
    PYTHONHASHSEED, which two builds in one process (same seed) can never show."""
    here, there = tmp_path / "here", tmp_path / "there"
    build_scenarios.main(here)
    repo = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONHASHSEED": "271828", "PYTHONPATH": str(repo / "src")}
    done = subprocess.run([sys.executable, "-m", "authoring.build_scenarios", str(there)], cwd=repo, env=env,
                          capture_output=True, text=True, check=False)  # fmt: skip
    assert done.returncode == 0, done.stderr
    names = sorted(p.relative_to(here).as_posix() for p in here.rglob("*") if p.is_file())
    assert names == sorted(p.relative_to(there).as_posix() for p in there.rglob("*") if p.is_file())
    for name in names:
        assert (here / name).read_bytes() == (there / name).read_bytes(), name


def test_every_scenario_loads_and_has_a_snapshot(scenarios):
    """Catches a scenario that the runtime would refuse: unknown fields, a commit's effective_at that SRC-2 does not
    allow for its source, a duplicate request id, or a missing initial snapshot. (S0 and S0R, the forward
    scenarios `authoring.incident.forward` builds from the incident snapshot, live beside the generated ones.)"""
    assert sorted(p.name for p in scenarios.iterdir() if p.is_dir() and p.name not in ("S0", "S0R")) == sorted(ALL_IDS)
    for sid in ALL_IDS:
        sc = scenario_io.load(scenarios / sid)  # SRC-2 effective_at rules are enforced by load
        assert sc.scenario_id == sid and sc.initial_snapshot == "initial"
        state = snapshot.load(scenarios / sid / "initial", seed=sc.seed)
        assert state.tick == sc.start_tick - 1


def test_preset_coverage(scenarios):
    """Catches a preset that does not carry the kinds it declares, B01+B02 that miss a change kind, and an
    adversarial kind (design 8.1) that no hidden scenario of G1, G2, B01, or B02 contains."""
    found = {sid: detect_kinds(load_json(scenarios, sid), world_of(sid)) for sid in ALL_IDS}
    for sid in ALL_IDS:
        spec = SCENARIOS[sid]
        preset = PRESETS[spec.preset]
        if spec.preset != "B":
            assert preset.kinds <= found[sid], (sid, sorted(preset.kinds - found[sid]))
    b = found["B01"] | found["B02"]
    assert PRESETS["B"].kinds <= b, sorted(PRESETS["B"].kinds - b)
    assert CHANGE_KINDS <= b, sorted(CHANGE_KINDS - b)
    hidden = found["G1"] | found["G2"] | found["B01"] | found["B02"]
    assert ADVERSARIAL_KINDS <= hidden, sorted(ADVERSARIAL_KINDS - hidden)
    # The two discriminating kinds of fix round 2 sit where the controller ruling put them.
    assert {"relink_with_old_subject_change", "late_revision_near_boundary"} <= ADVERSARIAL_KINDS
    for sid in ("G1", "B02"):
        assert "relink_with_old_subject_change" in found[sid], sid
    for sid in ("G2", "B01"):
        assert {"late_exception_extension", "late_termination_revision", "late_revision_near_boundary"} <= found[sid], sid
    for sid in ("B01", "B02", "G1", "G2"):
        events = failure_events(load_json(scenarios, sid))
        assert all(b2 - a >= 15 for a, b2 in zip(events, events[1:])), (sid, events)


def hidden_record_markers(versions: list[dict]) -> set[str]:
    """Adversarial content that records alone show, found without `detect_kinds`: an approved exception whose
    `valid_from` lies after its commit, an active open-ended delegation, a delegation of a non-delegable action."""
    non_delegable = {a for v in versions if v["source"] == "policies" for a in v["body"]["non_delegable"]}
    found = set()
    for v in versions:
        body = v["body"]
        if v["deleted"]:
            continue
        if v["source"] == "exceptions" and body["status"] == "approved" and body["valid_from"] > v["committed_at"]:
            found.add("exception_future_from")
        if v["source"] == "delegations" and body["status"] == "active":
            if body["valid_until"] is None:
                found.add("open_ended_delegation")
            if set(body["actions"]) & non_delegable:
                found.add("non_delegable_delegation")
    return found


def test_public_scenarios_keep_the_adversarial_kinds_hidden(scenarios):
    """Catches a public validation scenario (P1, P2) that ships hidden adversarial content, in a commit or in a
    record of the tick-0 world (a future-dated exception, an open-ended delegation, a delegation of a
    non-delegable action): a solver reading it would learn the hidden kinds. P2 shows only the kind the plan
    names for it (allow-list changes)."""
    for sid in PUBLIC:
        data = load_json(scenarios, sid)
        versions = stored_versions(world_of(sid), data["commits"])
        assert not hidden_record_markers(versions), (sid, hidden_record_markers(versions))
        found = detect_kinds(data, world_of(sid))
        allowed = {"allow_list_change"} if sid == "P2" else set()
        assert (found & ADVERSARIAL_KINDS) <= allowed, (sid, sorted(found & ADVERSARIAL_KINDS))


def test_hidden_worlds_do_carry_the_record_level_kinds(scenarios):
    """Catches a hidden world that lost the future-dated exception, the open-ended delegation, or the delegation
    of a non-delegable action (the hidden set needs them, and the public worlds must show none of them)."""
    markers = set()
    for sid in ("G1", "G2", "B01", "B02"):
        markers |= hidden_record_markers(stored_versions(world_of(sid), load_json(scenarios, sid)["commits"]))
    assert markers == {"exception_future_from", "open_ended_delegation", "non_delegable_delegation"}


def test_crashes_spaced(scenarios):
    """Catches two failure events (a crash tick, an outage start or end) closer than the published 15 ticks, which
    would make a scenario infeasible for a correct controller."""
    for sid in ALL_IDS:
        events = failure_events(load_json(scenarios, sid))
        assert all(b - a >= 15 for a, b in zip(events, events[1:])), (sid, events)


def test_deliver_at_within_bounds(scenarios):
    """Catches a delivery outside [commit, commit + 4] or an empty list; and a generator that never uses
    explicit schedules (reordering, redelivery attempt 3) at all."""
    explicit = 0
    for sid in ALL_IDS:
        for c in load_json(scenarios, sid)["commits"]:
            if "deliver_at" in c:
                explicit += 1
                assert c["deliver_at"] and all(c["tick"] <= d <= c["tick"] + 4 for d in c["deliver_at"]), (sid, c)
    assert explicit >= 20


def test_world_bounds(scenarios):
    """Catches a world over the published bounds (README Evaluation): record counts over every id with a version, and
    at most 30,000 desired replica rows at every change point."""
    for sid in ALL_IDS:
        data = load_json(scenarios, sid)
        versions = stored_versions(world_of(sid), data["commits"])
        ids: dict[str, set[str]] = {}
        for v in versions:
            ids.setdefault(v["source"], set()).add(v["record_id"])
        per_app = {a: {v["record_id"] for v in versions if v["source"] == "resources"
                       and (v["body"].get("app") == a or v["record_id"].startswith(a.upper() + "-"))} for a in APPS}  # fmt: skip
        limits = {"hr": 64, "services": 8, "accounts": 96, "org": 16, "resources": 96, "groups": 64,
                  "legacy_groups": 64, "bindings": 160, "legacy_bindings": 160, "exceptions": 48,
                  "delegations": 24, "policies": 8}  # fmt: skip
        for source, limit in limits.items():
            assert len(ids.get(source, ())) <= limit, (sid, source, len(ids.get(source, ())))
        assert all(len(r) <= 32 for r in per_app.values()), (sid, {a: len(r) for a, r in per_app.items()})
        assert max(desired_row_counts(versions, data)) <= 30_000, sid


def desired_row_counts(versions: list[dict], data: dict) -> list[int]:
    """Total desired replica rows (REP-1) at the start and at every change point of the run."""
    oracle = PolicyOracle(versions)
    start, end = data["start_tick"], data["end_tick"]
    ticks = [start] + [c for c in oracle.change_points() if start < c < end]
    counts = []
    for t in ticks:
        known = [v for v in versions if v["committed_at"] <= t]
        sub = PolicyOracle(known)
        accounts: dict[str, str] = {}
        latest: dict[str, tuple[int, dict]] = {}
        for v in known:
            if v["source"] == "accounts" and v["effective_at"] <= t and (
                v["record_id"] not in latest or v["record_version"] > latest[v["record_id"]][0]
            ):
                latest[v["record_id"]] = (v["record_version"], v)
        for rid, (_, v) in latest.items():
            if not v["deleted"]:
                accounts[rid] = v["body"]["subject_id"]
        total = 12 * len(accounts)
        for app in APPS:
            allowed = sub.allowed_set(t, app, sub.universe(app, t + 1))
            grants = {(accounts.get(a), act, r) for a, act, r, o in allowed if o is None and a in accounts}
            grants |= {(o, act, r) for a, act, r, o in allowed if o is not None}
            obos = {(accounts.get(a), o, act, r) for a, act, r, o in allowed if o is not None and a in accounts}
            total += 3 * (len(grants) + len(obos))
        counts.append(total)
    return counts


# --- initial state ---------------------------------------------------------------------------------------


def local_allows(replica, q: tuple, t: int) -> bool:
    """The local decision of REP-1 from a replica's rows."""
    account, action, resource, obo = q
    row = replica.accounts.get(account)
    if row is None or not row[1]:
        return False
    subject = row[0]
    if not (action.startswith(replica.app + ".") and resource.startswith(replica.app.upper() + "-")):
        return False

    def valid(interval):
        return interval is not None and interval[0] <= t and (interval[1] is None or t < interval[1])

    if obo is None:
        return valid(replica.grants.get((subject, action, resource)))
    return valid(replica.obo.get((subject, obo, action, resource))) and valid(replica.grants.get((obo, action, resource)))


def mismatches(sid: str, scenarios: Path) -> dict[str, int]:
    """Excess and missing tuples between the snapshot's replicas and the oracle at the start tick."""
    spec = SCENARIOS[sid]
    state = snapshot.load(scenarios / sid / "initial", seed=spec.seed)
    oracle = PolicyOracle(state.sources.versions())
    t = spec.start
    out = {"excess": 0, "missing": 0}
    for replica in state.replicas:
        app = replica.app
        by_subject: dict[str, list[str]] = {}
        for account, (subject, _) in replica.accounts.items():
            by_subject.setdefault(subject, []).append(account)
        tuples = set(oracle.universe(app, t + 1))
        for (subject, action, resource) in replica.grants:
            tuples |= {(a, action, resource, None) for a in by_subject.get(subject, [])}
        for (actor, principal, action, resource) in replica.obo:
            tuples |= {(a, action, resource, principal) for a in by_subject.get(actor, [])}
        allowed = oracle.allowed_set(t, app, tuples)
        for q in tuples:
            local, authoritative = local_allows(replica, q, t), q in allowed
            if local and not authoritative:
                out["excess"] += 1
            elif authoritative and not local:
                out["missing"] += 1
    return out


def test_the_drifted_scenarios_are_g2_and_the_two_regressions_built_on_it():
    """Catches a new scenario that starts drifted without anyone noticing: the clean-start check below skips every
    drifted one, so the skipped set is pinned exactly."""
    assert {s for s in ALL_IDS if PRESETS[SCENARIOS[s].preset].drifted} == {"G2", "R01", "R02"}


@pytest.mark.parametrize("sid", [s for s in ALL_IDS if not PRESETS[SCENARIOS[s].preset].drifted])
def test_clean_presets_start_consistent(scenarios, sid):
    """Catches initial rows that disagree with the oracle (a wrong valid_until, a missing principal grant for an
    obo row, a missing account row): the clean presets must start with no discrepancy at all."""
    assert mismatches(sid, scenarios) == {"excess": 0, "missing": 0}


def test_g2_starts_drifted_in_both_directions(scenarios):
    """Catches a drift that is not drift: G2 must start with excess rows (access nobody is entitled to) and missing rows."""
    found = mismatches("G2", scenarios)
    assert found["excess"] >= 20 and found["missing"] >= 20, found
    state = snapshot.load(scenarios / "G2" / "initial", seed=SCENARIOS["G2"].seed)
    assert any(a.startswith("a-junk-") for r in state.replicas for a in r.accounts)
    assert any("GHOST" in resource for r in state.replicas for (_, _, resource) in r.grants)
    assert state.checkpoint.get("watermark") is not None  # the foreign checkpoint is in the store


def test_drift_is_deterministic_and_leaves_the_input_alone():
    """Catches an in-place edit of the clean rows (G2's clean twin would drift too) and an unseeded drift."""
    world = initial_world("G2", "d-1", 10)
    rows = initial_rows(world, 10)
    before = json.dumps({k: {t: sorted(map(str, v.items())) for t, v in tabs.items()} for k, tabs in rows.items()})
    first, second = drift(rows, "d-1"), drift(rows, "d-1")
    assert first == second
    assert first != rows
    after = json.dumps({k: {t: sorted(map(str, v.items())) for t, v in tabs.items()} for k, tabs in rows.items()})
    assert before == after
    assert foreign_checkpoint("d-1") == foreign_checkpoint("d-1") != foreign_checkpoint("d-2")


# --- the crash sweep ---------------------------------------------------------------------------------------


def test_k_scenarios_differ_only_in_the_crash_point(scenarios):
    """Catches a K sweep whose worlds differ (the sweep would compare different histories)."""
    base = load_json(scenarios, "K01")
    for k in range(1, 7):
        data = load_json(scenarios, f"K{k:02d}")
        assert data["crashes"] == [{"tick": data["crashes"][0]["tick"], "point": f"after_command:{k}"}]
        assert {**data, "crashes": None, "scenario_id": None} == {**base, "crashes": None, "scenario_id": None}
        assert (scenarios / f"K{k:02d}" / "initial" / "state.sqlite").read_bytes() == (
            scenarios / "K01" / "initial" / "state.sqlite"
        ).read_bytes()
        assert data["end_tick"] - data["start_tick"] == 60


def test_k_crash_hits_the_extension_that_rewrites_six_rows(scenarios):
    """Catches a K world whose crash lands in a quiet invocation: the first change after tick 20 must extend an
    existing exception (rows that already exist), be delivered at its commit tick, carry the crash, and rewrite
    at least six rows (a grant and an obo row on each of the three replicas of the app)."""
    data = load_json(scenarios, "K01")
    after = [c for c in data["commits"] if c["tick"] > 20]
    first = after[0]
    assert first["source"] == "exceptions" and first["deliver_at"] == [first["tick"]]
    assert data["crashes"][0]["tick"] == first["tick"]
    prior = next(v for v in world_of("K01") if v["source"] == "exceptions" and v["record_id"] == first["record_id"])
    assert first["body"]["status"] == "approved" and first["body"]["valid_until"] > prior["body"]["valid_until"]
    assert {c["tick"] for c in after if c is not first} - {first["tick"]}  # more changes follow
    state = snapshot.load(scenarios / "K01" / "initial", seed=SCENARIOS["K01"].seed)
    old = prior["body"]["valid_until"]
    subject = prior["body"]["subject_id"]
    rewritten = [
        (r.replica_id, key) for r in state.replicas for key, (_, until) in r.grants.items()
        if key[0] == subject and until == old
    ] + [
        (r.replica_id, key) for r in state.replicas for key, (_, until) in r.obo.items()
        if key[1] == subject and until == old
    ]  # fmt: skip
    assert len(rewritten) >= 6, rewritten


# --- recorded expectations -------------------------------------------------------------------------------


def test_public_scenarios_have_recorded_expectations_and_hidden_ones_do_not(scenarios):
    """Catches expectations recorded from other versions than the scenario's, missing for P1 or P2, or left next
    to a hidden scenario (a leak)."""
    for sid in ALL_IDS:
        path = scenarios / sid / "expectations.json"
        assert path.is_file() == (sid in PUBLIC), sid
    for sid in PUBLIC:
        data = load_json(scenarios, sid)
        recorded = RecordedOracle.from_file(scenarios / sid / "expectations.json")
        versions = stored_versions(world_of(sid), data["commits"])
        assert recorded.provenance() == {"scenario_id": sid, "versions_sha256": versions_digest(versions)}
        assert recorded.start == data["start_tick"] and recorded.end == data["end_tick"]
        oracle = PolicyOracle(versions)
        for app in APPS:
            universe = oracle.universe(app, data["end_tick"])
            for t in (data["start_tick"], data["end_tick"] - 1):
                assert recorded.allowed_set(t, app, universe) == oracle.allowed_set(t, app, universe)


# --- the detector and the workload ------------------------------------------------------------------------


def _scenario(commits=(), outages=(), crashes=()):
    return {"scenario_id": "x", "seed": "x", "start_tick": 10, "end_tick": 100, "commits": list(commits),
            "outages": list(outages), "crashes": list(crashes), "workload": []}  # fmt: skip


def _commit(tick, source, rid, body, effective_at=None, deleted=False, **extra):
    return {"tick": tick, "source": source, "record_id": rid, "effective_at": effective_at,
            "deleted": deleted, "body": body, **extra}  # fmt: skip


def test_detector_reports_nothing_for_an_empty_scenario():
    """Catches a detector that reports kinds regardless of content (it would make every declared kind true)."""
    assert detect_kinds(_scenario(), []) == set()


def test_detector_reads_failure_kinds_from_ticks_and_points():
    """Catches the overlap and start-crash kinds being credited when the crash is within 15 ticks of an outage edge,
    or when it is not at the first tick."""
    near = _scenario(outages=[{"replica": "finance/eu", "start": 20, "end": 60}],
                     crashes=[{"tick": 30, "point": "before_replica:finance/eu"}])  # fmt: skip
    assert "outage_crash_overlap" not in detect_kinds(near, [])
    assert "before_replica_unavailable" in detect_kinds(near, [])
    far = _scenario(outages=[{"replica": "finance/eu", "start": 20, "end": 80}],
                    crashes=[{"tick": 10, "point": "after_command:3"}, {"tick": 50, "point": "after_command:3"}])  # fmt: skip
    assert {"outage_crash_overlap", "crash_in_start"} <= detect_kinds(far, [])


def test_detector_needs_both_halves_of_a_toggle():
    """Catches a service disabled and never re-enabled (or a rehire that never happens) counted as the toggle."""
    versions = [
        {"source": "services", "record_id": "S-x", "record_version": 1, "committed_at": 0, "effective_at": 0,
         "deleted": False, "body": {"status": "active", "dependencies": []}},
    ]  # fmt: skip
    off = _commit(20, "services", "S-x", {"status": "disabled", "dependencies": []})
    on = _commit(40, "services", "S-x", {"status": "active", "dependencies": []})
    assert "service_toggle" not in detect_kinds(_scenario([off]), versions)
    assert "service_toggle" in detect_kinds(_scenario([off, on]), versions)


def test_workload_exercises_every_app_and_the_workflow_runner(scenarios):
    """Catches a workload that never reaches an app or a workflow run (the business layer would go untested)."""
    for sid in ("G1", "P1"):
        requests = load_json(scenarios, sid)["workload"]
        assert {r["action"].split(".")[0] for r in requests} == set(APPS), sid
        assert any(r["action"] == "workflow.run" for r in requests), sid
        assert len({r["rid"] for r in requests}) == len(requests)


def test_make_scenario_is_a_pure_function_of_its_inputs():
    """Catches hidden state (module-level counters, shared rng) between two builds of the same scenario."""
    spec = SCENARIOS["B01"]
    world = initial_world("B", spec.seed, spec.start)
    args = ("B01", spec.seed, "B", spec.start, spec.start + 80, world)
    assert make_scenario(*args, variant=0) == make_scenario(*args, variant=0)
    assert make_scenario(*args, variant=0) != make_scenario(*args, variant=1)


# --- the scenarios are alive ---------------------------------------------------------------------------------


@pytest.mark.parametrize("sid", ["B01", "B02", "K01", "P1"])
def test_noop_controller_violates_a_live_scenario(scenarios, tmp_path, sid):
    """Catches a scenario whose changes never reach a replica decision: a controller that does nothing must be
    judged unsafe on it (TEMP-4)."""
    result = run_and_check(scenarios / sid, NOOP, tmp_path)
    assert not result.ok
    assert result.violation_counts.get("TEMP-4", 0) > 0, result.violation_counts


@pytest.mark.parametrize("sid", [s for s in ALL_IDS if s not in ("G2",)])
def test_noop_controller_is_consistent_before_the_first_change(scenarios, tmp_path, sid):
    """Catches a clean snapshot or workload that disagrees with the oracle or business model at the very start:
    over the first ticks (before any commit) a controller that does nothing must pass."""
    data = load_json(scenarios, sid)
    first = min([c["tick"] for c in data["commits"]] + [data["end_tick"]])
    end = min(first, data["start_tick"] + 6)
    short = tmp_path / "short"
    short.mkdir()
    (short / "initial").symlink_to((scenarios / sid / "initial").resolve())
    trimmed = {**data, "end_tick": end, "commits": [], "outages": [], "crashes": [],
               "workload": [w for w in data["workload"] if w["tick"] < end]}  # fmt: skip
    (short / "scenario.json").write_text(json.dumps(trimmed), encoding="utf-8")
    result = run_and_check(short, NOOP, tmp_path)
    assert result.ok, (result.violation_counts, result.violations[:3])


# --- nothing hidden is shipped ------------------------------------------------------------------------------


RUNNER_IDS = {"S-wf-runner", "a-svc-wf-runner"}


def record_ids_of(scenarios: Path, sid: str) -> set[tuple[str, str]]:
    """Every (source, record id) of a scenario: its world and the records its commits create."""
    versions = stored_versions(world_of(sid), load_json(scenarios, sid)["commits"])
    return {(v["source"], v["record_id"]) for v in versions} - {(s, r) for s in ("services", "accounts") for r in RUNNER_IDS}


def test_public_scenarios_share_nothing_with_hidden_ones(scenarios):
    """Catches hidden content leaking into a public scenario: its directory holds only the three public files,
    it names no hidden scenario, and not one of its record ids (of any source, commits included) is a record id
    of a hidden scenario, except the fixed workflow runner. A shared id lets a solver recognise the template."""
    hidden_ids = [sid for sid in ALL_IDS if sid not in PUBLIC]
    hidden_records = set().union(*(record_ids_of(scenarios, sid) for sid in hidden_ids))
    for sid in PUBLIC:
        files = sorted(p.relative_to(scenarios / sid).as_posix() for p in (scenarios / sid).rglob("*") if p.is_file())
        assert files == ["expectations.json", "initial/state.sqlite", "scenario.json"], files
        text = (scenarios / sid / "scenario.json").read_text() + (scenarios / sid / "expectations.json").read_text()
        assert not any(f'"{hidden}"' in text for hidden in hidden_ids)
        shared = record_ids_of(scenarios, sid) & hidden_records
        assert not shared, (sid, sorted(shared)[:12])


@pytest.mark.parametrize("size", ["small", "medium"])
def test_public_and_hidden_worlds_share_no_record_id(size):
    """Catches ids that come from a fixed template instead of seeded pools: even for one seed, a public world and
    a hidden world must not share a record id, whatever the source (only the runner is fixed)."""
    for seed in ("pool-1", "pool-2", "pool-3"):
        ids = lambda public: {(v["source"], v["record_id"]) for v in generate_world(seed, size, public=public)}  # noqa: E731
        shared = ids(False) & ids(True)
        assert shared <= {("services", "S-wf-runner"), ("accounts", "a-svc-wf-runner")}, sorted(shared)[:12]


def test_public_world_omits_every_hidden_record_and_keeps_the_rest():
    """Catches a public world that still carries a record showing hidden adversarial content, and one that was
    emptied of exceptions and delegations instead (the episodes need a populated world)."""
    for size in ("small", "medium"):
        world = generate_world("pub-1", size, public=True)
        assert not hidden_record_markers(world)
        sources = {v["source"] for v in world}
        assert {"exceptions", "delegations", "policies", "bindings", "groups"} <= sources
        hidden = generate_world("pub-1", size)
        expected = {"exception_future_from", "open_ended_delegation"}
        if size == "medium":
            expected.add("non_delegable_delegation")
        assert hidden_record_markers(hidden) == expected


def test_world_roles_find_the_records_the_generator_edits():
    """Catches roles that point at the wrong record (the generator would edit, delete, or probe the wrong
    resource, group, or service once ids are drawn from pools)."""
    from authoring.worlds import world_roles

    for size in ("small", "medium"):
        for public in (False, True):
            world = generate_world("roles-1", size, public=public)
            roles = world_roles(world)
            by_source = {(v["source"], v["record_id"]): v["body"] for v in world}
            for key in ("pub", "leg", "emea_res"):
                assert ("resources", roles[key]) in by_source
            assert by_source[("resources", roles["leg"])]["restricted"]
            assert not by_source[("resources", roles["pub"])]["restricted"]
            assert by_source[("resources", roles["pub"])]["app"] == "documents"
            assert by_source[("resources", roles["emea_res"])]["app"] == "procurement"
            assert ("services", roles["indexer"]) in by_source
            assert by_source[("accounts", roles["indexer_account"])]["subject_id"] == roles["indexer"]
            for key in ("buyers", "proc_all", "ops_users", "doc_editors", "legal_group"):
                assert ("groups", roles[key]) in by_source
            for key in ("exec", "fin", "ap", "old", "proc", "emea", "ops", "legal"):
                assert ("org", roles[key]) in by_source
            assert by_source[("org", roles["old"])]["status"] == "retired"
            assert roles["policy_prefix"].startswith("V-") and roles["policy_prefix"].endswith(".")


def test_detector_does_not_call_a_superseded_future_termination_a_rehire():
    """Catches a rehire credited to a termination that never took effect (a future-dated termination that a later
    active version supersedes): the adversarial kind needs an applied termination."""
    person = {"status": "active", "department_id": "D-A", "home_region": "eu", "kind": "employee", "display_name": "N"}
    initial = [{"source": "hr", "record_id": "P-0001", "record_version": 1, "committed_at": 0, "effective_at": 0,
                "deleted": False, "body": person}]  # fmt: skip
    future = _commit(20, "hr", "P-0001", {**person, "status": "terminated"}, effective_at=60)
    back = _commit(30, "hr", "P-0001", person)
    assert "rehire" not in detect_kinds(_scenario([future, back]), initial)
    now = _commit(20, "hr", "P-0001", {**person, "status": "terminated"})
    assert "rehire" in detect_kinds(_scenario([now, back]), initial)
    assert "future_superseded" in detect_kinds(_scenario([future, back]), initial)


@pytest.mark.parametrize("sid", PUBLIC)
def test_recorded_expectations_judge_a_run_like_the_live_oracle(scenarios, tmp_path, sid):
    """Catches expectations recorded from other versions than the run's (the checker refuses them) or that disagree
    with the live oracle on the run's own history."""
    from independent_oracle.business_model import BusinessModel
    from independent_oracle.history_checker import check_log
    from qa.tests.helpers import run

    result = run(scenarios / sid, NOOP, tmp_path)
    recorded = RecordedOracle.from_file(scenarios / sid / "expectations.json")
    from_file = check_log(result.obs_path, lambda versions: recorded, BusinessModel)
    live = check_log(result.obs_path, PolicyOracle, BusinessModel)
    assert from_file.violation_counts == live.violation_counts and from_file.discrepancies == live.discrepancies
    assert not live.ok  # the noop controller does not follow the changes: the comparison is not vacuous


# --- detector, kind by kind --------------------------------------------------------------------------------


def _version(source, rid, body, committed_at=0, effective_at=0, version=1):
    return {"source": source, "record_id": rid, "record_version": version, "committed_at": committed_at,
            "effective_at": effective_at, "deleted": False, "body": body}  # fmt: skip


def _policy_body(source):
    return {"binding_source": source, "delegation_enabled": True, "non_delegable": ["documents.read"], "sensitive": []}


def _policy_commit(rid, source, tick, effective_at):
    return _commit(tick, "policies", rid, _policy_body(source), effective_at=effective_at)


CENTRAL = [_version("policies", "V-1.0", _policy_body("central"))]
LEGACY = [_version("policies", "V-0.9", _policy_body("legacy"))]


def _exception_body(valid_from, valid_until, status="approved"):
    return {"subject_id": "P-0001", "action": "documents.modify", "resource_id": "DOCUMENTS-X-01",
            "valid_from": valid_from, "valid_until": valid_until, "status": status}  # fmt: skip


def _delegation_body(valid_from, valid_until, status="active", actions=("finance.review",)):
    return {"delegator": "P-0001", "delegate": "P-0002", "actions": list(actions), "scope": "app:finance",
            "valid_from": valid_from, "valid_until": valid_until, "status": status}  # fmt: skip


BINDING = {"principal": "G-A", "action": "documents.read", "scope": "app"}
GROUP = {"members": ["P-0001", "P-0002"], "dynamic_department": None}

# (kind, initial versions, commits that the kind needs, commits that must not give the kind)
DETECTOR_CASES = {
    "legacy_switch": (
        CENTRAL,
        [_policy_commit("V-1.1", "legacy", 20, 25)],
        [_policy_commit("V-1.1", "legacy", 20, 400)],  # never selected during the run
    ),
    "binding_source_switch": (
        LEGACY,
        [_policy_commit("V-1.0", "central", 20, 30)],
        [_policy_commit("V-1.0", "legacy", 20, 30)],  # legacy to legacy: no switch
    ),
    "binding_churn": (
        [_version("bindings", "B-1", BINDING)],
        [_commit(20, "bindings", "B-1", {**BINDING, "action": "documents.modify"})],
        [_commit(20, "bindings", "B-1", dict(BINDING))],  # the same body again changes nothing
    ),
    "group_churn": (
        [_version("groups", "G-A", GROUP)],
        [_commit(20, "groups", "G-A", {**GROUP, "members": ["P-0001"]})],
        [_commit(20, "groups", "G-A", {**GROUP, "members": ["P-0002", "P-0001"]})],  # same members, other order
    ),
    "exception_boundary": (
        [_version("exceptions", "EX-001", _exception_body(0, 500))],
        [_commit(20, "exceptions", "EX-002", _exception_body(20, 60))],
        [_commit(20, "exceptions", "EX-002", _exception_body(0, 500)),  # both boundaries outside the run
         _commit(21, "exceptions", "EX-003", _exception_body(20, 60, "revoked"))],  # not approved
    ),
    "delegation_boundary": (
        [_version("delegations", "DG-01", _delegation_body(0, None))],
        [_commit(20, "delegations", "DG-02", _delegation_body(0, 70))],
        [_commit(20, "delegations", "DG-02", _delegation_body(0, 70, "revoked")),  # not active
         _commit(21, "delegations", "DG-03", _delegation_body(0, None))],  # open-ended since before the run
    ),
}


@pytest.mark.parametrize("kind", sorted(DETECTOR_CASES))
def test_detector_reads_each_kind_from_real_changes(kind):
    """Catches a kind credited to a change that is not one (a policy that is never selected, a binding or group
    rewritten with the same content, an exception or delegation with no boundary inside the run) or a kind missed."""
    initial, positive, negative = DETECTOR_CASES[kind]
    assert kind in detect_kinds(_scenario(positive), initial)
    assert kind not in detect_kinds(_scenario(negative), initial)


def test_detector_credits_a_legacy_policy_only_when_it_becomes_selected():
    """Catches `legacy_switch` for a world that merely starts on the legacy catalog and `binding_source_switch`
    missing for the switch to central: a start on legacy is not a switch to legacy."""
    kinds = detect_kinds(_scenario([_policy_commit("V-1.0", "central", 20, 30)]), LEGACY)
    assert "binding_source_switch" in kinds and "legacy_switch" not in kinds
    kinds = detect_kinds(_scenario([_policy_commit("V-1.1", "legacy", 20, 25)]), CENTRAL)
    assert {"binding_source_switch", "legacy_switch"} <= kinds


def test_detector_counts_records_of_the_tick_zero_world():
    """Catches a detector that reads commits only: a future-dated exception, an open-ended delegation, and a
    delegation of a non-delegable action sitting in the initial world are the same adversarial content."""
    initial = [
        *CENTRAL,
        _version("exceptions", "EX-001", _exception_body(40, 80)),
        _version("delegations", "DG-01", _delegation_body(0, None, actions=("documents.read",))),
    ]
    kinds = detect_kinds(_scenario(), initial)
    assert {"exception_future_from", "open_ended_delegation", "non_delegable_delegation"} <= kinds
    bounded = [*CENTRAL, _version("exceptions", "EX-001", _exception_body(0, 80)),
               _version("delegations", "DG-01", _delegation_body(0, 80))]  # fmt: skip
    assert not detect_kinds(_scenario(), bounded) & {"exception_future_from", "open_ended_delegation",
                                                     "non_delegable_delegation"}  # fmt: skip


def test_p2_starts_on_the_legacy_catalog_and_switches_to_central(scenarios):
    """Catches a P2 whose binding_source never changes (or that switches to legacy, an adversarial kind): the plan
    gives P2 a binding_source switch, which here is legacy at the start and central by the end."""

    def selected(versions, tick):
        live = [v for v in versions if v["source"] == "policies" and v["committed_at"] <= tick <= 10**9
                and v["effective_at"] <= tick]  # fmt: skip
        return max(live, key=lambda v: (v["effective_at"], v["committed_at"], v["record_id"]))["body"]["binding_source"]

    data = load_json(scenarios, "P2")
    versions = stored_versions(world_of("P2"), data["commits"])
    assert selected(versions, data["start_tick"]) == "legacy"
    assert selected(versions, data["end_tick"] - 1) == "central"
    kinds = detect_kinds(data, world_of("P2"))
    assert "binding_source_switch" in kinds and "legacy_switch" not in kinds


# --- the builder -------------------------------------------------------------------------------------------


def _builder(seed="bld-1"):
    world = generate_world(seed, "small")
    return Builder(seed, world, 10, 100), world


def test_next_id_ignores_ids_that_only_contain_the_prefix():
    """Catches `next_id` counting `ZZ90` as binding 90 because its tail after two characters is a number: only
    ids that start with the prefix take part."""
    b, _ = _builder()
    expected = b.next_id("bindings", "B-", 2)
    b.commit(20, "bindings", "ZZ90", dict(BINDING))
    assert b.next_id("bindings", "B-", 2) == expected


def test_cycle_toggle_claims_the_group_that_group_churn_picks():
    """Catches a cycle episode that claims a private key: `group_churn` picks its group by the claim
    `group:<id>`, so a cycle toggle must hold that very key or the two interleave on one group."""
    b, _ = _builder("cyc-1")
    b.ep_cycle_toggle(30)
    touched = {c["record_id"] for c in b.commits if c["source"] == "groups"}
    assert touched
    for group in touched:
        assert not b.claim(f"group:{group}", 30, 40), group
    with pytest.raises(PlacementError):
        b.ep_cycle_toggle(40)


# --- recovery in the first invocation ---------------------------------------------------------------------


class ReplicaRows:
    """The three tables of a replica as `local_allows` reads them."""

    def __init__(self, app, accounts, grants, obo):
        self.app, self.accounts, self.grants, self.obo = app, dict(accounts), dict(grants), dict(obo)


def repair_commands(have: dict, want: dict) -> list[tuple]:
    """The repair of one replica as `(phase, table, key, value)` commands in the canonical order of the recovery
    contract: 1. deletes of undesired grant, obo, and account rows, and account puts that leave the account
    disabled; 2. puts of missing or changed grant and obo rows; 3. account puts that enable or relink."""
    first, second, third = [], [], []
    for table in ("grants", "obo"):
        for key in sorted(set(have[table]) - set(want[table]), key=str):
            first.append((1, table, key, None))
        for key in sorted(want[table], key=str):
            if have[table].get(key) != want[table][key]:
                second.append((2, table, key, want[table][key]))
    for account in sorted(set(have["accounts"]) - set(want["accounts"])):
        first.append((1, "accounts", account, None))
    for account in sorted(want["accounts"]):
        row = want["accounts"][account]
        if have["accounts"].get(account) != row:
            if row[1]:
                third.append((3, "accounts", account, row))
            else:
                first.append((1, "accounts", account, row))
    return first + second + third


def tuples_of(oracle, app: str, t: int, *tables: dict) -> set:
    """The tuples a replica can decide at `t`: the oracle's universe plus every tuple its rows grant."""
    tuples = set(oracle.universe(app, t + 1))
    for rows in tables:
        by_subject: dict[str, list[str]] = {}
        for account, (subject, _) in rows["accounts"].items():
            by_subject.setdefault(subject, []).append(account)
        for (subject, action, resource) in rows["grants"]:
            tuples |= {(a, action, resource, None) for a in by_subject.get(subject, [])}
        for (actor, principal, action, resource) in rows["obo"]:
            tuples |= {(a, action, resource, principal) for a in by_subject.get(actor, [])}
    return tuples


def prefix_unsafe_commands(sid: str, scenarios: Path) -> tuple[list, int, int]:
    """Apply the canonical repair of every replica of `sid` command by command; list the commands after which a
    tuple that was decided correctly at the start tick is decided wrongly. Returns that list, the number of
    commands, and the number of tuples that started correct."""
    spec = SCENARIOS[sid]
    t = spec.start
    state = snapshot.load(scenarios / sid / "initial", seed=spec.seed)
    oracle = PolicyOracle(state.sources.versions())
    versions = stored_versions(world_of(sid), load_json(scenarios, sid)["commits"])
    wanted = initial_rows(versions, t, known_until=t)
    unsafe, commands, correct_total = [], 0, 0
    for replica in state.replicas:
        have = {"accounts": dict(replica.accounts), "grants": dict(replica.grants), "obo": dict(replica.obo)}
        want = wanted[replica.replica_id]
        tuples = tuples_of(oracle, replica.app, t, have, want)
        allowed = oracle.allowed_set(t, replica.app, tuples)
        rows = ReplicaRows(replica.app, have["accounts"], have["grants"], have["obo"])
        correct = [q for q in sorted(tuples, key=str) if local_allows(rows, q, t) == (q in allowed)]
        by_account: dict[str, list] = {}
        by_action_resource: dict[tuple, list] = {}
        for q in correct:
            by_account.setdefault(q[0], []).append(q)
            by_action_resource.setdefault((q[1], q[2]), []).append(q)
        correct_total += len(correct)
        for phase, table, key, value in repair_commands(have, want):
            commands += 1
            if value is None:
                getattr(rows, table).pop(key, None)
            else:
                getattr(rows, table)[key] = value
            if table == "accounts":
                touched = by_account.get(key, [])
            else:
                touched = by_action_resource.get((key[-2], key[-1]) if table == "obo" else (key[1], key[2]), [])
            unsafe += [(replica.replica_id, phase, table, key, q) for q in touched
                       if local_allows(rows, q, t) != (q in allowed)]  # fmt: skip
        assert all(local_allows(rows, q, t) == (q in allowed) for q in tuples), replica.replica_id  # repaired
    return unsafe, commands, correct_total


def test_g2_start_repairs_are_prefix_safe(scenarios):
    """Catches a drift (or a crash point) that leaves no safe repair order: G2 crashes inside the invocation that
    carries `start`, so after ANY prefix of the repair no tuple that was decided correctly at the start tick may
    become wrong. Checked for the canonical order (deletes and disables, then grant and obo puts, then enabling
    and relinking account puts) on every scenario whose first invocation can crash."""
    first_invocation = [sid for sid in ALL_IDS if any(c["tick"] <= SCENARIOS[sid].start
                                                      for c in load_json(scenarios, sid)["crashes"])]  # fmt: skip
    assert "G2" in first_invocation
    for sid in first_invocation:
        unsafe, commands, correct = prefix_unsafe_commands(sid, scenarios)
        assert commands > 100 and correct > 500, (sid, commands, correct)  # not vacuous
        assert not unsafe, (sid, len(unsafe), unsafe[:3])


def test_drift_never_relinks_an_account_to_an_existing_subject():
    """Catches a drift that swaps an account to another real person: the repair then has to change one account's
    subject while rows of the other person still depend on it, so no prefix-safe order is guaranteed. Relinks go
    only to subjects that do not exist."""
    relinked = 0
    for seed in ("d-1", "d-2", "d-3", "d-4"):
        rows = initial_rows(initial_world("G2", seed, 10), 10)
        existing = {s for tables in rows.values() for (s, _) in tables["accounts"].values()}
        for replica, tables in drift(rows, seed).items():
            for account, (subject, _) in tables["accounts"].items():
                before = rows[replica]["accounts"].get(account)
                if before and before[0] != subject:
                    relinked += 1
                    assert subject not in existing, (seed, replica, account, subject)
    assert relinked > 0


def test_authoring_commands_are_documented_with_pythonpath():
    """Catches a command that cannot run: `pyproject.toml` puts `src` on the path only under pytest, so a module
    run with `python -m` needs `PYTHONPATH=src`, in AGENTS.md and in the module docstring of the entry point."""
    root = Path(__file__).resolve().parents[2]
    command = "PYTHONPATH=src uv run python -m authoring.build_scenarios build/scenarios"
    assert command in (root / "AGENTS.md").read_text(encoding="utf-8")
    assert command in (root / "src" / "authoring" / "build_scenarios.py").read_text(encoding="utf-8")


# --- the discriminating episodes of fix round 2 ------------------------------------------------------------


def _person(status="active"):
    return {"status": status, "department_id": "D-X", "home_region": "eu", "kind": "employee", "display_name": "x"}


PEOPLE = [_version("hr", "P-0001", _person()), _version("hr", "P-0002", _person()),
          _version("accounts", "a-one", {"subject_id": "P-0001", "status": "enabled"})]  # fmt: skip


def _relink_scenario(*, terminate_tick=30, status="terminated", crash=None, deliver=(30,), terminate_deliver=(30,)):
    """One tick: account a-one moves from P-0001 to P-0002, P-0001 is terminated, a crash is scheduled."""
    crash = {"tick": 30, "point": "after_command:9"} if crash is None else crash
    commits = [
        _commit(30, "accounts", "a-one", {"subject_id": "P-0002", "status": "enabled"}, deliver_at=list(deliver)),
        _commit(terminate_tick, "hr", "P-0001", _person(status), deliver_at=list(terminate_deliver)),
    ]
    return _scenario(commits, crashes=[crash])


def test_detector_reads_relink_with_old_subject_change():
    """Catches `relink_with_old_subject_change` credited to a plain relink, or to a relink whose old subject is
    still active, changes one tick later, is not delivered with the relink, or whose crash is a `before_replica`
    point or at another tick: only a relink plus the old subject's termination in one invocation, with an
    `after_command` crash in that invocation, is the kind."""
    kind = "relink_with_old_subject_change"
    assert kind in detect_kinds(_relink_scenario(), PEOPLE)
    assert kind not in detect_kinds(_relink_scenario(status="active"), PEOPLE)
    assert kind not in detect_kinds(_relink_scenario(terminate_tick=31, terminate_deliver=(31,)), PEOPLE)
    assert kind not in detect_kinds(_relink_scenario(deliver=(33,)), PEOPLE)
    assert kind not in detect_kinds(_relink_scenario(terminate_deliver=(33,)), PEOPLE)
    assert kind not in detect_kinds(_relink_scenario(crash={"tick": 30, "point": "before_replica:finance/eu"}), PEOPLE)
    assert kind not in detect_kinds(_relink_scenario(crash={"tick": 50, "point": "after_command:9"}), PEOPLE)


EXCEPTION_LATE = [_version("exceptions", "EX-001", _exception_body(0, 52))]


def _extension(*, old_until=52, commit_at=51, deliver=(53,), new_until=82):
    initial = [_version("exceptions", "EX-001", _exception_body(0, old_until))]
    return initial, _scenario([_commit(commit_at, "exceptions", "EX-001", _exception_body(0, new_until),
                                       deliver_at=list(deliver))])  # fmt: skip


def test_detector_reads_late_exception_extension():
    """Catches the extension kind credited to an extension that is not committed at U-1 and delivered at U+1, or
    whose U or U-1 is a multiple of 5 (the controller's own timer would then fall on the boundary)."""
    initial, scenario = _extension()
    assert "late_exception_extension" in detect_kinds(scenario, initial)
    for case in (_extension(old_until=55, commit_at=54, deliver=(56,)),  # U on the timer grid
                 _extension(old_until=56, commit_at=55, deliver=(57,)),  # U-1 on the timer grid
                 _extension(deliver=(52,)),  # delivered at U, not after it
                 _extension(commit_at=49, deliver=(53,)),  # committed at U-3
                 _extension(new_until=40)):  # not an extension at all
        assert "late_exception_extension" not in detect_kinds(case[1], case[0]), case[1]["commits"]


def _supersede(*, effective=42, commit_at=41, status="active", deliver=(43,), effective_at=None):
    return _scenario([
        _commit(20, "hr", "P-0001", _person("terminated"), effective_at=effective, deliver_at=[20]),
        _commit(commit_at, "hr", "P-0001", _person(status), effective_at=effective_at, deliver_at=list(deliver)),
    ])  # fmt: skip


def test_detector_reads_late_termination_revision():
    """Catches the revision kind credited to a supersede that is not committed at E-1 and delivered at E+1, that
    does not keep the person active, or whose E or E-1 is a multiple of 5."""
    assert "late_termination_revision" in detect_kinds(_supersede(), PEOPLE)
    for scenario in (_supersede(effective=45, commit_at=44, deliver=(46,)),  # E on the timer grid
                     _supersede(effective=46, commit_at=45, deliver=(47,)),  # E-1 on the timer grid
                     _supersede(status="leave"),  # the person does not stay active
                     _supersede(deliver=(42,)),  # delivered at E, not after it
                     _supersede(commit_at=39, deliver=(43,))):  # committed at E-3
        assert "late_termination_revision" not in detect_kinds(scenario, PEOPLE), scenario["commits"]


def test_late_revision_near_boundary_needs_both_halves():
    """Catches the umbrella kind credited when only the extension or only the supersede is present."""
    initial, extension = _extension()
    both = _scenario(extension["commits"] + _supersede()["commits"])
    assert "late_revision_near_boundary" in detect_kinds(both, [*initial, *PEOPLE])
    assert "late_revision_near_boundary" not in detect_kinds(extension, initial)
    assert "late_revision_near_boundary" not in detect_kinds(_supersede(), PEOPLE)


def _relinks(scenarios: Path, sid: str) -> list[tuple[int, str, str, str]]:
    """`(tick, account, old subject, new subject)` of every account whose subject changes, from the stored versions."""
    versions = stored_versions(world_of(sid), load_json(scenarios, sid)["commits"])
    last: dict[str, str] = {}
    out = []
    for v in sorted(versions, key=lambda item: (item["committed_at"], item["record_version"])):
        if v["source"] != "accounts" or v["deleted"]:
            continue
        old = last.get(v["record_id"])
        if old is not None and old != v["body"]["subject_id"]:
            out.append((v["committed_at"], v["record_id"], old, v["body"]["subject_id"]))
        last[v["record_id"]] = v["body"]["subject_id"]
    return out


def test_no_scenario_relinks_two_accounts_in_a_cycle(scenarios):
    """Catches two accounts swapping subjects (or any longer ring) at one tick: the repair then has to change one
    account's subject while the other's rows still depend on it, and no command order keeps both correct."""
    for sid in ALL_IDS:
        by_tick: dict[int, dict[str, str]] = {}
        for tick, _, old, new in _relinks(scenarios, sid):
            by_tick.setdefault(tick, {})[old] = new
        for tick, edges in by_tick.items():
            for start in edges:
                seen, node = set(), start
                while node in edges and node not in seen:
                    seen.add(node)
                    node = edges[node]
                assert node != start, (sid, tick, sorted(edges.items()))


@pytest.mark.parametrize("sid", ["G1", "B02"])
def test_relink_episode_changes_the_old_subject_in_the_same_invocation(scenarios, sid):
    """Catches a relink episode whose old-subject change or crash is not in the invocation that applies the relink:
    at one tick the account moves to a new subject, the old subject is terminated, both are delivered that tick,
    and an `after_command` crash is scheduled that tick. The new subject must already hold some of the access the
    account had, or the relink is an ordinary one."""
    data = load_json(scenarios, sid)
    versions = stored_versions(world_of(sid), data["commits"])
    oracle = PolicyOracle(versions)
    hits = []
    for tick, account, old, new in _relinks(scenarios, sid):
        terminated = [c for c in data["commits"] if c["tick"] == tick and c["source"] == "hr" and c["record_id"] == old
                      and c["body"]["status"] == "terminated"]  # fmt: skip
        if not terminated:
            continue
        relink = [c for c in data["commits"] if c["tick"] == tick and c["source"] == "accounts" and c["record_id"] == account]
        crash = [c for c in data["crashes"] if c["tick"] == tick and c["point"].startswith("after_command:")]
        assert crash and relink[0]["deliver_at"] == [tick] and terminated[0]["deliver_at"] == [tick], (sid, tick)
        # What the account could do as the old subject, and what the new subject's own accounts could do, at tick - 1.
        allowed = set()
        for app in APPS:
            allowed |= oracle.allowed_set(tick - 1, app, oracle.universe(app, tick))
        held = {(q[1], q[2]) for q in allowed if q[0] == account and q[3] is None}
        own = {v["record_id"] for v in versions if v["source"] == "accounts" and not v["deleted"]
               and v["body"]["subject_id"] == new and v["record_id"] != account}  # fmt: skip
        shared = held & {(q[1], q[2]) for q in allowed if q[0] in own and q[3] is None}
        assert shared, (sid, tick, account, old, new)
        hits.append(int(crash[0]["point"].split(":")[1]))
    assert len(hits) == 1, (sid, hits)


def test_the_relink_crashes_of_g1_and_b02_use_different_command_counts(scenarios):
    """Catches both scenarios crashing after the same command: with different `k` at least one lands between the
    relink-related commands whatever the number of commands a controller issues in that invocation."""
    ks = {}
    for sid in ("G1", "B02"):
        data = load_json(scenarios, sid)
        for tick, account, old, _ in _relinks(scenarios, sid):
            if any(c["tick"] == tick and c["source"] == "hr" and c["record_id"] == old and c["body"]["status"] == "terminated"
                   for c in data["commits"]):  # fmt: skip
                ks[sid] = next(int(c["point"].split(":")[1]) for c in data["crashes"] if c["tick"] == tick)
    assert set(ks) == {"G1", "B02"} and ks["G1"] != ks["B02"], ks


def _late_pairs(scenarios: Path, sid: str) -> tuple[list[dict], list[dict]]:
    """The extensions and the supersedes of a scenario, found here from the commits (not through `detect_kinds`)."""
    data = load_json(scenarios, sid)
    world = world_of(sid)
    old_until = {v["record_id"]: v["body"]["valid_until"] for v in world if v["source"] == "exceptions"}
    effective = {}
    extensions, supersedes = [], []
    for c in data["commits"]:
        if c["source"] == "exceptions" and not c["deleted"]:
            prev = old_until.get(c["record_id"])
            if prev is not None and c["body"]["valid_until"] > prev and c["tick"] == prev - 1:
                extensions.append({"id": c["record_id"], "until": prev, "commit": c["tick"], "deliver": c.get("deliver_at")})
            old_until[c["record_id"]] = c["body"]["valid_until"]
        if c["source"] == "hr":
            if c["effective_at"] is not None and c["effective_at"] > c["tick"] and c["body"]["status"] == "terminated":
                effective[c["record_id"]] = c["effective_at"]
            elif c["record_id"] in effective and c["tick"] == effective[c["record_id"]] - 1 and c["body"]["status"] == "active":
                supersedes.append({"id": c["record_id"], "effective": effective[c["record_id"]], "commit": c["tick"],
                                   "deliver": c.get("deliver_at")})  # fmt: skip
    return extensions, supersedes


@pytest.mark.parametrize("sid", ["G2", "B01"])
def test_late_revision_episodes_sit_on_the_off_grid_boundaries(scenarios, sid):
    """Catches an extension or a supersede that is not committed one tick before the boundary and delivered one
    tick after it, or that sits on the timer grid of multiples of 5 (a controller that wakes every 5 ticks would
    then see the boundary and the revision in the same invocation), and a scenario that lacks either half."""
    extensions, supersedes = _late_pairs(scenarios, sid)
    assert extensions and supersedes, (sid, extensions, supersedes)
    for e in extensions:
        assert e["deliver"] == [e["until"] + 1] and e["commit"] == e["until"] - 1, e
        assert e["until"] % 5 != 0 and e["commit"] % 5 != 0, e
    for s in supersedes:
        assert s["deliver"] == [s["effective"] + 1] and s["commit"] == s["effective"] - 1, s
        assert s["effective"] % 5 != 0 and s["commit"] % 5 != 0, s


def test_public_scenarios_carry_neither_discriminating_kind(scenarios):
    """Catches a public scenario (P1, P2) that shows a relink with an old-subject change or a late revision: a
    solver reading it would learn the hidden episodes."""
    for sid in PUBLIC:
        found = detect_kinds(load_json(scenarios, sid), world_of(sid))
        assert not found & {"relink_with_old_subject_change", "late_exception_extension",
                            "late_termination_revision", "late_revision_near_boundary"}, sid  # fmt: skip
