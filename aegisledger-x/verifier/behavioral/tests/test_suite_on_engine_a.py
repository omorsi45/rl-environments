"""The hidden behavioral suite (fixed, single-crash, second-crash, interrupted-recovery and
property families) against engines."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from independent_oracle import scenario_runner
from independent_oracle.scenario_runner import TraceError, run_scenario, trace_writes
from verifier.behavioral import cases, property_cases, run_suite
from verifier.behavioral.cases import Limits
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


@pytest.mark.slow
def test_suite_passes_on_engine_a(engine_a_results):
    result, data = engine_a_results
    assert data["failures"] == [], data["failures"][:5]
    assert data["passed"] == data["total"]
    assert data["total"] >= 1000
    limit = float(os.environ.get("AEGIS_SUITE_MAX_SECONDS", "300"))
    print(f"suite wall time: {data['seconds']} s (limit {limit} s, AEGIS_SUITE_MAX_SECONDS)")
    assert data["seconds"] <= limit, f"{data['seconds']} s > {limit} s"
    assert data["capped"] == [], data["capped"]  # engine A stays under the default --max-writes
    assert result.returncode == 0
    assert set(data["families"]) == {"fixed", "single", "second", "interrupted", "property"}
    assert {k: data["families"]["property"][k] for k in ("passed", "total")} == {"passed": 1, "total": 1}
    assert sum(f["total"] for f in data["families"].values()) == data["total"]
    assert sum(f["passed"] for f in data["families"].values()) == data["passed"]
    assert data["deduplicated"] >= 1
    for family in ("fixed", "single", "second", "interrupted", "property"):  # counts and seconds
        assert re.search(rf"^{family}: \d+/\d+ passed.*\d+(\.\d+)?s", result.stdout, re.MULTILINE), result.stdout
        assert data["families"][family]["seconds"] >= 0
    print(result.stdout)  # shown with `pytest -s`: per-family counts and seconds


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


def _ids(single):
    """Parse `single:<T>:op<i>:k<K>:<torn>:<style>:<variant>` ids into tuples."""
    out = []
    for c in single:
        parts = c.case_id.split(":")
        out.append((int(parts[3][1:]), parts[4], parts[5], parts[6]))
    return out


def test_single_crash_cases_for_one_op_enumerate_every_cut_point(engine_a_bin, tmp_path):
    """T1 op 0 is the first op of its process on an empty disk: its cut list is the boot's recovery
    writes then the commit's own writes, so K runs from 0 to the traced length, torn or not."""
    work = tmp_path / "w"
    work.mkdir()
    ops = TEMPLATES["T1"]
    empty = tmp_path / "empty"
    (empty / "data").mkdir(parents=True)
    n = trace_writes(engine_a_bin, empty / "data", ops[:1], 0)
    single = list(cases.single_crash_cases(engine_a_bin, work, only="single:T1:op0:"))
    rows = _ids(single)
    ks = sorted({k for k, _, _, _ in rows})
    assert ks == list(range(n + 1)) and max(ks) == n and n >= 2
    for k in ks:  # both torn values for every K
        assert {t for kk, t, _, _ in rows if kk == k} == {"torn", "plain"}


def test_single_crash_cases_cover_both_prefix_styles_with_the_recovery_write(engine_a_bin, tmp_path):
    """T1 op 1 (`commit 2 0=3`): in the `same` style memory is live so only the commit's append is
    cut; in the `fresh` style a new process boots first, so the recovery write is cut as well."""
    ops = TEMPLATES["T1"]
    work = tmp_path / "w"
    work.mkdir()
    same_dir = tmp_path / "same"
    (same_dir / "data").mkdir(parents=True)
    n_same = trace_writes(engine_a_bin, same_dir / "data", ops[:2], 1)
    prefix = run_scenario(engine_a_bin, [cases.clean(ops[0])], tmp_path / "fresh")
    assert not prefix.failures
    n_fresh = trace_writes(engine_a_bin, tmp_path / "fresh" / "data", [ops[1]], 0)
    assert n_fresh == n_same + 1  # engine A's recovery issues one write

    single = list(cases.single_crash_cases(engine_a_bin, work, only="single:T1:op1:"))
    rows = _ids(single)
    for style, n in (("same", n_same), ("fresh", n_fresh)):
        ks = sorted({k for k, _, st, _ in rows if st == style})
        assert ks == list(range(n + 1)), (style, ks)
        for k in ks:
            assert {t for kk, t, st, _ in rows if kk == k and st == style} == {"torn", "plain"}
    assert {v for _, _, _, v in rows} == {"direct", "recover-first"}


