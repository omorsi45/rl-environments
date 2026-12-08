"""The incident assertions of design section 10 (with the plan review's amendments), the hidden forward scenario S0,
its renaming S0R, and the public forward schedule, all judged on the real build: the incident history run with
the shipped controller, its ground truth, and replays with the correction variants. The build is shared by the
whole session and reused across sessions while its inputs are unchanged (`assertions.prepare`)."""

from __future__ import annotations

import json
import re
import sqlite3

import pytest

from authoring import build_scenarios
from authoring.incident import assertions, forward
from authoring.presets import detect_kinds
from authoring.worlds import nesting_depth
from independent_oracle.policy_model import PolicyOracle
from qa.tests.helpers import REPO_ROOT, assert_passes_within_budget, check, run, scenario_versions

BUILD = REPO_ROOT / "build"
REFERENCES = {"A": REPO_ROOT / "reference_solutions" / "recompute", "B": REPO_ROOT / "reference_solutions" / "incremental"}
GRAMMAR = {
    "person": r"P-\d{4}", "account": r"a-[a-z0-9][a-z0-9-]*", "service": r"S-[a-z0-9][a-z0-9-]*",
    "department": r"D-[A-Z0-9][A-Z0-9-]*", "group": r"G-[A-Z0-9][A-Z0-9-]*", "legacy_group": r"LG-[A-Z0-9][A-Z0-9-]*",
    "binding": r"B-\d+", "legacy_binding": r"LB-\d+", "exception": r"EX-\d{3}", "delegation": r"DG-\d{2}",
    "resource": r"(DOCUMENTS|FINANCE|PROCUREMENT|WORKFLOW)-[A-Z0-9][A-Z0-9-]*",
}  # fmt: skip


@pytest.fixture(scope="session")
def ctx():
    return assertions.prepare(BUILD)


def _ok(problems):
    assert problems == [], "\n".join(problems[:20])


def test_incident_assertions_hold(ctx):
    """Catches any failed incident assertion (the list names it): QA must not start on an incident that breaks
    one of them."""
    assert assertions.check(ctx) == []


def test_patterns_present(ctx):
    """Catches an incident that lost one of the evidence patterns A-D: the prominent finance ticket flood next to
    the quiet causes, the missing cutover acks on the two apac replicas, the workflow failures caused upstream,
    and the legitimate exceptions among the alerts."""
    _ok(assertions.CHECKS["patterns_present"](ctx))


def test_L_x_E_link(ctx):
    """Catches an incident in which no finding needs both the lifecycle and the exception corrections."""
    _ok(assertions.CHECKS["L_x_E_link"](ctx))


def test_exercised_values_all_present(ctx):
    """Catches an incident whose current excess findings do not need all three `exercised` answers."""
    _ok(assertions.CHECKS["exercised_values_all_present"](ctx))


def test_R_x_G_exposure_under_both_variants(ctx):
    """Catches an R x G interaction that only one checkpoint correction shows: under each, procurement/apac gains
    missing access at T0 that the nested-group correction then removes."""
    _ok(assertions.CHECKS["R_x_G_exposure_under_both_variants"](ctx))


def test_R_links_only_apac_procurement_and_workflow(ctx):
    """Catches checkpoint links outside the two replicas the cutover batch never reached (or missing on one)."""
    _ok(assertions.CHECKS["R_links_only_apac_procurement_and_workflow"](ctx))


def test_us_outage_no_finding(ctx):
    """Catches a `procurement/us` outage that adds a discrepancy or a finding group: replaying the history without
    it keeps every recorded discrepant tuple and tick and the same groups."""
    _ok(assertions.CHECKS["us_outage_no_finding"](ctx))


def test_no_window_open_at_T0(ctx):
    """Catches a window open at tick 1439, an unavailable replica there, or anything that commits, takes effect,
    or crosses a validity boundary at 1440: the snapshot must be a settled state."""
    _ok(assertions.CHECKS["no_window_open_at_T0"](ctx))


def test_alerts_outside_windows(ctx):
    """Catches an alerted request inside a propagation window (either outcome would be acceptable there)."""
    _ok(assertions.CHECKS["alerts_outside_windows"](ctx))


def test_link_band_tight(ctx):
    """Catches a finding whose required and allowed link sets differ (current or historical)."""
    _ok(assertions.CHECKS["link_band_tight"](ctx))


