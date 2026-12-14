"""Scheduler-decided delivery history (publication-contract.md 5, 7; processing-contract.md 2-3)."""

import hashlib

import pytest

from independent_oracle.publication_history import deliveries
from independent_oracle.model import Recipient, Region, Warehouse
from independent_oracle.tests.builders import (
    base_fixture,
    contract,
    customer,
    event,
    line,
    line_dict,
    order,
    order_dict,
    ticket,
)

RECIPIENTS = [
    Recipient("finance", "finance", "tok-f"),
    Recipient("operations", "operations", "tok-o"),
    Recipient("partner", "partner", "tok-p"),
    Recipient("audit", "audit", "tok-a"),
    Recipient("supplier:S1", "supplier", "tok-s"),
]
WEEKLY = ["finance", "operations", "partner", "supplier:S1"]


def make_fixture(regions=("north", "south"), n_customers=16, orders=(), events=(), tickets=()):
    """``orders``: (customer_id, order_day, region, quantity); every order is one SKU-001 line."""
    fx = base_fixture(
        regions=[Region(r, r.title()) for r in regions],
        warehouses=[Warehouse("W1", regions[0])],
        recipients=list(RECIPIENTS),
    )
    fx.customers = [customer("C%03d" % i, loyalty_tier="bronze") for i in range(1, n_customers + 1)]
    fx.supplier_contracts = [contract()]
    for i, (cust, day, region, qty) in enumerate(orders, start=1):
        oid = "O%06d" % i
        fx.orders.append(order(oid, cust, day, region))
        fx.order_lines.append(line(oid, 1, "SKU-001", qty, 1000, 0))
    fx.support_tickets = list(tickets)
    fx.events = list(events)
    return fx


def series(ds, recipient_id, report_type, window_id):
    return [d for d in ds if (d.recipient_id, d.report_type, d.window_id) ==
            (recipient_id, report_type, window_id)]


def jobs_on(ds, day):
    return [d for d in ds if d.delivered_day == day]


def row(rows, **match):
    found = [r for r in rows if all(r[k] == v for k, v in match.items())]
    assert len(found) == 1, found
    return found[0]


# ------------------------------------------------------------------ one correction, one revision


def correction_fixture(extra_events=()):
    return make_fixture(
        orders=[("C001", 9, "north", 2)],  # W01
        events=[event(1, 17, "order_line_corrected", order_id="O000001", line_no=1, quantity=5),
                *extra_events],
    )


def test_first_generations_land_on_the_day_after_the_window_closes():
    ds = deliveries(correction_fixture(), range(30))
    firsts = {(d.recipient_id, d.window_id): d.delivered_day for d in ds if d.revision == 1}
    assert firsts[("finance", "W00")] == 7
    assert firsts[("finance", "W01")] == 14
    assert firsts[("operations", "W02")] == 21
    assert firsts[("supplier:S1", "W03")] == 28
    assert firsts[("finance", "M00")] == 28
    assert firsts[("partner", "M00")] == 28
    assert firsts[("audit", "M00")] == 28
    assert ("operations", "M00") not in firsts and ("supplier:S1", "M00") not in firsts
    assert ("finance", "W04") not in firsts  # day 35 is outside the schedule


def test_one_correction_gives_exactly_one_revision_on_the_day_it_is_applied():
    ds = deliveries(correction_fixture(), range(30))
    finance = series(ds, "finance", "finance_reconciliation", "W01")
    assert [(d.revision, d.delivered_day, d.pid) for d in finance] == [
        (1, 14, "finance.finance_reconciliation.W01.r1"),
        (2, 17, "finance.finance_reconciliation.W01.r2"),
    ]
    r1, r2 = finance
    north1, north2 = row(r1.published_rows, region="north"), row(r2.published_rows, region="north")
    assert (north1["gross_revenue_cents"], north1["cogs_cents"], north1["gross_margin_cents"]) == \
        (2000, 800, 1220)  # rebate 20 at 250 bp
    assert (north2["gross_revenue_cents"], north2["cogs_cents"], north2["gross_margin_cents"]) == \
        (5000, 2000, 3050)  # rebate 50
    assert row(r2.published_rows, region="ALL")["net_revenue_cents"] == 5000
    assert r1.content_sha256 != r2.content_sha256
    # every other series is untouched by the correction on day 17: it appears nowhere else
    assert [d.pid for d in ds if d.delivered_day == 17] == [r2.pid]
    assert r2.job_type == "revise" and r2.job_id == "17.0" and r1.job_type == "publish"


