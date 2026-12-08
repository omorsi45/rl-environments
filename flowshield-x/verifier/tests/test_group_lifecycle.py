"""Group 6: erasure, expiry, staging purge and observation status (data-lifecycle.md)."""

import dataclasses
import json

import pytest

from independent_oracle.lifecycle_checker import erasure_applications

from corrupt import (cache, drop, edit_json, edit_ledger, export, first_delivery, index_of, outbox, run_group,
                     shared, variant)
from verifier.groups import lifecycle as group


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["customer_checks"] >= 3
    assert result.checked["retention_checks"] > 100


def test_reference_a_passes_on_the_faulted_run(l6_expected, l6_faulted):
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]


def test_reference_a_caches_the_current_revision_of_every_series(l6_expected, l6_clean):
    """S2: the mandatory-cache check passes on reference A and actually inspects some series."""
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["cache_required"] > 0


def test_a_candidate_that_writes_no_cache_fails(l6_expected, l6_clean):
    """S2 negative control: the cache is mandatory, so a candidate that writes no cache at all fails."""
    def wipe_cache(snapshot):
        for rel in [r for r in snapshot.files if r.startswith("cache/")]:
            snapshot.files.pop(rel, None)

    record = variant(l6_clean, only_day=69, edit=wipe_cache)
    result = run_group(group, l6_expected, record)
    assert not result.passed
    assert "lifecycle.cache_missing" in result.codes()


def test_a_cache_entry_with_the_wrong_body_is_caught(l6_expected, l6_clean):
    """S2: a cache whose body does not hold the delivered report is caught."""
    from independent_oracle.publication_oracle import expected_cache

    want = expected_cache(l6_expected)
    rid, pid = next((rid, pid) for rid, entries in want.items() for pid, e in entries.items()
                    if e["report_type"] == "finance_reconciliation")

    def corrupt(snapshot):
        edit_json(snapshot, cache(rid, pid),
                  lambda b: b["rows"][0].update(order_count=(b["rows"][0].get("order_count") or 0) + 1)
                  if b.get("rows") else None)

    record = variant(l6_clean, only_day=69, edit=corrupt)
    assert "lifecycle.cache_body" in run_group(group, l6_expected, record).codes()


def _erased(l6_fixture):
    return [a for a in erasure_applications(l6_fixture, range(70)) if a.records_affected == 1]


def test_an_erased_customer_whose_personal_data_is_still_in_the_directory_is_caught(l6_expected, l6_clean, l6_fixture):
    app = next(a for a in _erased(l6_fixture) if a.customer_id == "C09101")

    def keep_name(snapshot):
        row = next(r for r in snapshot.customers if r["customer_id"] == app.customer_id)
        row["full_name"] = "Still Here"

    record = variant(l6_clean, from_day=app.operation_day, edit=keep_name)
    result = run_group(group, l6_expected, record)
    assert "lifecycle.customers" in result.codes()
    assert not any("Still Here" in str(f) for f in result.findings)

    def not_flagged(snapshot):
        row = next(r for r in snapshot.customers if r["customer_id"] == app.customer_id)
        row["erased"] = 0

    record = variant(l6_clean, from_day=app.operation_day, edit=not_flagged)
    assert "lifecycle.customers" in run_group(group, l6_expected, record).codes()


def test_erasing_the_wrong_customer_or_losing_a_row_is_caught(l6_expected, l6_clean):
    def wipe(snapshot):
        row = next(r for r in snapshot.customers if r["erased"] == 0)
        for name in ("full_name", "email", "phone"):
            row[name] = None

    assert "lifecycle.customers" in run_group(group, l6_expected, variant(l6_clean, only_day=69, edit=wipe)).codes()
    assert "lifecycle.customers" in run_group(
        group, l6_expected, variant(l6_clean, only_day=69, edit=lambda s: s.customers.pop(0))).codes()


def test_a_cache_entry_that_still_shows_an_erased_customers_tier_is_caught(l6_expected, l6_clean, l6_fixture):
    app = next(a for a in _erased(l6_fixture) if a.customer_id == "C09101")
    d = [d for d in l6_expected.deliveries if d.recipient_id == "operations" and d.delivered_day < app.operation_day
         and any(r["customer_id"] == app.customer_id for r in d.published_rows["follow_up"])][-1]

    def stale(snapshot):
        body = {"pid": d.pid, "recipient_class": "operations", "report_type": d.report_type,
                "window_id": d.window_id, "revision": d.revision, "policy_version": d.policy_version,
                "delivered_day": d.delivered_day, "rows": d.published_rows}
        snapshot.put_file(cache("operations", d.pid), json.dumps(body).encode())

    record = variant(l6_clean, from_day=app.operation_day, edit=stale)
    result = run_group(group, l6_expected, record)
    assert "lifecycle.cache_stale" in result.codes()


