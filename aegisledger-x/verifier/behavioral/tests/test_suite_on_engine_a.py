"""The hidden behavioral suite (fixed scenarios and exhaustive single crashes) against engines."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from verifier.behavioral import cases, run_suite
from verifier.behavioral.templates import TEMPLATES

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _run_cli(binary, out, *extra):
    return subprocess.run(
        [sys.executable, "-m", "verifier.behavioral.run_suite", "--bin", str(binary), "--out", str(out), *extra],
        capture_output=True, text=True, cwd=_REPO_ROOT, timeout=900)


@pytest.fixture(scope="module")
def engine_a_results(engine_a_bin, tmp_path_factory):
    out = tmp_path_factory.mktemp("suite") / "results.json"
    result = _run_cli(engine_a_bin, out)
    return result, json.loads(out.read_text())


def test_suite_passes_on_engine_a(engine_a_results):
    result, data = engine_a_results
    assert data["failures"] == [], data["failures"][:5]
    assert data["passed"] == data["total"]
    assert data["total"] >= 300
    assert data["seconds"] <= 120
    assert result.returncode == 0
    assert set(data["families"]) == {"fixed", "single"}
    assert sum(f["total"] for f in data["families"].values()) == data["total"]
    assert sum(f["passed"] for f in data["families"].values()) == data["passed"]
    assert data["deduplicated"] >= 1
    assert "fixed" in result.stdout and "single" in result.stdout  # per-family counts are printed


def test_toy_engine_fails_the_fixed_family(toy_bin, tmp_path):
    out = tmp_path / "results.json"
    result = _run_cli(toy_bin, out, "--only", "fixed")
    data = json.loads(out.read_text())
    assert result.returncode == 1
    assert data["total"] >= 15
    assert data["passed"] < data["total"]
    assert data["failures"]
    assert all(set(f) == {"case", "message"} for f in data["failures"])
    assert list(data["families"]) == ["fixed"]


def test_only_filters_by_case_id_prefix(engine_a_bin, tmp_path):
    out = tmp_path / "results.json"
    result = _run_cli(engine_a_bin, out, "--only", "single:T5:op0:")
    data = json.loads(out.read_text())
    assert result.returncode == 0
    assert 0 < data["total"] < 40
    assert data["passed"] == data["total"]


def test_only_matching_nothing_is_an_error_not_a_pass(engine_a_bin, tmp_path):
    out = tmp_path / "results.json"
    result = _run_cli(engine_a_bin, out, "--only", "no-such-family")
    assert result.returncode == 2
    assert json.loads(out.read_text())["total"] == 0


def test_templates_are_the_design_templates_verbatim():
    assert list(TEMPLATES) == ["T1", "T2", "T3", "T4", "T5"]
    assert TEMPLATES["T1"] == ["commit 1 0=1,1=2", "commit 2 0=3", "commit 1 0=9", "commit 3 -",
                               "snapshot", "commit 4 1=5", "read 0", "audit"]
    assert TEMPLATES["T2"] == ["commit 1 0=1", "snapshot", "commit 2 1=2", "snapshot", "commit 3 0=3",
                               "snapshot", "compact 2", "commit 4 2=4", "compact 3", "commit 1 0=7",
                               "readat 1 0", "readat 2 1", "audit"]
    assert TEMPLATES["T3"] == ["commit 1 0=1", "commit 2 0=2", "compact 2", "commit 3 1=3",
                               "commit 4 0=4", "compact 4", "read 0", "audit"]
    assert TEMPLATES["T4"] == ["commit 1 0=1", "checkpoint", "commit 2 1=1", "checkpoint", "snapshot",
                               "checkpoint", "compact 1", "checkpoint", "readat 2 1"]
    assert TEMPLATES["T5"] == ["snapshot", "compact 0", "commit 1 0=1", "compact 0", "compact 5",
                               "readat 0 0", "readat 2 0", "audit"]


def test_fixed_cases_cover_the_required_scenarios():
    fixed = cases.fixed_cases()
    assert 15 <= len(fixed) <= 40
    ids = [c.case_id for c in fixed]
    assert len(set(ids)) == len(ids)
    assert all(i.startswith("fixed:") for i in ids)
    assert all(c.flags == {"check_each_op": True, "check_commit_bound": True} for c in fixed)
    lines = {line for c in fixed for spec in c.scenario for line in spec.get("ops", [])}
    assert "commit 5 0=1,0=2" in lines
    # compaction below the horizon, beyond the log, at the horizon, a pinned snapshot read below it
    assert {"compact 1", "compact 9", "compact 0"} <= lines
    assert any("readat 0 0" in c.scenario[0]["ops"] for c in fixed)
    assert any(len(c.scenario) >= 5 for c in fixed)  # restarts between every operation


def test_case_ids_follow_the_documented_shape(engine_a_bin, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    single = list(cases.single_crash_cases(engine_a_bin, work, only="single:T5:op0:"))
    assert single
    for case in single:
        parts = case.case_id.split(":")
        assert parts[:3] == ["single", "T5", "op0"]
        assert parts[3].startswith("k") and parts[3][1:].isdigit()
        assert parts[4] in {"torn", "plain"}
        assert parts[5] in {"same", "fresh"}
        assert parts[6] in {"recover-first", "direct"}
    # each crashed state has both follow-up variants, and they share the crashed state
    by_state = {}
    for case in single:
        by_state.setdefault(case.case_id.rsplit(":", 1)[0], []).append(case)
    assert all(len(v) == 2 and v[0].start is v[1].start for v in by_state.values())


def test_single_crash_cases_for_one_op_enumerate_every_cut_point(engine_a_bin, tmp_path):
    """T1 op 0 is the first op of its process on an empty disk: its cut list is the boot's recovery
    writes then the commit's own writes, so K runs from 0 to that length, torn or not."""
    work = tmp_path / "w"
    work.mkdir()
    single = list(cases.single_crash_cases(engine_a_bin, work, only="single:T1:op0:"))
    ks = sorted({int(c.case_id.split(":")[3][1:]) for c in single})
    assert ks == list(range(len(ks))) and len(ks) >= 2
    assert {c.case_id.split(":")[4] for c in single} == {"torn", "plain"}