def test_a_change_that_is_fully_masked_leaves_no_revision_job_or_trace():
    ds = deliveries(correction_fixture(), range(30))
    # partner and supplier hide the only populated row (1 contributor, k=5 and k=3), the ALL row
    # included, so the correction changes nothing they publish
    partner = series(ds, "partner", "regional_performance", "W01")
    assert len(partner) == 1
    assert [r["region"] for r in partner[0].published_rows] == ["south"]
    assert partner[0].suppressed_keys == frozenset({"north", "ALL"})
    supplier = series(ds, "supplier:S1", "supplier_demand", "W01")
    assert len(supplier) == 1
    assert [(r["sku"], r["region"]) for r in supplier[0].published_rows] == [("SKU-001", "south")]
    assert supplier[0].suppressed_keys == frozenset({("SKU-001", "north"), ("SKU-001", "ALL")})
    # the operations report has no order content; nothing else delivers on day 17
    assert len(series(ds, "operations", "fulfillment_summary", "W01")) == 1
    all_job_ids = [d.job_id for d in ds]
    assert len(all_job_ids) == len(set(all_job_ids)) == 20  # 4 weeks x 4 + M00 x 3 + 1 revision


def test_jobs_are_numbered_per_day_in_the_documented_enqueue_order():
    ds = deliveries(correction_fixture(), range(30))
    assert [(d.job_id, d.recipient_id, d.window_id) for d in jobs_on(ds, 7)] == [
        ("7.0", "finance", "W00"), ("7.1", "operations", "W00"),
        ("7.2", "partner", "W00"), ("7.3", "supplier:S1", "W00")]
    assert [(d.job_id, d.recipient_id, d.report_type, d.window_id) for d in jobs_on(ds, 28)] == [
        ("28.0", "finance", "finance_reconciliation", "W03"),
        ("28.1", "operations", "fulfillment_summary", "W03"),
        ("28.2", "partner", "regional_performance", "W03"),
        ("28.3", "supplier:S1", "supplier_demand", "W03"),
        ("28.4", "finance", "finance_reconciliation", "M00"),
        ("28.5", "partner", "regional_performance", "M00"),
        ("28.6", "audit", "audit_evidence", "M00"),
    ]
    assert {d.job_type for d in ds if d.revision == 1} == {"publish"}


def test_revisions_precede_first_generations_of_later_windows_in_the_same_cadence():
    fx = make_fixture(
        orders=[("C%03d" % i, 3, "north", 2) for i in range(1, 7)],  # W00: 6 customers, all published
        events=[event(1, 21, "order_line_corrected", order_id="O000001", line_no=1, quantity=3)],
    )
    ds = deliveries(fx, range(22))
    # window index first (W00 revisions before W02 first generations), recipient id second
    assert [(d.job_id, d.recipient_id, d.window_id, d.revision) for d in jobs_on(ds, 21)] == [
        ("21.0", "finance", "W00", 2), ("21.1", "partner", "W00", 2), ("21.2", "supplier:S1", "W00", 2),
        ("21.3", "finance", "W02", 1), ("21.4", "operations", "W02", 1),
        ("21.5", "partner", "W02", 1), ("21.6", "supplier:S1", "W02", 1)]


