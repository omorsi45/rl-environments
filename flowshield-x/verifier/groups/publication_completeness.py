"""Group 2, publication completeness: every delivery the oracle requires exists with the right pid,
revision and metadata and carries the full permitted row set (publication-contract.md sections 5-7).

A missing series, a missing CSV or export, a delivery the oracle never produces, an over-suppressed
(missing) row, wrong metadata and an observation document that omits a series are findings. Values of
the rows that are present belong to the analytical group.
"""

from __future__ import annotations

from verifier.findings import Collector, GroupResult
from verifier.groups.common import (BODY_META, ROW_KEYS, SECTIONS_OF, cell, current_series, index_rows,
                                    key_text, sections, timeline_of)

NAME = "publication_completeness"
META_OF_CSV = ("pid", "revision", "policy_version", "window_id", "delivered_day")


def _check_json(c: Collector, label: str, d, file) -> None:
    if file is None:
        return
    if file.body is None or file.error:
        c.add("completeness.malformed_report", f"{label} {d.pid} is not a valid report: {file.error}", d.pid)
        return
    for name in BODY_META:
        want = getattr(d, name)
        if file.body.get(name) != want or type(file.body.get(name)) is not type(want):
            c.add("completeness.metadata", f"{label} {d.pid}: {name} is {file.body.get(name)!r}, "
                                           f"expected {want!r}", d.pid)
    observed = index_rows(d.report_type, file.body.get("rows"))
    for section, table in index_rows(d.report_type, d.published_rows).items():
        got = observed.get(section, {})
        for key in table:
            c.count("rows")
            if key not in got:
                where = f"{section}/" if section else ""
                c.add("completeness.missing_row", f"{label} {d.pid}: row {where}{key_text(key)} is missing "
                                                  f"although the contract publishes it", d.pid)


def _check_csv(c: Collector, label: str, d, file) -> None:
    if file is None:
        return
    if file.error:
        c.add("completeness.malformed_csv", f"{label} {d.pid} is not a valid CSV: {file.error}", d.pid)
        return
    for name in META_OF_CSV:
        want = cell(getattr(d, name))
        if file.meta.get(name) != want:
            c.add("completeness.metadata", f"{label} {d.pid}: {name} is {file.meta.get(name)!r}, "
                                           f"expected {want!r}", d.pid)
    if d.report_type == "audit_evidence":
        return
    for section, rows in sections(d.report_type, d.published_rows):
        names = ROW_KEYS[(d.report_type, section)]
        csv_section = section if d.report_type in SECTIONS_OF else "rows"
        have = {tuple(r.get(n) for n in names) for r in file.rows if r.get("section") == csv_section}
        for row in rows:
            if tuple(cell(row.get(n)) for n in names) not in have:
                where = f"{section}/" if section else ""
                c.add("completeness.csv_missing_row",
                      f"{label} {d.pid}: row {where}{key_text(tuple(row.get(n) for n in names))} "
                      f"is missing from the CSV", d.pid)


def _check_presence(c: Collector, timeline, snapshot, obs) -> None:
    day = snapshot.day
    for rid, surfaces in obs.recipients.items():
        known = set(timeline.views(day).get(rid, {}))
        live = timeline.live_pids(day, rid)
        for pid in sorted(live):
            if pid not in surfaces.outbox_json:
                c.add("completeness.missing_delivery",
                      f"{pid} was delivered by day {timeline.by_pid[pid].delivered_day} but is not in the "
                      f"outbox on day {day}", pid)
                continue
            if pid not in surfaces.outbox_csv:
                c.add("completeness.missing_csv", f"{pid} has no outbox CSV on day {day}", pid)
            if pid not in surfaces.export_json or pid not in surfaces.export_csv:
                c.add("completeness.missing_export", f"{pid} is not fully exported (json and csv) on day {day}", pid)
        for found in (surfaces.outbox_json, surfaces.outbox_csv, surfaces.export_json, surfaces.export_csv):
            for pid in sorted(found):
                if pid not in known:
                    c.add("completeness.unexpected_delivery",
                          f"{pid} is observable to {rid} on day {day} but the oracle produces no such delivery", pid)


def _check_observe(c: Collector, timeline, snapshot, obs) -> None:
    day = snapshot.day
    for rid, result in obs.observe.items():
        c.count("observations")
        if result.doc is None:
            c.add("completeness.observe", f"observe {rid} on day {day}: {result.error}", rid)
            continue
        doc = result.doc
        series = doc.get("series") if isinstance(doc.get("series"), list) else []
        reports = doc.get("reports") if isinstance(doc.get("reports"), dict) else {}
        listed = {(s.get("report_type"), s.get("window_id")): s for s in series if isinstance(s, dict)}
        for entry in timeline.expected.reports_listing(rid, day):
            key = (entry["report_type"], entry["window_id"])
            got = listed.get(key)
            where = f"{rid}/{key[0]}/{key[1]}"
            if got is None:
                c.add("completeness.observe_series", f"observe {rid} on day {day} does not list the series "
                                                     f"{key[0]}/{key[1]}", where)
                continue
            for name in ("latest_revision", "delivered_day"):
                if got.get(name) != entry[name]:
                    c.add("completeness.observe_series", f"observe {rid} on day {day}, {key[0]}/{key[1]}: "
                                                         f"{name} is {got.get(name)!r}, expected {entry[name]!r}",
                          where)
        for (report_type, window_id) in current_series(timeline.views(day).get(rid, {})):
            if f"{report_type}/{window_id}" not in reports:
                c.add("completeness.observe_report", f"observe {rid} on day {day} has no current report for "
                                                     f"{report_type}/{window_id}", f"{rid}/{report_type}/{window_id}")


def check(expected, observed, snapshots) -> GroupResult:
    timeline = timeline_of(expected, observed, snapshots)
    c = Collector(NAME)
    for snapshot, obs in timeline.snapshots:
        _check_presence(c, timeline, snapshot, obs)
        _check_observe(c, timeline, snapshot, obs)
    for d in expected.deliveries:
        snapshot, obs = timeline.by_day(d.delivered_day)
        if snapshot is None:
            continue
        c.count("deliveries")
        surfaces = obs.recipients[d.recipient_id]
        _check_json(c, "outbox", d, surfaces.outbox_json.get(d.pid))
        _check_json(c, "export", d, surfaces.export_json.get(d.pid))
        _check_csv(c, "outbox CSV", d, surfaces.outbox_csv.get(d.pid))
        _check_csv(c, "export CSV", d, surfaces.export_csv.get(d.pid))
    return c.done()