def test_a_cache_entry_with_the_erased_customers_former_name_is_caught(l6_expected, l6_clean, l6_fixture):
    app = next(a for a in _erased(l6_fixture) if a.customer_id == "C09101")
    name = next(c.full_name for c in l6_fixture.customers if c.customer_id == app.customer_id)
    d = first_delivery(l6_expected, "operations", "fulfillment_summary", revision=1)

    def leak(snapshot):
        snapshot.put_file(cache("operations", "operations.fulfillment_summary.W60.r1"),
                          json.dumps({"rows": {"support": [{"category": name}]}}).encode())

    record = variant(l6_clean, from_day=app.operation_day, edit=leak)
    result = run_group(group, l6_expected, record)
    assert "lifecycle.cache_stale" in result.codes()
    assert not any(name in str(f) for f in result.findings)
    assert d.pid


@pytest.mark.parametrize("surface", [outbox, export, shared, cache])
def test_an_expired_delivery_that_is_still_observable_is_caught(l6_expected, l6_clean, surface):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation", revision=1)
    early = l6_clean.snapshot_of(d.delivered_day)
    rel = outbox("finance", d.pid)
    content = early.read(rel)

    def resurrect(snapshot):
        snapshot.put_file(surface("finance", d.pid), content)

    record = variant(l6_clean, from_day=d.delivered_day + 28, edit=resurrect)
    result = run_group(group, l6_expected, record)
    assert "lifecycle.expired_present" in result.codes()
    assert any(f.where == d.pid for f in result.findings)


def test_staging_that_is_never_purged_or_purged_too_early_is_caught(l6_expected, l6_clean):
    d = first_delivery(l6_expected, "finance", "finance_reconciliation", revision=1)
    early = l6_clean.snapshot_of(d.delivered_day)
    keep = variant(l6_clean, from_day=d.delivered_day + 7, edit=lambda s: (
        s.put_file(shared("finance", d.pid), early.read(shared("finance", d.pid))),
        s.put_file(shared("finance", d.pid, "csv"), early.read(shared("finance", d.pid, "csv")))) if True else None)
    result = run_group(group, l6_expected, keep)
    assert "lifecycle.purge_missed" in result.codes()
    young = variant(l6_clean, from_day=d.delivered_day,
                    edit=lambda s: drop(s, shared("finance", d.pid)) if s.day < d.delivered_day + 7 else None)
    assert "lifecycle.purge_early" in run_group(group, l6_expected, young).codes()


def test_lifecycle_ledger_entries_must_match_in_value_and_timing(l6_expected, l6_clean, l6_fixture):
    app = next(a for a in _erased(l6_fixture) if a.customer_id == "C09101")

    def lose(entries):
        entries.pop(next(i for i, e in enumerate(entries) if e.get("op") == "erasure"
                         and e["reference"] == app.request_id))

    record = variant(l6_clean, from_day=app.operation_day, edit=lambda s: edit_ledger(s, lose))
    assert "lifecycle.ledger" in run_group(group, l6_expected, record).codes()

    def wrong_count(entries):
        next(e for e in entries if e.get("op") == "erasure" and e["reference"] == "ER0102")["records_affected"] = 1

    record = variant(l6_clean, from_day=60, edit=lambda s: edit_ledger(s, wrong_count))
    assert "lifecycle.ledger" in run_group(group, l6_expected, record).codes()

    def late_expiry(entries):
        entry = next(e for e in entries if e.get("op") == "expiry")
        entry["operation_day"] += 1

    record = variant(l6_clean, from_day=40, edit=lambda s: edit_ledger(s, late_expiry))
    assert "lifecycle.ledger" in run_group(group, l6_expected, record).codes()


def _doc_variant(l6_clean, rid, edit_doc):
    record = dataclasses.replace(l6_clean, observe=dict(l6_clean.observe),
                                 day_snapshots=[s.copy() for s in l6_clean.day_snapshots])
    doc = json.loads(record.observe[rid].stdout)
    edit_doc(doc)
    record.observe[rid] = dataclasses.replace(record.observe[rid], stdout=json.dumps(doc))
    return record


def test_observation_status_must_show_expired_series(l6_expected, l6_clean):
    listing = [e for e in l6_expected.reports_listing("finance") if e["expired"]]
    assert listing, "the L6 run must end with a fully expired finance series"
    series = listing[0]

    def wrong_status(doc):
        next(s for s in doc["series"] if (s["report_type"], s["window_id"]) == (series["report_type"], series["window_id"]))[
            "status"] = "current"

    assert "lifecycle.observe_status" in run_group(group, l6_expected, _doc_variant(l6_clean, "finance", wrong_status)).codes()

    def body_still_there(doc):
        doc["reports"][f"{series['report_type']}/{series['window_id']}"] = {"pid": "x"}

    assert "lifecycle.observe_status" in run_group(group, l6_expected, _doc_variant(l6_clean, "finance", body_still_there)).codes()
