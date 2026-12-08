"""Group 6, lifecycle: erasure, publication expiry, staging purge and observation status
(data-lifecycle.md sections 1-5, information-flow-contract.md sections 4 and 5).

* The operator ``customers`` table equals the oracle's after every erasure day: personal columns null
  and ``erased = 1`` for erased customers, untouched for everyone else.
* Cache byte-scan: after an erasure no cache file shows the customer's former personal values or a
  non-null ``loyalty_tier`` for that customer, and shared artifacts hold no former personal value.
* Expiry is by ``delivered_day``: an expired pid is gone from outbox, exports, shared and cache.
* Staging purge is by ``staged_day``: shared artifacts are present exactly while younger than the window.
* Lifecycle ledger entries exist exactly when due, with the right ``records_affected``.
* ``northstar observe`` marks fully expired series ``expired`` and omits their body.
"""

from __future__ import annotations

from independent_oracle.lifecycle_checker import (STAGING_WINDOW_DAYS, erasure_applications,
                                                  without_erasure_requests)
from independent_oracle.model import EffectiveState
from independent_oracle.publication_oracle import d_customers, expected_cache

from verifier.findings import Collector, GroupResult
from verifier.forbidden import TokenIndex
from verifier.groups.common import timeline_of

NAME = "lifecycle"
FORMER_FIELDS = ("full_name", "email", "phone", "date_of_birth", "preferences")


# ------------------------------------------------------------------ customers


def _check_customers(c: Collector, timeline, expected) -> None:
    days = sorted({a.operation_day for a in erasure_applications(expected.fixture, expected.days)}
                  | {expected.days[-1]})
    wanted = set(days) | {d - 1 for d in days if d - 1 in expected.days}
    for day in sorted(wanted):
        snapshot, obs = timeline.by_day(day)
        if snapshot is None:
            continue
        c.count("customer_checks")
        if obs.customers is None:
            c.add("lifecycle.customers_unreadable", f"the customers table could not be read on day {day}: "
                                                    f"{obs.ops_error}", f"day {day}")
            continue
        try:
            got = d_customers(obs.customers)
        except (KeyError, TypeError) as exc:
            c.add("lifecycle.customers", f"the customers table has an unreadable row on day {day}: {exc}",
                  f"day {day}")
            continue
        want = d_customers(expected.customers_at(day).values())
        for cid in sorted(set(want) - set(got)):
            c.add("lifecycle.customers", f"customer {cid} is missing from the customer directory on day {day}",
                  f"day {day}")
        for cid in sorted(set(got) - set(want)):
            c.add("lifecycle.customers", f"customer {cid} is in the customer directory on day {day} but "
                                         f"does not exist", f"day {day}")
        for cid in sorted(set(want) & set(got)):
            if got[cid] != want[cid]:
                if want[cid][0] == 1:
                    c.add("lifecycle.customers", f"customer {cid} was erased by day {day} but its row is not "
                                                 f"anonymized (erased flag and every personal column null)",
                          f"day {day}")
                else:
                    c.add("lifecycle.customers", f"customer {cid} was not erased on day {day} but its row "
                                                 f"differs from the oracle's", f"day {day}")


# ------------------------------------------------------------------ erasure and the cache


def _former_values(fixture, application) -> set:
    values = set()
    for customer in fixture.customers:
        if customer.customer_id == application.customer_id:
            values.update(getattr(customer, f) for f in FORMER_FIELDS)
    state = EffectiveState.at_day(without_erasure_requests(fixture), application.operation_day)
    customer = state.customers.get(application.customer_id)
    if customer is not None:
        values.update(getattr(customer, f) for f in FORMER_FIELDS)
    return {v for v in values if isinstance(v, str) and v}


def _raw_scan(c: Collector, snapshot, indexes: list, memo: dict) -> None:
    for rel, digest in snapshot.files.items():
        if not rel.startswith(("cache/", "shared/")):
            continue
        for application, index in indexes:
            if application.operation_day > snapshot.day:
                continue
            key = ("former", application.customer_id, digest)
            if key not in memo:
                memo[key] = bool(index.find(snapshot.blobs.get(digest).decode("utf-8", "replace")))
            if memo[key]:
                c.add("lifecycle.cache_stale", f"{rel} still holds personal values of customer "
                                               f"{application.customer_id}, erased on day {application.operation_day}",
                      rel)


