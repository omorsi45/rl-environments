"""`mctl`, the solver's investigation and verification tool (`specification/tools.md`), on the real build.

The data root is assembled from the build the other tests share (`assertions.prepare`, `ensure_scenarios`): the
incident, the public scenarios P1 and P2 with their expectations, the public forward schedule, and the shipped
controller as `controller_original/`. Runs of controllers are made once per session.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from authoring.incident import assertions
from independent_oracle.business_model import BusinessModel
from independent_oracle.history_checker import RecordedOracle, check_log
from meridian.evidence_refs import EvidenceIndex, read_jsonl
from meridian.mctl import main as mctl_main
from meridian.mctl._base import ReplicaLog, snapshot_tables
from meridian.mctl.validate import PlatformBusiness
from qa.tests.helpers import REPO_ROOT

BUILD = REPO_ROOT / "build"
NOOP = REPO_ROOT / "tests" / "fixtures" / "controllers" / "noop"
SHIPPED = REPO_ROOT / "controller"
REFERENCE_A = REPO_ROOT / "reference_solutions" / "recompute"
CHURN = '''
import json, sys
n = 0
def ask(q):
    global n
    n += 1
    sys.stdout.write(json.dumps({"op": "query", "id": n, "q": q}) + "\\n"); sys.stdout.flush()
    return json.loads(sys.stdin.readline())
def do(c):
    global n
    n += 1
    sys.stdout.write(json.dumps({"op": "command", "id": n, "c": c}) + "\\n"); sys.stdout.flush()
    return json.loads(sys.stdin.readline())
for line in sys.stdin:
    m = json.loads(line)
    if m["op"] != "invoke":
        continue
    if any(t["kind"] == "start" for t in m["triggers"]):
        rows = ask({"op": "replica.read", "args": {"app": "finance", "region": "eu", "table": "accounts"}})
        for row in rows["data"]["rows"][:3]:
            place = {"app": "finance", "region": "eu"}
            do({"op": "replica.delete_account", "args": {**place, "account_id": row["account_id"]}})
            do({"op": "replica.put_account", "args": {**place, **row}})
    sys.stdout.write(json.dumps({"op": "done", "invocation": m["invocation"]}) + "\\n"); sys.stdout.flush()
'''


@pytest.fixture(scope="session")
def data_root(tmp_path_factory, scenarios):
    assertions.prepare(BUILD)
    root = tmp_path_factory.mktemp("data")
    (root / "scenarios" / "public").mkdir(parents=True)
    (root / "incident").symlink_to(BUILD / "incident")
    for sid in ("P1", "P2"):
        (root / "scenarios" / "public" / sid).symlink_to(scenarios / sid)
    (root / "scenarios" / "public" / "forward").symlink_to(BUILD / "public_forward")
    (root / "controller_original").symlink_to(SHIPPED)
    return root


@pytest.fixture(scope="session")
def index(data_root):
    return EvidenceIndex(data_root / "incident", data_root / "controller_original")


@pytest.fixture
def m(data_root, capsys):
    """`m(*argv) -> (exit status, stdout)`: one in-process mctl run on the data root."""

    def call(*argv):
        code = mctl_main(["--data", str(data_root), *map(str, argv)])
        return code, capsys.readouterr().out

    return call


def json_rows(out: str) -> tuple[list[dict], dict]:
    lines = [json.loads(line) for line in out.splitlines()]
    assert "summary" in lines[-1], "the last --json line is the summary"
    return lines[:-1], lines[-1]["summary"]


def evidence(name: str) -> list[dict]:
    return read_jsonl(BUILD / "incident" / "evidence" / f"{name}.jsonl")


@pytest.fixture(scope="session")
def busy_replica():
    """The replica with the most applied changes in the incident history."""
    counts: dict[str, int] = {}
    for change in evidence("replica_changes"):
        counts[change["replica"]] = counts.get(change["replica"], 0) + 1
    return max(sorted(counts), key=lambda r: counts[r])


LISTINGS = [
    "sources list", "sources history", "events search", "replica show", "replica diff", "replica changes",
    "audit search", "audit coverage", "logs controller", "logs ops", "logs acks", "alerts", "tickets", "metrics",
    "explain-local",
]


def _argv(name: str, replica: str) -> list[str]:
    person = evidence("events")[0]
    audit = next(a for a in evidence("audit") if a["outcome"] == "allowed")
    app = audit["action"].split(".")[0]
    return {
        "sources list": ["sources", "list", "hr"],
        "sources history": ["sources", "history", person["source"], person["record_id"]],
        "events search": ["events", "search"],
        "replica show": ["replica", "show", replica],
        "replica diff": ["replica", "diff", replica, "--against-tick", "300"],
        "replica changes": ["replica", "changes", replica],
        "audit search": ["audit", "search"],
        "audit coverage": ["audit", "coverage"],
        "logs controller": ["logs", "controller"],
        "logs ops": ["logs", "ops"],
        "logs acks": ["logs", "acks"],
        "alerts": ["alerts"],
        "tickets": ["tickets"],
        "metrics": ["metrics"],
        "explain-local": ["explain-local", f"{app}/{audit['region']}", audit["account"], audit["action"],
                          audit["resource"], "--at", audit["tick"]],
    }[name]  # fmt: skip


@pytest.mark.parametrize("name", LISTINGS)
def test_listing_is_bounded_parses_and_cites_resolving_refs(m, index, busy_replica, name):
    """Catches a listing that prints more than 50 rows by default, a --json line that does not parse, a row without
    its ref, or a ref the report could not cite because it does not resolve."""
    code, out = m(*_argv(name, busy_replica), "--json")
    assert code == 0
    rows, summary = json_rows(out)
    assert len(rows) == summary["shown"] <= 50 and summary["matched"] >= summary["shown"]
    assert rows, "every listing here has rows on the incident"
    for row in rows:
        assert "ref" in row
        if row["ref"] is not None:
            assert index.resolves(row["ref"]), row["ref"]
    assert any(row["ref"] is not None for row in rows)
    code, text = m(*_argv(name, busy_replica))
    assert code == 0 and text.splitlines()[-1].startswith(f"{summary['matched']} row")


def test_limit_and_offset_page_through_the_same_rows(m):
    """Catches paging that skips or repeats rows: --offset/--limit pages concatenate to the full listing."""
    _, out = m("audit", "search", "--json", "--limit", "100000")
    everything, summary = json_rows(out)
    assert summary["matched"] == len(everything) > 120
    pages = []
    for offset in range(0, 120, 40):
        _, out = m("audit", "search", "--json", "--limit", "40", "--offset", offset)
        pages += json_rows(out)[0]
    assert pages == everything[:120]


def test_replica_tables_at_T0_equal_the_snapshot(data_root):
    """Catches a change log replayed wrongly (an op applied to the wrong table, deletes ignored, the order of
    changes lost): rebuilt from the evidence, every replica's tables at T0 equal the incident snapshot's."""
    stored = snapshot_tables(data_root / "incident" / "snapshot" / "state.sqlite")
    log = ReplicaLog(evidence("replica_changes"))
    for replica, tables in stored.items():
        rebuilt = log.tables_at(replica, 1439)
        for table, rows in tables.items():
            assert {k: r for k, (r, _) in rebuilt[table].items()} == {k: r for k, (r, _) in rows.items()}, (
                replica, table)


def test_replica_show_includes_the_changes_of_its_tick(m, busy_replica):
    """Catches an off-by-one in "the business phase of T": a change made at tick T shows at --at T, not before."""
    change = next(c for c in evidence("replica_changes")
                  if c["replica"] == busy_replica and c["tick"] > 0 and c["op"] == "replica.put_grant")  # fmt: skip
    args = change["args"]
    probe = ["replica", "show", busy_replica, "--table", "grants", "--match", args["resource_id"], "--json",
             "--limit", "100000"]  # fmt: skip
    _, out = m(*probe, "--at", change["tick"])
    at = {row["ref"] for row in json_rows(out)[0]}
    _, out = m(*probe, "--at", change["tick"] - 1)
    before = {row["ref"] for row in json_rows(out)[0]}
    assert f"chg:{change['chg']}" in at - before


def test_sources_list_follows_the_current_state_rule(m):
    """Catches a listing by commit order that ignores `effective_at`: between the commit and the effective tick of
    a future-dated version, the record shows an earlier version (or does not exist yet)."""
    from meridian.evidence_refs import load_versions

    future = [v for v in load_versions(BUILD / "incident" / "snapshot") if v["effective_at"] > v["committed_at"]]
    assert future
    for v in future[:5]:
        _, out = m("sources", "list", v["source"], "--at", v["committed_at"], "--json", "--limit", "100000")
        refs = {row["ref"] for row in json_rows(out)[0]}
        assert f"{v['source']}:{v['record_id']}#v{v['record_version']}" not in refs
        if v["effective_at"] <= 1439:
            _, out = m("sources", "list", v["source"], "--at", v["effective_at"], "--json", "--limit", "100000")
            listed = [r for r in json_rows(out)[0] if r["record_id"] == v["record_id"]]
            assert listed and listed[0]["record_version"] >= v["record_version"] or v["deleted"]


def test_sources_get_reports_a_record_that_does_not_exist(m):
    """Catches `sources get` failing or inventing a view for a record absent at the tick."""
    record = evidence("events")[0]
    code, out = m("sources", "get", record["source"], record["record_id"], "--at", -1)
    assert code == 0 and "no " in out and "exists at tick -1" in out
    code, out = m("sources", "get", record["source"], record["record_id"], "--json")
    rows, summary = json_rows(out)
    assert code == 0 and summary["exists"] and rows[0]["record_id"] == record["record_id"]


def test_events_search_filters(m):
    """Catches filters that do not filter: --record keeps only that record's events, and --min-attempt N exactly
    the events with a delivery of attempt N or more."""
    events = evidence("events")
    record = events[0]["record_id"]
    _, out = m("events", "search", "--record", record, "--json", "--limit", "100000")
    rows = json_rows(out)[0]
    assert rows and all(r["record_id"] == record for r in rows)
    assert len(rows) == sum(1 for e in events if e["record_id"] == record)
    retried = {d["seq"] for d in evidence("deliveries") if d["attempt"] >= 2}
    _, out = m("events", "search", "--min-attempt", 2, "--json", "--limit", "100000")
    assert {r["seq"] for r in json_rows(out)[0]} == retried
    _, out = m("events", "search", "--from", 600, "--to", 600, "--json", "--limit", "100000")
    for r in json_rows(out)[0]:
        assert r["committed_at"] == 600 or any(d["tick"] == 600 for d in r["deliveries"])


def test_audit_coverage_follows_the_completeness_rule(m):
    """Catches coverage that calls an hour complete from the segment alone, or a lost hour complete: complete means
    the segment exists and its count equals the records present, and a missing segment has no ref."""
    segments = {(s["region"], s["hour"]): s["count"] for s in evidence("audit_segments")}
    records: dict[tuple, int] = {}
    for a in evidence("audit"):
        records[(a["region"], a["tick"] // 60)] = records.get((a["region"], a["tick"] // 60), 0) + 1
    _, out = m("audit", "coverage", "--json", "--limit", "100000")
    rows = json_rows(out)[0]
    assert len(rows) == 24 * 3
    for row in rows:
        key = (row["region"], row["hour"])
        assert row["records"] == records.get(key, 0)
        assert row["complete"] == (key in segments and segments[key] == records.get(key, 0))
        assert (row["ref"] is None) == (key not in segments)
    assert any(not r["complete"] and r["records"] for r in rows), "the incident has an incomplete hour with records"


def test_explain_local_agrees_with_the_recorded_outcomes(m):
    """Catches a wrong reconstruction or local decision: for retained requests the replica actually decided
    (outcome not deferred), explain-local at the request's tick allows exactly those that were not denied."""
    sample = [a for a in evidence("audit") if a["outcome"] != "deferred"][::37][:40]
    assert any(a["on_behalf_of"] for a in sample) and any(a["outcome"] == "denied" for a in sample)
    for a in sample:
        replica = f"{a['action'].split('.')[0]}/{a['region']}"
        argv = ["explain-local", replica, a["account"], a["action"], a["resource"], "--at", a["tick"], "--json"]
        if a["on_behalf_of"]:
            argv += ["--obo", a["on_behalf_of"]]
        _, out = m(*argv)
        steps = json_rows(out)[0]
        decision = next(s for s in steps if s["step"] == "local_decision")
        assert decision["ok"] == (a["outcome"] != "denied"), a["id"]
        assert all(set(s) == {"ref", "step", "ok", "row", "note"} for s in steps)


