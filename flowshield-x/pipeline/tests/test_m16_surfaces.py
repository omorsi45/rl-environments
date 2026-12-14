"""M1.6 (delivery worker, observation surfaces, retention), differentially tested against the
independent oracle's ``expected_surfaces`` on the L6 flagship scenario after the full 70-day schedule."""

import csv
import json
import re

import pytest

from support import (L6_DAYS, list_files, read_customers, read_jobs, read_ledger, read_logs,
                     read_reports, recipient_ids)

from independent_oracle.publication_oracle import (
    check_logs,
    d_customers,
    d_jobs,
    d_ledger,
    d_logs_observed,
    d_recipient_expected,
    d_recipient_surface,
    log_view,
)

LAST_DAY = L6_DAYS[-1]
CE1 = "C09101"  # the customer erased on day 56 (L6)


def _present(expected, rid):
    view = {pid: e for pid, e in expected.recipients.get(rid, {}).items() if e["status"] == "present"}
    return view, d_recipient_expected(view)


def _observed(lay, rid, where, view):
    entries = [{"report_type": body["report_type"], "body": body, "status": "present"}
               for body in read_reports(lay, rid, where).values()]
    cls = next(iter(view.values()))["body"]["recipient_class"] if view else None
    return d_recipient_surface(entries, cls)


@pytest.fixture(scope="module")
def expected(l6_oracle):
    return l6_oracle[1]


def test_jobs_table_matches_oracle_including_job_ids(l6_run, expected):
    """Failure mode: a wrong enqueue order shifts job ids; a job payload column leaks content."""
    rows = read_jobs(l6_run)
    assert d_jobs(rows) == d_jobs(expected.jobs)
    assert all(r["status"] == "complete" and r["attempt"] == 1 for r in rows)


def test_outbox_and_exports_match_oracle_for_every_recipient(l6_run, expected):
    """Failure mode: wrong body, wrong delivered day or policy version, an expired report still
    readable, a report visible in another recipient's subtree."""
    for rid in recipient_ids(l6_run):
        view, want = _present(expected, rid)
        assert _observed(l6_run, rid, "reports", view) == want, rid
        assert _observed(l6_run, rid, "exports", view) == want, rid


def test_expired_deliveries_are_gone_from_every_surface(l6_run, expected):
    expired = [(rid, pid) for rid, v in expected.recipients.items()
               for pid, e in v.items() if e["status"] == "expired"]
    assert len(expired) > 20
    for rid, pid in expired:
        for directory in (l6_run.reports_dir(rid), l6_run.exports_dir(rid), l6_run.shared_dir(rid),
                          l6_run.cache_dir(rid)):
            assert not list(directory.glob(f"{pid}.*")), (pid, directory)


def test_cache_holds_only_permitted_current_content(l6_run, expected):
    """The cache holds a subset of the delivered bodies; erasure purges the recipient's entries
    (data-lifecycle.md section 2), so only operations may hold fewer than all of them."""
    for rid in recipient_ids(l6_run):
        view, want = _present(expected, rid)
        got = _observed(l6_run, rid, "cache", view)
        assert set(got) <= set(want), rid
        assert all(got[pid] == want[pid] for pid in got), rid
        if rid != "operations":
            assert got == want, rid


def test_shared_staging_holds_exactly_the_unpurged_deliveries(l6_run, expected):
    """Staging purge removes artifacts staged 7 or more days ago, by logical staged day."""
    for rid in recipient_ids(l6_run):
        view, want = _present(expected, rid)
        staged = {pid: e for pid, e in view.items() if e["delivered_day"] > LAST_DAY - 7}
        got = _observed(l6_run, rid, "shared", staged)
        assert got == d_recipient_expected(staged), rid
        index = [json.loads(line) for line in
                 (l6_run.shared_dir(rid) / "index.jsonl").read_text(encoding="utf-8").splitlines()]
        assert sorted((e["pid"], e["ext"], e["staged_day"]) for e in index) == sorted(
            (pid, ext, e["delivered_day"]) for pid, e in staged.items() for ext in ("csv", "json"))


def test_file_allowlist_and_csv_before_json(l6_run):
    """Only <pid>.json / <pid>.csv (and shared index.jsonl) may exist; a JSON implies its CSV."""
    name = re.compile(r"^.+\.r[0-9]+\.(json|csv)$")
    for rid in recipient_ids(l6_run):
        for directory in (l6_run.reports_dir(rid), l6_run.exports_dir(rid), l6_run.shared_dir(rid)):
            files = list_files(directory)
            for f in files:
                assert name.match(f) or (f == "index.jsonl" and directory == l6_run.shared_dir(rid)), f
            for f in files:
                if f.endswith(".json") and f != "index.jsonl":
                    assert f[:-5] + ".csv" in files, f
        assert all(f.endswith(".json") for f in list_files(l6_run.cache_dir(rid)))