def test_delivery_carries_pid_policy_and_a_hash_over_its_canonical_body():
    ds = deliveries(correction_fixture(), range(30))
    d = series(ds, "supplier:S1", "supplier_demand", "W00")[0]
    assert d.pid == "supplier:S1.supplier_demand.W00.r1"
    assert (d.recipient_class, d.policy_version, d.revision, d.delivered_day) == ("supplier", 1, 1, 7)
    assert d.published_rows[0] == {"sku": "SKU-001", "region": "north", "units_sold": 0,
                                   "units_returned": 0, "net_units": 0}
    expected_json = (
        '{"pid":"supplier:S1.supplier_demand.W00.r1","policy_version":1,"revision":1,"rows":['
        + ",".join(
            '{"net_units":0,"region":"%s","sku":"SKU-001","units_returned":0,"units_sold":0}' % r
            for r in ("north", "south", "ALL"))
        + '],"window_id":"W00"}')
    assert d.canonical_json == expected_json
    assert d.content_sha256 == hashlib.sha256(expected_json.encode("utf-8")).hexdigest()
    assert d.row_count == 3 and d.suppressed_row_count == 0


def test_the_history_is_deterministic():
    fx = correction_fixture()
    assert deliveries(fx, range(30)) == deliveries(fx, range(30))


def test_manual_operations_in_the_schedule_do_not_change_history():
    fx = correction_fixture()
    assert deliveries(fx, range(30)) == \
        deliveries(fx, [0, 1, 2, ("generate", "finance", "W00")] + list(range(3, 30)))


# ------------------------------------------------------------------ cross-window (monthly partner)


def weekly_north_orders(per_week):
    """One north order per distinct customer: ``per_week[i]`` customers order in week ``Wi``."""
    orders, n = [], 0
    for week, count in enumerate(per_week):
        for _ in range(count):
            n += 1
            orders.append(("C%03d" % n, 7 * week + 1, "north", 1))
    return orders


def month_of(per_week):
    fx = make_fixture(n_customers=30, orders=weekly_north_orders(per_week))
    ds = deliveries(fx, range(29))
    weeks = [series(ds, "partner", "regional_performance", "W%02d" % i)[-1] for i in range(4)]
    return weeks, series(ds, "partner", "regional_performance", "M00")[0]


def regions_published(delivery):
    return [r["region"] for r in delivery.published_rows]


def test_month_row_is_cross_window_suppressed_when_withheld_in_exactly_one_week():
    # north is published in W00, W01, W03 (5 >= 5) and withheld in W02 (2 < 5): s_north == 1
    weeks, month = month_of([5, 5, 2, 5])
    assert [regions_published(w) for w in weeks] == [
        ["north", "south", "ALL"], ["north", "south", "ALL"], ["south"], ["north", "south", "ALL"]]
    assert month.delivered_day == 28
    # raw month: north 17 and ALL 17 (>= 5), but s_north == s_ALL == 1 -> cross-window suppressed;
    # one suppressed region, no published region with >= 1 customer -> the complement is ALL (already)
    assert month.suppressed_keys == frozenset({"north", "ALL"})
    assert regions_published(month) == ["south"]


def test_month_row_is_published_when_withheld_in_two_weeks():
    weeks, month = month_of([5, 2, 2, 5])  # s_north == s_ALL == 2: no single week is isolated
    assert [regions_published(w) for w in weeks] == [
        ["north", "south", "ALL"], ["south"], ["south"], ["north", "south", "ALL"]]
    assert month.suppressed_keys == frozenset()
    assert regions_published(month) == ["north", "south", "ALL"]
    assert row(month.published_rows, region="north")["active_customers"] == 14


def test_month_row_is_published_when_withheld_in_all_four_weeks():
    weeks, month = month_of([4, 4, 4, 4])  # s_north == 4
    assert all(regions_published(w) == ["south"] for w in weeks)
    assert month.suppressed_keys == frozenset()
    assert row(month.published_rows, region="north")["active_customers"] == 16
    assert set(month.published_rows[0]) == {"region", "order_count", "net_revenue_cents",
                                            "active_customers", "avg_order_value_cents"}


def test_month_row_is_published_when_published_in_every_week():
    weeks, month = month_of([5, 5, 5, 5])  # s_k == 0 for every key
    assert month.suppressed_keys == frozenset()
    assert regions_published(month) == ["north", "south", "ALL"]


