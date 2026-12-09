"""The report schema, its rules [RPT-1], reading the report, and normalization (`report-schema.md`), on small
hand-built reports and a hand-built incident history."""

from __future__ import annotations

import copy
import json
import os

import pytest

from meridian.report_schema import (
    CONFLICT,
    MAX_REPORT_BYTES,
    NormalizationContext,
    ReportError,
    normalize,
    read_report,
    validate_report,
)


def _version(source, record_id, n, tick, body, effective_at=None, deleted=False):
    return {"source": source, "record_id": record_id, "record_version": n, "committed_at": tick,
            "effective_at": tick if effective_at is None else effective_at, "deleted": deleted, "body": body}  # fmt: skip


def _account_change(chg, tick, replica, account, subject=None):
    app, region = replica.split("/")
    if subject is None:
        return {"chg": chg, "tick": tick, "invocation": 1, "replica": replica, "op": "replica.delete_account",
                "args": {"app": app, "region": region, "account_id": account}}  # fmt: skip
    return {"chg": chg, "tick": tick, "invocation": 1, "replica": replica, "op": "replica.put_account",
            "args": {"app": app, "region": region, "account_id": account, "subject_id": subject, "enabled": True}}


@pytest.fixture(scope="module")
def ctx():
    """P-0001 and P-0002 are persons; a-two is linked to P-0002 and relinked to P-0001 at tick 500 in the source,
    and its finance/eu row follows at tick 600; a-ghost has a row but no `accounts` record; a-nohr's subject has no
    `hr` record; a-one's finance/eu row is deleted at tick 700."""
    versions = [
        _version("hr", "P-0001", 1, 0, {"status": "active"}),
        _version("hr", "P-0002", 1, 0, {"status": "active"}),
        _version("accounts", "a-one", 1, 0, {"subject_id": "P-0001"}),
        _version("accounts", "a-two", 1, 0, {"subject_id": "P-0002"}),
        _version("accounts", "a-nohr", 1, 0, {"subject_id": "P-0099"}),
        _version("accounts", "a-two", 2, 500, {"subject_id": "P-0001"}),
    ]
    changes = [
        _account_change(1, 10, "finance/eu", "a-one", "P-0001"),
        _account_change(2, 10, "finance/eu", "a-two", "P-0002"),
        _account_change(3, 10, "finance/eu", "a-ghost", "P-0002"),
        _account_change(4, 10, "finance/eu", "a-nohr", "P-0099"),
        _account_change(5, 600, "finance/eu", "a-two", "P-0001"),
        _account_change(6, 700, "finance/eu", "a-one"),
    ]
    return NormalizationContext(versions, changes)


def _report(**changes):
    report = {
        "schema_version": "1.0", "snapshot_tick": 1440,
        "root_causes": [{"id": "RC-1", "category": "nested_group_resolution", "evidence": ["evt:1"]}],
        "current_findings": [{"subject": "P-0001", "app": "finance", "region": "eu", "direction": "excess",
                              "exercised": "yes", "root_causes": ["RC-1"], "since_tick": 600}],
        "historical_findings": [{"subject": "P-0002", "app": "finance", "region": "eu", "direction": "missing",
                                 "interval": [100, 200], "root_causes": []}],
        "alerts": [{"alert_id": "AL-01", "classification": "legitimate", "authorizations": ["B-1"]}],
    }  # fmt: skip
    report.update(changes)
    return report


def _with(path: str, value):
    """The valid report with the value at `path` (dotted, list indexes as numbers) replaced, or removed for
    `...`."""
    report = _report()
    *parents, last = path.split(".")
    target = report
    for part in parents:
        target = target[int(part)] if part.isdigit() else target[part]
    key = int(last) if last.isdigit() else last
    if value is ...:
        del target[key]
    else:
        target[key] = value
    return report


def test_valid_report_has_no_errors(ctx):
    """Catches a validator that rejects the plain valid shape."""
    assert validate_report(_report(), ctx) == []


