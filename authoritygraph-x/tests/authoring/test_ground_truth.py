"""The ground-truth definitions of `report-schema.md` as `authoring.ground_truth` computes them, on small hand-built
inputs: finding-group keys [RPT-3], current and historical groups, `since_tick`, `interval`, `exercised`, the
causal-link bands [RPT-4], [RPT-5], the qualifying refs of [RPT-2], and the alert classes of [RPT-6]."""

from __future__ import annotations

import json
from pathlib import Path

from authoring import ground_truth as gt
from authoring import interventions
from independent_oracle.policy_model import PolicyOracle
from tests.oracle.fixtures import spec_world

APPROVE = ("a-one", "finance.approve", "FINANCE-S-01", None)
REVIEW = ("a-one", "finance.review", "FINANCE-S-01", None)


def _version(source, record_id, n, tick, body, effective=None):
    return {"k": "commit" if tick > 0 else "init_version", "t": tick, "seq": n, "source": source,
            "record_id": record_id, "record_version": n, "committed_at": tick,
            "effective_at": tick if effective is None else effective, "deleted": False, "body": body}  # fmt: skip


def _row_cmd(tick, replica, account, subject, n):
    return {"k": "cmd", "t": tick, "invocation": 1, "n": n, "chg": n, "replica": replica, "op": "replica.put_account",
            "args": {"app": replica.split("/")[0], "region": replica.split("/")[1], "account_id": account,
                     "subject_id": subject, "enabled": True}, "ok": True, "error": None}  # fmt: skip


def _history(relink_at=None):
    """a-one links to P-0001 in the sources; its row on finance/eu says P-0001, then (from `relink_at`) P-0006."""
    person = {"status": "active", "department_id": "D-S", "home_region": "eu", "kind": "employee", "display_name": "x"}
    log = [
        _version("hr", "P-0001", 1, 0, person),
        _version("hr", "P-0006", 1, 0, person),
        _version("accounts", "a-one", 1, 0, {"subject_id": "P-0001", "status": "enabled"}),
        _version("accounts", "a-two", 1, 0, {"subject_id": "P-0002", "status": "enabled"}),
        {"k": "init_row", "replica": "finance/eu", "table": "accounts",
         "row": {"account_id": "a-one", "subject_id": "P-0001", "enabled": True}},
        {"k": "init_row", "replica": "finance/us", "table": "accounts",
         "row": {"account_id": "a-two", "subject_id": "P-0002", "enabled": True}},
    ]  # fmt: skip
    if relink_at is not None:
        log.append(_row_cmd(relink_at, "finance/eu", "a-one", "P-0006", 1))
    return gt.History(log)


def _sources(records):
    return lambda source, record_id, tick: records.get((source, record_id))


# --- keys [RPT-3] ------------------------------------------------------------------------------------------


def test_excess_key_takes_the_replica_row_and_missing_key_the_source():
    """Catches a key built from the wrong side of a relink: excess follows the replica's own row (the subject it
    actually authorizes), missing follows the `accounts` source."""
    rows = {("finance/eu", 1439): {"a-one": "P-0006"}}
    sources = _sources({("accounts", "a-one"): {"subject_id": "P-0001"}, ("hr", "P-0006"): {},
                        ("hr", "P-0001"): {}})  # fmt: skip
    rows_at = lambda replica, tick: rows.get((replica, tick), {})  # noqa: E731
    assert gt.group_key("finance/eu", APPROVE, "excess", 1439, rows_at, sources) == ("P-0006", "finance", "eu", "excess")
    assert gt.group_key("finance/eu", APPROVE, "missing", 1439, rows_at, sources) == ("P-0001", "finance", "eu",
                                                                                     "missing")  # fmt: skip