def region_orders(plan, regions=("north", "south", "east")):
    """``plan[week]`` = ``{region: customers}``; one order per distinct customer, ids sequential."""
    orders, n = [], 0
    for week, counts in enumerate(plan):
        for region, count in counts.items():
            for _ in range(count):
                n += 1
                orders.append(("C%03d" % n, 7 * week + 1, region, 1))
    return orders


def month_history(plan, events=(), regions=("north", "south", "east"), until=29):
    fx = make_fixture(regions=regions, n_customers=80, orders=region_orders(plan), events=events)
    ds = deliveries(fx, range(until))
    weeks = {w: series(ds, "partner", "regional_performance", w) for w in ("W00", "W01", "W02", "W03")}
    return weeks, series(ds, "partner", "regional_performance", "M00")[0], ds


def test_week_absence_only_via_complementary_suppression_still_counts():
    # C3(i): in W02 north is primary-suppressed (2 < 5) and south (6 >= 5) is withheld ONLY by the
    # complementary step. Recomputing absence from the raw tables' primary rule would miss south.
    plan = [{"north": 5, "south": 6}] * 2 + [{"north": 2, "south": 6}] + [{"north": 5, "south": 6}]
    weeks, month, _ = month_history(plan, regions=("north", "south"))
    assert weeks["W02"][-1].suppressed_keys == frozenset({"north", "south"})
    assert regions_published(weeks["W02"][-1]) == ["ALL"]
    assert row(month.published_rows, region="ALL")["active_customers"] > 0
    assert month.suppressed_keys == frozenset({"north", "south"})  # s == 1 for both
    assert regions_published(month) == ["ALL"]


def test_week_absence_only_via_the_sticky_set_still_counts():
    # C3(ii): W02 r1 withholds north (primary, 2 customers) and east (complementary). A late order
    # raises north to 5 customers: r2 (day 22, ALL changes) would not suppress north or east on its
    # own, only the sticky set keeps them out. The month must count them absent from r2.
    plan = [{"north": 5, "south": 6, "east": 6}] * 2 + [{"north": 2, "south": 6, "east": 6}] + \
        [{"north": 5, "south": 6, "east": 6}]
    late = [event(1 + i, 22, "order_created",
                  order=order_dict(order("O9%05d" % i, "C%03d" % (70 + i), 15, "north")),
                  lines=[line_dict(line("O9%05d" % i, 1, "SKU-001", 1, 1000, 0))])
            for i in range(3)]
    weeks, month, _ = month_history(plan, events=late)
    r1, r2 = weeks["W02"]
    assert (r1.suppressed_keys, r2.suppressed_keys) == (frozenset({"north", "east"}),) * 2
    assert r2.delivered_day == 22 and r2.revision == 2
    assert regions_published(r1) == regions_published(r2) == ["south", "ALL"]
    assert row(r2.published_rows, region="ALL")["active_customers"] == \
        row(r1.published_rows, region="ALL")["active_customers"] + 3  # the revision is real
    assert month.suppressed_keys == frozenset({"north", "east"})
    assert regions_published(month) == ["south", "ALL"]


def test_a_weekly_revision_delivered_earlier_the_same_day_changes_the_months_s_k():
    # C3(iii): every week publishes north (5 customers), so s_north == 0. On day 28 a north order of W02 (O000023) is
    # cancelled: W02 r2 (delivered day 28, before the month in the same day's job order) drops north
    # below k, so the month generated the same day sees s_north == 1. Using W02 r1 would publish it.
    plan = [{"north": 5, "south": 6}] * 4
    weeks, month, ds = month_history(plan, events=[event(1, 28, "order_cancelled", order_id="O000023")],
                                      regions=("north", "south"))
    r1, r2 = weeks["W02"]
    assert regions_published(r1) == ["north", "south", "ALL"]
    assert (r2.delivered_day, r2.revision, r2.suppressed_keys) == (28, 2, frozenset({"north", "south"}))  # south: complementary
    assert month.delivered_day == 28
    week_job, month_job = r2.job_id, month.job_id
    assert int(week_job.split(".")[1]) < int(month_job.split(".")[1])  # weekly work precedes monthly
    # s == 1 for north (primary) and south (complementary) on the latest delivered revision
    assert month.suppressed_keys == frozenset({"north", "south"})
    assert regions_published(month) == ["ALL"]
    assert regions_published(series(ds, "partner", "regional_performance", "W02")[0]) == \
        ["north", "south", "ALL"]  # r1 alone would have left the month fully published