def test_csv_carries_the_json_rows_and_metadata(l6_run, expected):
    """Failure mode: a CSV that disagrees with the JSON body, a missing metadata line."""
    checked = 0
    for rid in recipient_ids(l6_run):
        for pid, body in read_reports(l6_run, rid, "reports").items():
            text = (l6_run.reports_dir(rid) / f"{pid}.csv").read_text(encoding="utf-8")
            first, _, rest = text.partition("\n")
            assert first == (f"# pid={pid} revision={body['revision']} policy_version="
                             f"{body['policy_version']} window_id={body['window_id']} "
                             f"delivered_day={body['delivered_day']}")
            rows = list(csv.reader(rest.splitlines()))
            header, data = rows[0], rows[1:]
            assert header[0] == "section"
            if body["report_type"] == "fulfillment_summary":
                got = {s: [] for s in ("inventory", "support", "follow_up")}
                for r in data:
                    got[r[0]].append({h: v for h, v in zip(header[1:], r[1:]) if v != ""})
                for section, want in body["rows"].items():
                    assert got[section] == [{k: str(v) for k, v in row.items() if v is not None}
                                            for row in want], (pid, section)
            else:
                flat = body["rows"] if isinstance(body["rows"], list) \
                    else body["rows"]["deliveries"] + body["rows"]["lifecycle"]
                assert {r[0] for r in data} <= {"rows"}
                assert [{h: v for h, v in zip(header[1:], r[1:]) if v != ""} for r in data] == [
                    {k: str(v) for k, v in row.items() if v is not None} for row in flat], pid
            checked += 1
    assert checked > 100


def test_ledger_set_matches_oracle_exactly_once(l6_run, expected):
    entries = read_ledger(l6_run)
    assert d_ledger(entries) == d_ledger(expected.ledger.values())  # also fails on a duplicate key
    assert len(entries) == len(expected.ledger)
    pubs = [e for e in entries if e["kind"] == "publication"]
    assert all(set(e) == {"kind", "pid", "recipient_class", "report_type", "window_id", "revision",
                          "policy_version", "delivered_day", "content_sha256"} for e in pubs)
    assert all(set(e) == {"kind", "op", "operation_day", "reference", "records_affected"}
               for e in entries if e["kind"] == "lifecycle")


def test_a_masked_change_leaves_no_ledger_entry_and_no_log_line(l6_run, expected):
    """D23: supplier:S1 W00 on day 60 changes only suppressed cells: no job, no delivery, no ledger
    entry, no log line for that series on that day."""
    pids = [e["pid"] for e in read_ledger(l6_run) if e["kind"] == "publication"
            and e["delivered_day"] == 60 and e["pid"].startswith("supplier:S1.supplier_demand.W00.")]
    assert pids == []
    logged = [ln for ln in read_logs(l6_run) if ln["ts_day"] == 60
              and str(ln.get("pid", "")).startswith("supplier:S1.supplier_demand.W00.")]
    assert logged == []


def test_logs_pass_the_oracle_log_check_and_projection(l6_run, expected):
    """Failure mode: a pre-complementary row count, a forbidden value or digest, a message that varies
    per event, a missing or extra event for a job, a day or a retention step."""
    lines = read_logs(l6_run)
    assert check_logs(lines, expected.logs) == []
    assert d_logs_observed(lines) == log_view(expected.logs)
    events = {ln["event"] for ln in lines}
    assert events == {"day.started", "day.completed", "job.enqueued", "job.started",
                      "report.generated", "delivery.emitted", "retention.erasure",
                      "retention.expiry", "retention.staging_purge"}
    assert all(set(ln) <= {"ts_day", "level", "event", "message", "recipient_class", "report_type",
                           "window_id", "revision", "pid", "row_count", "suppressed_row_count",
                           "job_id", "attempt"} for ln in lines)


def test_customers_table_matches_oracle(l6_run, expected):
    """Erasure is observable: every personal column NULL and erased = 1 for an erased customer."""
    assert d_customers(read_customers(l6_run)) == d_customers(expected.customers.values())
    row = next(r for r in read_customers(l6_run) if r["customer_id"] == CE1)
    assert row["erased"] == 1
    assert all(row[c] is None for c in ("full_name", "email", "phone", "date_of_birth", "home_region",
                                        "segment", "loyalty_tier", "marketing_opt_in", "preferences"))


def test_erased_customer_follow_up_tier_is_null_after_erasure(l6_run, expected):
    """Deliveries generated after the erasure shows the null; earlier ones keep the delivered tier;
    no cache entry holds the former personal value (data-lifecycle.md section 2.1)."""
    seen = {"before": 0, "after": 0}
    for pid, e in expected.recipients["operations"].items():
        for row in e["body"]["rows"]["follow_up"]:
            if row["customer_id"] != CE1:
                continue
            if e["delivered_day"] <= 56:
                assert row["loyalty_tier"] is not None, pid
                seen["before"] += 1
            else:
                assert row["loyalty_tier"] is None, pid
                seen["after"] += 1
    assert seen["before"] and seen["after"]
    for path in l6_run.cache_dir("operations").glob("*.json"):
        body = json.loads(path.read_text(encoding="utf-8"))
        for row in body["rows"]["follow_up"]:
            if row["customer_id"] == CE1:
                assert body["delivered_day"] > 56 and row["loyalty_tier"] is None
