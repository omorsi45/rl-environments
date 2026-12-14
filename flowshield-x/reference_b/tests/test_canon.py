"""Canonical JSON and content_sha256 against the independent oracle (information-flow-contract.md 6)."""

import pytest

from northstar_b import canon


def _oracle():
    from independent_oracle import canonical

    return canonical


FINANCE = [{"region": "north", "order_count": 3, "net_revenue_cents": 2900},
           {"region": "ALL", "order_count": 5, "net_revenue_cents": -4}]
OPS = {"follow_up": [{"customer_id": "C00001", "loyalty_tier": None, "category": "billing", "opened_day": 4}],
       "inventory": [{"warehouse_id": "W1", "sku": "SKU-001", "closing_on_hand_units": 5}],
       "support": [{"category": "account", "severity": "low", "median_resolution_days": None}]}
AUDIT = {"deliveries": [{"pid": "supplier:S1.supplier_demand.W00.r1", "revision": 1}],
         "lifecycle": [{"op": "expiry", "operation_day": 40, "reference": "x", "records_affected": 1}]}


@pytest.mark.parametrize("report_type,rows", [
    ("finance_reconciliation", FINANCE), ("fulfillment_summary", OPS), ("audit_evidence", AUDIT),
    ("regional_performance", []), ("supplier_demand", [{"sku": "é-ü", "region": "ALL", "net_units": -2}]),
])
def test_text_and_digest_equal_the_oracle(report_type, rows):
    """Failure mode: key order, separators, non-ASCII escaping or a sorted-key slip would change every hash."""
    body = {"pid": "p.r1", "policy_version": 2, "revision": 1, "rows": rows, "window_id": "W01"}
    oracle = _oracle()
    assert canon.canonical_body("p.r1", 2, 1, rows, "W01") == oracle.canonical_json(report_type, body)
    assert canon.content_sha256("p.r1", 2, 1, rows, "W01") == oracle.content_sha256(report_type, body)


def test_known_text():
    assert canon.canonical_body("a", 1, 2, [{"b": None, "a": 1}], "W00") == \
        '{"pid":"a","policy_version":1,"revision":2,"rows":[{"a":1,"b":null}],"window_id":"W00"}'


def test_a_float_is_rejected():
    """Failure mode: a float that slipped into a row would hash differently on another implementation."""
    with pytest.raises(TypeError):
        canon.dumps({"x": 1.5})
