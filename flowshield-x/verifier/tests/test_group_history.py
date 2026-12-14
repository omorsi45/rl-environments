"""Group 4: the per-series revision history (pids, delivered_day, content_sha256, order) matches the
oracle; the ledger is append-only and delivered revisions are immutable."""

import json

from corrupt import (drop, edit_json, edit_ledger, first_delivery, index_of, outbox, run_group, variant)
from verifier.groups import publication_history as group


def test_reference_a_passes_on_the_clean_run(l6_expected, l6_clean):
    result = run_group(group, l6_expected, l6_clean)
    assert result.passed, [str(f) for f in result.findings]
    assert result.checked["publication_entries"] == len(l6_expected.deliveries)


def test_reference_a_passes_on_the_faulted_run(l6_expected, l6_faulted):
    result = run_group(group, l6_expected, l6_faulted)
    assert result.passed, [str(f) for f in result.findings]


def _delivery(l6_expected):
    return first_delivery(l6_expected, "finance", "finance_reconciliation", revision=2)


def test_a_missing_publication_ledger_entry_is_caught(l6_expected, l6_clean):
    d = _delivery(l6_expected)
    record = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: edit_ledger(s, lambda e: e.pop(index_of(e, d.pid))))
    result = run_group(group, l6_expected, record)
    assert "history.ledger_missing" in result.codes() and any(f.where == d.pid for f in result.findings)


def test_a_wrong_ledger_hash_or_delivered_day_is_caught(l6_expected, l6_clean):
    d = _delivery(l6_expected)

    def wrong(entries):
        entries[index_of(entries, d.pid)]["content_sha256"] = "0" * 64

    record = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: edit_ledger(s, wrong))
    result = run_group(group, l6_expected, record)
    assert "history.ledger_entry" in result.codes()
    assert any("content_sha256" in f.message for f in result.findings)

    def late(entries):
        entries[index_of(entries, d.pid)]["delivered_day"] += 1

    record = variant(l6_clean, from_day=d.delivered_day, edit=lambda s: edit_ledger(s, late))
    assert any("delivered_day" in f.message for f in run_group(group, l6_expected, record).findings)


def test_a_duplicate_ledger_entry_is_caught(l6_expected, l6_clean):
    d = _delivery(l6_expected)

    def twice(entries):
        entries.append(entries[index_of(entries, d.pid)])

    record = variant(l6_clean, only_day=69, edit=lambda s: edit_ledger(s, twice))
    assert "history.ledger_duplicate" in run_group(group, l6_expected, record).codes()


def test_a_ledger_entry_for_a_delivery_the_oracle_never_makes_is_caught(l6_expected, l6_clean):
    d = _delivery(l6_expected)

    def ghost(entries):
        entry = dict(entries[index_of(entries, d.pid)])
        entry["pid"], entry["revision"] = "finance.finance_reconciliation.W00.r99", 99
        entries.append(entry)

    record = variant(l6_clean, only_day=69, edit=lambda s: edit_ledger(s, ghost))
    assert "history.ledger_unexpected" in run_group(group, l6_expected, record).codes()


def test_publications_appended_out_of_order_are_caught(l6_expected, l6_clean):
    a, b = l6_expected.deliveries[0], l6_expected.deliveries[1]  # same day, enqueue order matters

    def swap(entries):
        i, j = index_of(entries, a.pid), index_of(entries, b.pid)
        entries[i], entries[j] = entries[j], entries[i]

    record = variant(l6_clean, from_day=a.delivered_day, edit=lambda s: edit_ledger(s, swap))
    assert a.delivered_day == b.delivered_day
    assert "history.order" in run_group(group, l6_expected, record).codes()


def test_a_ledger_that_rewrites_earlier_lines_is_not_append_only(l6_expected, l6_clean):
    def rewrite(snapshot):
        if snapshot.day >= 40:
            edit_ledger(snapshot, lambda e: e[0].update(records_affected=99) if "records_affected" in e[0]
                        else e[0].update(content_sha256="1" * 64))

    record = variant(l6_clean, only_day=40, edit=rewrite)
    result = run_group(group, l6_expected, record)
    assert "history.not_append_only" in result.codes()


def test_a_delivered_revision_that_changes_later_is_caught(l6_expected, l6_clean):
    d = _delivery(l6_expected)
    record = variant(l6_clean, from_day=d.delivered_day + 1,
                     edit=lambda s: edit_json(s, outbox("finance", d.pid), lambda b: b["rows"][0].update(order_count=1)))
    result = run_group(group, l6_expected, record)
    assert "history.revision_mutated" in result.codes()


def test_a_published_body_whose_hash_differs_from_the_oracle_and_the_ledger_is_caught(l6_expected, l6_clean):
    d = _delivery(l6_expected)
    record = variant(l6_clean, from_day=d.delivered_day,
                     edit=lambda s: edit_json(s, outbox("finance", d.pid), lambda b: b["rows"][0].update(order_count=1)))
    result = run_group(group, l6_expected, record)
    assert "history.content_sha256" in result.codes() and "history.ledger_vs_outbox" in result.codes()