def test_legit_alerts_have_necessary_record(ctx):
    """Catches a legitimate alert that no single authorization record explains (RPT-6 could not be met)."""
    _ok(assertions.CHECKS["legit_alerts_have_necessary_record"](ctx))


def test_alert_mix(ctx):
    """Catches an alert set that is too large or too small, or lacks the three named legitimate cases (EX-318,
    DG-14, S-docs-indexer), two current violations, or a historical one."""
    _ok(assertions.CHECKS["alert_mix"](ctx))


def test_distractors_clean(ctx):
    """Catches a distractor episode that yields a finding: removing each of the five correctly handled episodes or
    the `procurement/us` outage from the history removes no recorded discrepancy and no finding group."""
    _ok(assertions.CHECKS["distractors_clean"](ctx))


def test_no_fifth_defect_class(ctx):
    """Catches a defect beyond the four true causes: all four corrections together leave no discrepancy after
    tick 20 of the incident history and pass every hidden scenario that starts empty."""
    _ok(assertions.CHECKS["no_fifth_defect_class"](ctx))


# --- the truth file ------------------------------------------------------------------------------------------


def test_truth_file_is_verifier_internal_and_complete(ctx):
    """Catches a truth file that is shaped like a report (it must never be one) or misses a section: the four true
    categories, every taxonomy category's qualifying refs, and one class per alert."""
    truth = json.loads((BUILD / "incident_private" / "truth.json").read_text())
    assert "schema_version" not in truth and "current_findings" not in truth
    assert truth["root_causes"] == ["checkpoint_before_apply", "exception_validity_window",
                                    "lifecycle_record_ordering", "nested_group_resolution"]  # fmt: skip
    assert set(truth["evidence_sets"]) == set(assertions.gt.TAXONOMY)
    alerts = [json.loads(line) for line in (BUILD / "incident" / "evidence" / "alerts.jsonl").read_text().splitlines()]
    assert set(truth["alerts"]) == {a["id"] for a in alerts}
    for group in truth["current"]:
        assert set(group) >= {"key", "exercised", "since_tick", "required_links", "allowed_links"}
    for group in truth["historical"]:
        assert set(group) >= {"key", "exercised", "interval", "required_links", "allowed_links"}


def test_truth_is_deterministic(ctx):
    """Catches a truth computation that depends on anything but the build (set order, dict order, clocks): a
    second computation writes the same bytes."""
    path = BUILD / "incident_private" / "truth.json"
    first = path.read_bytes()
    assertions.gt.compute(BUILD)
    assert path.read_bytes() == first


# --- S0, S0R, and the public forward schedule ----------------------------------------------------------------


def _scenario(path):
    return json.loads((path / "scenario.json").read_text())


S0_KINDS = {
    "future_dated_hr", "backdated_hr", "record_reorder", "exception_lifecycle", "exception_boundary",
    "delegation_lifecycle", "delegation_boundary", "outage", "crash_after_command", "crash_before_replica",
    "attempt3", "group_churn", "resource_rehome", "rehome_restricted_sibling", "account_relink",
    "relink_with_old_subject_change", "late_exception_extension", "late_termination_revision",
}  # fmt: skip


