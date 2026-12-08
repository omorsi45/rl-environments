"""Lifecycle expectations: erasure, expiry, staging purge, ledger, recovery projections
(data-lifecycle.md sections 1-6, processing-contract.md section 5)."""

from types import SimpleNamespace

import pytest

from independent_oracle.analytical_model import Window, raw_tables
from independent_oracle.lifecycle_checker import (
    PERSONAL_COLUMNS,
    STAGED_EXTS,
    customers_expected,
    erasure_applications,
    expired_as_of,
    expiries,
    generation_state,
    ledger_expected,
    lifecycle_ops,
    processing_days,
    project_jobs_for_recovery,
    project_logs_for_recovery,
    staging_purges,
    stagings_of,
)
from independent_oracle.model import EffectiveState, Region, Warehouse
from independent_oracle.tests.builders import (
    base_fixture,
    contract,
    customer,
    event,
    line,
    order,
    ticket,
)


def delivery(pid, day, recipient_class="finance", report_type="finance_reconciliation",
             window_id="W00", revision=1, policy_version=1, sha="a" * 64):
    return SimpleNamespace(pid=pid, delivered_day=day, recipient_class=recipient_class,
                           recipient_id=recipient_class, report_type=report_type, window_id=window_id,
                           revision=revision, policy_version=policy_version, content_sha256=sha)


def erasure_fixture(erase_day=20, extra_events=()):
    fx = base_fixture(
        regions=[Region("north", "North")],
        warehouses=[Warehouse("W1", "north")],
    )
    fx.customers = [customer("C00001"), customer("C00002", full_name="Grace", loyalty_tier="gold")]
    fx.orders = [order("O000001", "C00001", 9)]
    fx.order_lines = [line("O000001")]
    fx.supplier_contracts = [contract()]
    fx.support_tickets = [ticket("T00001", "C00001", None, 9, "billing", "critical")]
    fx.events = [
        event(1, erase_day, "customer_erasure_requested", request_id="ER0001", customer_id="C00001"),
        *extra_events,
    ]
    return fx


# ------------------------------------------------------------------ schedule helper


def test_processing_days_keeps_ints_in_order_and_ignores_other_entries():
    assert processing_days([0, 1, 2, ("generate", "finance", "W00"), 3]) == [0, 1, 2, 3]
    assert processing_days(range(4)) == [0, 1, 2, 3]
    with pytest.raises(ValueError):
        processing_days([0, 2, 1])
    with pytest.raises(ValueError):
        processing_days([0, 1, 1])


# ------------------------------------------------------------------ erasure


def test_erasure_is_applied_at_end_of_the_event_day_and_nulls_every_personal_column():
    fx = erasure_fixture(20)
    before = customers_expected(fx, 19)
    assert before["C00001"]["erased"] == 0
    assert before["C00001"]["full_name"] == "Ada Lovelace"
    after = customers_expected(fx, 20)
    row = after["C00001"]
    assert row["erased"] == 1 and row["customer_id"] == "C00001"
    assert all(row[c] is None for c in PERSONAL_COLUMNS)
    assert set(PERSONAL_COLUMNS) == {"full_name", "email", "phone", "date_of_birth", "home_region",
                                      "segment", "loyalty_tier", "marketing_opt_in", "preferences"}
    # the other customer is untouched; no created_day column on this surface
    assert after["C00002"]["erased"] == 0 and after["C00002"]["loyalty_tier"] == "gold"
    assert "created_day" not in row


def test_profile_updates_after_erasure_are_ignored_but_before_are_nulled_anyway():
    fx = erasure_fixture(
        20,
        extra_events=[
            event(2, 25, "customer_profile_updated", customer_id="C00001", fields={"full_name": "New"}),
            event(3, 26, "customer_profile_updated", customer_id="C00002", fields={"loyalty_tier": "gold"}),
        ],
    )
    assert customers_expected(fx, 30)["C00001"]["full_name"] is None
    assert customers_expected(fx, 30)["C00002"]["loyalty_tier"] == "gold"


def test_customers_created_by_event_appear_from_their_event_day():
    fx = erasure_fixture(20, extra_events=[event(2, 22, "customer_created", customer=dict(
        customer_id="C00009", full_name="New", email="n@x.test", phone="+1", date_of_birth="2000-01-01",
        home_region="north", segment="consumer", loyalty_tier="bronze", marketing_opt_in=False,
        preferences=None, created_day=22))])
    assert "C00009" not in customers_expected(fx, 21)
    assert customers_expected(fx, 22)["C00009"]["erased"] == 0