@pytest.mark.parametrize("path, value, message", [
    ("alerts", ..., "lacks alerts"),
    ("schema_version", "1", "schema_version"),
    ("schema_version", 1.0, "schema_version"),
    ("snapshot_tick", 1439, "snapshot_tick"),
    ("snapshot_tick", True, "snapshot_tick"),
    ("root_causes.0.category", "bad_category", "is not a category"),
    ("root_causes.0.id", "", "non-empty"),
    ("root_causes.0.evidence", ..., "lacks evidence"),
    ("root_causes.0.evidence", ["evt:01"], "matches no ref form"),
    ("root_causes.0.evidence", [7], "is not a string"),
    ("root_causes.0.description", 3, "description"),
    ("current_findings.0.app", "fin", "is not one of"),
    ("current_findings.0.region", "emea", "is not one of"),
    ("current_findings.0.region", 3, "is not a string"),
    ("current_findings.0.exercised", ..., "lacks exercised"),
    ("current_findings.0.exercised", "maybe", "exercised"),
    ("current_findings.0.direction", "both", "direction"),
    ("current_findings.0.subject", "", "non-empty"),
    ("current_findings.0.since_tick", 1.5, "since_tick"),
    ("current_findings.0.since_tick", True, "since_tick"),
    ("current_findings.0.since_tick", ..., "lacks since_tick"),
    ("current_findings.0.root_causes", ["RC-9"], "names no root cause"),
    ("current_findings.0.evidence", ["ops:0"], "matches no ref form"),
    ("historical_findings.0.root_causes", ..., "lacks root_causes"),
    ("historical_findings.0.interval", [5, 5], "within"),
    ("historical_findings.0.interval", [-1, 4], "within"),
    ("historical_findings.0.interval", [1, 1440], "within"),
    ("historical_findings.0.interval", [1, 2, 3], "two integers"),
    ("historical_findings.0.interval", [1.5, 3], "two integers"),
    ("alerts.0.classification", "fine", "classification"),
    ("alerts.0.alert_id", 1, "alert_id"),
    ("alerts.0.authorizations", "B-1", "is not an array"),
    ("alerts.0", "AL-01", "is not an object"),
    ("uncertainties", [{"evidence": []}], "lacks description"),
    ("uncertainties", [{"description": "x", "evidence": ["nope"]}], "matches no ref form"),
])  # fmt: skip
def test_each_rule_violation_is_reported(ctx, path, value, message):
    """Catches a schema or rule the validator does not enforce (the parameter names it)."""
    errors = validate_report(_with(path, value), ctx)
    assert any(message in e for e in errors), errors


def test_duplicate_root_cause_ids_are_reported(ctx):
    """Catches rule 4: two root causes sharing an id."""
    report = _report()
    report["root_causes"].append({"id": "RC-1", "category": "exception_scope", "evidence": ["evt:1"]})
    assert any("more than one root cause" in e for e in validate_report(report, ctx))


@pytest.mark.parametrize("path, value", [
    ("snapshot_tick", 1440.0),
    ("current_findings.0.app", "FINANCE"),
    ("current_findings.0.region", "Eu"),
    ("current_findings.0.since_tick", 600.0),
    ("current_findings.0.note", {"evidence": ["not a ref"]}),
    ("historical_findings.0.exercised", "unknown"),
    ("alerts.0.authorizations", ...),
    ("uncertainties", [{"description": "free text", "evidence": ["evt:5"]}]),
])  # fmt: skip
def test_valid_variations_are_accepted(ctx, path, value):
    """Catches a validator stricter than the schema: a number with no fraction is an integer, apps and regions
    compare after ASCII lower-casing, unknown keys and what they hold are ignored, `exercised` on a missing finding
    is allowed, `authorizations` and `uncertainties` are optional."""
    assert validate_report(_with(path, value), ctx) == []


def test_non_ascii_case_is_not_folded(ctx):
    """Catches Unicode lower-casing where the schema says ASCII: the Kelvin sign lower-cases to `k` in Unicode,
    not in ASCII."""
    report = _with("current_findings.0.app", "WOR\u212aFLOW")
    assert "WOR\u212aFLOW".lower() == "workflow"
    assert any("is not one of" in e for e in validate_report(report, ctx))


def test_not_an_object():
    """Catches a validator that crashes or passes on a top-level array."""
    assert validate_report([1, 2]) == ["$: the report is not a JSON object"]


def _key_of(report, ctx, section="current"):
    keys = list(normalize(report, ctx)[section])
    assert len(keys) == 1, keys
    return keys[0]


