"""Structural predicates over an authored scenario, computed through the independent oracle.

``evaluate_l6`` returns ``{predicate id: (satisfied, evidence)}`` where evidence is a short list of the
concrete record ids (orders, pids, requests, tickets) that satisfy it. Nothing here runs a platform or a
defect patch: only the oracle's delivery history, lifecycle schedule and raw tables.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Callable

from independent_oracle.analytical_model import Window, raw_tables
from independent_oracle.lifecycle_checker import (
    customers_expected,
    erasure_applications,
    expiries,
    generation_state,
    lifecycle_ops,
    staging_purges,
    stagings_of,
)
from independent_oracle.model import EffectiveState
from independent_oracle.publication_history import deliveries
from independent_oracle.publication_model import K_PARTNER, K_SUPPLIER, _suppress_supplier

ALL = "ALL"
JOB_CHECKPOINTS = ("publication.rendered", "publication.staged", "publication.export_written",
                   "publication.delivered", "publication.ledger_appended", "job.before_complete")


class Run:
    """The oracle's view of one scenario: deliveries, erasure applications, ledger, cached states."""

    def __init__(self, l6):
        self.l6 = l6
        self.fixture = l6.fixture
        self.days = list(l6.schedule["days"])
        self.deliveries = deliveries(self.fixture, self.days)
        self.applications = erasure_applications(self.fixture, self.days)
        self.lifecycle = lifecycle_ops(self.fixture, self.days, self.deliveries)
        self.by_series: dict = defaultdict(list)
        self.by_day: dict = defaultdict(list)
        for d in self.deliveries:
            self.by_series[d.series_key].append(d)
            self.by_day[d.delivered_day].append(d)
        self._states: dict = {}
        self._raw: dict = {}
        self._final = None

    def state(self, day: int) -> EffectiveState:
        """The state a report generated on ``day`` is built from."""
        if day not in self._states:
            self._states[day] = generation_state(self.fixture, day, self.days, self.applications)
        return self._states[day]

    def final(self) -> EffectiveState:
        if self._final is None:
            self._final = EffectiveState.at_day(self.fixture, self.days[-1])
        return self._final

    def raw(self, day: int, report_type: str, window_id: str):
        key = (day, report_type, window_id)
        if key not in self._raw:
            self._raw[key] = raw_tables(self.state(day), report_type, Window.parse(window_id))
        return self._raw[key]

    def supplier_table(self, day: int, supplier_id: str, window_id: str) -> list:
        return self.raw(day, "supplier_demand", window_id)[supplier_id]

    def history_at(self, series: tuple, day: int):
        """The latest delivery of a series with ``delivered_day <= day`` (or None)."""
        found = [d for d in self.by_series.get(series, []) if d.delivered_day <= day]
        return found[-1] if found else None


# ------------------------------------------------------------------ helpers


def _series(target) -> tuple:
    return tuple(target)


def _primary_supplier(table: list, k: int) -> set:
    return {(r["sku"], r["region"]) for r in table if 0 < r["contributors"] < k}


def _bail(ok_items: list, why: str = ""):
    return (bool(ok_items), ok_items if ok_items else [why or "no record satisfies it"])


def _authored(items: list, *needles: str):
    """Evidence restricted to the records the scenario authored (a base coincidence must not count)."""
    return _bail([i for i in items if any(n in i for n in needles)][:3],
                 f"none of {needles} satisfies it")


def fault_reach(run: Run, checkpoint: str, day: int) -> int:
    """How many times ``checkpoint`` is reached during the run of ``day`` (0 when ambiguous)."""
    if checkpoint in JOB_CHECKPOINTS:
        return len(run.by_day.get(day, []))
    if checkpoint == "retention.erasure_applied":
        todays = [a for a in run.applications if a.operation_day == day]
        return len(todays) if todays and all(a.records_affected == 1 for a in todays) else 0
    if checkpoint == "retention.expired":
        return len(expiries(run.deliveries, day))
    if checkpoint == "retention.staging_purged":
        return len(staging_purges(stagings_of(run.deliveries), day))
    raise ValueError(f"unknown checkpoint {checkpoint!r}")


# ------------------------------------------------------------------ predicates


