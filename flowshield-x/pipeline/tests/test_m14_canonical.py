"""M1.4 (canonical): the pipeline's own canonical JSON and content hash (information-flow section 6)."""

import hashlib
import json

import pytest

from independent_oracle import canonical as oracle_canonical
from northstar import canonical


def body(rows, report_type="finance_reconciliation"):
    return {"pid": "finance.finance_reconciliation.W01.r1", "policy_version": 1, "revision": 1,
            "rows": rows, "window_id": "W01"}


def test_canonical_json_known_answer():
    rows = [{"region": "north", "order_count": 2}, {"region": "ALL", "order_count": 2}]
    text = canonical.canonical_json("finance_reconciliation", body(rows))
    assert text == (
        '{"pid":"finance.finance_reconciliation.W01.r1","policy_version":1,"revision":1,'
        '"rows":[{"order_count":2,"region":"north"},{"order_count":2,"region":"ALL"}],'
        '"window_id":"W01"}'
    )
    assert canonical.content_sha256("finance_reconciliation", body(rows)) == hashlib.sha256(
        text.encode("utf-8")).hexdigest()


def test_unhashed_keys_do_not_change_the_digest():
    rows = [{"region": "ALL", "order_count": 0}]
    plain = body(rows)
    extra = dict(plain, recipient_class="finance", delivered_day=14)
    assert canonical.content_sha256("finance_reconciliation", plain) == \
        canonical.content_sha256("finance_reconciliation", extra)


def test_non_ascii_is_not_escaped_and_nulls_are_null():
    rows = [{"region": "caf\u00e9", "avg": None}]
    text = canonical.canonical_json("finance_reconciliation", body(rows))
    assert "caf\u00e9" in text and '"avg":null' in text and "\\u" not in text


def test_floats_and_bools_are_rejected():
    for bad in (1.5, True):
        with pytest.raises(TypeError):
            canonical.canonical_json("finance_reconciliation", body([{"region": "x", "v": bad}]))


def test_missing_key_and_wrong_shape_are_rejected():
    incomplete = {"pid": "p", "policy_version": 1, "revision": 1, "window_id": "W01"}
    with pytest.raises(ValueError):
        canonical.canonical_json("finance_reconciliation", incomplete)
    with pytest.raises(ValueError):
        canonical.canonical_json("fulfillment_summary", body([]))  # must be the 3-section object
    with pytest.raises(ValueError):
        canonical.canonical_json("finance_reconciliation", body({"a": []}))
    with pytest.raises(ValueError):
        canonical.canonical_json("no_such_report", body([]))


def test_fulfillment_and_audit_shapes_match_oracle():
    f = body({"inventory": [{"warehouse_id": "W", "sku": "S"}], "support": [], "follow_up": []})
    assert canonical.canonical_json("fulfillment_summary", f) == \
        oracle_canonical.canonical_json("fulfillment_summary", f)
    a = body({"deliveries": [], "lifecycle": [{"op": "erasure", "operation_day": 3,
                                                "reference": "ER0001", "records_affected": 1}]})
    assert canonical.content_sha256("audit_evidence", a) == \
        oracle_canonical.content_sha256("audit_evidence", a)


def test_sort_rows_matches_published_order():
    cases = {
        ("finance_reconciliation", None): [{"region": r} for r in ("south", "ALL", "North", "east")],
        ("regional_performance", None): [{"region": r} for r in ("west", "ALL", "alpha")],
        ("supplier_demand", None): [{"sku": s, "region": r} for s in ("SKU-2", "SKU-1")
                                    for r in ("ALL", "east", "Zed")],
        ("fulfillment_summary", "inventory"): [{"warehouse_id": w, "sku": s}
                                               for w in ("WH2", "WH1") for s in ("B", "A")],
        ("fulfillment_summary", "support"): [{"category": c, "severity": s}
                                             for c in ("product", "billing") for s in ("low", "high")],
        ("fulfillment_summary", "follow_up"): [
            {"customer_id": c, "opened_day": d, "category": k}
            for c in ("C2", "C1") for d in (9, 3) for k in ("x", "a")],
        ("audit_evidence", "deliveries"): [{"delivered_day": d, "pid": p}
                                           for d in (9, 3) for p in ("b", "a")],
        ("audit_evidence", "lifecycle"): [{"op": o, "operation_day": d, "reference": r}
                                          for o in ("expiry", "erasure") for d in (5, 2)
                                          for r in ("y", "x")],
    }
    for (report, section), rows in cases.items():
        assert canonical.sort_rows(report, section, rows) == \
            oracle_canonical.sort_rows(report, section, rows), (report, section)
    assert [r["region"] for r in canonical.sort_rows(
        "regional_performance", None, [{"region": "ALL"}, {"region": "west"}])] == ["west", "ALL"]
