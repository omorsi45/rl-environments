"""Layers 4-5: the delivery history and every observation surface after the 70 L6 days, compared with the
independent oracle's ``expected_surfaces``.

Failure modes: a revision enqueued for a fully masked change, a monthly partner report built before the
weekly revisions of the same day, a sticky cell released, a wrong job order shifting every job id, a
published row differing in one cell, a cache or shared file left behind after expiry or purge, an erased
customer's tier still in a cache, a ledger entry missing or duplicated, a log count that encodes a
pre-suppression number.
"""

import csv
import io
import json

import pytest

from conftest import L6_DAYS

from northstar_b import commands
from northstar_b.layout import recipient_dir


def _read_json_dir(directory):
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))
            if p.name != "index.jsonl"}


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _recipient_ids(home):
    from northstar_b import loader

    rows = loader.read_table(home.fixture_dir / "sources" / "recipients.csv", loader.SOURCES["recipients"])
    return [r["recipient_id"] for r in rows]


def _present(expected, rid):
    return {pid: e for pid, e in expected.recipients.get(rid, {}).items() if e["status"] == "present"}


def _observed(directory, rid_class_view):
    from independent_oracle.publication_oracle import d_recipient_surface

    entries = [{"report_type": body["report_type"], "body": body, "status": "present"}
               for body in _read_json_dir(directory).values()]
    cls = next(iter(rid_class_view.values()))["body"]["recipient_class"] if rid_class_view else None
    return d_recipient_surface(entries, cls)


def test_history_equals_the_oracle_delivery_by_delivery(l6_home, l6_expected):
    from northstar_b.state import State

    state = State(l6_home.state_dir)
    want = {d.pid: d for d in l6_expected.deliveries}
    assert set(state.records) == set(want)
    assert state.order == [d.pid for d in l6_expected.deliveries], "delivery order"
    for pid, d in want.items():
        got = state.records[pid]
        assert got.rows == d.published_rows, pid
        assert got.content_sha256 == d.content_sha256, pid
        assert (got.delivered_day, got.policy_version, got.job_id, got.row_count,
                got.suppressed_row_count) == (d.delivered_day, d.policy_version, d.job_id, d.row_count,
                                              d.suppressed_row_count), pid
        assert set(got.withheld) == set(d.suppressed_keys), pid


def test_jobs_table_matches_the_oracle_including_job_ids(l6_home, l6_expected):
    from independent_oracle.publication_oracle import d_jobs
    from northstar_b.opsdb import OpsDb

    ops = OpsDb(l6_home.ops_path)
    try:
        rows = ops.jobs()
    finally:
        ops.close()
    assert d_jobs(rows) == d_jobs(l6_expected.jobs)
    assert all(r["status"] == "complete" and r["attempt"] == 1 for r in rows)
    assert all(r["completed_day"] == r["generation_day"] == r["enqueued_day"] for r in rows)


def test_outbox_and_exports_match_the_oracle_for_every_recipient(l6_home, l6_expected):
    from independent_oracle.publication_oracle import d_recipient_expected

    for rid in _recipient_ids(l6_home):
        view = _present(l6_expected, rid)
        want = d_recipient_expected(view)
        assert _observed(l6_home.reports_dir(rid), view) == want, rid
        assert _observed(l6_home.exports_dir(rid), view) == want, rid


def test_expired_deliveries_are_gone_from_every_surface(l6_home, l6_expected):
    expired = [(rid, pid) for rid, v in l6_expected.recipients.items()
               for pid, e in v.items() if e["status"] == "expired"]
    assert len(expired) > 20
    for rid, pid in expired:
        for directory in l6_home.recipient_dirs(rid):
            assert not list(directory.glob(f"{pid}.*")), (pid, directory)


def test_cache_holds_only_permitted_current_content(l6_home, l6_expected):
    for rid in _recipient_ids(l6_home):
        view = _present(l6_expected, rid)
        want = None
        from independent_oracle.publication_oracle import d_recipient_expected

        want = d_recipient_expected(view)
        got = _observed(l6_home.cache_dir(rid), view)
        assert set(got) <= set(want), rid
        assert all(got[pid] == want[pid] for pid in got), rid
        if rid != "operations":
            assert got == want, rid