class _FakeTrace:
    class checker:
        candidates = frozenset({1})


def _fake_case(case_id, scenario, tmp_path, disk=(("x",),)):
    start = cases.Start(data=tmp_path, trace=_FakeTrace, disk=disk, failures=[])
    return cases.Case(case_id, scenario, {}, start)


def test_dedup_counts_equal_states_as_passed_only_if_the_first_passes(tmp_path):
    runs = []

    def fake_run(binary, case, work):
        runs.append(case.case_id)
        return ["boom"] if case.case_id == "single:a" else []

    same = [{"ops": ["audit"]}]
    group = [_fake_case("single:a", same, tmp_path), _fake_case("single:b", same, tmp_path),
             _fake_case("single:c", [{"ops": ["read 0"]}], tmp_path),
             _fake_case("single:d", [{"ops": ["read 0"]}], tmp_path)]
    results = run_suite.run_cases("bin", group, tmp_path, run_case=fake_run)
    assert runs == ["single:a", "single:c"]  # b and d are not run
    assert results.deduplicated == 2
    assert {f["case"] for f in results.failures} == {"single:a", "single:b"}
    assert results.total == 4 and results.passed == 2  # d passes because c passed
    assert results.families == {"single": {"passed": 2, "total": 4}}


def test_different_disks_or_candidates_are_not_deduplicated(tmp_path):
    runs = []

    def fake_run(binary, case, work):
        runs.append(case.case_id)
        return []

    same = [{"ops": ["audit"]}]
    other = _fake_case("single:b", same, tmp_path, disk=(("y",),))
    results = run_suite.run_cases("bin", [_fake_case("single:a", same, tmp_path), other], tmp_path,
                                  run_case=fake_run)
    assert runs == ["single:a", "single:b"] and results.deduplicated == 0


def test_a_failing_start_is_never_deduplicated(tmp_path):
    bad = cases.Start(data=tmp_path, trace=_FakeTrace, disk=None, failures=["process 0: boom"])
    group = [cases.Case(f"single:{n}", [], {}, bad) for n in "ab"]
    results = run_suite.run_cases("bin", group, tmp_path)
    assert results.deduplicated == 0 and results.passed == 0
    assert [f["message"] for f in results.failures] == ["process 0: boom"] * 2


def test_an_exception_in_a_case_is_an_infrastructure_failure(tmp_path):
    def broken(binary, case, work):
        raise RuntimeError("scratch vanished")

    results = run_suite.run_cases("bin", [cases.Case("fixed:x", [], {})], tmp_path, run_case=broken)
    assert results.passed == 0
    assert results.failures[0]["message"].startswith("infrastructure:")