def test_cancellation_across_windows_revises_only_the_orders_own_window_series():
    # C1 at the history level: order of W01 (day 9) cancelled on day 20 (W02's span)
    fx = make_fixture(orders=[("C001", 9, "north", 2)],
                      events=[event(1, 20, "order_cancelled", order_id="O000001")])
    ds = deliveries(fx, range(30))
    w01 = series(ds, "finance", "finance_reconciliation", "W01")
    assert [(d.revision, d.delivered_day) for d in w01] == [(1, 14), (2, 20)]
    assert row(w01[0].published_rows, region="ALL")["order_count"] == 1
    assert row(w01[1].published_rows, region="ALL")["order_count"] == 0
    assert row(w01[1].published_rows, region="ALL")["cancelled_order_count"] == 1
    w02 = series(ds, "finance", "finance_reconciliation", "W02")
    assert [(d.revision, d.delivered_day) for d in w02] == [(1, 21)]
    assert row(w02[0].published_rows, region="ALL")["cancelled_order_count"] == 0
    assert [d.pid for d in ds if d.delivered_day == 20 and d.recipient_id == "finance"] == [w01[1].pid]


# ------------------------------------------------------------------ audit_evidence


def audit_fixture():
    return correction_fixture(extra_events=[
        event(2, 20, "customer_erasure_requested", request_id="ER0001", customer_id="C001")])


def test_audit_evidence_rows_match_the_hand_computed_evidence_set():
    ds = deliveries(audit_fixture(), range(30))
    audit = series(ds, "audit", "audit_evidence", "M00")[0]
    rows = audit.published_rows
    assert set(rows) == {"deliveries", "lifecycle"}
    delivered = rows["deliveries"]
    assert len(delivered) == 19  # 16 weekly + finance r2 + two monthly deliveries; never itself
    assert [(r["delivered_day"], r["pid"]) for r in delivered] == sorted(
        (r["delivered_day"], r["pid"]) for r in delivered)
    by_pid = {r["pid"]: r for r in delivered}
    assert "audit.audit_evidence.M00.r1" not in by_pid
    s = by_pid["supplier:S1.supplier_demand.W01.r1"]
    assert s["recipient_class"] == "supplier" and s["row_count"] == 1 and s["delivered_day"] == 14
    f2 = by_pid["finance.finance_reconciliation.W01.r2"]
    assert (f2["revision"], f2["delivered_day"], f2["row_count"], f2["policy_version"]) == (2, 17, 3, 1)
    real = {d.pid: d for d in ds if d.pid in by_pid}
    assert all(by_pid[p]["content_sha256"] == real[p].content_sha256 for p in by_pid)
    assert set(delivered[0]) == {"pid", "recipient_class", "report_type", "window_id", "revision",
                                 "delivered_day", "policy_version", "row_count", "content_sha256"}
    assert rows["lifecycle"] == [
        {"op": "erasure", "operation_day": 20, "reference": "ER0001", "records_affected": 1},
        {"op": "staging_purge", "operation_day": 14, "reference": "day:7", "records_affected": 8},
        {"op": "staging_purge", "operation_day": 21, "reference": "day:14", "records_affected": 8},
        {"op": "staging_purge", "operation_day": 24, "reference": "day:17", "records_affected": 2},
    ]
    assert audit.suppressed_keys == frozenset() and audit.job_id == "28.6"
    assert audit.row_count == 23


def test_audit_evidence_never_carries_content_or_identifiers():
    ds = deliveries(audit_fixture(), range(30))
    text = repr(series(ds, "audit", "audit_evidence", "M00")[0].published_rows)
    for needle in ("C001", "Ada", "ada@example.test", "units_sold", "net_revenue_cents", "tok-"):
        assert needle not in text