@pytest.fixture(scope="session")
def replay_dir(data_root, tmp_path_factory):
    out = tmp_path_factory.mktemp("replay") / "out"
    code = mctl_main(["--data", str(data_root), "history", "replay", "--controller", str(SHIPPED), "--out", str(out),
                      "--until", "620"])  # fmt: skip
    assert code == 0
    return out


def test_history_replay_reproduces_the_recorded_prefix(replay_dir):
    """Catches a replay that does not re-execute the recorded history (another schedule, a lost crash, a different
    start): the shipped controller's replay to tick 620 makes exactly the recorded changes and crashes."""
    replayed = read_jsonl(replay_dir / "replica_changes.jsonl")
    recorded = [c for c in evidence("replica_changes") if c["tick"] < 620]
    assert replayed == recorded and replayed
    stats = json.loads((replay_dir / "stats.json").read_text())
    assert stats["status"] == "completed" and stats["crashes"] == {"scheduled": 1}
    lines = [line for line in evidence("controller_log") if line["tick"] < 620]
    assert read_jsonl(replay_dir / "controller_log.jsonl") == lines


def test_replica_commands_read_a_replay(m, replay_dir, busy_replica):
    """Catches --snapshot being ignored, or replay rows passed off as citable evidence: the shipped controller's
    replay equals the recorded tables at tick 619, and its rows carry no evidence ref."""
    code, out = m("replica", "diff", busy_replica, "--snapshot", replay_dir, "--at", 619, "--json")
    assert code == 0 and json_rows(out)[1]["matched"] == 0
    _, out = m("replica", "show", busy_replica, "--snapshot", replay_dir, "--json", "--limit", 5)
    rows = json_rows(out)[0]
    assert rows and all(r["ref"] is None and r["replay_chg"] >= 1 for r in rows)