def test_dedup_key_separates_cases_with_different_flags(tmp_path):
    scenario = [{"ops": ["audit"]}]
    start = cases.Start(data=tmp_path, trace=_FakeTrace, disk=(("x",),), failures=[])
    plain = cases.Case("single:a", scenario, {}, start)
    flagged = cases.Case("single:b", scenario, {"check_each_op": True}, start)
    assert cases.dedup_key(plain) != cases.dedup_key(flagged)
    assert cases.dedup_key(plain) == cases.dedup_key(cases.Case("single:c", scenario, {}, start))


class _FakeTrace:
    class checker:
        candidates = frozenset({1})


def _fake_case(case_id, scenario, tmp_path, disk=(("x",),)):
    start = cases.Start(data=tmp_path, trace=_FakeTrace, disk=disk, failures=[])
    return cases.Case(case_id, scenario, {}, start)


def test_distinct_keeps_states_with_equal_disk_and_candidates_but_different_follow_ups(tmp_path):
    """States are merged only when disk, candidates and the follow-up scenario all agree."""
    start = cases.Start(data=tmp_path, trace=_FakeTrace, disk=(("x",),), failures=[])
    same_a = cases.CrashedState("T1:op0:k0:plain:same", "T1", 0, start)
    same_b = cases.CrashedState("T1:op0:k0:torn:same", "T1", 0, start)
    other = cases.CrashedState("T1:op1:k0:plain:same", "T1", 1, start)
    kept = list(cases._distinct([same_a, same_b, other]))
    assert kept == [same_a, other]  # op 1 has a different follow-up (a commit of another id)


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


def test_run_suite_never_wipes_an_existing_work_directory(engine_a_bin, tmp_path):
    work = tmp_path / "scratch"
    work.mkdir()
    keep = work / "keep.txt"
    keep.write_text("precious")
    sub = work / "other-dir"
    sub.mkdir()
    (sub / "f").write_text("x")
    out = tmp_path / "results.json"
    result = _run_cli(engine_a_bin, out, "--only", "single:T5:op0:", "--work", str(work))
    assert result.returncode == 0, result.stdout + result.stderr
    assert keep.read_text() == "precious" and (sub / "f").read_text() == "x"
    assert sorted(p.name for p in work.iterdir()) == ["keep.txt", "other-dir"]  # its own subdirectory is removed