def test_erasure_application_counts_zero_for_unknown_and_already_erased_customers():
    fx = erasure_fixture(20, extra_events=[
        event(2, 21, "customer_erasure_requested", request_id="ER0002", customer_id="C00001"),
        event(3, 22, "customer_erasure_requested", request_id="ER0003", customer_id="C99999"),
    ])
    apps = erasure_applications(fx, processing_days(range(30)))
    assert [(a.request_id, a.operation_day, a.records_affected) for a in apps] == [
        ("ER0001", 20, 1), ("ER0002", 21, 0), ("ER0003", 22, 0)]


def test_two_requests_for_one_customer_on_the_same_day_affect_one_then_zero():
    fx = erasure_fixture(20, extra_events=[
        event(2, 20, "customer_erasure_requested", request_id="ER0002", customer_id="C00001"),
    ])
    apps = erasure_applications(fx, processing_days(range(30)))
    assert [(a.request_id, a.records_affected) for a in apps] == [("ER0001", 1), ("ER0002", 0)]


def test_erasure_waits_for_the_first_processed_day_when_the_event_day_is_skipped():
    fx = erasure_fixture(20)
    days = [d for d in range(30) if d != 20]
    apps = erasure_applications(fx, days)
    assert [(a.request_day, a.operation_day) for a in apps] == [(20, 21)]
    assert customers_expected(fx, 20, days)["C00001"]["erased"] == 0
    assert customers_expected(fx, 21, days)["C00001"]["erased"] == 1


def test_request_beyond_the_schedule_is_never_applied():
    fx = erasure_fixture(50)
    assert erasure_applications(fx, processing_days(range(30))) == []


def test_erasure_keeps_every_aggregate_unchanged():
    fx = erasure_fixture(20)
    w1 = Window.week(1)
    pre = EffectiveState.at_day(erasure_fixture(60), 19)  # same data, erasure not yet requested
    post = generation_state(fx, 25, processing_days(range(30)))
    for rt in ("finance_reconciliation", "regional_performance", "supplier_demand"):
        assert raw_tables(pre, rt, w1) == raw_tables(post, rt, w1)
    # support section of the operations report is unchanged as well
    assert raw_tables(pre, "fulfillment_summary", w1)["support"] == \
        raw_tables(post, "fulfillment_summary", w1)["support"]


def test_follow_up_tier_is_null_only_for_generations_after_the_erasure_day():
    fx = erasure_fixture(20)
    days = processing_days(range(30))
    w1 = Window.week(1)

    def tier(g):
        rows = raw_tables(generation_state(fx, g, days), "fulfillment_summary", w1)["follow_up"]
        assert [r["customer_id"] for r in rows] == ["C00001"]
        return rows[0]["loyalty_tier"]

    assert tier(19) == "bronze"
    assert tier(20) == "bronze"  # a scheduled report of the erasure day runs before the retention run
    assert tier(21) is None
    assert tier(29) is None


def test_at_day_is_end_of_day_state_and_generation_state_is_the_scheduled_one():
    # A7: on the erasure day E the two differ. at_day(E) is the state AFTER day E (erasure applied);
    # a scheduled generation on E runs before that day's retention run, so generation_state(E) still
    # holds the personal data and only generation_state(E + 1) shows the erasure.
    fx = erasure_fixture(20)
    days = processing_days(range(30))
    after = EffectiveState.at_day(fx, 20)
    scheduled = generation_state(fx, 20, days)
    assert "C00001" in after.erased and after.customers["C00001"].loyalty_tier is None
    assert "C00001" not in scheduled.erased and scheduled.customers["C00001"].loyalty_tier == "bronze"
    assert "C00001" in generation_state(fx, 21, days).erased
    assert "C00001" not in EffectiveState.at_day(fx, 19).erased


# ------------------------------------------------------------------ expiry


def test_expiry_happens_exactly_28_days_after_delivery():
    ds = [delivery("p1", 10), delivery("p2", 11)]
    assert expired_as_of(ds, 37) == set()
    assert expired_as_of(ds, 38) == {"p1"}
    assert expired_as_of(ds, 39) == {"p1", "p2"}
    assert expiries(ds, 37) == set()
    assert expiries(ds, 38) == {"p1"}
    assert expiries(ds, 39) == {"p2"}
    assert expiries(ds, 40) == set()


def test_expiry_is_never_repeated_when_a_day_is_rerun():
    ds = [delivery("p1", 10)]
    assert expiries(ds, 38, previous_day=38) == set()
    assert expiries(ds, 38, previous_day=37) == {"p1"}