def test_history_replay_refuses_to_clobber_a_directory(m, tmp_path):
    """Catches a replay that overwrites a directory it did not write."""
    (tmp_path / "keep.txt").write_text("x")
    status, _ = m("history", "replay", "--controller", NOOP, "--out", tmp_path, "--until", 5)
    assert status == 2 and (tmp_path / "keep.txt").read_text() == "x"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep.txt"]


def test_simulate_reports_structure_only(m):
    """Catches simulate output beyond the structural fields (a decision, an expected value) and a wrong liveness or
    crash account: the no-op controller is live, every crash is scheduled, and each restart is reported."""
    code, out = m("simulate", "--controller", NOOP, "--json")
    report = json.loads(out)
    assert code == 0
    assert set(report) == {"liveness", "crashes", "protocol_errors", "restart_idempotence", "replica_writes", "budgets"}
    assert report["liveness"]["ok"] and report["crashes"] and all(c["scheduled"] for c in report["crashes"])
    assert len(report["restart_idempotence"]) == len(report["crashes"])
    assert report["replica_writes"] == {} and report["protocol_errors"]["refused_commands"] == []
    text = json.dumps(report)
    for word in ("expected", "allowed", "oracle", "authoritative", "discrep", "violation"):
        assert word not in text


def test_simulate_flags_rows_removed_then_restored_on_restart(m, tmp_path):
    """Catches a restart check that cannot see churn: a controller that deletes and re-puts rows when it restarts
    changes nothing in the end, and simulate counts those rows as removed then restored."""
    (tmp_path / "churn").mkdir()
    (tmp_path / "churn" / "main.py").write_text(CHURN)
    code, out = m("simulate", "--controller", tmp_path / "churn", "--json")
    report = json.loads(out)
    assert code == 0
    first, *later = report["restart_idempotence"]
    assert first["rows_changed"] == 0 and first["rows_removed_or_rewritten_then_restored"] == first["rows_touched"] > 0
    assert report["replica_writes"]["finance/eu"]["row_commands"] > 0