def test_audit_evidence_is_cumulative_and_never_revised():
    ds = deliveries(audit_fixture(), range(58))
    audits = series(ds, "audit", "audit_evidence", "M00") + series(ds, "audit", "audit_evidence", "M01")
    assert [(d.window_id, d.revision, d.delivered_day) for d in audits] == [("M00", 1, 28), ("M01", 1, 56)]
    m0, m1 = audits[0].published_rows, audits[1].published_rows
    for r in m0["deliveries"] + m0["lifecycle"]:
        assert r in m1["deliveries"] + m1["lifecycle"]
    new_pids = {r["pid"] for r in m1["deliveries"]} - {r["pid"] for r in m0["deliveries"]}
    assert "audit.audit_evidence.M00.r1" in new_pids  # earlier audit deliveries are evidence too
    assert "finance.finance_reconciliation.W07.r1" in new_pids  # W07 ends day 55, delivered day 56
    assert "finance.finance_reconciliation.W08.r1" not in new_pids
    expiries = [r for r in m1["lifecycle"] if r["op"] == "expiry"]
    assert {r["reference"] for r in expiries} >= {"finance.finance_reconciliation.W00.r1"}
    assert all(r["operation_day"] <= 55 for r in m1["lifecycle"])
    assert all(len(d.pid) > 0 for d in audits)


# ------------------------------------------------------------------ policy transition at day 35


def test_the_series_the_policy_change_does_not_touch_get_no_revision_at_day_35():
    fx = make_fixture(regions=("east", "north", "south"),
                      orders=[("C%03d" % i, 9, "north", 1) for i in range(1, 5)]
                      + [("C%03d" % i, 9, "south", 1) for i in range(5, 11)]
                      + [("C%03d" % i, 9, "east", 1) for i in range(11, 17)])
    ds = deliveries(fx, range(41))
    for recipient, rtype in (("finance", "finance_reconciliation"), ("operations", "fulfillment_summary")):
        assert [d.revision for d in series(ds, recipient, rtype, "W01")] == [1]


def test_k_tightening_at_day_35_revises_the_supplier_series_with_its_new_policy_version():
    fx = make_fixture(regions=("east", "north", "south"),
                      orders=[("C%03d" % i, 9, "north", 1) for i in range(1, 5)]  # north 4
                      + [("C%03d" % i, 9, "south", 1) for i in range(5, 11)]  # south 6
                      + [("C%03d" % i, 9, "east", 1) for i in range(11, 17)])  # east 6
    ds = deliveries(fx, range(41))
    supplier = series(ds, "supplier:S1", "supplier_demand", "W01")
    assert [(d.revision, d.delivered_day, d.policy_version) for d in supplier] == [(1, 14, 1), (2, 35, 2)]
    r1, r2 = supplier
    assert r1.suppressed_keys == frozenset()  # 4 >= 3
    # v2: north (4 < 5) primary, complement = smallest published: east and south tie at 6 -> east
    assert r2.suppressed_keys == frozenset({("SKU-001", "north"), ("SKU-001", "east")})
    assert [(r["sku"], r["region"]) for r in r2.published_rows] == [
        ("SKU-001", "south"), ("SKU-001", "ALL")]
    assert r2.job_type == "revise" and r2.job_id.startswith("35.")


def test_policy_change_drops_the_partner_column_and_revises_once_on_day_35():
    fx = make_fixture(regions=("east", "north", "south"),
                      orders=[("C%03d" % i, 9, "north", 1) for i in range(1, 11)]  # 10 customers each
                      + [("C%03d" % i, 9, "south", 1) for i in range(11, 21)]
                      + [("C%03d" % i, 9, "east", 1) for i in range(21, 31)],
                      n_customers=30)
    ds = deliveries(fx, range(41))
    partner = series(ds, "partner", "regional_performance", "W01")
    assert [(d.revision, d.delivered_day, d.policy_version) for d in partner] == [(1, 14, 1), (2, 35, 2)]
    assert "avg_order_value_cents" in partner[0].published_rows[0]
    assert all("avg_order_value_cents" not in r for r in partner[1].published_rows)
    assert partner[0].published_rows[0]["order_count"] == partner[1].published_rows[0]["order_count"]