# ------------------------------------------------------------------ staging purge


def test_stagings_are_two_artifacts_per_delivery_on_the_delivery_day():
    assert STAGED_EXTS == ("csv", "json")
    s = stagings_of([delivery("p1", 10), delivery("p2", 10), delivery("p3", 12)])
    assert sorted(s) == [("p1", "csv", 10), ("p1", "json", 10), ("p2", "csv", 10),
                         ("p2", "json", 10), ("p3", "csv", 12), ("p3", "json", 12)]


def test_staging_purge_happens_exactly_seven_days_after_staging_grouped_per_staged_day():
    s = stagings_of([delivery("p1", 10), delivery("p2", 10), delivery("p3", 12)])
    assert staging_purges(s, 16) == {}
    assert staging_purges(s, 17) == {10: 4}
    assert staging_purges(s, 18) == {}
    assert staging_purges(s, 19) == {12: 2}
    assert staging_purges(s, 19, previous_day=19) == {}


# ------------------------------------------------------------------ lifecycle ops and ledger


def test_lifecycle_ops_for_a_small_schedule():
    fx = erasure_fixture(5)
    ds = [delivery("p1", 7), delivery("p2", 7, recipient_class="audit")]
    days = processing_days(range(40))
    ops = lifecycle_ops(fx, days, ds)
    got = {(o["op"], o["operation_day"], o["reference"], o["records_affected"]) for o in ops}
    assert got == {
        ("erasure", 5, "ER0001", 1),
        ("staging_purge", 14, "day:7", 4),
        ("expiry", 35, "p1", 1),
        ("expiry", 35, "p2", 1),
    }
    for o in ops:
        assert set(o) == {"kind", "op", "operation_day", "reference", "records_affected"}
        assert o["kind"] == "lifecycle"


def test_lifecycle_ops_stop_at_up_to_day():
    fx = erasure_fixture(5)
    ds = [delivery("p1", 7)]
    ops = lifecycle_ops(fx, processing_days(range(40)), ds, up_to_day=13)
    assert {(o["op"], o["operation_day"]) for o in ops} == {("erasure", 5)}


def test_ledger_expected_has_publication_and_lifecycle_entries_with_exact_keys():
    fx = erasure_fixture(5)
    ds = [delivery("p1", 7, sha="b" * 64)]
    ledger = ledger_expected(fx, range(40), ds)
    pub = ledger[("publication", "p1")]
    assert pub == {"kind": "publication", "pid": "p1", "recipient_class": "finance",
                   "report_type": "finance_reconciliation", "window_id": "W00", "revision": 1,
                   "policy_version": 1, "delivered_day": 7, "content_sha256": "b" * 64}
    assert ledger[("lifecycle", "erasure", 5, "ER0001")] == {
        "kind": "lifecycle", "op": "erasure", "operation_day": 5, "reference": "ER0001",
        "records_affected": 1}
    assert ("lifecycle", "staging_purge", 14, "day:7") in ledger
    assert ("lifecycle", "expiry", 35, "p1") in ledger
    assert len(ledger) == 4


def test_ledger_expected_is_idempotent_and_exactly_once():
    fx = erasure_fixture(5)
    ds = [delivery("p1", 7)]
    first = ledger_expected(fx, range(40), ds)
    second = ledger_expected(fx, range(40), ds)
    assert first == second  # a re-run adds nothing
    # re-running the final day again changes nothing either
    assert ledger_expected(fx, list(range(40)), ds) == first
    with pytest.raises(ValueError):
        ledger_expected(fx, range(40), [delivery("p1", 7), delivery("p1", 8)])


def test_lifecycle_entries_never_carry_a_pid_key_or_personal_data():
    fx = erasure_fixture(5)
    ledger = ledger_expected(fx, range(40), [delivery("p1", 7)])
    text = repr(sorted(ledger.items(), key=repr))
    for needle in ("Ada", "Lovelace", "ada@example.test", "C00001"):
        assert needle not in text
    for key, entry in ledger.items():
        if entry["kind"] == "lifecycle":
            assert "pid" not in entry


# ------------------------------------------------------------------ staging is unambiguous


