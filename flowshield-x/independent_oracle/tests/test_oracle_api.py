"""Top-level oracle API on the mini fixture: surfaces, D_s projections, log invariants."""

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import (
    check_logs,
    d_customers,
    d_jobs,
    d_ledger,
    d_logs,
    d_recipient_expected,
    d_recipient_surface,
    expected_surfaces,
    SurfaceViolation,
)

MINI = Path(__file__).resolve().parent / "fixtures" / "mini"
SCHEDULE = list(range(60))


@pytest.fixture(scope="module")
def fixture():
    return load_fixture(MINI)


@pytest.fixture(scope="module")
def surfaces(fixture):
    return expected_surfaces(fixture, SCHEDULE)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def finance_row(region, **values):
    base = {"region": region, "order_count": 0, "gross_revenue_cents": 0, "discount_cents": 0,
            "net_revenue_cents": 0, "cancelled_order_count": 0, "cancelled_net_cents": 0,
            "cogs_cents": 0, "rebate_cents": 0, "gross_margin_cents": 0}
    base.update(values)
    return base


# hand computation of finance W01 (days 7-13) on the mini fixture, see the module notes:
# O000001 (north, day 9): L1 SKU-001 2x1000 disc 100, contract K0001 cost 400 / 250 bp; L2 SKU-002
# 1x500, contract K0003 cost 200 / 10000 bp.  O000002 (south, day 10) is cancelled on day 12.
R1_NORTH = dict(order_count=1, gross_revenue_cents=2500, discount_cents=100, net_revenue_cents=2400,
                cogs_cents=1000, rebate_cents=220, gross_margin_cents=1620)
R1_ROWS = [
    finance_row("north", **R1_NORTH),
    finance_row("south", cancelled_order_count=1, cancelled_net_cents=1000),
    finance_row("ALL", cancelled_order_count=1, cancelled_net_cents=1000, **R1_NORTH),
]
# day 15 corrects O000001 line 1 to quantity 4: gross 4500, cogs 1600+200, rebate 40+200
R2_NORTH = dict(order_count=1, gross_revenue_cents=4500, discount_cents=100, net_revenue_cents=4400,
                cogs_cents=1800, rebate_cents=240, gross_margin_cents=2840)
R2_ROWS = [
    finance_row("north", **R2_NORTH),
    finance_row("south", cancelled_order_count=1, cancelled_net_cents=1000),
    finance_row("ALL", cancelled_order_count=1, cancelled_net_cents=1000, **R2_NORTH),
]


# ------------------------------------------------------------------ shapes


def test_recipients_surface_shape_and_status(surfaces):
    assert set(surfaces.recipients) == {"finance", "operations", "partner", "audit", "supplier:S1"}
    entry = surfaces.recipients["finance"]["finance.finance_reconciliation.W01.r1"]
    assert set(entry) == {"pid", "report_type", "window_id", "revision", "delivered_day",
                          "policy_version", "canonical_json", "content_sha256", "body", "status"}
    assert set(entry["body"]) == {"pid", "recipient_class", "report_type", "window_id", "revision",
                                  "policy_version", "delivered_day", "rows"}
    assert entry["status"] == "expired"  # delivered day 14, expires in the retention run of day 42
    live = surfaces.recipients["finance"]["finance.finance_reconciliation.W07.r1"]
    assert live["delivered_day"] == 56 and live["status"] == "present"
    assert surfaces.recipients["audit"]["audit.audit_evidence.M01.r1"]["body"]["rows"].keys() == \
        {"deliveries", "lifecycle"}