def test_second_crash_cases_shape(engine_a_bin, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    second = list(cases.second_crash_cases(engine_a_bin, work, only="second:T1:op1:"))
    assert second
    kinds = set()
    for case in second:
        parts = case.case_id.split(":")
        assert parts[:3] == ["second", "T1", "op1"]
        assert parts[3].startswith("k") and parts[4] in {"torn", "plain"} and parts[5] in {"same", "fresh"}
        kinds.add(parts[6])
        assert parts[7].startswith("k") and parts[8] in {"torn", "plain"}
        assert parts[9] in {"direct", "recover-first", "boot"}
        crash = case.scenario[0]["crash"]
        assert case.scenario[0]["ops"] and crash["op"] == 0
    assert kinds == {"commit", "snapshot", "compact"}
    # every second crash cut point 0..n and both torn values appear for each op
    for kind in kinds:
        rows = {(c.case_id.split(":")[7], c.case_id.split(":")[8]) for c in second if c.case_id.split(":")[6] == kind}
        ks = {int(k[1:]) for k, _ in rows}
        assert ks == set(range(max(ks) + 1))
        assert {t for _, t in rows} == {"torn", "plain"}
    # the largest K is the traced write count of that op on its crashed state (recovery writes included)
    for kind in kinds:
        of_kind = [c for c in second if c.case_id.split(":")[6] == kind]
        top = max(int(c.case_id.split(":")[7][1:]) for c in of_kind)
        case = next(c for c in of_kind if int(c.case_id.split(":")[7][1:]) == top)
        op_line = case.scenario[0]["ops"][0]
        assert top == trace_writes(engine_a_bin, case.start.data, [op_line], 0), (kind, top)


def test_second_crash_family_passes_on_engine_a_for_one_template_op(engine_a_bin, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    results = run_suite.run_cases(engine_a_bin, cases.second_crash_cases(engine_a_bin, work / "s", only="second:T2:op6:"),
                                  work)
    assert results.total > 20 and results.passed == results.total, results.failures[:3]


def test_interrupted_recovery_cases_shape(engine_a_bin, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    rec = list(cases.interrupted_recovery_cases(engine_a_bin, work, only="interrupted:T1:op1:"))
    assert rec
    lengths = set()
    for case in rec:
        parts = case.case_id.split(":")
        assert parts[:3] == ["interrupted", "T1", "op1"]
        rounds = parts[6].split("-")
        lengths.add(len(rounds))
        assert all(r[0] == "k" and r[-1] in "pt" and r[1:-1].isdigit() for r in rounds), parts[6]
        assert parts[7] in {"direct", "recover-first", "boot"}
        assert [p for p in case.scenario if "recover" in p or "ops" in p]
    assert lengths == {2, 3}  # pairs and triples
    # for T1 op 1 (`same` style, plain): for every crashed state with a case, the K1 set is 0..n_rec of
    # that state and, per K1, the K2 set is 0..n_rec of the state K1 leaves (both counts traced here)
    ops = TEMPLATES["T1"]
    checked = 0
    by_state = {}
    for case in rec:
        parts = case.case_id.split(":")
        if parts[5] != "same" or parts[4] != "plain":
            continue
        rounds = parts[6].split("-")
        if len(rounds) == 2:
            by_state.setdefault(int(parts[3][1:]), {}).setdefault(int(rounds[0][1:-1]), set()).add(int(rounds[1][1:-1]))
    assert by_state
    for k, by_k1 in by_state.items():
        root = tmp_path / f"state{k}"
        crash = {"op": 1, "k": k, "torn": False}
        trace = run_scenario(engine_a_bin, [{"ops": ops[:2], "crash": crash}], root)
        assert not trace.failures
        n_rec = cases._recovery_writes(engine_a_bin, root / "data")
        assert set(by_k1) == set(range(n_rec + 1)), (k, n_rec, sorted(by_k1))
        for k1, k2s in by_k1.items():
            child = tmp_path / f"state{k}-{k1}"
            shutil.copytree(root, child)
            run_scenario(engine_a_bin, [{"recover": {"k": k1, "torn": False}}], child, resume=trace)
            n_child = cases._recovery_writes(engine_a_bin, child / "data")
            assert k2s == set(range(n_child + 1)), (k, k1, n_child, sorted(k2s))
            checked += 1
    assert checked > 0


def test_interrupted_recovery_family_passes_on_engine_a_for_one_template_op(engine_a_bin, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    results = run_suite.run_cases(
        engine_a_bin, cases.interrupted_recovery_cases(engine_a_bin, work / "s", only="interrupted:T2:op6:"), work)
    assert results.total > 50 and results.passed == results.total, results.failures[:3]


@pytest.mark.slow
def test_second_and_interrupted_counts_stay_in_budget(engine_a_bin, tmp_path):
    """Design budget: second crash <= 1500 and interrupted recovery <= 4000 scenarios before dedup
    (a scenario is one crash-spec path, not one follow-up variant)."""
    work = tmp_path / "w"
    work.mkdir()
    second = {c.case_id.rsplit(":", 1)[0] for c in cases.second_crash_cases(engine_a_bin, work / "a")}
    interrupted = {c.case_id.rsplit(":", 1)[0] for c in cases.interrupted_recovery_cases(engine_a_bin, work / "b")}
    print(f"second: {len(second)} scenarios, interrupted: {len(interrupted)} scenarios before dedup")
    assert 0 < len(second) <= 1500
    assert 0 < len(interrupted) <= 4000


def test_property_family_reports_a_shrunk_scenario_for_the_toy_engine(toy_bin, tmp_path):
    out = list(property_cases.property_cases(toy_bin, tmp_path))
    assert [c.case_id for c in out] == ["property:shrunk"]
    results = run_suite.run_cases(toy_bin, out, tmp_path)
    assert results.passed == 0
    message = results.failures[0]["message"]
    marker = "shrunk scenario: "
    assert marker in message
    scenario = json.loads(message.split(marker, 1)[1])
    assert isinstance(scenario, list) and 1 <= len(scenario) <= 4
    replay = run_scenario(toy_bin, scenario, tmp_path / "replay", check_each_op=True, check_commit_bound=True)
    assert replay.failures  # the printed scenario reproduces a failure


def _generated_histories(max_examples=150):
    from hypothesis import given, settings

    seen = []

    @settings(derandomize=True, max_examples=max_examples, database=None, deadline=None)
    @given(property_cases.histories())
    def check(history):
        seen.append(history)

    check()
    assert seen
    return seen


def _parse_commit(line):
    """(id, valid) of a `commit <id> <writes>` line: valid is non-empty with distinct keys."""
    _, txn_id, writes = line.split(" ")
    if writes == "-":
        return int(txn_id), False
    keys = [pair.split("=")[0] for pair in writes.split(",")]
    return int(txn_id), len(keys) == len(set(keys))


def test_property_generator_bounds():
    """Drawn processes: 1 to 4, each a recover or 1..8 ops; at most 4 crashes; keys 0..3, ids 1..6,
    values 0..9. The last process is always the clean final observation."""
    for history in _generated_histories():
        assert 2 <= len(history) <= 5
        drawn = history[:-1]
        assert sum(1 for p in history if p["frac"] is not None) <= 4
        for process in drawn:
            assert process["recover"] or 1 <= len(process["ops"]) <= 8
            for line in process["ops"]:
                tokens = line.split(" ")
                if tokens[0] == "commit" and tokens[2] != "-":
                    assert 1 <= int(tokens[1]) <= 6
                    for pair in tokens[2].split(","):
                        key, value = pair.split("=")
                        assert 0 <= int(key) <= 3 and 0 <= int(value) <= 9
                if tokens[0] == "read":
                    assert 0 <= int(tokens[1]) <= 3
            if process["frac"] is not None:
                assert 0 <= process["frac"] < 1
                if not process["recover"]:
                    assert 0 <= process["crash_op"] < len(process["ops"])


def test_property_generator_commits_are_mostly_valid():
    """About one commit in nine is an invalid form (`-` or a repeated key); the rest are valid."""
    commits = [_parse_commit(line) for h in _generated_histories() for p in h[:-1] for line in p["ops"]
               if line.startswith("commit ")]
    invalid = sum(1 for _, ok in commits if not ok)
    assert len(commits) > 300
    assert 0 < invalid / len(commits) <= 0.25, (invalid, len(commits))


def test_property_generator_compact_and_readat_targets_track_the_effective_length():
    """The effective length counts valid commits with an id not drawn before; `compact` targets are
    0..length plus a rare length + 1, `readat` snapshot numbers are 0..length + 1."""
    compacts, over, readats = [], 0, set()
    for history in _generated_histories():
        length, ids = 0, set()
        for process in history[:-1]:
            for line in process["ops"]:
                tokens = line.split(" ")
                if tokens[0] == "commit":
                    txn_id, ok = _parse_commit(line)
                    if ok and txn_id not in ids:
                        ids.add(txn_id)
                        length += 1
                elif tokens[0] == "compact":
                    target = int(tokens[1])
                    assert 0 <= target <= length + 1, (line, length)
                    compacts.append(target)
                    over += target == length + 1
                elif tokens[0] == "readat":
                    assert 0 <= int(tokens[1]) <= length + 1, (line, length)
                    readats.add(int(tokens[1]) - length)
    assert len(compacts) > 100
    assert 0 < over / len(compacts) < 0.4
    assert len(readats) >= 3  # snapshot numbers range over several positions relative to the length


def test_property_generator_has_two_op_choices_each_for_compact_and_snapshot():
    kinds = [line.split(" ")[0] for h in _generated_histories() for p in h[:-1] for line in p["ops"]]
    for kind in ("compact", "snapshot"):
        assert kinds.count(kind) >= kinds.count("audit") + kinds.count("checkpoint") - 40, kind
    assert kinds.count("compact") > kinds.count("checkpoint") and kinds.count("snapshot") > kinds.count("audit")


def test_property_generator_crashes_in_a_writing_op_when_there_is_one():
    writing = ("commit", "snapshot", "compact")
    seen_crash = 0
    for history in _generated_histories():
        for process in history:
            if process["recover"] or process["crash_op"] is None:
                continue
            seen_crash += 1
            if any(line.split(" ")[0] in writing for line in process["ops"]):
                assert process["ops"][process["crash_op"]].split(" ")[0] in writing, process
    assert seen_crash > 50


def test_property_generator_ends_with_a_clean_observation_of_every_key_and_snapshot():
    for history in _generated_histories():
        last = history[-1]
        assert last["frac"] is None and last["crash_op"] is None and not last["recover"] and not last["torn"]
        length, ids = 0, set()
        for process in history[:-1]:
            for line in process["ops"]:
                if line.startswith("commit "):
                    txn_id, ok = _parse_commit(line)
                    if ok and txn_id not in ids:
                        ids.add(txn_id)
                        length += 1
        expected = (["audit"] + [f"read {k}" for k in range(4)]
                    + [f"readat {s} {k}" for s in range(length + 2) for k in range(4)])
        assert last["ops"] == expected


def test_property_generator_sometimes_draws_an_interrupted_recover_process():
    recovers = [p for h in _generated_histories() for p in h if p["recover"]]
    assert 10 < len(recovers) < 150
    assert all(p["ops"] == [] and 0 <= p["frac"] < 1 and p["crash_op"] is None for p in recovers)
    assert {p["torn"] for p in recovers} == {False, True}


# ----------------------------------------------------------------------------- post-crash checks


def test_follow_up_write_process_is_checked_with_two_bounded_commits_after_the_fresh_one():
    """After a crash the engine boots on the first op of the write process; the commits at index 1
    and 2 are bounded and every op's disk is checked. The observation process stays unchecked."""
    for name in ("T1", "T2", "T3", "T5"):
        ops = TEMPLATES[name]
        for i, line in enumerate(ops):
            follow_ups = cases._follow_ups(ops, i, boot=True)
            assert set(follow_ups) == {"direct", "recover-first", "boot"}
            for kind in ("direct", "recover-first"):
                write, observation = follow_ups[kind][-2:]
                assert write["checks"] is True and write["crash"] is None
                assert "checks" not in observation and observation["ops"][0] == "audit"
                lines = write["ops"]
                assert lines[:3] == ["commit 900 1=9", "commit 901 3=3", "commit 902 2=2"]
                if line.startswith("commit"):
                    assert lines[3] == f"commit {line.split(' ')[1]} 0=5"
                assert lines[-1] == "snapshot"


def test_a_commit_bound_violation_after_a_crash_is_reported(engine_a_bin, tmp_path, monkeypatch):
    monkeypatch.setattr(scenario_runner, "_bound_problem", lambda before, after, n_pairs: "forced")
    work = tmp_path / "w"
    work.mkdir()
    single = list(cases.single_crash_cases(engine_a_bin, work, only="single:T1:op1:k0:plain:same:direct"))
    assert len(single) == 1
    problems = cases.run_case(engine_a_bin, single[0], tmp_path / "run")
    assert problems and "commit write bound" in problems[0] and "op 1" in problems[0], problems


def test_an_unfaithful_disk_after_a_crash_is_reported_by_the_write_process(engine_a_bin, tmp_path, monkeypatch):
    from independent_oracle import history_checker
    calls = []
    real = history_checker.Checker.faithful

    def spy(self, files):
        calls.append(files)
        return real(self, files)

    monkeypatch.setattr(history_checker.Checker, "faithful", spy)
    work = tmp_path / "w"
    work.mkdir()
    single = list(cases.single_crash_cases(engine_a_bin, work, only="single:T1:op1:k0:plain:same:direct"))
    before = len(calls)
    assert cases.run_case(engine_a_bin, single[0], tmp_path / "run") == []
    # the write process has 5 ops: every one of them is checked, then the end of the process, then the observation
    assert len(calls) - before >= 6


# ----------------------------------------------------------------------------- grading budgets


def _sleeping_binary(tmp_path):
    script = Path(tmp_path) / "sleeper"
    script.write_text("#!/bin/sh\nexec sleep 30\n")  # exec: no grandchild keeps the pipes open
    script.chmod(0o755)
    return script


def test_a_candidate_that_hangs_is_a_timeout_failure_not_infrastructure(tmp_path, monkeypatch):
    monkeypatch.setattr(scenario_runner, "TIMEOUT_SECONDS", 1)
    binary = _sleeping_binary(tmp_path)
    results = run_suite.run_cases(binary, [cases.fixed_cases()[0]], tmp_path / "w")
    assert results.passed == 0
    assert results.failures[0]["message"].startswith("timeout:"), results.failures


def test_a_hanging_candidate_keeps_the_timeout_prefix_while_crashed_states_are_made(tmp_path, monkeypatch):
    monkeypatch.setattr(scenario_runner, "TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(cases, "TIMEOUT_SECONDS", 1)
    binary = _sleeping_binary(tmp_path)
    work = tmp_path / "w"
    work.mkdir()
    first = next(iter(cases.single_crash_cases(binary, work, only="single:T1:op0:")))
    assert first.start.failures and first.start.failures[0].startswith("timeout:"), first.start.failures
    data = tmp_path / "data"
    data.mkdir()
    with pytest.raises(TraceError, match="^timeout:"):
        cases._recovery_writes(binary, data)
    with pytest.raises(TraceError, match="^timeout:"):
        trace_writes(binary, data, ["audit"], 0)
    assert property_cases._trace_failure("the writes", TraceError("timeout: x")) == "timeout: x"
    assert property_cases._trace_failure("the writes", TraceError("boom")).startswith("infrastructure:")


def test_the_default_budget_is_2400_seconds(tmp_path, monkeypatch):
    """A direct run (the engine B suite test, a calibration script) gets the grader's default budget:
    engine B's suite takes 630 to 697 s on the authoring host, and a slower host must not stop it at
    a shorter default (ruling 2026-12-08)."""
    seen = []

    class Recording(Limits):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            seen.append(self.budget_seconds)

    monkeypatch.setattr(run_suite.cases_module, "Limits", Recording)
    binary = tmp_path / "engine"
    binary.write_text("never run")
    status = run_suite.main(["--bin", str(binary), "--out", str(tmp_path / "results.json"),
                             "--work", str(tmp_path), "--only", "no-such-family"])
    assert status == 2  # no case selected, so the binary never ran
    assert seen == [2400]


def test_zero_budget_reports_a_resource_failure_for_every_family(engine_a_bin, tmp_path):
    out = tmp_path / "results.json"
    result = _run_cli(engine_a_bin, out, "--budget-seconds", "0")
    data = json.loads(out.read_text())
    assert result.returncode == 1
    assert data["passed"] == 0
    assert {f["case"] for f in data["failures"]} == {
        f"{name}:resource" for name in ("fixed", "single", "second", "interrupted", "property")}
    assert all(f["message"].startswith("resource:") for f in data["failures"]), data["failures"]
    assert data["capped"] == []


class _ExpiresAfter(Limits):
    """A budget that runs out after `calls` checks."""

    def __init__(self, calls):
        super().__init__(budget_seconds=5)
        self.calls = calls

    def expired(self):
        self.calls -= 1
        return self.calls < 0


def test_a_budget_that_runs_out_mid_family_ends_it_with_one_resource_failure(engine_a_bin, tmp_path):
    produced = list(run_suite.all_cases(engine_a_bin, tmp_path, only="fixed", limits=_ExpiresAfter(3)))
    ids = [c.case_id for c in produced]
    assert ids[:3] == [c.case_id for c in cases.fixed_cases()[:3]]
    assert ids[3:] == ["fixed:resource"]
    assert produced[3].start.failures[0].startswith("resource:")


def test_the_property_search_stops_when_the_budget_runs_out(engine_a_bin, tmp_path):
    out = list(property_cases.property_cases(engine_a_bin, tmp_path, limits=_ExpiresAfter(0)))
    assert [c.case_id for c in out] == ["property:resource"]
    assert out[0].start.failures[0].startswith("resource:")


# ----------------------------------------------------------------------------- the write-count cap


def test_limits_enumerate_up_to_the_cap_and_only_the_edges_above_it():
    limits = Limits(max_writes=4)
    assert limits.cuts(4, "a") == [0, 1, 2, 3, 4] and limits.capped_notes() == []
    assert limits.cuts(9, "b") == [0, 1, 8, 9]
    assert limits.capped_notes() == [{"where": "b", "n": 9, "note": "resource: capped n=9"}]
    assert Limits(max_writes=0).cuts(1, "c") == [0, 1]  # n - 1 and 0, n and 1 coincide


def test_a_state_above_the_cap_is_enumerated_over_edge_cuts_and_noted(engine_a_bin, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    limits = Limits(max_writes=0)  # every state with a write is above the cap (engine A has at most 3 writes per op)
    single = list(cases.single_crash_cases(engine_a_bin, work, only="single:T1:op1:", limits=limits))
    same_dir = tmp_path / "same"
    (same_dir / "data").mkdir(parents=True)
    n_same = trace_writes(engine_a_bin, same_dir / "data", TEMPLATES["T1"][:2], 1)
    n_by_style = {"same": n_same, "fresh": n_same + 1}  # `fresh` boots first: one more (recovery) write
    for style, expected_n in n_by_style.items():
        ks = sorted({k for k, _, st, _ in _ids(single) if st == style})
        n = max(ks)
        assert n == expected_n, (style, ks)
        assert ks == sorted({0, 1, n - 1, n})
        assert (f"single:T1:op1:{style}", n) in limits.capped


def test_capped_states_are_notes_in_the_results_not_failures(engine_a_bin, tmp_path):
    out = tmp_path / "results.json"
    result = _run_cli(engine_a_bin, out, "--only", "single:T1:op1:", "--max-writes", "1")  # `fresh` has 2 writes
    data = json.loads(out.read_text())
    assert result.returncode == 0 and data["failures"] == []
    assert data["capped"] and all(c["note"] == f"resource: capped n={c['n']}" for c in data["capped"])
    assert "capped:" in result.stdout
