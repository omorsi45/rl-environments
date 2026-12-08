"""The incident build (`authoring.incident`): the world, the recorded history run with the shipped controller,
and the evidence bundle derived from that run. The full 1440-tick history runs once per session."""

from __future__ import annotations

import collections
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from authoring.incident import build, schedule
from authoring.incident.history import in_window
from authoring.incident.tickets import TEMPLATE
from authoring.incident.world import account_of, incident_versions
from authoring.worlds import nesting_depth
from independent_oracle.policy_model import PolicyOracle
from meridian.constants import APPS, REGIONS, audit_app
from meridian.runtime import run_scenario

# Ref patterns of `report-schema.md` (ref grammar).
REF = {
    "evt": r"^evt:[1-9][0-9]*$",
    "dlv": r"^dlv:[1-9][0-9]*:[1-9][0-9]*$",
    "audit": r"^audit:R-[0-9]{6}(\.s[0-9]+)*$",
    "seg": r"^seg:(eu|us|apac):(0|[1-9][0-9]*)$",
    "num": r"^(ack|chg|ctl|ops):[1-9][0-9]*$",
    "alert": r"^alert:AL-[0-9]+$",
    "ticket": r"^ticket:TK-[0-9]+$",
    "metric": r"^metric:MT-[a-z]+-(0|[1-9][0-9]*)$",
}
AP_APPROVERS = {"P-1065", "P-1078", "P-1089"}  # members of G-FIN-AP-EMEA, nested in G-FIN-APPROVERS


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("incident-build")
    build.main(out)
    return out


@pytest.fixture(scope="session")
def bundle(built):
    """(evidence name -> records, observation log records, stored versions)."""
    evidence = {
        name: [json.loads(line) for line in (built / "incident" / "evidence" / f"{name}.jsonl").read_text().splitlines()]
        for name in build.EVIDENCE_FILES
    }
    log = [json.loads(line) for line in (built / "incident_private" / "observation.jsonl").read_text().splitlines()]
    versions = [{k: r[k] for k in ("source", "record_id", "record_version", "committed_at", "effective_at",
                                   "deleted", "body")} for r in log if r["k"] == "commit"]  # fmt: skip
    return evidence, log, versions


def _hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}  # fmt: skip


def _tables(path: Path) -> dict[str, list[tuple]]:
    con = sqlite3.connect(path)
    try:
        names = [r[0] for r in con.execute("select name from sqlite_master where type = 'table' order by name")]
        return {name: con.execute(f"select * from {name} order by rowid").fetchall() for name in names}  # noqa: S608
    finally:
        con.close()


def test_incident_build_deterministic(built, tmp_path):
    """Catches a build that depends on anything but its seed (clocks, unordered iteration, process timing): a
    second build must give byte-identical files under `incident/`."""
    build.main(tmp_path)
    first, second = _hashes(built / "incident"), _hashes(tmp_path / "incident")
    assert set(first) >= {"snapshot/state.sqlite", "replay/history.json", "evidence/audit.jsonl"}
    assert first == second


def test_replay_reproduces_snapshot(built, tmp_path):
    """Catches a replay file that is not the history that was run (a schedule edited after the run, a missing
    delivery order or crash): re-running `replay/history.json` with `controller/` gives the shipped snapshot."""
    replay = built / "incident" / "replay" / "history.json"
    data = json.loads(replay.read_text())
    assert (data["start_tick"], data["end_tick"], data["initial_snapshot"]) == (0, 1440, None)
    assert data["crashes"] == [{"tick": 600, "point": "before_replica:procurement/apac"}]
    result = run_scenario(replay, build.CONTROLLER, tmp_path / "replay")
    assert result.status == "completed"
    shipped = _tables(built / "incident" / "snapshot" / "state.sqlite")
    assert _tables(Path(result.final_snapshot) / "state.sqlite") == shipped
    assert dict(shipped["meta"])["tick"] == 1439