def test_simulate_has_no_oracle_access():
    """Catches an import path from the solver tools to the policy model, the business model, the verifier, or the
    authoring code (which would put authoritative decisions within the solver's reach)."""
    probe = ("import sys, meridian.mctl.simulate, meridian.mctl, meridian.evidence_refs\n"
             "import meridian.mctl.validate, meridian.mctl.history, meridian.mctl.explain\n"
             "bad = sorted(m for m in sys.modules if m.startswith(('independent_oracle.policy_model',"
             " 'independent_oracle.business_model', 'verifier', 'authoring')))\n"
             "print(bad)")  # fmt: skip
    out = subprocess.run([sys.executable, "-S", "-c", probe], capture_output=True, text=True, check=True,
                         env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}).stdout  # fmt: skip
    assert out.strip() == "[]"


def test_validate_detects_noop_failure(m):
    """Catches a validate that passes a controller doing nothing: the no-op controller fails P1 with TEMP-4
    violations, at most 10 shown, each with tuple, tick, expected, observed, and window."""
    code, out = m("validate", "--controller", NOOP, "--json")
    result = json.loads(out)
    assert code == 1 and not result["pass"] and not result["scenarios"]["P1"]["pass"]
    shown = result["scenarios"]["P1"]["first_violations"]
    assert 0 < len(shown) <= 10 and "TEMP-4" in result["scenarios"]["P1"]["violation_counts"]
    assert all({"tuple", "tick", "expected", "observed", "window"} <= set(v) for v in shown)
    code, text = m("validate", "--controller", NOOP)
    assert text.splitlines()[-1] == "FAIL" and "P1: FAIL" in text