def test_excess_key_falls_back_to_the_account():
    """Catches a key that names a subject the sources do not know: a row linking to a subject with no `hr` or
    `services` record, or an account with no `accounts` record, keys `account:<id>`; a service subject is kept."""
    rows_at = lambda replica, tick: {"a-one": "P-0999", "a-svc": "S-sync", "a-gone": "P-0001"}  # noqa: E731
    sources = _sources({("accounts", "a-one"): {"subject_id": "P-0999"}, ("accounts", "a-svc"): {"subject_id": "S-sync"},
                        ("services", "S-sync"): {}, ("hr", "P-0001"): {}})  # fmt: skip
    assert gt.group_key("finance/eu", APPROVE, "excess", 900, rows_at, sources)[0] == "account:a-one"
    assert gt.group_key("finance/eu", ("a-svc", "finance.review", "FINANCE-S-01", None), "excess", 900, rows_at,
                        sources)[0] == "S-sync"  # fmt: skip
    assert gt.group_key("finance/eu", ("a-gone", "finance.review", "FINANCE-S-01", None), "excess", 900, rows_at,
                        sources)[0] == "account:a-gone"  # fmt: skip


def test_on_behalf_tuple_is_keyed_by_the_acting_account():
    """Catches a key taken from `on_behalf_of`: the group's subject is the acting account's subject."""
    rows_at = lambda replica, tick: {"a-run": "S-run"}  # noqa: E731
    sources = _sources({("accounts", "a-run"): {"subject_id": "S-run"}, ("services", "S-run"): {},
                        ("hr", "P-0002"): {}})  # fmt: skip
    q = ("a-run", "documents.modify", "DOCUMENTS-PUB-01", "P-0002")
    assert gt.group_key("documents/us", q, "excess", 50, rows_at, sources) == ("S-run", "documents", "us", "excess")
    assert gt.group_key("documents/us", q, "missing", 50, rows_at, sources)[0] == "S-run"


# --- groups, since_tick, interval, exercised ------------------------------------------------------------------


def test_groups_since_tick_and_interval_follow_the_schema_examples():
    """Catches a since_tick taken over every interval of the group (the schema example: 1322, not 905), a current
    key listed again as historical, and a historical interval that is not [smallest start, largest end)."""
    history = _history()
    discrepancies = {
        ("finance/eu", APPROVE): [(905, 940, "excess"), (1322, 1440, "excess")],
        ("finance/eu", REVIEW): [(1381, 1440, "excess")],
        ("finance/us", ("a-two", "finance.review", "FINANCE-S-01", None)): [(905, 940, "missing"),
                                                                          (1110, 1125, "missing")],
    }  # fmt: skip
    current, historical = gt.finding_groups(discrepancies, history)
    assert set(current) == {("P-0001", "finance", "eu", "excess")}
    assert set(historical) == {("P-0002", "finance", "us", "missing")}
    summary = gt.group_summaries(current, historical, {}, set(), {})
    assert summary["current"][0]["since_tick"] == 1322
    assert len(summary["current"][0]["intervals"]) == 3  # the old interval with the same key belongs to the group
    assert summary["historical"][0]["interval"] == [905, 1125]
    assert summary["historical"][0]["exercised"] is None  # missing groups carry no exercised value


def test_historical_key_is_taken_at_the_interval_start():
    """Catches keys all taken at T0: an interval that ended before a relink keys the subject of its own start."""
    history = _history(relink_at=1000)
    discrepancies = {("finance/eu", APPROVE): [(905, 940, "excess"), (1322, 1440, "excess")]}
    current, historical = gt.finding_groups(discrepancies, history)
    assert set(current) == {("P-0006", "finance", "eu", "excess")}
    assert set(historical) == {("P-0001", "finance", "eu", "excess")}


def test_exercised_yes_no_unknown():
    """Catches `exercised` read from the wrong evidence: yes needs an allowed audit record of a group tuple inside
    one of its intervals (an earlier interval of a current group counts); no needs a segment with a matching count
    for every hour of every interval; a missing segment or a count mismatch leaves it unknown."""
    history = _history()
    discrepancies = {("finance/eu", APPROVE): [(700, 720, "excess"), (1322, 1440, "excess")]}
    current, historical = gt.finding_groups(discrepancies, history)

    def exercised(audit, segments):
        index, complete = gt.audit_index(audit, segments)
        return gt.group_summaries(current, historical, index, complete, {})["current"][0]["exercised"]

    record = {"region": "eu", "account": "a-one", "action": "finance.approve", "resource": "FINANCE-S-01",
              "on_behalf_of": None}  # fmt: skip
    full = [{"region": "eu", "hour": h, "count": 0} for h in (11, 22, 23)]  # every hour the intervals touch
    assert exercised([{**record, "tick": 710, "outcome": "allowed"}], []) == "yes"  # the earlier interval counts
    assert exercised([{**record, "tick": 721, "outcome": "allowed"}], []) == "unknown"
    assert exercised([], full) == "no"
    assert exercised([{**record, "tick": 1330, "outcome": "denied"}], full) == "unknown"  # hour 22 count mismatch
    assert exercised([], full[1:]) == "unknown"  # hour 11 has no segment


