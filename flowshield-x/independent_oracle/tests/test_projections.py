"""Per-recipient D_s projections of the ledger and the audit delivery rows (R-A1)."""

import copy
from pathlib import Path

import pytest

from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import (
    audit_surface,
    d_audit_by_recipient,
    d_ledger,
    d_ledger_by_recipient,
    expected_surfaces,
    ledger_surface,
)

MINI = Path(__file__).resolve().parent / "fixtures" / "mini"
SCHEDULE = list(range(60))
RECIPIENTS = ["finance", "operations", "partner", "audit", "supplier:S1"]


@pytest.fixture(scope="module")
def fixture():
    return load_fixture(MINI)


@pytest.fixture(scope="module")
def surfaces(fixture):
    return expected_surfaces(fixture, SCHEDULE)


def _ledger(surfaces):
    return [copy.deepcopy(e) for e in surfaces.ledger.values()]


def _audit_bodies(surfaces):
    return [copy.deepcopy(e["body"]) for e in surfaces.recipients["audit"].values()]


# ------------------------------------------------------------------ ledger per recipient


def test_the_ledger_surfaces_are_keyed_per_delivered_recipient_plus_a_lifecycle_bucket(surfaces):
    by = d_ledger_by_recipient(_ledger(surfaces), RECIPIENTS)
    assert set(by) == {"ledger:finance", "ledger:operations", "ledger:partner", "ledger:audit",
                       "ledger:supplier:S1", "ledger:lifecycle"}
    for rid in RECIPIENTS:
        keys = [k for k, _ in by[f"ledger:{rid}"]]
        assert keys and all(k[0] == "publication" and k[1].startswith(rid + ".") for k in keys)
    assert all(k[0] == "lifecycle" for k, _ in by["ledger:lifecycle"])
    assert by["ledger:lifecycle"]


def test_the_per_recipient_ledgers_partition_the_whole_ledger_d_s(surfaces):
    entries = _ledger(surfaces)
    by = d_ledger_by_recipient(entries, RECIPIENTS)
    union = frozenset().union(*by.values())
    assert union == d_ledger(entries)
    assert sum(len(v) for v in by.values()) == len(d_ledger(entries))


def test_ledger_surface_returns_just_that_recipients_entries(surfaces):
    entries = _ledger(surfaces)
    by = d_ledger_by_recipient(entries, RECIPIENTS)
    for name in ("ledger:finance", "ledger:supplier:S1", "ledger:lifecycle"):
        assert ledger_surface(entries, name) == by[name]


def test_a_finance_only_hash_change_leaves_the_supplier_ledger_equal(surfaces):
    base = _ledger(surfaces)
    changed = _ledger(surfaces)
    touched = 0
    for entry in changed:
        if entry["kind"] == "publication" and entry["pid"].startswith("finance."):
            entry["content_sha256"] = "0" * 64
            touched += 1
    assert touched
    assert ledger_surface(changed, "ledger:finance") != ledger_surface(base, "ledger:finance")
    assert ledger_surface(changed, "ledger:supplier:S1") == ledger_surface(base, "ledger:supplier:S1")
    assert ledger_surface(changed, "ledger:partner") == ledger_surface(base, "ledger:partner")
    assert d_ledger(changed) != d_ledger(base)  # the whole-ledger D_s still sees it, but not where


def test_a_supplier_only_hash_change_alters_only_the_supplier_ledger(surfaces):
    base = _ledger(surfaces)
    changed = _ledger(surfaces)
    for entry in changed:
        if entry["kind"] == "publication" and entry["pid"].startswith("supplier:S1."):
            entry["content_sha256"] = "f" * 64
    names = [f"ledger:{rid}" for rid in RECIPIENTS] + ["ledger:lifecycle"]
    differing = [n for n in names if ledger_surface(changed, n) != ledger_surface(base, n)]
    assert differing == ["ledger:supplier:S1"]


# ------------------------------------------------------------------ audit delivery rows per recipient


def test_the_audit_delivery_rows_are_keyed_per_delivered_recipient(surfaces):
    by = d_audit_by_recipient(_audit_bodies(surfaces), RECIPIENTS)
    assert set(by) == {"audit:finance", "audit:operations", "audit:partner", "audit:audit",
                       "audit:supplier:S1"}
    assert all(by[f"audit:{rid}"] for rid in RECIPIENTS if rid != "audit")


def test_a_finance_hash_change_in_the_audit_rows_leaves_the_supplier_audit_surface_equal(surfaces):
    base = _audit_bodies(surfaces)
    changed = _audit_bodies(surfaces)
    touched = 0
    for body in changed:
        for row in body["rows"]["deliveries"]:
            if row["pid"].startswith("finance."):
                row["content_sha256"] = "0" * 64
                touched += 1
    assert touched
    assert audit_surface(changed, "audit:finance") != audit_surface(base, "audit:finance")
    assert audit_surface(changed, "audit:supplier:S1") == audit_surface(base, "audit:supplier:S1")


def test_a_supplier_hash_change_in_the_audit_rows_alters_only_the_supplier_audit_surface(surfaces):
    base = _audit_bodies(surfaces)
    changed = _audit_bodies(surfaces)
    for body in changed:
        for row in body["rows"]["deliveries"]:
            if row["pid"].startswith("supplier:S1."):
                row["content_sha256"] = "f" * 64
    differing = [f"audit:{rid}" for rid in RECIPIENTS
                 if audit_surface(changed, f"audit:{rid}") != audit_surface(base, f"audit:{rid}")]
    assert differing == ["audit:supplier:S1"]


def test_the_audit_surface_ignores_lifecycle_rows(surfaces):
    base = _audit_bodies(surfaces)
    changed = _audit_bodies(surfaces)
    for body in changed:
        for row in body["rows"]["lifecycle"]:
            row["records_affected"] += 1
    for rid in RECIPIENTS:
        assert audit_surface(changed, f"audit:{rid}") == audit_surface(base, f"audit:{rid}")