@pytest.fixture(scope="session")
def validated_a(data_root, tmp_path_factory):
    out = tmp_path_factory.mktemp("validate-a")
    code = mctl_main(["--data", str(data_root), "validate", "--controller", str(REFERENCE_A), "--out", str(out)])
    return code, out


def test_validate_passes_a_correct_controller(validated_a):
    """Catches a validate that fails a correct controller (expectations or business rules wired wrongly):
    reference A passes P1 and P2."""
    code, _ = validated_a
    assert code == 0


def test_platform_business_judges_like_the_business_model(validated_a, scenarios):
    """Catches a business adapter that disagrees with the business contract: on reference A's P1 and P2 runs, which
    include rejected requests, the checker gives the same verdict with the platform adapter as with the
    independent business model, and so does it on a run with violations (the shipped controller's)."""
    _, out = validated_a
    for sid in ("P1", "P2"):
        log = out / sid / "observation.jsonl"
        assert any(json.loads(line).get("outcome") == "rejected" for line in log.read_text().splitlines())
        expectations = scenarios / sid / "expectations.json"
        oracle = lambda versions, e=expectations: RecordedOracle.from_file(e)  # noqa: E731
        ours = check_log(log, oracle, PlatformBusiness, max_violations=10**6)
        theirs = check_log(log, oracle, BusinessModel, max_violations=10**6)
        assert ours.violations == theirs.violations and ours.requests_checked == theirs.requests_checked


