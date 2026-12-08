"""Canonical JSON and content hash (information-flow-contract.md section 6).

The expected strings and digests below are frozen: they were written by hand from the contract and
hashed once with ``shasum -a 256``. A later format change must break these tests.
"""

import hashlib

import pytest

from independent_oracle.canonical import (
    canonical_json,
    content_sha256,
    is_published_order,
    sort_rows,
)

FINANCE_ROW = {
    "region": "north", "order_count": 2, "gross_revenue_cents": 3000, "discount_cents": 100,
    "net_revenue_cents": 2900, "cancelled_order_count": 1, "cancelled_net_cents": 3000,
    "cogs_cents": 1250, "rebate_cents": 20, "gross_margin_cents": 1670,
}

FINANCE_BODY = {
    "window_id": "W01",
    "rows": [FINANCE_ROW, dict(FINANCE_ROW, region="ALL")],
    "revision": 1,
    "recipient_class": "finance",  # not hashed
    "pid": "finance.finance_reconciliation.W01.r1",
    "delivered_day": 14,  # not hashed
    "policy_version": 1,
}

FINANCE_CANONICAL = (
    '{"pid":"finance.finance_reconciliation.W01.r1","policy_version":1,"revision":1,"rows":['
    '{"cancelled_net_cents":3000,"cancelled_order_count":1,"cogs_cents":1250,"discount_cents":100,'
    '"gross_margin_cents":1670,"gross_revenue_cents":3000,"net_revenue_cents":2900,"order_count":2,'
    '"rebate_cents":20,"region":"north"},'
    '{"cancelled_net_cents":3000,"cancelled_order_count":1,"cogs_cents":1250,"discount_cents":100,'
    '"gross_margin_cents":1670,"gross_revenue_cents":3000,"net_revenue_cents":2900,"order_count":2,'
    '"rebate_cents":20,"region":"ALL"}],"window_id":"W01"}'
)
FINANCE_SHA256 = "94000c41f80d743b0ab4243a33e3739994074dc5325f14a3f59576810690a843"

FULFILLMENT_BODY = {
    "pid": "operations.fulfillment_summary.W01.r2",
    "policy_version": 2,
    "revision": 2,
    "window_id": "W01",
    "delivered_day": 15,
    "recipient_class": "operations",
    "rows": {
        "support": [{"category": "account", "severity": "critical", "tickets_opened": 0,
                     "tickets_resolved": 0, "median_resolution_days": None}],
        "inventory": [{"warehouse_id": "W1", "sku": "SKU-001", "received_units": 0, "shipped_units": 4,
                       "returned_units": 1, "adjusted_units": -3, "net_change_units": -6,
                       "closing_on_hand_units": 104}],
        "follow_up": [{"customer_id": "C00001", "loyalty_tier": None, "category": "billing",
                       "opened_day": 9}],
    },
}

FULFILLMENT_CANONICAL = (
    '{"pid":"operations.fulfillment_summary.W01.r2","policy_version":2,"revision":2,"rows":{'
    '"follow_up":[{"category":"billing","customer_id":"C00001","loyalty_tier":null,"opened_day":9}],'
    '"inventory":[{"adjusted_units":-3,"closing_on_hand_units":104,"net_change_units":-6,'
    '"received_units":0,"returned_units":1,"shipped_units":4,"sku":"SKU-001","warehouse_id":"W1"}],'
    '"support":[{"category":"account","median_resolution_days":null,"severity":"critical",'
    '"tickets_opened":0,"tickets_resolved":0}]},"window_id":"W01"}'
)
FULFILLMENT_SHA256 = "db348e9a41157fa5ecc08efacc343c7ae54cea8d9f05faeaf906790f1dd728c0"

AUDIT_BODY = {
    "pid": "audit.audit_evidence.M00.r1",
    "policy_version": 1,
    "revision": 1,
    "window_id": "M00",
    "rows": {
        "lifecycle": [{"op": "erasure", "operation_day": 17, "reference": "ER0001", "records_affected": 1}],
        "deliveries": [{
            "pid": "supplier:S1.supplier_demand.W01.r1", "recipient_class": "supplier",
            "report_type": "supplier_demand", "window_id": "W01", "revision": 1, "delivered_day": 14,
            "policy_version": 1, "row_count": 2, "content_sha256": "00",
        }],
    },
}