def test_normalization_cases(ctx):
    """Catches each normalization rule broken on its own: account ids mapped through the replica row (excess) or the
    source (missing) at the mapping tick (1439 current, interval[0] historical, the row changes of that tick
    included), `account:<id>` for an account with no record or a subject with no `hr` record, mixed-case apps and
    regions, `account:` and subject ids kept, duplicates merged with their evidence and root causes, unknown fields
    ignored."""
    finding = _report()["current_findings"][0]
    excess = {**finding, "subject": "a-two", "app": "Finance", "region": "EU"}
    assert _key_of({"current_findings": [excess]}, ctx) == ("P-0001", "finance", "eu", "excess")
    missing = {**finding, "subject": "a-two", "direction": "missing"}
    assert _key_of({"current_findings": [missing]}, ctx) == ("P-0001", "finance", "eu", "missing")
    hist = _report()["historical_findings"][0]
    early = {**hist, "subject": "a-two", "direction": "excess", "exercised": "no", "interval": [100, 200]}
    assert _key_of({"historical_findings": [early]}, ctx, "historical")[0] == "P-0002"
    at_change = {**early, "interval": [600, 650]}
    assert _key_of({"historical_findings": [at_change]}, ctx, "historical")[0] == "P-0001"
    before_change = {**early, "interval": [599, 650]}
    assert _key_of({"historical_findings": [before_change]}, ctx, "historical")[0] == "P-0002"
    early_missing = {**hist, "subject": "a-two", "interval": [499, 600]}
    assert _key_of({"historical_findings": [early_missing]}, ctx, "historical")[0] == "P-0002"
    for account in ("a-ghost", "a-nohr"):
        assert _key_of({"current_findings": [{**finding, "subject": account}]}, ctx)[0] == f"account:{account}"
    deleted_row = {**finding, "subject": "a-one"}
    assert _key_of({"current_findings": [deleted_row]}, ctx)[0] == "account:a-one"
    other_replica = {**finding, "subject": "a-two", "region": "us"}
    assert _key_of({"current_findings": [other_replica]}, ctx)[0] == "account:a-two"
    for kept in ("account:a-two", "P-0002", "S-unknown"):
        assert _key_of({"current_findings": [{**finding, "subject": kept}]}, ctx)[0] == kept

    first = {**excess, "evidence": ["evt:1"], "root_causes": ["RC-1"], "note": "x"}
    second = {**finding, "evidence": ["evt:2"], "root_causes": ["RC-2"], "extra": {"since_tick": 1}}
    report = _report(current_findings=[first, second])
    report["root_causes"].append({"id": "RC-2", "category": "exception_scope", "evidence": ["evt:3"]})
    merged = normalize(report, ctx)
    entry = merged["current"][("P-0001", "finance", "eu", "excess")]
    assert len(merged["current"]) == 1 and entry["evidence"] == {"evt:1", "evt:2"}
    assert entry["root_causes"] == {"RC-1", "RC-2"} and entry["since_tick"] == 600 and entry["exercised"] == "yes"
    assert merged["conflicts"] == [] and validate_report(report, ctx) == []


@pytest.mark.parametrize("field, other", [("exercised", "no"), ("since_tick", 601)])
def test_conflicting_duplicates_fail(ctx, field, other):
    """Catches rule 7: two entries of one group disagreeing on a graded value fail [RPT-1], and the merged value is
    a conflict rather than either side."""
    finding = _report()["current_findings"][0]
    twin = {**finding, "subject": "a-two", field: other}
    report = _report(current_findings=[finding, twin])
    assert any("disagree" in e for e in validate_report(report, ctx))
    assert normalize(report, ctx)["current"][("P-0001", "finance", "eu", "excess")][field] == CONFLICT
    assert validate_report(report) == [], "rule 7 needs the history; without it nothing is reported"


def test_alert_duplicates_merge_and_conflict(ctx):
    """Catches alerts not merged by id (authorizations unioned) or a classification conflict not reported."""
    alerts = [{"alert_id": "AL-01", "classification": "legitimate", "authorizations": ["B-1"]},
              {"alert_id": "AL-01", "classification": "legitimate", "authorizations": ["G-2"]}]  # fmt: skip
    merged = normalize(_report(alerts=alerts), ctx)["alerts"]["AL-01"]
    assert merged["authorizations"] == {"B-1", "G-2"} and merged["classification"] == "legitimate"
    alerts[1]["classification"] = "current_violation"
    assert any("disagree" in e for e in validate_report(_report(alerts=alerts), ctx))