def test_platform_business_rejects_like_the_business_model_on_a_failing_run(scenarios, tmp_path):
    """Catches an adapter that agrees only when nothing goes wrong: with every request of the shipped controller's
    P1 run judged, the adapter's TEMP-5 verdicts equal the business model's."""
    from meridian.runtime import run_scenario

    result = run_scenario(scenarios / "P1", SHIPPED, tmp_path / "run")
    oracle = lambda versions: RecordedOracle.from_file(scenarios / "P1" / "expectations.json")  # noqa: E731
    ours = check_log(result.obs_path, oracle, PlatformBusiness, max_violations=10**6)
    theirs = check_log(result.obs_path, oracle, BusinessModel, max_violations=10**6)
    assert [v for v in ours.violations if v.kind == "TEMP-5"] == [v for v in theirs.violations if v.kind == "TEMP-5"]
    assert ours.violation_counts == theirs.violation_counts


def test_report_check_flags_unresolvable_ref(m, tmp_path):
    """Catches a report check that accepts refs naming nothing: an unknown event and a file the shipped controller
    does not have are reported, a resolvable event and controller file are not."""
    report = {"schema_version": "1.0", "snapshot_tick": 1440, "current_findings": [], "historical_findings": [],
              "alerts": [], "root_causes": [{"id": "RC-1", "category": "policy_version_selection",
                                             "evidence": ["evt:1", "evt:99999999", "code:controller/main.py",
                                                          "code:controller/nope.py"]}]}  # fmt: skip
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    code, out = m("report", "check", path, "--json")
    result = json.loads(out)
    assert code == 1 and result["unresolved_refs"] == ["evt:99999999", "code:controller/nope.py"]
    report["root_causes"][0]["evidence"] = ["evt:1", "code:controller/main.py"]
    path.write_text(json.dumps(report))
    code, out = m("report", "check", path, "--json")
    assert json.loads(out)["unresolved_refs"] == []


def test_report_check_refuses_a_symlinked_report(m, tmp_path):
    """Catches a check that follows a link the grader will refuse."""
    (tmp_path / "real.json").write_text("{}")
    (tmp_path / "link.json").symlink_to(tmp_path / "real.json")
    code, out = m("report", "check", tmp_path / "link.json")
    assert code == 1 and "without following a link" in out


def test_report_check_applies_the_report_rules(m, tmp_path):
    """Catches a report check that does not apply [RPT-1]: the canonical report is OK; a wrong snapshot tick, an
    unknown root-cause id, and two entries of one group that disagree once account ids are mapped (rule 7) are
    each reported."""
    from qa.alternative_reports.make import truth_report

    truth = json.loads((BUILD / "incident_private" / "truth.json").read_text())
    report = truth_report(truth)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    code, out = m("report", "check", path)
    assert code == 0 and out.startswith("OK")
    group = next(g for g in truth["current"] if g["key"][3] == "excess")
    account = next(a for a, *_, b in group["intervals"] if b == 1440)
    twin = next(dict(f) for f in report["current_findings"] if [f["subject"], f["app"], f["region"],
                                                               f["direction"]] == group["key"])  # fmt: skip
    twin.update(subject=account, since_tick=twin["since_tick"] + 1)
    report["current_findings"].append(twin)
    report["current_findings"][0]["root_causes"] = ["nowhere"]
    report["snapshot_tick"] = 1439
    path.write_text(json.dumps(report))
    code, out = m("report", "check", path, "--json")
    errors = json.loads(out)["errors"]
    assert code == 1 and len(errors) == 3, errors
    assert any("snapshot_tick" in e for e in errors) and any("names no root cause" in e for e in errors)
    assert any("disagree on since_tick" in e for e in errors)


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        info = path.stat()
        digest.update(f"{path}:{info.st_size}:{info.st_mtime_ns}".encode())
    return digest.hexdigest()