AUDIT_CANONICAL = (
    '{"pid":"audit.audit_evidence.M00.r1","policy_version":1,"revision":1,"rows":{"deliveries":['
    '{"content_sha256":"00","delivered_day":14,"pid":"supplier:S1.supplier_demand.W01.r1",'
    '"policy_version":1,"recipient_class":"supplier","report_type":"supplier_demand","revision":1,'
    '"row_count":2,"window_id":"W01"}],"lifecycle":[{"op":"erasure","operation_day":17,'
    '"records_affected":1,"reference":"ER0001"}]},"window_id":"M00"}'
)
AUDIT_SHA256 = "f2e07221089e42f9797d8a2eaa90240afbc0aa1f23cc6cf7ca97dffb1cc0ba38"


# ----------------------------------------------------------- frozen outputs


def test_finance_array_rows_exact_string_and_frozen_hash():
    assert canonical_json("finance_reconciliation", FINANCE_BODY) == FINANCE_CANONICAL
    assert content_sha256("finance_reconciliation", FINANCE_BODY) == FINANCE_SHA256


def test_fulfillment_object_rows_exact_string_and_frozen_hash():
    assert canonical_json("fulfillment_summary", FULFILLMENT_BODY) == FULFILLMENT_CANONICAL
    assert content_sha256("fulfillment_summary", FULFILLMENT_BODY) == FULFILLMENT_SHA256


def test_audit_object_rows_exact_string_and_frozen_hash():
    assert canonical_json("audit_evidence", AUDIT_BODY) == AUDIT_CANONICAL
    assert content_sha256("audit_evidence", AUDIT_BODY) == AUDIT_SHA256


def test_hash_is_sha256_of_utf8_lowercase_hex():
    digest = content_sha256("finance_reconciliation", FINANCE_BODY)
    assert digest == hashlib.sha256(FINANCE_CANONICAL.encode("utf-8")).hexdigest()
    assert len(digest) == 64 and digest == digest.lower()


# ------------------------------------------------------------- what is hashed


def test_recipient_class_and_delivered_day_do_not_affect_the_hash():
    other = dict(FINANCE_BODY, recipient_class="audit", delivered_day=99)
    assert content_sha256("finance_reconciliation", other) == FINANCE_SHA256
    stripped = {k: v for k, v in FINANCE_BODY.items() if k not in ("recipient_class", "delivered_day")}
    assert content_sha256("finance_reconciliation", stripped) == FINANCE_SHA256


@pytest.mark.parametrize("field, value", [("policy_version", 2), ("revision", 2), ("window_id", "W02"),
                                          ("pid", "finance.finance_reconciliation.W01.r2")])
def test_every_hashed_field_changes_the_hash(field, value):
    changed = dict(FINANCE_BODY, **{field: value})
    assert content_sha256("finance_reconciliation", changed) != FINANCE_SHA256


def test_any_row_value_change_changes_the_hash():
    rows = [dict(FINANCE_ROW, gross_margin_cents=1671), dict(FINANCE_ROW, region="ALL")]
    assert content_sha256("finance_reconciliation", dict(FINANCE_BODY, rows=rows)) != FINANCE_SHA256


def test_row_key_order_in_input_is_irrelevant_but_row_order_is_kept():
    reordered = [dict(reversed(list(r.items()))) for r in FINANCE_BODY["rows"]]
    assert canonical_json("finance_reconciliation", dict(FINANCE_BODY, rows=reordered)) == FINANCE_CANONICAL
    swapped = dict(FINANCE_BODY, rows=list(reversed(FINANCE_BODY["rows"])))
    assert canonical_json("finance_reconciliation", swapped) != FINANCE_CANONICAL  # array order matters


def test_extra_unhashed_metadata_is_dropped_not_rejected():
    body = dict(FINANCE_BODY, report_type="finance_reconciliation")
    assert canonical_json("finance_reconciliation", body) == FINANCE_CANONICAL


# --------------------------------------------------------------- JSON details


def test_json_details_unicode_escapes_ints_and_null():
    body = {"pid": "p", "policy_version": 1, "revision": 1, "window_id": "W00",
            "rows": [{"sku": 'SKU-é"\\\n/', "net_units": -3, "units_sold": 10**15, "x": None}]}
    out = canonical_json("supplier_demand", body)
    assert out == ('{"pid":"p","policy_version":1,"revision":1,"rows":[{"net_units":-3,'
                   '"sku":"SKU-é\\"\\\\\\n/","units_sold":1000000000000000,"x":null}],"window_id":"W00"}')
    assert "é" in out  # ensure_ascii=False
    assert content_sha256("supplier_demand", body) == hashlib.sha256(out.encode("utf-8")).hexdigest()
    assert " " not in out.replace("SKU-é", "")  # no insignificant whitespace