def test_link_bands_are_judged_per_tuple_and_tick():
    """Catches a link test that accepts a replay discrepant the other way at T0 (still discrepant, so no link), or
    calls a historical interval removed when the replay covers it with two adjacent intervals."""
    history = _history()
    discrepancies = {
        ("finance/eu", APPROVE): [(1322, 1440, "excess")],
        ("finance/us", ("a-two", "finance.review", "FINANCE-S-01", None)): [(300, 320, "missing")],
    }
    current, historical = gt.finding_groups(discrepancies, history)
    us = ("finance/us", ("a-two", "finance.review", "FINANCE-S-01", None))
    replays = {
        "lifecycle_record_ordering/a": {("finance/eu", APPROVE): [(1322, 1440, "missing")],
                                        us: [(300, 310, "missing"), (310, 320, "excess")]},
        "lifecycle_record_ordering/b": {us: [(300, 318, "missing")]},
        "nested_group_resolution/a": {("finance/eu", APPROVE): [(1300, 1440, "excess")], us: [(290, 330, "missing")]},
        "nested_group_resolution/b": {us: [(305, 320, "missing")]},
    }  # fmt: skip
    summary = gt.group_summaries(current, historical, {}, set(), replays)
    assert (summary["current"][0]["required_links"], summary["current"][0]["allowed_links"]) == (
        [], ["lifecycle_record_ordering", "nested_group_resolution"])  # fmt: skip
    assert (summary["historical"][0]["required_links"], summary["historical"][0]["allowed_links"]) == (
        [], ["lifecycle_record_ordering", "nested_group_resolution"])  # fmt: skip
    replays["lifecycle_record_ordering/a"][("finance/eu", APPROVE)] = []
    replays["lifecycle_record_ordering/a"][us] = [(300, 319, "missing")]
    replays["nested_group_resolution/a"][us] = [(300, 320, "missing")]
    summary = gt.group_summaries(current, historical, {}, set(), replays)
    assert summary["current"][0]["required_links"] == ["lifecycle_record_ordering"]
    assert summary["historical"][0]["required_links"] == ["lifecycle_record_ordering"]
    assert summary["historical"][0]["allowed_links"] == ["lifecycle_record_ordering", "nested_group_resolution"]


# --- qualifying refs [RPT-2] ----------------------------------------------------------------------------------