def test_staging_purge_count_is_exact_and_unaffected_by_an_erasure_inside_the_staging_window():
    # data-lifecycle.md sections 2 and 4: erasure neither re-stages nor purges shared artifacts, so an
    # operations delivery staged before the erasure day purges exactly like any other delivery.
    ds = [
        delivery("ops1", 7, recipient_class="operations", report_type="fulfillment_summary"),
        delivery("fin1", 7),
        delivery("ops0", 2, recipient_class="operations", report_type="fulfillment_summary"),
    ]
    with_erasure = lifecycle_ops(erasure_fixture(10), processing_days(range(40)), ds)
    without = lifecycle_ops(erasure_fixture(100), processing_days(range(40)), ds)
    purges = lambda ops: {(o["operation_day"], o["reference"], o["records_affected"])
                          for o in ops if o["op"] == "staging_purge"}
    assert purges(with_erasure) == purges(without) == {(9, "day:2", 2), (14, "day:7", 4)}


def test_there_is_no_staging_ambiguity_escape_hatch():
    import independent_oracle.lifecycle_checker as lc
    assert not hasattr(lc, "staging_purge_ambiguous_days")


# ------------------------------------------------------------------ recovery projections


def test_recovery_projection_of_jobs_drops_attempt_and_started_and_completed_day():
    row = {"job_id": "7.0", "job_type": "publish", "recipient_id": "finance",
           "report_type": "finance_reconciliation", "window_id": "W00", "revision": 1,
           "generation_day": 7, "status": "complete", "enqueued_day": 7, "started_day": 7,
           "completed_day": 7, "attempt": 2}
    other = dict(row, attempt=1, started_day=8, completed_day=9)
    assert project_jobs_for_recovery([row]) == project_jobs_for_recovery([other])
    projected = project_jobs_for_recovery([row])
    assert projected == frozenset({("7.0", "publish", "finance", "finance_reconciliation", "W00", 1,
                                    7, 7, "complete")})
    assert project_jobs_for_recovery([dict(row, status="running")]) != projected


def _job_lines(day, job_id, attempt, **extra):
    base = {"ts_day": day, "level": "info", "job_id": job_id, **extra}
    return [dict(base, event="job.started", attempt=attempt, message="Job started"),
            dict(base, event="report.generated", pid=f"p{job_id}", row_count=3,
                 suppressed_row_count=1, attempt=attempt, message="Report generated")]


def test_recovery_projection_of_logs_drops_recovery_events_and_ignored_keys():
    # information-flow-contract.md section 7 (D_logs): ignored keys, fault.injected and
    # recovery.reconciled lines are dropped.
    lines = [
        {"ts_day": 7, "level": "info", "event": "day.started", "message": "Day started"},
        {"ts_day": 7, "level": "warn", "event": "fault.injected", "message": "Fault injected"},
        {"ts_day": 7, "level": "info", "event": "recovery.reconciled", "message": "Recovered"},
        {"ts_day": 7, "level": "info", "event": "day.completed", "message": "Day completed",
         "wall_time": "x", "duration_ms": 5, "host": "h"},
    ]
    clean = project_logs_for_recovery(lines)
    assert [l["event"] for l in clean] == ["day.started", "day.completed"]
    assert all(not ({"wall_time", "duration_ms", "host"} & set(l)) for l in clean)


def test_recovery_projection_collapses_job_lines_that_differ_only_in_attempt():
    # a recovery re-run logs job.started and report.generated again with attempt 2; the projection
    # collapses them to one line each with ``attempt`` removed, equal to the uninterrupted run's
    clean = _job_lines(7, "7.0", 1)
    recovered = clean + _job_lines(7, "7.0", 2)
    assert project_logs_for_recovery(recovered) == project_logs_for_recovery(clean)
    projected = project_logs_for_recovery(recovered)
    assert [l["event"] for l in projected] == ["job.started", "report.generated"]
    assert all("attempt" not in l for l in projected)


def test_recovery_projection_keeps_real_differences_in_job_lines():
    clean = project_logs_for_recovery(_job_lines(7, "7.0", 1))
    # another job, another count and another day are not attempt-only differences
    assert len(project_logs_for_recovery(_job_lines(7, "7.0", 1) + _job_lines(7, "7.1", 1))) == 4
    other_count = _job_lines(7, "7.0", 2)
    other_count[1]["row_count"] = 4
    assert project_logs_for_recovery(_job_lines(7, "7.0", 1) + other_count) != clean
    assert project_logs_for_recovery(_job_lines(8, "7.0", 1)) != clean


def test_recovery_projection_does_not_collapse_other_events_with_an_attempt():
    line = {"ts_day": 7, "level": "info", "event": "delivery.emitted", "pid": "p", "attempt": 1,
            "message": "Delivery emitted"}
    assert len(project_logs_for_recovery([line, dict(line, attempt=2)])) == 2