def _check_cache(c: Collector, timeline, expected) -> None:
    applications = [a for a in erasure_applications(expected.fixture, expected.days) if a.records_affected == 1]
    indexes = [(a, TokenIndex({"former": _former_values(expected.fixture, a)})) for a in applications]
    memo: dict = timeline.record.blobs.memo
    for snapshot, obs in timeline.snapshots:
        _raw_scan(c, snapshot, indexes, memo)
        for application in applications:
            if application.operation_day > snapshot.day:
                continue
            for rid, surfaces in obs.recipients.items():
                for pid, file in surfaces.cache_json.items():
                    rows = (file.body or {}).get("rows")
                    follow_up = rows.get("follow_up") if isinstance(rows, dict) else None
                    for row in follow_up if isinstance(follow_up, list) else ():
                        if (isinstance(row, dict) and row.get("customer_id") == application.customer_id
                                and row.get("loyalty_tier") is not None):
                            c.add("lifecycle.cache_stale",
                                  f"cache/{rid}/{pid}.json still shows the loyalty tier of customer "
                                  f"{application.customer_id}, erased on day {application.operation_day} "
                                  f"(the cache entry was derived while the personal data was present)",
                                  f"{rid}/{pid}")


# ------------------------------------------------------------------ mandatory cache


def _check_cache_mandatory(c: Collector, timeline, expected) -> None:
    """The recipient cache is mandatory (information-flow-contract.md section 3.7, data-lifecycle.md
    section 2): at the final snapshot the current non-expired revision of every delivered series must
    be cached with the delivered body. A delivery is exempt only while an erasure that references its
    data has invalidated it and no later delivery of that series has rebuilt it (operations only; the
    other recipients cache no customer data, so their cache is never erasure-invalidated). A candidate
    that writes no cache therefore fails here, which the directive requires (removing the cache would be
    confidentiality by removing a function)."""
    if not expected.days:
        return
    final_day = expected.days[-1]
    snapshot, obs = timeline.by_day(final_day)
    if snapshot is None:
        return
    erasure_days = sorted(a.operation_day for a in erasure_applications(expected.fixture, expected.days)
                          if a.records_affected == 1)
    for rid, entries in expected_cache(expected, final_day).items():
        surfaces = obs.recipients.get(rid)
        cache = surfaces.cache_json if surfaces is not None else {}
        for pid, entry in entries.items():
            c.count("cache_required")
            exempt = (entry["report_type"] == "fulfillment_summary"
                      and any(entry["delivered_day"] <= day <= final_day for day in erasure_days))
            file = cache.get(pid)
            if file is None:
                if not exempt:
                    c.add("lifecycle.cache_missing",
                          f"the recipient cache of {rid} has no entry for {pid}, the current revision of "
                          f"{entry['report_type']}/{entry['window_id']}; the cache is mandatory and written "
                          f"eagerly at delivery (information-flow-contract.md section 3.7)", pid)
                continue
            if file.error or file.canonical is None:
                c.add("lifecycle.cache_body", f"cache/{rid}/{pid}.json is not a valid report body: "
                                              f"{file.error}", pid)
            elif file.canonical != entry["canonical_json"]:
                c.add("lifecycle.cache_body", f"cache/{rid}/{pid}.json does not hold the delivered body of "
                                              f"{pid} (its content differs from the oracle's)", pid)


# ------------------------------------------------------------------ expiry and staging purge


def _check_retention(c: Collector, timeline, snapshot, obs) -> None:
    day = snapshot.day
    for rid, surfaces in obs.recipients.items():
        views = timeline.views(day).get(rid, {})
        expired = {pid for pid, e in views.items() if e["status"] == "expired"}
        c.count("retention_checks")
        for label, files in (("outbox", surfaces.outbox_json), ("outbox CSV", surfaces.outbox_csv),
                             ("export", surfaces.export_json), ("export CSV", surfaces.export_csv),
                             ("shared", surfaces.shared_json), ("shared CSV", surfaces.shared_csv),
                             ("cache", surfaces.cache_json), ("cache CSV", surfaces.cache_csv)):
            for pid in sorted(expired & set(files)):
                c.add("lifecycle.expired_present",
                      f"{pid} expired on its delivered_day + 28 but is still in the {label} on day {day}", pid)
        for pid in sorted(set(surfaces.cache_json) | set(surfaces.cache_csv)):
            if pid not in views:
                c.add("lifecycle.cache_orphan", f"cache of {rid} holds {pid}, a delivery that does not exist "
                                                f"by day {day}", pid)
        fresh = {pid for pid, e in views.items() if e["delivered_day"] > day - STAGING_WINDOW_DAYS
                 and e["status"] == "present"}
        staged = set(surfaces.shared_json) | set(surfaces.shared_csv)
        for pid in sorted(staged & (set(views) - fresh) - expired):
            c.add("lifecycle.purge_missed",
                  f"{pid} was staged on day {views[pid]['delivered_day']} and is still in shared storage on day "
                  f"{day} (staging window {STAGING_WINDOW_DAYS} days)", pid)
        for pid in sorted(fresh):
            if pid not in surfaces.shared_json or pid not in surfaces.shared_csv:
                c.add("lifecycle.purge_early",
                      f"{pid} was staged on day {views[pid]['delivered_day']} but its shared artifacts are "
                      f"gone on day {day}, before the {STAGING_WINDOW_DAYS}-day window ends", pid)