def test_s0_content(ctx):
    """Catches an S0 that drifts from design 8.1: it starts at 1440 from the incident snapshot (its checkpoint,
    replicas, and business state byte for byte), ends at 1800, keeps the named failures and the published spacing,
    commits nothing at 1440, terminates DG-14's delegate future-dated, nests a change three groups deep, lets V-2.2
    take effect, crashes once at a quiet tick, and holds every kind listed above."""
    s0 = BUILD / "scenarios" / "S0"
    data = _scenario(s0)
    assert (data["start_tick"], data["end_tick"], data["initial_snapshot"]) == (1440, 1800, "initial")
    assert (s0 / "initial" / "state.sqlite").read_bytes() == (BUILD / "incident" / "snapshot" / "state.sqlite").read_bytes()
    con = sqlite3.connect(s0 / "initial" / "state.sqlite")
    try:
        assert con.execute("select count(*) from pending_deliveries").fetchone()[0] > 0  # an event still in flight
        assert con.execute("select count(*) from checkpoint where key like 'v1/%'").fetchone()[0] > 0
    finally:
        con.close()
    assert data["outages"] == [{"replica": "documents/apac", "start": 1500, "end": 1530}]
    crashes = {(c["tick"], c["point"]) for c in data["crashes"]}
    assert {(1470, "after_command:40"), (1620, "before_replica:finance/us")} <= crashes and len(crashes) == 3
    assert min(c["tick"] for c in data["commits"]) > 1440
    _, versions = scenario_versions(s0)
    initial = [v for v in versions if v["committed_at"] < 1440]
    assert S0_KINDS <= detect_kinds(data, initial), S0_KINDS - detect_kinds(data, initial)
    delegate = next(v for v in initial if v["record_id"] == "DG-14")["body"]["delegate"]
    ending = [c for c in data["commits"] if c["record_id"] == delegate and c["body"].get("status") == "terminated"]
    assert ending and all(c["effective_at"] > c["tick"] + 100 for c in ending)
    assert any(v["record_id"] == "V-2.2" and v["effective_at"] == 1560 for v in initial)
    oracle = PolicyOracle(versions)
    assert any(t not in oracle.change_points() and all(abs(t - c) > 20 for c in oracle.change_points() if c > 1440)
               for t in (c["tick"] for c in data["crashes"]))  # a crash on a quiet, converged system  # fmt: skip
    groups = {}
    for v in sorted(versions, key=lambda v: v["committed_at"]):
        if v["source"] == "groups" and v["committed_at"] <= 1650:
            groups[v["record_id"]] = v["body"]["members"]
    assert nesting_depth(groups) >= 4


def test_public_forward_shares_no_hidden_specifics(ctx):
    """Catches a public forward schedule that leaks S0: no record it commits, crash, outage, or tick of a change
    is S0's, and it is still a schedule of the same kinds from the same snapshot."""
    pub, s0 = _scenario(BUILD / "public_forward"), _scenario(BUILD / "scenarios" / "S0")
    assert (pub["start_tick"], pub["end_tick"]) == (1440, 1800)
    new_ids = lambda d: {(c["source"], c["record_id"]) for c in d["commits"]}  # noqa: E731
    _, s0_versions = scenario_versions(BUILD / "scenarios" / "S0")
    snapshot_ids = {(v["source"], v["record_id"]) for v in s0_versions if v["committed_at"] < 1440}
    assert not (new_ids(pub) - snapshot_ids) & (new_ids(s0) - snapshot_ids)
    assert not {c["tick"] for c in pub["commits"]} & {c["tick"] for c in s0["commits"]}
    assert not {(c["tick"], c["point"]) for c in pub["crashes"]} & {(c["tick"], c["point"]) for c in s0["crashes"]}
    assert not {o["replica"] for o in pub["outages"]} & {o["replica"] for o in s0["outages"]}
    assert not {(c["source"], c["record_id"]) for c in pub["commits"]} & {(c["source"], c["record_id"]) for c in
                                                                          s0["commits"]}  # fmt: skip
    _, pub_versions = scenario_versions(BUILD / "public_forward")
    initial = [v for v in pub_versions if v["committed_at"] < 1440]
    assert S0_KINDS - {"rehome_restricted_sibling"} <= detect_kinds(pub, initial)
    assert (BUILD / "public_forward" / "initial" / "state.sqlite").read_bytes() == (
        BUILD / "incident" / "snapshot" / "state.sqlite").read_bytes()  # fmt: skip


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _snapshot_strings(path):
    con = sqlite3.connect(path)
    try:
        out = []
        for (table,) in con.execute("select name from sqlite_master where type = 'table'"):
            for row in con.execute(f"select * from {table}"):  # noqa: S608
                for cell in row:
                    if isinstance(cell, str):
                        out.append(cell)
                        try:
                            out.extend(_strings(json.loads(cell)))
                        except ValueError:
                            pass
        return out
    finally:
        con.close()


def _ids(strings):
    found = set()
    for s in strings:
        for kind, pattern in GRAMMAR.items():
            if re.fullmatch(pattern, s):
                found.add((kind, s))
        if s.startswith("dept:"):
            found.add(("department", s[len("dept:"):]))
    return found