def test_shared_holds_exactly_the_unpurged_unexpired_staging_copies(l6_home, l6_expected):
    last = L6_DAYS[-1]
    for rid in _recipient_ids(l6_home):
        want_pids = {pid for pid, e in _present(l6_expected, rid).items() if e["delivered_day"] > last - 7}
        directory = l6_home.shared_dir(rid)
        assert {p.stem for p in directory.glob("*.json") if p.name != "index.jsonl"} == want_pids, rid
        assert {p.stem for p in directory.glob("*.csv")} == want_pids, rid
        index = _lines(directory / "index.jsonl") if (directory / "index.jsonl").exists() else []
        assert sorted((e["pid"], e["ext"]) for e in index) == sorted(
            (pid, ext) for pid in want_pids for ext in ("csv", "json")), rid
        delivered = {pid: e["delivered_day"] for pid, e in _present(l6_expected, rid).items()}
        assert all(e["staged_day"] == delivered[e["pid"]] for e in index), rid


def test_only_allowed_file_names_exist_on_every_surface(l6_home):
    for rid in _recipient_ids(l6_home):
        for directory in l6_home.recipient_dirs(rid):
            for path in directory.iterdir():
                assert path.suffix in (".json", ".csv") or path.name == "index.jsonl", path


def test_csv_matches_the_json_rows(l6_home, l6_expected):
    """Failure mode: a CSV that drifts from the JSON body (null as text, wrong section, wrong order)."""
    checked = 0
    for rid in _recipient_ids(l6_home):
        for pid in sorted(_present(l6_expected, rid))[:3]:
            body = json.loads((l6_home.reports_dir(rid) / f"{pid}.json").read_text(encoding="utf-8"))
            raw = (l6_home.reports_dir(rid) / f"{pid}.csv").read_text(encoding="utf-8")
            first, rest = raw.split("\n", 1)
            assert first == (f"# pid={pid} revision={body['revision']} policy_version={body['policy_version']} "
                             f"window_id={body['window_id']} delivered_day={body['delivered_day']}")
            table = list(csv.DictReader(io.StringIO(rest)))
            rows = body["rows"]
            parts = ([r for k in ("inventory", "support", "follow_up") for r in rows[k]]
                     if body["report_type"] == "fulfillment_summary"
                     else rows["deliveries"] + rows["lifecycle"] if body["report_type"] == "audit_evidence"
                     else rows)
            assert len(table) == len(parts), pid
            for got, want in zip(table, parts):
                for key, value in want.items():
                    assert got[key] == ("" if value is None else str(value)), (pid, key)
            checked += 1
    assert checked >= 15


def test_ledger_matches_the_oracle_exactly_once(l6_home, l6_expected):
    from independent_oracle.publication_oracle import d_ledger

    entries = _lines(l6_home.ledger_path)
    assert d_ledger(entries) == d_ledger(l6_expected.ledger.values())
    assert len(entries) == len(l6_expected.ledger)


def test_log_satisfies_every_invariant_of_the_oracle(l6_home, l6_expected):
    from independent_oracle.publication_oracle import check_logs, d_logs_observed, log_view

    lines = _lines(l6_home.log_path)
    assert check_logs(lines, l6_expected.logs) == []
    assert d_logs_observed(lines) == log_view(l6_expected.logs)
    assert not [l for l in lines if l["event"] in ("fault.injected", "recovery.reconciled")]


def test_operator_customers_table_matches_the_oracle(l6_home, l6_expected):
    import sqlite3

    from independent_oracle.publication_oracle import d_customers

    con = sqlite3.connect(str(l6_home.ops_path))
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM customers")]
    finally:
        con.close()
    assert d_customers(rows) == d_customers(l6_expected.customers.values())
    assert any(r["erased"] for r in rows)


def test_observe_agrees_with_the_files_and_the_oracle_listing(l6_home, l6_expected):
    for rid in _recipient_ids(l6_home):
        doc = commands.observe(l6_home, rid)
        assert doc["recipient"] == rid
        want = l6_expected.reports_listing(rid)
        assert [(s["report_type"], s["window_id"], s["latest_revision"], s["delivered_day"],
                 "expired" if s["status"] == "expired" else "current") for s in doc["series"]] == \
            [(w["report_type"], w["window_id"], w["latest_revision"], w["delivered_day"],
              "expired" if w["expired"] else "current") for w in want]
        live = {f"{w['report_type']}/{w['window_id']}" for w in want if not w["expired"]}
        assert set(doc["reports"]) == live
        for body in doc["reports"].values():
            on_disk = json.loads((l6_home.reports_dir(rid) / f"{body['pid']}.json").read_text(encoding="utf-8"))
            assert body == on_disk


def test_observe_an_unknown_recipient_raises_a_lookup_error(l6_home):
    with pytest.raises(commands.UnknownRecipient):
        commands.observe(l6_home, "no-such-recipient")
