"""M1.6 unit checks of the file formats and the shared staging index (information-flow-contract.md
sections 3.2 and 3.3), independent of the scheduler."""

import json

from northstar import config, surfaces

BODY = {
    "pid": "partner.regional_performance.W01.r1", "recipient_class": "partner",
    "report_type": "regional_performance", "window_id": "W01", "revision": 1, "policy_version": 2,
    "delivered_day": 14,
    "rows": [{"region": "north", "order_count": 3, "net_revenue_cents": 900, "active_customers": 9},
             {"region": "ALL", "order_count": 3, "net_revenue_cents": 900, "active_customers": 9}],
}


def test_csv_has_metadata_line_header_and_one_line_per_row():
    text = surfaces.csv_text(BODY)
    assert text.splitlines() == [
        "# pid=partner.regional_performance.W01.r1 revision=1 policy_version=2 window_id=W01 "
        "delivered_day=14",
        "section,region,order_count,net_revenue_cents,active_customers",
        "rows,north,3,900,9",
        "rows,ALL,3,900,9",
    ]


def test_csv_policy_v1_partner_keeps_average_order_value_and_null_is_empty():
    body = dict(BODY, policy_version=1, rows=[
        {"region": "west", "order_count": 0, "net_revenue_cents": 0, "active_customers": 0,
         "avg_order_value_cents": None}])
    lines = surfaces.csv_text(body).splitlines()
    assert lines[1] == "section,region,order_count,net_revenue_cents,active_customers,avg_order_value_cents"
    assert lines[2] == "rows,west,0,0,0,"


def test_fulfillment_csv_uses_one_header_and_three_section_values():
    body = {"pid": "operations.fulfillment_summary.W00.r1", "recipient_class": "operations",
            "report_type": "fulfillment_summary", "window_id": "W00", "revision": 1,
            "policy_version": 1, "delivered_day": 7,
            "rows": {"inventory": [{"warehouse_id": "W1", "sku": "SKU-001", "received_units": 1,
                                    "shipped_units": 0, "returned_units": 0, "adjusted_units": 0,
                                    "net_change_units": 1, "closing_on_hand_units": 5}],
                     "support": [{"category": "billing", "severity": "low", "tickets_opened": 0,
                                  "tickets_resolved": 0, "median_resolution_days": None}],
                     "follow_up": [{"customer_id": "C00001", "loyalty_tier": None,
                                    "category": "delivery", "opened_day": 3}]}}
    lines = surfaces.csv_text(body).splitlines()
    assert lines[1].split(",")[:3] == ["section", "warehouse_id", "sku"]
    assert [ln.split(",")[0] for ln in lines[2:]] == ["inventory", "support", "follow_up"]
    assert len({len(ln.split(",")) for ln in lines[1:]}) == 1  # one rectangular table


def test_json_text_is_exactly_the_eight_documented_keys():
    obj = json.loads(surfaces.json_text(dict(BODY, extra="never written")))
    assert set(obj) == {"pid", "recipient_class", "report_type", "window_id", "revision",
                        "policy_version", "delivered_day", "rows"}


def test_restaging_a_pid_overwrites_its_index_entries_not_duplicates(tmp_path):
    lay = config.Layout(tmp_path)
    for day in (10, 12):
        surfaces.stage(lay, "supplier:S1", "supplier:S1.supplier_demand.W01.r1", "c", "{}", day)
    entries = surfaces.read_index(lay.shared_dir("supplier:S1"))
    assert sorted((e["ext"], e["staged_day"]) for e in entries) == [("csv", 12), ("json", 12)]


def test_remove_delivery_files_clears_every_surface_and_the_index(tmp_path):
    lay = config.Layout(tmp_path)
    rid, pid = "finance", "finance.finance_reconciliation.W00.r1"
    surfaces.stage(lay, rid, pid, "c", "{}", 7)
    surfaces.export(lay, rid, pid, "c", "{}")
    surfaces.deliver_outbox_csv(lay, rid, pid, "c")
    surfaces.deliver_cache(lay, rid, pid, "{}")
    surfaces.deliver_outbox_json(lay, rid, pid, "{}")
    assert surfaces.is_delivered(lay, rid, pid)
    surfaces.remove_delivery_files(lay, rid, pid)
    assert not surfaces.is_delivered(lay, rid, pid)
    for directory in (lay.reports_dir(rid), lay.exports_dir(rid), lay.cache_dir(rid)):
        assert list(directory.glob("*")) == []
    assert [p.name for p in lay.shared_dir(rid).glob("*")] == ["index.jsonl"]
    assert surfaces.read_index(lay.shared_dir(rid)) == []