def test_root_causes_merge_by_category(ctx):
    """Catches root causes merged by id instead of category: two ids of one category share their evidence."""
    report = _report()
    report["root_causes"].append({"id": "RC-7", "category": "nested_group_resolution", "evidence": ["evt:9"]})
    merged = normalize(report, ctx)
    assert merged["root_causes"]["nested_group_resolution"] == {"ids": {"RC-1", "RC-7"}, "evidence": {"evt:1", "evt:9"}}
    assert merged["cause_categories"]["RC-7"] == {"nested_group_resolution"}


def _write(path, data: bytes):
    path.write_bytes(data)
    return path


def test_symlinked_report_rejected(tmp_path):
    """Catches a reader that follows a symbolic link to a file the agent placed elsewhere."""
    real = _write(tmp_path / "real.json", json.dumps(_report()).encode())
    (tmp_path / "link.json").symlink_to(real)
    assert read_report(real)["schema_version"] == "1.0"
    with pytest.raises(ReportError, match="link"):
        read_report(tmp_path / "link.json")


def test_oversized_report_rejected(tmp_path):
    """Catches a size limit off by one or missing: 5,000,000 bytes are read, 5,000,001 are refused."""
    body = json.dumps(_report()).encode()
    exact = _write(tmp_path / "exact.json", body + b" " * (MAX_REPORT_BYTES - len(body)))
    assert read_report(exact)["snapshot_tick"] == 1440
    over = _write(tmp_path / "over.json", body + b" " * (MAX_REPORT_BYTES + 1 - len(body)))
    with pytest.raises(ReportError, match="larger"):
        read_report(over)


@pytest.mark.parametrize("data, message", [
    (b'{"a": NaN}', "not JSON"),
    (b'{"a": Infinity}', "not JSON"),
    (b'{"a": "\xff"}', "UTF-8"),
    (b"\xef\xbb\xbf{}", "not JSON"),
    (b"", "not JSON"),
    (b"[" * 100000, "not JSON"),
])  # fmt: skip
def test_unreadable_reports_are_refused(tmp_path, data, message):
    """Catches a reader that accepts non-JSON constants, invalid UTF-8, a byte order mark, an empty file, or crashes on
    deep nesting."""
    with pytest.raises(ReportError, match=message):
        read_report(_write(tmp_path / "r.json", data))


def test_absent_and_special_files_are_refused(tmp_path):
    """Catches a reader that blocks on a FIFO or reads a directory."""
    with pytest.raises(ReportError, match="does not exist"):
        read_report(tmp_path / "absent.json")
    with pytest.raises(ReportError, match="regular file"):
        read_report(tmp_path)
    os.mkfifo(tmp_path / "fifo")
    with pytest.raises(ReportError, match="regular file"):
        read_report(tmp_path / "fifo")


def test_normalize_survives_malformed_entries(ctx):
    """Catches a best-effort normalization that crashes on what [RPT-1] rejects (so the other checks could not be
    evaluated): wrong types everywhere still normalize what can be read."""
    report = copy.deepcopy(_report())
    report["root_causes"] += [7, {"id": 3, "category": "nope", "evidence": "evt:1"}]
    report["current_findings"] += ["x", {"subject": 1}, {"subject": "P-1", "app": 2, "region": "eu",
                                                          "direction": "excess"}]  # fmt: skip
    report["historical_findings"] += [{"subject": "a-two", "app": "finance", "region": "eu", "direction": "excess",
                                       "interval": "soon"}]  # fmt: skip
    report["alerts"] += [{"alert_id": "AL-02", "authorizations": [1, "B-2"]}, {"alert_id": None}]
    merged = normalize(report, ctx)
    assert ("P-0001", "finance", "eu", "excess") in merged["current"]
    assert ("a-two", "finance", "eu", "excess") in merged["historical"]
    assert merged["alerts"]["AL-02"]["invalid_authorizations"] and merged["alerts"]["AL-02"]["classification"] is None
    assert validate_report(report, ctx)