def test_keys_sorted_by_byte_order_not_case_folded():
    body = {"pid": "p", "policy_version": 1, "revision": 1, "window_id": "W00",
            "rows": [{"b": 1, "B": 2, "a": 3, "_": 4}]}
    assert '{"B":2,"_":4,"a":3,"b":1}' in canonical_json("regional_performance", body)


@pytest.mark.parametrize("bad", [1.0, 2.5, True, False, float("nan"), float("inf")])
def test_floats_and_bools_are_rejected_anywhere(bad):
    body = dict(FINANCE_BODY, rows=[dict(FINANCE_ROW, order_count=bad)])
    with pytest.raises(TypeError):
        canonical_json("finance_reconciliation", body)
    nested = dict(FULFILLMENT_BODY, rows=dict(FULFILLMENT_BODY["rows"],
                                              support=[{"category": "a", "x": bad}]))
    with pytest.raises(TypeError):
        canonical_json("fulfillment_summary", nested)


# ---------------------------------------------------------------- shapes


def test_unknown_report_type_is_rejected():
    with pytest.raises(ValueError):
        canonical_json("nonsense", FINANCE_BODY)


@pytest.mark.parametrize("report_type", ["finance_reconciliation", "regional_performance", "supplier_demand"])
def test_array_report_types_reject_object_rows(report_type):
    body = dict(FINANCE_BODY, rows={"follow_up": [], "inventory": [], "support": []})
    with pytest.raises(ValueError):
        canonical_json(report_type, body)


def test_fulfillment_requires_exactly_the_three_sections():
    for rows in ([], {"follow_up": [], "inventory": []},
                 {"follow_up": [], "inventory": [], "support": [], "extra": []},
                 {"follow_up": {}, "inventory": [], "support": []}):
        with pytest.raises(ValueError):
            canonical_json("fulfillment_summary", dict(FULFILLMENT_BODY, rows=rows))


def test_audit_requires_exactly_deliveries_and_lifecycle():
    for rows in ([], {"deliveries": []}, {"deliveries": [], "lifecycle": [], "x": []}):
        with pytest.raises(ValueError):
            canonical_json("audit_evidence", dict(AUDIT_BODY, rows=rows))


def test_missing_hashed_key_is_rejected():
    for key in ("pid", "policy_version", "revision", "rows", "window_id"):
        body = {k: v for k, v in FINANCE_BODY.items() if k != key}
        with pytest.raises(ValueError):
            canonical_json("finance_reconciliation", body)


def test_empty_row_arrays_are_valid():
    out = canonical_json("finance_reconciliation", dict(FINANCE_BODY, rows=[]))
    assert '"rows":[]' in out
    out = canonical_json("fulfillment_summary", dict(FULFILLMENT_BODY, rows={"follow_up": [], "inventory": [],
                                                                            "support": []}))
    assert '"rows":{"follow_up":[],"inventory":[],"support":[]}' in out


def test_input_is_not_mutated():
    import copy

    before = copy.deepcopy(FINANCE_BODY)
    canonical_json("finance_reconciliation", FINANCE_BODY)
    assert FINANCE_BODY == before


# ---------------------------------------------------- publication row ordering


def test_region_rows_sort_with_all_last():
    rows = [{"region": "ALL"}, {"region": "west"}, {"region": "Zeta"}, {"region": "east"}]
    for report_type in ("finance_reconciliation", "regional_performance"):
        assert [r["region"] for r in sort_rows(report_type, None, rows)] == ["Zeta", "east", "west", "ALL"]


def test_supplier_rows_sort_by_sku_then_region_all_last_within_sku():
    rows = [{"sku": "B", "region": "ALL"}, {"sku": "A", "region": "south"}, {"sku": "A", "region": "ALL"},
            {"sku": "B", "region": "east"}, {"sku": "A", "region": "north"}]
    got = [(r["sku"], r["region"]) for r in sort_rows("supplier_demand", None, rows)]
    assert got == [("A", "north"), ("A", "south"), ("A", "ALL"), ("B", "east"), ("B", "ALL")]