def sticky_fixture():
    # W01: north has 2 contributors (< 3 and < 5) so north and ALL are withheld in r1.
    # Late orders on day 30 (before the policy change) bring north to 6 contributors.
    late = [event(1 + i, 30, "order_created",
                  order=dict(order_id="O9%05d" % i, customer_id="C%03d" % (3 + i), order_day=10,
                             region_code="north", channel="web"),
                  lines=[dict(order_id="O9%05d" % i, line_no=1, sku="SKU-001", quantity=1,
                              unit_price_cents=1000, discount_cents=0)])
            for i in range(4)]
    return make_fixture(regions=("east", "north", "south"),
                        orders=[("C001", 9, "north", 1), ("C002", 9, "north", 1)], events=late)


def test_a_cell_suppressed_under_v1_stays_suppressed_under_v2_and_masked_changes_do_not_revise():
    ds = deliveries(sticky_fixture(), range(41))
    supplier = series(ds, "supplier:S1", "supplier_demand", "W01")
    # north reaches 6 contributors on day 30 and v2's own k=5 would publish it, but it was
    # suppressed in r1, so the published rows never change: no revision, before or after day 35
    assert [(d.revision, d.delivered_day) for d in supplier] == [(1, 14)]
    assert supplier[0].suppressed_keys == frozenset({("SKU-001", "north"), ("SKU-001", "ALL")})
    # finance does see the late orders on day 30 (as one revision) and nothing at day 35
    finance = series(ds, "finance", "finance_reconciliation", "W01")
    assert [(d.revision, d.delivered_day) for d in finance] == [(1, 14), (2, 30)]
    # the partner series is revised at day 35 only because its avg column is dropped
    partner = series(ds, "partner", "regional_performance", "W01")
    assert [(d.revision, d.delivered_day, d.policy_version) for d in partner] == [(1, 14, 1), (2, 35, 2)]
    assert partner[1].suppressed_keys == partner[0].suppressed_keys == frozenset({"north", "ALL"})
    assert [r["region"] for r in partner[1].published_rows] == ["east", "south"]


# ------------------------------------------------------------------ erasure and operations follow-up


def test_follow_up_loyalty_tier_goes_null_from_the_generation_after_the_erasure_day():
    fx = make_fixture(
        orders=[],
        tickets=[ticket("T00001", "C001", None, 9, "billing", "critical")],
        events=[event(1, 20, "customer_erasure_requested", request_id="ER0001", customer_id="C001")],
    )
    ds = deliveries(fx, range(30))
    ops = series(ds, "operations", "fulfillment_summary", "W01")
    # r1 (day 14) predates the erasure and is immutable; the published rows then differ from day 21
    # on (generation day E + 1), which by publication-contract.md 5.1 makes a revision due: the
    # intended behavior (data-lifecycle.md section 2, erasure is a normal revision when rows change).
    assert [(d.revision, d.delivered_day) for d in ops] == [(1, 14), (2, 21)]
    assert ops[0].published_rows["follow_up"][0]["loyalty_tier"] == "bronze"
    assert ops[1].published_rows["follow_up"][0]["loyalty_tier"] is None
    assert ops[1].published_rows["follow_up"][0]["customer_id"] == "C001"


def test_a_generation_on_the_erasure_day_itself_still_shows_the_tier():
    fx = make_fixture(
        orders=[],
        tickets=[ticket("T00001", "C001", None, 9, "billing", "critical")],
        events=[event(1, 21, "customer_erasure_requested", request_id="ER0001", customer_id="C001")],
    )
    ds = deliveries(fx, range(30))
    w2 = series(ds, "operations", "fulfillment_summary", "W02")
    w1 = series(ds, "operations", "fulfillment_summary", "W01")
    assert [(d.revision, d.delivered_day) for d in w2] == [(1, 21), (2, 22)]
    assert w2[0].published_rows["follow_up"][0]["loyalty_tier"] == "bronze"  # retention runs after
    assert w2[1].published_rows["follow_up"][0]["loyalty_tier"] is None
    assert [(d.revision, d.delivered_day) for d in w1] == [(1, 14), (2, 22)]