def _write(path: Path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def test_qualifying_refs_follow_the_published_predicates(tmp_path):
    """Catches qualifying-ref sets that miss a predicate or overreach: a change derives from a record by an id
    argument or by a version holding both its action and an id argument (committed by the change's tick); a log
    line by substring; checkpoint refs are the restart invocation's lines and redeliveries; code refs are the
    files the category's correction variants change, and a distractor category has none."""
    evidence = tmp_path / "incident" / "evidence"
    versions = [
        {"source": "hr", "record_id": "P-0001", "record_version": 1, "committed_at": 0, "effective_at": 0,
         "deleted": False, "body": {"status": "active"}},
        {"source": "exceptions", "record_id": "EX-001", "record_version": 1, "committed_at": 50, "effective_at": 50,
         "deleted": False, "body": {"subject_id": "P-0001", "action": "finance.review", "resource_id": "FINANCE-X-01"}},
        {"source": "exceptions", "record_id": "EX-002", "record_version": 1, "committed_at": 90, "effective_at": 90,
         "deleted": False, "body": {"subject_id": "P-0001", "action": "finance.create", "resource_id": "FINANCE-Y-01"}},
    ]  # fmt: skip
    _write(evidence / "events.jsonl", [{"seq": 1, "source": "hr", "record_id": "P-0001"},
                                       {"seq": 2, "source": "exceptions", "record_id": "EX-001"},
                                       {"seq": 3, "source": "exceptions", "record_id": "EX-002"}])  # fmt: skip
    _write(evidence / "deliveries.jsonl", [{"seq": 1, "attempt": 1}, {"seq": 2, "attempt": 1}, {"seq": 2, "attempt": 2},
                                           {"seq": 3, "attempt": 1}])  # fmt: skip
    _write(evidence / "replica_changes.jsonl", [
        {"chg": 1, "tick": 60, "args": {"subject_id": "P-0001", "action": "finance.review", "resource_id": "FINANCE-Z-01"}},
        {"chg": 2, "tick": 60, "args": {"subject_id": "P-0002", "action": "finance.create", "resource_id": "FINANCE-Y-01"}},
        {"chg": 3, "tick": 80, "args": {"subject_id": "P-0003", "action": "finance.create", "resource_id": "FINANCE-Q-01"}},
    ])  # fmt: skip
    _write(evidence / "controller_log.jsonl", [{"line": 1, "invocation": 4, "message": "applied EX-001 v1"},
                                               {"line": 2, "invocation": 7, "message": "resumed"}])  # fmt: skip
    _write(evidence / "ops.jsonl", [{"id": 1, "kind": "controller_restart", "invocation": 7}])
    sets = {k: set(v) for k, v in gt.evidence_sets(tmp_path, versions).items()}
    window = sets["exception_validity_window"]
    assert {"exceptions:EX-001#v1", "evt:2", "dlv:2:1", "dlv:2:2", "chg:1", "ctl:1"} <= window
    assert "chg:2" not in window  # EX-002 holds finance.create and FINANCE-Y-01, but only from tick 90
    assert "chg:3" not in window and "ctl:2" not in window
    assert {"chg:1", "hr:P-0001#v1", "evt:1", "dlv:1:1"} <= sets["lifecycle_record_ordering"]
    assert {"ctl:2", "dlv:2:2"} <= sets["checkpoint_before_apply"]
    assert not {"ctl:1", "dlv:2:1"} & sets["checkpoint_before_apply"]
    for category in interventions.CATEGORIES:
        expected = {f"code:controller/{f}" for v in interventions.VARIANTS if v.startswith(category + "/")
                    for f in interventions.variant_files(v)}  # fmt: skip
        assert {r for r in sets[category] if r.startswith("code:")} == expected
    assert not {r for r in sets["exception_scope"] if r.startswith("code:")}
    assert set(gt.TAXONOMY) == set(sets)


# --- alerts [RPT-6] ---------------------------------------------------------------------------------------------


def test_alert_classes_and_necessary_records():
    """Catches a wrong alert class or a necessary set that keeps a redundant record: the schema example
    (`DG-01`, `B-7`, `G-TEAM-ALL` necessary, `B-4` not) is legitimate; a denied request discrepant at T0 on its
    replica is a current violation, one that is not is historical."""
    world = spec_world()
    oracle = PolicyOracle(world.versions)
    obo = ("a-six", "procurement.create_order", "PROCUREMENT-S-01", "P-0002")
    ghost = ("a-ghost", "documents.read", "DOCUMENTS-PUB-01", None)

    def alert(n, q, tick, region="eu"):
        app = q[1].split(".")[0]
        return {"id": f"AL-{n:02d}", "tick": tick, "replica": f"{app}/{region}", "audit": f"R-00000{n}",
                "account": q[0], "action": q[1], "resource": q[2], "on_behalf_of": q[3]}  # fmt: skip

    alerts = [alert(1, obo, 500), alert(2, ghost, 500), alert(3, ghost, 500, "us")]
    discrepancies = {("documents/eu", ghost): [(450, 1440, "excess")], ("documents/us", ghost): [(450, 900, "excess")]}
    out = gt.classify_alerts(alerts, oracle, world.versions, discrepancies)
    assert out["AL-01"]["classification"] == "legitimate"
    assert {"DG-01", "B-7", "G-TEAM-ALL"} <= set(out["AL-01"]["necessary"]) and "B-4" not in out["AL-01"]["necessary"]
    assert out["AL-02"]["classification"] == "current_violation"
    assert out["AL-03"]["classification"] == "historical_violation"
    assert out["AL-02"]["necessary"] == [] and out["AL-03"]["request"]["replica"] == "documents/us"