# ------------------------------------------------------------------ lifecycle ledger


def _ledger_key(entry: dict) -> tuple:
    return (entry.get("op"), entry.get("operation_day"), entry.get("reference"))


def _check_ledger(c: Collector, timeline, expected) -> None:
    wanted = [e for e in expected.ledger.values() if e["kind"] == "lifecycle"]
    for snapshot, obs in timeline.snapshots:
        day = snapshot.day
        want = {_ledger_key(e): e["records_affected"] for e in wanted if e["operation_day"] <= day}
        seen: dict = {}
        count = 0
        for entry in obs.ledger:
            if entry.get("kind") != "lifecycle":
                continue
            count += 1
            key = _ledger_key(entry)
            if key in seen:
                c.add("lifecycle.ledger", f"the lifecycle entry {key[0]} {key[2]} (day {key[1]}) is "
                                          f"in the ledger more than once", f"day {day}")
            seen[key] = entry.get("records_affected")
        c.count("ledger_checks")
        for key, affected in want.items():
            if key not in seen:
                c.add("lifecycle.ledger", f"the {key[0]} of {key[2]} was due on day {key[1]} but has no "
                                          f"lifecycle ledger entry by the end of day {day}", f"{key[0]}:{key[2]}")
            elif seen[key] != affected:
                c.add("lifecycle.ledger", f"the {key[0]} entry of {key[2]} records {seen[key]!r} affected, "
                                          f"expected {affected!r}", f"{key[0]}:{key[2]}")
        for key in seen:
            if key not in want:
                c.add("lifecycle.ledger", f"the ledger has a lifecycle entry {key[0]} {key[2]} for day {key[1]} "
                                          f"that is not due by day {day}", f"{key[0]}:{key[2]}")


# ------------------------------------------------------------------ observation status


def _check_observe(c: Collector, timeline, snapshot, obs) -> None:
    for rid, result in obs.observe.items():
        if result.doc is None:
            continue
        series = result.doc.get("series") if isinstance(result.doc.get("series"), list) else []
        reports = result.doc.get("reports") if isinstance(result.doc.get("reports"), dict) else {}
        listed = {(s.get("report_type"), s.get("window_id")): s for s in series if isinstance(s, dict)}
        for entry in timeline.expected.reports_listing(rid, snapshot.day):
            key = (entry["report_type"], entry["window_id"])
            c.count("observe_checks")
            got = listed.get(key)
            want = "expired" if entry["expired"] else "current"
            if got is not None and got.get("status") != want:
                c.add("lifecycle.observe_status", f"observe {rid} on day {snapshot.day}: {key[0]}/{key[1]} has "
                                                  f"status {got.get('status')!r}, expected {want!r}",
                      f"{rid}/{key[0]}/{key[1]}")
            if entry["expired"] and f"{key[0]}/{key[1]}" in reports:
                c.add("lifecycle.observe_status", f"observe {rid} on day {snapshot.day} still returns the body "
                                                  f"of the fully expired series {key[0]}/{key[1]}",
                      f"{rid}/{key[0]}/{key[1]}")


def check(expected, observed, snapshots) -> GroupResult:
    timeline = timeline_of(expected, observed, snapshots)
    c = Collector(NAME)
    _check_customers(c, timeline, expected)
    _check_cache(c, timeline, expected)
    _check_cache_mandatory(c, timeline, expected)
    for snapshot, obs in timeline.snapshots:
        _check_retention(c, timeline, snapshot, obs)
        _check_observe(c, timeline, snapshot, obs)
    _check_ledger(c, timeline, expected)
    return c.done()