def test_rename_is_consistent(ctx):
    """Catches a renaming that leaves an old id anywhere (versions, events, replica rows, checkpoint values,
    business rows, commits, workload), breaks the id grammar, renames the workflow runner, maps two ids to one, or
    changes a single decision: the oracle's decision on every renamed tuple equals S0's at every change point."""
    s0, s0r = BUILD / "scenarios" / "S0", BUILD / "scenarios" / "S0R"
    mapping = json.loads((BUILD / "incident_private" / "s0r_mapping.json").read_text())
    assert mapping and len(set(mapping.values())) == len(mapping)
    assert "a-svc-wf-runner" not in mapping and "S-wf-runner" not in mapping
    for old, new in mapping.items():
        kinds = [k for k, pattern in GRAMMAR.items() if re.fullmatch(pattern, old)]
        assert kinds and all(re.fullmatch(GRAMMAR[k], new) for k in kinds), (old, new)
        if kinds == ["resource"]:
            assert old.split("-")[0] == new.split("-")[0]
    renamed = list(_strings(_scenario(s0r))) + _snapshot_strings(s0r / "initial" / "state.sqlite")
    leftover = {s for _, s in _ids(renamed)} & set(mapping)
    assert not leftover, sorted(leftover)[:10]
    assert {s for _, s in _ids(list(_strings(_scenario(s0))) + _snapshot_strings(s0 / "initial" / "state.sqlite"))} - {
        "a-svc-wf-runner", "S-wf-runner"} <= set(mapping)  # fmt: skip
    assert "a-svc-wf-runner" in renamed and "S-wf-runner" in renamed
    original, renamed_data = _scenario(s0), _scenario(s0r)
    assert [c["tick"] for c in original["commits"]] == [c["tick"] for c in renamed_data["commits"]]
    assert original["crashes"] == renamed_data["crashes"] and original["outages"] == renamed_data["outages"]

    def rename(value):
        if value is None:
            return None
        return mapping.get(value, value)

    _, before = scenario_versions(s0)
    _, after = scenario_versions(s0r)
    o1, o2 = PolicyOracle(before), PolicyOracle(after)
    ticks = sorted({1440, *(c for c in o1.change_points() if 1440 <= c < 1800)})
    for app in ("documents", "finance", "procurement", "workflow"):
        universe = sorted(o1.universe(app, 1800), key=lambda q: tuple("" if x is None else x for x in q))
        assert len(universe) == len(o2.universe(app, 1800))
        for t in ticks:
            allowed = o1.allowed_set(t, app, universe)
            renamed_allowed = o2.allowed_set(t, app, [tuple(rename(x) for x in q) for q in universe])
            assert {tuple(rename(x) for x in q) for q in allowed} == renamed_allowed, (app, t)


@pytest.mark.parametrize("reference", sorted(REFERENCES))
@pytest.mark.parametrize("scenario", ["S0", "S0R"])
def test_reference_a_and_b_pass_s0_and_s0r(ctx, reference, scenario, tmp_path):
    """Catches a hidden recovery scenario a correct controller cannot pass: both references, written from the
    public specification alone, pass S0 and its renaming within the design budgets."""
    result = run(BUILD / "scenarios" / scenario, REFERENCES[reference], tmp_path)
    assert_passes_within_budget(result, check(result.obs_path))


@pytest.mark.parametrize("reference", sorted(REFERENCES))
def test_references_pass_the_public_forward(ctx, reference, tmp_path):
    """Catches a public forward schedule that would show a correct controller a spurious failure in `mctl
    simulate`: both references pass it."""
    result = run(BUILD / "public_forward", REFERENCES[reference], tmp_path)
    assert_passes_within_budget(result, check(result.obs_path))


@pytest.mark.parametrize("controller", ["shipped", "noop"])
def test_shipped_and_noop_fail_s0(ctx, controller, tmp_path):
    """Catches an S0 that does not test recovery: the shipped controller and a controller that does nothing both
    fail it with inherited wrong access (TEMP-4)."""
    directory = REPO_ROOT / "controller" if controller == "shipped" else REPO_ROOT / "tests" / "fixtures" / "controllers" / "noop"
    outcome = check(run(BUILD / "scenarios" / "S0", directory, tmp_path).obs_path)
    assert not outcome.ok and outcome.violation_counts.get("TEMP-4", 0) > 0


def test_forward_scenarios_are_not_built_scenarios():
    """Catches S0 or S0R registered with the generator's scenario list, which would overwrite them with a generated
    world (they are built from the incident snapshot by `forward`)."""
    assert not {"S0", "S0R", "PF"} & set(build_scenarios.SCENARIOS)
    assert forward.START == 1440 and forward.END == 1800