def test_evidence_files_and_refs(bundle):
    """Catches evidence that loses records, misnumbers them, or breaks audit retention: every record carries the
    id its ref uses, ids are unique and count from 1, the files agree with the run's log, the audit log starts at
    tick 600 and has no `apac` record in 950-1099, and segments exist with matching counts for every other
    retained region and hour and for no hour the shipper outage touched."""
    ev, log, _ = bundle
    kinds = collections.Counter(r["k"] for r in log)

    def refs(kind, values):
        for value in values:
            assert re.fullmatch(REF[kind], value), value

    assert [e["seq"] for e in ev["events"]] == list(range(1, kinds["commit"] + 1))
    refs("evt", (f"evt:{e['seq']}" for e in ev["events"]))
    seqs = {e["seq"] for e in ev["events"]}
    assert len(ev["deliveries"]) == kinds["deliver"]
    assert len({(d["seq"], d["attempt"]) for d in ev["deliveries"]}) == len(ev["deliveries"])
    assert {d["seq"] for d in ev["deliveries"]} <= seqs
    refs("dlv", (f"dlv:{d['seq']}:{d['attempt']}" for d in ev["deliveries"]))
    for name, key, prefix in (("replica_changes", "chg", "chg"), ("acks", "id", "ack"),
                              ("controller_log", "line", "ctl"), ("ops", "id", "ops")):  # fmt: skip
        assert [r[key] for r in ev[name]] == list(range(1, len(ev[name]) + 1)), name
        refs("num", (f"{prefix}:{r[key]}" for r in ev[name]))
    assert len(ev["replica_changes"]) == sum(1 for r in log if r["k"] == "cmd" and r["chg"] is not None)
    assert len(ev["acks"]) == kinds["ack"]
    assert len(ev["controller_log"]) == sum(1 for r in log if r["k"] == "cmd" and r["op"] == "log")
    assert [e["kind"] for e in ev["ops"] if e["tick"] in (600, 603)] == [
        "policy_published", "controller_crash", "controller_restart"]  # fmt: skip

    audit = ev["audit"]
    assert len({a["id"] for a in audit}) == len(audit)
    refs("audit", (f"audit:{a['id']}" for a in audit))
    requests = [r for r in log if r["k"] == "request"]
    retained = [r for r in requests if r["t"] >= 600 and not (r["region"] == "apac" and 950 <= r["t"] < 1100)]
    assert [a["id"] for a in audit] == [r["rid"] for r in retained]
    assert min(a["tick"] for a in audit) >= 600
    assert not [a for a in audit if a["region"] == "apac" and 950 <= a["tick"] < 1100]
    assert [r for r in requests if r["region"] == "apac" and 950 <= r["t"] < 1100], "the gap hides real requests"
    assert all(a["app"] == audit_app(a["action"]) for a in audit)

    segments = {s["id"]: s for s in ev["audit_segments"]}
    refs("seg", (f"seg:{sid}" for sid in segments))
    gap_hours = set(range(950 // 60, (1100 - 1) // 60 + 1))  # every hour the shipper outage touches
    expected = {f"{region}:{hour}" for hour in range(10, 24) for region in REGIONS
                if not (region == "apac" and hour in gap_hours)}  # fmt: skip
    assert set(segments) == expected
    counts = collections.Counter(f"{a['region']}:{a['tick'] // 60}" for a in audit)
    assert all(s["count"] == counts[sid] for sid, s in segments.items())

    audit_ids = {a["id"] for a in audit}
    assert [a["id"] for a in ev["alerts"]] == [f"AL-{n:02d}" for n in range(1, len(ev["alerts"]) + 1)]
    refs("alert", (f"alert:{a['id']}" for a in ev["alerts"]))
    assert all(a["audit"] in audit_ids for a in ev["alerts"])
    rids = {r["rid"] for r in requests}
    assert [t["id"] for t in ev["tickets"]] == [f"TK-{n:03d}" for n in range(1, len(ev["tickets"]) + 1)]
    refs("ticket", (f"ticket:{t['id']}" for t in ev["tickets"]))
    assert all(set(t["requests"]) <= rids for t in ev["tickets"])
    assert {m["id"] for m in ev["metrics"]} == {f"MT-{app}-{hour}" for app in APPS for hour in range(24)}
    refs("metric", (f"metric:{m['id']}" for m in ev["metrics"]))


def test_named_entities_present(built):
    """Catches a world that drops or renames an entity the incident is built around, or leaves the MFE scale."""
    versions = incident_versions()
    ids = {(v["source"], v["record_id"]) for v in versions}
    latest = {}
    for v in versions:
        latest[(v["source"], v["record_id"])] = v["body"]
    named = {
        "hr": ["P-0988", "P-1043", "P-1050", "P-1101", "P-1206", "P-1310", "P-2040"],
        "services": ["S-wf-runner", "S-docs-indexer", "S-legacy-bridge"],
        "groups": ["G-FIN-APPROVERS", "G-FIN-AP-EMEA"],
        "resources": ["DOCUMENTS-LEG-03", "DOCUMENTS-PROC-17", "DOCUMENTS-OPS-08", "FINANCE-AR-02"],
        "exceptions": ["EX-205", "EX-241", "EX-318", "EX-322"],
        "delegations": ["DG-14"],
        "policies": ["V-1.0", "V-2.0", "V-2.1", "V-2.2"],
        "org": ["D-EXEC", "D-LEGAL", "D-OPS", "D-FIN", "D-FIN-OPS", "D-FIN-AP", "D-FIN-AR", "D-PROC",
                "D-PROC-EMEA", "D-PROC-GLOBAL"],
    }  # fmt: skip
    for source, records in named.items():
        for record_id in records:
            assert (source, record_id) in ids, (source, record_id)
    assert latest[("hr", "P-1043")]["display_name"] == "Rhea Castillo"
    assert latest[("hr", "P-2040")]["kind"] == "contractor"
    assert "G-FIN-AP-EMEA" in latest[("groups", "G-FIN-APPROVERS")]["members"]
    leg03 = latest[("resources", "DOCUMENTS-LEG-03")]
    assert leg03["restricted"] and "P-2040" in leg03["allow_subjects"]
    assert latest[("exceptions", "EX-318")]["subject_id"] == "P-2040"
    assert (latest[("delegations", "DG-14")]["delegator"], latest[("delegations", "DG-14")]["delegate"]) == (
        "P-1050", "P-1101")  # fmt: skip
    disabled = [v for v in versions if v["record_id"] == "S-legacy-bridge" and v["body"]["status"] == "disabled"]
    assert [v["committed_at"] for v in disabled] == [650]

    def count(source, app=None):
        return len({rid for (s, rid) in ids if s == source and (app is None or rid.startswith(app.upper() + "-"))})

    assert count("org") == 10 and 18 <= count("hr") <= 22 and count("services") == 3
    assert 22 <= count("accounts") <= 28 and 22 <= count("resources") <= 26
    assert (count("resources", "documents"), count("resources", "finance"), count("resources", "procurement")) == (
        8, 6, 5)  # fmt: skip
    assert 4 <= count("resources", "workflow") <= 6
    for source in ("groups", "legacy_groups"):
        groups = {rid: body["members"] for (s, rid), body in latest.items() if s == source}
        assert nesting_depth(groups) >= 3, source
        assert any(g in groups.get(m, []) for g, members in groups.items() for m in members), source  # a cycle
        assert any(body["dynamic_department"] for (s, _), body in latest.items() if s == source), source
    con = sqlite3.connect(built / "incident" / "snapshot" / "state.sqlite")
    try:
        stored = {(s, r) for s, r in con.execute("select source, record_id from versions")}
    finally:
        con.close()
    assert stored == ids


def _ticket_kind(ticket, requests, oracle):
    allowed = [oracle.allowed(r["t"], r["account"], r["action"], r["resource"], r["on_behalf_of"])
               for r in (requests[rid] for rid in ticket["requests"])]  # fmt: skip
    return "wrong" if sum(allowed) >= 2 else "upheld" if not any(allowed) else "mixed"


def test_tickets_and_metrics_rules(bundle):
    """Catches helpdesk tickets that give the answer away or miss the prominent symptom, and metrics that do not
    count what the run did: finance EMEA approvers dominate the tickets about access the policy allows after the
    cutover; tickets about access the policy denies come at a comparable rate with the same fields and template;
    every metric equals the run's counts; workflow runs fail at the highest hourly rate after tick 600."""
    ev, log, versions = bundle
    oracle = PolicyOracle(versions)
    requests = {r["rid"]: r for r in log if r["k"] == "request"}
    tickets = ev["tickets"]
    kinds = collections.Counter()
    after = collections.Counter()
    for ticket in tickets:
        kind = _ticket_kind(ticket, requests, oracle)
        kinds[kind] += 1
        assert all(requests[rid]["outcome"] == "denied" and requests[rid]["origin"] == "workload"
                   for rid in ticket["requests"])  # fmt: skip
        assert len(ticket["requests"]) >= 2 and ticket["hour"] == ticket["tick"] // 60
        if kind == "wrong" and ticket["tick"] >= 600:
            after["ap" if ticket["subject"] in AP_APPROVERS and ticket["app"] == "finance" else "other"] += 1
    assert kinds["mixed"] == 0
    assert kinds["wrong"] >= 10 and 0.5 * kinds["wrong"] <= kinds["upheld"] <= kinds["wrong"]
    assert after["ap"] > 2 * after["other"], after
    assert len({(t["subject"], t["app"], t["hour"]) for t in tickets}) == len(tickets)
    assert len({tuple(sorted(t)) for t in tickets}) == 1  # the same fields on every ticket
    pattern = re.escape(TEMPLATE).replace(r"\{subject\}", r"P-\d{4}").replace(r"\{app\}", "[a-z]+")
    pattern = pattern.replace(r"\{action\}", r"[a-z_.]+").replace(r"\{count\}", r"\d+").replace(r"\{hour\}", r"\d+")
    assert all(re.fullmatch(pattern, t["text"]) for t in tickets)

    by_key = {(m["app"], m["hour"]): m for m in ev["metrics"]}
    counted = collections.Counter()
    for r in requests.values():
        counted[(audit_app(r["action"]), r["t"] // 60, r["outcome"])] += 1
        counted[(audit_app(r["action"]), r["t"] // 60, "requests")] += 1
    runs = {r["rid"]: r for r in requests.values() if r["action"] == "workflow.run" and r["outcome"] == "allowed"}
    failed = {r["origin"][len("workflow:"):] for r in requests.values()
              if r["origin"].startswith("workflow:") and r["outcome"] != "allowed"}  # fmt: skip
    for (app, hour), metric in by_key.items():
        for field in ("requests", "allowed", "denied", "rejected", "deferred"):
            assert metric[field] == counted[(app, hour, field)], (app, hour, field)
        if app == "workflow":
            started = [rid for rid, r in runs.items() if r["t"] // 60 == hour]
            assert metric["runs_started"] == len(started)
            assert metric["runs_failed"] == len([rid for rid in started if rid in failed])
        else:
            assert "runs_started" not in metric

    def rate(metric):
        if metric["app"] == "workflow":
            return metric["runs_failed"] / metric["runs_started"] if metric["runs_started"] else None
        return (metric["denied"] + metric["rejected"]) / metric["requests"] if metric["requests"] else None

    mean = {}
    for app in APPS:
        values = [rate(by_key[(app, hour)]) for hour in range(10, 24)]
        values = [v for v in values if v is not None]
        mean[app] = sum(values) / len(values)
    assert max(mean, key=mean.get) == "workflow", mean
    assert all(rate(by_key[("workflow", hour)]) in (0, None) for hour in range(0, 9))  # a spike, not a baseline


def test_alerts_follow_the_monitoring_rules(bundle):
    """Catches a rule engine that alerts on denied or unretained requests, or misses the leads the incident needs:
    the legitimate contractor's restricted edit (EX-318), on-behalf approval (DG-14), and indexer's restricted
    reads, next to real violations; and a schedule that puts an alerted request inside a propagation window."""
    ev, _, versions = bundle
    oracle = PolicyOracle(versions)
    audit = {a["id"]: a for a in ev["audit"]}
    alerts = ev["alerts"]
    assert not [a["id"] for a in alerts if in_window(oracle, audit[a["audit"]])]  # leads are never transient
    legitimate = [a for a in alerts if oracle.allowed(a["tick"], a["account"], a["action"], a["resource"],
                                                      a["on_behalf_of"])]  # fmt: skip
    assert 3 <= len(legitimate) < len(alerts)
    assert all(audit[a["audit"]]["outcome"] == "allowed" for a in alerts)
    assert all(a["replica"] == f"{audit[a['audit']]['app']}/{audit[a['audit']]['region']}" for a in alerts)
    by_rule = collections.defaultdict(list)
    for a in alerts:
        by_rule[a["rule"]].append((a["account"], a["action"], a["resource"], a["on_behalf_of"]))
    assert ("a-lortiz", "documents.modify", "DOCUMENTS-LEG-03", None) in by_rule["contractor_on_restricted"]
    assert any(obo == "P-1050" for *_, obo in by_rule["on_behalf_approval"])
    assert {r for _, _, r, _ in by_rule["service_on_restricted"]} == {"DOCUMENTS-LEG-03", "DOCUMENTS-LEG-05"}
    assert {a for a, *_ in by_rule["inactive_principal_activity"]} == {"a-rcastillo"}
    assert {a for a, *_ in by_rule["access_after_exception_expiry"]} == {"a-jweber", "a-amori"}
    assert by_rule["approval_without_direct_entitlement"] and by_rule["legacy_path_access"]
    assert 8 <= len(alerts) <= 20


def test_distractor_episodes_present(bundle):
    """Catches a schedule that lost one of the correctly handled episodes that carry the presence-bias load: the
    account relink, the dynamic department group change with a transfer, the `procurement/us` and
    `documents/apac` outages caught up on return, the duplicate and delayed delivery burst, and the in-order
    back-dated correction of a filler person."""
    ev, log, versions = bundle
    changes = ev["replica_changes"]
    delivered = collections.defaultdict(list)
    for d in ev["deliveries"]:
        delivered[d["seq"]].append((d["tick"], d["attempt"]))
    events = {(e["source"], e["record_id"], e["record_version"]): e for e in ev["events"]}

    relink = [v for v in versions if v["source"] == "accounts" and v["record_id"] == "a-ops-oncall"]
    assert [v["body"]["subject_id"] for v in relink] == ["P-1172", "P-1185"]
    assert any(c["op"] == "replica.put_account" and c["args"]["account_id"] == "a-ops-oncall"
               and c["args"]["subject_id"] == "P-1185" for c in changes)  # fmt: skip

    moved = [v for v in versions if v["source"] == "hr" and v["record_id"] == "P-1185"]
    assert moved[-1]["body"]["department_id"] == "D-PROC-GLOBAL" and moved[-1]["committed_at"] == 1170
    dynamic = [v for v in versions if v["record_id"] == "G-PROC-GLOBAL-TEAM"]
    assert dynamic and dynamic[-1]["body"]["dynamic_department"] == "D-PROC-GLOBAL"
    assert any(c["op"] == "replica.put_grant" and c["args"]["subject_id"] == "P-1185"
               and c["args"]["action"] == "procurement.create_order"
               and c["args"]["resource_id"] == "PROCUREMENT-CAT-01" and c["tick"] >= 1170 for c in changes)  # fmt: skip

    ops = [(e["tick"], e["kind"], e.get("replica")) for e in ev["ops"]]
    for replica, start, end in (("procurement/us", 700, 760), ("documents/apac", 1200, 1215)):
        assert (start, "replica_outage_start", replica) in ops and (end, "replica_outage_end", replica) in ops
        caught_up = [c for c in changes if c["replica"] == replica and c["tick"] == end]
        assert any(c["op"] != "replica.put_meta" for c in caught_up), replica

    burst = [e for e in ev["events"] if schedule.BURST <= e["committed_at"] < schedule.BURST + 5]
    assert len(burst) == 5
    assert any(attempt >= 2 for e in burst for _, attempt in delivered[e["seq"]])
    assert any(tick == e["committed_at"] + 4 for e in burst for tick, _ in delivered[e["seq"]])

    leave, correction = events[("hr", "P-1249", 2)], events[("hr", "P-1249", 3)]
    assert correction["effective_at"] < correction["committed_at"]
    assert max(t for t, _ in delivered[leave["seq"]]) < min(t for t, _ in delivered[correction["seq"]])
    assert [r for r in log if r["k"] == "request" and r["t"] > correction["committed_at"]
            and r["account"] == account_of("P-1249") and r["outcome"] == "allowed"], "the corrected person works again"