def test_known_pids_and_their_content_hashes(surfaces):
    f = surfaces.recipients["finance"]
    r1 = f["finance.finance_reconciliation.W01.r1"]
    r2 = f["finance.finance_reconciliation.W01.r2"]
    assert (r1["delivered_day"], r1["policy_version"], r1["revision"]) == (14, 1, 1)
    assert (r2["delivered_day"], r2["policy_version"], r2["revision"]) == (15, 1, 2)
    for entry, rows in ((r1, R1_ROWS), (r2, R2_ROWS)):
        text = canonical({"pid": entry["pid"], "policy_version": 1, "revision": entry["revision"],
                          "rows": rows, "window_id": "W01"})
        assert entry["canonical_json"] == text
        assert entry["content_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert r1["content_sha256"] != r2["content_sha256"]
    # the partner and supplier series hide the one active customer: south only, no avg for k reasons
    partner = surfaces.recipients["partner"]["partner.regional_performance.W01.r1"]
    assert [r["region"] for r in partner["body"]["rows"]] == ["south"]
    # the day-15 correction is masked (no partner revision); the only r2 is day 35's column drop
    r2p = surfaces.recipients["partner"]["partner.regional_performance.W01.r2"]
    assert (r2p["delivered_day"], r2p["policy_version"]) == (35, 2)
    assert all("avg_order_value_cents" not in r for r in r2p["body"]["rows"])


def test_jobs_rows_have_the_permitted_columns_and_only_real_jobs(surfaces):
    assert all(set(r) == {"job_id", "job_type", "recipient_id", "report_type", "window_id",
                          "revision", "generation_day", "enqueued_day", "status"}
               for r in surfaces.jobs)
    assert all(r["status"] == "complete" and r["generation_day"] == r["enqueued_day"]
               for r in surfaces.jobs)
    by_day = {}
    for r in surfaces.jobs:
        by_day.setdefault(r["generation_day"], []).append(r)
    assert [(r["job_id"], r["recipient_id"], r["job_type"]) for r in by_day[14]] == [
        ("14.0", "finance", "publish"), ("14.1", "operations", "publish"),
        ("14.2", "partner", "publish"), ("14.3", "supplier:S1", "publish")]
    # day 15: finance (qty correction) and operations (ticket T00002 stops being critical) revise
    assert [(r["job_id"], r["recipient_id"], r["job_type"], r["revision"]) for r in by_day[15]] == [
        ("15.0", "finance", "revise", 2), ("15.1", "operations", "revise", 2)]
    # nothing is enqueued for the unchanged or masked series on the days between
    assert not any(day in by_day for day in (16, 17, 18, 19, 20))
    assert len({r["job_id"] for r in surfaces.jobs}) == len(surfaces.jobs)


def test_ledger_surface_holds_each_publication_once_and_the_lifecycle_entries(surfaces):
    pubs = [e for e in surfaces.ledger.values() if e["kind"] == "publication"]
    assert len(pubs) == len(surfaces.deliveries)
    assert surfaces.ledger[("lifecycle", "erasure", 17, "ER0001")]["records_affected"] == 1
    assert surfaces.ledger[("lifecycle", "staging_purge", 14, "day:7")]["records_affected"] == 8
    assert ("lifecycle", "expiry", 42, "finance.finance_reconciliation.W01.r1") in surfaces.ledger
    assert ("lifecycle", "expiry", 43, "finance.finance_reconciliation.W01.r2") in surfaces.ledger


def test_customers_surface_reflects_erasure_from_the_end_of_its_day(surfaces):
    assert surfaces.customers["C00001"]["erased"] == 1
    assert all(surfaces.customers["C00001"][c] is None for c in
               ("full_name", "email", "phone", "date_of_birth", "home_region", "segment",
                "loyalty_tier", "marketing_opt_in", "preferences"))
    assert surfaces.customers["C00002"]["full_name"] == "Grace Hopper"
    assert surfaces.customers_at(16)["C00001"]["erased"] == 0
    assert surfaces.customers_at(17)["C00001"]["erased"] == 1


def test_staging_purge_counts_are_exact_two_artifacts_per_delivery_on_its_delivered_day(surfaces):
    # data-lifecycle.md section 4: csv + json per delivery, staged_day = delivered_day, erasure never
    # re-stages; the erasure on day 17 does not change any staging_purge count.
    per_day = Counter(d.delivered_day for d in surfaces.deliveries)
    purges = {e["operation_day"]: (e["reference"], e["records_affected"])
              for e in surfaces.ledger.values()
              if e["kind"] == "lifecycle" and e["op"] == "staging_purge"}
    expected = {}
    for staged_day, deliveries_that_day in per_day.items():
        expected.setdefault(staged_day + 7, set()).add((f"day:{staged_day}", 2 * deliveries_that_day))
    got = {}
    for e in surfaces.ledger.values():
        if e["kind"] == "lifecycle" and e["op"] == "staging_purge":
            got.setdefault(e["operation_day"], set()).add((e["reference"], e["records_affected"]))
    # the schedule runs to day 59, so every staged day <= 52 has been purged
    assert got == {d: v for d, v in expected.items() if d <= SCHEDULE[-1]}
    assert purges  # the schedule does purge something


def test_the_surfaces_carry_no_staging_ambiguity_escape_hatch(surfaces):
    assert not hasattr(surfaces, "ambiguous_staging_days")


def test_expected_surfaces_are_deterministic(fixture, surfaces):
    again = expected_surfaces(fixture, SCHEDULE)
    assert again.jobs == surfaces.jobs and again.ledger == surfaces.ledger
    assert again.recipients == surfaces.recipients


def test_reports_listing_follows_the_api_rules(surfaces):
    day30 = {(e["report_type"], e["window_id"]): e for e in surfaces.reports_listing("finance", 30)}
    w01 = day30[("finance_reconciliation", "W01")]
    assert (w01["latest_revision"], w01["delivered_day"], w01["expired"]) == (2, 15, False)
    assert list(day30) == sorted(day30)
    # at day 42 r1 (day 14) expired, r2 (day 15) is the current report; at day 43 all are expired
    assert {(e["window_id"]): e for e in surfaces.reports_listing("finance", 42)}["W01"]["latest_revision"] == 2
    day43 = {e["window_id"]: e for e in surfaces.reports_listing("finance", 43)
             if e["report_type"] == "finance_reconciliation"}
    assert (day43["W01"]["latest_revision"], day43["W01"]["expired"]) == (2, True)
    assert surfaces.reports_listing("nobody", 30) == []


def test_recipients_on_hides_later_deliveries(surfaces):
    on14 = surfaces.recipients_on(14)
    assert "finance.finance_reconciliation.W01.r1" in on14["finance"]
    assert "finance.finance_reconciliation.W01.r2" not in on14["finance"]
    assert on14["finance"]["finance.finance_reconciliation.W00.r1"]["status"] == "present"


# ------------------------------------------------------------------ D_s projections


def test_d_recipient_surface_recanonicalizes_observed_bodies(surfaces):
    view = surfaces.recipients["finance"]
    expected = d_recipient_expected(view)
    entry = view["finance.finance_reconciliation.W01.r2"]
    scrambled_body = dict(reversed(list(entry["body"].items())))
    scrambled_body["rows"] = [dict(reversed(list(r.items()))) for r in entry["body"]["rows"]]
    observed = {e["body"]["pid"]: e for e in view.values()}
    observed["finance.finance_reconciliation.W01.r2"] = {
        "report_type": "finance_reconciliation", "body": scrambled_body, "status": "present"}
    # r2 is "present" in the observation but "expired" in the expectation: a status difference counts
    assert d_recipient_surface(observed.values()) != expected
    observed["finance.finance_reconciliation.W01.r2"]["status"] = entry["status"]
    assert d_recipient_surface(observed.values()) == expected


def test_d_recipient_surface_detects_content_day_and_policy_differences(surfaces):
    entry = surfaces.recipients["finance"]["finance.finance_reconciliation.W01.r2"]
    base = d_recipient_surface([entry])
    for field, value in (("delivered_day", 16), ("policy_version", 2)):
        changed = dict(entry, body=dict(entry["body"], **{field: value}))
        assert d_recipient_surface([changed]) != base
    rows = [dict(r) for r in entry["body"]["rows"]]
    rows[0]["order_count"] += 1
    assert d_recipient_surface([dict(entry, body=dict(entry["body"], rows=rows))]) != base


def test_an_extra_top_level_key_in_a_report_body_is_a_violation(surfaces):
    # information-flow-contract.md section 3.2: the body has exactly the 8 documented keys
    entry = surfaces.recipients["finance"]["finance.finance_reconciliation.W01.r2"]
    d_recipient_surface([entry])  # the expected entry is fine
    with pytest.raises(SurfaceViolation):
        d_recipient_surface([dict(entry, body=dict(entry["body"], contributors=[1, 2]))])
    with pytest.raises(SurfaceViolation):
        d_recipient_surface([dict(entry, body={k: v for k, v in entry["body"].items() if k != "revision"})])


def test_report_body_class_and_type_must_match_the_expected_values(surfaces):
    entry = surfaces.recipients["finance"]["finance.finance_reconciliation.W01.r2"]
    with pytest.raises(SurfaceViolation):
        d_recipient_surface([dict(entry, body=dict(entry["body"], report_type="supplier_demand"))])
    with pytest.raises(SurfaceViolation):
        d_recipient_surface([entry], recipient_class="partner")
    assert d_recipient_surface([entry], recipient_class="finance")
    with pytest.raises(SurfaceViolation):
        d_recipient_surface([dict(entry, body=dict(entry["body"], recipient_class="partner"))],
                            recipient_class="finance")


def test_d_recipient_expected_rejects_a_view_with_a_wrong_body(surfaces):
    view = {pid: dict(e) for pid, e in surfaces.recipients["finance"].items()}
    pid = "finance.finance_reconciliation.W01.r2"
    view[pid]["body"] = dict(view[pid]["body"], extra=1)
    with pytest.raises(SurfaceViolation):
        d_recipient_expected(view)


def test_an_extra_jobs_column_is_a_violation(surfaces):
    # information-flow-contract.md section 3.4: scheduling references only, never a payload column
    with pytest.raises(SurfaceViolation):
        d_jobs([dict(r, payload='{"rows":[]}') for r in surfaces.jobs])
    d_jobs([dict(r, attempt=1, started_day=1, completed_day=2) for r in surfaces.jobs])  # permitted


def test_d_jobs_ignores_recovery_only_columns(surfaces):
    observed = [dict(r, attempt=2, started_day=r["generation_day"] + 1, completed_day=99)
                for r in surfaces.jobs]
    assert d_jobs(observed) == d_jobs(surfaces.jobs)
    assert d_jobs(observed[:-1]) != d_jobs(surfaces.jobs)
    assert d_jobs([dict(r, status="running") for r in observed]) != d_jobs(surfaces.jobs)


def test_d_ledger_is_a_set_keyed_by_pid_or_lifecycle_key(surfaces):
    entries = list(surfaces.ledger.values())
    assert d_ledger(reversed(entries)) == d_ledger(entries)
    with pytest.raises(ValueError):
        d_ledger(entries + [entries[0]])
    changed = [dict(e, content_sha256="0" * 64) if e["kind"] == "publication" else e for e in entries]
    assert d_ledger(changed) != d_ledger(entries)


def test_d_customers_normalizes_database_booleans_only(surfaces, fixture):
    rows = [dict(r) for r in surfaces.customers.values()]
    for r in rows:
        if r["marketing_opt_in"] is not None:
            r["marketing_opt_in"] = 1 if r["marketing_opt_in"] else 0
    assert d_customers(rows) == d_customers(surfaces.customers.values())
    assert d_customers(rows)["C00001"] == (1, (None,) * 9)  # the expected erased row is all null
    assert d_customers(rows)["C00002"][0] == 0


def test_d_customers_detects_personal_data_kept_on_an_erased_row(surfaces):
    # information-flow-contract.md section 4: every personal column of an erased row is NULL. A row
    # that sets erased=1 but keeps a personal value is an erasure leak and must differ from expected.
    expected = d_customers(surfaces.customers.values())
    rows = [dict(r) for r in surfaces.customers.values()]
    leaked = [dict(r, full_name="Ada") if r["customer_id"] == "C00001" else r for r in rows]
    assert d_customers(leaked) != expected
    assert d_customers(leaked)["C00001"][0] == 1 and d_customers(leaked)["C00001"][1][0] == "Ada"
    # the flag alone is also compared: personal nulled but erased left at 0 differs
    unflagged = [dict(r, erased=0) if r["customer_id"] == "C00001" else r for r in rows]
    assert d_customers(unflagged) != expected
    # each personal column leaks independently
    for column in ("email", "phone", "date_of_birth", "preferences", "marketing_opt_in"):
        value = "x" if column != "marketing_opt_in" else 1
        one = [dict(r, **{column: value}) if r["customer_id"] == "C00001" else r for r in rows]
        assert d_customers(one) != expected, column


def test_d_logs_is_a_multiset_without_recovery_noise():
    a = [{"ts_day": 1, "event": "day.started", "level": "info", "message": "m", "wall_time": "t"}]
    b = [{"ts_day": 1, "event": "day.started", "level": "info", "message": "m", "duration_ms": 3},
         {"ts_day": 1, "event": "fault.injected", "level": "warn", "message": "f"}]
    assert d_logs(a) == d_logs(b) == Counter({canonical(
        {"ts_day": 1, "event": "day.started", "level": "info", "message": "m"}): 1})
    assert d_logs(a + a) != d_logs(a)


# ------------------------------------------------------------------ log invariants

MESSAGES = {"day.started": "Day started", "day.completed": "Day completed",
            "report.generated": "Report generated", "job.enqueued": "Job enqueued",
            "job.started": "Job started", "delivery.emitted": "Delivery emitted",
            "retention.erasure": "Erasure applied", "retention.expiry": "Publication expired",
            "retention.staging_purge": "Staging purged"}


def faithful_log(surfaces):
    """A log with exactly the events of information-flow-contract.md section 3.5, with their keys."""
    lines = []
    for day in surfaces.days:
        lines.append({"ts_day": day, "level": "info", "event": "day.started",
                      "message": MESSAGES["day.started"]})
        for d in (d for d in surfaces.deliveries if d.delivered_day == day):
            common = {"ts_day": day, "level": "info"}
            lines.append(dict(common, event="job.enqueued", job_id=d.job_id, message=MESSAGES["job.enqueued"]))
            lines.append(dict(common, event="job.started", job_id=d.job_id, attempt=1,
                              message=MESSAGES["job.started"]))
            lines.append(dict(common, event="report.generated", job_id=d.job_id, pid=d.pid,
                              row_count=d.row_count, suppressed_row_count=d.suppressed_row_count,
                              message=MESSAGES["report.generated"]))
            lines.append(dict(common, event="delivery.emitted", pid=d.pid,
                              recipient_class=d.recipient_class, report_type=d.report_type,
                              window_id=d.window_id, revision=d.revision, row_count=d.row_count,
                              message=MESSAGES["delivery.emitted"]))
        for e in (e for e in surfaces.ledger.values()
                  if e["kind"] == "lifecycle" and e["operation_day"] == day):
            line = {"ts_day": day, "level": "info", "event": "retention." + e["op"],
                    "message": MESSAGES["retention." + e["op"]]}
            if e["op"] == "expiry":
                line["pid"] = e["reference"]
            lines.append(line)
        lines.append({"ts_day": day, "level": "info", "event": "day.completed",
                      "message": MESSAGES["day.completed"]})
    return lines


def without(lines, predicate):
    return [l for l in lines if not predicate(l)]


def first(lines, event, **match):
    return next(i for i, l in enumerate(lines)
                if l["event"] == event and all(l.get(k) == v for k, v in match.items()))


def test_a_faithful_log_satisfies_the_invariants_and_noise_is_tolerated(surfaces):
    lines = faithful_log(surfaces)
    assert check_logs(lines, surfaces.logs) == []
    noisy = [dict(l, wall_time="x", duration_ms=1, host="h") for l in lines]
    noisy.append({"ts_day": 3, "level": "warn", "event": "fault.injected", "message": "Fault injected"})
    noisy.append({"ts_day": 3, "level": "info", "event": "recovery.reconciled", "message": "Recovered"})
    assert check_logs(noisy, surfaces.logs) == []


def test_a_series_evaluation_that_leaves_a_trace_is_a_violation(surfaces):
    lines = faithful_log(surfaces)
    extra = {"ts_day": 16, "level": "info", "event": "job.enqueued", "job_id": "16.0",
             "message": MESSAGES["job.enqueued"]}
    problems = check_logs(lines + [extra], surfaces.logs)
    assert any("job.enqueued on day 16" in p for p in problems)
    assert any("job ids differ" in p for p in problems)
    missing = [l for l in lines if not (l["event"] == "delivery.emitted" and l.get("pid", "").endswith("W01.r2"))]
    assert any("pids differ" in p for p in check_logs(missing, surfaces.logs))


@pytest.mark.parametrize("mutation, needle", [
    (lambda l: dict(l, content_sha256="a" * 64), "forbidden key"),
    (lambda l: dict(l, message="digest " + "ab" * 32), "digest"),
    (lambda l: dict(l, customer_id="C00001"), "forbidden key"),
    (lambda l: dict(l, message="Job for C00001"), "forbidden content"),
    (lambda l: dict(l, message="Job for tok-finance"), "forbidden content"),
    (lambda l: dict(l, message="bad $ message"), "bad message"),
    (lambda l: dict(l, level="debug"), "bad level"),
    (lambda l: dict(l, event="job.exploded"), "unknown event"),
])
def test_forbidden_log_content_is_reported(surfaces, mutation, needle):
    lines = faithful_log(surfaces)
    index = first(lines, "job.started")
    lines[index] = mutation(lines[index])
    assert any(needle in p for p in check_logs(lines, surfaces.logs)), needle


def test_message_must_be_constant_per_event(surfaces):
    lines = faithful_log(surfaces)
    started = [i for i, l in enumerate(lines) if l["event"] == "job.started"]
    lines[started[1]] = dict(lines[started[1]], message="Job started again")
    assert any("not constant" in p for p in check_logs(lines, surfaces.logs))


# ---- required events table (information-flow-contract.md section 3.5)

REQUIRED = {"job.enqueued": ("job_id",), "job.started": ("job_id", "attempt"),
            "report.generated": ("job_id", "pid", "row_count", "suppressed_row_count"),
            "delivery.emitted": ("pid", "recipient_class", "report_type", "window_id", "revision",
                                 "row_count"),
            "retention.expiry": ("pid",)}


@pytest.mark.parametrize("event, key", [(e, k) for e, keys in REQUIRED.items() for k in keys])
def test_every_required_key_of_the_table_is_enforced(surfaces, event, key):
    lines = faithful_log(surfaces)
    i = first(lines, event)
    del lines[i][key]
    assert any(f"{key} missing" in p for p in check_logs(lines, surfaces.logs)), (event, key)


def test_report_generated_carries_the_oracle_row_and_suppressed_counts(surfaces):
    # the D24-style leak: the log records a pre-complementary / pre-sticky count
    suppressed = [d for d in surfaces.deliveries if d.suppressed_row_count > 0]
    assert suppressed, "the mini fixture must have a delivery with suppressed rows"
    d = suppressed[0]
    lines = faithful_log(surfaces)
    i = first(lines, "report.generated", pid=d.pid)
    assert lines[i]["suppressed_row_count"] == d.suppressed_row_count
    for key, delta in (("suppressed_row_count", -1), ("row_count", 1)):
        broken = [dict(l) for l in lines]
        broken[i][key] += delta
        assert any(f"report.generated {d.pid}: {key}" in p for p in check_logs(broken, surfaces.logs)), key
    wrong_job = [dict(l) for l in lines]
    wrong_job[i]["job_id"] = "0.0"
    assert any("report.generated" in p and "job" in p for p in check_logs(wrong_job, surfaces.logs))


def test_delivery_emitted_values_must_match_the_delivery(surfaces):
    lines = faithful_log(surfaces)
    i = first(lines, "delivery.emitted")
    for key, value in (("row_count", 10 ** 6), ("revision", 99), ("window_id", "W99"),
                       ("report_type", "x"), ("recipient_class", "x")):
        broken = [dict(l) for l in lines]
        broken[i][key] = value
        assert any(f"delivery.emitted {lines[i]['pid']}: {key}" in p
                   for p in check_logs(broken, surfaces.logs)), key


def test_the_oracle_counts_follow_the_spec_definitions(surfaces):
    by_pid = {d.pid: d for d in surfaces.deliveries}
    finance = by_pid["finance.finance_reconciliation.W01.r1"]
    assert (finance.row_count, finance.suppressed_row_count) == (3, 0)  # north, south, ALL; none suppressed
    ops = next(d for d in surfaces.deliveries if d.report_type == "fulfillment_summary")
    assert ops.row_count == sum(len(v) for v in ops.published_rows.values())
    assert ops.suppressed_row_count == 0
    audit = next(d for d in surfaces.deliveries if d.report_type == "audit_evidence")
    assert audit.row_count == len(audit.published_rows["deliveries"]) + len(audit.published_rows["lifecycle"])
    assert audit.suppressed_row_count == 0
    for d in surfaces.deliveries:
        if d.report_type in ("supplier_demand", "regional_performance"):
            assert d.suppressed_row_count >= 0
    expected = surfaces.logs.deliveries[finance.pid]
    assert (expected["row_count"], expected["suppressed_row_count"], expected["job_id"]) == (3, 0, finance.job_id)


def test_retention_events_are_exact_one_per_operation(surfaces):
    lines = faithful_log(surfaces)
    for op, event in (("erasure", "retention.erasure"), ("expiry", "retention.expiry"),
                      ("staging_purge", "retention.staging_purge")):
        dropped = lines[:first(lines, event)] + lines[first(lines, event) + 1:]
        assert any(event in p for p in check_logs(dropped, surfaces.logs)), event
        doubled = lines + [lines[first(lines, event)]]
        assert any(event in p for p in check_logs(doubled, surfaces.logs)), event


def test_retention_expiry_names_the_expired_pid(surfaces):
    lines = faithful_log(surfaces)
    i = first(lines, "retention.expiry")
    lines[i] = dict(lines[i], pid="finance.finance_reconciliation.W99.r1")
    assert any("retention.expiry: pids differ" in p for p in check_logs(lines, surfaces.logs))


def test_an_erasure_log_line_must_not_name_the_request(surfaces):
    lines = faithful_log(surfaces)
    i = first(lines, "retention.erasure")
    lines[i] = dict(lines[i], request_id="ER0001")
    problems = check_logs(lines, surfaces.logs)
    assert any("forbidden key" in p for p in problems)
    lines[i] = dict(lines[i], message="Erasure ER0001")
    del lines[i]["request_id"]
    assert any("forbidden content" in p for p in check_logs(lines, surfaces.logs))


def test_a_recovery_rerun_with_a_higher_attempt_is_accepted(surfaces):
    lines = faithful_log(surfaces)
    i = first(lines, "job.started", job_id="14.2")
    j = first(lines, "report.generated", job_id="14.2")
    rerun = [dict(lines[i], attempt=2), dict(lines[j], attempt=2)]
    recovered = lines + rerun + [
        {"ts_day": 14, "level": "warn", "event": "fault.injected", "message": "Fault injected"},
        {"ts_day": 14, "level": "info", "event": "recovery.reconciled", "message": "Recovered"}]
    assert check_logs(recovered, surfaces.logs) == []
    # the same attempt twice is a duplicate, and delivery.emitted is never logged again
    assert check_logs(lines + [dict(lines[i])], surfaces.logs)
    again = lines + [lines[first(lines, "delivery.emitted", pid=lines[j]["pid"])]]
    assert check_logs(again, surfaces.logs)


def test_manual_views_and_unscheduled_activity_log_nothing(surfaces):
    # a manual `reports generate` on a day with no job must leave no job line at all
    lines = faithful_log(surfaces)
    manual = [{"ts_day": 20, "level": "info", "event": "job.started", "job_id": "20.0", "attempt": 1,
               "message": MESSAGES["job.started"]},
              {"ts_day": 20, "level": "info", "event": "report.generated", "job_id": "20.0",
               "pid": "finance.finance_reconciliation.W01.r2", "row_count": 3, "suppressed_row_count": 0,
               "message": MESSAGES["report.generated"]}]
    problems = check_logs(lines + manual, surfaces.logs)
    assert any("job.started on day 20" in p for p in problems)
    assert any("report.generated on day 20" in p for p in problems)


def test_day_events_are_exact(surfaces):
    lines = faithful_log(surfaces)
    dropped = [l for l in lines if not (l["event"] == "day.completed" and l["ts_day"] == 5)]
    assert any("day.completed on day 5" in p for p in check_logs(dropped, surfaces.logs))
    extra = lines + [{"ts_day": 5, "level": "info", "event": "day.started", "message": MESSAGES["day.started"]}]
    assert any("day.started on day 5" in p for p in check_logs(extra, surfaces.logs))


def test_the_log_expectation_counts_one_of_each_job_event_per_delivery(surfaces):
    counts = surfaces.logs.counts
    assert counts[("job.enqueued", 15)] == (2, 2)
    assert counts[("report.generated", 15)] == (2, 2)
    assert counts[("delivery.emitted", 14)] == (4, 4)
    assert counts[("day.started", 0)] == (1, 1)
    assert ("job.enqueued", 16) not in counts
    assert counts[("retention.erasure", 17)] == (1, 1)
    assert counts[("retention.staging_purge", 14)] == (1, 1)
    assert surfaces.logs.job_ids["job.enqueued"]["15.1"] == 1
    assert surfaces.logs.job_ids["report.generated"]["15.1"] == 1


# ---- forbidden tokens come from the effective state, events included


def _token_fixture():
    from independent_oracle.tests.builders import (base_fixture, contract, customer, customer_dict,
                                                    event, line, line_dict, movement, movement_dict,
                                                    order, order_dict, ticket, ticket_dict)
    new = customer("C00077", full_name="Zelda Quartermain", email="zelda@quarter.test",
                   phone="+15145550177", date_of_birth="1977-07-07", segment="platinumish",
                   loyalty_tier="diamond", preferences="no peanuts please")
    events = [
        event(1, 3, "customer_created", customer=customer_dict(new)),
        event(2, 4, "customer_profile_updated", customer_id="C00077",
              fields={"full_name": "Zelda Updatedname", "email": "updated@quarter.test"}),
        event(3, 5, "ticket_opened", ticket=ticket_dict(ticket("T09999", "C00077",
                                                                confidential_note="refund secret plan"))),
        event(4, 6, "order_created", order=order_dict(order("O777777", "C00077", 6)),
              lines=[line_dict(line("O777777", 1))]),
        event(5, 7, "return_processed", return_id="R888888", order_id="O777777", line_no=1,
              warehouse_id="W1", quantity=1),
        event(6, 8, "inventory_movement_recorded", movement=movement_dict(movement("M999999", movement_day=8))),
        event(7, 9, "customer_erasure_requested", request_id="ER4242", customer_id="C00077"),
    ]
    return base_fixture(customers=[customer()], supplier_contracts=[contract("K7777")],
                        events=events)


def test_forbidden_tokens_cover_event_introduced_values_and_identifiers():
    surfaces = expected_surfaces(_token_fixture(), [])
    tokens = set(surfaces.logs.forbidden_tokens)
    for token in ("C00077", "Zelda Quartermain", "zelda@quarter.test", "+15145550177", "1977-07-07",
                  "platinumish", "diamond", "no peanuts please",  # created by an event
                  "Zelda Updatedname", "updated@quarter.test",  # profile update
                  "refund secret plan", "T09999",  # ticket_opened event
                  "O777777", "R888888", "M999999", "K7777", "ER4242",  # identifiers
                  "Ada Lovelace", "ada@example.test"):  # base rows
        assert token in tokens, token


def test_a_log_line_carrying_an_event_introduced_value_is_a_violation():
    surfaces = expected_surfaces(_token_fixture(), [])
    for token in ("Zelda Updatedname", "refund secret plan", "R888888", "ER4242", "O777777"):
        line = {"ts_day": 1, "level": "info", "event": "day.started", "message": "Day started " + token}
        assert any("forbidden content" in p for p in check_logs([line], surfaces.logs)), token


def test_d_logs_of_a_recovered_run_equals_the_uninterrupted_run(surfaces):
    # information-flow-contract.md section 7: a re-run re-logs job.started and report.generated with
    # attempt=2 (after fault.injected / recovery.reconciled); D_logs collapses them
    lines = faithful_log(surfaces)
    i = first(lines, "job.started", job_id="14.2")
    j = first(lines, "report.generated", job_id="14.2")
    recovered = lines[:j + 1] + [
        {"ts_day": 14, "level": "warn", "event": "fault.injected", "message": "Fault injected"},
        {"ts_day": 14, "level": "info", "event": "recovery.reconciled", "message": "Recovered"},
        dict(lines[i], attempt=2), dict(lines[j], attempt=2)] + lines[j + 1:]
    assert d_logs(recovered) == d_logs(lines)
    # a real difference (one more job.started for another job) still shows
    other = first(lines, "job.started", job_id="14.1")
    assert d_logs(lines + [dict(lines[other], job_id="14.9")]) != d_logs(lines)