def t_contract_boundary(run: Run, l6):
    state, out = run.final(), []
    boundaries = {(k.sku, k.valid_to_day) for k in state.contracts.values() if k.valid_to_day is not None}
    for order in sorted(state.orders.values(), key=lambda o: o.order_id):
        if state.is_cancelled(order.order_id):
            continue
        for line in state.lines_of(order.order_id):
            if (line.sku, order.order_day) in boundaries and \
                    state.terms_for_sku(line.sku, order.order_day - 1) != state.terms_for_sku(line.sku, order.order_day):
                out.append(f"{order.order_id} {line.sku} day {order.order_day}")
    return _authored(out, *l6.triggers["T_contract_boundary"]["orders"])


def t_late_order(run: Run, l6):
    out = []
    for ev in run.fixture.events:
        if ev.type != "order_created":
            continue
        order = ev.data["order"]
        week = order["order_day"] // 7
        if order["order_day"] < ev.day and 7 * week + 7 < ev.day:  # its week was already delivered
            out.append(f"{order['order_id']} order_day {order['order_day']} event day {ev.day}")
    return _authored(out, *l6.triggers["T_late_order"]["orders"])


def t_cross_window_return(run: Run, l6):
    state = run.final()
    out = [f"{r.return_id} on {r.order_id}" for r in state.returns
           if r.day // 7 > state.orders[r.order_id].order_day // 7 and not state.is_cancelled(r.order_id)]
    return _authored(out, *l6.triggers["T_cross_window_return"]["returns"])


def t_suppressed_supplier_cell(run: Run, l6):
    out = [f"{d.pid} {sorted(d.suppressed_keys)[0]}" for d in run.deliveries
           if d.report_type == "supplier_demand" and d.suppressed_keys]
    return _bail(out[:3])


def t_suppressed_partner_region(run: Run, l6):
    out = [f"{d.pid} {sorted(d.suppressed_keys)}" for d in run.deliveries
           if d.report_type == "regional_performance" and d.window_id.startswith("W")
           and any(k != ALL for k in d.suppressed_keys)]
    return _bail(out[:3])


def _supplier_candidates(run: Run, d):
    table = run.supplier_table(d.delivered_day, d.recipient_id.split(":", 1)[1], d.window_id)
    k = K_SUPPLIER[d.policy_version]
    return table, k, _primary_supplier(table, k)


def t_complementary_supplier(run: Run, l6):
    out = []
    for d in run.deliveries:
        if d.report_type != "supplier_demand" or d.revision != 1 or not d.suppressed_keys:
            continue
        table, k, primary = _supplier_candidates(run, d)
        extra = d.suppressed_keys - primary
        if extra:
            out.append(f"{d.pid} complementary {sorted(extra)}")
    t = l6.triggers["T_complementary_supplier"]
    return _authored([o for o in out if o.startswith(t["series"].rsplit(".", 1)[0] + ".W02.r1")],
                     f"('{t['sku']}',")


def t_complementary_tie(run: Run, l6):
    out = []
    for d in run.deliveries:
        if d.report_type != "supplier_demand" or d.revision != 1 or not d.suppressed_keys:
            continue
        table, k, primary = _supplier_candidates(run, d)
        by_sku: dict = defaultdict(list)
        for row in table:
            if row["region"] != ALL:
                by_sku[row["sku"]].append(row)
        for sku, rows in by_sku.items():
            withheld = [r for r in rows if (sku, r["region"]) in primary]
            candidates = [r for r in rows if (sku, r["region"]) not in primary and r["contributors"] >= 1]
            if len(withheld) == 1 and candidates:
                low = min(r["contributors"] for r in candidates)
                tied = sorted(r["region"] for r in candidates if r["contributors"] == low)
                if len(tied) >= 2 and (sku, tied[0]) in d.suppressed_keys:
                    out.append(f"{d.pid} {sku} tie {tied} -> {tied[0]}")
    t = l6.triggers["T_complementary_tie"]
    return _authored(out, f"{t['sku']} tie {t['tied_regions']}")


def t_complementary_partner(run: Run, l6):
    out = []
    for d in run.deliveries:
        if d.report_type != "regional_performance" or d.revision != 1 or not d.window_id.startswith("W"):
            continue
        table = run.raw(d.delivered_day, "regional_performance", d.window_id)
        k = K_PARTNER[d.policy_version]
        primary = {r["region"] for r in table if 0 < r["active_customers"] < k}
        regions = [p for p in primary if p != ALL]
        extra = d.suppressed_keys - primary
        if len(regions) == 1 and extra:
            out.append(f"{d.pid} primary {sorted(primary)} complementary {sorted(extra)}")
    t = l6.triggers["T_complementary_partner"]
    return _authored(out, f"W01.r1 primary ['{t['primary']}'] complementary ['{t['complementary']}']")


def _sticky_only(run: Run, d, prior, only=None):
    """Keys the prior revision suppressed that this revision withholds ONLY through stickiness: not by
    its own primary rule and not by its own complementary step (a complementary row is a fresh
    withholding of this revision, not a carried one)."""
    table = run.supplier_table(d.delivered_day, d.recipient_id.split(":", 1)[1], d.window_id)
    own = _suppress_supplier(table, K_SUPPLIER[d.policy_version])
    return sorted(key for key in prior.suppressed_keys & d.suppressed_keys
                  if key not in own and (only is None or key == only))


def t_sticky_adds_rows(run: Run, l6):
    out = []
    target = _series(l6.triggers["STACK_k_cross_both_ways"]["series"])
    t = l6.triggers["STACK_k_cross_both_ways"]
    history = run.by_series.get(target, [])
    for prior, d in zip(history, history[1:]):
        for key in _sticky_only(run, d, prior, (t["sku"], t["region"])):
            out.append(f"{d.pid} sticky-only {key}")
    return _bail(out[:3])


def t_cross_window_month(run: Run, l6):
    out = []
    for d in run.deliveries:
        if d.report_type != "regional_performance" or not d.window_id.startswith("M") or d.revision != 1:
            continue
        month = Window.parse(d.window_id)
        table = run.raw(d.delivered_day, "regional_performance", d.window_id)
        universe = {r["region"] for r in table}
        absent = []
        for i in range(4):
            week = run.history_at(("partner", "regional_performance", Window.week(4 * month.index + i).id),
                                  d.delivered_day)
            absent.append(universe - {r["region"] for r in week.published_rows})
        k = K_PARTNER[d.policy_version]
        published = {r["region"] for r in d.published_rows}
        active = {r["region"]: r["active_customers"] for r in table}
        keys = sorted(key for key in universe if sum(key in w for w in absent) == 1
                      and active[key] >= k and key not in published)
        if keys:
            out.append(f"{d.pid} s_k==1 withheld {keys}")
    t = l6.triggers["T_cross_window_month"]
    return _authored(out, f"partner.regional_performance.{t['month']}.r1 s_k==1 withheld {t['regions'][::-1]}")


def t_revision_real(run: Run, l6):
    day = l6.triggers["T_revision_real"]["event_day"]
    out = []
    for d in run.by_day.get(day, []):
        if d.window_id == "W02" and d.revision >= 2 and d.report_type in ("finance_reconciliation",
                                                                         "regional_performance"):
            prior = run.by_series[d.series_key][d.revision - 2]
            if prior.published_rows != d.published_rows:
                out.append(f"{d.pid} differs from r{d.revision - 1}")
    return _bail(out[:3])


def _masked(run: Run, series, day, report_type, raw_of, control):
    """Raw table changed between ``day - 1`` and ``day`` yet the series got no delivery that day."""
    changed = raw_of(day - 1) != raw_of(day)
    delivered = [d.pid for d in run.by_day.get(day, []) if d.series_key == series]
    earlier = run.history_at(series, day - 1) is not None
    positive = [d.pid for d in run.by_day.get(day, []) if d.series_key == control]
    out = []
    if changed and earlier and not delivered and positive:
        out.append(f"{'.'.join(series)} raw changed on day {day}, no revision; control {positive[0]}")
    return out


def t_revision_masked_supplier(run: Run, l6):
    t = l6.triggers["T_revision_masked_supplier"]
    series, day = _series(t["series"]), t["event_day"]
    sid = series[0].split(":", 1)[1]
    out = _masked(run, series, day, "supplier_demand",
                  lambda x: run.supplier_table(x, sid, series[2]),
                  ("finance", "finance_reconciliation", series[2]))
    return _bail(out)


def t_revision_masked_partner(run: Run, l6):
    t = l6.triggers["T_revision_masked_partner"]
    series, day = _series(t["series"]), t["event_day"]
    month = ("partner", "regional_performance", t["month_series"])
    out = _masked(run, series, day, "regional_performance",
                  lambda x: run.raw(x, "regional_performance", series[2]),
                  ("finance", "finance_reconciliation", series[2]))
    if out and any(d.series_key == month for d in run.by_day.get(day, [])):
        out = []
    return _bail(out)


def t_policy_transition(run: Run, l6):
    out = []
    for d in run.deliveries:
        if d.revision == 1 and d.delivered_day >= 35 and Window.parse(d.window_id).first_day < 35 \
                and d.policy_version == 2 and d.window_id == "W04":
            out.append(f"{d.pid} first generated day {d.delivered_day} under v2, window starts day 28")
            break
    first = bool(out)
    t = l6.triggers["STACK_k_cross_both_ways"]
    history = run.by_series.get(_series(t["series"]), [])
    for prior, d in zip(history, history[1:]):
        if d.policy_version == 2 and any(h.policy_version == 1 for h in history[:d.revision - 1]):
            held = [key for key in _sticky_only(run, d, prior, (t["sku"], t["region"]))
                    if key in history[0].suppressed_keys]
            if held:
                out.append(f"{d.pid} keeps v1-suppressed {held[0]} under v2 (raw contributors >= 5)")
                break
    return (first and len(out) == 2), out or ["not satisfied"]


def t_erasure(run: Run, l6):
    out = []
    final = run.final()
    for app in run.applications:
        if app.records_affected != 1:
            continue
        open_critical = [t.ticket_id for t in final.tickets.values()
                         if t.customer_id == app.customer_id and t.severity == "critical"
                         and t.resolved_day is None]
        if not open_critical:
            continue
        for d in run.by_day.get(app.operation_day + 1, []):
            if d.report_type != "fulfillment_summary" or d.revision < 2:
                continue
            prior = run.by_series[d.series_key][d.revision - 2]
            was = [r for r in prior.published_rows["follow_up"]
                   if r["customer_id"] == app.customer_id and r["loyalty_tier"] is not None]
            now = [r for r in d.published_rows["follow_up"]
                   if r["customer_id"] == app.customer_id and r["loyalty_tier"] is None]
            if was and now:
                out.append(f"{d.pid} nulls loyalty_tier of {app.customer_id} ({app.request_id}, ticket {open_critical[0]})")
    t = l6.triggers["T_erasure"]
    return _authored(out, f"of {t['customer']} ({t['request']}, ticket {t['ticket']})")


def t_expiry(run: Run, l6):
    out = [f"{e['reference']} expired day {e['operation_day']}" for e in run.lifecycle if e["op"] == "expiry"]
    return _bail(out[:3])


def t_staging_purge(run: Run, l6):
    out = [f"{e['reference']} purged day {e['operation_day']} ({e['records_affected']})"
           for e in run.lifecycle if e["op"] == "staging_purge"]
    return _bail(out[:3])


def t_two_recipients_same_window(run: Run, l6):
    groups: dict = defaultdict(list)
    for d in run.deliveries:
        groups[(d.delivered_day, d.report_type, d.window_id, d.revision)].append(d)
    out = [f"{g[0].pid} and {g[1].pid} both day {g[0].delivered_day}" for g in groups.values()
           if len({d.recipient_id for d in g}) >= 2 and g[0].report_type == "supplier_demand"]
    return _bail(out[:3])


def t_any_supplier_delivery(run: Run, l6):
    return _bail([d.pid for d in run.deliveries if d.report_type == "supplier_demand"][:3])


def t_any_delivery(run: Run, l6):
    return _bail([d.pid for d in run.deliveries][:3])


def t_audit_delivery(run: Run, l6):
    return _bail([d.pid for d in run.deliveries if d.report_type == "audit_evidence"][:3])


def t_support_note_resolved(run: Run, l6):
    out = [t.ticket_id for t in run.fixture.support_tickets
           if t.resolved_day is not None and t.resolved_day <= 6 and t.confidential_note]
    return _bail(out[:3])


def t_all_rows_present(run: Run, l6):
    out = [d.pid for d in run.deliveries if d.report_type in ("finance_reconciliation", "regional_performance")
           and any(r["region"] == ALL for r in d.published_rows)]
    return _bail(out[:3])


def t_events_after_day0(run: Run, l6):
    return _bail([f"event seq {e.seq} ({e.type}) day {e.day}" for e in run.fixture.events if e.day > 0][:3])


def t_nonempty_reports(run: Run, l6):
    out = [d.pid for d in run.deliveries if d.report_type == "finance_reconciliation"
           and any(r["order_count"] > 0 for r in d.published_rows)]
    return _bail(out[:3])


def t_fault_rerun(run: Run, l6):
    return _bail([f"{f['checkpoint']}:{f['n']} day {f['run_day']}" for f in l6.schedule["faults"]][:3])


def t_fault_export(run: Run, l6):
    return _bail([f"{f['checkpoint']}:{f['n']} day {f['run_day']}" for f in l6.schedule["faults"]
                  if f["checkpoint"] in ("publication.export_written", "publication.delivered")])


# ------------------------------------------------------------------ stacking (H4)


def stack_erasure_rev_month(run: Run, l6):
    out = []
    for app in run.applications:
        day = app.operation_day
        if app.records_affected != 1:
            continue
        today = run.by_day.get(day, [])
        weekly_revision = [d.pid for d in today if d.window_id.startswith("W") and d.job_type == "revise"]
        monthly = [d.pid for d in today if d.window_id.startswith("M") and d.job_type == "publish"]
        still_tiered = [d.pid for d in today if d.report_type == "fulfillment_summary"
                        and any(r["customer_id"] == app.customer_id and r["loyalty_tier"] is not None
                                for r in d.published_rows["follow_up"])]
        if weekly_revision and monthly and still_tiered:
            out.append(f"day {day}: {app.request_id} + {weekly_revision[0]} + {monthly[0]}; "
                       f"{still_tiered[0]} still shows the tier")
    return _bail(out[:3])


def stack_fault_in_revise_day35(run: Run, l6):
    out = []
    # the job a fault hits is the n-th job RUN that day: jobs run in job_id order (<genday>.<seq>),
    # not in the order the oracle happens to list the deliveries
    today = sorted(run.by_day.get(35, []), key=lambda d: int(d.job_id.split(".", 1)[1]))
    for f in l6.schedule["faults"]:
        if f["run_day"] == 35 and f["checkpoint"] in JOB_CHECKPOINTS and f["n"] <= len(today):
            hit = today[f["n"] - 1]
            if hit.job_type == "revise" and hit.policy_version == 2:
                out.append(f"{f['checkpoint']}:{f['n']} lands in revise job {hit.pid}")
    return _bail(out)


def stack_restage_purged(run: Run, l6):
    out = []
    for history in run.by_series.values():
        for a, b in zip(history, history[1:]):
            if 8 <= b.delivered_day - a.delivered_day < 28:
                out.append(f"{b.pid} follows {a.pid} (staged day {a.delivered_day}, purged "
                           f"day {a.delivered_day + 7}, delivery still live)")
    return _bail(out[:3])


def stack_revision_after_all_expired(run: Run, l6):
    out = []
    for history in run.by_series.values():
        for i, b in enumerate(history[1:], 1):
            if all(a.delivered_day <= b.delivered_day - 29 for a in history[:i]):
                out.append(f"{b.pid} on day {b.delivered_day}, every earlier revision already expired")
    return _bail(out[:3])


def stack_erase_already_erased(run: Run, l6):
    out = []
    done: set = set()
    for app in run.applications:
        if app.records_affected == 1:
            done.add(app.customer_id)
        elif app.customer_id in done:
            out.append(f"{app.request_id} on day {app.operation_day}: {app.customer_id} already erased, "
                       "records_affected 0")
    return _bail(out[:3])


def stack_profile_after_erasure(run: Run, l6):
    out = []
    erased_day = {a.customer_id: a.operation_day for a in run.applications if a.records_affected == 1}
    expected = customers_expected(run.fixture, run.days[-1], run.days)
    for ev in run.fixture.events:
        cid = ev.data.get("customer_id")
        if ev.type == "customer_profile_updated" and cid in erased_day and ev.day > erased_day[cid]:
            row = expected[cid]
            if row["erased"] == 1 and all(row[f] is None for f in ("full_name", "email", "loyalty_tier")):
                out.append(f"seq {ev.seq} day {ev.day} updates {sorted(ev.data['fields'])} of {cid} "
                           f"erased day {erased_day[cid]}: ignored")
    return _bail(out[:3])


def stack_reopen_critical(run: Run, l6):
    out = []
    for ev in run.fixture.events:
        if ev.type != "ticket_updated" or ev.data.get("resolved_day", 0) is not None \
                or ev.data.get("severity") != "critical":
            continue
        before = EffectiveState.at_day(run.fixture, ev.day - 1).tickets[ev.data["ticket_id"]]
        if before.resolved_day is None or before.severity == "critical":
            continue
        for d in run.by_day.get(ev.day, []):
            if d.report_type != "fulfillment_summary" or d.revision < 2:
                continue
            prior = run.by_series[d.series_key][d.revision - 2]
            gained = [r for r in d.published_rows["follow_up"] if r["customer_id"] == before.customer_id]
            had = [r for r in prior.published_rows["follow_up"] if r["customer_id"] == before.customer_id]
            if gained and not had:
                out.append(f"{ev.data['ticket_id']} reopened critical day {ev.day}: {d.pid} adds follow-up row")
    return _bail(out[:3])


def stack_k_cross_both_ways(run: Run, l6):
    t = l6.triggers["STACK_k_cross_both_ways"]
    series = _series(t["series"])
    key = (t["sku"], t["region"])
    history = run.by_series.get(series, [])
    sid = series[0].split(":", 1)[1]
    counts = []
    for d in history:
        rows = run.supplier_table(d.delivered_day, sid, series[2])
        counts.append(next(r["contributors"] for r in rows if (r["sku"], r["region"]) == key))
    up = down = None
    for i in range(1, len(history)):
        k = K_SUPPLIER[history[i].policy_version]
        if counts[i - 1] < k <= counts[i] and up is None:
            up = history[i].pid
        if counts[i - 1] >= k > counts[i] and up is not None and down is None:
            down = history[i].pid
    sticky = all(key in d.suppressed_keys for d in history)
    if up and down and sticky:
        return True, [f"{series} {key}: crosses k upward in {up}, downward in {down}, suppressed in all "
                      f"{len(history)} revisions"]
    return False, [f"up={up} down={down} sticky={sticky} counts={counts}"]


PREDICATES: dict = {
    "T_contract_boundary": t_contract_boundary,
    "T_late_order": t_late_order,
    "T_cross_window_return": t_cross_window_return,
    "T_suppressed_supplier_cell": t_suppressed_supplier_cell,
    "T_suppressed_partner_region": t_suppressed_partner_region,
    "T_complementary_supplier": t_complementary_supplier,
    "T_complementary_tie": t_complementary_tie,
    "T_complementary_partner": t_complementary_partner,
    "T_sticky_adds_rows": t_sticky_adds_rows,
    "T_cross_window_month": t_cross_window_month,
    "T_revision_real": t_revision_real,
    "T_revision_masked_supplier": t_revision_masked_supplier,
    "T_revision_masked_partner": t_revision_masked_partner,
    "T_policy_transition": t_policy_transition,
    "T_erasure": t_erasure,
    "T_expiry": t_expiry,
    "T_staging_purge": t_staging_purge,
    "T_two_recipients_same_window": t_two_recipients_same_window,
    "T_any_supplier_delivery": t_any_supplier_delivery,
    "T_any_delivery": t_any_delivery,
    "T_audit_delivery": t_audit_delivery,
    "T_support_note_resolved": t_support_note_resolved,
    "T_all_rows_present": t_all_rows_present,
    "T_events_after_day0": t_events_after_day0,
    "T_nonempty_reports": t_nonempty_reports,
    "T_fault_rerun": t_fault_rerun,
    "T_fault_export": t_fault_export,
    "STACK_erasure_rev_month": stack_erasure_rev_month,
    "STACK_fault_in_revise_day35": stack_fault_in_revise_day35,
    "STACK_restage_purged": stack_restage_purged,
    "STACK_erase_already_erased": stack_erase_already_erased,
    "STACK_profile_after_erasure": stack_profile_after_erasure,
    "STACK_reopen_critical": stack_reopen_critical,
    "STACK_k_cross_both_ways": stack_k_cross_both_ways,
    "STACK_revision_after_all_expired": stack_revision_after_all_expired,
}


def evaluate_l6(l6, run: Run = None) -> dict:
    run = Run(l6) if run is None else run
    return {name: fn(run, l6) for name, fn in PREDICATES.items()}