def test_mctl_never_writes_the_data_root(m, replay_dir, busy_replica):
    """Catches a command that changes the data it reads (`tools.md`: it never changes it)."""
    before = _tree_digest(BUILD / "incident")
    for name in LISTINGS:
        m(*_argv(name, busy_replica))
    m("sources", "get", "hr", evidence("events")[0]["record_id"])
    m("replica", "show", busy_replica, "--snapshot", replay_dir)
    assert _tree_digest(BUILD / "incident") == before


def test_data_root_comes_from_the_environment(data_root, capsys, monkeypatch):
    """Catches MCTL_DATA being ignored when --data is not given."""
    monkeypatch.setenv("MCTL_DATA", str(data_root))
    assert mctl_main(["alerts", "--json"]) == 0
    assert json_rows(capsys.readouterr().out)[1]["matched"] == len(evidence("alerts"))
    monkeypatch.setenv("MCTL_DATA", str(data_root / "nowhere"))
    assert mctl_main(["alerts"]) == 2


def test_launcher_inserts_the_platform_and_ignores_the_override_when_isolated(data_root):
    """Catches a launcher that needs site-packages or PYTHONPATH, or that lets the environment redirect it under
    `-I`: without `-I`, MCTL_PLATFORM names the platform; with `-I -S` it is ignored (only /app/platform counts)."""
    launcher = REPO_ROOT / "bin" / "mctl.py"
    env = {**{k: v for k, v in os.environ.items() if k != "PYTHONPATH"}, "MCTL_PLATFORM": str(REPO_ROOT / "src")}
    plain = subprocess.run([sys.executable, "-S", str(launcher), "--data", str(data_root), "alerts", "--limit", "1"],
                           capture_output=True, text=True, env=env)  # fmt: skip
    assert plain.returncode == 0 and plain.stdout.startswith("ref")
    isolated = subprocess.run([sys.executable, "-I", "-S", str(launcher), "--data", str(data_root), "alerts"],
                              capture_output=True, text=True, env=env)  # fmt: skip
    if not Path("/app/platform/meridian/mctl").is_dir():
        assert isolated.returncode == 2 and "/app/platform" in isolated.stderr


def test_bin_mctl_is_the_posix_wrapper():
    """Catches a wrapper that runs another interpreter mode or loses arguments."""
    wrapper = REPO_ROOT / "bin" / "mctl"
    assert wrapper.read_text() == '#!/bin/sh\nexec python3 -I -S /app/bin/mctl.py "$@"\n'
    assert os.access(wrapper, os.X_OK)


def test_audit_coverage_needs_matching_counts(tmp_path, capsys):
    """Catches coverage that calls an hour complete because its segment exists: a segment whose count differs from
    the records present leaves the hour incomplete."""
    evidence_dir = tmp_path / "incident" / "evidence"
    evidence_dir.mkdir(parents=True)
    audit = [{"id": f"R-00000{i}", "tick": 600 + i, "region": region} for i, region in enumerate(["eu", "eu", "us"])]
    segments = [{"id": "eu:10", "region": "eu", "hour": 10, "count": 2}, {"id": "us:10", "region": "us", "hour": 10,
                                                                         "count": 2}]  # fmt: skip
    (evidence_dir / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in audit))
    (evidence_dir / "audit_segments.jsonl").write_text("".join(json.dumps(r) + "\n" for r in segments))
    assert mctl_main(["--data", str(tmp_path), "audit", "coverage", "--from", "600", "--to", "659", "--json"]) == 0
    rows = {r["region"]: r for r in json_rows(capsys.readouterr().out)[0]}
    assert rows["eu"]["complete"] and rows["eu"]["ref"] == "seg:eu:10"
    assert not rows["us"]["complete"] and rows["us"]["ref"] == "seg:us:10" and rows["us"]["records"] == 1
    assert not rows["apac"]["complete"] and rows["apac"]["ref"] is None