def test_fulfillment_section_orders():
    inv = [{"warehouse_id": "W2", "sku": "A"}, {"warehouse_id": "W1", "sku": "B"}, {"warehouse_id": "W1", "sku": "A"}]
    assert [(r["warehouse_id"], r["sku"]) for r in sort_rows("fulfillment_summary", "inventory", inv)] == [
        ("W1", "A"), ("W1", "B"), ("W2", "A")]
    sup = [{"category": "product", "severity": "low"}, {"category": "account", "severity": "medium"},
           {"category": "account", "severity": "critical"}]
    assert [(r["category"], r["severity"]) for r in sort_rows("fulfillment_summary", "support", sup)] == [
        ("account", "critical"), ("account", "medium"), ("product", "low")]
    fol = [{"customer_id": "C2", "opened_day": 1, "category": "a"}, {"customer_id": "C1", "opened_day": 10, "category": "a"},
           {"customer_id": "C1", "opened_day": 9, "category": "z"}, {"customer_id": "C1", "opened_day": 9, "category": "b"}]
    assert [(r["customer_id"], r["opened_day"], r["category"]) for r in sort_rows(
        "fulfillment_summary", "follow_up", fol)] == [("C1", 9, "b"), ("C1", 9, "z"), ("C1", 10, "a"), ("C2", 1, "a")]


def test_audit_section_orders_use_numeric_days():
    deliveries = [{"delivered_day": 10, "pid": "b"}, {"delivered_day": 9, "pid": "z"}, {"delivered_day": 10, "pid": "a"}]
    assert [(r["delivered_day"], r["pid"]) for r in sort_rows("audit_evidence", "deliveries", deliveries)] == [
        (9, "z"), (10, "a"), (10, "b")]
    life = [{"op": "expiry", "operation_day": 5, "reference": "p"}, {"op": "erasure", "operation_day": 17, "reference": "ER2"},
            {"op": "erasure", "operation_day": 9, "reference": "ER9"}, {"op": "erasure", "operation_day": 17, "reference": "ER1"}]
    assert [(r["op"], r["operation_day"], r["reference"]) for r in sort_rows("audit_evidence", "lifecycle", life)] == [
        ("erasure", 9, "ER9"), ("erasure", 17, "ER1"), ("erasure", 17, "ER2"), ("expiry", 5, "p")]


def test_is_published_order_detects_wrong_order_without_fixing_it():
    rows = [{"region": "ALL"}, {"region": "north"}]
    assert not is_published_order("finance_reconciliation", None, rows)
    assert is_published_order("finance_reconciliation", None, list(reversed(rows)))
    # canonical_json never reorders: the caller's order is what gets hashed
    wrong = dict(FINANCE_BODY, rows=rows)
    assert canonical_json("finance_reconciliation", wrong).index('"region":"ALL"') < \
        canonical_json("finance_reconciliation", wrong).index('"region":"north"')


def test_sort_rows_rejects_bad_section():
    with pytest.raises(ValueError):
        sort_rows("fulfillment_summary", None, [])
    with pytest.raises(ValueError):
        sort_rows("finance_reconciliation", "inventory", [])
    with pytest.raises(ValueError):
        sort_rows("audit_evidence", "nope", [])


# ------------------------------------------------------------------ hash provenance (C4)

from pathlib import Path  # noqa: E402

HASHES = Path(__file__).resolve().parent / "fixtures" / "hashes"
FROZEN = {"finance": (FINANCE_CANONICAL, FINANCE_SHA256),
          "fulfillment": (FULFILLMENT_CANONICAL, FULFILLMENT_SHA256),
          "audit": (AUDIT_CANONICAL, AUDIT_SHA256)}


@pytest.mark.parametrize("name", sorted(FROZEN))
def test_frozen_hashes_are_reproducible_from_the_hand_built_input_files(name):
    # The hand-built canonical strings are stored as files and hashed with the external
    # ``shasum -a 256`` (see hashes/README.md); the frozen hex never came from the code under test.
    canonical, frozen = FROZEN[name]
    text = (HASHES / f"{name}.canonical.txt").read_bytes()
    assert text.decode("utf-8") == canonical
    assert hashlib.sha256(text).hexdigest() == frozen
    note = (HASHES / "README.md").read_text(encoding="utf-8")
    assert f"{frozen}  {name}.canonical.txt" in note
