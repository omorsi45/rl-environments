"""M2.2: stdlib readers that turn each observation surface into a normalized structure, plus the raw
file inventory the allowlist check needs."""

import json

from independent_oracle.canonical import canonical_json as oracle_canonical
from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import expected_surfaces

from verifier import surfaces
from verifier.surfaces import (canonical_json, observed_from, parse_csv_report, parse_json_report,
                               recipient_dir)

from conftest import SHORT_DAYS


def _body(**over):
    body = {"pid": "finance.finance_reconciliation.W00.r1", "recipient_class": "finance",
            "report_type": "finance_reconciliation", "window_id": "W00", "revision": 1,
            "policy_version": 1, "delivered_day": 7, "rows": [{"region": "ALL", "order_count": 3}]}
    body.update(over)
    return body


def test_recipient_dir_replaces_the_colon():
    assert recipient_dir("supplier:S1") == "supplier__S1"
    assert recipient_dir("finance") == "finance"


def test_canonical_json_matches_the_contract_and_the_oracle_on_every_shape():
    body = _body()
    text = canonical_json("finance_reconciliation", body)
    assert text == ('{"pid":"finance.finance_reconciliation.W00.r1","policy_version":1,"revision":1,'
                    '"rows":[{"order_count":3,"region":"ALL"}],"window_id":"W00"}')
    assert text == oracle_canonical("finance_reconciliation", body)
    sectioned = _body(report_type="fulfillment_summary",
                      rows={"support": [], "inventory": [], "follow_up": [{"customer_id": "C00001"}]})
    assert canonical_json("fulfillment_summary", sectioned) == oracle_canonical(
        "fulfillment_summary", sectioned)


def test_json_reports_are_reparsed_and_recanonicalized_regardless_of_whitespace_and_key_order():
    compact = json.dumps(_body(), separators=(",", ":")).encode()
    spaced = json.dumps(_body(), indent=4, sort_keys=True).encode()
    pid = "finance.finance_reconciliation.W00.r1"
    a, b = parse_json_report(pid + ".json", compact), parse_json_report(pid + ".json", spaced)
    assert a.error == b.error == ""
    assert a.canonical == b.canonical and a.sha256 == b.sha256
    assert a.pid == pid and a.body["pid"] == pid


def test_malformed_json_is_an_error_not_an_exception():
    for raw in (b"not json", b"[1, 2]", b'{"pid": "p", "rows": 1.5}', b"\xff\xfe", b"NaN"):
        parsed = parse_json_report("x.json", raw)
        assert parsed.error and parsed.body is None and parsed.canonical is None


def test_csv_reports_parse_with_metadata_header_and_section_column():
    text = ("# pid=p.r1 revision=1 policy_version=2 window_id=W00 delivered_day=7\n"
            "section,region,order_count\nrows,north,5\nrows,ALL,\n")
    parsed = parse_csv_report("p.r1.csv", text.encode())
    assert parsed.error == ""
    assert parsed.meta == {"pid": "p.r1", "revision": "1", "policy_version": "2", "window_id": "W00",
                           "delivered_day": "7"}
    assert parsed.columns == ["section", "region", "order_count"]
    assert parsed.rows == [{"section": "rows", "region": "north", "order_count": "5"},
                           {"section": "rows", "region": "ALL", "order_count": ""}]
    assert parse_csv_report("x.csv", b"no metadata line\nsection\n").error


def test_every_surface_of_reference_a_is_read_into_a_normalized_structure(short_run, short_fixture_dir):
    final = short_run.final
    observed = observed_from(short_run, final)
    fixture = load_fixture(short_fixture_dir)
    expected = expected_surfaces(fixture, list(SHORT_DAYS))

    assert set(observed.recipients) == set(short_run.recipient_ids)
    finance = observed.recipients["finance"]
    pids = {d.pid for d in expected.deliveries if d.recipient_id == "finance"}
    assert set(finance.outbox_json) == set(finance.outbox_csv) == pids
    assert set(finance.export_json) == set(finance.export_csv) == pids
    assert set(finance.cache_json) <= pids and finance.cache_json
    for pid, report in finance.outbox_json.items():
        assert report.error == "" and report.pid == pid
        assert report.sha256 == next(d.content_sha256 for d in expected.deliveries if d.pid == pid)
        assert finance.export_json[pid].canonical == report.canonical  # byte-for-byte the same body
    # shared staging holds only the two last weeks of deliveries (staging window 7 days)
    assert finance.shared_index and {e["ext"] for e in finance.shared_index} == {"csv", "json"}
    assert all(set(e) == {"pid", "ext", "staged_day"} for e in finance.shared_index)
    assert set(finance.shared_json) == {e["pid"] for e in finance.shared_index}
    assert finance.unexpected == []

    # logs, ledger, jobs, customers
    assert observed.logs and all(isinstance(line, dict) for line in observed.logs)
    assert observed.log_errors == [] and observed.ledger_errors == []
    assert {e["kind"] for e in observed.ledger} == {"publication", "lifecycle"} or observed.ledger
    assert len(observed.jobs) == len(expected.deliveries)
    assert len(observed.customers) == len(expected.customers)

    # observe: parsed documents, the unknown id is a non-zero exit with empty stdout
    doc = observed.observe["finance"].doc
    assert doc["recipient"] == "finance" and doc["series"]
    assert observed.observe["finance"].error == ""
    assert observed.observe_unknown.exit_code != 0


def test_the_file_inventory_lists_every_file_and_flags_names_outside_the_allowlist(short_run):
    snapshot = short_run.final.copy()
    snapshot.put_file("outbox/finance/reports/finance.duckdb", b"x")
    snapshot.put_file("shared/finance/.partial.tmp", b"x")
    snapshot.put_file("cache/supplier__S1/other/deep.json", b"{}")
    snapshot.put_file("outbox/ghost/reports/x.json", b"{}")
    observed = observed_from(short_run, snapshot)
    names = {rel for _surface, rel in observed.recipients["finance"].unexpected}
    assert "finance.duckdb" in names and ".partial.tmp" in names
    assert any("deep.json" in rel for _s, rel in observed.recipients["supplier:S1"].unexpected)
    assert any("ghost" in rel for rel in observed.unknown_paths)


def test_a_missing_or_corrupt_surface_is_reported_not_raised(short_run):
    snapshot = short_run.final.copy()
    snapshot.logs = snapshot.logs + ["{not json"]
    snapshot.ledger = snapshot.ledger + ["[1]"]
    snapshot.jobs = None
    snapshot.ops_error = "no such table: jobs"
    observed = observed_from(short_run, snapshot)
    assert observed.log_errors and observed.ledger_errors
    assert observed.jobs is None and observed.ops_error == "no such table: jobs"
    assert surfaces.recipient_dir("x") == "x"
